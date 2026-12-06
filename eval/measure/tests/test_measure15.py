"""measure-15 (METRICS.md): what the second audit of the officer chain and the money found: the
capacity a stand-down held, the place a vehicle came down, the margins flown thin, and a boat
aground."""

import json

import pytest

from eval.measure import compute

from .logkit import Log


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
