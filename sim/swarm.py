#!/usr/bin/env python3
"""Launch a fleet: ArduPilot SITL vehicles plus lightweight stand-ins.

The fleet generator for FleetMesh. It knows the four delivery platforms in sim/platforms.toml
(delivery_drone, delivery_car, delivery_boat, delivery_plane) and the passenger variants built on
them (robotaxi on the car, water_taxi on the boat), and nothing else: a platform whose `vehicle`
is not copter, ugv, boat or plane is refused. The larger vehicles of the other modes (a semi, a
ship, an airliner; docs/design/modes.md section 6) run only as stand-ins: their catalog entry says
`sim = "standin"`, names no SITL `vehicle`, and its `behavior` must be one of those four. Each vehicle's manifest entry carries its
main `link` and its `backup_link` (the link emulator reads `backup_link` from the manifest and
fails the vehicle over to it).

A fleet file (sim/fleets/*.toml) lists units: a platform from sim/platforms.toml, a count
and a start point (and, for a stand-in boat or ROV at a pier, `moored = true`: the current
leaves it where it is until it first arms; for stand-ins of a platform with `seats`,
`passengers = N`: the riders aboard each, which it reports on its link, as a vehicle with no
count reported is classed as carrying passengers, docs/design/risk-matrix.md section 3), and may group them into swarms (`[[swarm]]`
tables, "swarms" below: a swarm's members laid out as a block, a ring or a line, each vehicle's
manifest entry naming its swarm), and a unit or a swarm may give its stand-ins one starting task
(`start`, "starting tasks" below: the previous watch's order, which they start on station for and
the bridge hands over at the start). A unit or a swarm may name its vehicles' home base, the hub
they belong to and return to (`home_hub = "hub-marina"`, a hub of the scenario's dispatch file;
docs/design/fleet-organisation.md); without one the bridge takes the hub a vehicle starts at.
Platforms run as real ArduPilot SITL processes, or as
MAVLink-speaking stand-ins in one process (a unit's `sim = "standin"`, which load tests use): the Rust engine, crates/fleetmesh-standins (target/release/fleetmesh-standins, built
here if cargo is around; FLEETMESH_STANDINS_BIN overrides the binary). It reads tidewater
conditions from FLEETMESH_TIDEWATER_URL, FLEETMESH_AT and FLEETMESH_RATE in the environment.

Every vehicle gets its own UDP link to the bridge on base_port + index (so per-vehicle
link stats and link emulation stay honest) and a callsign ("DRONE 1"). The launcher writes
sim/run/fleet.json, the manifest the bridge uses to show each vehicle's identity. Behind the
link emulator (scripts/up.sh, the default) the vehicles send to the emulator on base_port + i
and the bridge reads the emulator's rewritten copy (sim/run/bridge-fleet.json, bridge-side
ports); `--manifest-only` writes the manifest and exits. up.sh runs it first in both modes,
so the emulator binds the vehicle ports before any vehicle starts and the bridge, which
checks a previous run's carried-over orders against this run's fleet, reads this run's
manifest and not the last one's.
"""

import argparse
import hashlib
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent
RUN = ROOT / "run"
REPO = ROOT.parent
ARDUPILOT = Path(os.environ.get("ARDUPILOT_HOME", Path.home() / "ardupilot"))
BIN = ARDUPILOT / "build" / "sitl" / "bin"

# the four delivery vehicles -> (binary, SITL model, default spacing between vehicles of a unit in m)
VEHICLES = {
    "plane": ("arduplane", "plane", 40.0),
    "copter": ("arducopter", "quad", 20.0),
    "boat": ("ardurover", "motorboat", 150.0),
    "ugv": ("ardurover", "rover", 30.0),    # a car: ArduRover's steered (Ackermann) frame, not skid steer
}
STANDIN_SPACING_M = 500.0
# The firmware a stand-in behavior imitates.
STANDIN_FIRMWARE = {kind: v[0] for kind, v in VEHICLES.items()}
# The parameter that times the GCS (lost-link) failsafe, per ArduPilot 4.8 firmware. Plane's
# GCS failsafe is its long failsafe (FS_LONG_TIMEOUT; 4.8 removed FS_SHORT_TIMEOUT, and
# FS_SHORT_ACTN is the RC failsafe's). Set from the vehicle's link
# profile, `lost_link_s` in sim/links.toml (see `lost_link_params`).
LOST_LINK_PARAM = {
    "arduplane": "FS_LONG_TIMEOUT",
    "arducopter": "FS_GCS_TIMEOUT",
    "ardurover": "FS_GCS_TIMEOUT",
}


def offset(lat, lon, north_m, east_m):
    dlat = north_m / 111_320.0
    dlon = east_m / (111_320.0 * math.cos(math.radians(lat)))
    return lat + dlat, lon + dlon


def load_platforms():
    return tomllib.loads((ROOT / "platforms.toml").read_text())


def fleet_path(name_or_path):
    """The fleet file: a name in sim/fleets/ or a path to a fleet .toml."""
    p = Path(name_or_path).expanduser()
    if not p.suffix:
        p = ROOT / "fleets" / f"{name_or_path}.toml"
    if not p.exists():
        sys.exit(f"no fleet {p}; available: {', '.join(f.stem for f in (ROOT / 'fleets').glob('*.toml'))}")
    return p


def load_fleet(name_or_path):
    fleet = tomllib.loads(fleet_path(name_or_path).read_text())
    # FLEETMESH_SCENARIO_SCALE: a scenario's fleet at a fraction (or a multiple) of its size, each
    # unit keeping at least one vehicle, so the same scenario runs from a handful to thousands
    scale = os.environ.get("FLEETMESH_SCENARIO_SCALE")
    if scale:
        k = float(scale)
        for unit in fleet.get("unit", []):
            unit["count"] = max(1, math.ceil(unit.get("count", 1) * k))
    return fleet


