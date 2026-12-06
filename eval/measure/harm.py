"""Harm and its precursors (evaluation.md section 5), counted per exposure, never in dollars.

Only what the simulator and its logs show is counted; each count's definition and limits are in
METRICS.md section 4."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from typing import Any

from .model import SAFETY_KINDS, Model
from .activity import judge, sample_t
from .scenario import NEAR_HUB_M, haversine_m, hub_at, zone_at  # noqa: F401 (NEAR_HUB_M: cost.py, the bridge)
from .stats import rate

# where a vehicle came to rest: at a hub or a drop zone by scenario.py `hub_at` and `zone_at`
# (measure-15: the one definition, the bridge's)
SURFACE_MIN_M = 30.0       # a vessel's minimum from other vessels (policy separation.surface_surface_m)
REFLOAT_S = 60.0           # a vessel aground again this soon after it floated is the same grounding
AT_REST_MPS = 0.5
CONTACT_H_M = 5.0          # the collision proxy (tier 1): both airborne, this close
CONTACT_V_M = 5.0
# at a hub, where drones climb and descend over stands a few metres apart (rules 17's pad
# columns), the proxy is one column: closer than half the pad minimum (policy
# separation.pad_column_m, else this, rules 17's default), within CONTACT_V_M
PAD_COLUMN_M = 4.0
HUB_ZONE_M = 100.0         # policy rules.delivery.separation.hub_zone_m, its default


# injected faults that bring a vehicle down (a `disruption` delivery event's `type`): a motor lost
# under a parachute, a structure struck, a land detector tripping in the air, a flight terminated
DOWN_TYPES = ("motor_loss", "obstacle_strike", "common_mode", "false_landing", "flight_termination", "parachute")


def closest_approach(a0: tuple[float, float, float], b0: tuple[float, float, float],
                     a1: tuple[float, float, float], b1: tuple[float, float, float]) -> tuple[float, float]:
    """measure-16: the closest two aircraft came between two samples, their relative motion taken as
    straight from (a0, b0) to (a1, b1), each (lat, lon, alt): (horizontal, vertical) m at that point."""
    lat = math.radians((a0[0] + a1[0]) / 2.0)

    def rel(a: tuple[float, float, float], b: tuple[float, float, float]) -> tuple[float, float, float]:
        return ((b[1] - a[1]) * 111320.0 * math.cos(lat), (b[0] - a[0]) * 110540.0, b[2] - a[2])
    r0, r1 = rel(a0, b0), rel(a1, b1)
    d = tuple(y - x for x, y in zip(r0, r1))
    dd = sum(x * x for x in d)
    s = 0.0 if dd <= 1e-9 else max(0.0, min(1.0, -sum(x * y for x, y in zip(r0, d)) / dd))
    p = tuple(x + s * y for x, y in zip(r0, d))
    return math.hypot(p[0], p[1]), abs(p[2])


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


def bridge_off_hub(e: dict[str, Any], m: Model) -> tuple[bool | None, str | None]:
    """The bridge's own word on whether a vehicle that landed itself is off a hub: a `down`
    record's `off_hub` (or `at_hub`) where it logs one, else a `landed_away` alert it raised for the
    vehicle from a minute before to ten after (it raises one only outside every hub's landing zone,
    by where it believes the vehicle is)."""
    u, t = str(e.get("uid")), float(e.get("t") or 0.0)
    for d in m.downs:
        data = d.get("data") or {}
        if str(d.get("uid")) != u or abs(float(d["t"]) - t) > 120.0:
            continue
        if isinstance(data.get("off_hub"), bool):
            return data["off_hub"], "the bridge's down record (off_hub)"
        if data.get("at_hub") is not None:
            return not bool(data["at_hub"]), "the bridge's down record (at_hub)"
    for a in m.alerts:
        if (a.get("phase") == "raised" and a.get("kind") == "landed_away" and str(a.get("uid")) == u
                and t - 60.0 <= float(a["t"]) <= t + 600.0):
            return True, "the bridge's landed_away alert"
    return None, None


def off_hub_of(e: dict[str, Any], m: Model, hubs: list[dict[str, Any]] | None,
               at_world: bool = True) -> tuple[bool | None, str]:
    """measure-15: whether a vehicle that landed itself came to rest off a hub, and whose word that
    is. The measures' one definition (scenario.py `hub_at`: the hub's radius + NEAR_HUB_M, 30 m, the
    bridge's own bound from rules 30) at where the world says it came to rest; where the world gives
    no place, the bridge's own word (`bridge_off_hub`); else the definition at the bridge's place. The
    bridge judges by where it believes the vehicle is, which a degraded fix can put hundreds of
    metres off; a crew goes where the vehicle is."""
    at = e.get("at")
    if hubs and at_world and isinstance(at, (list, tuple)) and len(at) == 2:
        return hub_at(float(at[0]), float(at[1]), hubs) is None, "the measures' definition at the world's place"
    said, by = bridge_off_hub(e, m)
    if said is not None:
        return said, str(by)
    if hubs and isinstance(at, (list, tuple)) and len(at) == 2:
        return hub_at(float(at[0]), float(at[1]), hubs) is None, "the measures' definition at the bridge's place"
    return None, "not known (no place for it, or no hubs)"


def vehicles_down(m: Model, tr: dict[str, Any], parachute: str = "repaired",
                  hubs: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    """Every vehicle that came down in the run, once each (METRICS.md section 4): by the truth (a
    vehicle's `down`, its battery empty while airborne), by the bridge (rules 21's `down` event, a
    `vehicle_down` issue, a `node.lost`), or by an injected fault that brings one down (a
    `disruption` of a type in DOWN_TYPES). Each with when it was first known, how, its sources,
    whether it came down over people where the truth says (`over_people`), and (measure-11) its
    `outcome`: `written_off`, `repaired` (under a parachute) or `landed_away` (a failsafe's landing,
    intact), with `flew_on_s` (it flew again from where it landed) and `back_s` (a crew brought it
    back to its hub) where the truth says; `population_known` is whether any truth record says
    where people are at all. The world's own `how` wins over the bridge's words. From measure-15 a
    failsafe's landing inside a hub's landing zone (`off_hub_of`, with `hubs`) is `landed_at_hub`:
    home, as the bridge treats it, no crew and no harm."""
    got: dict[str, dict[str, Any]] = {}

    def add(uid: Any, t: float, source: str, how: Any = None, over: Any = None, world: bool = False,
            at: Any = None, hazard: dict[str, Any] | None = None) -> None:
        if uid is None:
            return
        u = str(uid)
        e = got.get(u)
        if e is None:
            e = got[u] = {"uid": u, "t": float(t), "how": None, "sources": [], "over_people": None, "at": None,
                          "hazard": None}
        e["t"] = min(e["t"], float(t))
        if how and (not e["how"] or (world and not e.get("_world"))):
            e["how"] = str(how)
            e["_world"] = e.get("_world") or world
        if source not in e["sources"]:
            e["sources"].append(source)
        if isinstance(over, bool):
            e["over_people"] = bool(e["over_people"]) or over
        # measure-12: where it came down (lat, lon), the world's own place first
        if isinstance(at, (list, tuple)) and len(at) == 2 and all(isinstance(x, (int, float)) for x in at) \
                and (e["at"] is None or world or source.startswith("the world")):
            e["at"] = [round(float(at[0]), 6), round(float(at[1]), 6)]
            # measure-15: whether the place is the world's (truth, or an injected fault's own record)
            # or only the bridge's belief (off by its navigation error when that was degraded)
            e["at_world"] = bool(e.get("at_world")) or world or source.startswith("the world") or source.startswith("truth")
        # measure-12: the hazard or fault that brought it down (id, type, source: drawn, placed, vehicle);
        # measure-15: the common cause a placed fault names (`cause`) and the failsafe that landed it
        # (`by`, the world's `down.by`), which say what warns of it (METRICS.md 3.10)
        if hazard and (e["hazard"] is None or world):
            e["hazard"] = {k: hazard.get(k) for k in ("id", "type", "source", "cause", "by") if hazard.get(k) is not None}
            by = (hazard.get("down") or {}).get("by") if isinstance(hazard.get("down"), dict) else None
            if by and "by" not in e["hazard"]:
                e["hazard"]["by"] = by
    for e in (tr or {}).get("down") or []:
        add(e.get("uid"), e.get("t", 0.0), "truth", e.get("how"), e.get("over_people"), world=True,
            at=e.get("at"), hazard=e.get("hazard"))
        if e.get("flew_on_s") is not None:
            got[str(e.get("uid"))]["flew_on_s"] = e["flew_on_s"]
        if e.get("back_s") is not None:
            got[str(e.get("uid"))]["back_s"] = e["back_s"]
    for e in (tr or {}).get("battery_empty") or []:
        if e.get("airborne"):
            add(e.get("uid"), e["t"], "truth: battery empty in the air", "its battery ran empty in the air",
                at=e.get("at"))
    for d in m.downs:
        at = (d.get("data") or {}).get("at") or d.get("at")
        # the bridge logs [lon, lat]; its `over_people` is true within 60 m of a hub or drop point
        # (disruptions.rs `watch_down`: "unknown, never no" elsewhere)
        add(d["uid"], d["t"], "the bridge: came down", d.get("how"), (d.get("data") or {}).get("over_people"),
            at=[at[1], at[0]] if isinstance(at, (list, tuple)) and len(at) == 2 else None)
        # measure-15: the bridge's own word on the cause (motor, weather, impact, pack), read when the
        # world's record does not say what brought it down
        if (d.get("data") or {}).get("cause") and str(d["uid"]) in got:
            got[str(d["uid"])].setdefault("bridge_cause", str(d["data"]["cause"]))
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
        at = [data["lat"], data["lon"]] if isinstance(data.get("lat"), (int, float)) and \
            isinstance(data.get("lon"), (int, float)) else None
        if phase == "down":
            how = (data.get("down") or {}).get("how") if isinstance(data.get("down"), dict) else None
            add(d["uid"], d["t"], f"the world: came down ({data.get('type')})", how or data.get("type"), world=bool(how),
                at=at, hazard=data)
        elif phase == "recovered" and str(d["uid"]) in got:
            got[str(d["uid"])].setdefault("back_s", round(float(d["t"]), 1))
        elif not has_down and phase in (None, "strike") and (data.get("type") in DOWN_TYPES or data.get("down")):
            add(d["uid"], d["t"], f"an injected {data.get('type')}", data.get("type"), at=at, hazard=data)
    for n in m.nodes:
        if n["type"] == "node.lost":
            add(n["uid"], n["t"], "confirmed lost (node.lost)")
    # measure-12: the truth can confirm a down when its samples carry the stand-ins' own record of
    # it (`crashed`, `came_down`: the stand-ins of 2026-12-06); a vehicle it does not confirm that
    # only the bridge says came down is a false down (a normal landing during a link dropout read as
    # "its motors stopped in the air"): grounded on a false reading, its airframe never lost
    can_confirm = bool((tr or {}).get("can_confirm"))
    crashed = {str(c["uid"]): c for c in (tr or {}).get("crashed") or []}
    for u, c in crashed.items():
        if u in got:
            got[u]["sources"].append("truth: crashed")
            if got[u]["at"] is None and c.get("at"):
                got[u]["at"] = c["at"]
    # the compression of the hazard that brought each down (its strike's `hazard.compress`)
    compress: dict[tuple[str, str], float] = {}
    for d in m.disruptions:
        data = d.get("data") or {}
        hz = data.get("hazard") if isinstance(data.get("hazard"), dict) else {}
        if d.get("uid") is not None and isinstance(hz.get("compress"), (int, float)):
            compress[(str(d["uid"]), str(data.get("id")))] = float(hz["compress"])
    out = sorted(got.values(), key=lambda e: (e["t"], e["uid"]))
    for e in out:
        e["t"] = round(e["t"], 1)
        e.pop("_world", None)
        at_world = bool(e.pop("at_world", False))
        world = [s for s in e["sources"] if not s.startswith("the bridge") and s != "confirmed lost (node.lost)"]
        e["truth_confirms"] = bool(world) if can_confirm else None
        if e["hazard"]:
            e["hazard"]["compress"] = compress.get((e["uid"], str(e["hazard"].get("id"))), 1.0)
        if can_confirm and not world:
            e["outcome"] = "false_down"
            continue
        # a vehicle the bridge confirmed lost is written off, however it came down
        lost = "confirmed lost (node.lost)" in e["sources"]
        e["outcome"] = "written_off" if lost else outcome_of(e.get("how"), parachute)
        # measure-15: a failsafe's landing inside a hub's landing zone is home (the bridge's rule)
        if e["outcome"] == "landed_away":
            off, said_by = off_hub_of(e, m, hubs, at_world)
            e["off_hub"], e["off_hub_from"] = off, said_by
            # the bridge's own word beside, where it differs (its belief of the place, not the world's)
            b, _ = bridge_off_hub(e, m)
            if b is not None and off is not None and b != off:
                e["bridge_off_hub"] = b
            if off is False:
                e["outcome"] = "landed_at_hub"
    return {"vehicles": out, "population_known": bool((tr or {}).get("population_known")),
            "parachute": parachute, "truth_can_confirm": can_confirm}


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
    # measure-15: the zone round a hub within which the hub sequences two of ours (rules 17)
    hub_zone = float(dsep.get("hub_zone_m") or sep.get("hub_zone_m") or HUB_ZONE_M)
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
    # measure-16: the latest episode of each pair (its event, for its closest approach) and the
    # previous sample's airborne positions
    sep_ev: dict[tuple[str, str], dict[str, Any]] = {}
    contact_ev: dict[tuple[str, str], dict[str, Any]] = {}
    prev_air: dict[str, tuple[float, float, float]] = {}
    contacts: list[dict[str, Any]] = []
    below_reserve: dict[str, bool] = {}
    reserve_open: dict[str, dict[str, Any]] = {}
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

    crashed: dict[str, dict[str, Any]] = {}
    can_confirm = False
    flights: Counter[str] = Counter()

    def came_down(uid: str, dn: dict[str, Any], t: float, over: Any, pos: Any = None) -> None:
        if uid in down_seen:
            return
        down_seen.add(uid)
        at = dn.get("t_s", dn.get("at_s"))
        where = ([dn["lat"], dn["lon"]] if isinstance(dn.get("lat"), (int, float)) and isinstance(dn.get("lon"), (int, float))
                 else pos)
        downs.append({"t": float(at) if isinstance(at, (int, float)) else t, "uid": uid, "how": dn.get("how"),
                      "over_people": dn.get("over_people", over), "at": where,
                      "hazard": ({k: dn.get(k) for k in ("id", "type", "source", "cause", "by") if dn.get(k) is not None}
                                 or None)})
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
                          "type": rec.get("type"), "id": rec.get("id"), "source": rec.get("source"),
                          "cause": rec.get("cause"), "lat": rec.get("lat"), "lon": rec.get("lon")}
            # measure-12: the stand-ins' own record of a vehicle down (`crashed`, `came_down`) lets the
            # truth confirm or deny what the bridge says came down
            can_confirm = can_confirm or "crashed" in v or "came_down" in v
            pos = ([float(v["lat"]), float(v["lon"])] if isinstance(v.get("lat"), (int, float))
                   and isinstance(v.get("lon"), (int, float)) else None)
            if v.get("crashed") is True and uid not in crashed:
                crashed[uid] = {"uid": uid, "t": t, "at": pos}
            population_known = population_known or "over_people" in v or (dn is not None and "over_people" in dn)
            if dn is not None:
                came_down(uid, dn, t, v.get("over_people"), pos)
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
                # measure-12: a flight is each time an aircraft is airborne after it was not
                if meta[uid]["domain"] == "air" and not was_air.get(uid):
                    flights[uid] += 1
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
                                               "airborne": a, "at": pos, "platform": meta[uid]["platform"]})
                        reserve_open[uid] = reserve_events[-1]
                    # measure-15: how deep into its reserve the pack went while airborne in the episode
                    # (the least true charge in the air, and where), which prices it (risk.near_misses)
                    ev = reserve_open.get(uid)
                    if below and ev is not None and a and b < float(ev.get("min_air_pct", 1e9)):
                        ev["min_air_pct"], ev["min_air_at"] = round(b, 1), pos
                    if not below:
                        reserve_open.pop(uid, None)
                    below_reserve[uid] = below
                is_empty = b <= 0.0
                if is_empty and not empty.get(uid):
                    empty_events.append({"t": t, "uid": uid, "airborne": a, "at": pos})
                empty[uid] = is_empty
            if meta[uid]["domain"] == "air":
                if was_air.get(uid) and not a and have_places:
                    hub = hub_at(lat, lon, hubs)
                    if hub is None:
                        zone = zone_at(lat, lon, zones)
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
                                             "near": _nearest(la1, lo1, hubs + zones), "at_hub": at_hub,
                                             "at": [round(la1, 6), round(lo1, 6)],
                                             "platforms": [meta[u]["platform"] for u in pair]})
                            contact_ev[pair] = contacts[-1]
                    if h < min_h and vdist < min_v:
                        # measure-15: both within `hub_zone_m` of one hub, the hub sequences them
                        # (the rules' SEP_HUB_ZONE: "the hub sequences them"), as both over it
                        in_zone = any(haversine_m(la1, lo1, hb["lat"], hb["lon"]) <= hub_zone
                                      and haversine_m(la2, lo2, hb["lat"], hb["lon"]) <= hub_zone for hb in hubs)
                        if (hub1 and hub2) or in_zone:
                            if not sep_open.get(pair):
                                sep_hub_events += 1
                                sep_ev.pop(pair, None)
                        elif not sep_open.get(pair):
                            sep_events.append({"t": t, "uids": list(pair), "h_m": round(h, 1), "v_m": round(vdist, 1),
                                               "near": _nearest(la1, lo1, hubs + zones),
                                               "at": [round(la1, 6), round(lo1, 6)],
                                               "platforms": [meta[u]["platform"] for u in pair]})
                            sep_ev[pair] = sep_events[-1]
                        seen_now.add(pair)
        # measure-16: each episode's closest approach, the pair's relative motion taken as straight
        # between this sample and the one before (the truth is sampled every 20 s or so, in which two
        # aircraft close hundreds of metres): over the episode's samples and the gaps either side
        here = {u: (la, lo, al) for u, la, lo, al, _ in air}
        for pair in set(sep_open) | set(contact_open) | seen_now | contact_now:
            a0, b0, a1, b1 = prev_air.get(pair[0]), prev_air.get(pair[1]), here.get(pair[0]), here.get(pair[1])
            if None in (a0, b0, a1, b1):
                continue
            ch, cv = closest_approach(a0, b0, a1, b1)
            for ev, live in ((sep_ev.get(pair), pair in seen_now or pair in sep_open),
                             (contact_ev.get(pair), pair in contact_now or pair in contact_open)):
                if ev is not None and live and (ev.get("closest_h_m") is None or
                                                math.hypot(ch, cv) < math.hypot(ev["closest_h_m"], ev["closest_v_m"])):
                    ev["closest_h_m"], ev["closest_v_m"] = round(ch, 1), round(cv, 1)
        prev_air = here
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
        if hub_at(lat, lon, hubs) is None:
            stranded.append({"uid": uid, "callsign": meta[uid]["callsign"], "domain": meta[uid]["domain"],
                             "at_drop_zone": zone_at(lat, lon, zones),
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
        # measure-14: the hubs' landing zones (each hub's point and radius), for what is at a hub
        "hub_places": hubs,
        "aground": aground_events,
        "vessel_minimum_m": surface_min,
        # None: the truth has no other traffic (a run from before it was written, or none)
        "vessel_near_traffic": near_events if traffic_known else None,
        # the vehicles the truth says came down, and whether it says where people are
        "down": downs,
        "population_known": population_known,
        # measure-12: whether the truth can confirm a down (the stand-ins' `crashed`, `came_down`),
        # the vehicles it saw crashed, and the flights (an aircraft airborne after it was not)
        "can_confirm": can_confirm,
        "crashed": sorted(crashed.values(), key=lambda c: (c["t"], c["uid"])),
        "flights": int(sum(flights.values())),
        # where each sample's battery came from: the pack's true charge, the gauge, or the mAh used
        "battery_from": dict(sorted(batt_from.items())),
    }


def landed_away_before(tr: dict[str, Any], e: dict[str, Any]) -> bool:
    """Whether the truth saw this pack's vehicle land away from a hub and a drop zone before it ran
    flat (measure-12: a pack that drains where its vehicle came to rest away is that landing's
    consequence, counted there, never again as a pack run flat)."""
    return any(str(x.get("uid")) == str(e.get("uid")) and not x.get("at_drop_zone")
               and float(x.get("t") or 0.0) <= float(e.get("t") or 0.0)
               for x in tr.get("landed_away_from_hub") or [])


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
    # measure-13: an emergency medical order declined at intake (no job: nobody delivers it)
    me_declined = (value.get("medical_emergency_declined") or 0) if v_ok else None
    stranded = (tr.get("at_rest_away_from_hub_at_end") or []) if avail else []
    # every vehicle that came down, once (METRICS.md 4), by what became of it (measure-11): one that
    # fell or came down under its parachute is tier 2 (written off, or repaired), tier 1 where the
    # truth puts it over people; one that landed itself intact away from a hub (its failsafe's
    # landing) is landed away: tier 3 with the other landings away from a hub, tier 2 where the
    # truth puts it over people. A landing away by a vehicle that came down is its coming down, not
    # a second count
    down = down if down is not None else vehicles_down(m, tr)
    every = down.get("vehicles") or []
    # measure-12: a false down (the bridge said it came down, the truth says it did not) is no harm
    # to the airframe: counted on its own (`false_downs`), never in a tier
    false = [e for e in every if e.get("outcome") == "false_down"]
    downed = [e for e in every if e.get("outcome", "written_off") not in ("landed_away", "false_down", "landed_at_hub")]
    away = [e for e in every if e.get("outcome") == "landed_away"]
    # measure-15: a failsafe's landing inside a hub's landing zone: home, no harm (counted apart)
    at_hub = [e for e in every if e.get("outcome") == "landed_at_hub"]
    down_at = {e["uid"]: e["t"] for e in every}
    false_uids = {e["uid"] for e in false}
    landed = [x for x in ((tr.get("landed_away_from_hub") or []) if avail else [])
              if not (x.get("uid") in down_at and x["t"] >= down_at[x["uid"]] - 60.0)]
    over = [e for e in downed if e.get("over_people") is True]
    away_over = [e for e in away if e.get("over_people") is True]
    written_off = [e for e in downed if e.get("outcome", "written_off") == "written_off" and e not in over]
    repaired = [e for e in downed if e.get("outcome") == "repaired" and e not in over]
    # measure-12: a pack run flat on the ground is at most tier 3 (most are a pack left to drain idle
    # at a hub, after a battery failsafe's return the world never gave a pack: officer audit A6, B2),
    # and never on a vehicle already counted as down, landed away or falsely down
    empty_ground = [e for e in ((tr.get("battery_empty") or []) if avail else []) if not e.get("airborne")
                    and e.get("uid") not in down_at and not landed_away_before(tr, e)]

    aground = (tr.get("aground") or []) if avail else []
    near = tr.get("vessel_near_traffic") if avail else None
    harms: dict[str, dict[str, Any]] = {
        "tier_1": {
            "contact_proxy": len(tr["contact_proxy"]) if avail else None,
            # a vessel with people aboard aground (risk-matrix.md: people at risk)
            "aground_with_people": sum(1 for e in aground if e.get("people_aboard")) if avail else None,
            # a vehicle that came down where the truth says people were, or (measure-12) where the
            # bridge's own flag does (within 60 m of a hub or a drop point): at least, since the bridge
            # says "unknown" elsewhere and the truth carries no population yet
            "vehicle_down_over_people": len(over),
        },
        "tier_2": {
            # a vehicle lost: it fell (by any source), or was confirmed lost, each once: written off
            "vehicle_lost": len(written_off),
            # a vehicle that came down under its parachute, inspected and repaired (measure-11)
            "vehicle_down_repaired": len(repaired),
            # a vehicle that landed itself away from a hub where the truth puts people
            "landed_away_over_people": len(away_over),
            # a parcel lost with the vehicle it was aboard (rules 21: failed, "lost with ..."), not one
            # aboard a vehicle the truth says never came down (measure-12)
            "parcel_lost": sum(1 for p in m.parcels.values() if p.delivered_s is None and (
                p.lost_with_s is not None or "lost with" in str((p.failure or {}).get("detail") or ""))
                and str((p.failure or {}).get("vehicle")) not in false_uids),
            # a cargo vessel aground: damage to it and its cargo, no one aboard
            "aground": sum(1 for e in aground if not e.get("people_aboard")) if avail else None,
        },
        "tier_3": {
            "separation_below_minimum": len(tr["separation_below_minimum"]) if avail else None,
            "vessel_below_minimum": None if near is None else len(near),
            "reserve_breached": len(tr["reserve_breached"]) if avail else None,
            # a pack run flat on the ground (not airborne), on a vehicle not counted as down: tier 3
            # from measure-12 (tier 2 before), and priced as a pack's wear (sim/costs.toml [pack])
            "battery_empty_on_ground": len(empty_ground) if avail else None,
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
               "medical_emergency_open_past_due": me_open, "medical_emergency_declined": me_declined,
               "medical_emergency_not_delivered": (None if me_failed is None or me_open is None
                                                   else me_failed + me_open + (me_declined or 0))}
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

    air_h = tr.get("airborne_vehicle_hours") if avail else None
    n_flights = tr.get("flights") if avail else None

    def rates(n: int | None) -> dict[str, Any] | None:
        if n is None:
            return None
        # measure-12: per 1,000 airborne hours and per 1,000 flights beside per vehicle-hour on duty,
        # so an arm that flies less does not look safer by the hours its vehicles stood idle
        return {"per_1000_vehicle_hours": rate(n, vh, 1000.0),
                "per_1000_airborne_hours": rate(n, air_h, 1000.0),
                "per_1000_flights": rate(n, n_flights, 1000.0),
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
    s_known = [service[k] for k in ("medical_emergency_late", "medical_emergency_failed", "medical_emergency_open_past_due",
                                    "medical_emergency_declined") if service[k] is not None]
    service_out = {k: {"count": v, **({"rates": rates(v)} if v is not None else {})} for k, v in service.items()}
    service_out["total"] = {"count": sum(s_known) if s_known else None, "rates": rates(sum(s_known)) if s_known else None}
    return {
        "exposure": {"vehicle_hours": None if vh is None else round(vh, 3), "jobs_offered": jobs,
                     "decisions_by_operator": decisions_by_operator,
                     "airborne_vehicle_hours": air_h, "flights": n_flights},
        # measure-12: vehicles the bridge said came down and the truth says did not (a normal landing
        # during a link dropout read as motors stopped in the air): no harm to the airframe, but a
        # real event, the vehicle grounded on a false reading; priced as an inspection (cost section)
        "false_downs": {"count": len(false), "vehicles": [{k: e.get(k) for k in ("uid", "t", "how", "sources")}
                                                          for e in false[:50]]},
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
                          "over_people": len(over),
                          "population_known": bool(down.get("population_known")),
                          "false_downs": len(false),
                          "battery_from": tr.get("battery_from") if avail else None,
                          "vehicles": downed[:50]},
        "landed_away": {"count": len(away),
                        # flown on by the person from where it landed, or fetched by a crew first
                        "flew_on": sum(1 for e in away if _flew_on(e)),
                        "brought_back": sum(1 for e in away if e.get("back_s") is not None and not _flew_on(e)),
                        "over_people": len(away_over) if down.get("population_known") else None,
                        # measure-15: whose word put each off a hub (the world's place, else the
                        # bridge's), and how many the bridge, by its own belief of the place, did not
                        "off_hub_from": dict(Counter(str(e.get("off_hub_from")) for e in away)),
                        "bridge_disagrees": sum(1 for e in away if "bridge_off_hub" in e),
                        "vehicles": away[:50]},
        # measure-15: failsafe landings inside a hub's landing zone (scenario.py `hub_at`, the
        # bridge's rule): home, as the bridge treats them; no crew, no harm
        "landed_at_hub": {"count": len(at_hub),
                          "off_hub_from": dict(Counter(str(e.get("off_hub_from")) for e in at_hub)),
                          "bridge_disagrees": sum(1 for e in at_hub if "bridge_off_hub" in e),
                          "vehicles": [{k: e.get(k) for k in ("uid", "t", "how", "at", "off_hub_from", "bridge_off_hub")
                                        if k in e} for e in at_hub[:50]]},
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
            "service_harm": ("an emergency medical parcel late, failed or still open past its due time at the end, "
                             "or (measure-13) its order declined at intake: service harm, apart from the physical "
                             "tiers; a job's is also charged its commitment's penalty, a declined order's is not "
                             "(no promise was made)"),
        },
        "precursors": precursors,
        "precursor_total": {"count": n_prec, "parts": parts, "rates": rates(n_prec)},
        "truth": {k: v for k, v in tr.items() if k not in ("separation_below_minimum", "reserve_breached", "battery_empty",
                                                         "landed_away_from_hub", "contact_proxy", "aground",
                                                         "vessel_near_traffic", "down", "crashed")} if avail else tr,
        "events": {**({k: (tr.get(k) or [])[:50] for k in ("separation_below_minimum", "contact_proxy", "reserve_breached",
                                                            "battery_empty", "landed_away_from_hub", "aground",
                                                            "vessel_near_traffic")} if avail else {}),
                   "vehicle_down": [{"uid": e["uid"], "t": e["t"]} for e in downed[:50]],
                   "landed_away": [{"uid": e["uid"], "t": e["t"]} for e in away[:50]]},
        "not_counted": {
            **({} if down.get("population_known") else
               {"vehicle_down_over_people": ("at least: the truth carries no population, so only a vehicle the bridge "
                                             "flags as down within 60 m of a hub or a drop point is tier 1; one that "
                                             "came down elsewhere in the city is tier 2 here and its expected harm to "
                                             "people is priced by the risk section's exposure model (measure-12)")}),
            "parcel_lost": ("counted only when a parcel is lost with the vehicle it was aboard (rules 21); before rules "
                            "21 the simulator never lost a parcel: one not delivered came home"),
            "vessel_below_minimum": "null when the truth has no other traffic (truth.jsonl `traffic_nearest`)",
            "false_approvals": "needs the truth check (the engine run on true positions and weather), not built",
            "planted_errors_missed": "no planted items exist yet",
            "unattended_exceptions": "needs console attention events, which a headless run has none of",
            "people_exposed": "the area set has no populated areas yet, so no count of people beneath",
        },
    }
