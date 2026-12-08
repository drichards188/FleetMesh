"""compute(run_dir): one run's measures, from its run directory alone (METRICS.md)."""

from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

from . import VERSION
from .activity import vehicle_activity
from . import cost as cost_mod
from .cost import compute_cost, load_costs
from .flood import IMPORTANT_PATH, compute_flood, compute_important
from .harm import compute_harm, truth_harms, vehicles_down
from .hub import compute_hub
from .impact import decision_impacts, score_reference, uid_names
from .logs import RunDir, find, read_run_dir
from .model import build, keyed_decisions, operators_of
from .nav import compute_nav
from .oversight import KNOBS, PASS_MARKS_VERSION, compute_oversight, vehicle_count
from .queue import compute_queue
from .risk import compute_risk
from .shortfall import CAUSES_PATH, compute_shortfall
from .notsent import compute_not_sent
from .staffing import compute_staffing
from .scenario import REPO, dispatch_name, load_dispatch, load_platforms, load_reference, places, run_scenario_dir
from .triage import compute_spend, compute_triage
from .value import compute_value, harm_beside, value_at_stake

NOT_EVIDENCE = ("The vehicles, the conditions and the prices are simulated: a result compares configurations "
                "and forecasts no real operation. A run decided by a script or a model is not evidence about people "
                "(evaluation.md section 9).")
ANCHOR_MAX_RATIO = 43.0


def sites_of(run: dict[str, Any]) -> int:
    s = run.get("sites")
    return int(s) if isinstance(s, (int, float)) and not isinstance(s, bool) and s >= 1 else 1


def disruptions_of(rd: RunDir) -> dict[str, Any] | None:
    """The run's disruption regime (run.json `disruptions`, eval/headless/run.py: its hazards with
    their rates and compression, its placed faults) and what the log says struck: the
    `delivery.event`s of kind `disruption` (docs/design/disruptions.md), counted by type and by
    source (drawn, placed, scenario), each strike or start once. None for a run from before."""
    regime = rd.run.get("disruptions") if isinstance(rd.run.get("disruptions"), dict) else None
    recs = [r.get("data") for r in rd.audit.records
            if r.get("type") == "delivery.event" and r.get("kind") == "disruption" and isinstance(r.get("data"), dict)]
    if regime is None and not recs:
        return None
    struck = [d for d in recs if d.get("phase") in (None, "strike", "start")]
    by_type: dict[str, int] = {}
    by_source: dict[str, int] = {}
    for d in struck:
        by_type[str(d.get("type"))] = by_type.get(str(d.get("type")), 0) + 1
        by_source[str(d.get("source"))] = by_source.get(str(d.get("source")), 0) + 1
    # a miss (the strike found its vehicle on the ground) is logged so arms can be compared, never
    # charged; a `down` is a vehicle on the ground not by its plan, by what brought it down
    missed: dict[str, int] = {}
    down: dict[str, int] = {}
    for d in recs:
        if d.get("phase") == "miss":
            missed[str(d.get("type"))] = missed.get(str(d.get("type")), 0) + 1
        elif d.get("phase") == "down":
            down[str(d.get("type"))] = down.get(str(d.get("type")), 0) + 1
    return {**(regime or {}), "struck": len(struck), "struck_by_type": dict(sorted(by_type.items())),
            "struck_by_source": dict(sorted(by_source.items())),
            "missed_by_type": dict(sorted(missed.items())), "came_down_by_type": dict(sorted(down.items()))}


def officer_off_watch(rd: RunDir, m) -> dict[str, Any] | None:
    """When and why the officer went off watch before the run's end, or None: run.json's
    `officer_off_watch_before_end` (the runner's, 2026-12-06), else its `officer_spend.off_watch`,
    else the officer log's `off_watch` record. A run with no officer is None."""
    run = rd.run
    if not isinstance(run.get("officer"), dict):
        return None
    off = run.get("officer_off_watch_before_end")
    if not isinstance(off, dict):
        off = (run.get("officer_spend") or {}).get("off_watch") if isinstance(run.get("officer_spend"), dict) else None
    if not isinstance(off, dict):
        off = next(({"at_s": r.get("t_s"), "why": r.get("why")} for r in rd.officer_log or []
                    if isinstance(r, dict) and r.get("kind") == "off_watch"), None)
    if not isinstance(off, dict) or not isinstance(off.get("at_s"), (int, float)):
        return None
    if float(off["at_s"]) >= m.end_s - 1.0:
        return None
    return {"at_s": round(float(off["at_s"]), 1), "why": off.get("why"), "end_s": round(m.end_s, 1)}


