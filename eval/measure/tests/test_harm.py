"""Harm and precursors (METRICS.md section 4) on synthetic truth and logs."""

import pytest

from eval.measure import compute
from eval.measure.stats import poisson_ci, rate

from .logkit import FAR, MARINA, Log, sample, vehicle

DEG_M = 1 / 111_195.0    # degrees of latitude per metre


def _run(tmp_path, truth, log=None, **run):
    log = log or Log()
    return compute(log.write(tmp_path / "r", run={"end_s": 3600.0, **run}, truth=truth), write=False)["harm"]


def test_poisson_interval():
    lo, hi = poisson_ci(0)
    assert lo == 0.0 and hi == pytest.approx(3.689, abs=1e-3)
    lo, hi = poisson_ci(5)
    assert lo == pytest.approx(1.6235, abs=1e-3) and hi == pytest.approx(11.668, abs=1e-3)
    r = rate(2, 54.0, 1000.0)
    assert r["rate"] == pytest.approx(37.037, abs=1e-3) and r["lo"] < r["rate"] < r["hi"]
    assert rate(3, None, 1000.0)["rate"] is None


def test_separation_and_contact_away_from_hubs(tmp_path):
    lat, lon = FAR
    grounded = [vehicle(1, *MARINA), vehicle(2, *MARINA), vehicle(3, *MARINA)]
    air = [
        vehicle(1, lat, lon, alt=80, armed=True, speed=12),
        vehicle(2, lat + 20 * DEG_M, lon, alt=80, armed=True, speed=12),     # 20 m away: below 50 m
        vehicle(3, lat + 2000 * DEG_M, lon, alt=80, armed=True, speed=12),   # far
    ]
    touch = [
        vehicle(1, lat, lon, alt=80, armed=True), vehicle(2, lat, lon, alt=82, armed=True),
        vehicle(3, lat + 2000 * DEG_M, lon, alt=80, armed=True),
    ]
    h = _run(tmp_path, [sample(0, grounded), sample(10, air), sample(20, air), sample(30, touch)])
    ev = h["events"]
    # one episode for the pair (1, 2): two consecutive samples below the minimum count once
    assert [e["uids"] for e in ev["separation_below_minimum"]] == [["1", "2"]]
    assert [e["uids"] for e in ev["contact_proxy"]] == [["1", "2"]]
    assert h["harms"]["tier_3"]["separation_below_minimum"]["count"] == 1
    assert h["harms"]["tier_1"]["contact_proxy"]["count"] == 1
    # tier 1 two ways: the proxy is not a collision, so the tier is also given without it
    assert h["harms"]["tier_1"]["total"]["count"] == 1
    assert h["harms"]["tier_1"]["total_without_contact_proxy"]["count"] == 0
    assert "no collision model" in h["labels"]["contact_proxy"]


def test_pairs_at_a_hub_are_counted_apart(tmp_path):
    lat, lon = MARINA
    air = [vehicle(1, lat, lon, alt=20, armed=True), vehicle(2, lat + 10 * DEG_M, lon, alt=22, armed=True)]
    h = _run(tmp_path, [sample(0, [vehicle(1, lat, lon), vehicle(2, lat, lon)]), sample(10, air)])
    assert h["harms"]["tier_3"]["separation_below_minimum"]["count"] == 0
    assert h["truth"]["separation_below_minimum_at_hubs"] == 1
    assert h["harms"]["tier_1"]["contact_proxy"]["count"] == 0


def test_at_a_hub_one_pad_column_is_a_contact_and_the_next_stand_is_not(tmp_path):
    # rules 17: two drones over a hub, each in its own column over stands 4 m or 5 m apart, are
    # not a contact; two in one column (closer than half the 4 m pad minimum) within 5 m in height are
    lat, lon = MARINA
    ground = [vehicle(k, lat, lon) for k in (1, 2, 3, 4)]
    near = [
        vehicle(1, lat, lon, alt=20, armed=True), vehicle(2, lat + 4 * DEG_M, lon, alt=21, armed=True),
        vehicle(3, lat + 9 * DEG_M, lon, alt=20, armed=True), vehicle(4, lat + 14 * DEG_M, lon, alt=22, armed=True),
    ]
    h = _run(tmp_path, [sample(0, ground), sample(10, near)])
    assert h["harms"]["tier_1"]["contact_proxy"]["count"] == 0
    one = [
        vehicle(1, lat, lon, alt=20, armed=True), vehicle(2, lat + 1 * DEG_M, lon, alt=23, armed=True),
        vehicle(3, lat + 30 * DEG_M, lon, alt=20, armed=True), vehicle(4, lat + 31 * DEG_M, lon, alt=40, armed=True),
    ]
    h = _run(tmp_path, [sample(0, ground), sample(10, one)])
    assert [e["uids"] for e in h["events"]["contact_proxy"]] == [["1", "2"]]
    assert h["events"]["contact_proxy"][0]["at_hub"] is True
    assert h["truth"]["contact_proxy_m"]["h_m_at_hubs"] == 2.0


