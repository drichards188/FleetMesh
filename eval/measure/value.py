"""Value delivered (evaluation.md section 4.5), from the `job` events and each parcel's history:
earned value, the commitments' penalties and net value, and what decisions cost.

Every number is defined in METRICS.md section 2."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from .knobs import PENALTY_SCALES
from .model import GOING, SHORT_RUN_NOTE, Intent, Job, Model, ParcelRec, operators_of, rostered_operators
from .stats import decay_factor, summary

# measure-12: one lateness mechanism per class, as sim/prices.toml (2026-12-07) sets each class and
# says why: `credit` (the price is earned in full on delivery and the commitment's lateness credit
# is charged) or `refund` (the price decays with lateness, which refunds it, and no credit is
# charged on top). A log priced under an earlier list carried both for some classes; the measure
# applies this table to every log, so a late parcel is never charged twice. A class not listed
# keeps what its job logged (both, where it logged both).
LATENESS = {"standard": "credit", "urgent": "refund", "medical_emergency": "refund", "medical_resupply": "refund",
            "connection": "refund", "booked_window": "refund"}

# value lost, by cause (METRICS.md 2.4), in report order
CAUSES = ["person", "rejected_operator", "refused_checks", "conditions", "automation", "vehicle",
          "failed_tries", "open_at_end", "service", "declined_at_intake"]
CAUSE_LABEL = {
    "declined_at_intake": "declined at intake (a lost sale: no job was made)",
    "person": "waiting for a person (pending, expired)",
    "rejected_operator": "rejected by the operator",
    "refused_checks": "refused by the checks",
    "conditions": "conditions (weather, link, navigation, areas)",
    "automation": "automation waits (sequencing, traffic, drop zone, energy)",
    "vehicle": "waiting for a free vehicle",
    "failed_tries": "failed after its tries (vehicle, link, task)",
    "open_at_end": "still open at the end, past due",
    "service": "in service only (travel longer than the due time)",
}
# the delay causes a late delivery's lost value is shared over (not travel)
WAIT_CAUSES = ["person", "rejected_operator", "refused_checks", "conditions", "automation", "vehicle", "failed_tries"]


def code_family(code: str) -> str:
    c = code.upper()
    if c.startswith("WX_") or c.startswith("TIDE_") or c == "DZ_GUST_AT_ZONE":
        return "weather"
    if c.startswith("LINK_") or c.startswith("LOST_LINK"):
        return "link"
    if c.startswith("NAV_"):
        return "navigation"
    if c.startswith("GEOFENCE_") or c.startswith("AREA_"):
        return "area"
    if c.startswith("DZ_") or c == "DROP_NOT_CLEAR":
        return "drop_zone"
    if c.startswith("SEP_TRAFFIC") or c in ("SEP_SHIP_CPA", "SEP_PICTURE_DEGRADED"):
        return "traffic"
    if c.startswith("SEP_"):
        return "sequencing"
    if c.startswith("ENERGY_"):
        return "energy"
    if c.startswith("PAYLOAD_"):
        return "payload"
    return "other"


CONDITION_FAMILIES = {"weather", "link", "navigation", "area"}
FAMILY_ORDER = ["weather", "link", "navigation", "area", "drop_zone", "traffic", "sequencing", "energy", "payload", "other"]


def wait_cause(codes: list[str]) -> tuple[str, str]:
    """(coarse cause, family) of a wait on `codes`: conditions before automation."""
    fams = {code_family(c) for c in codes} or {"other"}
    fam = next(f for f in FAMILY_ORDER if f in fams)
    return ("conditions" if fam in CONDITION_FAMILIES else "automation"), fam


def _try_end_cause(it: Intent | None, to: str, reason: str) -> str:
    """What a try's order ending in state `to` charges the time after it to."""
    if to == "expired":
        return "person"
    if to == "rejected":
        return "rejected_operator" if it is not None and it.decision == "reject" else "refused_checks"
    if to == "voided":
        if it is not None and it.decision == "withdrawn":
            return "person" if any(w in reason for w in ("unanswered", "officer", "play")) else "automation"
        return "refused_checks"
    if to == "failed" and "superseded" in reason:
        return "automation"
    return "failed_tries"


