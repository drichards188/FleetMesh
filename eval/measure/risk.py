"""Risk priced, and the bottom line (measure-12; METRICS.md section 8.6).

measure-11 priced a vehicle loss only when a seeded draw struck, priced a hazard drawn at
`compress` times its real rate at that rate, and counted harm to people without a price, so on net
value the careful person came last. This prices every happening with a real cost, and risk taken
even when nothing struck:

- **Risk by exposure.** For each hazard of the run's regime (run.json `disruptions.hazards`) whose
  strike brings a vehicle down whatever anyone does next (`EXPOSURE_TYPES`: a motor lost, control
  lost in a gust, a strike low down in a gust or fog), the expected strikes at the **real** rate
  (`rate`, never `rate x compress`) over the truth's exposure: each airborne sample of a platform it
  applies to, weighted by the conditions it bites in (`when`: the gust where the vehicle truly is,
  its height above home), times what a strike costs (the airframe as the cost list prices that
  outcome, the expected harm to people where it was, a pause if that is among people). The
  realised strikes of those hazards are shown beside as a check, never added.
- **Realised losses at the real rate.** Every other vehicle down (a placed fault, a pack run out in
  the air, a hazard whose outcome hangs on the response, such as a pack weaker than its gauge) is
  charged as it happened, divided by its hazard's compression; a false down (the truth says it
  never came down) only its inspection.
- **Harm to people** (`third_party`), a **pause** after a tier 1 event (`pause`) and a flight into
  an active restriction (`regulatory`), each with its inputs and a sensitivity, every judgement
  marked in sim/costs.toml.
- **The bottom line**: value earned less penalties, the operating cost, every priced loss and the
  expected harm, with the value a compressed hazard's parcels lost scaled to the real rate, per
  hour of orders, under the judgements halved, as set and doubled. From measure-18 the models'
  spend (the operator arm's and the watch officer's, the CLI's own estimate) is a line of it, with
  the bottom line without it beside.
"""

from __future__ import annotations

import gzip
import json
import math
import sys
import tomllib
from array import array
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

from .activity import judge, sample_t
from .model import Model
from .scenario import REPO, haversine_m
from .visibility import CREWED_TYPES, exceedances, mid_air_usd

# hazards whose strike brings the vehicle down whatever anyone does next, and how it comes down:
# under its parachute (`canopy`) or falling (`fall`). Priced by exposure (their realised strikes
# are luck, the exposure is what the decisions chose)
EXPOSURE_TYPES = {"motor_loss": "canopy", "wind_upset": "canopy", "gust_low_strike": "fall", "fog_low_strike": "fall",
                  "vis_traffic_strike": "fall"}
# how a realised down strikes people: one that fell, one under its canopy; a failsafe's landing
# (landed away) and a false down strike no one
STRIKE_KIND = {"written_off": "fall", "repaired": "canopy"}
CELL_DEG = 0.0005    # a place class is memoised on cells of about 50 m


def _num(x: Any) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _r(x: float | None, d: int = 2) -> float | None:
    return None if x is None else round(x, d)


# ---- where a vehicle is: water, near a hub or drop point, or elsewhere in the city ----------------

