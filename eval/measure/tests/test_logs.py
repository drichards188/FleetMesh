"""Reading a run directory: the log's hash chain, gzipped files, the record types skipped."""

import gzip
import json
import shutil

from eval.measure import compute
from eval.measure.logs import read_audit, read_run_dir

from .logkit import Log


def test_chain_verifies_and_an_edit_breaks_it(tmp_path):
    log = Log()
    log.job(0, "p-1")
    log.intent(10, 1, "deliver", parcel="p-1", held=["SEP_MARGINAL"])
    d = log.write(tmp_path / "r")
    a = read_audit(d / "audit.jsonl")
    assert a.chain_ok is True and a.chain_break_seq is None and a.lines == len(log.recs)
    lines = (d / "audit.jsonl").read_bytes().splitlines()
    rec = json.loads(lines[3])
    rec["detail"] = "edited"
    lines[3] = json.dumps(rec, separators=(",", ":")).encode()
    (d / "audit.jsonl").write_bytes(b"\n".join(lines) + b"\n")
    b = read_audit(d / "audit.jsonl")
    assert b.chain_ok is False and b.chain_break_seq == 5
    assert b.sha256 != a.sha256


def test_gzipped_run_dir_and_skipped_types(tmp_path):
    log = Log()
    log.add(1, "dispatch.plan", tick=1, input={"big": 1}, plan={})
    log.add(1, "agent.action", agent="dispatcher", action="intent.preview", detail="x")
    log.job(0, "p-1")
    d = log.write(tmp_path / "r")
    for name in ("audit.jsonl", "truth.jsonl", "decisions.jsonl"):
        with open(d / name, "rb") as f, gzip.open(d / (name + ".gz"), "wb") as g:
            shutil.copyfileobj(f, g)
        (d / name).unlink()
    rd = read_run_dir(d)
    assert rd.missing == []
    assert rd.audit.chain_ok is True
    types = {r["type"] for r in rd.audit.records}
    assert "dispatch.plan" not in types and "agent.action" not in types
    assert all("inputs" not in r and "prev" not in r for r in rd.audit.records)


def test_missing_files_are_named(tmp_path):
    (tmp_path / "r").mkdir()
    (tmp_path / "r" / "run.json").write_text("{}")
    m = compute(tmp_path / "r", write=False)
    assert set(m["header"]["missing"]) == {"audit.jsonl", "truth.jsonl", "decisions.jsonl"}
    assert m["value"]["available"] is False


def test_same_log_same_bytes(tmp_path):
    log = Log()
    log.job(0, "p-1")
    log.intent(10, 1, "deliver", parcel="p-1", held=["SEP_MARGINAL"])
    log.expire(310, 1)
    d = log.write(tmp_path / "r")
    compute(d)
    a = (d / "measures.json").read_bytes()
    compute(d)
    assert (d / "measures.json").read_bytes() == a
