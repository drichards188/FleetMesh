"""The hubs' own traffic (METRICS.md section 4.4): launches and the gaps between them, and the
arrival holds rules 17 logs (how many, how long, the energy they cost), with the waits in the air
for a hub that any rules version shows, so runs before rules 17 compare; rules 18's energy-first
holders (where each came down), diverts and releases, and the batteries emptied after a hold."""

from __future__ import annotations

from collections import defaultdict
from statistics import median
from typing import Any

from .activity import judge, sample_t
from .model import Model
from .scenario import haversine_m

NEAR_HUB_M = 30.0                # beyond a hub's radius, still "at the hub" (as harm.py)
FLEET_CODES = ("SEP_ROUTE_CONFLICT", "SEP_MARGINAL", "SEP_HUB_ZONE")    # the bridge's fleet sequencing codes
HOLD_ENERGY_SOURCE = ("battery: the hold events' battery_pct at its start and end (the simulator's battery "
                      "model, which draws 0.85 of cruise in a hover); kWh: the time held x the platform's "
                      "energy_kwh_per_active_h in sim/costs.toml (a hover charged as cruise)")


def _r(x: float | None, n: int = 1) -> float | None:
    return None if x is None else round(x, n)


def _hub_of(lat: float, lon: float, hubs: list[dict[str, Any]]) -> str | None:
    for h in hubs:
        if haversine_m(lat, lon, h["lat"], h["lon"]) <= h["radius_m"] + NEAR_HUB_M:
            return h["id"]
    return None


def _stats(xs: list[float]) -> dict[str, Any]:
    return {"n": len(xs), "mean": _r(sum(xs) / len(xs)) if xs else None, "max": _r(max(xs)) if xs else None,
            "total": _r(sum(xs))}


