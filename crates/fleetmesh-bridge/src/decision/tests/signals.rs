//! Rules 28 (`SILENT_SIGNALS_SINCE`): what went silent gets a signal: a parcel about to miss its
//! commitment is raised once and grouped by its hub, with a courier where one still helps; a parcel
//! failed through its returns is a failure like any other; a vehicle its battery failsafe brought
//! home gets a fresh pack.

use super::*;

/// Crissy Field hub (`hub-presidio`).
const HUB: (f64, f64) = (37.8040, -122.4650);
/// A drop point 2.2 km from it: a drone (12 m/s) is there 271 s after it is given the parcel, a
/// bike courier (4.5 m/s, a minute to come) 542 s after.
const NEAR: &str = "dz-marina-kerb";

fn delivery_events(r: &Rig, kind: &str) -> Vec<serde_json::Value> {
    r.log
        .text()
        .lines()
        .filter_map(|l| serde_json::from_str::<serde_json::Value>(l).ok())
        .filter(|e| e["type"] == "delivery.event" && e["kind"] == kind)
        .collect()
}

fn alert(r: &Rig, id: &str) -> Option<crate::decision::alerts::Alert> {
    r.d.current_alerts().into_iter().find(|a| a.id == id)
}

#[tokio::test(start_paused = true)]
async fn a_parcel_about_to_miss_its_commitment_is_raised_once_by_its_hub_and_a_courier_takes_it() {
    let r = rig();
    r.vehicle(7, Firmware::Copter, "delivery_drone", HUB);
    sleep(Duration::from_millis(500)).await;
    for p in ["p-1", "p-2", "p-3", "p-4"] {
        r.d.test_parcel(p, "hub-presidio", NEAR, 1.0, 1);
    }
    for p in ["p-1", "p-2", "p-3", "p-4"] {
        r.d.test_due(p, 2000.0);
    }
    r.d.test_signals();
    assert!(r.d.current_alerts().iter().all(|a| a.kind != "parcel_at_risk"), "a drone has it there 29 min early: not at risk");
    // within the ten-minute margin; a courier still makes it for three of them, none for the fourth
    for p in ["p-1", "p-2", "p-3"] {
        r.d.test_due(p, 700.0);
    }
    r.d.test_due("p-4", 400.0);
    r.d.test_signals();
    r.d.test_signals();
    let a = alert(&r, "at_risk:p-1").expect("p-1 at risk");
    assert_eq!((a.kind, a.severity), ("parcel_at_risk", crate::decision::alerts::Severity::Medium));
    let b = alert(&r, "at_risk:p-4").expect("p-4 at risk");
    assert_eq!(b.severity, crate::decision::alerts::Severity::Info, "nothing helps: a notice");
    assert_eq!(delivery_events(&r, "issue").iter().filter(|e| e["data"]["kind"] == "parcel_at_risk").count(), 4, "raised once each");
    let inbox = r.d.inbox_json();
    let card = |id: &str| inbox["alerts"].as_array().expect("alerts").iter().find(|x| x["id"] == id).cloned().expect("card");
    let controls: Vec<String> = card("at_risk:p-1")["controls"].as_array().into_iter().flatten().filter_map(|c| c["id"].as_str().map(str::to_string)).collect();
    assert_eq!(controls, ["courier", "ack"], "a courier, and seen");
    assert!(card("at_risk:p-4")["controls"].is_null(), "a notice offers nothing");
    // one pattern of its hub, whose card sends the three a courier can save
    let pattern = inbox["incidents"].as_array().expect("incidents").iter().find(|i| i["family"] == "commitments").cloned().expect("a pattern");
    assert_eq!(pattern["hub"], "hub-presidio");
    let c = &pattern["controls"][0];
    assert_eq!(c["body"]["parcels"], json!(["p-1", "p-2", "p-3"]), "{c}");
    let path = c["path"].as_str().expect("path");
    let id = path.trim_start_matches("/api/alerts/").trim_end_matches("/courier");
    let body: crate::decision::controls::ControlBody = serde_json::from_value(c["body"].clone()).expect("body");
    r.d.alert_control(&op1(), id, "courier", body).await.expect("taken");
    let couriers: Vec<serde_json::Value> = delivery_events(&r, "parcel").into_iter().filter(|e| e["data"]["state"] == "courier").collect();
    assert_eq!(couriers.len(), 3);
    assert!(couriers.iter().all(|e| e["data"]["trips"] == 1 && e["data"]["by"] == "op-1"), "{couriers:?}");
    assert!(alert(&r, "at_risk:p-1").is_none() && alert(&r, "at_risk:p-4").is_some(), "the saved ones close; the notice stays");
    let actions = r.log.text().lines().filter(|l| l.contains("\"operator.action\"") && l.contains("alert.courier")).count();
    assert_eq!(actions, 1, "one control, logged as the person's, naming the alert");
    assert!(r.d.alert_control(&op1(), "at_risk:p-4", "courier", Default::default()).await.is_err(), "no courier makes it in time");
    r.replays();
    // rules 27 raised nothing
    let mut p = Policy::load(&root().join("sim/policy.toml")).expect("policy");
    p.rules.rules_version = fleetmesh_decide::SILENT_SIGNALS_SINCE - 1;
    let old = rig_with(p);
    old.vehicle(7, Firmware::Copter, "delivery_drone", HUB);
    sleep(Duration::from_millis(500)).await;
    old.d.test_parcel("p-1", "hub-presidio", NEAR, 1.0, 1);
    old.d.test_due("p-1", 700.0);
    old.d.test_signals();
    assert!(alert(&old, "at_risk:p-1").is_none());
}

#[tokio::test(start_paused = true)]
async fn a_parcel_failed_through_its_returns_is_raised_as_a_failure() {
    let r = rig();
    r.d.test_parcel("p-5", "hub-presidio", NEAR, 1.0, 1);
    r.d.test_parcel_back("p-5", "hub-presidio");
    assert!(alert(&r, "delivery_failed@delivery:p-5").is_none(), "back once: tried again later");
    r.d.test_parcel_back("p-5", "hub-presidio");
    let a = alert(&r, "delivery_failed@delivery:p-5").expect("raised");
    assert_eq!(a.kind, "delivery_failed");
    assert!(a.detail.contains("will not be sent again"), "{}", a.detail);
    r.replays();
}

#[tokio::test(start_paused = true)]
async fn a_vehicle_its_battery_failsafe_brought_home_gets_a_fresh_pack() {
    let r = rig();
    r.vehicle(8, Firmware::Copter, "delivery_drone", HUB);
    sleep(Duration::from_millis(500)).await;
    r.d.test_return_job("8");
    r.d.test_signals();
    assert_eq!(r.d.test_job_and_pack("8"), (true, false), "a return still under way: nothing yet");
    let cell = r.world.vehicles().into_iter().find(|c| c.uid == 8).expect("8");
    cell.write(|v| v.battery_failsafe = Some(1.0));
    r.d.test_signals();
    assert_eq!(r.d.test_job_and_pack("8"), (false, true), "home on its failsafe: the return is over and it wants a pack");
    assert!(delivery_events(&r, "vehicle").iter().any(|e| e["data"]["failsafe"] == "battery"));
}
