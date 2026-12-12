"""compare(run_dirs, baseline): runs grouped by (variant, arm), paired with the baseline group by
(scenario, seed, scale, sites), each headline measure's paired difference with a seeded bootstrap
95% interval and the unpaired means; never pooled across scenarios (METRICS.md section 6). A run
from before there were sites has 1."""

from __future__ import annotations

import hashlib
import json
import os
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

from . import VERSION
from .core import NOT_EVIDENCE, cache_key, compute
from .shortfall import rows as shortfall_rows
from .value import CAUSE_LABEL as VALUE_CAUSE_LABEL, CAUSES as VALUE_CAUSES
from .knobs import PENALTY_SCALES
from .stats import bootstrap_mean_ci, mean
from .byrate import judged_by_rate

BOOTSTRAP_SEED = 1
BOOTSTRAP_N = 2000
# the fewest pairs a bootstrap interval is given for (measure-10): below it, each pair is shown
MIN_PAIRS = 5


def _g(d: Any, *path: str) -> Any:
    for p in path:
        if not isinstance(d, dict):
            return None
        d = d.get(p)
    return d


def _num(x: Any) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


# the important-call classes (eval/measure/important.toml), each its own row (measure-12)
CALL_CLASS_LABELS = (("decision_alert", "decision alerts"), ("safety_order", "safety orders"),
                     ("stop_or_override", "stops and overrides"), ("harm", "harm calls"))