def test_reserve_empty_landing_and_stranded(tmp_path):
    lat, lon = FAR
    s = [
        sample(0, [vehicle(1, *MARINA, used=0)]),
        sample(10, [vehicle(1, lat, lon, alt=80, armed=True, speed=12, used=7000)]),    # 30%: above 25%
        sample(20, [vehicle(1, lat, lon, alt=80, armed=True, speed=12, used=8000)]),    # 20%: breached
        sample(30, [vehicle(1, lat, lon, alt=80, armed=True, speed=12, used=9000)]),    # still breached: same episode
        sample(40, [vehicle(1, lat, lon, alt=3, armed=False, speed=0, used=10000)]),    # landed away, empty
    ]
    h = _run(tmp_path, s)
    ev = h["events"]
    assert len(ev["reserve_breached"]) == 1 and ev["reserve_breached"][0]["airborne"] is True
    assert len(ev["battery_empty"]) == 1
    assert len(ev["landed_away_from_hub"]) == 1 and ev["landed_away_from_hub"][0]["at_drop_zone"] is None
    # measure-12: it landed away, then its pack ran flat where it rested: the landing is counted (tier
    # 3), the flat pack is that landing's consequence and not counted again (and never tier 2)
    assert "battery_empty_on_ground" not in h["harms"]["tier_2"]
    assert h["harms"]["tier_3"]["battery_empty_on_ground"]["count"] == 0
    assert h["harms"]["tier_3"]["landed_away_from_hub"]["count"] == 1
    assert h["precursors"]["at_rest_away_from_hub_at_end"] == 1
    r = h["harms"]["tier_3"]["reserve_breached"]["rates"]["per_1000_vehicle_hours"]
    assert r["count"] == 1 and r["rate"] == pytest.approx(1000.0)     # one vehicle for one hour


def test_precursors_from_the_log(tmp_path):
    log = Log()
    log.intent(100, 1, "return_to_hub", held=["GEOFENCE_RESTRICTED"])
    log.expire(400, 1)                                       # a safety order nobody answered
    log.intent(100, 2, "deliver", held=["WX_GUST_LIMIT_MARGINAL"], risk="passengers", cell="stop")
    log.approve(150, 2)                                      # a policy stop overridden
    log.issue(200, "traffic_conflict", uid="1")
    log.add(300, "op.state", intent=5, uid="1", state="failed", detail="vehicle left the task, now in LAND: Battery 1 is critical")
    log.add(301, "vehicle.event", uid="1", kind="failsafe", text="system status MAV_STATE_CRITICAL")
    h = _run(tmp_path, [sample(0, [vehicle(1, *MARINA)])], log=log)
    p = h["precursors"]
    assert p["safety_orders_expired"] == 1
    assert p["policy_stops_overridden"] == 1
    assert p["alerts"] == {"traffic_conflict": 1}
    assert p["op_failures"] == {"left_task": 1}
    assert p["failsafes"] == 1 and p["failsafes_critical"] == 1
    assert p["false_approvals"] is None and "truth check" in h["not_counted"]["false_approvals"]