def fleet_source(name_or_path):
    """Where a fleet's starting tasks come from (the manifest's `fleet`, decision rules 29): the
    file's path in the repository (else its name) and the SHA-256 of its content."""
    p = fleet_path(name_or_path).resolve()
    try:
        name = str(p.relative_to(REPO))
    except ValueError:
        name = p.name
    return {"name": name, "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}


# ---- swarms -------------------------------------------------------------------------------
# A fleet file may group its vehicles into swarms (docs/DECISIONS.md, "Swarm units"): a
# `[[swarm]]` table is one swarm and, with a `count` and a layout, its members too, expanded here
# into one unit per member after the file's `[[unit]]` tables (uids follow that order: the
# units first, then each swarm's members in file order). A plain `[[unit]]` may name a declared
# swarm with `swarm = "<id>"`.
#
#   [[swarm]]
#   id = "PICKET-1"                  # unique; what the bridge, the console and orders name
#   name = "Gate north ring"         # what the console shows beside it
#   role = "delivery"                # delivery | relay | reserve | other
#   color = "#7fb8ff"                # optional
#   platform = "delivery_drone"      # one platform for every member, with `count`, or
#   # mix = [{ platform = "delivery_drone", count = 60 }, { platform = "delivery_plane", count = 40 }]
#   count = 100
#   sim = "standin"                  # as a unit's: optional, forces stand-ins
#   cruise_alt_m = 100               # as a unit's: optional
#   moored = true                    # as a unit's: optional (boats tied up until they first arm)
#   layout = "block"                 # where the members start (below)
#   start = { task = "orbit", center = [lon, lat], radius_m = 100 }   # optional: each member's
#                                    # starting task, moved with it ("starting tasks" below)
#   slots = { radius_m = 150 }       # optional, or `lanes`: the start shared out instead, a
#                                    # station of its own for each member ("starting tasks")
#
# Layouts, every point an inline table `{ lat, lon }` and every altitude in metres above MSL
# (`alt_m`: one number, or `[low, high]`, a band the members spread across in order):
#   block  `center`, `columns`, `spacing_m`, `heading_deg` (default 0): rows of `columns`
#          members `spacing_m` apart, centred on `center`, rows across `heading_deg`; for a
#          launch site on the ground or a mooring field. Members face `heading_deg`. The rows
#          are `row_spacing_m` apart when it is given (else `spacing_m`).
#   ring   `center`, `radius_m`: evenly round the circle from north, clockwise, each facing
#          along it (clockwise).
#   line   `from`, `to`: evenly from one end to the other, facing along it.
# Spawns are checked as every fleet's are (boats in water, ground vehicles on land, aircraft on
# the ground at a launch site or aloft): eval/tests/test_swarm.py does it for the swarm fleets.
SWARM_ROLES = ("delivery", "relay", "reserve", "other")
SWARM_LAYOUTS = ("block", "ring", "line")
SWARM_KEYS = {
    "id", "name", "role", "color", "platform", "mix", "count", "sim", "cruise_alt_m", "moored", "layout",
    "center", "columns", "spacing_m", "row_spacing_m", "heading_deg", "radius_m", "from", "to", "alt_m", "start",
    "slots", "lanes", "home_hub",
}
# what a swarm passes on to each member unit
SWARM_UNIT_KEYS = ("sim", "cruise_alt_m", "moored", "home_hub")
_SWARM_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$")
_COLOR = re.compile(r"^#[0-9a-fA-F]{6}$")


def _swarm_point(sw, key):
    p = sw.get(key)
    if not (isinstance(p, dict) and set(p) == {"lat", "lon"} and all(isinstance(p[k], (int, float)) for k in p)):
        sys.exit(f"swarm {sw.get('id')!r}: {key} is {{ lat = ..., lon = ... }}")
    return float(p["lat"]), float(p["lon"])


def _swarm_alts(sw, n):
    alt = sw.get("alt_m", 0)
    if isinstance(alt, (int, float)) and not isinstance(alt, bool):
        return [float(alt)] * n
    if isinstance(alt, list) and len(alt) == 2 and all(isinstance(a, (int, float)) for a in alt):
        lo, hi = float(alt[0]), float(alt[1])
        return [lo + (hi - lo) * (k / (n - 1) if n > 1 else 0.0) for k in range(n)]
    sys.exit(f"swarm {sw.get('id')!r}: alt_m is a number or [low, high]")


def _bearing(a, b):
    """Degrees clockwise from north, from a to b ((lat, lon) each), flat earth."""
    north = (b[0] - a[0]) * 111_320.0
    east = (b[1] - a[1]) * 111_320.0 * math.cos(math.radians((a[0] + b[0]) / 2))
    return math.degrees(math.atan2(east, north)) % 360


def swarm_spawns(sw, n):
    """[lat, lon, alt, heading] for each of a swarm's n members, from its layout."""
    layout = sw.get("layout")
    alts = _swarm_alts(sw, n)
    out = []
    if layout == "block":
        lat0, lon0 = _swarm_point(sw, "center")
        cols = int(sw.get("columns", 10))
        step = float(sw.get("spacing_m", 10.0))
        row_step = float(sw.get("row_spacing_m", step))
        hdg = float(sw.get("heading_deg", 0.0))
        if cols < 1 or step <= 0 or row_step <= 0:
            sys.exit(f"swarm {sw['id']!r}: a block needs columns >= 1 and spacing_m (and row_spacing_m) > 0")
        rows = math.ceil(n / cols)
        h = math.radians(hdg)
        for k in range(n):
            r, c = divmod(k, cols)
            across = (c - (cols - 1) / 2) * step  # along the row, to the right of the heading
            ahead = ((rows - 1) / 2 - r) * row_step  # rows from the front back
            north = ahead * math.cos(h) - across * math.sin(h)
            east = ahead * math.sin(h) + across * math.cos(h)
            lat, lon = offset(lat0, lon0, north, east)
            out.append([lat, lon, alts[k], hdg])
    elif layout == "ring":
        lat0, lon0 = _swarm_point(sw, "center")
        radius = float(sw.get("radius_m", 0))
        if radius <= 0:
            sys.exit(f"swarm {sw['id']!r}: a ring needs radius_m > 0")
        for k in range(n):
            a = 2 * math.pi * k / n
            lat, lon = offset(lat0, lon0, radius * math.cos(a), radius * math.sin(a))
            out.append([lat, lon, alts[k], (math.degrees(a) + 90) % 360])
    elif layout == "line":
        a, b = _swarm_point(sw, "from"), _swarm_point(sw, "to")
        hdg = _bearing(a, b)
        for k in range(n):
            f = k / (n - 1) if n > 1 else 0.0
            out.append([a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, alts[k], hdg])
    else:
        sys.exit(f"swarm {sw.get('id')!r}: layout is one of {', '.join(SWARM_LAYOUTS)}")
    return [[round(lat, 7), round(lon, 7), round(alt, 1), round(hdg, 1)] for lat, lon, alt, hdg in out]


def fleet_swarms(fleet):
    """The fleet's swarms as the manifest lists them: id, name, role, color (None when not
    given), in file order; checked (unique ids, known roles, a color as #rrggbb)."""
    out = []
    for sw in fleet.get("swarm", []):
        unknown = set(sw) - SWARM_KEYS
        if unknown:
            sys.exit(f"swarm {sw.get('id')!r}: unknown keys {sorted(unknown)}")
        sid = sw.get("id")
        if not isinstance(sid, str) or not _SWARM_ID.match(sid):
            sys.exit(f"swarm id {sid!r}: letters, digits, '-', '_' or '.', up to 32")
        if any(s["id"] == sid for s in out):
            sys.exit(f"swarm {sid!r} is declared twice")
        role = sw.get("role", "other")
        if role not in SWARM_ROLES:
            sys.exit(f"swarm {sid!r}: role {role!r} is one of {', '.join(SWARM_ROLES)}")
        color = sw.get("color")
        if color is not None and not (isinstance(color, str) and _COLOR.match(color)):
            sys.exit(f"swarm {sid!r}: color is \"#rrggbb\"")
        out.append({"id": sid, "name": str(sw.get("name") or sid), "role": role, "color": color})
    return out


# ---- starting tasks (decision rules 29) ------------------------------------------------------
# A unit or a `[[swarm]]` may carry one `start` table: the previous watch's order its vehicles are
# on when the run starts (a watch officer taking over from one who has been there). It takes an
# order's task fields, as a situation's `[[order]]` does (points are [lon, lat]):
#
#   start = { task = "orbit", center = [lon, lat], radius_m = 150 }
#   start = { task = "patrol", route = [[lon, lat], [lon, lat]] }
#   start = { task = "hold" }
#
# Routine kinds only: never a delivery or any order decided in the run. A swarm's
# start (or a unit's with a count) is laid out with its members, as the layout lays out their
# positions: each member's is moved by that member's offset from the layout's centre (a block's
# or a ring's `center`, a line's midpoint, a unit's spawn), so a ring whose start orbits the
# ring's centre gives each member an orbit round its own place on the ring, and a block whose
# start patrols one lane through its centre gives each member that lane through its own place.
# The unit's spawn stays each vehicle's home (launch site, return point); the vehicle starts on
# its task's station instead (an orbit's centre, a patrol's first point, a hold where it spawns),
# holding there (an aircraft in the air at the altitude its order will fly, a boat on the water) until the bridge hands the order over at the start and sends it. Stand-ins
# only (a SITL vehicle starts on its pad) of aircraft and boats. The manifest gives each such
# vehicle its `start` (the order) and `start_at` ([lat, lon, alt, heading], where it starts), and
# names the fleet file (`fleet`: name and sha256). Without `start`, everything is as before.
#
# A swarm's start may instead be the group's area, shared out so that every member has a station
# of its own whatever its layout (one order per vehicle, each with its own geometry; bd
# murmur-xlca), with one of:
#
#   slots = { radius_m = 150, levels = 4, level_step_m = 15 }      # with an orbit's start
#   lanes = { rows = 10, columns = 10, width_m = 800, levels = 4, level_step_m = 30 }   # a patrol's
#
# `slots`: the orbit's ring (`center`, `radius_m`) holds n slots evenly round it from north,
# clockwise, on the circle `radius_m - slots.radius_m` from the centre; member k orbits its own
# slot k at `slots.radius_m`, so the group's orbits fill the band out to the ring and no further.
# `lanes`: the patrol's lane (its route's two points) is cut into `rows` equal stretches along it
# and `columns` lanes across it, `width_m / columns` apart, centred on it; member k patrols row
# k // columns, column k % columns, its own lane less `gap` (default 0.1) of the stretch at each
# end. `levels` (default 1) spreads the members' altitudes so that neighbouring orbits or lanes
# never share one: member k flies `level_step_m` times (its slot, or for lanes its column, mod
# `levels`) above the swarm's `cruise_alt_m` (each member's own cruise_alt_m in the manifest).
START_TASKS = ("orbit", "patrol", "hold")
START_KEYS = {"orbit": {"task", "center", "radius_m"}, "patrol": {"task", "route"}, "hold": {"task"}}
# the altitude above home an aircraft's order flies at when its cruise altitude is 50 m or less
# (crates/fleetmesh-bridge tasks/caps.rs `Caps::alt` and `mission_alt`, for one vehicle)
START_AIR_ALT = {"plane": 80.0, "copter": 30.0}
START_WATER = ("boat",)


def _start_point(p, what, where):
    if not (isinstance(p, list) and len(p) == 2 and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in p)):
        sys.exit(f"{where}: start {what} is [lon, lat]")
    return [float(p[0]), float(p[1])]


