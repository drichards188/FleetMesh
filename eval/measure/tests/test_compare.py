"""compare (METRICS.md section 6) over synthetic run directories."""

import json

import pytest

from eval.measure import compare, compute
from eval.measure.__main__ import main
from eval.measure.report import html_compare, text_compare
from eval.measure.stats import bootstrap_mean_ci

from .logkit import MARINA, Log, sample, vehicle


def _run(root, name, variant, arm, seed, price_p1, approve, scenario="harbour-city", scale=1.0):
    """p-1 is held; approving it delivers it (earning its price), else it fails."""
    log = Log()
    log.job(0, "p-1", price=price_p1)
    log.job(0, "p-2", price=5.0)
    log.intent(10, 1, "deliver", parcel="p-1", held=["SEP_MARGINAL"])
    if approve:
        log.approve(20, 1)
        log.done(200, 1)
        log.delivered(200, "p-1")
    else:
        log.expire(310, 1)
        log.failed(311, "p-1", "expired", 1)
    log.intent(10, 2, "deliver", parcel="p-2")
    log.done(100, 2)
    log.delivered(100, "p-2")
    return log.write(root / name, run={"variant": variant, "arm": arm, "seed": seed, "scale": scale, "scenario": scenario,
                                       "operator": {"kind": "script" if approve else "none"}})


def test_paired_unpaired_counterfactual(tmp_path):
    for seed, price in ((1, 10.0), (2, 20.0), (3, 30.0)):
        _run(tmp_path, f"s{seed}", "base", "silent", seed, price, False)
        _run(tmp_path, f"a{seed}", "base", "approve-all", seed, price, True)
    c = compare([tmp_path])
    assert c["baseline"] == "base/silent"
    assert c["groups"] == {"base/approve-all": 3, "base/silent": 3}
    p = c["paired"]["harbour-city"]["base/approve-all"]
    assert p["pairs"] == 3
    v = p["value_per_operator_hour_usd"]
    assert v["n"] == 3 and v["diff"] == pytest.approx(20.0)
    lo, hi = bootstrap_mean_ci([10.0, 20.0, 30.0], 1, 2000)
    assert (v["lo"], v["hi"]) == (pytest.approx(lo), pytest.approx(hi))
    assert 10.0 <= v["lo"] <= v["hi"] <= 30.0
    assert c["bootstrap"]["seed"] == 1
    u = c["unpaired"]["harbour-city"]
    assert u["base/silent x1.0"]["value_per_operator_hour_usd"] == pytest.approx(5.0)
    assert u["base/approve-all x1.0"]["value_per_operator_hour_usd"] == pytest.approx(25.0)
    cf = c["counterfactual"]["harbour-city seed 2 scale 1.0"]
    assert [r["parcel"] for r in cf["parcels"]] == ["p-1"]
    row = cf["parcels"][0]
    assert row["base/approve-all"] == {"state": "on_time", "late_s": pytest.approx(-1600.0), "earned": 20.0, "held": ["approve"]}
    assert row["base/silent"]["state"] == "failed" and row["base/silent"]["held"] == ["expired"]
    assert c["flags"]["decided_by_script_or_model"] == 3


def test_scenarios_and_scales_never_pooled(tmp_path):
    _run(tmp_path, "h1", "base", "silent", 1, 10.0, False)
    _run(tmp_path, "w1", "base", "silent", 1, 10.0, False, scenario="wind-event")
    _run(tmp_path, "h2", "base", "silent", 1, 10.0, False, scale=2.0)
    _run(tmp_path, "h1a", "base", "approve-all", 1, 10.0, True)
    c = compare([tmp_path], baseline="base/silent")
    assert c["scenarios"] == ["harbour-city", "wind-event"]
    assert set(c["unpaired"]["harbour-city"]) == {"base/silent x1.0", "base/silent x2.0", "base/approve-all x1.0"}
    assert set(c["unpaired"]["wind-event"]) == {"base/silent x1.0"}
    p = c["paired"]["harbour-city"]["base/approve-all"]
    assert p["pairs"] == 1 and p["value_per_operator_hour_usd"]["lo"] is None     # one pair: no interval
    assert "wind-event" not in c["paired"] or not c["paired"]["wind-event"]
    sw = c["sweep"]["harbour-city base/silent"]
    assert [x["scale"] for x in sw] == [1.0, 2.0]
    with pytest.raises(ValueError):
        compare([tmp_path], baseline="nope/none")


