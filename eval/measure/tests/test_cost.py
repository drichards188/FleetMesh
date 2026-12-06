"""Operating cost (METRICS.md section 8) and vehicle activity on a synthetic run, against a cost
list written for the test."""

import pytest

from eval.measure import compute

from .logkit import FAR, Log, sample, vehicle

DEG_M = 1 / 111_195.0

COSTS = """
version = "test-1"
[operator]
wage_usd_per_h = 30.0
loaded_factor = 1.5
[energy]
electricity_usd_per_kwh = 0.20
[hub]
handling_min_per_load = 2.0
handler_wage_usd_per_h = 30.0
[platform.delivery_drone]
capital_usd = 3600
service_life_h = 3600
maintenance_usd_per_active_h = 10.0
energy_kwh_per_active_h = 2.0
[platform.delivery_car]
capital_usd = 7200
service_life_h = 3600
maintenance_usd_per_active_h = 4.0
energy_kwh_per_km = 0.5
"""


def _truth(car_platform="delivery_car"):
    lat, lon = FAR
    north = lambda m: lat + m * DEG_M  # noqa: E731
    car = dict(platform=car_platform, callsign="CAR 1")
    return [
        sample(0, [vehicle(1, lat, lon, platform="delivery_drone", in_air=False),
                   vehicle(2, lat, lon, speed=0.0, **car)]),
        # half an hour later the drone is airborne 1 km north, the car moving 2 km north
        sample(1800, [vehicle(1, north(1000), lon, alt=80, armed=True, platform="delivery_drone", in_air=True),
                      vehicle(2, north(2000), lon, speed=5.0, **car)]),
        sample(3600, [vehicle(1, north(1000), lon, platform="delivery_drone", in_air=False),
                      vehicle(2, north(2000), lon, speed=0.0, **car)]),
    ]


def _run(tmp_path, operators=1, car_platform="delivery_car", costs=COSTS, name="r"):
    log = Log()
    log.run_event()
    for pid, price, iid in (("p-1", 10.0, 1), ("p-2", 6.0, 2)):
        log.job(0, pid, price=price)
        log.intent(5, iid, "deliver", parcel=pid)
        log.loaded(10, pid, uid=str(iid))
        log.done(600, iid)
        log.delivered(600, pid, uid=str(iid))
    cf = tmp_path / f"{name}-costs.toml"
    if costs is not None:
        cf.write_text(costs)
    d = log.write(tmp_path / name, run={"end_s": 3600.0, "operators": operators}, truth=_truth(car_platform))
    return compute(d, write=False, costs_path=cf)


def test_cost_by_component_by_hand(tmp_path):
    m = _run(tmp_path)
    c = m["cost"]
    act = c["activity"]["by_platform"]
    assert act["delivery_drone"]["active_h"] == pytest.approx(0.5)
    assert act["delivery_drone"]["distance_km"] == pytest.approx(1.0, abs=1e-3)
    assert act["delivery_car"]["active_h"] == pytest.approx(0.5)
    assert act["delivery_car"]["distance_km"] == pytest.approx(2.0, abs=1e-3)
    comp = c["components_usd"]
    assert comp["operator"] == pytest.approx(45.0)            # 1 h x $30 x 1.5
    assert comp["vehicle_capital"] == pytest.approx(3.0)      # drone 1 h x $1, car 1 h x $2
    assert comp["vehicle_maintenance"] == pytest.approx(7.0)  # 0.5 h x $10 + 0.5 h x $4
    assert comp["energy"] == pytest.approx(0.4, abs=1e-3)     # (0.5 h x 2 kWh + 2 km x 0.5 kWh) x $0.20
    assert comp["hub_handling"] == pytest.approx(3.0)         # 2 loads x 2 min at $45 an hour
    assert c["total_usd"] == pytest.approx(58.4, abs=0.01)
    assert c["deliveries"] == 2 and c["loads"] == 2
    assert c["cost_per_delivery_usd"] == pytest.approx(29.2, abs=1e-3)
    assert c["operator_cost_per_delivery_usd"] == pytest.approx(22.5)
    assert c["operator_share_of_cost"] == pytest.approx(45 / 58.4, abs=1e-4)
    assert c["margin_usd"] == pytest.approx(16 - 58.4, abs=0.01)
    assert c["margin_per_operator_hour_usd"] == pytest.approx(-42.4, abs=0.01)
    # measure-12: an hour of orders is the denominator for the run (its orders ran the whole hour)
    assert c["margin_per_order_hour_usd"] == pytest.approx(-42.4, abs=0.01)
    assert c["paid_operator_hours"] == pytest.approx(1.0) and c["order_hours"] == pytest.approx(1.0)
    h = m["header"]
    assert h["cost_list"]["version"] == "test-1" and len(h["cost_list"]["sha256"]) == 64
    assert h["cost_list_note"] is None


