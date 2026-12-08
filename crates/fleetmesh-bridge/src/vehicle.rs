//! Vehicle state decoded from its MAVLink link, and the cell that shares it.

use std::collections::{BTreeMap, VecDeque};
use std::sync::{Arc, Mutex, MutexGuard};

pub use fleetmesh_decide::world::NavSource;
use serde::Serialize;
use serde_json::{Map, Value};
use tokio::sync::broadcast;

use crate::clock::{self, round};
use crate::link::{LinkCounters, LinkSnapshot, LinkStats, Transmit};
use crate::mav::{self, Kind, MavMessage, apm};

/// Fleet-unique vehicle id (the launcher's manifest), what the API and console key on.
/// The MAVLink sysid is one byte and unique only per link.
pub type Uid = u64;

const STATUSTEXT_KEEP: usize = 8;
/// Vehicle events (mode changes, failsafes, STATUSTEXT) waiting for the audit log; the
/// decision loop drains them about once a second. Bounded so a silent consumer can't grow it.
const EVENTS_KEEP: usize = 256;
pub const TRAIL_KEEP: usize = 120;
/// Firmware that doesn't report EKF status gets this long after a 3D fix before it counts as
/// ready to navigate.
const NO_EKF_GRACE_S: f64 = 15.0;
/// A time since boot this much earlier than the last one is a reboot, not a reordered packet
/// (messages of one burst carry times milliseconds apart; the links deliver in order).
pub const REBOOT_SLACK_MS: u64 = 1_000;
/// A reboot also shows when the time since boot did not go back (an outage longer than the
/// uptime before it): the boot instant it implies (arrival less the time since boot, at the
/// rate the vehicle's clock runs against ours) is later than the recent reports put it, by
/// more than this (a slow link's delay), plus a share of the silence before the report for
/// what the rate estimate may be off by (see [`boot_rate`]). A reboot that came within this
/// of the last report before an outage that outlasts the new uptime is not seen.
pub const BOOT_JUMP_S: f64 = 30.0;
/// The vehicle's clock rate is estimated over the recent reports once they span this long
/// (a simulator may run slower than the wall clock); before that it is taken as 1.
const BOOT_RATE_SPAN_S: f64 = 30.0;
/// The reports the rate and the boot instant's baseline come from: one a second, this far
/// back.
const BOOT_RATE_WINDOW_S: f64 = 300.0;
/// How far off the arrival delays may put the rate estimate: this many seconds of delay
/// across its span.
const BOOT_DELAY_S: f64 = 3.0;
/// The drift allowed per second of silence on top of the delays' share: a rate that changes.
const BOOT_DRIFT_PER_S: f64 = 0.02;
/// Allowed per second of silence while the rate is not known yet.
const BOOT_DRIFT_UNKNOWN_PER_S: f64 = 0.15;

/// Rules 30 (docs/NODE-LOSS.md section 7): the GCS failsafe parameters of every firmware
/// (ArduPilot 4.8), kept as the vehicle reports them ([`LostLinkParams`]). Which firmware has
/// which, and what they make the vehicle do, is `decision/lost_link_read.rs`'s.
pub const LOST_LINK_PARAMS: &[&str] = &[
    "FS_ACTION",
    "FS_GCS_ENABL",
    "FS_GCS_ENABLE",
    "FS_GCS_TIMEOUT",
    "FS_LONG_ACTN",
    "FS_LONG_TIMEOUT",
    "FS_OPTIONS",
    "FS_TIMEOUT",
    "Q_OPTIONS",
];

/// Rules 30: one GCS failsafe parameter as the vehicle last reported it.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ParamReport {
    /// Its value; None: the vehicle said it has no such parameter (PARAM_ERROR, does not exist).
    pub value: Option<f64>,
    /// When the report arrived (the bridge's clock, `clock::wall`, s).
    pub t: f64,
    /// In which of the vehicle's boots the bridge took it ([`Vehicle::boot_epoch`]).
    pub epoch: u32,
}

/// Rules 30: what the bridge knows of a vehicle's own lost-link failsafe (decision D4: read
/// from the vehicle, configured only where the link cannot carry a read). Every report of one
/// of [`LOST_LINK_PARAMS`] lands here, whoever asked: the lost-link read
/// echo; so what it holds is what the vehicle last said it holds. Kept in every run; only a
/// run under rules 30 reads it or asks for more.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct LostLinkParams {
    /// Each parameter as the vehicle last reported it.
    pub reported: BTreeMap<&'static str, ParamReport>,
    /// A read is under way: no other starts.
    pub reading: bool,
    /// Reads in a row that did not finish, and when the next may start (monotonic s).
    pub failures: u32,
    pub next_try: f64,
    /// Configured instead, because the link could not carry a read and none had finished: the
    /// parameters FleetMesh gives the vehicle's firmware and link profile, and when the bridge
    /// configured them (the bridge's clock, s). A read that finishes takes over.
    pub configured: Option<(BTreeMap<&'static str, Option<f64>>, f64)>,
}

impl LostLinkParams {
    /// A report of `name` (its value, or None: the vehicle has no such parameter) in boot
    /// `epoch`; anything not a GCS failsafe parameter is not kept.
    fn report(&mut self, name: &str, value: Option<f64>, epoch: u32) {
        if let Some(name) = LOST_LINK_PARAMS.iter().find(|n| **n == name) {
            self.reported.insert(name, ParamReport { value, t: clock::wall(), epoch });
        }
    }
}

/// The vehicle clock's rate against ours from (monotonic s, time since boot s) samples, and
/// the drift to allow per second of silence for it: estimated over the samples' span once it
/// is [`BOOT_RATE_SPAN_S`] (bounded to 0.5..1.5), else 1 with a wide allowance.
pub fn boot_rate(samples: &VecDeque<(f64, f64)>) -> (f64, f64) {
    match (samples.front(), samples.back()) {
        (Some(a), Some(b)) if b.0 - a.0 >= BOOT_RATE_SPAN_S => {
            let span = b.0 - a.0;
            let rate = ((b.1 - a.1) / span).clamp(0.5, 1.5);
            (rate, BOOT_DRIFT_PER_S + BOOT_DELAY_S / span)
        }
        _ => (1.0, BOOT_DRIFT_UNKNOWN_PER_S),
    }
}

/// What the launcher's fleet manifest says a node is: callsign, platform, role, domain, link...
#[derive(Debug, Clone, PartialEq, Serialize)]
#[serde(transparent)]
pub struct Identity(pub Map<String, Value>);

impl Identity {
    const KEYS: [&str; 13] = [
        "callsign",
        "platform",
        "name",
        "short",
        "role",
        "domain",
        "link",
        // the SATCOM constellation class (starlink, iridium, inmarsat, ku-geo): the telemetry plan
        "space_class",
        "sim",
        "armed",
        "cruise_alt_m",
        "min_turn_radius_m",
        // its own safe stop when it is not the kind's (`hold`: an airliner flies its holding
        // pattern on a land_now, it does not land where it is)
        "land_now",
    ];

    pub fn from_manifest(entry: &Map<String, Value>) -> Identity {
        Identity(
            Self::KEYS
                .iter()
                .map(|k| {
                    (
                        (*k).to_string(),
                        entry.get(*k).cloned().unwrap_or(Value::Null),
                    )
                })
                .collect(),
        )
    }

    pub fn str(&self, key: &str) -> Option<&str> {
        self.0.get(key).and_then(Value::as_str)
    }

    pub fn num(&self, key: &str) -> Option<f64> {
        self.0.get(key).and_then(Value::as_f64)
    }
}

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct StatusText {
    pub t: f64,
    pub severity: u8,
    pub text: String,
}

/// The vehicle as the console sees it. Rounded so tiny jitter doesn't count as a change
/// (see the change-only push).
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct VehicleSnapshot {
    pub uid: Uid,
    pub sysid: u8,
    /// The push layer takes this out before serializing (it goes to each client once,
    /// `push.rs`), so a snapshot without one has no `identity` key.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub identity: Option<Arc<Identity>>,
    pub kind: Option<Kind>,
    pub mode: Option<String>,
    pub armed: bool,
    pub position: Option<[f64; 2]>,
    pub alt_rel: Option<f64>,
    pub alt_msl: Option<f64>,
    pub roll: Option<f64>,
    pub pitch: Option<f64>,
    pub heading: Option<f64>,
    pub yaw: Option<f64>,
    pub tracking: Option<Uid>,
    pub nav_bearing: Option<i16>,
    pub nav_ready: bool,
    /// gnss | dead_reckoning (a submerged AUV: ready, but its position drifts) | none
    pub nav_source: NavSource,
    pub groundspeed: Option<f64>,
    pub airspeed: Option<f64>,
    pub battery_pct: Option<i8>,
    /// The payload gripper as the vehicle reports it (its servo): `empty` (never grabbed),
    /// `loaded` (grabbed), `released`; absent until the vehicle has reported its servos.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub payload: Option<&'static str>,
    /// The riders aboard as the vehicle reports them (`Vehicle::passengers`); absent until it
    /// has reported a count.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub passengers: Option<u32>,
    pub gps_fix: u8,
    pub satellites: u8,
    pub mission_seq: Option<u16>,
    pub home: Option<[f64; 2]>,
    pub link: LinkSnapshot,
    pub statustext: Vec<StatusText>,
    /// Where the vehicle probably is while its link is silent (`crate::estimate`): set by the
    /// push frame for vehicles past their stale threshold, absent otherwise. Display only.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub estimate: Option<crate::estimate::Estimate>,
}