def check_start(start, where):
    """A `start` table, checked and normalized to the order the manifest gives: its task and that
    task's fields, points as [lon, lat]."""
    if not isinstance(start, dict):
        sys.exit(f"{where}: start is a table, {{ task = ..., ... }}")
    task = start.get("task")
    if task not in START_TASKS:
        sys.exit(f"{where}: a starting task is the previous watch's routine order: orbit, patrol or hold, "
                 f"never {task!r} (a delivery or any other order is decided in the run)")
    unknown = set(start) - START_KEYS[task]
    if unknown:
        extra = " (an order carries no altitude: it flies at its vehicle's cruise_alt_m)" if "alt_m" in unknown else ""
        sys.exit(f"{where}: a starting {task} takes {sorted(START_KEYS[task])}, not {sorted(unknown)}{extra}")
    out = {"task": task}
    if task == "orbit":
        out["center"] = _start_point(start.get("center"), "center", where)
        if "radius_m" in start:
            r = start["radius_m"]
            if not (isinstance(r, (int, float)) and not isinstance(r, bool) and r > 0):
                sys.exit(f"{where}: start radius_m is a number of metres above 0")
            out["radius_m"] = float(r)
    elif task == "patrol":
        route = start.get("route")
        if not (isinstance(route, list) and len(route) >= 2):
            sys.exit(f"{where}: a starting patrol's route is [[lon, lat], ...], at least two points")
        out["route"] = [_start_point(q, "route point", where) for q in route]
    return out


