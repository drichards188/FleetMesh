"""compare(run_dirs, baseline): runs grouped by (variant, arm), paired with the baseline group by
(scenario, seed, scale), each headline measure's paired difference with a seeded bootstrap 95%
interval and the unpaired means; never pooled across scenarios (METRICS.md section 6)."""

from __future__ import annotations

import json
import os
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

from . import VERSION
from .core import NOT_EVIDENCE, compute
from .stats import bootstrap_mean_ci, mean

BOOTSTRAP_SEED = 1
BOOTSTRAP_N = 2000


def _g(d: Any, *path: str) -> Any:
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def _num(x: Any) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


# the headline measures: (key, label, how to read it from a run's measures, higher is better?)
HEADLINE: list[tuple[str, str, Callable[[dict[str, Any]], Any], bool | None]] = [
    ("value_per_operator_hour_usd", "value per operator-hour, $", lambda m: _g(m, "value", "value_per_operator_hour_usd"), True),
    ("value_per_hour_usd", "value earned per run-hour, $", lambda m: _g(m, "value", "value_per_hour_usd"), True),
    ("capture_ratio", "capture ratio", lambda m: _g(m, "value", "capture_ratio"), True),
    ("on_time_of_offered", "on time, of jobs offered", lambda m: _g(m, "value", "on_time_of_offered"), True),
    ("value_lost_usd", "value lost, $", lambda m: _g(m, "value", "value_lost_usd"), False),
    ("value_lost_waiting_for_person_usd", "value lost waiting for a person, $",
     lambda m: _g(m, "value", "value_lost_by_cause_usd", "person"), False),
    ("items_per_operator_hour", "items reaching the person per operator-hour",
     lambda m: _g(m, "oversight", "load", "items_per_operator_hour"), None),
    ("held_per_operator_hour", "held orders per operator-hour", lambda m: _g(m, "oversight", "load", "held_per_operator_hour"), None),
    ("decisions_per_operator_hour", "decisions per operator-hour",
     lambda m: _g(m, "oversight", "quality", "decisions_per_operator_hour"), None),
    ("unanswered_rate", "held items unanswered at their deadline",
     lambda m: _g(m, "oversight", "quality", "expiry", "rate"), False),
    ("latency_p50_s", "decision latency p50, s", lambda m: _g(m, "oversight", "quality", "latency_s", "p50"), False),
    ("precursors_per_1000_vh", "precursors per 1,000 vehicle-hours",
     lambda m: _g(m, "harm", "precursor_total", "rates", "per_1000_vehicle_hours", "rate"), False),
    ("tier_1", "tier 1 harms", lambda m: _g(m, "harm", "harms", "tier_1", "total", "count"), False),
    ("tier_3", "tier 3 harms (loss of margin)", lambda m: _g(m, "harm", "harms", "tier_3", "total", "count"), False),
    ("parcels_failed", "parcels failed", lambda m: _g(m, "harm", "precursors", "parcels_failed"), False),
]


def find_runs(paths: list[Path | str]) -> list[Path]:
    """Run directories: each path that has a run.json, and every directory under each path that does."""
    out: list[Path] = []
    for p in paths:
        p = Path(p)
        if (p / "run.json").exists():
            out.append(p)
        elif p.is_dir():
            found = []
            for root, dirs, files in os.walk(p, followlinks=True):
                if "run.json" in files:
                    found.append(Path(root))
                    dirs[:] = []
                dirs.sort()
            out.extend(sorted(found))
    seen: set[Path] = set()
    uniq = []
    for p in out:
        r = p.resolve()
        if r not in seen:
            seen.add(r)
            uniq.append(p)
    return uniq


def load_measures(run_dir: Path, recompute: bool = False) -> dict[str, Any]:
    f = Path(run_dir) / "measures.json"
    if not recompute and f.exists():
        try:
            m = json.loads(f.read_text())
            if m.get("version") == VERSION:
                return m
        except json.JSONDecodeError:
            pass
    return compute(run_dir, write=True)


