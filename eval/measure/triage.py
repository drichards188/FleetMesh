"""The AI watch officer in the measures (docs/design/watch-officer.md section 10; METRICS.md
section 3.7): what it was routed, what it settled, what it passed on and with what advice, what it
let run out, the delay it added, whether the operator followed its advice, when it was on watch,
and (section 3.8) what the models cost by actor.

Every count here is a count of the audit log's own triage records, one per round: an item the
bridge routes again later (an alert raised again, a held order back in the inbox) is a new round,
as it is a new item in section 3.1."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .attention import UNREAD_RE, first_line
from .model import Item, Model, TriageRound
from .stats import summary

VERDICTS = ("handled", "turned_down", "escalated")
ENDS = ("handled", "turned_down", "escalated", "released", "closed")
DONT_SEND_RE = re.compile(r"(?i)^(don'?t|do not|never)\s+send\b")
SEND_RE = re.compile(r"(?i)^send\b")
DECIDED = ("approve", "reject")
RELIANCE_REASON = ("relative AI reliance (following the officer's right advice) and relative self-reliance "
                   "(overriding its wrong advice) need to know which advice was right: planted items with a "
                   "known answer (evaluation.md sections 6 and 7), which no scenario has yet")


def stance(line: str) -> str | None:
    """What the officer's bottom line on a held order says to do: `send`, `dont_send`, or None
    when it says neither (its line begins "Send" or "Don't send", after any "Not read:")."""
    s = UNREAD_RE.sub("", (line or "").strip())
    if DONT_SEND_RE.match(s):
        return "dont_send"
    if SEND_RE.match(s):
        return "send"
    return None


def _per(n: float, hours: float, d: int = 3) -> float | None:
    return round(n / hours, d) if hours > 0 else None


def _split(rs: list[TriageRound]) -> dict[str, int]:
    return {"held": sum(1 for r in rs if r.cls == "held"), "alerts": sum(1 for r in rs if r.cls != "held"),
            "total": len(rs)}


def _load(items: list[Item], hours: float) -> dict[str, Any]:
    h = sum(1 for i in items if i.cls == "held")
    a = len(items) - h
    return {"held": h, "alerts": a, "items": h + a, "held_per_hour": _per(h, hours), "alerts_per_hour": _per(a, hours),
            "items_per_hour": _per(h + a, hours)}


def _on_watch(m: Model) -> dict[str, Any]:
    """Seconds on watch from the audit log's `triage.watch` records (the bridge's own record: on at
    the officer's first MCP call, off after `absent_after_s` with none)."""
    if not m.watch:
        return {"on_watch_s": None, "fraction_of_run": None, "intervals": [],
                "reason": "no triage.watch record: the officer never came on watch"}
    iv: list[list[float]] = []
    on_at: float | None = None
    for t, on in sorted(m.watch):
        if on and on_at is None:
            on_at = t
        elif not on and on_at is not None:
            iv.append([on_at, t])
            on_at = None
    if on_at is not None:
        iv.append([on_at, m.end_s])
    s = sum(max(0.0, b - a) for a, b in iv)
    return {"on_watch_s": round(s, 1), "fraction_of_run": round(s / m.end_s, 4) if m.end_s else None,
            "intervals": [{"from_s": round(a, 1), "to_s": round(b, 1)} for a, b in iv[:20]],
            "went_off": [round(t, 1) for t, on in sorted(m.watch) if not on]}


OFFICER_TROUBLE = ("off_watch", "budget.deferred", "backoff", "backend.restart", "lockdown.refused", "tools.renamed",
                   "poll.error", "change.dropped")


