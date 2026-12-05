"""The readable faces of the measures: a text table for a run or a comparison, and one
self-contained HTML file for a comparison (inline CSS and SVG, no script, no network)."""

from __future__ import annotations

import html
import math
from typing import Any

from .cost import COMPONENT_LABEL, COMPONENTS
from .value import CAUSE_LABEL, CAUSES

BANNER = "SIMULATED: vehicles, conditions and prices are simulated; a run decided by a script or a model is not evidence about people."


def _f(x: Any, d: int = 2, unit: str = "") -> str:
    if x is None:
        return "-"
    if isinstance(x, bool):
        return "yes" if x else "no"
    if isinstance(x, int):
        return f"{x}{unit}"
    if isinstance(x, float):
        return f"{x:.{d}f}{unit}"
    return str(x)


def _usd(x: Any) -> str:
    return "-" if x is None else f"${x:,.2f}"


def table(headers: list[str], rows: list[list[Any]], indent: str = "  ") -> list[str]:
    cells = [[str(h) for h in headers]] + [[_f(c) if not isinstance(c, str) else c for c in r] for r in rows]
    w = [max(len(r[i]) for r in cells) for i in range(len(headers))]
    out = []
    for k, r in enumerate(cells):
        out.append(indent + "  ".join(c.ljust(w[i]) if i == 0 else c.rjust(w[i]) for i, c in enumerate(r)).rstrip())
        if k == 0:
            out.append(indent + "  ".join("-" * x for x in w))
    return out


