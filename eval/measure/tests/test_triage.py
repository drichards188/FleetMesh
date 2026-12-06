"""The AI watch officer in the measures (METRICS.md sections 3.1, 3.7 and 3.8) on synthetic logs
with triage records: every count equals the audit log's own records, one per round."""

import json

import pytest

from eval.measure import compare, compute
from eval.measure.report import html_run, text_compare, text_run
from eval.measure.triage import stance

from .logkit import Log

OFFICER_RUN = {"operators": 1, "clock": "charged", "operator": {"kind": "model"}, "operator_arm": "ai",
               "officer": {"id": "agent-watch", "kind": "model", "budgets": {"heartbeat_max_s": 300.0,
                                                                            "max_wakes_per_hour": 3}}}


def _officer_log():
    """Five held orders and an alert raised three times, each round triaged its own way."""
    log = Log()
    log.watch(1)
    # an alert raised three times under one id: handled, then released untriaged, then cleared
    log.issue(100, "fleet_conflict", uid="3", id="fleet_conflict:3")
    log.routed(101, "alert:fleet_conflict:3", cls="alert", kind="fleet_conflict")
    log.verdict(110, "alert:fleet_conflict:3", "handled")
    log.issue(300, "fleet_conflict", uid="3", id="fleet_conflict:3")
    log.routed(301, "alert:fleet_conflict:3", cls="alert", kind="fleet_conflict", deadline_in_s=90)
    log.released(391, "alert:fleet_conflict:3")
    log.issue(500, "fleet_conflict", uid="3", id="fleet_conflict:3")
    log.routed(501, "alert:fleet_conflict:3", cls="alert", kind="fleet_conflict")
    log.closed(520, "alert:fleet_conflict:3")
    # an alert the bridge derived from vehicle state: routed, with no issue record
    log.routed(600, "alert:op:9", cls="alert", kind="left_task", uid="4")
    log.verdict(612, "alert:op:9", "handled")
    # held orders: escalated with "Don't send" and rejected (followed); escalated with "Send" and
    # rejected (against); turned down; released at the deadline after the officer stopped waking;
    # routed straight to the person
    for k, iid in enumerate((1, 2, 3, 4, 5)):
        log.intent(1000 + 100 * k, iid, "deliver", parcel=f"p-{iid}", held=["SEP_MARGINAL"])
    log.routed(1001, "intent:1")
    log.verdict(1015, "intent:1", "escalated", recommendation="Don't send: a drone is close.\n- facts")
    log.reject(1030, 1)
    log.routed(1101, "intent:2")
    log.verdict(1121, "intent:2", "escalated", recommendation="Not read: Send, cargo only.")
    log.reject(1140, 2)
    log.routed(1201, "intent:3")
    log.verdict(1217, "intent:3", "turned_down", intents=[3])
    log.state(1217, 3, "withdraw", "voided", "withdrawn by its proposer: turned down by the officer")
    log.routed(1301, "intent:4")
    log.released(1361, "intent:4")
    log.approve(1380, 4)
    log.routed(1401, "intent:5", route="person", why="an operator's own order")
    log.expire(1700, 5)
    return log


OFFICER_JSONL = [{"kind": "wake", "t_s": 0.0}, {"kind": "turn", "t_s": 0.0, "end_s": 5.0},
                 {"kind": "wake", "t_s": 250.0}, {"kind": "turn", "t_s": 250.0, "end_s": 255.0},
                 {"kind": "wake", "t_s": 500.0}, {"kind": "turn", "t_s": 500.0, "end_s": 505.0},
                 {"kind": "wake", "t_s": 750.0}, {"kind": "turn", "t_s": 750.0, "end_s": 755.0},
                 {"kind": "wake", "t_s": 1000.0}, {"kind": "turn", "t_s": 1001.0, "end_s": 1350.0},
                 {"kind": "wake", "t_s": 3600.0}, {"kind": "turn", "t_s": 3600.0, "end_s": 3600.0}]