def _officer_log(log: list[dict[str, Any]] | None, run: dict[str, Any], end_s: float) -> dict[str, Any]:
    """The officer's own record (officer.jsonl): its wakes and turns, its budget and trouble
    events, and when it stopped waking: its off-watch time when logged, else its last wake before
    the run's end when no wake followed within the heartbeat ceiling (the waker wakes at least that
    often while it is on watch and has wakes left)."""
    spend = run.get("officer_spend") if isinstance(run.get("officer_spend"), dict) else {}
    off_cfg = run.get("officer") if isinstance(run.get("officer"), dict) else {}
    budgets = off_cfg.get("budgets") if isinstance(off_cfg.get("budgets"), dict) else {}
    ceiling = float(budgets.get("heartbeat_max_s") or 300.0)
    if log is None:
        return {"present": False, "reason": "no officer.jsonl in the run directory", "last_wake_s": None,
                "stopped_waking_s": None, "off_watch": spend.get("off_watch"), "_turns": [], "_gaps": []}
    kinds = Counter(str(r.get("kind")) for r in log)
    wakes = sorted(float(r["t_s"]) for r in log if r.get("kind") == "wake" and isinstance(r.get("t_s"), (int, float)))
    turns = [(float(r["t_s"]), float(r.get("end_s") or r["t_s"])) for r in log
             if r.get("kind") == "turn" and isinstance(r.get("t_s"), (int, float))]
    trouble = [{k: r.get(k) for k in ("kind", "t_s", "why", "what", "error", "model", "wait_s") if k in r}
               for r in log if r.get("kind") in OFFICER_TROUBLE]
    off = [r for r in log if r.get("kind") == "off_watch"]
    off_watch = ({"at_s": off[0].get("t_s"), "why": off[0].get("why")} if off else spend.get("off_watch"))
    # a wake at the run's end acts on nothing (the runner stops there)
    live = [t for t in wakes if t < end_s - 1e-6]
    gaps = [(a, b) for a, b in zip(live, live[1:] + [end_s]) if b - a > ceiling]
    stopped = None
    why = None
    if isinstance(off_watch, dict) and isinstance(off_watch.get("at_s"), (int, float)):
        stopped, why = float(off_watch["at_s"]), f"off watch: {off_watch.get('why')}"
    elif live and end_s - live[-1] > ceiling:
        stopped = live[-1]
        per_h = budgets.get("max_wakes_per_hour")
        per_run = budgets.get("max_wakes")
        in_hour = sum(1 for t in live if stopped - 3600.0 < t <= stopped)
        if isinstance(per_h, int) and in_hour >= per_h:
            why = f"its wakes-per-hour budget: {in_hour} wakes in the hour to {stopped:.0f} s, budget {per_h}"
        elif isinstance(per_run, int) and len(live) >= per_run:
            why = f"its wakes-per-run budget: {len(live)} wakes, budget {per_run}"
        else:
            why = "not logged"
    return {
        "present": True,
        "records_by_kind": dict(sorted(kinds.items())),
        "wakes": len(wakes),
        "turns": len(turns),
        "first_wake_s": wakes[0] if wakes else None,
        "last_wake_s": wakes[-1] if wakes else None,
        "heartbeat_ceiling_s": ceiling,
        "gaps_without_a_wake": [{"from_s": round(a, 1), "to_s": round(b, 1)} for a, b in gaps][:20],
        "stopped_waking_s": stopped,
        "stopped_waking_why": why,
        "off_watch": off_watch,
        "budget_and_trouble_events": trouble[:20],
        "budget_and_trouble_counts": {k: kinds[k] for k in OFFICER_TROUBLE if kinds.get(k)},
        "_turns": turns,
        "_gaps": gaps,
    }


