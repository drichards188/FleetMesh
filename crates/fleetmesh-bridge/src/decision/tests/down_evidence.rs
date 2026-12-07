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

/// A log of older rules replayed under its own.
fn replays_under(r: &Rig, version: u32) {
    let opts = replay::ReplayOptions { rules: replay::RulesAccepted::AtLeast(version), ..replay::ReplayOptions::default() };
    let report = replay::replay_str_with(&r.log.text(), &opts).expect("log parses");
    assert!(report.ok(), "rules {version}: replay mismatches: {:?}", report.mismatches);
}

/// Rules 28: a vehicle its pack brought down is said so, and (to rules 30) offered its pack batch's
/// stand-down; from rules 31 only where the evidence points at the batch (here a known defect
/// notice), never for a single weak pack alone.
#[tokio::test(start_paused = true)]
async fn a_vehicle_its_pack_brought_down_is_said_so_and_offered_its_pack_batch_stand_down() {
    for (version, suspect) in [(fleetmesh_decide::CARRIER_EVIDENCE_SINCE - 1, false), (fleetmesh_decide::CARRIER_EVIDENCE_SINCE, false), (fleetmesh_decide::CARRIER_EVIDENCE_SINCE, true)] {
        pack_down(version, suspect).await;
    }
}

async fn pack_down(version: u32, suspect: bool) {
    let r = super::lost_link::rig_rules(version);
    r.vehicle(7, Firmware::Copter, "delivery_drone", (LAT, LON));
    sleep(Duration::from_millis(500)).await;
    let suspect = if suspect { vec!["pack_batch".to_string()] } else { Vec::new() };
    let offered = version < fleetmesh_decide::CARRIER_EVIDENCE_SINCE || !suspect.is_empty();
    r.world.manifest().extras.insert(7, crate::world::ManifestExtra { release: Some("4.6.0".into()), batch: Some("A-1".into()), pack_batch: Some("PB-0611".into()), suspect });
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
    assert_eq!(controls.contains(&"stand_down_pack_batch".to_string()), offered, "rules {version}: {controls:?}");
    assert!(!controls.iter().any(|c| c == "stand_down_release" || c == "stand_down_batch"), "not the airframe's: {controls:?}");
    replays_under(&r, version);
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

/// Rules 30 (`TOUCHDOWN_SINCE`): a landing the bridge orders is over at the vehicle's own
/// touchdown: a copter at 4 m whose land detector says it is still landing is not down (under rules
/// 29 the 5 m mark ended its return there), and the orders dispatched under rules 30 say so.
#[test]
fn a_landing_ordered_is_over_at_touchdown_not_at_the_mark() {
    let wall = crate::clock::wall();
    let mut v = crate::vehicle::Vehicle::default();
    v.kind = Some(crate::mav::Kind::Copter);
    v.alt_rel = Some(4.0);
    v.landed_state = Some((4, wall));
    assert!(!v.down(true, wall), "rules 30: still landing at 4 m");
    assert!(v.down(false, wall), "rules 29: under the 5 m mark, down");
    v.landed_state = Some((1, wall));
    assert!(v.down(true, wall), "rules 30: on the ground");
    let rules = |n: u32| fleetmesh_decide::RulesConfig { rules_version: n, ..fleetmesh_decide::RulesConfig::default() };
    assert!(rules(fleetmesh_decide::TOUCHDOWN_SINCE).touchdown());
    assert!(!rules(fleetmesh_decide::TOUCHDOWN_SINCE - 1).touchdown());
}

/// Rules 28 (`STAND_DOWN_SCOPE_SINCE`): a single fault down offers the stand-down of its release
/// that recalls nothing and lapses; the release's vehicles on the ground at a hub are inspected,
/// power-cycled and released one by one, and the play ends when all are; a second down of the
/// release offers the wide one.
#[tokio::test(start_paused = true)]
async fn a_stand_down_ends_by_inspection_and_widens_only_on_a_second_down() {
    let r = super::lost_link::rig_rules(fleetmesh_decide::CARRIER_EVIDENCE_SINCE - 1);
    let hub = r.d.places.hubs["hub-presidio"].at();
    for u in [7, 8, 9] {
        r.vehicle(u, Firmware::Copter, "delivery_drone", (hub.lat, hub.lon));
    }
    sleep(Duration::from_millis(500)).await;
    for u in [7, 8, 9] {
        let mut m = r.world.manifest();
        m.extras.insert(u, crate::world::ManifestExtra { release: Some("4.6.0".into()), batch: Some("A-1".into()), pack_batch: None, suspect: Vec::new() });
        let id = r.world.vehicles().into_iter().find(|c| c.uid == u).and_then(|c| c.read(|v| v.identity.clone())).expect("identity");
        m.identities.insert(u, id);
    }
    let sd = r.d.stand_down_policy().expect("the shipped policy's [plays.stand_down]");
    let down = |u: u64, lat: f64| {
        let cell = r.world.vehicles().into_iter().find(|c| c.uid == u).expect("vehicle");
        cell.write(|v| v.damage = Some(crate::vehicle::DamageReport { mobility: true, since: 1.0, last: 1.0, how: Some(crate::vehicle::DISARMED_ALOFT_HOW), at: Some((lat, hub.lon)), ..Default::default() }));
        r.d.disruption_step(fleetmesh_decide::Clock::now(&r.clock));
    };
    let offer = |id: &str| {
        let inbox = r.d.inbox_json();
        let card = inbox["alerts"].as_array().expect("alerts").iter().find(|a| a["id"] == id).cloned().unwrap_or_else(|| panic!("{id}: {inbox}"));
        card["controls"].as_array().into_iter().flatten().find(|c| c["id"] == "stand_down_release").cloned().expect("stand_down_release")
    };
    down(7, hub.lat + 0.02);
    let first = offer("down:7");
    // motors stopped in the air is evidence about the software: the release, not the airframe batch
    let card7 = r.d.inbox_json()["alerts"].as_array().expect("alerts").iter().find(|a| a["id"] == "down:7").cloned().expect("down:7");
    assert!(!card7["controls"].as_array().into_iter().flatten().any(|c| c["id"] == "stand_down_batch"), "{card7}");
    assert_eq!(super::super::inspection::evidence_of(Some("motor")), (false, true));
    assert_eq!((first["body"]["recall"].as_bool(), first["body"]["for_s"].as_u64()), (Some(false), Some(u64::from(sd.first_max_s))), "{first}");
    // the person adopts it: 8 and 9, on the ground at the hub, are inspected and released
    let scope = crate::decision::plays::StandDownScope { platform: Some("delivery_drone".into()), release: Some("4.6.0".into()), ..Default::default() };
    let ask = crate::decision::plays::PlayAsk {
        kind: fleetmesh_decide::plays::PlayKind::StandDown,
        hub: "hub-presidio".into(),
        codes: vec![],
        limits: fleetmesh_decide::plays::PlayLimits::default(),
        except_priority: None,
        for_s: Some(sd.first_max_s),
        lift: None,
        recall: false,
        area: None,
        scope: Some(scope),
        to: None,
    };
    let play = r.d.adopt_play(&op1(), ask).expect("adopted");
    let id = play["id"].as_u64().expect("id");
    r.d.step_inspections();
    assert_eq!(r.d.rt().controls.inspecting.len(), 2, "8 and 9 (7 is down)");
    assert!(r.d.stood_down().contains(&fleetmesh_decide::Uid::new("8")));
    r.clock.advance_ms(i64::from(sd.inspect_s) * 1000);
    r.d.step_inspections();
    assert!(!r.d.stood_down().contains(&fleetmesh_decide::Uid::new("8")), "released once inspected");
    let text = r.log.text();
    assert_eq!(text.matches("\"type\":\"play.released\"").count(), 2);
    assert!(text.contains("every vehicle of it inspected"), "the play ended");
    assert!(r.d.plays_in_force().iter().all(|p| p.id != id));
    assert_eq!(delivery_events(&r, "inspection").iter().filter(|e| e["data"]["phase"] == "done").count(), 2);
    // a second down of the release: the wide one
    down(8, hub.lat - 0.02);
    let second = offer("down:8");
    assert_eq!(second["body"]["recall"].as_bool(), Some(true), "{second}");
    assert!(second["body"].get("for_s").is_none());
    replays_under(&r, fleetmesh_decide::CARRIER_EVIDENCE_SINCE - 1);
}

/// Rules 31 (`CARRIER_EVIDENCE_SINCE`): a single fault down offers only the bounded inspection of
/// its release as they land (no recall); a second down of the release offers the one that recalls,
/// and a stand-down in force that recalls nothing does not hide it; a single weak pack points at no
/// batch.
#[tokio::test(start_paused = true)]
async fn from_rules_31_a_carrier_is_stood_down_only_on_evidence_and_its_vehicles_come_in() {
    let r = rig();
    let hub = r.d.places.hubs["hub-presidio"].at();
    for u in [7, 8, 9] {
        r.vehicle(u, Firmware::Copter, "delivery_drone", (hub.lat, hub.lon));
    }
    sleep(Duration::from_millis(500)).await;
    for u in [7, 8, 9] {
        let mut m = r.world.manifest();
        m.extras.insert(u, crate::world::ManifestExtra { release: Some("4.6.0".into()), batch: Some("A-1".into()), pack_batch: Some("PB-0611".into()), suspect: Vec::new() });
        let id = r.world.vehicles().into_iter().find(|c| c.uid == u).and_then(|c| c.read(|v| v.identity.clone())).expect("identity");
        m.identities.insert(u, id);
    }
    let down = |u: u64, lat: f64| {
        let cell = r.world.vehicles().into_iter().find(|c| c.uid == u).expect("vehicle");
        cell.write(|v| v.damage = Some(crate::vehicle::DamageReport { mobility: true, since: 1.0, last: 1.0, how: Some(crate::vehicle::DISARMED_ALOFT_HOW), at: Some((lat, hub.lon)), ..Default::default() }));
        r.d.disruption_step(fleetmesh_decide::Clock::now(&r.clock));
    };
    let controls = |id: &str| -> Vec<serde_json::Value> {
        let inbox = r.d.inbox_json();
        let card = inbox["alerts"].as_array().expect("alerts").iter().find(|a| a["id"] == id).cloned().unwrap_or_else(|| panic!("{id}: {inbox}"));
        card["controls"].as_array().cloned().unwrap_or_default()
    };
    down(7, hub.lat + 0.02);
    let first = controls("down:7").into_iter().find(|c| c["id"] == "stand_down_release").expect("the bounded inspection");
    assert_eq!((first["body"]["recall"].as_bool(), first["body"]["for_s"].is_u64()), (Some(false), true), "one event: bounded, no recall: {first}");
    // a stand-down by hand that recalls nothing, then a second down of the release
    let scope = crate::decision::plays::StandDownScope { platform: Some("delivery_drone".into()), release: Some("4.6.0".into()), ..Default::default() };
    let ask = crate::decision::plays::PlayAsk {
        kind: fleetmesh_decide::plays::PlayKind::StandDown,
        hub: "hub-presidio".into(),
        codes: vec![],
        limits: fleetmesh_decide::plays::PlayLimits::default(),
        except_priority: None,
        for_s: None,
        lift: None,
        recall: false,
        area: None,
        scope: Some(scope),
        to: None,
    };
    r.d.adopt_play(&op1(), ask).expect("adopted");
    down(8, hub.lat - 0.02);
    let wide = controls("down:8").into_iter().find(|c| c["id"] == "stand_down_release").expect("the wide one, not hidden by the bounded one in force");
    assert_eq!(wide["body"]["recall"].as_bool(), Some(true), "{wide}");
    assert!(wide["why"].as_str().is_some_and(|w| w.contains("came down too")), "{wide}");
    // a weak pack of 9 alone points at no batch
    let ev = r.d.carrier_evidence(&fleetmesh_decide::Uid::new("9"), crate::decision::inspection::Carrier::Packs, fleetmesh_decide::Clock::now(&r.clock));
    assert_eq!(ev, None, "no second weak pack, no down on one");
    r.replays();
}

/// Rules 28 (`CLOSURE_CLEARS_HUBS_SINCE`): the closure offered round a downed vehicle leaves the
/// geofence's aircraft buffer and a margin clear of every hub's landing zone, so the hub's own
/// departures are not refused for it; one that cannot is not offered.
#[tokio::test(start_paused = true)]
async fn a_closure_round_a_downed_drone_keeps_the_hubs_departures_clear() {
    let r = rig();
    let h = r.d.places.hubs["hub-presidio"].clone();
    let clear = r.d.rules.delivery_rules().geofence.buffer_m.get(fleetmesh_decide::Domain::Air) + crate::decision::controls::CLOSURE_HUB_MARGIN_M;
    let near = fleetmesh_decide::geo::offset(h.at(), 0.0, h.radius_m + 90.0);
    let far = fleetmesh_decide::geo::offset(h.at(), 0.0, h.radius_m + 290.0);
    for (u, at) in [(7, near), (8, far)] {
        r.vehicle(u, Firmware::Copter, "delivery_drone", (h.lat, h.lon));
        sleep(Duration::from_millis(200)).await;
        let cell = r.world.vehicles().into_iter().find(|c| c.uid == u).expect("vehicle");
        cell.write(|v| v.damage = Some(crate::vehicle::DamageReport { mobility: true, since: 1.0, last: 1.0, how: Some(crate::vehicle::DISARMED_ALOFT_HOW), at: Some((at.lat, at.lon)), ..Default::default() }));
    }
    r.d.disruption_step(fleetmesh_decide::Clock::now(&r.clock));
    let inbox = r.d.inbox_json();
    let closure = |id: &str| {
        let card = inbox["alerts"].as_array().expect("alerts").iter().find(|a| a["id"] == id).cloned().unwrap_or_else(|| panic!("{id}: {inbox}"));
        card["controls"].as_array().into_iter().flatten().find(|c| c["id"] == "closure").map(|c| c["body"]["area"]["radius_m"].as_f64().expect("radius"))
    };
    // 90 m outside the landing zone: under rules 26 a 90 m closure, now under the 50 m least
    assert!(90.0 - clear < crate::decision::controls::CLOSURE_MIN_M);
    assert_eq!(closure("down:7"), None, "not offered: it would reach the hub's departures");
    let r8 = closure("down:8").expect("offered");
    assert!(r8 <= 290.0 - clear + 1.0, "{r8}");
}

/// Rules 30 (`LANDED_AWAY_ANY_SINCE`): a copter disarmed on the ground off every hub's landing
/// Rules 31 (`PACK_SWAP_SINCE`): a pull of a pack batch ends with each vehicle on a pack from
/// outside the batch, taken from its hub's stock in the hub's swap time; with none in stock it waits
/// stood down.
#[tokio::test(start_paused = true)]
async fn from_rules_31_a_pack_batch_pull_ends_on_packs_from_outside_it() {
    let r = rig();
    let hub = r.d.places.hubs["hub-presidio"].at();
    for u in [7, 8] {
        r.vehicle(u, Firmware::Copter, "delivery_drone", (hub.lat, hub.lon));
    }
    sleep(Duration::from_millis(500)).await;
    for u in [7, 8] {
        let mut m = r.world.manifest();
        m.extras.insert(u, crate::world::ManifestExtra { release: Some("4.6.0".into()), batch: Some("A-1".into()), pack_batch: Some("PB-0611".into()), suspect: Vec::new() });
        let id = r.world.vehicles().into_iter().find(|c| c.uid == u).and_then(|c| c.read(|v| v.identity.clone())).expect("identity");
        m.identities.insert(u, id);
    }
    r.d.feed().hub_packs.insert("hub-presidio".into(), 1);
    let scope = crate::decision::plays::StandDownScope { pack_batch: Some("PB-0611".into()), ..Default::default() };
    let ask = crate::decision::plays::PlayAsk {
        kind: fleetmesh_decide::plays::PlayKind::StandDown,
        hub: "hub-presidio".into(),
        codes: vec![],
        limits: fleetmesh_decide::plays::PlayLimits::default(),
        except_priority: None,
        for_s: None,
        lift: None,
        recall: true,
        area: None,
        scope: Some(scope),
        to: None,
    };
    r.d.adopt_play(&op1(), ask).expect("adopted");
    r.d.step_inspections();
    r.clock.advance_ms(i64::from(r.d.rules.delivery_rules().hub.swap_s) * 1000);
    r.d.step_inspections();
    let done: Vec<_> = delivery_events(&r, "inspection").into_iter().filter(|e| e["data"]["phase"] == "done").collect();
    assert_eq!(done.len(), 1, "one pack in stock: one swapped");
    assert_eq!((done[0]["data"]["pack_swap"].as_bool(), done[0]["data"]["reboot"].as_bool()), (Some(true), Some(false)), "{}", done[0]);
    assert_eq!(r.d.stood_down().len(), 1, "the other waits stood down for a pack");
    assert_eq!(delivery_events(&r, "inspection").iter().filter(|e| e["data"]["phase"] == "waits").count(), 1);
    assert_eq!(r.d.feed().hub_packs["hub-presidio"], 0);
    let swapped = done[0]["uid"].as_str().and_then(|u| u.parse::<u64>().ok()).expect("uid");
    assert!(r.world.manifest().extras[&swapped].pack_batch.is_none(), "it carries the batch no more");
    r.replays();
}

/// Rules 30 (`LANDED_AWAY_ANY_SINCE`): a copter disarmed on the ground off every hub's landing
/// zone, in AUTO with nothing aboard (an order reached it as its failsafe set it down), is landed
/// away; under rules 29 only one in LAND or with a parcel was. Both replay.
#[tokio::test(start_paused = true)]
async fn from_rules_30_one_disarmed_off_a_hub_is_landed_away_whatever_its_mode() {
    for version in [fleetmesh_decide::LANDED_AWAY_ANY_SINCE - 1, fleetmesh_decide::LANDED_AWAY_ANY_SINCE] {
        let r = super::lost_link::rig_rules(version);
        r.vehicle(8, Firmware::Copter, "delivery_drone", (LAT, LON));
        sleep(Duration::from_millis(500)).await;
        let now = fleetmesh_decide::Clock::now(&r.clock);
        let cell = r.world.vehicles().into_iter().find(|c| c.uid == 8).expect("8");
        cell.write(|v| {
            v.armed = false;
            v.mode = Some("AUTO".into());
        });
        let away = r.d.landed_away_now(&fleetmesh_decide::Uid::new("8"), None, now);
        assert_eq!(away, version >= fleetmesh_decide::LANDED_AWAY_ANY_SINCE, "rules {version}");
        let opts = replay::ReplayOptions { rules: replay::RulesAccepted::AtLeast(version), ..replay::ReplayOptions::default() };
        let report = replay::replay_str_with(&r.log.text(), &opts).expect("log parses");
        assert!(report.ok(), "rules {version}: replay mismatches: {:?}", report.mismatches);
    }
}