# the headline measures: (key, label, how to read it from a run's measures, higher is better?).
# "an hour of orders" is said wherever that is what a figure compares (measure-10: a drained run's
# figures are over its order window, the drain finishing the window's orders; a run before the
# drain, over its length), so a silent baseline (nobody on duty, every per-operator-hour figure
# null) lines up with the arms. A run with less than an hour of orders has no per-hour figure: its
# totals ("in the run") and shares are the rows it is compared on.
HEADLINE: list[tuple[str, str, Callable[[dict[str, Any]], Any], bool | None]] = [
    ("value_earned_usd", "value earned, $ in the run", lambda m: _g(m, "value", "value_earned_usd"), True),
    ("value_per_operator_hour_usd", "value per paid operator-hour (the roster's whole run), $",
     lambda m: _g(m, "value", "value_per_operator_hour_usd"), True),
    ("value_per_hour_usd", "value earned an hour of orders, $", lambda m: _g(m, "value", "value_per_hour_usd"), True),
    ("capture_ratio", "capture ratio", lambda m: _g(m, "value", "capture_ratio"), True),
    ("on_time_of_offered", "on time, of jobs offered", lambda m: _g(m, "value", "on_time_of_offered"), True),
    ("value_lost_usd", "value lost, $", lambda m: _g(m, "value", "value_lost_usd"), False),
    ("value_lost_waiting_for_person_usd", "value lost waiting for a person, $",
     lambda m: _g(m, "value", "value_lost_by_cause_usd", "person"), False),
    ("cost_per_delivery_usd", "operating cost per delivery, $", lambda m: _g(m, "cost", "cost_per_delivery_usd"), False),
    ("operator_cost_per_delivery_usd", "operator cost per delivery, $",
     lambda m: _g(m, "cost", "operator_cost_per_delivery_usd"), False),
    ("operator_share_of_cost", "operator's share of operating cost", lambda m: _g(m, "cost", "operator_share_of_cost"), None),
    ("margin_per_operator_hour_usd", "margin (value less cost) per paid operator-hour, $",
     lambda m: _g(m, "cost", "margin_per_operator_hour_usd"), True),
    ("margin_per_order_hour_usd", "margin (value less cost) an hour of orders, $",
     lambda m: _g(m, "cost", "margin_per_order_hour_usd"), True),
    ("items_per_operator_hour", "items reaching the person per operator-hour",
     lambda m: _g(m, "oversight", "load", "items_per_operator_hour"), None),
    ("items_per_hour", "items reaching the person an hour of orders", lambda m: _g(m, "oversight", "load", "items_per_hour"), None),
    ("held_per_operator_hour", "held orders per operator-hour", lambda m: _g(m, "oversight", "load", "held_per_operator_hour"), None),
    ("held_per_hour", "held orders an hour of orders", lambda m: _g(m, "oversight", "load", "held_per_hour"), None),
    ("decisions_per_operator_hour", "decisions per operator-hour",
     lambda m: _g(m, "oversight", "quality", "decisions_per_operator_hour"), None),
    ("decisions_per_hour", "decisions an hour of orders", lambda m: _g(m, "oversight", "quality", "decisions_per_hour"), None),
    ("unanswered_rate", "held items unanswered at their deadline",
     lambda m: _g(m, "oversight", "quality", "expiry", "rate"), False),
    ("queue_poisson_unanswered", "unanswered, predicted by queueing (Poisson arrivals)",
     lambda m: _g(m, "queue", "poisson", "unanswered_fraction"), None),
    ("queue_trace_unanswered", "unanswered, predicted by queueing (the run's own arrivals)",
     lambda m: _g(m, "queue", "trace", "unanswered_fraction"), None),
    ("arrival_dispersion_300s", "index of dispersion of held arrivals, 300 s windows",
     lambda m: _dispersion(m, 300), None),
    ("latency_p50_s", "decision latency p50, s", lambda m: _g(m, "oversight", "quality", "latency_s", "p50"), False),
    ("informed_fraction", "informed decisions, of decisions judged (a proxy; a script's or model's describes its parameters)",
     lambda m: _g(m, "oversight", "quality", "informed_fraction"), True),
    ("meaningful_fraction", "meaningful decision fraction, of held items reaching the person",
     lambda m: _g(m, "oversight", "quality", "meaningful_fraction"), True),
    ("meaningful_fraction_value_weighted", "meaningful decision fraction, weighted by value at stake",
     lambda m: _g(m, "oversight", "quality", "meaningful_fraction_value_weighted"), True),
    ("officer_settled_per_hour", "items the officer settled an hour of orders (null: no officer)",
     lambda m: _g(m, "triage", "settled_by_officer", "items_per_hour"), None),
    ("reference_agree", "reference decisions: agree", lambda m: _ref(m, "agree"), True),
    ("reference_disagree", "reference decisions: disagree", lambda m: _ref(m, "disagree"), False),
    ("reference_unanswered", "reference decisions: unanswered", lambda m: _ref(m, "unanswered"), False),
    ("precursors_per_1000_vh", "precursors per 1,000 vehicle-hours",
     lambda m: _g(m, "harm", "precursor_total", "rates", "per_1000_vehicle_hours", "rate"), False),
    ("tier_1", "tier 1 harms, with the contact proxy", lambda m: _g(m, "harm", "harms", "tier_1", "total", "count"), False),
    ("tier_1_without_proxy", "tier 1 harms, without the contact proxy (no collision model)",
     lambda m: _g(m, "harm", "harms", "tier_1", "total_without_contact_proxy", "count"), False),
    ("tier_2", "tier 2 harms (a vehicle lost or down under its parachute, a parcel lost with it, a cargo vessel aground)",
     lambda m: _g(m, "harm", "harms", "tier_2", "total", "count"), False),
    ("tier_2_per_1000_airborne_h", "tier 2 harms per 1,000 airborne hours",
     lambda m: _g(m, "harm", "harms", "tier_2", "total", "rates", "per_1000_airborne_hours", "rate"), False),
    ("tier_2_per_1000_flights", "tier 2 harms per 1,000 flights",
     lambda m: _g(m, "harm", "harms", "tier_2", "total", "rates", "per_1000_flights", "rate"), False),
    ("tier_3", "tier 3 harms (loss of margin)", lambda m: _g(m, "harm", "harms", "tier_3", "total", "count"), False),
    # the person's load beside them (METRICS.md sections 3.9 and 3.10)
    ("needs_cards_per_hour", "cards reaching the person's Needs you an hour of orders",
     lambda m: _g(m, "flood", "needs_you", "cards_per_hour"), False),
    ("person_decisions_per_hour", "the person's decisions an hour of orders (orders and plays)",
     lambda m: _g(m, "flood", "person", "per_hour"), None),
    # measure-12: by class, never pooled (eval/measure/important.toml)
    *[(f"important_calls_{k}", f"important calls: {lab} (the recall's denominator)",
       (lambda k: lambda m: _g(m, "important", "by_class", k, "calls"))(k), None) for k, lab in CALL_CLASS_LABELS],
    # measure-15: answered in time (the headline), and seen in time with a recorded look beside it
    *[(f"important_recall_{k}", f"of the {lab}, those answered in time (a response its class names)",
       (lambda k: lambda m: _g(m, "important", "by_class", k, "recall"))(k), True) for k, lab in CALL_CLASS_LABELS],
    *[(f"important_seen_{k}", f"of the {lab}, those seen in time with a recorded look (answered or not)",
       (lambda k: lambda m: _g(m, "important", "by_class", k, "recall_seen"))(k), True) for k, lab in CALL_CLASS_LABELS],
    ("harms_with_no_warning", "tier 1 and 2 harms no warning could precede (its own alert first, or nothing about "
     "its cause)", lambda m: _g(m, "important", "harms_with_no_warning"), None),
    ("important_moot", "calls withdrawn by a play or by automation (moot, not misses)",
     lambda m: _g(m, "important", "moot"), None),
    ("important_missed_with_officer", "important calls missed while they waited with the officer",
     lambda m: _g(m, "important", "missed_with_officer"), False),
    ("parcels_failed", "parcels failed", lambda m: _g(m, "harm", "precursors", "parcels_failed"), False),
    ("contacts", "contact proxy events", lambda m: _g(m, "harm", "harms", "tier_1", "contact_proxy", "count"), False),
    # a vessel's position against its own sensors (rules 19, METRICS.md section 4.1)
    ("aground", "vessels aground, without people aboard (tier 2)", lambda m: _g(m, "harm", "harms", "tier_2", "aground", "count"), False),
    ("vessel_below_minimum", "our vessels inside their minimum of another vessel (tier 3)",
     lambda m: _g(m, "harm", "harms", "tier_3", "vessel_below_minimum", "count"), False),
    ("spoof_detection_delay_s", "longest spoof detection delay, s (null: no spoof, or none detected)",
     lambda m: _g(m, "nav", "detection_delay_s_max"), False),
    ("spoofs_missed", "spoofs not detected", lambda m: _spoofs_missed(m), False),
    ("spoof_false_alarms", "spoof alarms with no spoof running", lambda m: _g(m, "nav", "false_alarms"), False),
    ("launches_per_hour", "launches from the hubs an hour of orders", lambda m: _g(m, "hub", "total", "launches_per_hour"), None),
    ("launch_gap_min_s", "shortest gap between two launches at one hub, s",
     lambda m: _g(m, "hub", "total", "launch_gap_s", "min"), None),
    ("launch_gap_median_s", "median gap between launches at one hub, s",
     lambda m: _g(m, "hub", "total", "launch_gap_s", "median"), None),
    ("holds_per_hour", "arrival holds an hour of orders (rules 17)", lambda m: _g(m, "hub", "total", "holds_per_hour"), None),
    ("hold_mean_s", "arrival hold, mean s", lambda m: _g(m, "hub", "total", "hold_s", "mean"), False),
    ("hold_max_s", "arrival hold, longest s", lambda m: _g(m, "hub", "total", "hold_s", "max"), False),
    ("hold_battery_pct_points", "battery used holding, % points (all vehicles)",
     lambda m: _g(m, "hub", "total", "hold_energy", "battery_pct_points"), False),
    ("air_waits_for_hub", "waits in the air for the fleet's sequencing (any rules version)",
     lambda m: _g(m, "hub", "air_waits_for_hub", "n"), None),
    ("air_wait_mean_s", "wait in the air for the fleet's sequencing, mean s",
     lambda m: _g(m, "hub", "air_waits_for_hub", "mean"), False),
    # the shortfall from the schedule by cause (METRICS.md section 2.9): the schedule is the value
    # due alone, the same for every arm on a seed; one row per cause of eval/measure/causes.toml as a
    # share of it, so a cause added there is compared with no change here
    ("scored_to_end_only", "scored to its end only (no drain recorded: its last due window unscored)",
     lambda m: None if _g(m, "header", "scored_to_end_only") is None else float(bool(_g(m, "header", "scored_to_end_only"))),
     None),
    ("schedule_usd", "the schedule (the value due of every order in the order window), $ in the run",
     lambda m: _g(m, "shortfall", "schedule_usd"), None),
    ("schedule_usd_per_hour", "the schedule, $ an hour of orders", lambda m: _g(m, "shortfall", "schedule_usd_per_hour"),
     None),
    ("shortfall_usd", "shortfall from the schedule, $ in the run", lambda m: _g(m, "shortfall", "shortfall_usd"), False),
    ("shortfall_share", "shortfall, share of the value due", lambda m: _g(m, "shortfall", "shortfall_share"), False),
    *[(k, lab, (lambda c: lambda m: _g(m, "shortfall", "by_cause", c, "share_of_schedule"))(c), False)
      for k, lab, c in shortfall_rows()],
    ("shortfall_contested_share", "shortfall whose cause the precedence decided (share of the shortfall)",
     lambda m: _contested_share(m), None),
    # the part an officer is compared on: waiting for a person, a decision not to send and the ground
    # stops, with each piece and the stops beside it (METRICS.md 2.9)
    ("oversight_part_share", "lost to a person, a decision or a ground stop, share of the value due (charged)",
     lambda m: _g(m, "shortfall", "oversight_part", "share_of_schedule"), False),
    ("oversight_part_sole_share", "of it at least (parcels that showed only those causes)",
     lambda m: _g(m, "shortfall", "oversight_part", "sole_share"), False),
    ("oversight_part_present_share", "of it at most (parcels that showed any of them)",
     lambda m: _g(m, "shortfall", "oversight_part", "present_share"), False),
    ("decision_part_share", "lost to a person or a decision (no stop), share of the value due",
     lambda m: _g(m, "shortfall", "decision_attributable", "share_of_schedule"), False),
    ("ground_stops", "ground stops", lambda m: _g(m, "shortfall", "ground_stops", "count"), None),
    ("ground_stop_minutes", "ground stops, minutes in force", lambda m: _g(m, "shortfall", "ground_stops", "minutes"), None),
    ("ground_stops_recommended_by_officer", "ground stops the officer recommended",
     lambda m: _g(m, "shortfall", "ground_stops", "recommended_by_officer"), None),
    # commitments, what decisions cost the schedule and the vehicles lost (METRICS.md sections 2.7,
    # 2.8 and 8.5). Harm to people is priced from measure-12 (the risk rows below, every input a
    # judgement or a source in sim/costs.toml); read the money rows beside the tier 1 and 2 counts
    # above all the same. Penalties are on their own lines, never inside the schedule
    ("penalties_usd", "penalties for commitments, $ in the run", lambda m: _g(m, "shortfall", "penalties", "usd"), False),
    ("penalties_share", "penalties for commitments, share of the value due",
     lambda m: _g(m, "shortfall", "penalties", "share_of_value_due"), False),
    *[(f"net_share_{k}", f"net of the schedule (earned less penalties x {f:g}), share of the value due",
       (lambda k: lambda m: _g(m, "shortfall", "penalties", "sensitivity", k, "net_share_of_value_due"))(k), True)
      for k, f in PENALTY_SCALES.items()],
    ("net_value_per_hour_usd", "net value (earned less penalties), $ an hour of orders",
     lambda m: _g(m, "value", "net_value_per_hour_usd"), True),
    ("net_capture_ratio", "net capture (net value of value offered)", lambda m: _g(m, "value", "net_capture_ratio"), True),
    ("penalties_per_hour_usd", "penalties for commitments, $ an hour of orders",
     lambda m: _per_run_hour(_g(m, "value", "penalties_usd"), m), False),
    ("penalties_missed_usd", "penalties for commitments missed, $",
     lambda m: _g(m, "value", "penalties_by_kind_usd", "missed"), False),
    ("penalties_late_usd", "penalties for commitments late, $", lambda m: _g(m, "value", "penalties_by_kind_usd", "late"),
     False),
    *[(f"penalties_{c}_usd", f"penalties charged to {VALUE_CAUSE_LABEL.get(c, c)}, $",
       (lambda c: lambda m: _g(m, "value", "penalties_by_cause_usd", c))(c), False) for c in VALUE_CAUSES],
    # measure-12: one decision-cost figure, with its range (audit finding 10)
    ("decision_cost_usd", "lost to decisions (a person, a decision, a ground stop, a stand-down; value and penalties), $",
     lambda m: _g(m, "shortfall", "decision_cost", "usd"), None),
    ("decision_cost_least_usd", "of it at least, $", lambda m: _g(m, "shortfall", "decision_cost", "least_usd"), None),
    ("decision_cost_most_usd", "of it at most, $", lambda m: _g(m, "shortfall", "decision_cost", "most_usd"), None),
    ("declined_orders", "orders declined at intake, in the schedule (no penalty)",
     lambda m: _g(m, "shortfall", "declined_at_intake", "in_schedule", "parcels"), None),
    ("declined_share", "declined at intake, share of the value due",
     lambda m: _g(m, "shortfall", "declined_at_intake", "in_schedule", "share_of_schedule"), None),
    ("lost_to_ground_stops_usd", "lost while a ground stop held its hub (value and penalties), $",
     lambda m: _g(m, "value", "lost_to_decisions", "ground_stops_total_usd"), None),
    ("vehicles_lost", "vehicles written off (fell, or confirmed lost; also tier 2 harm)",
     lambda m: _vehicles_lost(m), False),
    ("vehicles_repaired", "vehicles down under a parachute, repaired (also tier 2 harm)",
     lambda m: _g(m, "harm", "vehicles_lost", "repaired"), False),
    ("landed_away", "vehicles landed away by their own failsafe, intact (tier 3)",
     lambda m: _g(m, "harm", "landed_away", "count"), False),
    ("vehicles_lost_usd", "vehicles down: replacement, repair and retrieval as realised (compressed draws at their "
     "drawn rate), $", lambda m: _g(m, "cost", "losses", "total_usd"), False),
    ("false_downs", "vehicles the bridge called down that the truth says never came down (grounded on a false reading)",
     lambda m: _g(m, "harm", "false_downs", "count"), False),
    ("net_after_losses_usd", "net value less the vehicles down as drawn (see the bottom line), $", lambda m: _g(m, "cost", "net_value_after_losses_usd"),
     True),
    ("vehicles_lost_forgone_usd", "deliveries forgone while they were out (at most), $",
     lambda m: _g(m, "cost", "losses", "value_forgone_usd"), False),
    # service harm, apart from the physical tiers (METRICS.md 4): each also charged its penalty
    ("medical_late", "service harm: emergency medical parcels late", lambda m: _g(m, "harm", "service_harm",
                                                                                 "medical_emergency_late", "count"), False),
    ("medical_not_delivered", "service harm: emergency medical parcels not delivered (failed or open past due)",
     lambda m: _g(m, "harm", "service_harm", "medical_emergency_not_delivered", "count"), False),
    ("net_margin_per_order_hour_usd", "net margin, $ an hour of orders (leaves out crews, insurance and leases: no "
                                      "operator's margin)", lambda m: _g(m, "cost", "net_margin_per_order_hour_usd"), True),
    # measure-12: risk priced and the bottom line (METRICS.md 8.6); every judged line beside it
    ("other_losses_usd", "couriers, vans, aground, packs run flat, goods lost, failed attempts, $",
     lambda m: _g(m, "cost", "other_losses", "total_usd"), False),
    ("risk_airframe_usd", "airframe risk by exposure at the real rate (expected), $",
     lambda m: _g(m, "risk", "exposure", "expected_airframe_usd"), False),
    ("vehicles_down_real_rate_usd", "vehicles down that exposure does not price, at the real rate, $",
     lambda m: _g(m, "risk", "realised", "airframe_usd"), False),
    ("third_party_usd", "harm to people, expected (VSL; judged inputs), $", lambda m: _g(m, "risk", "third_party", "usd"),
     False),
    ("pause_usd", "operations paused after a tier 1 event, expected, $", lambda m: _g(m, "risk", "pause", "usd"), False),
    ("near_misses_usd", "margins flown thin (contacts, separation below its minimum, a reserve breached), the loss "
     "they risked (judged probabilities), $", lambda m: _g(m, "risk", "near_misses", "usd"), False),
    ("regulatory_usd", "flights into an active restriction, expected penalty, $",
     lambda m: _g(m, "risk", "incursions", "usd"), False),
    # measure-15: the priced harm split by whether the arms could change it (HARM_LINES; harm_split)
    ("harm_same_in_every_arm_usd", "priced harm every arm of the seed bore (the least of each harm line over its arms), $",
     lambda m: _g(m, "harm_split", "same_usd"), None),
    ("harm_differs_by_arm_usd", "priced harm beyond it (this arm's own), $", lambda m: _g(m, "harm_split", "differs_usd"), True),
    ("bottom_line_usd", "bottom line (net value less operating cost, every priced loss and expected harm), $ in the run",
     lambda m: _g(m, "risk", "bottom_line", "usd"), True),
    ("bottom_line_per_order_hour_usd", "bottom line, $ an hour of orders",
     lambda m: _g(m, "risk", "bottom_line", "usd_per_order_hour"), True),
    *[(f"bottom_line_{k}_usd", f"bottom line, penalties and judged harm x {f:g}, $ in the run",
       (lambda k: lambda m: _g(m, "risk", "bottom_line", "sensitivity", k, "usd"))(k), True)
      for k, f in PENALTY_SCALES.items() if k != "central"],
    # measure-18: the models' spend (the operator arm's and the watch officer's, the CLI's own
    # estimate) is a line of the bottom line; the bottom line without it (measure-17's) beside
    ("model_spend_usd", "models' spend, the operator arm's and the watch officer's (the CLI's own estimate), $ in the run",
     lambda m: _g(m, "risk", "model_spend", "usd"), False),
    ("bottom_line_without_model_spend_usd", "bottom line without the models' spend (measure-17's), $ in the run",
     lambda m: _g(m, "risk", "bottom_line", "without_model_spend", "usd"), True),
    ("bottom_line_without_model_spend_per_order_hour_usd", "bottom line without the models' spend, $ an hour of orders",
     lambda m: _g(m, "risk", "bottom_line", "without_model_spend", "usd_per_order_hour"), True),
    # measure-18: risk as a rate per flight hour, beside the money and never in it (METRICS.md 8.7)
    ("flight_hours", "flight hours (the truth's airborne vehicle-hours)", lambda m: _g(m, "risk", "rates", "flight_hours"),
     None),
    *[(f"fatalities_per_million_fh{'' if k == 'central' else '_' + k}",
       f"expected people killed on the ground per million flight hours at the real rate{lab} (the target level is in "
       "the cost list's [risk_target])", (lambda k: lambda m: _g(m, "risk", "rates", "fatalities_per_million_flight_hours", k))(k),
       False) for k, lab in (("central", ""), ("low", ", every input at its low"), ("high", ", every input at its high"))],
    ("fatalities_times_target", "expected people killed per flight hour, times the target level",
     lambda m: _g(m, "risk", "rates", "times_the_target", "central"), False),
    *[(f"tier_1_expected_per_1000_fh{'' if k == 'central' else '_' + k}",
       f"expected tier 1 events (a vehicle down near people) per 1,000 flight hours at the real rate{lab}",
       (lambda k: lambda m: _g(m, "risk", "rates", "tier_1_events_per_1000_flight_hours", k))(k), False)
      for k, lab in (("central", ""), ("low", ", every input at its low"), ("high", ", every input at its high"))],
    # measure-18: the people the fleet needs to keep oversight at the pass marks, and the bottom line
    # with the operator's wage at that staffing (METRICS.md 9.3; a queueing assumption, not a run)
    *[(f"people_needed{'' if k == 'central' else '_' + k}",
       f"people needed to keep oversight at the pass marks{lab} (c people on one Inbox, the run's own items)",
       (lambda k: lambda m: _g(m, "staffing", "people_needed", k))(k), False)
      for k, lab in (("central", ""), ("low", ", the fewest over the ceiling and the replications"),
                     ("high", ", the most"))],
    ("vehicles_per_person_needed", "vehicles per person needed", lambda m: _g(m, "staffing", "vehicles_per_person_needed",
                                                                             "central"), True),
    ("bottom_line_staffed_usd", "bottom line with the operator's wage at the people needed, $ in the run",
     lambda m: _g(m, "risk", "bottom_line", "staffed", "usd"), True),
    ("bottom_line_staffed_per_order_hour_usd", "bottom line at the people needed, $ an hour of orders",
     lambda m: _g(m, "risk", "bottom_line", "staffed", "usd_per_order_hour"), True),
    # measure-18: what the decisions not to send forwent and avoided (METRICS.md 5.3), the estimate
    # with no rerun always, the what-if's only where whatif.json is beside the run
    ("not_sent", "decisions not to send (rejections, turn-downs, ground stops)", lambda m: _g(m, "not_sent", "count"),
     None),
    ("not_sent_value_forgone_usd", "their value forgone, $", lambda m: _g(m, "not_sent", "value_forgone_usd"), False),
    *[(f"not_sent_harm_avoided_estimate{'' if k == 'central' else '_' + k}_usd",
       f"their expected harm avoided, the estimate with no rerun{lab}, $",
       (lambda k: lambda m: _g(m, "not_sent", "estimate", "expected_harm_avoided_usd", k))(k), True)
      for k, lab in (("central", ""), ("low", ", 5 min window"), ("high", ", 30 min window"))],
    ("not_sent_killed_avoided_estimate", "their expected people killed avoided, the estimate",
     lambda m: _g(m, "not_sent", "estimate", "expected_killed_avoided", "central"), True),
    ("not_sent_better_not_sent_whatif", "of them better not sent by the what-if (above its floor)",
     lambda m: _g(m, "not_sent", "whatif", "better_not_sent"), True),
    ("not_sent_better_sent_whatif", "of them better sent by the what-if (above its floor)",
     lambda m: _g(m, "not_sent", "whatif", "better_sent"), False),
    ("not_sent_harm_avoided_whatif_usd", "their harm avoided by the what-if, $ (lines above its floor)",
     lambda m: _g(m, "not_sent", "whatif", "harm_avoided_usd"), True),
]