/// Decoded state of one vehicle. Plain data: only its cell's lock guards it.
#[derive(Default)]
pub struct Vehicle {
    pub identity: Option<Arc<Identity>>,
    pub kind: Option<Kind>,
    pub mav_type: Option<apm::MavType>,
    pub mode: Option<String>,
    pub custom_mode: Option<u32>,
    pub armed: bool,
    /// (lat, lon)
    pub pos: Option<(f64, f64)>,
    pub alt_rel: Option<f64>,
    pub alt_msl: Option<f64>,
    pub heading: Option<f64>,
    pub yaw: Option<f64>,
    pub roll: Option<f64>,
    pub pitch: Option<f64>,
    /// Velocity over ground, [east, north] m/s, with the position it came with:
    /// GLOBAL_POSITION_INT's vy and vx; HIGH_LATENCY2 has none, so there its heading and
    /// ground speed.
    pub vel_en: Option<[f64; 2]>,
    pub groundspeed: Option<f64>,
    pub airspeed: Option<f64>,
    pub battery_pct: Option<i8>,
    /// The payload gripper servo's last PWM (SERVO_OUTPUT_RAW servo 9, `GRIP_*`: 1500 neutral,
    /// 1900 grab, 1100 release) and when it came.
    pub payload_pwm: Option<u16>,
    /// The riders aboard, as the vehicle reports them: NAMED_VALUE_INT "PAX" (a stand-in's, as
    /// an autopilot script would send it; [`PASSENGERS_NAME`]). Rules 11: a platform with seats
    /// whose vehicle has reported none is classed as carrying passengers.
    pub passengers: Option<u32>,
    pub gps_fix: u8,
    pub satellites: u8,
    /// The receiver's HDOP (GPS_RAW_INT `eph`, hundredths) and horizontal accuracy (`h_acc`, mm),
    /// as reported: None when the receiver says it does not know (no fix, or no such field).
    pub gps_hdop: Option<f64>,
    pub gps_h_acc_m: Option<f64>,
    /// How far the last reported position was from where the one before it, carried along its
    /// velocity, put it, m: the navigation rule's jump check (a position that walks off fast).
    pub nav_jump_m: Option<f64>,
    /// A vessel's speed through the water from its log (NAMED_VALUE_FLOAT [`STW_NAME`]), m/s, and
    /// when it came (the bridge's clock): with its compass heading and the current, its dead
    /// reckoning (rules 19).
    pub stw_mps: Option<(f64, f64)>,
    /// A vessel's echo sounder (WATER_DEPTH): the water below its transducer, m, and when it came;
    /// None while the sounder reports itself unhealthy.
    pub sounding_m: Option<(f64, f64)>,
    /// Rules 19: the navigation monitor holds this vehicle's position suspect (its GNSS disagrees
    /// with its own dead reckoning or echo sounder): a hold stops a vessel's motors (HOLD) rather
    /// than keeping station on that position (LOITER).
    pub position_suspect: bool,
    /// The position and time (wall s) the jump check carries forward from.
    nav_prev: Option<((f64, f64), f64)>,
    pub mission_seq: Option<u16>,
    /// (lat, lon)
    pub home: Option<(f64, f64)>,
    pub home_alt: Option<f64>,
    pub statustext: VecDeque<StatusText>,
    /// (lon, lat, metres above mean sea level), one point a second at most
    pub trail: VecDeque<[f64; 3]>,
    /// total points ever appended, so clients can ask for "new since n"
    pub trail_count: u64,
    last_trail: Option<f64>,
    /// links that get a copy of this vehicle's position (antenna trackers pointed at it)
    pub forward_to: BTreeMap<u16, Arc<dyn Transmit>>,
    /// for trackers: the uid being tracked
    pub tracking: Option<Uid>,
    /// planes only: None until Q_ENABLE is read
    pub is_vtol: Option<bool>,
    /// fixed wing only: WP_LOITER_RAD and RTL_RADIUS (m), None until read
    pub loiter_radius_m: Option<f64>,
    pub rtl_radius_m: Option<f64>,
    pub ekf_flags: Option<apm::EkfStatusFlags>,
    /// failure flags of the last HIGH_LATENCY2 (a vehicle on its low-rate link)
    pub hl_failure: Option<apm::HlFailureFlag>,
    pub nav_bearing: Option<i16>,
    pub target_dist: Option<u16>,
    /// Where the autopilot navigates to (NAV_CONTROLLER_OUTPUT's target bearing and
    /// distance from the position then): the loiter center in LOITER, home or a rally point
    /// in RTL. Stamped `seen.nav_target`.
    pub nav_target: Option<(f64, f64)>,
    /// When the mode last changed (the bridge's clock, s): a navigation target reported before it
    /// belongs to the previous mode (the last AUTO waypoint, say).
    pub mode_since: Option<f64>,
    /// The GPS fix comes from a HIGH_LATENCY2 report (which carries no fix type: without
    /// its GPS failure flag it counts as a 3D fix), not from GPS_RAW_INT.
    pub gps_fix_hl2: bool,
    fix_since: Option<f64>,
    /// the telemetry plan went out at least once
    pub rates_sent: bool,
    /// When each fact the decision layer reads last arrived (the bridge's clock, `clock::wall`, s): every
    /// fact in a decision's world snapshot carries its age.
    pub seen: FactTimes,
    /// Events for the audit log (`vehicle.event`), oldest first.
    pub events: VecDeque<VehicleEvent>,
    /// `DAMAGE mobility: ...`, `DAMAGE payload_loss: ...`, as a stand-in reports what the truth
    /// reported.
    pub damage: Option<DamageReport>,
    /// Rules 25: when (the bridge's clock, s) its battery monitor's failsafe acted (AP_BattMonitor's
    /// "Battery 1 is low" or "critical"): its own failsafe action runs, and the dispatcher gives it
    /// nothing more until a fresh pack (a charge reported back over 90%) clears it.
    pub battery_failsafe: Option<f64>,
    /// Rules 34: when it said a motor failed and it is landing under control ("Motor failure:
    /// ..."): it does not fly again until a crew has had it (its word that the failure is cleared, or its next arming, clears the mark).
    pub motor_failed: Option<f64>,
    /// Rules 36 ([`fleetmesh_decide::TETHER_SINCE`]): its winch said its line is gone (pulled off,
    /// or abandoned), in its words; none once it says a line is loaded.
    pub line_lost: Option<String>,
    /// Rules 36: its winch said it did not get its order down (the line ran out above the ground,
    /// no line, nothing on the hook), in its words; none once it starts lowering again.
    pub winch_fail: Option<String>,
    /// Rules 36: its winch's own state (WINCH_STATUS: the status flags, the line out in m); none
    /// for a vehicle that sends none.
    pub winch: Option<(u32, f64)>,
    /// Rules 26: its pack's voltage and current as SYS_STATUS reports them (V, A), beside the
    /// gauge's charge: a pack weaker than its gauge reads low for the charge it claims.
    pub battery_v: Option<f64>,
    pub battery_a: Option<f64>,
    /// Rules 28: since when (the bridge's clock, s) its heartbeat has said `MAV_STATE_EMERGENCY`
    /// (none: it does not now): the crashed state every heartbeat repeats.
    pub emergency_since: Option<f64>,
    /// Rules 28 ([`fleetmesh_decide::LANDED_STATE_SINCE`]): its own land detector's state
    /// (EXTENDED_SYS_STATE `landed_state`: 1 on the ground, 2 in the air, 3 taking off, 4 landing)
    /// and when it was heard (wall s); none for UNDEFINED or never heard.
    pub landed_state: Option<(u8, f64)>,
    /// Rules 28 ([`fleetmesh_decide::DOWN_EVIDENCE_SINCE`]): its coming down is read across link
    /// gaps and from its heartbeat's emergency (the world's flag when it connected).
    pub gap_aware: bool,
    /// Rules 35 ([`fleetmesh_decide::TERRAIN_FOLLOW_SINCE`]): whether it is in the air is its own
    /// land detector's word where it has a fresh one, not its height above home (which a vehicle
    /// following terrain does not keep: over a valley below its base it reads under zero).
    pub own_airborne: bool,
    /// Rules 28: it was found disarmed with an altitude from before a gap (that altitude, and
    /// when): its next position says whether it landed or came down.
    disarm_pending: Option<(f64, f64)>,
    /// Rules 30: its own lost-link failsafe's parameters as it reported them, and the read's
    /// progress (`decision/lost_link_read.rs`).
    pub lost_link: LostLinkParams,
    system_status: Option<apm::MavState>,
    /// When anything was last heard from it (monotonic s, the tokio clock): the task layer
    /// tells a lost link mid-exchange from a vehicle that refuses.
    pub heard_mono: Option<f64>,
    /// The last time since boot it reported (ms: GLOBAL_POSITION_INT, ATTITUDE, SYSTEM_TIME,
    /// HIGH_LATENCY2), when it booted by that (the bridge's clock, s, estimated once: the arrival time less
    /// the time since boot) and how many reboots the bridge has seen (each one: the time since
    /// boot went back). An op started before a reboot is over: the vehicle lost the mode and
    /// armed state its order set.
    pub boot_ms: Option<u64>,
    pub booted_wall: Option<f64>,
    pub boot_epoch: u32,
    /// Reboots waiting for the audit log, oldest first.
    pub reboots: VecDeque<Reboot>,
    /// Recent reports' (monotonic s, time since boot s), one a second over the last
    /// [`BOOT_RATE_WINDOW_S`], and when the last report came.
    boot_samples: VecDeque<(f64, f64)>,
    boot_heard_mono: Option<f64>,
}

