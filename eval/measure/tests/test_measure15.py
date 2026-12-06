"""measure-15 (METRICS.md): what the second audit of the officer chain and the money found: the
capacity a stand-down held, the place a vehicle came down, the margins flown thin, and a boat
aground."""

import json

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