def test_html_and_cli(tmp_path, capsys):
    _run(tmp_path, "s1", "base", "silent", 1, 10.0, False)
    _run(tmp_path, "a1", "base", "approve-all", 1, 10.0, True)
    out = tmp_path / "cmp.html"
    assert main(["compare", str(tmp_path), "--html", str(out), "--json", str(tmp_path / "cmp.json")]) == 0
    text = capsys.readouterr().out
    assert "SIMULATED" in text and "not evidence about people" in text
    h = out.read_text()
    assert h.startswith("<!DOCTYPE html>") and "<script" not in h and "http" not in h.split("<body>")[1]
    assert "not evidence about people" in h
    assert json.loads((tmp_path / "cmp.json").read_text())["baseline"] == "base/silent"
    assert html_compare(compare([tmp_path])) == h
    assert main(["run", str(tmp_path / "s1")]) == 0
    assert "VALUE" in capsys.readouterr().out
    assert (tmp_path / "s1" / "measures.json").exists()


def test_cache_is_keyed_on_the_inputs(tmp_path, monkeypatch):
    import eval.measure.cost as cost_mod
    d = _run(tmp_path, "s1", "base", "silent", 1, 10.0, False)
    cf = tmp_path / "costs.toml"
    cf.write_text('version = "a"\n')
    monkeypatch.setattr(cost_mod, "COSTS_PATH", cf)
    compare([tmp_path])
    m1 = json.loads((d / "measures.json").read_text())
    assert m1["cache_key"]["costs"] and m1["cache_key"]["inputs"]["audit.jsonl"] == m1["header"]["log_sha256"]
    # unchanged inputs: the file is reused as it is
    (d / "measures.json").write_text(json.dumps({**m1, "marker": 1}))
    compare([tmp_path])
    assert json.loads((d / "measures.json").read_text()).get("marker") == 1
    # a changed cost list recomputes
    cf.write_text('version = "b"\n')
    compare([tmp_path])
    m2 = json.loads((d / "measures.json").read_text())
    assert "marker" not in m2 and m2["header"]["cost_list"]["version"] == "b"
    # so does a changed input in the run directory
    (d / "measures.json").write_text(json.dumps({**m2, "marker": 2}))
    (d / "decisions.jsonl").write_text('{"t_s": 1.0, "item": "alert:x", "action": "ack"}\n')
    compare([tmp_path])
    assert "marker" not in json.loads((d / "measures.json").read_text())


def test_sweep_cost_queue_and_frontier(tmp_path):
    for scale in (1.0, 2.0, 4.0):
        truth = "".join(json.dumps(sample(t, [vehicle(u, *MARINA, platform="delivery_drone", in_air=False)
                                              for u in range(1, int(4 * scale) + 1)])) + "\n" for t in (0, 1800, 3600))
        for name, arm, approve in ((f"a{scale}", "approve-all", True), (f"s{scale}", "silent", False)):
            d = _run(tmp_path, name, "base", arm, 1, 10.0, approve, scale=scale)
            (d / "truth.jsonl").write_text(truth)
        # the silent arm: nobody on duty
        rj = tmp_path / f"s{scale}" / "run.json"
        rj.write_text(json.dumps({**json.loads(rj.read_text()), "operators": 0}))
    c = compare([tmp_path])
    sw = c["sweep"]["harbour-city base/approve-all"]
    assert [p["scale"] for p in sw] == [1.0, 2.0, 4.0]
    for k in ("cost_per_delivery_usd", "operator_cost_per_delivery_usd", "margin_per_operator_hour_usd",
              "margin_per_run_hour_usd", "value_per_hour_usd", "unanswered_observed", "unanswered_predicted_poisson",
              "unanswered_predicted_trace", "arrival_dispersion_300s", "deliveries_per_vehicle_hour"):
        assert k in sw[0]
    assert sw[0]["cost_per_delivery_usd"] is not None and sw[0]["operator_share_of_cost"] > 0
    silent = c["sweep"]["harbour-city base/silent"]
    # nobody on duty: every per-operator-hour figure is null, every per-run-hour figure is not
    assert silent[0]["value_per_operator_hour_usd"] is None and silent[0]["margin_per_operator_hour_usd"] is None
    assert silent[0]["value_per_hour_usd"] is not None and silent[0]["margin_per_run_hour_usd"] is not None
    assert silent[0]["operator_cost_per_delivery_usd"] == 0.0
    keys = [h["key"] for h in c["headline"]]
    for k in ("cost_per_delivery_usd", "margin_per_run_hour_usd", "items_per_hour", "held_per_hour", "decisions_per_hour",
              "reference_agree", "reference_disagree", "reference_unanswered", "tier_1_without_proxy",
              "queue_poisson_unanswered"):
        assert k in keys
    h = html_compare(c)
    assert "<svg" in h and "vehicles per operator" in h and "<script" not in h
    assert "per run-hour" in h
    t = text_compare(c)
    assert "SWEEP harbour-city base/approve-all: value and cost" in t and "load and the queueing baseline" in t


