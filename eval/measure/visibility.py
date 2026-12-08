"""Flights under the visibility minimum (METRICS.md section 8.6, `risk.visibility`; cost list
2026-12-12): the regulatory side of flying in marginal visibility.

14 CFR 107.51(c) asks a small unmanned aircraft's flight visibility to be no less than 3 statute
miles (4,828 m). Each flight under it is its own violation (49 U.S.C. 46301(a)). A flight counts once
it has been airborne where the truth says the visibility is under the minimum (`visibility_m`, the
weather the rules read, its fog banks included) for more than the grace in all, the time one caught
out by the weather needs to come home and land; it is priced as an incursion is (risk.incursions):
the penalty the FAA assesses x the chance of legal action x the chance it learns of it, the last
the minimum's own (sim/costs.toml [regulatory] `visibility_*`). The see-and-avoid risk the minimum
guards is priced apart, by exposure (sim/world-hazards.toml `vis-traffic-strike`).
"""

from __future__ import annotations

from typing import Any

from .activity import judge, sample_t
from .model import Model


def _num(x: Any) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


# the world's hazards whose strike is on a crewed aircraft: ours falls (risk.EXPOSURE_TYPES) and the
# other aircraft's people are at stake too (mid_air_usd)
CREWED_TYPES = ("vis_traffic_strike",)


def mid_air_usd(costs: dict[str, Any]) -> float:
    """The expected loss aboard the crewed aircraft in one collision with ours (sim/costs.toml
    [mid_air]): the chance it is lost with those aboard x the people aboard x VSL; 0 without it."""
    ma = costs.get("mid_air") or {}
    p, n = _num(ma.get("loss_probability")), _num(ma.get("aboard"))
    vsl = _num((costs.get("third_party") or {}).get("vsl_usd"))
    return 0.0 if None in (p, n, vsl) else p * n * vsl


def exceedances(m: Model, truth: list[dict[str, Any]], costs: dict[str, Any],
                platforms: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Each flight of a listed platform airborne under the visibility minimum for more than the
    grace, once a flight, with its expected penalty."""
    reg = costs.get("regulatory") or {}
    vmin = _num(reg.get("visibility_min_m"))
    if vmin is None:
        return {"exceedances": 0, "usd": 0.0, "note": "the cost list names no visibility minimum (before 2026-12-12)"}
    grace = _num(reg.get("visibility_grace_s")) or 0.0
    plats = set(reg.get("visibility_platforms") or [])
    each = ((_num(reg.get("assessed_penalty_usd")) or 0.0) * (_num(reg.get("action_probability")) or 0.0)
            * (_num(reg.get("visibility_detection_probability")) or 0.0))
    out: dict[str, Any] = {"min_m": vmin, "grace_s": grace, "each_usd": round(each, 2), "platforms": sorted(plats)}
    if not truth:
        return {**out, "exceedances": 0, "usd": 0.0, "note": "no truth samples"}
    meta, airborne = judge(m, truth, platforms)
    t0s = (m.t0_ms or 0) / 1000.0
    flight: dict[str, dict[str, Any]] = {}   # each vehicle's flight now: its start, its time under
    rows: list[dict[str, Any]] = []
    under_h, flights_under, read = 0.0, 0, False
    prev: dict[str, float] = {}
    for s in truth:
        t = sample_t(s, t0s)
        for v in s.get("ours") or []:
            uid = str(v.get("uid"))
            dt = max(0.0, t - prev.get(uid, t))
            prev[uid] = t
            if meta.get(uid, {}).get("platform") not in plats:
                continue
            if not airborne(uid, v):
                flight.pop(uid, None)
                continue
            f = flight.setdefault(uid, {"from_s": t, "under_s": 0.0, "min_m": None, "counted": False})
            vis = _num(v.get("visibility_m"))
            if vis is None:
                continue
            read = True
            if vis >= vmin:
                continue
            if f["under_s"] == 0.0:
                flights_under += 1
                f["first_under_s"] = t
            f["under_s"] += dt
            under_h += dt / 3600.0
            f["min_m"] = vis if f["min_m"] is None else min(f["min_m"], vis)
            if not f["counted"] and f["under_s"] > grace:
                f["counted"] = True
                rows.append({"uid": uid, "platform": meta[uid]["platform"], "flight_from_s": round(f["from_s"], 1),
                             "first_under_s": round(f["first_under_s"], 1), "t_s": round(t, 1), "rec": f})
    for r in rows:
        f = r.pop("rec")
        r["under_s"] = round(f["under_s"], 1)
        r["min_visibility_m"] = f["min_m"]
    if not read:
        return {**out, "exceedances": 0, "usd": 0.0, "note": "the truth carries no visibility where the vehicles were"}
    return {**out, "exceedances": len(rows), "usd": round(len(rows) * each, 2),
            "flights_under": flights_under, "airborne_h_under": round(under_h, 3), "list": rows[:30]}
