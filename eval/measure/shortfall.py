"""The shortfall from the schedule, by cause (METRICS.md section 2.9, `shortfall`).

Demand is fixed: the dispatcher generates orders at a set rate, as logistics runs to a schedule,
and nothing the person or the watch officer decides creates more. The ceiling is delivering all of
it, so decisions can only lose throughput or protect it. This splits the value not captured (the
value of the jobs due by the run's end less the value they earned, plus any penalty) into causes
that sum to the whole: each parcel that earned less than its price is charged, whole, to one
cause read from its own records (its waits and their codes, how each of its orders ended and who
decided, its failure), by a stated precedence where its history shows several, with an explicit
remainder for what nothing explains. How often the precedence decided is reported beside it.

Which record means which cause is data, not code: eval/measure/causes.toml."""

from __future__ import annotations

import fnmatch
import hashlib
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .model import GOING, Intent, Job, Model, ParcelRec

CAUSES_PATH = Path(__file__).with_name("causes.toml")
# the parcels listed one by one in the measures, the largest losses first
SHOWN_PARCELS = 300
# an order's end that charges its parcel (intent.state)
ENDS = ("expired", "rejected", "voided", "failed", "aborted")
SERVICE = ("service", "")


@dataclass
class Table:
    """causes.toml, read."""
    order: list[str]
    fallback: str
    remainder: str
    labels: dict[str, str]
    explain: dict[str, str]
    short: dict[str, str]
    min_wait_s: float
    min_share: float
    by_time: list[str]
    decision_attributable: list[str]
    start: tuple[str, str]
    codes: list[tuple[list[str], str, str]]
    endings: list[dict[str, Any]]
    failures: list[dict[str, Any]]
    events: list[dict[str, Any]]
    penalties: list[dict[str, Any]]
    version: Any
    sha256: str
    path: str

    def causes(self) -> list[str]:
        """Every cause in report order: the precedence, the fallback, any other (penalties), the
        remainder."""
        out = [*self.order, self.fallback]
        for c in self.labels:
            if c not in out and c != self.remainder:
                out.append(c)
        return [*out, self.remainder]

    def rank(self, cause: str) -> int:
        return self.order.index(cause) if cause in self.order else len(self.order) + (cause == self.remainder)


def load_table(path: Path | str | None = None) -> Table:
    """causes.toml (or `path`), checked: every cause it charges has a label."""
    p = Path(path) if path is not None else CAUSES_PATH
    raw_bytes = p.read_bytes()
    raw = tomllib.loads(raw_bytes.decode())
    labels = dict(raw.get("labels") or {})
    mat = raw.get("materiality") or {}
    start = raw.get("start") or {}
    t = Table(order=list(raw["order"]), fallback=str(raw["fallback"]), remainder=str(raw["remainder"]),
              labels=labels, explain=dict(raw.get("explain") or {}), short=dict(raw.get("short") or {}),
              min_wait_s=float(mat.get("min_wait_s", 60.0)), min_share=float(mat.get("min_share", 0.2)),
              by_time=list(mat.get("by_time") or ["conditions", "capacity"]),
              decision_attributable=list(raw.get("decision_attributable") or []),
              start=(str(start.get("cause", raw["remainder"])), str(start.get("detail", "waiting"))),
              codes=[(list(c["match"]), str(c["cause"]), str(c.get("detail") or c["cause"])) for c in raw.get("code") or []],
              endings=list(raw.get("ending") or []), failures=list(raw.get("failure") or []),
              events=list(raw.get("event") or []), penalties=list(raw.get("penalty") or []),
              version=raw.get("version"), sha256=hashlib.sha256(raw_bytes).hexdigest(), path=str(p))
    charged = ({t.fallback, t.remainder, t.start[0], *t.order} | {c for _, c, _ in t.codes}
               | {str(e["cause"]) for e in t.endings + t.failures + t.events + t.penalties})
    missing = sorted(c for c in charged - {"codes"} if c not in labels)
    if missing:
        raise ValueError(f"{p}: no label for cause(s) {missing}")
    if t.remainder in t.order or t.fallback in t.order:
        raise ValueError(f"{p}: the fallback and the remainder are not in `order`")
    return t


# ---- reading codes and ends ------------------------------------------------------------------------