def validity(rd: RunDir, m) -> dict[str, Any]:
    """measure-12: whether the run's measures can be trusted as a whole run: run.json says it
    finished (`ok`), and its truth reaches its stated end (the last truth sample within
    LOG_END_SLACK_S of `end_s`; the audit log's end is reported). A run that fails is flagged loudly in the header and
    left out of every mean (compare, the page for experts): a run killed part-way (the officer
    audit's two model runs ended at 4,560 s and 3,810 s of a stated 8,930 s) was measured to its
    stated end as if it had run."""
    why = []
    run = rd.run
    if run.get("ok") is False:
        why.append(f"run.json says it did not finish: {run.get('error') or 'no error given'}")
    stated = float(run.get("end_s") or 0.0)
    t0 = (m.t0_ms or 0) / 1000.0
    last_audit = max(((int(r.get("t") or 0) / 1000.0 - t0) for r in rd.audit.records[-200:] if r.get("t") is not None),
                     default=None)
    last_truth = None
    if rd.truth:
        s = rd.truth[-1]
        last_truth = float(s["wall"]) - t0 if s.get("wall") is not None else float(s.get("t") or 0.0)
    # the truth is sampled every 10 s to the end whatever happens, so it says where a run stopped;
    # the audit log can be quiet for minutes and is reported, not judged
    # (a truth of a few hand-placed samples, as a test writes, is not judged)
    if (stated > 0 and last_truth is not None and len(rd.truth) >= MIN_TRUTH_SAMPLES
            and last_truth < stated - LOG_END_SLACK_S):
        why.append(f"the truth ends at {last_truth:.0f} s of a stated {stated:.0f} s")
    # measure-13: the runner's own word on where the run ended (run.json `ended_s`, `stopped_early`,
    # 2026-12-06), read before the truth's
    ended = run.get("ended_s")
    stopped = run.get("stopped_early")
    if stopped:
        d = stopped if isinstance(stopped, dict) else {}
        why.append(f"run.json says it stopped early, at {d.get('ended_s')} s of {d.get('end_s')} s: "
                   f"{d.get('why') or d.get('reason') or stopped}")
    elif (isinstance(ended, (int, float)) and not isinstance(ended, bool) and stated > 0
          and float(ended) < stated - LOG_END_SLACK_S):
        why.append(f"run.json says it ended at {float(ended):.0f} s of a stated {stated:.0f} s")
    return {"valid": not why, "why": why,
            "audit_ends_s": None if last_audit is None else round(last_audit, 1),
            "truth_ends_s": None if last_truth is None else round(last_truth, 1), "stated_end_s": stated or None,
            "ended_s": float(ended) if isinstance(ended, (int, float)) and not isinstance(ended, bool) else None}


LOG_END_SLACK_S = 120.0
MIN_TRUTH_SAMPLES = 20


def header(rd: RunDir, m, n_vehicles: int | None, cost: dict[str, Any] | None = None) -> dict[str, Any]:
    run = rd.run
    regime = disruptions_of(rd)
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
        # measure-12: a run that did not finish, or whose logs end before its stated end, is not a
        # whole run: flagged here and left out of every mean
        "run_valid": validity(rd, m),
        "scenario": run.get("scenario") or ev.get("scenario"),
        "seed": run.get("seed") if run.get("seed") is not None else ev.get("seed"),
        "scale": run.get("scale") if run.get("scale") is not None else ev.get("scale"),
        # how many times the scenario's drone hubs were copied (eval/headless/sites.py); a run
        # from before there were sites ran the scenario as written: 1
        "sites": sites_of(run),
        "variant": run.get("variant"),
        "arm": run.get("arm"),
        "operator": {"kind": op.get("kind"), "id": op.get("id"), "backend": op.get("backend"), "model": op.get("model")},
        "operator_arm": run.get("operator_arm"),
        # the AI watch officer that triaged before the operator (rules 7), when the run had one
        "officer": ({k: run["officer"].get(k) for k in ("id", "kind", "backend", "model", "strong_model", "effort", "clock")}
                    if isinstance(run.get("officer"), dict) else None),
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
        "cost_list": (cost or {}).get("cost_list"),
        "cost_list_note": None if (cost or {}).get("available") else (cost or {}).get("reason", "no cost computed"),
        "pass_marks_version": PASS_MARKS_VERSION,
        # docs/design/disruptions.md: what the scenario put on the world, at what compression (stated
        # in every report), and what struck; else what a run.json says was injected
        # (`disruption_regime`, or `disruption`). The page for experts groups by its type (section 6.1)
        "disruption_regime": regime or run.get("disruption_regime") or run.get("disruption"),
        "planted_prevalence": None,
        "vehicles": n_vehicles,
        "vehicles_per_operator": None if ratio is None else round(ratio, 2),
        "ratio_label": None if ratio is None else ("anchored" if ratio <= ANCHOR_MAX_RATIO else "exploratory"),
        "start_s": 0.0,
        "end_s": round(m.end_s, 3),
        # the order window and the drain (METRICS.md 2.9): a run with none recorded is scored to its
        # end only; per-hour figures are over the window (`rate_s`), none for less than an hour of it
        "orders_until_s": m.orders_until_s,
        "drain_s": m.drain_s,
        "rate_s": round(m.rate_s, 3),
        "scored_to_end_only": not m.drained,
        "short_run": m.short,
        # the officer went off watch (a budget spent, the CLI stopped) before the run's end: the
        # run is flagged, listed, and left out of group means (METRICS.md 3.7)
        "officer_off_watch_before_end": officer_off_watch(rd, m),
        "knobs": KNOBS,
        "missing": rd.missing,
        "not_evidence": NOT_EVIDENCE,
        "null_reasons": {
            **({} if regime or run.get("disruption_regime") or run.get("disruption") else
               {"disruption_regime": "a run from before the disruptions were logged (disruptions.md section 3)"}),
            "planted_prevalence": "no planted items exist yet (evaluation.md section 6)",
        },
    }