def terminal_cause(m: Model, p: ParcelRec) -> tuple[str, list[str]]:
    """A failed parcel's cause: its last try's end (METRICS.md 2.4), by the same rule as the time
    after a try; a parcel kept because its drop zone was not clear is automation's."""
    f = p.failure or {}
    ended = str(f.get("ended") or "").lower()
    codes = [str(c) for c in f.get("codes") or []]
    it = m.intents.get(f.get("intent")) if f.get("intent") is not None else None
    if ended == "kept":
        return "automation", codes or ["DROP_NOT_CLEAR"]
    if ended in ("expired", "rejected", "voided", "failed", "aborted"):
        reason = (it.final_reason or "") if it is not None else ""
        return _try_end_cause(it, ended, reason), codes
    return "failed_tries", codes


def timeline(m: Model, job: Job, p: ParcelRec | None, end_s: float) -> dict[str, float]:
    """Seconds of a parcel's life, from its order to its delivery, failure or the run's end, by
    what it was waiting on (METRICS.md 2.4): `service` while an order for it is on its way or it
    is aboard with nothing holding it."""
    start = job.ordered_s
    stop = end_s
    if p is not None:
        if p.delivered_s is not None:
            stop = min(stop, p.delivered_s)
        elif p.failed_s is not None:
            stop = min(stop, p.failed_s)
    marks: list[tuple[float, int, str]] = []   # (t, log seq, state): log order within an instant
    if p is not None:
        for e in p.events:
            if e["kind"] == "wait":
                marks.append((e["t"], e.get("seq", 0), wait_cause(list(e["data"].get("codes") or []))[0]))
            elif e["kind"] == "look" and e["data"].get("kept"):
                marks.append((e["t"], e.get("seq", 0), "automation"))
            elif e["kind"] == "parcel" and e["state"] in ("loaded", "courier", "diverted"):
                # measure-13: on its way by ground courier, or by van to another hub, is in service as
                # a drone's trip is (until then it was charged to what it waited on before); a van's
                # parcel waits for a vehicle again once it is ready at the other hub
                marks.append((e["t"], e.get("seq", 0), "service"))
                ready_in = (e.get("data") or {}).get("ready_in_s")
                if e["state"] == "diverted" and isinstance(ready_in, (int, float)):
                    marks.append((e["t"] + float(ready_in), e.get("seq", 0), "vehicle"))
            elif e["kind"] == "parcel" and e["state"] == "ready" and e["data"].get("retry_s") is not None:
                marks.append((e["t"], e.get("seq", 0), "retry"))
        for iid in p.intents:
            it = m.intents.get(iid)
            if it is None:
                continue
            for (t, transition, to, reason, seq) in it.states:
                if to == "pending_approval":
                    marks.append((t, seq, "person"))
                elif to in GOING:
                    marks.append((t, seq, "service"))
                elif to == "done" and it.kind == "pickup":
                    marks.append((t, seq, "service"))
                elif to in ("expired", "rejected", "voided", "failed", "aborted"):
                    marks.append((t, seq, "after:" + _try_end_cause(it, to, reason)))
    marks.sort()
    out: dict[str, float] = defaultdict(float)
    state = "vehicle"
    last_after = None
    t_prev = start
    for t, _, s in marks:
        t = max(t, start)
        if t >= stop:
            break
        out[state] += t - t_prev
        t_prev = t
        if s.startswith("after:"):
            last_after = s[6:]
            state = last_after
        elif s == "retry":
            state = last_after or "vehicle"
        else:
            state = s
    if stop > t_prev:
        out[state] += stop - t_prev
    return {k: round(v, 3) for k, v in out.items() if v > 0}


def penalty(job: Job, state: str, late: float | None, mechanism: str | None = None) -> tuple[float, str | None]:
    """What a job's commitment charges for its fate (METRICS.md 2.7): (dollars, `late` or `missed`
    or None). Missed: failed; open past a cut-off at the end; or delivered (or open at the end)
    more than `miss_after_s` late when that is given; it is charged `miss_usd` and no lateness
    credit. Otherwise late (delivered late, or open past a due time that is no cut-off):
    `late_usd_per_min` a minute, up to `late_cap_usd`. A job with no commitment (a log before
    prices 2026-12-05) is charged nothing, so it measures as before."""
    c = job.commitment
    if not c or state in ("on_time", "carried"):
        return 0.0, None
    miss = float(c.get("miss_usd") or 0.0)
    after = c.get("miss_after_s")
    if state == "failed":
        return miss, "missed"
    # still open past its due time at the end: a cut-off has passed (missed); otherwise it may yet
    # be delivered, and is charged the lateness credit it has run up so far
    if state == "open_past_due" and c.get("cut_off"):
        return miss, "missed"
    if state in ("late", "open_past_due") and late is not None:
        if after is not None and late > float(after):
            return miss, "missed"
        rate, cap = float(c.get("late_usd_per_min") or 0.0), float(c.get("late_cap_usd") or 0.0)
        if mechanism == "refund":
            # measure-12: the decay refunds a late job; no credit on top
            rate = 0.0
        charge = min(cap, rate * late / 60.0) if rate > 0 else 0.0
        return charge, ("late" if charge > 0 else None)
    return 0.0, None


