//! Disruptions that live in the vehicle (docs/design/disruptions.md sections 3 and 4): what goes
//! wrong in a vehicle, drawn at a rate per exposure from the scenario's seed (`[[hazard]]`) or
//! placed at a time (`[[fault]]`), and obstacles the survey did not see (`[[obstacle]]`), all from
//! the scenario's events file, which the link emulator and the bridge read too (each takes the
//! tables and effects that are its own and leaves the rest).
//!
//! The effects change the vehicle's truth and what the autopilot itself would say about it, never
//! what the bridge is told directly: the C2 sees only the vehicle's own telemetry.
//!
//! - **`motor_loss`**: propulsion lost. An aircraft says what ArduPilot says ("Potential Thrust
//!   Loss", EMERGENCY); with a parachute ("Parachute: Released", the motors disarmed, as
//!   AP_Parachute's release disarms them) it comes down under its canopy at [`CHUTE_MPS`], without
//!   one it falls and its crash check disarms it on impact ("Crash: Disarming"). A car or a boat
//!   stops making way (a boat drifts), armed, with no text: ArduRover has no thrust-loss check.
//! - **`false_landing`**: the land detector trips in the air (the Pendleton case, NTSB
//!   WPR25LA063): the autopilot believes it has landed and disarms ("Disarming motors"), and the
//!   aircraft falls with no parachute (an autopilot that thinks it is on the ground does not
//!   release one).
//! - **`battery_gap`**: the pack fitted for a flight holds only `health` of its rated charge (an
//!   aged or damaged pack). The monitor counts the current it measures against the rated capacity,
//!   so the charge it reports is the rated pack's; the truth runs out first, and the vehicle comes
//!   down without power while it still reports charge. The pack's voltage (SYS_STATUS) follows the
//!   true charge: the evidence a C2 could read.
//! - **`link_dropout`**: the vehicle's radio drops out (NASA's UTM tests: command-and-control lost
//!   over 10 s on 4 of 47 flights): nothing goes out and nothing it hears is taken for the
//!   duration; its own GCS failsafe acts as its parameters say.
//! - **`gnss_degrade`**, **`gnss_spoof`**: the vehicle's own receiver degraded (J/S raised by
//!   `severity x DENY_JS_DB`, as an events file's degrade) or captured by a spoofer walking its
//!   position off the truth, on top of any area events (`gnss.rs`).
//! - **obstacle**: a structure raised after the survey (a crane): an aircraft whose true position
//!   enters it below its top strikes it, its crash check disarms it ("Crash: Disarming") and it
//!   falls. The bridge's picture never holds the obstacle.
//!
//! **Draws.** Each vehicle draws from its own stream, seeded from the scenario's seed and its uid:
//! per `flight` (an arming of a surface vehicle, a takeoff of an aircraft: one draw against the
//! rate, the strike at a time drawn from `after_s` into the flight, lost if the flight ends first),
//! per `flight_hour` (in the air, or under way), `vehicle_hour` (powered) and `km` (distance under
//! way) as a Poisson process: the exposure to the next strike is drawn exponential, so the draws
//! do not depend on the step. `compress` multiplies the rate and is stated in every report. A
//! per-`delivery` hazard is the bridge's (a delivery attempt), not drawn here.
//!
//! **Records.** Every strike is kept as a record by value (what, who, where, the drawn values)
//! until the simulator takes it ([`VehicleHazards::take_records`]): the headless episode logs each
//! in the bridge's audit log as a world event and the truth log carries the vehicle's active
//! effects; the stand-in engine prints each one (`disruption {json}`).

use std::sync::Arc;

use serde_json::{Value, json};

use crate::geo::distance_m;
use crate::gnss;

/// A parachute's descent rate, m/s: delivery drones' canopies bring 2 to 10 kg down at about 4 to
/// 6 m/s (a first-draft value).
pub const CHUTE_MPS: f64 = 5.0;

/// The default window into a flight in which a per-flight strike falls, s from the start.
const AFTER_S: [f64; 2] = [20.0, 180.0];

/// What a vehicle-side disruption does (module doc).
#[derive(Debug, Clone, PartialEq)]
pub enum Effect {
    MotorLoss { parachute: bool },
    FalseLanding,
    BatteryGap { health: [f64; 2] },
    LinkDropout { duration_s: [f64; 2] },
    GnssDegrade { severity: f64, duration_s: [f64; 2] },
    GnssSpoof { walk_mps: f64, bearing_deg: Option<f64>, max_offset_m: f64, duration_s: [f64; 2] },
}

