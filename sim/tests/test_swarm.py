"""Unit tests for the fleet generator (sim/swarm.py): the four delivery platforms and their
passenger variants, the manifest
it writes (with `backup_link`), swarms and starting tasks. No simulator, bridge or network.

    .venv/bin/python -m pytest -q sim/tests
"""

import json
import subprocess
import sys
from pathlib import Path

import pytest

SIM = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SIM))
import swarm  # noqa: E402

DELIVERY = {"delivery_drone", "delivery_car", "delivery_boat", "delivery_plane"}
# the passenger variants on them (docs/design/modes.md section 7.2)
PASSENGER = {"robotaxi", "water_taxi"}
# the other modes' stand-in vehicles (modes.md sections 6 and 7)
ROAD = {"semi", "drayage_truck", "autonomous_truck", "bus"}
WATER = {"container_ship", "ferry"}
AIR = {"freighter", "airliner"}
MANIFEST_KEYS = {"platform", "callsign", "sim", "home", "name", "domain", "link", "backup_link",
                 "space_class", "cruise_alt_m", "min_turn_radius_m"}


@pytest.fixture(scope="module")
def platforms():
    return swarm.load_platforms()


def test_the_catalog_is_the_delivery_platforms_their_passenger_variants_and_the_other_modes(platforms):
    assert set(platforms) == DELIVERY | PASSENGER | ROAD | WATER | AIR
    assert set(swarm.VEHICLES) == {"copter", "ugv", "boat", "plane"}
    sitl = {pid for pid, p in platforms.items() if p["sim"] == "sitl"}
    assert sitl == DELIVERY | PASSENGER, "SITL is for the small autonomous vehicles only"
    assert {platforms[pid]["vehicle"] for pid in sitl} == set(swarm.VEHICLES)


def test_the_other_modes_run_as_stand_ins_with_crew_and_seats(platforms):
    by_domain = {"ground": ROAD, "surface": WATER, "air": AIR}
    for domain, pids in by_domain.items():
        for pid in pids:
            p = platforms[pid]
            assert (p["domain"], p["sim"]) == (domain, "standin"), pid
            assert "vehicle" not in p and p["behavior"] in swarm.STANDIN_FIRMWARE, pid
            assert p["backup_link"] != p["link"], pid
    crew = {pid: p.get("crew", 0) for pid, p in platforms.items()}
    seats = {pid: p.get("seats", 0) for pid, p in platforms.items()}
    # uncrewed: the last mile, the robotaxi and the autonomous truck; crewed: the rest
    assert {pid for pid, n in crew.items() if n == 0} == DELIVERY | PASSENGER | {"autonomous_truck"}
    assert {pid for pid, n in seats.items() if n > 0} == PASSENGER | {"bus", "ferry", "airliner"}
    vehicles = swarm.plan({"unit": [unit(pid) for pid in sorted(ROAD | WATER | AIR)]}, platforms)
    assert all(v["sim"] == "standin" for v in vehicles)
    assert sorted(v["callsign"] for v in vehicles) == [
        "AIRLINER 1", "AUTO TRUCK 1", "BUS 1", "DRAY 1", "FERRY 1", "FREIGHTER 1", "SEMI 1", "SHIP 1"]


def unit(pid, **kw):
    return {"platform": pid, "spawn": [37.8, -122.45, 0, 0], **kw}


def test_every_vehicle_carries_its_backup_link(platforms):
    fleet = {"unit": [unit(p, count=2) for p in sorted(DELIVERY)]}
    vehicles = swarm.plan(fleet, platforms)
    assert len(vehicles) == 8
    for v in vehicles:
        assert MANIFEST_KEYS <= set(v), v
        assert v["backup_link"] == platforms[v["platform"]]["backup_link"]
        assert v["backup_link"] and v["backup_link"] != v["link"]
        assert v["link"] == platforms[v["platform"]]["link"]


