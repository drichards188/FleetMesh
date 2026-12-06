"""The person's load beside throughput and risk, and the important calls (METRICS.md sections 3.9
and 3.10), on a synthetic officer run with the runner's record of the person's Inbox."""

from eval.measure import compare, compute
from eval.measure.flood import cards_of, decision_alert
from eval.measure.report import html_compare, text_compare

from .logkit import Log, sample, vehicle

OFFICER = {"agent": "agent-watch", "absent_after_s": 20,
           "deadline_s": {"held": 60, "alert": 90, "before_expiry_s": 15},
           "bypass": {"kinds": ["land_now"], "alerts": ["silent_long"], "severity": []},
           "handle": {"alerts": ["fleet_conflict", "left_task"],
                      "turn_down": {"kinds": ["deliver", "pickup"], "codes": ["WX_GUST_LIMIT_MARGINAL"]}}}
RUN = {"operators": 1, "clock": "charged", "operator": {"kind": "script"}, "operator_arm": "careful",
       "arm": "careful+fake-officer", "officer": {"id": "agent-watch", "kind": "fake"}}


def snap(t, pending=(), alerts=(), incidents=(), recs=(), officer=()):
    return {"t_s": t, "pending": [list(p) for p in pending], "alerts": [list(a) for a in alerts],
            "incidents": [list(i) for i in incidents], "recs": list(recs), "plays": [], "review": 0,
            "officer": list(officer)}


def test_cards_by_the_consoles_rules():
    s = snap(10, pending=[[1, "escalated"], [2, "escalated"], [3, None]],
             alerts=[["a", "fleet_conflict", "medium", None, None], ["b", "return_failed", "medium", None, None],
                     ["c", "lost_link", "high", "swarm-1", None]],
             incidents=[["weather@h", "weather", "h", ["intent:1", "intent:2"], 4, 0, 1, 1],
                        ["link@h", "link", "h", [], 3, 0, 3, 0], ["traffic@h", "traffic", "h", [], 0, 3, 3, 0]],
             recs=["link@h"])
    c = cards_of(s)
    assert c["inc:weather@h"][:2] == ("pattern", "needs") and sorted(c["inc:weather@h"][2]) == ["intent:1", "intent:2"]
    assert c["inc:weather@h"][3] == 4, "the incident's items over its window"
    assert c["inc:link@h"][:2] == ("pattern", "needs"), "none of the person's, a play recommended: a decision"
    assert c["inc:traffic@h"][:2] == ("pattern", "info")
    assert c["intent:3"][:2] == ("single", "needs") and "intent:1" not in c
    assert c["alert:a"][:2] == ("single", "info") and c["alert:b"][:2] == ("single", "needs")
    assert "alert:c" not in c, "folded into a swarm"
    assert decision_alert("silent_long", "high") and not decision_alert("silent_long", "medium")
    # measure-15: read from important.toml, so the cards and the calls agree (rules 28's two kinds)
    assert decision_alert("parcel_at_risk", "high") and not decision_alert("parcel_at_risk", "medium")
    assert decision_alert("play_expired", "medium") and not decision_alert("play_expired", "info")