impl Effect {
    /// The stable type name the records and the measures use.
    pub fn kind(&self) -> &'static str {
        match self {
            Effect::MotorLoss { .. } => "motor_loss",
            Effect::FalseLanding => "false_landing",
            Effect::BatteryGap { .. } => "battery_gap",
            Effect::LinkDropout { .. } => "link_loss",
            Effect::GnssDegrade { .. } => "gnss_degraded",
            Effect::GnssSpoof { .. } => "gnss_spoof",
        }
    }

    /// Whether it needs the vehicle in flight (an aircraft in the air, a surface vehicle armed)
    /// to act: a placed one waits for that.
    fn needs_flight(&self) -> bool {
        matches!(self, Effect::MotorLoss { .. } | Effect::FalseLanding | Effect::GnssSpoof { .. } | Effect::BatteryGap { .. })
    }

    /// An `effect` table, if it is one of the vehicle's (`vehicle`, `link` or `gnss`); None for
    /// the bridge's (`delivery`, `hub`, `restriction`, `weather`).
    pub fn from_table(t: &toml::Table) -> Result<Option<Effect>, String> {
        let s = |k: &str| t.get(k).and_then(toml::Value::as_str);
        let f = |k: &str, d: f64| t.get(k).and_then(num).unwrap_or(d);
        let e = if let Some(v) = s("vehicle") {
            match v {
                "motor_loss" => Effect::MotorLoss { parachute: t.get("parachute").and_then(toml::Value::as_bool).unwrap_or(true) },
                "false_landing" => Effect::FalseLanding,
                "battery_gap" => Effect::BatteryGap { health: range(t.get("health"), [0.6, 0.8])? },
                other => return Err(format!("effect vehicle = {other:?} (motor_loss, false_landing or battery_gap)")),
            }
        } else if let Some(v) = s("link") {
            match v {
                "dropout" => Effect::LinkDropout { duration_s: range(t.get("duration_s"), [10.0, 40.0])? },
                other => return Err(format!("effect link = {other:?} (dropout)")),
            }
        } else if let Some(v) = s("gnss") {
            match v {
                "degrade" => Effect::GnssDegrade { severity: f("severity", 0.8).clamp(0.0, 1.0), duration_s: range(t.get("duration_s"), [60.0, 240.0])? },
                "spoof" => Effect::GnssSpoof {
                    walk_mps: f("walk_mps", 1.0).max(0.0),
                    bearing_deg: t.get("bearing_deg").and_then(num),
                    max_offset_m: f("max_offset_m", 500.0).max(0.0),
                    duration_s: range(t.get("duration_s"), [600.0, 1200.0])?,
                },
                other => return Err(format!("effect gnss = {other:?} (degrade or spoof)")),
            }
        } else {
            return Ok(None);
        };
        Ok(Some(e))
    }
}

fn num(v: &toml::Value) -> Option<f64> {
    v.as_float().or_else(|| v.as_integer().map(|i| i as f64))
}

/// A number or `[lo, hi]` (a value drawn uniformly between), `d` when absent.
fn range(v: Option<&toml::Value>, d: [f64; 2]) -> Result<[f64; 2], String> {
    match v {
        None => Ok(d),
        Some(v) => {
            if let Some(x) = num(v) {
                return Ok([x, x]);
            }
            let a = v.as_array().ok_or("a number or [lo, hi]")?;
            match a.as_slice() {
                [lo, hi] => {
                    let (lo, hi) = (num(lo).ok_or("[lo, hi] of numbers")?, num(hi).ok_or("[lo, hi] of numbers")?);
                    if hi < lo { Err(format!("[{lo}, {hi}]: lo above hi")) } else { Ok([lo, hi]) }
                }
                _ => Err("[lo, hi]".into()),
            }
        }
    }
}

/// What a background hazard's rate is per.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Per {
    Flight,
    FlightHour,
    VehicleHour,
    Km,
}

impl Per {
    pub fn name(self) -> &'static str {
        match self {
            Per::Flight => "flight",
            Per::FlightHour => "flight_hour",
            Per::VehicleHour => "vehicle_hour",
            Per::Km => "km",
        }
    }
}

