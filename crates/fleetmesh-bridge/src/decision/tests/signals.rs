//! Rules 28 (`SILENT_SIGNALS_SINCE`): what went silent gets a signal: a parcel about to miss its
//! commitment is raised once and grouped by its hub, with a courier where one still helps; a parcel
//! failed through its returns is a failure like any other; a vehicle its battery failsafe brought
//! home gets a fresh pack.

use super::*;

/// Crissy Field hub (`hub-presidio`).
const HUB: (f64, f64) = (37.8040, -122.4650);
/// A drop point 2.2 km from it: a drone (12 m/s) is there 273 s after it is given the parcel and
/// back for the next 636 s after; a courier (20 min to come, 1.3 times the line at 4.2 m/s) is
/// there 1,881 s after it is called.
const NEAR: &str = "dz-marina-kerb";
/// One 4.6 km off, out of a courier's reach in 2,500 s.
const FAR: &str = "dz-pier-dock";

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
    // seven parcels for one drone, all due at 2,500 s: the first three it takes in time, the next
    // three wait too long for it and a courier still makes them, the far one nothing makes
    for p in ["p-1", "p-2", "p-3", "p-4", "p-5", "p-6"] {
        r.d.test_parcel(p, "hub-presidio", NEAR, 1.0, 1);
        r.d.test_due(p, 2500.0);
    }
    r.d.test_parcel("p-9", "hub-presidio", FAR, 1.0, 1);
    r.d.test_due("p-9", 2500.0);
    r.d.test_signals();
    r.d.test_signals();
    assert!(["p-1", "p-2", "p-3"].iter().all(|p| alert(&r, &format!("at_risk:{p}")).is_none()), "the drone takes these in time");
    let a = alert(&r, "at_risk:p-4").expect("p-4 at risk");
    assert_eq!((a.kind, a.severity), ("parcel_at_risk", crate::decision::alerts::Severity::Medium));
    // rules 31 (AT_RISK_EARLY_SINCE): nothing helps and its lateness is no harm: no card, logged
    assert!(alert(&r, "at_risk:p-9").is_none(), "nothing helps: no card");
    assert_eq!(delivery_events(&r, "at_risk").iter().filter(|e| e["data"]["phase"] == "late_projected" && e["parcel"] == "p-9").count(), 1, "logged once");
    assert_eq!(delivery_events(&r, "issue").iter().filter(|e| e["data"]["kind"] == "parcel_at_risk").count(), 3, "raised once each");
    let inbox = r.d.inbox_json();
    let card = |id: &str| inbox["alerts"].as_array().expect("alerts").iter().find(|x| x["id"] == id).cloned().expect("card");
    let controls: Vec<String> = card("at_risk:p-4")["controls"].as_array().into_iter().flatten().filter_map(|c| c["id"].as_str().map(str::to_string)).collect();
    assert_eq!(controls, ["courier", "ack"], "a courier, and seen");
    assert!(card("at_risk:p-4")["courier_s"].as_f64().is_some_and(|s| s > 1800.0), "{}", card("at_risk:p-4"));
    // one pattern of its hub, whose card sends the three a courier can save
    let pattern = inbox["incidents"].as_array().expect("incidents").iter().find(|i| i["family"] == "commitments").cloned().expect("a pattern");
    assert_eq!(pattern["hub"], "hub-presidio");
    let c = &pattern["controls"][0];
    assert_eq!(c["body"]["parcels"], json!(["p-4", "p-5", "p-6"]), "{c}");
    let path = c["path"].as_str().expect("path");
    let id = path.trim_start_matches("/api/alerts/").trim_end_matches("/courier");
    let body: crate::decision::controls::ControlBody = serde_json::from_value(c["body"].clone()).expect("body");
    r.d.alert_control(&op1(), id, "courier", body).await.expect("taken");
    let couriers: Vec<serde_json::Value> = delivery_events(&r, "parcel").into_iter().filter(|e| e["data"]["state"] == "courier").collect();
    assert_eq!(couriers.len(), 3);
    assert!(couriers.iter().all(|e| e["data"]["trips"] == 1 && e["data"]["by"] == "op-1"), "{couriers:?}");
    assert!(alert(&r, "at_risk:p-4").is_none(), "the saved ones close");
    assert!(couriers.iter().all(|e| e["data"]["eta_s"].as_f64().is_some_and(|t| t > 1800.0)), "a courier's realistic time: {couriers:?}");
    let actions = r.log.text().lines().filter(|l| l.contains("\"operator.action\"") && l.contains("alert.courier")).count();
    assert_eq!(actions, 1, "one control, logged as the person's, naming the alert");
    assert!(r.d.alert_control(&op1(), "at_risk:p-9", "courier", Default::default()).await.is_err(), "no courier makes it in time");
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