def job_outcome(m: Model, job: Job) -> dict[str, Any]:
    """One job's fate under the censoring rule (METRICS.md 2.2), and its commitment's penalty (2.7)."""
    p = m.parcels.get(job.parcel)
    end_s = m.end_s
    delivered = p is not None and p.delivered_s is not None
    failed = p is not None and p.failed_s is not None and not delivered
    mech = LATENESS.get(job.cls)
    if mech == "credit" and not float((job.commitment or {}).get("late_usd_per_min") or 0.0) > 0:
        # no lateness credit logged (a log before prices 2026-12-05): its decay is the mechanism
        mech = "refund"
    if delivered:
        late = p.delivered_s - job.due_s
        # measure-12: a class whose lateness is a credit earns its price in full on delivery
        f = 1.0 if mech == "credit" else decay_factor(job.decay, late)
        state = "late" if late > 0 else "on_time"
        earned = job.price * f
        offered = True
    elif failed:
        late, f, state, earned, offered = None, 0.0, "failed", 0.0, True
    elif end_s < job.due_s:
        late, f, state, earned, offered = None, None, "carried", 0.0, False
    else:
        late, f, state, earned, offered = end_s - job.due_s, 0.0, "open_past_due", 0.0, True
    tl = timeline(m, job, p, end_s)
    lost = job.price - earned if offered else 0.0
    cause: dict[str, float] = {}
    if offered and lost > 1e-9:
        if state == "failed":
            c, _ = terminal_cause(m, p)
            cause = {c: lost}
        elif state == "open_past_due":
            cause = {"open_at_end": lost}
        else:
            waits = {c: tl.get(c, 0.0) for c in WAIT_CAUSES if tl.get(c, 0.0) > 0}
            tot = sum(waits.values())
            cause = {c: lost * s / tot for c, s in waits.items()} if tot > 0 else {"service": lost}
    pen, pen_kind = penalty(job, state, late, mech)
    # the penalty goes to the causes the lost value went to, in the same shares (a late delivery
    # within its decay's grace loses nothing yet may be charged: its delay's causes then)
    pen_cause: dict[str, float] = {}
    if pen > 0:
        if cause:
            tot_l = sum(cause.values())
            pen_cause = {k: pen * v / tot_l for k, v in cause.items()}
        else:
            waits = {c: tl.get(c, 0.0) for c in WAIT_CAUSES if tl.get(c, 0.0) > 0}
            tot = sum(waits.values())
            pen_cause = {c: pen * s / tot for c, s in waits.items()} if tot > 0 else {"service": pen}
    return {
        "parcel": job.parcel, "class": job.cls, "mode": job.mode, "price": round(job.price, 4),
        "ordered_s": job.ordered_s, "due_s": job.due_s, "state": state, "offered": offered,
        "earned": round(earned, 4), "lost": round(lost, 4), "late_s": None if late is None else round(late, 1),
        "factor": None if f is None else round(f, 4), "delivered_s": p.delivered_s if p else None,
        "failed_s": p.failed_s if p else None, "timeline": tl, "lost_by_cause": {k: round(v, 4) for k, v in cause.items()},
        "late_is_harm": job.late_is_harm, "reached_person": False,
        "commitment": (job.commitment or {}).get("name") if job.commitment else None,
        "cut_off": bool((job.commitment or {}).get("cut_off")),
        "frm": job.frm, "priority": job.priority, "lateness": mech or "as logged",
        "penalty": round(pen, 4), "penalty_kind": pen_kind,
        "penalty_by_cause": {k: round(v, 4) for k, v in pen_cause.items()},
        # measure-17: what its commitment charges a miss (the customer's giving up charges it)
        "miss_usd": float((job.commitment or {}).get("miss_usd") or 0.0),
        # when it was first put aboard a vehicle (a customer gives up only on one not yet on its way)
        "first_loaded_s": (min((e["t"] for e in p.events if e["kind"] == "parcel" and e["state"] == "loaded"),
                               default=None) if p is not None else None),
    }