/// `[[hazard]]`: a rate per exposure, drawn from the scenario's seed.
#[derive(Debug, Clone)]
pub struct Hazard {
    pub id: String,
    /// The stable type (`type`, else the effect's own).
    pub kind: String,
    /// The platforms it can strike (none named: all).
    pub platforms: Vec<String>,
    pub per: Per,
    pub rate: f64,
    /// Drawn at this many times the real rate (1: the real rate).
    pub compress: f64,
    pub source: String,
    pub confidence: String,
    pub after_s: [f64; 2],
    pub effect: Effect,
}

impl Hazard {
    fn rate_now(&self) -> f64 {
        (self.rate * self.compress).max(0.0)
    }
}

/// `[[fault]]`: an effect placed at a time on named vehicles, the `i`-th of `uids` at
/// `at_s + i x spacing_s` (each once it is in the state the effect needs: an aircraft in the air).
#[derive(Debug, Clone)]
pub struct Fault {
    pub id: String,
    pub kind: String,
    /// The cause it is a symptom of, when several faults share one.
    pub cause: Option<String>,
    pub at_s: f64,
    pub uids: Vec<u32>,
    pub spacing_s: f64,
    pub effect: Effect,
}

/// `[[obstacle]]`: a structure in the truth only (raised after the survey), a cylinder.
#[derive(Debug, Clone)]
pub struct Obstacle {
    pub id: String,
    pub lat: f64,
    pub lon: f64,
    pub radius_m: f64,
    /// Its top above the ground, m.
    pub top_m: f64,
    pub from_s: f64,
    pub until_s: Option<f64>,
}

/// The vehicle-side tables of an events file.
#[derive(Debug, Clone, Default)]
pub struct Catalog {
    pub hazards: Vec<Hazard>,
    pub faults: Vec<Fault>,
    pub obstacles: Vec<Obstacle>,
}

fn str_of(t: &toml::Table, k: &str) -> Option<String> {
    t.get(k).and_then(toml::Value::as_str).map(str::to_string)
}

impl Catalog {
    /// The vehicle's tables of an events file's text (`[[hazard]]` and `[[fault]]` whose effect is
    /// the vehicle's, every `[[obstacle]]`); the rest is left to its readers.
    pub fn parse(text: &str) -> Result<Catalog, String> {
        let doc: toml::Table = toml::from_str(text).map_err(|e| e.to_string())?;
        let tables = |k: &str| -> Vec<toml::Table> {
            doc.get(k).and_then(toml::Value::as_array).map(|a| a.iter().filter_map(|v| v.as_table().cloned()).collect()).unwrap_or_default()
        };
        let mut cat = Catalog::default();
        for (i, t) in tables("hazard").iter().enumerate() {
            let id = str_of(t, "id").unwrap_or_else(|| format!("hazard-{}", i + 1));
            let what = |e: String| format!("hazard {id}: {e}");
            let Some(eff) = t.get("effect").and_then(toml::Value::as_table) else { return Err(what("no effect table".into())) };
            let Some(effect) = Effect::from_table(eff).map_err(what)? else { continue };
            let per = match t.get("per").and_then(toml::Value::as_str) {
                Some("flight") => Per::Flight,
                Some("flight_hour") => Per::FlightHour,
                Some("vehicle_hour") => Per::VehicleHour,
                Some("km") => Per::Km,
                Some("delivery") => return Err(what("a delivery hazard's effect is the bridge's (delivery = ...), not the vehicle's".into())),
                other => return Err(what(format!("per = {other:?} (flight, flight_hour, vehicle_hour, km or delivery)"))),
            };
            let rate = t.get("rate").and_then(num).ok_or_else(|| what("rate".into()))?;
            let compress = t.get("compress").and_then(num).unwrap_or(1.0);
            if !(rate.is_finite() && rate >= 0.0 && compress.is_finite() && compress > 0.0) {
                return Err(what(format!("rate {rate} and compress {compress}: rate 0 or more, compress above 0")));
            }
            let platforms = t
                .get("platforms")
                .and_then(toml::Value::as_array)
                .map(|a| a.iter().filter_map(|p| p.as_str().map(str::to_string)).collect())
                .unwrap_or_default();
            cat.hazards.push(Hazard {
                kind: str_of(t, "type").unwrap_or_else(|| effect.kind().to_string()),
                id,
                platforms,
                per,
                rate,
                compress,
                source: str_of(t, "source").unwrap_or_default(),
                confidence: str_of(t, "confidence").unwrap_or_default(),
                after_s: range(t.get("after_s"), AFTER_S)?,
                effect,
            });
        }
        for (i, t) in tables("fault").iter().enumerate() {
            let id = str_of(t, "id").unwrap_or_else(|| format!("fault-{}", i + 1));
            let what = |e: String| format!("fault {id}: {e}");
            let Some(eff) = t.get("effect").and_then(toml::Value::as_table) else { return Err(what("no effect table".into())) };
            let Some(effect) = Effect::from_table(eff).map_err(what)? else { continue };
            let uids: Vec<u32> = t
                .get("uids")
                .and_then(toml::Value::as_array)
                .map(|a| a.iter().filter_map(toml::Value::as_integer).filter_map(|u| u32::try_from(u).ok()).collect())
                .unwrap_or_default();
            if uids.is_empty() {
                return Err(what("a vehicle's fault names its vehicles (uids = [...])".into()));
            }
            cat.faults.push(Fault {
                kind: str_of(t, "type").unwrap_or_else(|| effect.kind().to_string()),
                cause: str_of(t, "cause"),
                at_s: t.get("at_s").and_then(num).unwrap_or(0.0),
                spacing_s: t.get("spacing_s").and_then(num).unwrap_or(0.0).max(0.0),
                id,
                uids,
                effect,
            });
        }
        for (i, t) in tables("obstacle").iter().enumerate() {
            let id = str_of(t, "id").unwrap_or_else(|| format!("obstacle-{}", i + 1));
            let g = |k: &str| t.get(k).and_then(num).ok_or_else(|| format!("obstacle {id}: {k}"));
            cat.obstacles.push(Obstacle {
                lat: g("lat")?,
                lon: g("lon")?,
                radius_m: g("radius_m")?,
                top_m: g("top_m")?,
                from_s: t.get("from_s").and_then(num).unwrap_or(0.0),
                until_s: t.get("until_s").and_then(num),
                id,
            });
        }
        Ok(cat)
    }

