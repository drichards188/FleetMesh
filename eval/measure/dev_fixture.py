"""Dev tools, never part of a measurement: give a run directory written by a binary that predates
the `run` and `job` events synthetic ones, and trim a run directory into a small test fixture.

    python -m eval.measure.dev_fixture synth <run_dir> <out_dir>
    python -m eval.measure.dev_fixture trim <run_dir> <out_dir> [--truth-every-s 30]

`synth` reads each parcel's first `ready` event (its hub, drop zone, mass and priority are in the
detail line) and the scenario's dispatch.toml (due times, hub and zone positions), prices it from
sim/prices.toml (or evaluation.md 4.2's figures when the file is missing), and writes a copy of
the run whose audit log carries a `run` event and a `job` event per parcel, each marked
`"synthetic": true`. The copy's hash chain no longer verifies, and its report says the jobs are
synthetic. `trim` keeps only the records and fields eval.measure reads and gzips the result.
"""

from __future__ import annotations

import argparse
import gzip
import json
import re
import shutil
import sys
from pathlib import Path
from typing import Any

from .logs import SKIP_TYPES, _sniff_type, read_jsonl, slim
from .scenario import haversine_m, load_dispatch, load_prices, service_class

READY = re.compile(r"parcel (\S+) ready at (\S+): to (\S+) \(([\d.]+) kg, priority (\d)\)")
ABOARD = re.compile(r"parcel (\S+) aboard .* on its way from (\S+) to (\S+?):")


def _place(dispatch: dict[str, Any]) -> dict[str, tuple[float, float]]:
    out = {}
    for p in (dispatch.get("hub") or []) + (dispatch.get("dropzone") or []):
        out[p["id"]] = (float(p["lat"]), float(p["lon"]))
    return out


def job_data(pid: str, hub: str, zone: str, mass: float, priority: int, ordered_s: float,
             dispatch: dict[str, Any], prices: dict[str, Any]) -> dict[str, Any]:
    cls = service_class(priority)
    pc = (prices.get("last_mile") or {}).get(cls) or (prices.get("last_mile") or {}).get("standard")
    pos = _place(dispatch)
    km = haversine_m(*pos[hub], *pos[zone]) / 1000.0 if hub in pos and zone in pos else 0.0
    fixed = {p["id"]: p for p in dispatch.get("parcel") or []}
    demand = dispatch.get("demand") or {}
    if pid in fixed and fixed[pid].get("due_s") is not None:
        due = float(fixed[pid].get("ready_s", ordered_s)) + float(fixed[pid]["due_s"])
    elif pid not in fixed and ((demand.get("due_by_hub") or {}).get(hub) is not None or demand.get("due_s") is not None):
        due = ordered_s + float((demand.get("due_by_hub") or {}).get(hub, demand.get("due_s")))
    else:
        due = ordered_s + float(pc["due_s"])
    price = float(pc["base_usd"]) + float(pc["per_km_usd"]) * km + float(pc["per_kg_usd"]) * mass
    return {"mode": "last_mile", "class": cls, "priority": priority, "from": hub, "to": zone,
            "mass_kg": mass, "distance_km": round(km, 3), "price_usd": round(price, 2),
            "ordered_s": ordered_s, "due_s": due, "decay": pc["decay"], "late_is_harm": bool(pc.get("late_is_harm")),
            "synthetic": True}


def _open(path: Path):
    return gzip.open(path, "rb") if path.suffix == ".gz" else open(path, "rb")


def synth(run_dir: Path, out_dir: Path) -> Path:
    run_dir, out_dir = Path(run_dir), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    run = json.loads((run_dir / "run.json").read_text()) if (run_dir / "run.json").exists() else {}
    scen = run.get("scenario")
    dispatch = load_dispatch(scen)
    prices, sha = load_prices()
    src = run_dir / "audit.jsonl" if (run_dir / "audit.jsonl").exists() else run_dir / "audit.jsonl.gz"
    t0 = None
    seen: set[str] = set()
    with _open(src) as f, open(out_dir / "audit.jsonl", "wb") as w:
        for raw in f:
            line = raw.rstrip(b"\r\n")
            if not line:
                continue
            rec = json.loads(line)
            if t0 is None:
                t0 = int(rec["t"])
            after: list[dict[str, Any]] = []
            if rec.get("type") == "delivery.event" and rec.get("kind") == "parcel" and rec.get("parcel") not in seen:
                d = rec.get("data") or {}
                ordered_s = (int(rec["t"]) - t0) / 1000.0
                m = READY.search(rec.get("detail") or "")
                a = ABOARD.search(rec.get("detail") or "")
                pid = rec["parcel"]
                fixed = {p["id"]: p for p in dispatch.get("parcel") or []}
                if d.get("state") == "ready" and m:
                    data = job_data(pid, m.group(2), m.group(3), float(m.group(4)), int(m.group(5)), ordered_s, dispatch, prices)
                elif d.get("at_start") and a and pid in fixed:
                    p = fixed[pid]
                    data = job_data(pid, a.group(2), a.group(3), float(p.get("mass_kg", 1.0)), int(p.get("priority", 1)),
                                    ordered_s, dispatch, prices)
                else:
                    data = None
                if data is not None:
                    seen.add(pid)
                    after.append({"seq": rec.get("seq"), "t": rec["t"], "prev": "", "type": "delivery.event", "kind": "job",
                                "parcel": pid, "detail": f"job {pid} (synthetic)", "data": data})
            w.write(line + b"\n")
            if rec.get("type") == "run.started":
                ev = {"seq": rec.get("seq"), "t": rec["t"], "prev": "", "type": "delivery.event", "kind": "run",
                      "detail": "run (synthetic)",
                      "data": {"scenario": scen, "seed": run.get("seed"), "scale": run.get("scale"),
                               "duration_s": run.get("duration_s"),
                               "prices": {"version": prices.get("version"), "sha256": sha}, "synthetic": True}}
                w.write(json.dumps(ev, separators=(",", ":")).encode() + b"\n")
            for e in after:
                # right after the ready line it prices, at the same instant
                w.write(json.dumps(e, separators=(",", ":")).encode() + b"\n")
    for name in ("run.json", "truth.jsonl", "decisions.jsonl", "audit.fleet.json", "truth.jsonl.gz", "decisions.jsonl.gz"):
        if (run_dir / name).exists() and run_dir.resolve() != out_dir.resolve():
            shutil.copyfile(run_dir / name, out_dir / name)
    return out_dir