def water_of(sd: Path | None) -> Callable[[float, float], bool | None] | None:
    """The scenario's land/water grid (scenario.toml [terrain] `land_water`: a JSON header line,
    then little-endian i16 water depths, above 0 water) as `is_water(lat, lon)` (None outside it);
    None when the scenario names none."""
    if sd is None:
        return None
    try:
        sc = tomllib.loads((sd / "scenario.toml").read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return None
    lw = (sc.get("terrain") or {}).get("land_water")
    if not lw:
        return None
    p = Path(lw)
    if not p.is_absolute():
        p = REPO / p if (REPO / p).exists() else sd / p
    try:
        raw = gzip.open(p).read()
    except OSError:
        return None
    nl = raw.index(b"\n")
    h = json.loads(raw[:nl])
    a = array("h")
    a.frombytes(raw[nl + 1:])
    if sys.byteorder == "big":
        a.byteswap()

    def is_water(lat: float, lon: float) -> bool | None:
        i = round((lat - h["lat0"]) / h["dlat"])
        j = round((lon - h["lon0"]) / h["dlon"])
        if not (0 <= i < h["nlat"] and 0 <= j < h["nlon"]):
            return None
        v = a[i * h["nlon"] + j]
        return None if v == h["nodata"] else v * h["scale"] > 0
    return is_water


# the classes of place for harm to people (measure-15: `controlled`, a hub's own ground)
PLACE_CLASSES = ("controlled", "near", "city", "water")


class Places:
    """Each point's class for harm to people: `controlled` (measure-15: within a hub's own
    `radius_m`, its pad and apron, ground the operator controls: sim/costs.toml [third_party]
    `controlled_factor`), `water` (no one exposed), `near` (within `near_place_m` of a hub or drop
    point, where the bridge flags people near), else `city`."""

    def __init__(self, places: dict[str, list[dict[str, Any]]], near_m: float, water: Callable | None):
        self.hubs = places.get("hubs") or []
        self.pts = self.hubs + (places.get("zones") or [])
        self.near_m = near_m
        self.water = water
        self.memo: dict[tuple[int, int], str] = {}

    def of_sample(self, v: dict[str, Any], lat: float, lon: float) -> str:
        """A truth sample's class: the world's own word on what is under the vehicle where it
        carries one (`people_class`, from 2026-12-06: `water` from the tide over the ground at the
        hour, else `land`), the nearness to a hub or drop point as `of` says."""
        pc = v.get("people_class")
        if pc == "water":
            return "water"
        c = self.of(lat, lon)
        return "city" if pc == "land" and c == "water" else c

    def of(self, lat: float, lon: float) -> str:
        # measure-15: floor, not int: int() truncates toward zero, so west of Greenwich (and south of
        # the equator) a cell's centre fell outside it, half a cell (25 m) off
        k = (math.floor(lat / CELL_DEG), math.floor(lon / CELL_DEG))
        c = self.memo.get(k)
        if c is None:
            la, lo = (k[0] + 0.5) * CELL_DEG, (k[1] + 0.5) * CELL_DEG
            if any(haversine_m(la, lo, h["lat"], h["lon"]) <= h["radius_m"] for h in self.hubs):
                c = "controlled"
            elif any(haversine_m(la, lo, p["lat"], p["lon"]) <= p["radius_m"] + self.near_m for p in self.pts):
                c = "near"
            elif self.water is not None and self.water(la, lo):
                c = "water"
            else:
                c = "city"
            self.memo[k] = c
        return c


# ---- what a strike costs ------------------------------------------------------------------------

def harm_per_strike(costs: dict[str, Any], kind: str, cls: str) -> float | None:
    """The expected harm to people of one vehicle coming down (`fall` or `canopy`) at a place of
    class `cls`, by sim/costs.toml [third_party]: people per m2 x exposed share x crash area x the
    sum over severities of P(severity | a person struck) x VSL x DOT's fraction."""
    tp = costs.get("third_party") or {}
    vsl, dens, share, area = (_num(tp.get(k)) for k in ("vsl_usd", "people_per_m2", "exposed_share", "crash_area_m2"))
    frac = tp.get("mais_fraction") or {}
    dist = tp.get("struck_fall" if kind == "fall" else "struck_canopy") or {}
    if None in (vsl, dens, share, area) or kind not in ("fall", "canopy"):
        return None
    if cls == "water":
        return 0.0
    if cls == "near":
        dens *= _num(tp.get("near_place_factor")) or 1.0
    if cls == "controlled":
        f = _num(tp.get("controlled_factor"))
        dens *= f if f is not None else 1.0
    per_struck = sum(float(p) * float(frac.get(k, 0.0)) for k, p in dist.items()) * vsl
    return dens * share * area * per_struck


def hurt_per_strike(costs: dict[str, Any], kind: str, cls: str) -> float:
    """measure-15: the expected people hurt (MAIS 1 or worse) by one vehicle coming down at a place
    of class `cls`: density x exposed share x crash area x P(any injury | a person struck)."""
    tp = costs.get("third_party") or {}
    dens, share, area = (_num(tp.get(k)) for k in ("people_per_m2", "exposed_share", "crash_area_m2"))
    dist = tp.get("struck_fall" if kind == "fall" else "struck_canopy") or {}
    if None in (dens, share, area) or kind not in ("fall", "canopy") or cls in ("water", "controlled"):
        return 0.0
    if cls == "near":
        dens *= _num(tp.get("near_place_factor")) or 1.0
    return min(1.0, dens * share * area * sum(float(p) for p in dist.values()))


PAUSE_LEVELS = ("low", "central", "high")


def _at_level(tp: dict[str, Any], key: str, level: str) -> float | None:
    """measure-18: an input of [third_party] at a level: its figure, or the low or high of its
    `<key>_range` (the range the cost list's comments give, made machine-readable)."""
    c = _num(tp.get(key))
    r = tp.get(f"{key}_range")
    if level == "central" or not isinstance(r, dict) or _num(r.get(level)) is None:
        return c
    return _num(r.get(level))


def fatal_per_strike(costs: dict[str, Any], kind: str | None, cls: str, level: str = "central") -> float | None:
    """measure-18: the expected people killed on the ground by one vehicle coming down (`fall` or
    `canopy`) at a place of class `cls`: density (by the place, as `harm_per_strike`) x exposed share
    x crash area x P(fatal | a person struck), each at `level` (central, or every input at its low or
    its high: `exposed_share_range`, `crash_area_m2_range`, `near_place_factor_range`,
    `controlled_factor_range`, `fatal_if_struck_range`)."""
    tp = costs.get("third_party") or {}
    if kind not in ("fall", "canopy") or cls == "water":
        return 0.0
    dens, share, area = _num(tp.get("people_per_m2")), _at_level(tp, "exposed_share", level), \
        _at_level(tp, "crash_area_m2", level)
    fatal = _num((tp.get("struck_fall" if kind == "fall" else "struck_canopy") or {}).get("fatal"))
    if level != "central":
        fr = ((tp.get("fatal_if_struck_range") or {}).get(kind) or {})
        fatal = _num(fr.get(level)) if _num(fr.get(level)) is not None else fatal
    if None in (dens, share, area, fatal):
        return None
    if cls == "near":
        dens *= _at_level(tp, "near_place_factor", level) or 1.0
    if cls == "controlled":
        f = _at_level(tp, "controlled_factor", level)
        dens *= f if f is not None else 1.0
    return min(1.0, dens * share * area * fatal)


def pause_probability(costs: dict[str, Any], kind: str | None, cls: str = "near", level: str = "central") -> float | None:
    """measure-15: the chance a tier 1 event (a vehicle down near people) brings a pause, by how bad
    it is (sim/costs.toml [pause]): 1 - (1 - p_hurt x probability_if_hurt) x (1 - probability of a
    pause with no one hurt, for a fall or a canopy descent, at `level`). A list from before measure-15
    (one `probability` for every event) gives that."""
    p = costs.get("pause") or {}
    if cls != "near" or kind not in ("fall", "canopy"):
        return 0.0
    table = p.get(f"probability_{kind}")
    if not isinstance(table, dict):
        return _num(p.get("probability"))
    base = _num(table.get(level))
    if base is None:
        return None
    hurt = hurt_per_strike(costs, kind, cls) * (_num(p.get("probability_if_hurt")) or 1.0)
    return 1.0 - (1.0 - min(1.0, hurt)) * (1.0 - base)


def airframe_per_strike(costs: dict[str, Any], platform: str | None, kind: str) -> float | None:
    """What one strike costs the airframe: a fall is written off ([loss]: its capital and a
    retrieval), a canopy descent priced as [parachute] says (repaired: a share of its capital and a
    retrieval; else written off)."""
    cap = _num(((costs.get("platform") or {}).get(platform or "") or {}).get("capital_usd"))
    hub, op = costs.get("hub") or {}, costs.get("operator") or {}
    wage, loaded = _num(hub.get("handler_wage_usd_per_h")), _num(op.get("loaded_factor"))
    ret_h = _num((costs.get("loss") or {}).get("retrieval_h")) or 0.0
    if cap is None or wage is None or loaded is None:
        return None
    retrieval = ret_h * wage * loaded
    chute = costs.get("parachute") or {}
    if kind == "canopy" and str(chute.get("outcome") or "repaired") == "repaired":
        return cap * (_num(chute.get("repair_share")) or 0.0) + retrieval
    return cap + retrieval


def pause_per_event(costs: dict[str, Any], schedule_per_hour: float | None, days_key: str = "days",
                    kind: str | None = "fall", cls: str = "near", level: str = "central") -> float | None:
    """The expected cost of the pause one tier 1 event brings ([pause]): its probability (measure-15:
    by how it came down and the people it may have hurt, `pause_probability`) x days x the
    schedule's value an hour of orders x hours a day."""
    p = costs.get("pause") or {}
    prob, days, hpd = pause_probability(costs, kind, cls, level), _num(p.get(days_key)), _num(p.get("hours_per_day"))
    if None in (prob, days, hpd) or schedule_per_hour is None:
        return None
    return prob * days * hpd * schedule_per_hour


# ---- risk taken: the expected strikes over the truth's exposure, at the real rate ----------------

def _factor(when: dict[str, Any], v: dict[str, Any]) -> float | None:
    """How hard a hazard bites a vehicle in this sample (sim/world-hazards.toml `when`): 1 with no
    condition; for a gust, 0 at or below `gust_above_mps` rising linearly to 1 at `at_mps`, held
    past it to `cap_mps`; under `below_agl_m` only (the height above home stands for it); for
    visibility, the same from `visibility_below_m` to `at_m`. None when the sample lacks what the
    condition needs (a truth with no visibility)."""
    if not when:
        return 1.0
    f = 1.0
    if when.get("below_agl_m") is not None:
        h = _num(v.get("above_home_m"))
        if h is None:
            h = _num(v.get("agl_m"))
        if h is None:
            return None
        if h >= float(when["below_agl_m"]):
            return 0.0
    if when.get("gust_above_mps") is not None:
        g = _num(v.get("gust_mps"))
        if g is None:
            return None
        lo, at = float(when["gust_above_mps"]), float(when.get("at_mps") or when["gust_above_mps"] + 1.0)
        cap = float(when.get("cap_mps") or 1e9)
        f *= 0.0 if g <= lo else (min(g, cap) - lo) / (at - lo)
    if when.get("visibility_below_m") is not None:
        vis = _num(v.get("visibility_m"))
        if vis is None:
            return None
        hi, at = float(when["visibility_below_m"]), float(when.get("at_m") or 0.0)
        floor = float(when.get("floor_m") or 0.0)
        f *= 0.0 if vis >= hi else (hi - max(vis, floor)) / (hi - at) if hi > at else 1.0
    return f


def _needs(when: dict[str, Any]) -> list[str]:
    """The truth fields a hazard's condition reads (alternatives joined by `|`)."""
    out = []
    if when.get("gust_above_mps") is not None:
        out.append("gust_mps")
    if when.get("below_agl_m") is not None:
        out.append("above_home_m|agl_m")
    if when.get("visibility_below_m") is not None:
        out.append("visibility_m")
    return out


# measure-18: the ledger of risk taken, by vehicle and minute (not_sent.py's estimate reads it)
LEDGER_BIN_S = 60.0


def exposure(m: Model, truth: list[dict[str, Any]], regime: dict[str, Any] | None, costs: dict[str, Any],
             platforms: dict[str, dict[str, Any]], where: Places, schedule_per_hour: float | None,
             ledger: dict[str, Any] | None = None) -> dict[str, Any]:
    """Each hazard of EXPOSURE_TYPES in the run's regime: its exposure in the truth, the expected
    strikes at its real rate, and what they are expected to cost (airframe, harm to people, the
    pause of a tier 1 event), with the strikes that did land beside it. With `ledger` (measure-18),
    also each vehicle's airborne seconds and the expected cost, people killed and tier 1 events of
    the risk it took, by minute (`ledger["by"][(uid, minute)]` = [usd, killed, tier 1],
    `ledger["air_s"][(uid, minute)]`, `ledger["platform"][uid]`), for an estimate of what a flight
    not flown would have met (not_sent.py)."""
    hazards = [h for h in (regime or {}).get("hazards") or [] if isinstance(h, dict)
               and h.get("type") in EXPOSURE_TYPES and (_num(h.get("rate")) or 0.0) > 0]
    if not truth:
        return {"available": False, "reason": "no truth samples", "hazards": []}
    if regime is None:
        return {"available": False, "reason": "run.json names no disruption regime (a run from before 2026-12-06)",
                "hazards": []}
    meta, airborne = judge(m, truth, platforms)
    t0s = (m.t0_ms or 0) / 1000.0
    # what the truth carries for each vehicle: a hazard whose condition needs a field no sample has
    # (fog needs the visibility where the vehicle is) is not computable, and says which
    have: set[str] = set()
    for s in truth[:: max(1, len(truth) // 200)]:
        for v in s.get("ours") or []:
            have |= {k for k, x in v.items() if x is not None}
    lacks = {h["id"]: [f for f in _needs(h.get("when") or {}) if not (set(f.split("|")) & have)] for h in hazards}
    acc = {h["id"]: {"exposed_h": 0.0, "weighted_h": {c: 0.0 for c in PLACE_CLASSES}, "missing": 0, "n": 0,
                     "integral": {c: 0.0 for c in PLACE_CLASSES}}
           for h in hazards}
    # 2026-12-06: the stand-ins integrate each hazard's expected strikes at its real rate on each
    # vehicle as they fly (truth `hazard_exposure`, hazard.rs), with the conditions and the height
    # their draws read. Where the truth carries it, it is the expected strikes, each sample's increase
    # charged to the place under the vehicle then; the hours in the conditions below are shown beside
    ids = {h["id"] for h in hazards}
    integrated: set[str] = set()
    raw: dict[tuple[str, int], dict[tuple[str, str, bool], float]] = defaultdict(lambda: defaultdict(float))
    if ledger is not None:
        ledger.update({"bin_s": LEDGER_BIN_S, "by": {}, "air_s": defaultdict(float), "platform": {}})
    last: dict[tuple[str, str], float] = {}
    prev = None
    for s in truth:
        t = sample_t(s, t0s)
        dt = 0.0 if prev is None else max(0.0, t - prev)
        prev = t
        for v in s.get("ours") or []:
            he = v.get("hazard_exposure")
            lat, lon = v.get("lat"), v.get("lon")
            if not isinstance(he, dict) or not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
                continue
            uid = str(v.get("uid"))
            for hid, x in he.items():
                if hid not in ids or not isinstance(x, (int, float)):
                    continue
                integrated.add(hid)
                before = last.get((uid, hid), 0.0)
                last[(uid, hid)] = float(x)
                inc = float(x) - before if float(x) >= before else float(x)
                if inc > 0:
                    c = where.of_sample(v, float(lat), float(lon))
                    acc[hid]["integral"][c] += inc
                    if ledger is not None:
                        raw[(uid, int(t // LEDGER_BIN_S))][(hid, c, True)] += inc
        if dt <= 0:
            continue
        for v in s.get("ours") or []:
            uid = str(v.get("uid"))
            lat, lon = v.get("lat"), v.get("lon")
            if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)) or not airborne(uid, v):
                continue
            plat = meta[uid]["platform"]
            if ledger is not None:
                ledger["air_s"][(uid, int(t // LEDGER_BIN_S))] += dt
                ledger["platform"][uid] = plat
            cls = None
            for h in hazards:
                if h.get("platforms") and plat not in h["platforms"]:
                    continue
                a = acc[h["id"]]
                a["exposed_h"] += dt / 3600.0
                a["n"] += 1
                if lacks[h["id"]]:
                    continue
                f = _factor(h.get("when") or {}, v)
                if f is None:
                    a["missing"] += 1
                    continue
                if f <= 0:
                    continue
                cls = cls or where.of_sample(v, float(lat), float(lon))
                a["weighted_h"][cls] += f * dt / 3600.0
                if ledger is not None:
                    raw[(uid, int(t // LEDGER_BIN_S))][(h["id"], cls, False)] += f * dt / 3600.0
    out = []
    struck = _struck(m)
    for h in hazards:
        a = acc[h["id"]]
        rate = float(h["rate"])
        per = h.get("per")
        if per == "flight":
            fs = _num(h.get("flight_s"))
            rate_h = rate * 3600.0 / fs if fs else None
        elif per == "flight_hour":
            rate_h = rate
        else:
            rate_h = None
        kind = EXPOSURE_TYPES[h["type"]]
        plat = (h.get("platforms") or ["delivery_drone"])[0]
        row: dict[str, Any] = {"id": h["id"], "type": h["type"], "per": per, "rate": rate,
                               "compress": float(h.get("compress") or 1.0), "basis": h.get("basis"),
                               "rate_low": h.get("rate_low"), "rate_high": h.get("rate_high"), "when": h.get("when"),
                               "comes_down": "under its parachute" if kind == "canopy" else "falls",
                               "exposed_airborne_h": round(a["exposed_h"], 3),
                               "weighted_h_by_place": {k: round(x, 4) for k, x in a["weighted_h"].items()},
                               "realised_strikes": struck.get(h["id"], 0)}
        from_truth = h["id"] in integrated
        if from_truth:
            row["expected_from"] = ("the stand-ins' own integral at the real rate (truth `hazard_exposure`), "
                                    "each sample's increase charged to the place under the vehicle")
        else:
            row["expected_from"] = "the rate over the truth's airborne hours in the conditions"
        if not from_truth and (lacks[h["id"]] or (a["n"] and a["missing"] >= 0.5 * a["n"])):
            row["computable"] = False
            row["reason"] = ("the truth does not carry what its condition needs (" +
                             ", ".join(f.replace("|", " or ") for f in (lacks[h["id"]] or _needs(h.get("when") or {})))
                             + " for each vehicle): expected strikes not computed; its realised strikes are charged "
                               "instead, divided by its compression")
            out.append(row)
            continue
        if a["missing"]:
            row["samples_lacking_a_field"] = a["missing"]
        if rate_h is None and not from_truth:
            row["computable"] = False
            row["reason"] = f"a rate per {per} has no exposure in the truth"
            out.append(row)
            continue
        exp = (dict(a["integral"]) if from_truth else {k: rate_h * x for k, x in a["weighted_h"].items()})
        n = sum(exp.values())
        air = airframe_per_strike(costs, plat, kind)
        harm = sum(exp[k] * (harm_per_strike(costs, kind, k) or 0.0) for k in exp)
        # cost list 2026-12-12: a strike on a crewed aircraft risks the people aboard it too
        crewed = n * mid_air_usd(costs) if h["type"] in CREWED_TYPES else 0.0
        harm += crewed
        # measure-15: the pause by how it comes down (a fall or a canopy), at each level of its range
        pause_at = {lv: (lambda e: None if e is None else exp["near"] * e)(
            pause_per_event(costs, schedule_per_hour, kind=kind, level=lv)) for lv in PAUSE_LEVELS}
        pause = pause_at["central"]
        row.update({"computable": True, "rate_per_airborne_h": rate_h,
                    # six significant figures (cost list 2026-12-12: a rate of 1e-6 an hour)
                    "expected_strikes": float(f"{n:.6g}"), "expected_strikes_by_place": {k: float(f"{x:.6g}") for k, x in exp.items()},
                    "expected_airframe_usd": _r(n * air) if air is not None else None,
                    "expected_third_party_usd": _r(harm),
                    "expected_crewed_aircraft_usd": _r(crewed),
                    "expected_pause_usd": _r(pause),
                    "expected_pause_usd_range": {lv: _r(x) for lv, x in pause_at.items()},
                    "expected_strikes_at_compressed_rate": round(n * float(h.get("compress") or 1.0), 4)})
        out.append(row)
    done = [r for r in out if r.get("computable")]
    if ledger is not None:
        # the platforms some hazard is priced for (None: a hazard that names none applies to all)
        named = [h.get("platforms") for h in hazards if any(r["id"] == h["id"] for r in done)]
        ledger["priced_platforms"] = (None if any(not x for x in named)
                                      else sorted({p for x in named for p in x}))
        # each minute's risk taken, priced as the rows above price a strike
        unit: dict[str, tuple[bool, float, dict[str, tuple[float, float, float]]]] = {}
        for r in done:
            kind = EXPOSURE_TYPES[r["type"]]
            h = next(x for x in hazards if x["id"] == r["id"])
            air = airframe_per_strike(costs, (h.get("platforms") or ["delivery_drone"])[0], kind) or 0.0
            pz = pause_per_event(costs, schedule_per_hour, kind=kind) or 0.0
            unit[r["id"]] = (r["id"] in integrated, float(r.get("rate_per_airborne_h") or 0.0),
                             {c: (air + (harm_per_strike(costs, kind, c) or 0.0) + (pz if c == "near" else 0.0),
                                  fatal_per_strike(costs, kind, c) or 0.0, 1.0 if c == "near" else 0.0)
                              for c in PLACE_CLASSES})
        for key, xs in raw.items():
            got = [0.0, 0.0, 0.0]
            for (hid, c, from_integral), x in xs.items():
                u = unit.get(hid)
                if u is None or u[0] != from_integral:
                    continue
                n = x if from_integral else x * u[1]
                for j in range(3):
                    got[j] += n * u[2][c][j]
            ledger["by"][key] = got
    return {"available": True, "hazards": out,
            "expected_airframe_usd": _r(sum(r["expected_airframe_usd"] or 0.0 for r in done)),
            "expected_third_party_usd": _r(sum(r["expected_third_party_usd"] or 0.0 for r in done)),
            "expected_pause_usd": _r(sum(r["expected_pause_usd"] or 0.0 for r in done)),
            "expected_pause_usd_range": {lv: _r(sum((r["expected_pause_usd_range"] or {}).get(lv) or 0.0 for r in done))
                                         for lv in PAUSE_LEVELS},
            "priced_by_exposure": sorted(r["id"] for r in done),
            "not_computable": sorted(r["id"] for r in out if not r.get("computable"))}


def _struck(m: Model) -> dict[str, int]:
    """Strikes that landed (not a miss), by hazard id."""
    out: dict[str, int] = {}
    for d in m.disruptions:
        data = d.get("data") or {}
        if data.get("phase") in (None, "strike") and data.get("id") is not None:
            out[str(data["id"])] = out.get(str(data["id"]), 0) + 1
    return out


# ---- realised losses at the real rate -------------------------------------------------------------

def realised(losses: dict[str, Any], costs: dict[str, Any], where: Places, priced_by_exposure: set[str],
             schedule_per_hour: float | None, regime: dict[str, Any] | None) -> dict[str, Any]:
    """Every vehicle down that the exposure does not price, at the real rate: its airframe charge
    (cost.losses) and the expected harm to people where it came down, each divided by its hazard's
    compression; a tier 1 event's pause the same. A down of a hazard priced by exposure is listed as
    a check and charged nothing here."""
    comp_by_id = {str(h.get("id")): float(h.get("compress") or 1.0) for h in (regime or {}).get("hazards") or []
                  if isinstance(h, dict)}
    rows, checks = [], []
    air = harm = pause = 0.0
    pause_rng = {lv: 0.0 for lv in PAUSE_LEVELS}
    for e in losses.get("events") or []:
        hz = e.get("hazard") or {}
        comp = float(e.get("compress") or comp_by_id.get(str(hz.get("id")), 1.0))
        kind = STRIKE_KIND.get(e.get("outcome"))
        at = e.get("at")
        # where it came down; the bridge's `over_people` (within 60 m of a hub or drop point) makes it
        # near people, except on a hub's own controlled ground (measure-15)
        cls = where.of(float(at[0]), float(at[1])) if isinstance(at, (list, tuple)) and len(at) == 2 else "city"
        if e.get("over_people") is True and cls != "controlled":
            cls = "near"
        h_usd = harm_per_strike(costs, kind, cls) if kind else 0.0
        p_at = {lv: ((pause_per_event(costs, schedule_per_hour, kind=kind, cls=cls, level=lv) or 0.0)
                     if (cls == "near" and kind) else 0.0) for lv in PAUSE_LEVELS}
        p_usd = p_at["central"]
        row = {"uid": e.get("uid"), "t_s": e.get("t_s"), "outcome": e.get("outcome"), "hazard": hz.get("id"),
               "type": hz.get("type"), "source": hz.get("source"), "compress": comp, "place": cls,
               "airframe_usd": e.get("total_usd"), "third_party_usd": _r(h_usd), "pause_usd": _r(p_usd)}
        if hz.get("id") is not None and str(hz["id"]) in priced_by_exposure and hz.get("type") in EXPOSURE_TYPES:
            row["priced"] = "by exposure (a check only)"
            checks.append(row)
            continue
        row["priced"] = "realised" + (f", divided by its compression {comp:g}" if comp > 1 else "")
        air += (e.get("total_usd") or 0.0) / comp
        harm += (h_usd or 0.0) / comp
        pause += (p_usd or 0.0) / comp
        for lv in PAUSE_LEVELS:
            pause_rng[lv] += p_at[lv] / comp
        rows.append(row)
    return {"airframe_usd": round(air, 2), "third_party_usd": round(harm, 2), "pause_usd": round(pause, 2),
            "pause_usd_range": {lv: round(x, 2) for lv, x in pause_rng.items()},
            "tier_1_events": round(sum(1.0 / r["compress"] for r in rows if r["place"] == "near" and
                                       r["outcome"] in STRIKE_KIND), 4),
            "events": rows, "checks": checks}


# ---- margins flown thin: the loss each risked (measure-15) ---------------------------------------

NEAR_MISS_KINDS = (("contact", "contact_proxy", 2), ("separation", "separation_below_minimum", 2),
                   ("reserve", "reserve_breached", 1))
SEP_IN_CONTACT_S = 300.0     # a loss of separation that became a contact is priced as the contact
DOWN_AFTER_RESERVE_S = 1800.0  # a breach whose vehicle came down after it: the down is priced instead


PACK_HAZARDS = ("battery_gap",)   # a strike that leaves a pack weaker than its gauge


def pack_strikes_of(m: Model) -> dict[str, list[tuple[float, float]]]:
    """Each vehicle's strikes of a pack hazard (PACK_HAZARDS), (t, its hazard's compress), in time
    order."""
    out: dict[str, list[tuple[float, float]]] = defaultdict(list)
    for d in sorted(m.disruptions, key=lambda d: d["t"]):
        data = d.get("data") or {}
        if d.get("uid") is None or data.get("type") not in PACK_HAZARDS or data.get("phase") not in (None, "strike"):
            continue
        hz = data.get("hazard") if isinstance(data.get("hazard"), dict) else {}
        out[str(d["uid"])].append((float(d["t"]), float(hz.get("compress") or 1.0)))
    return dict(out)


def near_misses(tr: dict[str, Any] | None, costs: dict[str, Any], where: Places,
                schedule_per_hour: float | None,
                pack_strikes: dict[str, list[tuple[float, float]]] | None = None) -> dict[str, Any]:
    """measure-15: each margin flown thin that did not end in a loss in the run, priced as the loss
    it risked (sim/costs.toml [near_miss]): P(loss | the event), at each level of its range, x what
    the loss costs, the vehicles it would bring down falling where it was (`airframe_per_strike`,
    `harm_per_strike` and the pause near people). A contact proxy risks both aircraft; a loss of
    separation both (one that became a contact within SEP_IN_CONTACT_S is priced as the contact),
    from measure-16 with the chance a navigation error closes their closest approach (`collision_p`)
    where measure-15 charged every pass one flat chance however wide; a
    pack below its reserve in the air the one (one that came down within DOWN_AFTER_RESERVE_S is
    priced as its down), divided by the compression of a pack hazard that struck it (`pack_strikes`,
    the latest strike by then): a weak pack drawn 130 times its rate breaches as often."""
    nm = costs.get("near_miss") or {}
    if not tr or not tr.get("available"):
        return {"available": False, "reason": "no truth samples", "usd": 0.0}
    if not nm:
        return {"available": False, "reason": "the cost list has no [near_miss]", "usd": 0.0}
    contact_at = defaultdict(list)
    for c in tr.get("contact_proxy") or []:
        contact_at[tuple(sorted(str(u) for u in c.get("uids") or []))].append(float(c["t"]))
    down_at: dict[str, list[float]] = defaultdict(list)
    for d in tr.get("down") or []:
        down_at[str(d.get("uid"))].append(float(d.get("t") or 0.0))
    for d in tr.get("battery_empty") or []:
        if d.get("airborne"):
            down_at[str(d.get("uid"))].append(float(d.get("t") or 0.0))
    out: dict[str, Any] = {"available": True, "by_kind": {}, "usd_range": {lv: 0.0 for lv in PAUSE_LEVELS}}
    # measure-18: the people killed and the tier 1 events the margins risked, as counts (risk_rates)
    fat_tot = {lv: 0.0 for lv in PAUSE_LEVELS}
    t1_tot = {lv: 0.0 for lv in PAUSE_LEVELS}
    sigma = nm.get("reserve_sigma_pct") or {}
    # a crew's retrieval of a vehicle landed away ([landed_away] crew_h at the hub's loaded wage)
    wage = _num((costs.get("hub") or {}).get("handler_wage_usd_per_h"))
    loaded = _num((costs.get("operator") or {}).get("loaded_factor"))
    crew_h = _num((costs.get("landed_away") or {}).get("crew_h"))
    landed_away_usd = crew_h * wage * loaded if None not in (crew_h, wage, loaded) else 0.0

    def reserve_p(e: dict[str, Any], lv: str) -> float:
        """P(a real pack runs out | the least true charge it flew at): the chance the real pack held
        less than the model by more than that, its shortfall half-normal with `reserve_sigma_pct`."""
        s = _num(sigma.get(lv)) or _num(sigma.get("central"))
        low = _num(e.get("min_air_pct"))
        if s is None or s <= 0 or low is None:
            return 0.0
        return 0.5 * math.erfc(max(0.0, low) / (s * math.sqrt(2.0)))

    sig_h, sig_v = nm.get("position_sigma_h_m") or {}, nm.get("position_sigma_v_m") or {}
    r_h, r_v = _num(nm.get("collision_h_m")), _num(nm.get("collision_v_m"))

    def collision_p(e: dict[str, Any], lv: str) -> float:
        """measure-16: P(the two touch | their closest approach), where each real aircraft is off the
        simulated one by a navigation error: horizontally the chance a 2-D Gaussian offset (sigma
        `position_sigma_h_m`, the two together) brings the closest approach inside `collision_h_m`,
        vertically the same in 1-D for `collision_v_m`. At the closest approach between samples
        (`closest_h_m`, `closest_v_m`), else at the first sample inside the minimum."""
        sh, sv = _num(sig_h.get(lv)) or _num(sig_h.get("central")), _num(sig_v.get(lv)) or _num(sig_v.get("central"))
        h = _num(e.get("closest_h_m")) if e.get("closest_h_m") is not None else _num(e.get("h_m"))
        v = _num(e.get("closest_v_m")) if e.get("closest_v_m") is not None else _num(e.get("v_m"))
        if None in (sh, sv, r_h, r_v, h, v) or sh <= 0 or sv <= 0:
            return 0.0
        p_h = min(1.0, r_h * r_h / (2.0 * sh * sh) * math.exp(-h * h / (2.0 * sh * sh)))
        p_v = 0.5 * (math.erf((r_v - v) / (sv * math.sqrt(2.0))) - math.erf((-r_v - v) / (sv * math.sqrt(2.0))))
        return p_h * p_v
    geometric = bool(sig_h and sig_v and r_h is not None and r_v is not None)
    for kind, key, n_air in NEAR_MISS_KINDS:
        if kind in ("contact", "separation") and geometric:
            prob = {"position_sigma_h_m": sig_h, "position_sigma_v_m": sig_v, "collision_h_m": r_h, "collision_v_m": r_v}
        else:
            prob = nm.get(f"{kind}_probability") or ({lv: None for lv in PAUSE_LEVELS} if kind == "reserve" and sigma else {})
            if not isinstance(prob, dict) or (kind != "reserve" and _num(prob.get("central")) is None):
                continue
        rows, skipped = [], 0
        for e in tr.get(key) or []:
            t = float(e.get("t") or 0.0)
            if kind == "separation" and any(t <= x <= t + SEP_IN_CONTACT_S
                                            for x in contact_at.get(tuple(sorted(str(u) for u in e.get("uids") or [])), [])):
                skipped += 1
                continue
            if kind == "reserve" and (e.get("min_air_pct") is None or any(
                    t <= x <= t + DOWN_AFTER_RESERVE_S for x in down_at.get(str(e.get("uid")), []))):
                skipped += 1
                continue
            at = e.get("min_air_at") or e.get("at")
            cls = where.of(float(at[0]), float(at[1])) if isinstance(at, (list, tuple)) and len(at) == 2 else "city"
            plats = (e.get("platforms") or [e.get("platform")] * n_air)[:n_air]
            loss = 0.0
            for p in plats:
                loss += (airframe_per_strike(costs, p or "delivery_drone", "fall") or 0.0) + \
                    (harm_per_strike(costs, "fall", cls) or 0.0)
            pause_lv = {lv: (pause_per_event(costs, schedule_per_hour, kind="fall", cls=cls, level=lv) or 0.0)
                        for lv in PAUSE_LEVELS}
            if kind == "reserve":
                # a pack that runs short mostly trips its voltage failsafe and lands where it is (a
                # crew fetches it); `reserve_fall_share` of them collapse in the air and fall
                fs = _num(nm.get("reserve_fall_share"))
                fs = 1.0 if fs is None else fs
                loss = fs * loss + (1.0 - fs) * landed_away_usd
                pause_lv = {lv: fs * x for lv, x in pause_lv.items()}
            if kind == "reserve":
                p_lv = {lv: reserve_p(e, lv) for lv in PAUSE_LEVELS}
            elif geometric:
                # the range: the least and the most of the chance over the sigma levels (a smaller
                # sigma lowers it for a wide pass and raises it for a close one)
                ps = [collision_p(e, lv) for lv in PAUSE_LEVELS]
                p_lv = {"low": min(ps), "central": collision_p(e, "central"), "high": max(ps)}
            else:
                p_lv = {lv: float(_num(prob.get(lv)) or _num(prob.get("central")) or 0.0) for lv in PAUSE_LEVELS}
            # a pack drained by a compressed hazard (a weak pack drawn `compress` times its rate)
            # breached its reserve as often as that hazard was drawn: at the real rate, as its down
            # would be (realised), divided by the compression
            comp = 1.0
            if kind == "reserve":
                st = [c for x, c in (pack_strikes or {}).get(str(e.get("uid")), []) if x <= t + DOWN_AFTER_RESERVE_S]
                comp = st[-1] if st else 1.0
            usd = {lv: p_lv[lv] * (loss + pause_lv["central"]) / comp for lv in PAUSE_LEVELS}
            # the aircraft that would fall where it was: both of a pair, a reserve's `reserve_fall_share`
            falls = float(len(plats)) * (fs if kind == "reserve" else 1.0)
            for lv in PAUSE_LEVELS:
                fat_tot[lv] += p_lv[lv] * falls * (fatal_per_strike(costs, "fall", cls, lv) or 0.0) / comp
                t1_tot[lv] += p_lv[lv] * falls * (1.0 if cls == "near" else 0.0) / comp
            rows.append({"t_s": round(t, 1), "uids": e.get("uids") or [e.get("uid")], "place": cls,
                         "probability": round(p_lv["central"], 6), **({"compress": comp} if comp > 1.0 else {}),
                         **({"min_air_pct": e.get("min_air_pct")} if kind == "reserve" else
                            {"closest_h_m": e.get("closest_h_m"), "closest_v_m": e.get("closest_v_m")}),
                         "loss_usd": round(loss + pause_lv["central"], 2), "usd": round(usd["central"], 2),
                         "usd_low": round(usd["low"], 2), "usd_high": round(usd["high"], 2)})
        tot = {lv: sum(r["usd" if lv == "central" else f"usd_{lv}"] for r in rows) for lv in PAUSE_LEVELS}
        for lv in PAUSE_LEVELS:
            out["usd_range"][lv] += tot[lv]
        out["by_kind"][kind] = {"events": len(rows), "not_priced_here": skipped,
                                "probability": prob if kind != "reserve" else {"reserve_sigma_pct": sigma},
                                "usd": round(tot["central"], 2), "usd_range": {lv: round(x, 2) for lv, x in tot.items()},
                                "rows": rows[:50]}
    out["usd"] = round(out["usd_range"]["central"], 2)
    out["usd_range"] = {lv: round(x, 2) for lv, x in out["usd_range"].items()}
    out["expected_fatalities"] = {lv: round(x, 9) for lv, x in fat_tot.items()}
    out["expected_tier_1_events"] = {lv: round(x, 9) for lv, x in t1_tot.items()}
    return out


# ---- flights into an active restriction ------------------------------------------------------------

def incursions(m: Model, truth: list[dict[str, Any]], sd: Path | None, costs: dict[str, Any],
               platforms: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Each vehicle airborne inside a restriction the scenario publishes (events.toml [[fault]] with
    `restriction` and a `circle`), in force from `at_s` + `notice_s` for `duration_s`, more than
    `grace_s` after it came into force (one already inside has that long to leave), once per vehicle
    and restriction; priced at the FAA's maximum penalty times a judged chance of enforcement."""
    reg = costs.get("regulatory") or {}
    grace = _num(reg.get("grace_s")) or 60.0
    if _num(reg.get("assessed_penalty_usd")) is not None:
        # cost list 2026-12-11: the chance it is seen x the chance of legal action x the penalty assessed
        each = (_num(reg.get("assessed_penalty_usd")) * (_num(reg.get("detection_probability")) or 0.0)
                * (_num(reg.get("action_probability")) or 0.0))
    else:
        each = ((_num(reg.get("max_penalty_usd")) or 0.0) * (_num(reg.get("enforcement_probability")) or 0.0))
    areas = []
    if sd is not None:
        try:
            ev = tomllib.loads((sd / "events.toml").read_text())
        except (OSError, tomllib.TOMLDecodeError):
            ev = {}
        for f in ev.get("fault") or []:
            if not isinstance(f, dict) or not (f.get("effect") or {}).get("restriction"):
                continue
            c = f.get("circle")
            on = float(f.get("at_s") or 0.0) + float(f.get("notice_s") or 0.0)
            off = on + float(f["duration_s"]) if isinstance(f.get("duration_s"), (int, float)) else m.end_s
            if isinstance(c, dict):
                areas.append({"id": f.get("id"), "lat": float(c["lat"]), "lon": float(c["lon"]),
                              "r": float(c["radius_m"]), "on": on, "off": off})
            else:
                areas.append({"id": f.get("id"), "unpriced": "a polygon (only circles are read)"})
    live = [a for a in areas if "r" in a]
    if not live or not truth:
        return {"incursions": 0, "usd": 0.0, "areas": len(areas),
                "note": "no circle restriction published in the scenario" if not live else "no truth samples",
                "unread": [a["id"] for a in areas if "r" not in a]}
    meta, airborne = judge(m, truth, platforms)
    t0s = (m.t0_ms or 0) / 1000.0
    seen: set[tuple[str, str]] = set()
    rows = []
    for s in truth:
        t = sample_t(s, t0s)
        for a in live:
            if not (a["on"] + grace <= t <= a["off"]):
                continue
            for v in s.get("ours") or []:
                uid = str(v.get("uid"))
                lat, lon = v.get("lat"), v.get("lon")
                if (uid, a["id"]) in seen or not isinstance(lat, (int, float)) or not airborne(uid, v):
                    continue
                if haversine_m(float(lat), float(lon), a["lat"], a["lon"]) <= a["r"]:
                    seen.add((uid, a["id"]))
                    rows.append({"uid": uid, "restriction": a["id"], "t_s": round(t, 1)})
    return {"incursions": len(rows), "usd": round(len(rows) * each, 2), "each_usd": round(each, 2), "list": rows[:20],
            "unread": [a["id"] for a in areas if "r" not in a]}


# ---- the bottom line -------------------------------------------------------------------------------

def compression_adjustment(shortfall: dict[str, Any], regime: dict[str, Any] | None) -> dict[str, Any]:
    """The value and penalties the parcels charged to a compressed hazard lost (shortfall `by_detail`,
    whose detail is the hazard's id), scaled to the real rate: what is added back is (1 - 1 /
    compress) of it."""
    comp = {str(h.get("id")): float(h.get("compress") or 1.0) for h in (regime or {}).get("hazards") or []
            if isinstance(h, dict) and float(h.get("compress") or 1.0) > 1.0}
    rows = []
    back = 0.0
    pen_d = (shortfall or {}).get("penalties_by_cause_detail_usd") or {}
    for c, x in ((shortfall or {}).get("by_cause") or {}).items():
        for d, usd in (x.get("by_detail") or {}).items():
            if d in comp:
                pen = float((pen_d.get(c) or {}).get(d) or 0.0)
                add = (float(usd) + pen) * (1.0 - 1.0 / comp[d])
                back += add
                rows.append({"cause": c, "hazard": d, "compress": comp[d], "value_lost_usd": round(float(usd), 2),
                             "penalties_usd": round(pen, 2), "added_back_usd": round(add, 2)})
    # measure-13: a stand-down the person took because of a compressed hazard's strike (the alert its
    # play answered, model.play_answered) is a response at the drawn rate too: (1 - 1/compress) of the
    # value and penalties charged to it (`stand_down`, by play) is added back as well
    for s in (((shortfall or {}).get("stand_downs") or {}).get("stand_downs") or []):
        a = s.get("answered") or {}
        c = float(a.get("compress") or 1.0)
        usd, pen = float(s.get("charged_usd") or 0.0), float(s.get("penalties_usd") or 0.0)
        if c <= 1.0 or usd + pen <= 0.0:
            continue
        add = (usd + pen) * (1.0 - 1.0 / c)
        back += add
        rows.append({"cause": "stand_down", "hazard": a.get("hazard"), "play": s.get("play"), "compress": c,
                     "value_lost_usd": round(usd, 2), "penalties_usd": round(pen, 2), "added_back_usd": round(add, 2)})
    return {"usd": round(back, 2), "rows": rows}


def risk_rates(exp: dict[str, Any], real: dict[str, Any], near: dict[str, Any], costs: dict[str, Any],
               flight_h: float | None) -> dict[str, Any]:
    """measure-18 (METRICS.md 8.7): risk as the count a regulator approves against, beside the
    dollars and never folded into them: the expected people killed on the ground and the expected
    tier 1 events (a vehicle down near people), each at the real rate, per flight hour, at every
    input's low, central and high together, against the cost list's [risk_target]. From what the
    money already computes: the expected strikes by exposure by place (each hazard's rate, its
    `rate_low` and `rate_high`), the vehicles down that exposure does not price (realised, divided by
    their compression) and the margins flown thin (their chance of a loss)."""
    def blank() -> dict[str, float]:
        return {lv: 0.0 for lv in PAUSE_LEVELS}
    fat = {"exposure": blank(), "realised": blank(), "margins_flown_thin": blank()}
    t1 = {"exposure": blank(), "realised": blank(), "margins_flown_thin": blank()}
    for h in exp.get("hazards") or []:
        if not h.get("computable"):
            continue
        kind = EXPOSURE_TYPES.get(str(h.get("type")))
        rate = _num(h.get("rate")) or 0.0
        scale = {lv: (1.0 if lv == "central" or not rate or _num(h.get(f"rate_{lv}")) is None
                      else float(_num(h.get(f"rate_{lv}"))) / rate) for lv in PAUSE_LEVELS}
        for cls, n in (h.get("expected_strikes_by_place") or {}).items():
            for lv in PAUSE_LEVELS:
                fat["exposure"][lv] += float(n) * scale[lv] * (fatal_per_strike(costs, kind, cls, lv) or 0.0)
                if cls == "near":
                    t1["exposure"][lv] += float(n) * scale[lv]
    for e in real.get("events") or []:
        kind = STRIKE_KIND.get(e.get("outcome"))
        comp = float(e.get("compress") or 1.0)
        for lv in PAUSE_LEVELS:
            fat["realised"][lv] += (fatal_per_strike(costs, kind, str(e.get("place")), lv) or 0.0) / comp
            if kind and e.get("place") == "near":
                t1["realised"][lv] += 1.0 / comp
    for lv in PAUSE_LEVELS:
        fat["margins_flown_thin"][lv] += float((near.get("expected_fatalities") or {}).get(lv) or 0.0)
        t1["margins_flown_thin"][lv] += float((near.get("expected_tier_1_events") or {}).get(lv) or 0.0)
    f_tot = {lv: sum(x[lv] for x in fat.values()) for lv in PAUSE_LEVELS}
    t_tot = {lv: sum(x[lv] for x in t1.values()) for lv in PAUSE_LEVELS}
    tgt = costs.get("risk_target") or {}
    target = _num(tgt.get("fatalities_per_flight_hour"))
    ok = flight_h is not None and flight_h > 0

    def per(x: dict[str, float], k: float = 1.0) -> dict[str, float] | None:
        return {lv: round(v / float(flight_h) * k, 12 if k == 1.0 else 6) for lv, v in x.items()} if ok else None
    f_ph = per(f_tot)
    return {
        "available": ok,
        **({} if ok else {"reason": "no airborne hours in the truth (no truth samples, or nothing flew)"}),
        "flight_hours": None if flight_h is None else round(float(flight_h), 4),
        "flight_hours_from": "the truth's airborne vehicle-hours (harm.exposure.airborne_vehicle_hours)",
        "expected_fatalities": {lv: round(v, 9) for lv, v in f_tot.items()},
        "expected_fatalities_by_source": {k: {lv: round(v, 9) for lv, v in x.items()} for k, x in fat.items()},
        "fatalities_per_flight_hour": f_ph,
        "fatalities_per_million_flight_hours": per(f_tot, 1e6),
        "target_fatalities_per_flight_hour": target,
        "target_source": tgt.get("source"),
        "times_the_target": ({lv: round(v / target, 4) for lv, v in f_ph.items()} if f_ph and target else None),
        "within_target": (f_ph["central"] <= target) if f_ph and target else None,
        "expected_tier_1_events": {lv: round(v, 9) for lv, v in t_tot.items()},
        "expected_tier_1_events_by_source": {k: {lv: round(v, 9) for lv, v in x.items()} for k, x in t1.items()},
        "tier_1_events_per_flight_hour": per(t_tot),
        "tier_1_events_per_1000_flight_hours": per(t_tot, 1e3),
        "tier_1_target": None,
        "tier_1_target_reason": ("no published rate: evaluation.md 8.1's own mark is no tier 1 harm in a run, a count, "
                                 "not a rate"),
        "levels": ("low: every input at its low together (each hazard's rate_low, the low of each [third_party] range, "
                   "each margin's least chance of a loss); high: every input at its high together; central as the "
                   "bottom line prices them"),
        "note": ("a count at the real rate, never folded into the money (the bottom line prices the same harm in "
                 "dollars); the same events the dollars price, so the two are read side by side, never added"),
    }


def staffed_line(bottom: float | None, cost: dict[str, Any], staffing: dict[str, Any] | None,
                 order_hours: float | None) -> dict[str, Any]:
    """measure-18 (METRICS.md 9.3): the bottom line with the operator's wage at the people the
    fleet needs (`staffing.people_needed`) in place of the roster the run had: the as-run bottom
    line, plus the operator component of the operating cost as run, less that many people paid the
    same loaded wage over the same hours. Its range is the people needed at their low and high."""
    if not (staffing or {}).get("available"):
        return {"available": False, "reason": (staffing or {}).get("reason") or "no staffing computed"}
    need = staffing.get("people_needed") or {}
    op = _num((cost.get("components_usd") or {}).get("operator"))
    rostered = _num(cost.get("rostered_operators"))
    if bottom is None or op is None or not rostered:
        return {"available": False, "reason": "the bottom line or the operator's cost is unknown"}
    each = op / rostered

    def at(people: Any) -> dict[str, Any] | None:
        if not isinstance(people, (int, float)):
            return None
        usd = round(bottom + op - people * each, 2)
        return {"people": people, "operator_usd": round(-people * each, 2), "usd": usd,
                "usd_per_order_hour": None if not order_hours else round(usd / order_hours, 2)}
    got = at(need.get("central"))
    return {"available": got is not None, **(got or {"reason": need.get("reason") or "no people needed found"}),
            "low": at(need.get("high")), "high": at(need.get("low")),
            "as_run_people": rostered, "operator_usd_per_person": round(each, 2),
            "note": ("the as-run bottom line with the operator's wage at the people needed; everything else as run "
                     "(the run was flown with its roster, so the throughput lost waiting for the person is still in it); "
                     "`low` is the most people needed, `high` the fewest")}


MODEL_SPEND_NOTE = ("the CLI's own dollar estimate of each model's calls (run.json `model_spend` for the operator arm, "
                    "`officer_spend` for the watch officer), which a subscription is not billed by: a list price, not an "
                    "invoice")


def model_spend_line(spend: dict[str, Any] | None) -> dict[str, Any]:
    """measure-18: what the models cost the run, the operator arm's and the watch officer's
    (`spend.by_actor`, METRICS.md 3.8), as the bottom line charges it: the sum of the dollars each
    actor's spend records. An actor that called a model and recorded no dollars is listed in
    `unpriced_actors` and charged nothing (the figure is then a floor), never guessed."""
    by = (spend or {}).get("by_actor") or {}
    usd: dict[str, float] = {}
    unpriced: list[str] = []
    usd_is: set[str] = set()
    for actor, d in by.items():
        if not isinstance(d, dict):
            continue
        x = _num(d.get("usd"))
        if x is None:
            if any((_num(d.get(k)) or 0) > 0 for k in ("calls", "model_calls", "turns", "tokens")):
                unpriced.append(str(actor))
            continue
        usd[str(actor)] = x
        if d.get("usd_is"):
            usd_is.add(str(d["usd_is"]))
    return {"usd": round(float(sum(usd.values())), 4), "by_actor_usd": {k: round(v, 4) for k, v in usd.items()},
            "usd_is": sorted(usd_is), "unpriced_actors": unpriced,
            "note": MODEL_SPEND_NOTE + ("; an actor that called a model with no dollars recorded is charged nothing, "
                                        "so the line is a floor" if unpriced else "")}


def compute_risk(m: Model, run: dict[str, Any], truth: list[dict[str, Any]], value: dict[str, Any],
                 shortfall: dict[str, Any], cost: dict[str, Any], costs: dict[str, Any] | None,
                 platforms: dict[str, dict[str, Any]], places: dict[str, list[dict[str, Any]]],
                 sd: Path | None, tr: dict[str, Any] | None = None,
                 spend: dict[str, Any] | None = None, staffing: dict[str, Any] | None = None,
                 ledger: dict[str, Any] | None = None) -> dict[str, Any]:
    """The `risk` section: exposure, realised losses at the real rate, harm to people, the pause,
    incursions, and the bottom line with its sensitivity (METRICS.md section 8.6). `spend` is the
    run's model spend by actor (triage.compute_spend): from measure-18 a line of the bottom line."""
    if costs is None or not cost.get("available"):
        return {"available": False, "reason": "no cost list"}
    regime = run.get("disruptions") if isinstance(run.get("disruptions"), dict) else None
    tp = costs.get("third_party") or {}
    where = Places(places, _num(tp.get("near_place_m")) or 60.0, water_of(sd))
    sched = _num((shortfall or {}).get("schedule_usd"))
    sched_ph = sched / (m.rate_s / 3600.0) if sched is not None and m.rate_s > 0 else None
    exp = exposure(m, truth, regime, costs, platforms, where, sched_ph, ledger)
    priced = set(exp.get("priced_by_exposure") or [])
    real = realised(cost.get("losses") or {}, costs, where, priced, sched_ph, regime)
    inc = incursions(m, truth, sd, costs, platforms)
    vis = exceedances(m, truth, costs, platforms)
    near = near_misses(tr, costs, where, sched_ph, pack_strikes_of(m))
    adj = compression_adjustment(shortfall, regime)
    others = cost.get("other_losses") or {}
    earned = _num(value.get("value_earned_usd")) if value.get("available") else None
    pens = _num(value.get("penalties_usd")) if value.get("available") else None
    op_cost = _num(cost.get("total_usd"))
    lines = {
        "value_earned": earned,
        "penalties": None if pens is None else -pens,
        "operating_cost": None if op_cost is None else -op_cost,
        "vehicles_down_realised": -real["airframe_usd"],
        "other_losses": -float(others.get("total_usd") or 0.0),
        "risk_by_exposure_airframe": -float(exp.get("expected_airframe_usd") or 0.0),
        "third_party_harm": -(real["third_party_usd"] + float(exp.get("expected_third_party_usd") or 0.0)),
        "pause": -(real["pause_usd"] + float(exp.get("expected_pause_usd") or 0.0)),
        "regulatory": -(float(inc.get("usd") or 0.0) + float(vis.get("usd") or 0.0)),
        # measure-15: margins flown thin, the loss each risked (judged probabilities)
        "near_misses": -float(near.get("usd") or 0.0),
        "compression_adjustment": adj["usd"],
    }
    # measure-18: the models' spend (the operator arm's model and the watch officer's), the CLI's own
    # estimate, charged as a line: measure-17 reported it and charged nothing
    ms = model_spend_line(spend)
    lines["model_spend"] = -ms["usd"]
    judged = ("third_party_harm", "pause", "regulatory", "near_misses")
    ok = all(v is not None for v in lines.values())

    def total(scale_pen: float, scale_harm: float, skip: tuple[str, ...] = ()) -> float | None:
        if not ok:
            return None
        return round(sum(v * (scale_pen if k == "penalties" else scale_harm if k in judged else 1.0)
                         for k, v in lines.items() if k not in skip), 2)
    from .knobs import PENALTY_SCALES
    oh = m.order_hours

    def per_oh(x: float | None) -> float | None:
        return None if x is None or not oh else round(x / oh, 2)
    sens = {k: {"scale": f, "usd": total(f, f), "usd_per_order_hour": per_oh(total(f, f))}
            for k, f in PENALTY_SCALES.items()}
    bottom = total(1.0, 1.0)
    # the bottom line as measure-17 defined it, without the models' spend, so older comparisons read
    old = ("model_spend",)
    without_spend = {"usd": total(1.0, 1.0, old), "usd_per_order_hour": per_oh(total(1.0, 1.0, old)),
                     "sensitivity": {k: total(f, f, old) for k, f in PENALTY_SCALES.items()},
                     "note": "measure-17's bottom line: every line but the models' spend"}
    pause_long = pause_per_event(costs, sched_ph, "days_high")
    pause_rng = {lv: _r(real["pause_usd_range"][lv] + float((exp.get("expected_pause_usd_range") or {}).get(lv) or 0.0))
                 for lv in PAUSE_LEVELS}
    return {
        "available": True,
        "exposure": exp,
        "realised": real,
        "incursions": inc,
        "visibility": vis,
        "near_misses": near,
        "compression_adjustment": adj,
        "model_spend": ms,
        # measure-18: risk as a rate per flight hour, against the target level (METRICS.md 8.7)
        "rates": risk_rates(exp, real, near, costs, _num((tr or {}).get("airborne_vehicle_hours"))),
        "third_party": {"usd": -lines["third_party_harm"], "realised_usd": real["third_party_usd"],
                        "expected_usd": exp.get("expected_third_party_usd"),
                        "per_fall_usd": {c: _r(harm_per_strike(costs, "fall", c)) for c in PLACE_CLASSES},
                        "per_canopy_usd": {c: _r(harm_per_strike(costs, "canopy", c)) for c in PLACE_CLASSES},
                        "inputs": {k: tp.get(k) for k in ("vsl_usd", "people_per_m2", "exposed_share", "crash_area_m2",
                                                          "near_place_factor", "near_place_m", "controlled_factor",
                                                          "mais_fraction", "struck_fall", "struck_canopy")},
                        "judgements": ["exposed_share", "crash_area_m2", "near_place_factor", "controlled_factor",
                                       "struck_fall", "struck_canopy"],
                        "water_known": where.water is not None,
                        "sensitivity": {k: round(-lines["third_party_harm"] * f, 2) for k, f in PENALTY_SCALES.items()}},
        # measure-15: the pause's probability by how bad the event is, with its range (low, central,
        # high: sim/costs.toml [pause]); the bottom line takes the central
        "pause": {"usd": -lines["pause"], "usd_range": pause_rng,
                  "per_tier_1_event_usd": _r(pause_per_event(costs, sched_ph)),
                  "per_tier_1_event_usd_by_kind": {k: {lv: _r(pause_per_event(costs, sched_ph, kind=k, level=lv))
                                                       for lv in PAUSE_LEVELS} for k in ("fall", "canopy")},
                  "probability_by_kind": {k: {lv: _r(pause_probability(costs, k, "near", lv), 4) for lv in PAUSE_LEVELS}
                                          for k in ("fall", "canopy")},
                  "per_tier_1_event_long_pause_usd": _r(pause_long),
                  "tier_1_events_realised_at_real_rate": real["tier_1_events"],
                  "tier_1_events_expected": round(sum((r.get("expected_strikes_by_place") or {}).get("near", 0.0)
                                                      for r in exp.get("hazards") or []), 6),
                  "schedule_per_order_hour_usd": _r(sched_ph)},
        "bottom_line": {
            "lines_usd": {k: _r(v) for k, v in lines.items()},
            "usd": bottom,
            "usd_per_order_hour": per_oh(bottom),
            "order_hours": None if oh is None else round(oh, 4),
            "sensitivity": sens,
            "sensitivity_note": ("low and high scale the commitments' penalties and the judged harm lines (harm to "
                                 "people, the pause, the regulatory, the margins flown thin) by 0.5 and 2 together; a "
                                 "single bottom line is never a ranking without this range and the interval over seeds"),
            "without_model_spend": without_spend,
            # measure-18: the operator's wage at the people the fleet needs (METRICS.md 9.3)
            "staffed": staffed_line(bottom, cost, staffing, oh),
            "how": ("value earned less the penalties, the operating cost counted here (the rostered operator, the "
                    "vehicles, energy, hub handling), the vehicles down that exposure does not price (at the real "
                    "rate), every other priced loss, the airframe risk by exposure (at the real rate), the expected "
                    "harm to people, the expected pause, the expected regulatory penalty and the loss the margins "
                    "flown thin risked (contacts, separation below its minimum, a reserve breached), and (measure-18) "
                    "the models' spend, the operator arm's and the watch officer's, at the CLI's own estimate; plus the "
                    "value and penalties a compressed hazard's parcels lost, scaled to the real rate. A contribution, "
                    "not an operator's margin: no overheads"),
        },
    }