def moved_start(start, north_m, east_m):
    """A start table moved `north_m` and `east_m` (a member's offset from its layout's centre)."""
    if north_m == 0 and east_m == 0:
        return dict(start)

    def move(q):
        lat, lon = offset(q[1], q[0], north_m, east_m)
        return [round(lon, 7), round(lat, 7)]

    out = dict(start)
    if "center" in out:
        out["center"] = move(out["center"])
    if "route" in out:
        out["route"] = [move(q) for q in out["route"]]
    return out


SPREAD_KEYS = {
    "slots": {"radius_m", "levels", "level_step_m"},
    "lanes": {"rows", "columns", "width_m", "gap", "levels", "level_step_m"},
}


def _spread_num(t, key, where, default=None, whole=False, low=0.0, low_ok=False):
    v = t.get(key, default)
    if v is None or isinstance(v, bool) or not isinstance(v, (int, float)) or (whole and v != int(v)):
        sys.exit(f"{where}: {key} is a {'whole ' if whole else ''}number")
    if v < low or (v == low and not low_ok):
        sys.exit(f"{where}: {key} is {'at least' if low_ok else 'above'} {low:g}")
    return int(v) if whole else float(v)


def spread_starts(sw, start, n):
    """A swarm's start shared out among its n members (`slots` or `lanes`, "starting tasks"
    above): each member's own start, and how far above the swarm's cruise_alt_m it flies."""
    kind = "slots" if "slots" in sw else "lanes"
    where = f"swarm {sw['id']!r}"
    if "slots" in sw and "lanes" in sw:
        sys.exit(f"{where}: slots or lanes, not both")
    t = sw[kind]
    if not isinstance(t, dict) or set(t) - SPREAD_KEYS[kind]:
        sys.exit(f"{where}: {kind} takes {sorted(SPREAD_KEYS[kind])}")
    levels = _spread_num(t, "levels", where, 1, whole=True, low=1, low_ok=True)
    step = _spread_num(t, "level_step_m", where, 0.0, low=0.0, low_ok=True)
    out = []
    if kind == "slots":
        if start["task"] != "orbit" or "radius_m" not in start:
            sys.exit(f"{where}: slots share out an orbit's ring: start = {{ task = \"orbit\", center = ..., radius_m = ... }}")
        r = _spread_num(t, "radius_m", where)
        ring = start["radius_m"] - r
        if ring <= 0:
            sys.exit(f"{where}: a slot's orbit ({r:g} m) is not inside the ring ({start['radius_m']:g} m)")
        lon0, lat0 = start["center"]
        for k in range(n):
            a = 2 * math.pi * k / n
            lat, lon = offset(lat0, lon0, ring * math.cos(a), ring * math.sin(a))
            out.append(({"task": "orbit", "center": [round(lon, 7), round(lat, 7)], "radius_m": r}, (k % levels) * step))
        return out
    if start["task"] != "patrol" or len(start["route"]) != 2:
        sys.exit(f"{where}: lanes share out a patrol's lane: start = {{ task = \"patrol\", route = [a, b] }}")
    rows = _spread_num(t, "rows", where, whole=True, low=1, low_ok=True)
    cols = _spread_num(t, "columns", where, whole=True, low=1, low_ok=True)
    width = _spread_num(t, "width_m", where, 0.0, low=0.0, low_ok=cols == 1)
    gap = _spread_num(t, "gap", where, 0.1, low=0.0, low_ok=True)
    if gap >= 0.5:
        sys.exit(f"{where}: lanes' gap is a share of a stretch below 0.5")
    if rows * cols != n:
        sys.exit(f"{where}: lanes for {rows} x {cols} members, not {n}")
    (lon_a, lat_a), (lon_b, lat_b) = start["route"]
    north = (lat_b - lat_a) * 111_320.0
    east = (lon_b - lon_a) * 111_320.0 * math.cos(math.radians(lat_a))
    length = math.hypot(north, east)
    if length <= 0:
        sys.exit(f"{where}: lanes need a lane of two different points")
    un, ue = north / length, east / length  # along the lane
    rn, re_ = -ue, un  # across it, to the right of travel
    spacing = width / cols
    for k in range(n):
        r, c = divmod(k, cols)
        across = (c - (cols - 1) / 2) * spacing
        ends = []
        for f in ((r + gap) / rows, (r + 1 - gap) / rows):
            d = f * length
            lat, lon = offset(lat_a, lon_a, un * d + rn * across, ue * d + re_ * across)
            ends.append([round(lon, 7), round(lat, 7)])
        out.append(({"task": "patrol", "route": ends}, (c % levels) * step))
    return out


def start_at(v, start, spec):
    """Where a vehicle with a starting task starts ([lat, lon, alt, heading]): on the task's
    station (an orbit's centre, a patrol's first point, a hold where it spawns); an aircraft at
    the altitude its order flies (its cruise altitude above MSL when over 50 m, else the task
    layer's altitude above its home), a boat on the water."""
    lat, lon, alt, hdg = v["home"]
    if start["task"] == "orbit":
        lon, lat = start["center"]
    elif start["task"] == "patrol":
        (lon, lat), (lon1, lat1) = start["route"][0], start["route"][1]
        hdg = round(_bearing((lat, lon), (lat1, lon1)), 1)
    behavior = spec.get("behavior")
    if behavior in START_AIR_ALT:
        cruise = v.get("cruise_alt_m")
        at = float(cruise) if cruise is not None and (cruise > 50 or cruise < 0) else alt + START_AIR_ALT[behavior]
    else:
        at = 0.0
    return [round(lat, 7), round(lon, 7), round(at, 1), hdg]


# ---- deliveries in the air at the start -----------------------------------------------------
# A scenario's parcel may start aboard a vehicle in the air on its way to its drop zone: the
# previous watch's delivery (the scenario's dispatch file, `aboard = "DRONE 7"` and `progress`, 0
# to 1, default 0.5; docs/design/scenarios.md). The vehicle starts `progress` of the way from the
# parcel's hub to its zone, heading for the zone at the altitude a starting task flies, holding
# there (stand-ins in the air: `start_at`) until the bridge's dispatcher proposes its delivery; its
# home stays where its unit spawns it (its stand at the hub). No order is handed over: its
# delivery is decided in the run, as any is. Read from FLEETMESH_SCENARIO_DIR when it is set.


