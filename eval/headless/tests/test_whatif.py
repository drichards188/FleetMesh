"""The what-if (eval/headless/whatif.py): a forced decision takes the forced option and says so,
a point's verdicts come from its options' outcomes against the noise floor, and an item decided
twice the wrong way is counted once in dollars."""

from eval.headless.arms import make_arm, parse_force
from eval.headless.tests.test_careful import GUST_OK, card, inbox
from eval.headless.whatif import judge, officer_points, option_ids, person_points, summarise_points


def test_a_forced_order_takes_the_forced_option_and_a_delay_only_waits():
    box = inbox(card(1, {"WX_GUST_LIMIT_MARGINAL": GUST_OK}, "pickup"))
    plain = make_arm("careful")
    plain.step(box, 0.0)
    (a,) = plain.step(box, 10.0)
    assert a.action == "approve" and a.extra["whatif"] == {
        "point": "intent:1#0", "options": ["approve", "reject", "leave"], "advised": None, "taken": "approve", "t_s": 10.0}
    forced = make_arm("careful", force=parse_force(["intent:1=reject"]))
    forced.step(box, 0.0)
    (b,) = forced.step(box, 10.0)
    assert b.action == "reject" and b.extra["rule"] == "forced" and b.extra["whatif"]["forced"] == "reject"
    late = make_arm("careful", force={"intent:1#0": "delay:5"})
    late.step(box, 0.0)
    assert late.step(box, 10.0) == [] and late.wake_at() == 15.0
    (c,) = late.step(box, 15.0)
    assert c.action == "approve" and "forced" not in c.extra["whatif"]


def test_points_are_read_from_the_records():
    decisions = [
        {"t_s": 20.0, "item": "intent:3", "kind": "deliver", "parcel": "p-3", "action": "approve",
         "card": {"triage": {"recommendation": "Send: inside the band\nmore"}},
         "whatif": {"point": "intent:3#0", "options": ["approve", "reject", "leave"], "advised": "approve",
                    "taken": "approve", "t_s": 20.0}},
        {"t_s": 60.0, "item": "alert:landed:1", "action": "control",
         "whatif": {"point": "alert:landed:1#0", "options": ["leave", "ack", "control:hold", "control:home"],
                    "advised": "control:hold+home", "taken": "control:hold", "t_s": 40.0}},
        {"t_s": 75.0, "item": "alert:landed:1", "action": "ack",
         "whatif": {"point": "alert:landed:1#0", "options": [], "taken": "control:hold", "t_s": 40.0}},
        {"t_s": 80.0, "item": "alert:x", "action": "leave"},
    ]
    a, b = person_points(decisions)
    assert (a["point"], a["advice"], a["t_s"]) == ("intent:3#0", "Send: inside the band", 20.0)
    assert b["t_s"] == 40.0 and option_ids(b) == ["leave", "ack", "control:hold", "control:home", "control:hold+home"]
    calls = [{"name": "triage_item", "at": 5.0, "input": {"item": "alert:a", "verdict": "escalated"}},
             {"name": "recommend_play", "at": 6.0, "input": {}},
             {"name": "triage_item", "at": 9.0, "input": {"item": "alert:a", "verdict": "handled", "note": "n"}},
             {"name": "triage_item", "at": 9.5, "is_error": True, "input": {"item": "intent:2", "verdict": "turned_down"}}]
    (p,) = officer_points(calls)
    assert (p["point"], p["call"], p["options"]) == ("officer:alert:a#1", 2, ["handled", "escalated"])


def point(taken, results, advised=None, who="person", item="intent:1"):
    return {"who": who, "item": item, "taken": taken, "advised": advised,
            "results": {o: {"usd": u, "_parcels": {}} for o, u in results.items()}}


def test_verdicts_against_the_floor():
    p = point("approve", {"approve": -40.0, "reject": 10.0, "leave": 9.0}, advised="approve")
    judge(p, 5.0)
    assert (p["verdict"], p["best"], p["regret_usd"], p["advice_verdict"], p["followed"]) == ("wrong", "reject", 50.0, "wrong", True)
    q = point("reject", {"approve": 6.0, "reject": 10.0, "leave": 9.0}, advised="approve")
    judge(q, 5.0)
    assert (q["verdict"], q["advice_verdict"], q["followed"]) == ("right", "right", False)
    o = point("handled", {"handled": 0.0, "escalated": 30.0}, who="officer", item="alert:a")
    judge(o, 5.0)
    assert (o["verdict"], o["passing_on_usd"]) == ("missed", 30.0)
    one = point("leave", {"leave": 1.0})
    judge(one, 5.0)
    assert one["verdict"] == "no alternative"
    again = point("approve", {"approve": -40.0, "reject": 10.0}, advised="approve")
    judge(again, 5.0)
    s = summarise_points([p, q | {"item": "intent:2"}, o, one | {"item": "intent:9"}, again])
    assert s["person"] == {"n": 3, "wrong": 2, "right": 1, "usd": 50.0}      # intent:1 twice: its stake once
    assert s["advice"]["n"] == 2 and s["advice"]["wrong"] == 1 and s["advice"]["wrong_and_followed"] == 1
    assert s["officer_settled"] == {"n": 1, "missed": 1, "usd": 30.0}