def officer_run(tmp_path, with_inbox=True):
    log = Log()
    log.recs[0]["policy"]["officer"] = OFFICER
    log.watch(1)
    # 1: a held order the person must decide; escalated, rejected
    log.intent(100, 1, "deliver", parcel="p-1", uids=["2"], held=["SEP_MARGINAL"])
    log.routed(101, "intent:1")
    log.verdict(110, "intent:1", "escalated", recommendation="Don't send: close traffic")
    log.reject(130, 1)
    # 2: the dispatcher's gust hold, which the officer may turn down
    log.intent(200, 2, "deliver", parcel="p-2", uids=["4"], held=["WX_GUST_LIMIT_MARGINAL"])
    log.routed(201, "intent:2")
    log.verdict(210, "intent:2", "turned_down", intents=[2])
    log.state(210, 2, "withdraw", "voided", "withdrawn by its proposer: turned down by the officer")
    # 3: a notice it may settle, after which its vehicle's battery ran out (truth)
    log.issue(300, "fleet_conflict", uid="3", id="fleet_conflict:3")
    log.routed(301, "alert:fleet_conflict:3", cls="alert", kind="fleet_conflict")
    log.verdict(310, "alert:fleet_conflict:3", "handled", note="automation keeps them apart")
    # 4: an alert it may not settle, released at its deadline
    log.issue(500, "traffic_broadcast_disagrees", uid="5", id="x:5")
    log.routed(501, "alert:x:5", cls="alert", kind="traffic_broadcast_disagrees")
    log.released(590, "alert:x:5")
    # the person adopts a play
    log.add(700, "play.adopted", play={"id": 1, "kind": "ground_stop", "hub": "h", "by": "op-1"}, session=1)
    inbox = [snap(0), snap(101, officer=["intent:1"]), snap(110, pending=[[1, "escalated"]]), snap(130),
             snap(201, officer=["intent:2"]), snap(210), snap(301, officer=["alert:fleet_conflict:3"]), snap(310),
             snap(501, officer=["alert:x:5"]),
             snap(590, alerts=[["x:5", "traffic_broadcast_disagrees", "medium", None, "untriaged"]]),
             snap(600, incidents=[["weather@h", "weather", "h", [], 3, 0, 0, 3]], recs=["weather@h"]),
             snap(700)]
    truth = [sample(0, [vehicle(3, 37.8, -122.4)]), sample(400, [vehicle(3, 37.8, -122.4, used=10000.0)])]
    return log.write(tmp_path / "r", run=RUN, truth=truth, inbox=inbox if with_inbox else None)


def test_the_flood_counts_what_reached_the_person(tmp_path):
    m = compute(officer_run(tmp_path), write=False)
    f = m["flood"]
    assert f["available"] is True
    assert f["raised"]["held"] == 2 and f["raised"]["alerts"] == 2
    assert f["reached_person"]["items"] == 2
    assert f["settled_by_officer"] == {"items": 2, "share_of_raised": 0.5}
    nd = f["needs_you"]
    assert (nd["cards"], nd["pattern"], nd["single"]) == (2, 1, 1), "the escalated order, the recommended pattern"
    assert nd["peak_in_5_min"] == 1 and f["needs_you_open"]["max"] == 1
    assert nd["incident_items_per_pattern_card"]["mean"] == 3
    assert f["for_information"]["cards"] == 1, "the released alert is a notice"
    assert f["released_untriaged"]["items"] == 1
    assert f["person"]["decisions"] == 1 and f["person"]["plays_adopted"] == 1 and f["person"]["per_hour"] == 2.0
    assert set(f["beside"]) >= {"value_per_hour_usd", "capture_ratio", "cost_per_delivery_usd", "tier_1", "tier_2"}


