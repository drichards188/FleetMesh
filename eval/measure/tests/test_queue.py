"""The queueing baseline (METRICS.md section 9): the simulation against hand-computed traces and
against the Pollaczek-Khinchine mean wait, and the prediction for a synthetic run."""

import random

import pytest

from eval.measure import compute
from eval.measure.queue import (dispersion, pk_mean_wait, poisson_arrivals, replicate, service_samples, simulate)

from .logkit import Log

INF = float("inf")


def test_deadline_in_service_by_hand():
    # three orders 1 s apart, each with a 15 s window, 10 s to answer: the first is answered at 10;
    # the second starts at 10, would end at 20, past its deadline 16: unanswered, the server busy to 16;
    # the third starts at 16, would end at 26, past 17: unanswered at 17
    r = simulate([(0, 15), (1, 16), (2, 17)], lambda: 10.0, 1000.0)
    assert (r["answered"], r["expired"], r["expired_in_service"]) == (1, 2, 2)
    assert r["busy_s"] == pytest.approx(10 + 6 + 1)
    assert r["waits"] == [0.0, 9.0, 14.0] and r["responses"] == [10.0]
    assert r["queue_area"] == pytest.approx(10 + 15 + 15) and r["queue_max"] == 3


def test_expires_while_waiting_and_soonest_deadline_first():
    r = simulate([(0, 100), (1, 5)], lambda: 10.0, 1000.0)
    assert (r["answered"], r["expired"], r["expired_in_service"]) == (1, 1, 0)
    assert r["busy_s"] == pytest.approx(10.0)
    # at 10 the server takes the order due at 30 before the one due at 500
    r = simulate([(0, 1000), (1, 500), (2, 30)], lambda: 10.0, 1000.0)
    assert r["waits"] == [0.0, 8.0, 19.0] and r["responses"] == [10.0, 18.0, 29.0]


def test_horizon_leaves_orders_open():
    r = simulate([(95, 400), (98, 99)], lambda: 10.0, 100.0)
    # the first is still in hand at 100 (open); the second's deadline 99 fell inside the run
    assert (r["answered"], r["expired"], r["open"]) == (0, 1, 1)
    assert r["busy_s"] == pytest.approx(5.0)


def test_md1_mean_wait_matches_pollaczek_khinchine():
    # M/D/1, lambda 1/20 a second, 10 s each: rho 0.5, mean wait 0.05 x 100 / (2 x 0.5) = 5 s
    assert pk_mean_wait(0.05, 10.0, 100.0) == pytest.approx(5.0)
    out = replicate(lambda rng: poisson_arrivals(rng, 0.05, 400_000.0, [INF]), [10.0], 400_000.0, 1, 7)
    assert out["unanswered_fraction"] == 0.0
    assert out["wait_s"]["mean"] == pytest.approx(5.0, rel=0.06)
    assert out["utilisation"] == pytest.approx(0.5, abs=0.01)
    assert pk_mean_wait(0.1, 10.0, 100.0) is None        # rho 1: no steady state


def test_mg1_mean_wait_matches_pollaczek_khinchine():
    # exponential service with mean 10 s: E[S^2] about 200, so about 10 s at lambda 0.05
    rng = random.Random(3)
    svc = [rng.expovariate(0.1) for _ in range(20000)]
    es, es2 = sum(svc) / len(svc), sum(s * s for s in svc) / len(svc)
    want = pk_mean_wait(0.05, es, es2)
    out = replicate(lambda r: poisson_arrivals(r, 0.05, 400_000.0, [INF]), svc, 400_000.0, 1, 11)
    assert out["wait_s"]["mean"] == pytest.approx(want, rel=0.1)


def test_deadlines_bound_the_queue_when_overloaded():
    # rho 2 with 60 s windows: at least half must go unanswered, and more do, because soonest deadline
    # first takes the order nearest its deadline, which often runs out in hand (as the script arm's does)
    out = replicate(lambda rng: poisson_arrivals(rng, 0.2, 20_000.0, [60.0]), [10.0], 20_000.0, 3, 1)
    assert out["unanswered_fraction"] > 0.5
    assert out["unanswered_in_service_fraction"] > 0.1
    assert out["utilisation"] > 0.95
    assert out["queue"]["mean"] > 1


