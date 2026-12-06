//! Rules 28 (`DOWN_EVIDENCE_SINCE`): a vehicle down is classified by its pack and the weather
//! before its own words, its card offers the remedy that fits, its `down` record says whether
//! people were near either way, and one whose heartbeat says it crashed is never landed away.

use super::*;

fn delivery_events(r: &Rig, kind: &str) -> Vec<serde_json::Value> {
    r.log
        .text()
        .lines()
        .filter_map(|l| serde_json::from_str::<serde_json::Value>(l).ok())
        .filter(|e| e["type"] == "delivery.event" && e["kind"] == kind)
        .collect()
}

#[tokio::test(start_paused = true)]
async fn a_vehicle_its_pack_brought_down_is_said_so_and_offered_its_pack_batch_stand_down() {
    let r = rig();
    r.vehicle(7, Firmware::Copter, "delivery_drone", (LAT, LON));
    sleep(Duration::from_millis(500)).await;
    r.world.manifest().extras.insert(7, crate::world::ManifestExtra { release: Some("4.6.0".into()), batch: Some("A-1".into()), pack_batch: Some("PB-0611".into()) });
    let cell = r.world.vehicles().into_iter().find(|c| c.uid == 7).expect("7");
    cell.write(|v| {
        v.battery_failsafe = Some(1.0);
        v.damage = Some(crate::vehicle::DamageReport { mobility: true, since: 1.0, last: 1.0, how: Some(crate::vehicle::DISARMED_ALOFT_HOW), at: Some((LAT, LON)), ..Default::default() });
    });
    r.d.disruption_step(fleetmesh_decide::Clock::now(&r.clock));
    let downs = delivery_events(&r, "down");
    assert_eq!(downs.len(), 1);
    assert_eq!((downs[0]["data"]["cause"].as_str(), downs[0]["data"]["over_people"].as_bool()), (Some("pack"), Some(false)), "{}", downs[0]);
    let inbox = r.d.inbox_json();
    let card = inbox["alerts"].as_array().expect("alerts").iter().find(|a| a["id"] == "down:7").cloned().expect("down:7");
    assert_eq!(card["cause"], "pack", "the field agrees with the words: {card}");
    assert!(card["detail"].as_str().is_some_and(|d| d.contains("its pack was low")), "{card}");
    let controls: Vec<String> = card["controls"].as_array().into_iter().flatten().filter_map(|c| c["id"].as_str().map(str::to_string)).collect();
    assert!(controls.contains(&"stand_down_pack_batch".to_string()), "{controls:?}");
    assert!(!controls.iter().any(|c| c == "stand_down_release" || c == "stand_down_batch"), "not the airframe's: {controls:?}");
    r.replays();
}

#[tokio::test(start_paused = true)]
async fn one_whose_heartbeat_says_it_crashed_is_never_landed_away() {
    let r = rig();
    r.vehicle(8, Firmware::Copter, "delivery_drone", (LAT, LON));
    sleep(Duration::from_millis(500)).await;
    let now = fleetmesh_decide::Clock::now(&r.clock);
    let cell = r.world.vehicles().into_iter().find(|c| c.uid == 8).expect("8");
    assert!(cell.read(|v| v.gap_aware), "the run's rules reach the vehicle");
    cell.write(|v| v.emergency_since = Some(1.0));
    assert!(!r.d.landed_away_now(&fleetmesh_decide::Uid::new("8"), Some("p-1"), now), "in emergency: not landed away");
    cell.write(|v| v.emergency_since = None);
    assert!(r.d.landed_away_now(&fleetmesh_decide::Uid::new("8"), Some("p-1"), now), "on the ground away from a hub, a parcel aboard: landed away");
}

/// Rules 28 (`LANDED_STATE_SINCE`): a copter at 4 m whose own land detector says it is still
/// landing is up, not landed away; once it says ON_GROUND it is down; with no fresh word, the 5 m
/// mark decides as under rules 27.
#[test]
fn an_aircraft_still_landing_under_the_airborne_mark_is_not_down() {
    let wall = crate::clock::wall();
    let mut v = crate::vehicle::Vehicle::default();
    v.kind = Some(crate::mav::Kind::Copter);
    v.alt_rel = Some(4.0);
    v.landed_state = Some((4, wall));
    assert!(crate::decision::controls::up_for_landings(&v, true, wall), "landing: up");
    assert!(!crate::decision::controls::up_for_landings(&v, false, wall), "rules 27: under the mark, down");
    v.landed_state = Some((1, wall));
    assert!(!crate::decision::controls::up_for_landings(&v, true, wall), "on the ground: down");
    v.landed_state = Some((4, wall - crate::vehicle::LANDED_STATE_FRESH_S - 1.0));
    assert!(!crate::decision::controls::up_for_landings(&v, true, wall), "stale: the mark decides");
    assert!(fleetmesh_decide::RulesConfig::default().landed_state());
}