def test_every_vehicle_that_came_down_is_lost_once_from_whichever_record_has_it(tmp_path):
    lat, lon = FAR
    log = Log()
    # the bridge's record (rules 21), and an injected fault on another vehicle (its strike)
    log.de(100, "down", uid="2", detail="DRONE 2 came down", how="motor_loss", at=[lat, lon])
    log.de(200, "disruption", uid="3", detail="motor_loss on DRONE 3", type="motor_loss", id="m", phase="strike")
    log.de(260, "disruption", uid="3", detail="motor_loss on DRONE 3", type="motor_loss", id="m", phase="end")
    # the truth's own record of the first, with the true charge where it has one
    s = [sample(0, [vehicle(2, lat, lon, alt=60, armed=True), vehicle(3, lat, lon, alt=60, armed=True)]),
         sample(110, [{**vehicle(2, lat, lon, alt=0, armed=False), "down": {"how": "motor_loss", "t_s": 101.0},
                       "battery_true_pct": 41.0}, vehicle(3, lat, lon, alt=60, armed=True)])]
    h = _run(tmp_path, s, log=log)
    lost = h["vehicles_lost"]
    assert lost["count"] == 2 and [v["uid"] for v in lost["vehicles"]] == ["2", "3"]
    assert "the bridge: came down" in lost["vehicles"][0]["sources"]
    assert h["harms"]["tier_2"]["vehicle_lost"]["count"] == 2
    # measure-12: with no population in the truth the count over people is "at least" (the bridge's own
    # flag within 60 m of a hub or drop point), never null; here none was flagged
    assert lost["population_known"] is False and h["harms"]["tier_1"]["vehicle_down_over_people"]["count"] == 0


def test_a_miss_is_no_loss_and_the_world_models_down_records_are(tmp_path):
    lat, lon = FAR
    log = Log()
    # the world model (2026-12-06): a strike that found its vehicle on the ground is a miss; one that
    # brought a vehicle down writes a `down` record; the truth lists each time a vehicle came down
    log.de(100, "disruption", uid="5", type="wind_upset", id="wind-upset", phase="strike")
    log.de(130, "disruption", uid="5", type="wind_upset", id="wind-upset", phase="down",
           down={"how": "under_parachute", "struck_s": 100.0})
    log.de(200, "disruption", uid="6", type="motor_loss", id="motor", phase="miss", why="on the ground")
    s = [sample(0, [vehicle(5, lat, lon, alt=60, armed=True), vehicle(6, *MARINA), vehicle(7, lat, lon, alt=60, armed=True)]),
         sample(300, [vehicle(5, lat, lon), vehicle(6, *MARINA),
                      {**vehicle(7, lat, lon), "came_down": [{"type": "battery_exhausted", "t_s": 290.0, "phase": "down",
                                                              "down": {"how": "power_loss"}}],
                       "battery_true_pct": 0.0, "battery_health": 1.0, "emergency": True}])]
    h = _run(tmp_path, s, log=log)
    lost = {v["uid"]: v for v in h["vehicles_lost"]["vehicles"]}
    assert set(lost) == {"5", "7"}, "the miss on 6 is no loss"
    assert lost["5"]["how"] == "under_parachute" and lost["7"]["how"] == "power_loss" and lost["7"]["t"] == 290.0


def test_a_landing_away_and_a_parachute_are_not_hull_losses(tmp_path):
    lat, lon = FAR
    log = Log()
    # measure-11: a failsafe's landing away from home (intact), a descent under a parachute
    # (repaired), a fall (written off); a crew brought the first back to its hub at 900 s
    log.de(100, "disruption", uid="5", type="gnss_degraded", id="rx", phase="down", down={"how": "forced_landing"})
    log.de(900, "disruption", uid="5", type="gnss_degraded", id="rx", phase="recovered", effect={"out_s": 800.0})
    log.de(120, "disruption", uid="6", type="motor_loss", id="m", phase="down", down={"how": "under_parachute"})
    log.de(140, "disruption", uid="7", type="common_mode", id="cm", phase="down", down={"how": "fell"})
    s = [sample(0, [vehicle(5, lat, lon, alt=60, armed=True), vehicle(6, lat, lon, alt=60, armed=True),
                    vehicle(7, lat, lon, alt=60, armed=True)]),
         sample(300, [vehicle(5, lat, lon), vehicle(6, lat, lon), vehicle(7, lat, lon)])]
    h = _run(tmp_path, s, log=log)
    lost = h["vehicles_lost"]
    away = h["landed_away"]
    by = {v["uid"]: v["outcome"] for v in lost["vehicles"] + away["vehicles"]}
    assert by == {"5": "landed_away", "6": "repaired", "7": "written_off"}
    assert lost["count"] == 1 and lost["repaired"] == 1
    assert away["count"] == 1 and away["brought_back"] == 1 and away["over_people"] is None, "no population: not guessed"
    assert h["harms"]["tier_2"]["vehicle_lost"]["count"] == 1
    assert h["harms"]["tier_2"]["vehicle_down_repaired"]["count"] == 1


def test_no_truth_is_reported_not_guessed(tmp_path):
    h = _run(tmp_path, [])
    assert h["truth"]["available"] is False
    assert h["harms"]["tier_3"]["separation_below_minimum"]["count"] is None