def calls_run(d, officer: bool):
    """Every class of important call (eval/measure/important.toml) on one log, with the arm's record
    of its acks and controls (decisions.jsonl)."""
    log = Log()
    log.recs[0]["policy"]["officer"] = OFFICER
    if officer:
        log.watch(1)
    # decision alerts: one the person acknowledged, one nobody looked at, one with a control
    log.alert(100, "raised", "landed:2", "landed_away", uid="2", decision=True)
    log.alert(400, "cleared", "landed:2", "landed_away", uid="2")
    log.alert(200, "raised", "down:3", "vehicle_down", uid="3", decision=True)
    # a safety order the person approved; a policy stop nobody answered; a hold the policy's default answers
    log.intent(300, 1, "return_to_hub", uids=["4"], held=["GEOFENCE_RESTRICTED"])
    log.approve(330, 1, kind="return_to_hub")
    log.intent(500, 2, "deliver", parcel="p-2", uids=["7"], held=["WX_GUST_LIMIT_MARGINAL"], cell="stop")
    log.expire(800, 2)
    log.intent(600, 3, "deliver", parcel="p-3", uids=["8"], held=["WX_GUST_LIMIT_MARGINAL"], cell="ask_go")
    log.expire(900, 3)
    # a harm with a warning about its cause 200 s before it: a pack weaker than its gauge on vehicle 5
    log.alert(1000, "raised", "pack:5", "pack_suspect", severity="medium", uid="5")
    log.de(1200, "down", uid="5", detail="DRONE 5 came down", how="battery", at=[-122.40, 37.80])
    # a harm whose first item is its own alert: no warning was possible
    log.de(1500, "down", uid="6", detail="DRONE 6 came down", how="motor_loss", at=[-122.40, 37.80])
    log.alert(1500, "raised", "down:6", "vehicle_down", uid="6", decision=True)
    if officer:
        # the officer settles the pack warning and escalates the hold the policy would answer itself
        log.routed(1001, "alert:pack:5", cls="alert", kind="pack_suspect")
        log.verdict(1010, "alert:pack:5", "handled", note="the gauge reads fine")
        log.routed(601, "intent:3")
        log.verdict(610, "intent:3", "escalated", recommendation="Send it")
    # measure-15: a hub out whose card offered nothing but the acknowledgement, acknowledged: answered
    log.alert(1700, "raised", "hub:hub-a", "hub_outage", decision=True)
    looks = [{"t_s": 150.0, "item": "alert:landed:2", "action": "ack", "status": 200,
              "card": {"controls": [{"id": "deliver"}, {"id": "ack"}]}},
             {"t_s": 1520.0, "item": "alert:down:6", "action": "control", "status": 200},
             {"t_s": 1720.0, "item": "alert:hub:hub-a", "action": "ack", "status": 200, "card": {"controls": [{"id": "ack"}]}}]
    if not officer:
        looks.append({"t_s": 1050.0, "item": "alert:pack:5", "action": "ack", "status": 200})
    truth = [sample(0, [vehicle(u, 37.8, -122.4) for u in range(2, 9)])]
    return log.write(d, run=RUN if officer else {**RUN, "officer": None, "arm": "careful"}, truth=truth,
                     decisions=looks)


def test_important_calls_by_class_never_pooled(tmp_path):
    imp = compute(calls_run(tmp_path / "a", officer=False), write=False)["important"]
    assert imp["available"] is True and imp["table"]["version"] == 3 and len(imp["table"]["sha256"]) == 64
    assert "alert` records" in imp["items_from"] and "decisions.jsonl" in imp["looked_from"]
    c = imp["by_class"]
    # measure-15: decision alerts acknowledged with a control on the card (seen, not answered), never
    # looked at, a control taken, and acknowledged with nothing else on its card: 3 seen, 2 answered
    d = c["decision_alert"]
    assert (d["calls"], d["seen"], d["recall_seen"], d["answered"], d["recall"]) == (4, 3, 0.75, 2, 0.5)
    assert d["answered_how"] == {"control": 1, "ack_when_no_control": 1}
    assert (c["safety_order"]["calls"], c["safety_order"]["recall"]) == (1, 1.0)
    assert (c["stop_or_override"]["calls"], c["stop_or_override"]["recall"]) == (1, 0.0)
    # the pack warning came 200 s before vehicle 5 came down, about its own vehicle, and was only
    # acknowledged: seen in time, not answered (an acknowledgement is no answer to a harm)
    assert (c["harm"]["calls"], c["harm"]["recall_seen"], c["harm"]["recall"]) == (1, 1.0, 0.0)
    assert imp["answers_unknown"] == {"ack_card_not_recorded": 1}
    # vehicle 6's own alert was the first item about it: no warning possible, not a miss
    assert imp["harms_with_no_warning"] == 1
    assert imp["harms_with_no_warning_list"][0]["why"].startswith("its own alert came first")
    # never pooled; the hold the policy answers is no call
    assert imp["recall"] is None and "never pooled" in imp["recall_reason"]
    assert imp["not_calls"]["default_answers"]["items"] == 1
    assert sorted(x["item"] for x in imp["misses"]) == ["alert:down:3", "alert:landed:2", "alert:pack:5", "intent:2"]