def test_nobody_on_duty_is_still_paid(tmp_path):
    # measure-12: the rostered operator is paid in every arm, the silent one too, so an arm that
    # answers nothing does not save the wage it would have paid (economic audit finding 8)
    c = _run(tmp_path, operators=0)["cost"]
    assert c["components_usd"]["operator"] == pytest.approx(45.0)
    assert c["rostered_operators"] == 1
    assert c["margin_per_operator_hour_usd"] == pytest.approx(16 - 58.4, abs=0.01)
    assert c["margin_per_order_hour_usd"] == pytest.approx(16 - 58.4, abs=0.01)


def test_a_platform_without_costs_leaves_the_total_null(tmp_path):
    c = _run(tmp_path, car_platform="semi")["cost"]
    assert c["components_usd"]["vehicle_capital"] is None and c["total_usd"] is None
    assert c["cost_per_delivery_usd"] is None and c["margin_usd"] is None
    assert "semi" in c["null_reasons"]["platform:semi"]
    assert c["components_usd"]["operator"] == pytest.approx(45.0)    # what is known is still given


def test_no_cost_list(tmp_path):
    m = _run(tmp_path, costs=None)
    assert m["cost"]["available"] is False and "no cost list" in m["cost"]["reason"]
    assert "no cost list" in m["header"]["cost_list_note"]


def test_the_repo_cost_list_parses():
    from eval.measure.cost import load_costs
    costs, sha, why = load_costs()
    assert why is None and len(sha) == 64 and costs["version"]
    for plat in ("delivery_drone", "delivery_car", "delivery_boat", "delivery_plane"):
        p = costs["platform"][plat]
        assert p["capital_usd"] > 0 and p["service_life_h"] > 0 and p["maintenance_usd_per_active_h"] >= 0
        assert p.get("energy_kwh_per_active_h", 0) > 0 or p.get("energy_kwh_per_km", 0) > 0


def test_a_vehicle_lost_in_the_air_is_charged_and_its_hours_out_counted(tmp_path):
    costs = COSTS + "[loss]\nrecovery_h = 24.0\nretrieval_h = 2.0\n"
    log = Log()
    log.run_event()
    for pid, iid, t in (("p-1", 1, 600), ("p-2", 2, 1200)):
        log.job(0, pid, price=10.0, due_in_s=3600)
        log.intent(5, iid, "deliver", parcel=pid)
        log.loaded(10, pid, uid="1")
        log.done(t, iid)
        log.delivered(t, pid, uid="1")
    lat, lon = FAR
    truth = [sample(0, [vehicle(1, lat, lon, platform="delivery_drone", in_air=False)]),
             sample(1700, [vehicle(1, lat, lon, alt=60, armed=True, platform="delivery_drone", in_air=True, used=9000)]),
             # the battery runs empty in the air at 1800 s: lost for the rest of the run
             sample(1800, [vehicle(1, lat, lon, alt=40, armed=True, platform="delivery_drone", in_air=True, used=10000)]),
             sample(3600, [vehicle(1, lat, lon, platform="delivery_drone", in_air=False, used=10000)])]
    cf = tmp_path / "costs.toml"
    cf.write_text(costs)
    d = log.write(tmp_path / "r", run={"end_s": 3600.0, "operators": 1}, truth=truth)
    c = compute(d, write=False, costs_path=cf)["cost"]
    loss = c["losses"]
    assert loss["vehicles_lost"] == 1
    (e,) = loss["events"]
    assert e["hours_out"] == pytest.approx(0.5) and e["deliveries_before"] == 2
    assert e["deliveries_forgone_at_its_pace"] == pytest.approx(2.0)     # 4 an hour for half an hour
    assert e["value_forgone_usd"] == pytest.approx(20.0)
    assert loss["replacement_usd"] == pytest.approx(3600.0)
    assert loss["retrieval_usd"] == pytest.approx(2 * 30.0 * 1.5)
    assert c["net_margin_after_losses_usd"] == pytest.approx(c["net_margin_usd"] - 3690.0, abs=0.01)
