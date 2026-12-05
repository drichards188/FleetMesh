"""The hub section (METRICS.md section 4.4) on synthetic truth and logs: launches and their gaps,
rules 17's arrival holds and their energy, and the waits in the air any rules version shows."""

import pytest

from eval.measure import compute

from .logkit import FAR, MARINA, Log, sample, vehicle

DEG_M = 1 / 111_195.0


def _run(tmp_path, truth, log, **run):
    return compute(log.write(tmp_path / "r", run={"end_s": 3600.0, **run}, truth=truth), write=False)["hub"]


def test_launches_are_timed_at_their_dispatch_and_the_gaps_are_per_hub(tmp_path):
    lat, lon = MARINA
    log = Log()
    log.run_event()
    # 1 and 2 leave hub-marina 13 s apart, inside one sample interval each; 3 takes off far from any hub
    log.intent(12, 1, "deliver", uids=["1"])
    log.intent(25, 2, "deliver", uids=["2"])
    ground = [vehicle(1, lat, lon), vehicle(2, lat + 4 * DEG_M, lon), vehicle(3, *FAR)]
    s1 = [vehicle(1, lat, lon, alt=20, armed=True), vehicle(2, lat + 4 * DEG_M, lon), vehicle(3, *FAR)]
    s2 = [vehicle(1, lat, lon, alt=60, armed=True), vehicle(2, lat + 4 * DEG_M, lon, alt=20, armed=True),
          vehicle(3, FAR[0], FAR[1], alt=20, armed=True)]
    hb = _run(tmp_path, [sample(10, ground), sample(20, s1), sample(30, s2)], log)
    assert hb["available"]
    m = hb["by_hub"]["hub-marina"]
    assert m["launches"] == 2
    assert m["launch_gap_s"] == {"n": 1, "min": 13.0, "median": 13.0}
    assert m["launches_per_hour"] == 2.0
    assert hb["total"]["launches"] == 2
    assert hb["by_hub"]["hub-pier"]["launches"] == 0


def test_holds_are_paired_put_first_and_charged_with_their_energy(tmp_path):
    lat, lon = MARINA
    log = Log(rules_version=17)
    log.run_event()
    log.de(100, "hold", uid="5", detail="5 holds", phase="start", hub="hub-marina", how="at a holding position",
           battery_pct=60.0)
    log.de(130, "hold", uid="5", detail="5 first", phase="priority", hub="hub-marina")
    log.de(190, "hold", uid="5", detail="5 ended", phase="end", hub="hub-marina", held_s=90.0, battery_pct=58.5)
    # one that never ends lasts to the run's end, and is said to be open
    log.de(3500, "hold", uid="6", detail="6 holds", phase="start", hub="hub-pier", how="where it is", battery_pct=40.0)
    truth = [sample(0, [vehicle(5, lat, lon, platform="delivery_drone"), vehicle(6, lat, lon, platform="delivery_drone")])]
    hb = _run(tmp_path, truth, log)
    m = hb["by_hub"]["hub-marina"]
    assert m["holds"] == 1 and m["holds_put_first"] == 1
    assert m["hold_s"] == {"n": 1, "mean": 90.0, "max": 90.0, "total": 90.0}
    assert m["hold_energy"]["battery_pct_points"] == pytest.approx(1.5)
    # sim/costs.toml: a delivery drone draws 1.0 kWh an airborne hour
    assert m["hold_energy"]["kwh"] == pytest.approx(0.025)
    assert m["hold_how"] == {"at a holding position": 1}
    t = hb["total"]
    assert t["holds"] == 2 and t["holds_open_at_end"] == 1
    assert hb["by_hub"]["hub-pier"]["hold_s"]["max"] == 100.0
    assert "sim/costs.toml" in hb["hold_energy_source"]


def test_a_wait_in_the_air_for_the_fleet_lasts_until_its_order_goes(tmp_path):
    lat, lon = FAR
    log = Log()
    log.run_event()
    log.de(50, "wait", uid="7", detail="7 holds where it is", codes=["SEP_HUB_ZONE"], order="return_to_hub", sequenced=True)
    log.de(65, "wait", uid="7", detail="7 still", codes=["SEP_ROUTE_CONFLICT"], order="return_to_hub", sequenced=True)
    log.intent(110, 1, "return_to_hub", uids=["7"])
    # on the ground it is not a wait in the air; nor is a wait on a person's checks
    log.de(60, "wait", uid="8", detail="8 waits at its hub", codes=["SEP_HUB_ZONE"], order="deliver", sequenced=True)
    log.de(60, "wait", uid="9", detail="9 waits", codes=["ENERGY_MARGIN"], order="return_to_hub", sequenced=True)
    truth = [sample(40, [vehicle(7, lat, lon, alt=80, armed=True), vehicle(8, *MARINA),
                         vehicle(9, lat + 0.01, lon, alt=80, armed=True)])]
    hb = _run(tmp_path, truth, log)
    w = hb["air_waits_for_hub"]
    assert (w["n"], w["mean"], w["open_at_end"]) == (1, 60.0, 0)


def test_no_truth_or_no_hubs_is_said(tmp_path):
    log = Log()
    log.run_event()
    hb = _run(tmp_path, [], log)
    assert not hb["available"] and "truth" in hb["reason"]


def test_rules_18_says_where_those_put_first_came_down_their_diverts_and_batteries_emptied(tmp_path):
    lat, lon = MARINA
    pier = (37.8089, -122.41)
    log = Log(rules_version=18)
    log.run_event()
    # 5 goes energy first and comes down at its hub; 6 is diverted to hub-pier and lands there; 7
    # is put first, its return goes, and it comes down away from a hub with its battery empty
    for uid in ("5", "6", "7"):
        log.de(100, "hold", uid=uid, detail=f"{uid} holds", phase="start", hub="hub-marina", how="where it is", battery_pct=30.0)
        log.de(110, "hold", uid=uid, detail=f"{uid} first", phase="priority", hub="hub-marina", energy_first=True)
    log.de(150, "hold", uid="6", detail="6 diverts", phase="divert", hub="hub-marina", to="hub-pier")
    log.de(150, "hold", uid="6", detail="6 ended", phase="end", hub="hub-marina", ended="it diverts to hub-pier")
    log.de(190, "hold", uid="5", detail="5 ended", phase="end", hub="hub-marina", ended="its return goes")
    log.de(200, "hold", uid="7", detail="7 ended", phase="end", hub="hub-marina", ended="its return goes")
    log.de(120, "hold", uid="8", detail="no divert", phase="no_divert", hub="hub-marina")
    log.de(300, "release", detail="released", phase="start", hub="hub-marina", why="its ground stop ended")
    up = dict(alt=60, armed=True, platform="delivery_drone")
    truth = [
        sample(100, [vehicle(5, lat, lon, **up), vehicle(6, lat, lon, **up), vehicle(7, *FAR, **up)]),
        sample(400, [vehicle(5, lat, lon, platform="delivery_drone"), vehicle(6, *pier, platform="delivery_drone"),
                     vehicle(7, *FAR, used=10000.0, platform="delivery_drone")]),
    ]
    hb = _run(tmp_path, truth, log)
    m = hb["by_hub"]["hub-marina"]
    assert (m["holds_put_first"], m["energy_priority_landings"], m["diverts"], m["diverts_landed_at_a_hub"]) == (3, 1, 1, 1)
    assert m["put_first_landed_away"] == 1
    t = hb["total"]
    assert (t["battery_empty_after_hold"], t["no_divert"], t["releases"]) == (1, 1, 1)