def compute_dir(rd: RunDir, costs_path: Path | None = None) -> dict[str, Any]:
    m = build(rd)
    n_veh = vehicle_count(m, rd.truth, rd.fleet)
    run = rd.run
    scen = run.get("scenario") or (((m.run_event or {}).get("data") or {}).get("scenario"))
    # the scenario files the run ran with: its own copy with more sites, else sim/scenarios/<name>
    sd = run_scenario_dir(rd.path, {**run, "scenario": scen})
    disp = load_dispatch(sd)
    pl = places(disp)
    platforms = load_platforms()
    decisions = keyed_decisions(m, rd.decisions)
    value, outcomes = compute_value(m, run)
    over = compute_oversight(m, run, decisions, n_veh, outcomes)
    if value.get("available"):
        value["value_at_stake_per_decision"] = value_at_stake(m, outcomes)
        dec = over["quality"]["decisions_by_operator"]
        value["decisions_per_operator_hour"] = over["quality"]["decisions_per_operator_hour"]
        value["value_at_stake_decided_usd"] = round(sum(
            outcomes[i.parcel]["price"] for i in m.items
            if i.cls == "held" and i.outcome in ("approve", "reject") and i.by and i.parcel in outcomes), 2) if dec else 0.0
    tr = truth_harms(m, rd.truth, pl, platforms)
    costs, sha, why = load_costs(costs_path)
    # what becomes of an aircraft that came down under its parachute is the cost list's (measure-11)
    down = vehicles_down(m, tr, str(((costs or {}).get("parachute") or {}).get("outcome") or "repaired"),
                         hubs=pl.get("hubs") or [])
    harm = compute_harm(m, value, outcomes, tr, n_veh, over["quality"]["decisions_by_operator"],
                        over["quality"].get("approvals_in_flagged_streaks"), down)
    impacts = decision_impacts(m, outcomes, decisions, harm.get("events") or {})
    if value.get("available"):
        value["lost_to_decisions"]["harm_beside"] = harm_beside(value, harm, impacts)
    ref = score_reference(m, load_reference(sd), uid_names(rd.fleet, rd.truth),
                          officer_on=bool(run.get("officer")) or m.officer_seen)
    act = vehicle_activity(m, rd.truth, platforms, rd.fleet)
    cost = compute_cost(m, run, value, outcomes, act, costs, sha, why, tr, down)
    cost["activity"] = act
    hub = compute_hub(m, rd.truth, pl, platforms, costs, tr)
    queue = compute_queue(m, decisions, over, run.get("clock"))
    flood = compute_flood(m, run, rd.inbox, value, cost, harm, decisions)
    important = compute_important(m, run, tr, outcomes, ref, rd.inbox, decisions, down,
                                  looks_known="decisions.jsonl" not in rd.missing)
    shortfall = compute_shortfall(m, outcomes, rd.audit.records)
    by_parcel = shortfall.pop("_cause_by_parcel", {})
    # the models' spend by actor (METRICS.md 3.8): from measure-18 a line of the bottom line
    spend = compute_spend(run, rd.model_calls, 0.0 if m.short else m.rate_s)
    # measure-12: risk priced by exposure and at the real rate, harm to people, and the bottom line
    # measure-18: the people the fleet needs to keep oversight at the pass marks (METRICS.md 9.3)
    staffing = compute_staffing(m, decisions, rd.inbox, run, costs, n_veh, over)
    ledger: dict[str, Any] = {}
    risk = compute_risk(m, run, rd.truth, value, shortfall, cost, costs, platforms, pl, sd, tr=tr, spend=spend,
                        staffing=staffing, ledger=ledger)
    # measure-18: what each decision not to send forwent and avoided (METRICS.md 5.3)
    not_sent = compute_not_sent(m, outcomes, shortfall, ledger, rd.whatif, decisions, costs, platforms)
    avoided = {"harm_avoided": {"estimate_usd": not_sent["estimate"]["expected_harm_avoided_usd"],
                                "whatif_usd": (not_sent["whatif"].get("harm_avoided_usd")
                                               if not_sent["whatif"].get("available") else None),
                                "see": "not_sent (METRICS.md 5.3)"},
               "harm_avoided_reason": None}
    if value.get("available") and isinstance(value["lost_to_decisions"].get("harm_beside"), dict):
        value["lost_to_decisions"]["harm_beside"].update(avoided)
    if isinstance(shortfall.get("decisions"), dict):
        shortfall["decisions"].update(avoided)
    return {
        "version": VERSION,
        "header": header(rd, m, n_veh, cost),
        "value": value,
        "shortfall": shortfall,
        "cost": cost,
        "risk": risk,
        "oversight": over,
        "triage": compute_triage(m, run, rd.officer_log, rd.model_calls),
        "spend": spend,
        "queue": queue,
        "staffing": staffing,
        "not_sent": not_sent,
        "harm": harm,
        "nav": compute_nav(m, rd.truth),
        "hub": hub,
        "flood": flood,
        "important": important,
        "impact": impacts,
        "reference": ref,
        "parcels": {pid: {**{k: o[k] for k in ("class", "price", "state", "earned", "late_s", "reached_person")},
                          **({"shortfall_cause": by_parcel[pid]} if pid in by_parcel else {})}
                    for pid, o in sorted(outcomes.items())},
    }


