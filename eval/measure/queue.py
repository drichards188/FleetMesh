"""The queueing baseline (evaluation.md section 3.2; METRICS.md section 9): what queueing alone
predicts the person's queue of held orders would do, beside what it did.

One server answers held orders one at a time, soonest deadline first (the order the inbox lists
them in). An order waits until its deadline; one whose deadline passes while it waits leaves
unanswered, and one whose deadline passes while it is being handled (or falls at the instant of
its answer, which the bridge settles first) is unanswered too, the server having spent the time
up to the deadline on it (as the script arm does). The prediction is
a seeded discrete-event simulation of that queue, fed with the run's own numbers:

- **Poisson**: arrivals a Poisson process at the run's measured rate of held orders reaching the
  person, each with a deadline window resampled from the run's own, each service time resampled
  from the arm's handling times; M/G/1 with deadlines (customers who leave when it passes).
- **Trace**: the run's own arrival times and deadlines, the service times resampled the same way.

The gap between the two is what the arrivals' burstiness does; the gap between the trace and the
observed queue is what the model leaves out (orders withdrawn or voided while waiting, the arm
seeing the inbox only at its stops, a model deciding several orders in one call).
"""

from __future__ import annotations

import heapq
import math
import random
from typing import Any, Callable, Sequence

from .model import Model
from .stats import quantile

SEED = 1
REPLICATIONS = 200
DEFAULT_SERVICE_S = 10.0
DEFAULT_WINDOW_S = 300.0
DISPERSION_WINDOWS_S = (60, 300)


def simulate(arrivals: Sequence[tuple[float, float]], service: Callable[[], float], horizon: float) -> dict[str, Any]:
    """One replication: `arrivals` are (time, deadline) in seconds, `service()` draws a service
    time. Single server, soonest deadline first, deadlines binding until the answer. Returns each
    customer's fate and the time-weighted queue (orders waiting or in hand, as the inbox shows
    them pending)."""
    arr = sorted(arrivals)
    n = len(arr)
    heap: list[tuple[float, float, int]] = []
    i = 0
    now = 0.0
    busy = 0.0
    waits: list[float] = []
    responses: list[float] = []
    leave = [math.inf] * n
    fate = ["open"] * n
    while True:
        if not heap:
            if i >= n:
                break
            now = max(now, arr[i][0])
        if now >= horizon:
            break
        while i < n and arr[i][0] <= now:
            heapq.heappush(heap, (arr[i][1], arr[i][0], i))
            i += 1
        while heap and heap[0][0] <= now:
            dl, _, k = heapq.heappop(heap)
            fate[k], leave[k] = "expired_waiting", dl
        if not heap:
            continue
        dl, t_arr, k = heapq.heappop(heap)
        s = max(0.0, float(service()))
        end = now + s
        waits.append(now - t_arr)
        if end >= dl and dl <= horizon:
            # the deadline came first (or at the same instant, which the bridge settles first):
            # unanswered, and the server spent the time up to it
            busy += min(dl, horizon) - min(now, horizon)
            fate[k], leave[k] = "expired_in_service", dl
            now = dl
        elif end > horizon:
            # still in hand when the run ends: open, as the log would show it
            busy += horizon - now
            now = end
        else:
            busy += min(end, horizon) - min(now, horizon)
            fate[k], leave[k] = "answered", end
            responses.append(end - t_arr)
            now = end
    # those still waiting at the horizon: unanswered if their deadline fell inside the run
    for dl, _, k in heap:
        if dl <= horizon:
            fate[k], leave[k] = "expired_waiting", dl
    for k in range(i, n):
        if arr[k][1] <= horizon:
            fate[k], leave[k] = "expired_waiting", arr[k][1]
    area = sum(max(0.0, min(leave[k], horizon) - arr[k][0]) for k in range(n))
    # the most pending at once
    ev = sorted([(arr[k][0], 1) for k in range(n)] + [(min(leave[k], horizon), -1) for k in range(n)],
                key=lambda e: (e[0], e[1]))
    q = qmax = 0
    for _, d in ev:
        q += d
        qmax = max(qmax, q)
    return {"n": n, "answered": fate.count("answered"),
            "expired": fate.count("expired_waiting") + fate.count("expired_in_service"),
            "expired_in_service": fate.count("expired_in_service"), "open": fate.count("open"),
            "busy_s": busy, "queue_area": area, "queue_max": qmax, "waits": waits, "responses": responses}


def poisson_arrivals(rng: random.Random, rate: float, horizon: float, windows: Sequence[float]) -> list[tuple[float, float]]:
    out = []
    t = 0.0
    if rate <= 0:
        return out
    while True:
        t += rng.expovariate(rate)
        if t >= horizon:
            return out
        out.append((t, t + rng.choice(windows)))