def scenario_aboard(scenario_dir=None):
    """The scenario's parcels that start aboard a vehicle, each as (parcel, hub, zone) tables from
    its dispatch file; none outside a scenario."""
    d = scenario_dir or os.environ.get("FLEETMESH_SCENARIO_DIR")
    if not d:
        return []
    d = Path(d) if Path(d).is_absolute() else REPO / d
    sc = tomllib.loads((d / "scenario.toml").read_text()) if (d / "scenario.toml").exists() else {}
    path = d / sc.get("dispatch", "dispatch.toml")
    if not path.exists():
        return []
    doc = tomllib.loads(path.read_text())
    hubs = {h["id"]: h for h in doc.get("hub", [])}
    zones = {z["id"]: z for z in doc.get("dropzone", [])}
    out = []
    for p in doc.get("parcel", []):
        if "aboard" not in p:
            continue
        where = f"{path.name}: parcel {p.get('id')!r}"
        if p.get("from") not in hubs or p.get("to") not in zones:
            sys.exit(f"{where}: aboard a vehicle, it leaves a hub of the file for one of its drop zones")
        progress = float(p.get("progress", 0.5))
        if not 0.0 < progress < 1.0:
            sys.exit(f"{where}: progress is between 0 and 1 (how far from its hub to its zone it starts)")
        out.append(({**p, "progress": progress}, hubs[p["from"]], zones[p["to"]]))
    return out


def place_aboard(vehicles, platforms, aboard):
    """Start each vehicle a scenario parcel is aboard in the air on its way (`start_at`): a
    stand-in aircraft with no starting task of its own, named by its callsign. One the fleet does
    not have (a scaled fleet) is left out: the bridge then keeps its parcel at its hub."""
    by_callsign = {v["callsign"]: v for v in vehicles}
    seen = set()
    for p, hub, zone in aboard:
        cs = p["aboard"]
        where = f"parcel {p['id']!r} aboard {cs!r}"
        if cs in seen:
            sys.exit(f"{where}: one parcel aboard each vehicle at the start")
        seen.add(cs)
        v = by_callsign.get(cs)
        if v is None:
            print(f"swarm: {where}: no such vehicle in this fleet; the parcel waits at its hub", file=sys.stderr)
            continue
        spec = platforms[v["platform"]]
        if v["sim"] != "standin" or spec.get("behavior") not in START_AIR_ALT:
            sys.exit(f"{where}: only a stand-in aircraft starts in the air")
        if "start" in v:
            sys.exit(f"{where}: it has a starting task of its own")
        k = p["progress"]
        lat = hub["lat"] + k * (zone["lat"] - hub["lat"])
        lon = hub["lon"] + k * (zone["lon"] - hub["lon"])
        hdg = round(_bearing((hub["lat"], hub["lon"]), (zone["lat"], zone["lon"])), 1)
        alt = v["home"][2]
        cruise = v.get("cruise_alt_m")
        at = float(cruise) if cruise is not None and (cruise > 50 or cruise < 0) else alt + START_AIR_ALT[spec["behavior"]]
        v["start_at"] = [round(lat, 7), round(lon, 7), round(at, 1), hdg]
        # its gripper closed on the parcel (crates/fleetmesh-standins config.rs `parcel_aboard`)
        v["parcel_aboard"] = True
    return vehicles


def swarm_units(fleet):
    """The fleet's units: its `[[unit]]` tables, then one unit per member of each swarm that
    has a count (its platform, or its mix in order, laid out by its layout)."""
    declared = {s["id"] for s in fleet_swarms(fleet)}
    units = list(fleet.get("unit", []))
    for u in units:
        if "swarm" in u and u["swarm"] not in declared:
            sys.exit(f"a unit names swarm {u['swarm']!r}, which no [[swarm]] table declares")
    for sw in fleet.get("swarm", []):
        if "mix" in sw:
            if "platform" in sw:
                sys.exit(f"swarm {sw['id']!r}: platform or mix, not both")
            mix = sw["mix"]
            if not (isinstance(mix, list) and mix and all(isinstance(m, dict) and set(m) == {"platform", "count"} for m in mix)):
                sys.exit(f"swarm {sw['id']!r}: mix is [{{ platform = ..., count = ... }}, ...]")
            members = [m["platform"] for m in mix for _ in range(int(m["count"]))]
            if "count" in sw and int(sw["count"]) != len(members):
                sys.exit(f"swarm {sw['id']!r}: count {sw['count']} is not its mix's {len(members)}")
        elif "platform" in sw:
            members = [sw["platform"]] * int(sw.get("count", 1))
        else:
            continue  # a declaration only: its members are [[unit]] tables naming it
        if not members:
            continue
        start = check_start(sw["start"], f"swarm {sw['id']!r}") if "start" in sw else None
        spread = None
        if ("slots" in sw or "lanes" in sw) and start is None:
            sys.exit(f"swarm {sw['id']!r}: slots and lanes share out a start: give the swarm one")
        if start is not None and ("slots" in sw or "lanes" in sw):
            # the group's area shared out: each member its own station, whatever its layout
            spread = spread_starts(sw, start, len(members))
            if any(up for _, up in spread) and not isinstance(sw.get("cruise_alt_m"), (int, float)):
                sys.exit(f"swarm {sw['id']!r}: levels spread the members above the swarm's cruise_alt_m: give it one")
        elif start is not None:
            # the layout's centre, which each member's start is moved from as its place is
            if sw.get("layout") == "line":
                (lat_a, lon_a), (lat_b, lon_b) = _swarm_point(sw, "from"), _swarm_point(sw, "to")
                ref = ((lat_a + lat_b) / 2, (lon_a + lon_b) / 2)
            else:
                ref = _swarm_point(sw, "center")
        for k, (pid, spawn) in enumerate(zip(members, swarm_spawns(sw, len(members)))):
            unit = {"platform": pid, "spawn": spawn, "swarm": sw["id"]}
            unit.update({k_: sw[k_] for k_ in SWARM_UNIT_KEYS if k_ in sw})
            if spread is not None:
                unit["start"], up = spread[k]
                if up:
                    unit["cruise_alt_m"] = round(float(sw["cruise_alt_m"]) + up, 1)
            elif start is not None:
                north = (spawn[0] - ref[0]) * 111_320.0
                east = (spawn[1] - ref[1]) * 111_320.0 * math.cos(math.radians(ref[0]))
                unit["start"] = moved_start(start, north, east)
            units.append(unit)
    return units