def _sha256(path: Path | None) -> str | None:
    if path is None or not Path(path).exists():
        return None
    h = hashlib.sha256()
    # a gzipped log is hashed as its content, so compressing a run's logs leaves its key unchanged
    with (gzip.open(path, "rb") if Path(path).suffix == ".gz" else open(path, "rb")) as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def cache_key(run_dir: Path | str, costs_path: Path | None = None) -> dict[str, Any]:
    """What a run's measures depend on (METRICS.md section 6): the package version, every input
    file in the run directory, and the files read beside it (the scenario's reference and
    dispatch, the platforms, the price and cost lists), each by its sha256. compare reuses a
    measures.json only when this matches."""
    run_dir = Path(run_dir)
    run: dict[str, Any] = {}
    try:
        got = json.loads((run_dir / "run.json").read_text())
        run = got if isinstance(got, dict) else {}
    except (OSError, json.JSONDecodeError):
        pass
    # a run with more sites read its own copy of the scenario (run.json `scenario_dir`)
    sd = run_scenario_dir(run_dir, run)
    disp_name = dispatch_name(sd) if sd is not None else "dispatch.toml"
    files = {n: _sha256(find(run_dir, n)) for n in ("audit.jsonl", "truth.jsonl", "decisions.jsonl", "officer.jsonl",
                                                    "model_calls.jsonl", "inbox.jsonl")}
    files["run.json"] = _sha256(run_dir / "run.json")
    files["audit.fleet.json"] = _sha256(run_dir / "audit.fleet.json")
    files["work/bridge-fleet.json"] = _sha256(run_dir / "work" / "bridge-fleet.json")
    files["whatif.json"] = _sha256(run_dir / "whatif.json")
    return {
        "version": VERSION,
        "inputs": files,
        "reference": _sha256(sd / "reference.toml") if sd else None,
        "dispatch": _sha256(sd / disp_name) if sd else None,
        # measure-12: the restrictions a scenario publishes and its land/water grid (risk.py)
        "scenario": _sha256(sd / "scenario.toml") if sd else None,
        "events": _sha256(sd / "events.toml") if sd else None,
        "important": _sha256(IMPORTANT_PATH),
        "platforms": _sha256(REPO / "sim" / "platforms.toml"),
        "prices": _sha256(REPO / "sim" / "prices.toml"),
        "costs": _sha256(Path(costs_path) if costs_path is not None else cost_mod.COSTS_PATH),
        "causes": _sha256(CAUSES_PATH),
    }


def compute(run_dir: Path | str, write: bool = True, costs_path: Path | None = None) -> dict[str, Any]:
    """One run's measures from its run directory; writes `measures.json` there when `write`."""
    run_dir = Path(run_dir)
    out = compute_dir(read_run_dir(run_dir), costs_path)
    out["cache_key"] = cache_key(run_dir, costs_path)
    if write:
        (run_dir / "measures.json").write_text(json.dumps(out, indent=1, default=_jsonable) + "\n")
    return out


def _jsonable(x: Any) -> Any:
    if isinstance(x, set):
        return sorted(x)
    if isinstance(x, Path):
        return str(x)
    raise TypeError(f"{type(x).__name__} is not JSON")
