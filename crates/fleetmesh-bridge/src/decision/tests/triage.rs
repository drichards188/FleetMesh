//! Rules 7 through the bridge (docs/design/watch-officer.md): with the watch officer on watch an
//! alert goes to it first and stays out of the person's Inbox until it says or its deadline
//! passes; a held order it turns down is the dispatcher's own withdrawal; and the log replays.

use super::*;
use crate::decision::delivery_rt::Issue;
use crate::decision::triage::VerdictIn;
use fleetmesh_decide::officer::Verdict;

fn officer() -> fleetmesh_decide::AgentId {
    fleetmesh_decide::AgentId::new("agent-watch")
}

fn issue(r: &Rig, kind: &'static str, id: &str) {
    let until = fleetmesh_decide::Clock::now(&r.clock).plus_ms(600_000);
    r.d.raise(
        id.into(),
        Issue {
            kind,
            uid: Some(fleetmesh_decide::Uid::new("7")),
            problem: "p-9 was not delivered".into(),
            did: "7 kept it and is bringing it back".into(),
            recommend: "nothing is needed for safety".into(),
            at_wall_s: clock::wall(),
            until_ms: Some(until.0),
            intent: None,
            track_ids: Vec::new(),
        },
    );
}

fn person_sees(r: &Rig, id: &str) -> Option<Value> {
    r.d.inbox_json()["alerts"].as_array().expect("alerts").iter().find(|a| a["id"] == id).cloned()
}

fn officer_sees(r: &Rig, id: &str) -> Option<Value> {
    r.d.inbox_json_for_agents()["alerts"].as_array().expect("alerts").iter().find(|a| a["id"] == id).cloned()
}

#[tokio::test(start_paused = true)]
async fn an_alert_goes_to_the_officer_first_and_reaches_the_person_only_as_it_says_or_at_its_deadline() {
    let r = rig();
    r.vehicle(7, Firmware::Copter, "delivery_drone", (LAT, LON));
    // with no officer, the person sees an alert at once
    issue(&r, "drop_not_clear", "delivery:p-1");
    r.d.tick();
    assert!(person_sees(&r, "drop_not_clear@delivery:p-1").is_some());
    // the officer comes on watch: what the person has stays theirs, what comes next goes to it
    r.d.agent_seen(&officer());
    r.d.tick();
    issue(&r, "drop_not_clear", "delivery:p-9");
    assert!(person_sees(&r, "drop_not_clear@delivery:p-9").is_none(), "arriving: not the person's yet");
    r.d.tick();
    assert!(person_sees(&r, "drop_not_clear@delivery:p-1").is_some());
    assert!(person_sees(&r, "drop_not_clear@delivery:p-9").is_none());
    let mine = officer_sees(&r, "drop_not_clear@delivery:p-9").expect("the officer sees it");
    assert_eq!((mine["triage"]["stage"].as_str(), mine["triage"]["item"].as_str()), (Some("with_officer"), Some("alert:drop_not_clear@delivery:p-9")));
    // handled: it stays out of the person's Inbox and in the audit trail
    let v = VerdictIn { verdict: Verdict::Handled, note: "automation kept the parcel; it is tried again in 10 min".into(), recommendation: None, intents: vec![] };
    r.d.triage_verdict(&officer(), "alert:drop_not_clear@delivery:p-9", v).expect("the policy lets it handle a drop_not_clear");
    assert!(person_sees(&r, "drop_not_clear@delivery:p-9").is_none());
    assert_eq!(r.d.triage_json()["counts"]["handled"], 1);
    // while it is still raised the officer's Inbox says it is handled, not with it (bd
    // fleetmesh-ic4.7: it read with_officer, and the officer triaged it again and was refused)
    let mine = officer_sees(&r, "drop_not_clear@delivery:p-9").expect("still raised: the officer sees it");
    assert_eq!((mine["triage"]["stage"].as_str(), mine["triage"]["item"].as_str()), (Some("handled"), Some("alert:drop_not_clear@delivery:p-9")));
    assert!(mine["triage"]["note"].as_str().is_some_and(|n| n.contains("tried again in 10 min")), "{mine}");
    // one it may not handle; then one it leaves: the deadline sends it to the person
    // (2026-12-06: a nav_monitor became a notice the officer settles; a return automation stopped
    // trying is the person's)
    issue(&r, "return_failed", "nav:7");
    r.d.tick();
    let v = VerdictIn { verdict: Verdict::Handled, note: "fine".into(), recommendation: None, intents: vec![] };
    assert!(r.d.triage_verdict(&officer(), "alert:nav:7", v).is_err(), "return_failed is not the officer's to settle");
    // rules 28: what it cannot settle is the person's at once, its advice after
    let shown = person_sees(&r, "nav:7").expect("the person's at once");
    assert_eq!((shown["triage"]["stage"].as_str(), shown["triage"]["advice"].as_str()), (Some("bypassed"), Some("pending")), "{shown}");
    let v = VerdictIn { verdict: Verdict::Escalated, note: "its link is weak there".into(), recommendation: Some("land it where it is [land]".into()), intents: vec![] };
    r.d.triage_verdict(&officer(), "alert:nav:7", v).expect("its advice");
    assert_eq!(person_sees(&r, "nav:7").expect("still the person's")["triage"]["stage"], "escalated");
    issue(&r, "drop_not_clear", "delivery:p-8");
    r.d.agent_seen(&officer());
    r.d.tick();
    r.d.agent_acted(&officer());
    let alert_s = r.d.lock().engine.policy().officer.as_ref().expect("[officer]").deadline_s.alert;
    r.clock.advance_ms(i64::from(alert_s) * 1000 + 1_000);
    r.d.agent_seen(&officer());
    r.d.tick();
    let shown = person_sees(&r, "drop_not_clear@delivery:p-8").expect("the deadline passed: the person's");
    assert_eq!(shown["triage"]["stage"], "untriaged");
    r.replays();
}