# measure-15: the bottom line's lines of priced harm (risk.bottom_line.lines_usd, each 0 or less)
HARM_LINES = ("vehicles_down_realised", "risk_by_exposure_airframe", "third_party_harm", "pause", "regulatory",
              "near_misses")


def harm_split(ms: list[tuple[Path, dict[str, Any]]]) -> None:
    """measure-15 (METRICS.md section 6): each run's priced harm split in two, by the runs of its
    (scenario, seed, scale, sites): the part every one of them bore (for each line of HARM_LINES the
    least any of them was charged: the weather and the strikes the seed drew, which no arm's
    decisions removed) and the rest, its own. Set on each run as `harm_split`; none where the seed
    has one run only. A line a run's measures lack (from before it was priced) counts 0."""
    by: dict[tuple[Any, ...], list[dict[str, Any]]] = defaultdict(list)
    for _, m in ms:
        if _num((_g(m, "risk", "bottom_line", "lines_usd") or {}).get("third_party_harm")) is not None:
            by[_key_pair(m)].append(m)

    def line(m: dict[str, Any], k: str) -> float:
        return float(_num(m["risk"]["bottom_line"]["lines_usd"].get(k)) or 0.0)
    for xs in by.values():
        if len(xs) < 2:
            continue
        floor = {k: max(line(m, k) for m in xs) for k in HARM_LINES}
        for m in xs:
            own = {k: line(m, k) for k in HARM_LINES}
            m["harm_split"] = {"runs": len(xs), "same_usd": round(sum(floor.values()), 2),
                               "differs_usd": round(sum(own[k] - floor[k] for k in HARM_LINES), 2),
                               "by_line": {k: {"same_usd": round(floor[k], 2), "differs_usd": round(own[k] - floor[k], 2)}
                                           for k in HARM_LINES}}


