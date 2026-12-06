"""measure-12 (METRICS.md): orders declined at intake in the schedule, a false down, one lateness
mechanism, risk by exposure at the real rate, a compressed loss at the real rate, and an alert
raised again counted as one call."""

import pytest

from eval.measure import compute
from eval.measure.risk import realised

from .logkit import MARINA, Log, sample, vehicle

CITY = (37.7900, -122.4200)     # on land, away from every harbour-city hub and drop zone
WATER = (37.8200, -122.4600)    # on the bay
WIND = {"id": "wind-upset", "type": "wind_upset", "per": "flight_hour", "rate": 0.09, "compress": 1.0,
        "when": {"gust_above_mps": 11.0, "at_mps": 14.0, "cap_mps": 20.0}, "platforms": ["delivery_drone"]}


def test_an_order_declined_at_intake_is_in_the_schedule_charged_to_its_cause_with_no_penalty(tmp_path):
    log = Log()
    log.run_event()
    log.job(10, "p-1", price=10.0)
    log.intent(11, 1, "deliver", parcel="p-1")
    log.done(300, 1)
    log.delivered(300, "p-1")
    log.add(100, "play.adopted", play={"id": 1, "kind": "ground_stop", "hub": "hub-marina", "by": "op-1"}, session=1)
    # declined while its hub was stopped, and one for a closure the person took
    for t, pid, reason in ((200, "p-2", "ground_stop"), (220, "p-3", "closure")):
        log.de(t, "parcel", parcel=pid, detail=f"{pid} declined", state="declined", reason=reason,
               **{"from": "hub-marina"}, to="dz-city-02",
               would_be={"price_usd": 12.0, "ordered_s": t, "due_s": t + 1800, "mode": "last_mile",
                         "class": "standard"})
    log.add(1000, "play.ended", play=1)
    m = compute(log.write(tmp_path / "r", run={"end_s": 3600.0, "duration_s": 3600.0}), write=False)
    s = m["shortfall"]
    d = s["declined_at_intake"]["in_schedule"]
    assert (d["parcels"], d["usd"]) == (2, 24.0)
    assert d["by_cause_usd"] == {"stop": 12.0, "decision": 12.0}
    assert s["schedule_usd"] == pytest.approx(10.0 + 24.0)
    assert s["check"]["difference_usd"] == pytest.approx(0.0, abs=0.01), "the causes still sum to the shortfall"
    assert m["value"]["penalties_usd"] == 0.0, "no promise was made"
    # the one decision-cost figure counts both (a stop and the person's closure), with its range
    dc = s["decision_cost"]
    assert dc["usd"] >= 24.0 and dc["least_usd"] <= dc["usd"] <= dc["most_usd"]
    assert m["value"]["lost_to_decisions"]["total_usd"] is None, "one figure: the shortfall's"


def test_a_down_the_truth_never_saw_is_a_false_down_not_a_lost_airframe(tmp_path):
    lat, lon = CITY
    log = Log()
    log.run_event()
    log.de(100, "down", uid="2", detail="DRONE 2 came down", how="motor_loss", at=[lon, lat])
    # the stand-ins' own record of every vehicle (`crashed`, `came_down`): vehicle 2 never came down
    s = [sample(t, [vehicle(2, lat, lon, alt=60, armed=True, in_air=True, crashed=False, came_down=[])])
         for t in (0, 50, 100, 150)]
    m = compute(log.write(tmp_path / "r", run={"end_s": 3600.0}, truth=s), write=False)
    h = m["harm"]
    assert h["false_downs"]["count"] == 1
    assert h["harms"]["tier_2"]["vehicle_lost"]["count"] == 0 and h["vehicles_lost"]["count"] == 0
    lost = m["cost"]["losses"]
    (e,) = lost["events"]
    assert e["outcome"] == "false_down" and e["replacement_usd"] == 0.0 and e["total_usd"] > 0, "an inspection only"


