"""Operating cost, beside value and never blended with harm (METRICS.md section 8): a notional
cost list (sim/costs.toml) applied to what the run did, by component; cost per delivery, the
operator's share of it, and the margin (value earned less cost) per operator-hour and per
run-hour; the margin on net value (less the commitments' penalties); and the vehicles lost, what
replacing them costs and the deliveries their lost hours could have made (section 8.5)."""

from __future__ import annotations

import hashlib
import math
import tomllib
from pathlib import Path
from typing import Any

from .model import Model, operators_of, play_answered, rostered_operators
from .scenario import REPO

COMPONENTS = ["operator", "vehicle_capital", "vehicle_maintenance", "energy", "hub_handling"]
COMPONENT_LABEL = {
    "operator": "operator on duty (loaded wage)",
    "vehicle_capital": "vehicles: capital, per hour on duty",
    "vehicle_maintenance": "vehicles: maintenance, per active hour",
    "energy": "energy",
    "hub_handling": "hub handling, per parcel loaded",
}
COSTS_PATH = REPO / "sim" / "costs.toml"


def load_costs(path: Path | None = None) -> tuple[dict[str, Any] | None, str | None, str | None]:
    """The cost list, its sha256, and why not when it cannot be read."""
    p = Path(path) if path is not None else COSTS_PATH
    try:
        b = p.read_bytes()
    except OSError:
        return None, None, f"no cost list at {p}"
    try:
        return tomllib.loads(b.decode()), hashlib.sha256(b).hexdigest(), None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        return None, hashlib.sha256(b).hexdigest(), f"the cost list does not parse: {e}"


def _num(x: Any) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _r(x: float | None, d: int = 2) -> float | None:
    return None if x is None else round(x, d)


def loads_count(m: Model) -> int:
    """Parcels put aboard in the run: `parcel` events of state `loaded` (a parcel aboard at the
    start counts once, a parcel loaded again after coming home counts again)."""
    return sum(1 for p in m.parcels.values() for e in p.events if e["kind"] == "parcel" and e["state"] == "loaded")


