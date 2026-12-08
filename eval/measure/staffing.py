"""The people a fleet needs to keep oversight at the pass marks (measure-18; METRICS.md section 9.3).

Every run with a person has one operator, so the person's load priced at about nothing: a saturated
person is cheap when an order they miss is offered again. The number an operator reads is how many
people the fleet needs to keep oversight at the pass marks, with and without the watch officer.

This is section 9's queueing model with `c` people on one Inbox, fed with the run's own record
(trace-driven): every item that reached the person (held orders, alerts and the pattern cards that
reached Needs you) at the time it reached them, each held order with its deadline, each alert and
card until it went (cleared by automation or its condition, or left the Inbox), and service times
resampled from the arm's own handling times of items of the same kind. Each person takes the item
that ends soonest; an item whose deadline passes before its answer is unanswered (a held order), one
that goes before anyone took it up needed nobody. The least `c` at which the marks that can be
computed are met is the people needed: held orders unanswered at their deadline, per risk class,
under oversight.py's marks (evaluation.md 8.1), and the people's mean utilisation under a ceiling
(sim/costs.toml [staffing], low, central and high).

What it is not: the run was flown with one person, so the throughput lost waiting for that person is
still in the run's value; and a pool of people on one Inbox is a queueing assumption, not something
any run did (no hand-offs, no shared picture, no second console)."""

from __future__ import annotations

import heapq
import math
import random
from typing import Any, Sequence

from .flood import cards_of, cleared_by_person
from .model import Model
from .oversight import MARK_UNANSWERED, _at_deadline
from .stats import quantile

SEED = 1
REPLICATIONS = 100
# the most people tried: past it, `people_needed` is null with that reason
C_MAX = 50
DEFAULT_WINDOW_S = 300.0
KINDS = ("held", "alert", "pattern")


def simulate_pool(jobs: Sequence[tuple[float, float, bool]], services: Sequence[float], c: int,
                  horizon: float) -> tuple[list[str], float]:
    """One replication of `c` people on one Inbox: `jobs` are (arrival, end, the end is a deadline),
    `services` each job's service time. Each free person takes the waiting job that ends soonest; a
    job whose end passes while it waits leaves (`expired` at a deadline, `gone` otherwise), one
    whose end comes while in hand, or at the instant of its answer (the bridge settles a deadline
    first), is `expired` or `gone_in_hand` there, the person having spent the time to it; one still in hand
    at the run's end is `open`. Returns each job's fate and the people's busy seconds. With `c` 1 it
    is queue.simulate."""
    n = len(jobs)
    order = sorted(range(n), key=lambda k: (jobs[k][0], k))
    free = [0.0] * max(1, int(c))
    heapq.heapify(free)
    wait: list[tuple[float, float, int]] = []
    fate = ["open"] * n
    busy = 0.0
    i = 0
    # the simulation's clock: a person idle since earlier is free now, not in the past
    now = 0.0

    def leave(k: int, in_hand: bool = False) -> str:
        return "expired" if jobs[k][2] else ("gone_in_hand" if in_hand else "gone")
    while True:
        t = max(heapq.heappop(free), now)
        while True:
            while i < n and jobs[order[i]][0] <= t:
                k = order[i]
                heapq.heappush(wait, (jobs[k][1], jobs[k][0], k))
                i += 1
            while wait and wait[0][0] <= t:
                _, _, k = heapq.heappop(wait)
                fate[k] = leave(k)
            if wait or i >= n:
                break
            t = max(t, jobs[order[i]][0])
        now = t
        if not wait or t >= horizon:
            break
        end_k, _, k = heapq.heappop(wait)
        s = max(0.0, float(services[k]))
        done = t + s
        if done >= end_k and end_k <= horizon:
            busy += min(end_k, horizon) - t
            fate[k] = leave(k, True)
            heapq.heappush(free, end_k)
        elif done > horizon:
            busy += horizon - t
            heapq.heappush(free, done)
        else:
            busy += s
            fate[k] = "answered"
            heapq.heappush(free, done)
    for end_k, _, k in wait:
        if end_k <= horizon:
            fate[k] = leave(k)
    for j in range(i, n):
        k = order[j]
        if jobs[k][1] <= horizon:
            fate[k] = leave(k)
    return fate, busy


