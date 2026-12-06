"""Real short episodes through the runner (eval/headless/run.py), one per script arm and one with
the ai arm on its fake backend (no model): the run directory of the measurement contract, written
completely, and the arm's actions in the audit log under its own operator id.

They need the headless binary ($FLEETMESH_HEADLESS_BIN, else target/release/fleetmesh-headless)
and the repository's .venv (sim/swarm.py plans the fleet); without either they are skipped.
The wind event to 900 s takes a few seconds; the four run side by side."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from eval.headless.run import PY, RunConfig, resolve_binary, run_episode

BINARY = resolve_binary(None)
pytestmark = pytest.mark.skipif(not BINARY.exists() or not PY.exists(),
                                reason=f"needs {BINARY} (cargo build --release -p fleetmesh-headless) and {PY}")

ARMS = ("silent", "approve-all", "reject-all", "ai")
# the scenario's weather without its archive (tidewater/data/cache, present on some machines and
# not others): what these runs hold for a person must not depend on the machine's cache
NO_ARCHIVE = {"FLEETMESH_WEATHER_ARCHIVE": "off"}
RUN_KEYS = {"ok", "scenario", "seed", "scale", "arm", "variant", "policy", "policy_sha256", "policy_overrides",
            "env_overrides", "duration_s", "end_s", "step_s", "clock", "operator", "operators", "binary_sha256",
            "git", "started", "wall_s", "error"}


@pytest.fixture(scope="module")
def runs(tmp_path_factory) -> dict[str, tuple[Path, dict]]:
    base = tmp_path_factory.mktemp("episodes")

    def one(i_arm: tuple[int, str]) -> tuple[str, tuple[Path, dict]]:
        i, arm = i_arm
        out = base / arm
        # without the fetched weather archive and water, so the episode is the same whether
        # tidewater/data/cache holds them or not; the wind event at seed 13 holds its first order
        # for a person 240 s in (2026-12-06: harbour-city, used before, is an ordinary hour sized to
        # its demand and holds none in 900 s)
        cfg = RunConfig(scenario="wind-event", arm=arm, out=out, scale=1.0, seed=13, end_s=900.0, drain_s=0.0, port_slot=i,
                        measure=False, backend="fake", quiet=True, water="off", env=NO_ARCHIVE)
        return arm, (out, run_episode(cfg))

    with ThreadPoolExecutor(len(ARMS)) as ex:
        return dict(ex.map(one, enumerate(ARMS)))


def lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


@pytest.mark.parametrize("arm", ARMS)
def test_the_run_directory_is_complete(runs, arm):
    out, info = runs[arm]
    assert info["ok"], info["error"]
    on_disk = json.loads((out / "run.json").read_text())
    assert RUN_KEYS <= set(on_disk), RUN_KEYS - set(on_disk)
    assert on_disk["ok"] and on_disk["error"] is None and on_disk["seed"] == 13 and on_disk["end_s"] == 900.0
    for name in ("audit.jsonl", "truth.jsonl", "decisions.jsonl", "sim.log", "spec.json"):
        assert (out / name).exists(), name
    truth = lines(out / "truth.jsonl")
    assert [s["t"] for s in truth] == [float(t) for t in range(0, 901, 10)]
    assert all(s["ours"] for s in truth)
    first = json.loads((out / "audit.jsonl").open().readline())
    assert first["type"] == "run.started"
    assert on_disk["operators"] == (0 if arm == "silent" else 1)


def test_silent_never_answers(runs):
    out, info = runs["silent"]
    assert lines(out / "decisions.jsonl") == []
    assert info["operator"]["kind"] == "none"
    text = (out / "audit.jsonl").read_text()
    assert '"approval.granted"' not in text and '"approval.rejected"' not in text


@pytest.mark.parametrize("arm, verb, event", [("approve-all", "approve", "approval.granted"),
                                              ("reject-all", "reject", "approval.rejected")])
def test_a_script_arm_answers_as_op_script(runs, arm, verb, event):
    out, info = runs[arm]
    recs = lines(out / "decisions.jsonl")
    assert recs, "the wind event held nothing for a person in 900 s: the test needs a held order"
    for r in recs:
        assert r["operator"] == "op-script" and r["action"] == verb
        assert r["item"].startswith("intent:") and r["card"]["id"] == int(r["item"].split(":")[1])
        # an approval the bridge refuses because the order no longer passes its checks on the world
        # now (voided, as for a person) is the bridge's answer, not the arm's mistake
        voided = r["status"] == 409 and "was voided" in (r.get("answer") or {}).get("detail", "")
        assert r["status"] == 200 or r.get("dropped") or voided
        assert r["seen_s"] is not None and r["t_s"] >= r["seen_s"]
        if r["status"] == 200:
            assert r["handling_s"] == 10.0 and r["t_s"] - r["seen_s"] >= 10.0 - 1e-6
    sent = [r for r in recs if r["status"] == 200]
    audit = [json.loads(x) for x in (out / "audit.jsonl").read_text().splitlines() if f'"{event}"' in x]
    assert sorted(e["intent"] for e in audit if e["by"] == "op-script") == sorted(r["card"]["id"] for r in sent)
    assert '"op-1"' not in (out / "audit.jsonl").read_text()


def test_the_ai_arm_on_its_fake_backend(runs):
    out, info = runs["ai"]
    spend = info["model_spend"]
    calls = lines(out / "model_calls.jsonl")
    assert spend["calls"] == len(calls) >= 1
    assert all(c["prompt_sha256"] and c["raw"] for c in calls)
    assert len(lines(out / "model_prompts.jsonl")) == len(calls)
    recs = lines(out / "decisions.jsonl")
    assert recs and all(r["operator"] == "op-ai" and r["model"]["calls"] >= 1 for r in recs)
    assert info["operator"]["kind"] == "model" and info["operator"]["backend"] == "fake"


def test_a_failed_run_still_writes_run_json(tmp_path):
    cfg = RunConfig(scenario="harbour-city", arm="silent", out=tmp_path / "bad", end_s=10.0,
                    sets={"risk.nonesuch": 1}, measure=False, quiet=True)
    info = run_episode(cfg)
    assert not info["ok"] and "risk.nonesuch" in info["error"]
    on_disk = json.loads((tmp_path / "bad" / "run.json").read_text())
    assert on_disk["ok"] is False and "risk.nonesuch" in on_disk["error"]
    assert (tmp_path / "bad" / "error.txt").exists()
    # it never started: no end reached, said so (2026-12-06: `ended_s`, `stopped_early`)
    assert on_disk["ended_s"] is None


def test_a_whole_run_says_where_it_ended_and_its_inbox_keeps_acks(runs):
    out, info = runs["silent"]
    on_disk = json.loads((out / "run.json").read_text())
    assert on_disk["ended_s"] == on_disk["end_s"] == 900.0 and "stopped_early" not in on_disk
    snaps = lines(out / "inbox.jsonl")
    assert all(len(a) == 6 and isinstance(a[5], bool) for s in snaps for a in s["alerts"])
