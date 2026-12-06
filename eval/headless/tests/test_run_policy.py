"""The policy override writer (eval/headless/run.py `--set`): the key must exist, the value keeps
its type, the copy keeps the original's text where it can, and it always parses to exactly the
original with the overrides applied."""

from __future__ import annotations

import tomllib

import pytest

from eval.headless import REPO
from eval.headless.run import (PolicyOverrideError, apply_overrides, dumps_toml, parse_overrides, parse_value,
                               set_path)

POLICY = (REPO / "sim" / "policy.toml").read_text()


def expect(base: str, **sets):
    data = tomllib.loads(base)
    for k, v in sets.items():
        set_path(data, k.replace("__", "."), v)
    return data


def test_values_read_as_toml_or_as_a_bare_string():
    assert parse_value("0.85") == 0.85
    assert parse_value("true") is True
    assert parse_value("ask_safe") == "ask_safe"
    assert parse_value('"ask_go"') == "ask_go"
    assert parse_value('["A", "B"]') == ["A", "B"]
    assert parse_overrides(["risk.marginal_from=0.85", "x.y = 3"]) == {"risk.marginal_from": 0.85, "x.y": 3}
    with pytest.raises(PolicyOverrideError):
        parse_overrides(["no-equals"])
    with pytest.raises(PolicyOverrideError):
        parse_overrides(["a..b=1"])


def test_a_number_in_a_table_is_edited_in_place_and_comments_are_kept():
    text, data, how = apply_overrides(POLICY, {"risk.marginal_from": 0.85})
    assert how == "edited"
    assert data["risk"]["marginal_from"] == 0.85
    assert tomllib.loads(text) == data
    assert "# FleetMesh DRAFT policy" in text
    assert text.count("\n") == POLICY.count("\n")


def test_a_nested_table_and_a_multiline_array():
    sets = {"risk.class.cargo_only.marginal": "ask_safe", "risk.codes": ["WX_GUST_LIMIT_MARGINAL"]}
    text, data, how = apply_overrides(POLICY, sets)
    assert how == "edited"
    assert data["risk"]["class"]["cargo_only"]["marginal"] == "ask_safe"
    assert data["risk"]["class"]["people_near"]["marginal"] == "ask_safe"  # untouched, as it was
    assert data["risk"]["class"]["passengers"]["marginal"] == "stop"
    assert data["risk"]["codes"] == ["WX_GUST_LIMIT_MARGINAL"]
    assert tomllib.loads(text) == data
    assert "Rules 12 (docs/design/risk-matrix.md section 4)" in text


def test_an_inline_table_member_is_written_out_again():
    text, data, how = apply_overrides(POLICY, {"rules.delivery.energy.reserve_pct.copter": 30.0,
                                               "officer.handle.turn_down.codes": []})
    assert data["rules"]["delivery"]["energy"]["reserve_pct"]["copter"] == 30.0
    assert data["officer"]["handle"]["turn_down"]["codes"] == []
    assert tomllib.loads(text) == data
    assert how in ("edited", "rewritten")


def test_an_array_of_tables_by_index():
    base = 'a = 1\n\n[[tier]]\nname = "x"\ntier = "auto"\n\n[[tier]]\nname = "y"\ntier = "auto"  # c\n'
    text, data, how = apply_overrides(base, {"tier.1.tier": "human"})
    assert how == "edited"
    assert data["tier"][1]["tier"] == "human" and data["tier"][0]["tier"] == "auto"
    assert "# c" in text
    assert tomllib.loads(text) == data


def test_a_missing_key_is_refused_unless_set_new():
    with pytest.raises(PolicyOverrideError, match="no risk.nonesuch"):
        apply_overrides(POLICY, {"risk.nonesuch": 1})
    text, data, _ = apply_overrides(POLICY, {"risk.nonesuch": 1, "brand.new.key": "v"}, allow_new=True)
    assert data["risk"]["nonesuch"] == 1 and data["brand"]["new"]["key"] == "v"
    assert tomllib.loads(text) == data