def _key_group(m: dict[str, Any]) -> str:
    h = m["header"]
    return f"{h.get('variant') or '-'}/{h.get('arm') or '-'}"


def _key_pair(m: dict[str, Any]) -> tuple[str, Any, Any]:
    h = m["header"]
    return (str(h.get("scenario")), h.get("seed"), h.get("scale"))


def compare(run_dirs: list[Path | str], baseline: str | None = None, recompute: bool = False) -> dict[str, Any]:
    runs = find_runs(run_dirs)
    ms: list[tuple[Path, dict[str, Any]]] = [(p, load_measures(p, recompute)) for p in runs]
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for p, m in ms:
        m["_dir"] = str(p)
        groups[_key_group(m)].append(m)
    names = sorted(groups)
    if baseline is None:
        silent = [g for g in names if g.endswith("/silent")]
        baseline = "base/silent" if "base/silent" in groups else (silent[0] if silent else (names[0] if names else None))
    if baseline is not None and baseline not in groups:
        raise ValueError(f"no runs in the baseline group {baseline!r}; groups: {', '.join(names)}")
    scenarios = sorted({_key_pair(m)[0] for _, m in ms})

    rows = []
    for p, m in ms:
        h = m["header"]
        rows.append({"dir": str(p), "group": _key_group(m), "scenario": h.get("scenario"), "seed": h.get("seed"),
                     "scale": h.get("scale"), "vehicles": h.get("vehicles"), "dev_run": h.get("dev_run"),
                     "synthetic_jobs": bool(_g(m, "value", "synthetic_jobs")),
                     "operator_kind": _g(h, "operator", "kind"), "log_sha256": h.get("log_sha256"),
                     **{k: f(m) for k, _, f, _ in HEADLINE}})

    # unpaired means by group and scale within a scenario (a scale changes the fleet and the demand)
    unpaired: dict[str, dict[str, Any]] = {}
    for s in scenarios:
        unpaired[s] = {}
        for g in names:
            scales = sorted({_key_pair(m)[2] for m in groups[g] if _key_pair(m)[0] == s}, key=lambda x: (x is None, x))
            for sc in scales:
                xs = [m for m in groups[g] if _key_pair(m)[0] == s and _key_pair(m)[2] == sc]
                unpaired[s][f"{g} x{sc}"] = {"group": g, "scale": sc, "runs": len(xs),
                                             **{k: _r(mean(_num(f(m)) for m in xs)) for k, _, f, _ in HEADLINE}}

    paired: dict[str, dict[str, Any]] = {}
    if baseline is not None:
        base = {(_key_pair(m)): m for m in groups[baseline]}
        for s in scenarios:
            paired[s] = {}
            for g in names:
                if g == baseline:
                    continue
                pairs = [(m, base[_key_pair(m)]) for m in groups[g] if _key_pair(m)[0] == s and _key_pair(m) in base]
                if not pairs:
                    continue
                res: dict[str, Any] = {"pairs": len(pairs)}
                for k, _, f, _ in HEADLINE:
                    d = [_num(f(a)) - _num(f(b)) for a, b in pairs if _num(f(a)) is not None and _num(f(b)) is not None]
                    # one pair has no interval
                    lo, hi = bootstrap_mean_ci(d, BOOTSTRAP_SEED, BOOTSTRAP_N) if len(d) >= 2 else (None, None)
                    res[k] = {"n": len(d), "diff": _r(mean(d)), "lo": _r(lo), "hi": _r(hi)}
                paired[s][g] = res

    return {
        "version": VERSION,
        "not_evidence": NOT_EVIDENCE,
        "bootstrap": {"seed": BOOTSTRAP_SEED, "n": BOOTSTRAP_N, "level": 0.95, "unit": "a (scenario, seed, scale) pair"},
        "baseline": baseline,
        "groups": {g: len(groups[g]) for g in names},
        "scenarios": scenarios,
        "headline": [{"key": k, "label": lab, "higher_is_better": hb} for k, lab, _, hb in HEADLINE],
        "runs": rows,
        "unpaired": unpaired,
        "paired": paired,
        "counterfactual": counterfactual(ms),
        "sweep": sweep(ms),
        "flags": {
            "dev_runs": sum(1 for r in rows if r["dev_run"]),
            "synthetic_jobs": sum(1 for r in rows if r["synthetic_jobs"]),
            "decided_by_script_or_model": sum(1 for r in rows if r["operator_kind"] in ("script", "model")),
        },
    }


