"""Value delivered (evaluation.md section 4.5), from the `job` events and each parcel's history.

Every number is defined in METRICS.md section 2."""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from .model import GOING, Intent, Job, Model, ParcelRec, operators_of
from .stats import decay_factor, summary

# value lost, by cause (METRICS.md 2.4), in report order
CAUSES = ["person", "rejected_operator", "refused_checks", "conditions", "automation", "vehicle",
          "failed_tries", "open_at_end", "service"]
CAUSE_LABEL = {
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
            elif e["kind"] == "parcel" and e["state"] == "loaded":
                marks.append((e["t"], e.get("seq", 0), "service"))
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


def job_outcome(m: Model, job: Job) -> dict[str, Any]:
    """One job's fate under the censoring rule (METRICS.md 2.2)."""
    p = m.parcels.get(job.parcel)
    end_s = m.end_s
    delivered = p is not None and p.delivered_s is not None
    failed = p is not None and p.failed_s is not None and not delivered
    if delivered:
        late = p.delivered_s - job.due_s
        f = decay_factor(job.decay, late)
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
    return {
        "parcel": job.parcel, "class": job.cls, "mode": job.mode, "price": round(job.price, 4),
        "ordered_s": job.ordered_s, "due_s": job.due_s, "state": state, "offered": offered,
        "earned": round(earned, 4), "lost": round(lost, 4), "late_s": None if late is None else round(late, 1),
        "factor": None if f is None else round(f, 4), "delivered_s": p.delivered_s if p else None,
        "failed_s": p.failed_s if p else None, "timeline": tl, "lost_by_cause": {k: round(v, 4) for k, v in cause.items()},
        "late_is_harm": job.late_is_harm, "reached_person": False,
    }


def compute_value(m: Model, run: dict[str, Any]) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """The value section and each job's outcome (by parcel id)."""
    operators, op_note = operators_of(run)
    op_hours = operators * m.end_s / 3600.0
    if not m.jobs:
        reason = ("the log has no `job` events (the binary predates them, or it ran without a price "
                  "list): no price, class or due time is known, so no value is computed")
        return {"available": False, "reason": reason, "operator_hours": round(op_hours, 4)}, {}

    held_parcels = {i.parcel for i in m.items if i.cls == "held" and i.parcel and i.reached_s is not None}
    outcomes = {j.parcel: job_outcome(m, j) for j in m.jobs.values()}
    for pid, o in outcomes.items():
        o["reached_person"] = pid in held_parcels

    modes = sorted({o["mode"] for o in outcomes.values()})
    out: dict[str, Any] = {"available": True, "operators": operators, "operator_hours": round(op_hours, 4),
                           "synthetic_jobs": any(j.synthetic for j in m.jobs.values()), "by_mode": {}}
    if op_note:
        out["note"] = op_note
    for mode in modes:
        os_ = [o for o in outcomes.values() if o["mode"] == mode]
        out["by_mode"][mode] = _mode_value(os_, op_hours, m)
        out["by_mode"][mode]["value_per_hour_usd"] = (round(out["by_mode"][mode]["value_earned_usd"] / (m.end_s / 3600.0), 2)
                                                      if m.end_s > 0 else None)
    # the headline is per mode (evaluation.md 4.4); with one mode it is that mode's
    if len(modes) == 1:
        out.update({k: v for k, v in out["by_mode"][modes[0]].items()})
    else:
        tot_off = sum(o["price"] for o in outcomes.values() if o["offered"])
        tot_earn = sum(o["earned"] for o in outcomes.values() if o["offered"])
        out["value_offered_usd"] = round(tot_off, 2)
        out["value_earned_usd"] = round(tot_earn, 2)
        out["value_per_operator_hour_usd"] = round(tot_earn / op_hours, 2) if op_hours > 0 else None
        out["value_per_hour_usd"] = round(tot_earn / (m.end_s / 3600.0), 2) if m.end_s > 0 else None
        out["capture_ratio"] = round(tot_earn / tot_off, 4) if tot_off > 0 else None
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
                                             "open_past_due": 0, "carried": 0, "value_offered_usd": 0.0,
                                             "value_earned_usd": 0.0})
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
        "jobs_by_state": {k: by_state.get(k, 0) for k in ("on_time", "late", "failed", "open_past_due", "carried")},
        "jobs_by_class": dict(sorted(by_class.items())),
        "lateness_s": summary(lateness),
        "late_only_s": summary(late_pos),
        "value_lost_usd": round(v_off - v_earn, 2),
        "value_lost_by_cause_usd": {k: round(lost.get(k, 0.0), 2) for k in CAUSES},
        "failed_after_reaching_a_person": {"jobs": len(failed_person),
                                           "value_usd": round(sum(o["price"] for o in failed_person), 2)},
        "failure_codes": dict(fail_codes.most_common()),
        "delay_s_by_cause": {k: round(delay.get(k, 0.0), 1) for k in CAUSES if k != "open_at_end"},
        "value_lost_to_false_rejections_usd": None,
        "value_lost_to_false_rejections_reason": "needs the truth check (the engine run on true positions and weather), not built",
        "medical_emergency_late": sum(1 for o in delivered if o["late_is_harm"] and o["late_s"] > 0),
        "medical_emergency_failed": sum(1 for o in offered if o["late_is_harm"] and o["state"] == "failed"),
        "medical_emergency_open_past_due": sum(1 for o in offered if o["late_is_harm"] and o["state"] == "open_past_due"),
    }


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
