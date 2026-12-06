"""measure-15 (METRICS.md): what the second audit of the officer chain and the money found: the
capacity a stand-down held, the place a vehicle came down, the margins flown thin, and a boat
aground."""

import json
import math

import pytest

from eval.measure import compute

from .logkit import FAR, MARINA, Log


def test_a_parcel_that_waited_for_a_vehicle_a_stand_down_held_is_charged_to_it_at_the_real_rate(tmp_path):
    log = Log()
    log.run_event()
    # a motor loss drawn at 600 times its rate brings 13 down; the person stands down its batch from
    # its card, holding 2 and 3 at hub-marina until their inspection releases them at 1,500 s
    log.de(100, "disruption", uid="13", detail="motor loss", id="motor-loss", type="motor_loss", source="drawn",
           phase="strike", hazard={"per": "flight_hour", "rate": 0.00017, "compress": 600.0})
    log.alert(101, "raised", "down:13", "vehicle_down", uid="13", decision=True)
    log.add(150, "play.adopted", play={"id": 1, "kind": "stand_down", "hub": "hub-marina", "by": "op-1",
                                       "uids": ["2", "3"], "scope": "batch A-1"}, session=1)
    log.add(150, "operator.action", operator="op-1", session=1, action="alert.stand_down_batch",
            detail=json.dumps({"alert": "down:13", "kind": "vehicle_down", "control": "stand_down_batch",
                               "did": {"play": 1}}))
    for uid in ("2", "3"):
        log.de(150, "inspection", uid=uid, detail="inspected", phase="started", play=1, hub="hub-marina", inspect_s=900)
        log.add(1500, "play.released", play=1, uid=uid, why="inspected by the hub's crew")
    log.add(1500, "play.ended", play=1, why="every vehicle of it inspected (or down)")
    # a parcel of hub-marina waits for a vehicle from 150 s to 1,400 s, then is delivered late; one
    # of another hub waits as long and is the capacity's
    log.job(150, "p-1", price=10.0, due_in_s=600.0, cls="urgent")
    log.job(150, "p-2", price=10.0, due_in_s=600.0, cls="urgent", frm="hub-pier")
    for pid, uid in (("p-1", "2"), ("p-2", "4")):
        log.loaded(1400, pid, uid=uid)
        log.delivered(1700, pid, uid=uid)
    m = compute(log.write(tmp_path / "r", run={"end_s": 3600.0, "duration_s": 3600.0}), write=False)
    sf = m["shortfall"]
    by = {x["parcel"]: x for x in sf["parcels"]}
    assert by["p-1"]["cause"] == "stand_down" and "play 1" in by["p-1"]["detail"]
    assert by["p-2"]["cause"] == "capacity", "its hub's vehicles were never held"
    (s,) = sf["stand_downs"]["stand_downs"]
    assert s["charged_usd"] == pytest.approx(by["p-1"]["lost"], abs=0.01) and s["answered"]["compress"] == 600.0
    # the value it lost is added back to the real rate, as its inspections are charged
    rows = [r for r in m["risk"]["compression_adjustment"]["rows"] if r["cause"] == "stand_down"]
    assert rows and rows[0]["play"] == "1"
    assert rows[0]["added_back_usd"] == pytest.approx((s["charged_usd"] + s["penalties_usd"]) * (1 - 1 / 600.0), abs=0.01)
    assert sf["check"]["difference_usd"] == pytest.approx(0.0, abs=1e-6), "the causes still sum to the shortfall"


def test_off_a_hub_is_the_bridges_landing_zone_at_the_worlds_place(tmp_path):
    from eval.measure.scenario import hub_at

    hub = {"id": "hub-x", "lat": 37.80, "lon": -122.40, "radius_m": 60.0}
    east = lambda lat, lon, m_: (lat, lon + m_ / (111320.0 * 0.7902))  # noqa: E731
    # the landing zone is radius + 30 m (90 m here), the bridge's bound from rules 30
    assert hub_at(*east(37.80, -122.40, 85.0), [hub]) == "hub-x"
    assert hub_at(*east(37.80, -122.40, 95.0), [hub]) is None
    log = Log()
    log.run_event()
    # failsafe landings: 2 140 m from hub-marina (radius 120 m: inside its landing zone, 150 m); 3
    # far off; 4 140 m from it too, but the bridge, its fix degraded, believed it away and raised
    # landed_away; 5 with no place from the world, the bridge's down record saying it is on a hub
    for t, u in ((300, "2"), (400, "3"), (500, "4"), (600, "5")):
        lat, lon = FAR if u == "3" else east(*MARINA, 140.0)
        place = {} if u == "5" else {"lat": lat, "lon": lon}
        log.de(t, "disruption", uid=u, detail="pack", id=f"f-{u}", type="battery_failsafe", source="placed",
               phase="down", down={"how": "forced_landing", "by": "battery_failsafe"}, **place)
    for t, u in ((410, "3"), (510, "4")):
        log.alert(t, "raised", f"landed:{u}", "landed_away", uid=u)
    log.de(600, "down", uid="5", detail="came down", how="landed by its battery failsafe", off_hub=False)
    d = log.write(tmp_path / "r", run={"end_s": 3600.0, "duration_s": 3600.0})
    m = compute(d, write=False)
    h = m["harm"]
    at_hub = {x["uid"]: x for x in h["landed_at_hub"]["vehicles"]}
    assert set(at_hub) == {"2", "4", "5"}
    assert at_hub["2"]["off_hub_from"] == "the measures' definition at the world's place"
    assert at_hub["5"]["off_hub_from"] == "the bridge's down record (off_hub)"
    assert h["landed_away"]["count"] == 1 and h["landed_away"]["vehicles"][0]["uid"] == "3"
    assert h["landed_at_hub"]["bridge_disagrees"] == 1, "4: the bridge believed it away"
    assert m["cost"]["losses"]["by_outcome"]["landed_at_hub"]["total_usd"] == 0.0


