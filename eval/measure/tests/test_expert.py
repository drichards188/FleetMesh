"""The page for experts (METRICS.md section 6.1) and the held items the person never looked at
(section 3.9, measure-6)."""

from types import SimpleNamespace

import pytest

from eval.measure.expert import FIELDS, collect, finding, html_expert, officer_of, paired, text_expert
from eval.measure.flood import unread_at_deadline
from eval.measure.model import Item

from .test_flood import officer_run


def held(key: str, reached: float, outcome: str, end: float) -> Item:
    return Item(key=key, cls="held", kind="deliver", codes=[], risk_class=None, t_s=reached - 5, reached_s=reached,
                deadline_s=end, outcome=outcome, outcome_s=end)


def test_an_item_left_unread_is_the_persons_capacity_and_one_read_and_left_is_not():
    m = SimpleNamespace(end_s=3600.0, items=[
        held("intent:1", 100, "reject", 130),      # decided
        held("intent:2", 200, "expired", 260),     # read and left to its deadline
        held("intent:3", 300, "expired", 360),     # never got to
        held("intent:4", 400, "went_on", 460),     # never got to; went on by policy
        held("intent:5", 500, "withdrawn", 520),   # left before its deadline: not counted
        held("intent:6", 3590, "open", 3600),      # still waiting at the end: not counted
    ])
    looks = [{"t_s": 130, "item": "intent:1", "action": "reject"}, {"t_s": 210, "item": "intent:2", "action": "leave"},
             {"t_s": 365, "item": "intent:3", "action": "leave", "dropped": "left the Inbox before the decision"}]
    assert unread_at_deadline(m, looks) == {"items": 2, "of": 4, "share": 0.5}
    assert unread_at_deadline(m, [])["share"] is None, "no arm records: not known"


def test_the_page_groups_by_size_and_officer_and_says_what_it_shows(tmp_path):
    officer_run(tmp_path / "a")
    data = collect([tmp_path])
    (g,) = data["groups"]
    assert (g["officer"], g["operator_arm"], g["sites"], g["runs"]) == ("fake", "careful", 1, 1)
    # measure-12: the fixture holds no important call (ordinary holds, notices, a pack drained on the
    # ground): the decision-alert recall is empty, never a number
    assert g["cards_per_hour"]["mean"] == 2.0 and g["recall"]["mean"] is None
    page = html_expert(data, {"config": {"config_file": "b.toml", "out": "logs/x", "seeds": [11]}})
    for part in ("How to read the figures", "Scenario harbour-city", "with the scripted officer",
                 "Important calls that did not reach the person", "What the officer cost",
                 "What this does and does not show", "The person is a script, not a human", "Runs and how to repeat them",
                 "python -m eval.headless.batch --config b.toml"):
        assert part in page, part
    assert "—" not in page and "<script" not in page
    assert "careful+fake-officer" in text_expert(data)


def test_the_page_leads_with_the_schedule_and_groups_by_a_disruption(tmp_path):
    import json

    from .test_shortfall import run

    run(tmp_path / "a")
    hit = run(tmp_path / "b")
    rj = json.loads((hit / "run.json").read_text())
    (hit / "run.json").write_text(json.dumps({**rj, "disruption": {"type": "motor-loss", "seed": 11}}))
    data = collect([tmp_path])
    assert sorted(g["scenario"] for g in data["groups"]) == ["harbour-city", "harbour-city, disruption motor-loss"]
    g = data["groups"][0]
    total = (g["captured_share"]["mean"] or 0) + sum(x["mean"] or 0 for x in g["shortfall"].values())
    assert total == pytest.approx(1.0, abs=1e-3), "captured and the causes are the whole schedule"
    page = html_expert(data)
    section = page.index("<h2>Scenario harbour-city</h2>")
    assert page.index("<h3>Where the schedule went</h3>", section) < page.index("<h3>Throughput, risk", section)
    assert "<svg" in page and "lost to a decision not to send" in page
    assert "Scenario harbour-city, disruption motor-loss" in page and "What decisions can be worth here" in page
    # money never alone: the net under three penalty lists and the harms in one table; no margin
    money = page[page.index("<h3>Value, penalties and harm</h3>", section):]
    money = money[:money.index("</table>")]
    assert "penalties halved" in money and "penalties doubled" in money and "tier 2 harms" in money
    assert "tier 1 harms" in money and "medical not delivered" in money and "margin" not in money.lower()
    # measure-12: harm priced as an expected cost, its judgements named, the bottom line with its range
    assert "Harm is priced with judgements, and the penalties are partly judgements" in page
    assert "bottom line, judged lines halved" in money and "bottom line, judged lines doubled" in money
    for part in ("person, decision or stop: at least", "penalties (own line)", "Ratios past published practice",
                 "Rare faults are compressed", "seeds 11 to 13", "Decision losses leak",
                 "What the script does with the officer"):
        assert part in page, part


