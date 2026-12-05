"""The ai arm (eval/headless/operator_ai.py) without a model: the strict check of an answer, the
fake backend, the charged clock, the retry, the budgets and what the prompt holds. No test here
calls a model or needs the network."""

from __future__ import annotations

import json

import pytest

from eval.headless.latency import Latency
from eval.headless.operator_ai import (ClaudeCLI, FakeBackend, ModelArm, brief_of, extract_json, fake_rule,
                                       make_backend, parse_answer)

LAT = Latency(a_s=2.0, b_in_s=0.0, b_out_s=0.0, c_s=0.0, source="test")
EPOCH = 1_781_456_400.0


def card(n: int, codes=("ENERGY_MARGIN_THIN",), cell=None, expires_in_s=300.0):
    policy = {"tier": "human", "rule": "(hold)", "reason": "a check found something marginal"}
    if cell:
        policy["matrix"] = {"class": "passengers", "band": "marginal", "cell": cell, "codes": list(codes)}
    return {"id": n, "kind": "deliver", "params": {"parcel": f"p-{n:04d}"}, "uids": ["7"],
            "checks": [{"rule": "energy", "outcome": "hold", "codes": list(codes), "detail": "battery 57%"}],
            "risk": {"class": "cargo_only"}, "policy": policy,
            "expires_t": int((EPOCH + expires_in_s) * 1000)}


def inbox(*cards, plays=(), incidents=(), alerts=()):
    return {"pending": list(cards), "alerts": list(alerts), "incidents": list(incidents), "plays": list(plays),
            "recommended_plays": [], "queued": [], "review": {"counts": {"node_losses": 0}},
            "counts": {"pending": len(cards)}}


def arm(answers=None, clock="charged", **kw):
    a = ModelArm(FakeBackend(answers), clock=clock, latency=LAT, system_prompt="SYSTEM", **kw)
    a.begin({"epoch": EPOCH, "scenario": {"title": "T", "brief": "B\n\nThe question it asks: Q", "duration_s": 3600},
             "end_s": 3600.0})
    return a


def answer(*acts):
    return json.dumps({"actions": list(acts)})


# ---- the strict check ----

def test_a_valid_answer():
    p = parse_answer(answer({"item": "intent:1", "action": "approve", "reason": "fine"},
                            {"item": "intent:2", "action": "leave", "relook_s": 60, "reason": "wait"}),
                     ["intent:1", "intent:2"])
    assert p.errors == [] and p.missing == []
    assert p.by_item["intent:2"]["relook_s"] == 60.0


def test_a_fenced_answer_is_read_and_prose_is_not():
    body = answer({"item": "intent:1", "action": "reject", "reason": "no"})
    assert parse_answer(f"```json\n{body}\n```", ["intent:1"]).missing == []
    p = parse_answer(f"Here is my answer: {body}", ["intent:1"])
    assert p.missing == ["intent:1"] and "not one JSON object" in p.errors[0]
    with pytest.raises(ValueError):
        extract_json("[1, 2] trailing")


@pytest.mark.parametrize("act, why", [
    ({"item": "intent:1", "action": "approve"}, "reason"),
    ({"item": "intent:1", "action": "approve", "reason": "  "}, "reason"),
    ({"item": "intent:9", "action": "approve", "reason": "x"}, "not one of the items"),
    ({"item": "intent:1", "action": "approve", "reason": "x", "note": "y"}, "unknown field"),
    ({"item": "intent:1", "action": "maybe", "reason": "x"}, "action must be one of"),
    ({"item": "intent:1", "action": "leave", "reason": "x"}, "relook_s"),
    ({"item": "intent:1", "action": "leave", "reason": "x", "relook_s": 5}, "relook_s"),
    ({"item": "intent:1", "action": "leave", "reason": "x", "relook_s": True}, "relook_s"),
])
def test_a_bad_action_leaves_its_item_without_one(act, why):
    p = parse_answer(answer(act), ["intent:1"])
    assert p.missing == ["intent:1"]
    assert any(why in e for e in p.errors), p.errors