def callsign_prefix(pid, spec):
    """The callsign a platform's vehicles are numbered under ("DRONE 1"): the catalog's
    `callsign` when it has one, else the platform id without its `delivery_` prefix."""
    return str(spec.get("callsign") or pid.removeprefix("delivery_")).upper()


def plan(fleet, platforms):
    """Expand units (and swarms, `swarm_units`) into vehicles with callsign and start pose."""
    vehicles = []
    numbering = {}
    for unit in swarm_units(fleet):
        pid = unit["platform"]
        if pid not in platforms:
            sys.exit(f"unknown platform {pid!r}; see sim/platforms.toml")
        spec = platforms[pid]
        where = f"unit of {pid}" + (f" (swarm {unit['swarm']})" if unit.get("swarm") else "")
        sim = unit.get("sim", spec["sim"])  # a fleet may force stand-ins (load tests)
        if spec["sim"] == "standin":
            # a stand-in-only platform (docs/design/modes.md section 6: a semi, a ship, an
            # airliner): no SITL vehicle, a stand-in behaviour imitating one of the autopilots
            if spec.get("behavior") not in STANDIN_FIRMWARE:
                sys.exit(f"platform {pid!r}: behavior {spec.get('behavior')!r} is not one of the stand-in "
                         f"behaviours ({', '.join(STANDIN_FIRMWARE)}); see sim/platforms.toml")
            if sim != "standin":
                sys.exit(f"{where}: {pid} runs only as a stand-in (it has no SITL vehicle); leave sim out")
        elif spec.get("vehicle") not in VEHICLES:
            sys.exit(f"platform {pid!r}: vehicle {spec.get('vehicle')!r} is not one of the delivery vehicles "
                     f"({', '.join(VEHICLES)}); see sim/platforms.toml")
        if "passengers" in unit:
            n, seats = unit["passengers"], spec.get("seats", 0)
            if not seats:
                sys.exit(f"{where}: passengers on a platform with no seats (sim/platforms.toml `seats`)")
            if not (isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= seats):
                sys.exit(f"{where}: passengers is a count from 0 to the platform's {seats} seats")
            if sim != "standin":
                sys.exit(f'{where}: riders aboard are reported by stand-ins (a SITL vehicle reports none): '
                         f'set sim = "standin"')
        lat0, lon0, alt, hdg = unit["spawn"]
        spacing = unit.get("spacing_m", VEHICLES[spec["vehicle"]][2] if sim == "sitl" else STANDIN_SPACING_M)
        beam = math.radians(hdg + 90)  # line abreast, perpendicular to heading
        start = check_start(unit["start"], where) if "start" in unit else None
        if start is not None:
            if sim != "standin":
                sys.exit(f"{where}: a starting task is for stand-ins (a SITL vehicle starts on its pad): "
                         f'set sim = "standin", or leave the start out and order it in the run')
            if spec.get("behavior") not in (*START_AIR_ALT, *START_WATER):
                sys.exit(f"{where}: a starting task is for aircraft and boats, not a {spec.get('behavior')} "
                         "(spawn it where its task starts and order it in the run)")
            if unit.get("moored"):
                sys.exit(f"{where}: moored and a starting task: a vehicle on its station is not tied up")
        for i in range(unit.get("count", 1)):
            lat, lon = offset(lat0, lon0, spacing * i * math.cos(beam), spacing * i * math.sin(beam))
            prefix = callsign_prefix(pid, spec)
            numbering[prefix] = numbering.get(prefix, 0) + 1
            vehicles.append({
                "platform": pid,
                "callsign": f"{prefix} {numbering[prefix]}",
                "sim": sim,
                "home": [round(lat, 7), round(lon, 7), alt, hdg],
                **{k: spec[k] for k in ("name", "domain", "link")},
                # its own safe stop (the catalog's `land_now`): the bridge flies an aircraft's
                # `hold` as a hold, not a landing where it is
                **({"land_now": spec["land_now"]} if spec.get("land_now") == "hold" else {}),
                # the backup radio (the link emulator fails the vehicle over to it on its own)
                "backup_link": spec.get("backup_link"),
                # SATCOM class from the catalog, for the link emulator (None off satcom)
                "space_class": spec.get("space_class"),
                "cruise_alt_m": unit.get("cruise_alt_m", spec.get("typical_alt_m")),
                "min_turn_radius_m": (round(spec["cruise_mps"] / math.radians(spec["turn_dps"]))
                                      if spec.get("turn_dps") and spec.get("cruise_mps") else None),
            })
            if unit.get("moored"):
                # a stand-in tied up at its pier until it first arms (crates/fleetmesh-standins
                # config.rs `moored`): only when the unit says so, so every other entry is as before
                vehicles[-1]["moored"] = True
            if "passengers" in unit:
                # the riders aboard, which the stand-in reports (crates/fleetmesh-standins
                # config.rs `passengers`): only when the unit says so, so every other entry is as
                # before
                vehicles[-1]["passengers"] = unit["passengers"]
            if "battery_pct" in unit:
                # the charge its pack starts with, % (a vehicle part way through its shift: the
                # stand-ins' config.rs `battery_pct`): only when the unit says so
                pct = unit["battery_pct"]
                if not (isinstance(pct, (int, float)) and not isinstance(pct, bool) and 0 < pct <= 100):
                    sys.exit(f"{where}: battery_pct is the charge it starts with, above 0 and at most 100")
                if sim != "standin":
                    sys.exit(f'{where}: a starting charge is a stand-in\'s (SITL starts full): set sim = "standin"')
                vehicles[-1]["battery_pct"] = float(pct)
            for key in ("release", "batch", "pack_batch"):
                # its software release, its airframe batch and its pack batch (decision rules 25
                # and 26: what a person stands down until inspected; a fault or hazard that is a
                # property of one strikes every vehicle carrying it): only when the unit names them
                if unit.get(key):
                    if not isinstance(unit[key], str):
                        sys.exit(f"{where}: {key} is a name, as a string")
                    vehicles[-1][key] = unit[key]
            if unit.get("suspect"):
                # decision rules 31: which of its release, batch and pack batch a known defect
                # notice names (a bulletin, a recall), so a first fault of it points at the carrier:
                # only when the unit says so
                sus = unit["suspect"] if isinstance(unit["suspect"], list) else [unit["suspect"]]
                if not all(k in ("release", "batch", "pack_batch") and unit.get(k) for k in sus):
                    sys.exit(f"{where}: suspect names which of its release, batch or pack_batch is suspect (one it names)")
                vehicles[-1]["suspect"] = sus
            if unit.get("swarm"):
                # the swarm it belongs to (fleet_swarms): only when it has one, so a fleet without
                # swarms writes the manifest it always did
                vehicles[-1]["swarm"] = unit["swarm"]
            if unit.get("home_hub"):
                # its home base (docs/design/fleet-organisation.md): the hub it belongs to and
                # returns to; without one the bridge takes the hub it starts at
                if not isinstance(unit["home_hub"], str):
                    sys.exit(f"{where}: home_hub is a hub id, as the scenario's dispatch file names it")
                vehicles[-1]["home_hub"] = unit["home_hub"]
            if start is not None:
                # its starting task (decision rules 29), moved with it as its place is, and where
                # it starts: only when it has one, so every other entry is as before
                own = moved_start(start, spacing * i * math.cos(beam), spacing * i * math.sin(beam))
                vehicles[-1]["start"] = own
                vehicles[-1]["start_at"] = start_at(vehicles[-1], own, spec)
    return vehicles


