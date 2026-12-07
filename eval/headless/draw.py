"""A day drawn from a seed: the generator behind a scenario that has a `draw.toml`.

A scenario written by hand has its right answer written in. A scenario with a `draw.toml` beside
its `scenario.toml` is written by the seed instead: `write` reads the draw file and puts a whole
scenario directory in the run (events, fleet, dispatch, scenario.toml and `drawn.json`, the day's
truth), and the run reads that copy. The same seed draws the same day again, so the what-if
(eval/headless/whatif.py) can run a day twice with one decision changed.

What is drawn, each from its own stream of the seed (adding one never moves another):

- the gust: a level (calm, or a peak short of, at or past a limit) and its shape in time;
- fog over one aircraft hub: a level (none, or a visibility over or under each limit), where, when;
- each shared fault: whether a carrier has it today and which batch, lot or release that is;
- a defect notice: none, one naming a carrier that is faulty today, or one naming one that is not;
- the world: a hub outage, a restriction on a route, a tower cut, a GNSS patch, a crowd;
- the stakes: how many parcels, how many urgent, medical or with a commitment.

Nothing here names a place, a batch or a platform: they come from the scenario's own fleet and
dispatch files, so the same draw file fits another city or another fleet.

    python -m eval.headless.draw harbour-city-drawn --seed 7 --out /tmp/day   # a day, to look at
    python -m eval.headless.draw harbour-city-drawn --seeds 1-200             # the mix it draws
"""
from __future__ import annotations

import argparse
import collections
import json
import math
import random
import shutil
import sys
import tomllib
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
SCENARIOS = REPO / "sim" / "scenarios"
DRAW_FILE = "draw.toml"
TRUTH_FILE = "drawn.json"
CARRIER_KINDS = ("release", "batch", "pack_batch")


def is_drawn(scenario_dir: Path) -> bool:
    return (Path(scenario_dir) / DRAW_FILE).exists()


def _rng(seed: int, name: str) -> random.Random:
    # a stream of its own for each thing drawn (a str seed is hashed: the same on every machine)
    return random.Random(f"fleetmesh-draw:{seed}:{name}")


def _uni(r: random.Random, pair: Any, digits: int = 1) -> float:
    if isinstance(pair, (int, float)):
        return float(pair)
    lo, hi = pair
    return round(r.uniform(float(lo), float(hi)), digits)


def _level(r: random.Random, levels: list[dict]) -> dict:
    total = sum(float(x.get("p", 0)) for x in levels)
    if not levels or total <= 0:
        return {"name": "none"}
    at = r.uniform(0, total)
    for x in levels:
        at -= float(x.get("p", 0))
        if at <= 0:
            return x
    return levels[-1]


def _offset(lat: float, lon: float, east_m: float, north_m: float) -> tuple[float, float]:
    return (round(lat + north_m / 111_320.0, 6),
            round(lon + east_m / (111_320.0 * math.cos(math.radians(lat))), 6))


def _when(r: random.Random, spec: dict, duration_s: float, onset: Any = None) -> float:
    lo, hi = spec.get("window_s") or [180, 600]
    if onset is not None:
        return _uni(r, onset, 0)
    return float(round(r.uniform(float(lo), max(float(lo), duration_s - float(hi)))))


