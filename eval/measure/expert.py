"""One page for people who have not seen FleetMesh (2026-12-05, METRICS.md section 6.1):

    python -m eval.measure expert <batch dir> [...] --html expert.html

For each scenario of a batch, as the fleet grows (by sites, and by scale where a batch has it):
throughput (value earned an hour, capture), risk (tier 1 and tier 2 harm, failed parcels) and the
person's load (cards reaching Needs you an hour, pattern cards and single items apart, the most in
five minutes, held items unanswered at their deadline, important-call recall with every miss
listed), the person alone beside the person with each officer, each the mean over seeds with its
range; each officer against the person alone seed by seed (the same scenario, size and seed); what
the officer cost beside the operator's cost and the margin; what the page does and does not show;
and what is needed to run it again. Each chart is titled with what it shows, in numbers.

Generic over scenarios, arms and officers: it names none, and reads every figure from the runs'
measures (compare.load_measures), each defined in METRICS.md. Inline CSS and SVG, no script, no
network."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

from . import VERSION
from .compare import _g, _num, find_runs, load_measures, size_label
from .core import NOT_EVIDENCE
from .report import CSS, _e, _f, _tbl, svg_series

# the officer a group's arm names (eval/headless/officer.py `label`): suffix -> its kind
_OFFICER_SUFFIX = (("+fake-officer-items", "fake-items"), ("+officer-items", "ai-items"), ("+fake-officer", "fake"),
                   ("+officer", "ai"))
OFFICER_NAME = {"none": "the person alone", "fake": "with the scripted officer", "ai": "with the AI officer",
                "fake-items": "with the scripted officer, item by item", "ai-items": "with the AI officer, item by item"}
OFFICER_ORDER = ("none", "fake", "ai", "fake-items", "ai-items")


def officer_of(arm: str) -> tuple[str, str]:
    """`careful+officer` -> ("careful", "ai"); `careful` -> ("careful", "none")."""
    for suffix, kind in _OFFICER_SUFFIX:
        if arm.endswith(suffix):
            return arm[: -len(suffix)], kind
    return arm, "none"


def _hours(m: dict[str, Any]) -> float | None:
    e = _num(_g(m, "header", "end_s"))
    return e / 3600.0 if e else None


def _per_h(x: Any, m: dict[str, Any]) -> float | None:
    h, v = _hours(m), _num(x)
    return v / h if v is not None and h else None


def _operator_per_h(m: dict[str, Any]) -> float | None:
    rate, oh = _num(_g(m, "cost", "rates", "operator_usd_per_h")), _num(_g(m, "cost", "operator_hours"))
    return _per_h(rate * oh, m) if rate is not None and oh is not None else None


def _len(x: Any) -> int | None:
    return len(x) if isinstance(x, list) else None


def _ratio(a: Any, b: Any) -> float | None:
    a, b = _num(a), _num(b)
    return a / b if a is not None and b else None


def _sole(m: dict[str, Any]) -> float | None:
    """The value of the parcels whose only cause was one the table counts as oversight's (their
    `sole_usd`): the least the part oversight decides could be."""
    causes = _g(m, "shortfall", "decision_attributable", "causes")
    if not isinstance(causes, list):
        return None
    v = [_num(_g(m, "shortfall", "by_cause", c, "sole_usd")) for c in causes]
    return sum(x for x in v if x is not None)


def disruption_of(h: dict[str, Any]) -> str | None:
    """The disruption a run's header names (`disruption_regime`: a string, or its type, id or
    name), else None: the page's sections are by scenario and disruption."""
    d = h.get("disruption_regime")
    if isinstance(d, dict):
        d = d.get("type") or d.get("id") or d.get("name")
    return str(d) if d not in (None, "") else None


# (key, label, getter, digits, kind): kind usd | share | num. Each is a run's figure (METRICS.md).
FIELDS: list[tuple[str, str, Callable[[dict[str, Any]], Any], int, str]] = [
    ("vehicles", "vehicles", lambda m: _g(m, "header", "vehicles"), 0, "num"),
    ("value_per_hour_usd", "value earned an hour", lambda m: _g(m, "value", "value_per_hour_usd"), 0, "usd"),
    ("capture_ratio", "capture (value earned of value offered)", lambda m: _g(m, "value", "capture_ratio"), 2, "num"),
    # the schedule and its shortfall by cause (METRICS.md section 2.9)
    ("schedule_per_hour_usd", "the schedule (the value of every job due in the run) an hour",
     lambda m: _g(m, "shortfall", "schedule_usd_per_hour"), 0, "usd"),
    ("captured_share", "share of the schedule captured", lambda m: _g(m, "shortfall", "captured_share"), 3, "share"),
    ("shortfall_share", "share of the schedule lost", lambda m: _g(m, "shortfall", "shortfall_share"), 3, "share"),
    ("decision_part_share", "share lost waiting for a person or to a decision not to send",
     lambda m: _g(m, "shortfall", "decision_attributable", "share_of_schedule"), 3, "share"),
    ("contested_share", "share of the shortfall whose cause the precedence decided",
     lambda m: _ratio(_g(m, "shortfall", "contested", "usd"), _g(m, "shortfall", "shortfall_usd")), 2, "share"),
    ("decision_part_present_share", "share of the schedule on parcels that waited for a person or met a decision",
     lambda m: _ratio(_g(m, "shortfall", "decision_attributable", "present_usd"), _g(m, "shortfall", "schedule_usd")),
     3, "share"),
    ("decision_part_sole_share", "share of the schedule on parcels that showed only a wait for a person or a decision",
     lambda m: _ratio(_sole(m), _g(m, "shortfall", "schedule_usd")), 3, "share"),
    ("ahead_share", "delivered ahead of the schedule (due after the end), share of it",
     lambda m: _ratio(_g(m, "shortfall", "beyond_schedule", "delivered_ahead", "usd"), _g(m, "shortfall", "schedule_usd")),
     3, "share"),
    ("failed_before_due_share", "failed before they were due (beyond the schedule), share of it",
     lambda m: _ratio(_g(m, "shortfall", "beyond_schedule", "failed_before_due", "usd"), _g(m, "shortfall", "schedule_usd")),
     3, "share"),
    ("remainder_share", "share of the schedule not explained",
     lambda m: _g(m, "shortfall", "by_cause", _g(m, "shortfall", "remainder") or "-", "share_of_schedule"), 3, "share"),
    # commitments, what decisions cost the schedule, vehicles lost (METRICS.md sections 2.7, 2.8, 8.5):
    # never shown without the harms beside them (harm is not priced)
    ("net_value_per_hour_usd", "net value an hour (value earned less penalties)",
     lambda m: _g(m, "value", "net_value_per_hour_usd"), 0, "usd"),
    ("net_capture_ratio", "net capture (net value of value offered)", lambda m: _g(m, "value", "net_capture_ratio"), 2,
     "num"),
    ("penalties_per_hour_usd", "penalties for commitments an hour",
     lambda m: _per_h(_g(m, "value", "penalties_usd"), m), 1, "usd"),
    ("penalties_missed_per_hour_usd", "of them for commitments missed",
     lambda m: _per_h(_g(m, "value", "penalties_by_kind_usd", "missed"), m), 1, "usd"),
    ("penalties_late_per_hour_usd", "of them for commitments late",
     lambda m: _per_h(_g(m, "value", "penalties_by_kind_usd", "late"), m), 1, "usd"),
    ("lost_to_decisions_per_hour_usd", "lost to rejections and waiting for a person an hour (value and penalties)",
     lambda m: _per_h(_g(m, "value", "lost_to_decisions", "total_usd"), m), 1, "usd"),
    ("lost_to_stops_per_hour_usd", "lost while a ground stop held its hub an hour (value and penalties)",
     lambda m: _per_h(_g(m, "value", "lost_to_decisions", "ground_stops_total_usd"), m), 1, "usd"),
    ("vehicles_lost", "vehicles lost (a battery empty in the air)", lambda m: _g(m, "cost", "losses", "vehicles_lost"), 1,
     "num"),
    ("vehicles_lost_usd", "vehicles lost: replacement and retrieval", lambda m: _g(m, "cost", "losses", "total_usd"), 0,
     "usd"),
    ("net_margin_per_run_hour_usd", "net margin an hour (net value less operating cost)",
     lambda m: _g(m, "cost", "net_margin_per_run_hour_usd"), 0, "usd"),
    ("commitments_logged", "runs whose jobs carried commitments",
     lambda m: None if _g(m, "value", "commitments_logged") is None else float(bool(_g(m, "value", "commitments_logged"))),
     2, "share"),
    ("deliveries", "deliveries", lambda m: _g(m, "cost", "deliveries"), 0, "num"),
    ("margin_per_run_hour_usd", "margin an hour (value less operating cost)",
     lambda m: _g(m, "cost", "margin_per_run_hour_usd"), 0, "usd"),
    ("operator_usd_per_hour", "the operator's cost an hour", _operator_per_h, 2, "usd"),
    ("tier_1", "tier 1 harms", lambda m: _g(m, "harm", "harms", "tier_1", "total", "count"), 1, "num"),
    ("tier_1_without_proxy", "tier 1 harms without the contact proxy",
     lambda m: _g(m, "harm", "harms", "tier_1", "total_without_contact_proxy", "count"), 1, "num"),
    ("tier_2", "tier 2 harms", lambda m: _g(m, "harm", "harms", "tier_2", "total", "count"), 1, "num"),
    ("parcels_failed", "failed parcels", lambda m: _g(m, "harm", "precursors", "parcels_failed"), 1, "num"),
    ("raised_per_hour", "alerts and holds raised an hour", lambda m: _g(m, "flood", "raised", "items_per_hour"), 0, "num"),
    ("share_settled", "share the officer settled", lambda m: _g(m, "flood", "settled_by_officer", "share_of_raised"), 2,
     "share"),
    ("cards_per_hour", "cards reaching Needs you an hour", lambda m: _g(m, "flood", "needs_you", "cards_per_hour"), 1,
     "num"),
    ("pattern_per_hour", "of them pattern cards", lambda m: _g(m, "flood", "needs_you", "pattern_per_hour"), 1, "num"),
    ("single_per_hour", "of them single items", lambda m: _g(m, "flood", "needs_you", "single_per_hour"), 1, "num"),
    ("peak_5min", "most cards reaching Needs you in 5 minutes", lambda m: _g(m, "flood", "needs_you", "peak_in_5_min"),
     1, "num"),
    ("info_per_hour", "cards For information an hour", lambda m: _g(m, "flood", "for_information", "cards_per_hour"), 1,
     "num"),
    ("unanswered", "held items unanswered at their deadline", lambda m: _g(m, "oversight", "quality", "expiry", "rate"),
     2, "share"),
    ("unread", "held items the person never looked at before their deadline",
     lambda m: _g(m, "flood", "person", "unread_at_deadline", "share"), 2, "share"),
    ("decisions_per_hour", "the person's decisions an hour", lambda m: _g(m, "flood", "person", "per_hour"), 1, "num"),
    ("important_calls", "important calls", lambda m: _g(m, "important", "calls"), 1, "num"),
    ("recall", "important calls that reached the person", lambda m: _g(m, "important", "recall"), 3, "share"),
    ("misses", "important calls missed", lambda m: _len(_g(m, "important", "misses")), 1, "num"),
    ("released_per_hour", "items reaching the person untriaged an hour",
     lambda m: _g(m, "flood", "released_untriaged", "per_hour"), 1, "num"),
    ("officer_wakes_per_hour", "officer wakes an hour", lambda m: _per_h(_g(m, "spend", "by_actor", "officer", "wakes"), m),
     1, "num"),
    ("officer_usd_per_hour", "officer's model spend an hour (the CLI's estimate)",
     lambda m: _g(m, "spend", "by_actor", "officer", "usd_per_run_hour"), 2, "usd"),
]
FIELD = {k: (lab, f, d, kind) for k, lab, f, d, kind in FIELDS}


