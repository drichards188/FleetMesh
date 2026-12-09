"""The main menu's list and what a start may ask for (eval/launcher.py): only the delivery
scenarios in sim/scenarios and the options scripts/scenario.sh takes, each checked before
anything reaches a command line."""

import pytest

from eval import launcher as L

NAMES = ["harbour-city", "wind-event", "coastal-boat", "harbour-city-day", "harbour-city-marine-layer", "wind-event-stakes", "wing-doordash",
         "fault-link-loss", "fault-gnss-degraded", "fault-gnss-spoof", "fault-motor-loss", "fault-common-mode",
         "fault-battery-gap", "fault-failed-delivery", "fault-hub-outage", "fault-obstacle", "fault-restriction",
         "fault-fog", "fault-tower-outage", "harbour-city-drawn"]


@pytest.fixture(scope="module")
def entries():
    return [e for e in L.catalog() if e["kind"] == "scenario"]


def by_id(entries, sid):
    return next(e for e in entries if e["id"] == sid)


def test_the_menu_lists_the_delivery_scenarios_in_their_order(entries):
    assert [e["id"] for e in entries] == NAMES
    assert entries[0]["default"] and not any(e["default"] for e in entries[1:])
    for e in entries:
        assert e["runnable"] and e["title"] and e["brief"] and e["summary"]["bullets"]
        assert e["cli"] == f"make start SCENARIO={e['id']}"
    # each is filed under its scenario.toml's group; the menu shows the groups in this order
    assert list(dict.fromkeys(e["group"] for e in entries)) == ["Harbour city", "Wind and water", "Demo", "Faults"]


def test_each_scenario_offers_its_sizes_rates_and_procedures(entries):
    for e in entries:
        assert [k["scale"] for k in e["scales"]] == list(L.SCALES)
        sizes = [k["vehicles"] for k in e["scales"]]
        assert sizes[0] == e["vehicles"] and sizes == sorted(sizes, reverse=True) and sizes[-1] >= 1
        assert e["rate"] in e["rates"]
        if e["id"] == "wing-doordash":
            # its own policy file: no other on offer, and a start leaves POLICY to the scenario
            assert (e["policy"], e["policies"]) == ("own", ["own"])
            assert "POLICY" not in L.launch_env({}, 5173, L.validate_start({"scenario": e["id"]}, entries), e)
        else:
            assert e["policy"] == "standard" and set(e["policies"]) == {"standard", "strict"}


def test_the_open_world_comes_last_when_it_runs_here():
    world = [e for e in L.catalog() if e["kind"] == "open_world"]
    if L.sitl_built():
        assert world and L.catalog()[-1]["kind"] == "open_world"
    else:
        assert not world


def test_a_start_takes_only_what_the_scenario_offers(entries):
    c = L.validate_start({"scenario": "harbour-city", "scale": 0.25, "policy": "strict"}, entries)
    assert (c.kind, c.scale, c.rate, c.policy) == ("scenario", 0.25, 1, "strict")
    assert L.command(c) == ["scripts/scenario.sh", "harbour-city"]
    assert L.cli_text(c, by_id(entries, "harbour-city")) == "make start SCENARIO=harbour-city SCALE=0.25 POLICY=sim/policy-strict.toml"
    d = L.validate_start({"scenario": "wind-event"}, entries)
    assert (d.scale, d.rate, d.policy) == (1.0, by_id(entries, "wind-event")["rate"], "standard")
    assert L.cli_text(d, by_id(entries, "wind-event")) == "make start SCENARIO=wind-event"


@pytest.mark.parametrize(
    "body",
    [
        {"scenario": "no-such"},
        {"scenario": "../harbour-city"},
        {"scenario": "harbour-city", "scale": 0.3},
        {"scenario": "harbour-city", "scale": True},
        {"scenario": "harbour-city", "rate": 5},
        {"scenario": "harbour-city", "policy": "sim/other.toml"},
        {"scenario": "harbour-city", "operator": "live"},
        {"scenario": "harbour-city", "replace": "yes"},
        ["harbour-city"],
    ],
)
def test_a_start_outside_the_menu_is_refused(entries, body):
    with pytest.raises(L.BadRequest):
        L.validate_start(body, entries)


