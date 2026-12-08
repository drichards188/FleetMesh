//! One stand-in: autopilot state, its behavior, its link, and the task that runs it.

use std::sync::Arc;
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{Duration, Instant};

use mavlink::MessageData;
use mavlink::dialects::ardupilotmega::{HOME_POSITION_DATA, MavMessage, MavSeverity, MavType};
use tokio::net::UdpSocket;
use tokio::time::MissedTickBehavior;

use crate::battery::{self, Battery};
use crate::behavior::{self, Behavior, Firmware, Tick};
use crate::conditions::{Sample, Slot};
use crate::config::VehicleConfig;
use crate::failsafe::Failsafes;
use crate::geo::{Gauss, M_PER_DEG, wrap180};
use serde_json::json;
use crate::gnss::{self, Reception};
use crate::kinematics::{Out, State};
use crate::link::{self, Inbound, Link};
use crate::mission::{Mission, NavCfg};
use crate::nav::{Aid, Nav};
use crate::params::Params;
use crate::telemetry::Streams;
use crate::{messages, telemetry};

pub const PHYSICS_HZ: u32 = 10;
/// Home follows a disarmed plane or rover that has moved this far, at most this often.
const HOME_FOLLOW_M: f64 = 2.0;
const HOME_FOLLOW_S: f64 = 5.0;

/// A moored boat (`VehicleConfig::moored`) that disarms this close to its berth, m, is tied up
/// there again: the current no longer carries it off.
const MOOR_AGAIN_M: f64 = 15.0;

/// A failsafe's landing farther than this from home, m, is a forced landing off site (a hub's
/// pads are within it).
pub const OFFSITE_M: f64 = 50.0;

/// A vehicle on its way down not by its plan, for its record once it is on the ground.
#[derive(Debug, Clone)]
struct Down {
    /// The type its record carries (what brought it down: `motor_loss`, `battery_gap`, ...).
    kind: String,
    id: String,
    cause: Option<String>,
    source: &'static str,
    /// `under_parachute`, `fell` (no canopy: a crash), `power_loss` (a pack run out in the air:
    /// it falls), `forced_landing` (a failsafe's LAND away from home).
    how: &'static str,
    /// The failsafe that landed it.
    by: Option<&'static str>,
    struck_s: f64,
    struck_at: (f64, f64),
    from_agl_m: f64,
    parachute: bool,
    parcel: bool,
}

pub struct Vehicle {
    pub cfg: VehicleConfig,
    pub behavior: Box<dyn Behavior>,
    pub firmware: Firmware,
    /// the autopilot's own estimate (see nav.rs for the truth)
    pub st: State,
    pub mission: Mission,
    pub params: Params,
    pub streams: Streams,
    pub nav: Nav,
    pub battery: Battery,
    pub fs: Failsafes,
    pub link: Link,
    pub started: Instant,
    pub tick: u64,
    /// Ticks of an engine stall the physics skipped ([`skip_to`]): the time since boot still
    /// counts them, as an autopilot's clock runs whatever its GCS's host does. Without them a
    /// vehicle's time since boot fell behind the bridge's clock by every stall, and past 30 s
    /// the bridge took it for a reboot (`BOOT_JUMP_S`) and ended its order.
    pub skipped_ticks: u64,
    pub water: Option<Arc<Slot>>,
    /// GNSS geometry, jammers and spoofers (None: open sky, `Sky::LEGACY`)
    pub gnss: Option<Arc<gnss::Env>>,
    /// what the GPS receiver sees this tick (GPS_RAW_INT)
    pub rx: Reception,
    /// rad/s over the last tick (ATTITUDE)
    pub yaw_rate: f64,
    /// came down without power
    pub crashed: bool,
    /// What every pack of the lot it carries truly holds of its rating, where a placed fault made
    /// the lot weak (`pack_batch`): a swap fits another pack of the same lot (2026-12-06; until
    /// then a swap made the weakness vanish)
    pub lot_health: Option<f64>,
    /// Rules 29: its pack on a charger where it stands (the bridge's word, MAV_CMD_USER_2): the
    /// seconds a flat pack takes to charge full; None: not charging
    pub charging_s: Option<f64>,
    /// The disruptions that live in it (hazard.rs): its draws from the scenario's seed, the faults
    /// placed on it, the obstacles it can strike; None: nothing can.
    pub hazards: Option<Box<crate::hazard::VehicleHazards>>,
    /// On its way down not by its own plan (a strike, a pack run out): what its record will say
    /// once it is on the ground.
    down_pending: Option<Down>,
    /// A failsafe put it in LAND in the air (`battery_failsafe`, `ekf_failsafe`, `gcs_failsafe`):
    /// where it touches down is a forced landing if that is away from home.
    forced: Option<Down>,
    /// Every time it came down not by its own plan, by value (truth): kind, cause, time, place,
    /// height, parachute, parcel aboard.
    pub came_down: Vec<serde_json::Value>,
    /// Its own disruption records (a coming down), beside its hazards'.
    records: Vec<serde_json::Value>,
    /// Where it truly stands while disarmed on the ground (an aircraft, a car): nothing moves it.
    ground_pin: Option<(f64, f64)>,
    /// A failsafe landed it intact away from home: since when (its own second), and the record
    /// of it, until it flies on or a crew brings it back ([`Vehicle::recover`]).
    landed_away: Option<(f64, serde_json::Value)>,
    /// the payload gripper: None neutral (nothing grabbed yet), Some(true) grabbed (a parcel
    /// aboard), Some(false) released. Reported as the gripper servo's PWM (SERVO_OUTPUT_RAW).
    pub gripper: Option<bool>,
    /// Its delivery winch (winch.rs), for a platform with a line (`tether_m`).
    pub winch: Option<crate::winch::Winch>,
    /// still tied up where it spawned (`VehicleConfig::moored`) until it first arms
    pub moored: bool,
    /// when the next acoustic status is due (sim seconds)
    pub acoustic_next: f64,
    /// MISSION_CURRENT last sent, so events don't repeat it
    announced_seq: Option<u16>,
    /// warned once that the GCS used MISSION_REQUEST (ArduPilot does the same)
    pub(crate) mission_request_warned: bool,
    pub(crate) mission_item_warned: bool,
    /// next PARAM_VALUE of a PARAM_REQUEST_LIST stream
    pub(crate) param_stream: Option<usize>,
    /// sim time home last followed the disarmed vehicle (`follow_home`)
    home_followed: f64,
    rng: Gauss,
    out: Vec<Out>,
}

impl Vehicle {
    /// A vehicle whose random draws (its navigation errors, sensor noise) differ every run:
    /// seeded from the wall clock.
    pub fn new(
        cfg: VehicleConfig,
        sock: UdpSocket,
        water: Option<Arc<Slot>>,
    ) -> Result<Vehicle, String> {
        Vehicle::seeded(cfg, sock, water, wall_nanos())
    }