/// Rules 31 (`PATTERN_VERDICTS_SINCE`): one verdict for a pattern settles each of its items waiting
/// with the officer, each logged as its own; the fleet's own spacing waits are one pattern.
#[tokio::test(start_paused = true)]
async fn from_rules_31_one_verdict_settles_a_pattern() {
    let r = rig();
    let hub = r.d.places.hubs["hub-presidio"].at();
    r.vehicle(7, Firmware::Copter, "delivery_drone", (hub.lat, hub.lon));
    sleep(Duration::from_millis(500)).await;
    r.d.agent_seen(&officer());
    r.d.tick();
    for p in ["p-1", "p-2", "p-3"] {
        issue(&r, "fleet_conflict", &format!("fleet:{p}"));
    }
    r.d.tick();
    let view = r.d.inbox_json_for_agents();
    let inc = view["incidents"].as_array().expect("incidents").iter().find(|i| i["family"] == "separation").cloned().expect("one pattern of the fleet's spacing");
    assert_eq!(inc["waiting"].as_array().map(Vec::len), Some(3), "{inc}");
    let v = VerdictIn { verdict: Verdict::Handled, note: "automation sequences them".into(), recommendation: None, intents: vec![] };
    let out = r.d.triage_verdict(&officer(), &format!("incident:{}", inc["id"].as_str().expect("id")), v).expect("one verdict");
    assert_eq!(out["items"].as_array().map(Vec::len), Some(3), "{out}");
    assert_eq!(r.d.triage_json()["counts"]["handled"], 3);
    let v = VerdictIn { verdict: Verdict::TurnedDown, note: "no".into(), recommendation: None, intents: vec![] };
    assert!(r.d.triage_verdict(&officer(), "incident:separation@hub-presidio", v).is_err(), "never a turn-down");
    r.replays();
}