def vehicle_losses(m: Model, outcomes: dict[str, dict[str, Any]], tr: dict[str, Any] | None,
                   costs: dict[str, Any] | None, down: dict[str, Any] | None = None) -> dict[str, Any]:
    """The vehicles lost in the run (METRICS.md 8.5): every vehicle that came down (harm.py
    `vehicles_down`: a crash, a strike, a flight terminated, a parachute, a battery empty in the
    air, from the truth, the bridge's records or an injected fault), or was confirmed lost. Each is
    out of service for the rest of the run, as `[loss] recovery_h` (longer than any run) says, and
    is charged its platform's capital (a replacement) and `[loss] retrieval_h` of a hub worker. The
    knock-on: the hours it is out, and the deliveries it would have made in them at its own pace
    before the loss (an upper bound: none were lost when the others stood idle), at the run's mean
    earned value a delivery. Each is also a tier 2 harm (or tier 1 over people)."""
    if down is None:
        from .harm import vehicles_down
        if not tr or not tr.get("available", True) or "battery_empty" not in tr:
            if not (m.downs or m.disruptions or any(n["type"] == "node.lost" for n in m.nodes)):
                return {"available": False, "reason": "no truth samples and no record of a vehicle down"}
        down = vehicles_down(m, tr or {})
    loss = (costs or {}).get("loss") or {}
    chute = (costs or {}).get("parachute") or {}
    away = (costs or {}).get("landed_away") or {}
    plat_costs = (costs or {}).get("platform") or {}
    rec_h = _num(loss.get("recovery_h"))
    ret_h = _num(loss.get("retrieval_h")) or 0.0
    hub = (costs or {}).get("hub") or {}
    wage, loaded = _num(hub.get("handler_wage_usd_per_h")), _num(((costs or {}).get("operator") or {}).get("loaded_factor"))
    worker = (lambda h: _r(h * wage * loaded)) if wage is not None and loaded is not None else (lambda h: None)
    # measure-11: by what became of it (harm.py `outcome_of`)
    repair_share = _num(chute.get("repair_share"))
    chute_out_h = _num(chute.get("out_h"))
    crew_h = _num(away.get("crew_h"))
    away_h = _num(away.get("retrieval_h"))
    delivered = [o for o in outcomes.values() if o["state"] in ("on_time", "late")]
    per_delivery = (sum(o["earned"] for o in delivered) / len(delivered)) if delivered else 0.0
    by_uid: dict[str, list[float]] = {}
    for p in m.parcels.values():
        for e in p.events:
            if e["kind"] == "parcel" and e["state"] == "delivered" and e.get("uid"):
                by_uid.setdefault(str(e["uid"]), []).append(e["t"])
    events = []
    # measure-14: a landing within a hub's landing zone (its radius and NEAR_HUB_M, the bridge's own
    # bound from decision rules 30, LANDED_AWAY_ANY_SINCE) is at the hub: no crew goes out for it.
    # measure-15: harm.py decides it once (`landed_at_hub`, the world's place first, scenario.py
    # `hub_at`); here only the hub is named
    from .scenario import hub_at
    hub_places = (tr or {}).get("hub_places") or []
    for e in down.get("vehicles") or []:
        uid = str(e.get("uid"))
        t = float(e["t"])
        outcome = e.get("outcome") or "written_off"
        plat = (m.vehicle_platform or {}).get(uid)
        cap = _num((plat_costs.get(plat) or {}).get("capital_usd")) if plat else None
        left_h = max(0.0, m.end_s - t) / 3600.0
        replacement = repair = None
        if outcome == "landed_at_hub":
            # measure-15: its failsafe landed it inside its hub's landing zone (harm.py `off_hub_of`):
            # home, as the bridge treats it; no crew goes, it is out only until it flies again
            flew = e.get("flew_on_s")
            out_h = max(0.0, float(flew) - t) / 3600.0 if flew is not None else 0.0
            retrieval = 0.0
            replacement = 0.0
            at = e.get("at")
            e = {**e, "at_hub": hub_at(float(at[0]), float(at[1]), hub_places) if at and hub_places else None}
        elif outcome == "false_down":
            # measure-12: the truth says it never came down: no airframe lost, an inspection before it
            # flies again ([false_down]); out until it flew again, else to the end
            flew = e.get("flew_on_s")
            out_h = max(0.0, float(flew) - t) / 3600.0 if flew is not None else left_h
            insp = _num((costs or {}).get("false_down", {}).get("inspection_h"))
            retrieval = worker(insp) if insp is not None else None
            replacement = 0.0
        elif outcome == "landed_away":
            # no hull loss: out until the person flies it on, or a crew brings it back (the
            # simulator's `recovered`, else the cost list's retrieval time); the crew's time only
            # when a crew went
            flew = e.get("flew_on_s")
            back = e.get("back_s")
            flown_on = flew is not None and (back is None or float(flew) < float(back))
            if flown_on:
                out_h = max(0.0, float(flew) - t) / 3600.0
            elif back is not None:
                out_h = max(0.0, float(back) - t) / 3600.0
            else:
                out_h = left_h if away_h is None else min(left_h, away_h)
            # measure-15: off a hub by harm.py's one judgement (one within a landing zone is
            # `landed_at_hub`, above), so a crew goes unless it flew on
            retrieval = 0.0 if flown_on else (worker(crew_h) if crew_h is not None else None)
            replacement = 0.0
            e = {**e, "at_hub": None}
        elif outcome == "repaired":
            # under its parachute: inspected and repaired (sim/costs.toml [parachute])
            out_h = left_h if chute_out_h is None else min(left_h, chute_out_h)
            repair = _r(cap * repair_share) if cap is not None and repair_share is not None else None
            retrieval = worker(ret_h)
        else:
            out_h = left_h if rec_h is None else min(left_h, rec_h)
            replacement = cap
            retrieval = worker(ret_h)
        made = sum(1 for x in by_uid.get(uid, []) if x <= t)
        pace = made / (t / 3600.0) if t > 0 else 0.0
        parts = [repair, retrieval] if outcome == "repaired" else [replacement, retrieval]
        hz = e.get("hazard") or {}
        comp = float(hz.get("compress") or 1.0) if isinstance(hz.get("compress"), (int, float)) else 1.0
        tot_e = None if any(v is None for v in parts) else round(sum(parts), 2)
        events.append({"uid": uid, "platform": plat, "t_s": round(t, 1), "how": e.get("how"), "outcome": outcome,
                       "sources": e.get("sources"), "at": e.get("at"), "over_people": e.get("over_people"),
                       # measure-14: the hub whose landing zone it came down in (measure-15: landed_at_hub), or None
                       "at_hub": e.get("at_hub"),
                       # measure-12: what brought it down and that hazard's compression; the money at the
                       # real rate is the realised total divided by it (METRICS.md 8.6)
                       "hazard": hz or None, "compress": comp,
                       "real_rate_usd": None if tot_e is None else round(tot_e / comp, 2),
                       "hours_out": round(out_h, 3),
                       "deliveries_before": made, "deliveries_forgone_at_its_pace": round(pace * out_h, 2),
                       "value_forgone_usd": round(pace * out_h * per_delivery, 2),
                       "replacement_usd": replacement if outcome != "repaired" else 0.0,
                       "repair_usd": repair if outcome == "repaired" else 0.0,
                       "retrieval_usd": retrieval,
                       "total_usd": tot_e})
    tot = [x["total_usd"] for x in events]

    def part(key: str, outcome: str | None = None) -> float | None:
        xs = [x[key] for x in events if outcome is None or x["outcome"] == outcome]
        return None if any(v is None for v in xs) else round(sum(xs), 2)

    def by(outcome: str) -> dict[str, Any]:
        xs = [x for x in events if x["outcome"] == outcome]
        ts = [x["total_usd"] for x in xs]
        return {"count": len(xs), "total_usd": None if any(v is None for v in ts) else round(sum(ts), 2),
                "vehicle_hours_out": round(sum(x["hours_out"] for x in xs), 3)}
    real = [x["real_rate_usd"] for x in events]
    return {"available": True,
            # measure-11: written off only; the repaired and the landed away beside it
            "vehicles_lost": sum(1 for x in events if x["outcome"] == "written_off"),
            "vehicles_repaired": sum(1 for x in events if x["outcome"] == "repaired"),
            "landed_away": sum(1 for x in events if x["outcome"] == "landed_away"),
            # measure-12: grounded on a bridge's reading the truth denies; priced as an inspection
            "false_downs": sum(1 for x in events if x["outcome"] == "false_down"),
            "by_outcome": {k: by(k) for k in ("written_off", "repaired", "landed_away", "landed_at_hub", "false_down")},
            # measure-12: the realised total at the real rate (each event's divided by its hazard's
            # compression), and the events a compressed hazard brought down
            "real_rate_usd": None if any(v is None for v in real) else round(sum(real), 2),
            "compressed": [{"uid": x["uid"], "type": (x["hazard"] or {}).get("type"), "compress": x["compress"],
                            "total_usd": x["total_usd"], "real_rate_usd": x["real_rate_usd"]}
                           for x in events if x["compress"] > 1.0],
            "events": events,
            "vehicle_hours_out": round(sum(x["hours_out"] for x in events), 3),
            "deliveries_forgone_at_own_pace": round(sum(x["deliveries_forgone_at_its_pace"] for x in events), 2),
            "value_forgone_usd": round(sum(x["value_forgone_usd"] for x in events), 2),
            "replacement_usd": part("replacement_usd"),
            "repair_usd": part("repair_usd"),
            "retrieval_usd": part("retrieval_usd"),
            "total_usd": None if any(v is None for v in tot) else round(sum(tot), 2),
            "recovery_h": rec_h,
            "counted": ("every vehicle that came down or was confirmed lost, once each, priced by what became of it "
                        "(measure-11): written off (it fell: its replacement and retrieval, [loss]), under its parachute "
                        "(inspected and repaired: a share of its capital and its retrieval, [parachute]) or landed "
                        "away intact by its own failsafe (a crew's time to fetch it unless the person flew it on, "
                        "[landed_away]); from measure-12 one only the bridge called down that the truth says never "
                        "came down is a false down (an inspection, [false_down], no airframe). Each is charged as "
                        "drawn: a strike of a hazard drawn `compress` times its real rate is here at the drawn rate, "
                        "and the risk section (METRICS.md 8.6) carries it at the real rate. A vehicle out for another "
                        "cause (a hub closed, short of packs) is not a loss")}


def outage_periods(m: Model) -> dict[str, list[dict[str, Any]]]:
    """measure-13: each hub outage the run logged (`disruption` records of type hub_outage, decision
    rules 26): its start, its end if it came within the run, and its stated estimates as they were
    announced (the start's `restore_est_s` and each `revised` `estimate_s`, from that record's time),
    by hub. The true `duration_s` is the world's and is never read: the person acted on the estimate."""
    out: dict[str, list[dict[str, Any]]] = {}
    open_: dict[str, dict[str, Any]] = {}
    for d in sorted(m.disruptions, key=lambda x: x["t"]):
        data = d.get("data") or {}
        if data.get("type") != "hub_outage" or not data.get("hub"):
            continue
        hub, ph = str(data["hub"]), data.get("phase")
        if ph == "start":
            o = {"start_s": d["t"], "end_s": None, "estimates": []}
            if isinstance(data.get("restore_est_s"), (int, float)):
                o["estimates"].append((d["t"], d["t"] + float(data["restore_est_s"])))
            out.setdefault(hub, []).append(o)
            open_[hub] = o
        elif ph == "revised" and hub in open_ and isinstance(data.get("estimate_s"), (int, float)):
            open_[hub]["estimates"].append((d["t"], d["t"] + float(data["estimate_s"])))
        elif ph == "end" and hub in open_:
            open_.pop(hub)["end_s"] = d["t"]
    return out