    /// [`Vehicle::new`] drawing from `seed` (with its uid): the same draws every run, so a test
    /// of what the errors do does not depend on when it ran (bd murmur-ek3).
    pub fn seeded(
        cfg: VehicleConfig,
        sock: UdpSocket,
        water: Option<Arc<Slot>>,
        seed: u64,
    ) -> Result<Vehicle, String> {
        let behavior = behavior::create(&cfg.spec.behavior)
            .ok_or_else(|| format!("{}: unknown behavior {:?}", cfg.callsign, cfg.spec.behavior))?;
        let mut behavior = behavior;
        let [lat, lon, alt, hdg] = cfg.home;
        let passive = if behavior.mode_number("MANUAL").is_some() {
            "MANUAL"
        } else {
            behavior.hold_mode()
        };
        let mut st = State {
            lat,
            lon,
            alt,
            heading: hdg,
            speed: 0.0,
            vz: 0.0,
            ve: 0.0,
            vn: 0.0,
            home: (lat, lon, alt),
            armed: false,
            mode: passive,
            hold_point: (lat, lon),
            aground: false,
            motor_out: false,
            ground_m: None,
            winch_busy: false,
            demand: 0.0,
        };
        match cfg.start_at {
            // a starting task (decision rules 29): on its station, holding there, its home where
            // the unit spawns it
            Some([slat, slon, salt, shdg]) => {
                (st.lat, st.lon, st.alt, st.heading) = (slat, slon, salt, shdg);
                behavior.start_on_station(&cfg.spec, &mut st);
            }
            None => behavior.spawn(&cfg.spec, &mut st),
        }
        // a vehicle that starts in the air (its behavior put its home below it) has its home
        // on the surface there: at the surface's height when the launcher knows it, else 0 m
        if st.home.2 < alt
            && behavior.airborne(&st)
            && let Some(surface) = cfg.surface_m.filter(|s| s.is_finite() && *s < alt)
        {
            st.home.2 = surface;
        }
        let seed = u64::from(cfg.uid()).wrapping_mul(0x1000_0000_01B3) ^ seed;
        let mut rng = Gauss::new(seed);
        let firmware = behavior.firmware();
        let mut params = Params::seed(firmware, &cfg.spec, cfg.sysid());
        params.extend(behavior.extra_params(&cfg.spec));
        for (name, value) in &cfg.params {
            if !params.preset(name, *value) {
                eprintln!(
                    "{}: no parameter {name} in this stand-in, ignored",
                    cfg.callsign
                );
            }
        }
        behavior.tune(&params, &cfg.spec);
        let fix = behavior.gps(&st).0 as u8
            >= mavlink::dialects::ardupilotmega::GpsFixType::GPS_FIX_TYPE_3D_FIX as u8;
        let nav = Nav::new(&mut rng, (st.lat, st.lon, st.alt), Aid::for_firmware(firmware), fix);
        let rx = if fix {
            gnss::receive(gnss::Sky::LEGACY, true, 0.0, true)
        } else {
            Reception::none()
        };
        let link = Link::new(sock, cfg.sysid());
        // a pack part used at the start (the unit's `battery_pct`)
        let mut battery = Battery::default();
        if let Some(pct) = cfg.battery_pct {
            battery.consumed_mah = params.f("BATT_CAPACITY", 0.0) * (1.0 - pct.clamp(0.0, 100.0) / 100.0);
        }
        let mut mission = Mission::default();
        mission.cfg.firmware = firmware;
        // a starting task casts it off: it holds its station armed
        let moored = cfg.moored && cfg.start_at.is_none();
        // a scenario's parcel aboard at the start: the gripper closed on it, as a loaded vehicle's
        let gripper = cfg.parcel_aboard.then_some(true);
        // a platform with a line has a winch (a judgement where the catalog gives no rate: 0.6 m/s)
        let winch = cfg.spec.handling.tether_m.filter(|m| m.is_finite() && *m > 0.0).map(|m| crate::winch::Winch::new(m, cfg.spec.handling.tether_mps.unwrap_or(0.6)));
        Ok(Vehicle {
            cfg,
            behavior,
            firmware,
            st,
            mission,
            params,
            streams: Streams::default(),
            nav,
            battery,
            fs: Failsafes::default(),
            link,
            started: Instant::now(),
            tick: 0,
            skipped_ticks: 0,
            water,
            gnss: None,
            rx,
            yaw_rate: 0.0,
            crashed: false,
            lot_health: None,
            charging_s: None,
            hazards: None,
            down_pending: None,
            forced: None,
            came_down: Vec::new(),
            records: Vec::new(),
            ground_pin: None,
            landed_away: None,
            gripper,
            winch,
            moored,
            acoustic_next: 0.0,
            announced_seq: None,
            mission_request_warned: false,
            mission_item_warned: false,
            param_stream: None,
            home_followed: f64::NEG_INFINITY,
            rng,
            out: Vec::new(),
        })
    }


    pub fn sysid(&self) -> u8 {
        self.cfg.sysid()
    }

    pub fn airborne(&self) -> bool {
        self.behavior.airborne(&self.st)
    }

    /// Seconds since boot on the physics clock.
    pub fn now(&self) -> f64 {
        self.tick as f64 / f64::from(PHYSICS_HZ)
    }

    pub fn time_boot_ms(&self) -> u64 {
        (self.tick + self.skipped_ticks) * 1000 / u64::from(PHYSICS_HZ)
    }

    pub fn capacity_mah(&self) -> f64 {
        self.params.f("BATT_CAPACITY", 0.0)
    }

    pub fn flat(&self) -> bool {
        self.battery.flat(self.capacity_mah())
    }

    /// Where the vehicle really is: its estimate minus the navigation error.
    pub fn truth(&self) -> (f64, f64, f64) {
        let lat = self.st.lat - self.nav.err_n / M_PER_DEG;
        let lon = self.st.lon - self.nav.err_e / (M_PER_DEG * self.st.lat.to_radians().cos());
        (lat, lon, self.st.alt)
    }

    pub fn set_mode(&mut self, name: &'static str) {
        // landing on a failed motor: no other mode until a crew has had it
        if self.st.motor_out && name != "LAND" {
            return;
        }
        if name != self.st.mode {
            self.st.mode = name;
            self.st.hold_point = (self.st.lat, self.st.lon);
            if let Some(armed) = self.behavior.mode_arms(name) {
                self.st.armed = armed;
            }
            if name == "AUTO" {
                let restart = self.params.get("MIS_RESTART") == Some(1.0);
                self.mission.start_or_resume(restart);
                if self.firmware != Firmware::Plane {
                    // Rover / Sub reset to the default speed on entering AUTO
                    self.mission.speed = None;
                }
                if matches!(
                    self.firmware,
                    Firmware::Plane | Firmware::Rover | Firmware::Sub
                ) {
                    // the shared walker's firmwares: the first command starts now
                    let mut out = Vec::new();
                    self.mission.announce_current(&mut out);
                    self.emit(&mut out);
                }
            }
        }
    }