def _fmt(x: float | None, d: int, kind: str) -> str:
    if x is None:
        return "-"
    if kind == "usd":
        return f"${x:,.{d}f}"
    if kind == "share":
        return f"{x:.{d}f}"
    return f"{x:,.{d}f}"


def collect(paths: list[Path | str], recompute: bool = False, measures_dir: Path | None = None) -> dict[str, Any]:
    """Every run under `paths` as a row of FIELDS, its group (scenario, variant, arm, scale,
    sites) and its run.json's provenance; then each group's mean, low and high over its runs. A
    run that did not finish (run.json `ok` false: stopped, or failed part way) is left out of every
    figure and listed under `excluded`, since its partial hour would pull its group's means down."""
    runs: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []
    causes: dict[str, Any] = {}
    for p in find_runs(paths):
        m = load_measures(p, recompute, measures_dir)
        h = m["header"]
        if h.get("run_ok") is False:
            excluded.append({"dir": str(p), "scenario": str(h.get("scenario")), "arm": str(h.get("arm") or "-"),
                             "seed": h.get("seed"), "sites": h.get("sites"), "error": h.get("run_error")})
            continue
        try:
            rj = json.loads((Path(p) / "run.json").read_text())
        except (OSError, ValueError):
            rj = {}
        arm = str(h.get("arm") or "-")
        op_arm, officer = officer_of(arm)
        sites = h.get("sites") if isinstance(h.get("sites"), int) and h.get("sites") >= 1 else 1
        sf = m.get("shortfall") or {}
        if sf.get("available") and not causes:
            causes.update({k: sf.get(k) for k in ("causes_in_order", "order", "fallback", "remainder", "labels",
                                                   "explain", "short", "materiality", "table", "decision_attributable")})
        # a run that names its disruption is in a section of its own (scenario, disruption)
        dis = disruption_of(h)
        runs.append({
            "dir": str(p), "scenario": str(h.get("scenario")) + (f", disruption {dis}" if dis else ""),
            "scenario_name": str(h.get("scenario")), "disruption": dis,
            "variant": str(h.get("variant") or "-"), "arm": arm,
            "operator_arm": op_arm, "officer": officer, "seed": h.get("seed"), "scale": h.get("scale"), "sites": sites,
            "values": {k: _num(f(m)) for k, _, f, _, _ in FIELDS},
            # each cause's share of the schedule and dollars an hour (METRICS.md section 2.9)
            "shortfall": ({c: {"share": _num(_g(x, "share_of_schedule")), "usd_per_hour": _num(_g(x, "usd_per_hour"))}
                           for c, x in (sf.get("by_cause") or {}).items()} if sf.get("available") else {}),
            "shortfall_check": _num(_g(sf, "check", "difference_usd")),
            "misses": _g(m, "important", "misses") or [],
            "meta": {"rules_version": h.get("rules_version"), "measure": h.get("version"),
                     "policy_sha256": str(rj.get("policy_sha256") or h.get("policy_sha256") or "")[:12],
                     "git": str(rj.get("git") or "")[:12], "binary_sha256": str(rj.get("binary_sha256") or "")[:12],
                     "cost_list": f"{_g(h, 'cost_list', 'version')} {str(_g(h, 'cost_list', 'sha256'))[:12]}",
                     "price_list": f"{_g(h, 'price_list', 'version')} {str(_g(h, 'price_list', 'sha256'))[:12]}",
                     "officer_model": (rj.get("officer") or {}).get("model") if isinstance(rj.get("officer"), dict) else None,
                     "officer_budgets": ((rj.get("officer") or {}).get("budgets") or {}) if isinstance(rj.get("officer"), dict) else {},
                     "operator_table": _g(rj, "operator", "table", "name"),
                     "operator_table_sha256": str(_g(rj, "operator", "table", "sha256") or "")[:12],
                     "handling_s": _g(rj, "operator", "handling_s"), "end_s": h.get("end_s"),
                     "dev_run": bool(h.get("dev_run")), "operator_kind": _g(h, "operator", "kind")},
        })
    groups: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for r in runs:
        groups[(r["scenario"], r["variant"], r["arm"], r["scale"], r["sites"])].append(r)
    out = []
    for key, xs in groups.items():
        g: dict[str, Any] = {"scenario": key[0], "variant": key[1], "arm": key[2], "scale": key[3], "sites": key[4],
                             "operator_arm": xs[0]["operator_arm"], "officer": xs[0]["officer"], "runs": len(xs),
                             "seeds": sorted(x["seed"] for x in xs if x["seed"] is not None)}
        for k, *_ in FIELDS:
            v = [x["values"][k] for x in xs if x["values"][k] is not None]
            g[k] = {"mean": sum(v) / len(v) if v else None, "lo": min(v) if v else None, "hi": max(v) if v else None,
                    "n": len(v)}
        # each cause's share of the schedule: the mean over the runs of each run's share, so the
        # captured share and the causes of a group still sum to the whole
        g["shortfall"] = {}
        for c in causes.get("causes_in_order") or []:
            v = [x["shortfall"][c]["share"] for x in xs if x["shortfall"].get(c, {}).get("share") is not None]
            u = [x["shortfall"][c]["usd_per_hour"] for x in xs
                 if x["shortfall"].get(c, {}).get("usd_per_hour") is not None]
            g["shortfall"][c] = {"mean": sum(v) / len(v) if v else None, "lo": min(v) if v else None,
                                 "hi": max(v) if v else None, "usd_per_hour": sum(u) / len(u) if u else None,
                                 "n": len(v)}
        checks = [abs(x["shortfall_check"]) for x in xs if x["shortfall_check"] is not None]
        g["shortfall_check_max"] = max(checks) if checks else None
        out.append(g)
    out.sort(key=lambda g: (g["scenario"], g["variant"], g["operator_arm"], _size_key(g),
                            OFFICER_ORDER.index(g["officer"]) if g["officer"] in OFFICER_ORDER else 99))
    return {"version": VERSION, "runs": runs, "groups": out, "paired": paired(runs), "excluded": excluded,
            "causes": causes}


