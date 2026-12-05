"""The readable faces of the measures: a text table for a run or a comparison, and one
self-contained HTML file for a comparison (inline CSS and SVG, no script, no network)."""

from __future__ import annotations

import html
from typing import Any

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
    pm = q["pass_marks"]
    L.append(f"  pass marks ({pm['version']}; FleetMesh's own, no standard gives them):")
    L += table(["class", "unanswered", "mark", "met", "meaningful", "mark", "met", "planted caught"],
               [[r["class"], _f(r["held_unanswered_at_deadline"], 3), f"<= {r['held_unanswered_mark']}", _f(r["held_unanswered_met"]),
                 _f(r["meaningful_fraction"], 3), f">= {r['meaningful_mark']}", _f(r["meaningful_met"]), "-"] for r in pm["rows"]], "    ")
    hm = m["harm"]
    L.append("")
    L.append("HARM AND PRECURSORS (counts; rate per 1,000 vehicle-hours with its exact 95% interval)")
    e = hm["exposure"]
    L.append(f"  exposure {_f(e['vehicle_hours'], 1)} vehicle-hours ({_f(e['airborne_vehicle_hours'], 1)} airborne), "
             f"{_f(e['jobs_offered'])} jobs offered, {e['decisions_by_operator']} decisions by the operator")
    rows = []
    for tier, d in hm["harms"].items():
        for k, x in d.items():
            r = ((x.get("rates") or {}).get("per_1000_vehicle_hours") or {})
            rows.append([f"{tier.replace('_', ' ')}: {k.replace('_', ' ')}", _f(x["count"]), _f(r.get("rate"), 1),
                         "-" if r.get("lo") is None else f"{r['lo']:.1f} to {r['hi']:.1f}"])
    L += table(["harm", "count", "per 1000 vh", "95% interval"], rows, "    ")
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
        L.append(f"SWEEP {key}")
        L += table(["scale", "runs", "vehicles", "$/op-h", "capture", "items/op-h", "held/op-h", "precursors/1000 vh", "ratio"],
                   [[p["scale"], p["runs"], p["vehicles"], p["value_per_operator_hour_usd"], p["capture_ratio"],
                     p["items_per_operator_hour"], p["held_per_operator_hour"], p["precursors_per_1000_vh"], p["ratio_label"] or "-"] for p in pts])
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


def _svg_line(points: list[tuple[float, float]], xlabel: str, ylabel: str, w: int = 360, hgt: int = 200) -> str:
    pts = [(x, y) for x, y in points if x is not None and y is not None]
    if len(pts) < 2:
        return ""
    xs, ys = [p[0] for p in pts], [p[1] for p in pts]
    x0, x1 = min(xs), max(xs)
    y0, y1 = min(0.0, min(ys)), max(ys) or 1.0
    pad = 40

    def X(x: float) -> float:
        return pad + (x - x0) / ((x1 - x0) or 1) * (w - 2 * pad)

    def Y(y: float) -> float:
        return hgt - pad + -(y - y0) / ((y1 - y0) or 1) * (hgt - 2 * pad)
    path = " ".join(f"{'M' if i == 0 else 'L'}{X(x):.1f},{Y(y):.1f}" for i, (x, y) in enumerate(pts))
    lab = lambda y: f"{y:,.0f}" if abs(y) >= 100 else f"{y:.3g}"  # noqa: E731
    dots = "".join(f'<circle cx="{X(x):.1f}" cy="{Y(y):.1f}" r="3" fill="#0969da"/>'
                   f'<text x="{X(x):.1f}" y="{Y(y) - 6:.1f}" font-size="10" text-anchor="middle">{lab(y)}</text>' for x, y in pts)
    return (f'<svg width="{w}" height="{hgt}" viewBox="0 0 {w} {hgt}" role="img" aria-label="{_e(ylabel)} against {_e(xlabel)}">'
            f'<line x1="{pad}" y1="{hgt - pad}" x2="{w - pad}" y2="{hgt - pad}" stroke="#8c959f"/>'
            f'<line x1="{pad}" y1="{pad}" x2="{pad}" y2="{hgt - pad}" stroke="#8c959f"/>'
            f'<path d="{path}" fill="none" stroke="#0969da" stroke-width="2"/>{dots}'
            f'<text x="{w / 2}" y="{hgt - 8}" font-size="11" text-anchor="middle">{_e(xlabel)} ({x0:g} to {x1:g})</text>'
            f'<text x="12" y="{hgt / 2}" font-size="11" text-anchor="middle" transform="rotate(-90 12 {hgt / 2})">{_e(ylabel)}</text>'
            f'</svg>')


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
    P.append("<h2>Runs</h2>")
    P.append(_tbl(["group", "scenario", "seed", "scale", "vehicles", "$/op-h", "capture", "items/op-h", "unanswered", "precursors/1000 vh", "log"],
                  [[_e(r["group"]), _e(r["scenario"]), _e(r["seed"]), _e(r["scale"]), _e(r["vehicles"]),
                    _e(_f(r["value_per_operator_hour_usd"])), _e(_f(r["capture_ratio"], 3)), _e(_f(r["items_per_operator_hour"], 1)),
                    _e(_f(r["unanswered_rate"], 3)), _e(_f(r["precursors_per_1000_vh"], 1)), f"<small>{_e(str(r['log_sha256'])[:12])}</small>"]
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
    for key, pts in c["sweep"].items():
        P.append(f"<h2>Sweep: {_e(key)}</h2>")
        P.append(_tbl(["scale", "runs", "vehicles", "$/op-h", "capture", "items/op-h", "held/op-h", "precursors/1000 vh", "ratio"],
                      [[_e(_f(p[k], 3)) if not isinstance(p[k], str) else _e(p[k]) for k in
                        ("scale", "runs", "vehicles", "value_per_operator_hour_usd", "capture_ratio", "items_per_operator_hour",
                         "held_per_operator_hour", "precursors_per_1000_vh")] + [_e(p["ratio_label"] or "-")] for p in pts]))
        xs = [p["vehicles"] for p in pts]
        for k, lab in (("value_per_operator_hour_usd", "$ per operator-hour"), ("capture_ratio", "capture ratio"),
                       ("items_per_operator_hour", "items per operator-hour"), ("precursors_per_1000_vh", "precursors per 1,000 vh")):
            P.append(_svg_line(list(zip(xs, [p[k] for p in pts])), "vehicles", lab))
    P.append(f"<p class='muted'>{_e(c['not_evidence'])}</p>")
    return ("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>FleetMesh comparison</title>"
            f"<style>{CSS}</style></head><body>{''.join(P)}</body></html>\n")