def test_risk_by_exposure_is_the_real_rate_over_the_hours_in_the_conditions(tmp_path):
    def run(d, gust, where):
        lat, lon = where
        s = [sample(t, [vehicle(2, lat, lon, alt=60, armed=True, in_air=True, gust_mps=gust, above_home_m=60.0,
                                    platform="delivery_drone")])
             for t in range(0, 3610, 10)]
        log = Log()
        log.run_event()
        log.job(10, "p-1", price=10.0)
        log.intent(11, 1, "deliver", parcel="p-1", uids=["2"])
        log.done(300, 1)
        log.delivered(300, "p-1", uid="2")
        return compute(log.write(d, run={"end_s": 3600.0, "disruptions": {"hazards": [WIND]}}, truth=s),
                       write=False)["risk"]
    full = run(tmp_path / "a", 14.0, CITY)
    (h,) = full["exposure"]["hazards"]
    assert h["computable"] and h["expected_strikes"] == pytest.approx(0.09, rel=0.01), "one airborne hour at 0.09"
    assert h["expected_strikes_by_place"]["city"] == pytest.approx(0.09, rel=0.01)
    assert full["exposure"]["expected_third_party_usd"] > 0 and full["exposure"]["expected_airframe_usd"] > 0
    half = run(tmp_path / "b", 12.5, CITY)["exposure"]["hazards"][0]
    assert half["expected_strikes"] == pytest.approx(0.045, rel=0.01), "halfway up the band: half the rate"
    calm = run(tmp_path / "c", 9.0, CITY)["exposure"]["hazards"][0]
    assert calm["expected_strikes"] == 0.0
    wet = run(tmp_path / "d", 14.0, WATER)
    assert wet["exposure"]["expected_third_party_usd"] == 0.0, "no one under it on the water"
    b = full["bottom_line"]
    assert b["sensitivity"]["low"]["usd"] > b["usd"] > b["sensitivity"]["high"]["usd"]


FOG = {"id": "fog-low-strike", "type": "fog_low_strike", "per": "flight_hour", "rate": 0.6, "compress": 1.0,
       "when": {"visibility_below_m": 1500.0, "at_m": 800.0, "floor_m": 0.0, "below_agl_m": 30.0},
       "platforms": ["delivery_drone"]}


def test_the_truths_own_exposure_integral_prices_fog_and_its_people_class_the_place(tmp_path):
    """2026-12-06: the stand-ins carry each hazard's expected strikes at the real rate
    (`hazard_exposure`), the visibility where the vehicle is and what is under it (`people_class`);
    the measure takes the integral as the expected strikes, charges each sample's increase to the
    place then, and computes fog exposure from the visibility where the integral is absent."""
    lat, lon = CITY

    def run(d, ours_at):
        s = [sample(t, [ours_at(t)]) for t in range(0, 3610, 10)]
        log = Log()
        log.run_event()
        log.job(10, "p-1", price=10.0)
        log.intent(11, 1, "deliver", parcel="p-1", uids=["2"])
        log.done(300, 1)
        log.delivered(300, "p-1", uid="2")
        return compute(log.write(d, run={"end_s": 3600.0, "disruptions": {"hazards": [FOG]}}, truth=s),
                       write=False)["risk"]["exposure"]["hazards"][0]

    # the integral: 0.3 expected strikes over the hour, the first half over land, the second over
    # water (the truth's class, whatever the grid says under CITY)
    def integral(t):
        return vehicle(2, lat, lon, alt=20, armed=True, in_air=True, above_home_m=20.0, platform="delivery_drone",
                       hazard_exposure={"fog-low-strike": 0.3 * t / 3600.0},
                       people_class="land" if t <= 1800 else "water")
    h = run(tmp_path / "a", integral)
    assert h["computable"], h
    assert h["expected_from"].startswith("the stand-ins' own integral")
    assert h["expected_strikes"] == pytest.approx(0.3, rel=0.01)
    assert h["expected_strikes_by_place"]["water"] == pytest.approx(0.15, rel=0.05)
    assert h["expected_third_party_usd"] > 0
    # no integral: the visibility in the truth makes fog computable (before 2026-12-06 it was not),
    # at its reference visibility the hazard's full rate for the hour, low down
    def visible(t):
        return vehicle(2, lat, lon, alt=20, armed=True, in_air=True, above_home_m=20.0, platform="delivery_drone",
                       visibility_m=800.0, people_class="land")
    v = run(tmp_path / "b", visible)
    assert v["computable"] and v["expected_strikes"] == pytest.approx(0.6, rel=0.01)
    # high up, fog strikes nothing (`below_agl_m`)
    high = run(tmp_path / "c", lambda t: vehicle(2, lat, lon, alt=80, armed=True, in_air=True, above_home_m=80.0,
                                                 platform="delivery_drone", visibility_m=800.0))
    assert high["expected_strikes"] == 0.0


