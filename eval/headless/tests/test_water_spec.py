"""bd fleetmesh-ivb.15: a headless run's tide, current and depth come from files baked from the
scenario's tidewater data (scripts/scenario_spec.py), and a run without them says so.

The bake is tested against tidewater's own SFBOFS fixture (the Golden Gate at maximum ebb) with a
made-up seabed and tide, so it runs without the fetched data; the scenario's real data is used
only when it is in tidewater/data/cache."""

import datetime as dt
import gzip
import json
import sys
from pathlib import Path

import numpy as np
import pytest

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / "scripts"))
sys.path.insert(0, str(REPO / "tidewater"))
import scenario_spec  # noqa: E402

EXCERPT = REPO / "tidewater" / "tests" / "data" / "sfbofs_gate_excerpt.npz"


def read_grid(path):
    raw = gzip.open(path).read()
    nl = raw.index(b"\n")
    head = json.loads(raw[:nl])
    return head, np.frombuffer(raw[nl + 1:], dtype="<i2")


class Seabed:
    """20 m deep, with dry land (5 m up) north of 37.828."""

    def elevation_many(self, lat, lon):
        lat = np.asarray(lat, dtype=float)
        return np.where(lat > 37.828, 5.0, -20.0)


class Tide:
    def level_many(self, lat, lon, t):
        return 1.0 + (t - T0) / 3600.0  # rises 1 m an hour from 1 m


T0 = dt.datetime(2026, 6, 14, 10, tzinfo=dt.timezone.utc).timestamp()


def test_a_bake_carries_the_ebb_the_seabed_and_the_tide(tmp_path):
    from tidewater.sfbofs import SfbofsCurrents
    currents = SfbofsCurrents.load(EXCERPT)
    area = (-122.49, 37.81, -122.465, 37.832)
    water, summary = scenario_spec.bake(tmp_path / "w", area, T0, 1800.0, Seabed(), Tide(), currents)
    # the tide, every 300 s from 600 s before the start to 600 s after the end
    tide = water["tide"]
    assert tide["t0"] == T0 - 600 and tide["dt"] == 300 and len(tide["levels"]) == 11
    assert tide["levels"][2] == pytest.approx(1.0) and tide["levels"][-1] == pytest.approx(1 + 2400 / 3600, abs=1e-3)
    # the seabed at 0.1 m a unit
    eh, ev = read_grid(water["elevation"])
    assert eh["scale"] == 0.1 and eh["nlat"] * eh["nlon"] == ev.size
    assert set(np.unique(ev)) == {-200, 50}
    # the current at the hour: mid-channel under the Gate the ebb runs west at 1.6 to 2.1 m/s
    ch, cv = read_grid(water["currents"])
    assert ch["t0"] == T0 - 600 and ch["dt"] == 300 and ch["nt"] == 11
    steps = cv.reshape(ch["nt"], ch["nlat"], ch["nlon"], 2) * ch["scale"]
    i = round((37.8199 - ch["lat0"]) / ch["dlat"])
    j = round((-122.4783 - ch["lon0"]) / ch["dlon"])
    e, n = steps[2, i, j]
    assert 1.6 < np.hypot(e, n) < 2.1 and e < -1.0, (e, n)
    # none on dry land
    k = round((37.831 - ch["lat0"]) / ch["dlat"])
    assert np.all(steps[:, k, :] == 0)
    assert summary["current_max_mps"] > 1.6


def test_no_tidewater_data_is_said_never_silent(tmp_path, monkeypatch):
    epoch = T0
    w, about = scenario_spec.water_spec({}, epoch, 600)
    assert w is None and about["water"] == "none" and "names no tidewater" in about["why"]
    w, about = scenario_spec.water_spec({"tidewater": "golden-gate-weather"}, epoch, 600, mode="off")
    assert w is None and about["why"] == "--water off" and "still water" in about["effect"]
    # the data not fetched: which files are missing, and how to fetch them
    monkeypatch.setattr(scenario_spec, "cache_dir", lambda tw: tmp_path / "empty")
    w, about = scenario_spec.water_spec({"tidewater": "golden-gate-weather"}, epoch, 600, cache_root=tmp_path / "c")
    assert w is None and "is not in" in about["why"] and "terrain.npz" in about["why"] and "tidewater fetch" in about["why"]


def test_the_coastal_boat_water_from_the_fetched_data(tmp_path):
    import tomllib
    sc = tomllib.loads((REPO / "sim" / "scenarios" / "coastal-boat" / "scenario.toml").read_text())
    from tidewater.scenario import Scenario
    tw = Scenario.load(scenario_spec.tidewater_scenario(sc))
    if any(not (scenario_spec.cache_dir(tw) / n).exists() for n in scenario_spec.needed_files(tw)):
        pytest.skip(f"tidewater data for {tw.name} is not fetched")
    epoch = dt.datetime.fromisoformat(sc["at"].replace("Z", "+00:00")).timestamp()
    w, about = scenario_spec.water_spec(sc, epoch, float(sc["duration_s"]), cache_root=tmp_path)
    assert about["water"] == "tidewater files" and about["scenario"] == tw.name
    assert Path(w["elevation"]).exists() and Path(w["currents"]).exists()
    lo, hi = about["tide_m"]
    assert -1.0 < lo <= hi < 3.0
    # a second spec reuses the baked files
    w2, about2 = scenario_spec.water_spec(sc, epoch, float(sc["duration_s"]), cache_root=tmp_path)
    assert w2 == w and about2 == about
