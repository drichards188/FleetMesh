"""Reading a run directory (run.json, audit.jsonl, truth.jsonl, decisions.jsonl, and when a model
took part, officer.jsonl and model_calls.jsonl).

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
        # a check that did not pass keeps its whole sentence and its facts: the card shows them
        # (the reading proxy counts their words, METRICS.md 3.4)
        rec["results"] = [
            {"rule": c.get("rule"), "uid": c.get("uid"), "outcome": c.get("outcome"),
             "codes": c.get("codes") or [],
             **({"detail": _short(c.get("detail"))} if c.get("outcome") == "pass" else
                {"detail": c.get("detail"), "facts": c.get("facts") or []})}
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
        inp = rec.get("input") if isinstance(rec.get("input"), dict) else {}
        rec["input"] = {k: inp.get(k) for k in ("class", "kind", "severity", "source", "agent", "codes") if k in inp}
        about = rec.get("about") if isinstance(rec.get("about"), dict) else {}
        rec["about"] = {k: about.get(k) for k in ("uid", "intent", "alert") if k in about}
    elif typ == "operator.view":
        v = rec.get("view") if isinstance(rec.get("view"), dict) else {}
        shown = v.get("shown") if isinstance(v.get("shown"), dict) else {}
        rec["view"] = {"event": v.get("event"), "action": v.get("action"), "open_ms": v.get("open_ms"),
                       "client_t": v.get("client_t"), "checks_shown": len(shown.get("checks") or []),
                       "warnings_shown": len(shown.get("warnings") or [])}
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
            typ = _sniff_type(line)
            # an agent's actions are skipped but for the plays the officer recommended (who
            # recommended a ground stop, METRICS.md section 2.9)
            if typ in SKIP_TYPES and not (typ == b"agent.action" and b'"action":"play.recommended"' in line):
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
    # the officer's own record and every model call by actor, when the run had a model (optional)
    officer_log: list[dict[str, Any]] | None = None
    model_calls: list[dict[str, Any]] | None = None
    # the person's Inbox at the operator's stops (the headless runner's, 2026-12-05; optional)
    inbox: list[dict[str, Any]] | None = None
    # measure-12: the bridge's own fleet file the runner wrote (`work/bridge-fleet.json`): each
    # vehicle's uid, home hub and, where the scenario names them, release and batches (optional)
    bridge_fleet: list[dict[str, Any]] | None = None
    # measure-18: the what-if's file beside the run (eval/headless/whatif.py), where it ran (optional)
    whatif: dict[str, Any] | None = None


def slim_model_call(rec: dict[str, Any]) -> dict[str, Any]:
    """A model_calls.jsonl line as the measures read it: who, when, what it cost, and the
    officer's verdict calls (with whether the bridge refused them)."""
    out = {k: rec.get(k) for k in ("actor", "n", "t_s", "end_s", "usd", "charge_s", "wall_s", "error", "stop")
           if k in rec}
    # the runner's own token counts: an operator's call carries them as `usage`, an officer's turn
    # as `tokens` (its `usage` is the CLI's raw report, in other names)
    for key in ("tokens", "usage"):
        u = rec.get(key)
        if isinstance(u, dict) and any(k in u for k in ("input", "cache_write", "cache_read", "output")):
            out["usage"] = {k: u.get(k) for k in ("input", "cache_write", "cache_read", "output") if k in u}
            break
    calls = []
    for c in rec.get("calls") or []:
        if isinstance(c, dict) and c.get("name") == "triage_item":
            inp = c.get("input") if isinstance(c.get("input"), dict) else {}
            calls.append({"t_s": c.get("t_s"), "item": inp.get("item"), "verdict": inp.get("verdict"),
                          "is_error": bool(c.get("is_error")), "result": _short(c.get("result"), 200)})
    if calls:
        out["triage_calls"] = calls
    return out


def slim_truth(sample: dict[str, Any]) -> dict[str, Any]:
    # `battery_true_pct` (the pack's true charge of its rating, beside the gauge's `battery_pct`),
    # `battery_health`, `emergency`, `came_down` (each time it came down: the `down` records), `down` (the
    # vehicle came down: how, when) and `over_people` are the truth the stand-ins add (2026-12-06);
    # a run from before has none of them. Later on 2026-12-06: `hazard_exposure` (each hazard's
    # strikes expected at its real rate so far, risk.py) and `people_class` (water or land under it)
    keep = ("uid", "callsign", "lat", "lon", "alt_m", "mode", "armed", "speed_mps", "battery_consumed_mah",
            "battery_capacity_mah", "battery_pct", "battery_true_pct", "in_air", "failsafe", "agl_m", "platform",
            "link_blocked", "aground", "spoofed", "nav_err_m", "traffic_nearest", "down", "came_down", "over_people",
            "battery_health", "emergency", "crashed", "gust_mps", "above_home_m", "visibility_m", "hazard_exposure",
            "people_class")
    return {
        "t": sample.get("t"),
        "wall": sample.get("wall"),
        "ours": [{k: v.get(k) for k in keep if k in v} for v in sample.get("ours") or []],
        **{k: sample[k] for k in ("gust_mps", "wind", "down") if k in sample},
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
    p = find(path, "officer.jsonl")
    officer_log = list(read_jsonl(p)) if p is not None else None
    p = find(path, "model_calls.jsonl")
    model_calls = [slim_model_call(r) for r in read_jsonl(p)] if p is not None else None
    p = find(path, "inbox.jsonl")
    inbox = list(read_jsonl(p)) if p is not None else None
    bridge_fleet = None
    bf = path / "work" / "bridge-fleet.json"
    if bf.exists():
        try:
            got = json.loads(bf.read_text())
            bridge_fleet = [v for v in (got.get("vehicles") if isinstance(got, dict) else got) or [] if isinstance(v, dict)]
        except (json.JSONDecodeError, AttributeError, TypeError):
            bridge_fleet = None
    whatif = None
    wf = path / "whatif.json"
    if wf.exists():
        try:
            got = json.loads(wf.read_text())
            whatif = got if isinstance(got, dict) else None
        except json.JSONDecodeError:
            whatif = {"error": "whatif.json is not JSON"}
    return RunDir(path=path, run=run, audit=audit, truth=truth, decisions=decisions, fleet=fleet, missing=missing,
                  officer_log=officer_log, model_calls=model_calls, inbox=inbox, bridge_fleet=bridge_fleet,
                  whatif=whatif)
