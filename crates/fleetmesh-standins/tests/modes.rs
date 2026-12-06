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
        platform: None,
        battery_pct: None,
        release: None,
        batch: None,
        pack_batch: None,
        parcel_aboard: false,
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

/// Seconds to cover `d` m from rest to rest: up to `cruise` at `accel`, down at `decel`.
fn trip_s(d: f64, cruise: f64, accel: f64, decel: f64) -> f64 {
    let ramps = cruise * cruise / 2.0 * (1.0 / accel + 1.0 / decel);
    if ramps <= d {
        cruise / accel + cruise / decel + (d - ramps) / cruise
    } else {
        // never reaches cruise: the peak speed where the two ramps meet
        let peak = (2.0 * d / (1.0 / accel + 1.0 / decel)).sqrt();
        peak / accel + peak / decel
    }
}

/// A road or water vehicle sent home from `km` out, from rest, gets there in the time its own
/// figures allow (speeding up, cruising, slowing for home), never over its top speed.
async fn goes_home_at_its_speed(pid: &str, km: f64, water: Option<Arc<Slot>>) {
    let spec = catalog_spec(pid);
    let (cruise, max) = (spec.cruise_mps, spec.max_mps);
    let h = spec.handling.clone();
    let (accel, decel) = (h.accel_mps2.expect("accel"), h.decel_mps2.expect("decel"));
    let (mut v, _s) = vehicle(config(spec, km, 0.0), water).await;
    assert!(v.st.armed, "{pid}: armed on its station");
    rtl(&mut v);
    let d = km * 1000.0;
    let expect = trip_s(d, cruise, accel, decel);
    let (took, fastest) = run_until(&mut v, expect * 2.0, |v| from_home_m(v) < 30.0 && v.st.speed < 0.5);
    let took = took.unwrap_or_else(|| panic!("{pid}: not home in {:.0} s", expect * 2.0));
    assert!((expect * 0.9..=expect * 1.2).contains(&took), "{pid}: home in {took} s, its figures say {expect:.0}");
    assert!(fastest <= max + 0.5, "{pid}: {fastest:.1} m/s, over its top speed {max}");
    assert!(fastest >= cruise * 0.9, "{pid}: never reached its cruise {cruise} m/s ({fastest:.1})");
}

#[tokio::test]
async fn road_vehicles_drive_home_at_their_own_speed() {
    for pid in ["semi", "drayage_truck", "autonomous_truck", "bus", "robotaxi"] {
        goes_home_at_its_speed(pid, 5.0, None).await;
    }
}

#[tokio::test]
async fn ships_and_ferries_sail_home_at_their_own_speed() {
    for pid in ["container_ship", "ferry", "water_taxi"] {
        goes_home_at_its_speed(pid, 6.0, Some(deep_water())).await;
    }
}

/// Under way at `speed` toward home, then a hold ordered (`mode`): metres run from the order to
/// rest, the seconds it took, the hardest it slowed (m/s/s), and where it came to rest.
fn stop_from(v: &mut Vehicle, speed: f64, mode: &'static str) -> (f64, f64, f64, (f64, f64)) {
    v.st.speed = speed;
    v.set_mode(mode);
    let (lat0, lon0, _) = v.truth();
    let mut hardest: f64 = 0.0;
    for i in 1..=36_000 {
        let before = v.st.speed;
        v.step();
        v.link.take_captured();
        hardest = hardest.max((before - v.st.speed) / 0.1);
        if v.st.speed < 0.05 {
            let (lat, lon, _) = v.truth();
            return (distance_m(lat0, lon0, lat, lon), i as f64 / 10.0, hardest, (lat, lon));
        }
    }
    panic!("not stopped in an hour");
}

/// A container ship ordered to hold at Bay speed runs on while its engine goes astern, then
/// crash-stops: about 1.5 km (0.8 nm) in about 7 minutes, and from full sea speed within IMO's
/// 15 ship lengths (4.5 km for a 300 m ship). It holds where it comes to rest; it does not turn
/// back to where the order found it.
#[tokio::test]
async fn a_container_ship_ordered_to_stop_runs_on_for_most_of_a_mile() {
    let (mut v, _s) = vehicle(config(catalog_spec("container_ship"), 20.0, 0.0), Some(deep_water())).await;
    rtl(&mut v);
    let (run, took, hardest, rest) = stop_from(&mut v, 6.0, "LOITER");
    assert!((1_300.0..=1_700.0).contains(&run), "{run:.0} m from the order to rest");
    assert!((380.0..=480.0).contains(&took), "{took} s");
    assert!(hardest <= 0.017, "slowed at {hardest:.3} m/s/s");
    // ten minutes later it is still where it stopped
    for _ in 0..6000 {
        v.step();
        v.link.take_captured();
    }
    let (lat, lon, _) = v.truth();
    assert!(distance_m(lat, lon, rest.0, rest.1) < 60.0, "held where it came to rest");

    let (mut v, _s) = vehicle(config(catalog_spec("container_ship"), 20.0, 0.0), Some(deep_water())).await;
    rtl(&mut v);
    let (run, _, _, _) = stop_from(&mut v, 11.0, "LOITER");
    assert!(run <= 15.0 * 300.0, "{run:.0} m from full sea speed: over 15 lengths of a 300 m ship");
}