def test_a_units_home_hub_is_in_the_manifest_and_only_when_it_names_one(platforms):
    fleet = {"unit": [unit("delivery_drone", count=2, home_hub="hub-marina"), unit("delivery_car")]}
    vehicles = swarm.plan(fleet, platforms)
    assert [v.get("home_hub") for v in vehicles] == ["hub-marina", "hub-marina", None]
    assert "home_hub" not in vehicles[2], "a fleet without home hubs writes the manifest it always did"
    with pytest.raises(SystemExit, match="home_hub is a hub id"):
        swarm.plan({"unit": [unit("delivery_drone", home_hub=3)]}, platforms)


def test_callsigns_number_per_platform(platforms):
    fleet = {"unit": [unit("delivery_drone", count=2), unit("delivery_car"), unit("delivery_drone")]}
    assert [v["callsign"] for v in swarm.plan(fleet, platforms)] == ["DRONE 1", "DRONE 2", "CAR 1", "DRONE 3"]


def test_no_effect_or_other_non_delivery_fields_in_the_manifest(platforms):
    v = swarm.plan({"unit": [unit("delivery_plane")]}, platforms)[0]
    assert not {"armed", "sidc", "short", "role", "space_class_alt"} & set(v)


def test_an_unknown_platform_is_refused(platforms):
    with pytest.raises(SystemExit, match="unknown platform"):
        swarm.plan({"unit": [unit("no_such_platform")]}, platforms)


def test_a_platform_of_another_kind_is_refused(platforms):
    odd = {**platforms, "x": {**platforms["delivery_drone"], "vehicle": "tracker"}}
    with pytest.raises(SystemExit, match="not one of the delivery vehicles"):
        swarm.plan({"unit": [unit("x")]}, odd)


def test_sitl_command_uses_the_vehicles_firmware(platforms):
    class A:
        speedup, bridge_host, keep_eeprom = 1.0, "127.0.0.1", False

    got = {}
    for pid, spec in platforms.items():
        if spec["sim"] != "sitl":
            continue  # the other modes' vehicles have no SITL firmware
        v = swarm.plan({"unit": [unit(pid)]}, platforms)[0]
        v.update(instance=0, sysid=1, port=14560)
        import tempfile

        with tempfile.TemporaryDirectory() as d:
            cmd = swarm.sitl_command(v, spec, A, Path(d))
            got[pid] = Path(cmd[0]).name
    assert got == {"delivery_drone": "arducopter", "delivery_car": "ardurover",
                   "delivery_boat": "ardurover", "delivery_plane": "arduplane",
                   "robotaxi": "ardurover", "water_taxi": "ardurover"}


def test_a_passenger_variant_runs_on_its_cargo_platforms_autopilot(platforms):
    for variant, base in (("robotaxi", "delivery_car"), ("water_taxi", "delivery_boat")):
        for k in ("domain", "vehicle", "behavior", "land_now"):
            assert platforms[variant][k] == platforms[base][k], (variant, k)
    vehicles = swarm.plan({"unit": [unit("robotaxi", count=2), unit("water_taxi")]}, platforms)
    assert [v["callsign"] for v in vehicles] == ["ROBOTAXI 1", "ROBOTAXI 2", "WATER TAXI 1"]


def test_lost_link_timer_comes_from_the_link_profile(platforms):
    links = {"class": {"cellular": {"lost_link_s": 12}, "los": {"lost_link_s": 7}}}
    drone = platforms["delivery_drone"]
    assert swarm.lost_link_params("delivery_drone", drone, "arducopter", links) == {"FS_GCS_TIMEOUT": 12}
    plane = platforms["delivery_plane"]
    assert swarm.lost_link_params("delivery_plane", plane, "arduplane", links) == {"FS_LONG_TIMEOUT": 7}


def test_a_swarm_expands_in_layout_and_names_its_platform(platforms):
    fleet = {"swarm": [{"id": "RING-1", "role": "delivery", "platform": "delivery_drone", "count": 6,
                        "layout": "ring", "center": {"lat": 37.8, "lon": -122.45}, "radius_m": 100}]}
    vehicles = swarm.plan(fleet, platforms)
    assert len(vehicles) == 6 and {v["swarm"] for v in vehicles} == {"RING-1"}
    assert {v["platform"] for v in vehicles} == {"delivery_drone"}