def _refused(run: dict[str, Any], model_calls: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Verdicts the bridge refused: no audit record is written for them, so they come from the
    officer's own record (run.json `officer_spend.verdicts`, and each call in model_calls.jsonl)."""
    spend = run.get("officer_spend") if isinstance(run.get("officer_spend"), dict) else None
    by_spend = None
    if spend and isinstance(spend.get("verdicts"), dict):
        by_spend = {str(v): int((c or {}).get("refused") or 0) for v, c in spend["verdicts"].items() if isinstance(c, dict)}
    calls = []
    if model_calls is not None:
        for r in model_calls:
            if r.get("actor") != "officer":
                continue
            for c in r.get("triage_calls") or []:
                if c.get("is_error"):
                    calls.append({"t_s": c.get("t_s"), "item": c.get("item"), "verdict": c.get("verdict"),
                                  "error": c.get("result")})
    n_spend = None if by_spend is None else sum(by_spend.values())
    count = n_spend if n_spend is not None else (len(calls) if model_calls is not None else None)
    out: dict[str, Any] = {
        "count": count,
        "by_verdict": by_spend if by_spend is not None else (dict(Counter(str(c["verdict"]) for c in calls))
                                                             if model_calls is not None else None),
        "from_model_calls": len(calls) if model_calls is not None else None,
        "calls": calls[:20],
        "source": ("run.json officer_spend.verdicts" if by_spend is not None else
                   "model_calls.jsonl" if model_calls is not None else None),
    }
    if count is None:
        out["reason"] = "the audit log records no refused verdict, and the run has no officer_spend or model_calls.jsonl"
    return out


def _alert_answer_s(m: Model, r: TriageRound) -> float | None:
    """When the person first answered an alert after it was routed: its acknowledgement (the
    bridge's `alert.ack`), or a clear its `why` says a person's control made (rules 28)."""
    aid = r.item.split(":", 1)[1] if r.item.startswith("alert:") else r.item
    ts = [a["t"] for a in m.alert_acks if a["key"] == r.item and a["t"] >= r.routed_s - 1e-6]
    ts += [a["t"] for a in m.alerts if a.get("phase") == "cleared" and str(a.get("id")) == aid
           and a["t"] >= r.routed_s - 1e-6 and " chose " in str(a.get("why") or "")]
    return min(ts) if ts else None


def _advice_refused(model_calls: list[dict[str, Any]] | None, items: set[str]) -> int | None:
    """The officer's `triage_item` calls on an item it could only advise on that the bridge refused
    (rules 28: anything but an escalation with a note and a recommendation), from model_calls.jsonl
    (each turn's `calls`); None without that file."""
    if model_calls is None:
        return None
    n = 0
    for r in model_calls:
        if r.get("actor") != "officer":
            continue
        for c in (r.get("calls") or []) + (r.get("triage_calls") or []):
            if not isinstance(c, dict) or not c.get("is_error"):
                continue
            inp = c.get("input") if isinstance(c.get("input"), dict) else {}
            if (c.get("name") in (None, "triage_item") and str(inp.get("item") or c.get("item") or "") in items):
                n += 1
    return n


def compute_triage(m: Model, run: dict[str, Any], officer_log: list[dict[str, Any]] | None,
                   model_calls: list[dict[str, Any]] | None) -> dict[str, Any]:
    hours = 0.0 if m.short else m.rate_s / 3600.0
    present = bool(run.get("officer")) or m.officer_seen
    appeared = _load(m.items, hours)
    reached = _load([i for i in m.items if i.reached_s is not None], hours)
    if not present:
        return {"officer_on_run": False, "note": "no watch officer on this run: every item that appeared reached the person",
                "appeared": appeared, "reached_person": reached}
    rounds = m.triage_rounds
    to_off = [r for r in rounds if r.route == "officer"]
    to_person = [r for r in rounds if r.route != "officer"]
    advise = [r for r in to_person if r.advise]
    items_by_key = {i.key: i for i in m.items + m.triage_alerts}

    def ended(e: str | None) -> list[TriageRound]:
        return [r for r in to_off if r.end == e]

    released = ended("released")
    closed = ended("closed")
    olog = _officer_log(officer_log, run, m.end_s)
    turns = olog.pop("_turns")
    gaps = olog.pop("_gaps")
    stopped_s = olog.get("stopped_waking_s")

    def turn_in(r: TriageRound) -> bool:
        a, b = r.routed_s, (r.end_s if r.end_s is not None else m.end_s)
        return any(t0 <= b and t1 >= a for t0, t1 in turns)

    def in_gap(t: float) -> bool:
        return any(a < t <= b for a, b in gaps)

    rel = {
        **_split(released),
        "by_why": dict(Counter(str(r.release_why) for r in released).most_common()),
        "with_an_officer_turn_while_held": sum(1 for r in released if turn_in(r)) if olog.get("present") else None,
        "officer_stopped_waking_s": stopped_s,
        "before_it_stopped_waking": (sum(1 for r in released if (r.end_s or 0.0) <= stopped_s)
                                     if stopped_s is not None else len(released) if olog.get("present") else None),
        "after_it_stopped_waking": (sum(1 for r in released if (r.end_s or 0.0) > stopped_s)
                                    if stopped_s is not None else 0 if olog.get("present") else None),
        "in_a_gap_without_a_wake": sum(1 for r in released if in_gap(r.end_s or 0.0)) if olog.get("present") else None,
        "times_s": sorted(round(r.end_s or 0.0, 1) for r in released)[:60],
    }
    if not olog.get("present"):
        rel["split_reason"] = "no officer.jsonl: when the officer woke is not known"

    # what the person saw, with the officer and without it
    via = [i for i in m.items if i.tri is not None and i.tri.route == "officer"]
    settled = [i for i in via if i.officer in ("handled", "turned_down")]
    tri_alerts_reached = [i for i in m.triage_alerts if i.reached_s is not None]

    # the delay it added
    verdict_rounds = [r for r in to_off if r.end in VERDICTS and r.end_s is not None]
    to_p = [r for r in to_off if r.end in ("escalated", "released") and r.end_s is not None]
    delay = {
        "routing_to_verdict_s": summary([r.end_s - r.routed_s for r in verdict_rounds]),
        "routing_to_verdict_s_by_verdict": {v: summary([r.end_s - r.routed_s for r in verdict_rounds if r.end == v])
                                            for v in VERDICTS},
        "routing_to_person_s": summary([r.end_s - r.routed_s for r in to_p]),
        "routing_to_person_s_escalated": summary([r.end_s - r.routed_s for r in to_p if r.end == "escalated"]),
        "routing_to_person_s_released": summary([r.end_s - r.routed_s for r in to_p if r.end == "released"]),
        "appearing_to_person_s_held": summary([i.reached_s - i.t_s for i in via if i.cls == "held" and i.reached_s is not None]),
        "appearing_to_person_s_alerts": summary([i.reached_s - i.t_s for i in via if i.cls == "alert" and i.reached_s is not None]),
    }

    # escalations: its bottom line, and what the operator did with it
    esc: list[dict[str, Any]] = []
    agree = Counter()
    for r in ended("escalated"):
        line = first_line(r)
        it = items_by_key.get(r.item_key or "")
        row: dict[str, Any] = {"item": r.item_key or r.item, "class": r.cls, "kind": r.kind, "routed_s": round(r.routed_s, 1),
                               "escalated_s": round(r.end_s or 0.0, 1), "line": line[:240],
                               "unread": bool(UNREAD_RE.match(line))}
        if r.cls == "held":
            st = stance(line)
            dec = it.outcome if it is not None else None
            by_op = it is not None and dec in DECIDED and bool(it.by)
            followed = None
            if by_op and st is not None:
                followed = (dec == "approve") == (st == "send")
            row.update({"stance": st, "decision": dec, "decision_s": None if it is None or it.outcome_s is None
                        else round(it.outcome_s, 1), "by_operator": by_op, "followed": followed})
            if st is None:
                agree["no_stance"] += 1
            elif not by_op:
                agree["not_decided"] += 1
            else:
                agree[("followed_" if followed else "against_") + st] += 1
        else:
            row.update({"stance": None, "decision": None, "followed": None})
        esc.append(row)
    # rules 28 (OFFICER_ADVISES_SINCE): advice on what the person had at once, never a delay to the
    # person and never an untriaged release; whether it came before the person's own answer
    adv_rows: list[dict[str, Any]] = []
    adv_agree = Counter()
    for r in advise:
        if r.advice_s is None:
            continue
        line = (r.advice or "").strip().splitlines()[0].strip() if (r.advice or "").strip() else ""
        it = items_by_key.get(r.item_key or "")
        dec = it.outcome if it is not None else None
        dec_s = None if it is None else it.outcome_s
        if r.cls == "held":
            before = dec_s is None or dec not in DECIDED or r.advice_s <= dec_s + 1e-6
        else:
            # an alert's answer: its first acknowledgement, or a person's control that cleared it
            ans = _alert_answer_s(m, r)
            before = ans is None or r.advice_s <= ans + 1e-6
        row = {"item": r.item_key or r.item, "class": r.cls, "kind": r.kind, "routed_s": round(r.routed_s, 1),
               "advice_s": round(r.advice_s, 1), "line": line[:240], "unread": bool(UNREAD_RE.match(line)),
               "before_the_answer": before}
        if r.cls == "held":
            st = stance(line)
            by_op = it is not None and dec in DECIDED and bool(it.by)
            followed = (dec == "approve") == (st == "send") if by_op and st is not None and before else None
            row.update({"stance": st, "decision": dec, "followed": followed})
            if st is None:
                adv_agree["no_stance"] += 1
            elif not by_op:
                adv_agree["not_decided"] += 1
            elif not before:
                adv_agree["after_the_answer"] += 1
            else:
                adv_agree[("followed_" if followed else "against_") + st] += 1
        adv_rows.append(row)
    adv_refused = _advice_refused(model_calls, {r.item for r in advise})
    advice = {
        "items": _split(advise),
        "given": _split([r for r in advise if r.advice_s is not None]),
        "not_given": _split([r for r in advise if r.advice_s is None]),
        "refused": adv_refused,
        "routing_to_advice_s": summary([r.advice_s - r.routed_s for r in advise if r.advice_s is not None]),
        "before_the_answer": sum(1 for x in adv_rows if x["before_the_answer"]),
        "agreement": {k: adv_agree.get(k, 0) for k in ("followed_send", "followed_dont_send", "against_send",
                                                        "against_dont_send", "not_decided", "after_the_answer",
                                                        "no_stance")},
        "lines": adv_rows[:60],
        "note": ("rules 28: an item the officer could only pass on reaches the person at once (routed with advise); "
                 "its escalation is advice the card shows when it comes. It adds no delay and is never released "
                 "untriaged, so it is counted here and not among the verdicts, the delay or the releases"),
    }
    n_dec = sum(v for k, v in agree.items() if k.startswith(("followed_", "against_")))
    n_fol = sum(v for k, v in agree.items() if k.startswith("followed_"))
    agreement = {
        "decided": n_dec, "followed": n_fol, "fraction": round(n_fol / n_dec, 4) if n_dec else None,
        **{k: agree.get(k, 0) for k in ("followed_send", "followed_dont_send", "against_send", "against_dont_send",
                                         "not_decided", "no_stance")},
    }
    if not n_dec:
        agreement["reason"] = "no escalated held order with a send or don't-send line was decided by the operator"

    return {
        "officer_on_run": True,
        "on_watch": _on_watch(m),
        "routed": {
            "records": len(rounds),
            "to_officer": _split(to_off),
            "to_person": {**_split(to_person), "why": dict(Counter(str(r.why) for r in to_person).most_common()),
                          "with_advice_to_follow": _split(advise)},
            "held_without_an_approval_round": sum(1 for r in rounds if r.cls == "held" and r.item_key is None),
            "alerts_without_an_issue_record": len(m.triage_alerts),
        },
        "verdicts": {v: _split(ended(v)) for v in VERDICTS},
        "advice": advice,
        "released_untriaged": rel,
        "closed_before_verdict": {**_split(closed),
                                  "by_why": dict(Counter(str(r.closed_why) for r in closed).most_common())},
        "with_officer_at_end": _split(ended(None)),
        "orphan_records": {"count": len(m.triage_orphans), "examples": m.triage_orphans[:5]},
        "verdicts_refused": _refused(run, model_calls),
        "appeared": appeared,
        "reached_person": reached,
        "settled_by_officer": {**_load(settled, hours)},
        "alerts_without_an_issue_record": {
            "routed": len(m.triage_alerts), "reached_person": len(tri_alerts_reached),
            "by_kind": dict(Counter(i.kind for i in m.triage_alerts).most_common()),
            "note": ("alerts the bridge derives from vehicle state (lost link, left task, ...) are logged only when "
                     "routed to the officer, so they are counted here and not among the items, which a run "
                     "without the officer could not compare"),
        },
        "delay": delay,
        "escalations": {"held": sum(1 for r in esc if r["class"] == "held"),
                        "alerts": sum(1 for r in esc if r["class"] != "held"), "items": esc[:60]},
        "agreement_with_officer": agreement,
        "reliance": {"relative_ai_reliance": None, "relative_self_reliance": None, "reason": RELIANCE_REASON},
        "officer_log": olog,
    }


SPEND_KEYS = ("calls", "failed_calls", "retries", "wakes", "turns", "consults", "failed_turns", "model_calls",
              "tool_calls", "input_tokens", "cache_write_tokens", "cache_read_tokens", "output_tokens", "tokens", "usd",
              "usd_is", "wall_s", "charge_s", "busy_s", "exhausted", "off_watch")


def compute_spend(run: dict[str, Any], model_calls: list[dict[str, Any]] | None, end_s: float) -> dict[str, Any]:
    """What the models cost, by actor: the operator arm's `model_spend` and the officer's
    `officer_spend` from run.json as the runner wrote them (authoritative), beside a count of
    model_calls.jsonl's lines. Never added to operating cost (section 8)."""
    hours = end_s / 3600.0
    by: dict[str, Any] = {}
    for actor, key in (("operator", "model_spend"), ("officer", "officer_spend")):
        sp = run.get(key) if isinstance(run.get(key), dict) else None
        if sp is None:
            by[actor] = None
            continue
        d = {k: sp.get(k) for k in SPEND_KEYS if k in sp}
        usd = sp.get("usd")
        d["usd_per_run_hour"] = round(float(usd) / hours, 4) if isinstance(usd, (int, float)) and hours > 0 else None
        d["source"] = f"run.json {key}"
        by[actor] = d
    calls: dict[str, Any] | None = None
    if model_calls is not None:
        calls = {}
        for r in model_calls:
            a = str(r.get("actor") or "operator")
            c = calls.setdefault(a, {"lines": 0, "usd": 0.0, "usd_known": False, "tokens": 0, "output_tokens": 0,
                                     "charge_s": 0.0})
            c["lines"] += 1
            if isinstance(r.get("usd"), (int, float)):
                c["usd"] += float(r["usd"])
                c["usd_known"] = True
            u = r.get("usage") or {}
            c["tokens"] += sum(int(u.get(k) or 0) for k in ("input", "cache_write", "cache_read", "output"))
            c["output_tokens"] += int(u.get("output") or 0)
            c["charge_s"] += float(r.get("charge_s") or 0.0)
        for c in calls.values():
            c["usd"] = round(c["usd"], 6) if c.pop("usd_known") else None
            c["charge_s"] = round(c["charge_s"], 2)
    usds = [x["usd"] for x in by.values() if x and isinstance(x.get("usd"), (int, float))]
    return {
        "by_actor": by,
        "usd_all_actors": round(sum(usds), 6) if usds else None,
        "usd_all_actors_per_run_hour": round(sum(usds) / hours, 4) if usds and hours > 0 else None,
        "model_calls_by_actor": calls,
        "note": ("the CLI's own dollar estimate, which a subscription is not billed by; never added to operating cost, "
                 "and from measure-18 a line of the bottom line (risk.model_spend)"),
    }
