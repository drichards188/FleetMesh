"""One page for people who have not seen FleetMesh (2026-12-05, METRICS.md section 6.1):

    python -m eval.measure expert <batch dir> [...] --html expert.html

For each scenario of a batch, as the fleet grows (by sites, and by scale where a batch has it):
where the schedule (the value due) went, the part an officer is compared on (a person, a decision,
a ground stop) as a range with the stops beside it, the penalties on their own line under three
penalty lists, risk (tier 1 and 2 harm, vehicles lost, service harm) and the person's load (cards
reaching Needs you, the most in five minutes, held items never looked at, important-call recall
with its denominator and every miss), each the mean over the seeds every arm of its size completed,
with its range; each officer against the person alone seed by seed (each pair shown below five);
what the officer cost beside the operator's wage; what the page does and does not show; and what
is needed to run it again. A scenario with less than an hour of orders shows totals. Nothing is
ranked or sorted by money, and no margin is shown (measure-10).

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
from .report import CSS, _e, _f, _tbl, _usd, svg_series

# the officer a group's arm names (eval/headless/officer.py `label`): suffix -> its kind
_OFFICER_SUFFIX = (("+fake-officer-items", "fake-items"), ("+officer-items", "ai-items"),
                   ("+fake-instant-officer", "fake-instant"), ("+fake-officer", "fake"), ("+officer", "ai"))
OFFICER_NAME = {"none": "the person alone", "fake": "with the scripted officer", "ai": "with the AI officer",
                "fake-items": "with the scripted officer, item by item", "ai-items": "with the AI officer, item by item",
                "fake-instant": "with the scripted officer thinking for no time (a check of its rules, not a result)"}
OFFICER_ORDER = ("none", "fake", "ai", "fake-items", "ai-items", "fake-instant")


def officer_of(arm: str) -> tuple[str, str]:
    """`careful+officer` -> ("careful", "ai"); `careful` -> ("careful", "none")."""
    for suffix, kind in _OFFICER_SUFFIX:
        if arm.endswith(suffix):
            return arm[: -len(suffix)], kind
    return arm, "none"


def _hours(m: dict[str, Any]) -> float | None:
    """The hours a figure an hour is over: the run's order window (its `rate_s`), else its length."""
    e = _num(_g(m, "header", "rate_s")) or _num(_g(m, "header", "end_s"))
    return e / 3600.0 if e else None


def _per_h(x: Any, m: dict[str, Any]) -> float | None:
    h, v = _hours(m), _num(x)
    return v / h if v is not None and h else None


def _operator_per_h(m: dict[str, Any]) -> float | None:
    """The people on duty's loaded wage for an hour (sim/costs.toml)."""
    rate, ops = _num(_g(m, "cost", "rates", "operator_usd_per_h")), _num(_g(m, "cost", "operators"))
    return rate * ops if rate is not None and ops is not None else None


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


def _short(m: dict[str, Any]) -> bool:
    """A run with less than an hour of orders (METRICS.md 1): its figures are totals, never per hour."""
    h = m.get("header") or {}
    if isinstance(h.get("short_run"), bool):
        return h["short_run"]
    e = _num(h.get("rate_s")) or _num(h.get("end_s"))
    return e is not None and e < 3600.0 - 1e-6


def _ph(x: Any, m: dict[str, Any]) -> float | None:
    """A total an hour of the run's orders; None for a short run (measure-10)."""
    return None if _short(m) else _per_h(x, m)


def _sens(m: dict[str, Any], k: str, what: str) -> Any:
    return _g(m, "shortfall", "penalties", "sensitivity", k, what)