def matched_share(outages: list[dict[str, Any]], t: float, end_s: float) -> tuple[float, float | None]:
    """The share of a cost made at `t` for a hub's outage that the run carries (the matching
    principle, measure-13): 1 unless an outage of the hub was in force at `t`, did not end within the
    run, and its latest estimate stated by `t` ends after the run; then the run's part of the stated
    period from `t` to that end. With the stated end."""
    for o in outages:
        if o["start_s"] > t + 1e-6 or (o["end_s"] is not None and o["end_s"] <= t):
            continue
        if o["end_s"] is not None:
            return 1.0, None    # it ended within the run: the run saw the whole of it
        stated = [e for ts, e in o["estimates"] if ts <= t + 1e-6]
        if not stated or stated[-1] <= end_s:
            return 1.0, None if not stated else round(stated[-1], 1)
        return max(0.0, min(1.0, (end_s - t) / (stated[-1] - t))), round(stated[-1], 1)
    return 1.0, None


def _aboard(m: Model, uid: str, at: float) -> list[str]:
    """The parcels loaded on vehicle `uid` at time `at`: its last parcel record by then says loaded
    on it."""
    out = []
    for p in m.parcels.values():
        if uid not in p.vehicles:
            continue
        last = None
        for ev in p.events:
            if float(ev.get("t") or 0.0) <= at:
                last = ev
        if last is not None and last.get("state") == "loaded" and str(last.get("uid")) == uid:
            out.append(p.id)
    return out


def _tow_logged(m: Model, uid: str, a: float, b: float) -> dict[str, Any] | None:
    """A tow the world logged for a vessel aground (a `disruption` record of the vessel, from `a` to
    `b`, whose phase is `tow` or `refloated` by a tow); none is logged yet (METRICS.md 8.6)."""
    for d in m.disruptions:
        data = d.get("data") or {}
        if str(d.get("uid")) != uid or not (a - 1.0 <= float(d["t"]) <= b + 1.0):
            continue
        if data.get("phase") == "tow" or (data.get("phase") == "refloated" and data.get("by") == "tow"):
            return data
    return None


def aground_charge(e: dict[str, Any], m: Model, c: dict[str, Any], plat: dict[str, Any]) -> dict[str, Any]:
    """measure-15: one grounding's charge (sim/costs.toml [aground]). A tow only when one was needed:
    the world logged one, or the boat was still aground at the run's end (one that floated off on
    its own, on the tide or under its own power, needs none); a hard grounding (aground past
    `hard_after_h`) `hard_tow_factor` times a soft one. The hull: `repair_share` of the boat's
    capital at touching plus `repair_share_per_h` an hour aground, at most `repair_share_max`. A
    parcel aboard: `goods_share` of its goods ([goods])."""
    ag = c.get("aground") or {}
    uid, t0 = str(e.get("uid")), float(e.get("t") or 0.0)
    until = e.get("until")
    end = float(until) if until is not None else m.end_s
    hours = max(0.0, end - t0) / 3600.0
    tow_usd = _num(ag.get("tow_usd"))
    logged = _tow_logged(m, uid, t0, end)
    still = until is None
    hard = hours >= (_num(ag.get("hard_after_h")) or 6.0)
    if logged is not None or still:
        factor = (_num(ag.get("hard_tow_factor")) or 1.0) if hard else 1.0
        tow = "hard" if hard else "soft"
        tow_charge = None if tow_usd is None else tow_usd * factor
    else:
        tow, tow_charge = "none", 0.0
    cap = _num((plat.get(e.get("platform") or "") or {}).get("capital_usd"))
    base, per_h = _num(ag.get("repair_share")), _num(ag.get("repair_share_per_h")) or 0.0
    top = _num(ag.get("repair_share_max")) or 1.0
    share = None if base is None else min(top, base + per_h * hours)
    hull = cap * share if cap is not None and share is not None else 0.0
    gd = c.get("goods") or {}
    per_kg, cap_g, g_share = _num(gd.get("usd_per_kg")), _num(gd.get("cap_usd")), _num(ag.get("goods_share")) or 0.0
    aboard = _aboard(m, uid, t0)
    goods = 0.0
    for pid in aboard:
        j = m.jobs.get(pid)
        kg = j.mass_kg if j is not None and j.mass_kg is not None else None
        if kg is not None and per_kg is not None and cap_g is not None:
            goods += min(cap_g, per_kg * float(kg)) * g_share
    return {"uid": uid, "t_s": round(t0, 1), "hours": round(hours, 3), "still_aground_at_end": still,
            "tow": tow, "tow_from": ("the world's tow record" if logged is not None else
                                     "still aground at the end" if still else "floated off on its own"),
            "tow_usd": None if tow_charge is None else round(tow_charge, 2), "hull_share": share,
            "hull_usd": round(hull, 2), "parcels_aboard": aboard, "goods_usd": round(goods, 2),
            "usd": None if tow_charge is None else round(tow_charge + hull + goods, 2)}


def _level(x: Any, level: str = "central") -> float | None:
    """A cost-list figure that is a number, or a {low, central, high} table: its `level`."""
    if isinstance(x, dict):
        return _num(x.get(level))
    return _num(x)