#[tokio::test(start_paused = true)]
async fn the_officer_settles_a_notice_of_traffic_automation_keeps_clear_of() {
    // 2026-12-02: a notice asks the person nothing; under the shipped policy unidentified traffic
    // near one of ours goes to the officer first (it went straight to the person before) and the
    // officer may settle it
    let r = rig();
    r.vehicle(7, Firmware::Copter, "delivery_drone", (LAT, LON));
    r.d.agent_seen(&officer());
    r.d.tick();
    issue(&r, "traffic_noncooperative_near", "traffic_noncoop:trk-1");
    r.d.tick();
    assert!(person_sees(&r, "traffic_noncoop:trk-1").is_none(), "with the officer first");
    let v = VerdictIn { verdict: Verdict::Handled, note: "automation keeps 7 clear of it: it holds where it is".into(), recommendation: None, intents: vec![] };
    r.d.triage_verdict(&officer(), "alert:traffic_noncoop:trk-1", v).expect("the policy lets it settle the notice");
    assert!(person_sees(&r, "traffic_noncoop:trk-1").is_none(), "settled: in the Officer log, not the Inbox");
    let handle = r.d.lock().engine.policy().officer.as_ref().expect("[officer]").handle.alerts.clone();
    for kind in ["lost_link", "not_moving", "left_task", "task_failed", "ack_timeout"] {
        assert!(handle.iter().any(|k| k == kind), "the officer may settle {kind}");
    }
    r.replays();
}

#[tokio::test(start_paused = true)]
async fn a_turned_down_order_is_the_dispatchers_own_withdrawal() {
    let r = rig();
    r.vehicle(7, Firmware::Copter, "delivery_drone", (LAT, LON));
    sleep(Duration::from_millis(500)).await;
    let zone = r.d.places().drop_zones.keys().next().expect("a drop zone").clone();
    let req = IntentRequest {
        task: "confirm_drop_zone".into(),
        uids: vec![7],
        params: crate::tasks::TaskParams { parcel: Some("p-1".into()), drop_zone: Some(zone), ..Default::default() },
        constraints: Default::default(),
        rationale: Some("a held order of the dispatcher's, for the test".into()),
        group: None,
    };
    let id = r.d.agent_propose(&fleetmesh_decide::AgentId::new("dispatcher"), req).await.expect("proposed").id;
    {
        let core = r.d.lock();
        let i = core.engine.intent(id).expect("intent");
        assert_eq!(i.state(), fleetmesh_decide::State::PendingApproval, "{:?}", i.checks());
    }
    // not one of the dispatcher's jobs: refused, nothing withdrawn
    assert!(r.d.officer_turn_down(id, &officer(), "thin margin").is_err());
    r.d.test_job("7", "p-1", true, id);
    r.d.officer_turn_down(id, &officer(), "the margin home is thin over water").expect("turned down");
    let core = r.d.lock();
    assert_eq!(core.engine.intent(id).expect("intent").state(), fleetmesh_decide::State::Voided);
    drop(core);
    assert_eq!(r.d.test_turned_down("7"), Some(true));
    let log = r.log.text();
    assert!(log.contains("turned down by the watch officer agent-watch: the margin home is thin over water"), "the dispatcher's withdrawal carries the officer's reason");
    r.replays();
}

/// The Inbox read while the decision loop ticks, with the officer on watch and items in triage:
/// never a deadlock (the read took triage's lock, then the decision lock, while the tick took them
/// the other way round, and a live bridge hung on its next stop).
#[tokio::test(start_paused = true)]
async fn the_inbox_is_read_while_the_loop_ticks_without_a_deadlock() {
    let r = rig();
    r.vehicle(7, Firmware::Copter, "delivery_drone", (LAT, LON));
    r.d.agent_seen(&officer());
    r.d.tick();
    for n in 0..20 {
        issue(&r, "drop_not_clear", &format!("delivery:p-{n}"));
    }
    let d = r.d.clone();
    let (tx, rx) = std::sync::mpsc::channel();
    let reader = std::thread::spawn(move || {
        for _ in 0..400 {
            let _ = d.inbox_json();
            let _ = d.inbox_json_for_agents();
            let _ = d.triage_json();
            let _ = d.triage_waiting();
        }
        let _ = tx.send(());
    });
    let ticker = {
        let d = r.d.clone();
        std::thread::spawn(move || {
            for _ in 0..400 {
                d.agent_seen(&officer());
                d.tick();
            }
        })
    };
    assert!(rx.recv_timeout(std::time::Duration::from_secs(30)).is_ok(), "the Inbox read and the tick deadlocked");
    reader.join().expect("reader");
    ticker.join().expect("ticker");
}

