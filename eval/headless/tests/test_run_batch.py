"""The batch (eval/headless/batch.py) without running an episode: what it plans, the command line
each run gets, and that a run already done is skipped."""

from __future__ import annotations

import argparse
import json

import pytest

from eval.headless import batch


def args(**kw) -> argparse.Namespace:
    base = dict(config=None, scenarios=None, seeds=None, scales=None, arms=None, variant=None, policy=None, sets=[],
                set_new=False, envs=[], out=None, parallel=None, parallel_ai=None, baseline=None, force=False,
                no_measure=False, allow_other_auth=False, no_keep_prompts=False)
    base.update({k: None for k in batch.RUN_KEYS + batch.AI_KEYS})
    base.update(kw)
    return argparse.Namespace(**base)


def test_seeds():
    assert batch.parse_seeds("1-3,7") == [1, 2, 3, 7]
    assert batch.parse_seeds([11, "12-13"]) == [11, 12, 13]
    assert batch.parse_seeds(None) is None
    with pytest.raises(ValueError):
        batch.parse_seeds("5-1")


def test_a_config_file_and_the_command_line(tmp_path):
    f = tmp_path / "b.toml"
    f.write_text('scenarios = ["harbour-city", "coastal-boat"]\nseeds = "1-2"\nscales = [0.5]\n'
                 'arms = ["silent", "ai"]\nend_s = 600\n[ai]\nbackend = "fake"\n'
                 '[[variant]]\nname = "base"\n[[variant]]\nname = "m85"\nset = { "risk.marginal_from" = 0.85 }\n')
    cfg = batch.load_config(args(config=str(f), out=str(tmp_path / "out"), end_s=900.0))
    assert cfg["run"]["end_s"] == 900.0  # the command line wins
    jobs = batch.plan(cfg)
    assert len(jobs) == 2 * 2 * 2 * 1 * 2
    assert jobs[0].label == "base/silent/harbour-city-s1-x0.5"
    m85_ai = next(j for j in jobs if j.variant.name == "m85" and j.arm == "ai")
    argv = batch.argv_of(m85_ai, cfg, slot=3)
    assert argv[argv.index("--set") + 1] == "risk.marginal_from=0.85"
    assert argv[argv.index("--backend") + 1] == "fake"
    assert argv[argv.index("--port-slot") + 1] == "3"
    assert argv[argv.index("--end-s") + 1] == "900.0"
    silent = next(j for j in jobs if j.arm == "silent")
    assert "--backend" not in batch.argv_of(silent, cfg, slot=0)


def test_default_seeds_are_the_scenarios_own(tmp_path):
    cfg = batch.load_config(args(scenarios="harbour-city", arms="silent", out=str(tmp_path)))
    assert [j.seed for j in batch.plan(cfg)] == [11]


def test_a_variant_from_the_command_line(tmp_path):
    cfg = batch.load_config(args(variant="strict", policy="sim/policy-strict.toml", sets=["risk.marginal_from=0.9"],
                                 out=str(tmp_path)))
    (v,) = cfg["variants"]
    assert (v.name, v.policy, v.sets) == ("strict", "sim/policy-strict.toml", {"risk.marginal_from": 0.9})


def test_bad_configs_are_refused(tmp_path):
    with pytest.raises(ValueError):
        batch.load_config(args(arms="silent,approve-some", out=str(tmp_path)))
    with pytest.raises(ValueError):
        batch.load_config(args(parallel=99, out=str(tmp_path)))
    f = tmp_path / "b.toml"
    f.write_text('arms = ["silent"]\nwat = 1\n')
    with pytest.raises(ValueError):
        batch.load_config(args(config=str(f)))


def test_a_run_already_done_is_skipped(tmp_path, monkeypatch):
    cfg = batch.load_config(args(scenarios="harbour-city", arms="silent,approve-all", out=str(tmp_path)))
    for j in batch.plan(cfg):
        j.out.mkdir(parents=True)
        (j.out / "run.json").write_text(json.dumps({"ok": True}))
    started = []
    monkeypatch.setattr(batch.subprocess, "Popen", lambda *a, **k: started.append(a))
    monkeypatch.setattr(batch, "compare", lambda out, dirs, baseline: "skipped in a test")
    summary = batch.run_batch(cfg, quiet=True)
    assert started == [] and summary["ok"] == 2 and summary["failed"] == 0
    assert (tmp_path / "batch.json").exists()


def test_officers_cross_the_arms_and_name_their_groups(tmp_path):
    f = tmp_path / "b.toml"
    f.write_text('arms = ["silent", "ai"]\nofficers = ["none", "ai"]\n[ai]\nbackend = "fake"\n'
                 '[officer]\nmodel = "sonnet"\nmax_usd = 12\n')
    cfg = batch.load_config(args(config=str(f), scenarios="harbour-city", out=str(tmp_path / "out")))
    jobs = batch.plan(cfg)
    assert [(j.arm, j.officer, j.group) for j in jobs] == [
        ("silent", "none", "silent"), ("silent", "ai", "silent+officer"), ("ai", "none", "ai"), ("ai", "ai", "ai+officer")]
    assert jobs[3].label == "base/ai+officer/harbour-city-s11-x1"
    argv = batch.argv_of(jobs[3], cfg, slot=12)
    assert argv[argv.index("--officer") + 1] == "ai"
    assert argv[argv.index("--officer-model") + 1] == "sonnet"
    assert argv[argv.index("--officer-max-usd") + 1] == "12"
    assert argv[argv.index("--port-slot") + 1] == "3"  # a label, shared above the nine blocks
    assert "--officer" not in batch.argv_of(jobs[2], cfg, slot=0)
    # who calls a model: the ai officer always, the ai arm unless on its fake backend
    assert [j.uses_model(cfg) for j in jobs] == [False, True, False, True]


