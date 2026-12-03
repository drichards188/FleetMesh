//! The other modes' vehicles (docs/design/modes.md section 6) run as stand-ins on the behaviour
//! their catalog entry names, with the catalog's own figures (sim/platforms.toml): each starts
//! on a station some kilometres from home, holding, is sent home (RTL), and gets there at its
//! own speed; the aircraft then circle home at their holding radius.

use std::sync::Arc;

use mavlink::dialects::ardupilotmega::{COMMAND_LONG_DATA, MavCmd, MavMessage};
use fleetmesh_standins::conditions::{Sample, Slot};
use fleetmesh_standins::config::{Spec, VehicleConfig};
use fleetmesh_standins::geo::{M_PER_DEG, bearing_deg, distance_m};
use fleetmesh_standins::vehicle::Vehicle;
use tokio::net::UdpSocket;

const HOME: (f64, f64) = (37.80, -122.40);

/// A platform's entry in the shipped catalog, as the fleet generator hands it to the stand-ins.
fn catalog_spec(pid: &str) -> Spec {
    let path = std::path::Path::new(env!("CARGO_MANIFEST_DIR")).join("../../sim/platforms.toml");
    let table: toml::Table = std::fs::read_to_string(path).expect("catalog").parse().expect("toml");
    table[pid].clone().try_into().unwrap_or_else(|e| panic!("{pid}: {e}"))
}

/// A station `km` due north of home, at `alt`, heading home.
fn config(spec: Spec, km: f64, alt: f64) -> VehicleConfig {
    let station = (HOME.0 + km * 1000.0 / M_PER_DEG, HOME.1);
    let heading = bearing_deg(station.0, station.1, HOME.0, HOME.1);
    VehicleConfig {
        uid: Some(1),
        sysid: 7,
        callsign: "TEST 1".into(),
        port: 0,
        home: [HOME.0, HOME.1, 0.0, heading],
        spec,
        params: Default::default(),
        surface_m: Some(0.0),
        moored: false,
        start_at: Some([station.0, station.1, alt, heading]),
        passengers: None,
    }
}

/// Deep, still water everywhere: a ship's draft never touches bottom.
fn deep_water() -> Arc<Slot> {
    let s = Arc::new(Slot::default());
    s.put(Sample {
        lat: HOME.0,
        lon: HOME.1,
        elevation_m: Some(-60.0),
        water_level_m: Some(0.0),
        water_depth_m: Some(60.0),
        current_east: Some(0.0),
        current_north: Some(0.0),
        wind_east: None,
        wind_north: None,
    });
    s
}

async fn vehicle(cfg: VehicleConfig, water: Option<Arc<Slot>>) -> (Vehicle, std::net::UdpSocket) {
    let sink = std::net::UdpSocket::bind("127.0.0.1:0").expect("bind");
    let mut cfg = cfg;
    cfg.port = sink.local_addr().expect("addr").port();
    let sock = UdpSocket::bind("127.0.0.1:0").await.expect("bind");
    sock.connect(("127.0.0.1", cfg.port)).await.expect("connect");
    let mut v = Vehicle::seeded(cfg, sock, water, 1).expect("vehicle");
    v.link.capture();
    (v, sink)
}

fn rtl(v: &mut Vehicle) {
    v.handle(&MavMessage::COMMAND_LONG(COMMAND_LONG_DATA {
        target_system: 7,
        target_component: 1,
        command: MavCmd::MAV_CMD_NAV_RETURN_TO_LAUNCH,
        ..Default::default()
    }));
    assert_eq!(v.st.mode, "RTL", "RTL accepted");
}

fn from_home_m(v: &Vehicle) -> f64 {
    let (lat, lon, _) = v.truth();
    distance_m(HOME.0, HOME.1, lat, lon)
}

/// Steps at 10 Hz until `done` or `limit_s`; the seconds it took (None: not in time), and the
/// fastest speed seen.
fn run_until(v: &mut Vehicle, limit_s: f64, done: impl Fn(&Vehicle) -> bool) -> (Option<f64>, f64) {
    let mut fastest: f64 = 0.0;
    for i in 1..=(limit_s * 10.0).round() as usize {
        v.step();
        v.link.take_captured();
        fastest = fastest.max(v.st.speed);
        if done(v) {
            return (Some(i as f64 / 10.0), fastest);
        }
    }
    (None, fastest)
}