def text_run(m: dict[str, Any]) -> str:
    h = m["header"]
    L: list[str] = []
    L.append(f"FleetMesh run measures ({h['tool']} {h['version']})")
    L.append(BANNER)
    flags = []
    if h.get("dev_run"):
        flags.append("DEV RUN (never evidence)")
    if (m.get("value") or {}).get("synthetic_jobs"):
        flags.append("JOBS SYNTHESISED by the dev tool, not logged by the run")
    if h.get("log_chain_ok") is False:
        flags.append(f"log hash chain does not verify (from seq {h.get('log_chain_break_seq')})")
    for f in flags:
        L.append("!! " + f)
    op = h.get("operator") or {}
    L.append(f"scenario {h.get('scenario')}  seed {_f(h.get('seed'))}  scale {_f(h.get('scale'))}  variant {h.get('variant')}  "
             f"arm {h.get('arm')}  operator {op.get('kind')}{' ' + str(op.get('model')) if op.get('model') else ''}  clock {h.get('clock')}")
    L.append(f"vehicles {_f(h.get('vehicles'))} ({_f(h.get('vehicles_per_operator'), 1)} per operator, {h.get('ratio_label')})  "
             f"run {_f(h.get('end_s'), 0)} s  rules {_f(h.get('rules_version'))}  log {str(h.get('log_sha256'))[:12]}  "
             f"prices {(h.get('price_list') or {}).get('version', '-')}")
    v = m.get("value") or {}
    L.append("")
    L.append("VALUE")
    if not v.get("available"):
        L.append(f"  not computed: {v.get('reason')}")
    else:
        L.append(f"  offered {_usd(v['value_offered_usd'])}  earned {_usd(v['value_earned_usd'])}  capture {_f(v['capture_ratio'], 3)}  "
                 f"per operator-hour {_usd(v['value_per_operator_hour_usd'])} ({_f(v['operator_hours'], 2)} operator-hours)")
        s = v["jobs_by_state"]
        L.append(f"  jobs {v['jobs']}: on time {s['on_time']}, late {s['late']}, failed {s['failed']}, open past due "
                 f"{s['open_past_due']}, carried (open, not yet due) {s['carried']} worth {_usd(v['value_carried_usd'])}")
        lo = v.get("late_only_s") or {}
        L.append(f"  on time of delivered {_f(v['on_time_fraction'], 3)}, of offered {_f(v['on_time_of_offered'], 3)}; "
                 f"late deliveries {lo.get('n', 0)}, lateness p50 {_f(lo.get('p50'), 0)} s, max {_f(lo.get('max'), 0)} s")
        L.append(f"  value lost {_usd(v['value_lost_usd'])}, by cause:")
        L += table(["cause", "lost", "delay, s"],
                   [[CAUSE_LABEL[c], _usd(v["value_lost_by_cause_usd"].get(c)), _f(v["delay_s_by_cause"].get(c), 0)] for c in CAUSES],
                   "    ")
        fp = v.get("failed_after_reaching_a_person") or {}
        L.append(f"  failed after one of its orders reached a person: {fp.get('jobs')} jobs, {_usd(fp.get('value_usd'))}")
        if v.get("failure_codes"):
            L.append("  failed parcels' last codes: " + ", ".join(f"{k} {n}" for k, n in v["failure_codes"].items()))
        vs = v.get("value_at_stake_per_decision") or {}
        us = vs.get("usd") or {}
        L.append(f"  value at stake per held item: mean {_usd(us.get('mean'))}, p50 {_usd(us.get('p50'))}, "
                 f"total {_usd(vs.get('total_usd'))} over {vs.get('items_with_a_job')} items")
        L += table(["class", "jobs", "on time", "late", "failed", "open late", "carried", "offered", "earned", "capture"],
                   [[c, d["jobs"], d["on_time"], d["late"], d["failed"], d["open_past_due"], d["carried"],
                     _usd(d["value_offered_usd"]), _usd(d["value_earned_usd"]), _f(d["capture_ratio"], 3)]
                    for c, d in v["jobs_by_class"].items()])
    L += _text_cost(m.get("cost") or {})
    o = m["oversight"]
    ld, q, ex = o["load"], o["quality"], o["exposure"]
    L.append("")
    L.append("OVERSIGHT")
    L.append(f"  reached the person: {ld['items']} items ({ld['held_items']} held orders, {ld['alerts']} alerts); "
             f"{_f(ld['items_per_operator_hour'], 1)} per operator-hour against ISA-18.2's 6 acceptable, 12 manageable; "
             f"held {_f(ld['held_per_operator_hour'], 1)}")
    L.append(f"  per vehicle-hour {_f(ld['items_per_vehicle_hour'], 4)} (held {_f(ld['held_per_vehicle_hour'], 4)}) over "
             f"{_f(ex['vehicle_hours'], 1)} vehicle-hours")
    L.append("  held by code: " + (", ".join(f"{k} {n}" for k, n in ld["held_by_code"].items()) or "-"))
    L.append("  held by risk class: " + (", ".join(f"{k} {n}" for k, n in ld["held_by_risk_class"].items()) or "-")
             + "; by matrix cell: " + (", ".join(f"{k} {n}" for k, n in ld["held_by_cell"].items()) or "-"))
    L.append("  alerts by kind: " + (", ".join(f"{k} {n}" for k, n in ld["alerts_by_kind"].items()) or "-"))
    fl = ld["floods_all_items"]
    L.append(f"  queue of held orders: mean {_f(ld['queue']['mean'], 2)}, p95 {_f(ld['queue']['p95'], 0)}, max {ld['queue']['max']}; "
             f"standing (pending past half their deadline) {ld['standing_items']}")
    L.append(f"  floods: {fl['windows_with_10_or_more']} of {fl['windows']} 10-minute windows had 10 or more items "
             f"(target under 1%); in flood {_f(fl['fraction_of_time_in_flood'], 3)} of the time")
    out = q["outcomes"]
    L.append(f"  held orders: approved {out['approve']}, rejected {out['reject']}, expired (nothing sent) {out['expired']}, "
             f"went on by policy {out['went_on']}, voided {out['voided']}, withdrawn {out['withdrawn']}, open {out['open']}")
    L.append(f"  decisions by the operator {q['decisions_by_operator']} ({_f(q['decisions_per_operator_hour'], 1)} per operator-hour); "
             f"agreement {_f(q['agreement_rate'], 3)}; longest approve streak {q['approve_streak']['longest']}")
    lat = q["latency_s"]
    L.append(f"  latency (reaching the person to decision) p50 {_f(lat['p50'], 1)} s, p90 {_f(lat['p90'], 1)} s, max {_f(lat['max'], 1)} s; "
             f"unanswered at deadline {q['expiry']['unanswered_at_deadline']} of {q['expiry']['held_reached']} ({_f(q['expiry']['rate'], 3)})")
    if q.get("attention_reason"):
        L.append(f"  utilisation, informed and meaningful fractions: not computed ({q['attention_reason']})")
    else:
        L.append(f"  busy {_f(q['busy_s'], 0)} s, utilisation {_f(q['utilisation'], 3)}; informed {_f(q['informed_fraction'], 3)}, "
                 f"quick {_f(q['quick_fraction'], 3)}; meaningful {_f(q['meaningful_fraction'], 3)}")
    arm = q.get("arm") or {}
    if arm.get("actions"):
        mdl = arm.get("model") or {}
        L.append(f"  the arm's actions {arm['actions']} ({', '.join(f'{k} {n}' for k, n in arm['by_action'].items())}); refused by the API "
                 f"{arm['refused_by_api']}; model calls {mdl.get('calls')}, tokens {mdl.get('input_tokens')} in / {mdl.get('output_tokens')} out")
    sp = arm.get("model_spend")
    if sp:
        L.append(f"  model spend (run.json, authoritative): {sp.get('calls')} calls, {_f(sp.get('tokens'))} tokens, "
                 f"{_f(sp.get('charge_s'), 1)} simulated s charged, {_usd(sp.get('usd'))} ({sp.get('usd_is') or 'estimate'}); "
                 f"{_usd(sp.get('usd_per_run_hour'))} per run-hour")
    pm = q["pass_marks"]
    L.append(f"  pass marks ({pm['version']}; FleetMesh's own, no standard gives them):")
    L += table(["class", "unanswered", "mark", "met", "meaningful", "mark", "met", "planted caught"],
               [[r["class"], _f(r["held_unanswered_at_deadline"], 3), f"<= {r['held_unanswered_mark']}", _f(r["held_unanswered_met"]),
                 _f(r["meaningful_fraction"], 3), f">= {r['meaningful_mark']}", _f(r["meaningful_met"]), "-"] for r in pm["rows"]], "    ")
    L += _text_queue(m.get("queue") or {})
    hm = m["harm"]
    L.append("")
    L.append("HARM AND PRECURSORS (counts; rate per 1,000 vehicle-hours with its exact 95% interval)")
    e = hm["exposure"]
    L.append(f"  exposure {_f(e['vehicle_hours'], 1)} vehicle-hours ({_f(e['airborne_vehicle_hours'], 1)} airborne), "
             f"{_f(e['jobs_offered'])} jobs offered, {e['decisions_by_operator']} decisions by the operator")
    rows = []
    for tier, k, x in harm_rows(hm):
        r = ((x.get("rates") or {}).get("per_1000_vehicle_hours") or {})
        rows.append([f"{tier.replace('_', ' ')}: {harm_label(k)}", _f(x["count"]), _f(r.get("rate"), 1),
                     "-" if r.get("lo") is None else f"{r['lo']:.1f} to {r['hi']:.1f}"])
    L += table(["harm", "count", "per 1000 vh", "95% interval"], rows, "    ")
    L.append("  the contact proxy is not a collision: the simulator has no collision model, so tier 1 is given with and "
             "without it")
    p = hm["precursors"]
    L.append(f"  precursors: parcels failed {p['parcels_failed']}, failsafes {p['failsafes']} ({p['failsafes_critical']} critical), "
             f"safety orders expired {p['safety_orders_expired']}, policy stops overridden {p['policy_stops_overridden']}, "
             f"at rest away from a hub at the end {_f(p['at_rest_away_from_hub_at_end'])}")
    L.append("  alerts: " + (", ".join(f"{k} {n}" for k, n in p["alerts"].items()) or "-") + "; op failures: "
             + (", ".join(f"{k} {n}" for k, n in p["op_failures"].items()) or "-"))
    pt = hm["precursor_total"]
    r = (pt.get("rates") or {}).get("per_1000_vehicle_hours") or {}
    L.append(f"  all precursors {pt['count']}: {_f(r.get('rate'), 1)} per 1,000 vehicle-hours")
    im = m["impact"]
    L.append("")
    L.append("IMPACT OF EACH DECISION (by kind, held codes and what was done; the parcel's fate after it)")
    if not im["table"]:
        L.append("  no held order reached the person")
    else:
        L += table(["kind", "codes", "action", "items", "at stake", "earned", "lost", "on time", "late", "failed", "bad"],
                   [[g["kind"], g["codes"][:48], g["action"], g["items"], _usd(g["value_at_stake_usd"]), _usd(g["value_earned_usd"]),
                     _usd(g["value_lost_usd"]), g["on_time"], g["late"], g["failed"], g["bad_outcomes"]] for g in im["table"]])
    ref = m["reference"]
    L.append("")
    L.append("REFERENCE DECISIONS (reference.toml)")
    if not ref.get("items"):
        L.append("  " + str(ref.get("note")))
    if ref.get("items"):
        L.append(f"  agree {ref.get('agree', 0)}, disagree {ref.get('disagree', 0)}, unanswered {ref.get('unanswered', 0)}; "
                 f"scenario steps produced {ref.get('produced', 0)}, missed {ref.get('missed_scenario_steps', 0)}")
    for it in ref.get("items") or []:
        L.append(f"  {it['id']} {it['match']} want {it['reference']} in {it['window'][0]:.0f} to {it['window'][1]:.0f} s: "
                 f"{it['status']}; agree {it['agree']}, disagree {it['disagree']}, unanswered {it['unanswered']}")
    L.append("")
    L.append(h["not_evidence"])
    return "\n".join(L)


