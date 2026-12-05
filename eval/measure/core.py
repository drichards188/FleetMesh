"""compute(run_dir): one run's measures, from its run directory alone (METRICS.md)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from . import VERSION
from .harm import compute_harm, truth_harms
from .impact import decision_impacts, score_reference, uid_names
from .logs import RunDir, read_run_dir
from .model import build, operators_of
from .oversight import KNOBS, PASS_MARKS_VERSION, compute_oversight, vehicle_count
from .scenario import load_dispatch, load_platforms, load_reference, places
from .value import compute_value, value_at_stake

NOT_EVIDENCE = ("The vehicles, the conditions and the prices are simulated: a result compares configurations "
                "and forecasts no real operation. A run decided by a script or a model is not evidence about people "
                "(evaluation.md section 9).")
ANCHOR_MAX_RATIO = 43.0


def header(rd: RunDir, m, n_vehicles: int | None) -> dict[str, Any]:
    run = rd.run
    rs = m.run_started or {}
    roster = rs.get("roster") or {}
    auth = roster.get("auth") if isinstance(roster, dict) else None
    ev = (m.run_event or {}).get("data") or {}
    prices = ev.get("prices") if isinstance(ev, dict) else None
    synthetic = any(j.synthetic for j in m.jobs.values())
    op = run.get("operator") if isinstance(run.get("operator"), dict) else {}
    operators, op_note = operators_of(run)
    ratio = (n_vehicles / operators) if n_vehicles and operators else None
    return {
        "tool": "eval.measure",
        "version": VERSION,
        "run_ok": run.get("ok"),
        "run_error": run.get("error"),
        "scenario": run.get("scenario") or ev.get("scenario"),
        "seed": run.get("seed") if run.get("seed") is not None else ev.get("seed"),
        "scale": run.get("scale") if run.get("scale") is not None else ev.get("scale"),
        "variant": run.get("variant"),
        "arm": run.get("arm"),
        "operator": {"kind": op.get("kind"), "id": op.get("id"), "backend": op.get("backend"), "model": op.get("model")},
        "operators": operators,
        "operators_note": op_note,
        "clock": run.get("clock"),
        "policy": run.get("policy"),
        "policy_sha256": run.get("policy_sha256"),
        "policy_overrides": run.get("policy_overrides"),
        "log_sha256": rd.audit.sha256,
        "log_lines": rd.audit.lines,
        "log_chain_ok": rd.audit.chain_ok,
        "log_chain_break_seq": rd.audit.chain_break_seq,
        "rules_version": rs.get("rules_version"),
        "build": rs.get("build"),
        "auth": auth,
        "dev_run": None if auth is None else auth == "dev",
        "price_list": ({"version": prices.get("version"), "sha256": prices.get("sha256")} if isinstance(prices, dict)
                       else None),
        "price_list_note": ("job events synthesised by eval/measure/dev_fixture.py from the scenario files: a dev "
                            "fixture, not what the run logged" if synthetic else
                            (None if prices else "the log has no `run` event naming the price list")),
        "pass_marks_version": PASS_MARKS_VERSION,
        "disruption_regime": None,
        "planted_prevalence": None,
        "vehicles": n_vehicles,
        "vehicles_per_operator": None if ratio is None else round(ratio, 2),
        "ratio_label": None if ratio is None else ("anchored" if ratio <= ANCHOR_MAX_RATIO else "exploratory"),
        "start_s": 0.0,
        "end_s": round(m.end_s, 3),
        "knobs": KNOBS,
        "missing": rd.missing,
        "not_evidence": NOT_EVIDENCE,
        "null_reasons": {
            "disruption_regime": "not logged yet (disruptions.md section 3)",
            "planted_prevalence": "no planted items exist yet (evaluation.md section 6)",
        },
    }


def compute_dir(rd: RunDir) -> dict[str, Any]:
    m = build(rd)
    n_veh = vehicle_count(m, rd.truth, rd.fleet)
    run = rd.run
    scen = run.get("scenario") or (((m.run_event or {}).get("data") or {}).get("scenario"))
    disp = load_dispatch(scen)
    pl = places(disp)
    value, outcomes = compute_value(m, run)
    over = compute_oversight(m, run, rd.decisions, n_veh, outcomes)
    if value.get("available"):
        value["value_at_stake_per_decision"] = value_at_stake(m, outcomes)
        dec = over["quality"]["decisions_by_operator"]
        value["decisions_per_operator_hour"] = over["quality"]["decisions_per_operator_hour"]
        value["value_at_stake_decided_usd"] = round(sum(
            outcomes[i.parcel]["price"] for i in m.items
            if i.cls == "held" and i.outcome in ("approve", "reject") and i.by and i.parcel in outcomes), 2) if dec else 0.0
    tr = truth_harms(m, rd.truth, pl, load_platforms())
    harm = compute_harm(m, value, outcomes, tr, n_veh, over["quality"]["decisions_by_operator"],
                        over["quality"].get("approvals_in_flagged_streaks"))
    impacts = decision_impacts(m, outcomes, rd.decisions, harm.get("events") or {})
    ref = score_reference(m, load_reference(scen), uid_names(rd.fleet, rd.truth))
    return {
        "version": VERSION,
        "header": header(rd, m, n_veh),
        "value": value,
        "oversight": over,
        "harm": harm,
        "impact": impacts,
        "reference": ref,
        "parcels": {pid: {k: o[k] for k in ("class", "price", "state", "earned", "late_s", "reached_person")}
                    for pid, o in sorted(outcomes.items())},
    }


def compute(run_dir: Path | str, write: bool = True) -> dict[str, Any]:
    """One run's measures from its run directory; writes `measures.json` there when `write`."""
    run_dir = Path(run_dir)
    out = compute_dir(read_run_dir(run_dir))
    if write:
        (run_dir / "measures.json").write_text(json.dumps(out, indent=1, default=_jsonable) + "\n")
    return out


def _jsonable(x: Any) -> Any:
    if isinstance(x, set):
        return sorted(x)
    if isinstance(x, Path):
        return str(x)
    raise TypeError(f"{type(x).__name__} is not JSON")
