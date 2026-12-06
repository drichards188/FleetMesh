"""The watch officer's triage in batches, its standing verdict on an alert that comes back, and the
update that lists everything waiting for it (2026-12-05; bd fleetmesh-ic4.8, fleetmesh-921):
agents/watch/wake.py, agents/watch/repeats.py, agents/watch/picture.py, agents/watch_officer.py."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import watch_officer as w  # noqa: E402
from watch.picture import render_waiting, waiting_of  # noqa: E402
from watch.repeats import Rulings  # noqa: E402
from watch.wake import Budgets, Waker  # noqa: E402

T0 = 1_000_000.0


def item(key: str, cls: str = "held", at: float = 0.0, deadline: float = 60.0, kind: str = "deliver") -> dict:
    return {"kind": "triage.item", "item": key, "class": cls, "item_kind": kind, "t": T0 + at,
            "deadline_t": T0 + at + deadline}


def started(b: Budgets | None = None) -> Waker:
    wk = Waker(b or Budgets(heartbeat_s=0))
    assert wk.due(T0 - 100).reason == "start"
    return wk


def first_wake(wk: Waker, frm: float, to: float, step: float = 1.0):
    t = frm
    while t <= to:
        got = wk.due(T0 + t)
        if got is not None:
            return t, got
        t += step
    return None, None


def test_items_wait_for_their_batch_and_one_wake_takes_them_all():
    wk = started()
    wk.add([item("intent:1", at=0)], T0)
    wk.add([item("intent:2", at=8)], T0 + 8)
    wk.add([item("alert:a", cls="alert", at=9, deadline=90, kind="lost_link")], T0 + 9)
    t, wake = first_wake(wk, 0, 100)
    assert t == 20, "the first held order's 20 s batch"
    assert {c["item"] for c in wake.changes} == {"intent:1", "intent:2", "alert:a"}, "everything waiting goes"
    assert first_wake(wk, 21, 200) == (None, None), "and nothing is left to wake for"


def test_an_alert_waits_longer_and_a_deadline_brings_the_wake_forward():
    wk = started()
    wk.add([item("alert:a", cls="alert", at=0, deadline=90, kind="not_moving")], T0)
    assert wk.next_check(T0 + 1) == T0 + 45
    assert first_wake(wk, 0, 100)[0] == 45
    wk = started()
    # an order that must reach the person 40 s from now: woken 30 s before that
    wk.add([item("intent:9", at=0, deadline=40)], T0)
    assert first_wake(wk, 0, 100)[0] == 10


def test_an_item_that_left_wakes_nothing_and_a_return_is_never_held_back():
    wk = started()
    wk.add([item("intent:1", at=0)], T0)
    wk.add([{"kind": "triage.gone", "item": "intent:1", "t": T0 + 5}], T0 + 5)
    assert first_wake(wk, 0, 100) == (None, None)
    wk = started()
    wk.add([item("alert:f", cls="alert", at=0, deadline=90, kind="fleet_conflict")], T0)
    assert first_wake(wk, 0, 100)[0] == 45
    # it came back a minute later: a decision again, not a repeat held for five minutes
    wk.add([item("alert:f", cls="alert", at=120, deadline=90, kind="fleet_conflict")], T0 + 120)
    assert first_wake(wk, 120, 300)[0] == 165


def test_a_batch_of_nothing_wakes_as_any_trigger_does():
    wk = started(Budgets(heartbeat_s=0, triage_batch_s=0, triage_batch_alert_s=0, triage_lead_s=0))
    wk.add([item("intent:1", at=0)], T0)
    assert first_wake(wk, 0, 100)[0] == 3, "the 3 s coalesce"


def test_a_ruling_stands_for_its_alert_within_the_window():
    r = Rulings(window_s=600)
    ch = item("alert:x", cls="alert", at=0, deadline=90, kind="fleet_conflict")
    r.seen(ch)
    assert r.standing(ch, T0) is None, "no ruling yet: the model decides"
    r.record({"item": "alert:x", "verdict": "handled", "note": "automation keeps them apart"}, T0 + 10)
    got = r.standing(item("alert:x", cls="alert", at=100, kind="fleet_conflict"), T0 + 100)
    assert got["verdict"] == "handled" and "Repeat of alert:x" in got["note"] and "automation keeps" in got["note"]
    assert r.standing(item("alert:x", cls="alert", at=700, kind="fleet_conflict"), T0 + 700) is None, "past the window"
    assert r.standing(item("alert:x", cls="alert", at=100, kind="lost_link"), T0 + 100) is None, "another kind"
    assert r.standing(item("intent:4", at=100), T0 + 100) is None, "never a held order"
    r.record({"item": "alert:y", "verdict": "escalated", "note": "n", "recommendation": "Recall DRONE 4\n- why"}, T0)
    got = r.standing(item("alert:y", cls="alert", at=60, kind="nav_monitor"), T0 + 60)
    assert got["verdict"] == "escalated" and got["recommendation"].split("\n")[0] == "Recall DRONE 4"
    r.record({"item": "alert:z", "verdict": "turned_down", "note": "n"}, T0)
    assert r.standing(item("alert:z", cls="alert", at=60), T0 + 60) is None
    r.applied("alert:x")
    assert r.counts() == {"alerts_ruled": 2, "repeats_settled": 1}
    assert "—" not in got["note"] + got["recommendation"]


def inbox() -> dict:
    def held(n, codes, dl):
        return {"id": n, "kind": "deliver", "uids": [n], "source": {"kind": "agent", "id": "dispatcher"},
                "checks": [{"outcome": "hold", "codes": codes}],
                "triage": {"stage": "with_officer", "item": f"intent:{n}", "deadline_t": T0 + dl}}
    return {"pending": [held(1, ["WX_GUST_LIMIT_MARGINAL"], 50), held(2, ["WX_GUST_LIMIT_MARGINAL"], 40),
                        held(3, ["NAV_DEGRADED_ACCURACY"], 30), {"id": 4, "kind": "pickup", "triage": {"stage": "escalated"}}],
            "alerts": [{"id": "lost_link:7", "kind": "lost_link", "uid": 7, "callsign": "DRONE 7", "severity": "medium",
                        "detail": "no heartbeat", "triage": {"stage": "with_officer", "item": "alert:lost_link:7",
                                                             "deadline_t": T0 + 80}}],
            "incidents": [{"id": "weather@hub-a", "family": "weather", "hub": "hub-a", "held": 3, "alerts": 0,
                           "waiting": ["intent:1", "intent:2"], "items": [], "codes": ["WX_GUST_LIMIT_MARGINAL"],
                           "others": ["intent:3"]}],
            "recommended_plays": [], "plays": []}


def test_the_update_lists_everything_waiting_by_pattern():
    assert [x["item"] for x in waiting_of(inbox())] == ["intent:3", "intent:2", "intent:1", "alert:lost_link:7"]
    text = render_waiting(inbox(), T0)
    lines = text.split("\n")
    assert lines[0].startswith("Waiting for your verdict now: 4 items")
    # bd fleetmesh-enc: the items within 45 s of their deadline are named first, soonest first
    assert lines[1].startswith("Due first (deadline within 45 s)") and lines[1].endswith(": intent:3, intent:2")
    assert lines[2].startswith("Pattern weather@hub-a:") and "NOT of this cause at this hub" in lines[2]
    assert lines[3].startswith("- intent:2") and lines[4].startswith("- intent:1")
    assert lines[5] == "Not part of a pattern (each on its own):"
    assert lines[6].startswith("- intent:3") and "30 s to its deadline" in lines[6]
    # rules 22: what waiting costs its parcel is on the line, as the card shows it
    staked = inbox()
    staked["pending"][2]["stake"] = {"line": "connection: 12 min to its cut-off; $6.80 at stake, $15.00 more if it is missed"}
    assert "at stake: connection: 12 min to its cut-off" in render_waiting(staked, T0).split("\n")[6]
    assert "at stake" not in text, "no stake, no line"
    flat = render_waiting(inbox(), T0, patterns=False)
    assert "Pattern" not in flat and len(flat.split("\n")) == 6
    assert "Due first" not in render_waiting(inbox(), T0 - 60), "a minute earlier nothing is near its deadline"
    assert render_waiting({"pending": [], "alerts": []}, T0) is None and render_waiting(None, T0) is None
    assert "—" not in text


def test_item_by_item_the_prompt_has_no_patterns():
    full = w.build_prompt("brief")
    items = w.build_prompt("brief", patterns=False)
    assert "## Incidents and plays" in full and "## Incidents and plays" not in items
    assert "recommend no play" in items and "## The situation summary" in items and "## Situation brief" in items
    assert "Waiting for your verdict now" in full and "—" not in full


def test_both_drivers_batch_as_the_policy_says():
    """Rules 28: `[officer.wake]` in the run's policy sets the triage batching (get_policy's answer
    or the policy file); a figure given by hand wins; a policy without it changes nothing."""
    from watch.wake import policy_wake, with_policy_wake

    pol = {"officer": {"wake": {"batch_held_s": 20, "batch_alert_s": 60, "lead_s": 130}}}
    want = {"triage_batch_s": 20.0, "triage_batch_alert_s": 60.0, "triage_lead_s": 130.0}
    assert policy_wake(pol) == want and policy_wake({"t": 1.0, "policy": pol}) == want
    b = Budgets()
    assert with_policy_wake(b, {"policy": pol}, {"triage_lead_s": 45.0}) == {"triage_batch_s": 20.0,
                                                                            "triage_batch_alert_s": 60.0}
    assert (b.triage_batch_alert_s, b.triage_lead_s) == (60.0, Budgets.triage_lead_s)
    b = Budgets()
    assert with_policy_wake(b, {"officer": {"agent": "agent-watch"}}) == {} and b == Budgets()
    # the live driver: what was given on its command line is kept
    assert w.triage_given(w.parse_args(["--triage-lead-s", "45"])) == {"triage_lead_s": 45.0}
    assert w.triage_given(w.parse_args([])) == {}