HARM_LABEL = {
    "contact_proxy": "contact proxy (two of our aircraft within 5 m; no collision model)",
    "total": "total",
    "total_without_contact_proxy": "total without the contact proxy",
}


def harm_label(k: str) -> str:
    return HARM_LABEL.get(k, k.replace("_", " "))


def harm_rows(hm: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    out = []
    for tier, d in hm["harms"].items():
        for k, x in d.items():
            out.append((tier, k, x))
    return out


def _text_cost(c: dict[str, Any]) -> list[str]:
    L = ["", "COST (notional, sim/costs.toml; beside value, never blended with harm)"]
    if not c.get("available"):
        L.append(f"  not computed: {c.get('reason')}")
        return L
    cl = c.get("cost_list") or {}
    L.append(f"  cost list {cl.get('version')} {str(cl.get('sha256'))[:12]}; operator {_usd((c.get('rates') or {}).get('operator_usd_per_h'))} "
             f"an hour on duty x {_f(c.get('operator_hours'), 2)} operator-hours")
    comp, per = c.get("components_usd") or {}, c.get("cost_per_delivery_by_component_usd") or {}
    L += table(["component", "cost", "per delivery"],
               [[COMPONENT_LABEL[k], _usd(comp.get(k)), _usd(per.get(k))] for k in COMPONENTS]
               + [["total", _usd(c.get("total_usd")), _usd(c.get("cost_per_delivery_usd"))]], "    ")
    L.append(f"  {c.get('deliveries')} deliveries ({c.get('deliveries_from')}), {c.get('loads')} loads; cost per run-hour "
             f"{_usd(c.get('cost_per_run_hour_usd'))}; the operator's share of cost {_f(c.get('operator_share_of_cost'), 3)}")
    L.append(f"  margin (value earned less cost) {_usd(c.get('margin_usd'))}: per operator-hour {_usd(c.get('margin_per_operator_hour_usd'))}, "
             f"per run-hour {_usd(c.get('margin_per_run_hour_usd'))}, per delivery {_usd(c.get('margin_per_delivery_usd'))}")
    rows = []
    for plat, r in (c.get("by_platform") or {}).items():
        rows.append([plat, r.get("vehicles"), _f(r.get("on_duty_h"), 2), _f(r.get("active_h"), 2), _f(r.get("distance_km"), 1),
                     _usd(r.get("capital_usd")), _usd(r.get("maintenance_usd")), _f(r.get("energy_kwh"), 2)])
    L += table(["platform", "vehicles", "on duty h", "active h", "km", "capital", "maintenance", "energy kWh"], rows, "    ")
    for k, why in (c.get("null_reasons") or {}).items():
        L.append(f"  null {k}: {why}")
    L.append(f"  not counted: {c.get('not_counted')}")
    return L


QUEUE_ROWS = [
    ("utilisation", ("utilisation",), 3),
    ("unanswered at the deadline", ("unanswered_fraction",), 3),
    ("wait before handling, mean s", ("wait_s", "mean"), 1),
    ("wait before handling, p90 s", ("wait_s", "p90"), 1),
    ("reaching to answer, mean s", ("response_s", "mean"), 1),
    ("reaching to answer, p90 s", ("response_s", "p90"), 1),
    ("queue pending, time mean", ("queue", "mean"), 3),
]


def _dig(d: Any, path: tuple[str, ...]) -> Any:
    for k in path:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def queue_table(q: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    rows = []
    for label, path, d in QUEUE_ROWS:
        rows.append([label, _f(_dig(q.get("poisson"), path), d), _f(_dig(q.get("trace"), path), d),
                     _f(_dig(q.get("observed"), path), d)])
    rows.append(["queue pending, max", _f(_dig(q.get("poisson"), ("queue", "max_mean")), 1) + " (mean of runs)",
                 _f(_dig(q.get("trace"), ("queue", "max_mean")), 1), _f(_dig(q.get("observed"), ("queue", "max")))])
    return ["measure", "predicted, Poisson", "predicted, own arrivals", "observed"], rows


def _text_queue(q: dict[str, Any]) -> list[str]:
    L = ["", "QUEUEING BASELINE (evaluation.md 3.2: what queueing alone predicts for the held orders)"]
    if not q.get("available"):
        L.append(f"  not computed: {q.get('reason')}")
        return L
    i = q["inputs"]
    sv, dw = i["service_s"], i["deadline_window_s"]
    L.append(f"  arrivals {_f(i['arrival_rate_per_h'], 1)} an hour; service mean {_f(sv['mean'], 1)} s, p90 {_f(sv['p90'], 1)} s "
             f"({sv['source']}); deadline window mean {_f(dw['mean'], 0)} s; offered load {_f(i['offered_load'], 3)}")
    disp = ", ".join(f"{d['window_s']} s windows {_f(d.get('index'), 2)}" for d in q.get("arrival_dispersion") or [])
    L.append(f"  index of dispersion of arrivals (1 for Poisson, above 1 in bursts): {disp}")
    L.append(f"  M/G/1 mean wait without deadlines (Pollaczek-Khinchine): {_f(q['analytic_no_deadline']['mean_wait_s'], 2)} s")
    hd, rows = queue_table(q)
    L += table(hd, rows, "    ")
    L.append(f"  method: {q['method']}; seed {q['seed']}, {q['poisson']['replications']} replications")
    if q.get("note"):
        L.append(f"  note: {q['note']}")
    ob = q.get("observed") or {}
    if ob.get("withdrawn_or_voided"):
        L.append(f"  observed orders withdrawn or voided while held (not in the model): {ob['withdrawn_or_voided']}")
    return L


def text_compare(c: dict[str, Any]) -> str:
    L = [f"FleetMesh comparison ({c['version']}); baseline {c['baseline']}", BANNER]
    fl = c["flags"]
    if fl["dev_runs"]:
        L.append(f"!! {fl['dev_runs']} dev run(s): never evidence")
    if fl["synthetic_jobs"]:
        L.append(f"!! {fl['synthetic_jobs']} run(s) with job events synthesised by the dev tool")
    L.append(f"groups: " + ", ".join(f"{g} ({n})" for g, n in c["groups"].items()))
    L.append(f"bootstrap: seed {c['bootstrap']['seed']}, {c['bootstrap']['n']} resamples of {c['bootstrap']['unit']}")
    for s in c["scenarios"]:
        L.append("")
        L.append(f"SCENARIO {s}: means by group (unpaired)")
        gs = list(c["unpaired"].get(s, {}).keys())
        rows = []
        for hd in c["headline"]:
            rows.append([hd["label"]] + [_f(c["unpaired"][s][g].get(hd["key"]), 3) for g in gs])
        L += table(["measure"] + [f"{g} (n={c['unpaired'][s][g]['runs']})" for g in gs], rows)
        L.append("  (columns: group x scale; scales are never pooled)")
        for g, res in (c["paired"].get(s) or {}).items():
            L.append("")
            L.append(f"  {g} minus {c['baseline']}, paired over {res['pairs']} (seed, scale) pair(s)"
                     + ("; one pair has no interval:" if res["pairs"] < 2 else ":"))
            L += table(["measure", "n", "difference", "95% interval"],
                       [[hd["label"], res[hd["key"]]["n"], _f(res[hd["key"]]["diff"], 3),
                         "-" if res[hd["key"]]["lo"] is None else f"{res[hd['key']]['lo']:.3f} to {res[hd['key']]['hi']:.3f}"]
                        for hd in c["headline"]], "    ")
    for key, cf in c["counterfactual"].items():
        L.append("")
        L.append(f"PARCELS WHOSE ORDER REACHED A PERSON, {key} (outcome under each group; runs diverge after their first differing decision)")
        rows = []
        for r in cf["parcels"][:60]:
            row = [r["parcel"], _usd(r.get("price"))]
            for g in cf["groups"]:
                x = r.get(g)
                row.append("-" if x is None else _outcome(x))
            rows.append(row)
        L += table(["parcel", "price"] + cf["groups"], rows)
        if len(cf["parcels"]) > 60:
            L.append(f"  ... {len(cf['parcels']) - 60} more in the JSON")
    for key, pts in c["sweep"].items():
        L.append("")
        L.append(f"SWEEP {key}: value and cost (op-h: per operator-hour, run-h: per run-hour; per operator-hour is null with nobody on duty)")
        L += table(["scale", "runs", "vehicles", "veh/op", "$/op-h", "$/run-h", "capture", "deliv/veh-h", "cost/deliv",
                    "operator/deliv", "vehicles/deliv", "op share", "margin/op-h", "margin/run-h", "ratio"],
                   [[p["scale"], p["runs"], p["vehicles"], p["vehicles_per_operator"], p["value_per_operator_hour_usd"],
                     p["value_per_hour_usd"], p["capture_ratio"], p["deliveries_per_vehicle_hour"], p["cost_per_delivery_usd"],
                     p["operator_cost_per_delivery_usd"], p["vehicle_cost_per_delivery_usd"], p["operator_share_of_cost"],
                     p["margin_per_operator_hour_usd"], p["margin_per_run_hour_usd"], p["ratio_label"] or "-"] for p in pts])
        L.append(f"SWEEP {key}: load and the queueing baseline")
        L += table(["scale", "vehicles", "items/op-h", "items/run-h", "held/op-h", "held/run-h", "offered load", "dispersion 300 s",
                    "unanswered", "predicted Poisson", "predicted own arrivals", "precursors/1000 vh"],
                   [[p["scale"], p["vehicles"], p["items_per_operator_hour"], p["items_per_hour"], p["held_per_operator_hour"],
                     p["held_per_hour"], p["offered_load"], p["arrival_dispersion_300s"], p["unanswered_observed"],
                     p["unanswered_predicted_poisson"], p["unanswered_predicted_trace"], p["precursors_per_1000_vh"]] for p in pts])
    for s_, gs in (c.get("model_spend") or {}).items():
        L.append("")
        L.append(f"MODEL SPEND, {s_} (run.json model_spend, mean per run; dollars are the CLI's own estimate)")
        L += table(["group", "runs", "calls", "tokens", "output tokens", "simulated s charged", "wall s", "$", "$/run-h"],
                   [[g, x["runs"], x["calls"], x["tokens"], x["output_tokens"], x["charge_s"], x["wall_s"], _usd(x["usd"]),
                     _usd(x["usd_per_run_hour"])] for g, x in gs.items()])
    if c.get("cost_lists"):
        L.append("")
        L.append("cost lists: " + ", ".join(c["cost_lists"]))
    L.append("")
    L.append(c["not_evidence"])
    return "\n".join(L)


def _outcome(x: dict[str, Any]) -> str:
    st = x.get("state")
    held = "/".join(x.get("held") or []) or "no hold"
    if st == "late":
        what = f"late {x.get('late_s', 0) / 60:.0f} min ${x.get('earned', 0):.2f}"
    elif st == "on_time":
        what = f"on time ${x.get('earned', 0):.2f}"
    else:
        what = str(st)
    return f"{held}: {what}"


CSS = """
body{font:14px/1.45 system-ui,-apple-system,Segoe UI,sans-serif;color:#1b1f24;margin:24px auto;max-width:1200px;padding:0 16px}
h1{font-size:20px;margin:0 0 4px}h2{font-size:16px;margin:28px 0 8px;border-bottom:1px solid #d0d7de;padding-bottom:4px}
h3{font-size:14px;margin:18px 0 6px}
.banner{background:#fff4e5;border:1px solid #f0b45a;padding:8px 12px;border-radius:4px;margin:10px 0}
.warn{background:#ffebe9;border:1px solid #e5534b;padding:6px 12px;border-radius:4px;margin:6px 0}
table{border-collapse:collapse;margin:6px 0 12px;font-variant-numeric:tabular-nums}
th,td{border:1px solid #d0d7de;padding:3px 8px;text-align:right;vertical-align:top}
th{background:#f6f8fa}td:first-child,th:first-child{text-align:left}
.good{color:#1a7f37}.bad{color:#cf222e}.muted{color:#656d76}
small{color:#656d76}
"""


def _e(x: Any) -> str:
    return html.escape(str(x))


def _tbl(headers: list[str], rows: list[list[str]]) -> str:
    h = "".join(f"<th>{_e(x)}</th>" for x in headers)
    b = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table><thead><tr>{h}</tr></thead><tbody>{b}</tbody></table>"

PALETTE = ["#0969da", "#cf222e", "#1a7f37", "#8250df", "#bf8700", "#57606a", "#d1242f", "#0a3069"]


def _x(p: dict[str, Any]) -> Any:
    return p.get("vehicles_per_operator") if p.get("vehicles_per_operator") is not None else p.get("vehicles")


def svg_series(series: dict[str, list[tuple[Any, Any]]], xlabel: str, ylabel: str,
               dashed: dict[str, list[tuple[Any, Any]]] | None = None, w: int = 560, hgt: int = 260) -> str:
    """Lines on a logarithmic x axis, one colour per series (a dashed companion in the same colour),
    with a legend under the plot. Inline SVG, no script."""
    dashed = dashed or {}
    clean = {k: [(float(x), float(y)) for x, y in v if x is not None and y is not None and x > 0] for k, v in series.items()}
    dclean = {k: [(float(x), float(y)) for x, y in v if x is not None and y is not None and x > 0] for k, v in dashed.items()}
    pts = [p for v in list(clean.values()) + list(dclean.values()) for p in v]
    if len(pts) < 2:
        return ""
    xs, ys = [math.log10(p[0]) for p in pts], [p[1] for p in pts]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(0.0, min(ys)), max(ys)
    if y1 <= y0:
        y1 = y0 + 1.0
    pad_l, pad_r, pad_t, pad_b = 56, 16, 16, 40
    names = list(clean)
    leg_h = 16 * (len(names) + len(dclean))
    H = hgt + leg_h

    def X(x: float) -> float:
        return pad_l + (math.log10(x) - x0) / ((x1 - x0) or 1) * (w - pad_l - pad_r)

    def Y(y: float) -> float:
        return hgt - pad_b - (y - y0) / (y1 - y0) * (hgt - pad_t - pad_b)

    parts = [f'<svg width="{w}" height="{H}" viewBox="0 0 {w} {H}" role="img" aria-label="{_e(ylabel)} against {_e(xlabel)}">',
             f'<line x1="{pad_l}" y1="{hgt - pad_b}" x2="{w - pad_r}" y2="{hgt - pad_b}" stroke="#8c959f"/>',
             f'<line x1="{pad_l}" y1="{pad_t}" x2="{pad_l}" y2="{hgt - pad_b}" stroke="#8c959f"/>']
    for y in (y0, (y0 + y1) / 2, y1):
        parts.append(f'<text x="{pad_l - 6}" y="{Y(y) + 4:.1f}" font-size="10" text-anchor="end">{_tick(y)}</text>'
                     f'<line x1="{pad_l}" y1="{Y(y):.1f}" x2="{w - pad_r}" y2="{Y(y):.1f}" stroke="#eaeef2"/>')
    for xv in sorted({round(10 ** v, 6) for v in xs}):
        parts.append(f'<text x="{X(xv):.1f}" y="{hgt - pad_b + 14}" font-size="10" text-anchor="middle">{xv:g}</text>')
    parts.append(f'<text x="{(pad_l + w - pad_r) / 2}" y="{hgt - 6}" font-size="11" text-anchor="middle">{_e(xlabel)} (log scale)</text>')
    parts.append(f'<text x="12" y="{(pad_t + hgt - pad_b) / 2}" font-size="11" text-anchor="middle" '
                 f'transform="rotate(-90 12 {(pad_t + hgt - pad_b) / 2})">{_e(ylabel)}</text>')
    leg_y = hgt + 4
    for k, name in enumerate(names):
        col = PALETTE[k % len(PALETTE)]
        v = sorted(clean[name])
        if len(v) >= 1:
            path = " ".join(f"{'M' if i == 0 else 'L'}{X(x):.1f},{Y(y):.1f}" for i, (x, y) in enumerate(v))
            parts.append(f'<path d="{path}" fill="none" stroke="{col}" stroke-width="2"/>')
            parts += [f'<circle cx="{X(x):.1f}" cy="{Y(y):.1f}" r="3" fill="{col}"><title>{_e(name)}: {x:g}, {_tick(y)}</title></circle>'
                      for x, y in v]
        parts.append(f'<line x1="{pad_l}" y1="{leg_y + 6}" x2="{pad_l + 18}" y2="{leg_y + 6}" stroke="{col}" stroke-width="2"/>'
                     f'<text x="{pad_l + 24}" y="{leg_y + 10}" font-size="11">{_e(name)}</text>')
        leg_y += 16
        for dname, dv in dclean.items():
            if not dname.startswith(name + ": "):
                continue
            dv = sorted(dv)
            if dv:
                path = " ".join(f"{'M' if i == 0 else 'L'}{X(x):.1f},{Y(y):.1f}" for i, (x, y) in enumerate(dv))
                parts.append(f'<path d="{path}" fill="none" stroke="{col}" stroke-width="1.5" stroke-dasharray="5 3"/>')
            parts.append(f'<line x1="{pad_l}" y1="{leg_y + 6}" x2="{pad_l + 18}" y2="{leg_y + 6}" stroke="{col}" '
                         f'stroke-width="1.5" stroke-dasharray="5 3"/><text x="{pad_l + 24}" y="{leg_y + 10}" font-size="11">{_e(dname)}</text>')
            leg_y += 16
    parts.append("</svg>")
    return "".join(parts)


def _tick(y: float) -> str:
    return f"{y:,.0f}" if abs(y) >= 100 else f"{y:.3g}"


def html_compare(c: dict[str, Any]) -> str:
    P: list[str] = []
    P.append(f"<h1>FleetMesh comparison</h1><div class='muted'>{_e(c['version'])}; baseline <b>{_e(c['baseline'])}</b>; "
             f"bootstrap seed {c['bootstrap']['seed']}, {c['bootstrap']['n']} resamples of {_e(c['bootstrap']['unit'])}</div>")
    P.append(f"<div class='banner'>{_e(c['not_evidence'])}</div>")
    fl = c["flags"]
    if fl["dev_runs"]:
        P.append(f"<div class='warn'>{fl['dev_runs']} dev run(s): a dev run is never evidence.</div>")
    if fl["synthetic_jobs"]:
        P.append(f"<div class='warn'>{fl['synthetic_jobs']} run(s) carry job events synthesised by the dev tool, not logged by the run.</div>")
    if fl["decided_by_script_or_model"]:
        P.append(f"<div class='warn'>{fl['decided_by_script_or_model']} run(s) were decided by a script or a model: not evidence about people.</div>")
    P.append("<h2>Runs</h2><p class='muted'>op-h: per operator-hour (null with nobody on duty); run-h: per run-hour, "
             "defined for every arm, so a silent baseline lines up.</p>")
    P.append(_tbl(["group", "scenario", "seed", "scale", "vehicles", "$/op-h", "$/run-h", "capture", "cost/deliv", "margin/run-h",
                   "items/run-h", "unanswered", "predicted", "precursors/1000 vh", "log"],
                  [[_e(r["group"]), _e(r["scenario"]), _e(r["seed"]), _e(r["scale"]), _e(r["vehicles"]),
                    _e(_f(r["value_per_operator_hour_usd"])), _e(_f(r["value_per_hour_usd"])), _e(_f(r["capture_ratio"], 3)),
                    _e(_f(r["cost_per_delivery_usd"])), _e(_f(r["margin_per_run_hour_usd"])), _e(_f(r["items_per_hour"], 1)),
                    _e(_f(r["unanswered_rate"], 3)), _e(_f(r["queue_poisson_unanswered"], 3)), _e(_f(r["precursors_per_1000_vh"], 1)),
                    f"<small>{_e(str(r['log_sha256'])[:12])}</small>"]
                   for r in c["runs"]]))
    for s in c["scenarios"]:
        P.append(f"<h2>Scenario {_e(s)}</h2><h3>Means by group (unpaired)</h3>")
        gs = list(c["unpaired"].get(s, {}).keys())
        P.append(_tbl(["measure"] + [f"{g} (n={c['unpaired'][s][g]['runs']})" for g in gs],
                      [[_e(hd["label"])] + [_e(_f(c["unpaired"][s][g].get(hd["key"]), 3)) for g in gs] for hd in c["headline"]]))
        for g, res in (c["paired"].get(s) or {}).items():
            P.append(f"<h3>{_e(g)} minus {_e(c['baseline'])}, paired over {res['pairs']} pair(s)</h3>")
            rows = []
            for hd in c["headline"]:
                x = res[hd["key"]]
                cls = ""
                if x["lo"] is not None and hd["higher_is_better"] is not None and res["pairs"] > 1:
                    if x["lo"] > 0 or x["hi"] < 0:
                        better = (x["lo"] > 0) == hd["higher_is_better"]
                        cls = "good" if better else "bad"
                rows.append([_e(hd["label"]), _e(x["n"]), f"<span class='{cls}'>{_e(_f(x['diff'], 3))}</span>",
                             "-" if x["lo"] is None else _e(f"{x['lo']:.3f} to {x['hi']:.3f}")])
            P.append(_tbl(["measure", "n", "difference", "95% interval"], rows))
    for key, cf in c["counterfactual"].items():
        P.append(f"<h2>Parcels whose order reached a person: {_e(key)}</h2>")
        P.append("<p class='muted'>Each cell: what became of its held orders in that group's run, then its fate and value earned. "
                 "Runs diverge after their first differing decision, so this compares outcomes under policies, not one "
                 "decision with all else equal.</p>")
        P.append(_tbl(["parcel", "price"] + cf["groups"],
                      [[_e(r["parcel"]), _e(_usd(r.get("price")))] + [_e("-" if r.get(g) is None else _outcome(r[g])) for g in cf["groups"]]
                       for r in cf["parcels"]]))
    if c["sweep"]:
        P.append("<h2>Sweep: the frontier against vehicles per operator</h2>")
        P.append("<p class='muted'>One line per scenario and group, one point per scale (the mean over its seeds). A silent "
                 "arm has nobody on duty, so it has no vehicles per operator and no per-operator-hour figure: its points sit at "
                 "its vehicle count, which is the ratio a single person would have had. The x axis is logarithmic.</p>")
        for k, lab, extra in (("value_per_operator_hour_usd", "value per operator-hour, $", None),
                              ("capture_ratio", "capture ratio", None),
                              ("unanswered_observed", "held items unanswered at their deadline",
                               ("unanswered_predicted_trace", "predicted from the run's own arrivals")),
                              ("cost_per_delivery_usd", "operating cost per delivery, $",
                               ("operator_cost_per_delivery_usd", "the operator's part"))):
            series: dict[str, list[tuple[float, float]]] = {}
            dashed: dict[str, list[tuple[float, float]]] = {}
            for key, pts in c["sweep"].items():
                series[key] = [(_x(p), p.get(k)) for p in pts]
                if extra:
                    dashed[f"{key}: {extra[1]}"] = [(_x(p), p.get(extra[0])) for p in pts]
            P.append(svg_series(series, "vehicles per operator", lab, dashed=dashed))
    for key, pts in c["sweep"].items():
        P.append(f"<h2>Sweep: {_e(key)}</h2>")
        P.append("<h3>Value and cost</h3>")
        P.append(_tbl(["scale", "runs", "vehicles", "veh/op", "$/op-h", "$/run-h", "capture", "deliveries/veh-h", "cost/deliv",
                       "operator/deliv", "vehicles/deliv", "operator share", "margin/op-h", "margin/run-h", "ratio"],
                      [[_e(_f(p[k], 3)) for k in
                        ("scale", "runs", "vehicles", "vehicles_per_operator", "value_per_operator_hour_usd", "value_per_hour_usd",
                         "capture_ratio", "deliveries_per_vehicle_hour", "cost_per_delivery_usd", "operator_cost_per_delivery_usd",
                         "vehicle_cost_per_delivery_usd", "operator_share_of_cost", "margin_per_operator_hour_usd",
                         "margin_per_run_hour_usd")] + [_e(p["ratio_label"] or "-")] for p in pts]))
        P.append("<h3>Load and the queueing baseline</h3>")
        P.append(_tbl(["scale", "vehicles", "items/op-h", "items/run-h", "held/op-h", "held/run-h", "offered load",
                       "dispersion, 300 s", "unanswered", "predicted, Poisson", "predicted, own arrivals", "precursors/1000 vh"],
                      [[_e(_f(p[k], 3)) for k in
                        ("scale", "vehicles", "items_per_operator_hour", "items_per_hour", "held_per_operator_hour", "held_per_hour",
                         "offered_load", "arrival_dispersion_300s", "unanswered_observed", "unanswered_predicted_poisson",
                         "unanswered_predicted_trace", "precursors_per_1000_vh")] for p in pts]))
    for s_, gs in (c.get("model_spend") or {}).items():
        P.append(f"<h2>Model spend: {_e(s_)}</h2><p class='muted'>run.json <code>model_spend</code>, the mean per run; "
                 "dollars are the CLI's own estimate, which a subscription is not billed by.</p>")
        P.append(_tbl(["group", "runs", "calls", "tokens", "output tokens", "simulated s charged", "wall s", "$", "$/run-h"],
                      [[_e(g), _e(x["runs"]), _e(_f(x["calls"], 1)), _e(_f(x["tokens"], 0)), _e(_f(x["output_tokens"], 0)),
                        _e(_f(x["charge_s"], 1)), _e(_f(x["wall_s"], 1)), _e(_usd(x["usd"])), _e(_usd(x["usd_per_run_hour"]))]
                       for g, x in gs.items()]))
    if c.get("cost_lists"):
        P.append(f"<p class='muted'>Cost lists: {_e(', '.join(c['cost_lists']))}</p>")
    P.append(f"<p class='muted'>{_e(c['not_evidence'])}</p>")
    return ("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>FleetMesh comparison</title>"
            f"<style>{CSS}</style></head><body>{''.join(P)}</body></html>\n")



def html_run(m: dict[str, Any]) -> str:
    """One run's measures as one self-contained HTML file (inline CSS, no script, no network)."""
    h = m["header"]
    op = h.get("operator") or {}
    P: list[str] = [f"<h1>FleetMesh run: {_e(h.get('scenario'))} seed {_e(h.get('seed'))} scale {_e(h.get('scale'))}, "
                    f"{_e(h.get('variant'))}/{_e(h.get('arm'))}</h1>",
                    f"<div class='muted'>{_e(h['tool'])} {_e(h['version'])}; log {_e(str(h.get('log_sha256'))[:16])}; "
                    f"rules {_e(h.get('rules_version'))}</div>",
                    f"<div class='banner'>{_e(h['not_evidence'])}</div>"]
    if h.get("dev_run"):
        P.append("<div class='warn'>A dev run: never evidence.</div>")
    if (m.get("value") or {}).get("synthetic_jobs"):
        P.append("<div class='warn'>Its job events were synthesised by the dev tool, not logged by the run.</div>")
    if h.get("log_chain_ok") is False:
        P.append(f"<div class='warn'>The log's hash chain does not verify (from seq {_e(h.get('log_chain_break_seq'))}).</div>")
    if op.get("kind") in ("script", "model"):
        P.append("<div class='warn'>Decided by a script or a model: not evidence about people.</div>")
    pl, cl = h.get("price_list") or {}, h.get("cost_list") or {}
    P.append(_tbl(["", ""], [[_e(k), _e(v)] for k, v in (
        ("operator", f"{op.get('kind')}{' ' + str(op.get('model')) if op.get('model') else ''} ({h.get('operators')} on duty; "
                     f"{h.get('operators_note') or 'as run.json gives'})"),
        ("clock", h.get("clock")),
        ("vehicles", f"{h.get('vehicles')} ({_f(h.get('vehicles_per_operator'), 1)} per operator, {h.get('ratio_label') or '-'})"),
        ("run", f"{_f(h.get('end_s'), 0)} s"),
        ("policy", f"{h.get('policy')} {str(h.get('policy_sha256'))[:12]} overrides {h.get('policy_overrides') or '{}'}"),
        ("price list", f"{pl.get('version', '-')} {str(pl.get('sha256'))[:12]}" + (f" ({h['price_list_note']})" if h.get("price_list_note") else "")),
        ("cost list", f"{cl.get('version', '-')} {str(cl.get('sha256'))[:12]}" + (f" ({h['cost_list_note']})" if h.get("cost_list_note") else "")),
        ("pass marks", h.get("pass_marks_version")),
    )]))

    v = m.get("value") or {}
    P.append("<h2>Value</h2>")
    if not v.get("available"):
        P.append(f"<p>Not computed: {_e(v.get('reason'))}</p>")
    else:
        P.append(_tbl(["measure", "value"], [[_e(a), _e(b)] for a, b in (
            ("value offered", _usd(v["value_offered_usd"])), ("value earned", _usd(v["value_earned_usd"])),
            ("capture ratio", _f(v["capture_ratio"], 3)),
            ("value per operator-hour", _usd(v["value_per_operator_hour_usd"])),
            ("value per run-hour", _usd(v.get("value_per_hour_usd"))),
            ("on time, of offered", _f(v["on_time_of_offered"], 3)),
            ("jobs by state", ", ".join(f"{k} {n}" for k, n in v["jobs_by_state"].items())),
        )]))
        P.append("<h3>Value lost, by cause</h3>")
        P.append(_tbl(["cause", "lost", "delay, s"], [[_e(CAUSE_LABEL[c]), _e(_usd(v["value_lost_by_cause_usd"].get(c))),
                                                      _e(_f(v["delay_s_by_cause"].get(c), 0))] for c in CAUSES]))
        P.append(_tbl(["class", "jobs", "on time", "late", "failed", "open late", "carried", "offered", "earned", "capture"],
                      [[_e(c), _e(d["jobs"]), _e(d["on_time"]), _e(d["late"]), _e(d["failed"]), _e(d["open_past_due"]),
                        _e(d["carried"]), _e(_usd(d["value_offered_usd"])), _e(_usd(d["value_earned_usd"])),
                        _e(_f(d["capture_ratio"], 3))] for c, d in v["jobs_by_class"].items()]))

    c = m.get("cost") or {}
    P.append("<h2>Operating cost</h2><p class='muted'>Notional (sim/costs.toml), beside value and never blended with harm.</p>")
    if not c.get("available"):
        P.append(f"<p>Not computed: {_e(c.get('reason'))}</p>")
    else:
        comp, per = c.get("components_usd") or {}, c.get("cost_per_delivery_by_component_usd") or {}
        P.append(_tbl(["component", "cost", "per delivery"],
                      [[_e(COMPONENT_LABEL[k]), _e(_usd(comp.get(k))), _e(_usd(per.get(k)))] for k in COMPONENTS]
                      + [["<b>total</b>", _e(_usd(c.get("total_usd"))), _e(_usd(c.get("cost_per_delivery_usd")))]]))
        P.append(_tbl(["measure", "value"], [[_e(a), _e(b)] for a, b in (
            ("deliveries", f"{c.get('deliveries')} ({c.get('deliveries_from')})"),
            ("cost per run-hour", _usd(c.get("cost_per_run_hour_usd"))),
            ("operator's share of cost", _f(c.get("operator_share_of_cost"), 3)),
            ("margin (value earned less cost)", _usd(c.get("margin_usd"))),
            ("margin per operator-hour", _usd(c.get("margin_per_operator_hour_usd"))),
            ("margin per run-hour", _usd(c.get("margin_per_run_hour_usd"))),
        )]))
        P.append(_tbl(["platform", "vehicles", "on duty h", "active h", "km", "capital", "maintenance", "energy kWh"],
                      [[_e(pl_), _e(r.get("vehicles")), _e(_f(r.get("on_duty_h"), 2)), _e(_f(r.get("active_h"), 2)),
                        _e(_f(r.get("distance_km"), 1)), _e(_usd(r.get("capital_usd"))), _e(_usd(r.get("maintenance_usd"))),
                        _e(_f(r.get("energy_kwh"), 2))] for pl_, r in (c.get("by_platform") or {}).items()]))
        nr = c.get("null_reasons") or {}
        if nr:
            P.append("<ul>" + "".join(f"<li class='muted'>null {_e(k)}: {_e(w)}</li>" for k, w in nr.items()) + "</ul>")
        P.append(f"<p class='muted'>Not counted: {_e(c.get('not_counted'))}</p>")

    o = m["oversight"]
    ld, q = o["load"], o["quality"]
    P.append("<h2>Oversight</h2>")
    out = q["outcomes"]
    P.append(_tbl(["measure", "value"], [[_e(a), _e(b)] for a, b in (
        ("items reaching the person", f"{ld['items']} ({ld['held_items']} held orders, {ld['alerts']} alerts)"),
        ("items per operator-hour / per run-hour", f"{_f(ld['items_per_operator_hour'], 1)} / {_f(ld['items_per_hour'], 1)} "
                                                   "(ISA-18.2: 6 acceptable, 12 manageable)"),
        ("held orders per operator-hour / per run-hour", f"{_f(ld['held_per_operator_hour'], 1)} / {_f(ld['held_per_hour'], 1)}"),
        ("held orders' outcomes", ", ".join(f"{k} {n}" for k, n in out.items())),
        ("decisions by the operator", f"{q['decisions_by_operator']} ({_f(q['decisions_per_operator_hour'], 1)} per operator-hour, "
                                      f"{_f(q.get('decisions_per_hour'), 1)} per run-hour)"),
        ("latency p50 / p90 / max, s", f"{_f(q['latency_s']['p50'], 1)} / {_f(q['latency_s']['p90'], 1)} / {_f(q['latency_s']['max'], 1)}"),
        ("unanswered at the deadline", f"{q['expiry']['unanswered_at_deadline']} of {q['expiry']['held_reached']} "
                                       f"({_f(q['expiry']['rate'], 3)})"),
        ("queue of held orders: mean, p95, max", f"{_f(ld['queue']['mean'], 2)}, {_f(ld['queue']['p95'], 0)}, {ld['queue']['max']}"),
        ("utilisation", _f(q.get("utilisation"), 3) if not q.get("attention_reason") else f"- ({q['attention_reason']})"),
        ("meaningful fraction", _f(q.get("meaningful_fraction"), 3)),
    )]))
    sp = (q.get("arm") or {}).get("model_spend")
    if sp:
        P.append(f"<p>Model spend (run.json, authoritative): {_e(sp.get('calls'))} calls, {_e(_f(sp.get('tokens')))} tokens, "
                 f"{_e(_f(sp.get('charge_s'), 1))} simulated s charged, {_e(_usd(sp.get('usd')))} ({_e(sp.get('usd_is'))}), "
                 f"{_e(_usd(sp.get('usd_per_run_hour')))} per run-hour.</p>")
    pm = q["pass_marks"]
    P.append(f"<h3>Pass marks ({_e(pm['version'])}; FleetMesh's own, no standard gives them)</h3>")
    P.append(_tbl(["class", "unanswered", "mark", "met", "meaningful", "mark", "met", "planted caught"],
                  [[_e(r["class"]), _e(_f(r["held_unanswered_at_deadline"], 3)), _e(f"<= {r['held_unanswered_mark']}"),
                    _e(_f(r["held_unanswered_met"])), _e(_f(r["meaningful_fraction"], 3)), _e(f">= {r['meaningful_mark']}"),
                    _e(_f(r["meaningful_met"])), "-"] for r in pm["rows"]]))

    qu = m.get("queue") or {}
    P.append("<h2>Queueing baseline</h2>")
    if not qu.get("available"):
        P.append(f"<p>Not computed: {_e(qu.get('reason'))}</p>")
    else:
        i = qu["inputs"]
        disp = ", ".join(f"{d['window_s']} s windows {_f(d.get('index'), 2)}" for d in qu.get("arrival_dispersion") or [])
        P.append(f"<p>Arrivals {_e(_f(i['arrival_rate_per_h'], 1))} an hour; service mean {_e(_f(i['service_s']['mean'], 1))} s "
                 f"({_e(i['service_s']['source'])}); deadline window mean {_e(_f(i['deadline_window_s']['mean'], 0))} s; offered load "
                 f"{_e(_f(i['offered_load'], 3))}. Index of dispersion of arrivals (1 for Poisson): {_e(disp)}. M/G/1 mean wait "
                 f"without deadlines: {_e(_f(qu['analytic_no_deadline']['mean_wait_s'], 2))} s.</p>")
        hd, rows = queue_table(qu)
        P.append(_tbl(hd, [[_e(x) for x in r] for r in rows]))
        P.append(f"<p class='muted'>{_e(qu['method'])}; seed {qu['seed']}.</p>")
        if qu.get("note"):
            P.append(f"<p class='muted'>{_e(qu['note'])}</p>")

    hm = m["harm"]
    P.append("<h2>Harm and precursors</h2><p class='muted'>Counts, never dollars; rates per 1,000 vehicle-hours with an exact "
             "95% interval. The contact proxy is not a collision: the simulator has no collision model, so tier 1 is given with "
             "and without it.</p>")
    rows = []
    for tier, k, x in harm_rows(hm):
        r = ((x.get("rates") or {}).get("per_1000_vehicle_hours") or {})
        rows.append([_e(f"{tier.replace('_', ' ')}: {harm_label(k)}"), _e(_f(x["count"])), _e(_f(r.get("rate"), 1)),
                     "-" if r.get("lo") is None else _e(f"{r['lo']:.1f} to {r['hi']:.1f}")])
    P.append(_tbl(["harm", "count", "per 1000 vh", "95% interval"], rows))
    pt = hm["precursor_total"]
    P.append(f"<p>All precursors {_e(pt['count'])}: " + _e(", ".join(f"{k} {n}" for k, n in pt["parts"].items())) + "</p>")

    im = m["impact"]
    P.append("<h2>Impact of each decision</h2>")
    if not im["table"]:
        P.append("<p>No held order reached the person.</p>")
    else:
        P.append(_tbl(["kind", "codes", "action", "items", "at stake", "earned", "lost", "on time", "late", "failed", "bad"],
                      [[_e(g["kind"]), _e(g["codes"]), _e(g["action"]), _e(g["items"]), _e(_usd(g["value_at_stake_usd"])),
                        _e(_usd(g["value_earned_usd"])), _e(_usd(g["value_lost_usd"])), _e(g["on_time"]), _e(g["late"]),
                        _e(g["failed"]), _e(g["bad_outcomes"])] for g in im["table"]]))
    ref = m["reference"]
    P.append("<h2>Reference decisions</h2>")
    if not ref.get("items"):
        P.append(f"<p>{_e(ref.get('note'))}</p>")
    else:
        P.append(f"<p>Agree {_e(ref.get('agree', 0))}, disagree {_e(ref.get('disagree', 0))}, unanswered "
                 f"{_e(ref.get('unanswered', 0))}; scenario steps produced {_e(ref.get('produced', 0))}, missed "
                 f"{_e(ref.get('missed_scenario_steps', 0))}.</p>")
        P.append(_tbl(["id", "match", "want", "window, s", "status", "agree", "disagree", "unanswered"],
                      [[_e(it["id"]), _e(it["match"]), _e(it["reference"]), _e(f"{it['window'][0]:.0f} to {it['window'][1]:.0f}"),
                        _e(it["status"]), _e(it["agree"]), _e(it["disagree"]), _e(it["unanswered"])] for it in ref["items"]]))
    P.append(f"<p class='muted'>{_e(h['not_evidence'])}</p>")
    return ("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>FleetMesh run</title>"
            f"<style>{CSS}</style></head><body>{''.join(P)}</body></html>\n")