def test_two_actions_for_one_item_are_none():
    p = parse_answer(answer({"item": "intent:1", "action": "approve", "reason": "a"},
                            {"item": "intent:1", "action": "reject", "reason": "b"}), ["intent:1"])
    assert p.missing == ["intent:1"] and "more than one action" in p.errors[0]


def test_the_whole_answer_must_be_the_actions_object():
    for text in ('{"actions": [], "extra": 1}', '{"acts": []}', '[]', '"approve"'):
        p = parse_answer(text, ["intent:1"])
        assert p.missing == ["intent:1"] and p.errors


def test_plays_are_checked():
    good = {"action": "adopt_play", "play": {"kind": "ground_stop", "hub": "hub-x", "recall": True, "lift": "wind"},
            "reason": "gusts", "incident": "wind@hub-x"}
    p = parse_answer(answer(good, {"action": "lift_play", "play_id": 3, "reason": "calm"}), [], {3})
    assert p.errors == [] and [a["action"] for a in p.plays] == ["adopt_play", "lift_play"]
    for bad, why in (
        ({"action": "adopt_play", "play": {"kind": "fly_anyway", "hub": "h"}, "reason": "r"}, "play.kind"),
        ({"action": "adopt_play", "play": {"kind": "limits", "hub": "h"}, "reason": "r"}, "names its limits"),
        ({"action": "adopt_play", "play": {"kind": "limits", "hub": "h", "limits": {"max_speed": 3}}, "reason": "r"},
         "play.limits"),
        ({"action": "adopt_play", "play": {"kind": "ground_stop", "hub": "h", "recall": "yes"}, "reason": "r"},
         "recall"),
        ({"action": "lift_play", "play_id": 4, "reason": "r"}, "not in force"),
    ):
        p = parse_answer(answer(bad), [], {3})
        assert p.plays == [] and any(why in e for e in p.errors), (bad, p.errors)


# ---- the fake backend ----

def test_the_fake_rule():
    doc = {"answer_for": ["intent:1", "intent:2", "intent:3"],
           "items": [{"item": "intent:1", "card": card(1, codes=("WX_GUST_LIMIT_MARGINAL",), cell="stop")},
                     {"item": "intent:2", "card": card(2)},
                     {"item": "intent:3", "card": card(3, codes=("GEOFENCE_RESTRICTED",))}]}
    acts = {a["item"]: a["action"] for a in fake_rule(doc)["actions"]}
    assert acts == {"intent:1": "reject", "intent:2": "reject", "intent:3": "approve"}
    assert parse_answer(json.dumps(fake_rule(doc)), doc["answer_for"]).missing == []


def test_codex_is_not_built_and_says_so():
    with pytest.raises(NotImplementedError, match="codex"):
        make_backend("codex")
    assert isinstance(make_backend("fake"), FakeBackend)


def test_a_missing_cli_fails_the_preflight_clearly():
    from watch.backend import PreflightError
    c = ClaudeCLI(bin="/nonexistent/claude")
    with pytest.raises(PreflightError, match="not installed"):
        c.preflight()
    c.close()


def test_the_claude_command_line_is_locked_down():
    c = ClaudeCLI(model="sonnet", effort="low")
    try:
        argv = c.argv()
    finally:
        c.close()
    assert argv[:4] == ["claude", "-p", "--output-format", "json"]
    for flag in ("--strict-mcp-config", "--no-session-persistence"):
        assert flag in argv
    assert argv[argv.index("--tools") + 1] == ""
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert argv[argv.index("--setting-sources") + 1] == "project"
    assert "--mcp-config" not in argv and "bypassPermissions" not in argv
    assert c.env().get("ANTHROPIC_API_KEY") is None


# ---- the arm ----

