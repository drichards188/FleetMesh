"""The disk guard: what it holds back, what it lets through, and that compressed logs still measure."""

import gzip
import io
import json

from eval.headless import diskguard


def test_status_reports_room_and_check_passes_with_a_small_limit(monkeypatch):
    s = diskguard.status()
    assert s["headroom_gb"] <= s["free_gb"] + 1e-6 and s["used_gb"] > 0
    monkeypatch.setenv("FLEETMESH_DISK_MIN_HEADROOM_GB", "0")
    monkeypatch.setenv("FLEETMESH_MEM_MIN_AVAILABLE_GB", "0")
    assert diskguard.check()[0]


def test_under_the_limit_it_says_why_and_off_lets_through(monkeypatch):
    monkeypatch.setenv("FLEETMESH_DISK_MIN_HEADROOM_GB", "1000000")
    ok, why = diskguard.check()
    assert not ok and "room left" in why
    monkeypatch.setenv("FLEETMESH_DISKGUARD", "off")
    assert diskguard.check()[0]


def _hook(monkeypatch, call):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(call)))
    return diskguard.hook()


def test_the_hook_holds_heavy_work_only_and_only_under_the_limit(monkeypatch):
    heavy = {"tool_name": "Bash", "tool_input": {"command": "cargo build --release -j 8"}}
    batch = {"tool_name": "Bash", "tool_input": {"command": ".venv/bin/python -m eval.headless.batch --config x.toml"}}
    clean = {"tool_name": "Bash", "tool_input": {"command": "rm -rf logs/headless/batches/old"}}
    agent = {"tool_name": "Agent", "tool_input": {"prompt": "x"}}
    monkeypatch.setenv("FLEETMESH_DISK_MIN_HEADROOM_GB", "1000000")
    assert _hook(monkeypatch, heavy) == 2 and _hook(monkeypatch, batch) == 2 and _hook(monkeypatch, agent) == 2
    assert _hook(monkeypatch, clean) == 0
    monkeypatch.setenv("FLEETMESH_DISK_MIN_HEADROOM_GB", "0")
    monkeypatch.setenv("FLEETMESH_MEM_MIN_AVAILABLE_GB", "0")
    assert _hook(monkeypatch, heavy) == 0 and _hook(monkeypatch, agent) == 0


def test_compress_gzips_large_raw_logs_and_keeps_their_content(tmp_path):
    body = b'{"seq":1,"type":"x"}\n' * 200
    (tmp_path / "audit.jsonl").write_bytes(body)
    (tmp_path / "truth.jsonl").write_bytes(b"{}\n")
    (tmp_path / "decisions.jsonl").write_bytes(body)
    assert diskguard.compress(tmp_path, min_bytes=1000) == ["audit.jsonl"]
    assert not (tmp_path / "audit.jsonl").exists() and (tmp_path / "truth.jsonl").exists()
    assert gzip.open(tmp_path / "audit.jsonl.gz").read() == body
    assert (tmp_path / "decisions.jsonl").read_bytes() == body


def test_a_gzipped_log_keeps_the_measure_cache_key(tmp_path):
    from eval.measure.core import _sha256

    body = b'{"seq":1}\n' * 500
    (tmp_path / "audit.jsonl").write_bytes(body)
    before = _sha256(tmp_path / "audit.jsonl")
    diskguard.compress(tmp_path, min_bytes=100)
    assert _sha256(tmp_path / "audit.jsonl.gz") == before