/// The NAMED_VALUE_INT a vehicle reports its riders aboard under (`Vehicle::passengers`).
pub const PASSENGERS_NAME: &str = "PAX";

/// The NAMED_VALUE_FLOAT a vessel reports its speed through the water under (`Vehicle::stw_mps`).
pub const STW_NAME: &str = "STW";

/// Arrival times (the bridge's clock, `clock::wall`, s) of the messages behind each decision fact.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct FactTimes {
    /// autopilot HEARTBEAT (kind, mode)
    pub heartbeat: Option<f64>,
    pub position: Option<f64>,
    pub home: Option<f64>,
    pub battery: Option<f64>,
    pub gps: Option<f64>,
    pub ekf: Option<f64>,
    /// HIGH_LATENCY2 (position, battery and navigation health in one low-rate report)
    pub hl2: Option<f64>,
    /// NAV_CONTROLLER_OUTPUT (the navigation target)
    pub nav_target: Option<f64>,
    /// NAMED_VALUE_INT "PAX" (the riders aboard)
    pub passengers: Option<f64>,
}

/// The latest report from a vehicle's navigation filter, with its arrival time.
#[derive(Clone, Copy)]
enum NavReport {
    Ekf(apm::EkfStatusFlags, Option<f64>),
    HighLatency(apm::HlFailureFlag, Option<f64>),
}


/// A circle a fixed wing flies on its own ([`Vehicle::loiter_circle`]).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct LoiterCircle {
    /// (lat, lon)
    pub center: (f64, f64),
    /// with the tolerance it is flown to
    pub radius_m: f64,
    /// circling in RTL (else LOITER)
    pub rtl: bool,
    /// when the center was reported (the bridge's clock, s)
    pub center_t: f64,
}

/// Something the vehicle did or said that belongs in the audit log.
#[derive(Debug, Clone, PartialEq)]
pub struct VehicleEvent {
    pub kind: &'static str,
    pub text: String,
}

/// Rules 24: an aircraft that disarms at least this high above its home came down: no landing
/// disarms it there, m.
pub const DISARM_ALOFT_M: f64 = 5.0;

/// Rules 28: how old the altitude may be when an aircraft is found disarmed for it to say where the
/// aircraft is, s: three of a streaming link's report intervals (`link::STALE_INTERVALS`); older,
/// it was read before a link gap.
pub const DISARM_FRESH_S: f64 = 3.0;

/// Rules 28: how long an aircraft's landed state counts after it was heard, s: its stream's
/// slowest rate (0.2 Hz on a reduced link) three times over.
pub const LANDED_STATE_FRESH_S: f64 = 15.0;

/// MAV_WINCH_STATUS_FLAG bits the bridge reads: healthy, fully retracted, and the line abandoned.
pub const WINCH_HEALTHY: u32 = 1;
pub const WINCH_FULLY_RETRACTED: u32 = 2;
pub const WINCH_ABANDON_LINE: u32 = 1024;

/// How it came down, in the words the damage fact keeps: its motors stopped in the air.
pub const DISARMED_ALOFT_HOW: &str = "its motors stopped in the air";
/// Rules 28: its heartbeat says it is in emergency (crashed).
pub const EMERGENCY_HOW: &str = "its heartbeat reports an emergency";
/// Rules 28: how long a down only its heartbeat's emergency says waits for the autopilot's own
/// words before it is raised, s (two heartbeats).
pub const EMERGENCY_WORDS_S: f64 = 2.0;

/// Rules 25: what a vehicle reported damaged in itself, and when (the bridge's clock, s): first
/// and latest (a damaged vehicle repeats its report every 30 s).
#[derive(Debug, Clone, Copy, Default, PartialEq, Serialize)]
pub struct DamageReport {
    pub mobility: bool,
    pub payload_loss: bool,
    pub since: f64,
    pub last: f64,
    /// Rules 24: how it said it came down, in the autopilot's own words (a thrust loss, its
    /// parachute out, its crash check, its motors stopped in the air), and where it was then.
    pub how: Option<&'static str>,
    pub at: Option<(f64, f64)>,
}

impl DamageReport {
    /// The damage a STATUSTEXT reports, if it is a damage report (`DAMAGE mobility: ...`,
    /// `DAMAGE payload_loss: ...`): (mobility, payload_loss).
    pub fn parse(text: &str) -> Option<(bool, bool)> {
        if Self::came_down(text).is_some() {
            return Some((true, false));
        }
        let rest = text.strip_prefix("DAMAGE ")?;
        let word = rest.split(|c: char| c == ':' || c.is_whitespace()).next()?;
        match word {
            "mobility" => Some((true, false)),
            "payload_loss" => Some((false, true)),
            _ => None,
        }
    }

    /// Rules 24: whether a STATUSTEXT is ArduPilot's own word that the vehicle lost its
    /// propulsion and is coming down, and which: Copter's thrust loss check ("Potential Thrust
    /// Loss (n)"), AP_Parachute's release ("Parachute: Released"), a crash check that disarmed
    /// ("Crash: Disarming", ArduPlane's "Crash detected").
    pub fn came_down(text: &str) -> Option<&'static str> {
        let t = text.to_ascii_lowercase();
        if t.contains("thrust loss") {
            Some("a thrust loss (Potential Thrust Loss)")
        } else if t.starts_with("parachute") && t.contains("release") {
            Some("its parachute released")
        } else if t.starts_with("crash") {
            Some("its crash check (Crash: Disarming)")
        } else {
            None
        }
    }

    pub fn describe(&self) -> &'static str {
        match (self.mobility, self.payload_loss) {
            (true, true) => "propulsion lost and payload out of action",
            (true, false) => "propulsion lost",
            (false, true) => "payload out of action",
            (false, false) => "no damage",
        }
    }
}

/// A reboot the bridge saw: the time since boot before and after (ms), the new boot instant
/// and the one before (the bridge's clock, s). Logged as `vehicle.rebooted` by the decision loop.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Reboot {
    pub boot_ms_before: u64,
    pub boot_ms: u64,
    pub booted_wall: f64,
    pub booted_before_wall: Option<f64>,
}