def code_cause(t: Table, code: str) -> tuple[str, str] | None:
    c = str(code).upper()
    for pats, cause, detail in t.codes:
        if any(fnmatch.fnmatchcase(c, pat.upper()) for pat in pats):
            return cause, detail
    return None


def codes_cause(t: Table, codes: list[str]) -> tuple[str, str]:
    """The cause of a wait or a refusal on `codes`: the first of their causes in precedence order;
    the remainder when none of them is in the table, naming them."""
    got = [x for x in (code_cause(t, c) for c in codes) if x is not None]
    if got:
        return min(got, key=lambda x: t.rank(x[0]))
    if not codes:
        return t.remainder, "a wait with no code"
    return t.remainder, "codes causes.toml does not name: " + ", ".join(sorted(set(map(str, codes))))


def ending_cause(t: Table, it: Intent | None, to: str, reason: str, codes: list[str] | None = None) -> tuple[str, str]:
    """What the end of one of a parcel's orders (state `to`, its `reason`) charges it to."""
    r = (reason or "").lower()
    for e in t.endings:
        if e.get("to") != to:
            continue
        if "decided" in e and (it is None or it.decision != e["decided"]):
            continue
        if "reason" in e and not fnmatch.fnmatchcase(r, str(e["reason"]).lower()):
            continue
        if e["cause"] == "codes":
            cs = list(codes or [])
            if not cs and it is not None:
                cs = (it.recheck_failed or it.submit_failed) if to == "voided" else (it.submit_failed or it.recheck_failed)
            return codes_cause(t, cs)
        return str(e["cause"]), str(e.get("detail") or e["cause"])
    return t.remainder, f"an order that ended {to}: {reason[:80]}"


def failure_cause(t: Table, m: Model, p: ParcelRec) -> tuple[str, str]:
    """What failed a parcel: the end of the order its failure record names, else how it ended."""
    f = p.failure or {}
    ended = str(f.get("ended") or "").lower()
    codes = [str(c) for c in f.get("codes") or []]
    it = m.intents.get(f.get("intent")) if f.get("intent") is not None else None
    if it is not None and it.final == ended and ended != "kept":
        return ending_cause(t, it, ended, it.final_reason or "", codes)
    rule = next((x for x in t.failures if x.get("ended") == ended), None)
    if rule is None:
        return t.remainder, f"a failure causes.toml does not name ({ended or 'no record of how it ended'})"
    if rule["cause"] == "codes":
        return codes_cause(t, codes)
    return str(rule["cause"]), str(rule.get("detail") or rule["cause"])


# ---- one parcel's history ----------------------------------------------------------------------------

@dataclass
class History:
    spans: list[tuple[float, float, str, str]]      # (from, to, cause, detail), service left out
    events: list[tuple[float, str, str]]            # (t, cause, detail): an order's end, a failure, a log event
    waiting_s: float                                # its time not in service


def history(t: Table, m: Model, job: Job, p: ParcelRec | None, end_s: float) -> History:
    """A parcel's life, from its order to its delivery, failure or the run's end, cut into spans by
    what it waited on (the same cuts as METRICS.md 2.4's, charged by causes.toml), and the moments
    that charge it."""
    start = job.ordered_s
    stop = end_s
    if p is not None:
        if p.delivered_s is not None:
            stop = min(stop, p.delivered_s)
        elif p.failed_s is not None:
            stop = min(stop, p.failed_s)
    marks: list[tuple[float, int, str, tuple[str, str]]] = []   # (t, seq, kind, (cause, detail))
    events: list[tuple[float, str, str]] = []
    if p is not None:
        for e in p.events:
            d = e.get("data") or {}
            if e["kind"] == "wait":
                marks.append((e["t"], e.get("seq", 0), "state", codes_cause(t, [str(c) for c in d.get("codes") or []])))
            elif e["kind"] == "look" and d.get("kept"):
                marks.append((e["t"], e.get("seq", 0), "state", codes_cause(t, [str(c) for c in d.get("codes") or []]
                                                                             or ["DROP_NOT_CLEAR"])))
            elif e["kind"] == "parcel" and e["state"] == "loaded":
                marks.append((e["t"], e.get("seq", 0), "state", SERVICE))
            elif e["kind"] == "parcel" and e["state"] == "ready" and d.get("retry_s") is not None:
                marks.append((e["t"], e.get("seq", 0), "retry", SERVICE))
        for iid in p.intents:
            it = m.intents.get(iid)
            if it is None:
                continue
            for (ts, _transition, to, reason, seq) in it.states:
                if to == "pending_approval":
                    marks.append((ts, seq, "state", ("person", "held for an answer")))
                elif to in GOING or (to == "done" and it.kind == "pickup"):
                    marks.append((ts, seq, "state", SERVICE))
                elif to in ENDS:
                    c = ending_cause(t, it, to, reason)
                    marks.append((ts, seq, "after", c))
                    if start <= ts <= stop:
                        events.append((ts, *c))
        if p.failed_s is not None and p.delivered_s is None:
            events.append((p.failed_s, *failure_cause(t, m, p)))
    marks.sort(key=lambda x: (x[0], x[1]))
    spans: list[tuple[float, float, str, str]] = []
    state: tuple[str, str] = t.start
    last_after: tuple[str, str] | None = None
    t_prev = start
    for ts, _, kind, c in marks:
        ts = max(ts, start)
        if ts >= stop:
            break
        if ts > t_prev and state != SERVICE:
            spans.append((t_prev, ts, *state))
        t_prev = max(t_prev, ts)
        if kind == "after":
            last_after = c
            state = c
        elif kind == "retry":
            state = last_after or t.start
        else:
            state = c
    if stop > t_prev and state != SERVICE:
        spans.append((t_prev, stop, *state))
    return History(spans=spans, events=events, waiting_s=sum(b - a for a, b, _, _ in spans))