def replicate(make_arrivals: Callable[[random.Random], list[tuple[float, float]]], services: Sequence[float],
              horizon: float, reps: int, seed: int) -> dict[str, Any]:
    """`reps` seeded replications pooled: fractions and waits over every customer of every
    replication, utilisation and queue as the mean over replications."""
    rng = random.Random(seed)
    tot_n = tot_exp = tot_ans = tot_svc = 0
    waits: list[float] = []
    resp: list[float] = []
    util = qmean = qmax = 0.0
    fixed = len(set(services)) <= 1
    for _ in range(reps):
        arr = make_arrivals(rng)
        r = simulate(arr, (lambda: services[0]) if fixed else (lambda: rng.choice(services)), horizon)
        tot_n += r["n"]
        tot_exp += r["expired"]
        tot_svc += r["expired_in_service"]
        tot_ans += r["answered"]
        waits += r["waits"]
        resp += r["responses"]
        util += r["busy_s"] / horizon
        qmean += r["queue_area"] / horizon
        qmax += r["queue_max"]
    return {
        "replications": reps,
        "arrivals_per_replication": round(tot_n / reps, 2),
        "utilisation": round(util / reps, 4),
        "unanswered_fraction": round(tot_exp / tot_n, 4) if tot_n else None,
        "unanswered_in_service_fraction": round(tot_svc / tot_n, 4) if tot_n else None,
        "answered_fraction": round(tot_ans / tot_n, 4) if tot_n else None,
        "wait_s": {"mean": _r(sum(waits) / len(waits) if waits else None), "p90": _r(quantile(waits, 0.9))},
        "response_s": {"mean": _r(sum(resp) / len(resp) if resp else None), "p90": _r(quantile(resp, 0.9))},
        "queue": {"mean": round(qmean / reps, 3), "max_mean": round(qmax / reps, 2)},
    }


def pk_mean_wait(rate: float, es: float, es2: float) -> float | None:
    """Pollaczek-Khinchine: the M/G/1 mean wait in queue with no deadlines, lambda E[S^2] / (2 (1 - rho));
    none when rho >= 1 (no steady state)."""
    rho = rate * es
    if rho >= 1:
        return None
    return rate * es2 / (2.0 * (1.0 - rho))