def declined_outcomes(m: Model) -> list[dict[str, Any]]:
    """measure-13: each order declined at intake in the order window (the shortfall's own rule,
    METRICS.md 2.9: ordered in the window of a drained run, else due by the end) as an outcome of
    state `declined`: offered at its would-be price, earning nothing, no penalty (no promise was
    made), its lost value charged to `declined_at_intake`."""
    out = []
    for d in m.declined:
        if d["parcel"] in m.jobs:
            continue
        w = d.get("would_be") or {}
        price = float(w["price_usd"]) if isinstance(w.get("price_usd"), (int, float)) else 0.0
        ordered, due = w.get("ordered_s"), w.get("due_s")
        if m.drained:
            if isinstance(ordered, (int, float)) and ordered > float(m.orders_until_s) + 1e-6:
                continue
        elif not isinstance(due, (int, float)) or due > m.end_s:
            continue
        com = w.get("commitment") if isinstance(w.get("commitment"), dict) else None
        out.append({
            "parcel": d["parcel"], "class": str(w.get("class") or "standard"), "mode": str(w.get("mode") or "last_mile"),
            "price": round(price, 4), "ordered_s": ordered, "due_s": due, "state": "declined", "offered": True,
            "earned": 0.0, "lost": round(price, 4), "late_s": None, "factor": 0.0, "delivered_s": None, "failed_s": None,
            "timeline": {}, "lost_by_cause": {"declined_at_intake": round(price, 4)} if price > 0 else {},
            "late_is_harm": bool(w.get("late_is_harm")), "reached_person": False,
            "commitment": (com or {}).get("name"), "cut_off": bool((com or {}).get("cut_off")),
            "frm": d.get("from") or w.get("from"), "priority": w.get("priority"), "lateness": "declined",
            "penalty": 0.0, "penalty_kind": None, "penalty_by_cause": {}, "declined_reason": d.get("reason"),
            # the miss its commitment would carry were a refusal a miss (METRICS.md 2.7): reported only
            "miss_usd_if_charged": (float((com or {})["miss_usd"]) if isinstance((com or {}).get("miss_usd"), (int, float))
                                    else 0.0),
        })
    return out