def test_the_same_calls_with_an_officer_and_its_precision(tmp_path):
    alone = compute(calls_run(tmp_path / "a", officer=False), write=False)["important"]
    imp = compute(calls_run(tmp_path / "o", officer=True), write=False)["important"]
    # the same item set with the officer and without (the `alert` records, not its routing)
    assert imp["items"] == alone["items"]
    assert {k: v["calls"] for k, v in imp["by_class"].items()} == {k: v["calls"] for k, v in alone["by_class"].items()}
    # it settled the pack warning before vehicle 5 came down: the harm call missed, with the officer
    harm = imp["by_class"]["harm"]
    assert (harm["calls"], harm["recall"], harm["missed_with_officer"]) == (1, 0.0, 1)
    assert imp["settled_by_officer"]["tier_1_or_2_followed"] == 1
    assert imp["settled_by_officer"]["wrong_by_truth"][0]["item"] == "alert:pack:5"
    # escalating a hold the policy answers itself is no precision: it warned of nothing
    assert imp["discretionary"]["escalated"] == 1 and imp["precision"] == 0.0


def test_a_release_at_the_deadline_has_not_reached_the_person_and_the_rule_is_the_same_without_an_officer(tmp_path):
    def run(d, officer: bool):
        log = Log()
        log.recs[0]["policy"]["officer"] = OFFICER
        if officer:
            log.watch(1)
        # a policy stop (only a person may send it), its hold 300 s
        log.intent(100, 1, "deliver", parcel="p-1", uids=["2"], held=["SEP_MARGINAL"], cell="stop")
        if officer:
            # the officer sits on it and releases it 15 s before it expires: too late to act on
            log.routed(101, "intent:1")
            log.released(385, "intent:1")
        log.expire(400, 1)
        # a second one, which the person decides
        log.intent(500, 2, "deliver", parcel="p-2", uids=["3"], held=["SEP_MARGINAL"], cell="stop")
        log.reject(520, 2)
        inbox = ([snap(0), snap(101, officer=["intent:1"]), snap(385, pending=[[1, "untriaged"]]), snap(400),
                  snap(500, pending=[[2, None]]), snap(520)] if officer else
                 [snap(0), snap(100, pending=[[1, None]]), snap(400), snap(500, pending=[[2, None]]), snap(520)])
        return log.write(d, run=RUN if officer else {**RUN, "officer": None, "arm": "careful"}, inbox=inbox)
    with_officer = compute(run(tmp_path / "o", True), write=False)["important"]
    alone = compute(run(tmp_path / "a", False), write=False)["important"]
    for imp in (with_officer, alone):
        # the order nobody decided is a miss either way: released with 15 s left, or never looked at
        s = imp["by_class"]["stop_or_override"]
        assert (s["calls"], s["reached"], s["recall"]) == (2, 1, 0.5)
        assert [x["item"] for x in imp["misses"]] == ["intent:1"]


def test_without_the_inbox_record_the_flood_says_why(tmp_path):
    m = compute(officer_run(tmp_path, with_inbox=False), write=False)
    assert m["flood"]["available"] is False and "inbox.jsonl" in m["flood"]["reason"]
    assert m["flood"]["person"]["total"] == 2, "the audit-based counts are still given"


def test_the_codes_an_order_may_be_turned_down_for_follow_the_logs_rules():
    from eval import policy_file
    from eval.measure import flood
    assert flood.TURN_DOWN_SPACING_SINCE == policy_file._rules_const("TURN_DOWN_SPACING_SINCE")
    import re
    rust = (policy_file.RULES_RS.parent / "officer.rs").read_text()
    spacing = re.search(r"pub const SPACING_CODES: \[&str; \d+\] = \[([^\]]*)\]", rust)
    assert spacing and tuple(re.findall(r'"([A-Z_]+)"', spacing.group(1))) == flood.SPACING_CODES, "the decide crate's"
    listed, both = ["GEOFENCE_RESTRICTED"], ["GEOFENCE_RESTRICTED", "SEP_HUB_ZONE"]
    # rules 23 (renumbered from 20 on 2026-12-06): a rules 22 log is commitments alone
    assert flood.turn_down_codes(both, listed, 23) and not flood.turn_down_codes(both, listed, 22)
    assert not flood.turn_down_codes(["SEP_HUB_ZONE"], listed, 23), "spacing alone is the person's"
    assert not flood.turn_down_codes(["GEOFENCE_RESTRICTED", "SEP_TRAFFIC_CONFLICT"], listed, 23)
    # rules 27: other traffic and a stale picture ride along too (never alone)
    assert flood.PATTERN_LIMITS_SINCE == policy_file._rules_const("PATTERN_LIMITS_SINCE")
    waited = re.search(r"pub const WAITED_OUT: \[&str; \d+\] = \[([^\]]*)\]", rust)
    assert waited and tuple(re.findall(r'"([A-Z_]+)"', waited.group(1))) == flood.WAITED_OUT, "the decide crate's"
    assert flood.turn_down_codes(["GEOFENCE_RESTRICTED", "SEP_TRAFFIC_CONFLICT"], listed, 27)
    assert not flood.turn_down_codes(["SEP_TRAFFIC_CONFLICT"], listed, 27)


