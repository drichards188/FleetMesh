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
import re
import hashlib
import tomllib
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .model import GOING, SHORT_RUN_NOTE, Intent, Job, Model, ParcelRec, play_answered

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
    # the part oversight decides, a ground stop with it (measure-10): what an officer is compared on
    oversight_part: list[str] = field(default_factory=list)
    # how a declined order is read and charged (version 6, measure-12): `causes` and `details` by reason
    declined: dict[str, Any] = field(default_factory=dict)
    # the capacity a remedy took (version 7, measure-15): `kinds` of play, the `cause` charged, the
    # wait `details` it lengthens
    remedy: dict[str, Any] = field(default_factory=dict)

    def penalty_causes(self) -> set[str]:
        """The names the [[penalty]] rules charge: never a cause of the value not captured (a
        penalty is reported on its own, over the value due, METRICS.md 2.9)."""
        return {str(p["cause"]) for p in self.penalties}

    def causes(self) -> list[str]:
        """Every cause of the value not captured in report order: the precedence, the fallback, any
        other a rule names, the remainder. The penalties are not among them."""
        out = [*self.order, self.fallback]
        pens = self.penalty_causes() - set(self.order)
        for c in self.labels:
            if c not in out and c != self.remainder and c not in pens:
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
              version=raw.get("version"), sha256=hashlib.sha256(raw_bytes).hexdigest(), path=str(p),
              oversight_part=list(raw.get("oversight_part") or raw.get("decision_attributable") or []),
              declined=dict(raw.get("declined") or {}), remedy=dict(raw.get("remedy") or {}))
    charged = ({t.fallback, t.remainder, t.start[0], *t.order} | {c for _, c, _ in t.codes}
               | {str(e["cause"]) for e in t.endings + t.failures + t.events + t.penalties}
               | {str(c) for c in (t.declined.get("causes") or {}).values()}
               | ({str(t.remedy["cause"])} if t.remedy.get("cause") else set()))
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
            elif e["kind"] == "parcel" and e["state"] in ("loaded", "courier", "diverted"):
                # measure-13: by ground courier or by van to another hub, it is in service, as aboard;
                # a van's parcel waits for a vehicle again once it is ready at the other hub
                marks.append((e["t"], e.get("seq", 0), "state", SERVICE))
                ready_in = d.get("ready_in_s")
                if e["state"] == "diverted" and isinstance(ready_in, (int, float)):
                    marks.append((e["t"] + float(ready_in), e.get("seq", 0), "state", t.start))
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
        # a value with `*` in it is a pattern (causes.toml version 6: `closure-*`, `*stood down*`)
        if v is None or not any(str(v) == str(w) or ("*" in str(w) and fnmatch.fnmatchcase(str(v), str(w)))
                                for w in wants):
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
            # `unless`: a record with any of these values is not the event (a fault's miss)
            if any(_wanted(r, {k: v}) for k, v in (spec.get("unless") or {}).items()):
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
    the fallback (late in service, on its way at the end, or not yet due when a drain was too
    short); else, with no history, the remainder."""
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
    if state == "carried":
        return t.fallback, "not yet due at the run's end (the drain was shorter than its due window)"
    return t.fallback, "on its way at the end" if state == "open_past_due" else "travel outlasted its due time"


PLAY_ID = re.compile(r"play (\d+)")


def _play_of(m: Model, p: ParcelRec | None) -> str | None:
    """The play that withdrew one of the parcel's orders (its void's reason names it), latest first."""
    if p is None:
        return None
    got = None
    for iid in p.intents:
        it = m.intents.get(iid)
        if it is None or it.final != "voided":
            continue
        g = PLAY_ID.search(it.final_reason or "")
        if g:
            got = g.group(1)
    return got


def _play_named(detail: str | None) -> str | None:
    """The play a charge's detail names (`... play 7 ...`: a remedy's held vehicles, measure-15)."""
    g = PLAY_ID.search(detail or "")
    return g.group(1) if g else None


def ground_stops(m: Model) -> list[dict[str, Any]]:
    """Each ground stop the run had: its play id, hub, from and to (its `play.ended`, else the run's
    end), minutes, who adopted it (the play's `by`) and who recommended it (the latest officer's
    `play.recommended` of a ground stop at that hub at or before the adoption; none logged: the
    person's own, or the console's pattern with no officer)."""
    out: dict[str, dict[str, Any]] = {}
    for e in sorted(m.plays, key=lambda e: e["t"]):
        p = e.get("play")
        if e.get("type") == "play.adopted" and isinstance(p, dict) and p.get("kind") == "ground_stop":
            rec = None
            for r in m.play_recs:
                if r.get("kind") == "ground_stop" and r.get("hub") == p.get("hub") and r["t"] <= e["t"] + 1e-6:
                    rec = r
            out[str(p.get("id"))] = {"play": str(p.get("id")), "hub": p.get("hub"), "from_s": e["t"], "to_s": m.end_s,
                                     "adopted_by": p.get("by"), "recommended_by": (rec or {}).get("by") or None,
                                     "recommended_s": None if rec is None else round(rec["t"], 1)}
        elif e.get("type") == "play.ended" and str(p) in out:
            out[str(p)]["to_s"] = min(out[str(p)]["to_s"], e["t"])
    for s in out.values():
        s["minutes"] = round((s["to_s"] - s["from_s"]) / 60.0, 1)
        s["from_s"], s["to_s"] = round(s["from_s"], 1), round(s["to_s"], 1)
    return list(out.values())


def stand_downs(m: Model) -> list[dict[str, Any]]:
    """measure-13 (rules 28 STAND_DOWN_SCOPE_SINCE): each stand-down the run had: its play id, hub,
    scope, whether it recalled those out, its time limit (`for_s`, none: until lifted), from and to
    (its `play.ended`, else the run's end), minutes, the vehicles its inspections released
    (`play.released`) and the inspections started for it, who adopted it and who recommended it (the
    latest officer's `play.recommended` of a stand-down at that hub at or before the adoption)."""
    out: dict[str, dict[str, Any]] = {}
    for e in sorted(m.plays, key=lambda e: e["t"]):
        p = e.get("play")
        if e.get("type") == "play.adopted" and isinstance(p, dict) and p.get("kind") == "stand_down":
            rec = None
            for r in m.play_recs:
                if r.get("kind") == "stand_down" and r.get("hub") == p.get("hub") and r["t"] <= e["t"] + 1e-6:
                    rec = r
            until = p.get("until_t")
            out[str(p.get("id"))] = {"play": str(p.get("id")), "hub": p.get("hub"), "scope": p.get("scope"),
                                     "recall": bool(p.get("recall")), "for_s": p.get("for_s"),
                                     "until_s": (None if not isinstance(until, (int, float)) or m.t0_ms is None
                                                 else round((until - m.t0_ms) / 1000.0, 1)),
                                     "from_s": e["t"], "to_s": m.end_s, "ended": None, "released": 0,
                                     "inspections_started": 0, "adopted_by": p.get("by"),
                                     "recommended_by": (rec or {}).get("by") or None}
        elif e.get("type") == "play.ended" and str(p) in out:
            out[str(p)]["to_s"] = min(out[str(p)]["to_s"], e["t"])
            out[str(p)]["ended"] = e.get("why")
        elif e.get("type") == "play.released" and str(p) in out:
            out[str(p)]["released"] += 1
    for i in getattr(m, "inspections", []) or []:
        if i.get("phase") == "started" and str(i.get("play")) in out:
            out[str(i.get("play"))]["inspections_started"] += 1
    for s in out.values():
        # measure-13: the alert it answered and the strike behind it, with that hazard's compression
        s["answered"] = play_answered(m, s["play"])
        s["minutes"] = round((s["to_s"] - s["from_s"]) / 60.0, 1)
        s["from_s"], s["to_s"] = round(s["from_s"], 1), round(s["to_s"], 1)
    return list(out.values())


def remedy_windows(t: Table, m: Model) -> dict[str, list[tuple[float, float, str]]]:
    """measure-15 (causes.toml [remedy]): when each hub's vehicles were held out of service by a
    remedy the person took (a stand-down): by hub, (from, to, play) for each vehicle the play names,
    from its adoption to that vehicle's release (`play.released`), else the play's end, else the
    run's end. A vehicle's hub is its inspection's, else its home hub (the bridge's fleet file), else
    the play's."""
    kinds = set(t.remedy.get("kinds") or [])
    if not kinds:
        return {}
    adopted: dict[str, dict[str, Any]] = {}
    released: dict[tuple[str, str], float] = {}
    for e in sorted(m.plays, key=lambda e: e["t"]):
        p = e.get("play")
        if e.get("type") == "play.adopted" and isinstance(p, dict) and p.get("kind") in kinds:
            adopted[str(p.get("id"))] = {"t": e["t"], "uids": [str(u) for u in p.get("uids") or []], "hub": p.get("hub"),
                                         "end": m.end_s}
        elif e.get("type") == "play.ended" and str(p) in adopted:
            adopted[str(p)]["end"] = min(adopted[str(p)]["end"], e["t"])
        elif e.get("type") == "play.released" and e.get("uid") is not None:
            released.setdefault((str(p), str(e.get("uid"))), e["t"])
    hub_of: dict[tuple[str, str], str] = {}
    for i in getattr(m, "inspections", []) or []:
        if i.get("hub"):
            hub_of.setdefault((str(i.get("play")), str(i.get("uid"))), str(i["hub"]))
    out: dict[str, list[tuple[float, float, str]]] = defaultdict(list)
    for pid, a in adopted.items():
        for u in a["uids"]:
            hub = hub_of.get((pid, u)) or (m.fleet_meta.get(u) or {}).get("home_hub") or a["hub"]
            to = min(released.get((pid, u), a["end"]), a["end"])
            if hub and to > a["t"]:
                out[str(hub)].append((a["t"], to, pid))
    return dict(out)


def remedy_moments(t: Table, h: History, job: Job, windows: dict[str, list[tuple[float, float, str]]]) -> list[tuple[float, str, str]]:
    """measure-15: the remedy a parcel waited for (causes.toml [remedy]): when its own waits for a
    vehicle (`details`) overlapped a time its hub's vehicles were held, for a material share of its
    wait, a moment of the remedy's cause naming the play that held them most of that time."""
    ws = windows.get(str(job.frm or "")) or []
    details = set(t.remedy.get("details") or [])
    if not ws or not details:
        return []
    by_play: dict[str, float] = defaultdict(float)
    first: dict[str, float] = {}
    for a, b, _c, d in h.spans:
        if d not in details:
            continue
        # each play's held time over this span (a play's vehicles merged: a moment's overlap once)
        for pid in {w[2] for w in ws}:
            iv = sorted((max(a, x), min(b, y)) for x, y, p in ws if p == pid and min(b, y) > max(a, x))
            got, end = 0.0, None
            for x, y in iv:
                if end is None or x > end:
                    got += y - x
                    end = y
                elif y > end:
                    got += y - end
                    end = y
            if got > 0:
                by_play[pid] += got
                first[pid] = min(first.get(pid, a), iv[0][0])
    if not by_play:
        return []
    pid = max(by_play, key=lambda k: (by_play[k], k))
    if by_play[pid] < t.min_wait_s or by_play[pid] < t.min_share * h.waiting_s:
        return []
    return [(first[pid], str(t.remedy.get("cause") or "stand_down"),
             f"waiting for a vehicle while play {pid} held its hub's vehicles for inspection")]


def _part(t: Table, causes: list[str], usd: dict[str, float], sole_sets: list[tuple[set[str], float]],
          pen_by_cause: dict[str, float], value_due: float) -> dict[str, Any]:
    """A part of the shortfall made of several causes: what was charged to them, the least it could
    be (parcels whose history showed only these causes) and the most (parcels that showed any)."""
    cs = set(causes)
    charged = sum(usd.get(c, 0.0) for c in causes)
    least = sum(v for shown, v in sole_sets if shown and shown <= cs)
    most = sum(v for shown, v in sole_sets if shown & cs)
    share = (lambda x: round(x / value_due, 4) if value_due > 0 else None)
    return {"causes": causes, "usd": round(charged, 2), "share_of_schedule": share(charged),
            "sole_usd": round(least, 2), "sole_share": share(least),
            "present_usd": round(most, 2), "present_share": share(most),
            "by_cause_usd": {c: round(usd.get(c, 0.0), 2) for c in causes},
            # the penalties on those parcels, reported on their own line (not in the shares)
            "penalties_usd": round(sum(pen_by_cause.get(c, 0.0) for c in causes), 2)}


def declined_at_intake(t: Table, records: list[dict[str, Any]], window_s: float | None = None) -> dict[str, Any]:
    """Orders the bridge declined at intake (decision rules 25), by reason: how many and the price
    each would have had (`would_be.price_usd`), within the order window of a drained run. A lost
    sale: no job, no commitment, no penalty; its own line beside the schedule's causes."""
    spec = {"type": "delivery.event", "kind": "parcel", "state": "declined",
            **{k: v for k, v in (getattr(t, "declined", None) or {}).items() if k in ("type", "kind", "state")}}
    by: dict[str, dict[str, float]] = defaultdict(lambda: {"parcels": 0, "usd": 0.0})
    for r in records:
        if r.get("type") != spec["type"] or r.get("kind") != spec["kind"]:
            continue
        d = r.get("data") if isinstance(r.get("data"), dict) else {}
        if d.get("state") != spec["state"]:
            continue
        would = d.get("would_be") if isinstance(d.get("would_be"), dict) else {}
        ordered = would.get("ordered_s")
        if window_s is not None and isinstance(ordered, (int, float)) and ordered > float(window_s) + 1e-6:
            continue
        price = would.get("price_usd")
        b = by[str(d.get("reason") or "unknown")]
        b["parcels"] += 1
        b["usd"] += float(price) if isinstance(price, (int, float)) and not isinstance(price, bool) else 0.0
    return {"label": t.labels.get("declined", "declined at intake"),
            "parcels": int(sum(v["parcels"] for v in by.values())),
            "usd": round(sum(v["usd"] for v in by.values()), 2),
            "by_reason": {k: {"parcels": int(v["parcels"]), "usd": round(v["usd"], 2)} for k, v in sorted(by.items())},
            "note": "lost sales outside the schedule: no job, no commitment, no penalty"}


def compute_shortfall(m: Model, outcomes: dict[str, dict[str, Any]], records: list[dict[str, Any]] | None = None,
                      table: Table | None = None) -> dict[str, Any]:
    """The `shortfall` section (METRICS.md 2.9): the schedule (the value due of every order placed
    in the order window of a drained run; of every job due by the end of a run from before the
    drain), what it earned, and the rest by cause, each parcel charged whole to one. The penalties
    are reported apart, over the same value due, never inside it."""
    try:
        t = table or load_table()
    except (OSError, ValueError, KeyError, tomllib.TOMLDecodeError) as e:
        return {"available": False, "reason": f"causes.toml: {type(e).__name__}: {e}"}
    if not m.jobs:
        return {"available": False, "reason": "the log has no `job` events: no schedule to measure against"}
    drained = m.drained
    window = m.orders_until_s
    evs = log_events(t, records or [], m.t0_ms or 0)
    # measure-15: when each hub's vehicles were held by a remedy (causes.toml [remedy])
    held_by = remedy_windows(t, m)
    causes = t.causes()
    usd: dict[str, float] = defaultdict(float)
    n: dict[str, int] = defaultdict(int)
    sole: dict[str, float] = defaultdict(float)
    shown_usd: dict[str, float] = defaultdict(float)
    shown_n: dict[str, int] = defaultdict(int)
    shown_sets: list[tuple[set[str], float]] = []
    detail_usd: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    by_mode: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    contested = {"parcels": 0, "usd": 0.0, "over": defaultdict(lambda: {"parcels": 0, "usd": 0.0})}
    decided_by: dict[str, float] = defaultdict(float)
    stop_usd: dict[str, float] = defaultdict(float)
    sd_usd: dict[str, float] = defaultdict(float)
    sd_pen: dict[str, float] = defaultdict(float)
    parcels: list[dict[str, Any]] = []
    offered = earned = 0.0
    # beyond the schedule: a drained run's orders placed after its window; a run from before the
    # drain, its parcels due after the end that were delivered (ahead) or failed before their due
    ahead = {"parcels": 0, "usd": 0.0}
    after_window = {"parcels": 0, "usd": 0.0}
    not_due = {"parcels": 0, "usd": 0.0}
    failed_early: dict[str, Any] = {"parcels": 0, "usd": 0.0, "penalties_usd": 0.0, "by_cause": defaultdict(float)}
    pen_total = 0.0
    pen_by_kind: dict[str, float] = defaultdict(float)
    pen_by_parcel_cause: dict[str, float] = defaultdict(float)
    pen_by_detail: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for job in m.jobs.values():
        o = outcomes.get(job.parcel)
        if o is None:
            continue
        if drained:
            # every order placed in the window, whatever became of it: due by the end of the drain
            if job.ordered_s > float(window) + 1e-6:
                after_window["parcels"] += 1
                after_window["usd"] += o["price"]
                continue
            in_schedule = True
        else:
            # a run from before the drain: only what was due by its end (its second half unscored)
            in_schedule = job.due_s <= m.end_s
        if in_schedule:
            offered += o["price"]
            earned += o["earned"]
            by_mode[o["mode"]]["offered"] += o["price"]
            by_mode[o["mode"]]["earned"] += o["earned"]
            if o["state"] == "carried":
                not_due["parcels"] += 1
                not_due["usd"] += o["price"]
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
        extra = touched_by(t, evs, job, p, h) + remedy_moments(t, h, job, held_by)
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
            # a commitment's charge: reported apart, and kept under the cause its parcel was charged to
            pen_total += pen
            pen_by_kind[pen_kind] += pen
            pen_by_parcel_cause[cause] += pen
            pen_by_detail[cause][detail] += pen
            by_mode[o["mode"]]["penalties"] += pen
            if cause == "stand_down":
                sd_pen[_play_named(detail) or _play_of(m, p) or "?"] += pen
        if lost <= 1e-9:
            continue
        usd[cause] += lost
        n[cause] += 1
        detail_usd[cause][detail] += lost
        by_mode[o["mode"]][cause] += lost
        for c in cs:
            shown_usd[c] += lost
            shown_n[c] += 1
        shown_sets.append((set(cs) | {cause}, lost))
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
        if cause == "stop":
            stop_usd[_play_of(m, p) or "?"] += lost
        if cause == "stand_down":
            sd_usd[_play_named(detail) or _play_of(m, p) or "?"] += lost
        parcels.append({"parcel": job.parcel, "state": o["state"], "lost": round(lost, 2),
                        **({"penalty": round(pen, 2), "penalty_kind": pen_kind} if pen > 1e-9 else {}), "cause": cause,
                        "detail": detail, "present": {c: ds[:3] for c, ds in cs.items()},
                        "waiting_s": round(h.waiting_s, 1)})
    # measure-12 (causes.toml version 6): every order placed in the window is in the schedule, one
    # declined at intake too, the same for every arm on a seed: it earns nothing and is charged its
    # would-be price, whole, to the cause its reason names (a ground stop, a closure the person took,
    # the weather at its hub), with no penalty (no promise was made)
    dec_causes = (t.declined or {}).get("causes") or {}
    dec_details = (t.declined or {}).get("details") or {}
    stops_now = ground_stops(m)
    declined_in = {"parcels": 0, "usd": 0.0, "by_cause": defaultdict(float)}
    for d in m.declined:
        if d["parcel"] in m.jobs:
            continue
        w = d.get("would_be") or {}
        price = float(w["price_usd"]) if isinstance(w.get("price_usd"), (int, float)) else 0.0
        ordered, due = w.get("ordered_s"), w.get("due_s")
        if drained:
            if isinstance(ordered, (int, float)) and ordered > float(window) + 1e-6:
                continue
        elif not isinstance(due, (int, float)) or due > m.end_s:
            continue
        reason = str(d.get("reason") or "unknown")
        cause = str(dec_causes.get(reason) or t.remainder)
        detail = str(dec_details.get(reason) or f"declined at intake ({reason})")
        mode = str(w.get("mode") or "last_mile")
        offered += price
        by_mode[mode]["offered"] += price
        declined_in["parcels"] += 1
        declined_in["usd"] += price
        declined_in["by_cause"][cause] += price
        if price <= 1e-9:
            continue
        usd[cause] += price
        n[cause] += 1
        detail_usd[cause][detail] += price
        by_mode[mode][cause] += price
        shown_usd[cause] += price
        shown_n[cause] += 1
        shown_sets.append(({cause}, price))
        sole[cause] += price
        if cause == "decision":
            decided_by["the person (a closure)"] += price
        if cause == "stop":
            play = next((s["play"] for s in stops_now if s["hub"] == d.get("from")
                         and s["from_s"] - 1.0 <= d["t"] <= s["to_s"] + 1.0), None)
            stop_usd[play or "?"] += price
        parcels.append({"parcel": d["parcel"], "state": "declined", "lost": round(price, 2), "cause": cause,
                        "detail": detail, "present": {cause: [detail]}, "waiting_s": 0.0})
    logged_pen = 0.0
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
            logged_pen += float(amt)
            pen_total += float(amt)
            pen_by_kind[str(r.get(pen.get("detail_field", "")) or pen.get("detail") or pen["cause"])] += float(amt)
    # the schedule is the value due alone, the same for every arm on a seed; the penalties are
    # reported over it on their own line, never inside it (an arm's penalties would move its own
    # denominator)
    schedule = offered
    total = offered - earned
    share = (lambda x: round(x / schedule, 4) if schedule > 0 else None)
    out_causes = {}
    for c in causes:
        out_causes[c] = {
            "label": t.labels.get(c, c), "usd": round(usd.get(c, 0.0), 2), "parcels": n.get(c, 0),
            "share_of_schedule": share(usd.get(c, 0.0)),
            "usd_per_hour": m.per_hour(usd.get(c, 0.0)),
            "sole_usd": round(sole.get(c, 0.0), 2),
            "present_usd": round(shown_usd.get(c, 0.0), 2), "present_parcels": shown_n.get(c, 0),
            "by_detail": {d: round(v, 2) for d, v in sorted(detail_usd[c].items(), key=lambda x: -x[1])},
        }
    attributed = sum(usd.values())
    declined = declined_at_intake(t, records or [], window if drained else None)
    parcels.sort(key=lambda x: -x["lost"])
    stops = ground_stops(m)
    for s in stops:
        s["charged_usd"] = round(stop_usd.get(s["play"], 0.0), 2)
    sds = stand_downs(m)
    for s in sds:
        s["charged_usd"] = round(sd_usd.get(s["play"], 0.0), 2)
        s["penalties_usd"] = round(sd_pen.get(s["play"], 0.0), 2)
    from .knobs import PENALTY_SCALES
    scored = ({"how": "order window and drain", "orders_until_s": window, "drain_s": m.drain_s, "end_s": m.end_s,
               "note": ("every order placed in the order window is in the schedule; the drain after it took no new "
                        "order, so each was due by the end")}
              if drained else
              {"how": "to its end only", "orders_until_s": None, "drain_s": m.drain_s, "end_s": m.end_s,
               "note": ("a run with no drain recorded: the schedule is the jobs due by its end, so what was ordered "
                        "in its last due window is not scored (METRICS.md 2.9, measure-9's rule)")})
    return {
        "available": True,
        "scored": {**scored, "to_end_only": not drained,
                   "not_due_by_end": {"parcels": not_due["parcels"], "usd": round(not_due["usd"], 2)}},
        "table": {"path": "eval/measure/causes.toml", "version": t.version, "sha256": t.sha256},
        "order": t.order, "fallback": t.fallback, "remainder": t.remainder, "causes_in_order": causes,
        "labels": {c: t.labels.get(c, c) for c in causes}, "explain": {c: t.explain.get(c, "") for c in causes},
        "short": {c: t.short.get(c) or t.labels.get(c, c) for c in causes},
        "materiality": {"min_wait_s": t.min_wait_s, "min_share": t.min_share, "by_time": t.by_time},
        # the schedule is the value due: the same for every arm on the same scenario, seed and size
        "schedule_usd": round(schedule, 2), "value_due_usd": round(offered, 2),
        "value_earned_of_due_usd": round(earned, 2),
        "shortfall_usd": round(total, 2), "shortfall_share": share(total),
        "captured_share": share(earned),
        "shortfall_usd_per_hour": m.per_hour(total), "schedule_usd_per_hour": m.per_hour(schedule),
        "per_hour_note": None if not m.short else SHORT_RUN_NOTE,
        "by_cause": out_causes,
        # the commitments' penalties, on their own line: dollars, and a share of the value due
        "penalties_usd": round(pen_total, 2),
        "penalties": {
            "usd": round(pen_total, 2), "share_of_value_due": share(pen_total), "usd_per_hour": m.per_hour(pen_total),
            "by_kind_usd": {k: round(v, 2) for k, v in sorted(pen_by_kind.items())},
            "logged_usd": round(logged_pen, 2),
            "label": t.labels.get(str(_outcome_penalty_spec(t)["cause"]), "penalties"),
            # the net of the schedule (earned less penalties) under the penalty list scaled low,
            # as set and high: the same logs, no new runs (penalties scale linearly with the list)
            "sensitivity": {k: {"scale": f, "penalties_usd": round(f * pen_total, 2),
                                "net_usd": round(earned - f * pen_total, 2),
                                "net_share_of_value_due": share(earned - f * pen_total),
                                "net_usd_per_hour": m.per_hour(earned - f * pen_total)}
                            for k, f in PENALTY_SCALES.items()}},
        # decision rules 25: orders declined at intake, by reason; from measure-12 in the schedule and
        # charged to their causes (`in_schedule`: how many, their value, by cause), never a penalty
        "declined_at_intake": {**declined, "note": ("lost sales: no job, no commitment, no penalty; from measure-12 "
                                                    "those placed in the order window are in the schedule, charged "
                                                    "their would-be price to the cause their reason names"),
                               "in_schedule": {"parcels": declined_in["parcels"], "usd": round(declined_in["usd"], 2),
                                               "share_of_schedule": share(declined_in["usd"]),
                                               "by_cause_usd": {c: round(v, 2) for c, v in
                                                                sorted(declined_in["by_cause"].items())}}},
        # the penalties by the cause and the detail their parcel was charged to (measure-12: what a
        # compressed hazard's parcels were charged, to scale to the real rate)
        "penalties_by_cause_detail_usd": {c: {d: round(v, 2) for d, v in ds.items()} for c, ds in pen_by_detail.items()},
        "beyond_schedule": {
            "ordered_after_window": {"parcels": after_window["parcels"], "usd": round(after_window["usd"], 2)},
            "delivered_ahead": {"parcels": ahead["parcels"], "usd": round(ahead["usd"], 2)},
            "failed_before_due": {"parcels": failed_early["parcels"], "usd": round(failed_early["usd"], 2),
                                  "penalties_usd": round(failed_early["penalties_usd"], 2),
                                  "by_cause": {c: round(v, 2) for c, v in sorted(failed_early["by_cause"].items(),
                                                                                key=lambda x: -x[1])}}},
        "remainder_usd": round(usd.get(t.remainder, 0.0), 2),
        # the penalties (METRICS.md section 2.7) by the cause each one's parcel was charged to
        "penalties_by_parcel_cause_usd": {c: round(v, 2) for c, v in sorted(pen_by_parcel_cause.items(),
                                                                            key=lambda x: -x[1])},
        # the part oversight decides without a stop (the table's `decision_attributable`) ...
        "decision_attributable": _part(t, t.decision_attributable, usd, shown_sets, pen_by_parcel_cause, schedule),
        # ... and with it (`oversight_part`): what an officer is compared on, its pieces kept
        "oversight_part": _part(t, t.oversight_part, usd, shown_sets, pen_by_parcel_cause, schedule),
        # measure-12: the one figure for what decisions cost the schedule (audit finding 10): the
        # oversight part's value lost and the penalties of its parcels, with its least and most;
        # value.lost_to_decisions (section 2.8) keeps its per-stop rows and no total of its own
        "decision_cost": _decision_cost(_part(t, t.oversight_part, usd, shown_sets, pen_by_parcel_cause, schedule), m),
        "ground_stops": {"count": len(stops), "minutes": round(sum(s["minutes"] for s in stops), 1),
                         "charged_usd": round(usd.get("stop", 0.0), 2),
                         "recommended_by_officer": sum(1 for s in stops if s["recommended_by"]),
                         "stops": stops},
        # measure-13 (rules 28): each stand-down, how long it stood and what its inspections released
        "stand_downs": {"count": len(sds), "minutes": round(sum(s["minutes"] for s in sds), 1),
                        "charged_usd": round(usd.get("stand_down", 0.0), 2),
                        "recalled": sum(1 for s in sds if s["recall"]),
                        "vehicles_released": sum(s["released"] for s in sds),
                        "inspections_started": sum(s["inspections_started"] for s in sds),
                        "recommended_by_officer": sum(1 for s in sds if s["recommended_by"]),
                        "stand_downs": sds},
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


def _decision_cost(part: dict[str, Any], m: Model) -> dict[str, Any]:
    """measure-12's one decision-cost figure: the oversight part's charged value and its parcels'
    penalties (`usd`), its least (`sole_usd`) and most (`present_usd`) value with the same
    penalties, and each an hour of orders."""
    pen = float(part.get("penalties_usd") or 0.0)
    usd = float(part.get("usd") or 0.0) + pen
    least = float(part.get("sole_usd") or 0.0) + pen
    most = float(part.get("present_usd") or 0.0) + pen
    return {"usd": round(usd, 2), "least_usd": round(least, 2), "most_usd": round(most, 2),
            "usd_per_hour": m.per_hour(usd), "causes": part.get("causes"), "penalties_usd": round(pen, 2),
            "note": ("value lost and penalties charged to waiting for a person, a decision not to send (a closure "
                     "included), a ground stop and a stand-down, with the range the precedence leaves; the one "
                     "decision-cost figure (measure-12)")}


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
    # a share of the value due: the same denominator for every arm on a seed, and a figure a run
    # with less than an hour of orders has too (measure-10)
    return [(f"shortfall_{c}_share", f"lost to {t.labels.get(c, c)}, share of the value due", c) for c in t.causes()]


__all__ = ["compute_shortfall", "load_table", "Table", "rows", "codes_cause", "ending_cause", "history", "present",
           "charge", "CAUSES_PATH"]