#[tokio::test(start_paused = true)]
async fn a_vehicle_whose_item_is_with_the_officer_does_not_ask_for_the_person() {
    // the fleet view (a hub's "need you", a fleet row) says what the person's Inbox says: an item
    // the officer still holds is the officer's, one it passed on is the person's
    let r = rig();
    r.vehicle(7, Firmware::Copter, "delivery_drone", (LAT, LON));
    r.d.agent_seen(&officer());
    r.d.tick();
    issue(&r, "drop_not_clear", "delivery:p-9");
    r.d.tick();
    let row = |r: &Rig| {
        let f = r.d.fleet_json();
        let v = f["vehicles"].as_array().expect("vehicles").iter().find(|v| v["uid"] == 7).cloned().expect("vehicle 7");
        (v["state"].as_str().unwrap_or("").to_string(), v["why"].as_str().unwrap_or("").to_string())
    };
    let (state, why) = row(&r);
    assert_eq!(state, "holding", "{why}");
    assert!(why.contains("with the watch officer"), "{why}");
    let v = VerdictIn { verdict: Verdict::Escalated, note: "the zone keeps filling".into(), recommendation: Some("Send it to another zone".into()), intents: vec![] };
    r.d.triage_verdict(&officer(), "alert:drop_not_clear@delivery:p-9", v).expect("an escalation");
    let (state, why) = row(&r);
    assert_eq!(state, "attention", "passed on: the person's ({why})");
}

/// Rules 28 (OFFICER_ADVISES_SINCE): an officer that polls but does not answer what it holds
/// within `answer_within_s` is off watch, its items the person's, until it acts again.
#[tokio::test(start_paused = true)]
async fn an_officer_that_polls_without_answering_goes_off_watch_until_it_acts() {
    let r = rig();
    r.vehicle(7, Firmware::Copter, "delivery_drone", (LAT, LON));
    r.d.agent_seen(&officer());
    r.d.tick();
    issue(&r, "drop_not_clear", "delivery:p-3");
    r.d.tick();
    assert!(person_sees(&r, "drop_not_clear@delivery:p-3").is_none(), "with the officer");
    let within = r.d.lock().engine.policy().officer.as_ref().expect("[officer]").answer_within_s.expect("answer_within_s");
    for _ in 0..=within / 10 {
        r.clock.advance_ms(10_000);
        r.d.agent_seen(&officer());
        r.d.tick();
    }
    let shown = person_sees(&r, "drop_not_clear@delivery:p-3").expect("unanswered: the person's");
    assert_eq!(shown["triage"]["why"], "officer_absent", "{shown}");
    assert_eq!(r.d.triage_json()["counts"]["on_watch"], false, "polls alone do not keep it on watch");
    r.d.agent_acted(&officer());
    r.d.agent_seen(&officer());
    r.d.tick();
    assert_eq!(r.d.triage_json()["counts"]["on_watch"], true, "back once it acts");
    r.replays();
}