def compute_hub(m: Model, truth: list[dict[str, Any]], places_: dict[str, list[dict[str, Any]]],
                platforms: dict[str, dict[str, Any]], costs: dict[str, Any] | None,
                tr: dict[str, Any] | None = None) -> dict[str, Any]:
    hubs = places_.get("hubs") or []
    if not truth or not hubs:
        return {"available": False, "reason": "no truth samples" if not truth else "the scenario has no hubs"}
    hours = None if m.short or m.rate_s <= 0 else m.rate_s / 3600.0
    t0s = (m.t0_ms or 0) / 1000.0
    meta, airborne = judge(m, truth, platforms)

    # each vehicle's samples: (t, airborne, lat, lon)
    track: dict[str, list[tuple[float, bool, float, float]]] = defaultdict(list)
    for s in truth:
        t = sample_t(s, t0s)
        for v in s.get("ours") or []:
            lat, lon = v.get("lat"), v.get("lon")
            if isinstance(lat, (int, float)) and isinstance(lon, (int, float)):
                uid = str(v.get("uid"))
                track[uid].append((t, airborne(uid, v), float(lat), float(lon)))

    # launches: on the ground at a hub, in the air at the next sample; timed at the order dispatched
    # between the two samples when there is one (the samples are some seconds apart)
    dispatched: dict[str, list[float]] = defaultdict(list)
    for it in m.intents.values():
        if it.dispatched_s is not None:
            for u in it.uids:
                dispatched[u].append(it.dispatched_s)
    for u in dispatched:
        dispatched[u].sort()
    launches: dict[str, list[float]] = defaultdict(list)
    for uid, pts in track.items():
        for (t1, a1, la1, lo1), (t2, a2, _, _) in zip(pts, pts[1:]):
            if a1 or not a2:
                continue
            hub = _hub_of(la1, lo1, hubs)
            if hub is None:
                continue
            within = [d for d in dispatched.get(uid, []) if t1 - 1.0 <= d <= t2]
            launches[hub].append(within[-1] if within else t2)

    # rules 17's holds, start to end (one with no end lasts to the run's end)
    kwh_h = {}
    for plat, c in ((costs or {}).get("platform") or {}).items():
        if isinstance(c, dict) and isinstance(c.get("energy_kwh_per_active_h"), (int, float)):
            kwh_h[plat] = float(c["energy_kwh_per_active_h"])
    open_: dict[str, dict[str, Any]] = {}
    holds: list[dict[str, Any]] = []

    def close(uid: str, t: float, data: dict[str, Any] | None, ended: str) -> None:
        h = open_.pop(uid)
        h["held_s"] = max(0.0, t - h["t"])
        h["ended"] = ended
        b0, b1 = h.get("battery_start"), (data or {}).get("battery_pct")
        h["battery_used_pct"] = (b0 - b1) if isinstance(b0, (int, float)) and isinstance(b1, (int, float)) else None
        plat = meta.get(uid, {}).get("platform")
        h["kwh"] = h["held_s"] / 3600.0 * kwh_h[plat] if plat in kwh_h else None
        holds.append(h)

    no_divert: list[dict[str, Any]] = []
    for e in sorted(m.holds, key=lambda e: e["t"]):
        d, uid = e["data"], e["uid"]
        phase = d.get("phase")
        if phase == "start":
            if uid in open_:
                close(uid, e["t"], None, "started again")
            open_[uid] = {"t": e["t"], "uid": uid, "hub": d.get("hub"), "how": d.get("how"),
                          "battery_start": d.get("battery_pct"), "priority": False}
        elif phase == "priority" and uid in open_:
            open_[uid]["priority"] = True
        elif phase == "divert" and uid in open_:
            open_[uid]["divert_to"] = d.get("to")
        elif phase == "no_divert":
            no_divert.append({"t": e["t"], "uid": uid, "hub": d.get("hub")})
        elif phase == "end" and uid in open_:
            close(uid, e["t"], d, str(d.get("ended") or "ended"))
    open_at_end = len(open_)
    for uid in list(open_):
        close(uid, m.end_s, None, "open at the run's end")

    # where each holder came down after its hold: the first sample on the ground after the hold
    # ended (at its hub, at another hub, away from any hub; none by the run's end)
    def came_down(uid: str, after: float) -> tuple[str, float | None]:
        for t, up, la, lo in track.get(uid, []):
            if t >= after and not up:
                return (_hub_of(la, lo, hubs) or "", t)
        return ("", None)

    for h in holds:
        where, t_down = came_down(h["uid"], h["t"] + h["held_s"])
        h["landed"] = None if t_down is None else ("at its hub" if where == h["hub"] else
                                                   "at another hub" if where else "away from a hub")
    # a battery emptied after a hold: the simulator's battery_empty for a vehicle that held earlier
    empty = (tr or {}).get("battery_empty") or []
    held_from: dict[str, float] = {}
    for h in holds:
        held_from[h["uid"]] = min(held_from.get(h["uid"], h["t"]), h["t"])
    empty_after = [e for e in empty if str(e.get("uid")) in held_from and float(e.get("t") or 0.0) >= held_from[str(e.get("uid"))]]

    # waits in the air for the fleet's sequencing (any rules version): from the first such wait to
    # the vehicle's next order of that kind (its return or delivery going)
    orders: dict[str, list[tuple[float, str]]] = defaultdict(list)
    for it in m.intents.values():
        for u in it.uids:
            orders[u].append((it.created_s, it.kind))

    def in_air_at(uid: str, t: float) -> tuple[bool, str | None]:
        last = None
        for p in track.get(uid, []):
            if p[0] > t:
                break
            last = p
        return (False, None) if last is None else (last[1], _hub_of(last[2], last[3], hubs))

    air_waits: list[dict[str, Any]] = []
    busy_until: dict[str, float] = {}
    for w in sorted(m.waits, key=lambda w: w["t"]):
        uid, kind = w["uid"], w.get("order")
        if not w.get("sequenced") or kind not in ("return_to_hub", "deliver"):
            continue
        if not w["codes"] or not all(c in FLEET_CODES for c in w["codes"]):
            continue
        if w["t"] < busy_until.get(uid, -1.0):
            continue
        up, at = in_air_at(uid, w["t"])
        if not up:
            continue
        nxt = [t for t, k in orders.get(uid, []) if t > w["t"] and k == kind]
        end = min(nxt) if nxt else m.end_s
        busy_until[uid] = end
        air_waits.append({"t": w["t"], "uid": uid, "order": kind, "s": end - w["t"], "at_hub": at, "open": not nxt})

    def per_hub(hub: str | None) -> dict[str, Any]:
        ls = sorted(launches[hub]) if hub else sorted(t for v in launches.values() for t in v)
        gaps = [b - a for a, b in zip(ls, ls[1:])] if hub else [
            b - a for v in launches.values() for a, b in zip(sorted(v), sorted(v)[1:])]
        hs = [h for h in holds if hub is None or h["hub"] == hub]
        held = [h["held_s"] for h in hs]
        used = [h["battery_used_pct"] for h in hs if h["battery_used_pct"] is not None]
        kwh = [h["kwh"] for h in hs if h["kwh"] is not None]
        how: dict[str, int] = defaultdict(int)
        for h in hs:
            how[str(h["how"])] += 1
        return {
            "launches": len(ls),
            "launches_per_hour": _r(len(ls) / hours, 2) if hours else None,
            "launch_gap_s": {"n": len(gaps), "min": _r(min(gaps)) if gaps else None,
                             "median": _r(median(gaps)) if gaps else None},
            "holds": len(hs),
            "holds_per_hour": _r(len(hs) / hours, 2) if hours else None,
            "hold_s": _stats(held),
            "hold_how": dict(sorted(how.items())),
            "holds_put_first": sum(1 for h in hs if h["priority"]),
            # rules 18: those put first (energy first) that came down at their hub after their hold
            "energy_priority_landings": sum(1 for h in hs if h["priority"] and h["landed"] == "at its hub"
                                            and not h.get("divert_to")),
            "put_first_landed_away": sum(1 for h in hs if h["priority"] and h["landed"] == "away from a hub"),
            "diverts": sum(1 for h in hs if h.get("divert_to")),
            "diverts_landed_at_a_hub": sum(1 for h in hs if h.get("divert_to") and h["landed"] == "at another hub"),
            "hold_energy": {"battery_pct_points": _r(sum(used), 2) if used else (0.0 if not hs else None),
                            "kwh": _r(sum(kwh), 4) if kwh else (0.0 if not hs else None)},
        }

    names = sorted({h["id"] for h in hubs})
    waits_s = [w["s"] for w in air_waits]
    return {
        "available": True,
        "hold_energy_source": HOLD_ENERGY_SOURCE,
        "by_hub": {h: per_hub(h) for h in names},
        "total": {**per_hub(None), "holds_open_at_end": open_at_end,
                  "hold_energy_issues": sum(1 for i in m.issues if i.get("kind") == "hold_energy"),
                  "no_divert": len(no_divert),
                  "battery_empty_after_hold": len(empty_after) if tr is not None else None,
                  "releases": sum(1 for r in m.releases if (r.get("data") or {}).get("phase") == "start")},
        "air_waits_for_hub": {**_stats(waits_s), "per_hour": _r(len(waits_s) / hours, 2) if hours else None,
                              "open_at_end": sum(1 for w in air_waits if w["open"])},
        "holds": [{k: (_r(v, 2) if isinstance(v, float) else v) for k, v in h.items()} for h in holds[:50]],
    }