def _times(h: History) -> dict[str, float]:
    out: dict[str, float] = defaultdict(float)
    for a, b, c, _ in h.spans:
        out[c] += b - a
    return out


def _material(t: Table, h: History, cause: str, secs: float) -> bool:
    return secs >= t.min_wait_s and secs >= t.min_share * h.waiting_s


def present(t: Table, h: History, extra: list[tuple[float, str, str]] = ()) -> dict[str, list[str]]:
    """The causes a parcel's history shows, each with what it was (its details, most time first):
    a material wait (causes.toml [materiality]), and every moment that charges it, except one of a
    cause counted by its time alone (`by_time`: a refusal for the wind, a hold for the hub's
    sequencing count by the time they cost)."""
    secs = _times(h)
    by_detail: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for a, b, c, d in h.spans:
        by_detail[c][d] += b - a
    out: dict[str, list[str]] = {}
    for c, s in secs.items():
        if _material(t, h, c, s):
            out[c] = [d for d, _ in sorted(by_detail[c].items(), key=lambda x: -x[1])]
    for _, c, d in [*h.events, *extra]:
        if c in t.by_time:
            continue
        out.setdefault(c, [])
        if d not in out[c]:
            out[c].append(d)
    return out


# ---- moments from the rest of the log (a lost vehicle, an injected fault) ----------------------------

def _field(rec: dict[str, Any], key: str) -> Any:
    """A record's field, or its `data`'s (a `delivery.event` keeps what it says there)."""
    v = rec.get(key)
    if v is None and isinstance(rec.get("data"), dict):
        v = rec["data"].get(key)
    return v


def _ms(rec: dict[str, Any], key: str, t0: int) -> float | None:
    v = _field(rec, key) if key != "t" else rec.get(key)
    return (float(v) - t0) / 1000.0 if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def _wanted(rec: dict[str, Any], where: dict[str, Any]) -> bool:
    """Whether a record has every field `where` asks for (a value or a list of values; "*": any),
    read from its `data` first (a `delivery.event`'s own `type` is its record type's)."""
    data = rec.get("data") if isinstance(rec.get("data"), dict) else {}
    for k, want in (where or {}).items():
        v = data[k] if k in data else rec.get(k)
        wants = want if isinstance(want, list) else [want]
        if v is None or ("*" not in wants and str(v) not in {str(w) for w in wants}):
            return False
    return True


def _names(rec: dict[str, Any], fields: list[str]) -> set[str]:
    out: set[str] = set()
    for f in fields:
        v = rec.get(f)
        if v is None and isinstance(rec.get("data"), dict):
            v = rec["data"].get(f)
        if isinstance(v, (list, tuple, set)):
            out |= {str(x) for x in v}
        elif v is not None:
            out.add(str(v))
    return out


