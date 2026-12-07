"""measure-13 (METRICS.md): the measures read rules 28's records: the officer's advice on what the
person had at once, an alert whose severity changed, the reasons alerts cleared, rules 28's alert
ids, and where a run stopped."""

import json

import pytest

from eval.measure import compute
from eval.measure.model import _issue_parcel

from .logkit import Log, sample, vehicle

RUN = {"operators": 1, "clock": "charged", "operator": {"kind": "script"}, "operator_arm": "careful",
       "arm": "careful+fake-officer", "officer": {"id": "agent-watch", "kind": "fake"}}


def test_advice_on_what_the_person_has_at_once_is_no_delay_and_no_release(tmp_path):
    log = Log()
    log.run_event()
    log.watch(1)
    # rules 28: a hold the officer may not turn down goes to the person at once, advised later
    log.intent(100, 1, "deliver", parcel="p-1", uids=["2"], held=["WX_VISIBILITY_MARGINAL"], cell="ask_go")
    log.routed(100, "intent:1", route="person", why="the officer may not turn it down", advise=True)
    log.verdict(160, "intent:1", "escalated", recommendation="Send: inside the soft band")
    log.approve(200, 1)
    # a decision alert advised after the person acted on it
    log.alert(300, "raised", "weather:hub-marina", "hub_weather", decision=True)
    log.routed(300, "alert:weather:hub-marina", cls="alert", kind="hub_weather", route="person", advise=True)
    log.alert(320, "cleared", "weather:hub-marina", "hub_weather", why="op-1 chose ground_stop")
    log.verdict(380, "alert:weather:hub-marina", "escalated", recommendation="Bring them home")
    # one the officer never advised on
    log.alert(400, "raised", "spoof:3", "spoof_suspected", uid="3", decision=True)
    log.routed(400, "alert:spoof:3", cls="alert", kind="spoof_suspected", route="person", advise=True)
    # and an ordinary officer round, released at its deadline
    log.alert(500, "raised", "link:4", "lost_link", severity="medium", uid="4")
    log.routed(500, "alert:link:4", cls="alert", kind="lost_link")
    log.released(800, "alert:link:4")
    looks = [{"t_s": 200.0, "item": "intent:1", "action": "approve", "status": 200},
             {"t_s": 318.0, "item": "alert:weather:hub-marina", "action": "control", "status": 200}]
    m = compute(log.write(tmp_path / "r", run=RUN, decisions=looks), write=False)
    tr = m["triage"]
    a = tr["advice"]
    assert a["items"]["total"] == 3 and a["given"]["total"] == 2 and a["not_given"]["total"] == 1
    assert a["routing_to_advice_s"]["n"] == 2 and a["routing_to_advice_s"]["max"] == pytest.approx(80.0)
    assert a["before_the_answer"] == 1, "the hold's advice came before the approval; the alert's after its control"
    assert a["agreement"]["followed_send"] == 1
    assert tr["orphan_records"]["count"] == 0, "advice closes its own round"
    # never an officer verdict, a delay or a release
    assert tr["verdicts"]["escalated"]["total"] == 0
    assert tr["released_untriaged"]["total"] == 1, "only the officer's own round"
    assert tr["delay"]["routing_to_person_s"]["n"] == 1
    assert tr["routed"]["to_person"]["with_advice_to_follow"]["total"] == 3
    # each reached the person when it was routed
    held = next(i for i in m["impact"]["items"] if i.get("item") == "intent:1") if m["impact"]["items"] else None
    assert held is None or held.get("reached_s", 100.0) == pytest.approx(100.0)
    # an alert the person's own control cleared within the time to act is a call answered, not moot
    imp = m["important"]
    assert imp["alerts_ended"]["by_a_person"] == 1
    assert imp["by_class"]["decision_alert"]["calls"] == 2


