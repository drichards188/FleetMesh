"""bd fleetmesh-sff: a headless episode's fleet is the live stack's (scripts/scenario_spec.py, as
sim/swarm.py plans and places it): a vehicle a parcel starts aboard (the dispatch file's `aboard`,
`progress`) starts in the air on its way, not on its stand."""

import json
import subprocess
import sys
import tomllib
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "sim"))
import swarm  # noqa: E402


def spec_of(scenario, workdir):
    p = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "scenario_spec.py"), scenario, "--workdir", str(workdir), "--water", "off"],
        cwd=REPO, capture_output=True, text=True, check=True,
    )
    return json.loads(p.stdout)


def test_wind_events_drones_with_a_parcel_aboard_start_in_the_air_as_the_live_stack_starts_them(tmp_path):
    d = REPO / "sim" / "scenarios" / "wind-event"
    aboard = {p["aboard"] for p in tomllib.loads((d / "dispatch.toml").read_text())["parcel"] if "aboard" in p}
    assert len(aboard) == 16
    spec = spec_of("wind-event", tmp_path)
    # the stand-ins' configs and the bridge's manifest both say where each starts
    for key in ("standins", "fleet"):
        started = {v["callsign"]: v.get("start_at") for v in spec[key]}
        assert {cs for cs, at in started.items() if at} == aboard, key
        for cs in aboard:
            lat, lon, alt, _ = started[cs]
            assert alt > 50, (cs, alt)
    # as sim/swarm.py places them for the live stack
    platforms = swarm.load_platforms()
    live = swarm.place_aboard(
        swarm.plan(swarm.load_fleet(d / "fleet.toml"), platforms), platforms, swarm.scenario_aboard(d)
    )
    assert {v["callsign"]: v.get("start_at") for v in live} == {v["callsign"]: v.get("start_at") for v in spec["fleet"]}


def test_a_scenario_with_no_parcel_aboard_starts_every_vehicle_where_it_is_planned(tmp_path):
    spec = spec_of("harbour-city", tmp_path)
    assert not any("start_at" in v and "start" not in v for v in spec["fleet"])
