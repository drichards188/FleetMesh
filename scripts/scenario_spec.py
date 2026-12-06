#!/usr/bin/env python3
"""The headless episode spec (crates/fleetmesh-headless `sim::spec::Spec`) of a delivery scenario
(sim/scenarios/<name>/): its fleet as sim/swarm.py plans it, every vehicle a stand-in (one a parcel
starts aboard in the air on its way, `place_aboard`), its link and GNSS events, and its water.
Printed as one JSON line for the headless driver (the end-to-end test,
crates/fleetmesh-headless/tests/delivery_e2e.rs).

    scenario_spec.py harbour-city --scale 0.15 --workdir /tmp/ep --http-port 18765

`--seed N` sets the episode's own seed (the stand-ins and the link emulator); without it the
scenario's `seed`. The bridge's seed (demand, observations) is `FLEETMESH_SCENARIO_SEED`, set by
whoever starts the episode (eval/headless/run.py sets both to the same value).

The spec names the scenario's events file (`events_file`): the episode reads the disruptions that
live in the vehicles from it (`[[hazard]]`, `[[fault]]`, `[[obstacle]]`, docs/design/disruptions.md).

`--scenario-dir DIR` reads the scenario's files from DIR in place of sim/scenarios/<name>/: a
scenario with more sites, as eval/headless/sites.py writes one (the bridge reads the same
directory, `FLEETMESH_SCENARIO_DIR`).

The water (bd fleetmesh-ivb.15): a live run's tide, current and depth come from `tidewater serve`
(scripts/up.sh); a headless run has no server, so the same facts come from files baked here from
the scenario's tidewater data (`tidewater = "<name>"` in scenario.toml, its cache in
tidewater/data/cache/), with tidewater's own layers: the ground and seabed's elevation on a grid,
the water level over the episode (one level everywhere, the area's centre: the Golden Gate set has
one station), and the surface current on a coarser grid every few minutes (none on dry land). The
simulator gives them to the stand-ins (a boat feels the current and the depth under its keel) and
to the bridge's rules (`TIDE_SHALLOW`, `TIDE_DOCK_LEVEL`, `WX_CURRENT_*`, `WX_FLOOD_RISK`). Baked
files are kept in sim/run/water/<key>/, the key a hash of what they are made from. Without the
data (not fetched: `tidewater fetch tidewater/scenarios/<name>.toml`), or with `--water off`, the
spec has no water and says why in `water_about`: still water, no tide, current or depth facts.
"""
import argparse
import datetime as dt
import gzip
import hashlib
import json
import math
import os
import sys
import tomllib
from datetime import datetime
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "sim"))
import swarm  # noqa: E402

# what the baked water is made at (a change here is a new key, so files are baked again)
WATER_VERSION = 1
ELEVATION_STEP_M = 20.0   # the land/water grid's spacing (sim/terrain/golden-gate.water.grid.gz)
CURRENT_STEP_M = 150.0    # the current field's: SFBOFS's cells in the Gate are about this
STEP_S = 300.0            # the tide's and the current's time step
MARGIN_S = 600.0          # before the episode's start and after its end
NODATA = -32768
WATER_CACHE = REPO / "sim" / "run" / "water"


def _grid_axes(west, south, east, north, step_m):
    """Sample axes over a box at about `step_m`: (lats, lons), from the south-west."""
    mid = math.radians((south + north) / 2)
    nlat = max(2, round((north - south) * 111_320 / step_m) + 1)
    nlon = max(2, round((east - west) * 111_320 * math.cos(mid) / step_m) + 1)
    import numpy as np
    return np.linspace(south, north, nlat), np.linspace(west, east, nlon)


def _header(lats, lons, scale):
    return {"lat0": float(lats[0]), "lon0": float(lons[0]), "dlat": float(lats[1] - lats[0]),
            "dlon": float(lons[1] - lons[0]), "nlat": len(lats), "nlon": len(lons), "scale": scale, "nodata": NODATA}


def _write_gz(path, header, values):
    """One JSON header line, then the values as little-endian i16 (the simulator's `Grid` and
    `CurrentField` read this)."""
    import numpy as np
    raw = json.dumps(header).encode() + b"\n" + np.asarray(values, dtype="<i2").tobytes()
    with open(path, "wb") as f, gzip.GzipFile(fileobj=f, mode="wb", compresslevel=6, mtime=0) as gz:
        gz.write(raw)