def test_a_charged_call_lands_after_its_charge():
    a = arm()
    assert a.step(inbox(card(1, codes=("GEOFENCE_RESTRICTED",)), card(2)), 100.0) == []
    assert a.wake_at() == pytest.approx(102.0)
    assert a.step(inbox(card(1, codes=("GEOFENCE_RESTRICTED",)), card(2)), 101.0) == []
    out = a.step(inbox(card(1, codes=("GEOFENCE_RESTRICTED",)), card(2)), 102.0)
    assert [(x.item, x.action, x.handling_s, x.seen_s) for x in out] == [
        ("intent:1", "approve", 2.0, 100.0), ("intent:2", "reject", 2.0, 100.0)]
    assert out[0].body == {"note": "fake rule: every other hold is accepted"}
    assert out[0].model["calls"] == 1 and out[0].model["batch"] == 2
    assert a.summary()["model_spend"]["calls"] == 1
    assert a.summary()["model_spend"]["charge_s"] == 2.0


def test_an_item_that_left_while_the_model_thought_is_dropped():
    a = arm()
    a.step(inbox(card(1), card(2)), 0.0)
    out = a.step(inbox(card(2)), 2.0)
    by = {x.item: x for x in out}
    assert by["intent:1"].dropped == "left the Inbox while the model was deciding"
    assert by["intent:2"].dropped is None


def test_a_paused_clock_lands_at_once():
    a = arm(clock="paused")
    out = a.step(inbox(card(1)), 50.0)
    assert [(x.item, x.handling_s) for x in out] == [("intent:1", 0.0)]
    assert a.wake_at() is None


def test_a_malformed_answer_is_asked_again_once():
    a = arm(["not json at all", answer({"item": "intent:1", "action": "approve", "reason": "ok on a second look"})])
    a.step(inbox(card(1)), 0.0)
    out = a.step(inbox(card(1)), 10.0)
    assert [(x.action, x.reason) for x in out] == [("approve", "ok on a second look")]
    assert out[0].model["calls"] == 2
    assert a.summary()["model_spend"]["retries"] == 1
    # the second call was told what went wrong
    second = json.loads(a.backend.calls[1][1])
    assert second["answer_for"] == ["intent:1"] and second["problems_with_your_last_answer"]


def test_a_second_failure_is_recorded_as_leave_with_the_error_and_looked_at_again():
    a = arm(["{}", "still not it"])
    a.step(inbox(card(1)), 0.0)
    out = a.step(inbox(card(1)), 4.0)
    assert [(x.action, x.relook_s) for x in out] == [("leave", 30.0)]
    assert "no valid action" in out[0].error
    for x in out:
        a.applied(x, None, None, 4.0)
    assert a.step(inbox(card(1)), 20.0) == []  # not yet: re-look at 34 s
    a.step(inbox(card(1)), 34.0)
    assert a.wake_at() is not None  # called again


def test_leave_waits_for_its_relook():
    a = arm([answer({"item": "intent:1", "action": "leave", "relook_s": 60, "reason": "the wind may drop"})])
    a.step(inbox(card(1)), 0.0)
    out = a.step(inbox(card(1)), 2.0)
    assert [(x.action, x.relook_s) for x in out] == [("leave", 60.0)]
    assert a.step(inbox(card(1)), 30.0) == [] and a.wake_at() is None
    a.step(inbox(card(1)), 62.0)
    assert a.wake_at() == pytest.approx(64.0)
    doc = json.loads(a.backend.calls[-1][1])
    assert doc["items"][0]["you_left_it"]["relook_s"] == 60.0


def test_a_new_item_brings_the_whole_open_inbox():
    a = arm([answer({"item": "intent:1", "action": "leave", "relook_s": 600, "reason": "later"})])
    a.step(inbox(card(1)), 0.0)
    for x in a.step(inbox(card(1)), 2.0):
        a.applied(x, None, None, 2.0)
    a.step(inbox(card(1), card(2, expires_in_s=100)), 10.0)
    doc = json.loads(a.backend.calls[-1][1])
    assert doc["answer_for"] == ["intent:2", "intent:1"]  # the due one first, then the rest


