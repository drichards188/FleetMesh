"""The attention knobs (attention-cost.md section 8's first-draft defaults), in one place: the
oversight measures, the reading proxy and the report header all read them from here."""

KNOBS = {
    "window_s": 300,
    # the minimum read time of a card: max(floor, base + words / rate) (attention-cost.md section 3)
    "min_view_base_s": 2.0,
    "min_view_floor_s": 3.0,
    "read_words_per_s": 4.0,
    "saturation_rho": 0.7,
    "underload_rho": 0.3,
    "item_budget_per_h": 6,
    "item_ceiling_per_h": 12,
    "flood_window_s": 600,
    "flood_start_items": 10,
    "flood_end_items": 5,
    "standing_fraction": 0.5,
    "streak_len": 8,
}

# measure-10's judgements, stated in every report's header knobs (METRICS.md sections 2.9 and 3.10)
#
# the penalty list scaled low, as set and high: the net value recomputed from the same logs (a
# penalty is linear in its list, a cap scaled with its rate), because most penalties are
# judgements (sim/prices.toml marks which)
PENALTY_SCALES = {"low": 0.5, "central": 1.0, "high": 2.0}
# an important call reaches the person only with this long left to act on it before its deadline,
# its end or the harm it came before: the slower of the scripts' handling times (10 s and 30 s), a
# judgement. More than the officer's `before_expiry_s` margin, so an order the officer releases at
# its deadline has not reached the person in time
CALL_ACT_MIN_S = 30.0
# a harm event's warning: an item on its vehicle or parcel that appeared at most this long before it
CALL_LAG_MAX_S = 900.0
# one harm event: harms on one vehicle (or one parcel) within this of the first are the same event
HARM_MERGE_S = 900.0

KNOBS.update({"penalty_scales": PENALTY_SCALES, "call_act_min_s": CALL_ACT_MIN_S, "call_lag_max_s": CALL_LAG_MAX_S,
              "harm_merge_s": HARM_MERGE_S})