def test_a_change_of_severity_is_a_new_round_and_a_change_of_kind_is_a_new_id(tmp_path):
    log = Log()
    log.run_event()
    # a parcel at risk: a notice, then high when it was seen to be an urgent one's
    log.alert(100, "raised", "at_risk:p-9", "parcel_at_risk", severity="info")
    log.alert(400, "changed", "at_risk:p-9", "parcel_at_risk", severity="high", from_kind="parcel_at_risk",
              from_severity="info")
    log.alert(900, "cleared", "at_risk:p-9", "parcel_at_risk", why="no longer at risk: delivered")
    # rules 28: an order's alert carries its kind in its id: a change of kind is a new id
    log.alert(200, "raised", "drop_not_clear@delivery:p-5", "drop_not_clear", severity="medium")
    log.alert(500, "changed", "delivery_failed@delivery:p-5", "delivery_failed", severity="medium",
              from_kind="drop_not_clear", from_severity="medium")
    log.alert(500, "raised", "delivery_failed@delivery:p-5", "delivery_failed", severity="medium")
    log.alert(500, "cleared", "drop_not_clear@delivery:p-5", "drop_not_clear",
              why="automation withdrew it: its cause ended, or its time to show passed")
    m = compute(log.write(tmp_path / "r", run={**RUN, "officer": None, "arm": "careful"}), write=False)
    imp = m["important"]
    assert imp["items"] == 4, "two rounds of the parcel at risk, and one alert of each kind"
    assert imp["alerts_ended"] == {"by_a_person": 0, "by_automation_or_its_condition": 2, "severity_changed": 1,
                                   "unknown": 0, "open_at_end": 1}
    # the high round is a decision alert (version 2 of important.toml); nobody looked at it
    assert imp["by_class"]["decision_alert"]["calls"] == 1 and imp["by_class"]["decision_alert"]["reached"] == 0


def test_an_order_declined_at_intake_is_offered_demand_in_the_value_section(tmp_path):
    log = Log()
    log.run_event()
    log.job(10, "p-1", price=10.0)
    log.intent(11, 1, "deliver", parcel="p-1")
    log.done(300, 1)
    log.delivered(300, "p-1")
    log.de(200, "parcel", parcel="p-med", detail="p-med declined", state="declined", reason="weather",
           **{"from": "hub-marina"}, to="dz-city-02",
           would_be={"price_usd": 20.0, "ordered_s": 200, "due_s": 500, "mode": "last_mile",
                     "class": "medical_emergency", "late_is_harm": True,
                     "commitment": {"name": "time_critical", "cut_off": True, "miss_usd": 50.0}})
    m = compute(log.write(tmp_path / "r", run={"end_s": 3600.0, "duration_s": 3600.0}), write=False)
    v = m["value"]
    assert v["jobs_by_state"]["declined"] == 1 and v["jobs_offered"] == 2
    assert v["value_offered_usd"] == pytest.approx(30.0) and v["capture_ratio"] == pytest.approx(10.0 / 30.0, abs=1e-4)
    assert v["capture_ratio"] == pytest.approx(m["shortfall"]["captured_share"], abs=1e-4), "the same demand"
    assert v["on_time_of_offered"] == 0.5
    assert v["value_lost_by_cause_usd"]["declined_at_intake"] == 20.0
    assert v["penalties_usd"] == 0.0, "no promise was made"
    assert v["declined_miss_usd_if_charged"] == 50.0, "reported beside the penalties, not in them"
    s = m["harm"]["service_harm"]
    assert s["medical_emergency_declined"]["count"] == 1 and s["medical_emergency_not_delivered"]["count"] == 1


