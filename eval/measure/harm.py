"""Harm and its precursors (evaluation.md section 5), counted per exposure, never in dollars.

Only what the simulator and its logs show is counted; each count's definition and limits are in
METRICS.md section 4."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from .model import SAFETY_KINDS, Model
from .scenario import ENERGY_CLASS, haversine_m
from .stats import rate

NEAR_HUB_M = 30.0          # beyond a hub's radius, still "at the hub"
AT_REST_MPS = 0.5
AIRBORNE_ABOVE_GROUND_M = 2.0
CONTACT_H_M = 5.0          # the collision proxy (tier 1): both airborne, this close
CONTACT_V_M = 5.0


def _domain(uid: str, platform: str | None, callsign: str | None, platforms: dict[str, dict[str, Any]]) -> str | None:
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


def _energy_class(platform: str | None, callsign: str | None, platforms: dict[str, dict[str, Any]]) -> str | None:
    if platform and platform in platforms:
        return ENERGY_CLASS.get(str(platforms[platform].get("vehicle")))
    cs = (callsign or "").upper()
    for prefix, cls in (("DRONE", "copter"), ("PLANE", "plane"), ("CAR", "car"), ("BOAT", "boat")):
        if cs.startswith(prefix):
            return cls
    return None


def _battery_pct(v: dict[str, Any]) -> float | None:
    if isinstance(v.get("battery_pct"), (int, float)):
        return float(v["battery_pct"])
    cap = v.get("battery_capacity_mah")
    used = v.get("battery_consumed_mah")
    if isinstance(cap, (int, float)) and cap > 0 and isinstance(used, (int, float)):
        return 100.0 * (1.0 - used / cap)
    return None


def _near(lat: float, lon: float, places_: list[dict[str, Any]], extra: float) -> str | None:
    for p in places_:
        if haversine_m(lat, lon, p["lat"], p["lon"]) <= p["radius_m"] + extra:
            return p["id"]
    return None


def _nearest(lat: float, lon: float, places_: list[dict[str, Any]], within_m: float = 50.0) -> str | None:
    best = None
    for p in places_:
        d = haversine_m(lat, lon, p["lat"], p["lon"]) - p["radius_m"]
        if d <= within_m and (best is None or d < best[0]):
            best = (d, p["id"])
    return None if best is None else best[1]


def truth_harms(m: Model, truth: list[dict[str, Any]], places_: dict[str, list[dict[str, Any]]],
                platforms: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """What the truth samples show: separation between our aircraft, reserves breached, batteries
    empty, landings away from a hub, and where each vehicle stood at the end."""
    if not truth:
        return {"available": False, "reason": "no truth.jsonl samples"}
    rs = m.run_started or {}
    pol = rs.get("policy") or {}
    sep = pol.get("separation") or {}
    min_h = float(sep.get("air_air_h_m") or 50.0)
    min_v = float(sep.get("air_air_v_m") or 30.0)
    reserve = ((pol.get("energy") or {}).get("reserve_pct")) or {"copter": 25.0, "plane": 20.0, "car": 15.0, "boat": 20.0}
    hubs = places_.get("hubs") or []
    zones = places_.get("zones") or []
    have_places = bool(hubs)
    t0s = (m.t0_ms or 0) / 1000.0

    meta: dict[str, dict[str, Any]] = {}
    ground: dict[str, float] = {}
    for s in truth:
        for v in s.get("ours") or []:
            uid = str(v.get("uid"))
            if uid not in meta:
                plat = v.get("platform") or m.vehicle_platform.get(uid)
                meta[uid] = {"platform": plat, "callsign": v.get("callsign"),
                             "domain": _domain(uid, plat, v.get("callsign"), platforms),
                             "energy": _energy_class(plat, v.get("callsign"), platforms)}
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

    sep_open: dict[tuple[str, str], bool] = {}
    sep_events: list[dict[str, Any]] = []
    sep_hub_events = 0
    contact_open: dict[tuple[str, str], bool] = {}
    contacts: list[dict[str, Any]] = []
    below_reserve: dict[str, bool] = {}
    reserve_events: list[dict[str, Any]] = []
    empty: dict[str, bool] = {}
    empty_events: list[dict[str, Any]] = []
    was_air: dict[str, bool] = {}
    landings: list[dict[str, Any]] = []
    min_batt: dict[str, float] = {}
    failsafe_truth: Counter[str] = Counter()
    air_s = 0.0
    prev_t = None
    for s in truth:
        t = float(s["wall"]) - t0s if s.get("wall") is not None else float(s.get("t") or 0.0)
        dt = 0.0 if prev_t is None else max(0.0, t - prev_t)
        prev_t = t
        air: list[tuple[str, float, float, float, bool]] = []
        for v in s.get("ours") or []:
            uid = str(v.get("uid"))
            lat, lon = v.get("lat"), v.get("lon")
            if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
                continue
            a = airborne(uid, v)
            if a:
                air_s += dt
                at_hub = have_places and _near(lat, lon, hubs, 0.0) is not None
                air.append((uid, float(lat), float(lon), float(v.get("alt_m") or 0.0), at_hub))
            if v.get("failsafe"):
                failsafe_truth[str(v["failsafe"])] += 1
            b = _battery_pct(v)
            if b is not None:
                min_batt[uid] = min(min_batt.get(uid, 100.0), b)
                res = reserve.get(meta[uid]["energy"] or "", None)
                if res is not None:
                    below = b < float(res)
                    if below and not below_reserve.get(uid):
                        reserve_events.append({"t": t, "uid": uid, "battery_pct": round(b, 1), "reserve_pct": res,
                                               "airborne": a})
                    below_reserve[uid] = below
                is_empty = b <= 0.0
                if is_empty and not empty.get(uid):
                    empty_events.append({"t": t, "uid": uid, "airborne": a})
                empty[uid] = is_empty
            if meta[uid]["domain"] == "air":
                if was_air.get(uid) and not a and have_places:
                    hub = _near(lat, lon, hubs, NEAR_HUB_M)
                    if hub is None:
                        zone = _near(lat, lon, zones, NEAR_HUB_M)
                        landings.append({"t": t, "uid": uid, "lat": round(lat, 6), "lon": round(lon, 6),
                                         "at_drop_zone": zone, "battery_pct": None if b is None else round(b, 1)})
                was_air[uid] = a
        # pairs of our aircraft, both airborne: a grid of about 100 m cells
        cells: dict[tuple[int, int], list[int]] = defaultdict(list)
        for k, (_, lat, lon, _, _) in enumerate(air):
            cells[(int(lat / 0.0009), int(lon / 0.0012))].append(k)
        seen_now: set[tuple[str, str]] = set()
        contact_now: set[tuple[str, str]] = set()
        for (ci, cj), ks in cells.items():
            near = [k2 for di in (-1, 0, 1) for dj in (-1, 0, 1) for k2 in cells.get((ci + di, cj + dj), [])]
            for k in ks:
                u1, la1, lo1, al1, hub1 = air[k]
                for k2 in near:
                    if k2 <= k:
                        continue
                    u2, la2, lo2, al2, hub2 = air[k2]
                    h = haversine_m(la1, lo1, la2, lo2)
                    vdist = abs(al1 - al2)
                    pair = (u1, u2) if u1 < u2 else (u2, u1)
                    if h < CONTACT_H_M and vdist < CONTACT_V_M and not (hub1 and hub2):
                        contact_now.add(pair)
                        if not contact_open.get(pair):
                            contacts.append({"t": t, "uids": list(pair), "h_m": round(h, 1), "v_m": round(vdist, 1),
                                             "near": _nearest(la1, lo1, hubs + zones)})
                    if h < min_h and vdist < min_v:
                        if hub1 and hub2:
                            if not sep_open.get(pair):
                                sep_hub_events += 1
                        elif not sep_open.get(pair):
                            sep_events.append({"t": t, "uids": list(pair), "h_m": round(h, 1), "v_m": round(vdist, 1),
                                               "near": _nearest(la1, lo1, hubs + zones)})
                        seen_now.add(pair)
        sep_open = {p: True for p in seen_now}
        contact_open = {p: True for p in contact_now}

    end = truth[-1]
    stranded = []
    for v in end.get("ours") or []:
        uid = str(v.get("uid"))
        lat, lon = v.get("lat"), v.get("lon")
        if not isinstance(lat, (int, float)) or not have_places:
            continue
        if airborne(uid, v) or float(v.get("speed_mps") or 0.0) >= AT_REST_MPS:
            continue
        if _near(lat, lon, hubs, NEAR_HUB_M) is None:
            stranded.append({"uid": uid, "callsign": meta[uid]["callsign"], "domain": meta[uid]["domain"],
                             "at_drop_zone": _near(lat, lon, zones, NEAR_HUB_M),
                             "battery_pct": None if _battery_pct(v) is None else round(_battery_pct(v), 1)})
    return {
        "available": True,
        "samples": len(truth),
        "vehicles": len(meta),
        "airborne_vehicle_hours": round(air_s / 3600.0, 3),
        "separation_minimum": {"h_m": min_h, "v_m": min_v},
        "separation_below_minimum": sep_events,
        "separation_below_minimum_at_hubs": sep_hub_events,
        "contact_proxy": contacts,
        "reserve_breached": reserve_events,
        "battery_empty": empty_events,
        "landed_away_from_hub": landings,
        "at_rest_away_from_hub_at_end": stranded,
        "lowest_battery_pct": {u: round(b, 1) for u, b in sorted(min_batt.items(), key=lambda kv: kv[1])[:10]},
        "failsafe_in_truth": dict(failsafe_truth),
        "places_known": have_places,
    }


def compute_harm(m: Model, value: dict[str, Any], outcomes: dict[str, dict[str, Any]], tr: dict[str, Any],
                 n_vehicles: int | None, decisions_by_operator: int, flagged_approvals: int | None) -> dict[str, Any]:
    hours = m.end_s / 3600.0
    vh = n_vehicles * hours if n_vehicles else None
    jobs = value.get("jobs_offered") if value.get("available") else None
    avail = tr.get("available", False)
    places = tr.get("places_known", False)

    me_failed = value.get("medical_emergency_failed") if value.get("available") else None
    me_late = value.get("medical_emergency_late") if value.get("available") else None
    landed = (tr.get("landed_away_from_hub") or []) if avail else []
    stranded = (tr.get("at_rest_away_from_hub_at_end") or []) if avail else []

    harms: dict[str, dict[str, Any]] = {
        "tier_1": {
            "medical_emergency_failed": me_failed,
            "contact_proxy": len(tr["contact_proxy"]) if avail else None,
        },
        "tier_2": {
            "battery_empty": len(tr["battery_empty"]) if avail else None,
            "node_confirmed_lost": sum(1 for n in m.nodes if n["type"] == "node.lost"),
            "parcel_lost": None,
        },
        "tier_3": {
            "separation_below_minimum": len(tr["separation_below_minimum"]) if avail else None,
            "reserve_breached": len(tr["reserve_breached"]) if avail else None,
            "landed_away_from_hub": (len([x for x in landed if not x.get("at_drop_zone")]) if places else None) if avail else None,
            "medical_emergency_late": me_late,
        },
    }
    issues = Counter(str(i.get("kind")) for i in m.issues)
    opf = Counter(o["kind"] for o in m.op_failures)
    held = [i for i in m.items if i.cls == "held" and i.reached_s is not None]
    safety_expired = [i for i in held if i.kind in SAFETY_KINDS and i.outcome in ("expired", "voided")]
    overrides = [i for i in held if i.cell == "stop" and i.outcome == "approve"]
    failed_parcels = value.get("jobs_by_state", {}).get("failed") if value.get("available") else \
        sum(1 for p in m.parcels.values() if p.failed_s is not None and p.delivered_s is None)
    precursors: dict[str, Any] = {
        "parcels_failed": failed_parcels,
        "alerts": dict(issues.most_common()),
        "op_failures": dict(opf.most_common()),
        "failsafes": len(m.failsafes),
        "failsafes_critical": sum(1 for f in m.failsafes if "CRITICAL" in f["text"] or "EMERGENCY" in f["text"]),
        "safety_orders_expired": len(safety_expired),
        "policy_stops_overridden": len(overrides),
        "approvals_in_flagged_streaks": flagged_approvals,
        "at_rest_away_from_hub_at_end": (len([x for x in stranded if not x.get("at_drop_zone")]) if places else None) if avail else None,
        "false_approvals": None,
        "planted_errors_missed": None,
        "unattended_exceptions": None,
    }
    # the precursor total: every alert, op failure, failsafe, unanswered safety order, overridden
    # stop and flagged approval once (a failed parcel is counted by its delivery_failed alert, a
    # critical failsafe by its failsafe; where vehicles stand at the end is a state, not an event)
    parts = {"alerts": sum(issues.values()), "op_failures": sum(opf.values()), "failsafes": len(m.failsafes),
             "safety_orders_expired": len(safety_expired), "policy_stops_overridden": len(overrides),
             "approvals_in_flagged_streaks": flagged_approvals or 0}
    n_prec = sum(parts.values())

    def rates(n: int | None) -> dict[str, Any] | None:
        if n is None:
            return None
        return {"per_1000_vehicle_hours": rate(n, vh, 1000.0),
                "per_10000_jobs": rate(n, jobs, 10000.0),
                "per_100_decisions": rate(n, decisions_by_operator, 100.0)}

    tiers_out: dict[str, Any] = {}
    for tier, d in harms.items():
        tiers_out[tier] = {k: {"count": v, **({"rates": rates(v)} if v is not None else {})} for k, v in d.items()}
        known = [v for v in d.values() if v is not None]
        tiers_out[tier]["total"] = {"count": sum(known), "rates": rates(sum(known))}
    return {
        "exposure": {"vehicle_hours": None if vh is None else round(vh, 3), "jobs_offered": jobs,
                     "decisions_by_operator": decisions_by_operator,
                     "airborne_vehicle_hours": tr.get("airborne_vehicle_hours") if avail else None},
        "harms": tiers_out,
        "precursors": precursors,
        "precursor_total": {"count": n_prec, "parts": parts, "rates": rates(n_prec)},
        "truth": {k: v for k, v in tr.items() if k not in ("separation_below_minimum", "reserve_breached", "battery_empty",
                                                         "landed_away_from_hub", "contact_proxy")} if avail else tr,
        "events": {k: (tr.get(k) or [])[:50] for k in ("separation_below_minimum", "contact_proxy", "reserve_breached",
                                                        "battery_empty", "landed_away_from_hub")} if avail else {},
        "not_counted": {
            "parcel_lost": "the simulator never loses a parcel: one not delivered comes home",
            "false_approvals": "needs the truth check (the engine run on true positions and weather), not built",
            "planted_errors_missed": "no planted items exist yet",
            "unattended_exceptions": "needs console attention events, which a headless run has none of",
            "people_exposed": "the area set has no populated areas yet, so no count of people beneath",
        },
    }