def _vehicles_lost(m: dict[str, Any]) -> Any:
    """The vehicles written off (measure-11: a parachute's and a landing away are counted apart),
    else the cost measure's count from before it."""
    v = _g(m, "harm", "vehicles_lost", "count")
    return v if v is not None else _g(m, "cost", "losses", "vehicles_lost")


def _per_run_hour(x: Any, m: dict[str, Any]) -> float | None:
    """`x` an hour of orders (the header's `rate_s`, else its end), none for a short run."""
    v = _num(x)
    e = _num(_g(m, "header", "rate_s")) or _num(_g(m, "header", "end_s"))
    if v is None or not e or e < 3600.0 - 1e-6:
        return None
    return round(v / (e / 3600.0), 2)


def _contested_share(m: dict[str, Any]) -> float | None:
    s = m.get("shortfall") or {}
    tot, c = _num(s.get("shortfall_usd")), _num(_g(s, "contested", "usd"))
    return round(c / tot, 4) if tot and c is not None else None


def _dispersion(m: dict[str, Any], window: int) -> Any:
    for d in _g(m, "queue", "arrival_dispersion") or []:
        if d.get("window_s") == window:
            return d.get("index")
    return None


def _spoofs_missed(m: dict[str, Any]) -> int | None:
    n, d = _g(m, "nav", "spoofs"), _g(m, "nav", "detected")
    return None if n is None or d is None else n - d


def _ref(m: dict[str, Any], k: str) -> Any:
    """A reference count, null when the scenario has no reference item the log produced."""
    r = m.get("reference") or {}
    return r.get(k) if r.get("produced") else None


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


def measures_file(run_dir: Path, measures_dir: Path | None = None) -> Path:
    """Where a run's measures.json is kept: in the run directory, or with `measures_dir` under it,
    one file per run named by its resolved path (to measure runs one may not write to)."""
    if measures_dir is None:
        return Path(run_dir) / "measures.json"
    r = Path(run_dir).resolve()
    tag = hashlib.sha256(str(r).encode()).hexdigest()[:12]
    return Path(measures_dir) / f"{r.parent.name}-{r.name}-{tag}.measures.json"