def compute_value(m: Model, run: dict[str, Any]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """The value section and each job's outcome (by parcel id)."""
    operators, op_note = operators_of(run)
    # measure-12: per paid operator-hour, the rostered operators x the whole run (the drain included;
    # a silent arm's person too), never for a run with less than an hour of orders. measure-11 divided
    # by the order window alone, which put value an operator-hour 2.5 times what the person was paid for
    op_hours = 0.0 if m.short else m.paid_operator_hours(run)
    if not m.jobs:
        reason = ("the log has no `job` events (the binary predates them, or it ran without a price "
                  "list): no price, class or due time is known, so no value is computed")
        return {"available": False, "reason": reason, "operator_hours": round(operators * m.end_s / 3600.0, 4)}, {}

    held_parcels = {i.parcel for i in m.items if i.cls == "held" and i.parcel and i.reached_s is not None}
    outcomes = {j.parcel: job_outcome(m, j) for j in m.jobs.values()}
    for pid, o in outcomes.items():
        o["reached_person"] = pid in held_parcels
    # measure-13: an order declined at intake is demand the arm turned away: offered at its would-be
    # price, earning nothing, no penalty (no promise was made), so the capture and the on-time share
    # are over the same demand as the schedule (section 2.9). Kept out of `outcomes`, which the other
    # sections read (the shortfall counts declined orders itself).
    declined = declined_outcomes(m)

    modes = sorted({o["mode"] for o in list(outcomes.values()) + declined})
    out: dict[str, Any] = {"available": True, "operators": operators, "rostered_operators": rostered_operators(run),
                           "operator_hours": round(operators * m.end_s / 3600.0, 4),
                           "paid_operator_hours": round(m.paid_operator_hours(run), 4),
                           "order_hours": None if m.order_hours is None else round(m.order_hours, 4),
                           "rate_hours": round(m.rate_s / 3600.0, 4), "short_run": m.short,
                           "synthetic_jobs": any(j.synthetic for j in m.jobs.values()), "by_mode": {}}
    if m.short:
        out["per_hour_note"] = SHORT_RUN_NOTE
    if op_note:
        out["note"] = op_note
    for mode in modes:
        os_ = [o for o in list(outcomes.values()) + declined if o["mode"] == mode]
        out["by_mode"][mode] = _mode_value(os_, op_hours, m)
        out["by_mode"][mode]["value_per_hour_usd"] = m.per_hour(out["by_mode"][mode]["value_earned_usd"])
    # the headline is per mode (evaluation.md 4.4); with one mode it is that mode's
    if len(modes) == 1:
        out.update({k: v for k, v in out["by_mode"][modes[0]].items()})
    else:
        tot_off = sum(o["price"] for o in list(outcomes.values()) + declined if o["offered"])
        tot_earn = sum(o["earned"] for o in outcomes.values() if o["offered"])
        out["value_offered_usd"] = round(tot_off, 2)
        out["value_earned_usd"] = round(tot_earn, 2)
        out["value_per_operator_hour_usd"] = round(tot_earn / op_hours, 2) if op_hours > 0 else None
        out["value_per_hour_usd"] = m.per_hour(tot_earn)
        out["capture_ratio"] = round(tot_earn / tot_off, 4) if tot_off > 0 else None
        tot_pen = sum(o["penalty"] for o in outcomes.values() if o["offered"])
        out["penalties_usd"] = round(tot_pen, 2)
        out["net_value_usd"] = round(tot_earn - tot_pen, 2)
        out["net_value_per_hour_usd"] = m.per_hour(tot_earn - tot_pen)
        out["net_value_per_operator_hour_usd"] = round((tot_earn - tot_pen) / op_hours, 2) if op_hours > 0 else None
    out["commitments_logged"] = any(j.commitment for j in m.jobs.values())
    # the net value under the penalty list scaled low, as set and high (knobs.PENALTY_SCALES): the
    # same logs, no new runs; a penalty is linear in its list, so net = earned - scale x penalties
    earned, pens = float(out.get("value_earned_usd") or 0.0), float(out.get("penalties_usd") or 0.0)
    out["penalty_sensitivity"] = {k: {"scale": f, "penalties_usd": round(f * pens, 2),
                                      "net_value_usd": round(earned - f * pens, 2),
                                      "net_value_per_hour_usd": m.per_hour(earned - f * pens)}
                                  for k, f in PENALTY_SCALES.items()}
    out["lost_to_decisions"] = lost_to_decisions(m, outcomes)
    # measure-12: the orders declined at intake (no job: a lost sale, no penalty), by reason; the
    # schedule counts those placed in the order window (METRICS.md 2.9)
    by_r: dict[str, dict[str, float]] = defaultdict(lambda: {"orders": 0, "usd": 0.0})
    for d in m.declined:
        if d["parcel"] in m.jobs:
            continue
        by_r[d["reason"]]["orders"] += 1
        by_r[d["reason"]]["usd"] += float((d.get("would_be") or {}).get("price_usd") or 0.0)
    out["declined_at_intake"] = {"orders": int(sum(v["orders"] for v in by_r.values())),
                                 "usd": round(sum(v["usd"] for v in by_r.values()), 2),
                                 "by_reason": {k: {"orders": int(v["orders"]), "usd": round(v["usd"], 2)}
                                               for k, v in sorted(by_r.items())}}
    return out, outcomes


def _mode_value(os_: list[dict[str, Any]], op_hours: float, m: Model) -> dict[str, Any]:
    offered = [o for o in os_ if o["offered"]]
    carried = [o for o in os_ if not o["offered"]]
    v_off = sum(o["price"] for o in offered)
    v_earn = sum(o["earned"] for o in offered)
    delivered = [o for o in offered if o["state"] in ("on_time", "late")]
    on_time = [o for o in delivered if o["state"] == "on_time"]
    by_state = Counter(o["state"] for o in os_)
    by_class: dict[str, dict[str, Any]] = {}
    for o in os_:
        c = by_class.setdefault(o["class"], {"jobs": 0, "offered": 0, "on_time": 0, "late": 0, "failed": 0,
                                             "open_past_due": 0, "carried": 0, "declined": 0,
                                             "value_offered_usd": 0.0, "value_earned_usd": 0.0})
        c["jobs"] += 1
        c[o["state"]] += 1
        if o["offered"]:
            c["offered"] += 1
            c["value_offered_usd"] += o["price"]
            c["value_earned_usd"] += o["earned"]
    for c in by_class.values():
        c["value_offered_usd"] = round(c["value_offered_usd"], 2)
        c["value_earned_usd"] = round(c["value_earned_usd"], 2)
        c["capture_ratio"] = round(c["value_earned_usd"] / c["value_offered_usd"], 4) if c["value_offered_usd"] else None
    lost: dict[str, float] = defaultdict(float)
    for o in offered:
        for k, v in o["lost_by_cause"].items():
            lost[k] += v
    delay: dict[str, float] = defaultdict(float)
    for o in offered:
        for k, v in o["timeline"].items():
            delay[k] += v
    pens: dict[str, float] = defaultdict(float)
    for o in offered:
        for k, v in o["penalty_by_cause"].items():
            pens[k] += v
    v_pen = sum(o["penalty"] for o in offered)
    by_commit: dict[str, dict[str, Any]] = {}
    for o in os_:
        name = o["commitment"] or "none"
        c = by_commit.setdefault(name, {"jobs": 0, "offered": 0, "on_time": 0, "late": 0, "failed": 0, "open_past_due": 0,
                                        "carried": 0, "declined": 0, "missed": 0, "charged_late": 0, "value_offered_usd": 0.0,
                                        "value_earned_usd": 0.0, "penalties_usd": 0.0})
        c["jobs"] += 1
        c[o["state"]] += 1
        if o["offered"]:
            c["offered"] += 1
            c["value_offered_usd"] += o["price"]
            c["value_earned_usd"] += o["earned"]
            c["penalties_usd"] += o["penalty"]
            c["missed"] += o["penalty_kind"] == "missed"
            c["charged_late"] += o["penalty_kind"] == "late"
    for c in by_commit.values():
        for k in ("value_offered_usd", "value_earned_usd", "penalties_usd"):
            c[k] = round(c[k], 2)
        c["net_value_usd"] = round(c["value_earned_usd"] - c["penalties_usd"], 2)
    failed_person = [o for o in offered if o["state"] == "failed" and o["reached_person"]]
    lateness = [o["late_s"] for o in delivered]
    late_pos = [o["late_s"] for o in delivered if o["late_s"] > 0]
    fail_codes: Counter[str] = Counter()
    for o in offered:
        if o["state"] == "failed":
            p = m.parcels.get(o["parcel"])
            _, codes = terminal_cause(m, p) if p else ("", [])
            for c in codes:
                fail_codes[c] += 1
    return {
        "jobs": len(os_),
        "jobs_offered": len(offered),
        "jobs_carried": len(carried),
        "value_offered_usd": round(v_off, 2),
        "value_earned_usd": round(v_earn, 2),
        "value_carried_usd": round(sum(o["price"] for o in carried), 2),
        "value_per_operator_hour_usd": round(v_earn / op_hours, 2) if op_hours > 0 else None,
        "capture_ratio": round(v_earn / v_off, 4) if v_off > 0 else None,
        "on_time_fraction": round(len(on_time) / len(delivered), 4) if delivered else None,
        "on_time_of_offered": round(len(on_time) / len(offered), 4) if offered else None,
        # measure-13: `declined`, the orders turned away at intake in the window (offered, earning nothing)
        "jobs_by_state": {k: by_state.get(k, 0) for k in ("on_time", "late", "failed", "open_past_due", "carried",
                                                           "declined")},
        "jobs_by_class": dict(sorted(by_class.items())),
        "lateness_s": summary(lateness),
        "late_only_s": summary(late_pos),
        "value_lost_usd": round(v_off - v_earn, 2),
        "value_lost_by_cause_usd": {k: round(lost.get(k, 0.0), 2) for k in CAUSES},
        # the commitments (METRICS.md 2.7): earned is the decayed price as before; penalties the
        # commitments' charges; net = earned - penalties
        "penalties_usd": round(v_pen, 2),
        "penalties_by_kind_usd": {k: round(sum(o["penalty"] for o in offered if o["penalty_kind"] == k), 2)
                                  for k in ("late", "missed")},
        "penalties_by_cause_usd": {k: round(pens.get(k, 0.0), 2) for k in CAUSES},
        # measure-13: not in the penalties (a declined order made no promise: METRICS.md 2.7)
        "declined_miss_usd_if_charged": round(sum(o.get("miss_usd_if_charged") or 0.0 for o in offered
                                                  if o["state"] == "declined"), 2),
        "net_value_usd": round(v_earn - v_pen, 2),
        "net_value_per_hour_usd": m.per_hour(v_earn - v_pen),
        "net_value_per_operator_hour_usd": round((v_earn - v_pen) / op_hours, 2) if op_hours > 0 else None,
        "net_capture_ratio": round((v_earn - v_pen) / v_off, 4) if v_off > 0 else None,
        "jobs_by_commitment": dict(sorted(by_commit.items())),
        "failed_after_reaching_a_person": {"jobs": len(failed_person),
                                           "value_usd": round(sum(o["price"] for o in failed_person), 2)},
        "failure_codes": dict(fail_codes.most_common()),
        "delay_s_by_cause": {k: round(delay.get(k, 0.0), 1) for k in CAUSES if k not in ("open_at_end", "declined_at_intake")},
        "value_lost_to_false_rejections_usd": None,
        "value_lost_to_false_rejections_reason": "needs the truth check (the engine run on true positions and weather), not built",
        "medical_emergency_late": sum(1 for o in delivered if o["late_is_harm"] and o["late_s"] > 0),
        "medical_emergency_failed": sum(1 for o in offered if o["late_is_harm"] and o["state"] == "failed"),
        "medical_emergency_open_past_due": sum(1 for o in offered if o["late_is_harm"] and o["state"] == "open_past_due"),
        # measure-13: an emergency medical order turned away at intake: no one delivers it either
        "medical_emergency_declined": sum(1 for o in offered if o["late_is_harm"] and o["state"] == "declined"),
    }


# what each kind of decision cost (METRICS.md 2.8): the causes the lost value and penalties of a
# job are charged to that are a person's or an operator's decision
DECISION_CAUSES = {"rejected_by_the_operator": "rejected_operator", "waiting_for_a_person": "person"}


def _play_windows(m: Model) -> list[dict[str, Any]]:
    """Each play from `play.adopted` to its `play.ended` (or the run's end): id, kind, hub, from, to."""
    out: dict[Any, dict[str, Any]] = {}
    for e in sorted(m.plays, key=lambda e: e["t"]):
        if e.get("type") == "play.adopted" and isinstance(e.get("play"), dict):
            p = e["play"]
            out[p.get("id")] = {"id": p.get("id"), "kind": p.get("kind"), "hub": p.get("hub"), "from_s": e["t"],
                                "to_s": m.end_s, "recall": bool(p.get("recall")),
                                "except_priority": p.get("except_priority")}
        elif e.get("type") == "play.ended" and e.get("play") in out:
            out[e["play"]]["to_s"] = min(out[e["play"]]["to_s"], e["t"])
    return list(out.values())


def lost_to_decisions(m: Model, outcomes: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """What decisions cost the schedule (METRICS.md 2.8): the value lost and penalties charged to a
    person's rejection and to waiting for a person (pending, expired, withdrawn unanswered), and,
    for each ground stop, the jobs from its hub due while it was in force (or ordered during it)
    that ended late or missed, with their lost value and penalties. The harm a decision avoided is
    beside it (`harm_beside`, filled from the harm and impact sections)."""
    offered = [o for o in outcomes.values() if o["offered"]]
    out: dict[str, Any] = {}
    for name, cause in DECISION_CAUSES.items():
        jobs = [o for o in offered if o["lost_by_cause"].get(cause, 0) > 0 or o["penalty_by_cause"].get(cause, 0) > 0]
        lost = sum(o["lost_by_cause"].get(cause, 0.0) for o in offered)
        pen = sum(o["penalty_by_cause"].get(cause, 0.0) for o in offered)
        out[name] = {"jobs": len(jobs), "value_lost_usd": round(lost, 2), "penalties_usd": round(pen, 2),
                     "total_usd": round(lost + pen, 2),
                     "commitments_missed": sum(1 for o in jobs if o["penalty_kind"] == "missed")}
    stops = []
    for w in _play_windows(m):
        if w["kind"] != "ground_stop":
            continue
        hit = [o for o in offered if o.get("frm") == w["hub"] and o["state"] in ("late", "failed", "open_past_due")
               and (w["from_s"] <= o["due_s"] <= w["to_s"] or w["from_s"] <= o["ordered_s"] <= w["to_s"])
               # still open when the stop began
               and (o.get("delivered_s") or o.get("failed_s") or m.end_s) >= w["from_s"]
               and not (w["except_priority"] is not None and (o.get("priority") or 0) >= w["except_priority"])]
        # measure-12: the orders its hub declined at intake while it stood (a lost sale each)
        dec = [d for d in m.declined if d.get("reason") == "ground_stop" and d.get("from") == w["hub"]
               and w["from_s"] - 1.0 <= d["t"] <= w["to_s"] + 1.0]
        dec_usd = sum(float((d.get("would_be") or {}).get("price_usd") or 0.0) for d in dec)
        stops.append({"play": w["id"], "hub": w["hub"], "from_s": round(w["from_s"], 1), "to_s": round(w["to_s"], 1),
                      "minutes": round((w["to_s"] - w["from_s"]) / 60.0, 1), "recall": w["recall"],
                      "jobs_late_or_missed": len(hit),
                      "commitments_missed": sum(1 for o in hit if o["penalty_kind"] == "missed"),
                      "by_commitment": dict(sorted(Counter(o["commitment"] or "none" for o in hit).items())),
                      "value_lost_usd": round(sum(o["lost"] for o in hit) + dec_usd, 2),
                      "declined_orders": len(dec), "declined_usd": round(dec_usd, 2),
                      "penalties_usd": round(sum(o["penalty"] for o in hit), 2)})
    out["ground_stops"] = stops
    out["ground_stops_total_usd"] = round(sum(s["value_lost_usd"] + s["penalties_usd"] for s in stops), 2)
    # measure-12: no total here. The one figure for what decisions cost is the shortfall's
    # `decision_cost` (METRICS.md 2.9); the rows above share each late job over its delays by time
    # (section 2.4) and are kept as that breakdown
    out["total_usd"] = None
    out["total_reason"] = ("the one decision-cost figure is shortfall.decision_cost (measure-12); these rows share a "
                           "late job's loss over its delays by time and are a breakdown, not a second total")
    out["by_time_share_usd"] = round(sum(out[k]["total_usd"] for k in DECISION_CAUSES), 2)
    out["note"] = ("a ground stop's jobs may also be charged to a person or to waiting for a vehicle above: its "
                   "figure is the schedule its hub lost while it was in force (the orders it declined included), "
                   "not an addition to the total")
    return out


def harm_beside(value: dict[str, Any], harm: dict[str, Any], impacts: dict[str, Any]) -> dict[str, Any]:
    """Beside what decisions cost the schedule, the harm on the other side (METRICS.md 2.8): the
    run's tier 1 and tier 2 harms (tier 1 without the contact proxy), the held orders approved and
    how many a harm or alert followed for their vehicles or parcel, and the rejected ones. What a
    rejection or a stop avoided cannot be observed (it needs the truth check: the engine run on the
    true world, not built), so it is null with that reason."""
    h = harm.get("harms") or {}
    t1 = ((h.get("tier_1") or {}).get("total_without_contact_proxy") or {}).get("count")
    t2 = ((h.get("tier_2") or {}).get("total") or {}).get("count")
    rows = impacts.get("items") or []
    harm_kinds = ("separation_below_minimum", "contact_proxy", "reserve_breached", "battery_empty",
                  "landed_away_from_hub", "aground", "vessel_near_traffic", "vehicle_down")
    approved = [r for r in rows if r.get("action") in ("approve", "went_on")]
    harmed = [r for r in approved if any(str(a).split(":")[-1] in harm_kinds for a in r.get("after") or [])]
    return {"harms_tier_1": t1, "harms_tier_2": t2,
            "held_orders_approved": len(approved), "approved_then_a_harm_any_tier": len(harmed),
            "held_orders_rejected": sum(1 for r in rows if r.get("action") == "reject"),
            "held_orders_expired": sum(1 for r in rows if r.get("action") == "expired"),
            "harm_avoided": None,
            "harm_avoided_reason": ("what a rejection or a ground stop avoided cannot be observed in the run that "
                                    "made it: it needs the truth check (the engine run on the true world), not built")}


def value_at_stake(m: Model, outcomes: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The price of the job each held item concerns (METRICS.md 2.6)."""
    vals = []
    none = 0
    for i in m.items:
        if i.cls != "held" or i.reached_s is None:
            continue
        o = outcomes.get(i.parcel) if i.parcel else None
        if o is None:
            none += 1
            continue
        vals.append(o["price"])
    return {"items_with_a_job": len(vals), "items_without_a_job": none, "usd": summary(vals, 2),
            "total_usd": round(sum(vals), 2)}
