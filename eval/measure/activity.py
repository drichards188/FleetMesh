"""What each vehicle did, from the simulator's truth samples: on duty, active (airborne for an
aircraft, moving for a ground or surface vehicle) and the distance it covered (METRICS.md
section 8.2). Harm (airborne pairs) and cost (hours and kilometres) read the same judgement."""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Callable

from .model import Model
from .scenario import ENERGY_CLASS, haversine_m

AIRBORNE_ABOVE_GROUND_M = 2.0
MOVING_MPS = 0.5           # slower than this, a ground or surface vehicle is at rest


def domain_of(platform: str | None, callsign: str | None, platforms: dict[str, dict[str, Any]]) -> str | None:
    if platform and platform in platforms:
        return platforms[platform].get("domain")
    cs = (callsign or "").upper()
    if cs.startswith(("DRONE", "PLANE")):
        return "air"
    if cs.startswith(("CAR", "ROBOT", "VAN")):
        return "ground"
    if cs.startswith("BOAT"):
        return "surface"
    return None


def energy_class_of(platform: str | None, callsign: str | None, platforms: dict[str, dict[str, Any]]) -> str | None:
    if platform and platform in platforms:
        return ENERGY_CLASS.get(str(platforms[platform].get("vehicle")))
    cs = (callsign or "").upper()
    for prefix, cls in (("DRONE", "copter"), ("PLANE", "plane"), ("CAR", "car"), ("BOAT", "boat")):
        if cs.startswith(prefix):
            return cls
    return None


def _callsign_platforms() -> dict[str, str]:
    """Each platform's callsign prefix (sim/swarm.py `callsign_prefix`: the catalog's `callsign`,
    else its id without `delivery_`), to its id, from sim/platforms.toml."""
    global _CALLSIGNS
    if _CALLSIGNS is None:
        import tomllib
        from pathlib import Path
        out: dict[str, str] = {}
        try:
            cat = tomllib.loads((Path(__file__).resolve().parents[2] / "sim" / "platforms.toml").read_text())
        except OSError:
            cat = {}
        for pid, spec in cat.items():
            if isinstance(spec, dict):
                out[str(spec.get("callsign") or pid.removeprefix("delivery_")).upper()] = pid
        _CALLSIGNS = out
    return _CALLSIGNS


_CALLSIGNS: dict[str, str] | None = None


def platform_from_callsign(callsign: str | None) -> str | None:
    """A vehicle's platform from its callsign ("DRONE 3", "WINGXL 2"): the words before its number
    are its platform's callsign prefix."""
    cs = (callsign or "").upper().strip()
    head = cs.rsplit(" ", 1)[0] if " " in cs else cs
    known = _callsign_platforms()
    if head in known:
        return known[head]
    for prefix, plat in (("DRONE", "delivery_drone"), ("PLANE", "delivery_plane"), ("CAR", "delivery_car"),
                         ("BOAT", "delivery_boat")):
        if cs.startswith(prefix):
            return plat
    return None


def sample_t(s: dict[str, Any], t0_s: float) -> float:
    return float(s["wall"]) - t0_s if s.get("wall") is not None else float(s.get("t") or 0.0)