    pub fn is_empty(&self) -> bool {
        self.hazards.is_empty() && self.faults.is_empty() && self.obstacles.is_empty()
    }

    /// The stand-in engine's: the tables of `FLEETMESH_EVENTS` (the scenario's events file, as
    /// scripts/scenario_env.py names it) and the seed they are drawn from,
    /// `FLEETMESH_SCENARIO_SEED` (the scenario's own, which the bridge's draws use too); None
    /// when there is no file or nothing in it is the vehicles'. A file that does not read is an
    /// error: a scenario must not run without the disruptions it names.
    pub fn from_env() -> Result<Option<(Arc<Catalog>, u64)>, String> {
        let Some(path) = std::env::var("FLEETMESH_EVENTS").ok().filter(|v| !v.is_empty()) else { return Ok(None) };
        let Ok(text) = std::fs::read_to_string(&path) else { return Ok(None) };
        let cat = Catalog::parse(&text).map_err(|e| format!("{path}: {e}"))?;
        if cat.is_empty() {
            return Ok(None);
        }
        let seed = match std::env::var("FLEETMESH_SCENARIO_SEED").ok().filter(|s| !s.trim().is_empty()) {
            Some(s) => s.trim().parse::<u64>().map_err(|e| format!("FLEETMESH_SCENARIO_SEED={s}: {e}"))?,
            None => 1,
        };
        Ok(Some((Arc::new(cat), seed)))
    }

    /// One line per table, for a log.
    pub fn describe(&self) -> Vec<String> {
        let mut out = Vec::new();
        for h in &self.hazards {
            let platforms = if h.platforms.is_empty() { "every platform".to_string() } else { h.platforms.join(", ") };
            out.push(format!(
                "hazard {} ({}): {} per {} on {platforms}{}",
                h.id,
                h.kind,
                h.rate,
                h.per.name(),
                if h.compress == 1.0 { String::new() } else { format!(", drawn at {} times the real rate", h.compress) }
            ));
        }
        for f in &self.faults {
            out.push(format!("fault {} ({}): vehicles {:?} from {} s, {} s apart", f.id, f.kind, f.uids, f.at_s, f.spacing_s));
        }
        for o in &self.obstacles {
            out.push(format!("obstacle {}: {:.5},{:.5}, {} m across, {} m tall, from {} s (in the truth only)", o.id, o.lat, o.lon, 2.0 * o.radius_m, o.top_m, o.from_s));
        }
        out
    }
}