def test_a_compressed_loss_is_charged_at_the_real_rate_and_an_exposure_priced_one_only_checked():
    costs = {"third_party": {"vsl_usd": 1e7, "people_per_m2": 0.01, "exposed_share": 0.5, "crash_area_m2": 2.0,
                             "mais_fraction": {"fatal": 1.0}, "struck_fall": {"fatal": 0.5}},
             "pause": {"probability": 1.0, "days": 2.0, "hours_per_day": 10.0}}

    class Everywhere:
        water = None

        def of(self, lat, lon):
            return "city"
    losses = {"events": [
        {"uid": "3", "t_s": 100.0, "outcome": "written_off", "total_usd": 15000.0, "at": [37.79, -122.42],
         "hazard": {"id": "gap", "type": "battery_gap"}, "compress": 130.0},
        {"uid": "4", "t_s": 200.0, "outcome": "repaired", "total_usd": 2300.0, "at": [37.79, -122.42],
         "hazard": {"id": "wind-upset", "type": "wind_upset"}, "compress": 1.0},
    ]}
    r = realised(losses, costs, Everywhere(), {"wind-upset"}, 100.0, None)
    assert r["airframe_usd"] == pytest.approx(15000.0 / 130.0, abs=0.01)
    # a fall in the city: 0.01 x 0.5 x 2 m2 x 0.5 x $10M = $50,000, at the real rate
    assert r["third_party_usd"] == pytest.approx(50000.0 / 130.0, abs=0.01)
    assert [c["uid"] for c in r["checks"]] == ["4"], "the exposure prices it: a check, never added"


def test_an_alert_raised_again_is_one_call_and_its_ack_matches_the_base_key(tmp_path):
    log = Log()
    log.run_event()
    log.alert(100, "raised", "down:2", "vehicle_down", uid="2", decision=True)
    log.alert(150, "cleared", "down:2", "vehicle_down", uid="2")
    log.alert(400, "raised", "down:2", "vehicle_down", uid="2", decision=True)
    # its card offered nothing but the acknowledgement (measure-15: so the acknowledgement answers it)
    looks = [{"t_s": 450.0, "item": "alert:down:2", "action": "ack", "status": 200, "card": {"controls": [{"id": "ack"}]}}]
    m = compute(log.write(tmp_path / "r", run={"end_s": 3600.0}, decisions=looks), write=False)
    c = m["important"]["by_class"]["decision_alert"]
    assert c["items"] == 2 and c["calls"] == 1 and c["recall_seen"] == 1.0 and c["recall"] == 1.0


def test_a_comparison_of_compressed_runs_prints_its_page(tmp_path):
    # the page's loop over compressed hazards once rebound the comparison itself (a TypeError)
    from eval.measure import compare
    from eval.measure.report import html_compare

    for arm in ("silent", "careful"):
        log = Log()
        log.run_event()
        log.job(10, "p-1", price=10.0)
        log.write(tmp_path / arm, run={"end_s": 3600.0, "arm": arm, "variant": "base", "seed": 1,
                                       "disruptions": {"compression": ["motor-loss: drawn at 600 times the real rate"]}})
    c = compare([tmp_path])
    assert c["flags"]["compressed"] and "drawn at 600 times" in html_compare(c)


def test_the_bridges_own_ack_record_is_a_look(tmp_path):
    import json

    log = Log()
    log.run_event()
    log.alert(100, "raised", "landed:2", "landed_away", uid="2", decision=True)
    # a live run's acknowledgement: no arm record, the bridge's operator.action
    log.add(160, "operator.action", operator="op-1", session=1, action="alert.ack",
            detail=json.dumps({"alert": "landed:2", "kind": "landed_away", "uid": 2, "note": None}))
    # measure-15: one acknowledged with a note typed is an explicit decision to leave it: answered
    log.alert(200, "raised", "landed:3", "landed_away", uid="3", decision=True)
    log.add(260, "operator.action", operator="op-1", session=1, action="alert.ack",
            detail=json.dumps({"alert": "landed:3", "kind": "landed_away", "uid": 3, "note": "the crew is on its way"}))
    m = compute(log.write(tmp_path / "r", run={"end_s": 3600.0}), write=False)
    imp = m["important"]
    d = imp["by_class"]["decision_alert"]
    assert d["recall_seen"] == 1.0 and "alert.ack" in imp["looked_from"]
    assert d["recall"] == 0.5 and d["answered_how"] == {"ack_with_note": 1}
