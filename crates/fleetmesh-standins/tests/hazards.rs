//! The disruptions that live in a vehicle, acted out by a delivery drone on its station (the
//! shipped catalog's): a weak pack's voltage failsafe acts while its gauge still reads plenty; a
//! motor loss brings it down under its canopy, said as descending and never again as its
//! mission's mode, with one record of coming down; a disarmed drone on the ground does not move
//! in truth whatever its estimate does.

use std::sync::Arc;

use fleetmesh_standins::battery::Level;
use fleetmesh_standins::config::{Spec, VehicleConfig};
use fleetmesh_standins::geo::{M_PER_DEG, distance_m};
use fleetmesh_standins::hazard::{Catalog, VehicleHazards};
use fleetmesh_standins::vehicle::Vehicle;
use tokio::net::UdpSocket;

const HOME: (f64, f64) = (37.80, -122.40);

fn drone_spec() -> Spec {
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../sim/platforms.toml");
    let table: toml::Table = std::fs::read_to_string(path).expect("catalog").parse().expect("toml");
    table["delivery_drone"].clone().try_into().expect("delivery_drone")
}

/// A delivery drone holding 2 km north of home at 60 m, with the placed faults of `events`.
async fn drone(events: &str) -> (Vehicle, std::net::UdpSocket) {
    let sink = std::net::UdpSocket::bind("127.0.0.1:0").expect("bind");
    let station = (HOME.0 + 2000.0 / M_PER_DEG, HOME.1);
    let cfg = VehicleConfig {
        uid: Some(1),
        sysid: 7,
        callsign: "DRONE 1".into(),
        port: sink.local_addr().expect("addr").port(),
        home: [HOME.0, HOME.1, 0.0, 180.0],
        spec: drone_spec(),
        params: Default::default(),
        surface_m: Some(0.0),
        moored: false,
        start_at: Some([station.0, station.1, 60.0, 180.0]),
        passengers: None,
        platform: Some("delivery_drone".into()),
        battery_pct: None,
        release: None,
        batch: None,
        pack_batch: None,
        parcel_aboard: false,
    };
    let sock = UdpSocket::bind("127.0.0.1:0").await.expect("bind");
    sock.connect(("127.0.0.1", cfg.port)).await.expect("connect");
    let mut v = Vehicle::seeded(cfg, sock, None, 1).expect("vehicle");
    v.link.capture();
    let cat = Arc::new(Catalog::parse(events).expect("events"));
    v.hazards = VehicleHazards::new(cat, 11, 1, "delivery_drone", 15.0).map(Box::new);
    (v, sink)
}

fn texts(v: &mut Vehicle) -> Vec<String> {
    use mavlink::dialects::ardupilotmega::MavMessage;
    v.link
        .take_captured()
        .iter()
        .filter_map(|f| fleetmesh_standins::link::parse_all(f).into_iter().next())
        .filter_map(|m| match m {
            fleetmesh_standins::link::Inbound::Msg(_, MavMessage::STATUSTEXT(t)) => {
                t.text.to_str().ok().map(str::to_owned)
            }
            _ => None,
        })
        .collect()
}

#[tokio::test]
async fn a_weak_packs_voltage_failsafe_acts_while_its_gauge_reads_plenty() {
    let (mut v, _s) = drone("[[fault]]\nid = \"weak-pack\"\nuids = [1]\nat_s = 0\neffect = { vehicle = \"battery_gap\", health = 0.4 }\n").await;
    let cap = v.capacity_mah();
    let mut low_at_gauge = None;
    for _ in 0..(1200 * 10) {
        v.step();
        let said = texts(&mut v);
        if low_at_gauge.is_none() && said.iter().any(|t| t.starts_with("Battery 1 is low")) {
            low_at_gauge = Some(v.battery.remaining_pct(cap));
        }
        if !v.airborne() {
            break;
        }
    }
    let gauge = low_at_gauge.expect("the low-voltage failsafe acted");
    assert!(gauge > 50, "it acted on the voltage with the gauge at {gauge}%");
    assert!(v.battery.level >= Level::Low);
    assert!(!v.airborne(), "on the ground");
    // it landed or fell short of home: one record of coming down, charged to the weak pack
    assert_eq!(v.came_down.len(), 1, "{:?}", v.came_down);
    assert_eq!(v.came_down[0]["type"], "battery_gap");
    assert!(v.came_down[0]["down"]["offsite_m"].as_f64().is_some_and(|d| d > 100.0));
}

#[tokio::test]
async fn a_motor_loss_comes_down_under_its_canopy_and_says_so() {
    let (mut v, _s) = drone("[[fault]]\nid = \"motor-1\"\nuids = [1]\nat_s = 1\neffect = { vehicle = \"motor_loss\", parachute = true }\n").await;
    use mavlink::dialects::ardupilotmega::{MavLandedState, MavMessage};
    let landed = |v: &Vehicle| match fleetmesh_standins::telemetry::extended_sys_state(v) {
        Some(MavMessage::EXTENDED_SYS_STATE(d)) => d.landed_state,
        other => panic!("{other:?}"),
    };
    let mut descending = Vec::new();
    for _ in 0..(120 * 10) {
        v.step();
        if v.now() > 3.0 && v.airborne() {
            descending.push((v.st.vz, v.emergency(), v.st.mode));
            // 2026-12-06: its own landed state says it is not down until it is, low as it gets
            assert_ne!(landed(&v), MavLandedState::MAV_LANDED_STATE_ON_GROUND, "at {} m", v.st.alt);
        }
        if !v.airborne() && v.now() > 3.0 {
            break;
        }
    }
    assert!(!v.airborne(), "on the ground");
    assert_eq!(landed(&v), MavLandedState::MAV_LANDED_STATE_ON_GROUND);
    assert!(descending.len() > 50, "about 12 s under the canopy from 60 m");
    assert!(descending.iter().all(|(vz, em, mode)| (*vz + 5.0).abs() < 0.2 && *em && *mode != "AUTO"), "{:?}", &descending[..3]);
    assert_ne!(v.st.mode, "AUTO");
    assert_eq!(v.came_down.len(), 1);
    let d = &v.came_down[0]["down"];
    assert_eq!(d["parachute"], true);
    assert!(d["from_agl_m"].as_f64().is_some_and(|h| (h - 60.0).abs() < 2.0), "{d}");
    let records = v.take_hazard_records();
    let phases: Vec<&str> = records.iter().filter_map(|r| r["phase"].as_str()).collect();
    assert_eq!(phases, ["strike", "down"], "{records:?}");
}