def test_dispersion():
    regular = [k * 60.0 + 1 for k in range(60)]
    assert dispersion(regular, 3600.0, 60)["index"] == 0.0
    bursty = [5.0] * 30 + [1805.0] * 30
    d = dispersion(bursty, 3600.0, 60)
    assert d["index"] > 20
    assert dispersion([], 3600.0, 60)["index"] is None
    assert dispersion([1.0], 60.0, 60)["index"] is None        # one window: no variance


def test_service_samples():
    batch = {"calls": 1, "call_ids": [4], "charge_s": 12.0}
    ds = [
        {"item": "intent:1", "action": "approve", "handling_s": 10.0},
        {"item": "intent:2", "action": "approve", "handling_s": 4.0, "dropped": "left the Inbox"},
        {"item": "intent:3", "action": "leave", "handling_s": 12.0, "model": batch},
        {"item": "intent:4", "action": "reject", "handling_s": 12.0, "model": batch},
        {"item": "intent:3", "action": "reject", "handling_s": 5.0, "model": {"calls": 1, "call_ids": [5]}},
        {"item": "alert:x", "action": "ack", "handling_s": 3.0},
    ]
    vals, src = service_samples(ds)
    # intent:1 10 s; intent:2 dropped; intent:3 half of call 4 plus call 5; intent:4 half of call 4
    assert sorted(vals) == [6.0, 10.0, 11.0]
    assert "handling" in src
    vals, src = service_samples([])
    assert vals == [10.0] and src.startswith("default")


def _held_run(tmp_path, n, gap, handled=True):
    log = Log()
    log.run_event()
    ds = []
    for k in range(n):
        t = 100.0 + k * gap
        log.job(t, f"p-{k}")
        log.intent(t, k + 1, "deliver", parcel=f"p-{k}", held=["SEP_MARGINAL"], expire_in_s=300.0)
        if not handled:
            log.expire(t + 300.0, k + 1)
        else:
            log.approve(t + 10, k + 1)
            ds.append({"t_s": t + 10, "seen_s": t, "item": f"intent:{k + 1}", "action": "approve", "status": 200,
                       "handling_s": 10.0, "started_s": t})
    run = {"clock": "charged", "arm": "approve-all" if handled else "silent",
           "operator": {"kind": "script" if handled else "none"}, "operators": 1 if handled else 0}
    return compute(log.write(tmp_path / f"r{n}{handled}", run=run, decisions=ds), write=False)


def test_prediction_for_a_run(tmp_path):
    m = _held_run(tmp_path, 12, 300.0)
    q = m["queue"]
    assert q["available"] and q["seed"] == 1
    assert q["inputs"]["arrival_rate_per_h"] == pytest.approx(12.0)
    assert q["inputs"]["service_s"]["mean"] == 10.0
    assert q["inputs"]["deadline_window_s"]["mean"] == 300.0
    assert q["inputs"]["offered_load"] == pytest.approx(12 * 10 / 3600, abs=1e-4)
    # evenly spaced, 10 s each: the trace never waits, and nothing goes unanswered
    assert q["trace"]["unanswered_fraction"] == 0.0 and q["trace"]["wait_s"]["mean"] == 0.0
    assert q["trace"]["utilisation"] == pytest.approx(120 / 3600, abs=1e-4)
    assert q["observed"]["unanswered_fraction"] == 0.0 and q["observed"]["held_reached"] == 12
    assert [d["index"] for d in q["arrival_dispersion"]][1] < 1      # regular, not Poisson
    # the same run gives the same prediction
    assert _held_run(tmp_path, 12, 300.0)["queue"] == q


def test_silent_run_uses_the_default_service(tmp_path):
    q = _held_run(tmp_path, 6, 400.0, handled=False)["queue"]
    assert q["inputs"]["service_s"]["source"].startswith("default")
    assert "nobody was on duty" in q["note"]
    assert q["observed"]["unanswered_fraction"] == 1.0