def _quantize(a, scale):
    import numpy as np
    q = np.round(np.asarray(a, dtype=float) / scale)
    q = np.where(np.isfinite(q), np.clip(q, -32767, 32767), NODATA)
    return q.astype("<i2")


def tidewater_scenario(sc):
    """The scenario's tidewater scenario file, or None when it names none."""
    name = sc.get("tidewater")
    return None if not name else REPO / "tidewater" / "scenarios" / f"{name}.toml"


def needed_files(tw):
    """The cache files the water is made from: the terrain, the tide and the currents (wind and
    weather are not: the bridge reads the scenario's weather archive itself)."""
    names = ["terrain.npz", "currents.json"]
    names += [f"terrain-{n}.npz" for n, _ in tw.terrain_nests]
    names.append("tides.json" if tw.tide.get("zones") else "tide.json")
    if tw.currents.get("source", "coops-predictions") == "sfbofs":
        names.append("sfbofs_currents.npz")
    if tw.currents.get("outside") == "wcofs":
        names.append("wcofs_currents.npz")
    return names


def load_layers(tw):
    """The terrain, tide and current layers of tidewater scenario `tw`, as tidewater's own
    `Conditions` loads them (without its wind and weather)."""
    from tidewater.conditions import Conditions
    from tidewater.layers import NestedTerrain, Terrain
    c = cache_dir(tw)
    terrain = Terrain.load(c / "terrain.npz")
    if tw.terrain_nests:
        terrain = NestedTerrain([terrain] + [Terrain.load(c / f"terrain-{n}.npz") for n, _ in tw.terrain_nests])
    return terrain, Conditions._tide(tw), Conditions._currents(tw, terrain=terrain)


def _rel(p):
    """A path as the repository names it, or whole when outside it."""
    p = Path(p)
    return p.relative_to(REPO).as_posix() if p.is_relative_to(REPO) else str(p)


def cache_dir(tw):
    # tidewater's `Scenario.cache_dir` makes the directory: look without making one
    return REPO / "tidewater" / "data" / "cache" / tw.name


def bake(out, area, epoch, duration_s, terrain, tide, currents):
    """Write the water's files into `out` for the box `area` (west, south, east, north) over the
    episode: elevation.grid.gz (metres), currents.field.gz (m/s, every STEP_S), and the tide
    series. Returns the spec's `water` (paths absolute) and a summary for `water_about`."""
    import numpy as np
    out.mkdir(parents=True, exist_ok=True)
    west, south, east, north = area
    times = np.arange(epoch - MARGIN_S, epoch + duration_s + MARGIN_S + 1e-6, STEP_S)
    clat, clon = (south + north) / 2, (west + east) / 2

    def level(t):
        lv = tide.level_many(np.array([clat]), np.array([clon]), float(t))
        return float(np.asarray(lv).ravel()[0])

    levels = [round(level(t), 4) for t in times]
    # the ground and seabed
    lats, lons = _grid_axes(west, south, east, north, ELEVATION_STEP_M)
    la, lo = np.meshgrid(lats, lons, indexing="ij")
    elev = np.asarray(terrain.elevation_many(la.ravel(), lo.ravel()), dtype=float)
    _write_gz(out / "elevation.grid.gz", _header(lats, lons, 0.1), _quantize(elev, 0.1))
    # the surface current, none on dry land at the hour, none outside the area
    flats, flons = _grid_axes(west, south, east, north, CURRENT_STEP_M)
    fa, fo = np.meshgrid(flats, flons, indexing="ij")
    fa, fo = fa.ravel(), fo.ravel()
    fel = np.asarray(terrain.elevation_many(fa, fo), dtype=float)
    inside = np.isfinite(fel)
    steps = []
    for t, lv in zip(times, levels):
        cur = np.full((len(fa), 2), np.nan)
        cur[inside] = 0.0
        wet = inside & (lv - np.where(inside, fel, 0.0) > 0)
        if wet.any():
            cur[wet] = currents.vector_many(fa[wet], fo[wet], float(t), np.zeros(int(wet.sum())))
        steps.append(_quantize(cur, 0.001))
    head = {**_header(flats, flons, 0.001), "t0": float(times[0]), "dt": STEP_S, "nt": len(times)}
    _write_gz(out / "currents.field.gz", head, np.stack(steps))
    tide_series = {"t0": float(times[0]), "dt": STEP_S, "levels": levels}
    (out / "tide.json").write_text(json.dumps(tide_series) + "\n")
    speed = [float(np.nanmax(np.hypot(s[:, 0], s[:, 1]) * 0.001, initial=0.0)) for s in
             (np.where(st == NODATA, 0, st).astype(float) for st in steps)]
    summary = {
        "elevation_grid": f"{len(lats)} x {len(lons)} at {ELEVATION_STEP_M:g} m",
        "current_field": f"{len(flats)} x {len(flons)} at {CURRENT_STEP_M:g} m, every {STEP_S:g} s",
        "tide_m": [min(levels), max(levels)],
        "current_max_mps": round(max(speed), 2),
    }
    water = {
        "elevation": str(out / "elevation.grid.gz"),
        "currents": str(out / "currents.field.gz"),
        "tide": tide_series,
    }
    return water, summary