MODEL_CALLS = [
    {"actor": "officer", "n": 1, "t_s": 1001.0, "usd": 0.25, "charge_s": 20.0,
     "tokens": {"input": 10, "cache_write": 100, "cache_read": 1000, "output": 50},
     "usage": {"input_tokens": 10, "output_tokens": 50},
     "calls": [{"t_s": 1010.0, "name": "triage_item", "input": {"item": "intent:1", "verdict": "escalated"},
                "is_error": True, "result": "{\"error\": \"bad arguments: missing field `note`\"}"},
               {"t_s": 1015.0, "name": "triage_item", "input": {"item": "intent:1", "verdict": "escalated"},
                "is_error": False, "result": "{}"},
               {"t_s": 1016.0, "name": "get_inbox", "input": {}, "is_error": True, "result": "{}"}]},
    {"actor": "operator", "n": 1, "t_s": 1020.0, "usd": 0.05, "charge_s": 8.0,
     "usage": {"input": 5, "cache_write": 0, "cache_read": 0, "output": 20}},
]

SPEND = {"officer_spend": {"wakes": 4, "turns": 4, "model_calls": 9, "tokens": 1160, "output_tokens": 50, "usd": 0.25,
                           "usd_is": "estimate", "charge_s": 20.0, "wall_s": 22.0,
                           "verdicts": {"escalated": {"accepted": 2, "refused": 1}, "handled": {"accepted": 2, "refused": 0}}},
         "model_spend": {"calls": 1, "tokens": 25, "output_tokens": 20, "usd": 0.05, "usd_is": "estimate", "charge_s": 8.0}}


def _run(tmp_path, **kw):
    run = {**OFFICER_RUN, **SPEND, **kw.pop("run", {})}
    return compute(_officer_log().write(tmp_path / "r", run=run, officer=OFFICER_JSONL, model_calls=MODEL_CALLS, **kw),
                   write=False)


def test_counts_equal_the_audit_records(tmp_path):
    m = _run(tmp_path)
    t = m["triage"]
    assert t["officer_on_run"] is True
    assert t["routed"]["records"] == 9
    assert t["routed"]["to_officer"] == {"held": 4, "alerts": 4, "total": 8}
    assert t["routed"]["to_person"]["held"] == 1 and t["routed"]["to_person"]["why"] == {"an operator's own order": 1}
    assert t["verdicts"]["handled"] == {"held": 0, "alerts": 2, "total": 2}
    assert t["verdicts"]["turned_down"] == {"held": 1, "alerts": 0, "total": 1}
    assert t["verdicts"]["escalated"] == {"held": 2, "alerts": 0, "total": 2}
    assert t["released_untriaged"]["total"] == 2 and t["released_untriaged"]["by_why"] == {"deadline": 2}
    assert t["closed_before_verdict"]["total"] == 1
    assert t["with_officer_at_end"]["total"] == 0 and t["orphan_records"]["count"] == 0
    # the derived alert is counted here, never among the items
    assert t["routed"]["alerts_without_an_issue_record"] == 1
    assert t["alerts_without_an_issue_record"]["by_kind"] == {"left_task": 1}


def test_each_appearance_is_its_own_round(tmp_path):
    m = _run(tmp_path)
    ld = m["oversight"]["load"]
    # the alert's three rounds: handled (never reached), released at 391 (reached), closed (never reached)
    assert ld["alerts"] == 1
    t = m["triage"]
    assert t["appeared"]["alerts"] == 3 and t["reached_person"]["alerts"] == 1
    # held: 5 appeared; turned down never reached the person; the rest did
    assert t["appeared"]["held"] == 5 and t["reached_person"]["held"] == 4 and ld["held_items"] == 4
    assert t["settled_by_officer"]["items"] == 2          # the first alert round and the turned-down order
    imp = {i["item"]: i for i in m["impact"]["items"]}
    assert set(imp) == {"intent:1", "intent:2", "intent:4", "intent:5"}