def test_the_type_is_kept():
    with pytest.raises(PolicyOverrideError, match="is a number"):
        apply_overrides(POLICY, {"risk.marginal_from": "high"})
    with pytest.raises(PolicyOverrideError, match="whole number"):
        apply_overrides(POLICY, {"approval.expire_s": 12.5})
    _, data, _ = apply_overrides(POLICY, {"risk.marginal_from": 1})
    assert data["risk"]["marginal_from"] == 1.0 and isinstance(data["risk"]["marginal_from"], float)
    with pytest.raises(PolicyOverrideError):
        apply_overrides(POLICY, {"risk.marginal_from.deeper": 1})


def test_the_writer_round_trips_the_whole_policy():
    data = tomllib.loads(POLICY)
    assert tomllib.loads(dumps_toml(data)) == data


def test_the_drain_is_the_longest_due_window_the_demand_can_give(tmp_path):
    from eval.headless.run import default_drain_s, orders_end_s

    (tmp_path / "scenario.toml").write_text('dispatch = "d.toml"\n')
    (tmp_path / "d.toml").write_text('[demand]\nuntil_s = 1200\npriority_mix = [0.5, 0.5, 0.0, 0.0]\n'
                                     '[demand.due_by_hub]\nhub-a = 4000\n')
    drain, why = default_drain_s(tmp_path)
    assert drain == 4000.0 and "due_by_hub hub-a" in why
    assert orders_end_s(tmp_path, 3600.0) == 1200.0, "orders stop at the demand's own end when it has one"
    (tmp_path / "d.toml").write_text('[demand]\npriority_mix = [0.0, 0.0, 1.0, 0.0]\n')
    drain, why = default_drain_s(tmp_path)
    assert drain == 1800.0 and "urgent" in why, "the price list's due time for the classes drawn"


def test_the_drain_ends_at_the_last_miss_time_of_an_order_in_the_window():
    from eval.headless.run import last_miss_s

    parcels = {"parcels": [
        {"id": "a", "ready_s": 100.0, "due_s": 3700.0, "job": {"due_s": 3700.0}},
        {"id": "b", "ready_s": 3500.0, "due_s": 5300.0, "job": {"due_s": 5300.0, "miss_after_s": 60.0}},
        {"id": "c", "ready_s": 3700.0, "due_s": 9000.0, "job": {"due_s": 9000.0}},   # after the window
    ]}
    assert last_miss_s(parcels, 3600.0) == 5360.0, "b's due time and its miss allowance; c is not in it"
    assert last_miss_s({"parcels": []}, 3600.0) == 3600.0
    assert last_miss_s({"parcels": [{"ready_s": 10.0}]}, 3600.0) is None, "no due time: keep the whole window"


def test_the_regime_carries_the_worlds_hazards_and_says_which_rates_are_assumed(tmp_path):
    from eval.headless.run import disruption_regime

    (tmp_path / "scenario.toml").write_text('events = "events.toml"\n')
    (tmp_path / "events.toml").write_text('[[hazard]]\nid = "motor"\ntype = "motor_loss"\nper = "flight_hour"\n'
                                          'rate = 1e-5\ncompress = 100\nbasis = "assumed"\n'
                                          '[[hazard]]\nid = "fog-low-strike"\ntype = "fog_low_strike"\nrate = 0\n')
    world = tmp_path / "world.toml"
    world.write_text('[[hazard]]\nid = "wind-upset"\ntype = "wind_upset"\nrate = 0.09\nbasis = "derived"\n'
                     'rate_low = 0.03\nrate_high = 0.3\nwhen = { gust_above_mps = 11.0 }\n'
                     '[[hazard]]\nid = "fog-low-strike"\ntype = "fog_low_strike"\nrate = 0.6\nbasis = "judgement"\n')
    r = disruption_regime(tmp_path, str(world))
    by = {h["id"]: h for h in r["hazards"]}
    assert set(by) == {"motor", "wind-upset"}, "the scenario's rate 0 turns the world's fog strike off"
    assert by["wind-upset"]["from"] == "world" and by["wind-upset"]["rate_high"] == 0.3
    assert r["compression"] == ["motor drawn at 100 times an assumed rate"]
    assert r["assumed_rates"] == ["motor (assumed)"]
    assert disruption_regime(tmp_path, "off")["world_hazards"].startswith("off")