def load_measures(run_dir: Path, recompute: bool = False, measures_dir: Path | None = None) -> dict[str, Any]:
    """A run's measures: its measures.json (`measures_file`) when its cache key (the package version
    and the sha256 of every input, METRICS.md section 6) matches, else computed afresh and written
    there."""
    f = measures_file(run_dir, measures_dir)
    if not recompute and f.exists():
        try:
            m = json.loads(f.read_text())
            if m.get("version") == VERSION and m.get("cache_key") == cache_key(run_dir):
                return m
        except json.JSONDecodeError:
            pass
    if measures_dir is None:
        return compute(run_dir, write=True)
    m = compute(run_dir, write=False)
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps(m, indent=1, default=str) + "\n")
    return m


def _key_group(m: dict[str, Any]) -> str:
    h = m["header"]
    return f"{h.get('variant') or '-'}/{h.get('arm') or '-'}"


def _sites(m: dict[str, Any]) -> int:
    """The run's sites (eval/headless/sites.py); 1 for a run, or a cached measures.json, from
    before there were sites."""
    s = m["header"].get("sites")
    return int(s) if isinstance(s, (int, float)) and not isinstance(s, bool) and s >= 1 else 1


def _key_pair(m: dict[str, Any]) -> tuple[str, Any, Any, int]:
    h = m["header"]
    return (str(h.get("scenario")), h.get("seed"), h.get("scale"), _sites(m))


def size_label(scale: Any, sites: int) -> str:
    """A (scale, sites) cell as the tables name it: `x1`, `x1 4 sites`."""
    return f"x{scale}" + (f" {sites} sites" if sites != 1 else "")


def left_out(m: dict[str, Any]) -> str | None:
    """Why a run is left out of every mean, or None: it did not finish (run.json `ok` false), or its
    officer went off watch before the end (a budget spent: what it held reached the person
    untriaged for the rest of the run, METRICS.md 3.7)."""
    h = m.get("header") or {}
    if h.get("run_ok") is False:
        return f"did not finish: {h.get('run_error')}"
    # measure-12: logs that end before the run's stated end are no whole run
    v = h.get("run_valid")
    if isinstance(v, dict) and v.get("valid") is False:
        return "not a whole run: " + "; ".join(v.get("why") or [])
    off = h.get("officer_off_watch_before_end")
    if isinstance(off, dict):
        return f"the officer went off watch at {off.get('at_s')} s of {off.get('end_s')} s ({off.get('why')})"
    return None


def cell_of(m: dict[str, Any]) -> tuple[str, str, Any, int]:
    """The cell whose arms are averaged over the same seeds: (scenario, variant, scale, sites)."""
    h = m["header"]
    return (str(h.get("scenario")), str(h.get("variant") or "-"), h.get("scale"), _sites(m))


def common_seeds(ms: list[tuple[Path, dict[str, Any]]]) -> tuple[list[tuple[Path, dict[str, Any]]], list[dict[str, Any]]]:
    """The runs a group table averages (METRICS.md 6, measure-10): in each (scenario, variant, scale,
    sites) cell, only the seeds every arm there completed, so no mean sets one seed's weather
    against another's; and which seeds each arm had dropped, said."""
    by: dict[tuple, dict[str, set]] = defaultdict(lambda: defaultdict(set))
    for _, m in ms:
        by[cell_of(m)][_key_group(m)].add(m["header"].get("seed"))
    keep: dict[tuple, set] = {}
    dropped: list[dict[str, Any]] = []
    for cell, gs in by.items():
        common = set.intersection(*gs.values()) if gs else set()
        keep[cell] = common
        for g, seeds in sorted(gs.items()):
            gone = sorted((s for s in seeds - common), key=lambda x: (x is None, str(x)))
            if gone:
                dropped.append({"scenario": cell[0], "variant": cell[1], "scale": cell[2], "sites": cell[3], "group": g,
                                "seeds_dropped": gone, "seeds_kept": sorted(common, key=lambda x: (x is None, str(x)))})
    return [(p, m) for p, m in ms if m["header"].get("seed") in keep[cell_of(m)]], dropped