impl Vehicle {
    /// Apply one message. False when the message carries nothing usable (a GCS heartbeat, a
    /// zero position), in which case nobody waiting on the vehicle hears about it either.
    pub fn apply(&mut self, msg: &MavMessage, raw: &[u8], now: f64) -> bool {
        match msg {
            MavMessage::HEARTBEAT(m) => {
                if m.autopilot == apm::MavAutopilot::MAV_AUTOPILOT_INVALID {
                    return false;
                }
                self.mav_type = Some(m.mavtype);
                let mut kind = Kind::from_mav_type(m.mavtype);
                // ArduPlane reports FIXED_WING even as a QuadPlane; Q_ENABLE tells them apart
                if kind == Kind::Plane && self.is_vtol == Some(true) {
                    kind = Kind::Vtol;
                }
                self.kind = Some(kind);
                self.set_mode(m.mavtype, m.custom_mode);
                let critical = |s: Option<apm::MavState>| {
                    matches!(
                        s,
                        Some(
                            apm::MavState::MAV_STATE_CRITICAL | apm::MavState::MAV_STATE_EMERGENCY
                        )
                    )
                };
                let now_critical = critical(Some(m.system_status));
                if self.system_status.is_some() && now_critical != critical(self.system_status) {
                    self.push_event("failsafe", format!("system status {:?}", m.system_status));
                }
                self.system_status = Some(m.system_status);
                let wall = clock::wall();
                self.seen.heartbeat = Some(wall);
                // rules 28: the crashed state every heartbeat repeats is damage evidence of its own,
                // so a crash whose one text frame was lost in a link gap is still a vehicle down
                if m.system_status == apm::MavState::MAV_STATE_EMERGENCY {
                    self.emergency_since.get_or_insert(wall);
                    if self.gap_aware && !self.damage.is_some_and(|d| d.mobility) {
                        self.came_down(EMERGENCY_HOW, "its heartbeat reports MAV_STATE_EMERGENCY".into());
                    }
                } else {
                    self.emergency_since = None;
                }
                let armed = m.base_mode.contains(apm::MavModeFlag::MAV_MODE_FLAG_SAFETY_ARMED);
                // rules 24: an aircraft whose motors stop while it is well up in the air came down
                // (a land detector that tripped in the air, a parachute's release): its damage fact
                if self.armed && !armed && self.airborne() && self.alt_rel.is_some_and(|a| a >= DISARM_ALOFT_M) {
                    // rules 28: an altitude from before a link gap says nothing of where it is now:
                    // its next position says whether it landed in the gap or came down
                    let fresh = self.seen.position.is_some_and(|t| wall - t <= DISARM_FRESH_S);
                    if self.gap_aware && !fresh {
                        self.disarm_pending = Some((self.alt_rel.unwrap_or(0.0), wall));
                    } else {
                        let text = format!("disarmed {:.0} m up", self.alt_rel.unwrap_or(0.0));
                        self.came_down(DISARMED_ALOFT_HOW, text);
                    }
                }
                self.armed = armed;
            }
            MavMessage::GLOBAL_POSITION_INT(m) => {
                if m.lat == 0 && m.lon == 0 {
                    return false;
                }
                let (lat, lon) = (f64::from(m.lat) / 1e7, f64::from(m.lon) / 1e7);
                let (alt_rel, alt_msl) = (
                    f64::from(m.relative_alt) / 1000.0,
                    f64::from(m.alt) / 1000.0,
                );
                if self.home.is_none() {
                    self.home = Some((lat, lon));
                    self.home_alt = Some(alt_msl - alt_rel);
                    self.seen.home = Some(clock::wall());
                }
                self.set_position(lat, lon, alt_msl, Some(alt_rel), now);
                // rules 28: found disarmed after a gap: still up, it came down; on the ground (and
                // no emergency), it landed in the gap
                if let Some((before, _)) = self.disarm_pending.take() {
                    if alt_rel >= DISARM_ALOFT_M && !self.armed {
                        self.came_down(DISARMED_ALOFT_HOW, format!("disarmed {alt_rel:.0} m up after a link gap"));
                    } else if self.emergency_since.is_none() {
                        self.push_event("landed", format!("found disarmed on the ground after a link gap ({before:.0} m up before it): it landed, it did not fall"));
                    }
                }
                if m.hdg != u16::MAX {
                    self.heading = Some(f64::from(m.hdg) / 100.0);
                }
                // vx north, vy east, cm/s
                self.vel_en = Some([f64::from(m.vy) / 100.0, f64::from(m.vx) / 100.0]);
                if m.time_boot_ms > 0 {
                    self.observe_boot(u64::from(m.time_boot_ms));
                }
                for link in self.forward_to.values() {
                    link.send_raw(raw);
                }
            }
            MavMessage::HIGH_LATENCY2(m) => {
                // the low-rate report of a vehicle that can't stream (an AUV on its acoustic
                // modem): everything the console and the task layer follow, in one message
                let mav_type = self.mav_type.unwrap_or(m.mavtype);
                self.set_mode(mav_type, u32::from(m.custom_mode));
                let wall = clock::wall();
                if m.latitude != 0 || m.longitude != 0 {
                    let (lat, lon) = (f64::from(m.latitude) / 1e7, f64::from(m.longitude) / 1e7);
                    let alt_msl = f64::from(m.altitude);
                    let alt_rel = self.home_alt.map(|h| alt_msl - h);
                    self.set_position(lat, lon, alt_msl, alt_rel, now);
                }
                self.heading = Some(f64::from(m.heading) * 2.0);
                self.groundspeed = Some(f64::from(m.groundspeed) / 5.0);
                // no velocity components in HIGH_LATENCY2: its heading and ground speed
                let (h, gs) = (f64::from(m.heading) * 2.0, f64::from(m.groundspeed) / 5.0);
                let r = h.to_radians();
                self.vel_en = Some([gs * r.sin(), gs * r.cos()]);
                self.airspeed = Some(f64::from(m.airspeed) / 5.0);
                self.mission_seq = Some(m.wp_num);
                self.battery_pct = (m.battery >= 0).then_some(m.battery);
                self.seen.battery = self.battery_pct.map(|_| wall);
                // no fix type in HIGH_LATENCY2: its GPS failure flag says no fix, its absence
                // counts as a 3D fix (an armed platform on this link alone could otherwise
                // never show a fresh fix)
                if m.failure_flags
                    .contains(apm::HlFailureFlag::HL_FAILURE_FLAG_GPS)
                {
                    self.gps_fix = 0;
                    self.satellites = 0;
                } else {
                    self.gps_fix = 3;
                }
                self.gps_fix_hl2 = true;
                self.seen.gps = Some(wall);
                self.hl_failure = Some(m.failure_flags);
                self.seen.hl2 = Some(wall);
                if m.timestamp > 0 {
                    self.observe_boot(u64::from(m.timestamp));
                }
            }
            MavMessage::PARAM_VALUE(m) => match mav::chars_to_string(&m.param_id).as_str() {
                "Q_ENABLE" => {
                    let vtol = m.param_value > 0.0;
                    self.is_vtol = Some(vtol);
                    if self.kind == Some(Kind::Plane) && vtol {
                        self.kind = Some(Kind::Vtol);
                    }
                }
                "WP_LOITER_RAD" => self.loiter_radius_m = Some(f64::from(m.param_value)),
                "RTL_RADIUS" => self.rtl_radius_m = Some(f64::from(m.param_value)),
                // rules 30: its GCS failsafe's, whoever asked
                name => self.lost_link.report(name, Some(f64::from(m.param_value)), self.boot_epoch),
            },
            MavMessage::PARAM_ERROR(e) if e.error == apm::MavParamError::MAV_PARAM_ERROR_DOES_NOT_EXIST => {
                // rules 30: a failsafe parameter its firmware does not have
                let name = mav::chars_to_string(&e.param_id);
                self.lost_link.report(&name, None, self.boot_epoch);
            }
            MavMessage::NAV_CONTROLLER_OUTPUT(m) => {
                self.nav_bearing = Some(m.nav_bearing);
                self.target_dist = Some(m.wp_dist);
                self.nav_target = self.pos.map(|(lat, lon)| {
                    crate::geo::destination(lat, lon, f64::from(m.target_bearing), f64::from(m.wp_dist))
                });
                self.seen.nav_target = self.nav_target.map(|_| clock::wall());
            }
            MavMessage::SYSTEM_TIME(m) => {
                if m.time_boot_ms > 0 {
                    self.observe_boot(u64::from(m.time_boot_ms));
                }
            }
            MavMessage::ATTITUDE(m) => {
                if m.time_boot_ms > 0 {
                    self.observe_boot(u64::from(m.time_boot_ms));
                }
                self.yaw = Some(f64::from(m.yaw).to_degrees().rem_euclid(360.0));
                self.roll = Some(f64::from(m.roll).to_degrees());
                self.pitch = Some(f64::from(m.pitch).to_degrees());
            }
            MavMessage::HOME_POSITION(m) => {
                self.home = Some((f64::from(m.latitude) / 1e7, f64::from(m.longitude) / 1e7));
                self.home_alt = Some(f64::from(m.altitude) / 1000.0);
                self.seen.home = Some(clock::wall());
            }
            MavMessage::VFR_HUD(m) => {
                self.groundspeed = Some(f64::from(m.groundspeed));
                self.airspeed = Some(f64::from(m.airspeed));
            }
            MavMessage::SYS_STATUS(m) => {
                self.battery_pct = (m.battery_remaining >= 0).then_some(m.battery_remaining);
                // UINT16_MAX: no voltage; -1: no current
                self.battery_v = (m.voltage_battery != u16::MAX && m.voltage_battery > 0).then(|| f64::from(m.voltage_battery) / 1000.0);
                self.battery_a = (m.current_battery >= 0).then(|| f64::from(m.current_battery) / 100.0);
                // a fresh pack clears the battery failsafe's mark
                if self.battery_pct.is_some_and(|p| p > 90) {
                    self.battery_failsafe = None;
                }
                self.seen.battery = self.battery_pct.map(|_| clock::wall());
            }
            MavMessage::SERVO_OUTPUT_RAW(m) => self.payload_pwm = Some(m.servo9_raw),
            MavMessage::NAMED_VALUE_INT(m) if mav::chars_to_string(&m.name) == PASSENGERS_NAME => {
                // a negative count is no count
                let Ok(n) = u32::try_from(m.value) else {
                    return false;
                };
                self.passengers = Some(n);
                self.seen.passengers = Some(clock::wall());
            }
            MavMessage::NAMED_VALUE_FLOAT(m) if mav::chars_to_string(&m.name) == STW_NAME => {
                let v = f64::from(m.value);
                if v.is_finite() && v >= 0.0 {
                    self.stw_mps = Some((v, clock::wall()));
                }
            }
            MavMessage::WATER_DEPTH(m) => {
                let d = f64::from(m.distance);
                self.sounding_m = (m.healthy != 0 && d.is_finite() && d >= 0.0).then(|| (d, clock::wall()));
            }
            MavMessage::GPS_RAW_INT(m) => {
                self.gps_fix = m.fix_type as u8;
                self.gps_fix_hl2 = false;
                self.satellites = m.satellites_visible;
                self.gps_hdop = (m.eph != u16::MAX).then(|| f64::from(m.eph) / 100.0);
                self.gps_h_acc_m = (m.h_acc > 0).then(|| f64::from(m.h_acc) / 1000.0);
                self.seen.gps = Some(clock::wall());
                if self.gps_fix >= 3 && self.fix_since.is_none() {
                    self.fix_since = Some(now);
                }
            }
            MavMessage::EKF_STATUS_REPORT(m) => {
                self.ekf_flags = Some(m.flags);
                self.seen.ekf = Some(clock::wall());
            }
            MavMessage::EXTENDED_SYS_STATE(m) => {
                let s = m.landed_state as u8;
                self.landed_state = (s != 0).then(|| (s, clock::wall()));
            }
            MavMessage::WINCH_STATUS(m) => {
                let flags = m.status.bits();
                self.winch = Some((flags, f64::from(m.line_length)));
                // no line (abandoned, or pulled off): said by its state whether or not its words
                // came through; healthy again once a line is loaded
                if flags & WINCH_ABANDON_LINE != 0 {
                    self.line_lost.get_or_insert_with(|| "Winch: no line".into());
                } else if flags & WINCH_HEALTHY != 0 {
                    self.line_lost = None;
                }
            }
            MavMessage::MISSION_CURRENT(m) => self.mission_seq = Some(m.seq),
            MavMessage::STATUSTEXT(m) => {
                let text = mav::chars_to_string(&m.text);
                // rules 25: a damage report: a new kind of damage is a `damage` event, a repeat
                // only refreshes it
                if let Some((mobility, payload_loss)) = DamageReport::parse(&text) {
                    let now = clock::wall();
                    let (how, at) = (DamageReport::came_down(&text), self.pos);
                    let d = self.damage.get_or_insert(DamageReport { since: now, how, at, ..DamageReport::default() });
                    // rules 28: the autopilot's own words say more than its heartbeat's emergency
                    if d.how.is_none() || (how.is_some() && d.how == Some(EMERGENCY_HOW)) {
                        (d.how, d.at) = (how, d.at.or(at));
                    }
                    let new = (mobility && !d.mobility) || (payload_loss && !d.payload_loss);
                    d.mobility |= mobility;
                    d.payload_loss |= payload_loss;
                    d.last = now;
                    if !new {
                        return true;
                    }
                    let what = d.describe();
                    self.push_event("damage", format!("[severity {}] {text}: reports {what}", m.severity as u8));
                } else {
                    let lower = text.to_ascii_lowercase();
                    // rules 25: the battery monitor's failsafe, in AP_BattMonitor's words
                    let battery = lower.starts_with("battery") && (lower.contains(" is low") || lower.contains(" is critical"));
                    if battery && self.battery_failsafe.is_none() {
                        self.battery_failsafe = Some(clock::wall());
                    }
                    if lower.starts_with("motor failure cleared") || lower.starts_with("arming motors") {
                        self.motor_failed = None;
                    } else if lower.starts_with("motor failure") && self.motor_failed.is_none() {
                        self.motor_failed = Some(clock::wall());
                    }
                    // rules 36: its winch's own words (the stand-in's winch.rs; AP_Winch says less)
                    if let Some(w) = lower.strip_prefix("winch: ") {
                        if w.starts_with("line pulled") || w.starts_with("line abandoned") {
                            self.line_lost = Some(text.clone());
                        } else if w.starts_with("line loaded") {
                            self.line_lost = None;
                        } else if w.starts_with("lowering") {
                            self.winch_fail = None;
                        } else if w.starts_with("line out") || w.starts_with("no line") || w.starts_with("nothing on") || w.starts_with("not in a hover") {
                            self.winch_fail = Some(text.clone());
                        }
                    }
                    let kind = if lower.contains("failsafe") || battery {
                        "failsafe"
                    } else {
                        "statustext"
                    };
                    self.push_event(kind, format!("[severity {}] {text}", m.severity as u8));
                }
                if self.statustext.len() == STATUSTEXT_KEEP {
                    self.statustext.pop_front();
                }
                self.statustext.push_back(StatusText {
                    t: clock::wall(),
                    severity: m.severity as u8,
                    text,
                });
            }
            _ => {}
        }
        true
    }