/// Rules 28 (TRIAGE_ROUNDS_SINCE): a parcel's alert that turns from a notice the officer settled
/// into a failure is a new alert (its kind in its id), triaged afresh, and the change is logged; a
/// change of severity under the same id is a new round.
#[tokio::test(start_paused = true)]
async fn an_alert_that_changes_its_kind_or_severity_is_triaged_again() {
    let r = rig();
    r.vehicle(7, Firmware::Copter, "delivery_drone", (LAT, LON));
    r.d.agent_seen(&officer());
    r.d.tick();
    issue(&r, "drop_not_clear", "delivery:p-7");
    r.d.tick();
    let v = VerdictIn { verdict: Verdict::Handled, note: "tried again later".into(), recommendation: None, intents: vec![] };
    r.d.triage_verdict(&officer(), "alert:drop_not_clear@delivery:p-7", v).expect("handled");
    issue(&r, "delivery_failed", "delivery:p-7");
    r.d.agent_seen(&officer());
    r.d.tick();
    r.d.tick();
    let mine = officer_sees(&r, "delivery_failed@delivery:p-7").expect("a new alert");
    assert_eq!(mine["triage"]["stage"], "with_officer", "not carried over from the notice: {mine}");
    assert!(r.log.text().lines().any(|l| l.contains("\"phase\":\"changed\"") && l.contains("\"from_kind\":\"drop_not_clear\"")), "the change is logged");
    // its severity rises under the same id: a new round
    r.d.rt().controls.severity.insert("delivery:p-7".into(), crate::decision::alerts::Severity::High);
    r.d.agent_seen(&officer());
    r.d.tick();
    r.d.tick();
    assert!(r.log.text().lines().any(|l| l.contains("\"triage.closed\"") && l.contains("changed: delivery_failed")), "the old round closed");
    let routed = r.log.text().lines().filter(|l| l.contains("\"triage.routed\"") && l.contains("delivery_failed@delivery:p-7")).count();
    assert_eq!(routed, 2, "routed again");
    r.replays();
}

/// Rules 29 (`TURN_DOWN_AS_REJECTION_SINCE`): the watch officer's turn-down of a held delivery ends
/// as a person's rejection does: the parcel comes off at its hub, the vehicle is free at once, and
/// the parcel is offered again after `retry_after_s`, a try (not counted as a person's). Under
/// rules 28 the vehicle kept the parcel aboard, on the job, for `retry_after_s`.
#[tokio::test(start_paused = true)]
async fn from_rules_29_an_officers_turn_down_frees_the_vehicle_as_a_rejection_does() {
    for version in [fleetmesh_decide::TURN_DOWN_AS_REJECTION_SINCE - 1, fleetmesh_decide::TURN_DOWN_AS_REJECTION_SINCE] {
        let r = super::lost_link::rig_rules(version);
        r.vehicle(7, Firmware::Copter, "delivery_drone", (37.8040, -122.4650));
        sleep(Duration::from_millis(500)).await;
        let zone = "dz-harbour-17".to_string();
        r.d.test_parcel("p-1", "hub-presidio", &zone, 1.0, 1);
        r.d.test_loaded("7", "p-1");
        let req = IntentRequest {
            task: "confirm_drop_zone".into(),
            uids: vec![7],
            params: crate::tasks::TaskParams { parcel: Some("p-1".into()), drop_zone: Some(zone), ..Default::default() },
            constraints: Default::default(),
            rationale: Some("a held order of the dispatcher's, for the test".into()),
            group: None,
        };
        let id = r.d.agent_propose(&fleetmesh_decide::AgentId::new("dispatcher"), req).await.expect("proposed").id;
        r.d.test_job("7", "p-1", true, id);
        r.d.officer_turn_down(id, &officer(), "the margin home is thin over water").expect("turned down");
        r.d.test_follow().await;
        let (state, returns, by_person, _, waits, _) = r.d.test_parcel_view("p-1").expect("p-1");
        if version < fleetmesh_decide::TURN_DOWN_AS_REJECTION_SINCE {
            assert_eq!(r.d.test_job_state("7"), Some(("Deliver".to_string(), false)), "rules {version}: the vehicle keeps it, on the job");
            assert_eq!(state, "loaded", "rules {version}");
        } else {
            assert_eq!(r.d.test_job_state("7"), None, "rules {version}: the vehicle is free");
            assert_eq!((state, returns, by_person, waits), ("ready", 1, 0, true), "rules {version}: at its hub, a try, offered again later");
            assert!(r.log.text().contains("agent-watch turned down 7's delivery of p-1"), "said as the officer's");
        }
        let opts = replay::ReplayOptions { rules: replay::RulesAccepted::AtLeast(version), ..replay::ReplayOptions::default() };
        let report = replay::replay_str_with(&r.log.text(), &opts).expect("log parses");
        assert!(report.ok(), "rules {version}: replay mismatches: {:?}", report.mismatches);
    }
}