def judge(m: Model, truth: list[dict[str, Any]], platforms: dict[str, dict[str, Any]]
          ) -> tuple[dict[str, dict[str, Any]], Callable[[str, dict[str, Any]], bool]]:
    """Each vehicle's platform, callsign, domain and energy class, and the airborne test
    (METRICS.md section 4): the sample's `in_air` when given; else, for an air platform, armed and
    more than 2 m above its ground (its lowest altitude while disarmed, else the fleet's median of
    those); ground and surface vehicles never are."""
    meta: dict[str, dict[str, Any]] = {}
    ground: dict[str, float] = {}
    for s in truth:
        for v in s.get("ours") or []:
            uid = str(v.get("uid"))
            if uid not in meta:
                plat = v.get("platform") or m.vehicle_platform.get(uid)
                meta[uid] = {"platform": plat, "callsign": v.get("callsign"),
                             "domain": domain_of(plat, v.get("callsign"), platforms),
                             "energy": energy_class_of(plat, v.get("callsign"), platforms)}
            if v.get("armed") is False and isinstance(v.get("alt_m"), (int, float)):
                ground[uid] = min(ground.get(uid, float("inf")), float(v["alt_m"]))
    fallback_ground = sorted(ground.values())[len(ground) // 2] if ground else 0.0

    def airborne(uid: str, v: dict[str, Any]) -> bool:
        if isinstance(v.get("in_air"), bool):
            return v["in_air"]
        if meta[uid]["domain"] != "air":
            return False
        if isinstance(v.get("agl_m"), (int, float)):
            return bool(v.get("armed")) and v["agl_m"] > AIRBORNE_ABOVE_GROUND_M
        alt = v.get("alt_m")
        if not isinstance(alt, (int, float)):
            return bool(v.get("armed"))
        return bool(v.get("armed")) and alt - ground.get(uid, fallback_ground) > AIRBORNE_ABOVE_GROUND_M

    return meta, airborne


def vehicle_activity(m: Model, truth: list[dict[str, Any]], platforms: dict[str, dict[str, Any]],
                     fleet: dict[str, Any] | None = None) -> dict[str, Any]:
    """Per platform: vehicles, hours on duty (vehicles x run hours), active hours (an aircraft
    airborne, a ground or surface vehicle moving at 0.5 m/s or more, at the later of two samples)
    and kilometres (great-circle steps between a vehicle's consecutive samples)."""
    hours = m.end_s / 3600.0
    if not truth:
        by: dict[str, dict[str, Any]] = defaultdict(lambda: {"vehicles": 0})
        for uid, v in (fleet or {}).items():
            plat = (v or {}).get("platform") if isinstance(v, dict) else None
            by[str(plat or "unknown")]["vehicles"] += 1
        return {"available": False, "reason": "no truth.jsonl samples: active hours and distance are unknown",
                "by_platform": {p: {"vehicles": d["vehicles"], "on_duty_h": round(d["vehicles"] * hours, 4),
                                    "active_h": None, "distance_km": None} for p, d in sorted(by.items())}}
    meta, airborne = judge(m, truth, platforms)
    t0s = (m.t0_ms or 0) / 1000.0
    active_s: dict[str, float] = defaultdict(float)
    dist_m: dict[str, float] = defaultdict(float)
    last: dict[str, tuple[float, float]] = {}
    prev_t: float | None = None
    for s in truth:
        t = sample_t(s, t0s)
        dt = 0.0 if prev_t is None else max(0.0, t - prev_t)
        prev_t = t
        for v in s.get("ours") or []:
            uid = str(v.get("uid"))
            lat, lon = v.get("lat"), v.get("lon")
            if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
                continue
            if meta[uid]["domain"] == "air":
                active = airborne(uid, v)
            elif isinstance(v.get("speed_mps"), (int, float)):
                active = float(v["speed_mps"]) >= MOVING_MPS
            else:
                active = v.get("at_rest") is False
            if active:
                active_s[uid] += dt
            if uid in last:
                dist_m[uid] += haversine_m(last[uid][0], last[uid][1], float(lat), float(lon))
            last[uid] = (float(lat), float(lon))
    by_p: dict[str, dict[str, Any]] = {}
    for uid, mt in meta.items():
        plat = str(mt["platform"] or platform_from_callsign(mt["callsign"]) or "unknown")
        d = by_p.setdefault(plat, {"vehicles": 0, "domain": mt["domain"], "active_s": 0.0, "distance_m": 0.0})
        d["vehicles"] += 1
        d["active_s"] += active_s.get(uid, 0.0)
        d["distance_m"] += dist_m.get(uid, 0.0)
    out = {}
    for plat, d in sorted(by_p.items()):
        out[plat] = {"vehicles": d["vehicles"], "domain": d["domain"], "on_duty_h": round(d["vehicles"] * hours, 4),
                     "active_h": round(d["active_s"] / 3600.0, 4), "distance_km": round(d["distance_m"] / 1000.0, 3),
                     "active_is": "airborne" if d["domain"] == "air" else f"moving at {MOVING_MPS} m/s or more"}
    return {"available": True, "samples": len(truth), "by_platform": out,
            "vehicles": sum(d["vehicles"] for d in out.values()),
            "on_duty_h": round(sum(d["on_duty_h"] for d in out.values()), 4),
            "active_h": round(sum(d["active_h"] for d in out.values()), 4),
            "distance_km": round(sum(d["distance_km"] for d in out.values()), 3)}