/// A drone that lost its fix in the air (its estimate drifting with the wind it can no longer
/// see) lands by its EKF failsafe and disarms: on the ground it stays where it touched down.
#[tokio::test]
async fn a_disarmed_drone_on_the_ground_does_not_move_in_truth() {
    let (mut v, _s) = drone("[[fault]]\nid = \"rx\"\nuids = [1]\nat_s = 1\neffect = { gnss = \"degrade\", severity = 1.0, duration_s = 900 }\n").await;
    for _ in 0..(300 * 10) {
        v.step();
        if !v.airborne() && !v.st.armed && v.now() > 5.0 {
            break;
        }
    }
    assert!(!v.airborne() && !v.st.armed, "landed and disarmed (mode {}, armed {})", v.st.mode, v.st.armed);
    let (lat, lon, _) = v.truth();
    for _ in 0..(120 * 10) {
        v.step();
    }
    let (lat2, lon2, _) = v.truth();
    assert!(distance_m(lat, lon, lat2, lon2) < 0.01, "slid {:.2} m", distance_m(lat, lon, lat2, lon2));
    // a failsafe's landing 2 km from home: a forced landing, charged to the receiver's fault
    assert_eq!(v.came_down.len(), 1, "{:?}", v.came_down);
    assert_eq!(v.came_down[0]["down"]["how"], "forced_landing");
    assert_eq!(v.came_down[0]["type"], "gnss_degraded");
}

/// A failsafe landing away from home is brought back by a crew after the catalog's recovery time:
/// at its home, disarmed, on a fresh pack, with one record of it.
#[tokio::test]
async fn a_drone_that_landed_away_is_brought_home_after_the_recovery_time() {
    let events = "[[fault]]\nid = \"rx\"\nuids = [1]\nat_s = 1\neffect = { gnss = \"degrade\", severity = 1.0, duration_s = 900 }\n[recovery]\nlanded_away_s = 60\n";
    let (mut v, _s) = drone(events).await;
    for _ in 0..(300 * 10) {
        v.step();
        if !v.airborne() && !v.st.armed && v.now() > 5.0 {
            break;
        }
    }
    assert!(!v.airborne() && !v.st.armed, "landed and disarmed");
    let (lat, lon, _) = v.truth();
    assert!(distance_m(lat, lon, HOME.0, HOME.1) > 1000.0, "away from home");
    let landed = v.now();
    while v.now() < landed + 65.0 {
        v.step();
    }
    let (lat, lon, _) = v.truth();
    assert!(distance_m(lat, lon, HOME.0, HOME.1) < 1.0, "at home: {:.0} m off", distance_m(lat, lon, HOME.0, HOME.1));
    assert!(!v.st.armed);
    assert!(v.battery.remaining_pct(v.capacity_mah()) >= 99, "a fresh pack (a few seconds on the ground since)");
    let records = v.take_hazard_records();
    let back: Vec<_> = records.iter().filter(|r| r["phase"] == "recovered").collect();
    assert_eq!(back.len(), 1, "{records:?}");
    assert!(back[0]["effect"]["out_s"].as_f64().is_some_and(|s| (60.0..62.0).contains(&s)), "{}", back[0]);
}

/// 2026-12-06: a weak pack lot (a placed fault naming its `pack_batch`) stays weak after a swap,
/// which fits another pack of the same lot; a single weak pack (no lot) is gone with the swap.
#[tokio::test]
async fn a_weak_lot_survives_a_swap_and_a_weak_pack_does_not() {
    let lot = "[[fault]]\nid = \"cell-lot\"\npack_batch = \"PB-1\"\nuids = [1]\nat_s = 0\neffect = { vehicle = \"battery_gap\", health = 0.3 }\n";
    let (mut v, _s) = drone(lot).await;
    for _ in 0..20 {
        v.step();
    }
    assert!((v.battery.health - 0.3).abs() < 0.01, "struck: {}", v.battery.health);
    v.reset_battery();
    assert!((v.battery.health - 0.3).abs() < 0.01, "a pack of the same lot: {}", v.battery.health);
    assert_eq!(v.battery.consumed_mah, 0.0, "and full");
    let one = "[[fault]]\nid = \"weak-pack\"\nuids = [1]\nat_s = 0\neffect = { vehicle = \"battery_gap\", health = 0.4 }\n";
    let (mut w, _s) = drone(one).await;
    for _ in 0..20 {
        w.step();
    }
    assert!((w.battery.health - 0.4).abs() < 0.01);
    w.reset_battery();
    assert_eq!(w.battery.health, 1.0, "another pack, sound");
}
