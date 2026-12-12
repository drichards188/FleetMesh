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


def table(headers: list[str], rows: list[list[Any]], indent: str = "  ", left: tuple[int, ...] = (0,)) -> list[str]:
    cells = [[str(h) for h in headers]] + [[_f(c) if not isinstance(c, str) else c for c in r] for r in rows]
    w = [max(len(r[i]) for r in cells) for i in range(len(headers))]
    out = []
    for k, r in enumerate(cells):
        out.append(indent + "  ".join(c.ljust(w[i]) if i in left else c.rjust(w[i]) for i, c in enumerate(r)).rstrip())
        if k == 0:
            out.append(indent + "  ".join("-" * x for x in w))
    return out


def text_run(m: dict[str, Any]) -> str:
    h = m["header"]
    L: list[str] = []
    L.append(f"FleetMesh run measures ({h['tool']} {h['version']})")
    L.append(BANNER)
    flags = []
    rv = h.get("run_valid") if isinstance(h.get("run_valid"), dict) else {}
    if rv.get("valid") is False:
        # measure-12: a run that did not finish, or whose truth ends before its stated end
        flags.append("NOT A WHOLE RUN, left out of every mean: " + "; ".join(rv.get("why") or []))
    if h.get("dev_run"):
        flags.append("DEV RUN (never evidence)")
    if (m.get("value") or {}).get("synthetic_jobs"):
        flags.append("JOBS SYNTHESISED by the dev tool, not logged by the run")
    if h.get("log_chain_ok") is False:
        flags.append(f"log hash chain does not verify (from seq {h.get('log_chain_break_seq')})")
    dr = h.get("disruption_regime") or {}
    for c in dr.get("compression") or []:
        flags.append(f"COMPRESSED: {c} (a compressed hazard raises the prevalence of trouble)")
    for c in dr.get("assumed_rates") or []:
        flags.append(f"AN ASSUMED RATE: {c} (no published count gives it)")
    for f in flags:
        L.append("!! " + f)
    if dr:
        L.append(f"disruptions: {dr.get('regime', '-')}; struck {dr.get('struck', 0)}: "
                 + (", ".join(f"{k} {v}" for k, v in (dr.get("struck_by_type") or {}).items()) or "none"))
    op = h.get("operator") or {}
    L.append(f"scenario {h.get('scenario')}  seed {_f(h.get('seed'))}  scale {_f(h.get('scale'))}  "
             f"sites {_f(h.get('sites') or 1)}  variant {h.get('variant')}  "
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
    L += _text_risk(m.get("risk") or {})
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
    if q.get("utilisation_reason"):
        L.append(f"  busy time and utilisation: not computed ({q['utilisation_reason']})")
    else:
        L.append(f"  busy {_f(q['busy_s'], 0)} s, utilisation {_f(q['utilisation'], 3)}")
    L += _text_attention(q)
    arm = q.get("arm") or {}
    if arm.get("actions"):
        mdl = arm.get("model") or {}
        L.append(f"  the arm's actions {arm['actions']} ({', '.join(f'{k} {n}' for k, n in arm['by_action'].items())}); refused by the API "
                 f"{arm['refused_by_api']}; model calls {mdl.get('calls')}, tokens {mdl.get('input_tokens')} in / {mdl.get('output_tokens')} out")
    pm = q["pass_marks"]
    L.append(f"  pass marks ({pm['version']}; FleetMesh's own, no standard gives them; the value-weighted fraction is shown, not marked):")
    L += table(*pass_mark_table(pm), "    ")
    L += _text_triage(m.get("triage") or {})
    L += _text_spend(m.get("spend") or {})
    L += _text_queue(m.get("queue") or {})
    L += _text_staffing(m.get("staffing") or {}, ((m.get("risk") or {}).get("bottom_line") or {}).get("staffed") or {})
    L += _text_not_sent(m.get("not_sent") or {})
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
    hb = m.get("hub") or {}
    L.append("")
    L.append("HUBS (launches from the truth samples; rules 17's arrival holds from the log)")
    if not hb.get("available"):
        L.append(f"  not computed: {hb.get('reason', 'no hub section (an older measures.json)')}")
    else:
        L += table(HUB_HEAD, hub_rows(hb), "    ")
        L.append("  " + hub_note(hb))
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


HUB_HEAD = ["hub", "launches", "per hour", "gap min, s", "gap median, s", "holds", "per hour", "held mean, s",
            "held max, s", "put first", "battery, % points", "kWh"]


def hub_rows(hb: dict[str, Any]) -> list[list[Any]]:
    """The hub section's table (METRICS.md section 4.4): each hub, then all of them."""
    rows = []
    for name, x in [*sorted((hb.get("by_hub") or {}).items()), ("all hubs", hb.get("total") or {})]:
        g, hs, e = x.get("launch_gap_s") or {}, x.get("hold_s") or {}, x.get("hold_energy") or {}
        rows.append([name, _f(x.get("launches")), _f(x.get("launches_per_hour"), 1), _f(g.get("min"), 0),
                     _f(g.get("median"), 0), _f(x.get("holds")), _f(x.get("holds_per_hour"), 1), _f(hs.get("mean"), 0),
                     _f(hs.get("max"), 0), _f(x.get("holds_put_first")), _f(e.get("battery_pct_points"), 1),
                     _f(e.get("kwh"), 3)])
    return rows


def hub_note(hb: dict[str, Any]) -> str:
    w = hb.get("air_waits_for_hub") or {}
    t = hb.get("total") or {}
    return (f"waits in the air for the fleet's sequencing (any rules version) {_f(w.get('n'))}, mean {_f(w.get('mean'), 0)} s, "
            f"max {_f(w.get('max'), 0)} s; holds open at the end {_f(t.get('holds_open_at_end'))}, hold energy issues "
            f"{_f(t.get('hold_energy_issues'))}. Hold energy: {hb.get('hold_energy_source')}")


HARM_LABEL = {
    "contact_proxy": "contact proxy (two of our aircraft within 5 m, or in one pad column at a hub; no collision model)",
    "total": "total",
    "total_without_contact_proxy": "total without the contact proxy",
    "vehicle_lost": "vehicle written off (it fell, or was confirmed lost; also priced in the cost)",
    "vehicle_down_repaired": "vehicle down under its parachute, repaired (also priced in the cost)",
    "landed_away_over_people": "vehicle that landed itself where people are (none counted where the run does not know)",
    "landed_away_from_hub": "aircraft landed away from a hub (its failsafe's landing, or an unplanned one)",
    "vehicle_down_over_people": "vehicle down over people (none counted where the run does not know where people are)",
}


def harm_label(k: str) -> str:
    return HARM_LABEL.get(k, k.replace("_", " "))


def harm_rows(hm: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """The tiers' rows, then service harm on rows of its own (measure-10: an emergency medical
    parcel late or not delivered, apart from the physical tiers)."""
    out = []
    for tier, d in hm["harms"].items():
        for k, x in d.items():
            out.append((tier, k, x))
    for k, x in (hm.get("service_harm") or {}).items():
        out.append(("service_harm", k, x))
    return out


def pass_mark_table(pm: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    return (["class", "unanswered", "mark", "met", "meaningful", "mark", "met", "meaningful, value-weighted", "planted caught"],
            [[r["class"], _f(r["held_unanswered_at_deadline"], 3), f"<= {r['held_unanswered_mark']}", _f(r["held_unanswered_met"]),
              _f(r["meaningful_fraction"], 3), f">= {r['meaningful_mark']}", _f(r["meaningful_met"]),
              _f(r.get("meaningful_value_weighted"), 3), "-"] for r in pm["rows"]])


def attention_lines(q: dict[str, Any]) -> list[str]:
    """The reading proxy and the fractions built on it, as sentences (text and HTML)."""
    out: list[str] = []
    if q.get("attention_note"):
        out.append(f"!! {q['attention_note']}.")
    cf = q.get("card_face") or {}
    w, mv = cf.get("words") or {}, cf.get("min_view_s") or {}
    if cf.get("items"):
        parts = ", ".join(f"{k} {_f(v, 1)}" for k, v in (cf.get("words_by_part_mean") or {}).items())
        hist = ", ".join(f"{_f(b['from_s'], 0)}-{'' if b['to_s'] is None else _f(b['to_s'], 0)} s {b['n']}"
                         for b in cf.get("min_view_s_histogram") or [] if b["n"])
        out.append(f"card face ({cf.get('formula')}): {cf['items']} held items, words p50 {_f(w.get('p50'), 0)}, mean "
                   f"{_f(w.get('mean'), 1)}, max {_f(w.get('max'), 0)} (mean by part: {parts}); min_view_s p50 "
                   f"{_f(mv.get('p50'), 1)} s, p90 {_f(mv.get('p90'), 1)} s, max {_f(mv.get('max'), 1)} s ({hist})")
    if q.get("informed_fraction") is None:
        out.append(f"informed, quick and blind: not computed ({q.get('attention_reason')})")
    else:
        vs = q.get("viewing_s") or {}
        out.append(f"viewing time from {q.get('viewing_source')}: p50 {_f(vs.get('p50'), 1)} s, max {_f(vs.get('max'), 1)} s; "
                   f"of {q.get('decisions_judged')} decisions informed {_f(q['informed_fraction'], 3)}, quick "
                   f"{_f(q['quick_fraction'], 3)}, blind {_f(q['blind_fraction'], 3)}; approvals in flagged streaks "
                   f"{_f(q.get('approvals_in_flagged_streaks'))} ({_f(q.get('flagged_streaks'))} streaks)")
    c = q.get("meaningful_components")
    if q.get("meaningful_fraction") is not None and c:
        out.append(f"meaningful {_f(q['meaningful_fraction'], 3)} (value-weighted {_f(q.get('meaningful_fraction_value_weighted'), 3)}): "
                   f"of {c['reached']} held items reaching the person, {c['decided']} decided ({c['informed']} informed, "
                   f"{c['quick']} quick, {c['blind']} blind), {c['after_deadline']} after the deadline, {c['in_flagged_streak']} in a "
                   f"flagged streak, {c['not_decided']} not decided: {c['meaningful']} meaningful"
                   + (f"; {q['meaningful_note']}" if q.get("meaningful_note") else ""))
    elif q.get("meaningful_fraction") is None:
        out.append(f"meaningful: not computed ({q.get('attention_reason')})")
    return out


def _text_attention(q: dict[str, Any]) -> list[str]:
    return ["  attention (attention-cost.md sections 3 and 4.6; a proxy):"] + [f"    {x}" for x in attention_lines(q)]


OUTCOME_ROWS = (("handled", "handled (settled)"), ("turned_down", "turned down (settled)"), ("escalated", "escalated"),
                ("released", "released untriaged"), ("closed", "closed before a verdict"), ("held", "with it at the end"))


def triage_rows(t: dict[str, Any]) -> list[list[Any]]:
    get = {"handled": t["verdicts"]["handled"], "turned_down": t["verdicts"]["turned_down"],
           "escalated": t["verdicts"]["escalated"], "released": t["released_untriaged"],
           "closed": t["closed_before_verdict"], "held": t["with_officer_at_end"]}
    to = t["routed"]["to_officer"]
    rows = [["routed to the officer", to["held"], to["alerts"], to["total"]]]
    rows += [[lab, get[k]["held"], get[k]["alerts"], get[k]["total"]] for k, lab in OUTCOME_ROWS]
    tp = t["routed"]["to_person"]
    rows.append(["routed straight to the person", tp["held"], tp["alerts"], tp["total"]])
    return rows


def triage_lines(t: dict[str, Any]) -> list[str]:
    """The officer's section as sentences (text and HTML), beside the outcome table."""
    out: list[str] = []
    ow, ol = t.get("on_watch") or {}, t.get("officer_log") or {}
    stop = ol.get("stopped_waking_s")
    out.append(f"on watch {_f(ow.get('on_watch_s'), 0)} s ({_f(ow.get('fraction_of_run'), 3)} of the run, the bridge's triage.watch); "
               + (f"stopped waking at {_f(stop, 0)} s ({ol.get('stopped_waking_why')})" if stop is not None else
                  ("woke to the end" if ol.get("present") else f"its wakes are not known ({ol.get('reason')})"))
               + (f"; {ol.get('wakes')} wakes, {ol.get('turns')} turns" if ol.get("present") else ""))
    if ol.get("budget_and_trouble_counts"):
        out.append("budget and trouble events (officer.jsonl): " + ", ".join(f"{k} {n}" for k, n in ol["budget_and_trouble_counts"].items()))
    vr = t.get("verdicts_refused") or {}
    by = ", ".join(f"{k} {n}" for k, n in (vr.get("by_verdict") or {}).items() if n)
    out.append(f"verdicts the bridge refused: {_f(vr.get('count'))}" + (f" ({by})" if by else "")
               + (f", from {vr.get('source')}" if vr.get("source") else f" ({vr.get('reason')})"))
    a, r, st = t["appeared"], t["reached_person"], t["settled_by_officer"]
    out.append(f"an hour of orders: appeared {_f(a['items_per_hour'], 1)} (held {_f(a['held_per_hour'], 1)}, alerts "
               f"{_f(a['alerts_per_hour'], 1)}), all of which would reach the person without the officer; reached the person "
               f"{_f(r['items_per_hour'], 1)} (held {_f(r['held_per_hour'], 1)}, alerts {_f(r['alerts_per_hour'], 1)}); settled by "
               f"the officer {_f(st['items_per_hour'], 1)} (held {_f(st['held_per_hour'], 1)}, alerts {_f(st['alerts_per_hour'], 1)})")
    na = t.get("alerts_without_an_issue_record") or {}
    if na.get("routed"):
        out.append(f"alerts with no issue record (derived from vehicle state; not among the items): routed {na['routed']}, "
                   f"reached the person {na['reached_person']} (" + ", ".join(f"{k} {n}" for k, n in na["by_kind"].items()) + ")")
    d = t["delay"]
    out.append(f"delay: routing to verdict p50 {_f(d['routing_to_verdict_s']['p50'], 1)} s (max {_f(d['routing_to_verdict_s']['max'], 1)}); "
               f"routing to the person p50 {_f(d['routing_to_person_s']['p50'], 1)} s (escalated {_f(d['routing_to_person_s_escalated']['p50'], 1)}, "
               f"released {_f(d['routing_to_person_s_released']['p50'], 1)}); appearing to the person, held p50 "
               f"{_f(d['appearing_to_person_s_held']['p50'], 1)} s, alerts p50 {_f(d['appearing_to_person_s_alerts']['p50'], 1)} s")
    rel = t["released_untriaged"]
    out.append(f"released untriaged {rel['total']} (" + ", ".join(f"{k} {n}" for k, n in rel["by_why"].items()) + ")"
               + (f": before it stopped waking {rel['before_it_stopped_waking']}, after {rel['after_it_stopped_waking']}; "
                  f"with an officer turn while it held them {rel['with_an_officer_turn_while_held']}"
                  if rel.get("before_it_stopped_waking") is not None else f" ({rel.get('split_reason')})"))
    ag = t["agreement_with_officer"]
    out.append(f"agreement with the officer: followed {ag['followed']} of {ag['decided']} escalated held orders the operator decided "
               f"({_f(ag['fraction'], 3)}; followed send {ag['followed_send']}, don't send {ag['followed_dont_send']}; against send "
               f"{ag['against_send']}, don't send {ag['against_dont_send']}); not decided {ag['not_decided']}, no send or don't-send "
               f"line {ag['no_stance']}")
    out.append(f"reliance: null ({t['reliance']['reason']})")
    return out


def escalation_rows(t: dict[str, Any]) -> list[list[Any]]:
    return [[e["item"], e.get("kind") or "-", _f(e["escalated_s"], 0), e["line"][:90], e.get("stance") or "-",
             e.get("decision") or "-", "-" if e.get("followed") is None else ("yes" if e["followed"] else "no")]
            for e in (t.get("escalations") or {}).get("items") or []]


ESCALATION_HEAD = ["item", "kind", "at, s", "the officer's bottom line", "stance", "operator", "followed"]


def _text_triage(t: dict[str, Any]) -> list[str]:
    L = ["", "TRIAGE BY THE AI WATCH OFFICER (rules 7; the audit log's triage records, one per round)"]
    if not t.get("officer_on_run"):
        a = t.get("appeared") or {}
        L.append(f"  {t.get('note')}: {_f(a.get('items_per_hour'), 1)} an hour of orders (held {_f(a.get('held_per_hour'), 1)}, "
                 f"alerts {_f(a.get('alerts_per_hour'), 1)})")
        return L
    L += table(["", "held", "alerts", "total"], triage_rows(t), "    ")
    L += [f"  {x}" for x in triage_lines(t)]
    rows = escalation_rows(t)
    if rows:
        L.append("  escalations (the officer's bottom line, and what the operator did):")
        L += table(ESCALATION_HEAD, rows, "    ", left=(0, 1, 3, 4, 5, 6))
    return L


SPEND_HEAD = ["actor", "CLI calls", "turns", "model calls", "tokens", "output tokens", "simulated s charged", "wall s", "$", "$/ord-h"]


def spend_rows(by: dict[str, Any]) -> list[list[Any]]:
    return [[a, _f(x.get("calls")), _f(x.get("turns")), _f(x.get("model_calls")), _f(x.get("tokens"), 0),
             _f(x.get("output_tokens"), 0), _f(x.get("charge_s"), 1), _f(x.get("wall_s"), 1), _usd(x.get("usd")),
             _usd(x.get("usd_per_run_hour"))] for a, x in by.items() if isinstance(x, dict)]


def _text_spend(sp: dict[str, Any]) -> list[str]:
    by = sp.get("by_actor") or {}
    if not any(isinstance(x, dict) for x in by.values()):
        return []
    L = ["", "MODEL SPEND BY ACTOR (run.json model_spend and officer_spend, authoritative; never added to operating cost; a line of the bottom line from measure-18)"]
    L += table(SPEND_HEAD, spend_rows(by), "    ")
    L.append(f"  all actors {_usd(sp.get('usd_all_actors'))}, {_usd(sp.get('usd_all_actors_per_run_hour'))} an hour of orders; {sp.get('note')}")
    mc = sp.get("model_calls_by_actor")
    if mc:
        L.append("  model_calls.jsonl, as a check: " + "; ".join(f"{a} {c['lines']} lines, {_usd(c['usd'])}" for a, c in mc.items()))
    return L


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
    L.append(f"  {c.get('deliveries')} deliveries ({c.get('deliveries_from')}), {c.get('loads')} loads; cost an hour of orders "
             f"{_usd(c.get('cost_per_order_hour_usd'))}; the operator's share of cost {_f(c.get('operator_share_of_cost'), 3)}")
    L.append(f"  margin (value earned less cost) {_usd(c.get('margin_usd'))}: per paid operator-hour {_usd(c.get('margin_per_operator_hour_usd'))}, "
             f"an hour of orders {_usd(c.get('margin_per_order_hour_usd'))}, per delivery {_usd(c.get('margin_per_delivery_usd'))}")
    rows = []
    for plat, r in (c.get("by_platform") or {}).items():
        rows.append([plat, r.get("vehicles"), _f(r.get("on_duty_h"), 2), _f(r.get("active_h"), 2), _f(r.get("distance_km"), 1),
                     _usd(r.get("capital_usd")), _usd(r.get("maintenance_usd")), _f(r.get("energy_kwh"), 2)])
    L += table(["platform", "vehicles", "on duty h", "active h", "km", "capital", "maintenance", "energy kWh"], rows, "    ")
    for k, why in (c.get("null_reasons") or {}).items():
        L.append(f"  null {k}: {why}")
    L.append(f"  not counted: {c.get('not_counted')}")
    return L


def _text_risk(r: dict[str, Any]) -> list[str]:
    """measure-12: risk priced and the bottom line (METRICS.md 8.6)."""
    if not r.get("available"):
        return ["", f"RISK AND THE BOTTOM LINE: not computed ({r.get('reason')})"]
    b = r.get("bottom_line") or {}
    L = ["", "RISK AND THE BOTTOM LINE (measure-12; every judged input in sim/costs.toml)"]
    L += table(["line", "$"], [[k.replace("_", " "), _usd(v)] for k, v in (b.get("lines_usd") or {}).items()]
               + [["bottom line", _usd(b.get("usd"))], ["an hour of orders", _usd(b.get("usd_per_order_hour"))]]
               + [[f"bottom line, judged lines x {x.get('scale')}", _usd(x.get("usd"))]
                  for k, x in (b.get("sensitivity") or {}).items() if k != "central"]
               + [["bottom line without the models' spend (measure-17's)",
                   _usd((b.get("without_model_spend") or {}).get("usd"))]], "    ")
    ms = r.get("model_spend") or {}
    if ms.get("by_actor_usd") or ms.get("unpriced_actors"):
        L.append(f"  models' spend by actor: {ms.get('by_actor_usd')} ({ms.get('note')})")
    # measure-18: risk as a rate, beside the money and never in it (METRICS.md 8.7)
    rt = r.get("rates") or {}
    if rt.get("available"):
        f, t1 = rt.get("fatalities_per_million_flight_hours") or {}, rt.get("tier_1_events_per_1000_flight_hours") or {}
        tg = rt.get("target_fatalities_per_flight_hour")
        tgs = "none set" if not isinstance(tg, (int, float)) else f"{tg * 1e6:g}"
        L.append(f"  risk as a rate over {rt.get('flight_hours')} flight hours: people killed on the ground per million "
                 f"flight hours {f.get('central')} (inputs low {f.get('low')}, high {f.get('high')}; target "
                 f"{tgs}); tier 1 events per 1,000 flight hours {t1.get('central')} (low "
                 f"{t1.get('low')}, high {t1.get('high')})")
    for h in (r.get("exposure") or {}).get("hazards") or []:
        if h.get("computable"):
            L.append(f"  {h['id']} ({h['type']}, compress {h['compress']:g}): {h['exposed_airborne_h']} airborne h, "
                     f"{h['expected_strikes']:.5f} strikes expected at the real rate ({h['realised_strikes']} struck at "
                     f"the drawn rate); airframe {_usd(h.get('expected_airframe_usd'))}, people "
                     f"{_usd(h.get('expected_third_party_usd'))}, pause {_usd(h.get('expected_pause_usd'))}")
        else:
            L.append(f"  {h['id']} ({h['type']}): {h.get('reason')}")
    tp = r.get("third_party") or {}
    L.append(f"  harm to people per fall: {tp.get('per_fall_usd')}; under a canopy: {tp.get('per_canopy_usd')}")
    # measure-15: the pause's range, and the margins flown thin with theirs
    pr = (r.get("pause") or {}).get("usd_range") or {}
    if pr:
        L.append(f"  pause: {_usd(pr.get('central'))} (low {_usd(pr.get('low'))}, high {_usd(pr.get('high'))})")
    nm = r.get("near_misses") or {}
    for k, x in (nm.get("by_kind") or {}).items():
        rg = x.get("usd_range") or {}
        L.append(f"  margins flown thin, {k}: {x.get('events')} priced, {_usd(rg.get('central'))} (low "
                 f"{_usd(rg.get('low'))}, high {_usd(rg.get('high'))})")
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


def _text_not_sent(ns: dict[str, Any]) -> list[str]:
    """measure-18: what each decision not to send forwent and avoided (METRICS.md 5.3)."""
    if not ns.get("count"):
        return []
    e = ns.get("estimate") or {}
    wf = ns.get("whatif") or {}
    h = e.get("expected_harm_avoided_usd") or {}
    L = ["", f"NOT SENT (measure-18): {ns['count']} decisions ({', '.join(f'{k} {v['count']}' for k, v in (ns.get('by_kind') or {}).items())}), "
             f"value forgone {_usd(ns.get('value_forgone_usd'))}"]
    L.append(f"  the estimate (no rerun): expected harm avoided {_usd(h.get('central'))} ({_usd(h.get('low'))} with a "
             f"5 min window, {_usd(h.get('high'))} with 30); {e.get('not_estimated')} not estimated "
             f"({'; '.join(e.get('not_estimated_why') or []) or 'none'})")
    if wf.get("available"):
        L.append(f"  the what-if: {wf.get('scored')} run again, {wf.get('better_not_sent')} better not sent, "
                 f"{wf.get('better_sent')} better sent, {wf.get('within_the_floor')} within the floor "
                 f"(${wf.get('floor_usd')}); harm avoided {_usd(wf.get('harm_avoided_usd'))}, value forgone "
                 f"{_usd(wf.get('value_forgone_usd'))}")
    else:
        L.append(f"  the what-if: {wf.get('reason')}")
    for r in ns.get("decisions") or []:
        c = (r.get("estimate") or {}).get("central") or {}
        w = r.get("whatif") or {}
        L.append(f"    {r['kind']} {r['item']} at {r.get('t_s')} s ({r.get('hub')}): forgone {_usd(r.get('value_forgone_usd'))}; "
                 f"estimate {_usd(c.get('usd')) if c else (r.get('estimate') or {}).get('why')}"
                 + (f"; what-if {w.get('better')} by {_usd(w.get('bottom_line_gain_usd'))}" if w else ""))
    return L


def _text_staffing(st: dict[str, Any], staffed: dict[str, Any]) -> list[str]:
    """measure-18: the people the fleet needs to keep oversight at the pass marks (METRICS.md 9.3)."""
    if not st.get("available"):
        return ["", f"THE PEOPLE NEEDED (measure-18): not computed ({st.get('reason')})"]
    need = st.get("people_needed") or {}
    vpp = st.get("vehicles_per_person_needed") or {}
    it = st.get("items") or {}
    L = ["", "THE PEOPLE NEEDED (measure-18; c people on one Inbox, the run's own items and handling: a queueing "
             "assumption, not something the run did)"]
    L.append(f"  items {it.get('total')} ({it.get('held')} held, {it.get('alerts')} alerts, {it.get('pattern_cards')} "
             f"pattern cards); people needed {need.get('central')} (from {need.get('low')} to {need.get('high')}; by "
             f"utilisation ceiling {need.get('by_ceiling')}); vehicles per person needed {vpp.get('central')}")
    for r in st.get("by_people") or []:
        L.append(f"    {r['people']} people: unanswered {r['unanswered_by_class']}, utilisation {r['utilisation']}, "
                 f"marks met {r['marks_met']}")
    for x in st.get("marks") or []:
        if x.get("staffing_can_meet") is False:
            L.append(f"  {x['mark']}: staffing cannot meet it ({x.get('why_not')}; floor {x.get('floor')})")
    if staffed.get("available"):
        L.append(f"  bottom line at {staffed.get('people')} people: {_usd(staffed.get('usd'))} (as run with "
                 f"{staffed.get('as_run_people')}: the operator's wage {_usd(staffed.get('operator_usd_per_person'))} "
                 "a person)")
    return L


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


def _axis(pts: list[dict[str, Any]]) -> str:
    """What a sweep line varies (compare.sweep): a line from before sites varies the scale."""
    if pts and pts[0].get("axis") == "sites":
        return "by sites: more hubs, each with its scale-1 fleet"
    return "by scale: the scenario's own hubs, more vehicles on each"


def by_rate_tables(cell: dict[str, Any], baseline: Any) -> list[tuple[str, list[str], list[list[Any]]]]:
    """Safety judged by rate (METRICS.md 6.2), one cell as three tables: the risk taken, the
    precursors, the outcomes. A row per measure and group, with what the seeds let one say."""
    def g6(x: Any) -> str:
        return "-" if x is None else f"{x:.4g}"

    def rows(spec: list[dict[str, Any]], counts: bool, total: dict[str, Any] | None = None) -> list[list[Any]]:
        out: list[list[Any]] = []
        for r in spec + ([{"label": "ALL JUDGED, per 1,000 vehicle-hours", "over": "vehicle_hours", **total}] if total else []):
            for g, x in r["groups"].items():
                vs = x.get("against_baseline") or {}
                unit = "flight h" if r["over"] == "flight_hours" else "vehicle h"
                row = [r["label"], g, x["runs"], f"{g6(x['exposure'])} {unit}"]
                row += [x.get("count"), g6(x["rate"]), f"{g6(x.get('lo'))} to {g6(x.get('hi'))}"] if counts else [g6(x["rate"])]
                row += ["baseline" if g == baseline else g6(vs.get("diff")),
                        "" if g == baseline or vs.get("lo") is None else f"{g6(vs['lo'])} to {g6(vs['hi'])}",
                        "" if g == baseline else vs.get("verdict", "")]
                if counts:
                    row.append("" if g == baseline or vs.get("exposure_to_tell") is None else f"{g6(vs['exposure_to_tell'])} (had {g6(vs.get('exposure_had'))})")
                out.append(row)
        return out
    head_c = ["measure", "group", "runs", "exposure", "count", "rate", "95% (Poisson)", "less baseline", "95% (seeds)", "says", "hours to tell"]
    head_r = ["measure", "group", "runs", "exposure", "rate", "less baseline", "95% (seeds)", "says"]
    return [("1. The risk taken (the exposure, priced; no draw in it)", head_r, rows(cell["risk_taken"], False)),
            ("2. The precursors (counts per 1,000 hours of their exposure)", head_c, rows(cell["precursors"], True, cell.get("precursors_judged"))),
            ("3. The outcomes (counts per 1,000 hours; rare, so read `hours to tell`)", head_c, rows(cell["outcomes"], True, cell.get("outcomes_all")))]


def by_rate_title(cell: dict[str, Any]) -> str:
    return f"{cell['scenario']} x{cell['scale']}, {cell['sites']} site(s), seeds {', '.join(str(s) for s in cell['seeds'])}"


def text_compare(c: dict[str, Any]) -> str:
    L = [f"FleetMesh comparison ({c['version']}); baseline {c['baseline']}", BANNER]
    fl = c["flags"]
    if fl["dev_runs"]:
        L.append(f"!! {fl['dev_runs']} dev run(s): never evidence")
    for what in fl.get("compressed") or []:
        L.append(f"!! COMPRESSED: {what} (a compressed hazard raises the prevalence of trouble)")
    for what in fl.get("assumed_rates") or []:
        L.append(f"!! AN ASSUMED RATE: {what} (no published count gives it)")
    if fl["synthetic_jobs"]:
        L.append(f"!! {fl['synthetic_jobs']} run(s) with job events synthesised by the dev tool")
    L.append(f"groups: " + ", ".join(f"{g} ({n})" for g, n in c["groups"].items()))
    L.append(f"bootstrap: seed {c['bootstrap']['seed']}, {c['bootstrap']['n']} resamples of {c['bootstrap']['unit']}")
    if fl.get("decided_by_script_or_model"):
        L.append(f"!! {fl['decided_by_script_or_model']} run(s) decided by a script or a model: their informed and meaningful "
                 "fractions describe the arm's parameters (a script's fixed handling time, a model's charged thinking time), "
                 "not attention")
    for s in c["scenarios"]:
        L.append("")
        L.append(f"SCENARIO {s}: means by group (unpaired)")
        gs = list(c["unpaired"].get(s, {}).keys())
        rows = []
        for hd in c["headline"]:
            rows.append([hd["label"]] + [_f(c["unpaired"][s][g].get(hd["key"]), 3) for g in gs])
        L += table(["measure"] + [f"{g} (n={c['unpaired'][s][g]['runs']})" for g in gs], rows)
        L.append("  (columns: group x scale, and sites where more than one; scales and site counts are never pooled)")
        for g, res in (c["paired"].get(s) or {}).items():
            L.append("")
            few = res["pairs"] < (c["bootstrap"].get("min_pairs") or 2)
            L.append(f"  {g} minus {c['baseline']}, paired over {res['pairs']} (seed, scale, sites) pair(s)"
                     + (f"; fewer than {c['bootstrap'].get('min_pairs')}: no interval, each pair shown:" if few else ":"))
            L += table(["measure", "n", "difference", "95% interval" if not few else "each pair (seed: group less baseline)"],
                       [[hd["label"], res[hd["key"]]["n"], _f(res[hd["key"]]["diff"], 3),
                         ("; ".join(f"{x['seed']}: {_f(x['diff'], 3)}" for x in res[hd["key"]].get("each") or []) or "-")
                         if few else
                         "-" if res[hd["key"]]["lo"] is None else f"{res[hd['key']]['lo']:.3f} to {res[hd['key']]['hi']:.3f}"]
                        for hd in c["headline"]], "    ")
    for x in c.get("excluded") or []:
        L.append(f"!! left out of every mean: {x['group']} {x['scenario']} seed {x['seed']}, {x['sites']} sites: {x['why']}")
    for x in c.get("seeds_dropped") or []:
        L.append(f"!! {x['scenario']} {x['variant']} x{x['scale']} {x['sites']} sites: {x['group']} averaged over seeds "
                 f"{x['seeds_kept']}, the ones every arm there completed (dropped {x['seeds_dropped']})")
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
    br = c.get("by_rate") or {}
    for cell in br.get("cells") or []:
        L.append("")
        L.append(f"SAFETY JUDGED BY RATE: {by_rate_title(cell)}")
        L.append(f"  {br['order']}")
        for title, head, rows in by_rate_tables(cell, c["baseline"]):
            if rows:
                L.append(f"  {title}")
                L += table(head, rows, indent="    ", left=(0, 1))
        for g, v in (cell.get("against_baseline") or {}).items():
            L.append(f"  {g} against {c['baseline']}: risk taken {v['risk_taken']}; precursors {v['precursors']}; outcomes {v['outcomes']}")
    for key, pts in c["sweep"].items():
        L.append("")
        L.append(f"SWEEP {key}: value and cost (op-h: per paid operator-hour (the rostered operator over the whole run, paid in every arm), "
                 f"ord-h: an hour of orders; {_axis(pts)})")
        L += table(["scale", "sites", "runs", "vehicles", "veh/op", "$/op-h", "$/ord-h", "capture", "deliveries", "deliv/veh-h",
                    "cost/deliv", "operator/deliv", "vehicles/deliv", "op share", "margin/op-h", "margin/ord-h", "ratio"],
                   [[p["scale"], p.get("sites", 1), p["runs"], p["vehicles"], p["vehicles_per_operator"],
                     p["value_per_operator_hour_usd"], p["value_per_hour_usd"], p["capture_ratio"], p.get("deliveries"),
                     p["deliveries_per_vehicle_hour"], p["cost_per_delivery_usd"], p["operator_cost_per_delivery_usd"],
                     p["vehicle_cost_per_delivery_usd"], p["operator_share_of_cost"], p["margin_per_operator_hour_usd"],
                     p["margin_per_order_hour_usd"], p["ratio_label"] or "-"] for p in pts])
        L.append(f"SWEEP {key}: load and the queueing baseline")
        L += table(["scale", "sites", "vehicles", "items/op-h", "items/ord-h", "held/op-h", "held/ord-h", "offered load",
                    "dispersion 300 s", "unanswered", "predicted Poisson", "predicted own arrivals", "precursors/1000 vh"],
                   [[p["scale"], p.get("sites", 1), p["vehicles"], p["items_per_operator_hour"], p["items_per_hour"],
                     p["held_per_operator_hour"], p["held_per_hour"], p["offered_load"], p["arrival_dispersion_300s"],
                     p["unanswered_observed"], p["unanswered_predicted_poisson"], p["unanswered_predicted_trace"],
                     p["precursors_per_1000_vh"]] for p in pts])
    for s_, gs in (c.get("triage") or {}).items():
        L.append("")
        L.append(f"TRIAGE, {s_}: what reached the person with and without the watch officer (mean per run; an hour of orders)")
        hd, rows = triage_compare_table(gs)
        L += table(hd, rows)
    from .compare import officer_line
    for s_, gs in (c.get("officer_did") or {}).items():
        L.append("")
        L.append(f"WHAT THE OFFICER DID, {s_} (mean per run; recall over the important calls it had in hand, summed)")
        L += [f"  {officer_line(g, x)}" for g, x in gs.items()]
    for s_, gs in (c.get("flood") or {}).items():
        L.append("")
        L.append(f"THE PERSON'S LOAD, THROUGHPUT AND RISK, {s_} (mean per run; METRICS.md sections 3.9 and 3.10)")
        hd, rows = flood_compare_table(gs)
        L += table(hd, rows)
        L += [f"  miss: {x}" for x in flood_misses(gs)]
    for s_, gs in (c.get("spend") or {}).items():
        L.append("")
        L.append(f"MODEL SPEND BY ACTOR, {s_} (run.json model_spend and officer_spend, mean per run; the CLI's own dollar "
                 "estimate; never added to operating cost; a line of the bottom line from measure-18)")
        hd, rows = spend_compare_table(gs)
        L += table(hd, rows)
    if c.get("cost_lists"):
        L.append("")
        L.append("cost lists: " + ", ".join(c["cost_lists"]))
    L.append("")
    L.append(c["not_evidence"])
    return "\n".join(L)


TRIAGE_COLS = (("appeared_per_hour", "appeared/h", 1), ("held_appeared_per_hour", "held appeared/h", 1),
               ("alerts_appeared_per_hour", "alerts appeared/h", 1), ("reached_per_hour", "reached/h", 1),
               ("held_reached_per_hour", "held reached/h", 1), ("alerts_reached_per_hour", "alerts reached/h", 1),
               ("settled_per_hour", "settled by officer/h", 1), ("escalated", "escalated", 1),
               ("released_untriaged", "released untriaged", 1), ("released_after_it_stopped_waking", "of them after it stopped waking", 1),
               ("verdicts_refused", "verdicts refused", 1), ("stopped_waking_s", "stopped waking, s", 0),
               ("routing_to_verdict_p50_s", "routing to verdict p50, s", 1), ("routing_to_person_p50_s", "routing to person p50, s", 1),
               ("held_appearing_to_person_p50_s", "held: appearing to person p50, s", 1),
               ("agreement_with_officer", "followed the officer", 3), ("escalated_held_decided", "of escalated held decided", 1))


def triage_compare_table(gs: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    names = list(gs)
    rows = [[lab] + [_f(gs[g].get(k), d) for g in names] for k, lab, d in TRIAGE_COLS]
    rows.insert(0, ["officer on the run"] + [_f(gs[g].get("officer_on_run"), 2) for g in names])
    return ["measure"] + [f"{g} (n={gs[g]['runs']})" for g in names], rows


def flood_compare_table(gs: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    from .compare import FLOOD_POINT

    names = list(gs)
    rows = [[lab] + [_f(gs[g].get(k), d) for g in names] for k, lab, _, d in FLOOD_POINT]
    return ["measure"] + [f"{g} (n={gs[g]['runs']})" for g in names], rows


def flood_misses(gs: dict[str, Any]) -> list[str]:
    """Each important call that did not reach the person, with why."""
    out = []
    for g, x in gs.items():
        for r in x.get("misses") or []:
            # measure-12: the class (important.toml) says why it was a call; a harm call names its harm
            why = (", ".join(r.get("harm_followed") or []) if r.get("call") == "harm" else
                   str(r.get("call") or r.get("reserved") or "-").replace("_", " "))
            out.append(f"{g} seed {r.get('seed')}: {r.get('item')} {r.get('kind')} {','.join(r.get('codes') or [])} at "
                       f"{r.get('t_s')} s, officer {r.get('officer')}; important because {why}; its note: {r.get('note') or '-'}")
    return out


def spend_compare_table(gs: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    rows = []
    for g, actors in gs.items():
        for a, x in actors.items():
            rows.append([g, a, x["runs"], _f(x.get("calls"), 1), _f(x.get("turns"), 1), _f(x.get("model_calls"), 1),
                         _f(x.get("tokens"), 0), _f(x.get("output_tokens"), 0), _f(x.get("charge_s"), 1), _f(x.get("wall_s"), 1),
                         _usd(x.get("usd")), _usd(x.get("usd_per_run_hour"))])
    return ["group", "actor", "runs", "CLI calls", "turns", "model calls", "tokens", "output tokens", "simulated s charged",
            "wall s", "$", "$/ord-h"], rows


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
               dashed: dict[str, list[tuple[Any, Any]]] | None = None, w: int = 560, hgt: int = 260,
               spread: dict[str, list[tuple[Any, Any, Any]]] | None = None,
               refs: list[tuple[float, str]] | None = None) -> str:
    """Lines on a logarithmic x axis, one colour per series (a dashed companion in the same colour),
    with a legend under the plot. `spread`: for a series, (x, low, high) drawn as a whisker in its
    colour at each point (the range over seeds). `refs`: (y, label) reference levels drawn as a
    dotted grey line across the plot with its label (a target). Inline SVG, no script."""
    dashed = dashed or {}
    spread = spread or {}
    refs = [(float(y), lab) for y, lab in refs or [] if y is not None]
    clean = {k: [(float(x), float(y)) for x, y in v if x is not None and y is not None and x > 0] for k, v in series.items()}
    dclean = {k: [(float(x), float(y)) for x, y in v if x is not None and y is not None and x > 0] for k, v in dashed.items()}
    sclean = {k: [(float(x), float(lo), float(hi)) for x, lo, hi in v if x is not None and lo is not None and hi is not None
                  and x > 0] for k, v in spread.items()}
    pts = ([p for v in list(clean.values()) + list(dclean.values()) for p in v]
           + [(x, y) for v in sclean.values() for x, lo, hi in v for y in (lo, hi)])
    if len(pts) < 2:
        return ""
    xs, ys = [math.log10(p[0]) for p in pts], [p[1] for p in pts] + [y for y, _ in refs]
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
    for y, lab in refs:
        parts.append(f'<line x1="{pad_l}" y1="{Y(y):.1f}" x2="{w - pad_r}" y2="{Y(y):.1f}" stroke="#57606a" '
                     f'stroke-width="1" stroke-dasharray="2 3"><title>{_e(lab)}: {_tick(y)}</title></line>'
                     f'<text x="{w - pad_r - 2}" y="{Y(y) - 4:.1f}" font-size="10" text-anchor="end" '
                     f'fill="#57606a">{_e(lab)}</text>')
    leg_y = hgt + 4
    for k, name in enumerate(names):
        col = PALETTE[k % len(PALETTE)]
        v = sorted(clean[name])
        if len(v) >= 1:
            path = " ".join(f"{'M' if i == 0 else 'L'}{X(x):.1f},{Y(y):.1f}" for i, (x, y) in enumerate(v))
            parts.append(f'<path d="{path}" fill="none" stroke="{col}" stroke-width="2"/>')
            parts += [f'<circle cx="{X(x):.1f}" cy="{Y(y):.1f}" r="3" fill="{col}"><title>{_e(name)}: {x:g}, {_tick(y)}</title></circle>'
                      for x, y in v]
        for x, lo, hi in sclean.get(name, []):
            if hi > lo:
                parts.append(f'<path d="M{X(x):.1f},{Y(lo):.1f} L{X(x):.1f},{Y(hi):.1f} M{X(x) - 3:.1f},{Y(lo):.1f} '
                             f'L{X(x) + 3:.1f},{Y(lo):.1f} M{X(x) - 3:.1f},{Y(hi):.1f} L{X(x) + 3:.1f},{Y(hi):.1f}" '
                             f'stroke="{col}" stroke-width="1" fill="none"><title>{_e(name)}: {x:g}, from {_tick(lo)} '
                             f'to {_tick(hi)}</title></path>')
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
    # (not `c`: that is the comparison, read again below)
    for comp in fl.get("compressed") or []:
        P.append(f"<div class='warn'>Compressed: {_e(comp)} (a compressed hazard raises the prevalence of trouble).</div>")
    if fl["synthetic_jobs"]:
        P.append(f"<div class='warn'>{fl['synthetic_jobs']} run(s) carry job events synthesised by the dev tool, not logged by the run.</div>")
    if fl["decided_by_script_or_model"]:
        P.append(f"<div class='warn'>{fl['decided_by_script_or_model']} run(s) were decided by a script or a model: not evidence "
                 "about people, and their informed and meaningful fractions describe the arm's parameters (a script's fixed "
                 "handling time, a model's charged thinking time), not attention.</div>")
    P.append("<h2>Runs</h2><p class='muted'>op-h: per paid operator-hour (the rostered operator over the whole run, paid in every arm, "
             "the silent one too); ord-h: an hour of orders (METRICS.md 1).</p>")
    P.append(_tbl(["group", "scenario", "seed", "scale", "sites", "vehicles", "$/op-h", "$/ord-h", "capture", "cost/deliv",
                   "margin/ord-h", "items/ord-h", "unanswered", "predicted", "informed", "meaningful", "officer settled/ord-h",
                   "model $", "officer $", "precursors/1000 vh", "log"],
                  [[_e(r["group"]), _e(r["scenario"]), _e(r["seed"]), _e(r["scale"]), _e(r.get("sites", 1)), _e(r["vehicles"]),
                    _e(_f(r["value_per_operator_hour_usd"])), _e(_f(r["value_per_hour_usd"])), _e(_f(r["capture_ratio"], 3)),
                    _e(_f(r["cost_per_delivery_usd"])), _e(_f(r["margin_per_order_hour_usd"])), _e(_f(r["items_per_hour"], 1)),
                    _e(_f(r["unanswered_rate"], 3)), _e(_f(r["queue_poisson_unanswered"], 3)), _e(_f(r["informed_fraction"], 3)),
                    _e(_f(r["meaningful_fraction"], 3)), _e(_f(r["officer_settled_per_hour"], 1)), _e(_usd(r.get("model_usd"))),
                    _e(_usd(r.get("officer_usd"))), _e(_f(r["precursors_per_1000_vh"], 1)),
                    f"<small>{_e(str(r['log_sha256'])[:12])}</small>"]
                   for r in c["runs"]]))
    for s in c["scenarios"]:
        P.append(f"<h2>Scenario {_e(s)}</h2><h3>Means by group (unpaired)</h3>")
        gs = list(c["unpaired"].get(s, {}).keys())
        P.append(_tbl(["measure"] + [f"{g} (n={c['unpaired'][s][g]['runs']})" for g in gs],
                      [[_e(hd["label"])] + [_e(_f(c["unpaired"][s][g].get(hd["key"]), 3)) for g in gs] for hd in c["headline"]]))
        for g, res in (c["paired"].get(s) or {}).items():
            few = res["pairs"] < (c["bootstrap"].get("min_pairs") or 2)
            P.append(f"<h3>{_e(g)} minus {_e(c['baseline'])}, paired over {res['pairs']} pair(s)</h3>"
                     + (f"<p class='muted'>Fewer than {c['bootstrap'].get('min_pairs')} pairs: no interval; each pair "
                        "(seed: group less baseline) is shown.</p>" if few else ""))
            rows = []
            for hd in c["headline"]:
                x = res[hd["key"]]
                cls = ""
                if x["lo"] is not None and hd["higher_is_better"] is not None and not few:
                    if x["lo"] > 0 or x["hi"] < 0:
                        better = (x["lo"] > 0) == hd["higher_is_better"]
                        cls = "good" if better else "bad"
                last = ("; ".join(f"{p['seed']}: {_f(p['diff'], 3)}" for p in x.get("each") or []) or "-") if few else \
                    ("-" if x["lo"] is None else f"{x['lo']:.3f} to {x['hi']:.3f}")
                rows.append([_e(hd["label"]), _e(x["n"]), f"<span class='{cls}'>{_e(_f(x['diff'], 3))}</span>", _e(last)])
            P.append(_tbl(["measure", "n", "difference", "each pair" if few else "95% interval"], rows))
    if c.get("excluded") or c.get("seeds_dropped"):
        P.append("<h2>Runs left out, seeds dropped</h2><ul>"
                 + "".join(f"<li>Left out of every mean: {_e(x['group'])} {_e(x['scenario'])} seed {_e(x['seed'])}, "
                           f"{_e(x['sites'])} sites: {_e(x['why'])}</li>" for x in c.get("excluded") or [])
                 + "".join(f"<li>{_e(x['scenario'])} {_e(x['variant'])} x{_e(x['scale'])} {_e(x['sites'])} sites: "
                           f"{_e(x['group'])} averaged over seeds {_e(x['seeds_kept'])}, those every arm there completed "
                           f"(dropped {_e(x['seeds_dropped'])})</li>" for x in c.get("seeds_dropped") or [])
                 + "</ul>")
    for key, cf in c["counterfactual"].items():
        P.append(f"<h2>Parcels whose order reached a person: {_e(key)}</h2>")
        P.append("<p class='muted'>Each cell: what became of its held orders in that group's run, then its fate and value earned. "
                 "Runs diverge after their first differing decision, so this compares outcomes under policies, not one "
                 "decision with all else equal.</p>")
        P.append(_tbl(["parcel", "price"] + cf["groups"],
                      [[_e(r["parcel"]), _e(_usd(r.get("price")))] + [_e("-" if r.get(g) is None else _outcome(r[g])) for g in cf["groups"]]
                       for r in cf["parcels"]]))
    br = c.get("by_rate") or {}
    if br.get("cells"):
        P.append("<h2>Safety judged by rate</h2>")
        P.append(f"<p class='muted'>A rare harm is a draw: one run's outcome says little about the arm that had it. "
                 f"{_e(br['how'])} {_e(br['order'][0].upper() + br['order'][1:])}.</p>")
        for cell in br["cells"]:
            P.append(f"<h3>{_e(by_rate_title(cell))}</h3>")
            for g, v in (cell.get("against_baseline") or {}).items():
                P.append(f"<p><b>{_e(g)}</b> against {_e(c['baseline'])}: risk taken <b>{_e(v['risk_taken'])}</b>; "
                         f"precursors <b>{_e(v['precursors'])}</b>; outcomes <b>{_e(v['outcomes'])}</b>.</p>")
            for title, head, rows in by_rate_tables(cell, c["baseline"]):
                if rows:
                    P.append(f"<h4>{_e(title)}</h4>")
                    P.append(_tbl(head, [[_e("" if x is None else x) for x in r] for r in rows]))
    if c["sweep"]:
        P.append("<h2>Sweep: the frontier against vehicles per operator</h2>")
        P.append("<p class='muted'>One line per scenario, group and axis, one point per size (the mean over its seeds): "
                 "<b>by scale</b>, the scenario's own hubs with more vehicles on each, and <b>by sites</b>, more hubs, each "
                 "with its scale-1 fleet (eval/headless/sites.py); the run at scale 1 and one site is on both. A silent "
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
        P.append(f"<h2>Sweep: {_e(key)}</h2><p class='muted'>{_e(_axis(pts))}</p>")
        P.append("<h3>Value and cost</h3>")
        P.append(_tbl(["scale", "sites", "runs", "vehicles", "veh/op", "$/op-h", "$/ord-h", "capture", "deliveries",
                       "deliveries/veh-h", "cost/deliv", "operator/deliv", "vehicles/deliv", "operator share", "margin/op-h",
                       "margin/ord-h", "ratio"],
                      [[_e(_f(p.get(k, 1 if k == "sites" else None), 3)) for k in
                        ("scale", "sites", "runs", "vehicles", "vehicles_per_operator", "value_per_operator_hour_usd",
                         "value_per_hour_usd", "capture_ratio", "deliveries", "deliveries_per_vehicle_hour",
                         "cost_per_delivery_usd", "operator_cost_per_delivery_usd", "vehicle_cost_per_delivery_usd",
                         "operator_share_of_cost", "margin_per_operator_hour_usd", "margin_per_order_hour_usd")]
                       + [_e(p["ratio_label"] or "-")] for p in pts]))
        P.append("<h3>Load and the queueing baseline</h3>")
        P.append(_tbl(["scale", "sites", "vehicles", "items/op-h", "items/ord-h", "held/op-h", "held/ord-h", "offered load",
                       "dispersion, 300 s", "unanswered", "predicted, Poisson", "predicted, own arrivals", "precursors/1000 vh"],
                      [[_e(_f(p.get(k, 1 if k == "sites" else None), 3)) for k in
                        ("scale", "sites", "vehicles", "items_per_operator_hour", "items_per_hour", "held_per_operator_hour",
                         "held_per_hour", "offered_load", "arrival_dispersion_300s", "unanswered_observed",
                         "unanswered_predicted_poisson", "unanswered_predicted_trace", "precursors_per_1000_vh")] for p in pts]))
    for s_, gs in (c.get("triage") or {}).items():
        P.append(f"<h2>Triage: {_e(s_)}</h2><p class='muted'>What reached the person with and without the AI watch officer, "
                 "and what the officer did: the mean per run of each group and scale, an hour of orders. A group with no officer "
                 "shows what appeared, all of which reached the person.</p>")
        hd, rows = triage_compare_table(gs)
        P.append(_tbl(hd, [[_e(x) for x in r] for r in rows]))
    from .compare import officer_line
    for s_, gs in (c.get("officer_did") or {}).items():
        P.append(f"<h2>What the officer did: {_e(s_)}</h2><p class='muted'>The mean per run; the recall is over the "
                 "important calls it had in hand, summed over the runs (measure-15).</p><ul>"
                 + "".join(f"<li>{_e(officer_line(g, x))}</li>" for g, x in gs.items()) + "</ul>")
    for s_, gs in (c.get("flood") or {}).items():
        P.append(f"<h2>The person's load, throughput and risk: {_e(s_)}</h2><p class='muted'>Alerts and holds raised, "
                 "what the watch officer settled, the cards that reached the person (an incident's pattern card folds its "
                 "items; a single item is its own card), untriaged releases and the person's decisions, beside value, "
                 "cost and harm in the same runs; and whether the important calls reached the person (METRICS.md sections "
                 "3.9 and 3.10). The mean per run of each group and scale.</p>")
        hd, rows = flood_compare_table(gs)
        P.append(_tbl(hd, [[_e(x) for x in r] for r in rows]))
        misses = flood_misses(gs)
        if misses:
            P.append("<h3>Important calls that did not reach the person</h3><ul>"
                     + "".join(f"<li>{_e(x)}</li>" for x in misses) + "</ul>")
    for s_, gs in (c.get("spend") or {}).items():
        P.append(f"<h2>Model spend by actor: {_e(s_)}</h2><p class='muted'>run.json <code>model_spend</code> (the operator arm) "
                 "and <code>officer_spend</code> (the watch officer), the mean per run; dollars are the CLI's own estimate, "
                 "which a subscription is not billed by; never added to operating cost, and from measure-18 a line of the bottom line.</p>")
        hd, rows = spend_compare_table(gs)
        P.append(_tbl(hd, [[_e(x) for x in r] for r in rows]))
    if c.get("cost_lists"):
        P.append(f"<p class='muted'>Cost lists: {_e(', '.join(c['cost_lists']))}</p>")
    P.append(f"<p class='muted'>{_e(c['not_evidence'])}</p>")
    return ("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>FleetMesh comparison</title>"
            f"<style>{CSS}</style></head><body>{''.join(P)}</body></html>\n")



def html_run(m: dict[str, Any]) -> str:
    """One run's measures as one self-contained HTML file (inline CSS, no script, no network)."""
    h = m["header"]
    op = h.get("operator") or {}
    sites = h.get("sites") or 1
    P: list[str] = [f"<h1>FleetMesh run: {_e(h.get('scenario'))} seed {_e(h.get('seed'))} scale {_e(h.get('scale'))}"
                    f"{_e(f' sites {sites}') if sites != 1 else ''}, {_e(h.get('variant'))}/{_e(h.get('arm'))}</h1>",
                    f"<div class='muted'>{_e(h['tool'])} {_e(h['version'])}; log {_e(str(h.get('log_sha256'))[:16])}; "
                    f"rules {_e(h.get('rules_version'))}</div>",
                    f"<div class='banner'>{_e(h['not_evidence'])}</div>"]
    rv = h.get("run_valid") if isinstance(h.get("run_valid"), dict) else {}
    if rv.get("valid") is False:
        P.append("<div class='warn'>Not a whole run, left out of every mean: " + _e("; ".join(rv.get("why") or []))
                 + ".</div>")
    if h.get("dev_run"):
        P.append("<div class='warn'>A dev run: never evidence.</div>")
    for c in (h.get("disruption_regime") or {}).get("compression") or []:
        P.append(f"<div class='warn'>Compressed: {_e(c)} (a compressed hazard raises the prevalence of trouble).</div>")
    for c in (h.get("disruption_regime") or {}).get("assumed_rates") or []:
        P.append(f"<div class='warn'>An assumed rate: {_e(c)} (no published count gives it).</div>")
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
            ("value an hour of orders", _usd(v.get("value_per_hour_usd"))),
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
            ("cost an hour of orders", _usd(c.get("cost_per_order_hour_usd"))),
            ("operator's share of cost", _f(c.get("operator_share_of_cost"), 3)),
            ("margin (value earned less cost)", _usd(c.get("margin_usd"))),
            ("margin per operator-hour", _usd(c.get("margin_per_operator_hour_usd"))),
            ("margin an hour of orders", _usd(c.get("margin_per_order_hour_usd"))),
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
        ("items per paid operator-hour / an hour of orders", f"{_f(ld['items_per_operator_hour'], 1)} / {_f(ld['items_per_hour'], 1)} "
                                                   "(ISA-18.2: 6 acceptable, 12 manageable)"),
        ("held orders per paid operator-hour / an hour of orders", f"{_f(ld['held_per_operator_hour'], 1)} / {_f(ld['held_per_hour'], 1)}"),
        ("held orders' outcomes", ", ".join(f"{k} {n}" for k, n in out.items())),
        ("decisions by the operator", f"{q['decisions_by_operator']} ({_f(q['decisions_per_operator_hour'], 1)} per operator-hour, "
                                      f"{_f(q.get('decisions_per_hour'), 1)} an hour of orders)"),
        ("latency p50 / p90 / max, s", f"{_f(q['latency_s']['p50'], 1)} / {_f(q['latency_s']['p90'], 1)} / {_f(q['latency_s']['max'], 1)}"),
        ("unanswered at the deadline", f"{q['expiry']['unanswered_at_deadline']} of {q['expiry']['held_reached']} "
                                       f"({_f(q['expiry']['rate'], 3)})"),
        ("queue of held orders: mean, p95, max", f"{_f(ld['queue']['mean'], 2)}, {_f(ld['queue']['p95'], 0)}, {ld['queue']['max']}"),
        ("utilisation", _f(q.get("utilisation"), 3) if not q.get("utilisation_reason") else f"- ({q['utilisation_reason']})"),
        ("informed / quick / blind", f"{_f(q.get('informed_fraction'), 3)} / {_f(q.get('quick_fraction'), 3)} / "
                                     f"{_f(q.get('blind_fraction'), 3)}"),
        ("meaningful fraction (value-weighted)", f"{_f(q.get('meaningful_fraction'), 3)} "
                                                 f"({_f(q.get('meaningful_fraction_value_weighted'), 3)})"),
    )]))
    P.append("<h3>Attention (a proxy)</h3>")
    for x in attention_lines(q):
        if x.startswith("!!"):
            P.append(f"<div class='warn'>{_e(x[2:].strip())}</div>")
    P.append("<ul>" + "".join(f"<li>{_e(x)}</li>" for x in attention_lines(q) if not x.startswith("!!")) + "</ul>")
    pm = q["pass_marks"]
    P.append(f"<h3>Pass marks ({_e(pm['version'])}; FleetMesh's own, no standard gives them)</h3>")
    hd, rows = pass_mark_table(pm)
    P.append(_tbl(hd, [[_e(x) for x in r] for r in rows]))
    P.append("<p class='muted'>The value-weighted meaningful fraction is shown beside the mark, not marked.</p>")
    t = m.get("triage") or {}
    P.append("<h2>Triage by the AI watch officer</h2>")
    if not t.get("officer_on_run"):
        a = t.get("appeared") or {}
        P.append(f"<p>{_e(t.get('note'))}: {_e(_f(a.get('items_per_hour'), 1))} an hour of orders (held "
                 f"{_e(_f(a.get('held_per_hour'), 1))}, alerts {_e(_f(a.get('alerts_per_hour'), 1))}).</p>")
    else:
        P.append("<p class='muted'>The audit log's triage records, one per round: an item routed again later is a new round.</p>")
        P.append(_tbl(["", "held", "alerts", "total"], [[_e(x) for x in r] for r in triage_rows(t)]))
        P.append("<ul>" + "".join(f"<li>{_e(x)}</li>" for x in triage_lines(t)) + "</ul>")
        rows = escalation_rows(t)
        if rows:
            P.append("<h3>Escalations</h3>")
            P.append(_tbl(ESCALATION_HEAD, [[_e(x) for x in r] for r in rows]))
    sp = m.get("spend") or {}
    by = sp.get("by_actor") or {}
    if any(isinstance(x, dict) for x in by.values()):
        P.append("<h2>Model spend by actor</h2><p class='muted'>run.json <code>model_spend</code> and <code>officer_spend</code>, "
                 "authoritative; the CLI's own dollar estimate, which a subscription is not billed by; never added to operating "
                 "cost, and from measure-18 a line of the bottom line.</p>")
        P.append(_tbl(SPEND_HEAD, [[_e(x) for x in r] for r in spend_rows(by)]))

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

    hb = m.get("hub") or {}
    P.append("<h2>Hubs</h2><p class='muted'>Launches from the truth samples (timed at the order dispatched between two "
             "samples); rules 17's arrival holds from the log.</p>")
    if not hb.get("available"):
        P.append(f"<p>Not computed: {_e(hb.get('reason', 'no hub section (an older measures.json)'))}</p>")
    else:
        P.append(_tbl(HUB_HEAD, [[_e(x) for x in r] for r in hub_rows(hb)]))
        P.append(f"<p class='muted'>{_e(hub_note(hb))}</p>")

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