/// A road or water vehicle sent home from `km` out arrives no sooner than its top speed allows,
/// no later than its cruise speed (with time to turn and speed up) allows, and never faster
/// than its top speed.
async fn goes_home_at_its_speed(pid: &str, km: f64, water: Option<Arc<Slot>>) {
    let spec = catalog_spec(pid);
    let (cruise, max) = (spec.cruise_mps, spec.max_mps);
    let (mut v, _s) = vehicle(config(spec, km, 0.0), water).await;
    assert!(v.st.armed, "{pid}: armed on its station");
    rtl(&mut v);
    let d = km * 1000.0;
    let (took, fastest) = run_until(&mut v, d / cruise * 2.0, |v| from_home_m(v) < 30.0);
    let took = took.unwrap_or_else(|| panic!("{pid}: not home in {:.0} s", d / cruise * 2.0));
    assert!(took >= (d - 30.0) / max, "{pid}: home in {took} s, faster than {max} m/s allows");
    assert!(took <= d / cruise * 1.25, "{pid}: home in {took} s, slower than its cruise {cruise} m/s");
    assert!(fastest <= max + 0.5, "{pid}: {fastest:.1} m/s, over its top speed {max}");
    assert!(fastest >= cruise * 0.9, "{pid}: never reached its cruise {cruise} m/s ({fastest:.1})");
}

#[tokio::test]
async fn road_vehicles_drive_home_at_their_own_speed() {
    for pid in ["semi", "drayage_truck", "autonomous_truck", "bus"] {
        goes_home_at_its_speed(pid, 5.0, None).await;
    }
}

#[tokio::test]
async fn ships_and_ferries_sail_home_at_their_own_speed() {
    for pid in ["container_ship", "ferry"] {
        goes_home_at_its_speed(pid, 4.0, Some(deep_water())).await;
    }
}

/// An aircraft started in the air 40 km out flies home at about its cruise speed and holds
/// there on a circle of its holding radius, still flying.
#[tokio::test]
async fn freighters_and_airliners_fly_home_and_hold_at_their_radius() {
    for pid in ["freighter", "airliner"] {
        let spec = catalog_spec(pid);
        let (cruise, max) = (spec.cruise_mps, spec.max_mps);
        let radius = spec.loiter_radius_m.expect("a holding radius");
        let (mut v, _s) = vehicle(config(spec, 40.0, 3000.0), None).await;
        assert!(v.behavior.airborne(&v.st), "{pid}: in the air on its station");
        rtl(&mut v);
        let limit = 40_000.0 / cruise * 1.5;
        let (took, fastest) = run_until(&mut v, limit, |v| from_home_m(v) < radius * 1.2);
        let took = took.unwrap_or_else(|| panic!("{pid}: not at its hold in {limit:.0} s"));
        assert!(took <= (40_000.0 - radius) / cruise * 1.25, "{pid}: {took} s to its hold");
        assert!(fastest <= max + 1.0, "{pid}: {fastest:.1} m/s, over its top speed {max}");
        // ten minutes on the hold: always flying, never inside or far outside the circle
        let mut closest = f64::MAX;
        let mut farthest: f64 = 0.0;
        for _ in 0..6000 {
            v.step();
            v.link.take_captured();
            assert!(v.behavior.airborne(&v.st), "{pid}: still flying on the hold");
            closest = closest.min(from_home_m(&v));
            farthest = farthest.max(from_home_m(&v));
        }
        assert!(closest > radius * 0.8 && farthest < radius * 1.3, "{pid}: held {closest:.0} to {farthest:.0} m from home, radius {radius}");
    }
}

/// The riders aboard a stand-in (a fleet unit's `passengers`) go out with each heartbeat as
/// NAMED_VALUE_INT "PAX", as an autopilot script would send them; a stand-in given no count
/// sends none (a platform with seats is then classed as carrying passengers, rules 11).
#[tokio::test]
async fn a_stand_in_reports_its_riders_with_each_heartbeat() {
    use fleetmesh_standins::telemetry::PASSENGERS_NAME;
    let riders = |v: &mut Vehicle, seconds: usize| {
        let mut heartbeats = 0;
        let mut counts = Vec::new();
        for _ in 0..seconds * 10 {
            v.step();
            for frame in v.link.take_captured() {
                let mut r = mavlink::peek_reader::PeekReader::new(&frame[..]);
                match mavlink::read_v2_msg::<MavMessage, _>(&mut r).map(|(_, m)| m) {
                    Ok(MavMessage::HEARTBEAT(_)) => heartbeats += 1,
                    Ok(MavMessage::NAMED_VALUE_INT(m)) if m.name.to_str().ok() == Some(PASSENGERS_NAME) => counts.push(m.value),
                    _ => {}
                }
            }
        }
        (heartbeats, counts)
    };
    let mut cfg = config(catalog_spec("bus"), 1.0, 0.0);
    cfg.passengers = Some(23);
    let (mut v, _s) = vehicle(cfg, None).await;
    let (heartbeats, counts) = riders(&mut v, 5);
    assert!(heartbeats >= 4, "{heartbeats} heartbeats in 5 s");
    assert_eq!(counts, vec![23; heartbeats], "one report of 23 riders with each heartbeat");
    let (mut v, _s) = vehicle(config(catalog_spec("bus"), 1.0, 0.0), None).await;
    let (heartbeats, counts) = riders(&mut v, 5);
    assert!(heartbeats >= 4 && counts.is_empty(), "{heartbeats} heartbeats, {counts:?}");
}
