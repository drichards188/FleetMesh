"""Reading a run directory (run.json, audit.jsonl, truth.jsonl, decisions.jsonl).

The audit log is streamed: each line's type is read from its first bytes, the record types no
measure reads (the dispatcher's plans, agents' notes) are never parsed, and the bulky decision
inputs are dropped from those that are, so a long log is read in bounded memory per record.
The file's sha256 and its hash chain (each record's `prev` is the sha256 of the line before) are
checked on the way.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Iterator

GENESIS = b"0" * 64

# never read by any measure (they are large and many)
SKIP_TYPES = {b"dispatch.plan", b"agent.action", b"areas.loaded", b"space.query", b"space.loaded"}


@dataclass
class AuditLog:
    records: list[dict[str, Any]]
    sha256: str | None = None
    lines: int = 0
    chain_ok: bool | None = None
    chain_break_seq: int | None = None
    path: str | None = None


def _sniff_type(line: bytes) -> bytes | None:
    i = line.find(b'"type":"')
    if i < 0:
        return None
    j = line.find(b'"', i + 8)
    return line[i + 8:j]


def _short(s: Any, n: int = 240) -> Any:
    return s[:n] if isinstance(s, str) and len(s) > n else s


def slim(rec: dict[str, Any]) -> dict[str, Any]:
    """Drop what no measure reads (decision inputs, plans, routes) and keep the rest."""
    rec.pop("prev", None)
    rec.pop("inputs", None)
    typ = rec.get("type")
    if typ == "check.result":
        rec["results"] = [
            {"rule": c.get("rule"), "uid": c.get("uid"), "outcome": c.get("outcome"),
             "codes": c.get("codes") or [], "detail": _short(c.get("detail"))}
            for c in rec.get("results") or []
        ]
        rec.pop("layout", None)
    elif typ == "policy.decision":
        d = rec.get("decision") or {}
        rec["decision"] = {k: d.get(k) for k in ("tier", "rule", "reason", "matrix") if k in d}
    elif typ == "intent.dispatched":
        for k in ("via", "path", "reach", "share"):
            rec.pop(k, None)
    elif typ == "run.started":
        pol = rec.get("policy") or {}
        rules = pol.get("rules") or {}
        deliv = rules.get("delivery") or {}
        rec["policy"] = {
            "approval": pol.get("approval"),
            "risk": pol.get("risk"),
            "officer": pol.get("officer"),
            "separation": deliv.get("separation"),
            "energy": deliv.get("energy"),
        }
        rec.pop("areas", None)
        rec.pop("carried_from", None)
    elif typ in ("intent.queued", "queue.recheck"):
        rec.pop("reach", None)
    elif typ in ("node.presumed", "node.presumption_cleared", "node.lost"):
        rec.pop("vehicle", None)
    elif typ == "delivery.event" and rec.get("kind") in ("traffic_config", "traffic_picture"):
        rec.pop("data", None)
    elif typ == "triage.routed":
        rec.pop("input", None)
    return rec


def read_audit(path: Path | str) -> AuditLog:
    """The audit log at `path`, its records slimmed, with its sha256 and hash-chain check."""
    path = Path(path)
    h = hashlib.sha256()
    records: list[dict[str, Any]] = []
    prev_hash: bytes | None = None
    chain_ok = True
    chain_break: int | None = None
    n = 0
    with _open(path) as f:
        for raw in f:
            h.update(raw)
            line = raw.rstrip(b"\r\n")
            if not line.strip():
                continue
            n += 1
            p = line.find(b'"prev":"')
            prev = line[p + 8:p + 72] if p >= 0 else None
            expect = GENESIS if prev_hash is None else prev_hash
            if chain_ok and prev != expect:
                chain_ok = False
                try:
                    chain_break = int(json.loads(line).get("seq"))
                except (ValueError, TypeError):
                    chain_break = n
            prev_hash = hashlib.sha256(line).hexdigest().encode()
            if _sniff_type(line) in SKIP_TYPES:
                continue
            try:
                rec = json.loads(line)
            except json.JSONDecodeError:
                continue
            records.append(slim(rec))
    return AuditLog(records=records, sha256=h.hexdigest(), lines=n, chain_ok=chain_ok,
                    chain_break_seq=chain_break, path=str(path))


def audit_from_records(records: Iterable[dict[str, Any]]) -> AuditLog:
    """An audit log already in memory (tests): no file hash, no chain check."""
    return AuditLog(records=[slim(dict(r)) for r in records])


def _open(path: Path | str):
    """A file, or its gzipped copy (`<name>.gz`), as bytes."""
    p = Path(path)
    return gzip.open(p, "rb") if p.suffix == ".gz" else open(p, "rb")


def find(run_dir: Path, name: str) -> Path | None:
    """`name` in the run directory, or its gzipped copy."""
    for p in (run_dir / name, run_dir / (name + ".gz")):
        if p.exists():
            return p
    return None


def read_jsonl(path: Path | str) -> Iterator[dict[str, Any]]:
    with _open(path) as f:
        for line in f:
            line = line.strip()
            if line:
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    continue


@dataclass
class RunDir:
    """What compute() reads from a run directory."""
    path: Path | None
    run: dict[str, Any]
    audit: AuditLog
    truth: list[dict[str, Any]] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    fleet: dict[str, dict[str, Any]] = field(default_factory=dict)
    missing: list[str] = field(default_factory=list)


def slim_truth(sample: dict[str, Any]) -> dict[str, Any]:
    keep = ("uid", "callsign", "lat", "lon", "alt_m", "mode", "armed", "speed_mps", "battery_consumed_mah",
            "battery_capacity_mah", "battery_pct", "in_air", "failsafe", "agl_m", "platform", "link_blocked")
    return {
        "t": sample.get("t"),
        "wall": sample.get("wall"),
        "ours": [{k: v.get(k) for k in keep if k in v} for v in sample.get("ours") or []],
        **{k: sample[k] for k in ("gust_mps", "wind") if k in sample},
    }


def read_run_dir(path: Path | str) -> RunDir:
    path = Path(path)
    missing = []
    run: dict[str, Any] = {}
    if (path / "run.json").exists():
        run = json.loads((path / "run.json").read_text())
    else:
        missing.append("run.json")
    p = find(path, "audit.jsonl")
    if p is not None:
        audit = read_audit(p)
    else:
        missing.append("audit.jsonl")
        audit = AuditLog(records=[])
    truth = []
    p = find(path, "truth.jsonl")
    if p is not None:
        truth = [slim_truth(s) for s in read_jsonl(p)]
    else:
        missing.append("truth.jsonl")
    decisions = []
    p = find(path, "decisions.jsonl")
    if p is not None:
        decisions = list(read_jsonl(p))
    else:
        missing.append("decisions.jsonl")
    fleet: dict[str, dict[str, Any]] = {}
    # the bridge writes `<log stem>.fleet.json` beside its log: each uid's platform and callsign
    for name in ("audit.fleet.json", "fleet.json"):
        if (path / name).exists():
            try:
                fleet = {str(k): v for k, v in json.loads((path / name).read_text()).items()}
            except (json.JSONDecodeError, AttributeError):
                fleet = {}
            break
    return RunDir(path=path, run=run, audit=audit, truth=truth, decisions=decisions, fleet=fleet, missing=missing)