def _shares(decisions: list[dict[str, Any]]) -> dict[int, float]:
    """Each line's charged seconds, a model's call shared evenly among the lines it answered
    (queue.service_samples)."""
    groups: dict[tuple, list[int]] = {}
    for k, d in enumerate(decisions):
        mdl = d.get("model") if isinstance(d.get("model"), dict) else None
        if mdl and mdl.get("call_ids"):
            groups.setdefault(tuple(mdl["call_ids"]), []).append(k)
    out: dict[int, float] = {}
    for ks in groups.values():
        h = decisions[ks[0]].get("handling_s")
        if isinstance(h, (int, float)):
            for k in ks:
                out[k] = float(h) / len(ks)
    return out


def workload(m: Model, decisions: list[dict[str, Any]], inbox: list[dict[str, Any]] | None,
             run: dict[str, Any]) -> tuple[list[dict[str, Any]], dict[str, list[float]], str]:
    """The items that reached the person, each a job (kind, arrival, end, whether the end is a
    deadline, risk class), and the arm's handling seconds for each item it worked on, by kind (the
    pools service times are drawn from): every line of decisions.jsonl with handling time, a look, a
    leave, an acknowledgement, a control, a decision or a play, summed per item (a line with no time
    charged is 0 s: a script that acknowledges at once), a line the arm dropped (the item left while
    in hand) left out."""
    horizon = m.end_s
    pol = (m.run_started or {}).get("policy") or {}
    ex = (pol.get("approval") or {}).get("expire_s") if isinstance(pol.get("approval"), dict) else None
    window = float(ex) if isinstance(ex, (int, float)) and ex > 0 else DEFAULT_WINDOW_S
    jobs: list[dict[str, Any]] = []
    for i in m.items:
        if i.reached_s is None:
            continue
        if i.cls == "held":
            dl = i.deadline_s if i.deadline_s is not None and i.deadline_s > i.reached_s else i.reached_s + window
            # an order withdrawn or voided before its deadline left the Inbox: if nobody took it up by
            # then it needed nobody, and it is no unanswered order (section 3.3 counts it so)
            gone = (i.outcome == "withdrawn" or (i.outcome == "voided" and not _at_deadline(m, i))) and \
                i.outcome_s is not None and i.outcome_s < dl
            jobs.append({"key": i.key, "kind": "held", "arrival": i.reached_s,
                         "end": max(i.reached_s, i.outcome_s) if gone else dl, "deadline": not gone,
                         "risk_class": i.risk_class or "unknown"})
        else:
            # an alert lasts until it cleared by automation or its condition; one a person's own
            # control cleared would have stayed until somebody answered it
            end = i.outcome_s if i.outcome_s is not None and not cleared_by_person(i) else horizon
            if end > i.reached_s:
                jobs.append({"key": i.key, "kind": "alert", "arrival": i.reached_s, "end": end, "deadline": False,
                             "risk_class": None})
    # pattern cards that reached Needs you, as the console showed them (flood.cards_of)
    source = "none"
    if inbox:
        acks: dict[str, float] = {}
        for a in m.alert_acks:
            acks[a["key"]] = min(acks.get(a["key"], float("inf")), float(a["t"]))
        for d in decisions:
            if d.get("action") == "ack" and not d.get("dropped") and isinstance(d.get("t_s"), (int, float)):
                acks[str(d.get("item"))] = min(acks.get(str(d.get("item")), float("inf")), float(d["t_s"]))
        open_: dict[str, float] = {}
        for snap in list(inbox) + [None]:
            t = horizon if snap is None else float(snap.get("t_s") or 0.0)
            cs = {} if snap is None else {k: v for k, v in cards_of(snap, {a for a, ta in acks.items() if ta <= t}).items()
                                          if v[0] == "pattern" and v[1] == "needs"}
            for k in list(open_):
                if k not in cs:
                    a = open_.pop(k)
                    if t > a:
                        jobs.append({"key": "incident:" + k[4:], "kind": "pattern", "arrival": a, "end": t,
                                     "deadline": False, "risk_class": None})
            for k in cs:
                open_.setdefault(k, t)
        source = "inbox.jsonl: pattern cards in Needs you, from entering it to leaving it"
    else:
        # no record of the Inbox: the incidents the arm worked on, from when it began on each
        first: dict[str, float] = {}
        for d in decisions:
            k = str(d.get("item") or "")
            if k.startswith("incident:") and isinstance(d.get("started_s"), (int, float)):
                first[k] = min(first.get(k, float("inf")), float(d["started_s"]))
        for k, a in first.items():
            jobs.append({"key": k, "kind": "pattern", "arrival": a, "end": horizon, "deadline": False,
                         "risk_class": None})
        if first:
            source = "decisions.jsonl: the incidents the arm worked on, from when it began on each (no inbox.jsonl)"
    # the arm's handling, per item it worked on
    share = _shares(decisions)
    alert_rounds: dict[str, list[tuple[float, str]]] = {}
    for i in m.items:
        if i.cls == "alert" and i.reached_s is not None:
            alert_rounds.setdefault(i.key.split("#", 1)[0], []).append((i.t_s, i.key))
    per_item: dict[str, float] = {}
    for k, d in enumerate(decisions):
        if d.get("dropped"):
            continue
        h = share.get(k, d.get("handling_s"))
        # a line the arm spent no time on counts as that: a script that acknowledges in no time
        if not isinstance(h, (int, float)) or h < 0:
            continue
        key = str(d.get("item") or "")
        if key.startswith("alert:") and key in alert_rounds:
            # the round of the alert that was up when the arm worked on it
            t = float(d.get("t_s") or 0.0)
            rs = sorted(alert_rounds[key])
            key = next((r for ts, r in reversed(rs) if ts <= t + 1.0), rs[0][1])
        per_item[key] = per_item.get(key, 0.0) + float(h)
    pools: dict[str, list[float]] = {k: [] for k in KINDS}
    for key, h in sorted(per_item.items()):
        kind = "held" if key.startswith("intent:") else "pattern" if key.startswith("incident:") else "alert"
        pools[kind].append(h)
    jobs.sort(key=lambda j: (j["arrival"], j["key"]))
    return jobs, pools, source