def test_reference_counts_in_the_headline():
    from eval.measure.compare import _ref
    assert _ref({"reference": {"produced": 2, "agree": 3, "disagree": 1, "unanswered": 0}}, "agree") == 3
    # no reference item produced: null, not zero
    assert _ref({"reference": {"produced": 0, "agree": 0}}, "agree") is None
    assert _ref({}, "agree") is None


def test_model_spend_by_group(tmp_path):
    for seed, usd in ((1, 0.5), (2, 1.5)):
        d = _run(tmp_path, f"m{seed}", "base", "ai", seed, 10.0, True)
        rj = d / "run.json"
        spend = {"calls": 10 * seed, "tokens": 1000 * seed, "output_tokens": 100, "usd": usd, "charge_s": 60.0 * seed,
                 "wall_s": 30.0, "usd_is": "the CLI's own estimate"}
        officer = {"wakes": 5, "turns": 5, "model_calls": 12, "tokens": 9000, "output_tokens": 300, "usd": 2.0 * seed,
                   "charge_s": 40.0, "wall_s": 41.0, "usd_is": "the CLI's own estimate"}
        rj.write_text(json.dumps({**json.loads(rj.read_text()), "operator": {"kind": "model"}, "model_spend": spend,
                                  **({"officer_spend": officer, "officer": {"id": "agent-watch", "kind": "model"}}
                                     if seed == 2 else {})}))
    c = compare([tmp_path])
    sp = c["spend"]["harbour-city"]["base/ai"]["operator"]
    assert sp["runs"] == 2 and sp["calls"] == 15 and sp["usd"] == pytest.approx(1.0)
    assert sp["charge_s"] == pytest.approx(90.0) and sp["usd_per_run_hour"] == pytest.approx(1.0)
    off = c["spend"]["harbour-city"]["base/ai"]["officer"]
    assert off["runs"] == 1 and off["usd"] == pytest.approx(4.0) and off["turns"] == 5 and off["calls"] is None
    # never added to operating cost
    for p in (tmp_path / "m1", tmp_path / "m2"):
        m = compute(p, write=False)
        assert "model" not in str(m["cost"]["components_usd"]) and m["spend"]["by_actor"]["operator"]["usd"] in (0.5, 1.5)
    t = text_compare(c)
    assert "MODEL SPEND BY ACTOR" in t and "officer" in t


def test_run_html(tmp_path, capsys):
    from eval.measure.report import html_run
    d = _run(tmp_path, "a1", "base", "approve-all", 1, 10.0, True)
    out = tmp_path / "run.html"
    assert main(["run", str(d), "--no-write", "--html", str(out)]) == 0
    capsys.readouterr()
    h = out.read_text()
    assert h.startswith("<!DOCTYPE html>") and "<script" not in h and "http" not in h.split("<body>")[1]
    for part in ("Value", "Operating cost", "Oversight", "Queueing baseline", "Harm and precursors", "not evidence about people"):
        assert part in h
    assert html_run(compute(d, write=False)) == h
    # several runs: one file each in a directory
    _run(tmp_path, "s1", "base", "silent", 1, 10.0, False)
    assert main(["run", str(d), str(tmp_path / "s1"), "--no-write", "--html", str(tmp_path / "pages")]) == 0
    assert sorted(p.name for p in (tmp_path / "pages").iterdir()) == ["a1.html", "s1.html"]