def test_stand_downs_inspections_van_trips_and_transfers_from_rules_28_records(tmp_path):
    log = Log()
    log.run_event()
    log.add(100, "play.adopted", play={"id": 4, "kind": "stand_down", "hub": "hub-marina", "recall": False,
                                       "scope": "delivery drone airframe batch A-1", "by": "op-1"}, session=1)
    for t, uid in ((200, "2"), (260, "3")):
        log.de(t, "inspection", uid=uid, detail="inspected", phase="started", play=4, hub="hub-marina", inspect_s=900)
    log.de(1100, "inspection", uid="2", detail="done", phase="done", play=4, reboot=True)
    log.add(1100, "play.released", play=4, uid="2", why="inspected by the hub's crew")
    log.add(1160, "play.released", play=4, uid="3", why="inspected by the hub's crew")
    log.add(1160, "play.ended", play=4, why="every vehicle of it inspected (or down)")
    # two van trips by their ids (rules 28), the second within the old window, and a transfer
    for t, pid, trip in ((300, "p-1", "van-1"), (300, "p-2", "van-1"), (330, "p-3", "van-2")):
        log.job(10, pid, price=6.0)
        log.de(t, "parcel", parcel=pid, detail="moved by van", state="diverted", play=5, **{"from": "hub-a"},
               to="hub-b", by="van", trip=trip, trip_parcels=2)
    log.job(10, "p-4", price=6.0)
    log.de(400, "transfer", parcel="p-4", detail="moves", to="hub-b", mass_kg=1.0, **{"from": "hub-a"})
    m = compute(log.write(tmp_path / "r", run={"end_s": 3600.0, "duration_s": 3600.0}), write=False)
    sd = m["shortfall"]["stand_downs"]
    assert sd["count"] == 1 and sd["vehicles_released"] == 2 and sd["inspections_started"] == 2
    (s,) = sd["stand_downs"]
    assert s["minutes"] == pytest.approx(17.7, abs=0.05) and s["recall"] is False
    assert s["ended"] == "every vehicle of it inspected (or down)"
    lines = m["cost"]["other_losses"]["lines"]
    assert lines["inspection"]["count"] == 2 and lines["inspection"]["crew_hours"] == 0.5
    assert lines["inspection"]["usd"] == pytest.approx(2 * 0.25 * 27.0 * 1.427, abs=0.02)
    assert lines["van"]["count"] == 2 and lines["van"]["trips_logged"] == 2, "two trips by their ids, not one window"
    assert lines["transfer"]["count"] == 1 and lines["transfer"]["usd"] == pytest.approx(27.0 * 1.427 / 60, abs=0.01)


def test_a_stand_down_answering_a_compressed_strike_is_charged_at_the_real_rate(tmp_path):
    log = Log()
    log.run_event()
    log.job(10, "p-1", price=5.0)
    # a motor loss drawn at 600 times its rate brings 13 down; a placed fault brings 20 down
    log.de(100, "disruption", uid="13", detail="motor loss", id="motor-loss", type="motor_loss", source="drawn",
           phase="strike", hazard={"per": "flight_hour", "rate": 0.00017, "compress": 600.0})
    log.de(100, "down", uid="13", detail="came down", how="a thrust loss", cause="motor")
    log.alert(101, "raised", "down:13", "vehicle_down", uid="13", decision=True)
    log.de(200, "disruption", uid="20", detail="placed", id="f-1", type="motor_loss", source="placed", phase="strike")
    log.alert(201, "raised", "down:20", "vehicle_down", uid="20", decision=True)
    for play, t, alert in ((1, 150, "down:13"), (2, 250, "down:20")):
        log.add(t, "play.adopted", play={"id": play, "kind": "stand_down", "hub": "hub-marina", "by": "op-1",
                                         "scope": f"batch {play}"}, session=1)
        log.add(t, "operator.action", operator="op-1", session=1, action="alert.stand_down_batch",
                detail=json.dumps({"alert": alert, "kind": "vehicle_down", "control": "stand_down_batch",
                                   "did": {"play": play}}))
    # vehicle 5 inspected for both plays at overlapping times: one inspection of 1,200 s, whole
    # (one of its plays answered a placed fault); 6 for play 1 alone: 900 s at 1/600; 7 for play 2
    for t, uid, play in ((300, "5", 1), (600, "5", 2), (300, "6", 1), (300, "7", 2)):
        log.de(t, "inspection", uid=uid, detail="inspected", phase="started", play=play, hub="hub-marina", inspect_s=900)
    m = compute(log.write(tmp_path / "r", run={"end_s": 3600.0, "duration_s": 3600.0}), write=False)
    sds = {s["play"]: s for s in m["shortfall"]["stand_downs"]["stand_downs"]}
    assert sds["1"]["answered"]["hazard"] == "motor-loss" and sds["1"]["answered"]["compress"] == 600.0
    assert sds["2"]["answered"]["compress"] == 1.0, "a placed fault stays whole"
    ins = m["cost"]["other_losses"]["lines"]["inspection"]
    assert (ins["count"], ins["records"]) == (3, 4)
    per_s = 27.0 * 1.427 / 3600.0
    assert ins["usd_as_drawn"] == pytest.approx(per_s * (1200 + 900 + 900), abs=0.02)
    assert ins["usd"] == pytest.approx(per_s * (1200 + 900 / 600.0 + 900), abs=0.02)