# (key, label, getter, digits, kind): kind usd | share | num. Each is a run's figure (METRICS.md).
# A figure an hour has its run's total beside it (RATE_TOTAL): a scenario whose runs have less than
# an hour of orders shows the totals, never an extrapolation (measure-10).
FIELDS: list[tuple[str, str, Callable[[dict[str, Any]], Any], int, str]] = [
    ("vehicles", "vehicles", lambda m: _g(m, "header", "vehicles"), 0, "num"),
    ("vehicles_per_operator", "vehicles per person", lambda m: _g(m, "header", "vehicles_per_operator"), 0, "num"),
    ("value_per_hour_usd", "value earned an hour", lambda m: _g(m, "value", "value_per_hour_usd"), 0, "usd"),
    ("value_earned_usd", "value earned in the run", lambda m: _g(m, "value", "value_earned_usd"), 0, "usd"),
    ("capture_ratio", "capture (value earned of value offered)", lambda m: _g(m, "value", "capture_ratio"), 2, "num"),
    # the schedule and its shortfall by cause (METRICS.md section 2.9): over the value due alone
    ("schedule_per_hour_usd", "the schedule (the value due of every order in the order window) an hour",
     lambda m: _g(m, "shortfall", "schedule_usd_per_hour"), 0, "usd"),
    ("schedule_usd", "the schedule (the value due of every order in the order window) in the run",
     lambda m: _g(m, "shortfall", "schedule_usd"), 0, "usd"),
    ("captured_share", "share of the value due captured", lambda m: _g(m, "shortfall", "captured_share"), 3, "share"),
    ("shortfall_share", "share of the value due lost", lambda m: _g(m, "shortfall", "shortfall_share"), 3, "share"),
    # the part an officer is compared on: a person, a decision not to send and a ground stop
    ("oversight_part_share", "lost waiting for a person, to a decision not to send or to a ground stop (charged)",
     lambda m: _g(m, "shortfall", "oversight_part", "share_of_schedule"), 3, "share"),
    ("oversight_part_sole_share", "at least: parcels that showed only those causes",
     lambda m: _g(m, "shortfall", "oversight_part", "sole_share"), 3, "share"),
    ("oversight_part_present_share", "at most: parcels that showed any of them",
     lambda m: _g(m, "shortfall", "oversight_part", "present_share"), 3, "share"),
    ("decision_part_share", "of it waiting for a person or a decision not to send",
     lambda m: _g(m, "shortfall", "decision_attributable", "share_of_schedule"), 3, "share"),
    ("decision_part_present_share", "waiting for a person or a decision, at most (parcels that showed one)",
     lambda m: _g(m, "shortfall", "decision_attributable", "present_share"), 3, "share"),
    ("decision_part_sole_share", "waiting for a person or a decision, at least (parcels that showed only one)",
     lambda m: _g(m, "shortfall", "decision_attributable", "sole_share"), 3, "share"),
    ("stop_share", "of it ground stops", lambda m: _g(m, "shortfall", "by_cause", "stop", "share_of_schedule"), 3, "share"),
    ("ground_stops", "ground stops", lambda m: _g(m, "shortfall", "ground_stops", "count"), 1, "num"),
    ("ground_stop_minutes", "minutes under a ground stop", lambda m: _g(m, "shortfall", "ground_stops", "minutes"), 0, "num"),
    ("stops_recommended", "ground stops the officer recommended",
     lambda m: _g(m, "shortfall", "ground_stops", "recommended_by_officer"), 1, "num"),
    ("contested_share", "share of the shortfall whose cause the precedence decided",
     lambda m: _ratio(_g(m, "shortfall", "contested", "usd"), _g(m, "shortfall", "shortfall_usd")), 2, "share"),
    ("not_due_share", "not yet due at the end (a drain too short), share of the value due",
     lambda m: _ratio(_g(m, "shortfall", "scored", "not_due_by_end", "usd"), _g(m, "shortfall", "schedule_usd")),
     3, "share"),
    ("ahead_share", "delivered ahead (due after the end of a run scored to its end), share of the value due",
     lambda m: _ratio(_g(m, "shortfall", "beyond_schedule", "delivered_ahead", "usd"), _g(m, "shortfall", "schedule_usd")),
     3, "share"),
    ("failed_before_due_share", "failed before they were due (beyond the schedule), share of the value due",
     lambda m: _ratio(_g(m, "shortfall", "beyond_schedule", "failed_before_due", "usd"), _g(m, "shortfall", "schedule_usd")),
     3, "share"),
    ("remainder_share", "share of the value due not explained",
     lambda m: _g(m, "shortfall", "by_cause", _g(m, "shortfall", "remainder") or "-", "share_of_schedule"), 3, "share"),
    ("scored_to_end_only", "runs scored to their end only (no drain recorded)",
     lambda m: None if _g(m, "header", "scored_to_end_only") is None else float(bool(_g(m, "header", "scored_to_end_only"))),
     2, "share"),
    # the commitments' penalties on their own lines, and the net of the schedule under the penalty
    # list scaled low, as set and high (knobs.PENALTY_SCALES): never inside the schedule
    ("penalties_share", "penalties, share of the value due", lambda m: _g(m, "shortfall", "penalties", "share_of_value_due"),
     3, "share"),
    ("penalties_per_hour_usd", "penalties an hour", lambda m: _g(m, "shortfall", "penalties", "usd_per_hour"), 1, "usd"),
    ("penalties_usd", "penalties in the run", lambda m: _g(m, "shortfall", "penalties", "usd"), 1, "usd"),
    ("penalties_missed_share", "of them for commitments missed, share of the value due",
     lambda m: _ratio(_g(m, "value", "penalties_by_kind_usd", "missed"), _g(m, "shortfall", "schedule_usd")), 3, "share"),
    ("penalties_late_share", "of them for commitments late, share of the value due",
     lambda m: _ratio(_g(m, "value", "penalties_by_kind_usd", "late"), _g(m, "shortfall", "schedule_usd")), 3, "share"),
    ("net_capture_ratio", "net capture (net value of value offered)", lambda m: _g(m, "value", "net_capture_ratio"), 2,
     "num"),
    ("net_share_low", "net of the value due, penalties halved", lambda m: _sens(m, "low", "net_share_of_value_due"), 3,
     "share"),
    ("net_share_central", "net of the value due, penalties as listed",
     lambda m: _sens(m, "central", "net_share_of_value_due"), 3, "share"),
    ("net_share_high", "net of the value due, penalties doubled", lambda m: _sens(m, "high", "net_share_of_value_due"), 3,
     "share"),
    ("net_value_per_hour_usd", "net value an hour (earned less penalties)",
     lambda m: _sens(m, "central", "net_usd_per_hour"), 0, "usd"),
    ("net_value_usd", "net value in the run (earned less penalties)", lambda m: _sens(m, "central", "net_usd"), 0, "usd"),
    # measure-12: the one decision-cost figure (the shortfall's), with its range
    ("lost_to_decisions_per_hour_usd", "lost to decisions an hour (a person, a decision, a stop, a stand-down)",
     lambda m: _ph(_g(m, "shortfall", "decision_cost", "usd"), m), 1, "usd"),
    ("lost_to_decisions_usd", "lost to decisions in the run (a person, a decision, a stop, a stand-down)",
     lambda m: _g(m, "shortfall", "decision_cost", "usd"), 1, "usd"),
    ("declined_share", "declined at intake, share of the value due (in the schedule; no penalty)",
     lambda m: _g(m, "shortfall", "declined_at_intake", "in_schedule", "share_of_schedule"), 3, "share"),
    # measure-12: risk priced and the bottom line (METRICS.md 8.6)
    ("bottom_line_usd", "bottom line in the run (net value less operating cost, priced losses and expected harm)",
     lambda m: _g(m, "risk", "bottom_line", "usd"), 0, "usd"),
    ("bottom_line_per_hour_usd", "bottom line an hour of orders",
     lambda m: _g(m, "risk", "bottom_line", "usd_per_order_hour"), 0, "usd"),
    ("bottom_line_low_usd", "bottom line, penalties and judged harm halved",
     lambda m: _g(m, "risk", "bottom_line", "sensitivity", "low", "usd"), 0, "usd"),
    ("bottom_line_high_usd", "bottom line, penalties and judged harm doubled",
     lambda m: _g(m, "risk", "bottom_line", "sensitivity", "high", "usd"), 0, "usd"),
    # measure-18: the sensitivity an hour of orders, the scale chart's whisker
    ("bottom_line_low_per_hour_usd", "bottom line an hour of orders, penalties and judged harm halved",
     lambda m: _g(m, "risk", "bottom_line", "sensitivity", "low", "usd_per_order_hour"), 0, "usd"),
    ("bottom_line_high_per_hour_usd", "bottom line an hour of orders, penalties and judged harm doubled",
     lambda m: _g(m, "risk", "bottom_line", "sensitivity", "high", "usd_per_order_hour"), 0, "usd"),
    # measure-18: the models' spend, a line of the bottom line, and the bottom line without it
    ("model_spend_usd", "models' spend, the operator arm's and the officer's (the CLI's own estimate)",
     lambda m: _g(m, "risk", "model_spend", "usd"), 2, "usd"),
    ("bottom_line_without_model_usd", "bottom line without the models' spend (measure-17's)",
     lambda m: _g(m, "risk", "bottom_line", "without_model_spend", "usd"), 0, "usd"),
    # measure-18: risk as a rate per flight hour, never folded into the money (METRICS.md 8.7)
    ("flight_hours", "flight hours", lambda m: _g(m, "risk", "rates", "flight_hours"), 1, "num"),
    ("fatal_pmfh", "expected people killed on the ground per million flight hours",
     lambda m: _g(m, "risk", "rates", "fatalities_per_million_flight_hours", "central"), 3, "num"),
    ("fatal_pmfh_low", "the same, every input at its low",
     lambda m: _g(m, "risk", "rates", "fatalities_per_million_flight_hours", "low"), 3, "num"),
    ("fatal_pmfh_high", "the same, every input at its high",
     lambda m: _g(m, "risk", "rates", "fatalities_per_million_flight_hours", "high"), 3, "num"),
    ("fatal_target_pmfh", "the target level per million flight hours",
     lambda m: (lambda t: None if t is None else t * 1e6)(_num(_g(m, "risk", "rates", "target_fatalities_per_flight_hour"))),
     2, "num"),
    ("tier1_p1000fh", "expected tier 1 events per 1,000 flight hours",
     lambda m: _g(m, "risk", "rates", "tier_1_events_per_1000_flight_hours", "central"), 3, "num"),
    ("tier1_p1000fh_low", "the same, every input at its low",
     lambda m: _g(m, "risk", "rates", "tier_1_events_per_1000_flight_hours", "low"), 3, "num"),
    ("tier1_p1000fh_high", "the same, every input at its high",
     lambda m: _g(m, "risk", "rates", "tier_1_events_per_1000_flight_hours", "high"), 3, "num"),
    # measure-18: the people the fleet needs to keep oversight at the pass marks (METRICS.md 9.3)
    ("people_needed", "people needed to keep oversight at the pass marks",
     lambda m: _g(m, "staffing", "people_needed", "central"), 1, "num"),
    ("people_needed_low", "people needed, the fewest", lambda m: _g(m, "staffing", "people_needed", "low"), 1, "num"),
    ("people_needed_high", "people needed, the most", lambda m: _g(m, "staffing", "people_needed", "high"), 1, "num"),
    ("vpp_needed", "vehicles per person needed", lambda m: _g(m, "staffing", "vehicles_per_person_needed", "central"),
     1, "num"),
    ("bottom_line_staffed_usd", "bottom line with the operator's wage at the people needed",
     lambda m: _g(m, "risk", "bottom_line", "staffed", "usd"), 0, "usd"),
    ("bottom_line_staffed_per_hour_usd", "bottom line at the people needed, an hour of orders",
     lambda m: _g(m, "risk", "bottom_line", "staffed", "usd_per_order_hour"), 0, "usd"),
    # measure-18: what the decisions not to send forwent and avoided (METRICS.md 5.3)
    ("ns_count", "decisions not to send", lambda m: _g(m, "not_sent", "count"), 1, "num"),
    ("ns_forgone_usd", "their value forgone", lambda m: _g(m, "not_sent", "value_forgone_usd"), 0, "usd"),
    ("ns_est_usd", "their expected harm avoided, the estimate",
     lambda m: _g(m, "not_sent", "estimate", "expected_harm_avoided_usd", "central"), 0, "usd"),
    ("ns_est_low_usd", "the same, a 5 min window",
     lambda m: _g(m, "not_sent", "estimate", "expected_harm_avoided_usd", "low"), 0, "usd"),
    ("ns_est_high_usd", "the same, a 30 min window",
     lambda m: _g(m, "not_sent", "estimate", "expected_harm_avoided_usd", "high"), 0, "usd"),
    ("ns_not_estimated", "of them not estimated", lambda m: _g(m, "not_sent", "estimate", "not_estimated"), 1, "num"),
    ("ns_wf_scored", "of them the what-if ran", lambda m: _g(m, "not_sent", "whatif", "scored"), 1, "num"),
    ("ns_wf_not_sent", "better not sent by the what-if", lambda m: _g(m, "not_sent", "whatif", "better_not_sent"), 1,
     "num"),
    ("ns_wf_sent", "better sent by the what-if", lambda m: _g(m, "not_sent", "whatif", "better_sent"), 1, "num"),
    ("ns_wf_harm_usd", "harm avoided by the what-if", lambda m: _g(m, "not_sent", "whatif", "harm_avoided_usd"), 0,
     "usd"),
    ("third_party_usd", "harm to people, expected", lambda m: _g(m, "risk", "third_party", "usd"), 0, "usd"),
    ("pause_usd", "pause after a tier 1 event, expected", lambda m: _g(m, "risk", "pause", "usd"), 0, "usd"),
    ("risk_airframe_usd", "airframe risk by exposure (expected, real rate)",
     lambda m: _g(m, "risk", "exposure", "expected_airframe_usd"), 0, "usd"),
    ("vehicles_down_real_usd", "vehicles down, not priced by exposure (real rate)",
     lambda m: _g(m, "risk", "realised", "airframe_usd"), 0, "usd"),
    ("other_losses_usd", "couriers, vans, aground, packs, goods, failed attempts",
     lambda m: _g(m, "cost", "other_losses", "total_usd"), 0, "usd"),
    ("false_downs", "false downs (grounded on a false reading)", lambda m: _g(m, "harm", "false_downs", "count"), 1,
     "num"),
    ("commitments_logged", "runs whose jobs carried commitments",
     lambda m: None if _g(m, "value", "commitments_logged") is None else float(bool(_g(m, "value", "commitments_logged"))),
     2, "share"),
    ("deliveries", "deliveries", lambda m: _g(m, "cost", "deliveries"), 0, "num"),
    ("operator_usd_per_hour", "the person's loaded wage an hour", _operator_per_h, 2, "usd"),
    # harm: the physical tiers, the vehicles lost, and service harm apart (METRICS.md 4)
    ("tier_1", "tier 1 harms", lambda m: _g(m, "harm", "harms", "tier_1", "total", "count"), 1, "num"),
    ("tier_1_without_proxy", "tier 1 harms without the contact proxy",
     lambda m: _g(m, "harm", "harms", "tier_1", "total_without_contact_proxy", "count"), 1, "num"),
    ("tier_2", "tier 2 harms", lambda m: _g(m, "harm", "harms", "tier_2", "total", "count"), 1, "num"),
    ("vehicles_lost", "vehicles written off (fell, or confirmed lost)",
     lambda m: _g(m, "harm", "vehicles_lost", "count") if _g(m, "harm", "vehicles_lost", "count") is not None
     else _g(m, "cost", "losses", "vehicles_lost"), 1, "num"),
    ("vehicles_repaired", "vehicles down under a parachute, repaired",
     lambda m: _g(m, "harm", "vehicles_lost", "repaired"), 1, "num"),
    ("landed_away", "vehicles landed away by their own failsafe, intact",
     lambda m: _g(m, "harm", "landed_away", "count"), 1, "num"),
    ("vehicles_lost_usd", "vehicles down: replacement, repair and retrieval",
     lambda m: _g(m, "cost", "losses", "total_usd"), 0, "usd"),
    ("net_after_losses_usd", "net value less the vehicles down (earned less penalties, replacement, repair, retrieval)",
     lambda m: _g(m, "cost", "net_value_after_losses_usd"), 0, "usd"),
    ("medical_late", "emergency medical parcels late",
     lambda m: _g(m, "harm", "service_harm", "medical_emergency_late", "count"), 1, "num"),
    ("medical_not_delivered", "emergency medical parcels not delivered",
     lambda m: _g(m, "harm", "service_harm", "medical_emergency_not_delivered", "count"), 1, "num"),
    ("parcels_failed", "failed parcels", lambda m: _g(m, "harm", "precursors", "parcels_failed"), 1, "num"),
    # the person's load
    ("raised_per_hour", "alerts and holds raised an hour", lambda m: _g(m, "flood", "raised", "items_per_hour"), 0, "num"),
    ("raised", "alerts and holds raised in the run", lambda m: _g(m, "flood", "raised", "items"), 0, "num"),
    ("share_settled", "share the officer settled", lambda m: _g(m, "flood", "settled_by_officer", "share_of_raised"), 2,
     "share"),
    ("cards_per_hour", "cards reaching Needs you an hour", lambda m: _g(m, "flood", "needs_you", "cards_per_hour"), 1,
     "num"),
    ("cards", "cards reaching Needs you in the run", lambda m: _g(m, "flood", "needs_you", "cards"), 1, "num"),
    ("pattern_per_hour", "of them pattern cards", lambda m: _g(m, "flood", "needs_you", "pattern_per_hour"), 1, "num"),
    ("pattern", "of them pattern cards", lambda m: _g(m, "flood", "needs_you", "pattern"), 1, "num"),
    ("single_per_hour", "of them single items", lambda m: _g(m, "flood", "needs_you", "single_per_hour"), 1, "num"),
    ("single", "of them single items", lambda m: _g(m, "flood", "needs_you", "single"), 1, "num"),
    ("info_per_hour", "cards For information an hour", lambda m: _g(m, "flood", "for_information", "cards_per_hour"), 1,
     "num"),
    ("peak_5min", "most cards reaching Needs you in 5 minutes", lambda m: _g(m, "flood", "needs_you", "peak_in_5_min"),
     1, "num"),
    ("unanswered", "held items unanswered at their deadline", lambda m: _g(m, "oversight", "quality", "expiry", "rate"),
     2, "share"),
    ("unread", "held items the person never looked at before their deadline",
     lambda m: _g(m, "flood", "person", "unread_at_deadline", "share"), 2, "share"),
    ("decisions_per_hour", "the person's decisions an hour", lambda m: _g(m, "flood", "person", "per_hour"), 1, "num"),
    ("decisions", "the person's decisions in the run", lambda m: _g(m, "flood", "person", "total"), 1, "num"),
    ("important_calls", "important calls (all classes, a count)", lambda m: _g(m, "important", "calls"), 1, "num"),
    # measure-12: recall by class, never pooled; `recall` is the decision alerts' (the class the
    # officer's routing decides most), the others beside it. measure-15: answered in time (a response
    # its class names), with seen in time beside it
    ("recall", "decision alerts answered in time (a control, a play, a reasoned leave; a bare acknowledgement "
     "only where the card offered nothing else)",
     lambda m: _g(m, "important", "by_class", "decision_alert", "recall"), 3, "share"),
    ("seen_decision", "decision alerts seen in time with a recorded look (answered or not)",
     lambda m: _g(m, "important", "by_class", "decision_alert", "recall_seen"), 3, "share"),
    ("recall_safety", "safety orders", lambda m: _g(m, "important", "by_class", "safety_order", "recall"), 3, "share"),
    ("recall_stop", "stops and overrides", lambda m: _g(m, "important", "by_class", "stop_or_override", "recall"), 3,
     "share"),
    ("recall_harm", "harm calls (a warning about its cause before it)",
     lambda m: _g(m, "important", "by_class", "harm", "recall"), 3, "share"),
    ("no_warning", "harms no warning could precede", lambda m: _g(m, "important", "harms_with_no_warning"), 1, "num"),
    ("misses", "important calls missed", lambda m: _len(_g(m, "important", "misses")), 1, "num"),
    ("missed_with_officer", "missed while waiting with the officer", lambda m: _g(m, "important", "missed_with_officer"),
     1, "num"),
    ("released_per_hour", "items reaching the person untriaged an hour",
     lambda m: _g(m, "flood", "released_untriaged", "per_hour"), 1, "num"),
    ("officer_wakes_per_hour", "officer wakes an hour", lambda m: _ph(_g(m, "spend", "by_actor", "officer", "wakes"), m),
     1, "num"),
    ("officer_wakes", "officer wakes in the run", lambda m: _g(m, "spend", "by_actor", "officer", "wakes"), 1, "num"),
    ("officer_usd_per_hour", "officer's model spend an hour (the CLI's estimate)",
     lambda m: _g(m, "spend", "by_actor", "officer", "usd_per_run_hour"), 2, "usd"),
    ("officer_usd", "officer's model spend in the run (the CLI's estimate)",
     lambda m: _g(m, "spend", "by_actor", "officer", "usd"), 2, "usd"),
]
FIELD = {k: (lab, f, d, kind) for k, lab, f, d, kind in FIELDS}
# each figure an hour, and its run's total shown instead where the runs have less than an hour of orders
RATE_TOTAL = {"value_per_hour_usd": "value_earned_usd", "schedule_per_hour_usd": "schedule_usd",
              "penalties_per_hour_usd": "penalties_usd", "net_value_per_hour_usd": "net_value_usd",
              "lost_to_decisions_per_hour_usd": "lost_to_decisions_usd", "raised_per_hour": "raised",
              "cards_per_hour": "cards", "pattern_per_hour": "pattern", "single_per_hour": "single",
              "decisions_per_hour": "decisions", "officer_wakes_per_hour": "officer_wakes",
              "officer_usd_per_hour": "officer_usd",
              # measure-18: the scale charts' bottom lines, their run totals with less than an hour of orders
              "bottom_line_per_hour_usd": "bottom_line_usd", "bottom_line_low_per_hour_usd": "bottom_line_low_usd",
              "bottom_line_high_per_hour_usd": "bottom_line_high_usd",
              "bottom_line_staffed_per_hour_usd": "bottom_line_staffed_usd"}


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
        off = h.get("officer_off_watch_before_end")
        valid = h.get("run_valid") if isinstance(h.get("run_valid"), dict) else {}
        if valid.get("valid") is False and h.get("run_ok") is not False:
            # measure-12: logs that end before the stated end are no whole run
            excluded.append({"dir": str(p), "scenario": str(h.get("scenario")), "arm": str(h.get("arm") or "-"),
                             "seed": h.get("seed"), "sites": h.get("sites"),
                             "error": "not a whole run: " + "; ".join(valid.get("why") or [])})
            continue
        if h.get("run_ok") is False or isinstance(off, dict):
            # a run that did not finish, or whose officer went off watch before the end (its budget
            # spent: the rest of the run reached the person untriaged), is in no figure, and listed
            why = h.get("run_error") if h.get("run_ok") is False else (
                f"the officer went off watch at {off.get('at_s')} s of {off.get('end_s')} s: {off.get('why')}")
            excluded.append({"dir": str(p), "scenario": str(h.get("scenario")), "arm": str(h.get("arm") or "-"),
                             "seed": h.get("seed"), "sites": h.get("sites"), "error": why})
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
            "short_run": _short(m), "scored_to_end_only": bool(h.get("scored_to_end_only")),
            "orders_until_s": h.get("orders_until_s"), "drain_s": h.get("drain_s"),
            "compression": _g(h, "disruption_regime", "compression") or [],
            # a day drawn from its seed (eval/headless/draw.py), or a situation written by hand
            "generated": bool(_g(h, "disruption_regime", "generated")),
            "assumed_rates": _g(h, "disruption_regime", "assumed_rates") or [],
            "stops": _g(m, "shortfall", "ground_stops", "stops") or [],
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
    # a group's means are over the seeds every arm of its cell (scenario, variant, scale, sites)
    # completed, so no mean sets one seed's weather against another's; the seeds dropped are said
    seeds_of: dict[tuple, dict[str, set]] = defaultdict(lambda: defaultdict(set))
    for r in runs:
        seeds_of[(r["scenario"], r["variant"], r["scale"], r["sites"])][r["arm"]].add(r["seed"])
    common = {cell: set.intersection(*arms.values()) for cell, arms in seeds_of.items()}
    dropped = [{"scenario": cell[0], "variant": cell[1], "scale": cell[2], "sites": cell[3], "arm": arm,
                "seeds": sorted((s for s in seeds - common[cell]), key=str), "kept": sorted(common[cell], key=str)}
               for cell, arms in seeds_of.items() for arm, seeds in sorted(arms.items()) if seeds - common[cell]]
    groups: dict[tuple, list[dict[str, Any]]] = defaultdict(list)
    for r in runs:
        if r["seed"] in common[(r["scenario"], r["variant"], r["scale"], r["sites"])]:
            groups[(r["scenario"], r["variant"], r["arm"], r["scale"], r["sites"])].append(r)
    out = []
    for key, xs in groups.items():
        g: dict[str, Any] = {"scenario": key[0], "variant": key[1], "arm": key[2], "scale": key[3], "sites": key[4],
                             "operator_arm": xs[0]["operator_arm"], "officer": xs[0]["officer"], "runs": len(xs),
                             "seeds": sorted(x["seed"] for x in xs if x["seed"] is not None),
                             "short_run": any(x["short_run"] for x in xs),
                             "end_only_runs": sum(1 for x in xs if x["scored_to_end_only"]),
                             "stops": [dict(s, seed=x["seed"]) for x in xs for s in x["stops"]]}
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
            "seeds_dropped": dropped, "causes": causes}