def test_a_run_that_did_not_finish_is_left_out_and_nothing_is_written_beside_the_runs(tmp_path):
    import json

    officer_run(tmp_path / "a")
    stopped = officer_run(tmp_path / "b")
    rj = json.loads((stopped / "run.json").read_text())
    (stopped / "run.json").write_text(json.dumps({**rj, "ok": False, "error": "stopped by SIGTERM", "seed": 99}))
    data = collect([tmp_path / "a", tmp_path / "b"], measures_dir=tmp_path / "m")
    assert data["groups"][0]["runs"] == 1 and [x["error"] for x in data["excluded"]] == ["stopped by SIGTERM"]
    assert "Runs left out" in html_expert(data) and "stopped by SIGTERM" in html_expert(data)
    assert not list(tmp_path.glob("[ab]/**/measures.json")) and len(list((tmp_path / "m").iterdir())) == 2


def test_a_chart_is_titled_with_its_finding_on_the_same_seeds():
    lines = {"the person alone": [(54.0, 36.0), (348.0, 250.0)], "with the AI officer": [(54.0, 35.0), (180.0, 100.0)]}
    t = finding("Cards an hour", "num", 0, lines, [("with the AI officer", 180.0, 200.0, 80.0, [11, 12])])
    assert t == ("Cards an hour, 54 to 348 vehicles: the person alone 36 to 250; with the AI officer 35 to 100. "
                 "Against the person alone on the same seeds: with the AI officer -60% at 180 vehicles (seeds 11, 12)")
    share = finding("Recall", "share", 2, {"a": [(10.0, 1.0)], "b": [(10.0, 0.95)]}, [("b", 10.0, 1.0, 0.95, [11])])
    assert share.endswith("b -0.05 at 10 vehicles (seed 11)")
    few = finding("Tier 1 harms", "num", 1, {"a": [(10.0, 2.0)]}, [("b", 10.0, 2.0, 1.0, [11])])
    assert few.endswith("b -1.0 at 10 vehicles (seed 11)"), "a small count changes by a difference, not a percentage"
    assert officer_of("careful+officer-items") == ("careful", "ai-items") and officer_of("careful") == ("careful", "none")


def test_an_officer_is_set_against_the_person_alone_on_its_own_seeds():
    def run(officer: str, seed: int, cards: float) -> dict:
        values = {k: None for k, *_ in FIELDS} | {"vehicles": 54.0, "cards_per_hour": cards, "tier_1": 1.0, "tier_2": 0.0}
        return {"scenario": "s", "variant": "base", "operator_arm": "careful", "officer": officer, "scale": 1.0,
                "sites": 1, "seed": seed, "values": values}
    # the person alone ran seed 13 too, a busier one; the officer did not
    (p,) = paired([run("none", 11, 30.0), run("none", 12, 40.0), run("none", 13, 90.0), run("ai", 11, 10.0),
                   run("ai", 12, 20.0)])
    assert (p["officer"], p["seeds"], p["vehicles"]) == ("ai", [11, 12], 54.0)
    assert p["cards_per_hour"] == {"alone": 35.0, "with": 15.0, "n": 2, "each": [
        {"seed": 11, "alone": 30.0, "with": 10.0}, {"seed": 12, "alone": 40.0, "with": 20.0}]}, "under five: each pair"
    assert p["harms"]["with"] == 1.0
