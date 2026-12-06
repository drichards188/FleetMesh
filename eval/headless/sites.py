"""A scenario with more sites, fitted to its place: its drone hubs copied, each copy with the fleet,
stands, pads, packs and demand of the hub it copies, where a declared set of constraints allows.

    python -m eval.headless.sites harbour-city --sites 4 --out /tmp/hc4     # writes the scenario there
    python -m eval.headless.sites harbour-city --sites 9 --out /tmp/hc9 --set hub.spacing_m=1200

Why (docs/DECISIONS.md, 2026-12-05): `--scale` multiplies the vehicles on the same hubs, so at x4
harbour-city stands about 96 drones on one hub and the result is about one overcrowded hub. Real
operators grow by sites (Wing's nests hold up to 24 aircraft and 400 deliveries a day each, and
its Houston approval is for up to 75 nests; Manna peaks at about 50 deliveries an hour per site).
`sites = N` holds each hub's fleet and workload at the scale-1 numbers and multiplies the hubs.

The fitter is driven by a spec, not by constants here (sim/sites.toml has the defaults and says
what each value means; a scenario's own sites.toml changes any; `--set` one):

- **Constraints** a new hub and its drop zones must satisfy (`[hub]`, `[zone]`): on land with data
  in the grids, level, on the land the hub it copies stands on, inside the approved area by a
  margin, clear of no-go and restricted areas, `spacing_m` from every other hub, no drop zone in
  its landing zone; each drop zone where the original could stand. A copy's place is the nearest
  point of a lattice over the approved area to the scenario's own copied hubs that meets them all,
  copy 2 of each hub, then copy 3, ..., so the hubs of `sites = 2` are those of `sites = 4` and the
  network grows outward from the scenario's own sites. Nothing is random: the same on every seed.
- **Outcomes** the network should achieve (`[outcomes]`): the number of sites; the hubs a site has
  (each hub whose vehicles all fly: harbour-city's Marina pads and Pier 39 pads; its car kerb and
  boat dock stay once, at their own places, as a kerb is placed by roads and a dock by a shore this
  generator does not know); each new site's fleet (its hubs' own units, another hub's, or stated
  counts); its orders an hour; the share of the original's drop zones each copy places within its
  fleet's reach; the share of the approved land within reach of a hub.
- **Location** from the scenario: its areas (scenario.toml `areas`) and its baked land/water and
  surface grids (scenario.toml `[terrain]`); a scenario that names no grid cannot be fitted.

The fit report (`fit` in sites.json, `sites_fit` in run.json) says how many sites were asked and
placed and at what spacing, which constraints turned candidate points away (`bound`, most first),
and each outcome asked against what was got. Short of an outcome, the fitter writes the best fit
it found (whole sites only) and says by how much it fell short; with `strict = true` it fails.

What a copy is: its drop zones are one for each zone the copied hub's demand draws from, of the
same kind, approval, radius, surface, `populated` and dock level, at the same distance, the
original's pattern turned as a whole to the turn that leaves the most zones where the original
could stand (a zone still left over turned on its own, then its distance stretched), so flight
times, energy, prices and the far zones' energy holds are the original's; a zone that belongs to
its hub (a pad with `hub = ...`) moves with it. Its fleet is each unit based at the copied hub,
again, with the copy as its `home_hub` and its spawn moved with the hub (at the surface's height
there, as the original stands at its own). Its demand: the demand file's `hubs` list names the
copy as often as the original (or as the outcome asks), and the rate rises in proportion to the
list, so every hub gets the orders an hour it had at scale 1; its zones, mass range and due time
are the original's, the priority mix the scenario's; the scenario's fixed parcels from the copied
hub are copied too, but not one that starts aboard a vehicle. The scenario's events (a crowd at a
zone, link and GNSS events) and its other traffic stay where they are written, as `--scale` leaves
them, and the company's traffic receivers stay at the world's hubs (sim/hubs.toml): a copy more
than their 2 km Remote ID range from them hears no Remote ID of its own.

`write` makes a directory the bridge and scripts/scenario_spec.py read in place of
sim/scenarios/<name>/ (`FLEETMESH_SCENARIO_DIR`, `--scenario-dir`): scenario.toml and the events,
traffic and reference files as they are, the areas, the new dispatch and fleet files, `sites.json`
(the spec as used, what was placed and the fit report) and `sites.geojson` (the hubs and zones, to
look at). With `sites = 1` nothing is written: the scenario runs as it is.
"""

from __future__ import annotations

import argparse
import copy
import gzip
import json
import math
import shutil
import statistics
import sys
import tomllib
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import REPO

SCENARIOS = REPO / "sim" / "scenarios"
SPEC_DEFAULTS = REPO / "sim" / "sites.toml"
SPEC_FILE = "sites.toml"        # a scenario's own, beside its scenario.toml
M_PER_DEG = 111_320.0
MAX_RANGE_FRAC = 0.7            # the dispatcher's default (crates/fleetmesh-decide dispatch.rs)

# what each constraint and outcome is called in the fit report, for the summary line
WHAT = {
    "hub.spacing_m": "too near another hub",
    "hub.inside_approved_m": "not far enough inside the approved area",
    "hub.same_land": "not on the land the hub it copies stands on",
    "hub.clear_of": "too near a no-go or restricted area",
    "hub.covered": "outside the grids' data",
    "hub.surface": "its zone or a stand not on land",
    "hub.level_m": "not level",
    "hub.keep_out": "a drop zone or hub inside its zone",
    "zone.inside_approved_m": "a drop zone with no place inside the approved area",
    "zone.no_go_clear_m": "a drop zone with no place clear of no-go areas",
    "zone.restricted_clear_m": "a drop zone with no place clear of restricted areas",
    "zone.apart_m": "a drop zone with no place clear of other zones",
    "zone.land_ring_m": "a land drop zone with no place on land",
    "zone.dock_depth_m": "a dock with no deep enough water",
    "zone.dock_shore_m": "a dock with no shore near",
    "zone.route_clear_m": "a drop zone with no clear way from the hub",
    "outcomes.zones_in_range": "a drop zone with no place within its fleet's reach",
}


class SitesError(ValueError):
    pass


# ---- the spec ---------------------------------------------------------------------------------

# a setting whose default is a string may also be one of these
ALSO = {"outcomes.copy": list, "outcomes.demand_per_site_per_hour": (int, float)}


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _keys(d: dict[str, Any], path: str = "") -> list[str]:
    out = []
    for k, v in d.items():
        out += _keys(v, f"{path}{k}.") if isinstance(v, dict) and v else [f"{path}{k}"]
    return out