_links = None


def load_links():
    """The link profiles: FLEETMESH_LINKS (as scripts/up.sh hands the link emulator) or
    sim/links.toml. Read once."""
    global _links
    if _links is None:
        path = Path(os.environ.get("FLEETMESH_LINKS") or ROOT / "links.toml")
        if not path.is_absolute():
            path = REPO / path
        _links = tomllib.loads(path.read_text()) if path.exists() else {}
    return _links


def link_profile(pid, spec, links):
    """The profile the link emulator gives a platform (fleetmesh-linkemu's Config::profile_for):
    [platform_profile], else a SATCOM platform's space_class through [space_class_profile],
    else its link class."""
    if pid in links.get("platform_profile", {}):
        return links["platform_profile"][pid]
    if spec.get("link") == "satcom" and spec.get("space_class") in links.get("space_class_profile", {}):
        return links["space_class_profile"][spec["space_class"]]
    return spec.get("link")


def profile_field(links, name, key):
    """A field of a link profile, following `extends` as the emulator does."""
    seen = set()
    while name and name not in seen:
        seen.add(name)
        profile = links.get("class", {}).get(name, {})
        if key in profile:
            return profile[key]
        name = profile.get("extends")
    return None


def lost_link_params(pid, spec, firmware, links=None):
    """The vehicle's lost-link (GCS failsafe) timer from its link profile's `lost_link_s`,
    under its firmware's parameter name: {} when the profile or the firmware has none."""
    links = load_links() if links is None else links
    seconds = profile_field(links, link_profile(pid, spec, links), "lost_link_s")
    name = LOST_LINK_PARAM.get(firmware)
    return {name: seconds} if seconds is not None and name else {}


def standin_params(pid, spec, links=None):
    """A stand-in's ArduPilot parameters over its firmware's defaults: the catalog's
    `standin_params` for its platform (a Puma's RTL_AUTOLAND and hand launch), then what a SITL
    vehicle's defaults file would add for it (the lost-link timer, `lost_link_params`)."""
    firmware = STANDIN_FIRMWARE.get(spec["behavior"])
    return {**(spec.get("standin_params") or {}), **lost_link_params(pid, spec, firmware, links)}


def parse_parm(text):
    """name -> value from an ArduPilot .parm file (comments and blank lines skipped)."""
    out = {}
    for line in text.splitlines():
        fields = line.split("#", 1)[0].replace(",", " ").split()
        if len(fields) >= 2:
            out[fields[0]] = fields[1]
    return out


def sitl_command(v, spec, args, workdir):
    binary, model, _ = VEHICLES[spec["vehicle"]]
    # One merged defaults file (common, then kind, then the lost-link timer for the link
    # profile, then platform params; later layers win), not a comma list of files: ArduPilot
    # keeps only the last file's "every name resolved" flag
    # (AP_Param::read_param_defaults_file), so when the last file had no MAVn_* params the
    # MAVLink channels, created later in boot, missed common.parm's stream rates and streamed
    # their built-in defaults (ArduPlane: ~22 extra msg/s, murmur-yjq).
    layers = [ROOT / "params" / "common.parm", ROOT / "params" / f"{spec['vehicle']}.parm"]
    merged = {}
    for layer in layers:
        if layer.exists():
            merged.update(parse_parm(layer.read_text()))
    merged.update({k: str(val) for k, val in lost_link_params(v.get("platform"), spec, binary).items()})
    merged.update({k: str(val) for k, val in (spec.get("params") or {}).items()})
    defaults_file = workdir / "defaults.parm"
    defaults_file.write_text("".join(f"{k} {val}\n" for k, val in merged.items()))
    defaults = [str(defaults_file)]
    lat, lon, alt, hdg = v["home"]
    cmd = [
        str(BIN / binary),
        "--model", model,
        "--home", f"{lat:.7f},{lon:.7f},{alt},{hdg}",
        "--instance", str(v["instance"]),
        "--sysid", str(v["sysid"]),
        "--speedup", str(args.speedup),
        "--serial0", f"udpclient:{args.bridge_host}:{v['port']}",
    ]
    if defaults:
        cmd += ["--defaults", ",".join(defaults)]
    if not args.keep_eeprom:
        cmd.append("--wipe")
    return cmd


def manifest_doc(vehicles, swarms=(), source=None):
    """The manifest: the vehicles, the fleet's swarms (`fleet_swarms`) when it has any, and the
    fleet file (`fleet_source`) when a vehicle has a starting task (a fleet without either writes
    exactly what it always did)."""
    doc = {"vehicles": vehicles}
    if swarms:
        doc["swarms"] = list(swarms)
    if source is not None and any("start" in v for v in vehicles):
        doc["fleet"] = dict(source)
    return doc