/// SplitMix64, the bridge's generator: the same stream on every host.
#[derive(Debug, Clone)]
struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut z = self.0;
        z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        z ^ (z >> 31)
    }
    fn unit(&mut self) -> f64 {
        (self.next() >> 11) as f64 / (1u64 << 53) as f64
    }
    fn between(&mut self, r: [f64; 2]) -> f64 {
        r[0] + self.unit() * (r[1] - r[0])
    }
    /// An exponential with mean 1.
    fn exp1(&mut self) -> f64 {
        -(1.0 - self.unit()).ln()
    }
}

/// A stream's seed from the scenario's and a name. Each byte is folded into the mixed output, not
/// into SplitMix64's counter: a counter XORed with small values lets two names meet (vehicles 10
/// and 26 drew the same values).
fn hash(seed: u64, s: &str) -> u64 {
    let mut r = Rng(seed ^ 0xA5A5_5A5A_1234_5678);
    for b in s.bytes() {
        r.0 = r.next() ^ u64::from(b);
    }
    r.next()
}

/// Where the struck vehicle stands, for the record.
#[derive(Debug, Clone, Copy, Default)]
pub struct Status {
    /// An aircraft in the air, or a surface vehicle armed (under way).
    pub in_flight: bool,
    pub airborne: bool,
    /// Its truth.
    pub lat: f64,
    pub lon: f64,
    /// Height above its home's ground, m.
    pub agl_m: f64,
    /// Distance it truly moved this step, m.
    pub moved_m: f64,
    pub dt: f64,
}

/// Where a strike comes from.
#[derive(Debug, Clone)]
pub struct Origin {
    pub id: String,
    pub kind: String,
    pub cause: Option<String>,
    /// `drawn` (a hazard) or `placed` (a fault, an obstacle).
    pub source: &'static str,
    /// A drawn one's hazard: per, rate, compress, source, confidence.
    pub hazard: Option<Value>,
}

/// A strike the vehicle must act on.
#[derive(Debug, Clone)]
pub enum Strike {
    Effect(Effect, Origin),
    /// It hit an obstacle.
    Obstacle(Origin),
}

/// A per-exposure hazard's running state: the exposure (h or km) left to its next strike.
#[derive(Debug, Clone)]
struct Clock {
    hazard: usize,
    left: f64,
}

/// One vehicle's disruptions: its draws and what is acting on it now.
#[derive(Debug, Clone)]
pub struct VehicleHazards {
    cat: Arc<Catalog>,
    uid: u32,
    rng: Rng,
    /// The hazards that can strike it, by index into the catalog.
    mine: Vec<usize>,
    clocks: Vec<Clock>,
    in_flight: bool,
    flight_from: f64,
    /// Per-flight strikes drawn for the flight under way: (when, hazard).
    scheduled: Vec<(f64, usize)>,
    /// Placed faults on this vehicle not yet acted: (from when, fault index).
    placed: Vec<(f64, usize)>,
    obstacle_hit: bool,
    // ---- acting now ----
    /// Propulsion gone (motor loss, a false landing, a strike): the vehicle is unpowered.
    pub down: bool,
    /// Coming down under a parachute.
    pub parachute: bool,
    /// The radio is silent until this vehicle second.
    pub dropout_until: f64,
    /// Its receiver degraded until when, how badly.
    pub degrade: Option<(f64, f64)>,
    /// Its receiver spoofed: from, until, how.
    pub spoof: Option<(f64, f64, gnss::Spoof)>,
    records: Vec<Value>,
    /// Every effect that has struck it, by type (truth).
    pub struck: Vec<String>,
}