def test_the_model_officer_at_some_sizes_and_seeds_and_a_bound_on_sites_running(tmp_path):
    f = tmp_path / "b.toml"
    f.write_text('arms = ["careful"]\nofficers = ["none", "fake", "ai"]\nseeds = [11, 12, 13]\nsites = [1, 2, 8]\n'
                 'parallel_sites = 16\n[officer]\nsites = [1, 8]\nseeds = [11, 12]\n')
    cfg = batch.load_config(args(config=str(f), scenarios="harbour-city", out=str(tmp_path / "out")))
    jobs = batch.plan(cfg)
    ai = [(j.seed, j.sites) for j in jobs if j.officer == "ai"]
    assert ai == [(11, 1), (11, 8), (12, 1), (12, 8)], "the model officer only where [officer] names it"
    assert sum(1 for j in jobs if j.officer == "fake") == 9 and sum(1 for j in jobs if j.officer == "none") == 9
    assert "--officer-sites" not in batch.argv_of(next(j for j in jobs if j.officer == "ai"), cfg, slot=0)
    assert batch.sites_room(cfg, 8, 8, True) and not batch.sites_room(cfg, 9, 8, True)
    assert batch.sites_room(cfg, 0, 20, False), "a run larger than the bound runs alone"
    f.write_text('[officer]\nsites = "1,8"\n')
    with pytest.raises(ValueError):
        batch.load_config(args(config=str(f)))


def test_an_arm_named_with_its_officer(tmp_path):
    cfg = batch.load_config(args(scenarios="harbour-city", arms="careful+fake-officer,careful", out=str(tmp_path)))
    assert [(j.arm, j.officer) for j in batch.plan(cfg)] == [("careful", "fake"), ("careful", "none")]
    with pytest.raises(ValueError):
        batch.load_config(args(arms="silent", officers="human", out=str(tmp_path)))


def test_more_runs_at_once_than_port_blocks(tmp_path):
    cfg = batch.load_config(args(arms="silent", parallel=16, out=str(tmp_path)))
    assert cfg["parallel"] == 16


def test_one_preflight_for_the_batchs_model_runs(tmp_path, monkeypatch):
    cfg = batch.load_config(args(scenarios="harbour-city", arms="ai,silent", seeds="11,12", backend="fake",
                                 out=str(tmp_path)))
    started = []

    class Done:
        returncode = 0

        def poll(self):
            return 0

    def popen(argv, **k):
        started.append(argv)
        return Done()

    monkeypatch.setattr(batch.subprocess, "Popen", popen)
    monkeypatch.setattr(batch, "compare", lambda out, dirs, baseline: "skipped in a test")
    batch.run_batch(cfg, quiet=True, poll_s=0.0)
    pre = json.loads((tmp_path / "preflight.json").read_text())
    assert pre["backend"] == "fake"
    ai = [a for a in started if a[a.index("--arm") + 1] == "ai"]
    assert len(ai) == 2 and all(a[a.index("--preflight-from") + 1] == str(tmp_path / "preflight.json") for a in ai)
    assert all("--preflight-from" not in a for a in started if a[a.index("--arm") + 1] == "silent")


def test_a_rerun_starts_from_a_clean_run_directory(tmp_path):
    """A run that did not finish (stopped, or the machine went down) leaves the bridge's log in
    work/; the rerun's bridge appended to it, so its audit log began with the stopped run's."""
    from eval.headless.run import clear_run_dir
    d = tmp_path / "run"
    (d / "work").mkdir(parents=True)
    (d / "work" / "headless.jsonl").write_text('{"seq":1}\n')
    (d / "scenario").mkdir()
    (d / "scenario" / "dispatch.toml").write_text("")
    for name in ("audit.jsonl", "truth.jsonl", "measures.json", "spec.json", "policy.toml", "audit.fleet.json",
                 "audit.jsonl.gz", "truth.jsonl.gz", "decisions.jsonl.gz",
                 "sim.log"):
        (d / name).write_text("x")
    (d / "runner.log").write_text("the batch's, kept")
    clear_run_dir(d)
    assert sorted(p.name for p in d.iterdir()) == ["runner.log"]


def test_a_variant_at_its_own_seeds_and_sites_with_its_own_run_settings(tmp_path):
    f = tmp_path / "b.toml"
    f.write_text('arms = ["careful"]\nseeds = [21, 22]\nsites = [1, 4]\ndrain_s = 1800\n'
                 '[[variant]]\nname = "base"\n'
                 '[[variant]]\nname = "slow"\nrun = { handling_s = 30 }\nsites = [4]\nseeds = [21]\n')
    cfg = batch.load_config(args(config=str(f), scenarios="harbour-city", out=str(tmp_path / "out")))
    jobs = batch.plan(cfg)
    assert sorted((j.variant.name, j.seed, j.sites) for j in jobs) == [
        ("base", 21, 1), ("base", 21, 4), ("base", 22, 1), ("base", 22, 4), ("slow", 21, 4)]
    slow = batch.argv_of(next(j for j in jobs if j.variant.name == "slow"), cfg, slot=0)
    assert slow[slow.index("--handling-s") + 1] == "30" and slow[slow.index("--drain-s") + 1] == "1800"
    base = batch.argv_of(jobs[0], cfg, slot=0)
    assert "--handling-s" not in base