def _merge(into: dict[str, Any], over: dict[str, Any], where: str, path: str = "") -> None:
    """`over`'s settings into `into`, each one `into` has and of its kind."""
    for k, v in over.items():
        key = f"{path}{k}"
        if k not in into:
            raise SitesError(f"{where}: no setting {key!r} (the settings: {', '.join(_keys(into, path))})")
        d = into[k]
        if isinstance(d, dict) and d:
            if not isinstance(v, dict):
                raise SitesError(f"{where}: {key} is a table of settings ({', '.join(_keys(d, key + '.'))})")
            _merge(d, v, where, key + ".")
            continue
        also = ALSO.get(key)
        ok = (isinstance(d, bool) and isinstance(v, bool)
              or isinstance(d, int) and not isinstance(d, bool) and isinstance(v, int) and not isinstance(v, bool)
              or isinstance(d, float) and _num(v)
              or isinstance(d, str) and isinstance(v, str)
              or isinstance(d, list) and isinstance(v, list)
              or isinstance(d, dict) and isinstance(v, dict)
              or also is not None and isinstance(v, also) and not isinstance(v, bool))
        if not ok:
            raise SitesError(f"{where}: {key} = {v!r} is not of its kind (the default is {d!r})")
        into[k] = float(v) if isinstance(d, float) else v


def _nest(key: str, value: Any) -> dict[str, Any]:
    out: dict[str, Any] = value
    for part in reversed(key.split(".")):
        out = {part: out}
    return out


def load_spec(sdir: Path, overrides: dict[str, Any] | None = None, sites: int | None = None,
              strict: bool | None = None) -> dict[str, Any]:
    """The spec a scenario is fitted to: sim/sites.toml's defaults, the scenario's own sites.toml
    over them, then `overrides` (`hub.spacing_m` or `sites.hub.spacing_m`: value), `sites` and
    `strict`. `from` says where each layer came from."""
    spec = tomllib.loads(SPEC_DEFAULTS.read_text())
    layers = [str(SPEC_DEFAULTS.relative_to(REPO))]
    own = Path(sdir) / SPEC_FILE
    if own.exists():
        _merge(spec, tomllib.loads(own.read_text()), str(own))
        layers.append(str(own))
    for k, v in (overrides or {}).items():
        k = k.removeprefix("sites.")
        _merge(spec, _nest(k, v), f"--set sites.{k}")
        layers.append(f"sites.{k} = {v!r}")
    if sites is not None:
        spec["outcomes"]["sites"] = int(sites)
    if strict is not None:
        spec["strict"] = bool(strict)
    _check(spec)
    spec["from"] = layers
    return spec


def _check(spec: dict[str, Any]) -> None:
    h, z, o, s = spec["hub"], spec["zone"], spec["outcomes"], spec["search"]
    bad = []
    if h["surface"] != "land":
        bad.append(f"hub.surface is \"land\" (the only kind placed yet), not {h['surface']!r}")
    if not set(h["clear_of"]) <= {"no_go", "restricted"}:
        bad.append(f"hub.clear_of lists area kinds, no_go and restricted, not {h['clear_of']!r}")
    if not set(h["keep_out"]) <= {"dropzone", "hub"}:
        bad.append(f"hub.keep_out lists dropzone and hub, not {h['keep_out']!r}")
    for sect, d in (("hub", h), ("zone", z), ("search", s)):
        for k, v in d.items():
            if _num(v) and v < 0:
                bad.append(f"{sect}.{k} is not below 0")
    if not z["stretch"] or not all(_num(x) and x > 0 for x in z["stretch"]):
        bad.append("zone.stretch is a list of factors above 0")
    if z["turn_step_deg"] <= 0 or s["lattice_m"] <= 0 or s["ring_points"] < 4:
        bad.append("zone.turn_step_deg and search.lattice_m are above 0, search.ring_points 4 or more")
    if not 1 <= o["sites"] <= s["max_sites"]:
        bad.append(f"outcomes.sites is 1 to search.max_sites ({s['max_sites']}), not {o['sites']}")
    if not (o["copy"] == "air" or isinstance(o["copy"], list) and o["copy"]
            and all(isinstance(x, str) for x in o["copy"])):
        bad.append(f"outcomes.copy is \"air\" or a list of hub ids, not {o['copy']!r}")
    dps = o["demand_per_site_per_hour"]
    if not (dps == "original" or _num(dps) and dps >= 0):
        bad.append(f"outcomes.demand_per_site_per_hour is \"original\" or orders an hour, not {dps!r}")
    for k in ("zones_in_range", "coverage"):
        if not 0.0 <= o[k] <= 1.0:
            bad.append(f"outcomes.{k} is a share, 0 to 1")
    if o["coverage_m"] < 0:
        bad.append("outcomes.coverage_m is not below 0")
    if bad:
        raise SitesError("; ".join(bad))


# ---- geometry (flat earth about a point: the area is a few kilometres across) ------------------

def offset(lat: float, lon: float, north_m: float, east_m: float) -> tuple[float, float]:
    """The point (north, east) metres from (lat, lon): the exact inverse of `delta_m`."""
    lat1 = lat + north_m / M_PER_DEG
    return lat1, lon + east_m / (M_PER_DEG * math.cos(math.radians((lat + lat1) / 2)))


def moved(p: tuple[float, float], frm: tuple[float, float], to: tuple[float, float]) -> tuple[float, float]:
    """`p` carried with its hub from `frm` to `to`: the same metres north and east of it."""
    return offset(to[0], to[1], *delta_m(frm, p))


def delta_m(a: tuple[float, float], b: tuple[float, float]) -> tuple[float, float]:
    """(north, east) metres from a to b, each (lat, lon)."""
    mid = math.radians((a[0] + b[0]) / 2)
    return (b[0] - a[0]) * M_PER_DEG, (b[1] - a[1]) * M_PER_DEG * math.cos(mid)


def dist_m(a: tuple[float, float], b: tuple[float, float]) -> float:
    n, e = delta_m(a, b)
    return math.hypot(n, e)


def bearing_deg(a: tuple[float, float], b: tuple[float, float]) -> float:
    n, e = delta_m(a, b)
    return math.degrees(math.atan2(e, n)) % 360


def polar(origin: tuple[float, float], r_m: float, bearing: float) -> tuple[float, float]:
    t = math.radians(bearing)
    return offset(origin[0], origin[1], r_m * math.cos(t), r_m * math.sin(t))


# ---- the grids --------------------------------------------------------------------------------

class Grid:
    """A baked grid (eval/headless/bake_world.py): a JSON header line, then little-endian i16
    values, nearest cell."""

    def __init__(self, path: Path):
        import numpy as np
        raw = gzip.open(path).read()
        nl = raw.index(b"\n")
        self.h = json.loads(raw[:nl])
        self.a = np.frombuffer(raw[nl + 1:], dtype="<i2").reshape(self.h["nlat"], self.h["nlon"])
        self.path = path

    def at(self, lat: float, lon: float) -> float | None:
        h = self.h
        i = round((lat - h["lat0"]) / h["dlat"])
        j = round((lon - h["lon0"]) / h["dlon"])
        if not (0 <= i < h["nlat"] and 0 <= j < h["nlon"]):
            return None
        v = int(self.a[i, j])
        return None if v == h["nodata"] else v * h["scale"]

    def extent(self) -> tuple[float, float, float, float]:
        """(south, west, north, east) of the cells with data."""
        import numpy as np
        rows, cols = np.nonzero(self.a != self.h["nodata"])
        h = self.h
        return (h["lat0"] + rows.min() * h["dlat"], h["lon0"] + cols.min() * h["dlon"],
                h["lat0"] + rows.max() * h["dlat"], h["lon0"] + cols.max() * h["dlon"])