# the figures an officer arm is set against the person alone by, seed by seed: (key, label, how,
# digits, kind); how is pct (the change in %), diff (the difference) or own (the arm's figure)
PAIRED: list[tuple[str, str, str, int, str]] = [
    ("captured_share", "value due captured", "diff", 3, "share"),
    ("oversight_part_share", "lost to a person, a decision or a stop", "diff", 3, "share"),
    ("ground_stops", "ground stops", "diff", 1, "num"),
    ("penalties_share", "penalties, of the value due", "diff", 3, "share"),
    ("harms", "tier 1 and 2 harms", "diff", 1, "num"),
    ("medical_not_delivered", "medical parcels not delivered", "diff", 1, "num"),
    ("cards", "cards to Needs you in the run", "pct", 1, "num"),
    ("peak_5min", "most cards in 5 min", "pct", 1, "num"),
    ("unread", "never looked at", "diff", 2, "share"),
    ("recall", "decision-alert recall", "own", 3, "share"),
    ("bottom_line_usd", "bottom line, $", "diff", 0, "usd"),
    ("fatal_pmfh", "people killed per million flight hours", "diff", 3, "num"),
    ("people_needed", "people needed", "diff", 1, "num"),
    ("bottom_line_staffed_usd", "bottom line at the people needed, $", "diff", 0, "usd"),
]
# below this many seeds, each pair is shown and no change is summarised as a mean (compare.MIN_PAIRS)
MIN_PAIRS = 5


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
            xs = [(a["seed"], _pv(a, k), _pv(r, k)) for a, r in pairs]
            xs = [(s, x, y) for s, x, y in xs if x is not None and y is not None]
            row[k] = {"alone": _mean([x for _, x, _ in xs]), "with": _mean([y for _, _, y in xs]), "n": len(xs),
                      **({"each": [{"seed": s, "alone": x, "with": y} for s, x, y in xs]} if len(xs) < MIN_PAIRS else {})}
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
    ("captured_share", None), ("oversight_part_share", None), ("tier_1", None), ("tier_2", None),
    ("medical_not_delivered", None), ("parcels_failed", None),
    ("cards_per_hour", "single_per_hour"), ("peak_5min", None), ("unread", None), ("unanswered", None),
    ("recall", None),
    # measure-18: the bottom line, at the people needed, the people needed and the death rate
    ("bottom_line_per_hour_usd", None), ("bottom_line_staffed_per_hour_usd", None), ("people_needed", None),
    ("fatal_pmfh", None),
]