def water_spec(sc, epoch, duration_s, mode="auto", cache_root=WATER_CACHE):
    """The spec's `water` for scenario `sc` (its scenario.toml), or None, and `water_about`: what
    it was made from, or why there is none (never silently still water)."""
    def none(why):
        return None, {"water": "none", "why": why, "effect": "still water: no tide, current or depth facts"}

    if mode == "off":
        return none("--water off")
    path = tidewater_scenario(sc)
    if path is None:
        return none("the scenario names no tidewater data (scenario.toml has no `tidewater`)")
    if not path.exists():
        return none(f"no tidewater scenario {_rel(path)}")
    sys.path.insert(0, str(REPO / "tidewater"))
    from tidewater.scenario import Scenario
    tw = Scenario.load(path)
    c = cache_dir(tw)
    missing = [n for n in needed_files(tw) if not (c / n).exists()]
    if missing:
        return none(f"tidewater data for {tw.name} is not in {_rel(c)} (missing {', '.join(missing)}): "
                    f"run `tidewater fetch {_rel(path)}`")
    if not (tw.start.timestamp() <= epoch and epoch + duration_s <= tw.end.timestamp()):
        return none(f"the episode ({sc.get('at')}, {duration_s:g} s) is outside {tw.name}'s window "
                    f"({tw.start.isoformat()} to {tw.end.isoformat()})")
    files = sorted(needed_files(tw))
    stamp = {n: [(c / n).stat().st_size, int((c / n).stat().st_mtime)] for n in files}
    a = tw.area
    area = (a.west, a.south, a.east, a.north)
    key_src = json.dumps({"v": WATER_VERSION, "toml": path.read_text(), "files": stamp, "epoch": epoch,
                          "duration_s": duration_s, "area": area, "steps": [ELEVATION_STEP_M, CURRENT_STEP_M, STEP_S]},
                         sort_keys=True)
    key = hashlib.sha256(key_src.encode()).hexdigest()[:16]
    out = cache_root / key
    about_path = out / "about.json"
    if about_path.exists():
        about = json.loads(about_path.read_text())
        tide_series = json.loads((out / "tide.json").read_text())
        water = {"elevation": str(out / "elevation.grid.gz"), "currents": str(out / "currents.field.gz"),
                 "tide": tide_series}
        return water, about
    terrain, tide, currents = load_layers(tw)
    tmp = out.with_name(out.name + f".partial-{os.getpid()}")
    water, summary = bake(tmp, area, epoch, duration_s, terrain, tide, currents)
    about = {
        "water": "tidewater files",
        "tidewater": _rel(path),
        "data": _rel(c),
        "scenario": tw.name,
        "area": {"west": a.west, "south": a.south, "east": a.east, "north": a.north},
        "from": dt.datetime.fromtimestamp(epoch - MARGIN_S, dt.timezone.utc).isoformat(),
        "to": dt.datetime.fromtimestamp(epoch + duration_s + MARGIN_S, dt.timezone.utc).isoformat(),
        "tide": {"station": tw.tide.get("station"), "datum": tw.tide.get("datum"), "source": tw.tide.get("source"),
                 "where": "one level everywhere, the area's centre"},
        "currents": tw.currents.get("source", "coops-predictions"),
        "key": key,
        "note": "the domain rule's land and water stay the land/water grid's (FLEETMESH_LAND_WATER_GRID); "
                "outside the area there is no water fact",
        **summary,
    }
    (tmp / "about.json").write_text(json.dumps(about, indent=1) + "\n")
    try:
        os.replace(tmp, out)
    except OSError:
        # another episode baked the same key meanwhile: theirs stands
        import shutil
        shutil.rmtree(tmp, ignore_errors=True)
    tide_series = json.loads((out / "tide.json").read_text())
    water = {"elevation": str(out / "elevation.grid.gz"), "currents": str(out / "currents.field.gz"), "tide": tide_series}
    return water, json.loads(about_path.read_text())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("scenario")
    ap.add_argument("--scale", type=float, default=1.0)
    ap.add_argument("--workdir", required=True)
    ap.add_argument("--http-port", type=int, default=18765)
    ap.add_argument("--vehicle-base", type=int, default=24000)
    ap.add_argument("--bridge-base", type=int, default=25000)
    ap.add_argument("--seed", type=int, default=None, help="the episode's seed (default: the scenario's)")
    ap.add_argument("--water", choices=("auto", "off"), default="auto",
                    help="auto: the tide, current and depth from the scenario's tidewater data when it is fetched "
                         "(default); off: still water, said so")
    ap.add_argument("--scenario-dir", default=None,
                    help="read the scenario from this directory (default sim/scenarios/<scenario>)")
    args = ap.parse_args()
    d = Path(args.scenario_dir) if args.scenario_dir else REPO / "sim" / "scenarios" / args.scenario
    sc = tomllib.loads((d / "scenario.toml").read_text())
    os.environ["FLEETMESH_SCENARIO_SCALE"] = str(args.scale)
    platforms = swarm.load_platforms()
    fleet = swarm.load_fleet(d / sc.get("fleet", "fleet.toml"))
    # a parcel aboard a vehicle at the start (the dispatch file's `aboard`, `progress`) puts that
    # vehicle in the air on its way, as sim/swarm.py starts it for the live stack (bd fleetmesh-sff:
    # wind-event's sixteen started on their stands here and queued to leave the hub)
    vehicles = swarm.place_aboard(swarm.plan(fleet, platforms), platforms, swarm.scenario_aboard(d))
    for i, v in enumerate(vehicles):
        v["uid"] = i + 1
        v["sysid"] = i % 250 + 1
        v["port"] = args.vehicle_base + i
        v["sim"] = "standin"
    standins = [
        {**v, "spec": platforms[v["platform"]], "params": swarm.standin_params(v["platform"], platforms[v["platform"]])}
        for v in vehicles
    ]
    events_path = d / sc.get("events", "events.toml")
    events = tomllib.loads(events_path.read_text()).get("event", [])
    epoch = datetime.fromisoformat(sc["at"].replace("Z", "+00:00")).timestamp()
    water, water_about = water_spec(sc, epoch, float(sc.get("duration_s", 3600)), args.water)
    spec = {
        "seed": args.seed if args.seed is not None else sc.get("seed", 1),
        "epoch": epoch,
        "root": str(REPO),
        "workdir": args.workdir,
        "http_port": args.http_port,
        "vehicle_base": args.vehicle_base,
        "bridge_base": args.bridge_base,
        "fleet": vehicles,
        "standins": standins,
        "links": str(REPO / "sim" / "links.toml"),
        "events": events,
        "space": False,
        "swarms": swarm.fleet_swarms(fleet),
        "water": water,
        "water_about": water_about,
        # the disruptions that live in the vehicles ([[hazard]], [[fault]], [[obstacle]]; the
        # stand-ins' hazard.rs), drawn from the episode's seed
        "events_file": str(events_path.resolve()),
    }
    print(json.dumps(spec))


if __name__ == "__main__":
    main()