    /// The payload as the gripper's servo says: neutral is empty (nothing was ever grabbed),
    /// the grab position is a parcel aboard, the release position a parcel let go.
    pub fn payload(&self) -> Option<&'static str> {
        self.payload_pwm.map(|p| match p {
            0..=1300 => "released",
            1700.. => "loaded",
            _ => "empty",
        })
    }

    /// Which report of the vehicle's own navigation filter is the latest: HIGH_LATENCY2
    /// (failure flags) or EKF_STATUS_REPORT. None when it sends neither.
    fn nav_report(&self) -> Option<NavReport> {
        let (hl2, ekf) = (self.seen.hl2, self.seen.ekf);
        match (self.hl_failure, self.ekf_flags) {
            // Option order: a report that arrived beats one that has no time
            (Some(f), Some(_)) if hl2 >= ekf => Some(NavReport::HighLatency(f, hl2)),
            (Some(f), None) => Some(NavReport::HighLatency(f, hl2)),
            (_, Some(f)) => Some(NavReport::Ekf(f, ekf)),
            (None, None) => None,
        }
    }

    /// What the position rests on. The vehicle's own navigation filter is the authority: a
    /// submerged AUV has no GPS fix but navigates on inertial + DVL (relative position only,
    /// EKF_POS_HORIZ_REL; on its acoustic link, HIGH_LATENCY2 with the GPS failure flag).
    pub fn nav_source(&self, now: f64) -> NavSource {
        if self.pos.is_none() {
            return NavSource::None;
        }
        match self.nav_report() {
            Some(NavReport::Ekf(f, _)) => {
                use apm::EkfStatusFlags as E;
                if f.contains(E::EKF_CONST_POS_MODE) {
                    NavSource::None
                } else if f.contains(E::EKF_POS_HORIZ_ABS) {
                    NavSource::Gnss
                } else if f.contains(E::EKF_POS_HORIZ_REL) {
                    NavSource::DeadReckoning
                } else {
                    NavSource::None
                }
            }
            Some(NavReport::HighLatency(f, _)) => {
                use apm::HlFailureFlag as H;
                if f.contains(H::HL_FAILURE_FLAG_ESTIMATOR) {
                    NavSource::None
                } else if f.contains(H::HL_FAILURE_FLAG_GPS) {
                    NavSource::DeadReckoning
                } else {
                    NavSource::Gnss
                }
            }
            None if self.gps_fix < 3 => NavSource::None,
            // no EKF report: the fix arrives seconds before the EKF sets its origin
            None => match self.fix_since {
                Some(since) if now - since > NO_EKF_GRACE_S => NavSource::Gnss,
                _ => NavSource::None,
            },
        }
    }

    /// Ready to navigate: the autopilot's EKF trusts its absolute position (GPS), or its
    /// dead-reckoned one where the vehicle navigates on it: a sub (DVL) and a fixed-wing
    /// (airspeed; ArduPlane flies on without GNSS, so a plane in a jammer can be tasked out
    /// of it, and the readiness rule has a human judge the drifting position). A copter,
    /// rover, boat or blimp without GNSS has no position its autopilot trusts. Tasks wait
    /// until then.
    pub fn has_position(&self, now: f64) -> bool {
        match self.nav_source(now) {
            NavSource::Gnss => true,
            NavSource::DeadReckoning => {
                matches!(self.kind, Some(Kind::Plane | Kind::Vtol))
            }
            NavSource::None => false,
        }
    }

    /// Rules 24: it came down `how` (its damage fact, with the first `how` and where it was then),
    /// a `damage` event the first time (`text`, then what it reports).
    fn came_down(&mut self, how: &'static str, text: String) {
        let now = clock::wall();
        let at = self.pos;
        let d = self.damage.get_or_insert(DamageReport { since: now, ..DamageReport::default() });
        let new = !d.mobility;
        d.mobility = true;
        d.last = now;
        if d.how.is_none() || (how != EMERGENCY_HOW && d.how == Some(EMERGENCY_HOW)) {
            (d.how, d.at) = (Some(how), d.at.or(at));
        }
        let what = d.describe();
        if new {
            self.push_event("damage", format!("{text}: reports {what}"));
        }
    }

    fn push_event(&mut self, kind: &'static str, text: String) {
        if self.events.len() == EVENTS_KEEP {
            self.events.pop_front();
        }
        self.events.push_back(VehicleEvent { kind, text });
    }

    /// A reported time since boot: the boot instant at first; a reboot when it goes back, or
    /// when the boot instant it implies jumps later than the recent reports put it (see
    /// [`BOOT_JUMP_S`]).
    fn observe_boot(&mut self, boot_ms: u64) {
        let wall = clock::wall();
        let mono = clock::mono();
        let boot_s = boot_ms as f64 / 1000.0;
        let booted = wall - boot_s;
        let silent = self.boot_heard_mono.map_or(0.0, |t| (mono - t).max(0.0));
        self.boot_heard_mono = Some(mono);
        // the boot instant each report implies at the vehicle clock's own rate: a constant
        // (plus the link's delay) until it reboots
        let (rate, drift) = boot_rate(&self.boot_samples);
        let implied_at = |m: f64, b: f64| m - b / rate;
        let implied = implied_at(mono, boot_s);
        let baseline = self
            .boot_samples
            .iter()
            .map(|(m, b)| implied_at(*m, *b))
            .fold(f64::INFINITY, f64::min);
        let went_back = self
            .boot_ms
            .is_some_and(|before| boot_ms + REBOOT_SLACK_MS < before);
        let jumped =
            baseline.is_finite() && implied - baseline > BOOT_JUMP_S + drift * silent;
        match self.boot_ms {
            Some(before) if went_back || jumped => {
                self.boot_epoch += 1;
                // the boot instant before: as estimated then, or (a jump) the one the recent
                // reports put it at, by the monotonic clock the jump was measured on
                let booted_before = if went_back {
                    self.booted_wall
                } else {
                    Some(booted - (implied - baseline))
                };
                self.booted_wall = Some(booted);
                self.boot_ms = Some(boot_ms);
                self.boot_samples.clear();
                if self.reboots.len() == EVENTS_KEEP {
                    self.reboots.pop_front();
                }
                self.reboots.push_back(Reboot {
                    boot_ms_before: before,
                    boot_ms,
                    booted_wall: booted,
                    booted_before_wall: booted_before,
                });
            }
            Some(_) => self.boot_ms = Some(boot_ms),
            None => {
                self.boot_ms = Some(boot_ms);
                self.booted_wall = Some(booted);
            }
        }
        if self.boot_samples.back().is_none_or(|(m, _)| mono - m >= 1.0) {
            self.boot_samples.push_back((mono, boot_s));
        }
        while self.boot_samples.len() > 1
            && self
                .boot_samples
                .front()
                .is_some_and(|(m, _)| mono - m > BOOT_RATE_WINDOW_S)
        {
            self.boot_samples.pop_front();
        }
    }

    fn set_mode(&mut self, mav_type: apm::MavType, custom_mode: u32) {
        self.custom_mode = Some(custom_mode);
        let mode = mav::mode_name(mav_type, custom_mode);
        if let Some(prev) = &self.mode
            && *prev != mode
        {
            let text = format!("{prev} -> {mode}");
            self.push_event("mode", text);
            self.mode_since = Some(clock::wall());
        }
        self.mode = Some(mode);
    }

    /// A reported position (and the trail, one point a second at most).
    fn set_position(&mut self, lat: f64, lon: f64, alt_msl: f64, alt_rel: Option<f64>, now: f64) {
        // the jump check: where the previous position, carried along its velocity, puts this one
        let wall = clock::wall();
        self.nav_jump_m = match (self.nav_prev, self.vel_en) {
            (Some(((plat, plon), pt)), vel) if wall > pt => {
                let dt = wall - pt;
                let [ve, vn] = vel.unwrap_or([0.0, 0.0]);
                let (plat2, plon2) = (
                    plat + vn * dt / 111_320.0,
                    plon + ve * dt / (111_320.0 * plat.to_radians().cos().max(0.01)),
                );
                Some(crate::geo::haversine_m(plat2, plon2, lat, lon))
            }
            _ => self.nav_jump_m,
        };
        self.nav_prev = Some(((lat, lon), wall));
        self.pos = Some((lat, lon));
        self.seen.position = Some(clock::wall());
        self.alt_rel = alt_rel.or(self.alt_rel);
        self.alt_msl = Some(alt_msl);
        if self.last_trail.is_none_or(|t| now - t > 1.0) {
            self.last_trail = Some(now);
            if self.trail.len() == TRAIL_KEEP {
                self.trail.pop_front();
            }
            self.trail
                .push_back([round(lon, 6), round(lat, 6), round(alt_msl, 1)]);
            self.trail_count += 1;
        }
    }

    /// Navigation readiness as a fact: the value and when the message it rests on arrived
    /// (the latest navigation filter report when the vehicle sends one, else the GPS report).
    /// None before either.
    pub fn nav_ready_fact(&self, now: f64) -> Option<(bool, f64)> {
        let t = self.nav_report_t()?;
        Some((self.has_position(now), t))
    }

    /// The GPS receiver's fix type as a fact (GPS_RAW_INT, or 0 from HIGH_LATENCY2's GPS
    /// failure flag), stamped when it was reported.
    pub fn gps_fix_fact(&self) -> Option<(u8, f64)> {
        self.seen.gps.map(|t| (self.gps_fix, t))
    }

    /// The circle a fixed wing flies on its own: in LOITER around the point it navigates
    /// to, in RTL around its navigation target (home, or a rally point) once there. The
    /// center is NAV_CONTROLLER_OUTPUT's target, reported in this mode and at most
    /// [`NAV_TARGET_MAX_AGE_S`] ago; the radius WP_LOITER_RAD (RTL: RTL_RADIUS, WP_LOITER_RAD
    /// when 0), no tighter than the airframe turns, plus the tolerance it is flown to. None
    /// when not a fixed wing, in another mode, a radius or the center unknown or old, or not
    /// on its circle yet (still flying to it). The engine trusts it only while the
    /// position is on it, too.
    pub fn loiter_circle(&self) -> Option<LoiterCircle> {
        if !matches!(self.kind, Some(Kind::Plane | Kind::Vtol)) {
            return None;
        }
        let center_t = self.seen.nav_target?;
        let min_turn = self
            .identity
            .as_ref()
            .and_then(|i| i.num("min_turn_radius_m"))
            .unwrap_or(0.0);
        let loiter = self.loiter_radius_m?.abs();
        let center = self.nav_target?;
        let (rtl, radius) = match self.mode.as_deref()? {
            "LOITER" => (false, loiter),
            "RTL" => {
                let r = self.rtl_radius_m?;
                (true, if r == 0.0 { loiter } else { r.abs() })
            }
            _ => return None,
        };
        let radius = radius.max(min_turn);
        if radius <= 0.0 {
            return None;
        }
        let r = radius + (radius * 0.4).max(60.0);
        let (lat, lon) = self.pos?;
        (crate::geo::haversine_m(lat, lon, center.0, center.1) <= r).then_some(LoiterCircle {
            center,
            radius_m: r,
            rtl,
            center_t,
        })
    }

    /// Whether the navigation filter flags its GPS as glitching (EKF_STATUS_REPORT's
    /// EKF_GPS_GLITCHING; on HIGH_LATENCY2, its GPS failure flag), stamped with that report.
    /// ArduPilot keeps its absolute-position flag for seconds after GPS loss and while it
    /// glitches, so this is the flag to read for a jammed or spoofed fix.
    pub fn gps_glitch_fact(&self) -> Option<(bool, f64)> {
        match self.nav_report()? {
            NavReport::Ekf(f, t) => t.map(|t| (f.contains(apm::EkfStatusFlags::EKF_GPS_GLITCHING), t)),
            NavReport::HighLatency(f, t) => {
                t.map(|t| (f.contains(apm::HlFailureFlag::HL_FAILURE_FLAG_GPS), t))
            }
        }
    }

    /// The navigation source as a fact, stamped like [`Self::nav_ready_fact`].
    pub fn nav_source_fact(&self, now: f64) -> Option<(NavSource, f64)> {
        let t = self.nav_report_t()?;
        Some((self.nav_source(now), t))
    }

    fn nav_report_t(&self) -> Option<f64> {
        match self.nav_report() {
            Some(NavReport::Ekf(_, t) | NavReport::HighLatency(_, t)) => t,
            None => self.seen.gps,
        }
    }

    /// The circle a fixed wing flies around home in RTL, m: RTL_RADIUS (its magnitude; the
    /// sign is only the direction), or WP_LOITER_RAD when that is 0, as ArduPlane does; never
    /// tighter than the airframe's minimum turn radius from the catalog (the L1 controller
    /// widens a loiter it can't fly). The catalog figure alone until the parameters are read.
    pub fn rtl_loiter_radius_m(&self) -> Option<f64> {
        let min_turn = self
            .identity
            .as_ref()
            .and_then(|i| i.num("min_turn_radius_m"))
            .filter(|r| *r > 0.0);
        let param = match (self.rtl_radius_m, self.loiter_radius_m) {
            (Some(r), _) if r != 0.0 => Some(r.abs()),
            (_, Some(l)) => Some(l.abs()),
            _ => None,
        };
        match (param, min_turn) {
            (Some(p), Some(m)) => Some(p.max(m)),
            (p, m) => p.or(m),
        }
    }

    /// Rules 28 ([`fleetmesh_decide::LANDED_STATE_SINCE`]): what its own land detector said within
    /// [`LANDED_STATE_FRESH_S`] of `wall`: on the ground (true), or in the air, taking off or
    /// landing (false); none when it has said nothing lately.
    pub fn reports_on_ground(&self, wall: f64) -> Option<bool> {
        let (s, at) = self.landed_state?;
        (wall - at <= LANDED_STATE_FRESH_S).then_some(s == 1)
    }

    /// Whether it is down: with `own_state` (rules 28's `LANDED_STATE_SINCE` for landings away,
    /// rules 30's `TOUCHDOWN_SINCE` for a landing the bridge orders) its own land detector's word
    /// where it has a fresh one ([`Self::reports_on_ground`]: down only when it says ON_GROUND),
    /// else at or under the airborne mark.
    pub fn down(&self, own_state: bool, wall: f64) -> bool {
        match own_state.then(|| self.reports_on_ground(wall)).flatten() {
            Some(on_ground) => on_ground,
            None => !self.airborne(),
        }
    }

    pub fn airborne(&self) -> bool {
        if self.own_airborne
            && self.kind.and_then(Kind::airborne_alt).is_some()
            && let Some(on_ground) = self.reports_on_ground(clock::wall())
        {
            return !on_ground;
        }
        match (self.kind.and_then(Kind::airborne_alt), self.alt_rel) {
            (Some(min), Some(alt)) => alt > min,
            _ => false,
        }
    }

    pub fn distance_to(&self, lat: f64, lon: f64) -> Option<f64> {
        self.pos
            .map(|(la, lo)| crate::geo::haversine_m(la, lo, lat, lon))
    }

    pub fn last_statustext(&self) -> Option<&str> {
        self.statustext.back().map(|s| s.text.as_str())
    }

    pub fn snapshot(&self, uid: Uid, sysid: u8, link: LinkSnapshot, now: f64) -> VehicleSnapshot {
        let r = |x: Option<f64>, n| x.map(|v| round(v, n));
        VehicleSnapshot {
            uid,
            sysid,
            identity: self.identity.clone(),
            kind: self.kind,
            mode: self.mode.clone(),
            armed: self.armed,
            position: self.pos.map(|(lat, lon)| [round(lon, 6), round(lat, 6)]),
            alt_rel: r(self.alt_rel, 1),
            alt_msl: r(self.alt_msl, 1),
            roll: r(self.roll, 0),
            pitch: r(self.pitch, 0),
            heading: r(self.heading, 0),
            yaw: r(self.yaw, 0),
            tracking: self.tracking,
            nav_bearing: self.nav_bearing,
            nav_ready: self.has_position(now),
            nav_source: self.nav_source(now),
            groundspeed: r(self.groundspeed, 1),
            airspeed: r(self.airspeed, 1),
            battery_pct: self.battery_pct,
            payload: self.payload(),
            passengers: self.passengers,
            gps_fix: self.gps_fix,
            satellites: self.satellites,
            mission_seq: self.mission_seq,
            home: self.home.map(|(lat, lon)| [round(lon, 6), round(lat, 6)]),
            link,
            statustext: self
                .statustext
                .iter()
                .rev()
                .take(3)
                .rev()
                .cloned()
                .collect(),
            estimate: None,
        }
    }
}