def log_events(t: Table, records: list[dict[str, Any]], t0: int) -> list[dict[str, Any]]:
    """The [[event]] records of the log: when, what they touched, the cause and detail."""
    out = []
    if not t.events:
        return out
    for spec in t.events:
        for r in records:
            if r.get("type") != spec["type"] or ("kind" in spec and r.get("kind") != spec["kind"]):
                continue
            if not _wanted(r, spec.get("where") or {}):
                continue
            ts = _ms(r, "t", t0)
            if ts is None:
                continue
            end = next((x for x in (_ms(r, f, t0) for f in spec.get("end_fields") or []) if x is not None), None)
            if end is None:
                dur = next((float(_field(r, f)) for f in spec.get("duration_fields") or []
                            if isinstance(_field(r, f), (int, float))), None)
                end = ts + dur if dur is not None else ts
            # what follows from it a while after it ends (a failsafe's return, an order that fails)
            end += float(spec.get("after_s") or 0.0)
            detail = str(_field(r, spec["detail_field"]) or spec.get("detail") or spec["cause"]) if spec.get("detail_field") \
                else str(spec.get("detail") or spec["cause"])
            out.append({"t": ts, "end": end, "cause": str(spec["cause"]), "detail": detail,
                        "uids": _names(r, spec.get("uid_fields") or []),
                        "parcels": _names(r, spec.get("parcel_fields") or []),
                        "hubs": _names(r, spec.get("hub_fields") or []), "aboard": bool(spec.get("aboard"))})
    return out


def _aboard(p: ParcelRec, uid: str, ts: float) -> bool:
    """Whether the parcel was aboard vehicle `uid` at `ts`. A failure leaves it where it was: a
    parcel failed with its vehicle (lost aboard one that came down) is still aboard it."""
    on = False
    for e in p.events:
        if e["t"] > ts:
            break
        if e["kind"] == "parcel" and e.get("uid") == uid and e["state"] != "failed":
            on = e["state"] == "loaded"
    return on


def touched_by(t: Table, evs: list[dict[str, Any]], job: Job, p: ParcelRec | None, h: History) -> list[tuple[float, str, str]]:
    """The log events that touched this parcel: on a vehicle, hub or parcel the event names (or the
    whole fleet when it names none), at a moment of its history that charges it (a material span
    overlapping the event, or one of its own moments inside it)."""
    if p is None:
        return []
    secs = _times(h)
    out = []
    for ev in evs:
        scoped = ev["uids"] or ev["parcels"] or ev["hubs"]
        if scoped and not (ev["uids"] & p.vehicles or job.parcel in ev["parcels"] or (job.frm and job.frm in ev["hubs"])):
            continue
        if ev["aboard"] and not any(_aboard(p, u, ev["t"]) for u in ev["uids"]):
            continue
        a, b = ev["t"], ev["end"]
        hit = any(x <= b + 1e-6 and y >= a - 1e-6 and _material(t, h, c, secs[c]) for x, y, c, _ in h.spans)
        hit = hit or any(a - 1e-6 <= ts <= b + 1e-6 for ts, _, _ in h.events) or (ev["aboard"] and p.failed_s is not None)
        if hit:
            out.append((a, ev["cause"], ev["detail"]))
    return out


# ---- the run -------------------------------------------------------------------------------------------

def charge(t: Table, state: str, failed_by: tuple[str, str] | None, causes: dict[str, list[str]],
           has_history: bool) -> tuple[str, str]:
    """The one cause a parcel's loss is charged to: what failed it (unless that is unexplained and
    its history shows a cause); else the first cause its history shows, in precedence order; else
    the fallback (late in service, or on its way at the end); else, with no history, the remainder."""
    if failed_by is not None and failed_by[0] != t.remainder:
        return failed_by
    shown = [c for c in t.order if c in causes]
    if shown:
        return shown[0], (causes[shown[0]] or [t.labels.get(shown[0], shown[0])])[0]
    # a cause outside the precedence (an event's own), then the remainder's own evidence
    other = sorted((c for c in causes if c not in t.order), key=t.rank)
    if other:
        return other[0], (causes[other[0]] or [other[0]])[0]
    if failed_by is not None:
        return failed_by
    if not has_history:
        return t.remainder, "no history in the log"
    return t.fallback, "on its way at the end" if state == "open_past_due" else "travel outlasted its due time"