def test_a_van_for_an_outage_that_outlasts_the_run_is_charged_its_share_inside_the_run(tmp_path):
    log = Log()
    log.run_event()
    # an outage at 100 s said to be short, revised at 200 s to 90 minutes: it outlasts the 1,800 s run
    log.de(100, "disruption", detail="outage", id="o-1", type="hub_outage", source="placed", where="world",
           phase="start", hub="hub-a", restore_est_s=600.0, duration_s=9999.0)
    log.de(200, "disruption", detail="revised", id="o-1", type="hub_outage", source="placed", where="world",
           phase="revised", hub="hub-a", estimate_s=5400.0)
    log.job(150, "p-1", price=8.0, frm="hub-a", due_in_s=1000.0)
    log.de(300, "parcel", parcel="p-1", detail="moved by van", state="diverted", play=1, **{"from": "hub-a"},
           to="hub-b", by="van", trip="van-1", trip_parcels=1, ready_in_s=600.0)
    # a second hub's van trip with no outage: charged whole
    log.job(160, "p-2", price=8.0, frm="hub-c", due_in_s=1000.0)
    log.de(400, "parcel", parcel="p-2", detail="moved by van", state="diverted", play=2, **{"from": "hub-c"},
           to="hub-b", by="van", trip="van-2", trip_parcels=1, ready_in_s=600.0)
    m = compute(log.write(tmp_path / "r", run={"end_s": 1800.0, "duration_s": 1800.0}), write=False)
    van = m["cost"]["other_losses"]["lines"]["van"]
    share = (1800.0 - 300.0) / (200.0 + 5400.0 - 300.0)
    assert van["usd_full"] == 80.0 and van["usd"] == pytest.approx(40.0 * share + 40.0, abs=0.01)
    (mt,) = van["matched"]
    assert mt["stated_end_s"] == 5600.0 and mt["share"] == pytest.approx(share, abs=1e-4)
    (b,) = m["cost"]["other_losses"]["beyond_run"]["hub_outages"]
    assert b["hub"] == "hub-a" and b["minutes_after_the_run"] == pytest.approx((5600.0 - 1800.0) / 60.0, abs=0.1)
    # each van's 600 s is in service, then its parcel waits for a vehicle at the other hub
    assert m["value"]["delay_s_by_cause"]["service"] == pytest.approx(1200.0, abs=1.0)
    # measure-14: no divert in force at the end, so the hub's orders over the rest of the stated
    # period (one in the 1,800 s window: 2 an hour) wait at the dark hub, forgone at their price
    orders = 2.0 * (5600.0 - 1800.0) / 3600.0
    assert b["position"] == "waits at the dark hub" and b["usd"] == pytest.approx(orders * 8.0, abs=0.01)
    ahead = m["cost"]["other_losses"]["lines"]["outage_ahead"]
    assert ahead["usd"] == b["usd"]