/// One vehicle in the world model. Its link's receive task is the only writer; readers
/// (the push loop, the API, the task layer, later the rules layer) take the lock briefly
/// to copy what they need. There is no global lock on the packet path.
pub struct VehicleCell {
    pub uid: Uid,
    pub sysid: u8,
    pub tx: Arc<dyn Transmit>,
    stats: Arc<Mutex<LinkStats>>,
    state: Mutex<Vehicle>,
    /// every message from the vehicle, for the task layer waiting on ACKs and mission requests
    events: broadcast::Sender<Arc<MavMessage>>,
}

impl VehicleCell {
    pub fn new(
        uid: Uid,
        sysid: u8,
        tx: Arc<dyn Transmit>,
        stats: Arc<Mutex<LinkStats>>,
        identity: Option<Arc<Identity>>,
    ) -> VehicleCell {
        let state = Vehicle {
            identity,
            ..Vehicle::default()
        };
        VehicleCell {
            uid,
            sysid,
            tx,
            stats,
            state: Mutex::new(state),
            events: broadcast::channel(256).0,
        }
    }

    fn lock(&self) -> MutexGuard<'_, Vehicle> {
        self.state.lock().unwrap_or_else(|e| e.into_inner())
    }

    pub fn read<R>(&self, f: impl FnOnce(&Vehicle) -> R) -> R {
        f(&self.lock())
    }

    pub fn write<R>(&self, f: impl FnOnce(&mut Vehicle) -> R) -> R {
        f(&mut self.lock())
    }

    /// A message from this vehicle (any component). `raw` is the frame as received.
    pub fn handle(&self, msg: &MavMessage, raw: &[u8], now: f64) {
        if let MavMessage::TIMESYNC(m) = msg
            && m.tc1 != 0
        {
            self.stats
                .lock()
                .unwrap_or_else(|e| e.into_inner())
                .pong(m.ts1, now);
        }
        let notify = self.write(|v| {
            v.heard_mono = Some(now);
            v.apply(msg, raw, now)
        });
        if notify && self.events.receiver_count() > 0 {
            let _ = self.events.send(Arc::new(msg.clone()));
        }
    }

    /// Test hook: feed a message to the link statistics (the receive loop does this).
    #[cfg(test)]
    pub(crate) fn link_on_message(&self, msg: &MavMessage) {
        self.stats
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .on_message(msg, clock::mono());
    }

    pub fn subscribe(&self) -> broadcast::Receiver<Arc<MavMessage>> {
        self.events.subscribe()
    }

    pub fn send(&self, msg: &MavMessage) {
        self.tx.send(msg);
    }

    pub fn link_snapshot(&self, now: f64) -> LinkSnapshot {
        self.stats
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .snapshot(now)
    }

    /// The link emulator's view of this vehicle's link (`crate::emu`): the brief for the
    /// fleet row and the figures for timing and the telemetry plan.
    pub fn set_emu(
        &self,
        brief: Option<crate::emu::EmuBrief>,
        figures: Option<crate::link::EmuLink>,
    ) {
        let mut stats = self.stats.lock().unwrap_or_else(|e| e.into_inner());
        stats.emu = brief;
        stats.emu_link = figures;
    }

    /// How long the task layer waits for this vehicle's answers (`crate::link::LinkTiming`).
    pub fn link_timing(&self) -> crate::link::LinkTiming {
        self.stats
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .timing()
    }

    /// Test hook: the link's measured round trip, as TIMESYNC would set it.
    #[cfg(test)]
    pub(crate) fn set_link_rtt(&self, rtt_s: f64, var_s: f64) {
        let mut stats = self.stats.lock().unwrap_or_else(|e| e.into_inner());
        stats.srtt_s = Some(rtt_s);
        stats.rttvar_s = var_s;
    }

    pub fn link_counters(&self) -> LinkCounters {
        self.stats
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .counters()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn gpi(lat: f64, lon: f64, alt: f64, rel: f64) -> MavMessage {
        MavMessage::GLOBAL_POSITION_INT(apm::GLOBAL_POSITION_INT_DATA {
            lat: (lat * 1e7) as i32,
            lon: (lon * 1e7) as i32,
            alt: (alt * 1000.0) as i32,
            relative_alt: (rel * 1000.0) as i32,
            hdg: 9000,
            ..Default::default()
        })
    }

    /// Rules 30: every report of a GCS failsafe parameter is kept, whoever asked, with its boot:
    /// a value, or that the vehicle has no such parameter; other parameters are not.
    #[test]
    fn failsafe_parameters_are_kept_as_reported() {
        let value = |name: &str, v: f32| {
            MavMessage::PARAM_VALUE(apm::PARAM_VALUE_DATA {
                param_id: mav::char_array(name),
                param_value: v,
                ..Default::default()
            })
        };
        let mut v = Vehicle::default();
        v.apply(&value("FS_LONG_TIMEOUT", 60.0), &[], 0.0);
        v.apply(&value("WP_LOITER_RAD", 150.0), &[], 0.0);
        v.boot_epoch = 2;
        v.apply(
            &MavMessage::PARAM_ERROR(apm::PARAM_ERROR_DATA {
                param_id: mav::char_array("Q_OPTIONS"),
                error: apm::MavParamError::MAV_PARAM_ERROR_DOES_NOT_EXIST,
                ..Default::default()
            }),
            &[],
            0.0,
        );
        v.apply(
            &MavMessage::PARAM_ERROR(apm::PARAM_ERROR_DATA {
                param_id: mav::char_array("FS_LONG_ACTN"),
                error: apm::MavParamError::MAV_PARAM_ERROR_PERMISSION_DENIED,
                ..Default::default()
            }),
            &[],
            0.0,
        );
        let r = &v.lost_link.reported;
        assert_eq!(r.keys().copied().collect::<Vec<_>>(), ["FS_LONG_TIMEOUT", "Q_OPTIONS"]);
        assert_eq!((r["FS_LONG_TIMEOUT"].value, r["FS_LONG_TIMEOUT"].epoch), (Some(60.0), 0));
        assert_eq!((r["Q_OPTIONS"].value, r["Q_OPTIONS"].epoch), (None, 2));
        assert_eq!(v.loiter_radius_m, Some(150.0));
    }

    /// Rules 25: a vehicle's own damage report (a stand-in's STATUSTEXT) becomes its damage fact
    /// and one `damage` event per new kind of damage; a repeat only refreshes it, and an ordinary
    /// text is an ordinary event.
    #[test]
    fn a_damage_report_is_a_fact_and_an_event_once() {
        let text = |s: &str| {
            MavMessage::STATUSTEXT(apm::STATUSTEXT_DATA {
                severity: apm::MavSeverity::MAV_SEVERITY_CRITICAL,
                text: mav::char_array(s),
                ..Default::default()
            })
        };
        let mut v = Vehicle::default();
        v.apply(&text("DAMAGE mobility: propulsion lost"), &[], 0.0);
        v.apply(&text("DAMAGE mobility: propulsion lost"), &[], 30.0);
        let d = v.damage.expect("reported");
        assert!(d.mobility && !d.payload_loss && d.last >= d.since);
        v.apply(&text("DAMAGE payload_loss: payload out of action"), &[], 31.0);
        v.apply(&text("PreArm: battery low"), &[], 32.0);
        let kinds: Vec<(&str, bool)> = v.events.iter().map(|e| (e.kind, e.text.contains("reports"))).collect();
        assert_eq!(kinds, vec![("damage", true), ("damage", true), ("statustext", false)]);
        assert!(v.events[1].text.ends_with("reports propulsion lost and payload out of action"), "{}", v.events[1].text);
        assert_eq!(DamageReport::parse("DAMAGE destroyed"), None);
    }

    /// Rules 24: ArduPilot's own words that a vehicle came down are its damage fact, and so is an
    /// aircraft whose motors stop well up in the air; a landing's disarm on the ground is not.
    #[test]
    fn coming_down_in_the_autopilots_own_words_is_a_damage_fact() {
        let text = |s: &str| {
            MavMessage::STATUSTEXT(apm::STATUSTEXT_DATA { severity: apm::MavSeverity::MAV_SEVERITY_EMERGENCY, text: mav::char_array(s), ..Default::default() })
        };
        for (t, how) in [("Potential Thrust Loss (1)", "thrust"), ("Parachute: Released", "parachute"), ("Crash: Disarming", "crash")] {
            let mut v = Vehicle::default();
            v.apply(&text(t), &[], 0.0);
            let d = v.damage.expect(t);
            assert!(d.mobility && d.how.is_some_and(|h| h.contains(how)), "{t}: {d:?}");
        }
        let mut v = Vehicle::default();
        v.apply(&text("Disarming motors"), &[], 0.0);
        assert!(v.damage.is_none(), "a landing's words are not");
    }

    /// Rules 28: found disarmed after a link gap, an aircraft came down only if its altitude after
    /// the gap says it is still up; a heartbeat's emergency is a vehicle down of its own. Under
    /// rules 27 the altitude from before the gap was read.
    #[test]
    fn a_disarm_across_a_link_gap_is_read_from_the_altitude_after_it_and_an_emergency_is_a_down() {
        let hb = |armed: bool, status: apm::MavState| {
            MavMessage::HEARTBEAT(apm::HEARTBEAT_DATA {
                mavtype: apm::MavType::MAV_TYPE_QUADROTOR,
                autopilot: apm::MavAutopilot::MAV_AUTOPILOT_ARDUPILOTMEGA,
                base_mode: if armed { apm::MavModeFlag::MAV_MODE_FLAG_SAFETY_ARMED } else { apm::MavModeFlag::empty() },
                system_status: status,
                ..Default::default()
            })
        };
        let up = |gap_aware: bool| {
            let mut v = Vehicle { gap_aware, ..Vehicle::default() };
            v.apply(&hb(true, apm::MavState::MAV_STATE_ACTIVE), &[], 0.0);
            v.apply(&gpi(37.8, -122.4, 40.0, 30.0), &[], 0.0);
            // the link drops: its last position is from well before the heartbeat that says disarmed
            v.seen.position = v.seen.position.map(|t| t - 2.0 * DISARM_FRESH_S);
            v.apply(&hb(false, apm::MavState::MAV_STATE_STANDBY), &[], 0.0);
            v
        };
        let mut landed = up(true);
        assert!(landed.damage.is_none(), "not read from an altitude before the gap");
        landed.apply(&gpi(37.8, -122.4, 10.2, 0.2), &[], 0.0);
        assert!(landed.damage.is_none(), "on the ground after the gap: it landed");
        let mut fell = up(true);
        fell.apply(&gpi(37.8, -122.4, 40.0, 28.0), &[], 0.0);
        assert_eq!(fell.damage.and_then(|d| d.how), Some(DISARMED_ALOFT_HOW), "still up and disarmed: it came down");
        assert_eq!(up(false).damage.and_then(|d| d.how), Some(DISARMED_ALOFT_HOW), "rules 27 read the old altitude");
        let mut crashed = Vehicle { gap_aware: true, ..Vehicle::default() };
        crashed.apply(&hb(false, apm::MavState::MAV_STATE_EMERGENCY), &[], 0.0);
        assert_eq!(crashed.damage.and_then(|d| d.how), Some(EMERGENCY_HOW));
        let words = MavMessage::STATUSTEXT(apm::STATUSTEXT_DATA { severity: apm::MavSeverity::MAV_SEVERITY_EMERGENCY, text: mav::char_array("Potential Thrust Loss (1)"), ..Default::default() });
        crashed.apply(&words, &[], 0.0);
        assert!(crashed.damage.and_then(|d| d.how).is_some_and(|h| h.contains("thrust")), "its own words say more");
        let mut old = Vehicle::default();
        old.apply(&hb(false, apm::MavState::MAV_STATE_EMERGENCY), &[], 0.0);
        assert!(old.damage.is_none() && old.emergency_since.is_some(), "rules 27: noted, not a down");
    }

    #[test]
    fn trail_one_point_a_second_capped() {
        let mut v = Vehicle::default();
        for i in 0..400 {
            v.apply(&gpi(37.8, -122.4, 10.0, 5.0), &[], f64::from(i) * 0.5);
        }
        assert_eq!(v.trail_count, 134); // a point when more than 1 s has passed: every 1.5 s
        assert_eq!(v.trail.len(), TRAIL_KEEP);
        assert_eq!(v.home, Some((37.8, -122.4)));
        assert_eq!(v.heading, Some(90.0));
    }

    #[test]
    fn readiness_trusts_ekf() {
        let mut v = Vehicle {
            kind: Some(Kind::Copter),
            ..Vehicle::default()
        };
        v.apply(&gpi(37.8, -122.4, -5.0, -5.0), &[], 0.0);
        assert!(!v.has_position(0.0));
        // no GPS fix at all, but the EKF has an absolute position: ready
        v.ekf_flags = Some(apm::EkfStatusFlags::EKF_POS_HORIZ_ABS);
        assert!(v.has_position(0.0));
        v.ekf_flags =
            Some(apm::EkfStatusFlags::EKF_POS_HORIZ_ABS | apm::EkfStatusFlags::EKF_CONST_POS_MODE);
        assert!(!v.has_position(0.0));
        // no EKF report: a grace period after the fix
        let mut w = Vehicle {
            kind: Some(Kind::Boat),
            ..Vehicle::default()
        };
        w.apply(&gpi(37.8, -122.4, 0.0, 0.0), &[], 0.0);
        let fix = MavMessage::GPS_RAW_INT(apm::GPS_RAW_INT_DATA {
            fix_type: apm::GpsFixType::GPS_FIX_TYPE_3D_FIX,
            ..Default::default()
        });
        w.apply(&fix, &[], 1.0);
        assert!(!w.has_position(10.0));
        assert!(w.has_position(16.5));
    }

    fn ekf(flags: apm::EkfStatusFlags) -> MavMessage {
        MavMessage::EKF_STATUS_REPORT(apm::EKF_STATUS_REPORT_DATA {
            flags,
            ..Default::default()
        })
    }

    #[test]
    fn dead_reckoning_is_ready_for_subs_and_fixed_wing() {
        use apm::EkfStatusFlags as E;
        for (kind, ready) in [
            (Kind::Plane, true),
            (Kind::Vtol, true),
            (Kind::Boat, false),
            (Kind::Copter, false),
            (Kind::Ugv, false),
            (Kind::Blimp, false),
        ] {
            let mut v = Vehicle {
                kind: Some(kind),
                ..Vehicle::default()
            };
            v.apply(&gpi(37.8, -122.4, -5.0, -5.0), &[], 0.0);
            v.apply(&ekf(E::EKF_POS_HORIZ_REL | E::EKF_ATTITUDE), &[], 0.0);
            assert_eq!(v.nav_source(0.0), NavSource::DeadReckoning, "{kind:?}");
            assert_eq!(v.has_position(0.0), ready, "{kind:?}");
            v.apply(&ekf(E::EKF_POS_HORIZ_REL | E::EKF_POS_HORIZ_ABS), &[], 0.0);
            assert_eq!(v.nav_source(0.0), NavSource::Gnss);
            assert!(v.has_position(0.0));
        }
    }

    #[test]
    fn high_latency2_without_its_gps_failure_flag_is_a_fresh_3d_fix() {
        let mut v = Vehicle {
            kind: Some(Kind::Boat),
            mav_type: Some(apm::MavType::MAV_TYPE_SURFACE_BOAT),
            ..Vehicle::default()
        };
        let hl2 = |failure_flags| {
            MavMessage::HIGH_LATENCY2(apm::HIGH_LATENCY2_DATA {
                latitude: 378_010_000,
                longitude: -1_224_020_000,
                custom_mode: 10, // AUTO
                failure_flags,
                mavtype: apm::MavType::MAV_TYPE_SURFACE_BOAT,
                ..Default::default()
            })
        };
        // no fix type in HIGH_LATENCY2: without the failure flag, a 3D fix, said so
        v.apply(&hl2(apm::HlFailureFlag::empty()), &[], 0.0);
        assert_eq!(v.gps_fix_fact().map(|f| f.0), Some(3));
        assert!(v.gps_fix_hl2);
        // with it, no fix
        v.apply(&hl2(apm::HlFailureFlag::HL_FAILURE_FLAG_GPS), &[], 5.0);
        assert_eq!(v.gps_fix_fact().map(|f| f.0), Some(0));
        // the receiver's own report takes over
        let fix = MavMessage::GPS_RAW_INT(apm::GPS_RAW_INT_DATA {
            fix_type: apm::GpsFixType::GPS_FIX_TYPE_3D_FIX,
            satellites_visible: 9,
            ..Default::default()
        });
        v.apply(&fix, &[], 6.0);
        assert!(!v.gps_fix_hl2);
        assert_eq!(v.gps_fix_fact().map(|f| f.0), Some(3));
    }


    #[test]
    fn rtl_circle_from_params_then_catalog() {
        let ident = |r: f64| {
            let m = serde_json::json!({"min_turn_radius_m": r});
            Some(Arc::new(Identity::from_manifest(
                m.as_object().expect("object"),
            )))
        };
        let mut v = Vehicle {
            kind: Some(Kind::Plane),
            identity: ident(3_000.0),
            ..Vehicle::default()
        };
        assert_eq!(v.rtl_loiter_radius_m(), Some(3_000.0)); // parameters not read yet
        v.apply(&param("RTL_RADIUS", 0.0), &[], 0.0);
        assert_eq!(v.rtl_loiter_radius_m(), Some(3_000.0)); // 0: waits for WP_LOITER_RAD
        v.apply(&param("WP_LOITER_RAD", 3_500.0), &[], 0.0);
        assert_eq!(v.rtl_loiter_radius_m(), Some(3_500.0));
        v.apply(&param("RTL_RADIUS", -9_000.0), &[], 0.0); // negative: counter-clockwise
        assert_eq!(v.rtl_loiter_radius_m(), Some(9_000.0));
        // never tighter than the airframe can turn
        v.identity = ident(12_000.0);
        assert_eq!(v.rtl_loiter_radius_m(), Some(12_000.0));
        // a SITL plane: no catalog turn figure, plane.parm's 150 m
        let mut w = Vehicle {
            kind: Some(Kind::Plane),
            ..Vehicle::default()
        };
        assert_eq!(w.rtl_loiter_radius_m(), None);
        w.apply(&param("RTL_RADIUS", 0.0), &[], 0.0);
        w.apply(&param("WP_LOITER_RAD", 150.0), &[], 0.0);
        assert_eq!(w.rtl_loiter_radius_m(), Some(150.0));
    }

    fn param(id: &str, value: f32) -> MavMessage {
        MavMessage::PARAM_VALUE(apm::PARAM_VALUE_DATA {
            param_value: value,
            param_id: mav::char_array(id),
            ..Default::default()
        })
    }
}