/// Rules 29 (`CHARGE_REACHES_VEHICLE_SINCE`): a pack charged where it stands is told its charger is
/// on (the stand-ins' side: contract.rs); under rules 28 the bridge waited the charge's time and
/// told the vehicle nothing. Both replay.
#[tokio::test(start_paused = true)]
async fn from_rules_29_a_pack_charged_in_place_is_told_its_charger_is_on() {
    for version in [fleetmesh_decide::CHARGE_REACHES_VEHICLE_SINCE - 1, fleetmesh_decide::CHARGE_REACHES_VEHICLE_SINCE] {
        let r = super::lost_link::rig_rules(version);
        r.vehicle(7, Firmware::Copter, "delivery_drone", HUB);
        sleep(Duration::from_millis(500)).await;
        r.d.charge_in_place(&fleetmesh_decide::Uid::new("7"), "hub-presidio", r.d.clock.now());
        let hub = delivery_events(&r, "hub");
        let said = hub.iter().find(|e| e["data"]["charge_in_place"] == true).expect("the charge in place is said");
        let on = version >= fleetmesh_decide::CHARGE_REACHES_VEHICLE_SINCE;
        assert_eq!(said["data"]["charger_on"], on, "rules {version}: {said}");
        let opts = replay::ReplayOptions { rules: replay::RulesAccepted::AtLeast(version), ..replay::ReplayOptions::default() };
        let report = replay::replay_str_with(&r.log.text(), &opts).expect("log parses");
        assert!(report.ok(), "rules {version}: replay mismatches: {:?}", report.mismatches);
    }
}

/// Rules 30 (`OWN_FAILSAFE_LEFT_SINCE`): a vehicle its own battery failsafe flies to a home at a hub,
/// or lands where it is, is one the watch on vehicles waiting in the air leaves to it; one whose
/// mission the bridge runs, or whose home is at no hub, is not.
#[tokio::test(start_paused = true)]
async fn a_vehicle_flying_its_battery_failsafe_to_a_hub_is_left_to_it() {
    let r = rig();
    r.vehicle(8, Firmware::Copter, "delivery_drone", HUB);
    sleep(Duration::from_millis(500)).await;
    let uid = fleetmesh_decide::Uid::new("8");
    let cell = r.world.vehicles().into_iter().find(|c| c.uid == 8).expect("8");
    cell.write(|v| {
        v.mode = Some("RTL".into());
        v.home = Some(HUB);
    });
    assert!(!r.d.own_failsafe_has(&uid), "no failsafe has acted: not its own");
    cell.write(|v| v.battery_failsafe = Some(1.0));
    assert!(r.d.own_failsafe_has(&uid), "RTL to a home at a hub");
    cell.write(|v| v.home = Some((37.70, -122.30)));
    assert!(!r.d.own_failsafe_has(&uid), "RTL to a home at no hub");
    cell.write(|v| v.mode = Some("LAND".into()));
    assert!(r.d.own_failsafe_has(&uid), "landing where it is");
    cell.write(|v| v.mode = Some("AUTO".into()));
    assert!(!r.d.own_failsafe_has(&uid), "the bridge's mission");
}