class Terrain:
    """Land and water from a land/water grid (water depth in metres: above 0 water, else land; no
    data outside the area the run has terrain, tide, current and wind for) and the surface's
    height from a surface grid."""

    def __init__(self, water: Path, surface: Path):
        self.water = Grid(water)
        self.surface = Grid(surface)
        self._masses = None

    def depth(self, p: tuple[float, float]) -> float | None:
        return self.water.at(*p)

    def _labels(self):
        if self._masses is None:
            from scipy import ndimage
            a, h = self.water.a, self.water.h
            self._masses, _ = ndimage.label((a != h["nodata"]) & (a <= 0))
        return self._masses

    def landmass(self, p: tuple[float, float], around_m: float = 0.0) -> int:
        """The connected land a point stands on (0: water or no data). With `around_m`, the land
        with the most cells within that distance (a pier's cells need not join the shore's)."""
        import numpy as np
        lab = self._labels()
        h = self.water.h
        i = round((p[0] - h["lat0"]) / h["dlat"])
        j = round((p[1] - h["lon0"]) / h["dlon"])
        if not (0 <= i < h["nlat"] and 0 <= j < h["nlon"]):
            return 0
        if around_m <= 0:
            return int(lab[i, j])
        di = max(1, round(around_m / (h["dlat"] * M_PER_DEG)))
        dj = max(1, round(around_m / (h["dlon"] * M_PER_DEG * math.cos(math.radians(p[0])))))
        win = lab[max(0, i - di):i + di + 1, max(0, j - dj):j + dj + 1]
        vals, counts = np.unique(win[win > 0], return_counts=True)
        return int(vals[np.argmax(counts)]) if len(vals) else 0

    def land(self, p: tuple[float, float]) -> bool:
        d = self.depth(p)
        return d is not None and d <= 0

    def height(self, p: tuple[float, float]) -> float | None:
        return self.surface.at(*p)


def _found(v: str, sdir: Path) -> Path:
    p = Path(v)
    if p.is_absolute():
        return p
    return REPO / p if (REPO / p).exists() else sdir / p


def grids(sdir: Path, scenario: dict[str, Any], spec: dict[str, Any]) -> tuple[Path, Path]:
    """The land/water and surface grids a scenario is fitted on: the spec's `location`, else the
    scenario's own (scenario.toml [terrain] `land_water`, `surface`)."""
    t = scenario.get("terrain") or {}
    loc = spec["location"]
    lw, sf = loc["land_water"] or t.get("land_water"), loc["surface"] or t.get("surface")
    if not lw or not sf:
        missing = " and ".join(k for k, v in (("land_water", lw), ("surface", sf)) if not v)
        raise SitesError(f"{scenario.get('name') or Path(sdir).name} names no {missing} grid to fit sites on: give "
                         f"its scenario.toml [terrain] land_water and surface (baked grids, eval/headless/bake_world.py), "
                         f"or location.land_water and location.surface in its sites.toml")
    out = (_found(lw, sdir), _found(sf, sdir))
    for p in out:
        if not p.exists():
            raise SitesError(f"no grid {p}")
    return out


# ---- the areas --------------------------------------------------------------------------------

@dataclass
class Poly:
    id: str
    kind: str
    rings: list[list[tuple[float, float]]]  # (lat, lon); the first the outer ring, then holes


def _inside_ring(p: tuple[float, float], ring: list[tuple[float, float]]) -> bool:
    lat, lon = p
    inside = False
    n = len(ring)
    for k in range(n):
        (la1, lo1), (la2, lo2) = ring[k], ring[(k + 1) % n]
        if (la1 > lat) != (la2 > lat):
            x = lo1 + (lat - la1) * (lo2 - lo1) / (la2 - la1)
            if lon < x:
                inside = not inside
    return inside


def _seg_dist_m(p: tuple[float, float], a: tuple[float, float], b: tuple[float, float]) -> float:
    an, ae = delta_m(p, a)
    bn, be = delta_m(p, b)
    dn, de = bn - an, be - ae
    L = dn * dn + de * de
    t = 0.0 if L == 0 else max(0.0, min(1.0, -(an * dn + ae * de) / L))
    return math.hypot(an + t * dn, ae + t * de)


def inside(p: tuple[float, float], poly: Poly) -> bool:
    return _inside_ring(p, poly.rings[0]) and not any(_inside_ring(p, h) for h in poly.rings[1:])


def edge_m(p: tuple[float, float], poly: Poly) -> float:
    return min(_seg_dist_m(p, r[k], r[(k + 1) % len(r)]) for r in poly.rings for k in range(len(r)))


class Areas:
    """A scenario's areas (its `areas` directory's GeoJSON): the approved operating area, no-go
    and restricted areas (whatever their hours: a copy is placed clear of them all day)."""

    def __init__(self, polys: list[Poly], fallback: tuple[float, float, float, float] | None = None):
        self.approved = [p for p in polys if p.kind == "approved"]
        self.no_go = [p for p in polys if p.kind == "no_go"]
        self.restricted = [p for p in polys if p.kind == "restricted"]
        if not self.approved:
            if fallback is None:
                raise SitesError("the scenario has no approved area and no grid extent to place sites in")
            s, w, n, e = fallback
            self.approved = [Poly("grid", "approved", [[(s, w), (s, e), (n, e), (n, w)]])]

    @classmethod
    def load(cls, directory: Path, fallback: tuple[float, float, float, float] | None = None) -> "Areas":
        polys: list[Poly] = []
        for f in sorted(Path(directory).glob("*.geojson")) if Path(directory).is_dir() else []:
            doc = json.loads(f.read_text())
            for feat in doc.get("features") or []:
                pr = feat.get("properties") or {}
                g = feat.get("geometry") or {}
                shapes = ([g.get("coordinates")] if g.get("type") == "Polygon" else
                          g.get("coordinates") if g.get("type") == "MultiPolygon" else [])
                for shape in shapes or []:
                    rings = [[(float(c[1]), float(c[0])) for c in ring] for ring in shape]
                    polys.append(Poly(str(pr.get("id")), str(pr.get("kind")), rings))
        return cls(polys, fallback)

    def of(self, kinds: list[str]) -> list[Poly]:
        return [p for k in kinds for p in {"no_go": self.no_go, "restricted": self.restricted}.get(k, [])]

    def bbox(self) -> tuple[float, float, float, float]:
        pts = [q for p in self.approved for q in p.rings[0]]
        return (min(q[0] for q in pts), min(q[1] for q in pts), max(q[0] for q in pts), max(q[1] for q in pts))

    def in_approved(self, p: tuple[float, float], margin_m: float) -> bool:
        return any(inside(p, a) and edge_m(p, a) >= margin_m for a in self.approved)

    def clear(self, p: tuple[float, float], polys: list[Poly], margin_m: float) -> bool:
        return all(not inside(p, a) and edge_m(p, a) >= margin_m for a in polys)