/// The same order on the road: a semi brakes firmly (about 110 m from 55 mph), a bus no harder
/// than its standing riders bear (2 m/s/s), a robotaxi promptly; a skid-steer delivery robot
/// stops at its old rate.
#[tokio::test]
async fn road_vehicles_ordered_to_stop_brake_as_each_can() {
    for (pid, speed, metres, limit) in [
        ("semi", 24.0, 90.0..=130.0, 3.01),
        ("bus", 9.0, 18.0..=32.0, 2.01),
        ("robotaxi", 11.0, 18.0..=26.0, 3.01),
    ] {
        let (mut v, _s) = vehicle(config(catalog_spec(pid), 5.0, 0.0), None).await;
        rtl(&mut v);
        let (run, _, hardest, _) = stop_from(&mut v, speed, "HOLD");
        assert!(metres.contains(&run), "{pid}: {run:.0} m from {speed} m/s");
        assert!(hardest <= limit, "{pid}: slowed at {hardest:.2} m/s/s");
    }
}

/// How far sideways a vehicle on a station north of home, facing north, goes before it faces
/// home (south) on an RTL, m.
async fn widest_turn_m(spec: Spec) -> f64 {
    let mut cfg = config(spec, 1.0, 0.0);
    if let Some(s) = cfg.start_at.as_mut() {
        s[3] = 0.0;
    }
    let (mut v, _s) = vehicle(cfg, None).await;
    rtl(&mut v);
    let (lat0, lon0, _) = v.truth();
    let mut widest: f64 = 0.0;
    for _ in 0..1200 {
        v.step();
        v.link.take_captured();
        let (_, lon, _) = v.truth();
        // sideways from the line through the station and home (east-west)
        widest = widest.max(distance_m(lat0, lon0, lat0, lon));
        if (v.st.heading - 180.0).abs() < 5.0 {
            break;
        }
    }
    widest
}

/// Sent home behind it, a vehicle that steers cannot turn on the spot: it drives round a turn
/// of at least its turning radius (a semi's 14 m, a delivery car's 5 m). The same delivery car
/// without a turning radius, a skid-steer robot, pivots where it stands.
#[tokio::test]
async fn steered_vehicles_turn_round_where_a_skid_steer_robot_pivots() {
    let semi = widest_turn_m(catalog_spec("semi")).await;
    let car = widest_turn_m(catalog_spec("delivery_car")).await;
    let mut robot = catalog_spec("delivery_car");
    robot.handling.turn_radius_m = None;
    let robot = widest_turn_m(robot).await;
    assert!(semi >= 25.0, "the semi turned within {semi:.1} m: tighter than a 14 m radius");
    assert!((8.0..20.0).contains(&car), "the delivery car turned within {car:.1} m (a 5 m radius)");
    assert!(robot < 3.0, "the skid-steer robot pivoted within {robot:.1} m");
}

/// A car cannot reach a point inside its turning circle, but it never circles one: as ArduRover,
/// it counts the point reached once past it and stops, within about a turning circle (two 5 m
/// radii) of it. Points beside it and just behind it, a few metres off, as a kerb close to where
/// it stopped.
#[tokio::test]
async fn a_delivery_car_never_circles_a_point_it_cannot_reach() {
    for (north, east) in [(0.0, 4.0), (0.0, -4.0), (-3.0, 3.0), (-6.0, 0.0), (2.0, 3.0)] {
        // home there, the car on a station at the origin facing north
        let spec = catalog_spec("delivery_car");
        let station = (HOME.0 - north / M_PER_DEG, HOME.1 - east / (M_PER_DEG * HOME.0.to_radians().cos()));
        let mut cfg = config(spec, 0.0, 0.0);
        cfg.start_at = Some([station.0, station.1, 0.0, 0.0]);
        let (mut v, _s) = vehicle(cfg, None).await;
        rtl(&mut v);
        // it moves off, then comes to rest
        run_until(&mut v, 10.0, |v| v.st.speed > 1.0);
        let (took, _) = run_until(&mut v, 60.0, |v| v.st.speed < 0.05);
        assert!(took.is_some(), "a point {north} m north and {east} m east: still moving after a minute");
        let off = from_home_m(&v);
        assert!(off <= 13.0, "a point {north} m north and {east} m east: stopped {off:.1} m from it");
    }
}