    /// A mode change the autopilot makes itself (failsafe, mission end): only to a mode this
    /// firmware has and the behavior accepts.
    pub fn try_mode(&mut self, name: &'static str) -> bool {
        let Some(name) = self
            .behavior
            .mode_number(name)
            .and_then(|n| self.behavior.mode_name(n))
        else {
            return false;
        };
        if !self.behavior.accepts_mode(name) {
            return false;
        }
        self.set_mode(name);
        true
    }

    pub fn text(&mut self, severity: MavSeverity, s: &str) {
        self.link.send(&messages::statustext(severity, s));
    }

    /// The text ArduPilot sends on arming / disarming (AP_Arming_*::arm / disarm).
    pub fn arm_text(&self, armed: bool) -> &'static str {
        match (self.firmware, armed) {
            (Firmware::Plane | Firmware::Rover, true) => "Throttle armed",
            (Firmware::Plane | Firmware::Rover, false) => "Throttle disarmed",
            (_, true) => "Arming motors",
            (_, false) => "Disarming motors",
        }
    }

    /// Acceptance radius for waypoints, from this firmware's parameter.
    pub fn wp_radius(&self) -> f64 {
        match self.firmware {
            Firmware::Sub | Firmware::Copter => self.params.f("WP_RADIUS_M", 2.0),
            _ => self.params.f("WP_RADIUS", 10.0),
        }
    }

    /// One physics step and the telemetry due on this tick.
    pub fn step(&mut self) {
        let dt = 1.0 / f64::from(PHYSICS_HZ);
        let now = self.now();
        self.watch_landed_away(now);
        let spec = &self.cfg.spec;
        self.mission.cfg = NavCfg {
            firmware: self.firmware,
            now,
            wp_radius: self.wp_radius(),
            min_radius: if self.firmware == Firmware::Plane {
                spec.min_turn_radius_m()
            } else {
                0.0
            },
            max_speed: spec.max_mps.max(spec.cruise_mps),
        };
        let mut sample = if self.behavior.wants_conditions() {
            self.water.as_ref().and_then(|w| w.latest())
        } else {
            None
        };
        // tied up until it first arms: the water still under it, no current to carry it off. One
        // that was moored and comes back to its berth (within MOOR_AGAIN_M of where it spawned)
        // and disarms there is tied up again, as a crew makes a boat fast at its berth
        if self.moored && self.st.armed {
            self.moored = false;
        }
        if !self.moored
            && !self.st.armed
            && self.cfg.moored
            && self.cfg.start_at.is_none()
            && crate::geo::distance_m(self.st.lat, self.st.lon, self.cfg.home[0], self.cfg.home[1]) <= MOOR_AGAIN_M
        {
            self.moored = true;
        }
        if self.moored
            && let Some(s) = sample.as_mut()
        {
            s.current_east = Some(0.0);
            s.current_north = Some(0.0);
        }
        let mode_before = self.st.mode;
        self.check_failsafes(now);
        // a failsafe that put it down where it is: its landing is a forced one
        if self.st.mode != mode_before && self.st.mode == "LAND" && self.airborne() && self.st.armed {
            let by = self.failsafe_cause();
            let mut d = self.down_info("forced_landing", by.to_string(), None, "vehicle", "forced_landing", false, now);
            d.by = Some(by);
            self.forced = Some(d);
        } else if self.st.mode != "LAND" {
            self.forced = None;
        }
        // the disruptions due this step (hazard.rs)
        self.hazard_step(now, dt);

        // a flat battery drives nothing: the behavior sees an unpowered vehicle; nor does one
        // whose propulsion is gone (a motor loss, a false landing, an obstacle struck)
        let flat = self.flat();
        let down = self.hazards.as_ref().is_some_and(|h| h.down);
        if flat && self.aircraft() && self.airborne() && self.down_pending.is_none() && !self.crashed {
            // a pack that runs out in the air: it falls without power
            let gap = self.hazards.as_ref().and_then(|h| h.last_struck(&["battery_gap"]).cloned());
            let (kind, id, cause, source) = match gap {
                Some(s) => ("battery_gap", s.id, s.cause, s.source),
                None if self.battery.health < 1.0 => ("battery_gap", "battery".to_string(), None, "placed"),
                None => ("battery_exhausted", "battery".to_string(), None, "vehicle"),
            };
            self.down_pending = Some(self.down_info(kind, id, cause, source, "power_loss", false, now));
        }
        let unpowered = flat || down;
        let armed = self.st.armed;
        let was_airborne = self.airborne();
        if unpowered {
            self.st.armed = false;
        }
        // under its parachute the canopy holds the fall at CHUTE_MPS (the unpowered fall adds
        // gravity's step to what it is given)
        let chute = crate::hazard::CHUTE_MPS;
        if down && was_airborne && self.hazards.as_ref().is_some_and(|h| h.parachute) && self.st.vz < -chute + 9.8 * dt {
            self.st.vz = -chute + 9.8 * dt;
        }
        let heading = self.st.heading;
        let before = (self.st.lat, self.st.lon);
        let mut out = std::mem::take(&mut self.out);
        self.behavior.step(&mut Tick {
            spec: &self.cfg.spec,
            params: &self.params,
            st: &mut self.st,
            mission: &mut self.mission,
            water: sample.as_ref(),
            rng: &mut self.rng,
            out: &mut out,
            dt,
        });
        if unpowered {
            self.st.armed = armed;
            if was_airborne && !self.airborne() && !self.crashed {
                self.crashed = true;
                self.st.speed = 0.0;
                // still armed as it hits: its crash check disarms it (a copter's crash_check.cpp,
                // ArduPlane's crash detection)
                if self.st.armed {
                    let text = crash_text(self.firmware);
                    self.text(MavSeverity::MAV_SEVERITY_EMERGENCY, text);
                }
                self.st.armed = false;
            }
        }
        if was_airborne && !self.airborne() {
            self.touchdown(now);
        }
        self.yaw_rate = wrap180(self.st.heading - heading).to_radians() / dt;
        self.emit(&mut out);
        if let Some(g) = self.mission.gripper_cmd.take() {
            self.set_gripper(g);
        }
        if let Some(a) = self.mission.winch_cmd.take() {
            self.winch_command(a);
        }
        self.winch_step(dt);
        if let Some(home) = self.mission.new_home.take() {
            self.st.home = home;
            self.streams.once.push(HOME_POSITION_DATA::ID);
        }
        self.follow_home(now);

        let moved = (
            (self.st.lat - before.0) * M_PER_DEG,
            (self.st.lon - before.1) * M_PER_DEG * self.st.lat.to_radians().cos(),
        );
        self.navigate(dt, now, sample.as_ref(), moved, &mut out);
        self.pin_on_ground();
        self.emit(&mut out);
        self.out = out;
        if let Some(w) = &self.water {
            let (lat, lon, _) = self.truth();
            w.report(lat, lon, self.st.depth());
        }
        self.drain_battery(dt);
        if let Some(h) = &self.hazards {
            self.link.muted = h.muted(now);
        }
        crate::commands::upload_tick(self, now);
        crate::commands::param_stream_tick(self);
        telemetry::send(self);
        self.tick += 1;
    }

    /// Disarmed on the ground or the water, ArduPlane and ArduRover keep home at the vehicle
    /// (update_home), so it is where the vehicle arms: a boat that drifts before arming has
    /// its home where it drifted to, with a HOME_POSITION each time home moves (seen in SITL
    /// every few seconds; here at most every `HOME_FOLLOW_S`).
    fn follow_home(&mut self, now: f64) {
        if self.st.armed
            || self.airborne()
            || !matches!(self.firmware, Firmware::Plane | Firmware::Rover)
            || now - self.home_followed < HOME_FOLLOW_S
        {
            return;
        }
        let (lat, lon, alt) = (self.st.lat, self.st.lon, self.st.alt);
        let moved = crate::geo::distance_m(lat, lon, self.st.home.0, self.st.home.1);
        if moved > HOME_FOLLOW_M {
            self.home_followed = now;
            self.st.home = (lat, lon, alt);
            self.streams.once.push(HOME_POSITION_DATA::ID);
        }
    }

    pub(crate) fn emit(&mut self, out: &mut Vec<Out>) {
        for o in out.drain(..) {
            match o {
                Out::Text(sev, s) => self.text(sev, &s),
                Out::MissionCurrent(seq) => {
                    if self.announced_seq != Some(seq) {
                        self.announced_seq = Some(seq);
                        self.link.send(&messages::mission_current(seq));
                    }
                }
                Out::ItemReached(seq) => self.link.send(&messages::mission_item_reached(seq)),
                Out::SetMode(name) => {
                    self.try_mode(name);
                }
            }
        }
    }

    /// The GPS receiver and the EKF: what the vehicle believes (self.st) against the truth.
    fn navigate(
        &mut self,
        dt: f64,
        now: f64,
        sample: Option<&Sample>,
        moved: (f64, f64),
        out: &mut Vec<Out>,
    ) {
        let open_sky = self.behavior.gps(&self.st).0 as u8
            >= mavlink::dialects::ardupilotmega::GpsFixType::GPS_FIX_TYPE_3D_FIX as u8;
        let truth = self.truth();
        let (sky, mut hit) = match &self.gnss {
            Some(env) => (
                env.sky_at(truth.0, truth.1, now)
                    .unwrap_or(gnss::Sky::LEGACY),
                env.interference(&self.cfg, now, truth),
            ),
            None => (gnss::Sky::LEGACY, gnss::Interference::default()),
        };
        // its own receiver's trouble (hazard.rs), on top of the area's
        if let Some(h) = self.hazards.as_mut() {
            let (js, spoof) = h.gnss(now);
            hit.js += js;
            if hit.spoof.is_none() {
                hit.spoof = spoof;
            }
        }
        self.rx = gnss::receive(sky, open_sky, hit.js, self.nav.fix);
        let input = crate::nav::Input {
            dt,
            now,
            signal: self.rx.fix3d(),
            spoof: hit.spoof,
            vel: (self.st.ve, self.st.vn),
            moved,
            depth_m: self.st.depth(),
            water: sample,
            truth,
            airborne: self.airborne(),
        };
        let (dn, de) = self.nav.step(&input, &mut self.rng, out);
        if dn != 0.0 || de != 0.0 {
            self.st.lat += dn / M_PER_DEG;
            self.st.lon += de / (M_PER_DEG * self.st.lat.to_radians().cos());
        }
    }

    /// The payload gripper moves (MAV_CMD_DO_GRIPPER, or a mission's DO_GRIPPER item).
    pub fn set_gripper(&mut self, grab: bool) {
        self.gripper = Some(grab);
        self.text(
            MavSeverity::MAV_SEVERITY_INFO,
            if grab { "Gripper grabbed" } else { "Gripper released" },
        );
    }

    /// MAV_CMD_DO_WINCH, or a mission's DO_WINCH item (winch.rs): whether its winch took it. It
    /// says what it starts or why it does not.
    pub fn winch_command(&mut self, action: u8) -> bool {
        let (airborne, loaded) = (self.airborne(), self.gripper == Some(true));
        let Some(w) = self.winch.as_mut() else { return false };
        let said = w.command(action, airborne, loaded);
        self.st.winch_busy = w.busy();
        match said {
            Ok(text) => {
                self.text(MavSeverity::MAV_SEVERITY_INFO, &text);
                true
            }
            Err(text) => {
                self.text(MavSeverity::MAV_SEVERITY_WARNING, &text);
                false
            }
        }
    }

    /// Its winch's step: the line pays out and reels in; the order leaves the aircraft when the
    /// hook lets go on the ground, or with the line when it is pulled off.
    fn winch_step(&mut self, dt: f64) {
        let agl = self.truth().2 - self.st.ground();
        let Some(w) = self.winch.as_mut() else { return };
        if !w.busy() {
            self.st.winch_busy = false;
            return;
        }
        let s = w.step(dt, agl);
        self.st.winch_busy = w.busy();
        for (sev, text) in s.texts {
            self.text(sev, &text);
        }
        if s.released {
            self.set_gripper(false);
        }
    }

    /// The gripper servo's PWM as ArduPilot's gripper writes it (GRIP_NEUTRAL 1500, GRIP_GRAB 1900,
    /// GRIP_RELEASE 1100): neutral until the first command.
    pub fn gripper_pwm(&self) -> u16 {
        match self.gripper {
            None => 1500,
            Some(true) => 1900,
            Some(false) => 1100,
        }
    }

    /// Rules 29: the bridge's word that the pack is on a charger where it stands (MAV_CMD_USER_2,
    /// `full_s` the seconds a flat pack takes); refused in the air. Taken on the ground while still
    /// armed (the word comes as it lands, before it disarms): it charges once disarmed. Whether it
    /// took it.
    pub fn charge_in_place(&mut self, full_s: f64) -> bool {
        if full_s == 0.0 && self.charging_s.take().is_some() {
            // the charger is switched off (its base lost power)
            return true;
        }
        if self.airborne() || full_s <= 0.0 {
            return false;
        }
        self.charging_s = Some(full_s);
        true
    }

    /// MAV_CMD_BATTERY_RESET: the pack is replaced (a hub's swap): full again, of the health of its
    /// lot (a lot made weak by a placed fault stays weak: the hub fits another pack of it).
    pub fn reset_battery(&mut self) {
        self.battery = Battery::default();
        if let Some(h) = self.lot_health {
            self.battery.health = h.clamp(0.0, 1.0);
        }
    }

    /// Whether it flies (a copter, a plane, an airship): its disruptions act in the air.
    pub fn aircraft(&self) -> bool {
        matches!(self.firmware, Firmware::Copter | Firmware::Plane | Firmware::Blimp)
    }

    /// The disruptions due at vehicle second `now` (hazard.rs), each acted on and recorded.
    fn hazard_step(&mut self, now: f64, dt: f64) {
        let at = self.hazard_status(dt);
        let Some(h) = self.hazards.as_mut() else { return };
        for e in h.tick(now, &at) {
            self.strike(e, now, &at);
        }
    }

    /// Where it stands now, for its hazards and their records.
    fn hazard_status(&self, dt: f64) -> crate::hazard::Status {
        let airborne = self.airborne();
        let in_flight = if self.aircraft() { airborne } else { self.st.armed && !self.moored };
        let (lat, lon, alt) = self.truth();
        crate::hazard::Status { in_flight, airborne, lat, lon, agl_m: alt - self.st.ground(), moved_m: self.st.speed.abs() * dt, dt, away_m: crate::geo::distance_m(lat, lon, self.st.home.0, self.st.home.1) }
    }

    /// Act on one strike as the autopilot would, say what it would say, and record it (a miss and
    /// an end are only recorded).
    fn strike(&mut self, e: crate::hazard::Event, now: f64, at: &crate::hazard::Status) {
        use crate::hazard::{Effect, Event};
        use MavSeverity::{MAV_SEVERITY_EMERGENCY as EMERGENCY, MAV_SEVERITY_INFO as INFO};
        let aircraft = self.aircraft();
        let callsign = self.cfg.callsign.clone();
        let (phase, origin, detail) = match e {
            Event::Miss(o, why) => ("miss", o, json!({ "why": why })),
            Event::End(o) => ("end", o, json!({})),
            Event::Obstacle(o) => {
                // struck: its crash check disarms it, and it falls
                self.struck_down(&o, false, true, now, at);
                ("strike", o, json!({ "struck": true }))
            }
            Event::Effect(e, mut o) => {
                let detail = match e {
                    Effect::MotorLoss { controlled: true, .. } if aircraft && self.airborne() && self.st.armed => {
                        // motors to spare: it says so and lands where it is under power, intact
                        // (a forced landing: a crew fetches it if that is away from home)
                        // (its own words, not ArduPilot's thrust-loss report, which says it fell)
                        self.text(MavSeverity::MAV_SEVERITY_CRITICAL, "Motor failure: landing under control");
                        self.set_mode("LAND");
                        self.st.motor_out = true;
                        let mut d = self.down_info(&o.kind, o.id.clone(), o.cause.clone(), o.source, "forced_landing", false, now);
                        d.by = Some("motor_loss");
                        self.forced = Some(d);
                        json!({ "parachute": false, "controlled": true })
                    }
                    Effect::MotorLoss { parachute, .. } => {
                        let chute = parachute && aircraft;
                        if aircraft {
                            self.text(EMERGENCY, "Potential Thrust Loss (1)");
                        }
                        self.struck_down(&o, chute, false, now, at);
                        json!({ "parachute": chute })
                    }
                    Effect::Upset { parachute } => {
                        // a loss of control: ArduCopter's parachute check releases on it
                        let chute = parachute && aircraft;
                        self.struck_down(&o, chute, false, now, at);
                        json!({ "parachute": chute })
                    }
                    Effect::ObstacleStrike => {
                        self.struck_down(&o, false, true, now, at);
                        json!({ "struck": true })
                    }
                    Effect::FalseLanding => {
                        // the land detector trips in the air: it disarms as on landing
                        if aircraft && self.st.armed {
                            let t = self.arm_text(false);
                            self.text(INFO, t);
                            self.st.armed = false;
                        }
                        if let Some(h) = self.hazards.as_mut() {
                            h.down = true;
                            h.parachute = false;
                        }
                        if aircraft {
                            self.down_pending = Some(self.down_info(&o.kind, o.id.clone(), o.cause.clone(), o.source, "fell", false, now));
                        }
                        json!({})
                    }
                    // each waits in the winch for its next delivery
                    Effect::TetherPull => {
                        if let Some(w) = self.winch.as_mut() {
                            w.pull = true;
                        }
                        json!({ "winch": self.winch.is_some(), "waits_for": "its next delivery" })
                    }
                    Effect::WinchJam => {
                        if let Some(w) = self.winch.as_mut() {
                            w.jam = true;
                        }
                        json!({ "winch": self.winch.is_some(), "waits_for": "its next delivery" })
                    }
                    Effect::BatteryGap { health } => {
                        // placed: the pack fitted holds `health` of its rating (an aged pack); drawn,
                        // the strike falls anywhere in a flight (its time is the clock's, not the
                        // flight's): a cell group failing, what the pack still truly holds drops to
                        // `health` of it. Neither leaves it holding less than it has given; two
                        // placed on one pack (its own and its cell lot's) leave the weaker
                        let hv = o.draw(health);
                        if o.source == "placed" && self.hazards.as_ref().is_some_and(|h| h.of_pack_lot(&o.id)) {
                            self.lot_health = Some(self.lot_health.map_or(hv, |l| l.min(hv)));
                        }
                        let cap = self.capacity_mah();
                        if cap > 0.0 {
                            let used = self.battery.consumed_mah / cap;
                            let held = (self.battery.health - used).max(0.0);
                            self.battery.health =
                                if o.source == "placed" { hv.min(self.battery.health).max(used) } else { used + hv * held }.clamp(0.0, 1.0);
                        }
                        json!({ "health": (hv * 1000.0).round() / 1000.0, "pack_health": (self.battery.health * 1000.0).round() / 1000.0,
                                "gauge_pct": f64::from(self.battery.remaining_pct(cap)) })
                    }
                    Effect::LinkDropout { duration_s } => {
                        let d = o.draw(duration_s);
                        if let Some(h) = self.hazards.as_mut() {
                            h.dropout_until = h.dropout_until.max(now + d);
                            h.lasts(now + d, &o);
                        }
                        json!({ "duration_s": (d * 10.0).round() / 10.0 })
                    }
                    Effect::GnssDegrade { severity, duration_s } => {
                        let d = o.draw(duration_s);
                        if let Some(h) = self.hazards.as_mut() {
                            h.degrade = Some((now + d, severity));
                            h.lasts(now + d, &o);
                        }
                        json!({ "severity": severity, "duration_s": (d * 10.0).round() / 10.0 })
                    }
                    Effect::GnssSpoof { walk_mps, bearing_deg, max_offset_m, duration_s } => {
                        let d = o.draw(duration_s);
                        let b = bearing_deg.unwrap_or_else(|| o.draw([0.0, 360.0]));
                        if let Some(h) = self.hazards.as_mut() {
                            h.spoof = Some((now, now + d, gnss::Spoof { walk_mps, bearing_deg: b, max_offset_m }));
                            h.lasts(now + d, &o);
                        }
                        json!({ "walk_mps": walk_mps, "bearing_deg": (b * 10.0).round() / 10.0, "max_offset_m": max_offset_m,
                                "duration_s": (d * 10.0).round() / 10.0 })
                    }
                };
                ("strike", o, detail)
            }
        };
        if let Some(h) = self.hazards.as_mut() {
            h.record(phase, &origin, now, &callsign, at, detail);
        }
    }

    /// A strike that ends the flight: propulsion or control gone (with the canopy out,
    /// AP_Parachute's release: "Parachute: Released", the motors disarmed; without one it falls
    /// and its crash check disarms it on impact), or its crash check on what it `hit`. The stand-in's flight termination ends in LAND (as AP_AdvancedFailsafe's land
    /// termination does), so a vehicle that came down never reports its mission's mode again.
    fn struck_down(&mut self, o: &crate::hazard::Origin, chute: bool, hit: bool, now: f64, at: &crate::hazard::Status) {
        use MavSeverity::{MAV_SEVERITY_EMERGENCY as EMERGENCY, MAV_SEVERITY_INFO as INFO};
        let aircraft = self.aircraft();
        if aircraft && chute {
            self.text(INFO, "Parachute: Released");
            if self.st.armed {
                let t = self.arm_text(false);
                self.text(INFO, t);
            }
            self.st.armed = false;
        } else if aircraft && hit {
            if self.st.armed {
                let text = crash_text(self.firmware);
                self.text(EMERGENCY, text);
            }
            self.st.armed = false;
        }
        if let Some(h) = self.hazards.as_mut() {
            h.down = true;
            h.parachute = chute;
        }
        if aircraft && at.airborne {
            self.down_pending = Some(self.down_info(&o.kind, o.id.clone(), o.cause.clone(), o.source, if chute { "under_parachute" } else { "fell" }, chute, now));
            self.end_mode();
        }
    }

    /// A down vehicle's mode: LAND where the firmware has it, else its passive mode.
    fn end_mode(&mut self) {
        if !self.try_mode("LAND") {
            let passive = if self.behavior.mode_number("MANUAL").is_some() { "MANUAL" } else { self.behavior.hold_mode() };
            self.try_mode(passive);
        }
    }

    /// What a failsafe that put it in LAND was.
    fn failsafe_cause(&self) -> &'static str {
        if self.battery.level > battery::Level::Ok {
            "battery_failsafe"
        } else if self.fs.ekf {
            "ekf_failsafe"
        } else if self.fs.gcs {
            "gcs_failsafe"
        } else {
            "failsafe"
        }
    }

    #[allow(clippy::too_many_arguments)]
    fn down_info(&self, kind: &str, id: String, cause: Option<String>, source: &'static str, how: &'static str, parachute: bool, now: f64) -> Down {
        let (lat, lon, alt) = self.truth();
        Down {
            kind: kind.to_string(),
            id,
            cause,
            source,
            how,
            by: None,
            struck_s: now,
            struck_at: (lat, lon),
            from_agl_m: alt - self.st.ground(),
            parachute,
            parcel: self.gripper == Some(true),
        }
    }

    /// It is on the ground again: if it came down not by its plan, its record (truth and a
    /// `disruption` of phase `down`), and a mode that is not its mission's.
    fn touchdown(&mut self, now: f64) {
        let (lat, lon, _) = self.truth();
        let offsite = crate::geo::distance_m(lat, lon, self.st.home.0, self.st.home.1);
        let d = match (self.down_pending.take(), self.forced.take()) {
            (Some(d), _) => d,
            (None, Some(mut d)) if offsite > OFFSITE_M && self.aircraft() => {
                // a failsafe's landing away from home: charged to what set the failsafe off
                let effects: &[&str] = match d.by {
                    Some("battery_failsafe") => &["battery_gap"],
                    Some("ekf_failsafe") => &["gnss_degraded", "gnss_spoof"],
                    Some("gcs_failsafe") => &["link_loss"],
                    _ => &[],
                };
                if let Some(s) = self.hazards.as_ref().and_then(|h| h.last_struck(effects)) {
                    (d.kind, d.id, d.cause, d.source) = (s.kind.clone(), s.id.clone(), s.cause.clone(), s.source);
                }
                d
            }
            _ => return,
        };
        let r1 = |x: f64| (x * 10.0).round() / 10.0;
        let mut rec = json!({
            "id": d.id,
            "type": d.kind,
            "source": d.source,
            "where": "vehicle",
            "phase": "down",
            "t_s": r1(now),
            "uid": self.cfg.uid(),
            "callsign": self.cfg.callsign,
            "lat": (lat * 1e6).round() / 1e6,
            "lon": (lon * 1e6).round() / 1e6,
            "agl_m": 0.0,
            "in_flight": false,
            "down": {
                "how": d.how,
                "struck_s": r1(d.struck_s),
                "struck_lat": (d.struck_at.0 * 1e6).round() / 1e6,
                "struck_lon": (d.struck_at.1 * 1e6).round() / 1e6,
                "from_agl_m": r1(d.from_agl_m),
                "parachute": d.parachute,
                "parcel_aboard": d.parcel,
                "offsite_m": offsite.round(),
                "by": d.by,
            },
        });
        if let Some(c) = &d.cause {
            rec["cause"] = json!(c);
        }
        // the truth the measures read beside it (2026-12-06): the weather where and when it was
        // struck (the visibility a fog strike's exposure reads, the gust), and each hazard's strikes
        // expected at its real rate on this vehicle until then
        if let Some(h) = &self.hazards {
            if let Some(w) = h.weather(d.struck_at.0, d.struck_at.1, d.struck_s) {
                rec["down"]["met"] = json!({
                    "visibility_m": w.visibility_m.map(f64::round),
                    "gust_mps": w.gust_mps.map(|g| (g * 10.0).round() / 10.0),
                });
            }
            rec["hazard_exposure"] = crate::hazard::exposure_json(h);
        }
        self.came_down.push(rec.clone());
        if d.how == "forced_landing" {
            // intact where it landed, waiting for the person or a crew
            self.landed_away = Some((now, rec.clone()));
        }
        self.records.push(rec);
        if matches!(self.st.mode, "AUTO" | "GUIDED" | "RTL") && d.how != "forced_landing" {
            self.end_mode();
        }
    }

    /// A failsafe landed it intact away from home: once it flies again (the person sent it on) it
    /// is no longer waiting; else, the catalog's `[recovery] landed_away_s` after it landed, a crew
    /// has it back at home ([`Vehicle::recover`]). Nothing happens without a `[recovery]`.
    fn watch_landed_away(&mut self, now: f64) {
        let Some((since, _)) = &self.landed_away else { return };
        let since = *since;
        if self.st.armed || self.airborne() {
            if self.airborne() {
                self.landed_away = None;
            }
            return;
        }
        if let Some(after) = self.hazards.as_ref().and_then(|h| h.recovery_s())
            && now - since >= after
        {
            self.recover(now);
        }
    }

    /// A crew brought it back from where it landed: it stands at its home, disarmed, on a fresh
    /// pack (of its lot: a lot made weak stays weak, a single weak pack does not), its gripper open (what
    /// it carried is back at the hub with it), its navigation filter at its home; the record
    /// (`phase = "recovered"`) says when and from where. What the C2 sees: a vehicle on the ground
    /// that is suddenly at its hub with a full pack, as after a crew carried it in.
    fn recover(&mut self, now: f64) {
        let Some((since, down)) = self.landed_away.take() else { return };
        let (lat0, lon0, _) = self.truth();
        let [lat, lon, _, hdg] = self.cfg.home;
        let alt = self.st.home.2;
        self.st.lat = lat;
        self.st.lon = lon;
        self.st.alt = alt;
        self.st.heading = hdg;
        self.st.speed = 0.0;
        self.st.vz = 0.0;
        self.st.ve = 0.0;
        self.st.vn = 0.0;
        self.st.armed = false;
        self.st.home = (lat, lon, alt);
        self.st.hold_point = (lat, lon);
        self.st.demand = 0.0;
        self.nav.err_n = 0.0;
        self.nav.err_e = 0.0;
        self.ground_pin = None;
        // a fresh pack as a swap fits one: of its lot's health (2026-12-06: a lot made weak stays
        // weak, a single weak pack is left with the crew)
        self.reset_battery();
        self.gripper = None;
        self.forced = None;
        if std::mem::take(&mut self.st.motor_out) {
            self.text(MavSeverity::MAV_SEVERITY_INFO, "Motor failure cleared");
        }
        self.streams.once.push(HOME_POSITION_DATA::ID);
        let r1 = |x: f64| (x * 10.0).round() / 10.0;
        let mut rec = json!({
            "id": down["id"],
            "type": down["type"],
            "source": down["source"],
            "where": "vehicle",
            "phase": "recovered",
            "t_s": r1(now),
            "uid": self.cfg.uid(),
            "callsign": self.cfg.callsign,
            "lat": (lat * 1e6).round() / 1e6,
            "lon": (lon * 1e6).round() / 1e6,
            "agl_m": 0.0,
            "in_flight": false,
            "effect": { "recovered": "a crew brought it back to its home on a fresh pack", "landed_s": r1(since),
                        "from_lat": (lat0 * 1e6).round() / 1e6, "from_lon": (lon0 * 1e6).round() / 1e6,
                        "out_s": r1(now - since) },
        });
        if let Some(c) = down.get("cause").filter(|c| !c.is_null()) {
            rec["cause"] = c.clone();
        }
        self.records.push(rec);
    }

    /// A tow brought a boat in (the bridge's word, MAV_CMD_USER_1 param1 1, rules 29, when the tow
    /// it called is done): it lies afloat at its home dock, disarmed and stopped, what it carries
    /// still aboard, its navigation filter at the dock; the record (`phase = "towed"`) says from
    /// where, and whether it was aground. Only a surface vessel: false for anything else.
    pub fn towed_in(&mut self, now: f64) -> bool {
        if !self.behavior.marine() || self.behavior.mav_type() != MavType::MAV_TYPE_SURFACE_BOAT {
            return false;
        }
        let (lat0, lon0, _) = self.truth();
        let was_aground = self.st.aground;
        let [lat, lon, _, hdg] = self.cfg.home;
        let alt = self.st.home.2;
        self.st.lat = lat;
        self.st.lon = lon;
        self.st.alt = alt;
        self.st.heading = hdg;
        self.st.speed = 0.0;
        self.st.vz = 0.0;
        self.st.ve = 0.0;
        self.st.vn = 0.0;
        self.st.armed = false;
        self.st.aground = false;
        self.st.home = (lat, lon, alt);
        self.st.hold_point = (lat, lon);
        self.st.demand = 0.0;
        self.nav.err_n = 0.0;
        self.nav.err_e = 0.0;
        self.ground_pin = None;
        self.streams.once.push(HOME_POSITION_DATA::ID);
        let r1 = |x: f64| (x * 10.0).round() / 10.0;
        self.records.push(json!({
            "type": "tow",
            "source": "the person's tow (bridge)",
            "where": "vehicle",
            "phase": "towed",
            "t_s": r1(now),
            "uid": self.cfg.uid(),
            "callsign": self.cfg.callsign,
            "lat": (lat * 1e6).round() / 1e6,
            "lon": (lon * 1e6).round() / 1e6,
            "in_flight": false,
            "effect": { "towed": "a tow brought it afloat to its dock", "was_aground": was_aground,
                        "from_lat": (lat0 * 1e6).round() / 1e6, "from_lon": (lon0 * 1e6).round() / 1e6 },
        }));
        true
    }

    /// Disarmed on the ground (not afloat: a boat drifts), its true position does not move,
    /// whatever its estimate does: the error is what the estimate is off it.
    fn pin_on_ground(&mut self) {
        // (a copter that takes conditions takes them for its terrain: it does not drift)
        if self.st.armed || self.airborne() || (self.behavior.wants_conditions() && self.firmware != Firmware::Copter) {
            self.ground_pin = None;
            return;
        }
        let (lat, lon, _) = self.truth();
        let (plat, plon) = *self.ground_pin.get_or_insert((lat, lon));
        self.nav.err_n = (self.st.lat - plat) * M_PER_DEG;
        self.nav.err_e = (self.st.lon - plon) * M_PER_DEG * self.st.lat.to_radians().cos();
    }

    /// In an emergency as its heartbeat says: crashed, or coming down after a strike.
    pub fn emergency(&self) -> bool {
        self.crashed || self.hazards.as_ref().is_some_and(|h| h.down)
    }

    /// The disruption records not yet taken (hazard.rs, and its own coming down): the simulator
    /// logs them.
    pub fn take_hazard_records(&mut self) -> Vec<serde_json::Value> {
        let mut out = self.hazards.as_mut().map(|h| h.take_records()).unwrap_or_default();
        out.append(&mut self.records);
        out
    }

    fn drain_battery(&mut self, dt: f64) {
        // rules 29: on a charger where it stands it charges, full in `charging_s` from flat, while
        // disarmed, until full or in the air (the charger comes off); armed on the ground it draws
        // as usual meanwhile
        if let Some(full_s) = self.charging_s {
            if self.airborne() || full_s <= 0.0 {
                self.charging_s = None;
            } else if !self.st.armed {
                let cap = self.capacity_mah();
                self.battery.current_a = 0.0;
                self.battery.consumed_mah = (self.battery.consumed_mah - cap / full_s * dt).max(0.0);
                if self.battery.consumed_mah <= 0.0 {
                    self.charging_s = None;
                }
                return;
            }
        }
        let load = battery::load(self.firmware, &self.cfg.spec, &self.st, self.airborne());
        let load = if self.flat() { 0.0 } else { load };
        let cap = self.capacity_mah();
        self.battery
            .step(dt, load, cap, self.cfg.spec.endurance_h());
    }

    pub fn on_datagram(&mut self, data: &[u8]) {
        // its radio out (a link dropout): nothing it is sent is heard
        if self.hazards.as_ref().is_some_and(|h| h.muted(self.now())) {
            return;
        }
        for m in link::parse_all(data) {
            match m {
                Inbound::Msg(h, msg) => self.handle_from(&h, &msg),
                other => crate::commands::handle_unknown(self, &other),
            }
        }
    }

    /// A message from the usual GCS (255/190).
    pub fn handle(&mut self, msg: &MavMessage) {
        let h = mavlink::MavHeader {
            system_id: messages::GCS_SYSID,
            component_id: messages::GCS_COMPID,
            sequence: 0,
        };
        self.handle_from(&h, msg);
    }

    pub fn handle_from(&mut self, header: &mavlink::MavHeader, msg: &MavMessage) {
        crate::commands::handle(self, header, msg);
    }
}