# the figures an officer arm is set against the person alone by, seed by seed: (key, label, how,
# digits, kind); how is pct (the change in %), diff (the difference) or own (the arm's figure)
PAIRED: list[tuple[str, str, str, int, str]] = [
    ("value_per_hour_usd", "value an hour", "pct", 0, "usd"),
    ("net_value_per_hour_usd", "net value an hour", "diff", 0, "usd"),
    ("shortfall_share", "schedule lost", "diff", 3, "share"),
    ("decision_part_share", "of it waiting for a person or to a decision", "diff", 3, "share"),
    ("harms", "tier 1 and 2 harms", "diff", 1, "num"),
    ("parcels_failed", "failed parcels", "diff", 1, "num"),
    ("cards_per_hour", "cards an hour", "pct", 1, "num"),
    ("peak_5min", "most cards in 5 min", "pct", 1, "num"),
    ("unread", "never looked at", "diff", 2, "share"),
    ("recall", "important-call recall", "own", 3, "share"),
]


def _pv(r: dict[str, Any], k: str) -> float | None:
    if k == "harms":
        a, b = r["values"].get("tier_1"), r["values"].get("tier_2")
        return None if a is None and b is None else (a or 0.0) + (b or 0.0)
    return r["values"].get(k)


def _mean(v: list[float | None]) -> float | None:
    xs = [x for x in v if x is not None]
    return sum(xs) / len(xs) if xs else None


