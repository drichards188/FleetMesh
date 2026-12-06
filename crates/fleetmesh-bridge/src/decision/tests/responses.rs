//! Rules 28 (`ALERT_CONTROLS_SINCE`): every alert offers a control that changes its outcome, each
//! logged as the person's action naming the alert, and the loops close.

use fleetmesh_decide::Clock as _;
use fleetmesh_decide::plays::{PlayKind, PlayLimits};

use super::*;
use crate::decision::controls::ControlBody;
use crate::decision::delivery_rt::Issue;
use crate::decision::plays::PlayAsk;

const HUB: (f64, f64) = (37.8040, -122.4650);

fn controls(r: &Rig, id: &str) -> Vec<String> {
    let inbox = r.d.inbox_json();
    let card = inbox["alerts"].as_array().expect("alerts").iter().find(|a| a["id"] == id).cloned().unwrap_or_else(|| panic!("no card {id}: {inbox}"));
    card["controls"].as_array().into_iter().flatten().filter_map(|c| c["id"].as_str().map(str::to_string)).collect()
}

fn actions(r: &Rig, action: &str) -> usize {
    r.log.text().lines().filter(|l| l.contains("\"operator.action\"") && l.contains(&format!("\"{action}\""))).count()
}

fn issue(kind: &'static str, uid: &str) -> Issue {
    Issue {
        kind,
        uid: Some(fleetmesh_decide::Uid::new(uid)),
        problem: "a test's".into(),
        did: "nothing".into(),
        recommend: "a control".into(),
        at_wall_s: crate::clock::wall(),
        until_ms: None,
        intent: None,
        track_ids: Vec::new(),
    }
}

#[tokio::test(start_paused = true)]
async fn a_failed_parcel_is_ordered_again_with_fresh_tries() {
    let r = rig();
    r.d.test_parcel("p-5", "hub-presidio", "dz-harbour-17", 1.0, 1);
    r.d.test_parcel_back("p-5", "hub-presidio");
    r.d.test_parcel_back("p-5", "hub-presidio");
    assert_eq!(controls(&r, "delivery_failed@delivery:p-5"), ["order_again", "ack"]);
    r.d.alert_control(&op1(), "delivery_failed@delivery:p-5", "order_again", ControlBody::default()).await.expect("ordered again");
    let (state, returns, _, _, _, failure) = r.d.test_parcel_view("p-5").expect("p-5");
    assert_eq!((state, returns, failure.is_none()), ("ready", 0, true));
    assert_eq!(actions(&r, "alert.order_again"), 1);
    assert!(r.d.current_alerts().iter().all(|a| a.id != "delivery_failed@delivery:p-5"), "the card closes");
    r.replays();
}

#[tokio::test(start_paused = true)]
async fn a_suspect_vehicle_is_kept_stopped_until_the_person_releases_it() {
    let r = rig();
    r.vehicle(8, Firmware::Copter, "delivery_drone", HUB);
    sleep(Duration::from_millis(500)).await;
    r.d.raise("spoof_suspected:8".into(), issue("spoof_suspected", "8"));
    assert_eq!(controls(&r, "spoof_suspected:8"), ["hold", "ack"]);
    r.d.alert_control(&op1(), "spoof_suspected:8", "hold", ControlBody::default()).await.expect("held");
    assert!(r.d.stood_down().contains(&fleetmesh_decide::Uid::new("8")), "the dispatcher sends it nothing");
    r.d.rt().issues.remove("spoof_suspected:8");
    assert_eq!(controls(&r, "spoof_held:8"), ["release", "ack"], "the person's hold stands after the suspicion goes");
    r.d.alert_control(&op1(), "spoof_held:8", "release", ControlBody::default()).await.expect("released");
    assert!(r.d.stood_down().is_empty() && r.d.current_alerts().iter().all(|a| a.id != "spoof_held:8"));
    assert_eq!((actions(&r, "alert.hold"), actions(&r, "alert.release")), (1, 1));
    r.replays();
}

#[tokio::test(start_paused = true)]
async fn a_vehicle_whose_return_failed_is_landed_by_the_persons_own_order() {
    let r = rig();
    r.vehicle(9, Firmware::Copter, "delivery_drone", (LAT, LON));
    sleep(Duration::from_millis(500)).await;
    r.d.raise("return:9".into(), issue("return_failed", "9"));
    assert_eq!(controls(&r, "return:9"), ["land", "home", "ack"]);
    let out = r.d.alert_control(&op1(), "return:9", "land", ControlBody::default()).await.expect("landed");
    assert!(out["intent"].as_u64().is_some(), "{out}");
    assert_eq!(actions(&r, "alert.land"), 1);
    assert!(r.log.text().contains("\"land_now\""), "the person's own land-now order");
    r.replays();
}