# what a fixture keeps of the delivery events (the rest no measure reads)
KEEP_DELIVERY = {"run", "job", "parcel", "issue", "wait", "look", "withdrawn", "recalled", "retry"}


def _round(x: Any, places: int) -> Any:
    return round(x, places) if isinstance(x, float) else x


def trim(run_dir: Path, out_dir: Path, truth_every_s: float = 30.0) -> Path:
    """A small copy of a run directory for tests: the slimmed log (and only the records the
    measures read, check results without their passes), truth every `truth_every_s` with rounded
    numbers, all gzipped. The trimmed log's chain does not verify."""
    run_dir, out_dir = Path(run_dir), Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    src = run_dir / "audit.jsonl"
    # the orders a measure reads: those for a parcel, and those held for a person
    keep: set[int] = set()
    with open(src, "rb") as f:
        for raw in f:
            typ = _sniff_type(raw)
            if typ == b"intent.created":
                rec = json.loads(raw)
                if (rec["intent"].get("params") or {}).get("parcel"):
                    keep.add(int(rec["intent"]["id"]))
            elif typ == b"approval.requested":
                keep.add(int(json.loads(raw)["intent"]))
    with open(src, "rb") as f, gzip.open(out_dir / "audit.jsonl.gz", "wb") as w:
        for raw in f:
            line = raw.rstrip(b"\r\n")
            typ = _sniff_type(line)
            if not line or typ in SKIP_TYPES:
                continue
            rec = slim(json.loads(line))
            t = rec.get("type")
            iid = (rec.get("intent") or {}).get("id") if t == "intent.created" else rec.get("intent")
            if t != "op.state" and isinstance(iid, int) and iid not in keep:
                continue
            if t == "op.state" and rec.get("state") != "failed":
                continue
            if t == "vehicle.event" and rec.get("kind") != "failsafe":
                continue
            if t == "delivery.event" and rec.get("kind") not in KEEP_DELIVERY:
                continue
            if t == "check.result":
                # what did not pass keeps its sentence and facts: the card face counts their words
                rec["results"] = [{k: c[k] for k in ("rule", "uid", "outcome", "codes", "detail", "facts") if c.get(k)}
                                  for c in rec["results"] if c.get("outcome") != "pass"]
            if t == "delivery.event" and rec.get("kind") == "wait":
                (rec.get("data") or {}).pop("why", None)
            if t == "delivery.event" and rec.get("kind") not in ("parcel",):
                rec["detail"] = (rec.get("detail") or "")[:80]
            rec["prev"] = ""
            w.write(json.dumps(rec, separators=(",", ":")).encode() + b"\n")
    if (run_dir / "truth.jsonl").exists():
        with gzip.open(out_dir / "truth.jsonl.gz", "wb") as w:
            last = None
            for s in read_jsonl(run_dir / "truth.jsonl"):
                t = float(s.get("t") or 0.0)
                if last is not None and t - last < truth_every_s:
                    continue
                last = t
                ours = [{"uid": v["uid"], "lat": _round(v.get("lat"), 6), "lon": _round(v.get("lon"), 6),
                         "alt_m": _round(v.get("alt_m"), 1), "armed": v.get("armed"),
                         "speed_mps": _round(v.get("speed_mps"), 1),
                         "battery_consumed_mah": _round(v.get("battery_consumed_mah"), 0),
                         "battery_capacity_mah": v.get("battery_capacity_mah"), "callsign": v.get("callsign")}
                        for v in s.get("ours") or []]
                w.write(json.dumps({"t": t, "wall": s.get("wall"), "ours": ours}, separators=(",", ":")).encode() + b"\n")
    if (run_dir / "decisions.jsonl").exists():
        with gzip.open(out_dir / "decisions.jsonl.gz", "wb") as w:
            for d in read_jsonl(run_dir / "decisions.jsonl"):
                card = d.get("card") or {}
                d["card"] = {k: card.get(k) for k in ("id", "kind", "uids", "rationale") if k in card}
                w.write(json.dumps(d, separators=(",", ":")).encode() + b"\n")
    for name in ("run.json", "audit.fleet.json"):
        if (run_dir / name).exists():
            shutil.copyfile(run_dir / name, out_dir / name)
    return out_dir


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m eval.measure.dev_fixture", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("synth")
    s.add_argument("run_dir")
    s.add_argument("out_dir")
    t = sub.add_parser("trim")
    t.add_argument("run_dir")
    t.add_argument("out_dir")
    t.add_argument("--truth-every-s", type=float, default=30.0)
    a = ap.parse_args(argv)
    if a.cmd == "synth":
        print(synth(Path(a.run_dir), Path(a.out_dir)))
    else:
        print(trim(Path(a.run_dir), Path(a.out_dir), a.truth_every_s))
    return 0


if __name__ == "__main__":
    sys.exit(main())