def compute_shortfall(m: Model, outcomes: dict[str, dict[str, Any]], records: list[dict[str, Any]] | None = None,
                      table: Table | None = None) -> dict[str, Any]:
    """The `shortfall` section: the schedule (the value of the jobs due by the end, plus penalties), what
    was earned, and the rest by cause, each parcel charged whole to one."""
    try:
        t = table or load_table()
    except (OSError, ValueError, KeyError, tomllib.TOMLDecodeError) as e:
        return {"available": False, "reason": f"causes.toml: {type(e).__name__}: {e}"}
    if not m.jobs:
        return {"available": False, "reason": "the log has no `job` events: no schedule to measure against"}
    hours = m.end_s / 3600.0 if m.end_s > 0 else None
    evs = log_events(t, records or [], m.t0_ms or 0)
    causes = t.causes()
    usd: dict[str, float] = defaultdict(float)
    n: dict[str, int] = defaultdict(int)
    sole: dict[str, float] = defaultdict(float)
    shown_usd: dict[str, float] = defaultdict(float)
    shown_n: dict[str, int] = defaultdict(int)
    detail_usd: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    by_mode: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    contested = {"parcels": 0, "usd": 0.0, "over": defaultdict(lambda: {"parcels": 0, "usd": 0.0})}
    decided_by: dict[str, float] = defaultdict(float)
    parcels: list[dict[str, Any]] = []
    offered = earned = 0.0
    # beyond the schedule: parcels due after the run's end that were delivered (ahead of it) or
    # failed (lost before they were due), each charged as the others are but kept apart
    ahead = {"parcels": 0, "usd": 0.0}
    failed_early: dict[str, Any] = {"parcels": 0, "usd": 0.0, "penalties_usd": 0.0, "by_cause": defaultdict(float)}
    pen_total = 0.0
    pen_by_parcel_cause: dict[str, float] = defaultdict(float)
    for job in m.jobs.values():
        o = outcomes.get(job.parcel)
        if o is None:
            continue
        # the schedule is fixed by demand: every job due by the run's end, whatever became of it
        # (section 2.2's offered set adds those delivered or failed before they were due, which
        # varies with how fast an arm worked)
        in_schedule = job.due_s <= m.end_s
        if in_schedule:
            offered += o["price"]
            earned += o["earned"]
            by_mode[o["mode"]]["offered"] += o["price"]
            by_mode[o["mode"]]["earned"] += o["earned"]
        elif o["state"] in ("on_time", "late"):
            ahead["parcels"] += 1
            ahead["usd"] += o["earned"]
            continue
        elif o["state"] != "failed":
            continue
        lost = o["price"] - o["earned"]
        pen, pen_kind = _own_penalty(t, o)
        if lost <= 1e-9 and pen <= 1e-9:
            continue
        p = m.parcels.get(job.parcel)
        h = history(t, m, job, p, m.end_s)
        extra = touched_by(t, evs, job, p, h)
        cs = present(t, h, extra)
        failed_by = failure_cause(t, m, p) if (o["state"] == "failed" and p is not None) else None
        if failed_by is not None:
            cs.setdefault(failed_by[0], [])
            if failed_by[1] not in cs[failed_by[0]]:
                cs[failed_by[0]].insert(0, failed_by[1])
        # a log event's cause (an injected fault) that `order` ranks above what failed the parcel
        # takes it: the fault is why that try failed
        first = failed_by
        if first is not None and any(t.rank(c) < t.rank(first[0]) for _, c, _ in extra):
            first = None
        cause, detail = charge(t, o["state"], first, cs, p is not None)
        if not in_schedule:
            failed_early["parcels"] += 1
            failed_early["usd"] += lost
            failed_early["penalties_usd"] += pen
            failed_early["by_cause"][cause] += lost
            continue
        if pen > 1e-9:
            # a commitment's charge: its own cause, and kept under the cause its parcel was charged to
            pc = str(_outcome_penalty_spec(t)["cause"])
            usd[pc] += pen
            n[pc] += 1
            detail_usd[pc][pen_kind] += pen
            pen_by_parcel_cause[cause] += pen
            pen_total += pen
            by_mode[o["mode"]][pc] += pen
        if lost <= 1e-9:
            continue
        usd[cause] += lost
        n[cause] += 1
        detail_usd[cause][detail] += lost
        by_mode[o["mode"]][cause] += lost
        for c in cs:
            shown_usd[c] += lost
            shown_n[c] += 1
        if set(cs) == {cause}:
            sole[cause] += lost
        others = [c for c in cs if c != cause]
        if others:
            contested["parcels"] += 1
            contested["usd"] += lost
            for c in others:
                k = f"{cause} over {c}"
                contested["over"][k]["parcels"] += 1
                contested["over"][k]["usd"] += lost
        if cause == "decision" and p is not None:
            decided_by[_decider(m, p)] += lost
        parcels.append({"parcel": job.parcel, "state": o["state"], "lost": round(lost, 2),
                        **({"penalty": round(pen, 2), "penalty_kind": pen_kind} if pen > 1e-9 else {}), "cause": cause,
                        "detail": detail, "present": {c: ds[:3] for c, ds in cs.items()},
                        "waiting_s": round(h.waiting_s, 1)})
    for pen in t.penalties:
        if pen.get("source") == "outcome":
            continue
        for r in records or []:
            if r.get("type") != pen["type"] or ("kind" in pen and r.get("kind") != pen["kind"]):
                continue
            amt = r.get(pen["amount_field"])
            if amt is None and isinstance(r.get("data"), dict):
                amt = r["data"].get(pen["amount_field"])
            if not isinstance(amt, (int, float)) or isinstance(amt, bool) or amt <= 0:
                continue
            c = str(pen["cause"])
            usd[c] += float(amt)
            n[c] += 1
            pen_total += float(amt)
            detail_usd[c][str(r.get(pen.get("detail_field", "")) or pen.get("detail") or c)] += float(amt)
    schedule = offered + pen_total
    total = (offered - earned) + pen_total
    out_causes = {}
    for c in causes:
        out_causes[c] = {
            "label": t.labels.get(c, c), "usd": round(usd.get(c, 0.0), 2), "parcels": n.get(c, 0),
            "share_of_schedule": round(usd.get(c, 0.0) / schedule, 4) if schedule > 0 else None,
            "usd_per_hour": round(usd.get(c, 0.0) / hours, 2) if hours else None,
            "sole_usd": round(sole.get(c, 0.0), 2),
            "present_usd": round(shown_usd.get(c, 0.0), 2), "present_parcels": shown_n.get(c, 0),
            "by_detail": {d: round(v, 2) for d, v in sorted(detail_usd[c].items(), key=lambda x: -x[1])},
        }
    attributed = sum(usd.values())
    parcels.sort(key=lambda x: -x["lost"])
    return {
        "available": True,
        "table": {"path": "eval/measure/causes.toml", "version": t.version, "sha256": t.sha256},
        "order": t.order, "fallback": t.fallback, "remainder": t.remainder, "causes_in_order": causes,
        "labels": {c: t.labels.get(c, c) for c in causes}, "explain": {c: t.explain.get(c, "") for c in causes},
        "short": {c: t.short.get(c) or t.labels.get(c, c) for c in causes},
        "materiality": {"min_wait_s": t.min_wait_s, "min_share": t.min_share, "by_time": t.by_time},
        "schedule_usd": round(schedule, 2), "value_due_usd": round(offered, 2),
        "value_earned_of_due_usd": round(earned, 2), "penalties_usd": round(pen_total, 2),
        "shortfall_usd": round(total, 2), "shortfall_share": round(total / schedule, 4) if schedule > 0 else None,
        "captured_share": round(earned / schedule, 4) if schedule > 0 else None,
        "shortfall_usd_per_hour": round(total / hours, 2) if hours else None,
        "schedule_usd_per_hour": round(schedule / hours, 2) if hours else None,
        "by_cause": out_causes,
        "beyond_schedule": {
            "delivered_ahead": {"parcels": ahead["parcels"], "usd": round(ahead["usd"], 2)},
            "failed_before_due": {"parcels": failed_early["parcels"], "usd": round(failed_early["usd"], 2),
                                  "penalties_usd": round(failed_early["penalties_usd"], 2),
                                  "by_cause": {c: round(v, 2) for c, v in sorted(failed_early["by_cause"].items(),
                                                                                key=lambda x: -x[1])}}},
        "remainder_usd": round(usd.get(t.remainder, 0.0), 2),
        # the penalties (METRICS.md section 2.7) by the cause each one's parcel was charged to
        "penalties_by_parcel_cause_usd": {c: round(v, 2) for c, v in sorted(pen_by_parcel_cause.items(),
                                                                            key=lambda x: -x[1])},
        # the part oversight decides (the table's `decision_attributable`): what the officer can protect
        "decision_attributable": {
            "causes": t.decision_attributable,
            "usd": round(sum(usd.get(c, 0.0) for c in t.decision_attributable), 2),
            "share_of_schedule": (round(sum(usd.get(c, 0.0) for c in t.decision_attributable) / schedule, 4)
                                  if schedule > 0 else None),
            "present_usd": round(sum(shown_usd.get(c, 0.0) for c in t.decision_attributable), 2),
            # the penalties on those parcels, which the penalty cause holds (not added above)
            "penalties_usd": round(sum(pen_by_parcel_cause.get(c, 0.0) for c in t.decision_attributable), 2)},
        "check": {"causes_sum_usd": round(attributed, 2), "shortfall_usd": round(total, 2),
                  "difference_usd": round(attributed - total, 4)},
        "contested": {"parcels": contested["parcels"], "usd": round(contested["usd"], 2),
                      "of_parcels_lost": len(parcels),
                      "over": {k: {"parcels": v["parcels"], "usd": round(v["usd"], 2)}
                               for k, v in sorted(contested["over"].items(), key=lambda x: -x[1]["usd"])}},
        "decisions": {"by_who_usd": {k: round(v, 2) for k, v in sorted(decided_by.items(), key=lambda x: -x[1])},
                      "harm_avoided": None,
                      "harm_avoided_reason": ("not computed: what an order not sent would have met needs the "
                                              "truth check (the engine run on the true positions and weather), "
                                              "not built (section 2.6)")},
        "by_mode": {k: {kk: round(vv, 2) for kk, vv in v.items()} for k, v in sorted(by_mode.items())},
        "parcels": parcels[:SHOWN_PARCELS],
        "parcels_listed": min(len(parcels), SHOWN_PARCELS), "parcels_lost": len(parcels),
        # every parcel's cause, for the per-parcel table (core.py takes it out of the section)
        "_cause_by_parcel": {x["parcel"]: x["cause"] for x in parcels},
    }