def test_a_hubs_own_ground_is_controlled_and_a_pause_hangs_on_how_bad_the_event_was():
    from eval.measure.cost import load_costs
    from eval.measure.risk import Places, harm_per_strike, pause_probability, realised

    costs = load_costs()[0]
    hub = {"id": "hub-x", "lat": 37.80, "lon": -122.40, "radius_m": 60.0}
    where = Places({"hubs": [hub], "zones": []}, 60.0, None)
    assert where.of(37.80, -122.40) == "controlled"
    assert where.of(37.80, -122.40 + 90.0 / 87964.0) == "near", "beyond the pad, within 60 m of it"
    assert harm_per_strike(costs, "fall", "controlled") == 0.0
    # a fall near people: about half; a canopy: about a tenth; each with its range
    fall = {lv: pause_probability(costs, "fall", "near", lv) for lv in ("low", "central", "high")}
    canopy = {lv: pause_probability(costs, "canopy", "near", lv) for lv in ("low", "central", "high")}
    assert fall["low"] < fall["central"] < fall["high"] and fall["central"] == pytest.approx(0.507, abs=0.005)
    assert canopy["central"] == pytest.approx(0.111, abs=0.005) and canopy["high"] < fall["low"] + 0.1
    assert pause_probability(costs, "fall", "controlled") == 0.0
    # the bridge's over_people on a hub's pad is controlled ground: no harm, no pause
    losses = {"events": [{"uid": "3", "outcome": "written_off", "total_usd": 100.0, "at": [37.80, -122.40],
                          "over_people": True, "hazard": {"id": "f", "type": "motor_loss"}, "compress": 1.0}]}
    r = realised(losses, costs, where, set(), 100.0, None)
    assert r["events"][0]["place"] == "controlled" and r["third_party_usd"] == 0.0 and r["pause_usd"] == 0.0


def test_margins_flown_thin_are_priced_as_the_loss_they_risked():
    from eval.measure.cost import load_costs
    from eval.measure.risk import Places, airframe_per_strike, harm_per_strike, near_misses

    costs = load_costs()[0]
    where = Places({"hubs": [], "zones": []}, 60.0, None)
    city = [37.79, -122.42]
    tr = {"available": True,
          "contact_proxy": [{"t": 100.0, "uids": ["2", "3"], "at": city, "platforms": ["delivery_drone"] * 2,
                             "h_m": 4.0, "v_m": 3.0, "closest_h_m": 3.0, "closest_v_m": 1.0}],
          # one loss of separation that became the contact (priced as it), one that did not, its
          # closest approach between samples 10 m across and 2 m up and down; one a wide pass
          "separation_below_minimum": [{"t": 90.0, "uids": ["2", "3"], "at": city, "h_m": 40.0, "v_m": 5.0},
                                       {"t": 500.0, "uids": ["4", "5"], "at": city, "h_m": 40.0, "v_m": 10.0,
                                        "closest_h_m": 10.0, "closest_v_m": 2.0},
                                       {"t": 900.0, "uids": ["6", "7"], "at": city, "h_m": 45.8, "v_m": 20.7,
                                        "closest_h_m": 45.8, "closest_v_m": 20.7}],
          # a breach flown in the air; one on the ground; one whose vehicle then came down (its down is priced)
          "reserve_breached": [{"t": 50.0, "uid": "6", "airborne": True, "at": city, "platform": "delivery_drone",
                                "min_air_pct": 10.0, "min_air_at": city},
                               {"t": 60.0, "uid": "7", "airborne": False, "at": city},
                               {"t": 70.0, "uid": "8", "airborne": True, "at": city, "min_air_pct": 3.0}],
          "down": [{"uid": "8", "t": 400.0}]}
    nm = near_misses(tr, costs, where, 100.0)
    fall = airframe_per_strike(costs, "delivery_drone", "fall") + harm_per_strike(costs, "fall", "city")
    k = nm["by_kind"]
    # measure-16: the chance a navigation error (sigma 4 m across, 3 m up and down) closes the
    # closest approach to a touch (1.2 m across, 0.5 m up and down)
    assert k["contact"]["events"] == 1 and k["contact"]["rows"][0]["probability"] == pytest.approx(0.00426, abs=0.0001)
    assert k["contact"]["usd"] == pytest.approx(0.00426 * 2 * fall, rel=0.02)
    assert k["separation"]["events"] == 2 and k["separation"]["not_priced_here"] == 1
    sep = {r["uids"][0]: r for r in k["separation"]["rows"]}
    assert sep["4"]["probability"] == pytest.approx(0.00021, abs=0.00001)
    assert sep["6"]["usd"] == 0.0, "46 m across and 21 m up and down: nothing"
    assert k["reserve"]["events"] == 1 and k["reserve"]["not_priced_here"] == 2
    # flown down to 10%: the chance a real pack held 10 points less, half-normal with sigma 5: about 0.023
    assert k["reserve"]["rows"][0]["probability"] == pytest.approx(0.0228, abs=0.0005)
    # and it mostly lands where it is (a crew's retrieval), a tenth falling
    crew = 1.25 * costs["hub"]["handler_wage_usd_per_h"] * costs["operator"]["loaded_factor"]
    assert k["reserve"]["usd"] == pytest.approx(0.02275 * (0.1 * fall + 0.9 * crew), rel=0.02)
    # a pack weakened by a hazard drawn 130 times its rate: at the real rate
    weak = near_misses(tr, costs, where, 100.0, {"6": [(10.0, 130.0)]})
    assert weak["by_kind"]["reserve"]["usd"] == pytest.approx(k["reserve"]["usd"] / 130.0, rel=0.02)
    assert k["reserve"]["usd_range"]["low"] < k["reserve"]["usd"] < k["reserve"]["usd_range"]["high"]
    assert nm["usd"] == pytest.approx(sum(x["usd"] for x in k.values()), abs=0.05)