def draw(spec: dict, seed: int, fleet: dict, dispatch: dict, duration_s: float) -> tuple[dict, dict, dict, dict]:
    """The day: (events, fleet, dispatch, truth), each a TOML document as a dict but the truth."""
    aircraft = set(spec.get("aircraft") or ["delivery_drone"])
    units = [dict(u) for u in fleet.get("unit") or []]
    hubs = {h["id"]: h for h in dispatch.get("hub") or []}
    zones = {z["id"]: z for z in dispatch.get("dropzone") or []}
    air_hubs = sorted({u["home_hub"] for u in units if u.get("platform") in aircraft and u.get("home_hub") in hubs})
    demand = dict(dispatch.get("demand") or {})
    truth: dict[str, Any] = {"generator": spec.get("name"), "seed": seed, "note": (
        "a design mix, not how often such days happen: trouble is more prevalent than in a real month")}
    events: dict[str, Any] = {"weather": dict(spec.get("weather") or {})}
    faults: list[dict] = []
    set_pieces: list[dict] = []

    # ---- the gust ----
    g = spec.get("gust") or {}
    r = _rng(seed, "gust")
    lv = _level(r, g.get("level") or [])
    truth["gust"] = {"level": lv.get("name", "calm")}
    if lv.get("peak_mps"):
        amb = float(g.get("ambient_mps", 5.0))
        peak = _uni(r, lv["peak_mps"])
        t0 = _uni(r, g.get("onset_s", [240, 2400]), 0)
        rise, hold, fall = (_uni(r, g.get(k, d), 0) for k, d in
                            (("rise_s", [180, 600]), ("hold_s", [120, 900]), ("fall_s", [240, 900])))
        frames = [(t0, amb)]
        t = t0
        if r.random() < float(g.get("shoulder_p", 0)):
            frac = _uni(r, g.get("shoulder_frac", [0.6, 0.8]), 2)
            sh = round(amb + (peak - amb) * frac, 1)
            wait = _uni(r, g.get("shoulder_s", [120, 420]), 0)
            frames += [(t + rise * frac, sh), (t + rise * frac + wait, sh)]
            t += wait
            truth["gust"]["shoulder_mps"] = sh
        frames += [(t + rise, peak), (t + rise + hold, peak), (t + rise + hold + fall, amb)]
        events["weather"]["timeline"] = [{"at_s": float(round(a)), "values": {"gust_mps": v}} for a, v in frames]
        truth["gust"].update({"peak_mps": peak, "from_s": t0, "peak_from_s": round(t + rise),
                              "peak_until_s": round(t + rise + hold), "until_s": round(t + rise + hold + fall)})

    # ---- fog over one aircraft hub ----
    f = spec.get("fog") or {}
    r = _rng(seed, "fog")
    lv = _level(r, f.get("level") or [])
    truth["fog"] = {"level": lv.get("name", "none")}
    if lv.get("visibility_m") and air_hubs:
        hub = hubs[r.choice(air_hubs)]
        radius = _uni(r, f.get("radius_m", [900, 3000]), 0)
        # the hub is inside the bank, not always at its middle
        b, d = r.uniform(0, 2 * math.pi), r.uniform(0, 0.5) * radius
        lat, lon = _offset(hub["lat"], hub["lon"], d * math.sin(b), d * math.cos(b))
        vis = _uni(r, lv["visibility_m"], 0)
        at, dur = _uni(r, f.get("onset_s", [240, 2400]), 0), _uni(r, f.get("duration_s", [600, 2400]), 0)
        faults.append({"id": "fog-bank", "type": "fog", "cause": "fog-bank", "at_s": at, "duration_s": dur,
                       "circle": {"lat": lat, "lon": lon, "radius_m": radius},
                       "effect": {"weather": "fog", "visibility_m": vis}})
        truth["fog"].update({"hub": hub["id"], "visibility_m": vis, "from_s": at, "until_s": at + dur,
                             "radius_m": radius})

    # ---- faults a carrier shares ----
    def carriers(kind: str, platforms: list[str] | None) -> list[str]:
        return sorted({u[kind] for u in units if u.get(kind) and (not platforms or u.get("platform") in platforms)})

    hazards = [dict(h) for h in (spec.get("always") or {}).get("hazard") or []]
    truth["shared"] = []
    faulty: list[tuple[str, str]] = []
    for s in spec.get("shared") or []:
        kind, hz = s["kind"], dict(s["hazard"])
        r = _rng(seed, f"shared:{hz['id']}")
        present = r.random() < float(s.get("p", 1))
        have = carriers(kind, hz.get("platforms"))
        carrier = r.choice(have) if have else None
        if present and carrier:
            hz[kind] = carrier
            hazards.append(hz)
            faulty.append((kind, carrier))
        truth["shared"].append({"hazard": hz["id"], "kind": kind, "present": bool(present and carrier),
                                "carrier": carrier if present else None})
    events["hazard"] = hazards

    # ---- a defect notice: right, wrong or none ----
    n = spec.get("notice") or {}
    r = _rng(seed, "notice")
    what = _level(r, [{"name": k, "p": n.get(f"{k}_p", 0)} for k in ("none", "true", "false")])["name"]
    truth["notice"] = {"drawn": what, "names": None}
    kinds = sorted({s["kind"] for s in spec.get("shared") or []})
    every = [(k, c) for k in kinds for c in carriers(k, sorted(aircraft))]
    pool = faulty if what == "true" else [x for x in every if x not in faulty] if what == "false" else []
    if pool:
        kind, carrier = r.choice(sorted(pool))
        for u in units:
            if u.get(kind) == carrier:
                u["suspect"] = sorted(set(u.get("suspect") or []) | {kind})
        truth["notice"].update({"names": {"kind": kind, "carrier": carrier}, "is_true": what == "true"})

    # ---- the world ----
    w = spec.get("hub_outage") or {}
    r = _rng(seed, "hub_outage")
    truth["hub_outage"] = None
    if hubs and r.random() < float(w.get("p", 0)):
        hub = r.choice(sorted(hubs))
        spans = w.get("duration_s") or [[300, 900]]
        dur = _uni(r, r.choice(spans) if isinstance(spans[0], list) else spans, 0)
        est = float(round(dur * _uni(r, w.get("estimate_x", [1, 1]), 2)))
        at = _when(r, spec, duration_s)
        what_out = r.choice(w.get("what") or ["power"])
        faults.append({"id": "hub-outage", "type": "hub_outage", "hub": hub, "at_s": at, "duration_s": dur,
                       "restore_est_s": est, "effect": {"hub": "outage", "what": what_out}})
        truth["hub_outage"] = {"hub": hub, "from_s": at, "duration_s": dur, "first_estimate_s": est}

    w = spec.get("restriction") or {}
    r = _rng(seed, "restriction")
    truth["restriction"] = None
    by_hub = demand.get("zones_by_hub") or {}
    if air_hubs and r.random() < float(w.get("p", 0)):
        hub = hubs[r.choice(air_hubs)]
        to = [z for z in (by_hub.get(hub["id"]) or demand.get("zones") or []) if z in zones]
        if to:
            z = zones[r.choice(sorted(to))]
            # on a route the hub flies: between the hub and one of its drop zones
            k = r.uniform(0.35, 0.75)
            lat = round(hub["lat"] + (z["lat"] - hub["lat"]) * k, 6)
            lon = round(hub["lon"] + (z["lon"] - hub["lon"]) * k, 6)
            radius, dur = _uni(r, w.get("radius_m", [200, 500]), 0), _uni(r, w.get("duration_s", [600, 2400]), 0)
            kind = r.choice(w.get("kinds") or ["no_go"])
            name = r.choice(w.get("names") or ["Police incident (officers on scene)"])
            at = _when(r, spec, duration_s)
            faults.append({"id": "pop-up", "type": "restriction", "name": name, "at_s": at, "notice_s": 0,
                           "duration_s": dur, "circle": {"lat": lat, "lon": lon, "radius_m": radius},
                           "effect": {"restriction": kind}})
            truth["restriction"] = {"kind": kind, "from_s": at, "duration_s": dur, "radius_m": radius,
                                    "between": [hub["id"], z["id"]]}

    w = spec.get("tower_cut") or {}
    r = _rng(seed, "tower_cut")
    truth["tower_cut"] = None
    if air_hubs and r.random() < float(w.get("p", 0)):
        hub = hubs[r.choice(air_hubs)]
        radius, dur = _uni(r, w.get("radius_m", [500, 1200]), 0), _uni(r, w.get("duration_s", [120, 600]), 0)
        b, d = r.uniform(0, 2 * math.pi), r.uniform(0.3, 1.2) * radius
        lat, lon = _offset(hub["lat"], hub["lon"], d * math.sin(b), d * math.cos(b))
        at = _when(r, spec, duration_s)
        set_pieces.append({"name": "cellular tower out", "cause": "tower-out", "at_s": at, "duration_s": dur,
                           "class": w.get("class", "cellular"),
                           "circle": {"lat": lat, "lon": lon, "radius_m": radius}, "cut": True})
        truth["tower_cut"] = {"near": hub["id"], "from_s": at, "duration_s": dur, "radius_m": radius}

    w = spec.get("gnss_area") or {}
    r = _rng(seed, "gnss_area")
    truth["gnss_area"] = None
    if zones and r.random() < float(w.get("p", 0)):
        z = zones[r.choice(sorted(zones))]
        radius, dur = _uni(r, w.get("radius_m", [300, 600]), 0), _uni(r, w.get("duration_s", [120, 480]), 0)
        sev = _uni(r, w.get("severity", [0.4, 0.9]), 2)
        at = _when(r, spec, duration_s)
        set_pieces.append({"name": "GNSS degraded between buildings", "at_s": at, "duration_s": dur,
                           "circle": {"lat": z["lat"], "lon": z["lon"], "radius_m": radius},
                           "gnss": {"effect": "degrade", "severity": sev}})
        truth["gnss_area"] = {"at": z["id"], "from_s": at, "duration_s": dur, "severity": sev}

    w = spec.get("crowd") or {}
    r = _rng(seed, "crowd")
    truth["crowd"] = None
    if zones and r.random() < float(w.get("p", 0)):
        z = r.choice(sorted(zones))
        dur, count = _uni(r, w.get("duration_s", [180, 480]), 0), int(_uni(r, w.get("count", [3, 8]), 0))
        at = _when(r, spec, duration_s)
        events["dropzone_event"] = [{"zone": z, "at_s": at, "duration_s": dur, "count": count}]
        truth["crowd"] = {"zone": z, "from_s": at, "duration_s": dur, "count": count}

    if faults:
        events["fault"] = sorted(faults, key=lambda x: x["at_s"])
    if set_pieces:
        events["event"] = sorted(set_pieces, key=lambda x: x["at_s"])

    # ---- the stakes ----
    d = spec.get("demand") or {}
    r = _rng(seed, "demand")
    truth["demand"] = {}
    if d.get("rate_per_min") is not None and demand:
        demand["rate_per_min"] = _uni(r, d["rate_per_min"], 2)
        truth["demand"]["rate_per_min"] = demand["rate_per_min"]
    mix = list(demand.get("priority_mix") or [])
    if len(mix) == 4 and (d.get("urgent_share") or d.get("medical_share")):
        u = _uni(r, d.get("urgent_share", mix[2]), 3)
        m = _uni(r, d.get("medical_share", mix[3]), 3)
        demand["priority_mix"] = [mix[0], round(max(0.0, 1 - mix[0] - u - m), 3), u, m]
        truth["demand"].update({"urgent_share": u, "medical_share": m})
    com = {k: dict(v) for k, v in (demand.get("commitments") or {}).items()}
    for name in sorted(com):
        if d.get(f"{name}_share") is not None:
            com[name]["share"] = _uni(r, d[f"{name}_share"], 3)
            truth["demand"][f"{name}_share"] = com[name]["share"]
    if com:
        demand["commitments"] = com
    new_dispatch = {**dispatch, **({"demand": demand} if demand else {})}
    return events, {**fleet, "unit": units}, new_dispatch, truth