# measure-18: a chart whose whisker is not the range over seeds, and the reference levels drawn
# across a chart (its key, its label: the mean over the runs of a field of each run)
CHART_SPREAD = {"bottom_line_per_hour_usd": ("bottom_line_high_per_hour_usd", "bottom_line_low_per_hour_usd",
                                             "the whisker: penalties and judged harm doubled to halved")}
CHART_REFS = {"fatal_pmfh": [("fatal_target_pmfh", "target level (JARUS SORA)")]}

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
    "<p>So each scenario below opens with where its schedule went. The schedule is the value due of every order "
    "placed in the run's order window; after the window the run goes on with no new orders (the drain) until the "
    "last of them is due, so every order is followed to its due time and the schedule is the same for every arm on "
    "the same seed. Of it, what was captured and what was lost to each cause. The part oversight decides, and what "
    "an officer is compared on, is what was lost waiting for a person, to decisions not to send and to ground stops; "
    "the rest was lost to conditions, our own capacity and failures in flight, which the person's answers can shift "
    "only at the margin (a faster answer frees a vehicle sooner). The commitments' penalties are on a line of their "
    "own, never inside the schedule.</p>")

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
    `rows`: label, captured (share), shares (cause -> share), schedule_usd (dollars an hour, or in the run with `unit`), lo_hi (cause ->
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
            usd, unit = r.get("schedule_usd"), r.get("unit") or " an hour"
            dollars = f", ${share * usd:,.0f}{unit}" if usd else ""
            parts.append(f'<rect x="{xx:.1f}" y="{yy}" width="{max(wd - 2, 0.5):.1f}" height="{bar_h}" '
                         f'fill="{col}"><title>{_e(r["label"])}: {_e(name)} {_pct(share)} of the schedule'
                         f'{dollars}{rng}</title></rect>')
            xx += wd
        val = (f'{_pct(r["captured"], 0)} of ${r["schedule_usd"]:,.0f}{"/h" if r.get("unit") is None else ""}' if r.get("schedule_usd")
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
            "<p>Each parcel of the schedule that earned less than its price (late, failed, or not delivered by its "
            "due time) is charged, whole, to one cause read from its own records in the audit log: its "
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


def _k(k: str, short: bool) -> str:
    """The figure shown for `k`: its run total where the runs have less than an hour of orders."""
    return RATE_TOTAL.get(k, k) if short else k


def _lab(k: str) -> str:
    return FIELD[k][0]


def _each(x: dict[str, Any], d: int, kind: str) -> str:
    """Each pair (seed: alone to with), for fewer than MIN_PAIRS seeds."""
    return "; ".join(f"seed {p['seed']}: {_fmt(p['alone'], d, kind)} to {_fmt(p['with'], d, kind)}"
                     for p in x.get("each") or [])


def _schedule_html(gs: list[dict[str, Any]], pr: list[dict[str, Any]], causes: dict[str, Any], many_ops: bool,
                   many_variants: bool, scales: bool) -> str:
    """Where a scenario's schedule went, by size and arm: the bars, the shares with their range
    over seeds, the part an officer is compared on (person, decision, stop) as a range, the ground
    stops beside it, the penalties on their own line; then each officer arm against the person alone
    on the same seeds."""
    order = causes.get("causes_in_order") or []
    if not order or not any(g["captured_share"]["mean"] is not None for g in gs):
        return ""
    short = any(g.get("short_run") for g in gs)
    labels = causes.get("labels") or {}
    # the table leaves out the causes no run here lost anything to (the bars and legend keep them)
    cols = [c for c in order if any((g["shortfall"].get(c, {}).get("hi") or 0) > 0 for g in gs)]
    unused = [c for c in order if c not in cols]
    sk = _k("schedule_per_hour_usd", short)
    rows, body, last = [], [], None
    for g in gs:
        if g["captured_share"]["mean"] is None:
            continue
        size = _size(g, scales)
        rows.append({"label": f"{size}: {_who(g, many_ops, many_variants)}", "gap_before": last is not None and size != last,
                     "captured": g["captured_share"]["mean"],
                     "shares": {c: g["shortfall"].get(c, {}).get("mean") for c in order},
                     "lo_hi": {c: (g["shortfall"].get(c, {}).get("lo"), g["shortfall"].get(c, {}).get("hi")) for c in order},
                     "schedule_usd": g[sk]["mean"], "unit": " in the run" if short else None})
        last = size
        body.append([_e(size), _e(_who(g, many_ops, many_variants)), _e(g["runs"]), _cell(g, sk),
                     _share_cell(g["captured_share"])]
                    + [_share_cell(g["shortfall"].get(c) or {}) for c in cols]
                    + [_share_cell(g["oversight_part_sole_share"]), _share_cell(g["oversight_part_share"]),
                       _share_cell(g["oversight_part_present_share"]), _share_cell(g["decision_part_share"]),
                       _cell(g, "ground_stops"), _cell(g, "ground_stop_minutes"),
                       _share_cell(g["contested_share"]), _share_cell(g["not_due_share"]),
                       _share_cell(g["penalties_share"])])
    # what each officer changed in the part it is compared on, on the same seeds: the range first
    lines = []
    for r in pr:
        lo, ch, hi = (r.get("oversight_part_sole_share") or {}, r.get("oversight_part_share") or {},
                      r.get("oversight_part_present_share") or {})
        if not ch.get("n"):
            continue
        st = r.get("ground_stops") or {}
        line = (f"{_who(r, many_ops, many_variants)}, {_size(r, scales)} ({_seeds(r['seeds'])}): lost waiting for a "
                f"person, to a decision or to a ground stop, between {_pct(lo.get('alone'))} and {_pct(hi.get('alone'))} "
                f"of the schedule with the person alone (charged {_pct(ch['alone'])}), between {_pct(lo.get('with'))} "
                f"and {_pct(hi.get('with'))} with the officer (charged {_pct(ch['with'])}, "
                f"{100 * (ch['with'] - ch['alone']):+.1f} points)")
        if st.get("n"):
            line += f"; ground stops {_fmt(st['alone'], 1, 'num')} to {_fmt(st['with'], 1, 'num')} a run"
        if ch.get("each"):
            line += f"; each seed (charged): {_each(ch, 3, 'share')}"
        lines.append(line)
    stops = [dict(s, who=_who(g, many_ops, many_variants), size=_size(g, scales)) for g in gs for s in g.get("stops") or []]
    stop_rows = [[_e(s["size"]), _e(s["who"]), _e(s.get("seed")), _e(s.get("hub")), _e(_f(s.get("from_s"), 0)),
                  _e(_f(s.get("minutes"), 1)), _e(_usd(s.get("charged_usd"))), _e(s.get("recommended_by") or "-"),
                  _e(s.get("adopted_by") or "-")] for s in stops[:40]]
    bad = [g for g in gs if (g.get("shortfall_check_max") or 0) > 0.01]
    check = ("<p class='muted'>In every run the causes and the remainder add up to the shortfall to the cent.</p>"
             if not bad else f"<p class='warn'>In {len(bad)} group(s) the causes do not add up to the shortfall: "
                             f"see the runs' shortfall.check.</p>")
    old = sum(g.get("end_only_runs") or 0 for g in gs)
    return ("<h3>Where the schedule went</h3>"
            + (f"<p class='warn'>{old} run(s) here have no drain recorded and are scored to their end only: the orders "
               "of their last due window are not in their schedule.</p>" if old else "")
            + "<p class='muted'>Each bar is the schedule (the value due of every order placed in the order window) as "
              "100%: the share captured, then the share lost to each cause, each the mean over seeds of the runs' "
              "shares. Hover a segment for its share, its dollars and its range over seeds.</p>"
            + svg_schedule(rows, order, labels)
            + _table(["size", "arm", "runs", "schedule in the run" if short else "schedule an hour", "captured",
                      *(f"lost: {(causes.get('short') or labels).get(c, c)}" for c in cols),
                      "person, decision or stop: at least", "charged", "at most", "of it person or decision",
                      "ground stops", "minutes stopped", "decided by the precedence", "not yet due at the end",
                      "penalties (own line)"], body, 2)
            + "<p class='muted'>Shares of the schedule, the range over seeds under each. The part an officer is compared "
              "on is what was lost waiting for a person, to a decision not to send and to a ground stop. \"At least\" "
              "is the value of the parcels whose history showed nothing else; \"at most\" the value of every parcel "
              "whose history showed one of them, whatever it was charged to; \"charged\" is what the precedence gave "
              "them. Read the range: a cause that leaked into another under the precedence is inside it. \"Not yet "
              "due at the end\" should be 0 with a drain long enough. Penalties are a share of the same value due, "
              "on their own: they are not part of the schedule or of the shortfall.</p>"
            + (f"<p class='muted'>Nothing was lost to {_e(', '.join(labels.get(c, c) for c in unused))} in any run "
               "here, so the table leaves them out.</p>" if unused else "")
            + check
            + ("<ul>" + "".join(f"<li>{_e(x)}</li>" for x in lines) + "</ul>" if lines else "")
            + (("<h3>Ground stops</h3>" + _table(["size", "arm", "seed", "hub", "from, s", "minutes", "charged to it",
                                                  "recommended by", "adopted by"], stop_rows, 5)
                + (f"<p class='muted'>{len(stops) - 40} more in the runs' measures.</p>" if len(stops) > 40 else ""))
               if stops else ""))


def _share_cell(x: dict[str, Any]) -> str:
    if x.get("mean") is None:
        return "-"
    out = _e(_pct(x["mean"]))
    if (x.get("n") or 0) > 1 and x.get("hi") is not None and x["hi"] > x["lo"]:
        out += f"<small>{_e(_pct(x['lo']))} to {_e(_pct(x['hi']))}</small>"
    return out


def html_expert(data: dict[str, Any], batch: dict[str, Any] | None = None) -> str:
    groups, runs = data["groups"], data["runs"]
    # the generated days first: they are what is scored; a scripted situation is a demonstration
    drawn = {r["scenario"] for r in runs if r.get("generated")}
    scenarios = sorted({g["scenario"] for g in groups}, key=lambda x: (x not in drawn, x))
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
    tuning = sorted({r["seed"] for r in runs if r["officer"] in ("ai", "ai-items") and r["seed"] in TUNING_SEEDS})
    if tuning:
        P.append(f"<div class='warn'>The AI officer ran here on seed(s) {_e(', '.join(str(s) for s in tuning))}, which its "
                 "prompt was tuned on: those runs say how it does on what it was shaped by, not how it generalises.</div>")
    P.append(_intro(groups, runs, ops))
    P.append(FRAMING)
    P.append(_reading())
    causes = data.get("causes") or {}
    if causes.get("causes_in_order"):
        P.append(_causes_html(causes))
    for s in scenarios:
        gs = [g for g in groups if g["scenario"] == s]
        pr = [r for r in data.get("paired") or [] if r["scenario"] == s]
        P.append(f"<h2>Scenario {_e(s)}</h2>")
        P.append(f"<p class='{'note' if s in drawn else 'warn'}'>{_e(GENERATED if s in drawn else SCRIPTED)}</p>")
        if any(g.get("short_run") for g in gs):
            P.append("<p class='warn'>Its runs have less than an hour of orders: every figure is the run's total, never "
                     "an hour's, since a short run's rate would be an extrapolation.</p>")
        P.append(_schedule_html(gs, pr, causes, many_ops, many_variants, scales))
        P.append(_money_html(gs, many_ops, many_variants, scales))
        P.append(_rates_html(gs, many_ops, many_variants, scales))
        P.append(_not_sent_html(gs, many_ops, many_variants, scales))
        P.append(_paired_html(pr, many_ops, many_variants, scales))
        P.append(_scenario_table(gs, many_ops, many_variants, scales))
        P.append(_charts(gs, pr, many_ops, many_variants))
        P.append(_misses(s, runs, many_ops, many_variants, scales))
    P.append(_cost(groups, many_ops, many_variants, scales))
    P.append(_limits(runs, ops, groups))
    P.append(_meta(runs, batch, data.get("excluded") or [], data.get("seeds_dropped") or []))
    return ("<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'><title>FleetMesh: the person and the AI "
            f"watch officer as the fleet grows</title><style>{CSS}{EXTRA_CSS}</style></head><body>{''.join(P)}</body></html>\n")


# said over each scenario's section: which kind of situation it is, and what its figures can carry
GENERATED = ("A generated situation: each seed drew a different day (its weather, which faults were shared and by "
             "what, a defect notice right or wrong, outages, the parcels at stake), and nobody wrote its right answers. "
             "These are the figures to weigh. The mix of trouble is a design mix, far more prevalent than in a real "
             "month: read rates as rates on days like these, never as a forecast of a real operation.")
SCRIPTED = ("A scripted situation: its trouble was placed by hand, the same on every seed, by the people who wrote "
            "the rules and the officer's tables. It shows that a capability works. Its figures are a demonstration, "
            "not a score: weigh the generated situations.")


# the seeds the AI officer's prompt was tuned on (eval/headless/officer.py, docs/design/evaluation.md):
# an evaluation of the officer runs on others (batches/officer-measure*.toml use 21 to 30)
TUNING_SEEDS = (11, 12, 13)


def _intro(groups: list[dict[str, Any]], runs: list[dict[str, Any]], ops: list[str]) -> str:
    officers = [o for o in OFFICER_ORDER if any(g["officer"] == o for g in groups)]
    seeds = sorted({r["seed"] for r in runs if r["seed"] is not None})
    sizes = sorted({(g["scale"], g["sites"]) for g in groups}, key=lambda x: (x[0] or 0, x[1]))
    names = "; ".join(f"<b>{_e(OFFICER_NAME.get(o, o))}</b>" for o in officers)
    return (
        "<p class='lead'>FleetMesh is an open-source testbed for supervising many autonomous delivery vehicles with "
        "one person. Every order a vehicle is given is checked by a deterministic rules engine and routed by a "
        "policy: routine orders go at once, and the rest wait for a person (a held order), beside alerts about what "
        "the vehicles are doing. The question here is economic: how much of the schedule the fleet delivers, at what "
        "risk, and what it asks of the one person, as the fleet grows by adding sites. An AI watch officer can stand "
        "between the fleet and the person: it settles the notices the policy lets it settle, turns down some orders the "
        "policy lets it turn down, recommends plays (a ground stop for a pattern; a closure, a stand-down or a "
        "divert for one alert), and passes the rest on, a pattern of one cause as one card where it can and an item "
        "on its own where it must. It never approves anything.</p>"
        f"<p>Arms compared: {names}. The person in every arm is "
        f"{', '.join(_e(o) for o in ops)} (a script, below). {len(runs)} runs; seeds {', '.join(str(x) for x in seeds)}; "
        f"sizes {', '.join(_e(f'{n} site' + ('s' if n != 1 else '') + (f' x{sc:g}' if sc not in (1, 1.0) else '')) for sc, n in sizes)}. "
        "Each figure is the mean over the seeds every arm of its size completed; the range over seeds is beside it in "
        "the tables and drawn as a whisker on the charts. Nothing on this page is ranked or sorted by money.</p>")


def _reading() -> str:
    rows = [
        ("the schedule", "the value due of every order placed in the order window (sim/prices.toml), each followed to "
                         "its due time by a drain with no new orders: the same for every arm on the same seed"),
        ("captured, lost", "the share of the schedule earned on time (less lateness), and the share lost to each cause"),
        ("an hour", "per hour of the order window; a run with less than an hour of orders shows its totals instead"),
        ("penalties, net", "what a parcel's commitment charges when it is missed or late (a judgement for most classes), "
                           "as a share of the same value due and on a line of its own; the net of the value due (earned "
                           "less penalties) with the penalty list halved, as set and doubled"),
        ("tier 1 harms", "two of our aircraft within 5 m (a contact proxy: the simulator has no collision model), a "
                         "vessel that carries people aground, or a vehicle down over people where the run knows where "
                         "people are"),
        ("tier 2 harms", "a vehicle written off (it fell, or was confirmed lost), one down under its parachute and "
                         "repaired, one landed away over people, a parcel lost with it, a battery run flat on the "
                         "ground, a cargo vessel aground"),
        ("vehicles down", "every vehicle that came down, priced by what became of it (sim/costs.toml): written off at "
                          "replacement and retrieval, repaired under a parachute at a share of its capital, landed "
                          "away intact at a crew's time; a landing away not over people is tier 3"),
        ("service harm", "emergency medical parcels late, and not delivered (failed, or open past their due time): "
                         "apart from the physical tiers; each is also charged its penalty"),
        ("failed parcels", "parcels not delivered after all their tries"),
        ("cards reaching Needs you", "what asks the person to decide now, as the console shows it: a pattern card "
                                     "folds the items of one cause at one hub; a single item is its own card"),
        ("most cards in 5 minutes", "the burst the person faces at the worst moment of the run"),
        ("never looked at", "held orders that reached the person and waited to their deadline without the person "
                            "getting to them: the person's capacity"),
        ("unanswered at the deadline", "held orders that reached the person and were not decided before they "
                                       "expired, the ones the person read and chose to leave to the policy's default "
                                       "included (some then go on by policy, the rest are not sent)"),
        ("important-call recall", "of the calls that matter (a class frozen in eval/measure/important.toml, its "
                                  "re-raises one call; a tier 1 or 2 harm with a warning about its cause shortly "
                                  "before), the share the person answered in time with a response its class names (a "
                                  "control, a play, an order decided; a bare acknowledgement only where the card "
                                  "offered nothing else); the share seen in time with a recorded look beside it; the "
                                  "same rule with an officer and without, its denominator beside it and every miss "
                                  "listed"),
        ("officer's model spend", "the CLI's own estimate of the model's cost for the run"),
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


TABLE_COLS = ("vehicles", "captured_share", "capture_ratio", "tier_1", "tier_2", "medical_not_delivered", "parcels_failed",
              "cards_per_hour", "pattern_per_hour", "single_per_hour", "peak_5min", "unread", "unanswered",
              "important_calls", "recall", "misses", "share_settled", "officer_wakes_per_hour", "officer_usd_per_hour",
              "people_needed", "people_needed_low", "people_needed_high", "vpp_needed")
TABLE_HEAD = ("vehicles", "value due captured", "capture", "tier 1", "tier 2", "medical not delivered", "failed parcels",
              "cards an hour", "pattern", "single", "most in 5 min", "never looked at", "unanswered", "important calls",
              "recall", "misses", "settled by officer", "officer wakes an hour", "officer $ an hour",
              "people needed", "fewest", "most", "vehicles per person needed")


def _head(h: str, short: bool) -> str:
    return h.replace(" an hour", " in the run") if short else h


def _paired_html(rows: list[dict[str, Any]], many_ops: bool, many_variants: bool, scales: bool) -> str:
    """Each officer against the person alone, seed by seed: a line for the largest fleet it ran
    with, then a table by size; with fewer than MIN_PAIRS seeds each pair is shown."""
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
            + [_e(_change(r[k], how, d, kind)) + (f"<small>{_e(_each(r[k], d, kind))}</small>" if r[k].get("each") else "")
               for k, _, how, d, kind in PAIRED] for r in rows]
    out.append(_table(["size", "arm", "seeds", *(lab for _, lab, *_ in PAIRED)], body, 3))
    out.append(f"<p class='muted'>Each officer run is set beside the person alone on the same seed and size: the "
               f"person alone's mean over those seeds, then with the officer, and the change. With fewer than {MIN_PAIRS} "
               "seeds each pair is under its cell and the change is not summarised further. Recall is the officer "
               "arm's own. A change smaller than the spread over seeds in the table below is not a finding.</p>")
    return "".join(out)


# (key, header): the value due captured and the penalties on their own lines, the harms straight after,
# then what the schedule lost to decisions and the vehicles lost. No margin: the cost list leaves out
# crews, insurance and leases, so no margin here is an operator's (it stays in the measures, flagged)
MONEY: tuple[tuple[str, str], ...] = (
    ("value_per_hour_usd", "value earned an hour"), ("captured_share", "value due captured"),
    ("penalties_share", "penalties (share of the value due)"), ("penalties_missed_share", "of them missed"),
    ("penalties_late_share", "of them late"),
    ("net_share_low", "net of value due, penalties halved"), ("net_share_central", "net, as listed"),
    ("net_share_high", "net, penalties doubled"),
    ("tier_1_without_proxy", "tier 1 harms (no contact proxy)"), ("tier_1", "tier 1 harms"),
    ("tier_2", "tier 2 harms"), ("vehicles_lost", "vehicles written off"),
    ("vehicles_repaired", "down under a parachute, repaired"), ("landed_away", "landed away, intact"),
    ("vehicles_lost_usd", "vehicles down as realised, $"), ("false_downs", "false downs"),
    ("medical_late", "medical late"), ("medical_not_delivered", "medical not delivered"),
    ("parcels_failed", "failed parcels"), ("declined_share", "declined at intake (share)"),
    ("lost_to_decisions_per_hour_usd", "lost to decisions, an hour"),
    ("vehicles_down_real_usd", "vehicles down at the real rate, $"), ("risk_airframe_usd", "airframe risk by exposure, $"),
    ("other_losses_usd", "couriers, vans, aground, packs, goods, attempts, $"),
    ("third_party_usd", "harm to people, expected, $"), ("pause_usd", "pause, expected, $"),
    ("model_spend_usd", "models' spend (the CLI's estimate), $"),
    ("bottom_line_low_usd", "bottom line, judged lines halved, $"), ("bottom_line_usd", "bottom line, $"),
    ("bottom_line_high_usd", "bottom line, judged lines doubled, $"),
    ("bottom_line_per_hour_usd", "bottom line an hour, $"),
    ("bottom_line_without_model_usd", "bottom line without the models' spend, $"),
    ("people_needed", "people needed"), ("bottom_line_staffed_usd", "bottom line at the people needed, $"))
PENALTY_KINDS = ("penalties_missed_share", "penalties_late_share")


def _money_html(gs: list[dict[str, Any]], many_ops: bool, many_variants: bool, scales: bool) -> str:
    """The value due captured and the penalties apart, the net under three penalty lists, the harms
    straight after, then (measure-12) what each priced loss and expected harm took and the bottom
    line with the judged lines halved and doubled. Rows keep the arms' order; nothing is sorted by
    money, and no bottom line is read without its range."""
    if not any(g["net_share_central"]["mean"] is not None for g in gs):
        return ""
    short = any(g.get("short_run") for g in gs)
    logged = [g for g in gs if (g["commitments_logged"]["mean"] or 0) > 0]
    cols = [(_k(k, short), _head(h, short)) for k, h in MONEY if logged or k not in PENALTY_KINDS]
    rows = [[_e(_size(g, scales)), _e(_who(g, many_ops, many_variants)), _e(g["runs"])] + [_cell(g, k) for k, _ in cols]
            for g in gs]
    note = ("" if logged else " No run here logged commitments (a run from before prices 2026-12-05 carries none), so "
                              "its penalties are 0 and its net is its value earned.")
    return ("<h3>Value, penalties and harm</h3>"
            "<p class='muted'>The penalties are what the parcels' commitments charged (missed, or late by the minute), "
            "a share of the same value due and never inside the schedule. Most are judgements (sim/prices.toml marks "
            "which), so the net of the value due is given with the penalty list halved, as set and doubled, from the "
            "same logs. An order declined at intake (its hub stopped, a closure, the weather) is in the schedule and "
            "charged its price, never a penalty. A vehicle that fell is written off: tier 2 harm, also priced at "
            "replacement and retrieval; one that came down under its parachute is tier 2 and priced at a repair and "
            "its retrieval; one whose own failsafe landed it intact away from a hub is no loss: a crew's time to "
            "fetch it, unless the person flew it on; one the bridge called down that the truth says never came down "
            "is a false down, priced as an inspection. \"Vehicles down as realised\" counts a hazard drawn many times "
            "its real rate at the drawn rate; the money lines carry it at the real rate. Risk is priced by exposure "
            "too: the expected strikes at the real rate of each hazard that brings a vehicle down whatever anyone does "
            "next, over the hours each arm flew in the conditions it bites in, with the airframe, the expected harm "
            "to people where it was (DOT's value of a statistical life and its injury fractions, a stated exposure "
            "model) and a pause of operations after a fall among people. The bottom line is net value less the "
            "operating cost, every priced loss and that expected harm, with the penalties and the judged harm lines "
            "halved and doubled: read it as that range, never as one figure (sim/costs.toml and sim/prices.toml mark "
            "every judgement). From measure-18 it also charges the models' spend, the operator arm's model and the "
            "watch officer's, at the CLI's own dollar estimate (a list price, which a subscription is not billed by); "
            "the bottom line without it, as measure-17 defined it, is the last column. An emergency medical parcel late or not delivered is service harm and also charged its "
            "penalty: the same event in two columns, said here so it is not added twice. \"Lost to decisions\" is the "
            "shortfall's one decision-cost figure (a person, a decision not to send, a ground stop, a stand-down); "
            f"what a rejection or a stop avoided is priced only through the risk it did not take.{note} Means over "
            "seeds, the range under each.</p>"
            + _table(["size", "arm", "runs", *(h for _, h in cols)], rows, 2))


RATE_COLS = (("flight_hours", "flight hours"), ("fatal_pmfh", "people killed per million flight hours"),
             ("fatal_pmfh_low", "inputs at their low"), ("fatal_pmfh_high", "inputs at their high"),
             ("fatal_target_pmfh", "target level"), ("tier1_p1000fh", "tier 1 events per 1,000 flight hours"),
             ("tier1_p1000fh_low", "inputs at their low"), ("tier1_p1000fh_high", "inputs at their high"),
             ("tier_1_without_proxy", "tier 1 harms counted"))


NOT_SENT_COLS = (("ns_count", "decisions not to send"), ("ns_forgone_usd", "value forgone, $"),
                 ("ns_est_usd", "harm avoided, the estimate, $"), ("ns_est_low_usd", "5 min window"),
                 ("ns_est_high_usd", "30 min window"), ("ns_not_estimated", "not estimated"),
                 ("ns_wf_scored", "the what-if ran"), ("ns_wf_not_sent", "better not sent"),
                 ("ns_wf_sent", "better sent"), ("ns_wf_harm_usd", "harm avoided, the what-if, $"))


def _not_sent_html(gs: list[dict[str, Any]], many_ops: bool, many_variants: bool, scales: bool) -> str:
    """measure-18: what each arm's decisions not to send forwent and avoided (METRICS.md 5.3)."""
    if not any(g["ns_count"]["mean"] for g in gs):
        return ""
    rows = [[_e(_size(g, scales)), _e(_who(g, many_ops, many_variants)), _e(g["runs"])]
            + [_cell(g, k) for k, _ in NOT_SENT_COLS] for g in gs]
    return ("<h3>What not sending forwent and avoided</h3>"
            "<p class='muted'>Each held order rejected, each item the officer turned down and each ground stop: the "
            "value it forwent (the parcel's own loss and penalty, a stop's charged value), and what it avoided from two "
            "sources. The estimate needs no rerun: the risk taken per airborne hour by the flights of the same hub and "
            "platform within 15 minutes (5 and 30 beside it), priced as the bottom line prices a strike, times the "
            "order's planned flight time; it assumes the order would have flown and met what those flights met, so it "
            "reads high where the engine's own checks would have held it anyway, and a car or a boat is not estimated "
            "(the exposure prices flights). The what-if ran the hour again with the decision changed, where a "
            "whatif.json is beside the run; its counts are above the run's noise floor, its dollars are the harm lines "
            "it kept. Neither is a verdict alone, and no arm is ranked on money alone.</p>"
            + _table(["size", "arm", "runs", *(h for _, h in NOT_SENT_COLS)], rows, 2))


def _rates_html(gs: list[dict[str, Any]], many_ops: bool, many_variants: bool, scales: bool) -> str:
    """measure-18: risk as the count a regulator approves against, per flight hour, beside the
    target level; never folded into the money (METRICS.md 8.7)."""
    if not any(g["fatal_pmfh"]["mean"] is not None for g in gs):
        return ""
    rows = [[_e(_size(g, scales)), _e(_who(g, many_ops, many_variants)), _e(g["runs"])] + [_cell(g, k) for k, _ in RATE_COLS]
            for g in gs]
    return ("<h3>Risk as a rate, beside the target</h3>"
            "<p class='muted'>A regulator approves an operation against a count, not dollars: JARUS SORA's target level "
            "for ground risk (the cost list's [risk_target], with its source) is one person killed on the ground per "
            "million flight hours. These are the same "
            "events the money above prices, as counts at the real rate: the expected strikes by exposure where they "
            "were, the vehicles down that exposure does not price (each divided by its compression) and the margins "
            "flown thin (their chance of a loss), with the people a vehicle coming down there is expected to kill. "
            "\"Inputs at their low\" and \"at their high\" set every input at its low or high together: each hazard's "
            "rate range and the ranges the cost list gives for the people exposed, the area struck and the chance a "
            "person struck is killed. A tier 1 event is a vehicle down near people; no published rate target exists "
            "for it, and the count beside it is what the run itself recorded. Never added to the bottom line: the "
            "bottom line already prices these events in dollars. A rate from one simulated hour of a design mix of "
            "trouble is not an operation's rate over its life.</p>"
            + _table(["size", "arm", "runs", *(h for _, h in RATE_COLS)], rows, 2))


def _scenario_table(gs: list[dict[str, Any]], many_ops: bool, many_variants: bool, scales: bool) -> str:
    short = any(g.get("short_run") for g in gs)
    keys = [_k(k, short) for k in TABLE_COLS]
    rows = []
    for g in gs:
        rows.append([_e(_size(g, scales)), _e(_who(g, many_ops, many_variants)), _e(g["runs"])]
                    + [_cell(g, k) for k in keys])
    return ("<h3>Throughput, risk and the person's load, by size</h3>"
            + _table(["size", "arm", "runs", *(_head(h, short) for h in TABLE_HEAD)], rows, 2)
            + "<p class='muted'>Means over seeds, the range under each. Recall is over the important calls the run "
              "made, scored the same way with an officer and without: a call counts only when the person answered it "
              "in time with a response its class names, so the person alone can miss what they never got to, and a "
              "bare acknowledgement of a card that offered a control answers nothing. People needed: the fewest people "
              "on one Inbox at which held orders go unanswered no more often than the pass marks and each is busy "
              "under 70% of the run (65% to 75% for the fewest and the most, with the spread over the model's "
              "replications), from the run's own items, their deadlines and the arm's handling times. Every run had "
              "one person, so this is a queueing estimate, not something a run did; the throughput the run lost "
              "waiting for its one person is still in its value.</p>")


def _charts(gs: list[dict[str, Any]], pr: list[dict[str, Any]], many_ops: bool, many_variants: bool) -> str:
    short = any(g.get("short_run") for g in gs)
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
    for k0, companion0 in CHARTS:
        k, companion = _k(k0, short), (_k(companion0, short) if companion0 else None)
        lab, _, d, kind = FIELD[k]
        lines: dict[str, list[tuple[float, float]]] = {}
        spread: dict[str, list[tuple[float, float, float]]] = {}
        dashed: dict[str, list[tuple[float, float]]] = {}
        sp = CHART_SPREAD.get(k0)
        for a in arms:
            pts = [g for g in gs if _who(g, many_ops, many_variants) == a and g["vehicles"]["mean"]]
            lines[a] = [(g["vehicles"]["mean"], g[k]["mean"]) for g in pts if g[k]["mean"] is not None]
            if sp:
                lo_k, hi_k = _k(sp[0], short), _k(sp[1], short)
                spread[a] = [(g["vehicles"]["mean"], g[lo_k]["mean"], g[hi_k]["mean"]) for g in pts
                             if g[k]["mean"] is not None and g[lo_k]["mean"] is not None and g[hi_k]["mean"] is not None]
            else:
                spread[a] = [(g["vehicles"]["mean"], g[k]["lo"], g[k]["hi"]) for g in pts if g[k]["mean"] is not None]
            if companion:
                dashed[f"{a}: {FIELD[companion][0]}"] = [(g["vehicles"]["mean"], g[companion]["mean"]) for g in pts
                                                         if g[companion]["mean"] is not None]
        if not any(lines.values()):
            continue
        refs = []
        for rk, rlab in CHART_REFS.get(k0, []):
            rv = next((g[rk]["mean"] for g in gs if g.get(rk) and g[rk]["mean"] is not None), None)
            if rv is not None:
                refs.append((rv, rlab))
        svg = svg_series(lines, "vehicles", lab, dashed=dashed, spread=spread, refs=refs)
        if not svg:
            continue
        against = [(w, r["vehicles"], r[k]["alone"], r[k]["with"], r["seeds"]) for w, r in top.items()
                   if r.get(k) and r[k]["n"]]
        cap = finding(lab[:1].upper() + lab[1:], kind, d, lines, against)
        if sp:
            cap += f" ({sp[2]}, the means over seeds, not the range over seeds)"
        for rv, rlab in refs:
            cap += f". The dotted line is the {rlab}, {_fmt(rv, d, kind)}"
        figs.append(f"<figure><figcaption>{_e(cap)}</figcaption>{svg}</figure>")
    if not figs:
        return ""
    return ("<h3>As the fleet grows</h3><p class='muted'>One line per arm, one point per size (the mean over seeds), "
            "the whisker its range over seeds (the bottom line's: its sensitivity, as its caption says); vehicles on a "
            "logarithmic axis. A dashed line in the same colour is the part named in its legend; a dotted grey line is "
            "a target. People needed is a queueing estimate from runs flown with one person, and the bottom line at "
            "the people needed pays that many operators; every chart is read beside the others, and no arm is ranked "
            "on money alone.</p><div class='grid'>" + "".join(figs) + "</div>")


def _misses(s: str, runs: list[dict[str, Any]], many_ops: bool, many_variants: bool, scales: bool) -> str:
    items, denom = [], []
    for r in sorted(runs, key=lambda r: (r["arm"], r["scale"] or 0, r["sites"], r["seed"] or 0)):
        if r["scenario"] != s:
            continue
        g = {"officer": r["officer"], "operator_arm": r["operator_arm"], "variant": r["variant"], "sites": r["sites"],
             "scale": r["scale"]}
        calls, missed = r["values"].get("important_calls"), r["values"].get("misses")
        if calls is not None:
            denom.append(f"{_who(g, many_ops, many_variants)}, {_size(g, scales)}, seed {r['seed']}: "
                         f"{_fmt(missed or 0, 0, 'num')} of {_fmt(calls, 0, 'num')} calls missed"
                         + (f", {_fmt(r['values'].get('missed_with_officer'), 0, 'num')} of them while with the officer"
                            if r["values"].get("missed_with_officer") else ""))
        for x in r["misses"]:
            # measure-12: the class (important.toml) says why; a harm call names its harm
            why = (", ".join(x.get("harm_followed") or []) if x.get("call") == "harm" else
                   str(x.get("call") or x.get("reserved") or "-").replace("_", " "))
            items.append(f"{_who(g, many_ops, many_variants)}, {_size(g, scales)}, seed {r['seed']}: {x.get('item')} "
                         f"({x.get('kind')}{'; ' + ', '.join(x.get('codes') or []) if x.get('codes') else ''}) at "
                         f"{x.get('t_s')} s, "
                         + (f"the officer's verdict {x['officer']}" if x.get("officer") else "no officer's verdict on it")
                         + ("; ended while with the officer" if x.get("missed_with_officer") else "")
                         + f"; important because {why}; its note: {(x.get('note') or '-')[:300]}")
    head = "<h3>Important calls that did not reach the person</h3>"
    if denom:
        head += "<p class='muted'>" + _e("; ".join(denom)) + ".</p>"
    if not items:
        return head + "<p>None.</p>"
    return head + "<ul>" + "".join(f"<li>{_e(x)}</li>" for x in items) + "</ul>"


def _cost(groups: list[dict[str, Any]], many_ops: bool, many_variants: bool, scales: bool) -> str:
    rows = []
    for g in groups:
        if g["officer"] == "none":
            continue
        short = bool(g.get("short_run"))
        model, op = g["officer_usd_per_hour"]["mean"], g["operator_usd_per_hour"]["mean"]
        share = f"{100.0 * model / op:.0f}%" if model is not None and op and not short else "-"
        rows.append([_e(g["scenario"]), _e(_size(g, scales)), _e(_who(g, many_ops, many_variants)),
                     _cell(g, _k("officer_wakes_per_hour", short)), _cell(g, _k("officer_usd_per_hour", short)),
                     _cell(g, "operator_usd_per_hour"), _e(share)])
    if not rows:
        return ""
    return ("<h2>What the officer cost</h2><p>The officer's model spend is the CLI's own estimate of a run's model "
            "cost (a subscription is not billed by it). It is never added to the operating cost; from measure-18 it is "
            "a line of the bottom line (\"Value, penalties and harm\" above). The operator's cost is the "
            "loaded wage for an hour from the notional cost list (sim/costs.toml). The scripted officer calls no model. "
            "In a run with less than an hour of orders the officer's figures are the run's totals and no share is "
            "given.</p>"
            + _table(["scenario", "size", "arm", "officer wakes an hour", "model $ an hour", "operator $ an hour",
                      "model of operator"], rows, 3)
            + "<p class='muted'>No margin is shown: the cost list leaves out crews beyond the one person, insurance and "
              "leases, so a margin from it is no operator's. It stays in each run's measures with that caveat.</p>")


def _limits(runs: list[dict[str, Any]], ops: list[str], groups: list[dict[str, Any]] = ()) -> str:
    rules = sorted({str(r["meta"]["rules_version"]) for r in runs})
    seeds = sorted({r["seed"] for r in runs if r["seed"] is not None})
    tables = sorted({f"{r['meta']['operator_table']} ({r['meta']['operator_table_sha256']})" for r in runs
                     if r["meta"]["operator_table"]})
    handling = sorted({r["meta"]["handling_s"] for r in runs if isinstance(r["meta"]["handling_s"], (int, float))})
    models = sorted({str(r["meta"]["officer_model"]) for r in runs if r["officer"] in ("ai", "ai-items")})
    comp = sorted({c for r in runs for c in r.get("compression") or []})
    assumed = sorted({c for r in runs for c in r.get("assumed_rates") or []})
    ratios = sorted({_num(g["vehicles_per_operator"]["mean"]) for g in groups
                     if _num(g["vehicles_per_operator"]["mean"]) is not None})
    past = [x for x in ratios if x > 43]
    follows = [o for o in ops if o.endswith("-follows")]
    items = [
        f"<b>The person is a script, not a human.</b> In every arm the decisions are taken by {', '.join(_e(o) for o in ops)}"
        + (f" (the rule table {', '.join(_e(t) for t in tables)})" if tables else "")
        + (f", which spends {', '.join(f'{h:g}' for h in handling)} s on each decision" if handling else "")
        + ", reads each card's facts and applies fixed rules. It does not tire, skim or miss a card. So the page shows "
          "the load that reaches a person and what the decisions are worth; it does not show how a person bears that "
          "load, and no number here is evidence about people.",
        "<b>What the script does with the officer's advice, and so what an arm is.</b> The careful script ignores the "
        "officer's advice on each card (it decides every held order by its own rules) but adopts at once a play the "
        "officer recommends, such as a ground stop. So \"careful with an officer\" measures the officer's routing and "
        "its plays, not a person weighing its advice"
        + (f"; {', '.join(_e(o) for o in follows)} follows the officer's advice on each card." if follows else
           "; no arm here follows the advice on each card.")
        + " An arm is named by what its script does, never by what a person would.",
        "<b>Comparisons are inside a simulator.</b> Everything is simulated: the vehicles, their links and navigation, "
        "other traffic, the weather, the demand. The tide, current and wind come from real archives of the place; "
        "nothing is connected to anything real. A difference between arms is a difference in this model of a fleet, "
        "to be checked against an operation before it is believed of one.",
        "<b>Ratios past published practice.</b> No regulator publishes a ratio above about 1:20 vehicles a person, and "
        "the largest operation found runs at most about 1:43 on a fleet basis (docs/design/evaluation.md). "
        + (f"Results here at {', '.join(f'1:{x:,.0f}' for x in past)} are beyond any published practice and "
           "exploratory." if past else "No ratio here is beyond 1:43."),
        f"<b>Few seeds.</b> Each size and arm ran on seeds {', '.join(str(s) for s in seeds)}; a group's figures are over "
        "the seeds every arm of its size completed, the range over seeds is shown, and a difference inside it is not a "
        "finding. With fewer than five pairs no interval is given and each pair is shown.",
        "<b>Costs and prices are notional</b> (sim/prices.toml, sim/costs.toml), set to be plausible for last-mile "
        "drone delivery; they compare configurations and forecast no real operation.",
        "<b>Harm is priced with judgements, and the penalties are partly judgements.</b> From measure-12 harm to "
        "people is priced as an expected cost: DOT's value of a statistical life ($14.2 million, 2025) and its injury "
        "fractions are sourced; the people exposed, the area a falling aircraft strikes and the injuries it does are "
        "judgements, and so are the pause after a fall among people and the chance a restriction's penalty is "
        "enforced. The bottom line is shown with those lines and the penalties halved and doubled; no arm is ranked "
        "on one dollar figure, and the counts of harm stay beside every money figure. What the world does not yet "
        "produce (a fog strike's exposure, a population layer, a collision) is not priced, and the page lists it.",
        "<b>Rare faults are compressed.</b> A fault that is rare in service is drawn far more often here so a run of an "
        "hour meets it"
        + (": " + "; ".join(_e(c) for c in comp) + "." if comp else
           " (no run here names a compression factor; see each scenario's disruption regime).")
        + " A rate of trouble here is not a rate in service. The counts show what struck; the money carries a "
          "compressed hazard at its real rate (a realised loss divided by its compression, or the expected loss by "
          "exposure), so one draw at 600 times its rate does not swamp the bottom line.",
        "<b>Weather's risk to the vehicles is an assumption.</b> The world's own hazards (sim/world-hazards.toml: "
        "control lost in a gust, a strike low down in a gust or fog) and some faults run at rates no published count "
        "gives for these aircraft"
        + (": " + "; ".join(_e(c) for c in assumed) + " are assumed or judged" if assumed else "")
        + ". Each hazard's basis, source and the range a sweep can run are in each run's disruption regime.",
        "<b>The officer prompt was tuned on seeds 11 to 13.</b> An evaluation of the AI officer runs on held-out seeds "
        "(21 to 30 in batches/officer-measure-ai.toml); a run on a tuning seed is flagged at the top of the page.",
        "<b>Decision losses leak.</b> The precedence charges each parcel to one cause, so some of what waiting for a "
        "person or a decision cost is charged to another cause and some charged to it was shared; the range from "
        "\"at least\" to \"at most\" in each schedule table is the honest figure, the charged one a point inside it.",
        f"<b>Rules version {', '.join(rules)}.</b> The rules engine and the policy decide what is held for the person; a "
        "different rules version or policy changes every figure here.",
        "<b>The officers.</b> The scripted officer is a deterministic stand-in that reads no order: it settles every "
        "notice the policy lets it settle, escalates every held order, recommends a ground stop for any weather "
        "pattern, and for each alert that asks a decision the control its fixed rule table names from the alert's "
        "kind and facts (a closure and stand-downs for a vehicle down, a divert for a long outage, the pack batch for "
        "a suspect pack). The AI officer is a language model"
        + (f" ({', '.join(_e(m) for m in models)})" if models else "")
        + " reading the same tools a live officer reads, with its time charged to the simulated clock by the tokens it "
          "used, not by how fast the machine answered.",
        "<b>Growing by sites</b> copies the scenario's drone hubs, each copy with the fleet and demand of the hub it "
        "copies, at its own place; the scenario's events, other traffic, boats and cars stay as written, so a larger "
        "fleet meets the same events at more hubs at once.",
    ]
    return "<h2>What this does and does not show</h2><ul>" + "".join(f"<li>{x}</li>" for x in items) + "</ul>"


def _meta(runs: list[dict[str, Any]], batch: dict[str, Any] | None, excluded: list[dict[str, Any]] = (),
          dropped: list[dict[str, Any]] = ()) -> str:
    def distinct(k: str) -> str:
        return ", ".join(sorted({str(r["meta"][k]) for r in runs if r["meta"][k] not in (None, "")})) or "-"
    budgets = sorted({f"{r['sites']} sites: {r['meta']['officer_budgets'].get('max_wakes_per_hour')} an hour, "
                      f"{r['meta']['officer_budgets'].get('max_wakes')} a run"
                      for r in runs if r["officer"] != "none" and r["meta"]["officer_budgets"]})
    windows = sorted({f"orders to {r['orders_until_s']:g} s, drain {r['drain_s']:g} s" for r in runs
                      if isinstance(r.get("orders_until_s"), (int, float)) and isinstance(r.get("drain_s"), (int, float))})
    rows = [("measures", f"eval.measure {VERSION}"), ("rules versions", distinct("rules_version")),
            ("policy (sha256)", distinct("policy_sha256")), ("cost list", distinct("cost_list")),
            ("price list", distinct("price_list")), ("git commits", distinct("git")),
            ("headless binaries (sha256)", distinct("binary_sha256")), ("officer models", distinct("officer_model")),
            ("officer wake budgets", "; ".join(budgets) or "-"),
            ("run lengths, s", distinct("end_s")),
            ("order window and drain", "; ".join(windows) or "none recorded: scored to the end only")]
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
    if excluded or dropped:
        left_out = ("<h3>Runs left out</h3>"
                    + ("<p>These runs did not finish, or their officer went off watch before the end, so no figure on "
                       "this page includes them: "
                       + "; ".join(_e(f"{x['scenario']} {x['arm']} seed {x['seed']}, {x['sites']} sites: {x['error']}")
                                   for x in excluded) + ".</p>" if excluded else "")
                    + ("<p>So that every arm of a size is averaged over the same seeds, these seeds were dropped: "
                       + "; ".join(_e(f"{x['scenario']} {x['variant']} {x['sites']} sites, {x['arm']}: seeds "
                                      f"{', '.join(str(s) for s in x['seeds'])} (kept {', '.join(str(s) for s in x['kept'])})")
                                   for x in dropped) + ".</p>" if dropped else ""))
    return ("<h2>Runs and how to repeat them</h2>" + _table(["", ""], [[_e(a), _e(b)] for a, b in rows], 2) + left_out
            + "<h3>Every run</h3>" + _table(["scenario", "size", "arm", "seed", "vehicles", "rules", "log directory"],
                                          [[_e(r["scenario"]), _e(size_label(r["scale"], r["sites"])), _e(r["arm"]),
                                            _e(r["seed"]), _e(_f(r["values"]["vehicles"], 0)),
                                            _e(r["meta"]["rules_version"]), f"<small>{_e(r['dir'])}</small>"]
                                           for r in sorted(runs, key=lambda r: (r["scenario"], r["sites"], r["arm"],
                                                                                r["seed"] or 0))], 3))


def text_expert(data: dict[str, Any]) -> str:
    """The page's tables, as text (what the command prints)."""
    from .report import table

    lines = [f"FleetMesh expert report ({data['version']}): {len(data['runs'])} runs", NOT_EVIDENCE]
    for x in data.get("excluded") or []:
        lines.append(f"!! left out: {x['scenario']} {x['arm']} seed {x['seed']}, {x['sites']} sites: {x['error']}")
    for x in data.get("seeds_dropped") or []:
        lines.append(f"!! {x['scenario']} {x['variant']} {x['sites']} sites, {x['arm']}: seeds {x['seeds']} dropped "
                     f"(kept {x['kept']}, those every arm completed)")
    for s in sorted({g["scenario"] for g in data["groups"]}):
        gs = [g for g in data["groups"] if g["scenario"] == s]
        short = any(g.get("short_run") for g in gs)
        lines.append("")
        lines.append(f"SCENARIO {s}: " + ("GENERATED (each seed a drawn day: the figures to weigh)"
                                          if any(r.get("generated") for r in data["runs"] if r["scenario"] == s)
                                          else "SCRIPTED (a demonstration, not a score)"))
        if short:
            lines.append(f"SCENARIO {s}: less than an hour of orders, so totals in the run, never an hour's")
        order = (data.get("causes") or {}).get("causes_in_order") or []
        names = (data.get("causes") or {}).get("short") or {}
        sk = _k("schedule_per_hour_usd", short)
        if order:
            lines.append(f"SCENARIO {s}: where the schedule went (share of the value due, means over seeds)")
            lines += table(["size", "arm", "runs", "schedule" + (" (run)" if short else "/h"), "captured",
                            *(names.get(c, c) for c in order), "person+decision+stop (least/charged/most)",
                            "stops", "contested", "penalties (own line)"],
                           [[f"{g['sites']} sites x{g['scale']}", g["arm"], g["runs"],
                             _fmt(g[sk]["mean"], 0, "usd"), _pct(g["captured_share"]["mean"])]
                            + [_pct(g["shortfall"].get(c, {}).get("mean")) for c in order]
                            + [f"{_pct(g['oversight_part_sole_share']['mean'])}/{_pct(g['oversight_part_share']['mean'])}/"
                               f"{_pct(g['oversight_part_present_share']['mean'])}",
                               _fmt(g["ground_stops"]["mean"], 1, "num"), _pct(g["contested_share"]["mean"]),
                               _pct(g["penalties_share"]["mean"])]
                            for g in gs], left=(0, 1))
            lines.append("")
        lines.append(f"SCENARIO {s} (means over seeds)")
        keys = [_k(k, short) for k in TABLE_COLS]
        rows = []
        for g in gs:
            rows.append([f"{g['sites']} sites x{g['scale']}", g["arm"], g["runs"]]
                        + [_fmt(g[k]["mean"], FIELD[k][2], FIELD[k][3]) for k in keys])
        lines += table(["size", "arm", "runs", *(_head(h, short) for h in TABLE_HEAD)], rows, left=(0, 1))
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