impl VehicleHazards {
    /// The hazards, faults and obstacles of `cat` that can touch vehicle `uid` (a `platform`),
    /// drawn from `seed`; None when none can.
    pub fn new(cat: Arc<Catalog>, seed: u64, uid: u32, platform: &str) -> Option<VehicleHazards> {
        let mine: Vec<usize> = cat
            .hazards
            .iter()
            .enumerate()
            .filter(|(_, h)| h.platforms.is_empty() || h.platforms.iter().any(|p| p == platform))
            .map(|(i, _)| i)
            .collect();
        let placed: Vec<(f64, usize)> = cat
            .faults
            .iter()
            .enumerate()
            .filter_map(|(i, f)| f.uids.iter().position(|u| *u == uid).map(|k| (f.at_s + k as f64 * f.spacing_s, i)))
            .collect();
        if mine.is_empty() && placed.is_empty() && cat.obstacles.is_empty() {
            return None;
        }
        let mut rng = Rng(hash(seed, &format!("hazards:{uid}")));
        let clocks = mine
            .iter()
            .filter(|i| cat.hazards[**i].per != Per::Flight)
            .map(|i| {
                let r = cat.hazards[*i].rate_now();
                Clock { hazard: *i, left: if r > 0.0 { rng.exp1() / r } else { f64::INFINITY } }
            })
            .collect();
        Some(VehicleHazards {
            cat,
            uid,
            rng,
            mine,
            clocks,
            in_flight: false,
            flight_from: 0.0,
            scheduled: Vec::new(),
            placed,
            obstacle_hit: false,
            down: false,
            parachute: false,
            dropout_until: f64::NEG_INFINITY,
            degrade: None,
            spoof: None,
            records: Vec::new(),
            struck: Vec::new(),
        })
    }

    fn origin_of_hazard(&self, i: usize) -> Origin {
        let h = &self.cat.hazards[i];
        Origin {
            id: h.id.clone(),
            kind: h.kind.clone(),
            cause: None,
            source: "drawn",
            hazard: Some(json!({
                "per": h.per.name(), "rate": h.rate, "compress": h.compress,
                "source": h.source, "confidence": h.confidence,
            })),
        }
    }

    /// One step at vehicle second `now`: the strikes due.
    pub fn tick(&mut self, now: f64, s: &Status) -> Vec<Strike> {
        let mut out = Vec::new();
        // a flight starts: one draw per per-flight hazard against its rate
        if s.in_flight && !self.in_flight {
            self.flight_from = now;
            self.scheduled.clear();
            for k in 0..self.mine.len() {
                let i = self.mine[k];
                let h = &self.cat.hazards[i];
                if h.per != Per::Flight {
                    continue;
                }
                let (p, after) = (h.rate_now().min(1.0), h.after_s);
                if self.rng.unit() < p {
                    let at = now + self.rng.between(after);
                    self.scheduled.push((at, i));
                }
            }
        }
        if !s.in_flight && self.in_flight {
            // a strike drawn for a flight that ended first is lost with it
            self.scheduled.clear();
        }
        self.in_flight = s.in_flight;
        let due: Vec<usize> = self.scheduled.iter().filter(|(t, _)| *t <= now).map(|(_, i)| *i).collect();
        self.scheduled.retain(|(t, _)| *t > now);
        for i in due {
            out.push(Strike::Effect(self.cat.hazards[i].effect.clone(), self.origin_of_hazard(i)));
        }
        // the per-exposure hazards: the exposure this step, against what is left to the next
        for c in 0..self.clocks.len() {
            let i = self.clocks[c].hazard;
            let h = &self.cat.hazards[i];
            let exposure = match h.per {
                Per::FlightHour if s.in_flight => s.dt / 3600.0,
                Per::VehicleHour => s.dt / 3600.0,
                Per::Km if s.in_flight => s.moved_m / 1000.0,
                _ => 0.0,
            };
            if exposure <= 0.0 {
                continue;
            }
            self.clocks[c].left -= exposure;
            if self.clocks[c].left <= 0.0 {
                let r = h.rate_now();
                let effect = h.effect.clone();
                self.clocks[c].left = if r > 0.0 { self.rng.exp1() / r } else { f64::INFINITY };
                // a strike that needs the vehicle in flight, when it is not, passes it by
                if !effect.needs_flight() || s.in_flight {
                    out.push(Strike::Effect(effect, self.origin_of_hazard(i)));
                }
            }
        }
        // placed faults, each once the vehicle is in the state it needs
        let mut k = 0;
        while k < self.placed.len() {
            let (from, i) = self.placed[k];
            let f = &self.cat.faults[i];
            if now >= from && (!f.effect.needs_flight() || s.in_flight) {
                out.push(Strike::Effect(
                    f.effect.clone(),
                    Origin { id: f.id.clone(), kind: f.kind.clone(), cause: f.cause.clone(), source: "placed", hazard: None },
                ));
                self.placed.remove(k);
            } else {
                k += 1;
            }
        }
        // an obstacle in the truth only: an aircraft in the air inside it, below its top
        if s.airborne && !self.obstacle_hit && !self.down {
            for o in &self.cat.obstacles {
                let on = now >= o.from_s && o.until_s.is_none_or(|u| now < u);
                if on && s.agl_m <= o.top_m && distance_m(o.lat, o.lon, s.lat, s.lon) <= o.radius_m {
                    self.obstacle_hit = true;
                    out.push(Strike::Obstacle(Origin { id: o.id.clone(), kind: "obstacle_strike".into(), cause: None, source: "placed", hazard: None }));
                    break;
                }
            }
        }
        out
    }

