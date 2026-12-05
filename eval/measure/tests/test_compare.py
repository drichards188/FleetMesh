"""compare (METRICS.md section 6) over synthetic run directories."""

import json

import pytest

from eval.measure import compare
from eval.measure.__main__ import main
from eval.measure.report import html_compare
from eval.measure.stats import bootstrap_mean_ci

from .logkit import Log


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
