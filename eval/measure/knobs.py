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