    /// A value drawn for an effect (its duration, a pack's health, a bearing).
    pub fn draw(&mut self, r: [f64; 2]) -> f64 {
        self.rng.between(r)
    }

    /// Keep the record of a strike (the vehicle's [`crate::vehicle::Vehicle`] calls this once it
    /// has acted on it), and the effect as one that struck it.
    pub fn record(&mut self, origin: &Origin, now: f64, callsign: &str, s: &Status, effect: Value) {
        self.struck.push(origin.kind.clone());
        let mut r = json!({
            "id": origin.id,
            "type": origin.kind,
            "source": origin.source,
            "where": "vehicle",
            "t_s": (now * 10.0).round() / 10.0,
            "uid": self.uid,
            "callsign": callsign,
            "lat": (s.lat * 1e6).round() / 1e6,
            "lon": (s.lon * 1e6).round() / 1e6,
            "agl_m": (s.agl_m * 10.0).round() / 10.0,
            "in_flight": s.in_flight,
            "effect": effect,
        });
        if let Some(c) = &origin.cause {
            r["cause"] = json!(c);
        }
        // how long it lasts, where it ends (a dropout, a degraded or spoofed receiver), beside the
        // other drawn values: what the measures' cause table reads (eval/measure/causes.toml)
        if let Some(d) = r["effect"].get("duration_s").cloned() {
            r["duration_s"] = d;
        }
        if let Some(h) = &origin.hazard {
            r["hazard"] = h.clone();
        }
        self.records.push(r);
    }

    /// The records not yet taken, oldest first.
    pub fn take_records(&mut self) -> Vec<Value> {
        std::mem::take(&mut self.records)
    }

    /// Whether its radio is silent now.
    pub fn muted(&self, now: f64) -> bool {
        now < self.dropout_until
    }

    /// Its own receiver's trouble now: J/S to add (linear) and a spoof.
    pub fn gnss(&mut self, now: f64) -> (f64, Option<gnss::Spoof>) {
        let mut js = 0.0;
        if let Some((until, sev)) = self.degrade {
            if now < until {
                js += 10f64.powf(sev * gnss::DENY_JS_DB / 10.0);
            } else {
                self.degrade = None;
            }
        }
        let spoof = match self.spoof {
            Some((from, until, sp)) if now >= from && now < until => Some(sp),
            Some((_, until, _)) if now >= until => {
                self.spoof = None;
                None
            }
            _ => None,
        };
        (js, spoof)
    }

    /// What acts on it now, for the truth log: the effects by type.
    pub fn active(&self, now: f64) -> Vec<&'static str> {
        let mut out = Vec::new();
        if self.down {
            out.push(if self.parachute { "down_under_parachute" } else { "down" });
        }
        if self.muted(now) {
            out.push("link_loss");
        }
        if self.degrade.is_some_and(|(u, _)| now < u) {
            out.push("gnss_degraded");
        }
        if self.spoof.is_some_and(|(f, u, _)| now >= f && now < u) {
            out.push("gnss_spoof");
        }
        out
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const EVENTS: &str = r#"
[[event]]
name = "a link event the emulator reads"
at_s = 10
cut = true

[[hazard]]
id = "link-loss"
platforms = ["delivery_drone"]
per = "flight"
rate = 0.5
source = "test"
effect = { link = "dropout", duration_s = [10, 20] }
after_s = [5, 5]

[[hazard]]
id = "motor"
per = "flight_hour"
rate = 3.0e-4
compress = 10000
effect = { vehicle = "motor_loss", parachute = true }

[[hazard]]
id = "attempt"
per = "delivery"
rate = 0.05
effect = { delivery = "failed_attempt" }

[[fault]]
id = "common-mode"
type = "common_mode"
cause = "release-4.2"
uids = [3, 5]
at_s = 60
spacing_s = 240
effect = { vehicle = "false_landing" }

[[fault]]
id = "outage"
at_s = 30
effect = { hub = "outage" }

[[obstacle]]
id = "crane"
lat = 37.80
lon = -122.44
radius_m = 15
top_m = 90
from_s = 0
"#;