def _r(x: float | None, d: int = 4) -> float | None:
    return None if x is None else round(x, d)


def counterfactual(ms: list[tuple[Path, dict[str, Any]]]) -> dict[str, Any]:
    """For each (scenario, seed, scale): every parcel whose order reached a person in at least one
    run, its outcome and value under each (variant, arm), and what became of its held orders
    there. Runs diverge after their first differing decision: this compares outcomes under
    policies, not one decision with all else equal (METRICS.md 6.3)."""
    by_pair: dict[tuple[str, Any, Any], list[dict[str, Any]]] = defaultdict(list)
    for _, m in ms:
        by_pair[_key_pair(m)].append(m)
    out = {}
    for key, xs in sorted(by_pair.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]), str(kv[0][2]))):
        reached = set()
        for m in xs:
            for pid, p in (m.get("parcels") or {}).items():
                if p.get("reached_person"):
                    reached.add(pid)
        if not reached:
            continue
        groups = sorted({_key_group(m) for m in xs})
        actions: dict[str, dict[str, list[str]]] = {}
        for m in xs:
            g = _key_group(m)
            acts: dict[str, list[str]] = defaultdict(list)
            for it in _g(m, "impact", "items") or []:
                if it.get("parcel"):
                    acts[it["parcel"]].append(str(it.get("action")))
            actions[g] = acts
        rows = []
        for pid in sorted(reached):
            row: dict[str, Any] = {"parcel": pid}
            price = None
            for m in xs:
                g = _key_group(m)
                p = (m.get("parcels") or {}).get(pid)
                if p is None:
                    row[g] = None
                    continue
                price = p.get("price", price)
                row[g] = {"state": p.get("state"), "late_s": p.get("late_s"), "earned": p.get("earned"),
                          "held": actions.get(g, {}).get(pid, [])}
            row["price"] = price
            rows.append(row)
        out[f"{key[0]} seed {key[1]} scale {key[2]}"] = {"groups": groups, "parcels": rows}
    return out


def sweep(ms: list[tuple[Path, dict[str, Any]]]) -> dict[str, Any]:
    """Where a (scenario, variant, arm) was run at several scales: the headline against fleet
    size (evaluation.md section 8's frontier)."""
    by: dict[tuple[str, str], dict[Any, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for _, m in ms:
        by[(_key_pair(m)[0], _key_group(m))][m["header"].get("scale")].append(m)
    out = {}
    for (s, g), scales in sorted(by.items()):
        if len(scales) < 2:
            continue
        pts = []
        for sc in sorted(scales, key=lambda x: (x is None, x)):
            xs = scales[sc]
            pts.append({
                "scale": sc, "runs": len(xs),
                "vehicles": _r(mean(_num(m["header"].get("vehicles")) for m in xs), 1),
                "value_per_operator_hour_usd": _r(mean(_num(_g(m, "value", "value_per_operator_hour_usd")) for m in xs), 2),
                "capture_ratio": _r(mean(_num(_g(m, "value", "capture_ratio")) for m in xs)),
                "items_per_operator_hour": _r(mean(_num(_g(m, "oversight", "load", "items_per_operator_hour")) for m in xs), 2),
                "held_per_operator_hour": _r(mean(_num(_g(m, "oversight", "load", "held_per_operator_hour")) for m in xs), 2),
                "precursors_per_1000_vh": _r(mean(_num(_g(m, "harm", "precursor_total", "rates", "per_1000_vehicle_hours", "rate")) for m in xs), 1),
                "ratio_label": xs[0]["header"].get("ratio_label"),
            })
        out[f"{s} {g}"] = pts
    return out