def customer_losses(outcomes: dict[str, dict[str, Any]] | list[dict[str, Any]] | None,
                    costs: dict[str, Any] | None) -> dict[str, Any]:
    """measure-17: what lateness costs beyond the contract's own terms (sim/costs.toml [customer]
    and [goodwill], each figure's source there; METRICS.md 8.6).

    A customer gives up on an order not yet on its way `gives_up_after_s` after its due time (by
    class; one already aboard a vehicle by then is waited for, as the platforms' own terms have it):
    whatever it earned later is refunded, its commitment's miss is charged in place of any lateness
    credit, and it is a lost order. A class with no figure never gives up (as before measure-17).

    A lost order (failed, given up on, or declined at intake) costs a live customer contact
    (`contact_usd`) and, with an order delivered more than `late_from_s` late, goodwill: the custom
    its customer takes elsewhere,

        share of a year's custom lost x orders a customer a year x margin share x the order's price

    each factor a {low, central, high}; the bottom line takes the central. Classes in `not_for`
    (a contract, not a sale each time) carry none. A cost list without the figures prices none (as
    measure-13: counted, unpriced).

    Every dollar goes to the causes of the order's delay, by the time it waited on each (the
    value's own timeline), so what waiting for a person cost in custom is one figure
    (`by_cause_usd.person`)."""
    from .value import WAIT_CAUSES

    c = costs or {}
    cu, gw = c.get("customer") or {}, c.get("goodwill") or {}
    gives = cu.get("gives_up_after_s") if isinstance(cu.get("gives_up_after_s"), dict) else {}
    contact = _num(cu.get("contact_usd")) or 0.0
    late_from = _num(gw.get("late_from_s")) or 0.0
    not_for = set(gw.get("not_for") or [])
    levels = ("low", "central", "high")

    def rate(key: str, lv: str) -> float | None:
        f = [_level(gw.get(k), lv) for k in (key, "orders_per_customer_year", "margin_share")]
        return None if any(x is None for x in f) else f[0] * f[1] * f[2]
    per_late = {lv: rate("share_lost_late", lv) for lv in levels}
    per_lost = {lv: rate("share_lost_order", lv) for lv in levels}
    priced = per_late["central"] is not None and per_lost["central"] is not None
    os_ = list(outcomes.values()) if isinstance(outcomes, dict) else list(outcomes or [])
    gave_up = {"count": 0, "refund_usd": 0.0, "miss_usd": 0.0, "by_class": {}}
    n_late = n_lost = 0
    contact_usd = 0.0
    lost_kinds = {"failed": 0, "gave_up": 0, "declined": 0}
    good = {lv: 0.0 for lv in levels}
    by_cause: dict[str, dict[str, float]] = {lv: {} for lv in levels}
    rows: list[dict[str, Any]] = []

    def share(o: dict[str, Any], usd: float, lv: str) -> None:
        if not usd:
            return
        tl = o.get("timeline") or {}
        waits = {k: float(tl.get(k) or 0.0) for k in WAIT_CAUSES if float(tl.get(k) or 0.0) > 0}
        if o.get("state") == "declined":
            waits = {"declined_at_intake": 1.0}
        elif o.get("state") == "failed" and o.get("lost_by_cause"):
            waits = {k: float(v) for k, v in o["lost_by_cause"].items() if v}
        tot = sum(waits.values())
        if tot <= 0:
            waits, tot = {"service": 1.0}, 1.0
        for k, v in waits.items():
            by_cause[lv][k] = by_cause[lv].get(k, 0.0) + usd * v / tot

    for o in os_:
        if not o.get("offered"):
            continue
        st, late, cls = o.get("state"), o.get("late_s"), str(o.get("class"))
        price = float(o.get("price") or 0.0)
        t_give = _num(gives.get(cls))
        gone = False
        if st in ("late", "open_past_due") and late is not None and t_give is not None and late > t_give:
            loaded, due = o.get("first_loaded_s"), o.get("due_s")
            gone = loaded is None or due is None or float(loaded) > float(due) + t_give
        refund = miss = 0.0
        if gone:
            # the refund of what it earned, and its miss in place of what its lateness was charged
            refund = float(o.get("earned") or 0.0)
            if o.get("penalty_kind") != "missed":
                miss = max(0.0, float(o.get("miss_usd") or 0.0) - float(o.get("penalty") or 0.0))
            gave_up["count"] += 1
            gave_up["refund_usd"] += refund
            gave_up["miss_usd"] += miss
            gave_up["by_class"][cls] = gave_up["by_class"].get(cls, 0) + 1
            lost_kinds["gave_up"] += 1
        elif st in ("failed", "declined"):
            lost_kinds[st] += 1
        lost = gone or st in ("failed", "declined")
        is_late = (not lost) and st in ("late", "open_past_due") and late is not None and late > late_from
        n_lost += 1 if lost else 0
        n_late += 1 if is_late else 0
        # a declined order was told at once: no contact to make
        con = contact if (gone or st == "failed") else 0.0
        contact_usd += con
        for lv in levels:
            r = None if cls in not_for else (per_lost[lv] if lost else per_late[lv] if is_late else None)
            g = (r or 0.0) * price
            good[lv] += g
            share(o, refund + miss + con + g, lv)
        if (is_late or lost) and len(rows) < 200:
            rows.append({"parcel": o.get("parcel"), "class": cls, "state": st, "late_s": late,
                         "what": "gave up" if gone else "lost" if lost else "late",
                         "refund_usd": round(refund, 2), "miss_usd": round(miss, 2)})
    give_usd = round(gave_up["refund_usd"] + gave_up["miss_usd"], 2)
    fixed = give_usd + contact_usd
    return {
        "gave_up": {**gave_up, "refund_usd": round(gave_up["refund_usd"], 2), "miss_usd": round(gave_up["miss_usd"], 2),
                    "usd": give_usd, "gives_up_after_s": gives or None},
        "contacts": {"count": lost_kinds["gave_up"] + lost_kinds["failed"], "usd": round(contact_usd, 2),
                     "contact_usd": contact},
        "goodwill": {"late_orders": n_late, "lost_orders": n_lost, "lost_by_kind": lost_kinds, "priced": priced,
                     "usd": round(good["central"], 2) if priced else None,
                     "usd_range": {lv: (round(good[lv], 2) if per_late[lv] is not None and per_lost[lv] is not None
                                        else None) for lv in levels},
                     "late_from_s": late_from, "not_for": sorted(not_for),
                     "per_dollar_of_price": {"late": per_late, "lost": per_lost}},
        "usd": None if not priced else round(fixed + good["central"], 2),
        "usd_range": {lv: (None if not priced else round(fixed + good[lv], 2)) for lv in levels},
        "by_cause_usd": {k: round(v, 2) for k, v in sorted(by_cause["central"].items())},
        "by_cause_usd_range": {lv: {k: round(v, 2) for k, v in sorted(by_cause[lv].items())} for lv in levels},
        "orders": rows,
    }


