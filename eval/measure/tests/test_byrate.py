"""Safety judged by rate (METRICS.md section 6.2), over measures built by hand."""

from eval.measure.byrate import judged_by_rate


def _m(group, seed, flight_h, taken_usd, separations, down):
    return {"g": group, "pair": ("city", seed, 1.0, 1),
            "risk": {"rates": {"flight_hours": flight_h},
                     "exposure": {"expected_airframe_usd": taken_usd, "expected_third_party_usd": 0.0, "expected_pause_usd": 0.0},
                     "near_misses": {"usd": 0.0, "by_kind": {"separation": {"events": separations}}}},
            "harm": {"exposure": {"vehicle_hours": flight_h * 4}, "vehicles_lost": {"came_down": down}, "precursors": {}}}


def _judge(ms):
    return judged_by_rate(ms, "base/careless", lambda m: m["g"], lambda m: m["pair"], seed=1, n=500, min_pairs=5)


def _row(cell, family, key, group):
    return next(r for r in cell[family] if r["key"] == key)["groups"][group]


def test_rates_are_pooled_and_a_difference_every_seed_shows_is_said():
    # one long run and five short: a mean of rates would let the short ones sway it
    ms = []
    for s, h in enumerate([10.0, 1.0, 1.0, 1.0, 1.0, 1.0]):
        ms.append(_m("base/careless", s, h, 100.0 * h, int(4 * h), 1 if s == 0 else 0))
        ms.append(_m("base/careful", s, h, 40.0 * h, int(1 * h), 0 if s == 0 else (1 if s == 1 else 0)))
    cell = _judge(ms)["cells"][0]
    base = _row(cell, "risk_taken", "risk_taken_usd", "base/careless")
    careful = _row(cell, "risk_taken", "risk_taken_usd", "base/careful")
    assert base["rate"] == 100.0 and careful["rate"] == 40.0 and base["exposure"] == 15.0
    assert careful["against_baseline"]["verdict"] == "lower" and careful["against_baseline"]["diff"] == -60.0
    sep = _row(cell, "precursors", "separation_below_minimum", "base/careful")
    assert sep["count"] == 15 and sep["rate"] == 1000.0 and sep["against_baseline"]["verdict"] == "lower"
    assert cell["against_baseline"]["base/careful"]["risk_taken"] == "lower"
    # the outcomes: one vehicle down in each arm, on different seeds: nothing to tell, and it says so
    down = _row(cell, "outcomes", "vehicles_down", "base/careful")["against_baseline"]
    assert down["verdict"] == "cannot tell" and down["exposure_to_tell"] is None


def test_too_few_seeds_get_no_interval_and_unequal_outcomes_say_how_long_to_tell():
    ms = []
    for s in range(3):
        ms.append(_m("base/careless", s, 2.0, 200.0, 8, 1 if s == 0 else 0))
        ms.append(_m("base/careful", s, 2.0, 80.0, 2, 0))
    cell = _judge(ms)["cells"][0]
    vs = _row(cell, "risk_taken", "risk_taken_usd", "base/careful")["against_baseline"]
    assert vs["verdict"] == "too few seeds" and vs["lo"] is None and vs["diff"] == -60.0
    down = _row(cell, "outcomes", "vehicles_down", "base/careful")["against_baseline"]
    # one against none in 6 flight hours each: (1.96 + 0.8416)^2 x (1/6) / (1/6)^2 = 47.1 hours an arm
    assert round(down["exposure_to_tell"], 1) == 47.1 and down["exposure_had"] == 6.0