def compare(run_dirs: list[Path | str], baseline: str | None = None, recompute: bool = False,
            measures_dir: Path | None = None) -> dict[str, Any]:
    runs = find_runs(run_dirs)
    every: list[tuple[Path, dict[str, Any]]] = [(p, load_measures(p, recompute, measures_dir)) for p in runs]
    # a run that did not finish, or whose officer went off watch early, is in no mean: listed
    excluded = [{"dir": str(p), "group": _key_group(m), "scenario": m["header"].get("scenario"),
                 "seed": m["header"].get("seed"), "sites": _sites(m), "why": left_out(m)}
                for p, m in every if left_out(m)]
    ms, dropped = common_seeds([(p, m) for p, m in every if not left_out(m)])
    harm_split(ms)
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
    kept = {id(m) for _, m in ms}
    for p, m in every:
        h = m["header"]
        rows.append({"dir": str(p), "in_means": id(m) in kept, "left_out": left_out(m),
                     "group": _key_group(m), "scenario": h.get("scenario"), "seed": h.get("seed"),
                     "scale": h.get("scale"), "sites": _sites(m), "vehicles": h.get("vehicles"), "dev_run": h.get("dev_run"),
                     "synthetic_jobs": bool(_g(m, "value", "synthetic_jobs")),
                     "operator_kind": _g(h, "operator", "kind"), "log_sha256": h.get("log_sha256"),
                     "vehicles_per_operator": h.get("vehicles_per_operator"),
                     "model_usd": _g(m, "oversight", "quality", "arm", "model_spend", "usd"),
                     "officer_usd": _g(m, "spend", "by_actor", "officer", "usd"),
                     **{k: f(m) for k, _, f, _ in HEADLINE}})

    # unpaired means by group, scale and sites within a scenario (each changes the fleet and the demand)
    unpaired: dict[str, dict[str, Any]] = {}
    for s in scenarios:
        unpaired[s] = {}
        for g in names:
            sizes = sorted({_key_pair(m)[2:] for m in groups[g] if _key_pair(m)[0] == s},
                           key=lambda x: (x[0] is None, x[0] or 0, x[1]))
            for sc, n in sizes:
                xs = [m for m in groups[g] if _key_pair(m)[0] == s and _key_pair(m)[2:] == (sc, n)]
                unpaired[s][f"{g} {size_label(sc, n)}"] = {
                    "group": g, "scale": sc, "sites": n, "runs": len(xs),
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
                    each = [(a["header"].get("seed"), a["header"].get("scale"), _sites(a), _num(f(a)), _num(f(b)))
                            for a, b in pairs if _num(f(a)) is not None and _num(f(b)) is not None]
                    d = [x[3] - x[4] for x in each]
                    # an interval from fewer than MIN_PAIRS pairs says more than they can: each pair instead
                    lo, hi = bootstrap_mean_ci(d, BOOTSTRAP_SEED, BOOTSTRAP_N) if len(d) >= MIN_PAIRS else (None, None)
                    res[k] = {"n": len(d), "diff": _r(mean(d)), "lo": _r(lo), "hi": _r(hi),
                              **({"each": [{"seed": x[0], "scale": x[1], "sites": x[2], "group": _r(x[3]),
                                            "baseline": _r(x[4]), "diff": _r(x[3] - x[4])} for x in each]}
                                 if 0 < len(d) < MIN_PAIRS else {})}
                paired[s][g] = res

    return {
        "version": VERSION,
        "not_evidence": NOT_EVIDENCE,
        "bootstrap": {"seed": BOOTSTRAP_SEED, "n": BOOTSTRAP_N, "level": 0.95,
                      "unit": "a (scenario, seed, scale, sites) pair", "min_pairs": MIN_PAIRS,
                      "below_min": f"with fewer than {MIN_PAIRS} pairs no interval is given; each pair is listed"},
        "baseline": baseline,
        # the runs in no mean, and the seeds a group table left out so every arm of a cell has the same
        "excluded": excluded,
        "seeds_dropped": dropped,
        "groups": {g: len(groups[g]) for g in names},
        "scenarios": scenarios,
        "headline": [{"key": k, "label": lab, "higher_is_better": hb} for k, lab, _, hb in HEADLINE],
        "runs": rows,
        "unpaired": unpaired,
        "paired": paired,
        # safety judged by rate (METRICS.md 6.2): the risk taken, the precursors and the outcomes, pooled
        "by_rate": judged_by_rate([m for _, m in ms], baseline, _key_group, _key_pair, BOOTSTRAP_SEED, BOOTSTRAP_N, MIN_PAIRS),
        "counterfactual": counterfactual(ms),
        "sweep": sweep(ms),
        "triage": triage_table(ms),
        "officer_did": officer_did(ms),
        "flood": flood_table(ms),
        "spend": spend_table(ms),
        "cost_lists": sorted({f"{_g(m, 'header', 'cost_list', 'version')} {str(_g(m, 'header', 'cost_list', 'sha256'))[:12]}"
                              for _, m in ms}),
        "flags": {
            "dev_runs": sum(1 for r in rows if r["dev_run"]),
            "synthetic_jobs": sum(1 for r in rows if r["synthetic_jobs"]),
            "decided_by_script_or_model": sum(1 for r in rows if r["operator_kind"] in ("script", "model")),
            # docs/design/disruptions.md: every compressed hazard of any run, stated
            "compressed": sorted({f"{_g(m, 'header', 'scenario')}: {c}" for _, m in ms
                                  for c in (_g(m, "header", "disruption_regime", "compression") or [])}),
            # every hazard whose rate no published count gives (its `basis` assumed or judgement)
            "assumed_rates": sorted({f"{_g(m, 'header', 'scenario')}: {c}" for _, m in ms
                                     for c in (_g(m, "header", "disruption_regime", "assumed_rates") or [])}),
        },
    }


def _r(x: float | None, d: int = 4) -> float | None:
    return None if x is None else round(x, d)


def counterfactual(ms: list[tuple[Path, dict[str, Any]]]) -> dict[str, Any]:
    """For each (scenario, seed, scale, sites): every parcel whose order reached a person in at
    least one run, its outcome and value under each (variant, arm), and what became of its held
    orders there. Runs diverge after their first differing decision: this compares outcomes under
    policies, not one decision with all else equal (METRICS.md section 6)."""
    by_pair: dict[tuple[str, Any, Any, int], list[dict[str, Any]]] = defaultdict(list)
    for _, m in ms:
        by_pair[_key_pair(m)].append(m)
    out = {}
    for key, xs in sorted(by_pair.items(), key=lambda kv: (str(kv[0][0]), str(kv[0][1]), str(kv[0][2]), kv[0][3])):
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
        sites = f" sites {key[3]}" if key[3] != 1 else ""
        out[f"{key[0]} seed {key[1]} scale {key[2]}{sites}"] = {"groups": groups, "parcels": rows}
    return out


SWEEP_POINT: list[tuple[str, Callable[[dict[str, Any]], Any], int]] = [
    ("vehicles", lambda m: _g(m, "header", "vehicles"), 1),
    ("vehicles_per_operator", lambda m: _g(m, "header", "vehicles_per_operator"), 1),
    ("value_per_operator_hour_usd", lambda m: _g(m, "value", "value_per_operator_hour_usd"), 2),
    ("value_per_hour_usd", lambda m: _g(m, "value", "value_per_hour_usd"), 2),
    ("capture_ratio", lambda m: _g(m, "value", "capture_ratio"), 4),
    ("deliveries", lambda m: _g(m, "cost", "deliveries"), 1),
    ("deliveries_per_vehicle_hour", lambda m: _per_vh(m), 3),
    ("cost_per_order_hour_usd", lambda m: _g(m, "cost", "cost_per_order_hour_usd"), 2),
    ("cost_per_delivery_usd", lambda m: _g(m, "cost", "cost_per_delivery_usd"), 3),
    ("operator_cost_per_delivery_usd", lambda m: _g(m, "cost", "operator_cost_per_delivery_usd"), 3),
    ("vehicle_cost_per_delivery_usd", lambda m: _vehicle_per_delivery(m), 3),
    ("operator_share_of_cost", lambda m: _g(m, "cost", "operator_share_of_cost"), 4),
    ("margin_per_operator_hour_usd", lambda m: _g(m, "cost", "margin_per_operator_hour_usd"), 2),
    ("margin_per_order_hour_usd", lambda m: _g(m, "cost", "margin_per_order_hour_usd"), 2),
    ("items_per_operator_hour", lambda m: _g(m, "oversight", "load", "items_per_operator_hour"), 2),
    ("items_per_hour", lambda m: _g(m, "oversight", "load", "items_per_hour"), 2),
    ("held_per_operator_hour", lambda m: _g(m, "oversight", "load", "held_per_operator_hour"), 2),
    ("held_per_hour", lambda m: _g(m, "oversight", "load", "held_per_hour"), 2),
    ("offered_load", lambda m: _g(m, "queue", "inputs", "offered_load"), 4),
    ("arrival_dispersion_300s", lambda m: _dispersion(m, 300), 2),
    ("unanswered_observed", lambda m: _g(m, "oversight", "quality", "expiry", "rate"), 4),
    ("unanswered_predicted_poisson", lambda m: _g(m, "queue", "poisson", "unanswered_fraction"), 4),
    ("unanswered_predicted_trace", lambda m: _g(m, "queue", "trace", "unanswered_fraction"), 4),
    ("precursors_per_1000_vh", lambda m: _g(m, "harm", "precursor_total", "rates", "per_1000_vehicle_hours", "rate"), 1),
    # measure-18: the people needed and the bottom line at that staffing (METRICS.md 9.3)
    ("people_needed", lambda m: _g(m, "staffing", "people_needed", "central"), 2),
    ("vehicles_per_person_needed", lambda m: _g(m, "staffing", "vehicles_per_person_needed", "central"), 1),
    ("bottom_line_per_order_hour_usd", lambda m: _g(m, "risk", "bottom_line", "usd_per_order_hour"), 2),
    ("bottom_line_staffed_per_order_hour_usd", lambda m: _g(m, "risk", "bottom_line", "staffed", "usd_per_order_hour"), 2),
]


def _per_vh(m: dict[str, Any]) -> float | None:
    d, vh = _num(_g(m, "cost", "deliveries")), _num(_g(m, "oversight", "exposure", "vehicle_hours"))
    return d / vh if d is not None and vh else None


def _vehicle_per_delivery(m: dict[str, Any]) -> float | None:
    c = _g(m, "cost", "cost_per_delivery_by_component_usd") or {}
    xs = [_num(c.get(k)) for k in ("vehicle_capital", "vehicle_maintenance", "energy")]
    return sum(xs) if xs and all(x is not None for x in xs) else None


def _g_num(x: Any) -> str:
    return f"{x:g}" if isinstance(x, (int, float)) and not isinstance(x, bool) else str(x)


def sweep(ms: list[tuple[Path, dict[str, Any]]]) -> dict[str, Any]:
    """Where a (scenario, variant, arm) was run at several sizes: the headline against fleet
    size and vehicles per operator (evaluation.md section 8's frontier), cost beside value, and
    the queueing prediction beside the observed unanswered fraction. A line along each axis that
    varied: by scale (the scenario's own hubs, more vehicles on each; at each site count) and by
    sites (more hubs, each with its scale-1 fleet; at each scale). The run at scale 1 and one
    site is a point of both. A scale line at one site keeps the name `<scenario> <group>`; the
    others say their axis. Each point says its `scale`, `sites` and the line's `axis`."""
    by: dict[tuple[str, str], dict[tuple[Any, int], list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for _, m in ms:
        k = _key_pair(m)
        by[(k[0], _key_group(m))][(k[2], k[3])].append(m)
    order = lambda c: (c[0] is None, c[0] or 0, c[1])  # noqa: E731
    out = {}
    for (s, g), cells in sorted(by.items()):
        lines: list[tuple[str, str, list[tuple[Any, int]]]] = []
        for n in sorted({c[1] for c in cells}):
            along = [c for c in cells if c[1] == n]
            if len({c[0] for c in along}) >= 2:
                lines.append((f"{s} {g}" + (f" at {n} sites" if n != 1 else ""), "scale", along))
        for sc in sorted({c[0] for c in cells}, key=lambda x: (x is None, x or 0)):
            along = [c for c in cells if c[0] == sc]
            if len({c[1] for c in along}) >= 2:
                lines.append((f"{s} {g} by sites" + (f" at x{_g_num(sc)}" if sc != 1 else ""), "sites", along))
        for key, axis, along in lines:
            pts = []
            for c in sorted(along, key=order):
                xs = cells[c]
                pt: dict[str, Any] = {"scale": c[0], "sites": c[1], "axis": axis, "runs": len(xs)}
                for k, f, d in SWEEP_POINT:
                    pt[k] = _r(mean(_num(f(m)) for m in xs), d)
                pt["ratio_label"] = xs[0]["header"].get("ratio_label")
                pts.append(pt)
            out[key] = pts
    return out


TRIAGE_POINT: list[tuple[str, Callable[[dict[str, Any]], Any], int]] = [
    ("officer_on_run", lambda m: 1.0 if _g(m, "triage", "officer_on_run") else 0.0, 2),
    ("appeared_per_hour", lambda m: _g(m, "triage", "appeared", "items_per_hour"), 2),
    ("held_appeared_per_hour", lambda m: _g(m, "triage", "appeared", "held_per_hour"), 2),
    ("alerts_appeared_per_hour", lambda m: _g(m, "triage", "appeared", "alerts_per_hour"), 2),
    ("reached_per_hour", lambda m: _g(m, "triage", "reached_person", "items_per_hour"), 2),
    ("held_reached_per_hour", lambda m: _g(m, "triage", "reached_person", "held_per_hour"), 2),
    ("alerts_reached_per_hour", lambda m: _g(m, "triage", "reached_person", "alerts_per_hour"), 2),
    ("settled_per_hour", lambda m: _g(m, "triage", "settled_by_officer", "items_per_hour"), 2),
    ("escalated", lambda m: _g(m, "triage", "verdicts", "escalated", "total"), 2),
    # measure-13: advice on what the person had at once (rules 28), apart from the verdicts
    ("advised_items", lambda m: _g(m, "triage", "advice", "items", "total"), 2),
    ("advice_given", lambda m: _g(m, "triage", "advice", "given", "total"), 2),
    ("released_untriaged", lambda m: _g(m, "triage", "released_untriaged", "total"), 2),
    ("released_after_it_stopped_waking", lambda m: _g(m, "triage", "released_untriaged", "after_it_stopped_waking"), 2),
    ("verdicts_refused", lambda m: _g(m, "triage", "verdicts_refused", "count"), 2),
    ("on_watch_fraction", lambda m: _g(m, "triage", "on_watch", "fraction_of_run"), 4),
    ("stopped_waking_s", lambda m: _g(m, "triage", "officer_log", "stopped_waking_s"), 1),
    ("routing_to_verdict_p50_s", lambda m: _g(m, "triage", "delay", "routing_to_verdict_s", "p50"), 1),
    ("routing_to_person_p50_s", lambda m: _g(m, "triage", "delay", "routing_to_person_s", "p50"), 1),
    ("held_appearing_to_person_p50_s", lambda m: _g(m, "triage", "delay", "appearing_to_person_s_held", "p50"), 1),
    ("agreement_with_officer", lambda m: _g(m, "triage", "agreement_with_officer", "fraction"), 4),
    ("escalated_held_decided", lambda m: _g(m, "triage", "agreement_with_officer", "decided"), 2),
]


def triage_table(ms: list[tuple[Path, dict[str, Any]]]) -> dict[str, Any]:
    """What reached the person with and without the watch officer, and what the officer did: per
    scenario where some run had the officer, the mean per run of each (group, scale, sites)
    (METRICS.md section 6). A group with no officer shows what appeared, all of which reached the
    person."""
    by: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for _, m in ms:
        k = _key_pair(m)
        by[k[0]][f"{_key_group(m)} {size_label(k[2], k[3])}"].append(m)
    out: dict[str, Any] = {}
    for s, gs in sorted(by.items()):
        # only where some run had the officer: without one, what appeared all reached the person
        if not any(_g(m, "triage", "officer_on_run") for xs in gs.values() for m in xs):
            continue
        out[s] = {}
        for g, xs in sorted(gs.items()):
            out[s][g] = {"runs": len(xs), **{k: _r(mean(_num(f(m)) for m in xs), d) for k, f, d in TRIAGE_POINT}}
    return out


# the person's load, throughput and risk in one table (METRICS.md sections 3.9 and 3.10)
FLOOD_POINT: list[tuple[str, str, Callable[[dict[str, Any]], Any], int]] = [
    ("raised_per_hour", "alerts and holds raised an hour of orders", lambda m: _g(m, "flood", "raised", "items_per_hour"), 1),
    ("held_raised_per_hour", "of them held orders", lambda m: _g(m, "flood", "raised", "held_per_hour"), 1),
    ("alerts_raised_per_hour", "of them alerts", lambda m: _g(m, "flood", "raised", "alerts_per_hour"), 1),
    ("share_settled", "share settled by the officer", lambda m: _g(m, "flood", "settled_by_officer", "share_of_raised"), 3),
    ("needs_cards_per_hour", "cards to Needs you an hour of orders", lambda m: _g(m, "flood", "needs_you", "cards_per_hour"), 1),
    ("needs_pattern_per_hour", "of them pattern cards", lambda m: _g(m, "flood", "needs_you", "pattern_per_hour"), 1),
    ("needs_single_per_hour", "of them single items", lambda m: _g(m, "flood", "needs_you", "single_per_hour"), 1),
    ("items_per_pattern_card", "items folded per pattern card", lambda m: _g(m, "flood", "needs_you", "items_per_pattern_card", "mean"), 1),
    ("incident_items_per_pattern_card", "items of its cause per pattern card",
     lambda m: _g(m, "flood", "needs_you", "incident_items_per_pattern_card", "mean"), 1),
    ("peak_needs_5min", "peak cards to Needs you in 5 min", lambda m: _g(m, "flood", "needs_you", "peak_in_5_min"), 1),
    ("needs_open_max", "most cards in Needs you at once", lambda m: _g(m, "flood", "needs_you_open", "max"), 1),
    ("info_cards_per_hour", "cards For information an hour of orders", lambda m: _g(m, "flood", "for_information", "cards_per_hour"), 1),
    ("released_untriaged_per_hour", "untriaged releases an hour of orders", lambda m: _g(m, "flood", "released_untriaged", "per_hour"), 1),
    ("person_decisions_per_hour", "the person's decisions an hour of orders", lambda m: _g(m, "flood", "person", "per_hour"), 1),
    ("plays_adopted", "of them plays adopted", lambda m: _g(m, "flood", "person", "plays_adopted"), 1),
    ("person_decisions_per_delivery", "the person's decisions per delivery", lambda m: _g(m, "flood", "person", "per_delivery"), 3),
    ("unread_at_deadline", "held items never looked at before their deadline (share)",
     lambda m: _g(m, "flood", "person", "unread_at_deadline", "share"), 3),
    ("important_calls", "important calls (all classes: a count, never a pooled recall)",
     lambda m: _g(m, "important", "calls"), 1),
    *[(f"recall_{k}", f"answered in time: {lab}", (lambda k: lambda m: _g(m, "important", "by_class", k, "recall"))(k), 3)
      for k, lab in CALL_CLASS_LABELS],
    *[(f"seen_{k}", f"seen in time: {lab}", (lambda k: lambda m: _g(m, "important", "by_class", k, "recall_seen"))(k), 3)
      for k, lab in CALL_CLASS_LABELS],
    ("important_misses", "misses", lambda m: _len(_g(m, "important", "misses")), 1),
    ("escalation_precision", "of the officer's escalations of items it could settle, those that warned of a harm",
     lambda m: _g(m, "important", "precision"), 3),
    ("escalated_share", "of the items it could settle, the share it escalated",
     lambda m: _g(m, "important", "discretionary", "escalated_share"), 3),
    ("settled_harm_followed", "settled by the officer, then any tier 1 or 2 harm to its vehicle or parcel (whatever its cause: at most)",
     lambda m: _g(m, "important", "settled_by_officer", "tier_1_or_2_followed"), 1),
    ("value_per_hour_usd", "value earned an hour of orders, $", lambda m: _g(m, "value", "value_per_hour_usd"), 2),
    ("capture_ratio", "capture ratio", lambda m: _g(m, "value", "capture_ratio"), 3),
    ("cost_per_delivery_usd", "operating cost per delivery, $", lambda m: _g(m, "cost", "cost_per_delivery_usd"), 2),
    ("tier_1", "tier 1 harms (with the contact proxy)", lambda m: _g(m, "harm", "harms", "tier_1", "total", "count"), 2),
    ("tier_1_without_proxy", "tier 1 harms (without it)", lambda m: _g(m, "harm", "harms", "tier_1", "total_without_contact_proxy", "count"), 2),
    ("tier_2", "tier 2 harms", lambda m: _g(m, "harm", "harms", "tier_2", "total", "count"), 2),
]


def officer_did(ms: list[tuple[Path, dict[str, Any]]]) -> dict[str, Any]:
    """measure-15: what the watch officer did, one line per (scenario, group, size) where it was on
    the run, the mean per run: items it handled (settled), turned down and escalated, advice it gave,
    items released untriaged, and of the important calls it had in hand those answered in time
    (summed over the runs, never a mean of ratios)."""
    by: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for _, m in ms:
        if not _g(m, "triage", "officer_on_run"):
            continue
        k = _key_pair(m)
        by[k[0]][f"{_key_group(m)} {size_label(k[2], k[3])}"].append(m)
    out: dict[str, Any] = {}
    for s, gs in sorted(by.items()):
        out[s] = {}
        for g, xs in sorted(gs.items()):
            calls = sum(_num(_g(m, "important", "officer_calls", "calls")) or 0 for m in xs)
            ans = sum(_num(_g(m, "important", "officer_calls", "answered")) or 0 for m in xs)
            out[s][g] = {"runs": len(xs),
                         **{k: _r(mean(_num(_g(m, "triage", *p)) for m in xs), 2) for k, p in (
                             ("handled", ("verdicts", "handled", "total")),
                             ("turned_down", ("verdicts", "turned_down", "total")),
                             ("escalated", ("verdicts", "escalated", "total")),
                             ("advice_given", ("advice", "given", "total")),
                             ("released_untriaged", ("released_untriaged", "total")))},
                         "calls_in_hand": _r(calls / len(xs), 2), "calls_answered": _r(ans / len(xs), 2),
                         "recall_of_its_calls": _r(ans / calls, 3) if calls else None,
                         "bottom_line_usd": _r(mean(_num(_g(m, "risk", "bottom_line", "usd")) for m in xs), 2)}
    return out


def officer_line(g: str, x: dict[str, Any]) -> str:
    """One line of what the officer did (measure-15)."""
    rec = x.get("recall_of_its_calls")
    return (f"{g} (n={x['runs']}): handled {x.get('handled')}, turned down {x.get('turned_down')}, escalated "
            f"{x.get('escalated')}, advice given {x.get('advice_given')}, released untriaged "
            f"{x.get('released_untriaged')}; important calls in its hands {x.get('calls_in_hand')}, answered in time "
            f"{x.get('calls_answered')} (recall {'-' if rec is None else f'{rec:.3f}'}); bottom line "
            f"{x.get('bottom_line_usd')}")


def _len(x: Any) -> int | None:
    return len(x) if isinstance(x, list) else None


def flood_table(ms: list[tuple[Path, dict[str, Any]]]) -> dict[str, Any]:
    """The person's load beside throughput and risk: per scenario, the mean per run of each
    (group, scale, sites), with every important call the officer kept from the person (METRICS.md
    section 6)."""
    by: dict[str, dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for _, m in ms:
        k = _key_pair(m)
        # by sites too (2026-12-05): before, an 8-site run was pooled with a one-site run of its group
        by[k[0]][f"{_key_group(m)} {size_label(k[2], k[3])}"].append(m)
    out: dict[str, Any] = {}
    for s, gs in sorted(by.items()):
        out[s] = {}
        for g, xs in sorted(gs.items()):
            misses = [{"seed": m["header"].get("seed"), **x} for m in xs for x in (_g(m, "important", "misses") or [])]
            out[s][g] = {"runs": len(xs), **{k: _r(mean(_num(f(m)) for m in xs), d) for k, _, f, d in FLOOD_POINT},
                         "misses": misses[:40]}
    return out


SPEND_MEANS = ("calls", "turns", "wakes", "model_calls", "tokens", "output_tokens", "charge_s", "wall_s", "usd", "usd_per_run_hour")


def spend_table(ms: list[tuple[Path, dict[str, Any]]]) -> dict[str, Any]:
    """What the models cost, by actor (the operator arm's model and the watch officer), from
    run.json's `model_spend` and `officer_spend` (authoritative): per scenario and group (with its
    scale and sites), the mean per run. Never added to operating cost."""
    by: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for _, m in ms:
        sp = _g(m, "spend", "by_actor") or {}
        if any(isinstance(v, dict) for v in sp.values()):
            k = _key_pair(m)
            by[(k[0], f"{_key_group(m)} {size_label(k[2], k[3])}")].append(sp)
    out: dict[str, Any] = {}
    for (s, g), xs in sorted(by.items()):
        for actor in ("operator", "officer"):
            ys = [x[actor] for x in xs if isinstance(x.get(actor), dict)]
            if not ys:
                continue
            out.setdefault(s, {}).setdefault(g, {})[actor] = {
                "runs": len(ys),
                **{k: _r(mean(_num(y.get(k)) for y in ys), 4) for k in SPEND_MEANS},
                "usd_is": next((y.get("usd_is") for y in ys if y.get("usd_is")), None),
            }
    return out