def test_a_launch_runs_its_own_choice_whatever_the_shell_exported(entries):
    e = by_id(entries, "harbour-city")
    shell = {"PATH": "/bin", "SCALE": "4", "FLEETMESH_RATE": "9", "POLICY": "x", "FLEETMESH_SCENARIO_DIR": "elsewhere", "MAKEFLAGS": "-j"}
    env = L.launch_env(shell, 5173, L.validate_start({"scenario": "harbour-city"}, entries), e)
    assert env["PATH"] == "/bin" and env["FLEETMESH_WEB"] == "0" and env["FLEETMESH_WEB_PORT"] == "5173"
    assert "SCALE" not in env and "FLEETMESH_SCENARIO_DIR" not in env and "MAKEFLAGS" not in env
    assert env["FLEETMESH_RATE"] == f"{e['rate']:g}" and env["POLICY"] == "sim/policy.toml"
    quarter = L.launch_env(shell, 5173, L.validate_start({"scenario": "harbour-city", "scale": 0.25, "policy": "strict"}, entries), e)
    assert quarter["SCALE"] == "0.25" and quarter["POLICY"] == "sim/policy-strict.toml"


def test_the_ai_choice_is_only_a_cli_installed_here(entries, monkeypatch):
    for e in entries:
        assert e["ai"] == "none" and e["ais"][0] == "none"
        assert set(e["ais"]) <= {"none", "claude", "codex"}
    e = dict(by_id(entries, "harbour-city"), ais=["none", "claude"])
    c = L.validate_start({"scenario": "harbour-city", "ai": "claude"}, [e])
    assert c.ai == "claude"
    assert L.cli_text(c, e) == "make start SCENARIO=harbour-city AI=claude"
    env = L.launch_env({"FLEETMESH_OFFICER": "codex", "AI": "codex"}, 5173, c, e)
    assert env["FLEETMESH_OFFICER"] == "claude" and "AI" not in env
    none = L.launch_env({"FLEETMESH_OFFICER": "codex"}, 5173, L.validate_start({"scenario": "harbour-city"}, [e]), e)
    assert "FLEETMESH_OFFICER" not in none, "a shell's officer never rides along"
    with pytest.raises(L.BadRequest):
        L.validate_start({"scenario": "harbour-city", "ai": "codex"}, [e])


def test_a_fast_clock_runs_the_scenario_in_the_simulator_serving_the_bridges_port(monkeypatch, tmp_path):
    binary = tmp_path / "fleetmesh-headless"
    binary.write_text("")
    monkeypatch.setattr(L, "HEADLESS_BIN", binary)
    entries = L.catalog()
    e = by_id(entries, "harbour-city")
    assert e["clocks"] == ["real", "fast"] and e["clock"] == "real"
    c = L.validate_start({"scenario": "harbour-city", "clock": "fast", "scale": 0.5, "policy": "strict"}, entries)
    assert L.command(c, 8765, "r1")[1:] == [
        "-m", "eval.headless.run", "harbour-city", "--arm", "silent", "--serve", "8765", "--out", "logs/served/r1",
        "--scale", "0.5", "--policy", "sim/policy-strict.toml",
    ]
    assert L.cli_text(c, e).startswith(".venv/bin/python -m eval.headless.run harbour-city --arm silent --serve 8765")
    # the simulator is not built: only the real clock is offered, and fast is refused
    monkeypatch.setattr(L, "HEADLESS_BIN", tmp_path / "absent")
    entries = L.catalog()
    assert by_id(entries, "harbour-city")["clocks"] == ["real"]
    with pytest.raises(L.BadRequest):
        L.validate_start({"scenario": "harbour-city", "clock": "fast"}, entries)