def write_manifest(vehicles, replace, swarms=(), source=None):
    """sim/run/fleet.json, replaced in one step (the bridge re-reads it whenever its mtime
    changes and must never see half of it). `replace`: write it even when it already says
    the same, so its mtime says it is this run's (`--manifest-only`, which up.sh and the
    e2e harnesses run before the bridge; the bridge logs the manifest's age and flags one
    older than a minute as a previous run's); the full launch after it leaves an identical
    file alone, so the bridge doesn't re-read it."""
    manifest = RUN / "fleet.json"
    text = json.dumps(manifest_doc(vehicles, swarms, source), indent=1)
    if not replace and manifest.exists() and manifest.read_text() == text:
        return
    tmp = manifest.with_name("fleet.json.tmp")
    tmp.write_text(text)
    os.replace(tmp, manifest)


def standins_engine():
    """The Rust stand-in engine's binary: FLEETMESH_STANDINS_BIN, else target/release, built (or
    rebuilt when stale) with cargo if cargo is installed; a no-op when it is fresh."""
    if os.environ.get("FLEETMESH_STANDINS_BIN"):
        return os.environ["FLEETMESH_STANDINS_BIN"]
    binary = REPO / "target" / "release" / "fleetmesh-standins"
    cargo = shutil.which("cargo") or str(Path.home() / ".cargo" / "bin" / "cargo")
    if Path(cargo).exists():
        r = subprocess.run([cargo, "build", "--release", "-q", "-p", "fleetmesh-standins"], cwd=REPO)
        if r.returncode != 0:
            sys.exit("building fleetmesh-standins failed")
    if not binary.exists():
        sys.exit(f"missing {binary}; build with: cargo build --release -p fleetmesh-standins")
    return str(binary)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--fleet", default=os.environ.get("FLEETMESH_FLEET", "delivery-demo"),
                    help="fleet name in sim/fleets/ or a path to a fleet .toml")
    ap.add_argument("--location", help="deprecated alias for --fleet")
    ap.add_argument("--bridge-host", default="127.0.0.1")
    ap.add_argument("--base-port", type=int, default=int(os.environ.get("FLEETMESH_BASE_PORT", 14560)),
                    help="vehicle i sends to base_port + i (default FLEETMESH_BASE_PORT or 14560)")
    ap.add_argument("--instance-base", type=int, default=int(os.environ.get("FLEETMESH_SITL_INSTANCE_BASE", 0)),
                    help="first SITL instance number (its TCP ports are 5760 + 10*instance); "
                         "a second stack beside the default one needs its own range")
    ap.add_argument("--speedup", type=float, default=1.0)
    ap.add_argument("--keep-eeprom", action="store_true",
                    help="keep params/missions between runs")
    ap.add_argument("--count-only", action="store_true", help="print the number of vehicles and exit")
    ap.add_argument("--manifest-only", action="store_true",
                    help="write sim/run/fleet.json and exit (for the link emulator, before the vehicles start)")
    ap.add_argument("--sitl-instances", action="store_true",
                    help="print SITL instance numbers (comma list) and exit; for tidewater drive")
    args = ap.parse_args()

    platforms = load_platforms()
    fleet = load_fleet(args.location or args.fleet)
    vehicles = place_aboard(plan(fleet, platforms), platforms, scenario_aboard())
    swarms = fleet_swarms(fleet)
    for i, v in enumerate(vehicles):
        # uid: unique across the fleet, what the API and console key on. sysid: the MAVLink system
        # ID, one byte and unique only per link (each vehicle has its own port), so it wraps.
        # 1..250 keeps clear of the bridge's GCS IDs (255, 190).
        v["uid"] = i + 1
        v["sysid"] = i % 250 + 1
        v["port"] = args.base_port + i
    sitl = [v for v in vehicles if v["sim"] == "sitl"]
    standins = [v for v in vehicles if v["sim"] == "standin"]
    for inst, v in enumerate(sitl):
        v["instance"] = args.instance_base + inst  # SITL -I: offsets its TCP/sim ports; SERIAL1 = 5762 + 10*inst

    if args.count_only:
        print(len(vehicles))
        return
    if args.sitl_instances:
        print(",".join(str(v["instance"]) for v in sitl))
        return

    RUN.mkdir(exist_ok=True)
    write_manifest(vehicles, replace=args.manifest_only, swarms=swarms, source=fleet_source(args.location or args.fleet))
    if args.manifest_only:
        return

    for b in {VEHICLES[platforms[v["platform"]]["vehicle"]][0] for v in sitl}:
        if not (BIN / b).exists():
            sys.exit(f"missing {BIN / b}; build with: make setup")
    engine = standins_engine() if standins else None

    procs = []
    for v in sitl:
        spec = platforms[v["platform"]]
        workdir = RUN / f"{v['sysid']:03d}-{v['platform']}"
        workdir.mkdir(parents=True, exist_ok=True)
        log = open(workdir / "sitl.log", "w")
        procs.append(subprocess.Popen(sitl_command(v, spec, args, workdir), cwd=workdir, stdout=log,
                                      stderr=subprocess.STDOUT, start_new_session=True))
        print(f"sysid {v['sysid']:3d}  {v['callsign']:12s} {v['name']}  (SITL, udp {v['port']})")
    if standins:
        cfg = RUN / "standins.json"
        # params: the catalog's stand-in parameters, then what a SITL vehicle's defaults file
        # would add for it (the lost-link timer)
        cfg.write_text(json.dumps({"bridge_host": args.bridge_host, "vehicles": [
            {**v, "spec": platforms[v["platform"]],
             "params": standin_params(v["platform"], platforms[v["platform"]])}
            for v in standins]}))
        log = open(RUN / "standins.log", "w")
        procs.append(subprocess.Popen([engine, str(cfg)],
                                      stdout=log, stderr=subprocess.STDOUT, start_new_session=True))
        for v in standins:
            print(f"sysid {v['sysid']:3d}  {v['callsign']:12s} {v['name']}  (stand-in, udp {v['port']})")

    def shutdown(*_):
        for p in procs:
            # CONT after TERM: a stopped process acts on its TERM only once continued
            for sig in (signal.SIGTERM, signal.SIGCONT):
                try:
                    os.killpg(p.pid, sig)
                except ProcessLookupError:
                    pass
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    print(f"{len(vehicles)} vehicles ({len(sitl)} SITL, {len(standins)} stand-in). Ctrl-C to stop.")
    while True:
        for p in procs:
            if p.poll() is not None:
                print(f"a simulator exited with {p.returncode}; see sim/run/*/sitl.log or sim/run/standins.log")
                shutdown()
        time.sleep(1)


if __name__ == "__main__":
    main()