def test_compare_carries_the_flood_table(tmp_path):
    officer_run(tmp_path)
    c = compare([tmp_path])
    row = c["flood"]["harbour-city"]["base/careful+fake-officer x1.0"]
    # measure-12: the fixture's items are two ordinary holds and two notices, and its pack ran flat on
    # the ground (tier 3): no call at all, so every class's recall is empty, never 0 or 1
    assert row["needs_cards_per_hour"] == 2.0 and row["important_calls"] == 0 and row["important_misses"] == 0
    assert row["recall_decision_alert"] is None and row["recall_harm"] is None
    txt = text_compare(c)
    assert "THE PERSON'S LOAD, THROUGHPUT AND RISK" in txt
    assert any(h["key"] == "important_recall_decision_alert" for h in c["headline"])
    assert not any(h["key"] == "important_recall" for h in c["headline"]), "never pooled"


def test_a_warning_is_about_the_harms_cause_not_a_coincidence(tmp_path):
    """measure-15 (important.toml version 3): a lost link before an independent drawn motor loss is
    no warning of it; a vehicle down of a placed batch fault warns its batch-mates."""
    import json

    log = Log()
    log.run_event()
    # vehicle 2: a lost link at 100 s, then a drawn motor loss at 300 s (each vehicle's own draw)
    log.alert(100, "raised", "link:2", "lost_link", severity="medium", uid="2")
    log.alert(130, "cleared", "link:2", "lost_link", uid="2")
    log.de(300, "disruption", uid="2", detail="motor_loss", id="motor-loss", type="motor_loss", source="drawn",
           phase="down", lat=37.82, lon=-122.46, down={"how": "under_parachute"})
    # vehicles 3 and 4 of batch A-1: the placed fault brings 3 down at 400 s, 4 at 640 s
    for t, u in ((400, "3"), (640, "4")):
        log.de(t, "disruption", uid=u, detail="motor_loss", id="motor-1", type="motor_loss", source="placed",
               cause="batch-A-1-mounts", phase="down", lat=37.82, lon=-122.46, down={"how": "under_parachute"})
    log.alert(401, "raised", "down:3", "vehicle_down", uid="3", decision=True)
    d = log.write(tmp_path / "r", run={"end_s": 3600.0, "disruptions": {"faults": [
        {"id": "motor-1", "type": "motor_loss", "cause": "batch-A-1-mounts", "batch": "A-1", "uids": [3]}]}})
    (d / "work").mkdir()
    (d / "work" / "bridge-fleet.json").write_text(json.dumps({"vehicles": [
        {"uid": u, "batch": "A-1" if u in (3, 4) else "A-0", "home_hub": "hub-marina"} for u in (2, 3, 4)]}))
    imp = compute(d, write=False)["important"]
    calls = [c for c in imp["misses"] if c["call"] == "harm"]
    # the lost link is no warning of vehicle 2's motor loss: nothing about its cause came before it
    assert any(x["uid"] == "2" and x["why"] == "no item about its cause before it" for x in imp["harms_with_no_warning_list"])
    # vehicle 3's down warns vehicle 4, which shares the batch the fault names
    assert len(calls) == 1 and calls[0]["item"] == "alert:down:3"
    assert "batch A-1" in calls[0]["warnings"][0]
