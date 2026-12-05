"""The script arms as pure functions over synthetic Inboxes (eval/headless/arms.py): one person,
serial decisions, a queue that waits, the typed reason a policy stop needs, and nothing done
with what is not a held order."""

from __future__ import annotations

from eval.headless.arms import (APPROVE_ALL_REASON, REJECT_ALL_REASON, Action, ScriptArm, SilentArm, at_deadline,
                                hold_codes, make_arm, needs_typed_reason, request_of)

import pytest


def card(n: int, codes=("ENERGY_MARGIN_THIN",), cell=None, kind="deliver", parcel="p-0001"):
    policy = {"tier": "human", "rule": "(hold)", "reason": "a check found something marginal"}
    if cell:
        policy["matrix"] = {"class": "passengers", "band": "marginal", "cell": cell, "codes": list(codes)}
    return {"id": n, "kind": kind, "params": {"parcel": parcel}, "uids": ["7"], "state": "pending_approval",
            "checks": [{"rule": "energy", "outcome": "hold", "codes": list(codes)},
                       {"rule": "weather", "outcome": "pass", "detail": "fine"}],
            "risk": {"class": "cargo_only"}, "policy": policy, "expires_t": 1_000_000 + n}


def inbox(*cards, **extra):
    return {"pending": list(cards), "alerts": [], "incidents": [], "plays": [], "recommended_plays": [],
            "queued": [], "review": {"counts": {"node_losses": 0}}, **extra}


def test_one_person_decides_serially_and_a_surge_queues():
    arm = ScriptArm("approve", handling_s=10)
    a, b, c = card(1), card(2), card(3)
    assert arm.step(inbox(a, b), 0.0) == []
    assert arm.wake_at() == 10.0
    # a third order arrives while the person is on the first: it waits its turn
    assert arm.step(inbox(a, b, c), 5.0) == []
    out = arm.step(inbox(a, b, c), 10.0)
    assert [(x.action, x.item, x.handling_s, x.seen_s) for x in out] == [("approve", "intent:1", 10.0, 0.0)]
    assert arm.wake_at() == 20.0
    out = arm.step(inbox(b, c), 20.0)
    assert [(x.item, x.extra["started_s"], x.seen_s) for x in out] == [("intent:2", 10.0, 0.0)]
    out = arm.step(inbox(c), 30.0)
    assert [(x.item, x.extra["started_s"], x.seen_s) for x in out] == [("intent:3", 20.0, 5.0)]
    assert arm.wake_at() is None
    assert arm.summary()["script"]["decided"] == 3
    assert arm.summary()["script"]["max_queue"] == 3


def test_the_person_takes_the_top_of_the_inbox():
    """The API lists pending orders soonest deadline first: the arm takes them in that order."""
    arm = ScriptArm("reject", handling_s=0, clock="charged")
    out = arm.step(inbox(card(9), card(4), card(6)), 0.0)
    assert [x.item for x in out] == ["intent:9", "intent:4", "intent:6"]


def test_an_idle_person_starts_when_the_order_is_first_seen():
    arm = ScriptArm("approve", handling_s=10)
    assert arm.step(inbox(), 0.0) == []
    assert arm.step(inbox(card(1)), 35.0) == []
    assert arm.wake_at() == 45.0


def test_a_policy_stop_gets_its_reason_typed_and_nothing_else_does():
    arm = ScriptArm("approve", handling_s=0)
    out = arm.step(inbox(card(1, cell="stop", codes=("WX_GUST_LIMIT_MARGINAL",)), card(2)), 0.0)
    stop, plain = out
    assert stop.body == {"note": APPROVE_ALL_REASON} and stop.reason == APPROVE_ALL_REASON
    assert plain.body is None and plain.reason == APPROVE_ALL_REASON
    assert request_of(stop) == ("POST", "/api/intents/1/approve", {"note": APPROVE_ALL_REASON})
    rej = ScriptArm("reject", handling_s=0).step(inbox(card(3)), 0.0)[0]
    assert request_of(rej) == ("POST", "/api/intents/3/reject", {"note": REJECT_ALL_REASON})


def test_an_order_that_leaves_while_the_person_is_on_it_is_dropped():
    arm = ScriptArm("approve", handling_s=10)
    arm.step(inbox(card(1), card(2)), 0.0)
    out = arm.step(inbox(card(2)), 5.0)  # 1 expired or was withdrawn at 5 s
    assert len(out) == 1
    gone = out[0]
    assert (gone.item, gone.dropped, gone.handling_s) == ("intent:1", "left the Inbox before the decision", 5.0)
    assert request_of(gone) is None
    assert arm.wake_at() == 15.0  # the person moved on at once
    assert arm.summary()["script"]["dropped"] == 1


def test_a_paused_clock_answers_everything_at_once():
    arm = ScriptArm("approve", handling_s=10, clock="paused")
    out = arm.step(inbox(card(1), card(2)), 40.0)
    assert [(x.item, x.handling_s) for x in out] == [("intent:1", 0.0), ("intent:2", 0.0)]
    assert arm.describe()["handling_s"] == 0.0


def test_alerts_incidents_plays_review_and_queue_are_left_alone():
    arm = ScriptArm("approve", handling_s=0)
    ib = inbox(alerts=[{"id": "link:3", "kind": "lost_link"}],
               incidents=[{"id": "wind@hub-x", "hub": "hub-x", "items": ["intent:5"]}],
               recommended_plays=[{"incident": "wind@hub-x", "kind": "ground_stop"}],
               plays=[{"id": 1, "kind": "limits"}], queued=[{"id": 8}],
               review={"counts": {"node_losses": 1}, "node_losses": [{"id": "N-3", "uid": 3}]})
    assert arm.step(ib, 0.0) == []
    assert arm.wake_at() is None


def test_an_order_the_api_refused_is_not_tried_again():
    arm = ScriptArm("approve", handling_s=0)
    first = arm.step(inbox(card(1)), 0.0)
    arm.applied(first[0], 403, {"detail": "no"}, 0.0)
    assert arm.step(inbox(card(1)), 5.0) == []


def test_silent_never_acts():
    arm = SilentArm()
    assert arm.step(inbox(card(1), card(2)), 0.0) == []
    assert arm.wake_at() is None
    assert arm.describe()["kind"] == "none" and arm.describe()["id"] is None


def test_make_arm_and_operator_ids():
    assert make_arm("approve-all").operator == "op-script"
    assert make_arm("reject-all").operator == "op-script"
    assert make_arm("silent").operator is None
    with pytest.raises(ValueError):
        make_arm("ai")  # needs its backend
    with pytest.raises(ValueError):
        make_arm("approve-some")


def test_card_helpers():
    c = card(1, codes=("WX_GUST_LIMIT_MARGINAL",), cell="ask_go")
    assert hold_codes(c) == ["WX_GUST_LIMIT_MARGINAL"]
    assert not needs_typed_reason(c)
    assert "sent if it still passes" in at_deadline(c)
    assert at_deadline(card(2)) == "nothing is sent: the order expires"
    assert request_of(Action("leave", "intent:1")) is None
    assert request_of(Action("lift_play", "play:4", body={"play_id": 4})) == ("POST", "/api/plays/4/lift", None)