def test_an_outage_ahead_carried_by_a_divert_is_charged_the_vans_it_needs(tmp_path):
    # measure-14: the same outage with a divert of the hub in force at the end: the run is charged the
    # share of its trip it did not carry and one trip each van_gather_s of the rest while orders come
    log = Log()
    log.run_event()
    log.de(100, "disruption", detail="outage", id="o-1", type="hub_outage", source="placed", where="world",
           phase="start", hub="hub-a", restore_est_s=5400.0, duration_s=9999.0)
    log.add(250, "play.adopted", play={"id": 1, "kind": "divert", "hub": "hub-a", "to": "hub-b"})
    for i in range(4):
        log.job(150 + i, f"p-{i}", price=8.0, frm="hub-a", due_in_s=1000.0)
    log.de(300, "parcel", parcel="p-0", detail="moved by van", state="diverted", play=1, **{"from": "hub-a"},
           to="hub-b", by="van", trip="van-1", trip_parcels=1, ready_in_s=600.0)
    m = compute(log.write(tmp_path / "r", run={"end_s": 1800.0, "duration_s": 1800.0}), write=False)
    (b,) = m["cost"]["other_losses"]["beyond_run"]["hub_outages"]
    share = (1800.0 - 300.0) / (5500.0 - 300.0)
    # 8 orders an hour over 3,700 s: 8.2, so 9 trips' worth of orders, but one van each 900 s: 5 trips
    assert b["position"] == "carried by van" and b["usd"] == pytest.approx(5 * 40.0 + 40.0 * (1 - share), abs=0.01)


def test_goodwill_of_orders_turned_away_or_failed_is_counted_and_priced(tmp_path):
    log = Log()
    log.run_event()
    log.de(200, "parcel", parcel="p-9", detail="declined", state="declined", reason="weather",
           **{"from": "hub-a"}, to="dz-1", would_be={"price_usd": 7.0, "ordered_s": 200, "due_s": 2000})
    log.job(10, "p-1", price=6.0)
    log.intent(11, 1, "deliver", parcel="p-1")
    log.failed(500, "p-1", ended="failed", intent=1)
    m = compute(log.write(tmp_path / "r", run={"end_s": 3600.0, "duration_s": 3600.0}), write=False)
    ol = m["cost"]["other_losses"]
    g = ol["lines"]["goodwill"]
    # measure-17: priced, the share of a year's custom a lost order takes x 5.3 orders x 0.48 x its price
    assert (g["count"], g["declined"], g["failed"]) == (2, 1, 1)
    assert g["usd"] == pytest.approx(0.17 * 5.3 * 0.48 * (7.0 + 6.0), abs=0.01)
    assert "goodwill" not in ol["unpriced"] and ol["lines"]["contact"]["usd"] == pytest.approx(8.01)
    assert m["risk"]["bottom_line"]["lines_usd"]["other_losses"] == pytest.approx(-ol["total_usd"])


def test_rules_28_alert_ids_name_their_parcel():
    assert _issue_parcel({"id": "delivery:p-1"}) == "p-1"
    assert _issue_parcel({"id": "delivery_failed@delivery:p-2"}) == "p-2"
    assert _issue_parcel({"id": "at_risk:p-3"}) == "p-3"
    assert _issue_parcel({"id": "not_moving@op:7"}) is None


def test_a_run_stopped_early_is_judged_where_it_ended(tmp_path):
    log = Log()
    log.run_event()
    log.job(10, "p-1", price=10.0, due_in_s=1000.0)    # due at 1,010 s: after the run stopped
    log.job(10, "p-2", price=10.0, due_in_s=100.0)     # due at 110 s: past due when it stopped
    run = {"ok": False, "end_s": 3600.0, "ended_s": 600.0,
           "stopped_early": {"ended_s": 600.0, "end_s": 3600.0, "why": "killed"}}
    truth = [sample(t, [vehicle(1, 37.8, -122.4)]) for t in range(0, 601, 30)]
    m = compute(log.write(tmp_path / "r", run=run, truth=truth), write=False)
    v = m["value"]
    assert v["jobs_by_state"]["carried"] == 1 and v["jobs_by_state"]["open_past_due"] == 1
    h = m["header"]["run_valid"]
    assert h["valid"] is False and h["ended_s"] == 600.0
    assert any("stopped early" in w for w in h["why"])