#[tokio::test(start_paused = true)]
async fn a_play_whose_time_ran_out_is_raised_again_and_adopted_again_from_its_card() {
    let r = rig();
    let ask = PlayAsk { kind: PlayKind::GroundStop, hub: "hub-presidio".into(), codes: vec![], limits: PlayLimits::default(), except_priority: Some(3), for_s: Some(60), lift: None, recall: false, area: None, scope: None, to: None };
    let play = r.d.adopt_play(&op1(), ask).expect("adopted");
    r.clock.advance_ms(61_000);
    r.d.step_plays();
    let id = format!("play_expired:{}", play["id"]);
    assert_eq!(controls(&r, &id), ["adopt_again", "ack"]);
    r.d.alert_control(&op1(), &id, "adopt_again", ControlBody::default()).await.expect("adopted again");
    assert!(r.d.plays_in_force().iter().any(|p| p.kind == PlayKind::GroundStop && p.hub == "hub-presidio"));
    assert!(r.d.current_alerts().iter().all(|a| a.id != id), "the card closes");
    assert_eq!(actions(&r, "alert.adopt_again"), 1);
    // a stand-down defaults to the policy's stand_down_max_s, past the hour a ground stop has
    let sd = r.d.adopt_play(&op1(), PlayAsk { kind: PlayKind::StandDown, scope: Some(crate::decision::plays::StandDownScope { uids: vec!["9".into()], ..Default::default() }), for_s: None, ..PlayAsk { kind: PlayKind::GroundStop, hub: "hub-presidio".into(), codes: vec![], limits: PlayLimits::default(), except_priority: Some(3), for_s: None, lift: None, recall: false, area: None, scope: None, to: None } }).expect("stood down");
    let left = (sd["until_t"].as_i64().expect("until") - r.clock.now().0) / 1000;
    assert!(left > 3600, "{left}");
    r.replays();
}

/// Rules 28: the record names the card a control was taken from, says why an alert cleared, and
/// keeps every vehicle's release and batches (null where the fleet file names none).
#[tokio::test(start_paused = true)]
async fn the_record_names_the_card_says_why_an_alert_cleared_and_keeps_each_vehicles_batches() {
    let r = rig();
    r.vehicle(9, Firmware::Copter, "delivery_drone", (LAT, LON));
    sleep(Duration::from_millis(500)).await;
    r.d.raise("return:9".into(), issue("return_failed", "9"));
    let land = {
        let inbox = r.d.inbox_json();
        inbox["alerts"].as_array().expect("alerts").iter().find(|a| a["id"] == "return:9").expect("card")["controls"][0].clone()
    };
    assert_eq!((land["id"].as_str(), land["method"].as_str()), (Some("land"), Some("POST")));
    r.d.log_alerts(&r.d.current_alerts());
    r.d.alert_control(&op1(), "return:9", "home", ControlBody::default()).await.expect("home");
    r.d.log_alerts(&r.d.current_alerts());
    let cleared: Vec<serde_json::Value> = r
        .log
        .text()
        .lines()
        .filter_map(|l| serde_json::from_str::<serde_json::Value>(l).ok())
        .filter(|e| e["kind"] == "alert" && e["data"]["phase"] == "cleared")
        .collect();
    assert!(cleared.iter().any(|e| e["data"]["id"] == "return:9" && e["data"]["why"] == "op-1 took home"), "{cleared:?}");
    // a play taken from a card names it
    let ask = PlayAsk { kind: PlayKind::GroundStop, hub: "hub-presidio".into(), codes: vec![], limits: PlayLimits::default(), except_priority: Some(3), for_s: Some(60), lift: None, recall: false, area: None, scope: None, to: None };
    let play = r.d.adopt_play(&op1(), ask).expect("adopted");
    let card = crate::decision::CardOf { alert: None, incident: Some("link@hub-presidio".into()), control: Some("ground_stop".into()) };
    r.d.card_action(&op1(), &card, serde_json::json!({ "play": play["id"] }));
    assert_eq!(actions(&r, "incident.ground_stop"), 1);
    let fleet = serde_json::to_value(r.d.fleet_identity()).expect("json");
    let nine = &fleet["9"];
    assert!(["release", "airframe_batch", "pack_batch"].iter().all(|k| nine.get(*k).is_some()), "{nine}");
    r.replays();
}