def test_delay_escalations_and_agreement(tmp_path):
    t = _run(tmp_path)["triage"]
    d = t["delay"]
    assert d["routing_to_verdict_s"]["n"] == 5            # 2 handled, 1 turned down, 2 escalated
    assert d["routing_to_verdict_s_by_verdict"]["escalated"]["max"] == pytest.approx(20.0)
    assert d["routing_to_person_s_released"]["max"] == pytest.approx(90.0)
    assert d["routing_to_person_s_escalated"]["p50"] == pytest.approx(17.0)
    # intent 4 appeared at 1300 and reached the person at its release, 1361
    assert d["appearing_to_person_s_held"]["max"] == pytest.approx(61.0)
    esc = {e["item"]: e for e in t["escalations"]["items"]}
    assert esc["intent:1"]["stance"] == "dont_send" and esc["intent:1"]["followed"] is True
    assert esc["intent:1"]["line"] == "Don't send: a drone is close."
    assert esc["intent:2"]["stance"] == "send" and esc["intent:2"]["unread"] is True and esc["intent:2"]["followed"] is False
    ag = t["agreement_with_officer"]
    assert (ag["decided"], ag["followed"], ag["fraction"]) == (2, 1, 0.5)
    assert ag["followed_dont_send"] == 1 and ag["against_send"] == 1
    assert t["reliance"]["relative_ai_reliance"] is None and "planted" in t["reliance"]["reason"]


def test_stance():
    assert stance("Don't send: x") == "dont_send" and stance("Do not send it") == "dont_send"
    assert stance("Not read: Don't send, x") == "dont_send" and stance("Send: fine") == "send"
    assert stance("Send home: DRONE 1") == "send"           # an alert's line is never scored
    assert stance("Watch it: the pier receiver") is None


def test_when_the_officer_stopped_waking(tmp_path):
    t = _run(tmp_path)["triage"]
    ol = t["officer_log"]
    # wakes every 250 s to 1000 s, none after until the run's end (the wake at 3600 acts on nothing)
    assert ol["stopped_waking_s"] == pytest.approx(1000.0)
    assert "wakes-per-hour budget" in ol["stopped_waking_why"]
    rel = t["released_untriaged"]
    # the alert released at 391 came while it woke; intent 4's release at 1361 after it stopped
    assert rel["before_it_stopped_waking"] == 1 and rel["after_it_stopped_waking"] == 1
    assert rel["in_a_gap_without_a_wake"] == 1
    assert rel["with_an_officer_turn_while_held"] == 1      # the turn 1001 to 1350 overlaps intent 4's hold (1301 to 1361)
    ow = t["on_watch"]
    assert ow["on_watch_s"] == pytest.approx(3599.0)


def test_off_watch_and_the_bridges_watch(tmp_path):
    log = _officer_log()
    log.watch(2000, on=False)
    officer = OFFICER_JSONL + [{"kind": "off_watch", "t_s": 1500.0, "why": "budget: max_usd"}]
    m = compute(log.write(tmp_path / "r", run={**OFFICER_RUN, **SPEND}, officer=officer, model_calls=MODEL_CALLS),
                write=False)
    t = m["triage"]
    assert t["officer_log"]["stopped_waking_s"] == pytest.approx(1500.0)
    assert t["officer_log"]["stopped_waking_why"] == "off watch: budget: max_usd"
    assert t["officer_log"]["budget_and_trouble_counts"] == {"off_watch": 1}
    assert t["on_watch"]["on_watch_s"] == pytest.approx(1999.0) and t["on_watch"]["went_off"] == [2000.0]