/// What a firmware's crash detection says as it disarms (ArduCopter crash_check.cpp; ArduPlane's
/// crash detection).
fn crash_text(fw: Firmware) -> &'static str {
    match fw {
        Firmware::Plane => "Crash detected - disarming",
        _ => "Crash: Disarming",
    }
}

/// Where the stand-in engine appends its disruption records, one JSON object a line
/// (`FLEETMESH_DISRUPTIONS`, opened once; unset: printed only).
static DISRUPTIONS: std::sync::OnceLock<Option<std::sync::Mutex<std::fs::File>>> = std::sync::OnceLock::new();

/// A disruption record of the live engine: printed (`disruption {json}`) and, with
/// `FLEETMESH_DISRUPTIONS`, appended to that file with the wall time, which the bridge reads into
/// its audit log (crates/fleetmesh-bridge decision/disruptions.rs `DisruptionTail`).
pub fn disruption_out(r: &serde_json::Value) {
    println!("disruption {r}");
    let sink = DISRUPTIONS.get_or_init(|| {
        let path = std::env::var("FLEETMESH_DISRUPTIONS").ok().filter(|p| !p.is_empty())?;
        match std::fs::OpenOptions::new().create(true).append(true).open(&path) {
            Ok(f) => Some(std::sync::Mutex::new(f)),
            Err(e) => {
                eprintln!("FLEETMESH_DISRUPTIONS={path}: {e}; disruptions are printed only");
                None
            }
        }
    });
    if let Some(f) = sink {
        use std::io::Write;
        let mut r = r.clone();
        r["wall"] = json!(wall_nanos() as f64 / 1e9);
        let mut f = f.lock().unwrap_or_else(|e| e.into_inner());
        if let Err(e) = writeln!(f, "{r}") {
            eprintln!("FLEETMESH_DISRUPTIONS: {e}");
        }
    }
}