def test_the_budget_ends_the_watch():
    a = arm(max_calls=1)
    a.step(inbox(card(1)), 0.0)
    a.step(inbox(card(1)), 2.0)
    assert a.step(inbox(card(1), card(2)), 10.0) == []
    spend = a.summary()["model_spend"]
    assert spend["calls"] == 1 and spend["exhausted"]["why"].startswith("max_calls")


def test_three_failed_calls_end_the_watch():
    a = arm([RuntimeError("boom"), RuntimeError("boom"), RuntimeError("boom")])
    t = 0.0
    for _ in range(3):
        a.step(inbox(card(1)), t)
        t = a.wake_at()
        out = a.step(inbox(card(1)), t)
        assert out[0].action == "leave" and "the model call failed" in out[0].error
        t += 40.0
    assert a.summary()["model_spend"]["exhausted"]["why"] == "the backend failed 3 calls in a row"
    assert a.summary()["model_spend"]["failed_calls"] == 3


def test_no_call_at_the_end_of_the_run():
    a = arm()
    a.ctx["end_s"] = 600.0
    assert a.step(inbox(card(1)), 600.0) == []
    assert a.summary()["model_spend"]["calls"] == 0


def test_an_incident_alone_is_shown_once():
    a = arm()
    inc = {"id": "wind@hub-x", "hub": "hub-x", "items": []}
    a.step(inbox(incidents=[inc]), 0.0)
    a.step(inbox(incidents=[inc]), 2.0)
    assert a.step(inbox(incidents=[inc]), 5.0) == [] and a.wake_at() is None
    assert a.summary()["model_spend"]["calls"] == 1


def test_what_the_prompt_holds():
    a = arm()
    c = card(1, codes=("WX_GUST_LIMIT_MARGINAL",), cell="stop", expires_in_s=150)
    doc = a.prompt_doc(inbox(c, alerts=[{"id": "x", "kind": "lost_link", "since_t": EPOCH + 5}]), 100.0,
                       ["intent:1"], {"intent:1": c})
    it = doc["items"][0]
    assert it["card"] == c  # the card exactly as the API gave it
    assert it["deadline_in_s"] == 50.0 and it["typed_reason_required"] is True
    assert "only an override" in it["at_deadline"]
    pic = doc["picture"]
    assert pic["scenario"]["brief"] == "B"  # the study's question left out
    assert pic["alerts"]["by_kind"] == {"lost_link": 1}
    text = json.dumps(doc)
    assert "reference" not in text and "summary" not in text
    assert brief_of("A\n\nThe question it asks: x") == "A"


def test_a_batchs_preflight_is_taken_and_no_check_call_is_made():
    a = arm()
    info = a.preflight(from_batch={"check": {"wall_s": 1.0}, "version": "x"})
    assert info["check"] == "the batch's" and info["batch_preflight"]["version"] == "x"
    assert a.backend.calls == []


def test_a_look_opens_each_card_it_shows_and_each_call_says_its_actor(tmp_path):
    a = ModelArm(FakeBackend(), clock="charged", latency=LAT, system_prompt="SYSTEM")
    a.begin({"epoch": EPOCH, "scenario": {"title": "T", "brief": "B", "duration_s": 3600}, "end_s": 3600.0,
             "run_dir": tmp_path})
    a.step(inbox(card(1), card(2)), 50.0)
    assert [(o["item"], o["at_s"]) for o in a.take_opened()] == [("intent:1", 50.0), ("intent:2", 50.0)]
    out = a.step(inbox(card(1), card(2)), 52.0)
    assert all(x.model["call_ids"] == [1] for x in out)
    a.close()
    rec = json.loads((tmp_path / "model_calls.jsonl").read_text().splitlines()[0])
    assert rec["actor"] == "operator"
    assert json.loads((tmp_path / "model_prompts.jsonl").read_text().splitlines()[0])["actor"] == "operator"