def _outcome_penalty_spec(t: Table) -> dict[str, Any]:
    return next((x for x in t.penalties if x.get("source") == "outcome"), {"cause": t.remainder})


def _own_penalty(t: Table, o: dict[str, Any]) -> tuple[float, str]:
    """A job's own penalty and what kind, read as the table's `source = "outcome"` rule says (none:
    0, as for a run from before commitments)."""
    spec = next((x for x in t.penalties if x.get("source") == "outcome"), None)
    if spec is None:
        return 0.0, ""
    amt = o.get(spec.get("amount_field", "penalty"))
    if not isinstance(amt, (int, float)) or isinstance(amt, bool) or amt <= 0:
        return 0.0, ""
    kind = str(o.get(spec.get("kind_field", "penalty_kind")) or "")
    return float(amt), str((spec.get("details") or {}).get(kind) or kind or spec["cause"])


def _decider(m: Model, p: ParcelRec) -> str:
    """Who decided not to send the parcel's order (its latest such end): the person by their id,
    the watch officer, a play."""
    who = "unknown"
    for iid in p.intents:
        it = m.intents.get(iid)
        if it is None or it.final not in ("rejected", "voided"):
            continue
        r = (it.final_reason or "").lower()
        if it.decision == "reject":
            who = f"the person ({it.decided_by})" if it.decided_by else "the person"
        elif "turned down by the watch officer" in r:
            who = "the watch officer"
        elif "play " in r and " by " in r:
            who = "a play"
    return who


def rows(t: Table | None = None) -> list[tuple[str, str, str]]:
    """(key, label, cause) for each cause, in report order: compare's rows (section 6)."""
    try:
        t = t or load_table()
    except (OSError, ValueError, KeyError, tomllib.TOMLDecodeError):
        return []
    return [(f"shortfall_{c}_usd_per_hour", f"lost to {t.labels.get(c, c)}, $ per run-hour", c) for c in t.causes()]


__all__ = ["compute_shortfall", "load_table", "Table", "rows", "codes_cause", "ending_cause", "history", "present",
           "charge", "CAUSES_PATH"]
