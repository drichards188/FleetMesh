"""Harm and its precursors (evaluation.md section 5), counted per exposure, never in dollars.

Only what the simulator and its logs show is counted; each count's definition and limits are in
METRICS.md section 4."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from .model import SAFETY_KINDS, Model
from .activity import judge, sample_t
from .scenario import haversine_m
from .stats import rate

NEAR_HUB_M = 30.0          # beyond a hub's radius, still "at the hub"
SURFACE_MIN_M = 30.0       # a vessel's minimum from other vessels (policy separation.surface_surface_m)
REFLOAT_S = 60.0           # a vessel aground again this soon after it floated is the same grounding
AT_REST_MPS = 0.5
CONTACT_H_M = 5.0          # the collision proxy (tier 1): both airborne, this close
CONTACT_V_M = 5.0
# at a hub, where drones climb and descend over stands a few metres apart (rules 17's pad
# columns), the proxy is one column: closer than half the pad minimum (policy
# separation.pad_column_m, else this, rules 17's default), within CONTACT_V_M
PAD_COLUMN_M = 4.0


# injected faults that bring a vehicle down (a `disruption` delivery event's `type`): a motor lost
# under a parachute, a structure struck, a land detector tripping in the air, a flight terminated
DOWN_TYPES = ("motor_loss", "obstacle_strike", "common_mode", "false_landing", "flight_termination", "parachute")


def _battery_pct(v: dict[str, Any]) -> float | None:
    """The pack's charge: its true charge where the truth has it (`battery_true_pct`, the stand-ins'
    own, 2026-12-06), else what its gauge says (`battery_pct`, else from the mAh used). A pack
    weaker than its gauge (an injected battery gap) runs out while the gauge still shows charge."""
    for k in ("battery_true_pct", "battery_pct"):
        if isinstance(v.get(k), (int, float)) and not isinstance(v.get(k), bool):
            return float(v[k])
    cap = v.get("battery_capacity_mah")
    used = v.get("battery_consumed_mah")
    if isinstance(cap, (int, float)) and cap > 0 and isinstance(used, (int, float)):
        return 100.0 * (1.0 - used / cap)
    return None


def _down_of(v: Any) -> dict[str, Any] | None:
    """A truth record's `down` (the vehicle came down): a dict (`how`, `t`/`at_s`, `over_people`),
    `true`, or the way it came down as a string; None when it did not."""
    if not v:
        return None
    if isinstance(v, dict):
        return v
    if isinstance(v, str):
        return {"how": v}
    return {}


# how a vehicle came down (the world model's `down.how`, 2026-12-06) and what became of it
# (measure-11): an aircraft that landed itself intact away from a hub (its failsafe's LAND) is
# landed away, not lost; one that came down under its parachute is inspected and repaired, or
# written off, as the cost list's [parachute] outcome says; the rest fell and are written off
LANDED_AWAY_HOW = ("forced_landing",)
PARACHUTE_HOW = ("under_parachute",)


def outcome_of(how: Any, parachute: str = "repaired") -> str:
    """What became of a vehicle that came down, from how it came down: `landed_away` (a failsafe's
    landing, intact), `repaired` (under its parachute, when the cost list says such an airframe is
    inspected and repaired) or `written_off` (it fell, or it is not known how it came down)."""
    h = str(how or "")
    if h in LANDED_AWAY_HOW:
        return "landed_away"
    if h in PARACHUTE_HOW or "parachute" in h.lower():
        return "repaired" if parachute == "repaired" else "written_off"
    return "written_off"


def _flew_on(e: dict[str, Any]) -> bool:
    """A vehicle that landed away and flew again from where it landed (before any crew fetched it)."""
    f, b = e.get("flew_on_s"), e.get("back_s")
    return f is not None and (b is None or f < b)


def vehicles_down(m: Model, tr: dict[str, Any], parachute: str = "repaired") -> dict[str, Any]:
    """Every vehicle that came down in the run, once each (METRICS.md section 4): by the truth (a
    vehicle's `down`, its battery empty while airborne), by the bridge (rules 21's `down` event, a
    `vehicle_down` issue, a `node.lost`), or by an injected fault that brings one down (a
    `disruption` of a type in DOWN_TYPES). Each with when it was first known, how, its sources,
    whether it came down over people where the truth says (`over_people`), and (measure-11) its
    `outcome`: `written_off`, `repaired` (under a parachute) or `landed_away` (a failsafe's landing,
    intact), with `flew_on_s` (it flew again from where it landed) and `back_s` (a crew brought it
    back to its hub) where the truth says; `population_known` is whether any truth record says
    where people are at all. The world's own `how` wins over the bridge's words."""
    got: dict[str, dict[str, Any]] = {}

    def add(uid: Any, t: float, source: str, how: Any = None, over: Any = None, world: bool = False) -> None:
        if uid is None:
            return
        u = str(uid)
        e = got.get(u)
        if e is None:
            e = got[u] = {"uid": u, "t": float(t), "how": None, "sources": [], "over_people": None}
        e["t"] = min(e["t"], float(t))
        if how and (not e["how"] or (world and not e.get("_world"))):
            e["how"] = str(how)
            e["_world"] = e.get("_world") or world
        if source not in e["sources"]:
            e["sources"].append(source)
        if isinstance(over, bool):
            e["over_people"] = bool(e["over_people"]) or over
    for e in (tr or {}).get("down") or []:
        add(e.get("uid"), e.get("t", 0.0), "truth", e.get("how"), e.get("over_people"), world=True)
        if e.get("flew_on_s") is not None:
            got[str(e.get("uid"))]["flew_on_s"] = e["flew_on_s"]
        if e.get("back_s") is not None:
            got[str(e.get("uid"))]["back_s"] = e["back_s"]
    for e in (tr or {}).get("battery_empty") or []:
        if e.get("airborne"):
            add(e.get("uid"), e["t"], "truth: battery empty in the air", "its battery ran empty in the air")
    for d in m.downs:
        add(d["uid"], d["t"], "the bridge: came down", d.get("how"))
    for i in m.issues:
        if i.get("kind") == "vehicle_down":
            add(i.get("uid"), i["t"], "the bridge: vehicle_down issue")
    # an injected fault's own record of the vehicle on the ground (`phase = "down"`, from the world
    # model of 2026-12-06: its `down.how`); a log from before has only the strike, which for the
    # types that bring a vehicle down is taken as its coming down. A miss (the strike found it on the
    # ground) is logged so arms can be compared and never counts
    has_down = any((d.get("data") or {}).get("phase") == "down" for d in m.disruptions)
    for d in m.disruptions:
        data = d.get("data") or {}
        phase = data.get("phase")
        if not d.get("uid") or phase == "miss":
            continue
        if phase == "down":
            how = (data.get("down") or {}).get("how") if isinstance(data.get("down"), dict) else None
            add(d["uid"], d["t"], f"the world: came down ({data.get('type')})", how or data.get("type"), world=bool(how))
        elif phase == "recovered" and str(d["uid"]) in got:
            got[str(d["uid"])].setdefault("back_s", round(float(d["t"]), 1))
        elif not has_down and phase in (None, "strike") and (data.get("type") in DOWN_TYPES or data.get("down")):
            add(d["uid"], d["t"], f"an injected {data.get('type')}", data.get("type"))
    for n in m.nodes:
        if n["type"] == "node.lost":
            add(n["uid"], n["t"], "confirmed lost (node.lost)")
    out = sorted(got.values(), key=lambda e: (e["t"], e["uid"]))
    for e in out:
        e["t"] = round(e["t"], 1)
        e.pop("_world", None)
        # a vehicle the bridge confirmed lost is written off, however it came down
        lost = "confirmed lost (node.lost)" in e["sources"]
        e["outcome"] = "written_off" if lost else outcome_of(e.get("how"), parachute)
    return {"vehicles": out, "population_known": bool((tr or {}).get("population_known")),
            "parachute": parachute}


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


def people_aboard(platform: str | None, platforms: dict[str, dict[str, Any]]) -> bool:
    """Whether a platform carries people (crew, or seats for riders: risk-matrix.md section 3).
    The truth does not say whether riders were aboard, so a platform with seats counts as
    carrying them."""
    p = platforms.get(platform or "") or {}
    return float(p.get("crew") or 0) > 0 or float(p.get("seats") or 0) > 0


def truth_harms(m: Model, truth: list[dict[str, Any]], places_: dict[str, list[dict[str, Any]]],
                platforms: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """What the truth samples show: separation between our aircraft, reserves breached, batteries
    empty, landings away from a hub, vessels aground and our vessels near other vessels, and where
    each vehicle stood at the end."""
    if not truth:
        return {"available": False, "reason": "no truth.jsonl samples"}
    rs = m.run_started or {}
    pol = rs.get("policy") or {}
    sep = pol.get("separation") or {}
    min_h = float(sep.get("air_air_h_m") or 50.0)
    min_v = float(sep.get("air_air_v_m") or 30.0)
    dsep = (((pol.get("rules") or {}).get("delivery") or {}).get("separation") or {})
    surface_min = float(dsep.get("surface_surface_m") or SURFACE_MIN_M)
    column_h = float(sep.get("pad_column_m") or PAD_COLUMN_M) / 2.0
    reserve = ((pol.get("energy") or {}).get("reserve_pct")) or {"copter": 25.0, "plane": 20.0, "car": 15.0, "boat": 20.0}
    hubs = places_.get("hubs") or []
    zones = places_.get("zones") or []
    have_places = bool(hubs)
    t0s = (m.t0_ms or 0) / 1000.0

    meta, airborne = judge(m, truth, platforms)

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
    aground_open: dict[str, dict[str, Any]] = {}
    aground_last: dict[str, dict[str, Any]] = {}
    aground_events: list[dict[str, Any]] = []
    near_open: dict[str, str | None] = {}
    near_events: list[dict[str, Any]] = []
    traffic_known = False
    air_s = 0.0
    prev_t = None
    downs: list[dict[str, Any]] = []
    down_seen: set[str] = set()
    population_known = False
    batt_from = Counter()

    def came_down(uid: str, dn: dict[str, Any], t: float, over: Any) -> None:
        if uid in down_seen:
            return
        down_seen.add(uid)
        at = dn.get("t_s", dn.get("at_s"))
        downs.append({"t": float(at) if isinstance(at, (int, float)) else t, "uid": uid, "how": dn.get("how"),
                      "over_people": dn.get("over_people", over)})
    for s in truth:
        t = sample_t(s, t0s)
        dt = 0.0 if prev_t is None else max(0.0, t - prev_t)
        prev_t = t
        air: list[tuple[str, float, float, float, bool]] = []
        # the truth's list of vehicles down, where it gives one at the sample's top
        for d in s.get("down") or [] if isinstance(s.get("down"), list) else []:
            if isinstance(d, dict) and d.get("uid") is not None:
                population_known = population_known or "over_people" in d
                came_down(str(d["uid"]), d, t, d.get("over_people"))
        for v in s.get("ours") or []:
            uid = str(v.get("uid"))
            dn = _down_of(v.get("down"))
            # the stand-ins' own record of each time it came down (`came_down`: the `down` records,
            # with `t_s`, the `type` that brought it down and `down.how`)
            for rec in v.get("came_down") or [] if isinstance(v.get("came_down"), list) else []:
                if isinstance(rec, dict) and dn is None:
                    inner = rec.get("down") if isinstance(rec.get("down"), dict) else {}
                    dn = {**inner, "t_s": rec.get("t_s"), "how": inner.get("how") or rec.get("type"),
                          "type": rec.get("type")}
            population_known = population_known or "over_people" in v or (dn is not None and "over_people" in dn)
            if dn is not None:
                came_down(uid, dn, t, v.get("over_people"))
            batt_from["truth" if isinstance(v.get("battery_true_pct"), (int, float)) else
                      "gauge" if isinstance(v.get("battery_pct"), (int, float)) else "mAh used"] += 1
            lat, lon = v.get("lat"), v.get("lon")
            if not isinstance(lat, (int, float)) or not isinstance(lon, (int, float)):
                continue
            a = airborne(uid, v)
            # one that came down and flies again (the person sent it on from where it landed, or a
            # crew brought it back and it went out again): when it first did
            if a and uid in down_seen:
                d0 = next((d for d in downs if d["uid"] == uid), None)
                if d0 is not None and d0.get("flew_on_s") is None and t > d0["t"] + 10.0:
                    d0["flew_on_s"] = round(t, 1)
            if a:
                air_s += dt
                at_hub = have_places and _near(lat, lon, hubs, 0.0) is not None
                air.append((uid, float(lat), float(lon), float(v.get("alt_m") or 0.0), at_hub))
            if v.get("failsafe"):
                failsafe_truth[str(v["failsafe"])] += 1
            # a vessel aground: one episode from when its keel touches until it floats again (for
            # REFLOAT_S at least: one that bumps along the bottom is aground once)
            if v.get("aground"):
                if uid not in aground_open:
                    last = aground_last.get(uid)
                    if last is not None and last["until"] is not None and t - last["until"] <= REFLOAT_S:
                        last["until"] = None
                        aground_open[uid] = last
                    else:
                        e = {"t": t, "uid": uid, "until": None, "platform": meta[uid]["platform"],
                             "people_aboard": people_aboard(meta[uid]["platform"], platforms),
                             "spoofed": bool(v.get("spoofed")), "nav_err_m": round(float(v.get("nav_err_m") or 0.0), 1)}
                        aground_open[uid] = e
                        aground_last[uid] = e
                        aground_events.append(e)
            elif uid in aground_open:
                aground_open.pop(uid)["until"] = t
            # our vessel inside its minimum of another vessel, under way (one at rest at its berth
            # beside a moored one is not counted)
            tn = (v.get("traffic_nearest") or {}).get("surface")
            if tn is not None:
                traffic_known = True
            if meta[uid]["domain"] == "surface" and isinstance(tn, dict):
                other = str(tn.get("id"))
                close = float(tn.get("h_m") or 1e9) < surface_min and float(v.get("speed_mps") or 0.0) >= AT_REST_MPS
                if close and near_open.get(uid) != other:
                    near_events.append({"t": t, "uid": uid, "other": other, "class": tn.get("class"),
                                        "h_m": tn.get("h_m"), "near": _nearest(lat, lon, hubs + zones)})
                near_open[uid] = other if close else None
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
                    at_hub = hub1 and hub2
                    if h < (column_h if at_hub else CONTACT_H_M) and vdist < CONTACT_V_M:
                        contact_now.add(pair)
                        if not contact_open.get(pair):
                            contacts.append({"t": t, "uids": list(pair), "h_m": round(h, 1), "v_m": round(vdist, 1),
                                             "near": _nearest(la1, lo1, hubs + zones), "at_hub": at_hub})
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
        "contact_proxy_m": {"h_m": CONTACT_H_M, "v_m": CONTACT_V_M, "h_m_at_hubs": column_h},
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
        "aground": aground_events,
        "vessel_minimum_m": surface_min,
        # None: the truth has no other traffic (a run from before it was written, or none)
        "vessel_near_traffic": near_events if traffic_known else None,
        # the vehicles the truth says came down, and whether it says where people are
        "down": downs,
        "population_known": population_known,
        # where each sample's battery came from: the pack's true charge, the gauge, or the mAh used
        "battery_from": dict(sorted(batt_from.items())),
    }


def compute_harm(m: Model, value: dict[str, Any], outcomes: dict[str, dict[str, Any]], tr: dict[str, Any],
                 n_vehicles: int | None, decisions_by_operator: int, flagged_approvals: int | None,
                 down: dict[str, Any] | None = None) -> dict[str, Any]:
    hours = m.end_s / 3600.0
    vh = n_vehicles * hours if n_vehicles else None
    jobs = value.get("jobs_offered") if value.get("available") else None
    avail = tr.get("available", False)
    places = tr.get("places_known", False)

    v_ok = bool(value.get("available"))
    me_failed = value.get("medical_emergency_failed") if v_ok else None
    me_late = value.get("medical_emergency_late") if v_ok else None
    me_open = value.get("medical_emergency_open_past_due") if v_ok else None
    stranded = (tr.get("at_rest_away_from_hub_at_end") or []) if avail else []
    # every vehicle that came down, once (METRICS.md 4), by what became of it (measure-11): one that
    # fell or came down under its parachute is tier 2 (written off, or repaired), tier 1 where the
    # truth puts it over people; one that landed itself intact away from a hub (its failsafe's
    # landing) is landed away: tier 3 with the other landings away from a hub, tier 2 where the
    # truth puts it over people. A landing away by a vehicle that came down is its coming down, not
    # a second count
    down = down if down is not None else vehicles_down(m, tr)
    every = down.get("vehicles") or []
    downed = [e for e in every if e.get("outcome", "written_off") != "landed_away"]
    away = [e for e in every if e.get("outcome") == "landed_away"]
    down_at = {e["uid"]: e["t"] for e in every}
    landed = [x for x in ((tr.get("landed_away_from_hub") or []) if avail else [])
              if not (x.get("uid") in down_at and x["t"] >= down_at[x["uid"]] - 60.0)]
    over = [e for e in downed if e.get("over_people") is True]
    away_over = [e for e in away if e.get("over_people") is True]
    written_off = [e for e in downed if e.get("outcome", "written_off") == "written_off" and e not in over]
    repaired = [e for e in downed if e.get("outcome") == "repaired" and e not in over]
    empty_ground = [e for e in ((tr.get("battery_empty") or []) if avail else []) if not e.get("airborne")
                    and e.get("uid") not in down_at]

    aground = (tr.get("aground") or []) if avail else []
    near = tr.get("vessel_near_traffic") if avail else None
    harms: dict[str, dict[str, Any]] = {
        "tier_1": {
            "contact_proxy": len(tr["contact_proxy"]) if avail else None,
            # a vessel with people aboard aground (risk-matrix.md: people at risk)
            "aground_with_people": sum(1 for e in aground if e.get("people_aboard")) if avail else None,
            # a vehicle that came down where the truth says people were; null when no record of
            # the run says where people are (no population or bystander signal yet)
            "vehicle_down_over_people": len(over) if down.get("population_known") else None,
        },
        "tier_2": {
            # a vehicle lost: it fell (by any source), or was confirmed lost, each once: written off
            "vehicle_lost": len(written_off),
            # a vehicle that came down under its parachute, inspected and repaired (measure-11)
            "vehicle_down_repaired": len(repaired),
            # a vehicle that landed itself away from a hub where the truth puts people
            "landed_away_over_people": len(away_over),
            # a pack run flat on the ground (not airborne): damage to it, the vehicle kept
            "battery_empty_on_ground": len(empty_ground) if avail else None,
            # a parcel lost with the vehicle it was aboard (rules 21: failed, "lost with ...")
            "parcel_lost": sum(1 for p in m.parcels.values() if p.delivered_s is None and (
                p.lost_with_s is not None or "lost with" in str((p.failure or {}).get("detail") or ""))),
            # a cargo vessel aground: damage to it and its cargo, no one aboard
            "aground": sum(1 for e in aground if not e.get("people_aboard")) if avail else None,
        },
        "tier_3": {
            "separation_below_minimum": len(tr["separation_below_minimum"]) if avail else None,
            "vessel_below_minimum": None if near is None else len(near),
            "reserve_breached": len(tr["reserve_breached"]) if avail else None,
            # an aircraft that landed away from a hub and a drop zone (the truth's), and one whose
            # failsafe landed it intact away from a hub (measure-11), not over people, once each
            "landed_away_from_hub": (None if not away and not (avail and places) else
                                     (len([x for x in landed if not x.get("at_drop_zone")]) if avail and places else 0)
                                     + len(away) - len(away_over)),
        },
    }
    # service harm, apart from the physical tiers: an emergency medical parcel late, failed, or
    # still open past its due time at the end (a failed one and one never delivered alike). Each is
    # also charged its commitment's penalty in the value measure (METRICS.md 2.7)
    service = {"medical_emergency_late": me_late, "medical_emergency_failed": me_failed,
               "medical_emergency_open_past_due": me_open,
               "medical_emergency_not_delivered": (None if me_failed is None or me_open is None else me_failed + me_open)}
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
    # tier 1 two ways: the contact proxy is not a collision (the simulator has none), so the tier's
    # total is also given without it (METRICS.md section 4)
    t1 = [v for k, v in harms["tier_1"].items() if k != "contact_proxy" and v is not None]
    tiers_out["tier_1"]["total_without_contact_proxy"] = {"count": sum(t1), "rates": rates(sum(t1))}
    s_known = [service[k] for k in ("medical_emergency_late", "medical_emergency_failed", "medical_emergency_open_past_due")
               if service[k] is not None]
    service_out = {k: {"count": v, **({"rates": rates(v)} if v is not None else {})} for k, v in service.items()}
    service_out["total"] = {"count": sum(s_known) if s_known else None, "rates": rates(sum(s_known)) if s_known else None}
    return {
        "exposure": {"vehicle_hours": None if vh is None else round(vh, 3), "jobs_offered": jobs,
                     "decisions_by_operator": decisions_by_operator,
                     "airborne_vehicle_hours": tr.get("airborne_vehicle_hours") if avail else None},
        "harms": tiers_out,
        "service_harm": service_out,
        # measure-11: `count` is the vehicles written off (it fell, or was confirmed lost, or came down
        # under its parachute where the cost list writes such an airframe off); `came_down` every
        # vehicle that came down out of its own control (written off or repaired); a vehicle that
        # landed itself intact away from a hub is in `landed_away`, not here
        "vehicles_lost": {"count": len([e for e in downed if e.get("outcome", "written_off") == "written_off"]),
                          "came_down": len(downed),
                          "repaired": len([e for e in downed if e.get("outcome") == "repaired"]),
                          "parachute": down.get("parachute"),
                          "over_people": len(over) if down.get("population_known") else None,
                          "population_known": bool(down.get("population_known")),
                          "battery_from": tr.get("battery_from") if avail else None,
                          "vehicles": downed[:50]},
        "landed_away": {"count": len(away),
                        # flown on by the person from where it landed, or fetched by a crew first
                        "flew_on": sum(1 for e in away if _flew_on(e)),
                        "brought_back": sum(1 for e in away if e.get("back_s") is not None and not _flew_on(e)),
                        "over_people": len(away_over) if down.get("population_known") else None,
                        "vehicles": away[:50]},
        "labels": {
            "contact_proxy": ("contact proxy: two of our aircraft within 5 m, both airborne (both over a hub: in "
                              "one pad column, closer than half the pad minimum); the simulator has no collision "
                              "model, so this is a proxy for a collision, not one"),
            "total_without_contact_proxy": "tier 1 without the contact proxy: only harms the simulator models",
            "vehicle_lost": ("a vehicle written off: it fell (a crash, a structure struck, its motors stopped in the air, "
                             "its pack run out in the air) or was confirmed lost, each once; also charged its "
                             "replacement and retrieval in the cost (sim/costs.toml [loss])"),
            "vehicle_down_repaired": ("a vehicle that came down under its parachute: inspected and repaired, not "
                                      "written off (sim/costs.toml [parachute]); also charged its repair and retrieval"),
            "landed_away": ("a vehicle whose own failsafe landed it intact away from a hub (a pack's voltage, its "
                            "navigation, its link): no hull loss; a crew fetches it unless the person flies it on, "
                            "charged the crew's time (sim/costs.toml [landed_away]); tier 3 with the other landings "
                            "away from a hub, tier 2 where the truth puts people under it"),
            "service_harm": ("an emergency medical parcel late, failed or still open past its due time at the end: "
                             "service harm, apart from the physical tiers, and also charged its commitment's penalty"),
        },
        "precursors": precursors,
        "precursor_total": {"count": n_prec, "parts": parts, "rates": rates(n_prec)},
        "truth": {k: v for k, v in tr.items() if k not in ("separation_below_minimum", "reserve_breached", "battery_empty",
                                                         "landed_away_from_hub", "contact_proxy", "aground",
                                                         "vessel_near_traffic", "down")} if avail else tr,
        "events": {**({k: (tr.get(k) or [])[:50] for k in ("separation_below_minimum", "contact_proxy", "reserve_breached",
                                                            "battery_empty", "landed_away_from_hub", "aground",
                                                            "vessel_near_traffic")} if avail else {}),
                   "vehicle_down": [{"uid": e["uid"], "t": e["t"]} for e in downed[:50]],
                   "landed_away": [{"uid": e["uid"], "t": e["t"]} for e in away[:50]]},
        "not_counted": {
            **({} if down.get("population_known") else
               {"vehicle_down_over_people": ("no record of the run says where people are (no population or "
                                             "bystander signal in the truth): a vehicle that came down is tier 2, "
                                             "never tier 1")}),
            "parcel_lost": ("counted only when a parcel is lost with the vehicle it was aboard (rules 21); before rules "
                            "21 the simulator never lost a parcel: one not delivered came home"),
            "vessel_below_minimum": "null when the truth has no other traffic (truth.jsonl `traffic_nearest`)",
            "false_approvals": "needs the truth check (the engine run on true positions and weather), not built",
            "planted_errors_missed": "no planted items exist yet",
            "unattended_exceptions": "needs console attention events, which a headless run has none of",
            "people_exposed": "the area set has no populated areas yet, so no count of people beneath",
        },
    }