def dispersion(times: Sequence[float], end_s: float, window_s: float) -> dict[str, Any]:
    """Index of dispersion of arrival counts in tumbling windows from the run's start: variance over
    mean (1 for a Poisson process, above 1 when arrivals come in bursts)."""
    nwin = int(end_s // window_s)
    if nwin < 2:
        return {"window_s": window_s, "windows": nwin, "index": None}
    counts = [0] * nwin
    for t in times:
        k = int(t // window_s)
        if 0 <= k < nwin:
            counts[k] += 1
    mu = sum(counts) / nwin
    if mu == 0:
        return {"window_s": window_s, "windows": nwin, "index": None}
    var = sum((c - mu) ** 2 for c in counts) / (nwin - 1)
    return {"window_s": window_s, "windows": nwin, "mean": round(mu, 3), "variance": round(var, 3),
            "index": round(var / mu, 3)}


def service_samples(decisions: list[dict[str, Any]]) -> tuple[list[float], str]:
    """Each held order's service time from the arm's record: the simulated seconds charged to it,
    summed over every look the arm took at it (a model's call shared evenly among the orders it
    answered in that call). Dropped attempts (the order left the inbox while in hand) are left out:
    their time is cut short."""
    groups: dict[Any, list[int]] = {}
    for k, d in enumerate(decisions):
        mdl = d.get("model") if isinstance(d.get("model"), dict) else None
        if mdl and mdl.get("call_ids"):
            groups.setdefault(("call",) + tuple(mdl["call_ids"]), []).append(k)
    share: dict[int, float] = {}
    for ks in groups.values():
        h = decisions[ks[0]].get("handling_s")
        if isinstance(h, (int, float)):
            for k in ks:
                share[k] = float(h) / len(ks)
    per_item: dict[str, float] = {}
    for k, d in enumerate(decisions):
        item = str(d.get("item") or "")
        if not item.startswith("intent:") or d.get("dropped"):
            continue
        if d.get("action") not in ("approve", "reject", "leave"):
            continue
        h = share.get(k, d.get("handling_s"))
        if isinstance(h, (int, float)) and h > 0:
            per_item[item] = per_item.get(item, 0.0) + float(h)
    vals = [v for _, v in sorted(per_item.items())]
    if vals:
        return vals, "the arm's handling times (decisions.jsonl), per held order"
    return [DEFAULT_SERVICE_S], (f"default: {DEFAULT_SERVICE_S:g} s fixed (the arm charged no handling time: "
                                 "nobody answered, or the clock was paused)")


def compute_queue(m: Model, decisions: list[dict[str, Any]], oversight: dict[str, Any],
                  clock: str | None = "charged") -> dict[str, Any]:
    """The prediction for the run beside what was observed (METRICS.md section 9)."""
    held = sorted((i for i in m.items if i.cls == "held" and i.reached_s is not None), key=lambda i: (i.reached_s, i.key))
    horizon = m.end_s
    if horizon <= 0:
        return {"available": False, "reason": "the run has no length"}
    times = [i.reached_s for i in held]
    windows = [i.deadline_s - i.reached_s for i in held if i.deadline_s is not None and i.deadline_s > i.reached_s]
    window_source = "the run's own deadline windows (deadline less reaching the person)"
    if not windows:
        pol = (m.run_started or {}).get("policy") or {}
        ex = (pol.get("approval") or {}).get("expire_s") if isinstance(pol.get("approval"), dict) else None
        windows = [float(ex) if isinstance(ex, (int, float)) and ex > 0 else DEFAULT_WINDOW_S]
        window_source = ("the policy's approval deadline" if isinstance(ex, (int, float)) and ex > 0
                         else f"default {DEFAULT_WINDOW_S:g} s")
    services, service_source = service_samples(decisions)
    rate = len(held) / horizon
    es = sum(services) / len(services)
    es2 = sum(s * s for s in services) / len(services)
    q = oversight["quality"]
    ld = oversight["load"]
    operators = (oversight.get("exposure") or {}).get("operators")
    observed = {
        "held_reached": len(held),
        "unanswered_fraction": (q.get("expiry") or {}).get("rate"),
        "utilisation": q.get("utilisation"),
        "response_s": {"mean": (q.get("latency_s") or {}).get("mean"), "p90": (q.get("latency_s") or {}).get("p90")},
        "queue": {"mean": (ld.get("queue") or {}).get("mean"), "max": (ld.get("queue") or {}).get("max")},
        "withdrawn_or_voided": sum((q.get("outcomes") or {}).get(k, 0) for k in ("withdrawn", "voided")),
    }
    notes = []
    if operators == 0:
        notes.append("nobody was on duty (operators 0): the prediction is for one person answering at the stated service "
                     "time; the observed queue had no server, so every held order ran to its deadline")
    if clock != "charged" and decisions:
        notes.append(f"the clock was `{clock}`: the arm's decisions took no simulated time, so the observed queue was "
                     "served at once and is not what the prediction models")
    note = "; ".join(notes) or None
    trace_arr = [(i.reached_s, i.deadline_s if i.deadline_s is not None else i.reached_s + windows[0]) for i in held]
    fixed = len(set(services)) <= 1
    return {
        "available": True,
        "method": ("seeded discrete-event simulation: one server, soonest deadline first, an order unanswered when its "
                   "deadline passes before its answer; Poisson arrivals at the measured rate (and, apart, the run's own "
                   "arrival times), deadline windows and service times resampled from the run"),
        "seed": SEED,
        "inputs": {
            "arrival_rate_per_h": round(rate * 3600.0, 3),
            "service_s": {"n": len(services), "mean": _r(es), "p50": _r(quantile(services, 0.5)),
                          "p90": _r(quantile(services, 0.9)), "source": service_source},
            "deadline_window_s": {"n": len(windows), "mean": _r(sum(windows) / len(windows)),
                                  "min": _r(min(windows)), "max": _r(max(windows)), "source": window_source},
            "offered_load": round(rate * es, 4),
        },
        "arrival_dispersion": [dispersion(times, horizon, w) for w in DISPERSION_WINDOWS_S],
        "analytic_no_deadline": {
            "mean_wait_s": _r(pk_mean_wait(rate, es, es2)),
            "formula": "Pollaczek-Khinchine, M/G/1 without deadlines: lambda E[S^2] / (2 (1 - rho)); null when rho >= 1",
        },
        "poisson": replicate(lambda rng: poisson_arrivals(rng, rate, horizon, windows), services, horizon, REPLICATIONS, SEED),
        "trace": replicate(lambda rng: list(trace_arr), services, horizon, 1 if fixed else REPLICATIONS, SEED),
        "observed": observed,
        **({"note": note} if note else {}),
    }


def _r(x: float | None, d: int = 2) -> float | None:
    return None if x is None else round(x, d)