def test_refused_verdicts(tmp_path):
    vr = _run(tmp_path)["triage"]["verdicts_refused"]
    assert vr["count"] == 1 and vr["by_verdict"] == {"escalated": 1, "handled": 0}
    assert vr["from_model_calls"] == 1 and vr["calls"][0]["item"] == "intent:1"
    # without officer_spend, from model_calls.jsonl; with neither, null and why
    run = {**OFFICER_RUN, "model_spend": SPEND["model_spend"]}
    m = compute(_officer_log().write(tmp_path / "b", run=run, model_calls=MODEL_CALLS), write=False)
    assert m["triage"]["verdicts_refused"]["count"] == 1 and m["triage"]["verdicts_refused"]["source"] == "model_calls.jsonl"
    m = compute(_officer_log().write(tmp_path / "c", run=OFFICER_RUN), write=False)
    vr = m["triage"]["verdicts_refused"]
    assert vr["count"] is None and "no refused verdict" in vr["reason"]
    assert m["triage"]["officer_log"]["present"] is False
    assert m["triage"]["released_untriaged"]["before_it_stopped_waking"] is None


def test_spend_by_actor(tmp_path):
    m = _run(tmp_path)
    sp = m["spend"]
    assert sp["by_actor"]["officer"]["usd"] == 0.25 and sp["by_actor"]["officer"]["turns"] == 4
    assert sp["by_actor"]["operator"]["usd"] == 0.05
    assert sp["usd_all_actors"] == pytest.approx(0.30)
    mc = sp["model_calls_by_actor"]
    assert mc["officer"] == {"lines": 1, "usd": 0.25, "tokens": 1160, "output_tokens": 50, "charge_s": 20.0}
    assert mc["operator"]["tokens"] == 25
    # never part of operating cost
    assert "officer" not in json.dumps(m["cost"].get("components_usd"))
    t = text_run(m)
    assert "TRIAGE BY THE AI WATCH OFFICER" in t and "MODEL SPEND BY ACTOR" in t
    h = html_run(m)
    assert "Triage by the AI watch officer" in h and "Model spend by actor" in h


def test_no_officer(tmp_path):
    log = Log()
    log.intent(100, 1, "deliver", held=["SEP_MARGINAL"])
    log.issue(200, "fleet_conflict", uid="3")
    log.issue(300, "fleet_conflict", uid="3")
    m = compute(log.write(tmp_path / "r"), write=False)
    t = m["triage"]
    assert t["officer_on_run"] is False
    assert t["appeared"] == t["reached_person"] and t["appeared"]["alerts"] == 2
    keys = sorted(i["item"] for i in m["impact"]["items"])
    assert keys == ["intent:1"]
    assert m["spend"]["by_actor"] == {"operator": None, "officer": None}


def test_compare_triage_table(tmp_path):
    _officer_log().write(tmp_path / "o", run={**OFFICER_RUN, **SPEND, "arm": "ai+officer"}, officer=OFFICER_JSONL,
                         model_calls=MODEL_CALLS)
    log = Log()
    log.intent(1000, 1, "deliver", held=["SEP_MARGINAL"])
    log.reject(1010, 1)
    log.write(tmp_path / "a", run={"arm": "ai", "operator": {"kind": "model"}, "model_spend": SPEND["model_spend"]})
    c = compare([tmp_path], baseline="base/ai")
    tr = c["triage"]["harbour-city"]
    assert tr["base/ai+officer x1.0"]["settled_per_hour"] == pytest.approx(2.0)
    assert tr["base/ai+officer x1.0"]["officer_on_run"] == 1.0 and tr["base/ai x1.0"]["officer_on_run"] == 0.0
    assert tr["base/ai x1.0"]["settled_per_hour"] is None and tr["base/ai x1.0"]["reached_per_hour"] == pytest.approx(1.0)
    assert c["spend"]["harbour-city"]["base/ai+officer x1.0"]["officer"]["usd"] == pytest.approx(0.25)
    assert "TRIAGE, harbour-city" in text_compare(c)