def test_a_swarm_role_outside_the_delivery_set_is_refused():
    with pytest.raises(SystemExit, match="role"):
        swarm.fleet_swarms({"swarm": [{"id": "S", "role": "picket"}]})


def test_a_starting_task_is_routine_only():
    assert swarm.check_start({"task": "hold"}, "u") == {"task": "hold"}
    with pytest.raises(SystemExit, match="orbit, patrol or hold"):
        swarm.check_start({"task": "deliver"}, "u")


def test_a_parcel_aboard_starts_its_drone_in_the_air_on_the_way_to_its_zone(platforms, tmp_path, monkeypatch):
    (tmp_path / "scenario.toml").write_text('name = "t"\n')
    (tmp_path / "dispatch.toml").write_text(
        '[[hub]]\nid = "h"\nlon = -122.45\nlat = 37.80\n'
        '[[dropzone]]\nid = "z"\nlon = -122.44\nlat = 37.81\n'
        '[[parcel]]\nid = "p-1"\nfrom = "h"\nto = "z"\nmass_kg = 1.0\naboard = "DRONE 2"\nprogress = 0.25\n'
        '[[parcel]]\nid = "p-2"\nfrom = "h"\nto = "z"\nmass_kg = 1.0\naboard = "DRONE 9"\n'
        '[[parcel]]\nid = "p-3"\nfrom = "h"\nto = "z"\nmass_kg = 1.0\n')
    aboard = swarm.scenario_aboard(str(tmp_path))
    assert [p["id"] for p, _, _ in aboard] == ["p-1", "p-2"]
    fleet = {"unit": [unit("delivery_drone", count=2, sim="standin", home_hub="h")]}
    vehicles = swarm.place_aboard(swarm.plan(fleet, platforms), platforms, aboard)
    assert "start_at" not in vehicles[0]
    lat, lon, alt, hdg = vehicles[1]["start_at"]
    assert (lat, lon) == (pytest.approx(37.8025), pytest.approx(-122.4475))
    assert alt == platforms["delivery_drone"]["typical_alt_m"] and 0 < hdg < 90
    assert vehicles[1]["home"] != vehicles[1]["start_at"], "its home stays its stand"
    assert "start" not in vehicles[1], "no order is handed over: its delivery is decided in the run"
    monkeypatch.delenv("FLEETMESH_SCENARIO_DIR", raising=False)
    assert swarm.scenario_aboard() == [], "outside a scenario"
    with pytest.raises(SystemExit, match="only a stand-in aircraft"):
        swarm.place_aboard(swarm.plan({"unit": [unit("delivery_car", count=2, home_hub="h")]}, platforms), platforms,
                           [({**aboard[0][0], "aboard": "CAR 2"}, aboard[0][1], aboard[0][2])])


def test_wind_events_drones_start_on_their_deliveries(platforms):
    aboard = swarm.scenario_aboard("sim/scenarios/wind-event")
    vehicles = swarm.place_aboard(swarm.plan(swarm.load_fleet(str(swarm.REPO / "sim/scenarios/wind-event/fleet.toml")), platforms),
                                  platforms, aboard)
    flying = [v for v in vehicles if "start_at" in v]
    assert len(flying) == len(aboard) >= 12, "numerous deliveries in progress at the start"
    assert all(v["start_at"][2] > 50 for v in flying)


def test_cli_manifest_only_writes_fleet_json_with_backup_links(tmp_path):
    fleet = tmp_path / "f.toml"
    fleet.write_text('[[unit]]\nplatform = "delivery_boat"\ncount = 2\nspawn = [37.82, -122.41, 0, 90]\n')
    run = SIM / "run"
    existed = (run / "fleet.json").exists()
    before = (run / "fleet.json").read_bytes() if existed else None
    try:
        subprocess.run([sys.executable, str(SIM / "swarm.py"), "--fleet", str(fleet), "--manifest-only"],
                       check=True, capture_output=True)
        doc = json.loads((run / "fleet.json").read_text())
        assert [v["backup_link"] for v in doc["vehicles"]] == ["satcom_leo", "satcom_leo"]
        count = subprocess.run([sys.executable, str(SIM / "swarm.py"), "--fleet", str(fleet), "--count-only"],
                               check=True, capture_output=True, text=True).stdout.strip()
        assert count == "2"
    finally:
        if existed:
            (run / "fleet.json").write_bytes(before)
        else:
            (run / "fleet.json").unlink(missing_ok=True)