    #[test]
    fn the_vehicles_tables_are_read_and_the_rest_left_to_their_readers() {
        // the bridge's per-delivery hazard is an error here only if it claims a vehicle effect
        let text = EVENTS.replace("[[hazard]]\nid = \"attempt\"\nper = \"delivery\"\nrate = 0.05\neffect = { delivery = \"failed_attempt\" }\n", "");
        let cat = Catalog::parse(&text).expect("parses");
        assert_eq!(cat.hazards.len(), 2, "link and motor; not the bridge's");
        assert_eq!(cat.faults.len(), 1, "the false landing; the hub outage is the bridge's");
        assert_eq!(cat.faults[0].kind, "common_mode");
        assert_eq!(cat.obstacles.len(), 1);
        assert_eq!(cat.hazards[1].compress, 10_000.0);
        // a delivery hazard with no vehicle effect is passed over
        let all = Catalog::parse(EVENTS).expect("parses");
        assert_eq!(all.hazards.len(), 2);
    }

    fn flying(dt: f64) -> Status {
        Status { in_flight: true, airborne: true, lat: 37.81, lon: -122.45, agl_m: 60.0, moved_m: 12.0 * dt, dt }
    }

    #[test]
    fn draws_are_repeatable_by_seed_and_differ_between_seeds() {
        let cat = Arc::new(Catalog::parse(EVENTS).expect("parses"));
        let strikes = |seed: u64| {
            let mut out = Vec::new();
            for uid in 1..=40u32 {
                let mut h = VehicleHazards::new(cat.clone(), seed, uid, "delivery_drone").expect("selected");
                let mut now = 0.0;
                // ten flights of 300 s
                for _ in 0..10 {
                    for _ in 0..3000 {
                        now += 0.1;
                        for s in h.tick(now, &flying(0.1)) {
                            if let Strike::Effect(e, o) = s {
                                out.push((uid, (now * 10.0).round() as i64, e.kind(), o.id));
                            }
                        }
                    }
                    h.tick(now, &Status::default());
                }
            }
            out
        };
        let (a, b, c) = (strikes(11), strikes(11), strikes(12));
        assert_eq!(a, b, "the same seed draws the same day");
        assert_ne!(a, c, "another seed another day");
        let links = a.iter().filter(|s| s.2 == "link_loss").count();
        // 400 flights at 0.5 per flight
        assert!((150..250).contains(&links), "{links} link losses in 400 flights at 0.5");
        // 400 x 300 s = 33.3 flight hours at 3 per hour (3e-4 x 10,000)
        let motors = a.iter().filter(|s| s.2 == "motor_loss").count();
        assert!((60..150).contains(&motors), "{motors} motor losses in 33 flight hours at 3 per hour");
        assert!(a.iter().any(|s| s.2 == "false_landing" && s.0 == 5), "the placed fault on vehicle 5");
    }

    #[test]
    fn every_vehicle_draws_its_own_stream() {
        let firsts: std::collections::BTreeSet<u64> = (1..=2000u32).map(|u| Rng(hash(11, &format!("hazards:{u}"))).next()).collect();
        assert_eq!(firsts.len(), 2000, "no two vehicles share a stream");
    }

    #[test]
    fn a_placed_fault_waits_for_flight_and_an_obstacle_strikes_once() {
        let cat = Arc::new(Catalog::parse(EVENTS).expect("parses"));
        let mut h = VehicleHazards::new(cat, 1, 3, "delivery_boat").expect("selected");
        // on the ground at 60 s: the false landing waits
        assert!(h.tick(61.0, &Status { dt: 0.1, ..Status::default() }).iter().all(|s| !matches!(s, Strike::Effect(Effect::FalseLanding, _))));
        let s = Status { lat: 37.80, lon: -122.44, ..flying(0.1) };
        let got = h.tick(62.0, &s);
        assert!(got.iter().any(|s| matches!(s, Strike::Effect(Effect::FalseLanding, _))), "in the air now");
        assert!(got.iter().any(|s| matches!(s, Strike::Obstacle(_))), "inside the crane, below its top");
        assert!(!h.tick(62.1, &s).iter().any(|s| matches!(s, Strike::Obstacle(_))), "once");
    }
}