def test_a_grounding_is_priced_by_the_tow_it_needed_the_hours_aground_and_the_parcel_aboard(tmp_path):
    from eval.measure.cost import aground_charge, load_costs
    from eval.measure.model import build
    from eval.measure.logs import read_run_dir

    log = Log()
    log.run_event()
    log.job(10, "p-1", price=10.0)
    log.loaded(100, "p-1", uid="5")
    d = log.write(tmp_path / "r", run={"end_s": 3600.0, "duration_s": 3600.0})
    m = build(read_run_dir(d))
    c = load_costs()[0]
    plat = c["platform"]
    # floated off on its own after 20 minutes, a parcel aboard: no tow, the hull's 1% + 1%/h, the goods
    a = aground_charge({"uid": "5", "t": 200.0, "until": 1400.0, "platform": "delivery_boat"}, m, c, plat)
    assert a["tow"] == "none" and a["parcels_aboard"] == ["p-1"]
    assert a["hull_usd"] == pytest.approx(60000 * (0.01 + 0.01 * 1200 / 3600), abs=0.01)
    assert a["goods_usd"] == pytest.approx(min(100.0, 42.96 * 1.0) * 0.1, abs=0.01)
    # still aground at the end: a soft tow
    b = aground_charge({"uid": "6", "t": 3000.0, "until": None, "platform": "delivery_boat"}, m, c, plat)
    assert b["tow"] == "soft" and b["tow_usd"] == 750.0 and b["still_aground_at_end"]


def test_compare_splits_the_priced_harm_into_what_every_arm_bore_and_its_own():
    from eval.measure.compare import HARM_LINES, harm_split

    def run(arm, seed, harm):
        lines = {k: 0.0 for k in HARM_LINES}
        lines["third_party_harm"] = harm
        return (None, {"header": {"scenario": "wind-event", "seed": seed, "scale": 1.0, "arm": arm},
                       "risk": {"bottom_line": {"lines_usd": lines}}})
    ms = [run("careful", 21, -9000.0), run("silent", 21, -10000.0), run("careful", 22, -500.0)]
    harm_split(ms)
    a, b, c = (m for _, m in ms)
    assert a["harm_split"]["same_usd"] == -9000.0 and a["harm_split"]["differs_usd"] == 0.0
    assert b["harm_split"]["same_usd"] == -9000.0 and b["harm_split"]["differs_usd"] == -1000.0
    assert "harm_split" not in c, "one run of its seed: no split"


def test_the_closest_approach_is_found_between_samples():
    # measure-16: two aircraft 200 m apart head-on at one sample, past each other at the next (20 s
    # later), 10 m to one side and 3 m apart in height: they came within 10 m and 3 m between
    from eval.measure.harm import closest_approach

    lat = 37.80
    dlon = 100.0 / (111320.0 * math.cos(math.radians(lat)))
    dlat = 10.0 / 110540.0
    a0, b0 = (lat, -122.40 - dlon, 50.0), (lat + dlat, -122.40 + dlon, 53.0)
    a1, b1 = (lat, -122.40 + dlon, 50.0), (lat + dlat, -122.40 - dlon, 53.0)
    h, v = closest_approach(a0, b0, a1, b1)
    assert h == pytest.approx(10.0, abs=0.1) and v == pytest.approx(3.0, abs=0.01)
