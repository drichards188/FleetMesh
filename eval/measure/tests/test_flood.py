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


def test_important_calls_and_the_officers_misses(tmp_path):
    m = compute(officer_run(tmp_path), write=False)
    imp = m["important"]
    assert imp["available"] is True
    # the order and the alert it may not settle are the policy's for the person; the notice is
    # important because the battery ran out after it; the turned-down gust hold is not important
    assert imp["important"] == 3 and imp["important_reserved"] == 2 and imp["important_by_harm"] == 1
    assert imp["calls"] == 3 and imp["reached"] == 2 and imp["recall"] == 0.6667
    assert [x["item"] for x in imp["misses"]] == ["alert:fleet_conflict:3"]
    assert imp["misses"][0]["note"] == "automation keeps them apart"
    assert imp["settled_by_officer"]["items"] == 2 and imp["settled_by_officer"]["tier_1_or_2_followed"] == 1
    assert imp["escalated"] == 1 and imp["precision"] == 1.0


def test_a_release_at_the_deadline_has_not_reached_the_person_and_the_rule_is_the_same_without_an_officer(tmp_path):
    def run(d, officer: bool):
        log = Log()
        log.recs[0]["policy"]["officer"] = OFFICER
        if officer:
            log.watch(1)
        # a held order the policy reserves for the person, its hold 300 s
        log.intent(100, 1, "deliver", parcel="p-1", uids=["2"], held=["SEP_MARGINAL"])
        if officer:
            # the officer sits on it and releases it 15 s before it expires: too late to act on
            log.routed(101, "intent:1")
            log.released(385, "intent:1")
        log.expire(400, 1)
        # a second one, which the person decides
        log.intent(500, 2, "deliver", parcel="p-2", uids=["3"], held=["SEP_MARGINAL"])
        log.reject(520, 2)
        inbox = ([snap(0), snap(101, officer=["intent:1"]), snap(385, pending=[[1, "untriaged"]]), snap(400),
                  snap(500, pending=[[2, None]]), snap(520)] if officer else
                 [snap(0), snap(100, pending=[[1, None]]), snap(400), snap(500, pending=[[2, None]]), snap(520)])
        return log.write(d, run=RUN if officer else {**RUN, "officer": None, "arm": "careful"}, inbox=inbox)
    with_officer = compute(run(tmp_path / "o", True), write=False)["important"]
    alone = compute(run(tmp_path / "a", False), write=False)["important"]
    for imp in (with_officer, alone):
        # the order nobody decided is a miss either way: released with 15 s left, or never got to
        assert (imp["calls"], imp["calls_reserved"], imp["reached"], imp["recall"]) == (2, 2, 1, 0.5)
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


def test_compare_carries_the_flood_table(tmp_path):
    officer_run(tmp_path)
    c = compare([tmp_path])
    row = c["flood"]["harbour-city"]["base/careful+fake-officer x1.0"]
    assert row["needs_cards_per_hour"] == 2.0 and row["important_recall"] == 0.667 and row["important_misses"] == 1
    assert row["misses"][0]["item"] == "alert:fleet_conflict:3" and row["misses"][0]["seed"] == 11
    txt = text_compare(c)
    assert "THE PERSON'S LOAD, THROUGHPUT AND RISK" in txt and "miss: " in txt
    assert "important calls that did not reach the person" in html_compare(c).lower()
    assert any(h["key"] == "important_recall" for h in c["headline"])