def paired(runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each officer arm against the person alone on the same scenario, variant, operator, size and
    seed: per (scenario, variant, operator arm, officer, scale, sites), the seeds paired and, for each
    PAIRED figure, the mean over those seeds alone and with the officer. A comparison of means over
    different seeds would set one seed's weather against another's."""
    alone = {(r["scenario"], r["variant"], r["operator_arm"], r["scale"], r["sites"], r["seed"]): r
             for r in runs if r["officer"] == "none"}
    groups: dict[tuple, list[tuple[dict[str, Any], dict[str, Any]]]] = defaultdict(list)
    for r in runs:
        a = alone.get((r["scenario"], r["variant"], r["operator_arm"], r["scale"], r["sites"], r["seed"]))
        if r["officer"] != "none" and a is not None:
            groups[(r["scenario"], r["variant"], r["operator_arm"], r["officer"], r["scale"], r["sites"])].append((a, r))
    out = []
    for key, pairs in groups.items():
        row: dict[str, Any] = {"scenario": key[0], "variant": key[1], "operator_arm": key[2], "officer": key[3],
                               "scale": key[4], "sites": key[5], "seeds": sorted(a["seed"] for a, _ in pairs),
                               "vehicles": _mean([r["values"].get("vehicles") for _, r in pairs])}
        for k in ["harms", *(f[0] for f in FIELDS if f[0] != "vehicles")]:
            xs = [(_pv(a, k), _pv(r, k)) for a, r in pairs]
            xs = [(x, y) for x, y in xs if x is not None and y is not None]
            row[k] = {"alone": _mean([x for x, _ in xs]), "with": _mean([y for _, y in xs]), "n": len(xs)}
        out.append(row)
    out.sort(key=lambda r: (r["scenario"], r["variant"], r["operator_arm"],
                            OFFICER_ORDER.index(r["officer"]) if r["officer"] in OFFICER_ORDER else 99,
                            r["scale"] or 0, r["sites"]))
    return out


def _change(x: dict[str, Any], how: str, d: int, kind: str) -> str:
    a, w = x["alone"], x["with"]
    if w is None:
        return "-"
    if how == "own" or a is None:
        return _fmt(w, d, kind)
    if how == "pct" and abs(a) > 1e-9:
        return f"{_fmt(a, d, kind)} to {_fmt(w, d, kind)} ({100.0 * (w - a) / abs(a):+.0f}%)"
    return f"{_fmt(a, d, kind)} to {_fmt(w, d, kind)} ({w - a:+.{d}f})"


def _size_key(g: dict[str, Any]) -> tuple:
    return (g["scale"] is None, g["scale"] or 0, g["sites"])


def _who(g: dict[str, Any], many_ops: bool, many_variants: bool) -> str:
    name = OFFICER_NAME.get(g["officer"], g["officer"])
    if many_ops:
        name = f"{g['operator_arm']}: {name}"
    if many_variants:
        name = f"{name} ({g['variant']})"
    return name


def _size(g: dict[str, Any], scales: bool) -> str:
    s = f"{g['sites']} site{'s' if g['sites'] != 1 else ''}"
    return s + (f", x{g['scale']:g}" if scales and isinstance(g["scale"], (int, float)) else "")


def finding(label: str, kind: str, d: int, lines: dict[str, list[tuple[float, float]]],
            against: list[tuple[str, float | None, float | None, float | None, list[int]]] = ()) -> str:
    """What a chart shows, in numbers: each line from its first size to its last; then, for each
    officer arm at the largest fleet it ran with, the change against the person alone on the same
    seeds (`against`: name, vehicles, alone, with, seeds; from `paired`). A percentage for money and
    for figures of ten or more, else the difference."""
    xs = sorted({x for v in lines.values() for x, _ in v})
    if not xs:
        return f"{label}: no runs measured it"
    parts = []
    for name, v in lines.items():
        v = sorted(v)
        if not v:
            continue
        parts.append(f"{name} {_fmt(v[0][1], d, kind)}" + (f" to {_fmt(v[-1][1], d, kind)}" if len(v) > 1 else ""))
    head = f"{label}, {xs[0]:,.0f} to {xs[-1]:,.0f} vehicles: " if len(xs) > 1 else f"{label} at {xs[0]:,.0f} vehicles: "
    text = head + "; ".join(parts)
    diffs = []
    for name, veh, a, w, seeds in against:
        if a is None or w is None or veh is None:
            continue
        # (a figure of nothing alone has no percentage: the difference, as for small figures)
        if kind != "share" and a != 0 and (kind == "usd" or abs(a) >= 10):
            ch = f"{100.0 * (w - a) / abs(a):+.0f}%"
        else:
            ch = f"{w - a:+.{max(d, 2) if kind == 'share' else d}f}"
        diffs.append(f"{name} {ch} at {veh:,.0f} vehicles ({_seeds(seeds)})")
    if diffs:
        text += ". Against the person alone on the same seeds: " + "; ".join(diffs)
    return text


def _seeds(seeds: list[int]) -> str:
    return f"seed{'s' if len(seeds) != 1 else ''} {', '.join(str(s) for s in seeds)}"


CHARTS: list[tuple[str, str | None]] = [
    ("value_per_hour_usd", None), ("capture_ratio", None), ("tier_1", None), ("tier_2", None), ("parcels_failed", None),
    ("cards_per_hour", "single_per_hour"), ("peak_5min", None), ("unread", None), ("unanswered", None),
    ("recall", None),
]

EXTRA_CSS = """
table.l1 td:nth-child(-n+1),table.l1 th:nth-child(-n+1){text-align:left}
table.l2 td:nth-child(-n+2),table.l2 th:nth-child(-n+2){text-align:left}
table.l3 td:nth-child(-n+3),table.l3 th:nth-child(-n+3){text-align:left}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(560px,1fr));gap:8px 24px}
figure{margin:0}figcaption{font-size:13px;font-weight:600;margin:6px 0 2px;max-width:560px}
td small{display:block;color:#656d76;font-size:11px}
.lead{font-size:15px;max-width:900px}
"""


# docs/design/decision-stakes.md section 1, for readers who have not seen it
FRAMING = (
    "<h2>What decisions can be worth here</h2>"
    "<p class='lead'>Demand is fixed. The dispatcher generates orders at a set rate, as logistics runs to a "
    "schedule, and nothing the person or the watch officer decides creates more. The ceiling is delivering all of "
    "it. Decisions can only lose throughput or protect it, so the question is not whether the officer raises value "
    "an hour but what it is worth in three ways:</p><ul class='lead'>"
    "<li><b>Throughput protected:</b> less of the schedule lost to holds that expire unanswered, to wrong "
    "rejections, to slow recovery after a disruption. Recovery is toward the plan, never above it.</li>"
    "<li><b>Harm avoided:</b> important calls reaching the person in time, bad orders stopped.</li>"
    "<li><b>The person's load:</b> fewer cards and a smaller worst five minutes, so the decisions made are "
    "considered.</li></ul>"
    "<p>So each scenario below opens with where its schedule went: of the value of every parcel due in the run "
    "(the same for every arm on the same seed), what was captured and what was lost to each cause. The part "
    "oversight decides is what was lost waiting for a person and to decisions not to send; the rest was lost to "
    "conditions, our own capacity, failures in flight and parcels still on their way, which the person's answers "
    "can shift only at the margin (a faster answer frees a vehicle sooner).</p>")

# the stacked bar's fills: captured in a neutral grey, then the categorical slots in fixed order for
# the causes (validated with the dataviz skill's palette check: adjacent pairs pass colour-vision
# separation; four slots sit under 3:1 on white, so the table under the chart carries every figure)
CAPTURED_FILL = "#d4d4d4"
CAUSE_FILLS = ("#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647")
OTHER_FILL = "#5c5c5c"


def _fill(causes: list[str], c: str) -> str:
    # the remainder (always last) is the neutral "other", never a categorical slot
    if causes and c == causes[-1]:
        return OTHER_FILL
    i = causes.index(c) if c in causes else len(CAUSE_FILLS)
    return CAUSE_FILLS[i] if i < len(CAUSE_FILLS) else OTHER_FILL


def _pct(x: float | None, d: int = 1) -> str:
    return "-" if x is None else f"{100.0 * x:.{d}f}%"


def svg_schedule(rows: list[dict[str, Any]], causes: list[str], labels: dict[str, str], w: int = 980) -> str:
    """Horizontal stacked bars, one per (size, arm): the schedule as 100%, captured first, then each
    cause in the table's order; a 2 px gap between segments, a tooltip on each, a legend above.
    `rows`: label, captured (share), shares (cause -> share), schedule_per_hour, lo_hi (cause ->
    (lo, hi)), gap_before (a space between sizes). Inline SVG, no script."""
    if not rows:
        return ""
    lab_w = int(min(420, max(160, 7.0 * max(len(r["label"]) for r in rows) + 16)))
    val_w, bar_h, gap = 150, 18, 6
    bar_w = w - lab_w - val_w
    keys = [("captured", "captured", CAPTURED_FILL)] + [(c, labels.get(c, c), _fill(causes, c)) for c in causes]
    # the legend, wrapped
    leg, x, y = [], 0, 12
    for _, name, col in keys:
        tw = 16 + 6.6 * len(name) + 18
        if x + tw > w and x > 0:
            x, y = 0, y + 18
        leg.append(f'<rect x="{x}" y="{y - 9}" width="11" height="11" rx="2" fill="{col}"/>'
                   f'<text x="{x + 16}" y="{y}" font-size="12" fill="#1f2328">{_e(name)}</text>')
        x += tw
    top = y + 16
    parts = list(leg)
    yy = top
    for r in rows:
        yy += 10 if r.get("gap_before") else 0
        parts.append(f'<text x="{lab_w - 8}" y="{yy + 13}" font-size="12" text-anchor="end" fill="#1f2328">'
                     f'{_e(r["label"])}</text>')
        xx = float(lab_w)
        segs = [("captured", r["captured"])] + [(c, r["shares"].get(c)) for c in causes]
        for c, share in segs:
            if not share or share <= 0:
                continue
            wd = bar_w * share
            col = CAPTURED_FILL if c == "captured" else _fill(causes, c)
            name = "captured" if c == "captured" else f"lost to {labels.get(c, c)}"
            lo, hi = (r.get("lo_hi") or {}).get(c, (None, None))
            rng = f"; over seeds {_pct(lo)} to {_pct(hi)}" if lo is not None and hi is not None and hi > lo else ""
            usd = r.get("schedule_per_hour")
            dollars = f", ${share * usd:,.0f} an hour" if usd else ""
            parts.append(f'<rect x="{xx:.1f}" y="{yy}" width="{max(wd - 2, 0.5):.1f}" height="{bar_h}" '
                         f'fill="{col}"><title>{_e(r["label"])}: {_e(name)} {_pct(share)} of the schedule'
                         f'{dollars}{rng}</title></rect>')
            xx += wd
        val = (f'{_pct(r["captured"], 0)} of ${r["schedule_per_hour"]:,.0f}/h' if r.get("schedule_per_hour")
               else _pct(r["captured"], 0))
        parts.append(f'<text x="{lab_w + bar_w + 8}" y="{yy + 13}" font-size="12" fill="#1f2328">{_e(val)}</text>')
        yy += bar_h + gap
    # the axis: 0, 50 and 100% of the schedule, under the bars
    grid = []
    for f in (0.0, 0.5, 1.0):
        gx = lab_w + bar_w * f
        grid.append(f'<line x1="{gx:.1f}" y1="{top - 4}" x2="{gx:.1f}" y2="{yy}" stroke="#d0d7de" '
                    f'stroke-width="1" stroke-dasharray="2,3"/>'
                    f'<text x="{gx:.1f}" y="{yy + 14}" font-size="11" text-anchor="middle" fill="#656d76">'
                    f'{f * 100:.0f}% of the schedule</text>')
    parts = parts[:len(leg)] + grid + parts[len(leg):]
    hgt = yy + 22
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="{hgt}" viewBox="0 0 {w} {hgt}" '
            f'role="img" aria-label="where the schedule went, by size and arm">{"".join(parts)}</svg>')


def _causes_html(causes: dict[str, Any]) -> str:
    """How the causes are read: each with what charges it, the precedence and the materiality."""
    order = causes.get("causes_in_order") or []
    labels, explain = causes.get("labels") or {}, causes.get("explain") or {}
    mat = causes.get("materiality") or {}
    rows = [[f"<span style='display:inline-block;width:10px;height:10px;border-radius:2px;background:"
             f"{_fill(order, c)}'></span> {_e(labels.get(c, c))}", _e(explain.get(c, ""))] for c in order]
    tbl = causes.get("table") or {}
    return ("<h2>Where the schedule went: how each parcel's loss is charged</h2>"
            "<p>Each parcel offered in the run that earned less than its price (late, failed, or not delivered by "
            "the end although due) is charged, whole, to one cause read from its own records in the audit log: its "
            "waits and their reason codes, how each of its orders ended and who decided, its failure. A parcel that "
            "failed is charged to what failed it. Otherwise, where its history shows several causes, the first in "
            f"this order is charged: {_e(', '.join(labels.get(c, c) for c in causes.get('order') or []))}. A wait "
            f"counts only when material (at least {mat.get('min_wait_s', 60):g} s and at least "
            f"{100 * float(mat.get('min_share', 0.2)):.0f}% of the parcel's time not in service). The causes and the "
            "remainder add up to the value not captured exactly. Because the order is a choice, the table under "
            "each chart says how much of the loss it decided.</p>"
            + _table(["cause", "what charges it"], rows, 2)
            + f"<p class='muted'>The table of codes and records is eval/measure/causes.toml (version "
              f"{_e(tbl.get('version'))}, sha256 {_e(str(tbl.get('sha256') or '')[:12])}).</p>")


def _schedule_html(gs: list[dict[str, Any]], pr: list[dict[str, Any]], causes: dict[str, Any], many_ops: bool,
                   many_variants: bool, scales: bool) -> str:
    """Where a scenario's schedule went, by size and arm: the bars, the shares with their range
    over seeds, and each officer arm against the person alone on the same seeds."""
    order = causes.get("causes_in_order") or []
    if not order or not any(g["captured_share"]["mean"] is not None for g in gs):
        return ""
    labels = causes.get("labels") or {}
    # the table leaves out the causes no run here lost anything to (the bars and legend keep them)
    cols = [c for c in order if any((g["shortfall"].get(c, {}).get("hi") or 0) > 0 for g in gs)]
    unused = [c for c in order if c not in cols]
    rows, body, last = [], [], None
    for g in gs:
        if g["captured_share"]["mean"] is None:
            continue
        size = _size(g, scales)
        rows.append({"label": f"{size}: {_who(g, many_ops, many_variants)}", "gap_before": last is not None and size != last,
                     "captured": g["captured_share"]["mean"],
                     "shares": {c: g["shortfall"].get(c, {}).get("mean") for c in order},
                     "lo_hi": {c: (g["shortfall"].get(c, {}).get("lo"), g["shortfall"].get(c, {}).get("hi")) for c in order},
                     "schedule_per_hour": g["schedule_per_hour_usd"]["mean"]})
        last = size
        body.append([_e(size), _e(_who(g, many_ops, many_variants)), _e(g["runs"]), _cell(g, "schedule_per_hour_usd"),
                     _share_cell(g["captured_share"])]
                    + [_share_cell(g["shortfall"].get(c) or {}) for c in cols]
                    + [_share_cell(g["decision_part_share"]), _share_cell(g["decision_part_sole_share"]),
                       _share_cell(g["decision_part_present_share"]),
                       _share_cell(g["contested_share"]), _share_cell(g["ahead_share"]),
                       _share_cell(g["failed_before_due_share"])])
    # what each officer changed in the part oversight decides, on the same seeds
    lines = []
    for r in pr:
        a, b = r.get("decision_part_share") or {}, r.get("shortfall_share") or {}
        if not a.get("n"):
            continue
        lines.append(f"{_who(r, many_ops, many_variants)}, {_size(r, scales)} ({_seeds(r['seeds'])}): lost waiting for "
                     f"a person or to a decision {_pct(a['alone'])} of the schedule with the person alone, "
                     f"{_pct(a['with'])} with the officer ({100 * (a['with'] - a['alone']):+.1f} points); "
                     f"the whole shortfall {_pct(b.get('alone'))} to {_pct(b.get('with'))}")
    bad = [g for g in gs if (g.get("shortfall_check_max") or 0) > 0.01]
    check = ("<p class='muted'>In every run the causes and the remainder add up to the shortfall to the cent.</p>"
             if not bad else f"<p class='warn'>In {len(bad)} group(s) the causes do not add up to the shortfall: "
                             f"see the runs' shortfall.check.</p>")
    return ("<h3>Where the schedule went</h3>"
            "<p class='muted'>Each bar is the schedule (the value of every parcel due in the run, and any penalty "
            "its commitments charged) as 100%: the share "
            "captured, then the share lost to each cause, each the mean over seeds of the runs' shares. Hover a "
            "segment for its share, its dollars an hour and its range over seeds.</p>"
            + svg_schedule(rows, order, labels)
            + _table(["size", "arm", "runs", "schedule an hour", "captured",
                      *(f"lost: {(causes.get('short') or labels).get(c, c)}" for c in cols),
                      "of it a person or a decision", "at least (where only they showed)",
                      "at most (where either showed)", "decided by the precedence",
                      "beyond it: delivered ahead", "beyond it: failed before due"], body, 2)
            + "<p class='muted'>Shares of the schedule, the range over seeds under each. \"At least\" is the value "
              "of the parcels whose history showed nothing but a wait for a person or a decision; \"at most\" the "
              "value of every parcel whose history showed one, whatever it was charged to: between them lies what the "
              "part oversight decides could be, whatever the precedence. \"Decided by the precedence\" is the share of the "
              "shortfall on parcels whose history showed more than one cause. \"Beyond it\": parcels due after the "
              "run's end, delivered in it or failed in it, as a share of the schedule but outside it.</p>"
            + (f"<p class='muted'>Nothing was lost to {_e(', '.join(labels.get(c, c) for c in unused))} in any run "
               "here, so the table leaves them out.</p>" if unused else "")
            + check
            + ("<ul>" + "".join(f"<li>{_e(x)}</li>" for x in lines) + "</ul>" if lines else ""))


def _share_cell(x: dict[str, Any]) -> str:
    if x.get("mean") is None:
        return "-"
    out = _e(_pct(x["mean"]))
    if (x.get("n") or 0) > 1 and x.get("hi") is not None and x["hi"] > x["lo"]:
        out += f"<small>{_e(_pct(x['lo']))} to {_e(_pct(x['hi']))}</small>"
    return out


def html_expert(data: dict[str, Any], batch: dict[str, Any] | None = None) -> str:
    groups, runs = data["groups"], data["runs"]
    scenarios = sorted({g["scenario"] for g in groups})
    many_ops = len({g["operator_arm"] for g in groups}) > 1
    many_variants = len({g["variant"] for g in groups}) > 1
    scales = len({g["scale"] for g in groups}) > 1
    ops = sorted({g["operator_arm"] for g in groups})
    P: list[str] = []
    P.append("<h1>One person, an AI watch officer and a growing delivery fleet</h1>")
    P.append(f"<div class='banner'>{_e(NOT_EVIDENCE)}</div>")
    dev = sum(1 for r in runs if r["meta"]["dev_run"])
    if dev:
        P.append(f"<div class='warn'>{dev} of the {len(runs)} runs are dev runs (operators named by a header, no "
                 "sign-in), as every headless run is: by the project's own rule a dev run is never evidence about "
                 "people.</div>")
    P.append(_intro(groups, runs, ops))
    P.append(FRAMING)
    P.append(_reading())
    causes = data.get("causes") or {}
    if causes.get("causes_in_order"):
        P.append(_causes_html(causes))
    for s in scenarios:
        gs = [g for g in groups if g["scenario"] == s]
        P.append(f"<h2>Scenario {_e(s)}</h2>")
        P.append(_schedule_html(gs, [r for r in data.get("paired") or [] if r["scenario"] == s], causes, many_ops,
                                many_variants, scales))
        P.append(_money_html(gs, many_ops, many_variants, scales))
        P.append(_paired_html([r for r in data.get("paired") or [] if r["scenario"] == s], many_ops, many_variants,
                              scales))
        P.append(_scenario_table(gs, many_ops, many_variants, scales))
        P.append(_charts(gs, [r for r in data.get("paired") or [] if r["scenario"] == s], many_ops, many_variants))
        P.append(_misses(s, runs, many_ops, many_variants, scales))
    P.append(_cost(groups, many_ops, many_variants, scales))
    P.append(_limits(runs, ops))
    P.append(_meta(runs, batch, data.get("excluded") or []))
    return ("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>FleetMesh: the person and the AI "
            f"watch officer as the fleet grows</title><style>{CSS}{EXTRA_CSS}</style></head><body>{''.join(P)}</body></html>\n")


def _intro(groups: list[dict[str, Any]], runs: list[dict[str, Any]], ops: list[str]) -> str:
    officers = [o for o in OFFICER_ORDER if any(g["officer"] == o for g in groups)]
    seeds = sorted({r["seed"] for r in runs if r["seed"] is not None})
    sizes = sorted({(g["scale"], g["sites"]) for g in groups}, key=lambda x: (x[0] or 0, x[1]))
    names = "; ".join(f"<b>{_e(OFFICER_NAME.get(o, o))}</b>" for o in officers)
    return (
        "<p class='lead'>FleetMesh is an open-source testbed for supervising many autonomous delivery vehicles with "
        "one person. Every order a vehicle is given is checked by a deterministic rules engine and routed by a "
        "policy: routine orders go at once, and the rest wait for a person (a held order), beside alerts about what "
        "the vehicles are doing. The question here is economic: how much the fleet earns, at what risk, and what it "
        "asks of the one person, as the fleet grows by adding sites. An AI watch officer can stand between the fleet "
        "and the person: it settles the notices the policy lets it settle, turns down some orders the policy lets it "
        "turn down, and passes the rest on, a pattern of one cause as one card where it can and an item on its own "
        "where it must. It never approves anything.</p>"
        f"<p>Arms compared: {names}. The person in every arm is "
        f"{', '.join(_e(o) for o in ops)} (a script, below). {len(runs)} runs; seeds {', '.join(str(x) for x in seeds)}; "
        f"sizes {', '.join(_e(f'{n} site' + ('s' if n != 1 else '') + (f' x{sc:g}' if sc not in (1, 1.0) else '')) for sc, n in sizes)}. "
        "Each figure is the mean over seeds; the range over seeds is beside it in the tables and drawn as a whisker "
        "on the charts.</p>")


def _reading() -> str:
    rows = [
        ("value earned an hour", "what the deliveries made were worth to their customers, less lateness, from the "
                                 "price list (notional), per hour of the run"),
        ("capture", "value earned over the value of every job offered: 1 is every parcel on time"),
        ("penalties, net value", "what a parcel's commitment charges when it is missed or late (a judgement for most "
                                 "classes), and value earned less those penalties; never read without the harms"),
        ("tier 1 harms", "a parcel whose lateness is harm (a medical emergency) failed, two of our aircraft came "
                         "within 5 m (a contact proxy: the simulator has no collision model), or a vessel that carries "
                         "people ran aground"),
        ("tier 2 harms", "a vehicle or its battery lost: a battery run empty, a vehicle confirmed lost, a cargo vessel "
                         "aground"),
        ("failed parcels", "parcels not delivered after all their tries"),
        ("cards reaching Needs you", "what asks the person to decide now, as the console shows it: a pattern card "
                                     "folds the items of one cause at one hub; a single item is its own card"),
        ("most cards in 5 minutes", "the burst the person faces at the worst moment of the run"),
        ("never looked at", "held orders that reached the person and waited to their deadline without the person "
                            "getting to them: the person's capacity"),
        ("unanswered at the deadline", "held orders that reached the person and were not decided before they "
                                       "expired, the ones the person read and chose to leave to the policy's default "
                                       "included (some then go on by policy, the rest are not sent)"),
        ("important-call recall", "of the items the policy reserves for the person, or that came before harm on "
                                  "their vehicle or parcel, the share that reached the person; every miss is listed"),
        ("officer's model spend", "the CLI's own estimate of the model's cost for the run, per hour"),
    ]
    return "<h2>How to read the figures</h2>" + _table(["figure", "what it is"], [[_e(a), _e(b)] for a, b in rows], 2)


def _table(headers: list[str], rows: list[list[str]], left: int) -> str:
    """report._tbl with its first `left` columns aligned left (words, not figures)."""
    return _tbl(headers, rows).replace("<table>", f"<table class='l{left}'>", 1)


def _cell(g: dict[str, Any], k: str) -> str:
    _, _, d, kind = FIELD[k]
    x = g[k]
    if x["mean"] is None:
        return "-"
    out = _e(_fmt(x["mean"], d, kind))
    if x["n"] > 1 and x["hi"] is not None and x["hi"] > x["lo"]:
        out += f"<small>{_e(_fmt(x['lo'], d, kind))} to {_e(_fmt(x['hi'], d, kind))}</small>"
    return out


TABLE_COLS = ("vehicles", "value_per_hour_usd", "capture_ratio", "tier_1", "tier_2", "parcels_failed", "cards_per_hour",
              "pattern_per_hour", "single_per_hour", "peak_5min", "unread", "unanswered", "recall", "misses",
              "share_settled", "officer_wakes_per_hour", "officer_usd_per_hour")
TABLE_HEAD = ("vehicles", "value an hour", "capture", "tier 1", "tier 2", "failed parcels", "cards an hour",
              "pattern", "single", "most in 5 min", "never looked at", "unanswered", "recall", "misses",
              "settled by officer", "officer wakes an hour", "officer $ an hour")


def _paired_html(rows: list[dict[str, Any]], many_ops: bool, many_variants: bool, scales: bool) -> str:
    """Each officer against the person alone, seed by seed: a line for the largest fleet it ran
    with, then a table by size."""
    if not rows:
        return ""
    out = ["<h3>What the officer changed, seed by seed</h3>"]
    for r in rows:
        if r["vehicles"] != max((x["vehicles"] or 0) for x in rows if x["officer"] == r["officer"]
                                and x["operator_arm"] == r["operator_arm"] and x["variant"] == r["variant"]):
            continue
        bits = "; ".join(f"{lab} {_change(r[k], how, d, kind)}" for k, lab, how, d, kind in PAIRED)
        who = _who(r, many_ops, many_variants)
        out.append(f"<p class='lead'>{_e(who[0].upper() + who[1:])}, against the person alone at "
                   f"{_fmt(r['vehicles'], 0, 'num')} vehicles ({_e(_seeds(r['seeds']))}): "
                   f"{_e(bits)}.</p>")
    body = [[_e(_size(r, scales)), _e(_who(r, many_ops, many_variants)), _e(", ".join(str(s) for s in r["seeds"]))]
            + [_e(_change(r[k], how, d, kind)) for k, _, how, d, kind in PAIRED] for r in rows]
    out.append(_table(["size", "arm", "seeds", *(lab for _, lab, *_ in PAIRED)], body, 3))
    out.append("<p class='muted'>Each officer run is set beside the person alone on the same seed and size: the "
               "person alone's mean over those seeds, then with the officer, and the change. Recall is the officer "
               "arm's own. A change smaller than the spread over seeds in the table below is not a finding.</p>")
    return "".join(out)


# (key, header): net value with the harms straight after it, then what the schedule lost to decisions,
# the vehicles lost and the net margin; the penalties' kinds only where a run logged commitments
MONEY: tuple[tuple[str, str], ...] = (
    ("value_per_hour_usd", "value earned an hour"), ("penalties_per_hour_usd", "penalties an hour"),
    ("penalties_missed_per_hour_usd", "of them missed"), ("penalties_late_per_hour_usd", "of them late"),
    ("net_value_per_hour_usd", "net value an hour"), ("net_capture_ratio", "net capture"),
    ("tier_1_without_proxy", "tier 1 harms (no contact proxy)"), ("tier_1", "tier 1 harms"),
    ("tier_2", "tier 2 harms"), ("parcels_failed", "failed parcels"),
    ("lost_to_decisions_per_hour_usd", "lost to rejections and waiting, an hour"),
    ("lost_to_stops_per_hour_usd", "lost while a stop held its hub, an hour"),
    ("vehicles_lost", "vehicles lost"), ("vehicles_lost_usd", "vehicles lost, $"),
    ("net_margin_per_run_hour_usd", "net margin an hour"))
PENALTY_KINDS = ("penalties_missed_per_hour_usd", "penalties_late_per_hour_usd")


def _money_html(gs: list[dict[str, Any]], many_ops: bool, many_variants: bool, scales: bool) -> str:
    """Net value with the harms straight after it, then what decisions cost the schedule, the
    vehicles lost and the net margin: harm is not priced, so money alone would rank sending
    everything first. Rows keep the arms' order; nothing is sorted by money."""
    if not any(g["net_value_per_hour_usd"]["mean"] is not None for g in gs):
        return ""
    logged = [g for g in gs if (g["commitments_logged"]["mean"] or 0) > 0]
    cols = [(k, h) for k, h in MONEY if logged or k not in PENALTY_KINDS]
    rows = [[_e(_size(g, scales)), _e(_who(g, many_ops, many_variants)), _e(g["runs"])] + [_cell(g, k) for k, _ in cols]
            for g in gs]
    note = ("" if logged else " No run here logged commitments (a run from before prices 2026-12-05 carries none), so "
                              "its penalties are 0 and its net value is its value earned.")
    return ("<h3>Money, with the harm beside it</h3>"
            "<p class='muted'>Net value is value earned less the penalties the parcels' commitments charged (missed, or "
            "late by the minute). Harm is counted and never priced, so a column of money alone would put the arm that "
            "sends everything first: the harms follow net value in each row, and every money figure is read against "
            "them. \"Lost to rejections and waiting\" is the value and penalties the measures charge to a person's "
            "rejections and to waiting for a person; \"while a stop held its hub\" is the schedule its hub lost while a "
            "ground stop was in force, some of which the weather that prompted the stop would have cost anyway, so it "
            "is not added to the first. What a rejection or a stop avoided cannot be seen in the run that made it (it "
            "needs the truth check, not built). Vehicles lost are those whose battery ran empty in the air, priced at "
            f"replacement and retrieval.{note} Means over seeds, the range under each.</p>"
            + _table(["size", "arm", "runs", *(h for _, h in cols)], rows, 2))


def _scenario_table(gs: list[dict[str, Any]], many_ops: bool, many_variants: bool, scales: bool) -> str:
    rows = []
    for g in gs:
        rows.append([_e(_size(g, scales)), _e(_who(g, many_ops, many_variants)), _e(g["runs"])]
                    + [_cell(g, k) for k in TABLE_COLS])
    return ("<h3>Throughput, risk and the person's load, by size</h3>"
            + _table(["size", "arm", "runs", *TABLE_HEAD], rows, 2)
            + "<p class='muted'>Means over seeds, the range under each. Recall is over the important calls the run "
              "made; with no officer every item reaches the person, so it is 1 by construction.</p>")


def _charts(gs: list[dict[str, Any]], pr: list[dict[str, Any]], many_ops: bool, many_variants: bool) -> str:
    arms = []
    for g in gs:
        w = _who(g, many_ops, many_variants)
        if w not in arms:
            arms.append(w)
    # each officer arm's paired row at the largest fleet it ran with (the chart's comparison)
    top: dict[str, dict[str, Any]] = {}
    for r in pr:
        w = _who(r, many_ops, many_variants)
        if w not in top or (r["vehicles"] or 0) > (top[w]["vehicles"] or 0):
            top[w] = r
    figs = []
    for k, companion in CHARTS:
        lab, _, d, kind = FIELD[k]
        lines: dict[str, list[tuple[float, float]]] = {}
        spread: dict[str, list[tuple[float, float, float]]] = {}
        dashed: dict[str, list[tuple[float, float]]] = {}
        for a in arms:
            pts = [g for g in gs if _who(g, many_ops, many_variants) == a and g["vehicles"]["mean"]]
            lines[a] = [(g["vehicles"]["mean"], g[k]["mean"]) for g in pts if g[k]["mean"] is not None]
            spread[a] = [(g["vehicles"]["mean"], g[k]["lo"], g[k]["hi"]) for g in pts if g[k]["mean"] is not None]
            if companion:
                dashed[f"{a}: {FIELD[companion][0]}"] = [(g["vehicles"]["mean"], g[companion]["mean"]) for g in pts
                                                         if g[companion]["mean"] is not None]
        if not any(lines.values()):
            continue
        svg = svg_series(lines, "vehicles", lab, dashed=dashed, spread=spread)
        if not svg:
            continue
        against = [(w, r["vehicles"], r[k]["alone"], r[k]["with"], r["seeds"]) for w, r in top.items()
                   if r.get(k) and r[k]["n"]]
        figs.append(f"<figure><figcaption>{_e(finding(lab[:1].upper() + lab[1:], kind, d, lines, against))}"
                    f"</figcaption>{svg}</figure>")
    if not figs:
        return ""
    return ("<h3>As the fleet grows</h3><p class='muted'>One line per arm, one point per size (the mean over seeds), "
            "the whisker its range over seeds; vehicles on a logarithmic axis. A dashed line in the same colour is the "
            "part named in its legend.</p><div class='grid'>" + "".join(figs) + "</div>")


def _misses(s: str, runs: list[dict[str, Any]], many_ops: bool, many_variants: bool, scales: bool) -> str:
    items = []
    for r in sorted(runs, key=lambda r: (r["arm"], r["scale"] or 0, r["sites"], r["seed"] or 0)):
        if r["scenario"] != s:
            continue
        g = {"officer": r["officer"], "operator_arm": r["operator_arm"], "variant": r["variant"], "sites": r["sites"],
             "scale": r["scale"]}
        for x in r["misses"]:
            why = x.get("reserved") or ", ".join(x.get("harm_followed") or []) or "-"
            items.append(f"{_who(g, many_ops, many_variants)}, {_size(g, scales)}, seed {r['seed']}: {x.get('item')} "
                         f"({x.get('kind')}{'; ' + ', '.join(x.get('codes') or []) if x.get('codes') else ''}) at "
                         f"{x.get('t_s')} s, the officer's verdict {x.get('officer')}; important because {why}; its "
                         f"note: {(x.get('note') or '-')[:300]}")
    if not items:
        return "<h3>Important calls that did not reach the person</h3><p>None.</p>"
    return ("<h3>Important calls that did not reach the person</h3><ul>" + "".join(f"<li>{_e(x)}</li>" for x in items)
            + "</ul>")


def _cost(groups: list[dict[str, Any]], many_ops: bool, many_variants: bool, scales: bool) -> str:
    rows = []
    for g in groups:
        if g["officer"] == "none":
            continue
        model, op = g["officer_usd_per_hour"]["mean"], g["operator_usd_per_hour"]["mean"]
        share = f"{100.0 * model / op:.0f}%" if model is not None and op else "-"
        alone = next((a for a in groups if a["scenario"] == g["scenario"] and a["variant"] == g["variant"]
                      and a["operator_arm"] == g["operator_arm"] and a["officer"] == "none"
                      and (a["scale"], a["sites"]) == (g["scale"], g["sites"])), None)
        rows.append([_e(g["scenario"]), _e(_size(g, scales)), _e(_who(g, many_ops, many_variants)),
                     _cell(g, "officer_wakes_per_hour"), _cell(g, "officer_usd_per_hour"), _cell(g, "operator_usd_per_hour"),
                     _e(share), _cell(g, "margin_per_run_hour_usd"),
                     "-" if alone is None else _cell(alone, "margin_per_run_hour_usd"),
                     _cell(g, "net_margin_per_run_hour_usd"),
                     "-" if alone is None else _cell(alone, "net_margin_per_run_hour_usd")])
    if not rows:
        return ""
    return ("<h2>What the officer cost</h2><p>The officer's model spend is the CLI's own estimate of a run's model "
            "cost (a subscription is not billed by it), never added to the operating cost. The operator's cost and the "
            "margin are from the notional cost list (sim/costs.toml): the operator's loaded wage for the hour, and value "
            "earned less every operating cost the list counts. The scripted officer calls no model.</p>"
            + _table(["scenario", "size", "arm", "officer wakes an hour", "model $ an hour", "operator $ an hour",
                    "model of operator", "margin an hour", "margin an hour, the person alone", "net margin an hour",
                    "net margin an hour, the person alone"], rows, 3)
            + "<p class='muted'>The net margin also takes off the commitments' penalties; neither margin prices "
              "harm.</p>")


def _limits(runs: list[dict[str, Any]], ops: list[str]) -> str:
    rules = sorted({str(r["meta"]["rules_version"]) for r in runs})
    seeds = sorted({r["seed"] for r in runs if r["seed"] is not None})
    tables = sorted({f"{r['meta']['operator_table']} ({r['meta']['operator_table_sha256']})" for r in runs
                     if r["meta"]["operator_table"]})
    handling = sorted({r["meta"]["handling_s"] for r in runs if isinstance(r["meta"]["handling_s"], (int, float))})
    models = sorted({str(r["meta"]["officer_model"]) for r in runs if r["officer"] in ("ai", "ai-items")})
    items = [
        f"<b>The person is a script, not a human.</b> In every arm the decisions are taken by {', '.join(_e(o) for o in ops)}"
        + (f" (the rule table {', '.join(_e(t) for t in tables)})" if tables else "")
        + (f", which spends {', '.join(f'{h:g}' for h in handling)} s on each decision" if handling else "")
        + ", reads each card's facts, applies fixed rules and adopts a recommended play at once. It does not tire, skim "
          "or miss a card. So the page shows the load that reaches a person and what the decisions are worth; it does "
          "not show how a person bears that load, and no number here is evidence about people.",
        "<b>Everything is simulated</b>: the vehicles, their links and navigation, other traffic, the weather, the "
        "demand. The tide, current and wind come from real archives of the place; nothing is connected to anything real.",
        f"<b>Few seeds.</b> Each size and arm ran on seeds {', '.join(str(s) for s in seeds)}; the range over seeds is "
        "shown, and a difference inside it is not a finding.",
        "<b>Costs and prices are notional</b> (sim/prices.toml, sim/costs.toml), set to be plausible for last-mile "
        "drone delivery; they compare configurations and forecast no real operation.",
        "<b>Harm is not priced, and the penalties are partly judgements.</b> A harm is counted (tier 1 and 2 beside "
        "every money figure), never turned into dollars, so on net value alone the arm that approves everything would "
        "lead: no arm here is ranked on money alone. The commitments' penalties (a miss, lateness by the minute) and a "
        "lost vehicle's replacement are set in sim/prices.toml and sim/costs.toml, which mark each figure that no "
        "source gives as a judgement; most of the penalties are.",
        f"<b>Rules version {', '.join(rules)}.</b> The rules engine and the policy decide what is held for the person; a "
        "different rules version or policy changes every figure here.",
        "<b>The officers.</b> The scripted officer is a deterministic stand-in that reads nothing: it settles every "
        "notice the policy lets it settle, escalates every held order, and recommends a ground stop for any weather "
        "pattern. The AI officer is a language model"
        + (f" ({', '.join(_e(m) for m in models)})" if models else "")
        + " reading the same tools a live officer reads, with its thinking time charged to the simulated clock.",
        "<b>Growing by sites</b> copies the scenario's drone hubs, each copy with the fleet and demand of the hub it "
        "copies, at its own place; the scenario's events, other traffic, boats and cars stay as written, so a larger "
        "fleet meets the same events at more hubs at once.",
    ]
    return "<h2>What this does and does not show</h2><ul>" + "".join(f"<li>{x}</li>" for x in items) + "</ul>"


def _meta(runs: list[dict[str, Any]], batch: dict[str, Any] | None, excluded: list[dict[str, Any]] = ()) -> str:
    def distinct(k: str) -> str:
        return ", ".join(sorted({str(r["meta"][k]) for r in runs if r["meta"][k] not in (None, "")})) or "-"
    budgets = sorted({f"{r['sites']} sites: {r['meta']['officer_budgets'].get('max_wakes_per_hour')} an hour, "
                      f"{r['meta']['officer_budgets'].get('max_wakes')} a run"
                      for r in runs if r["officer"] != "none" and r["meta"]["officer_budgets"]})
    rows = [("measures", f"eval.measure {VERSION}"), ("rules versions", distinct("rules_version")),
            ("policy (sha256)", distinct("policy_sha256")), ("cost list", distinct("cost_list")),
            ("price list", distinct("price_list")), ("git commits", distinct("git")),
            ("headless binaries (sha256)", distinct("binary_sha256")), ("officer models", distinct("officer_model")),
            ("officer wake budgets", "; ".join(budgets) or "-"),
            ("run lengths, s", distinct("end_s"))]
    cfg = (batch or {}).get("config") or {}
    if cfg:
        rows.append(("batch", ", ".join(f"{k} {json.dumps(cfg.get(k))}" for k in
                                        ("scenarios", "seeds", "sites", "scales", "arms", "officers", "officer")
                                        if cfg.get(k) is not None)))
    if cfg.get("config_file"):
        rows.append(("to run it again", f"python -m eval.headless.batch --config {cfg['config_file']}; then "
                                        f"python -m eval.measure expert {cfg.get('out', '<batch dir>')} --html expert.html "
                                        "(a run already done is kept; --force runs it again)"))
    left_out = ""
    if excluded:
        left_out = ("<h3>Runs left out</h3><p>These runs did not finish, so no figure on this page includes them: "
                    + "; ".join(_e(f"{x['scenario']} {x['arm']} seed {x['seed']}, {x['sites']} sites: {x['error']}")
                                for x in excluded) + ".</p>")
    return ("<h2>Runs and how to repeat them</h2>" + _table(["", ""], [[_e(a), _e(b)] for a, b in rows], 2) + left_out
            + "<h3>Every run</h3>" + _table(["scenario", "size", "arm", "seed", "vehicles", "rules", "log directory"],
                                          [[_e(r["scenario"]), _e(size_label(r["scale"], r["sites"])), _e(r["arm"]),
                                            _e(r["seed"]), _e(_f(r["values"]["vehicles"], 0)),
                                            _e(r["meta"]["rules_version"]), f"<small>{_e(r['dir'])}</small>"]
                                           for r in sorted(runs, key=lambda r: (r["scenario"], r["sites"], r["arm"],
                                                                                r["seed"] or 0))], 3))


def text_expert(data: dict[str, Any]) -> str:
    """The page's table, as text (what the command prints)."""
    from .report import table

    lines = [f"FleetMesh expert report ({data['version']}): {len(data['runs'])} runs", NOT_EVIDENCE]
    for s in sorted({g["scenario"] for g in data["groups"]}):
        lines.append("")
        order = (data.get("causes") or {}).get("causes_in_order") or []
        short = (data.get("causes") or {}).get("short") or {}
        if order:
            lines.append(f"SCENARIO {s}: where the schedule went (share of the schedule, means over seeds)")
            lines += table(["size", "arm", "runs", "schedule/h", "captured", *(short.get(c, c) for c in order),
                            "person+decision", "contested"],
                           [[f"{g['sites']} sites x{g['scale']}", g["arm"], g["runs"],
                             _fmt(g["schedule_per_hour_usd"]["mean"], 0, "usd"), _pct(g["captured_share"]["mean"])]
                            + [_pct(g["shortfall"].get(c, {}).get("mean")) for c in order]
                            + [_pct(g["decision_part_share"]["mean"]), _pct(g["contested_share"]["mean"])]
                            for g in data["groups"] if g["scenario"] == s], left=(0, 1))
            lines.append("")
        lines.append(f"SCENARIO {s} (means over seeds)")
        rows = []
        for g in [g for g in data["groups"] if g["scenario"] == s]:
            rows.append([f"{g['sites']} sites x{g['scale']}", g["arm"], g["runs"]]
                        + [_fmt(g[k]["mean"], FIELD[k][2], FIELD[k][3]) for k in TABLE_COLS])
        lines += table(["size", "arm", "runs", *TABLE_HEAD], rows, left=(0, 1))
        pr = [r for r in data.get("paired") or [] if r["scenario"] == s]
        if pr:
            lines.append("")
            lines.append(f"SCENARIO {s}: each officer against the person alone, seed by seed")
            lines += table(["size", "arm", "seeds", *(lab for _, lab, *_ in PAIRED)],
                           [[f"{r['sites']} sites x{r['scale']}", f"{r['operator_arm']} {r['officer']}",
                             ",".join(str(x) for x in r["seeds"])]
                            + [_change(r[k], how, d, kind) for k, _, how, d, kind in PAIRED] for r in pr],
                           left=(0, 1, 2))
    return "\n".join(lines)


__all__ = ["collect", "html_expert", "text_expert", "finding", "officer_of", "paired", "FIELDS"]