def test_the_demo_fleet_loads(platforms):
    vehicles = swarm.plan(swarm.load_fleet("delivery-demo"), platforms)
    assert {v["platform"] for v in vehicles} == DELIVERY


def test_a_stand_in_only_platform_plans_as_stand_ins_and_refuses_sitl(platforms):
    # a platform of the other modes (docs/design/modes.md section 6): no SITL vehicle, a behaviour
    cat = {**platforms, "semi": {"name": "Semi", "domain": "ground", "sim": "standin", "behavior": "ugv",
                                 "cruise_mps": 25, "turn_dps": 10, "link": "cellular", "backup_link": "mesh"}}
    vehicles = swarm.plan({"unit": [unit("semi", count=2)]}, cat)
    assert [(v["callsign"], v["sim"]) for v in vehicles] == [("SEMI 1", "standin"), ("SEMI 2", "standin")]
    # its lost-link timer under the parameter of the firmware its behaviour imitates (Rover's)
    assert set(swarm.standin_params("semi", cat["semi"])) == {"FS_GCS_TIMEOUT"}
    with pytest.raises(SystemExit, match="runs only as a stand-in"):
        swarm.plan({"unit": [unit("semi", sim="sitl")]}, cat)
    bad = {**cat, "semi": {**cat["semi"], "behavior": "drifter"}}
    with pytest.raises(SystemExit, match="not one of the stand-in behaviours"):
        swarm.plan({"unit": [unit("semi")]}, bad)


def test_a_units_passengers_go_to_its_stand_ins_and_only_where_there_are_seats(platforms):
    fleet = {"unit": [unit("robotaxi", count=2, sim="standin", passengers=3), unit("robotaxi", sim="standin")]}
    vehicles = swarm.plan(fleet, platforms)
    assert [v.get("passengers") for v in vehicles] == [3, 3, None]
    assert "passengers" not in vehicles[2], "a unit without riders writes the manifest it always did"
    assert swarm.plan({"unit": [unit("bus", passengers=0)]}, platforms)[0]["passengers"] == 0
    for bad, why in ((unit("delivery_car", sim="standin", passengers=1), "no seats"),
                     (unit("robotaxi", sim="standin", passengers=5), "from 0 to the platform's 4 seats"),
                     (unit("robotaxi", sim="standin", passengers=True), "from 0 to"),
                     (unit("robotaxi", passengers=1), "reported by stand-ins")):
        with pytest.raises(SystemExit, match=why):
            swarm.plan({"unit": [bad]}, platforms)


def test_only_a_platform_that_holds_instead_of_landing_says_so_in_the_manifest(platforms):
    # an airliner cannot stop or land where it is (land_now = "hold"): the bridge holds it
    vehicles = swarm.plan({"unit": [unit(pid) for pid in sorted(platforms)]}, platforms)
    says = {v["platform"] for v in vehicles if v.get("land_now") == "hold"}
    assert says == AIR
    assert all("land_now" not in v for v in vehicles if v["platform"] not in AIR), "every other entry is as before"


def test_cars_run_on_ardurovers_car_frame_not_skid_steer(platforms, tmp_path):
    # the delivery car and the robotaxi are cars: ArduRover's steered `rover` frame in SITL
    class A:
        speedup, bridge_host, keep_eeprom = 1.0, "127.0.0.1", False

    for pid in ("delivery_car", "robotaxi"):
        v = swarm.plan({"unit": [unit(pid)]}, platforms)[0]
        v.update(instance=0, sysid=1, port=14560)
        cmd = swarm.sitl_command(v, platforms[pid], A, tmp_path)
        assert cmd[cmd.index("--model") + 1] == "rover", pid
        assert platforms[pid]["turn_radius_m"] > 0, f"{pid}: the stand-in steers too"