fn wall_nanos() -> u64 {
    std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .map(|d| d.as_nanos() as u64)
        .unwrap_or(0)
}

pub const TICK: Duration = Duration::from_millis(1000 / PHYSICS_HZ as u64);

/// The longest delay the physics catches up on, tick by tick. A longer stall of the engine
/// (the host swapping, a stopped process) is skipped instead: its vehicles freeze through it.
/// Caught up, it would run their clocks through the stall before they could read what the
/// GCS sent meanwhile (still queued in their sockets), and every armed vehicle's GCS failsafe
/// would fire on heartbeats that had in fact arrived: a 7 s stop of the engine put 85 of 100
/// airborne stand-ins into RTL (murmur-nb1). A real autopilot doesn't stall with the host
/// its GCS runs on. 1 s: under every failsafe timer, over any scheduling hiccup.
pub const MAX_CATCH_UP: Duration = Duration::from_secs(1);

/// Stalls skipped, all vehicles together, for the engine's stats line (which resets them):
/// how many vehicles skipped one, and the longest, in ms.
pub static STALL_SKIPS: AtomicU64 = AtomicU64::new(0);
pub static STALL_MAX_MS: AtomicU64 = AtomicU64::new(0);

/// After a tick that came `late` past its due time: the next due time on the same phase if
/// the stall is to be skipped (see [`MAX_CATCH_UP`]), else None (catch up tick by tick).
pub fn skip_to(due: tokio::time::Instant, late: Duration) -> Option<tokio::time::Instant> {
    if late <= MAX_CATCH_UP {
        return None;
    }
    let ticks = late.as_nanos() / TICK.as_nanos() + 1;
    Some(due + TICK * u32::try_from(ticks).unwrap_or(u32::MAX))
}

