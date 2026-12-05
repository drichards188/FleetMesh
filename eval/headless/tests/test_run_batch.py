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