def other_losses(m: Model, tr: dict[str, Any] | None, costs: dict[str, Any] | None,
                 down: dict[str, Any] | None, outcomes: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """measure-12: every other happening with a real cost, priced by sim/costs.toml (each figure's
    source or judgement there): parcels handed to ground couriers ([courier]), van trips between
    hubs ([van]), boats aground ([aground]), packs run flat on the ground ([pack]), the goods lost
    with a vehicle ([goods]) and failed delivery attempts ([failed_attempt]); from measure-13 the
    inspections of stood-down vehicles ([inspection]) and parcels moved between a site's bases
    ([transfer]). Each line: how many, the price of one, the dollars; a line the cost list does not
    price is null with why."""
    c = costs or {}
    t = tr or {}
    avail = bool(t.get("available"))
    lines: dict[str, dict[str, Any]] = {}

    def line(key: str, label: str, n: int | None, each: float | None, basis: str) -> None:
        usd = None if n is None or each is None else round(n * each, 2)
        lines[key] = {"label": label, "count": n, "unit_usd": None if each is None else round(each, 2), "usd": usd,
                      "basis": basis}
    pev = [(p, e) for p in m.parcels.values() for e in p.events if e["kind"] == "parcel"]
    # a parcel handed to a ground courier
    line("courier", "parcels handed to a ground courier", sum(1 for _, e in pev if e["state"] == "courier"),
         _num((c.get("courier") or {}).get("usd_per_delivery")), "[courier] usd_per_delivery a hand-off")
    # van trips: from rules 28 each `diverted` record names its trip (`trip` van-<n>, one per sweep
    # that moves parcels: COURIER_TIMES_SINCE), so a trip is counted as the bridge ran it; a record
    # without one (an older log) falls back to the parcels one divert moved from one hub to another
    # within a window
    van = c.get("van") or {}
    win = _num(van.get("trip_window_s")) or 1800.0
    trips: dict[Any, dict[str, Any]] = {}
    for _, e in pev:
        d = e["data"] or {}
        if e["state"] != "diverted":
            continue
        key = ("id", str(d["trip"])) if d.get("trip") else ("window", str(d.get("play")), str(d.get("from")),
                                                             str(d.get("to")), int(e["t"] // win))
        tr = trips.setdefault(key, {"t": e["t"], "from": d.get("from"), "parcels": 0})
        tr["t"] = min(tr["t"], e["t"])
        tr["parcels"] += 1
    per_trip = _num(van.get("usd_per_trip"))
    n_logged = sum(1 for k in trips if k[0] == "id")
    line("van", "van trips moving parcels between hubs", len(trips), per_trip,
         "[van] usd_per_trip, one trip per logged trip id (rules 28)" if n_logged == len(trips) else
         f"[van] usd_per_trip, one trip per logged trip id, else per divert per {win:.0f} s window")
    lines["van"]["trips_logged"] = n_logged
    lines["van"]["trips_by_window"] = len(trips) - n_logged
    # measure-13, the matching principle: a van trip made while its hub's outage is in force, whose
    # latest stated estimate (the hub_outage alert's, as the person had it at the trip) ends after
    # the run, is a cost of keeping that hub's work going for the outage: it is charged the share of
    # the stated period from the trip to that end that falls inside the run. The full charge stays
    # beside it (`usd_full`), the most it could be
    if per_trip is not None and trips:
        ends = outage_periods(m)
        shares = [matched_share(ends.get(str(tr["from"])) or [], tr["t"], m.end_s) for tr in trips.values()]
        lines["van"]["usd_full"] = lines["van"]["usd"]
        lines["van"]["usd"] = round(sum(per_trip * s for s, _ in shares), 2)
        lines["van"]["matched"] = [{"t_s": round(tr["t"], 1), "from": tr["from"], "parcels": tr["parcels"],
                                    "share": round(s, 4), "stated_end_s": end}
                                   for tr, (s, end) in zip(trips.values(), shares) if s < 1.0][:20]
        if lines["van"]["matched"]:
            lines["van"]["basis"] += ("; a trip during an outage whose stated estimate ends after the run is "
                                      "charged its share of that period inside the run (the matching principle)")
    # measure-13: a stood-down vehicle's inspection by its hub's crew (rules 28: `inspection` started,
    # for the bridge's inspect_s), each charged the crew's time at the hub handler's loaded wage
    hub_c = c.get("hub") or {}
    h_wage = _num(hub_c.get("handler_wage_usd_per_h"))
    h_loaded = _num((c.get("operator") or {}).get("loaded_factor"))
    insp = c.get("inspection") or {}
    crew = _num(insp.get("crew"))
    started = [i for i in getattr(m, "inspections", []) if i.get("phase") == "started"]
    secs = [float(i["inspect_s"]) for i in started if isinstance(i.get("inspect_s"), (int, float))]
    each_insp = None if h_wage is None or h_loaded is None or crew is None else crew * h_wage * h_loaded / 3600.0
    # one vehicle inspected for two plays at overlapping times is one inspection: its crew time is
    # the union of the two; and each inspection is charged at the real rate of the hazard its play
    # answered (model.play_answered): divided by its compression (for one serving several plays, by
    # the sum of their 1/compress, at most 1)
    comp_of: dict[str, float] = {}
    for i in started:
        k = str(i.get("play"))
        if k not in comp_of:
            comp_of[k] = float(play_answered(m, i.get("play"))["compress"])
    groups: list[dict[str, Any]] = []
    for i in sorted((i for i in started if isinstance(i.get("inspect_s"), (int, float))),
                    key=lambda i: (str(i.get("uid")), i["t"])):
        a, b = i["t"], i["t"] + float(i["inspect_s"])
        g = groups[-1] if groups else None
        if g is not None and g["uid"] == str(i.get("uid")) and a < g["to"] - 1e-6:
            g["to"] = max(g["to"], b)
            g["plays"].add(str(i.get("play")))
        else:
            groups.append({"uid": str(i.get("uid")), "from": a, "to": b, "plays": {str(i.get("play"))}})
    crew_s = sum(g["to"] - g["from"] for g in groups)
    real_s = sum((g["to"] - g["from"]) * min(1.0, sum(1.0 / comp_of.get(p, 1.0) for p in g["plays"])) for g in groups)
    whole = each_insp is not None and len(secs) == len(started)
    lines["inspection"] = {"label": "inspections of stood-down vehicles by a hub's crew", "count": len(groups),
                           "records": len(started),
                           "unit_usd": None if each_insp is None or not secs else round(each_insp * secs[0], 2),
                           "usd": round(each_insp * real_s, 2) if whole else None,
                           "usd_as_drawn": round(each_insp * crew_s, 2) if whole else None,
                           "done": sum(1 for i in getattr(m, "inspections", []) if i.get("phase") == "done"),
                           "crew_hours": round(crew_s * (crew or 0.0) / 3600.0, 3),
                           "by_play": {p: {"inspections": sum(1 for i in started if str(i.get("play")) == p),
                                           "compress": c} for p, c in sorted(comp_of.items())},
                           "basis": ("[inspection] crew x the bridge's inspect_s at [hub] handler_wage_usd_per_h, "
                                     "loaded; charged when it starts; overlapping inspections of one vehicle once; "
                                     "divided by the compression of the hazard its stand-down answered (the real "
                                     "rate; usd_as_drawn beside)")}
    # measure-13: a parcel moved between two bases of one site (rules 28 PARCEL_MOVES_SINCE: at most
    # once, `transfer` records): one more handling at the hub handler's loaded wage
    tr_c = c.get("transfer") or {}
    tmin = _num(tr_c.get("handling_min"))
    n_tr = sum(1 for p in m.parcels.values() for e in p.events if e["kind"] == "transfer")
    line("transfer", "parcels moved between two bases of one site", n_tr,
         None if tmin is None or h_wage is None or h_loaded is None else tmin / 60.0 * h_wage * h_loaded,
         "[transfer] handling_min at [hub] handler_wage_usd_per_h, loaded")
    # measure-17: what lateness costs beyond the contract's terms: customers who gave up on a late
    # order (their refund and miss), and goodwill, the custom a late or lost order takes with it
    # ([customer], [goodwill]); a cost list that prices neither leaves goodwill counted and unpriced
    # (as measure-13 did)
    from .value import declined_outcomes

    os_all = list((outcomes or {}).values()) + declined_outcomes(m)
    cust = customer_losses(os_all, c)
    gu, gwl = cust["gave_up"], cust["goodwill"]
    lines["gave_up"] = {"label": "orders the customer gave up on (refund and miss)", "count": gu["count"],
                        "unit_usd": None, "usd": gu["usd"], "by_class": gu["by_class"],
                        "basis": ("[customer] gives_up_after_s by class, for an order not yet aboard a vehicle: "
                                  "what it earned refunded and its miss charged")}
    lines["contact"] = {"label": "customer contacts for orders lost (failed or given up on)",
                        "count": cust["contacts"]["count"], "unit_usd": cust["contacts"]["contact_usd"] or None,
                        "usd": cust["contacts"]["usd"], "basis": "[customer] contact_usd a lost order"}
    lines["goodwill"] = {"label": "goodwill of orders late, lost or turned away (custom taken elsewhere)",
                         "count": gwl["late_orders"] + gwl["lost_orders"], "unit_usd": None, "usd": gwl["usd"],
                         "usd_range": gwl["usd_range"], "late": gwl["late_orders"], "lost": gwl["lost_orders"],
                         "declined": gwl["lost_by_kind"]["declined"], "failed": gwl["lost_by_kind"]["failed"],
                         "gave_up": gwl["lost_by_kind"]["gave_up"],
                         "basis": ("[goodwill] the share of a year's custom lost x orders a customer a year x the "
                                   "margin share x the order's price: an order delivered more than late_from_s "
                                   "late, and one failed, given up on or declined at intake")}
    # boats aground, one episode each (measure-15): a tow only when one was needed, the hull's share
    # growing with the time aground, and the goods of a parcel aboard
    plat = c.get("platform") or {}
    eps = (t.get("aground") or []) if avail else None
    if eps is None:
        line("aground", "boats aground (tow and hull repair)", None, None, "no truth samples")
    else:
        each = [aground_charge(e, m, c, plat) for e in eps]
        usd = None if any(x["usd"] is None for x in each) else round(sum(x["usd"] for x in each), 2)
        lines["aground"] = {"label": "boats aground (tow, hull and goods)", "count": len(eps),
                            "unit_usd": None, "usd": usd, "episodes": each[:50],
                            "towed": sum(1 for x in each if x["tow"] != "none"),
                            "basis": ("[aground]: a tow when one was needed (still aground at the end, or a tow the "
                                      "world logged), hard past hard_after_h; the hull's share of capital growing "
                                      "with the hours aground; a parcel aboard, goods_share of its goods")}
    # packs run flat on the ground, on a vehicle not counted as down (tier 3)
    downs = {str(e.get("uid")) for e in (down or {}).get("vehicles") or []}
    pk = c.get("pack") or {}
    pack_each = (_num(pk.get("usd")) * _num(pk.get("flat_share"))
                 if _num(pk.get("usd")) is not None and _num(pk.get("flat_share")) is not None else None)
    from .harm import landed_away_before

    # the same packs harm.py counts at tier 3: never on a vehicle down or landed away before it ran flat
    flat = [e for e in (t.get("battery_empty") or [])
            if not e.get("airborne") and str(e.get("uid")) not in downs and not landed_away_before(t, e)] \
        if avail else None
    line("pack_flat", "packs run flat on the ground", None if flat is None else len(flat), pack_each,
         "[pack] usd x flat_share a pack")
    # the goods aboard a parcel lost with its vehicle (not one the truth says never came down)
    gd = c.get("goods") or {}
    per_kg, cap_g = _num(gd.get("usd_per_kg")), _num(gd.get("cap_usd"))
    false = {str(e.get("uid")) for e in (down or {}).get("vehicles") or [] if e.get("outcome") == "false_down"}
    lost = [p for p in m.parcels.values() if p.delivered_s is None and (
        p.lost_with_s is not None or "lost with" in str((p.failure or {}).get("detail") or ""))
        and str((p.failure or {}).get("vehicle")) not in false]
    # a vehicle brought down by a hazard drawn `compress` times its real rate: its goods at the real
    # rate too (measure-12), as its airframe is in the risk section; the drawn figure beside
    comp_of = {str(e.get("uid")): float((e.get("hazard") or {}).get("compress") or 1.0)
               for e in (down or {}).get("vehicles") or []}
    vals, drawn = [], []
    for p in lost:
        j = m.jobs.get(p.id)
        kg = (j.mass_kg if j is not None and j.mass_kg is not None else (p.ready_detail or {}).get("mass_kg"))
        v = None if per_kg is None or cap_g is None or kg is None else min(cap_g, per_kg * float(kg))
        drawn.append(v)
        vals.append(None if v is None else v / comp_of.get(str((p.failure or {}).get("vehicle")), 1.0))
    unknown = any(v is None for v in vals)
    lines["goods"] = {"label": "goods lost with their vehicle", "count": len(lost),
                      "unit_usd": None, "usd": None if unknown else round(sum(vals), 2),
                      "usd_as_drawn": None if unknown else round(sum(drawn), 2),
                      "basis": ("[goods] the lesser of cap_usd and usd_per_kg x the parcel's mass, divided by the "
                                "compression of the hazard that brought its vehicle down (the real rate)")}
    # failed delivery attempts (a drawn or placed failed_attempt that struck)
    fa = sum(1 for d in m.disruptions if (d.get("data") or {}).get("type") == "failed_attempt"
             and (d.get("data") or {}).get("phase") not in ("miss", "end"))
    line("failed_attempt", "failed delivery attempts (customer contact, re-booking)", fa,
         _num((c.get("failed_attempt") or {}).get("usd")), "[failed_attempt] usd an attempt")
    # measure-14: the outage ahead, priced to its stated end for every arm alike (beyond_run)
    ahead = beyond_run(m, costs, lines.get("van"))
    lines["outage_ahead"] = {"label": "hub outages that outlast the run, to their stated end",
                             "count": ahead["orders_at_stake"], "unit_usd": None, "usd": ahead["usd"],
                             "basis": ahead["basis"]}
    known = [x["usd"] for x in lines.values() if x["usd"] is not None]
    return {"lines": lines, "total_usd": round(sum(known), 2),
            "unpriced": sorted(k for k, x in lines.items() if x["usd"] is None and x["count"]),
            "beyond_run": ahead, "customer": cust}


def beyond_run(m: Model, costs: dict[str, Any] | None = None,
               van: dict[str, Any] | None = None) -> dict[str, Any]:
    """measure-13: each hub outage still in force at the end whose latest stated estimate ends after
    it, with the minutes left by that estimate, the hub's orders an hour in the order window and their
    mean price (so the demand at stake in the rest of the outage), and whether a divert of the hub
    was in force at the end.

    measure-14 prices it, the same horizon for every arm (the matching principle's other side: the
    remedy's cost after the run was taken out of the run, so the demand it carries after the run is
    weighed against it there). To the stated end, an arm with a divert of the hub in force carries
    the hub's demand at the remedy's cost: by van, the share of its trips the run did not carry
    (`van.usd_full` less `van.usd`) and one more trip each `[couriers] van_gather_s` of the rest
    (the policy's, else 900 s) while orders come; to couriers, a courier's fee an order. An arm
    without launches one order a charged pack the hub holds at the end (its last `hub` record) and
    forgoes the rest at their mean price (the delivery's own operating cost is left out on both
    sides)."""
    c = costs or {}
    pol = (m.run_started or {}).get("policy") or {}
    gather = _num((pol.get("couriers") or {}).get("van_gather_s")) or 900.0
    per_trip = _num((c.get("van") or {}).get("usd_per_trip"))
    courier = _num((c.get("courier") or {}).get("usd_per_delivery"))
    # the share of each trip made for an outage that the run did not carry, by hub
    deferred: dict[str, float] = {}
    for mt in (van or {}).get("matched") or []:
        if per_trip is not None and isinstance(mt.get("share"), (int, float)):
            deferred[str(mt.get("from"))] = deferred.get(str(mt.get("from")), 0.0) + per_trip * (1.0 - float(mt["share"]))
    window = m.orders_until_s if m.drained else m.end_s
    out = []
    for hub, os_ in outage_periods(m).items():
        for o in os_:
            if o["end_s"] is not None or not o["estimates"] or o["estimates"][-1][1] <= m.end_s:
                continue
            left_s = o["estimates"][-1][1] - m.end_s
            prices = [j.price for j in m.jobs.values() if j.frm == hub and j.ordered_s <= (window or 0.0) + 1e-6]
            prices += [float((d.get("would_be") or {}).get("price_usd") or 0.0) for d in m.declined
                       if d.get("from") == hub and d["parcel"] not in m.jobs]
            per_h = len(prices) / (window / 3600.0) if window else None
            mean = sum(prices) / len(prices) if prices else None
            divert = None
            for e in sorted(m.plays, key=lambda e: e["t"]):
                p = e.get("play")
                if e.get("type") == "play.adopted" and isinstance(p, dict) and p.get("kind") == "divert" \
                        and p.get("hub") == hub:
                    divert = str(p.get("id"))
                elif e.get("type") == "play.ended" and divert is not None and str(p) == divert:
                    divert = None
            divert_to = None
            if divert is not None:
                p = next((e.get("play") for e in m.plays if e.get("type") == "play.adopted" and isinstance(e.get("play"), dict)
                          and str(e["play"].get("id")) == divert), None) or {}
                divert_to = p.get("to")
            orders = 0.0 if per_h is None else per_h * left_s / 3600.0
            packs = next((h["packs"] for h in sorted(m.hub_packs, key=lambda h: h["t"], reverse=True)
                          if h["hub"] == hub), 0)
            if divert is not None and divert_to == "courier":
                how, usd = "carried by couriers", None if courier is None else orders * courier
            elif divert is not None:
                trips = min(math.ceil(orders), math.ceil(left_s / gather))
                how = "carried by van"
                usd = None if per_trip is None else trips * per_trip + deferred.pop(hub, 0.0)
            else:
                how = "waits at the dark hub"
                usd = None if mean is None else max(0.0, orders - packs) * mean
            out.append({"hub": hub, "outage_from_s": round(o["start_s"], 1), "stated_end_s": round(o["estimates"][-1][1], 1),
                        "minutes_after_the_run": round(left_s / 60.0, 1),
                        "orders_per_hour_in_window": None if per_h is None else round(per_h, 1),
                        "mean_price_usd": None if mean is None else round(mean, 2),
                        "demand_at_stake_usd": (None if per_h is None or mean is None
                                                else round(per_h * left_s / 3600.0 * mean, 2)),
                        "divert_in_force_at_end": divert, "orders_at_stake": round(orders, 1),
                        "charged_packs_at_end": packs, "position": how,
                        "usd": None if usd is None else round(usd, 2)})
    known = [o["usd"] for o in out if o["usd"] is not None]
    return {"hub_outages": out, "orders_at_stake": round(sum(o["orders_at_stake"] for o in out), 1),
            "usd": round(sum(known), 2) if out else 0.0,
            "basis": ("measure-14: an outage that outlasts the run by its stated estimate, priced to that end for "
                      "every arm: carried by a divert in force at its cost (the van trips' share the run did not "
                      "carry and one trip each [couriers] van_gather_s of the rest, or a courier's fee an order), "
                      "else the hub's orders an hour in the window over the rest, less one a charged pack it holds, "
                      "forgone at their mean price"),
            "note": ("the demand at stake is the hub's order rate in the window over the rest of the estimate; the "
                     "deliveries' own operating cost and value after the run are left out on both sides")}


def compute_cost(m: Model, run: dict[str, Any], value: dict[str, Any], outcomes: dict[str, dict[str, Any]],
                 activity: dict[str, Any], costs: dict[str, Any] | None, sha: str | None, why: str | None,
                 tr: dict[str, Any] | None = None, down: dict[str, Any] | None = None) -> dict[str, Any]:
    hours = m.end_s / 3600.0
    operators, op_note = operators_of(run)
    # measure-12: the rostered operators are paid for the whole run in every arm (a silent arm's
    # person included), and money "an hour" is over the hours of orders (`order_hours`)
    op_hours = m.paid_operator_hours(run)
    oh = m.order_hours
    head = {"cost_list": {"version": (costs or {}).get("version"), "sha256": sha}}
    if costs is None:
        return {"available": False, "reason": why or "no cost list", **head}
    nulls: dict[str, str] = {}
    op = costs.get("operator") or {}
    wage, loaded = _num(op.get("wage_usd_per_h")), _num(op.get("loaded_factor"))
    if wage is None or loaded is None:
        nulls["operator"] = "the cost list has no [operator] wage_usd_per_h and loaded_factor"
        operator_usd = None
    else:
        operator_usd = op_hours * wage * loaded
    price = _num((costs.get("energy") or {}).get("electricity_usd_per_kwh"))

    plat_costs = costs.get("platform") or {}
    by_platform: dict[str, Any] = {}
    capital = maint = kwh = 0.0
    veh_ok = True
    for plat, a in (activity.get("by_platform") or {}).items():
        c = plat_costs.get(plat)
        row: dict[str, Any] = {"vehicles": a.get("vehicles"), "on_duty_h": a.get("on_duty_h"),
                               "active_h": a.get("active_h"), "distance_km": a.get("distance_km")}
        if not isinstance(c, dict):
            veh_ok = False
            nulls[f"platform:{plat}"] = f"sim/costs.toml has no [platform.{plat}]: its vehicles' cost is unknown"
            row.update({"capital_usd": None, "maintenance_usd": None, "energy_kwh": None})
            by_platform[plat] = row
            continue
        cap, life = _num(c.get("capital_usd")), _num(c.get("service_life_h"))
        row["capital_usd"] = _r(a["on_duty_h"] * cap / life, 4) if cap is not None and life else None
        mr = _num(c.get("maintenance_usd_per_active_h"))
        e_h, e_km = _num(c.get("energy_kwh_per_active_h")) or 0.0, _num(c.get("energy_kwh_per_km")) or 0.0
        if a.get("active_h") is None:
            row["maintenance_usd"] = None
            row["energy_kwh"] = None
            veh_ok = False
            nulls["activity"] = activity.get("reason") or "no truth samples"
        else:
            row["maintenance_usd"] = _r(a["active_h"] * mr, 4) if mr is not None else None
            row["energy_kwh"] = _r(a["active_h"] * e_h + (a.get("distance_km") or 0.0) * e_km, 4)
        for k in ("capital_usd", "maintenance_usd", "energy_kwh"):
            if row[k] is None:
                veh_ok = False
                nulls.setdefault(f"platform:{plat}", f"[platform.{plat}] lacks a figure, or its activity is unknown")
        if veh_ok:
            capital += row["capital_usd"]
            maint += row["maintenance_usd"]
            kwh += row["energy_kwh"]
        row["energy_usd"] = _r(row["energy_kwh"] * price, 4) if row["energy_kwh"] is not None and price is not None else None
        by_platform[plat] = row
    if not by_platform:
        veh_ok = False
        nulls["vehicles"] = "no vehicle is known (no truth samples and no fleet file)"
    if price is None:
        nulls["energy"] = "the cost list has no [energy] electricity_usd_per_kwh"
    hub = costs.get("hub") or {}
    h_min, h_wage = _num(hub.get("handling_min_per_load")), _num(hub.get("handler_wage_usd_per_h"))
    n_loads = loads_count(m)
    if h_min is None or h_wage is None or loaded is None:
        nulls["hub_handling"] = "the cost list has no [hub] handling_min_per_load and handler_wage_usd_per_h"
        hub_usd = None
    else:
        hub_usd = n_loads * h_min / 60.0 * h_wage * loaded

    comp = {
        "operator": operator_usd,
        "vehicle_capital": capital if veh_ok else None,
        "vehicle_maintenance": maint if veh_ok else None,
        "energy": kwh * price if veh_ok and price is not None else None,
        "hub_handling": hub_usd,
    }
    total = sum(comp.values()) if all(v is not None for v in comp.values()) else None
    if value.get("available"):
        deliveries = sum(1 for o in outcomes.values() if o["state"] in ("on_time", "late"))
        earned = _num(value.get("value_earned_usd"))
        deliveries_from = "jobs delivered (on time or late)"
    else:
        deliveries = sum(1 for p in m.parcels.values() if p.delivered_s is not None)
        earned = None
        deliveries_from = "parcels delivered (no job events: value unknown)"
    per_del = (lambda x: _r(x / deliveries, 4) if x is not None and deliveries else None)
    margin = earned - total if earned is not None and total is not None else None
    # the margin on net value: earned less the commitments' penalties (METRICS.md 2.7), less cost
    net = _num(value.get("net_value_usd")) if value.get("available") else None
    net_margin = net - total if net is not None and total is not None else None
    losses = vehicle_losses(m, outcomes, tr, costs, down)
    others = other_losses(m, tr, costs, down, outcomes)
    per_oh = (lambda x: _r(x / oh) if x is not None and oh else None)
    out: dict[str, Any] = {
        "available": True,
        **head,
        "operators": operators,
        "rostered_operators": rostered_operators(run),
        "operator_hours": round(op_hours, 4),
        "paid_operator_hours": round(op_hours, 4),
        "run_hours": round(hours, 4),
        "order_hours": None if oh is None else round(oh, 4),
        "rates": {"operator_usd_per_h": _r(wage * loaded, 4) if wage is not None and loaded is not None else None,
                  "electricity_usd_per_kwh": price,
                  "hub_usd_per_load": _r(h_min / 60.0 * h_wage * loaded, 4) if hub_usd is not None else None},
        "components_usd": {k: _r(v) for k, v in comp.items()},
        "total_usd": _r(total),
        "cost_per_order_hour_usd": per_oh(total),
        "by_platform": by_platform,
        "energy_kwh": _r(kwh, 3) if veh_ok else None,
        "loads": n_loads,
        "deliveries": deliveries,
        "deliveries_from": deliveries_from,
        "cost_per_delivery_usd": per_del(total),
        "cost_per_delivery_by_component_usd": {k: per_del(v) for k, v in comp.items()},
        "operator_cost_per_delivery_usd": per_del(operator_usd),
        "operator_share_of_cost": _r(operator_usd / total, 4) if operator_usd is not None and total else None,
        "value_earned_usd": earned,
        "margin_usd": _r(margin),
        "margin_per_operator_hour_usd": (_r(margin / op_hours) if margin is not None and op_hours > 0 and not m.short
                                         else None),
        "margin_per_order_hour_usd": per_oh(margin),
        "margin_per_delivery_usd": per_del(margin),
        "net_value_usd": net,
        "net_margin_usd": _r(net_margin),
        "net_margin_per_order_hour_usd": per_oh(net_margin),
        "losses": losses,
        # measure-12: every other happening with a real cost (couriers, vans, aground, packs flat,
        # goods lost, failed attempts), sim/costs.toml
        "other_losses": others,
        "net_margin_after_losses_usd": (_r(net_margin - losses["total_usd"])
                                        if net_margin is not None and losses.get("total_usd") is not None else None),
        # measure-11: the net value (earned less penalties) less what the vehicles that came down cost
        # (written off, repaired, fetched): a stand-down's price in deliveries and what it saves in
        # aircraft on one line, before the operating cost a margin would take
        "net_value_after_losses_usd": (_r(net - (losses.get("total_usd") or 0.0))
                                       if net is not None and (losses.get("total_usd") is not None
                                                               or not losses.get("events")) else None),
        "not_counted": ("insurance (sim/costs.toml [insurance] says why), the hub's rent and chargers, software and "
                        "its people, supervisors above the operator, a model's spend (under "
                        "oversight.quality.arm.model_spend); harm and risk are priced in the risk section "
                        "(measure-12), never here"),
        # measure-10: kept here, off the page for experts
        "margin_note": ("the margin is value earned less the operating cost this list counts: the rostered operator, "
                        "the vehicles, energy and hub handling. It leaves out the crews beyond the one operator, "
                        "insurance and the lease of hubs, pads and chargers, so it is no operator's margin; the page "
                        "for experts does not show it. An hour is an hour of orders (measure-12), a paid operator-hour "
                        "the roster's whole run"),
    }
    if operators == 0:
        out["operators_note"] = ((op_note or "nobody answered") + "; measure-12 charges the rostered operator "
                                 "anyway: a real operation pays the person on duty whether or not they answer")
    elif op_note:
        out["operators_note"] = op_note
    if margin is None:
        nulls.setdefault("margin_usd", "value earned or the total cost is unknown")
    if not deliveries:
        nulls["cost_per_delivery_usd"] = "no delivery in the run"
    if nulls:
        out["null_reasons"] = nulls
    return out