/// An aircraft started in the air 40 km out flies home at cruise, slows to its holding speed
/// and flies its holding pattern over home: through the fix, within the pattern's reach,
/// always flying, never slower than its approach speed. Its turns at cruise are its bank's,
/// kilometres wide.
#[tokio::test]
async fn freighters_and_airliners_fly_home_and_hold_in_a_racetrack() {
    for pid in ["freighter", "airliner"] {
        let spec = catalog_spec(pid);
        let (cruise, max) = (spec.cruise_mps, spec.max_mps);
        let h = spec.handling.clone();
        let (hold, min) = (h.hold_mps.expect("hold speed"), h.min_mps.expect("min speed"));
        let reach = spec.loiter_radius_m.expect("the pattern's reach");
        let (mut v, _s) = vehicle(config(spec, 40.0, 3000.0), None).await;
        assert!(v.behavior.airborne(&v.st), "{pid}: in the air on its station");
        rtl(&mut v);
        let limit = 40_000.0 / cruise * 3.0;
        let (took, fastest) = run_until(&mut v, limit, |v| from_home_m(v) < 500.0);
        took.unwrap_or_else(|| panic!("{pid}: not over home in {limit:.0} s"));
        assert!(fastest <= max + 1.0, "{pid}: {fastest:.1} m/s, over its top speed {max}");
        // twenty minutes on the hold
        let (mut closest, mut farthest, mut slowest, mut fastest) = (f64::MAX, 0.0f64, f64::MAX, 0.0f64);
        let mut over_fix = 0;
        let mut was_near = true;
        for i in 0..12_000 {
            v.step();
            v.link.take_captured();
            assert!(v.behavior.airborne(&v.st), "{pid}: still flying on the hold");
            let d = from_home_m(&v);
            if i > 1200 {
                (closest, farthest) = (closest.min(d), farthest.max(d));
                (slowest, fastest) = (slowest.min(v.st.speed), fastest.max(v.st.speed));
            }
            let near = d < 800.0;
            if near && !was_near {
                over_fix += 1;
            }
            was_near = near;
        }
        assert!(farthest <= reach + 500.0, "{pid}: {farthest:.0} m from the fix, its pattern reaches {reach}");
        assert!(farthest >= reach * 0.8, "{pid}: only {farthest:.0} m out: a circle, not its racetrack");
        assert!(over_fix >= 3, "{pid}: over the fix {over_fix} times in 20 minutes");
        assert!(closest < 800.0, "{pid}");
        assert!(slowest >= min - 0.5 && (fastest - hold).abs() < 2.0, "{pid}: {slowest:.0} to {fastest:.0} m/s, holding at {hold}");
    }
}

/// An airliner turning at speed banks no more than 25 degrees: about 1.1 deg/s at 230 m/s, a
/// radius over 11 km, not the 3 deg/s standard rate a slow aircraft turns at. Sent home behind
/// it, it turns at its bank's rate for the speed it has (slowing for its hold as it turns).
#[tokio::test]
async fn an_airliner_at_speed_turns_at_its_bank_not_a_standard_rate() {
    let spec = catalog_spec("airliner");
    let (mut v, _s) = vehicle(config(spec, 40.0, 3000.0), None).await;
    // facing away from home: an RTL is a long turn
    v.st.heading = 0.0;
    v.st.speed = 230.0;
    rtl(&mut v);
    let bank_rate = |speed: f64| (9.80665 * 25f64.to_radians().tan() / speed).to_degrees();
    let mut closest: f64 = 0.0;
    for _ in 0..300 {
        let (h0, v0) = (v.st.heading, v.st.speed);
        v.step();
        v.link.take_captured();
        let rate = fleetmesh_standins::geo::wrap180(v.st.heading - h0).abs() / 0.1;
        assert!(rate <= bank_rate(v0) * 1.01, "{rate:.2} deg/s at {v0:.0} m/s: over 25 degrees of bank");
        closest = closest.max(rate / bank_rate(v0));
        if v0 > 220.0 {
            assert!(rate < 1.25, "{rate:.2} deg/s at {v0:.0} m/s");
        }
    }
    assert!(closest > 0.98, "it turns at its bank's rate ({closest:.2} of it)");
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