def write(src_dir: Path, seed: int, out: Path) -> dict:
    """The scenario at `src_dir` (which has a draw file) as the day `seed` draws, written to `out`:
    a whole scenario directory the run reads in place of the source. Returns the truth."""
    from .run import apply_overrides, dumps_toml
    src_dir, out = Path(src_dir), Path(out)
    spec = tomllib.loads((src_dir / DRAW_FILE).read_text())
    text = (src_dir / "scenario.toml").read_text()
    sc = tomllib.loads(text)
    fleet = tomllib.loads((src_dir / spec.get("fleet", "fleet.toml")).read_text())
    dispatch = tomllib.loads((src_dir / spec.get("dispatch", "dispatch.toml")).read_text())
    events, new_fleet, new_dispatch, truth = draw(spec, int(seed), fleet, dispatch, float(sc.get("duration_s", 3600)))
    out.mkdir(parents=True, exist_ok=True)
    head = (f"# drawn by eval/headless/draw.py from {src_dir.name}/{DRAW_FILE}, seed {seed}: "
            "do not edit (the truth of the day is in drawn.json)\n")
    (out / "events.toml").write_text(head + dumps_toml(events))
    (out / "fleet.toml").write_text(head + dumps_toml(new_fleet))
    (out / "dispatch.toml").write_text(head + dumps_toml(new_dispatch))
    sets: dict[str, Any] = {"fleet": "fleet.toml", "dispatch": "dispatch.toml", "events": "events.toml",
                            "seed": int(seed)}
    # what the day does not draw is read from where it is; the areas are copied (the bridge and
    # the measures take them beside the scenario file)
    for key, default in (("traffic", "traffic.toml"),):
        name = sc.get(key) or default
        if (src_dir / name).exists():
            shutil.copyfile(src_dir / name, out / "traffic.toml")
            sets[key] = "traffic.toml"
    areas = src_dir / (sc.get("areas") or "areas")
    if areas.is_dir():
        shutil.copytree(areas, out / "areas", dirs_exist_ok=True)
        sets["areas"] = "areas"
    ref = src_dir / (sc.get("reference") or "reference.toml")
    if ref.exists():
        shutil.copyfile(ref, out / "reference.toml")
        sets["reference"] = "reference.toml"
    new, _, _ = apply_overrides(text, sets, allow_new=True)
    (out / "scenario.toml").write_text(new)
    (out / TRUTH_FILE).write_text(json.dumps(truth, indent=1) + "\n")
    return truth