# ---- the scenario -----------------------------------------------------------------------------

@dataclass
class Source:
    """A scenario's files as read."""
    dir: Path
    scenario: dict[str, Any]
    dispatch: dict[str, Any]
    fleet: dict[str, Any]
    platforms: dict[str, Any]

    @classmethod
    def load(cls, directory: Path) -> "Source":
        d = Path(directory)
        sc = tomllib.loads((d / "scenario.toml").read_text())
        dispatch = tomllib.loads((d / (sc.get("dispatch") or "dispatch.toml")).read_text())
        fleet = tomllib.loads((d / (sc.get("fleet") or "fleet.toml")).read_text())
        platforms = tomllib.loads((REPO / "sim" / "platforms.toml").read_text())
        return cls(d, sc, dispatch, fleet, platforms)

    def hubs(self) -> dict[str, dict[str, Any]]:
        return {h["id"]: h for h in self.dispatch.get("hub") or []}

    def zones(self) -> dict[str, dict[str, Any]]:
        return {z["id"]: z for z in self.dispatch.get("dropzone") or []}

    def units_at(self, hub: str) -> list[dict[str, Any]]:
        return [u for u in self.fleet.get("unit") or [] if u.get("home_hub") == hub]

    def copied_hubs(self, which: str | list[str] = "air") -> list[str]:
        """The hubs a site has, in file order: those named, or ("air") those whose vehicles are all
        aircraft."""
        hubs = self.hubs()
        if which != "air":
            unknown = [h for h in which if h not in hubs]
            if unknown:
                raise SitesError(f"outcomes.copy names no hub {', '.join(unknown)} (hubs: {', '.join(hubs)})")
            return [h for h in hubs if h in which]
        out = []
        for h in hubs:
            units = self.units_at(h)
            if units and all((self.platforms.get(u.get("platform")) or {}).get("domain") == "air" for u in units):
                out.append(h)
        return out

    def demand_zones(self, hub: str) -> list[str]:
        dm = self.dispatch.get("demand") or {}
        return list((dm.get("zones_by_hub") or {}).get(hub) or dm.get("zones") or [])

    def reach_m(self, units: list[dict[str, Any]]) -> float:
        """The farthest a unit's vehicles go out and back on the dispatcher's share of their
        endurance (`max_range_frac`): the reach the original's zones are judged by."""
        frac = float((self.dispatch.get("dispatch") or {}).get("max_range_frac", MAX_RANGE_FRAC))
        out = 0.0
        for u in units:
            p = self.platforms.get(u.get("platform")) or {}
            if "cruise_mps" not in p or "endurance_h" not in p:
                return math.inf
            out = max(out, float(p["cruise_mps"]) * float(p["endurance_h"]) * 3600.0 * frac / 2)
        return out


def stands(unit: dict[str, Any]) -> list[tuple[float, float]]:
    """Where a unit's vehicles stand, as sim/swarm.py plan() lines them up (its `offset`)."""
    lat0, lon0, _alt, hdg = unit["spawn"]
    beam = math.radians(hdg + 90)
    sp = float(unit.get("spacing_m", 0.0))
    k = M_PER_DEG * math.cos(math.radians(lat0))
    return [(lat0 + sp * i * math.cos(beam) / M_PER_DEG, lon0 + sp * i * math.sin(beam) / k)
            for i in range(int(unit.get("count", 1)))]


# ---- placing ----------------------------------------------------------------------------------

@dataclass
class Placed:
    id: str
    copy_of: str
    k: int
    at: tuple[float, float]
    zones: list[dict[str, Any]] = field(default_factory=list)
    # each original zone's id to its copy's
    zone_map: dict[str, str] = field(default_factory=dict)
    report: dict[str, Any] = field(default_factory=dict)