/// The ticks a skip from `due` to `next` ([`skip_to`]) leaves out: those between the late one,
/// run now, and `next`.
pub fn skipped_ticks(due: tokio::time::Instant, next: tokio::time::Instant) -> u64 {
    let n = next.saturating_duration_since(due).as_nanos() / TICK.as_nanos();
    u64::try_from(n.saturating_sub(1)).unwrap_or(u64::MAX)
}

/// Run one vehicle forever: 10 Hz physics and telemetry, and answer whatever the GCS sends
/// as soon as it arrives. `phase` (within one tick) offsets this vehicle's ticks from the
/// others': real autopilots are not in lockstep, and thousands of links sending in the same
/// millisecond overflow the host's loopback queue (seen at 3,000 vehicles).
pub async fn run(mut v: Vehicle, phase: Duration) {
    let mut every = tokio::time::interval_at(tokio::time::Instant::now() + phase, TICK);
    every.set_missed_tick_behavior(MissedTickBehavior::Burst);
    let mut buf = vec![0u8; 2048];
    loop {
        tokio::select! {
            due = every.tick() => {
                let late = tokio::time::Instant::now().saturating_duration_since(due);
                if let Some(next) = skip_to(due, late) {
                    every.reset_at(next);
                    v.skipped_ticks += skipped_ticks(due, next);
                    STALL_SKIPS.fetch_add(1, Ordering::Relaxed);
                    STALL_MAX_MS.fetch_max(late.as_millis() as u64, Ordering::Relaxed);
                }
                v.step();
                for r in v.take_hazard_records() {
                    disruption_out(&r);
                }
            }
            r = v.link.sock.recv(&mut buf) => {
                // errors (e.g. ICMP port unreachable while the bridge is down) are not fatal
                if let Ok(n) = r {
                    v.on_datagram(&buf[..n]);
                }
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_long_stall_is_skipped_on_the_same_phase() {
        let due = tokio::time::Instant::now();
        // a scheduling hiccup is caught up tick by tick
        assert_eq!(skip_to(due, Duration::from_millis(250)), None);
        assert_eq!(skip_to(due, MAX_CATCH_UP), None);
        // a 7.05 s stall: next tick 7.1 s after the late one was due, same phase
        assert_eq!(
            skip_to(due, Duration::from_millis(7_050)),
            Some(due + Duration::from_millis(7_100))
        );
        // the 70 ticks left out still count in the time since boot (murmur-z07i)
        assert_eq!(skipped_ticks(due, due + Duration::from_millis(7_100)), 70);
        assert_eq!(skipped_ticks(due, due + TICK), 0);
    }
}