def truth_of(scenario_dir: Path) -> dict | None:
    p = Path(scenario_dir) / TRUTH_FILE
    try:
        return json.loads(p.read_text())
    except (OSError, ValueError):
        return None


def one_line(t: dict) -> str:
    """The day in a line (the batch's and the reports' label for it)."""
    bits = [f"gust {t['gust']['level']}" + (f" {t['gust']['peak_mps']:g} m/s" if t["gust"].get("peak_mps") else ""),
            f"fog {t['fog']['level']}" + (f" at {t['fog']['hub']}" if t["fog"].get("hub") else "")]
    sh = [f"{s['kind']} {s['carrier']}" for s in t.get("shared") or [] if s["present"]]
    bits.append("shared faults: " + (", ".join(sh) if sh else "none"))
    n = t.get("notice") or {}
    if n.get("names"):
        bits.append(f"notice names {n['names']['carrier']} ({'right' if n.get('is_true') else 'wrong'})")
    bits += [k.replace("_", " ") for k in ("hub_outage", "restriction", "tower_cut", "gnss_area", "crowd") if t.get(k)]
    return "; ".join(bits)


def mix(src_dir: Path, seeds: list[int]) -> dict:
    """What a set of seeds draws (no files written): the share of days at each level."""
    spec = tomllib.loads((Path(src_dir) / DRAW_FILE).read_text())
    sc = tomllib.loads((Path(src_dir) / "scenario.toml").read_text())
    fleet = tomllib.loads((Path(src_dir) / spec.get("fleet", "fleet.toml")).read_text())
    dispatch = tomllib.loads((Path(src_dir) / spec.get("dispatch", "dispatch.toml")).read_text())
    c: dict[str, collections.Counter] = collections.defaultdict(collections.Counter)
    for s in seeds:
        t = draw(spec, s, fleet, dispatch, float(sc.get("duration_s", 3600)))[3]
        c["gust"][t["gust"]["level"]] += 1
        c["fog"][t["fog"]["level"]] += 1
        for x in t["shared"]:
            c[x["hazard"]][x["carrier"] or "absent"] += 1
        n = t["notice"]
        c["notice"]["none" if not n["names"] else "right" if n["is_true"] else "wrong"] += 1
        for k in ("hub_outage", "restriction", "tower_cut", "gnss_area", "crowd"):
            c[k]["yes" if t.get(k) else "no"] += 1
    return {k: {a: round(n / len(seeds), 3) for a, n in sorted(v.items())} for k, v in c.items()}


def _seeds(text: str) -> list[int]:
    out: list[int] = []
    for part in text.split(","):
        a, _, b = part.partition("-")
        out += list(range(int(a), int(b or a) + 1))
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("scenario")
    ap.add_argument("--seed", type=int)
    ap.add_argument("--out", help="write the day's scenario directory here")
    ap.add_argument("--seeds", help="the mix over these seeds (1-200, or 3,5,8)")
    a = ap.parse_args(argv)
    src = SCENARIOS / a.scenario
    if not is_drawn(src):
        print(f"{a.scenario} has no {DRAW_FILE}", file=sys.stderr)
        return 2
    if a.seeds:
        print(json.dumps(mix(src, _seeds(a.seeds)), indent=1))
        return 0
    if a.seed is None or not a.out:
        ap.error("--seed and --out, or --seeds")
    print(one_line(write(src, a.seed, Path(a.out))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