def _rank(xs: list[int], q: float) -> int:
    """The nearest-rank quantile of whole numbers (people come whole)."""
    s = sorted(xs)
    return s[max(0, min(len(s) - 1, math.ceil(q * len(s)) - 1))]


def _ceilings(costs: dict[str, Any] | None) -> dict[str, Any] | None:
    st = (costs or {}).get("staffing") or {}
    u = st.get("utilisation_ceiling")
    if not isinstance(u, dict) or not all(isinstance(u.get(k), (int, float)) for k in ("low", "central", "high")):
        return None
    return {"low": float(u["low"]), "central": float(u["central"]), "high": float(u["high"]),
            "source": st.get("utilisation_source")}


def compute_staffing(m: Model, decisions: list[dict[str, Any]], inbox: list[dict[str, Any]] | None,
                     run: dict[str, Any], costs: dict[str, Any] | None, vehicles: int | None,
                     oversight: dict[str, Any]) -> dict[str, Any]:
    """`staffing` (METRICS.md 9.3): the least people at which the computable marks are met."""
    horizon = m.end_s
    ceil = _ceilings(costs)
    if horizon <= 0:
        return {"available": False, "reason": "the run has no length"}
    if ceil is None:
        return {"available": False, "reason": "the cost list has no [staffing] utilisation_ceiling (low, central, high)"}
    if run.get("clock") != "charged":
        return {"available": False, "reason": f"the clock was `{run.get('clock')}`: the arm's handling took no simulated "
                                              "time, so there is no service time to staff for"}
    jobs, pools, pattern_source = workload(m, decisions, inbox, run)
    every = [h for k in KINDS for h in pools[k]]
    if not any(h > 0 for h in every):
        return {"available": False, "reason": "the arm charged no handling time (nobody answered): there is no service "
                                              "time to staff for", "items": len(jobs)}
    if not jobs:
        return {"available": False, "reason": "nothing reached the person"}
    draw_from = {k: (pools[k] if pools[k] else every) for k in KINDS}
    rng = random.Random(SEED)
    services = [[rng.choice(draw_from[j["kind"]]) for j in jobs] for _ in range(REPLICATIONS)]
    tup = [(float(j["arrival"]), float(j["end"]), bool(j["deadline"])) for j in jobs]
    # every held order of a class is in its denominator (one withdrawn before its deadline too, as
    # section 3.3 counts it); only one whose deadline passed unanswered is in the numerator
    classes = sorted({j["risk_class"] for j in jobs if j["kind"] == "held"})
    by_class = {c: [k for k, j in enumerate(jobs) if j["kind"] == "held" and j["risk_class"] == c] for c in classes}
    held = [k for k, j in enumerate(jobs) if j["kind"] == "held"]
    dec_alerts = [k for k, j in enumerate(jobs) if j["kind"] == "alert"]

    def run_c(c: int) -> list[dict[str, Any]]:
        out = []
        for r in range(REPLICATIONS):
            fate, busy = simulate_pool(tup, services[r], c, horizon)
            out.append({"un": {cl: sum(1 for k in ks if fate[k] == "expired") for cl, ks in by_class.items()},
                        "util": busy / (c * horizon),
                        "alerts_gone": sum(1 for k in dec_alerts if fate[k] == "gone"),
                        "held_gone": sum(1 for k in held if fate[k] == "gone")})
        return out
    # the floor: every item taken up the moment it reached the person (as many people as items)
    floor_runs = run_c(len(jobs))
    floor = {cl: sum(x["un"][cl] for x in floor_runs) / (len(ks) * REPLICATIONS) for cl, ks in by_class.items()}
    rep_floor = [{cl: x["un"][cl] / len(ks) for cl, ks in by_class.items()} for x in floor_runs]
    marks = []
    for cl in classes:
        mk = MARK_UNANSWERED.get(cl)
        marks.append({"mark": f"held orders unanswered at their deadline, {cl}", "class": cl, "at_most": mk,
                      "items": len(by_class[cl]), "floor": round(floor[cl], 4),
                      "staffing_can_meet": None if mk is None else floor[cl] <= mk + 1e-12,
                      **({"why_not": "no pass mark for this class"} if mk is None else
                         {} if floor[cl] <= mk + 1e-12 else
                         {"why_not": "some of these orders reach the person with less time to their deadline than "
                                     "handling them takes: no number of people answers them"})})
    live = {x["class"]: x["at_most"] for x in marks if x["staffing_can_meet"]}
    rows: list[dict[str, Any]] = []
    rep_least: list[int | None] = [None] * REPLICATIONS
    for c in range(1, C_MAX + 1):
        res = run_c(c)
        pooled = {cl: sum(x["un"][cl] for x in res) / (len(by_class[cl]) * REPLICATIONS) for cl in classes}
        util = sum(x["util"] for x in res) / REPLICATIONS
        marks_met = all(pooled[cl] <= mk + 1e-12 for cl, mk in live.items())
        for r, x in enumerate(res):
            if rep_least[r] is None and x["util"] <= ceil["central"] + 1e-12 and all(
                    x["un"][cl] / len(by_class[cl]) <= max(mk, rep_floor[r][cl]) + 1e-12 for cl, mk in live.items()):
                rep_least[r] = c
        rows.append({"people": c, "unanswered_by_class": {cl: round(v, 4) for cl, v in pooled.items()},
                     "utilisation": round(util, 4), "marks_met": marks_met,
                     "alerts_gone_before_anyone_took_them_up": (round(sum(x["alerts_gone"] for x in res)
                                                                      / (len(dec_alerts) * REPLICATIONS), 4)
                                                                if dec_alerts else None)})
        if marks_met and util <= ceil["low"] + 1e-12 and all(x is not None for x in rep_least):
            break

    def least(ceiling: float) -> int | None:
        return next((r["people"] for r in rows if r["marks_met"] and r["utilisation"] <= ceiling + 1e-12), None)
    by_ceiling = {k: least(ceil[k]) for k in ("low", "central", "high")}
    got = [x for x in rep_least if x is not None]
    capped = len(got) < REPLICATIONS or by_ceiling["low"] is None
    reps = ({"p5": _rank(got, 0.05), "p50": _rank(got, 0.5), "p95": _rank(got, 0.95),
             "replications_not_met_by_the_most_tried": REPLICATIONS - len(got)} if got else None)
    central = by_ceiling["central"]
    lows = [x for x in (by_ceiling["high"], (reps or {}).get("p5")) if x is not None]
    highs = [x for x in (by_ceiling["low"], (reps or {}).get("p95")) if x is not None]
    need = {"central": central, "low": min(lows) if lows else None, "high": max(highs) if highs else None,
            "by_ceiling": {f"{ceil[k]:g}": v for k, v in by_ceiling.items()}, "over_replications": reps,
            **({"reason": f"the marks were not met with up to {C_MAX} people"} if central is None else {}),
            "capped": capped}

    def vpp(p: Any) -> float | None:
        return round(vehicles / p, 2) if vehicles and isinstance(p, (int, float)) and p > 0 else None
    q = (oversight or {}).get("quality") or {}
    svc = {k: {"n": len(v), "mean": round(sum(v) / len(v), 2) if v else None, "p50": quantile(v, 0.5),
               "p90": quantile(v, 0.9),
               "source": ("the arm's handling of items of this kind" if v else
                          "none of this kind: drawn from the arm's handling of every kind")} for k, v in pools.items()}
    return {
        "available": True,
        "method": ("trace-driven: the items that reached the person at the times they reached, each held order with "
                   "its deadline, each alert and pattern card until it went; c people on one Inbox, each taking the "
                   "item that ends soonest; service times resampled from the arm's handling of items of the same kind; "
                   f"{REPLICATIONS} replications, seed {SEED}"),
        "seed": SEED, "replications": REPLICATIONS,
        "items": {"held": sum(1 for j in jobs if j["kind"] == "held"), "alerts": len(dec_alerts),
                  "pattern_cards": sum(1 for j in jobs if j["kind"] == "pattern"), "total": len(jobs),
                  "held_by_risk_class": {cl: len(ks) for cl, ks in by_class.items()},
                  "pattern_cards_from": pattern_source},
        "service_s": svc,
        "marks": marks,
        "marks_not_computed": ("the meaningful fraction and planted errors caught need reading and the truth, which "
                               "a queue cannot give; tier 1 harms are counted apart (section 4)"),
        "utilisation_ceiling": ceil,
        "by_people": rows,
        "people_needed": need,
        "vehicles": vehicles,
        "vehicles_per_person_needed": {"central": vpp(central), "low": vpp(need["high"]), "high": vpp(need["low"])},
        "as_run": {"people": run.get("operators"), "unanswered_at_deadline": (q.get("expiry") or {}).get("rate"),
                   "utilisation": q.get("utilisation"),
                   "note": "the run's own unanswered share counts the orders the arm read and chose to leave; the model "
                           "answers every item it takes up, so its unanswered share is capacity alone"},
        "limits": ("the run was flown with one person, so the throughput lost waiting for that person is still in its "
                   "value and its bottom line; a pool of people on one Inbox is a queueing assumption, not something "
                   "the run did (no hand-offs, no shared picture, no second console); service times are the arm's, a "
                   "script's or a model's, not a person's"),
    }


__all__ = ["simulate_pool", "workload", "compute_staffing"]