class Placer:
    def __init__(self, src: Source, terrain: Terrain, areas: Areas, spec: dict[str, Any]):
        self.src = src
        self.t = terrain
        self.areas = areas
        self.spec = spec
        self.H, self.Z, self.O, self.S = spec["hub"], spec["zone"], spec["outcomes"], spec["search"]
        self.hubs: dict[str, tuple[tuple[float, float], float]] = {
            h["id"]: ((float(h["lat"]), float(h["lon"])), float(h.get("radius_m", 50.0)))
            for h in src.dispatch.get("hub") or []}
        self.zone_pts: list[tuple[float, float]] = [(float(z["lat"]), float(z["lon"])) for z in src.zones().values()]
        self.bases = src.copied_hubs(self.O["copy"])
        self.fleets = {b: self._fleet(b) for b in self.bases}
        # the land each copied hub stands on: its copies stand on the same (a city's hubs on its
        # own ground, not across the water on a headland)
        self.mass = {b: terrain.landmass(self.hubs[b][0], self.H["home_land_m"]) for b in self.bases}
        # candidate points turned away, by the constraint that turned each away first
        self.pushed: Counter = Counter()

    def _fleet(self, base: str) -> tuple[list[dict[str, Any]], tuple[float, float]]:
        """The units a copy of `base` has, and the hub their spawns stand round (outcomes.fleet)."""
        want = (self.O["fleet"] or {}).get(base)
        unknown = [h for h in (self.O["fleet"] or {}) if h not in self.bases]
        if unknown:
            raise SitesError(f"outcomes.fleet names {', '.join(unknown)}, not a hub a site has ({', '.join(self.bases)})")
        frm = want if isinstance(want, str) else base
        if frm not in self.hubs:
            raise SitesError(f"outcomes.fleet: no hub {frm!r} to take {base}'s fleet from")
        units = [copy.deepcopy(u) for u in self.src.units_at(frm)]
        if isinstance(want, dict):
            plats = Counter(u.get("platform") for u in units)
            for plat, n in want.items():
                if plats.get(plat) != 1 or not isinstance(n, int) or n < 0:
                    raise SitesError(f"outcomes.fleet.{base}.{plat}: a count, 0 or more, of a platform {base} has one "
                                     f"unit of ({', '.join(sorted(map(str, plats)))})")
            units = [{**u, "count": want.get(u.get("platform"), u.get("count", 1))} for u in units]
            units = [u for u in units if int(u.get("count", 1)) > 0]
        elif want is not None and not isinstance(want, str):
            raise SitesError(f"outcomes.fleet.{base} is a hub id or a table of platform counts")
        if not units:
            raise SitesError(f"a copy of {base} would have no vehicles")
        return units, self.hubs[frm][0]

    # -- a hub --
    def hub_problem(self, base: str, at: tuple[float, float]) -> tuple[str, str] | None:
        """The constraint a copy of `base` at `at` fails first, and why (None: none, its zones
        aside)."""
        H = self.H
        h = self.src.hubs()[base]
        bat = (float(h["lat"]), float(h["lon"]))
        radius = float(h.get("radius_m", 50.0))
        for other, (q, _r) in self.hubs.items():
            if dist_m(at, q) < H["spacing_m"]:
                return "hub.spacing_m", f"within {H['spacing_m']:g} m of {other}"
        if not self.areas.in_approved(at, H["inside_approved_m"]):
            return "hub.inside_approved_m", f"not {H['inside_approved_m']:g} m inside the approved area"
        if H["same_land"] and (not self.mass.get(base) or self.t.landmass(at) != self.mass[base]):
            return "hub.same_land", "not on the land the hub it copies stands on"
        if not self.areas.clear(at, self.areas.of(H["clear_of"]), H["clear_m"]):
            return "hub.clear_of", f"within {H['clear_m']:g} m of a {' or '.join(H['clear_of'])} area"
        ring = int(self.S["ring_points"])
        foot = [at] + [polar(at, radius, b * 360.0 / ring) for b in range(ring)]
        units, frm = self.fleets[base]
        for u in units:
            foot += [moved(p, frm, at) for p in stands(u)]
        for z in self.src.zones().values():
            if z.get("hub") == base:
                foot.append(moved((float(z["lat"]), float(z["lon"])), bat, at))
        depths = [self.t.depth(p) for p in foot]
        if any(d is None for d in depths):
            return "hub.covered", "part of it is outside the grids' data"
        if any(d > 0 for d in depths):
            return "hub.surface", "its zone or a stand is not on land"
        hs = [self.t.height(p) for p in foot]
        if any(x is None for x in hs):
            return "hub.covered", "part of it is outside the surface grid's data"
        if max(hs) - min(hs) > H["level_m"]:
            return "hub.level_m", f"not level (the surface varies more than {H['level_m']:g} m across it)"
        if "dropzone" in H["keep_out"]:
            for q in self.zone_pts:
                if dist_m(at, q) < radius + H["keep_out_m"]:
                    return "hub.keep_out", "a drop zone is inside its zone"
        if "hub" in H["keep_out"]:
            for other, (q, r) in self.hubs.items():
                if dist_m(at, q) < radius + r + H["keep_out_m"]:
                    return "hub.keep_out", f"{other}'s zone reaches into its own"
        return None

    # -- a zone --
    def zone_problem(self, z: dict[str, Any], p: tuple[float, float], hub_at: tuple[float, float], hub_r: float,
                     taken: list[tuple[float, float]], reach: float = math.inf) -> str | None:
        """The constraint a drop zone at `p` fails first (None: none)."""
        Z = self.Z
        r = float(z.get("radius_m", 4.0))
        if not self.areas.in_approved(p, Z["inside_approved_m"]):
            return "zone.inside_approved_m"
        if not self.areas.clear(p, self.areas.no_go, Z["no_go_clear_m"]):
            return "zone.no_go_clear_m"
        if not self.areas.clear(p, self.areas.restricted, Z["restricted_clear_m"]):
            return "zone.restricted_clear_m"
        if "dropzone" in self.H["keep_out"]:
            for (q, rr) in list(self.hubs.values()) + [(hub_at, hub_r)]:
                if dist_m(p, q) < rr + self.H["keep_out_m"]:
                    return "hub.keep_out"
        for q in self.zone_pts + taken:
            if dist_m(p, q) < Z["apart_m"]:
                return "zone.apart_m"
        ring = [polar(p, r + Z["land_ring_m"], b * 45.0) for b in range(8)]
        if z.get("surface", "land") == "water":
            if not all((self.t.depth(q) or 0.0) >= Z["dock_depth_m"] for q in [p] + ring):
                return "zone.dock_depth_m"
            if not any(self.t.land(polar(p, d, b * 30.0)) for d in (50.0, 100.0, 200.0, Z["dock_shore_m"])
                       for b in range(12)):
                return "zone.dock_shore_m"
        elif not all(self.t.land(q) for q in [p] + ring):
            return "zone.land_ring_m"
        d = dist_m(hub_at, p)
        n = max(1, int(d // 50.0))
        for i in range(1, n):
            f = i / n
            q = (hub_at[0] + f * (p[0] - hub_at[0]), hub_at[1] + f * (p[1] - hub_at[1]))
            if (not self.areas.in_approved(q, Z["route_clear_m"])
                    or not self.areas.clear(q, self.areas.no_go, Z["route_clear_m"])):
                return "zone.route_clear_m"
        if d > reach:
            return "outcomes.zones_in_range"
        return None

    def place_zones(self, base: str, at: tuple[float, float], cid: str, suffix: str):
        """The copy's drop zones, each original's id to its copy's, and what moved; or None and
        the constraint that left too many of them without a place (outcomes.zones_in_range)."""
        h = self.src.hubs()[base]
        bat = (float(h["lat"]), float(h["lon"]))
        zones = self.src.zones()
        out: list[dict[str, Any]] = []
        zmap: dict[str, str] = {}
        taken: list[tuple[float, float]] = []
        turns, stretch, missing = [], [], []
        # a zone that belongs to the hub moves with it
        for z in zones.values():
            if z.get("hub") == base:
                q = moved((float(z["lat"]), float(z["lon"])), bat, at)
                zmap[z["id"]] = f"{z['id']}-{suffix}"
                out.append({**z, "id": zmap[z["id"]], "lat": round(q[0], 6), "lon": round(q[1], 6), "hub": cid})
                taken.append(q)
        hub_r = float(h.get("radius_m", 50.0))
        # a zone the original's fleet reaches, the copy's must reach too
        reach_copy = self.src.reach_m(self.fleets[base][0])
        reach_orig = self.src.reach_m(self.src.units_at(base))
        polar0 = []
        for zid in self.src.demand_zones(base):
            if zid in zmap:
                continue
            zat = (float(zones[zid]["lat"]), float(zones[zid]["lon"]))
            r0 = dist_m(bat, zat)
            polar0.append((zid, r0, bearing_deg(bat, zat), reach_copy if r0 <= reach_orig else math.inf))
        allowed = math.floor((1.0 - self.O["zones_in_range"]) * len(polar0) + 1e-9)
        # the pattern as a whole: the turn (and mirror image) that leaves the most zones where the
        # original could stand, the least turn first; then each zone left over is turned on its own
        step = self.Z["turn_step_deg"]
        best = None
        turns_tried = [(mirror, sign * k * step) for mirror in (False, True)
                       for k in range(int(180 / step) + 1) for sign in ((0,) if k == 0 else (1, -1))]
        for mirror, rot in turns_tried:
            fits = sum(1 for zid, r0, b0, rch in polar0
                       if self.zone_problem(zones[zid], polar(at, r0, (-b0 if mirror else b0) + rot), at, hub_r,
                                            [], rch) is None)
            if best is None or fits > best[0]:
                best = (fits, rot, mirror)
            if fits == len(polar0):
                break
        _, rot, mirror = best if best else (0, 0.0, False)
        for zid, r0, b0, rch in polar0:
            z = zones[zid]
            b1 = (-b0 if mirror else b0) + rot
            found = None
            for s in self.Z["stretch"]:
                for k in range(int(180 / step) + 1):
                    for sign in ((0,) if k == 0 else (1, -1)):
                        turn = sign * k * step
                        p = polar(at, r0 * s, b1 + turn)
                        if self.zone_problem(z, p, at, hub_r, taken, rch) is None:
                            found = (p, turn, s)
                            break
                    if found:
                        break
                if found:
                    break
            if found is None:
                missing.append(zid)
                if len(missing) > allowed:
                    return None, self.zone_problem(z, polar(at, r0, b1), at, hub_r, taken, rch) or "zone.apart_m"
                continue
            p, turn, s = found
            zmap[zid] = f"{zid}-{suffix}"
            out.append({**z, "id": zmap[zid], "lat": round(p[0], 6), "lon": round(p[1], 6)})
            taken.append(p)
            turns.append(abs(turn))
            stretch.append(abs(s - 1.0))
        rep = {"zones": len(out), "pattern_turned_deg": rot, "pattern_mirrored": mirror,
               "zones_turned_alone": sum(1 for t in turns if t > 0),
               "turned_alone_deg_max": max(turns, default=0.0),
               "distance_changed": sum(1 for s in stretch if s > 0),
               "distance_change_max": round(max(stretch, default=0.0), 2),
               "zones_in_range": round(1.0 - len(missing) / len(polar0), 3) if polar0 else 1.0}
        if missing:
            rep["zones_left_out"] = missing
        return (out, zmap, rep), None

    def lattice(self) -> list[tuple[float, float]]:
        s, w, n, e = self.areas.bbox()
        mid = (s + n) / 2
        step = float(self.S["lattice_m"])
        dlat = step / M_PER_DEG
        dlon = step / (M_PER_DEG * math.cos(math.radians(mid)))
        pts = []
        i = 0
        while s + i * dlat <= n:
            j = 0
            while w + j * dlon <= e:
                pts.append((round(s + i * dlat, 6), round(w + j * dlon, 6)))
                j += 1
            i += 1
        return pts

    def candidates(self) -> list[tuple[float, float]]:
        """Lattice points over the approved area, nearest the scenario's own copied hubs first."""
        origins = [self.hubs[h][0] for h in self.bases]
        return sorted(self.lattice(), key=lambda p: (round(min(dist_m(p, o) for o in origins), 3), p))

    def place(self, sites: int) -> tuple[list[Placed], dict[str, Any] | None]:
        """Copies 2 to `sites` of every copied hub, and None; or, where a copy finds no place, the
        whole sites placed before it and what stopped it."""
        if not self.bases:
            raise SitesError("the scenario has no hub whose vehicles are all aircraft: nothing to copy "
                             "(outcomes.copy can name the hubs)")
        cands = self.candidates()
        placed: list[Placed] = []
        for k in range(2, sites + 1):
            site: list[Placed] = []
            n_zone_pts = len(self.zone_pts)
            for base in self.bases:
                cid = f"{base}-{k}"
                suffix = f"{base.removeprefix('hub-')}-{k}"
                got = None
                seen: Counter = Counter()
                for c in cands:
                    why = self.hub_problem(base, c)
                    if why is None:
                        zs, zwhy = self.place_zones(base, c, cid, suffix)
                        if zs is not None:
                            got = (c, zs)
                            break
                        seen[zwhy] += 1
                    else:
                        seen[why[0]] += 1
                if got is None:
                    # undo the site this copy belonged to: whole sites only
                    for pl in site:
                        del self.hubs[pl.id]
                    del self.zone_pts[n_zone_pts:]
                    return placed, {"copy": cid, "candidates": len(cands), "turned_away": dict(seen.most_common())}
                self.pushed.update(seen)
                c, (zs, zmap, rep) = got
                pl = Placed(cid, base, k, c, zs, zmap, rep)
                site.append(pl)
                self.hubs[cid] = (c, float(self.src.hubs()[base].get("radius_m", 50.0)))
                self.zone_pts += [(z["lat"], z["lon"]) for z in zs]
            placed += site
        return placed, None

    def coverage(self, placed: list[Placed], within_m: float) -> float:
        """The share of the approved area's land (lattice points with data) within `within_m` of a
        copied hub or a copy."""
        hubs = [self.hubs[b][0] for b in self.bases] + [pl.at for pl in placed]
        pts = [p for p in self.lattice() if self.t.land(p) and self.areas.in_approved(p, 0.0)]
        if not pts:
            return 0.0
        return sum(1 for p in pts if min(dist_m(p, q) for q in hubs) <= within_m) / len(pts)

    def typical_reach_m(self) -> float:
        """The median distance from the copied hubs to the drop zones their demand draws from."""
        zones = self.src.zones()
        ds = [dist_m(self.hubs[b][0], (float(zones[z]["lat"]), float(zones[z]["lon"])))
              for b in self.bases for z in self.src.demand_zones(b) if z in zones]
        return statistics.median(ds) if ds else 0.0


# ---- writing ----------------------------------------------------------------------------------

def _shares(total: int, weights: dict[str, int]) -> dict[str, int]:
    """`total` whole entries shared in proportion to `weights` (largest remainder, file order)."""
    w = sum(weights.values())
    if w == 0:
        weights, w = {k: 1 for k in weights}, len(weights)
    raw = {k: total * v / w for k, v in weights.items()}
    out = {k: math.floor(x) for k, x in raw.items()}
    for k in sorted(raw, key=lambda k: -(raw[k] - out[k]))[:total - sum(out.values())]:
        out[k] += 1
    return out


def derive(src: Source, placed: list[Placed], terrain: Terrain, spec: dict[str, Any],
           placer: Placer) -> tuple[dict, dict, dict]:
    """The new dispatch and fleet documents, and the about (with the fit report)."""
    O = spec["outcomes"]
    bases = placer.bases
    sites = 1 + (len(placed) // len(bases) if bases else 0)
    d = copy.deepcopy(src.dispatch)
    hubs = src.hubs()
    for pl in placed:
        h = hubs[pl.copy_of]
        d["hub"].append({**h, "id": pl.id, "name": f"{h.get('name', pl.copy_of)} {pl.k}",
                         "lat": round(pl.at[0], 6), "lon": round(pl.at[1], 6)})
        d["dropzone"] += pl.zones
    # its fixed parcels (not one aboard a vehicle at the start)
    new_parcels = []
    for pl in placed:
        for p in src.dispatch.get("parcel") or []:
            if p.get("from") == pl.copy_of and not p.get("aboard") and p.get("to") in pl.zone_map:
                new_parcels.append({**p, "id": f"{p['id']}-{pl.copy_of.removeprefix('hub-')}-{pl.k}", "from": pl.id,
                                    "to": pl.zone_map[p["to"]]})
    if new_parcels:
        d["parcel"] = list(d.get("parcel") or []) + new_parcels
    # the demand: each copy named as often as its original (or as outcomes ask), the rate in proportion
    dm = d.get("demand")
    base_rate = per_entry_h = None
    per_copy: dict[str, int] = {}
    if dm:
        base_rate = float(dm["rate_per_min"])
        listed = list(dm.get("hubs") or [])
        n0 = len(listed)
        per_entry_h = base_rate * 60.0 / n0 if n0 else None
        own = {b: sum(1 for x in dm.get("hubs") or [] if x == b) for b in bases}
        want = O["demand_per_site_per_hour"]
        per_copy = own if want == "original" or not per_entry_h else _shares(round(want / per_entry_h), own)
        for pl in placed:
            zl = [pl.zone_map[z] for z in src.demand_zones(pl.copy_of) if z in pl.zone_map]
            listed += [pl.id] * (per_copy[pl.copy_of] if zl else 0)
            zbh = dm.setdefault("zones_by_hub", {})
            zbh[pl.id] = zl
            for key in ("mass_by_hub", "due_by_hub"):
                if pl.copy_of in (dm.get(key) or {}):
                    dm[key][pl.id] = dm[key][pl.copy_of]
            # a commitment class limited to some hubs (sim/prices.toml) is drawn at their copies too
            for c in (dm.get("commitments") or {}).values():
                if isinstance(c, dict) and pl.copy_of in (c.get("hubs") or []):
                    c["hubs"] = list(c["hubs"]) + [pl.id]
        dm["hubs"] = listed
        dm["rate_per_min"] = round(base_rate * len(listed) / n0, 6) if n0 else base_rate
    # the sites the console groups bases under
    site_of = {h: s for s in d.get("site") or [] for h in s.get("hubs") or []}
    if d.get("site") is not None or site_of:
        for pl in placed:
            s = site_of.get(pl.copy_of)
            d.setdefault("site", []).append({"id": f"{s['id'] if s else pl.copy_of}-{pl.k}",
                                             "name": f"{s['name'] if s else pl.copy_of} {pl.k}", "hubs": [pl.id]})
    # the fleet: each unit of a copied hub's (or the outcome's) again, moved with it
    f = copy.deepcopy(src.fleet)
    units = f.setdefault("unit", [])
    for pl in placed:
        fleet, frm = placer.fleets[pl.copy_of]
        for u in fleet:
            if "start" in u or "swarm" in u:
                raise SitesError(f"a unit at {pl.copy_of} has a starting task or a swarm: a site copy cannot move it yet")
            lat0, lon0, alt, hdg = u["spawn"]
            q = moved((lat0, lon0), frm, pl.at)
            h0, h1 = terrain.height((lat0, lon0)), terrain.height(q)
            new_alt = alt if h0 is None or h1 is None else round(alt + (h1 - h0), 1)
            units.append({**copy.deepcopy(u), "spawn": [round(q[0], 6), round(q[1], 6), new_alt, hdg], "home_hub": pl.id})
    if isinstance(f.get("title"), str):
        f["title"] = f"{f['title']}, {sites} sites"
    counts: dict[str, int] = {}
    for u in units:
        counts[u.get("home_hub") or "-"] = counts.get(u.get("home_hub") or "-", 0) + int(u.get("count", 1))
    about = {
        "sites": sites,
        "spacing_m": float(spec["hub"]["spacing_m"]),
        "copied": bases,
        "kept_once": [h for h in hubs if h not in bases],
        "placement": ("each copy at the nearest point of a lattice over the approved area to the scenario's own copied "
                      "hubs that meets every constraint (spec hub and zone), copy 2 of each hub, then copy 3, ...; "
                      "each copy's zones the original's pattern at the original's distances, turned as a whole to "
                      "fit; no randomness: the same on every seed (eval/headless/sites.py, sim/sites.toml)"),
        "hubs": [{"id": pl.id, "copy_of": pl.copy_of, "lat": round(pl.at[0], 6), "lon": round(pl.at[1], 6),
                  "surface_m": None if terrain.height(pl.at) is None else round(terrain.height(pl.at), 1),
                  "nearest_hub_m": None, **pl.report} for pl in placed],
        "demand": None if not dm else {"rate_per_min": dm["rate_per_min"], "base_rate_per_min": base_rate,
                                       "hubs_listed": len(dm["hubs"])},
        "parcels_copied": len(new_parcels),
        "vehicles": {"total": sum(counts.values()), "by_hub": counts},
        "not_copied": ("the scenario's events (zone crowds, link and GNSS events) and its other traffic stay where "
                       "they are written; the hubs a site does not have stay once, at scale 1, at their own places"),
    }
    allpts = {h["id"]: (float(h["lat"]), float(h["lon"])) for h in d["hub"]}
    for row in about["hubs"]:
        row["nearest_hub_m"] = round(min(dist_m(allpts[row["id"]], q) for k, q in allpts.items() if k != row["id"]))
    site_vehicles = sum(int(u.get("count", 1)) for b in bases for u in placer.fleets[b][0])
    site_orders = None if per_entry_h is None else round(sum(per_copy.values()) * per_entry_h, 2)
    return d, f, {**about, "_site_vehicles": site_vehicles, "_site_orders_h": site_orders, "_entry_h": per_entry_h}


def fit_report(spec: dict[str, Any], placer: Placer, placed: list[Placed], stopped: dict[str, Any] | None,
               about: dict[str, Any]) -> dict[str, Any]:
    """What was asked against what was got, and the constraints that bound."""
    O = spec["outcomes"]
    asked, got = int(O["sites"]), int(about["sites"])
    zir = min((h.get("zones_in_range", 1.0) for h in about["hubs"]), default=None)
    within = O["coverage_m"] or placer.typical_reach_m()
    cov = round(placer.coverage(placed, within), 3)
    dps = O["demand_per_site_per_hour"]
    orders = about.pop("_site_orders_h")
    vehicles = about.pop("_site_vehicles")
    step = about.pop("_entry_h")
    outcomes = {
        "sites": {"asked": asked, "got": got, "met": got >= asked},
        "fleet_per_site": {"asked": O["fleet"] or "each copied hub's own units", "got": vehicles, "met": True},
        # met within half the demand list's one entry, its step
        "demand_per_site_per_hour": {"asked": dps, "got": orders,
                                     "met": dps == "original" or orders is None
                                     or abs(orders - dps) <= (step or 0.0) / 2 + 1e-9},
        "zones_in_range": {"asked": O["zones_in_range"], "got": zir,
                           "met": zir is None or zir >= O["zones_in_range"] - 1e-9},
        "coverage": {"asked": O["coverage"], "got": cov, "within_m": round(within), "met": cov >= O["coverage"] - 1e-9},
    }
    turned = stopped["turned_away"] if stopped else dict(placer.pushed.most_common())
    bound = [{"constraint": k, "turned_away": n, "what": WHAT.get(k, k)} for k, n in turned.items()]
    short = [k for k, v in outcomes.items() if not v["met"]]
    words = [f"{asked} sites asked, {got} placed at {spec['hub']['spacing_m']:,.0f} m spacing"]
    if stopped:
        top = ", ".join(f"{b['what']} ({b['constraint']}) {b['turned_away']:,}" for b in bound[:3])
        words.append(f"no place for {stopped['copy']} among {stopped['candidates']:,} points: {top}")
    if got > 1:
        words.append(f"each new site {vehicles} vehicles" + ("" if orders is None else f" and {orders:g} orders an hour"))
        words.append("every copy has all its original's drop zones" if zir is None or zir >= 1.0 else
                     f"every copy has {zir:.0%} or more of its original's drop zones")
    words.append(f"{cov:.0%} of the approved land within {within:,.0f} m of a drone hub"
                 + (f" ({O['coverage']:.0%} asked)" if O["coverage"] else ""))
    if short:
        words.append("short of " + ", ".join(f"{k} ({outcomes[k]['got']} of {outcomes[k]['asked']})" for k in short))
    return {"asked": asked, "placed": got, "strict": bool(spec["strict"]), "met": not short, "short_of": short,
            "summary": "; ".join(words), "outcomes": outcomes, "bound": bound,
            "bound_means": ("the constraints that turned away every point left for the copy that found no place"
                            if stopped else "the constraints that turned away points nearer than those taken, "
                                            "pushing the sites outward"),
            "stopped": stopped}


def geojson(d: dict[str, Any], placed: list[Placed]) -> dict[str, Any]:
    new = {pl.id for pl in placed} | {z["id"] for pl in placed for z in pl.zones}
    feats = []
    for kind, items in (("hub", d.get("hub") or []), ("dropzone", d.get("dropzone") or [])):
        for x in items:
            feats.append({"type": "Feature", "geometry": {"type": "Point", "coordinates": [x["lon"], x["lat"]]},
                          "properties": {"id": x["id"], "what": kind, "kind": x.get("kind"),
                                         "radius_m": x.get("radius_m"), "copy": x["id"] in new}})
    return {"type": "FeatureCollection", "features": feats}


def scenario_dir(scenario: str | Path) -> Path:
    sdir = Path(scenario) if Path(scenario).is_dir() else SCENARIOS / str(scenario)
    if not (sdir / "scenario.toml").exists():
        raise SitesError(f"no scenario at {sdir}")
    return sdir


def terrain_of(scenario: str | Path, overrides: dict[str, Any] | None = None) -> Terrain:
    """The grids a scenario is fitted on, loaded."""
    sdir = scenario_dir(scenario)
    sc = tomllib.loads((sdir / "scenario.toml").read_text())
    return Terrain(*grids(sdir, sc, load_spec(sdir, overrides)))


def write(scenario: str | Path, sites: int, out: Path, overrides: dict[str, Any] | None = None,
          terrain: Terrain | None = None, strict: bool | None = None) -> dict[str, Any]:
    """Fit the scenario to `sites` sites and write it into `out` (replaced); returns the about
    (also `out/sites.json`): the spec as used, what was placed and the fit report (`fit`).
    `scenario` is a name under sim/scenarios or a directory; `overrides` are spec settings
    (`hub.spacing_m`: 1500). Raises SitesError on a bad spec, a scenario with no grids, or an
    outcome short with `strict`."""
    from .run import apply_overrides, dumps_toml
    sdir = scenario_dir(scenario)
    spec = load_spec(sdir, overrides, sites=int(sites), strict=strict)
    if spec["outcomes"]["sites"] < 2:
        raise SitesError(f"sites is 2 to {spec['search']['max_sites']} here (1 is the scenario as it is)")
    src = Source.load(sdir)
    water, surface = grids(sdir, src.scenario, spec)
    terrain = terrain or Terrain(water, surface)
    areas_dir = _found(spec["location"]["areas"], sdir) if spec["location"]["areas"] else \
        sdir / (src.scenario.get("areas") or "areas")
    areas = Areas.load(areas_dir, fallback=terrain.water.extent())
    placer = Placer(src, terrain, areas, spec)
    placed, stopped = placer.place(spec["outcomes"]["sites"])
    d, f, about = derive(src, placed, terrain, spec, placer)
    fit = fit_report(spec, placer, placed, stopped, about)
    if spec["strict"] and not fit["met"]:
        raise SitesError(f"{fit['summary']} (strict; sites {fit['asked']} does not fit)")
    about["scenario"] = src.scenario.get("name") or sdir.name
    about["from"] = str(sdir)
    about["grids"] = {"land_water": str(water), "surface": str(surface), "areas": str(areas_dir)}
    about["fit"] = fit
    about["spec"] = spec
    out = Path(out)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    head = (f"# eval/headless/sites.py: {about['scenario']} fitted to {fit['asked']} sites, {fit['placed']} placed "
            f"(sites.json says what was placed and why)\n")
    sc = src.scenario
    # the copy stands alone: a file the scenario names in another directory ("../x/fleet.toml") is
    # written here under its own name, and the copy's scenario.toml names it there
    sets: dict[str, Any] = {}

    def local(key: str, default: str) -> tuple[str, str]:
        name = sc.get(key) or default
        here = Path(name).name
        if here != name:
            sets[key] = here
        return name, here

    _, dispatch_name = local("dispatch", "dispatch.toml")
    (out / dispatch_name).write_text(head + dumps_toml(d))
    (out / local("fleet", "fleet.toml")[1]).write_text(head + dumps_toml(f))
    for key, default in (("events", "events.toml"), ("traffic", "traffic.toml"), ("reference", "reference.toml")):
        name, here = local(key, default)
        if (sdir / name).exists():
            shutil.copyfile(sdir / name, out / here)
    if areas_dir.is_dir():
        shutil.copytree(areas_dir, out / local("areas", "areas")[1])
    text = (sdir / "scenario.toml").read_text()
    if sets:
        text, _, _ = apply_overrides(text, sets, allow_new=True)
    (out / "scenario.toml").write_text(head + text)
    # the derived files read back as written
    if tomllib.loads((out / dispatch_name).read_text()) != d:
        raise SitesError("the derived dispatch file does not read back as written")
    (out / "sites.json").write_text(json.dumps(about, indent=1) + "\n")
    (out / "sites.geojson").write_text(json.dumps(geojson(d, placed), indent=1) + "\n")
    return about


def main(argv: list[str] | None = None) -> int:
    from .run import parse_overrides
    ap = argparse.ArgumentParser(prog="python -m eval.headless.sites", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("scenario")
    ap.add_argument("--sites", type=int, required=True)
    ap.add_argument("--out", required=True, help="the directory to write the scenario into (replaced)")
    ap.add_argument("--set", dest="sets", action="append", default=[], metavar="KEY.PATH=VALUE",
                    help="a spec setting (sim/sites.toml), e.g. hub.spacing_m=1500 (repeatable)")
    ap.add_argument("--strict", action="store_true", help="fail when an outcome falls short")
    a = ap.parse_args(argv)
    try:
        about = write(a.scenario, a.sites, Path(a.out), parse_overrides(a.sets), strict=a.strict or None)
    except ValueError as e:
        print(f"sites: {e}", file=sys.stderr)
        return 1
    print(about["fit"]["summary"])
    return 0


if __name__ == "__main__":
    sys.exit(main())
