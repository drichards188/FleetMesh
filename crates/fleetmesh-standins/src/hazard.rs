//! Disruptions that live in the vehicle (docs/design/disruptions.md sections 3 and 4): what goes
//! wrong in a vehicle, drawn at a rate per exposure from the scenario's seed (`[[hazard]]`) or
//! placed at a time (`[[fault]]`), and obstacles the survey did not see (`[[obstacle]]`), all from
//! the scenario's events file, which the link emulator and the bridge read too (each takes the
//! tables and effects that are its own and leaves the rest), over the world's own hazards
//! (`sim/world-hazards.toml`: what weather beyond the limits does to every vehicle, in every
//! scenario; a scenario's hazard of the same `id` replaces one of the world's).
//!
//! The effects change the vehicle's truth and what the autopilot itself would say about it, never
//! what the bridge is told directly: the C2 sees only the vehicle's own telemetry.
//!
//! - **`motor_loss`**: propulsion lost. An aircraft says what ArduPilot says ("Potential Thrust
//!   Loss", EMERGENCY); with a parachute ("Parachute: Released", the motors disarmed, as
//!   AP_Parachute's release disarms them) it comes down under its canopy at [`CHUTE_MPS`], without
//!   one it falls and its crash check disarms it on impact ("Crash: Disarming"). A car or a boat
//!   stops making way (a boat drifts), armed, with no text: ArduRover has no thrust-loss check.
//! - **`upset`**: control lost in the air (a gust beyond what the aircraft can hold): ArduCopter's
//!   parachute check releases the canopy on a loss of control ("Parachute: Released"); without
//!   one it falls and its crash check disarms it on impact.
//! - **`obstacle_strike`**: something the aircraft did not see, low down (a wire, a tree, a mast
//!   in poor visibility): its crash check disarms it and it falls, as on an `[[obstacle]]`.
//! - **`false_landing`**: the land detector trips in the air (the Pendleton case, NTSB
//!   WPR25LA063): the autopilot believes it has landed and disarms ("Disarming motors"), and the
//!   aircraft falls with no parachute (an autopilot that thinks it is on the ground does not
//!   release one).
//! - **`tether_pull`**, **`winch_jam`**: an aircraft with a delivery winch (winch.rs). The pull
//!   waits for its next delivery: with a few metres of line out the line lets go at the aircraft,
//!   order and all. The jam waits for its next reel-in after a delivery: the winch stops, and the
//!   line is abandoned. Either leaves the aircraft with no line until a crew loads one.
//! - **`battery_gap`**: the pack holds less than it should. Placed, the pack fitted holds
//!   `health` of its rating (an aged pack); drawn (a strike anywhere in a flight), a cell group
//!   fails and what the pack still truly holds drops to `health` of it. The monitor counts
//!   the current it measures against the rated capacity, so the charge it reports is the rated
//!   pack's; the truth runs out first. The pack's voltage (SYS_STATUS, BATTERY_STATUS) follows
//!   the true charge, and the voltage failsafe (BATT_LOW_VOLT, BATT_CRT_VOLT) acts on it.
//! - **`link_dropout`**: the vehicle's radio drops out: nothing goes out and nothing it hears is
//!   taken for the duration; its own GCS failsafe acts as its parameters say (after its lost-link
//!   timer, sim/links.toml `lost_link_s`).
//! - **`gnss_degrade`**, **`gnss_spoof`**: the vehicle's own receiver degraded (J/S raised by
//!   `severity x DENY_JS_DB`, as an events file's degrade) or captured by a spoofer walking its
//!   position off the truth, on top of any area events (`gnss.rs`).
//! - **obstacle**: a structure raised after the survey (a crane): an aircraft whose true position
//!   enters it below its top strikes it, its crash check disarms it ("Crash: Disarming") and it
//!   falls. The bridge's picture never holds the obstacle.
//!
//! **Draws: the same day in every arm.** Every draw is keyed on what no decision changes: the
//! scenario's seed, the hazard's id, the vehicle's uid and the clock. Each (hazard, vehicle) has
//! its own stream ([`key`]), which lays the hazard's strikes on the vehicle's clock as a Poisson
//! process from the start of the run, whatever the vehicle does, each strike with its own drawn
//! values (a duration, a pack's health, a bearing). A strike bites only if the vehicle is then in
//! the state the hazard needs (in flight; in the conditions it names); one that finds it on the
//! ground is logged as a miss (`phase = "miss"`), so two arms of one seed meet the same strikes
//! at the same times on the same vehicles, and differ only in what the vehicles were doing. The
//! rates per exposure are kept exactly (a Poisson process thinned by the exposure is a Poisson
//! process at the same rate per unit of exposure):
//!
//! - per `flight_hour`, `vehicle_hour`: strikes at the rate per hour of the clock; a
//!   `flight_hour` one bites in flight (an aircraft in the air, a surface vehicle under way);
//! - per `km`: at the rate times the vehicle's top speed, biting in flight with the chance its
//!   speed over its top speed;
//! - per `flight`: the rate spread over a typical flight (`flight_s`, default [`FLIGHT_S`]): a
//!   rate per flight-hour of `rate / flight_s`, biting in flight. A flight as long as `flight_s`
//!   meets the per-flight rate; a longer one more, a shorter one less;
//! - with `when` (weather beyond a limit where the vehicle truly is: the gust, the visibility),
//!   the rate rises with how far beyond the limit, linearly from 0 at the limit to `rate` at the
//!   reference (`at_mps`, `at_m`) and on to a cap, by thinning a process at the capped rate.
//!
//! `compress` multiplies the rate and is stated in every report. A per-`delivery` hazard is the
//! bridge's (a delivery attempt), not drawn here.
//!
//! **Priced, not drawn** (`draw = false`, 2026-12-08). A hazard whose strike the world cannot play
//! out (a collision with crewed traffic: the simulator has no crewed aircraft to strike, so a drawn
//! strike would bring ours down and leave the other flying on) still has its exposure integrated at
//! its real rate (`hazard_exposure`, which the measures price), and is never drawn: no strike, no
//! miss, no stream consumed. Every other hazard's draws are its own stream's, so adding one changes
//! no other strike.
//!
//! **Records.** Every strike, miss and end is kept as a record by value (what, who, where, the
//! drawn values, its `phase`) until the simulator takes it ([`VehicleHazards::take_records`]):
//! the headless episode logs each in the bridge's audit log as a world event and the truth log
//! carries the vehicle's active effects; the stand-in engine prints each one
//! (`disruption {json}`) and appends it to `FLEETMESH_DISRUPTIONS` when that names a file. The
//! vehicle writes one more when it comes down (`phase = "down"`, vehicle.rs).

use std::path::Path;
use std::sync::Arc;

use serde_json::{Value, json};

use crate::geo::distance_m;
use crate::gnss;

/// A parachute's descent rate, m/s: delivery drones' canopies bring 2 to 10 kg down at about 4 to
/// 6 m/s (Manna's, AAIU 2024-011: 8.5 m/s falling to 4.9 m/s once it inflated).
pub const CHUTE_MPS: f64 = 5.0;

/// The typical flight a per-flight rate is spread over when a hazard names none, s (judgement: a
/// delivery drone's round trip in the scenarios is 5 to 12 minutes).
pub const FLIGHT_S: f64 = 600.0;

/// The world's hazards, under the repository root.
pub const WORLD_FILE: &str = "sim/world-hazards.toml";

/// What a vehicle-side disruption does (module doc).
#[derive(Debug, Clone, PartialEq)]
pub enum Effect {
    /// `controlled`: an aircraft with motors to spare lands where it is under power (no canopy,
    /// no fall): a forced landing, intact where it comes down.
    MotorLoss { parachute: bool, controlled: bool },
    Upset { parachute: bool },
    ObstacleStrike,
    FalseLanding,
    /// Its line is pulled on its next delivery (winch.rs): it lets go at the aircraft, order and all.
    TetherPull,
    /// Its winch jams on its next reel-in, and the line is abandoned.
    WinchJam,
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
            Effect::Upset { .. } => "upset",
            Effect::ObstacleStrike => "obstacle_strike",
            Effect::FalseLanding => "false_landing",
            Effect::TetherPull => "tether_pull",
            Effect::WinchJam => "winch_jam",
            Effect::BatteryGap { .. } => "battery_gap",
            Effect::LinkDropout { .. } => "link_loss",
            Effect::GnssDegrade { .. } => "gnss_degraded",
            Effect::GnssSpoof { .. } => "gnss_spoof",
        }
    }

    /// Whether it needs the vehicle in flight (an aircraft in the air, a surface vehicle armed)
    /// to act: a placed one waits for that, a drawn one misses without it.
    fn needs_flight(&self) -> bool {
        matches!(
            self,
            Effect::MotorLoss { .. } | Effect::Upset { .. } | Effect::ObstacleStrike | Effect::FalseLanding | Effect::GnssSpoof { .. } | Effect::BatteryGap { .. }
        )
    }

    /// An `effect` table, if it is one of the vehicle's (`vehicle`, `link` or `gnss`); None for
    /// the bridge's (`delivery`, `hub`, `restriction`, `weather`).
    pub fn from_table(t: &toml::Table) -> Result<Option<Effect>, String> {
        let s = |k: &str| t.get(k).and_then(toml::Value::as_str);
        let f = |k: &str, d: f64| t.get(k).and_then(num).unwrap_or(d);
        let chute = || t.get("parachute").and_then(toml::Value::as_bool).unwrap_or(true);
        let e = if let Some(v) = s("vehicle") {
            match v {
                "motor_loss" => {
                    let controlled = t.get("controlled").and_then(toml::Value::as_bool).unwrap_or(false);
                    Effect::MotorLoss { parachute: chute() && !controlled, controlled }
                }
                "upset" => Effect::Upset { parachute: chute() },
                "obstacle_strike" => Effect::ObstacleStrike,
                "false_landing" => Effect::FalseLanding,
                "tether_pull" => Effect::TetherPull,
                "winch_jam" => Effect::WinchJam,
                "battery_gap" => Effect::BatteryGap { health: range(t.get("health"), [0.6, 0.8])? },
                other => {
                    return Err(format!("effect vehicle = {other:?} (motor_loss, upset, obstacle_strike, false_landing, tether_pull, winch_jam or battery_gap)"));
                }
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

/// The conditions a hazard needs, where the vehicle truly is (`when`), and how its rate rises
/// with how far beyond the limit they are: 0 at the limit, the hazard's `rate` at the reference,
/// on linearly to the cap.
#[derive(Debug, Clone, Copy, PartialEq)]
pub enum When {
    Always,
    /// The gust above `above_mps` (`gust_above_mps`), the rate's reference at `at_mps`, capped at
    /// `cap_mps`; only while lower than `below_agl_m` above home, when given.
    Gust { above_mps: f64, at_mps: f64, cap_mps: f64, below_agl_m: f64 },
    /// The visibility below `below_m` (`visibility_below_m`), the reference at `at_m`, the cap at
    /// `floor_m`; only while lower than `below_agl_m` above home, when given (the approach, the
    /// drop, the climb out: where an unseen wire or tree is).
    Visibility { below_m: f64, at_m: f64, floor_m: f64, below_agl_m: f64 },
}

impl When {
    fn parse(t: Option<&toml::Value>) -> Result<When, String> {
        let Some(t) = t else { return Ok(When::Always) };
        let t = t.as_table().ok_or("when = { ... }")?;
        let g = |k: &str| t.get(k).and_then(num);
        if let Some(above) = g("gust_above_mps") {
            let at = g("at_mps").ok_or("when: gust_above_mps needs at_mps (where the rate is `rate`)")?;
            let cap = g("cap_mps").unwrap_or(at);
            if !(at > above && cap >= at) {
                return Err(format!("when: gust_above_mps {above} < at_mps {at} <= cap_mps {cap}"));
            }
            return Ok(When::Gust { above_mps: above, at_mps: at, cap_mps: cap, below_agl_m: g("below_agl_m").unwrap_or(f64::INFINITY) });
        }
        if let Some(below) = g("visibility_below_m") {
            let at = g("at_m").ok_or("when: visibility_below_m needs at_m (where the rate is `rate`)")?;
            let floor = g("floor_m").unwrap_or(at);
            if !(at < below && floor <= at && floor >= 0.0) {
                return Err(format!("when: visibility_below_m {below} > at_m {at} >= floor_m {floor} >= 0"));
            }
            return Ok(When::Visibility { below_m: below, at_m: at, floor_m: floor, below_agl_m: g("below_agl_m").unwrap_or(f64::INFINITY) });
        }
        Err("when: gust_above_mps or visibility_below_m".into())
    }

    /// The rate's multiple at the cap (1 without conditions).
    fn factor_max(&self) -> f64 {
        match *self {
            When::Always => 1.0,
            When::Gust { above_mps, at_mps, cap_mps, .. } => (cap_mps - above_mps) / (at_mps - above_mps),
            When::Visibility { below_m, at_m, floor_m, .. } => (below_m - floor_m) / (below_m - at_m),
        }
    }

    /// Whether the conditions are the low ones near the ground (a gust read only below a height).
    fn low_gust(&self, agl_m: f64) -> bool {
        matches!(*self, When::Gust { below_agl_m, .. } if below_agl_m.is_finite() && agl_m < below_agl_m)
    }

    /// The rate's multiple in these conditions (0 within the limit, or with no value to read).
    fn factor(&self, wx: &Wx, agl_m: f64) -> f64 {
        match *self {
            When::Always => 1.0,
            When::Gust { above_mps, at_mps, cap_mps, below_agl_m } => {
                if agl_m >= below_agl_m {
                    return 0.0;
                }
                wx.gust_mps.map_or(0.0, |g| ((g.min(cap_mps) - above_mps) / (at_mps - above_mps)).max(0.0))
            }
            When::Visibility { below_m, at_m, floor_m, below_agl_m } => {
                if agl_m >= below_agl_m {
                    return 0.0;
                }
                wx.visibility_m.map_or(0.0, |v| ((below_m - v.max(floor_m)) / (below_m - at_m)).max(0.0))
            }
        }
    }

    fn json(&self) -> Option<Value> {
        match *self {
            When::Always => None,
            When::Gust { above_mps, at_mps, cap_mps, below_agl_m } => Some(json!({
                "gust_above_mps": above_mps, "at_mps": at_mps, "cap_mps": cap_mps,
                "below_agl_m": below_agl_m.is_finite().then_some(below_agl_m),
            })),
            When::Visibility { below_m, at_m, floor_m, below_agl_m } => Some(json!({
                "visibility_below_m": below_m, "at_m": at_m, "floor_m": floor_m,
                "below_agl_m": below_agl_m.is_finite().then_some(below_agl_m),
            })),
        }
    }

    fn describe(&self) -> String {
        match *self {
            When::Always => String::new(),
            When::Gust { above_mps, at_mps, below_agl_m, .. } => {
                let low = if below_agl_m.is_finite() { format!(", below {below_agl_m} m") } else { String::new() };
                format!(" with the gust above {above_mps} m/s{low} (the rate at {at_mps} m/s)")
            }
            When::Visibility { below_m, at_m, below_agl_m, .. } => {
                let low = if below_agl_m.is_finite() { format!(", below {below_agl_m} m") } else { String::new() };
                format!(" in visibility under {below_m} m{low} (the rate at {at_m} m)")
            }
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
    /// Per exposure unit (at the reference conditions, with `when`).
    pub rate: f64,
    /// Drawn at this many times the rate (1: as given).
    pub compress: f64,
    pub source: String,
    pub confidence: String,
    /// What the rate rests on (`measured`, `derived`, `assumed`, `judgement`): an `assumed` or
    /// `judgement` rate is not a real one, and a report of a compressed one says so.
    pub basis: String,
    /// The range a sweep can run (`rate_low`, `rate_high`): data only, logged with the hazard.
    pub rate_low: Option<f64>,
    pub rate_high: Option<f64>,
    /// A per-flight hazard's typical flight, s (module doc).
    pub flight_s: f64,
    pub when: When,
    pub effect: Effect,
    /// From the world's file, not the scenario's.
    pub world: bool,
    /// The release, batch or pack batch it is a property of (none: every vehicle of its platforms),
    /// and the vehicles carrying it once the fleet is known ([`Catalog::with_fleet`]).
    pub tags: Tags,
    pub carriers: Option<Vec<u32>>,
    /// Drawn (`draw`, default true); false: priced by its exposure only, never struck (module doc).
    pub drawn: bool,
}

impl Hazard {
    fn rate_now(&self) -> f64 {
        (self.rate * self.compress).max(0.0)
    }

    /// "the real rate" or "an assumed rate", for a compressed one's report.
    pub fn rate_words(&self) -> &'static str {
        match self.basis.as_str() {
            "assumed" | "judgement" => "an assumed rate",
            _ => "the real rate",
        }
    }

    /// Strikes per second of the vehicle's clock, before thinning (module doc); `vmax` the
    /// vehicle's top speed, m/s. None for one priced, not drawn.
    fn schedule_per_s(&self, vmax: f64) -> f64 {
        if !self.drawn {
            return 0.0;
        }
        let r = self.rate_now() * self.when.factor_max();
        match self.per {
            Per::FlightHour | Per::VehicleHour => r / 3600.0,
            Per::Flight => r / self.flight_s.max(1.0),
            Per::Km => r * vmax.max(0.0) / 1000.0,
        }
    }

    /// The strikes expected at the **real** rate (`rate`, never `rate x compress`) over one step of
    /// `dt` s that moved the vehicle `moved_m`, in conditions that bite with `factor` (1 at the
    /// hazard's reference conditions, [`When::factor`]): what [`VehicleHazards::exposure`] adds up.
    fn expected(&self, dt: f64, moved_m: f64, factor: f64) -> f64 {
        let r = self.rate.max(0.0) * factor.max(0.0);
        match self.per {
            Per::FlightHour | Per::VehicleHour => r * dt / 3600.0,
            Per::Flight => r * dt / self.flight_s.max(1.0),
            Per::Km => r * moved_m.max(0.0) / 1000.0,
        }
    }

    fn json(&self) -> Value {
        let mut h = json!({
            "per": self.per.name(), "rate": self.rate, "compress": self.compress,
            "source": self.source, "confidence": self.confidence, "basis": self.basis,
        });
        if let Some(l) = self.rate_low {
            h["rate_low"] = json!(l);
        }
        if let Some(x) = self.rate_high {
            h["rate_high"] = json!(x);
        }
        if self.per == Per::Flight {
            h["flight_s"] = json!(self.flight_s);
        }
        if let Some(w) = self.when.json() {
            h["when"] = w;
        }
        if self.world {
            h["file"] = json!(WORLD_FILE);
        }
        if self.tags.any() {
            h["carried_by"] = self.tags.json();
        }
        if !self.drawn {
            h["drawn"] = json!(false);
        }
        h
    }
}

/// What a fleet file says a vehicle carries (sim/swarm.py writes it into the manifest): its
/// software release, its airframe batch and its pack batch. A fault or a hazard may name one, so
/// that it is a property of every vehicle carrying it (a defect in a release, a batch of airframes,
/// a lot of cells), not of the vehicles a scenario happens to name.
#[derive(Debug, Clone, Default, PartialEq, Eq)]
pub struct Tags {
    pub release: Option<String>,
    pub batch: Option<String>,
    pub pack_batch: Option<String>,
}

impl Tags {
    fn parse(t: &toml::Table) -> Tags {
        Tags { release: str_of(t, "release"), batch: str_of(t, "batch"), pack_batch: str_of(t, "pack_batch") }
    }

    /// Whether it selects anything.
    pub fn any(&self) -> bool {
        self.release.is_some() || self.batch.is_some() || self.pack_batch.is_some()
    }

    /// Whether a vehicle carrying `v` is selected by these (each one named must match).
    pub fn selects(&self, v: &Tags) -> bool {
        self.any()
            && self.release.as_ref().is_none_or(|r| v.release.as_ref() == Some(r))
            && self.batch.as_ref().is_none_or(|b| v.batch.as_ref() == Some(b))
            && self.pack_batch.as_ref().is_none_or(|p| v.pack_batch.as_ref() == Some(p))
    }

    fn json(&self) -> Value {
        json!({ "release": self.release, "batch": self.batch, "pack_batch": self.pack_batch })
    }
}

/// `[[fault]]`: an effect placed at a time on named vehicles, the `i`-th of `uids` at
/// `at_s + i x spacing_s` (each once it is in the state the effect needs: an aircraft in the air).
/// One that names a `release`, `batch` or `pack_batch` is a property of every vehicle carrying it:
/// after those `uids` names, the others carrying it follow at the same spacing in uid order
/// ([`Catalog::with_fleet`]), so a vehicle left flying meets it and one kept on the ground does not.
#[derive(Debug, Clone)]
pub struct Fault {
    pub id: String,
    pub kind: String,
    /// The cause it is a symptom of, when several faults share one.
    pub cause: Option<String>,
    pub at_s: f64,
    pub uids: Vec<u32>,
    pub spacing_s: f64,
    /// It strikes a vehicle only this far from its home or farther, m (`away_m`, default 0:
    /// wherever it is): one placed to strike on the way, not as it lifts off.
    pub away_m: f64,
    pub effect: Effect,
    /// The release, batch or pack batch it is a property of (none: only the vehicles named).
    pub tags: Tags,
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
    /// The notice that published it (`notice = { ... }`: a NOTAM the operator's picture did not
    /// ingest), by value in the strike's record; None: unpublished (raised after the survey).
    pub notice: Option<Value>,
}

/// A placed fog bank (the bridge's `{ weather = "fog" }` fault): read here too, so the vehicles
/// fly in the visibility the rules read.
#[derive(Debug, Clone)]
pub struct Fog {
    pub lat: f64,
    pub lon: f64,
    pub radius_m: f64,
    pub visibility_m: f64,
    pub from_s: f64,
    pub until_s: f64,
}

/// A drop zone whose gust near the ground is a share of the area's (a courtyard under 1, an open
/// ridge over it): the places file's `gust_exposure`, which the rules read too (rules 38).
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Shelter {
    pub lat: f64,
    pub lon: f64,
    pub factor: f64,
}

/// How near a zone a low aircraft is in its wind, m (the descent and the hover over it).
pub const SHELTER_NEAR_M: f64 = 60.0;

/// The zones with a `gust_exposure` in the dispatch file of the scenario in
/// `FLEETMESH_SCENARIO_DIR` (under `root` when relative); none without one.
pub fn shelters_of_scenario(root: &Path) -> Vec<Shelter> {
    let Some(dir) = std::env::var("FLEETMESH_SCENARIO_DIR").ok().filter(|v| !v.is_empty()).map(std::path::PathBuf::from) else {
        return Vec::new();
    };
    let dir = if dir.is_absolute() { dir } else { root.join(dir) };
    let table = |p: std::path::PathBuf| std::fs::read_to_string(p).ok().and_then(|t| toml::from_str::<toml::Table>(&t).ok());
    let name = table(dir.join("scenario.toml"))
        .and_then(|t| t.get("dispatch").and_then(toml::Value::as_str).map(str::to_string))
        .unwrap_or_else(|| "dispatch.toml".into());
    let Some(doc) = table(dir.join(name)) else { return Vec::new() };
    let num = |z: &toml::Value, k: &str| z.get(k).and_then(|v| v.as_float().or_else(|| v.as_integer().map(|i| i as f64)));
    doc.get("dropzone")
        .and_then(toml::Value::as_array)
        .map(|zs| {
            zs.iter()
                .filter_map(|z| Some(Shelter { lat: num(z, "lat")?, lon: num(z, "lon")?, factor: num(z, "gust_exposure").filter(|f| f.is_finite() && *f >= 0.0)? }))
                .collect()
        })
        .unwrap_or_default()
}

/// The weather where a vehicle truly is, as the bridge's rules read it (delivery_rt.rs
/// `weather_at`): the gust, else the mean wind; the visibility, less in a fog bank.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Wx {
    pub gust_mps: Option<f64>,
    pub visibility_m: Option<f64>,
}

/// The scenario's weather in the truth: its `[weather]` table (the archive, the scripted
/// timeline over it, the baseline where the archive says nothing) and its fog banks, on the
/// scenario's clock.
pub struct Weather {
    store: fleetmesh_weather::Store,
    base_e: Option<f64>,
    base_n: Option<f64>,
    base_vis: Option<f64>,
    /// Scenario unix time at the vehicles' second 0, and scenario seconds per vehicle second.
    epoch: f64,
    rate: f64,
    fogs: Vec<Fog>,
    /// What it was made from, for the log.
    pub about: String,
}

impl std::fmt::Debug for Weather {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("Weather").field("about", &self.about).field("fogs", &self.fogs.len()).finish()
    }
}

#[derive(Debug, Default, serde::Deserialize)]
#[serde(default)]
struct WeatherToml {
    wind_east_mps: Option<f64>,
    wind_north_mps: Option<f64>,
    visibility_m: Option<f64>,
    archive: Option<String>,
    timeline: Vec<fleetmesh_weather::Frame>,
}

impl Weather {
    /// From an events file's `[weather]` table (None without one) and its fog banks: the archive
    /// under `root` unless `FLEETMESH_WEATHER_ARCHIVE=off`, as the bridge reads it.
    fn load(doc: &toml::Table, fogs: Vec<Fog>, root: &Path, epoch: f64, rate: f64) -> Result<Option<Weather>, String> {
        let Some(w) = doc.get("weather") else {
            return Ok((!fogs.is_empty()).then(|| Weather {
                store: fleetmesh_weather::Store::default(),
                base_e: None,
                base_n: None,
                base_vis: None,
                epoch,
                rate,
                fogs,
                about: "fog banks only".into(),
            }));
        };
        let w: WeatherToml = w.clone().try_into().map_err(|e| format!("[weather]: {e}"))?;
        let use_archive = std::env::var("FLEETMESH_WEATHER_ARCHIVE").map_or(true, |v| v != "off");
        let archive = w.archive.clone().filter(|a| use_archive && root.join(a).exists());
        let about = format!(
            "{}{}{}",
            archive.as_ref().map_or_else(|| "no archive".to_string(), |a| format!("archive {a}")),
            if w.timeline.is_empty() { String::new() } else { format!(", {} scripted frames", w.timeline.len()) },
            if fogs.is_empty() { String::new() } else { format!(", {} fog banks", fogs.len()) },
        );
        let mut store = fleetmesh_weather::Store::default();
        let cfg = fleetmesh_weather::Config { archive, archive_sha256: None, timeline: w.timeline };
        store.configure(Some(&cfg), Some(root));
        Ok(Some(Weather { store, base_e: w.wind_east_mps, base_n: w.wind_north_mps, base_vis: w.visibility_m, epoch, rate, fogs, about }))
    }

    /// At a true position, vehicle second `now`.
    pub fn at(&self, lat: f64, lon: f64, now: f64) -> Wx {
        let s = now * self.rate;
        let v = self.store.at(lat, lon, self.epoch + s, s).values;
        let mean = match (v.wind_east_mps, v.wind_north_mps, self.base_e, self.base_n) {
            (Some(e), Some(n), _, _) | (_, _, Some(e), Some(n)) => Some(e.hypot(n)),
            _ => None,
        };
        let gust = match (v.gust_mps, mean) {
            (Some(g), Some(m)) => Some(g.max(m)),
            (g, m) => g.or(m),
        };
        let mut vis = v.visibility_m.or(self.base_vis);
        for f in &self.fogs {
            if s >= f.from_s && s < f.until_s && distance_m(f.lat, f.lon, lat, lon) <= f.radius_m {
                vis = Some(vis.map_or(f.visibility_m, |b| b.min(f.visibility_m)));
            }
        }
        Wx { gust_mps: gust, visibility_m: vis }
    }
}

/// The vehicle-side tables of an events file (and the world's).
#[derive(Debug, Clone, Default)]
pub struct Catalog {
    pub hazards: Vec<Hazard>,
    pub faults: Vec<Fault>,
    pub obstacles: Vec<Obstacle>,
    /// The truth's weather, once [`Catalog::with_weather`] has read it.
    pub weather: Option<Arc<Weather>>,
    /// The parsed events file, for the weather.
    doc: Option<Arc<toml::Table>>,
    fogs: Vec<Fog>,
    /// The drop zones whose gust near the ground is not the area's (the places file's
    /// `gust_exposure`), as the rules read them from rules 38.
    shelters: Vec<Shelter>,
    /// `[recovery] landed_away_s` (the scenario's, else the world's): how long after an aircraft's
    /// failsafe landed it intact away from home a crew has it back at home on a fresh pack, if it
    /// has not flown on by then (vehicle.rs); None: it stays where it landed.
    pub recovery_s: Option<f64>,
}

fn recovery_of(doc: &toml::Table) -> Result<Option<f64>, String> {
    let Some(r) = doc.get("recovery") else { return Ok(None) };
    let s = r.as_table().and_then(|t| t.get("landed_away_s")).and_then(num).ok_or("[recovery] landed_away_s = <seconds>")?;
    if !(s.is_finite() && s > 0.0) {
        return Err(format!("[recovery] landed_away_s {s}: above 0"));
    }
    Ok(Some(s))
}

fn str_of(t: &toml::Table, k: &str) -> Option<String> {
    t.get(k).and_then(toml::Value::as_str).map(str::to_string)
}

fn tables(doc: &toml::Table, k: &str) -> Vec<toml::Table> {
    doc.get(k).and_then(toml::Value::as_array).map(|a| a.iter().filter_map(|v| v.as_table().cloned()).collect()).unwrap_or_default()
}

fn parse_hazards(doc: &toml::Table, world: bool) -> Result<Vec<Hazard>, String> {
    let mut out = Vec::new();
    for (i, t) in tables(doc, "hazard").iter().enumerate() {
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
        let flight_s = t.get("flight_s").and_then(num).unwrap_or(FLIGHT_S);
        if !(flight_s.is_finite() && flight_s > 0.0) {
            return Err(what(format!("flight_s {flight_s}: above 0")));
        }
        if t.contains_key("after_s") {
            return Err(what("after_s is gone: a per-flight hazard strikes on the clock, spread over flight_s (hazard.rs)".into()));
        }
        let drawn = match t.get("draw") {
            None => true,
            Some(v) => v.as_bool().ok_or_else(|| what("draw = true or false".into()))?,
        };
        if !drawn && compress != 1.0 {
            return Err(what(format!("compress {compress} with draw = false: a hazard priced, not drawn, is never compressed")));
        }
        let platforms = t
            .get("platforms")
            .and_then(toml::Value::as_array)
            .map(|a| a.iter().filter_map(|p| p.as_str().map(str::to_string)).collect())
            .unwrap_or_default();
        let when = When::parse(t.get("when")).map_err(what)?;
        out.push(Hazard {
            kind: str_of(t, "type").unwrap_or_else(|| effect.kind().to_string()),
            id,
            platforms,
            per,
            rate,
            compress,
            source: str_of(t, "source").unwrap_or_default(),
            confidence: str_of(t, "confidence").unwrap_or_default(),
            basis: str_of(t, "basis").unwrap_or_else(|| "measured".into()),
            rate_low: t.get("rate_low").and_then(num),
            rate_high: t.get("rate_high").and_then(num),
            flight_s,
            when,
            effect,
            world,
            tags: Tags::parse(t),
            carriers: None,
            drawn,
        });
    }
    Ok(out)
}

impl Catalog {
    /// The vehicle's tables of an events file's text (`[[hazard]]` and `[[fault]]` whose effect is
    /// the vehicle's, every `[[obstacle]]`, the fog banks for the truth's weather); the rest is
    /// left to its readers.
    pub fn parse(text: &str) -> Result<Catalog, String> {
        let doc: toml::Table = toml::from_str(text).map_err(|e| e.to_string())?;
        let mut cat = Catalog { hazards: parse_hazards(&doc, false)?, recovery_s: recovery_of(&doc)?, ..Catalog::default() };
        for (i, t) in tables(&doc, "fault").iter().enumerate() {
            let id = str_of(t, "id").unwrap_or_else(|| format!("fault-{}", i + 1));
            let what = |e: String| format!("fault {id}: {e}");
            let Some(eff) = t.get("effect").and_then(toml::Value::as_table) else { return Err(what("no effect table".into())) };
            // a fog bank: the bridge's, read here for the truth's visibility
            if eff.get("weather").and_then(toml::Value::as_str) == Some("fog") {
                let c = t.get("circle").and_then(toml::Value::as_table);
                let g = |k: &str| c.and_then(|c| c.get(k)).and_then(num);
                if let (Some(lat), Some(lon), Some(r), Some(v)) = (g("lat"), g("lon"), g("radius_m"), eff.get("visibility_m").and_then(num)) {
                    let from = t.get("at_s").and_then(num).unwrap_or(0.0);
                    let until = t.get("duration_s").and_then(num).map_or(f64::INFINITY, |d| from + d);
                    cat.fogs.push(Fog { lat, lon, radius_m: r, visibility_m: v, from_s: from, until_s: until });
                }
                continue;
            }
            let Some(effect) = Effect::from_table(eff).map_err(what)? else { continue };
            let uids: Vec<u32> = t
                .get("uids")
                .and_then(toml::Value::as_array)
                .map(|a| a.iter().filter_map(toml::Value::as_integer).filter_map(|u| u32::try_from(u).ok()).collect())
                .unwrap_or_default();
            let tags = Tags::parse(t);
            if uids.is_empty() && !tags.any() {
                return Err(what("a vehicle's fault names its vehicles (uids = [...]) or what they carry (release, batch, pack_batch)".into()));
            }
            cat.faults.push(Fault {
                kind: str_of(t, "type").unwrap_or_else(|| effect.kind().to_string()),
                cause: str_of(t, "cause"),
                at_s: t.get("at_s").and_then(num).unwrap_or(0.0),
                spacing_s: t.get("spacing_s").and_then(num).unwrap_or(0.0).max(0.0),
                away_m: t.get("away_m").and_then(num).unwrap_or(0.0).max(0.0),
                id,
                uids,
                effect,
                tags,
            });
        }
        for (i, t) in tables(&doc, "obstacle").iter().enumerate() {
            let id = str_of(t, "id").unwrap_or_else(|| format!("obstacle-{}", i + 1));
            let g = |k: &str| t.get(k).and_then(num).ok_or_else(|| format!("obstacle {id}: {k}"));
            cat.obstacles.push(Obstacle {
                lat: g("lat")?,
                lon: g("lon")?,
                radius_m: g("radius_m")?,
                top_m: g("top_m")?,
                from_s: t.get("from_s").and_then(num).unwrap_or(0.0),
                until_s: t.get("until_s").and_then(num),
                notice: t.get("notice").and_then(|n| serde_json::to_value(n).ok()),
                id,
            });
        }
        cat.doc = Some(Arc::new(doc));
        Ok(cat)
    }

    /// The world's hazards (`sim/world-hazards.toml`'s text) under this scenario's: a scenario
    /// hazard with the same id replaces the world's (a rate of 0 turns it off).
    pub fn with_world(mut self, world_text: &str) -> Result<Catalog, String> {
        let doc: toml::Table = toml::from_str(world_text).map_err(|e| format!("{WORLD_FILE}: {e}"))?;
        let world = parse_hazards(&doc, true).map_err(|e| format!("{WORLD_FILE}: {e}"))?;
        let mut all: Vec<Hazard> = world.into_iter().filter(|w| !self.hazards.iter().any(|h| h.id == w.id)).collect();
        all.append(&mut self.hazards);
        self.hazards = all;
        if self.recovery_s.is_none() {
            self.recovery_s = recovery_of(&doc).map_err(|e| format!("{WORLD_FILE}: {e}"))?;
        }
        Ok(self)
    }

    /// The fleet's vehicles and what each carries (its release, airframe batch and pack batch):
    /// each fault that names one is laid on the vehicles carrying it after those it names, in uid
    /// order, and each hazard that names one strikes only them. Without it a fault strikes only the
    /// vehicles it names, and a hazard every vehicle of its platforms.
    pub fn with_fleet(mut self, fleet: &[(u32, Tags)]) -> Catalog {
        let mut sorted: Vec<&(u32, Tags)> = fleet.iter().collect();
        sorted.sort_by_key(|(u, _)| *u);
        for f in &mut self.faults {
            if !f.tags.any() {
                continue;
            }
            for (u, t) in &sorted {
                if f.tags.selects(t) && !f.uids.contains(u) {
                    f.uids.push(*u);
                }
            }
        }
        for h in &mut self.hazards {
            if h.tags.any() {
                h.carriers = Some(sorted.iter().filter(|(_, t)| h.tags.selects(t)).map(|(u, _)| *u).collect());
            }
        }
        self
    }

    /// The truth's weather: the events file's `[weather]` and fog banks, the archive under `root`,
    /// on the scenario clock (`epoch`: scenario unix time at the vehicles' second 0; `rate`:
    /// scenario seconds per vehicle second).
    pub fn with_weather(mut self, root: &Path, epoch: f64, rate: f64) -> Result<Catalog, String> {
        let doc = self.doc.clone().unwrap_or_default();
        self.weather = Weather::load(&doc, self.fogs.clone(), root, epoch, rate)?.map(Arc::new);
        Ok(self)
    }

    /// With the zones whose gust near the ground is not the area's.
    pub fn with_shelters(mut self, shelters: Vec<Shelter>) -> Catalog {
        self.shelters = shelters;
        self
    }

    /// The gust near the ground at a point as a share of the area's: the nearest zone's exposure
    /// within [`SHELTER_NEAR_M`], else 1.
    pub fn low_exposure(&self, lat: f64, lon: f64) -> f64 {
        self.shelters
            .iter()
            .map(|z| (distance_m(z.lat, z.lon, lat, lon), z.factor))
            .filter(|(d, _)| *d <= SHELTER_NEAR_M)
            .min_by(|a, b| a.0.total_cmp(&b.0))
            .map_or(1.0, |(_, f)| f)
    }

    pub fn is_empty(&self) -> bool {
        self.hazards.is_empty() && self.faults.is_empty() && self.obstacles.is_empty()
    }

    /// The tables of a scenario's events file over the world's, with its weather: what the
    /// headless episode and the stand-in engine both read. `world`: the world's file (None: none).
    pub fn load(events: Option<&Path>, world: Option<&Path>, root: &Path, epoch: f64, rate: f64) -> Result<Catalog, String> {
        let mut cat = match events {
            Some(p) => {
                let text = std::fs::read_to_string(p).map_err(|e| format!("{}: {e}", p.display()))?;
                Catalog::parse(&text).map_err(|e| format!("{}: {e}", p.display()))?
            }
            None => Catalog::default(),
        };
        if let Some(w) = world
            && let Ok(text) = std::fs::read_to_string(w)
        {
            cat = cat.with_world(&text)?;
        }
        Ok(cat.with_weather(root, epoch, rate)?.with_shelters(shelters_of_scenario(root)))
    }

    /// The stand-in engine's: the tables of `FLEETMESH_EVENTS` (the scenario's events file, as
    /// scripts/scenario_env.py names it) over the world's (`FLEETMESH_WORLD_HAZARDS`, else
    /// `sim/world-hazards.toml` under `FLEETMESH_ROOT`; `off`: none), with the truth's weather on
    /// the scenario clock (`FLEETMESH_AT`, `FLEETMESH_RATE`), and the seed they are drawn from,
    /// `FLEETMESH_SCENARIO_SEED` (the scenario's own, which the bridge's draws use too); None
    /// when nothing in them is the vehicles'. A file that does not read is an error: a scenario
    /// must not run without the disruptions it names.
    pub fn from_env() -> Result<Option<(Arc<Catalog>, u64)>, String> {
        let var = |k: &str| std::env::var(k).ok().filter(|v| !v.is_empty());
        let root = var("FLEETMESH_ROOT").map_or_else(|| std::path::PathBuf::from("."), std::path::PathBuf::from);
        let events = var("FLEETMESH_EVENTS").map(std::path::PathBuf::from).filter(|p| p.exists());
        let world = match var("FLEETMESH_WORLD_HAZARDS").as_deref() {
            Some("off") => None,
            Some(p) => Some(std::path::PathBuf::from(p)),
            None => Some(root.join(WORLD_FILE)),
        };
        let clock = fleetmesh_space::scenario_clock::from_env().unwrap_or(fleetmesh_space::scenario_clock::ScenarioStart { at: None, rate: 1.0 });
        let epoch = clock.at_unix().unwrap_or(0.0);
        let cat = Catalog::load(events.as_deref(), world.as_deref(), &root, epoch, clock.rate)?;
        if cat.is_empty() {
            return Ok(None);
        }
        let seed = match var("FLEETMESH_SCENARIO_SEED") {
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
                "hazard {} ({}{}): {} per {}{} on {platforms}{}",
                h.id,
                h.kind,
                if h.world { ", the world's" } else { "" },
                h.rate,
                h.per.name(),
                h.when.describe(),
                if !h.drawn {
                    ", priced by its exposure, never drawn".to_string()
                } else if h.compress == 1.0 {
                    String::new()
                } else {
                    format!(", drawn at {} times {}", h.compress, h.rate_words())
                }
            ));
        }
        for f in &self.faults {
            let carried = if f.tags.any() { format!(" (every vehicle carrying {})", f.tags.json()) } else { String::new() };
            out.push(format!("fault {} ({}): vehicles {:?}{carried} from {} s, {} s apart", f.id, f.kind, f.uids, f.at_s, f.spacing_s));
        }
        if let Some(s) = self.recovery_s {
            out.push(format!("recovery: an aircraft landed away is back at home {s} s after it landed, unless it flew on"));
        }
        for o in &self.obstacles {
            out.push(format!("obstacle {}: {:.5},{:.5}, {} m across, {} m tall, from {} s (in the truth only)", o.id, o.lat, o.lon, 2.0 * o.radius_m, o.top_m, o.from_s));
        }
        if let Some(w) = &self.weather {
            out.push(format!("weather in the truth: {}", w.about));
        }
        out
    }
}

/// A vehicle's `hazard_exposure` as the truth carries it: each hazard id's strikes expected at its
/// real rate so far, to six significant figures (rates of 1e-4 a flight-hour give values of 1e-5).
pub fn exposure_json(h: &VehicleHazards) -> Value {
    let mut m = serde_json::Map::new();
    for (id, x) in h.exposure() {
        let v = if x > 0.0 { format!("{x:.6e}").parse::<f64>().unwrap_or(x) } else { 0.0 };
        m.insert(id.to_string(), json!(v));
    }
    Value::Object(m)
}

/// SplitMix64, the bridge's generator: the same stream on every host.
#[derive(Debug, Clone)]
pub struct Rng(u64);

impl Rng {
    fn next(&mut self) -> u64 {
        self.0 = self.0.wrapping_add(0x9E37_79B9_7F4A_7C15);
        mix(self.0)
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

/// SplitMix64's output function (a bijection of u64).
fn mix(mut z: u64) -> u64 {
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    z ^ (z >> 31)
}

/// A stream's seed from the scenario's and the names that key it (each part's bytes in 8-byte
/// words, its length after it, every word folded through the mixer: no two key lists that differ
/// meet but by a 64-bit collision of the mixer's chain). The bridge's `delivery_rt::hash_str`
/// XORed each byte into SplitMix64's counter, where small XORs and the counter's additions
/// cancel: vehicles 10 and 26 drew the same values.
pub fn key(seed: u64, parts: &[&str]) -> u64 {
    let mut h = mix(seed ^ 0xA5A5_5A5A_1234_5678);
    for p in parts {
        for chunk in p.as_bytes().chunks(8) {
            let mut w = [0u8; 8];
            w[..chunk.len()].copy_from_slice(chunk);
            h = mix(h ^ u64::from_le_bytes(w)).wrapping_add(0x9E37_79B9_7F4A_7C15);
        }
        h = mix(h ^ (p.len() as u64) ^ 0xD6E8_FEB8_6659_FD93);
    }
    h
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
    /// How far it truly is from its home, m.
    pub away_m: f64,
}

/// Where a strike comes from, and its own drawn values.
#[derive(Debug, Clone)]
pub struct Origin {
    pub id: String,
    /// The stable type the records use (a hazard's `type`).
    pub kind: String,
    /// The effect's own kind ([`Effect::kind`]; `obstacle_strike` for an obstacle).
    pub effect: &'static str,
    pub cause: Option<String>,
    /// `drawn` (a hazard) or `placed` (a fault, an obstacle).
    pub source: &'static str,
    /// A drawn one's hazard: per, rate, compress, source, confidence, basis.
    pub hazard: Option<Value>,
    /// When it was due on the vehicle's clock (a drawn strike's scheduled time).
    pub due_s: f64,
    /// The conditions it met (a hazard with `when`).
    pub met: Option<Value>,
    /// A published notice of what it struck (an obstacle's `notice`).
    pub notice: Option<Value>,
    values: Rng,
}

impl Origin {
    /// A value drawn for the effect (its duration, a pack's health, a bearing), from the strike's
    /// own stream: the same in every arm.
    pub fn draw(&mut self, r: [f64; 2]) -> f64 {
        self.values.between(r)
    }
}

/// A strike that bit, for what it later leads to (a pack run out, a failsafe's landing).
#[derive(Debug, Clone)]
pub struct Struck {
    pub effect: &'static str,
    pub kind: String,
    pub id: String,
    pub cause: Option<String>,
    pub source: &'static str,
    pub at_s: f64,
}

impl VehicleHazards {
    /// Whether the placed fault `id` is a property of a pack batch (its `pack_batch`): every pack
    /// of the lot carries it, so a swap at the hub, which fits another pack of the same lot, does
    /// not take it away (2026-12-06).
    pub fn of_pack_lot(&self, id: &str) -> bool {
        self.cat.faults.iter().any(|f| f.id == id && f.tags.pack_batch.is_some())
    }

    /// The latest strike whose effect is one of `effects`.
    pub fn last_struck(&self, effects: &[&str]) -> Option<&Struck> {
        self.struck_by.iter().rev().find(|s| effects.contains(&s.effect))
    }
}

/// What the vehicle must act on or log.
#[derive(Debug, Clone)]
pub enum Event {
    /// A strike that bites.
    Effect(Effect, Origin),
    /// It hit an obstacle.
    Obstacle(Origin),
    /// A drawn strike that found the vehicle not in the state it needs (on the ground): logged,
    /// nothing acts.
    Miss(Origin, &'static str),
    /// An effect with a duration ends.
    End(Origin),
}

/// A hazard's strikes on one vehicle: its own stream, the next one due.
#[derive(Debug, Clone)]
struct Stream {
    hazard: usize,
    rng: Rng,
    per_s: f64,
    next_at: f64,
    /// The strike's thinning draw and its values' seed, drawn with its time.
    u: f64,
    values: u64,
    /// Put right by an inspection (a release's or batch's hazard): no more strikes, no exposure.
    cleared: bool,
}

impl Stream {
    fn new(hazard: usize, seed: u64, id: &str, uid: u32, per_s: f64) -> Stream {
        let mut s = Stream { hazard, rng: Rng(key(seed, &["hazard", id, &uid.to_string()])), per_s, next_at: f64::INFINITY, u: 0.0, values: 0, cleared: false };
        s.advance(0.0);
        s
    }

    /// The next strike after `from`: its time, its thinning draw, its values' seed, in that order.
    fn advance(&mut self, from: f64) {
        if self.per_s <= 0.0 || !self.per_s.is_finite() {
            self.next_at = f64::INFINITY;
            return;
        }
        self.next_at = from + self.rng.exp1() / self.per_s;
        self.u = self.rng.unit();
        self.values = self.rng.next();
    }
}

/// One vehicle's disruptions: its draws and what is acting on it now.
#[derive(Debug, Clone)]
pub struct VehicleHazards {
    cat: Arc<Catalog>,
    uid: u32,
    seed: u64,
    /// Its top speed, m/s (a per-km hazard's schedule).
    vmax: f64,
    streams: Vec<Stream>,
    /// Placed faults on this vehicle not yet acted: (from when, fault index).
    placed: Vec<(f64, usize)>,
    obstacle_hit: bool,
    /// Effects with a duration, until when.
    ongoing: Vec<(f64, Origin)>,
    // ---- acting now ----
    /// Propulsion gone (motor loss, an upset, a false landing, a strike): the vehicle is unpowered.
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
    /// Every strike that bit, oldest first: what a coming down it led to is charged to.
    pub struck_by: Vec<Struck>,
    /// Each stream's strikes expected at its hazard's real rate so far (2026-12-06, the measures'
    /// risk by exposure): the same thinning as the draws (in the state the hazard needs, in the
    /// conditions it names), never compressed, whether or not a strike landed.
    exposure: Vec<f64>,
}

impl VehicleHazards {
    /// The hazards, faults and obstacles of `cat` that can touch vehicle `uid` (a `platform`,
    /// top speed `vmax` m/s), drawn from `seed`; None when none can.
    pub fn new(cat: Arc<Catalog>, seed: u64, uid: u32, platform: &str, vmax: f64) -> Option<VehicleHazards> {
        let streams: Vec<Stream> = cat
            .hazards
            .iter()
            .enumerate()
            .filter(|(_, h)| h.platforms.is_empty() || h.platforms.iter().any(|p| p == platform))
            // one that is a property of a release or a batch: only the vehicles carrying it (none
            // known: none)
            .filter(|(_, h)| !h.tags.any() || h.carriers.as_ref().is_some_and(|c| c.contains(&uid)))
            .map(|(i, h)| Stream::new(i, seed, &h.id, uid, h.schedule_per_s(vmax)))
            .collect();
        let placed: Vec<(f64, usize)> = cat
            .faults
            .iter()
            .enumerate()
            .filter_map(|(i, f)| f.uids.iter().position(|u| *u == uid).map(|k| (f.at_s + k as f64 * f.spacing_s, i)))
            .collect();
        if streams.is_empty() && placed.is_empty() && cat.obstacles.is_empty() {
            return None;
        }
        let exposure = vec![0.0; streams.len()];
        Some(VehicleHazards {
            exposure,
            cat,
            uid,
            seed,
            vmax,
            streams,
            placed,
            obstacle_hit: false,
            ongoing: Vec::new(),
            down: false,
            parachute: false,
            dropout_until: f64::NEG_INFINITY,
            degrade: None,
            spoof: None,
            records: Vec::new(),
            struck: Vec::new(),
            struck_by: Vec::new(),
        })
    }

    /// How long after a failsafe landed it intact away from home a crew has it back (the
    /// catalog's `[recovery]`); None: it stays where it landed.
    pub fn recovery_s(&self) -> Option<f64> {
        self.cat.recovery_s
    }

    /// The truth's weather where the vehicle is (none without a `[weather]` table).
    pub fn weather(&self, lat: f64, lon: f64, now: f64) -> Option<Wx> {
        self.cat.weather.as_ref().map(|w| w.at(lat, lon, now))
    }

    /// The weather a hazard reads: for a gust read only near the ground, the gust by the exposure
    /// of the zone the vehicle is low over (a sheltered doorstep, an open kerb).
    fn low(&self, when: &When, mut wx: Wx, s: &Status) -> Wx {
        if when.low_gust(s.agl_m) && !self.cat.shelters.is_empty() {
            let f = self.cat.low_exposure(s.lat, s.lon);
            wx.gust_mps = wx.gust_mps.map(|g| g * f);
        }
        wx
    }

    fn origin_of_hazard(&self, i: usize, due: f64, values: u64, met: Option<Value>) -> Origin {
        let h = &self.cat.hazards[i];
        Origin {
            id: h.id.clone(),
            kind: h.kind.clone(),
            effect: h.effect.kind(),
            cause: None,
            source: "drawn",
            hazard: Some(h.json()),
            due_s: due,
            met,
            notice: None,
            values: Rng(values),
        }
    }

    /// Each hazard's strikes expected at its real rate on this vehicle so far, by hazard id (the
    /// truth's `hazard_exposure`): the risk taken, which a strike landing or not does not change.
    pub fn exposure(&self) -> Vec<(&str, f64)> {
        self.streams.iter().zip(&self.exposure).map(|(st, x)| (self.cat.hazards[st.hazard].id.as_str(), *x)).collect()
    }

    /// Add this step's expected strikes at the real rate to each stream's exposure: in the state its
    /// hazard needs, times how hard its conditions bite where the vehicle truly is.
    fn accrue(&mut self, now: f64, s: &Status) {
        if s.dt <= 0.0 {
            return;
        }
        let mut wx: Option<Wx> = None;
        for k in 0..self.streams.len() {
            let h = &self.cat.hazards[self.streams[k].hazard];
            let in_state = s.in_flight || (h.per == Per::VehicleHour && !h.effect.needs_flight());
            if !in_state || self.streams[k].cleared {
                continue;
            }
            let factor = if h.when == When::Always {
                1.0
            } else {
                let w = *wx.get_or_insert_with(|| self.cat.weather.as_ref().map(|w| w.at(s.lat, s.lon, now)).unwrap_or_default());
                h.when.factor(&self.low(&h.when, w, s), s.agl_m)
            };
            let x = h.expected(s.dt, s.moved_m, factor);
            self.exposure[k] += x;
        }
    }

    /// One step at vehicle second `now`: the strikes due, the misses, the ends.
    pub fn tick(&mut self, now: f64, s: &Status) -> Vec<Event> {
        self.accrue(now, s);
        let mut out = Vec::new();
        // the drawn strikes due, each judged against the vehicle's state now
        for k in 0..self.streams.len() {
            while self.streams[k].next_at <= now {
                let (i, due, u, values) = (self.streams[k].hazard, self.streams[k].next_at, self.streams[k].u, self.streams[k].values);
                self.streams[k].advance(due);
                let h = &self.cat.hazards[i];
                let in_state = s.in_flight || (h.per == Per::VehicleHour && !h.effect.needs_flight());
                if !in_state {
                    // a strike on a vehicle on the ground: the same strike another arm meets in
                    // flight. A conditional one is not logged (its conditions were not read)
                    if h.when == When::Always {
                        out.push(Event::Miss(self.origin_of_hazard(i, due, values, None), "not in flight"));
                    }
                    continue;
                }
                let mut q = 1.0;
                if h.per == Per::Km && self.vmax > 0.0 && s.dt > 0.0 {
                    q *= (s.moved_m / s.dt / self.vmax).clamp(0.0, 1.0);
                }
                let mut met = None;
                if h.when != When::Always {
                    let wx = self.low(&h.when, self.weather(s.lat, s.lon, now).unwrap_or_default(), s);
                    q *= h.when.factor(&wx, s.agl_m) / h.when.factor_max();
                    met = Some(json!({
                        "gust_mps": wx.gust_mps.map(|g| (g * 10.0).round() / 10.0),
                        "visibility_m": wx.visibility_m.map(f64::round),
                        "agl_m": (s.agl_m * 10.0).round() / 10.0,
                    }));
                }
                if u < q {
                    let effect = h.effect.clone();
                    out.push(Event::Effect(effect, self.origin_of_hazard(i, due, values, met)));
                }
            }
        }
        // placed faults, each once the vehicle is in the state it needs
        let mut k = 0;
        while k < self.placed.len() {
            let (from, i) = self.placed[k];
            let f = &self.cat.faults[i];
            if now >= from && (!f.effect.needs_flight() || s.in_flight) && s.away_m >= f.away_m {
                let values = Rng(key(self.seed, &["fault", &f.id, &self.uid.to_string()]));
                out.push(Event::Effect(
                    f.effect.clone(),
                    Origin {
                        id: f.id.clone(),
                        kind: f.kind.clone(),
                        effect: f.effect.kind(),
                        cause: f.cause.clone(),
                        source: "placed",
                        hazard: None,
                        due_s: from,
                        met: None,
                        notice: None,
                        values,
                    },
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
                    out.push(Event::Obstacle(Origin {
                        id: o.id.clone(),
                        kind: "obstacle_strike".into(),
                        effect: "obstacle_strike",
                        cause: None,
                        source: "placed",
                        hazard: None,
                        due_s: now,
                        met: None,
                        notice: o.notice.clone(),
                        values: Rng(0),
                    }));
                    break;
                }
            }
        }
        // effects with a duration that are over
        let mut k = 0;
        while k < self.ongoing.len() {
            if now >= self.ongoing[k].0 {
                let (_, o) = self.ongoing.remove(k);
                out.push(Event::End(o));
            } else {
                k += 1;
            }
        }
        out
    }

    /// An effect with a duration (a dropout, a degraded or spoofed receiver) runs until `until`:
    /// its end is logged then.
    pub fn lasts(&mut self, until: f64, origin: &Origin) {
        self.ongoing.push((until, origin.clone()));
    }

    /// Keep the record of a strike, a miss or an end (the vehicle's
    /// [`crate::vehicle::Vehicle`] calls this once it has acted on it), and a strike's effect as
    /// one that struck it.
    pub fn record(&mut self, phase: &str, origin: &Origin, now: f64, callsign: &str, s: &Status, effect: Value) {
        if phase == "strike" {
            self.struck.push(origin.kind.clone());
            self.struck_by.push(Struck {
                effect: origin.effect,
                kind: origin.kind.clone(),
                id: origin.id.clone(),
                cause: origin.cause.clone(),
                source: origin.source,
                at_s: now,
            });
        }
        let mut r = json!({
            "id": origin.id,
            "type": origin.kind,
            "source": origin.source,
            "where": "vehicle",
            "phase": phase,
            "t_s": (now * 10.0).round() / 10.0,
            "uid": self.uid,
            "callsign": callsign,
            "lat": (s.lat * 1e6).round() / 1e6,
            "lon": (s.lon * 1e6).round() / 1e6,
            "agl_m": (s.agl_m * 10.0).round() / 10.0,
            "in_flight": s.in_flight,
            "effect": effect,
        });
        if origin.source == "drawn" {
            r["due_s"] = json!((origin.due_s * 10.0).round() / 10.0);
        }
        if let Some(c) = &origin.cause {
            r["cause"] = json!(c);
        }
        if let Some(m) = &origin.met {
            r["met"] = m.clone();
        }
        if let Some(n) = &origin.notice {
            r["notice"] = n.clone();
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

    /// Inspected on the ground (2026-12-06): the placed faults still waiting on this vehicle that
    /// its release or airframe batch carries (a software or build fault: rolled back or put right
    /// by the inspection) are cleared and recorded (`phase = "inspected"`); a pack lot's is not (a
    /// swap or a recovery fits another pack of the lot). From 2026-12-07 a drawn hazard its release
    /// or batch carries is put right the same way: its stream on this vehicle draws no more and
    /// accrues no more exposure. A hazard every vehicle carries (a part's own random failure) is
    /// not: no inspection finds the next one. Returns the ids cleared.
    pub fn inspected(&mut self, now: f64, callsign: &str) -> Vec<String> {
        let cat = self.cat.clone();
        let mut cleared = Vec::new();
        self.placed.retain(|&(_, i)| {
            let f = &cat.faults[i];
            let carrier = f.tags.release.is_some() || f.tags.batch.is_some();
            if carrier {
                cleared.push(f.id.clone());
            }
            !carrier
        });
        for id in &cleared {
            let f = cat.faults.iter().find(|f| &f.id == id).expect("listed");
            self.records.push(json!({
                "id": id, "type": f.kind, "source": "placed", "where": "vehicle", "phase": "inspected",
                "t_s": (now * 10.0).round() / 10.0, "uid": self.uid, "callsign": callsign, "cause": f.cause,
                "effect": { "cleared": "inspected on the ground: what its release or batch carried is put right" },
            }));
        }
        for st in &mut self.streams {
            let h = &cat.hazards[st.hazard];
            if st.cleared || !(h.tags.release.is_some() || h.tags.batch.is_some()) {
                continue;
            }
            st.cleared = true;
            st.next_at = f64::INFINITY;
            cleared.push(h.id.clone());
            self.records.push(json!({
                "id": h.id, "type": h.kind, "source": "drawn", "where": "vehicle", "phase": "inspected",
                "t_s": (now * 10.0).round() / 10.0, "uid": self.uid, "callsign": callsign,
                "carried_by": h.tags.json(),
                "effect": { "cleared": "inspected on the ground: what its release or batch carried is put right" },
            }));
        }
        cleared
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
flight_s = 300
source = "test"
effect = { link = "dropout", duration_s = [10, 20] }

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

    fn events() -> String {
        EVENTS.to_string()
    }

    #[test]
    fn the_vehicles_tables_are_read_and_the_rest_left_to_their_readers() {
        let cat = Catalog::parse(&events()).expect("parses");
        assert_eq!(cat.hazards.len(), 2, "link and motor; the delivery one is the bridge's");
        assert_eq!(cat.faults.len(), 1, "the false landing; the hub outage is the bridge's");
        assert_eq!(cat.faults[0].kind, "common_mode");
        assert_eq!(cat.obstacles.len(), 1);
        assert_eq!(cat.hazards[1].compress, 10_000.0);
        // the world's hazards under the scenario's: the scenario's id wins
        let world = "[[hazard]]\nid = \"motor\"\nper = \"flight_hour\"\nrate = 1.0\neffect = { vehicle = \"motor_loss\" }\n\
                     [[hazard]]\nid = \"wind\"\nper = \"flight_hour\"\nrate = 0.1\nwhen = { gust_above_mps = 11, at_mps = 15, cap_mps = 20 }\neffect = { vehicle = \"upset\" }\n";
        let both = Catalog::parse(&events()).and_then(|c| c.with_world(world)).expect("parses");
        assert_eq!(both.hazards.len(), 3);
        assert_eq!(both.hazards.iter().find(|h| h.id == "motor").map(|h| h.rate), Some(3.0e-4));
        assert!(both.hazards.iter().any(|h| h.id == "wind" && h.world));
    }

    fn flying(dt: f64) -> Status {
        Status { in_flight: true, airborne: true, lat: 37.81, lon: -122.45, agl_m: 60.0, moved_m: 12.0 * dt, dt, away_m: 0.0 }
    }

    /// (uid, tenth of a second, type, id, phase) of every event of `hs` over `secs` at 10 Hz,
    /// each vehicle flying when `flying(uid, t)`.
    fn run(cat: &Arc<Catalog>, seed: u64, secs: f64, fly: impl Fn(u32, f64) -> bool) -> Vec<(u32, i64, String, String)> {
        let mut out = Vec::new();
        for uid in 1..=40u32 {
            let mut h = VehicleHazards::new(cat.clone(), seed, uid, "delivery_drone", 15.0).expect("selected");
            let mut now = 0.0;
            while now < secs {
                now += 0.1;
                let s = if fly(uid, now) { flying(0.1) } else { Status { dt: 0.1, ..Status::default() } };
                for e in h.tick(now, &s) {
                    let (o, phase) = match &e {
                        Event::Effect(_, o) => (o, "strike"),
                        Event::Obstacle(o) => (o, "obstacle"),
                        Event::Miss(o, _) => (o, "miss"),
                        Event::End(o) => (o, "end"),
                    };
                    out.push((uid, (o.due_s * 10.0).round() as i64, o.kind.clone(), phase.to_string()));
                }
            }
        }
        out
    }

    #[test]
    fn draws_are_repeatable_by_seed_and_keep_their_rates() {
        let cat = Arc::new(Catalog::parse(&events()).expect("parses"));
        // 40 vehicles flying 3,000 s each: 33.3 flight hours
        let (a, b, c) = (run(&cat, 11, 3000.0, |_, _| true), run(&cat, 11, 3000.0, |_, _| true), run(&cat, 12, 3000.0, |_, _| true));
        assert_eq!(a, b, "the same seed draws the same day");
        assert_ne!(a, c, "another seed another day");
        // 0.5 per 300 s flight: 400 flights' worth
        let links = a.iter().filter(|s| s.2 == "link_loss" && s.3 == "strike").count();
        assert!((150..250).contains(&links), "{links} link losses in 400 flights' worth at 0.5");
        // 3 per flight hour (3e-4 x 10,000)
        let motors = a.iter().filter(|s| s.2 == "motor_loss" && s.3 == "strike").count();
        assert!((60..150).contains(&motors), "{motors} motor losses in 33 flight hours at 3 per hour");
        assert!(a.iter().any(|s| s.2 == "common_mode" && s.0 == 5), "the placed fault on vehicle 5");
    }

    /// The truth's `hazard_exposure`: each hazard's strikes expected at its real rate, never the
    /// compressed one, in flight only, whatever was drawn.
    #[test]
    fn exposure_is_the_real_rate_over_the_flying_whatever_the_compression() {
        let cat = Arc::new(Catalog::parse(&events()).expect("parses"));
        let mut h = VehicleHazards::new(cat, 11, 7, "delivery_drone", 15.0).expect("selected");
        // an hour in the air at 10 Hz, then an hour on the ground
        let mut now = 0.0;
        while now < 7200.0 {
            now += 0.1;
            let s = if now <= 3600.0 { flying(0.1) } else { Status { dt: 0.1, ..Status::default() } };
            h.tick(now, &s);
        }
        let x: std::collections::BTreeMap<&str, f64> = h.exposure().into_iter().collect();
        // 3e-4 a flight hour, drawn at 10,000 times: the exposure is the real 3e-4
        assert!((x["motor"] - 3.0e-4).abs() < 1e-6, "{}", x["motor"]);
        // 0.5 per 300 s flight: 6 flights' worth in the hour
        assert!((x["link-loss"] - 6.0).abs() < 1e-3, "{}", x["link-loss"]);
        let j = exposure_json(&h);
        assert!(j["motor"].as_f64().is_some_and(|v| (v - 3.0e-4).abs() < 1e-9));
    }

    /// Common random numbers: two arms that keep different vehicles on the ground meet the same
    /// strikes at the same times; one on the ground misses it and says so.
    #[test]
    fn two_arms_of_one_seed_meet_the_same_strikes() {
        let cat = Arc::new(Catalog::parse(&events()).expect("parses"));
        let busy = run(&cat, 11, 3000.0, |_, _| true);
        // the other arm grounds the even vehicles for the second half
        let idle = run(&cat, 11, 3000.0, |uid, t| uid % 2 == 1 || t < 1500.0);
        let due = |v: &Vec<(u32, i64, String, String)>| -> Vec<(u32, i64, String)> {
            v.iter().filter(|s| s.3 == "strike" || s.3 == "miss").filter(|s| s.2 != "common_mode").map(|s| (s.0, s.1, s.2.clone())).collect()
        };
        assert_eq!(due(&busy), due(&idle), "the same strikes due at the same times on the same vehicles");
        let missed: Vec<_> = idle.iter().filter(|s| s.3 == "miss").collect();
        assert!(!missed.is_empty() && missed.iter().all(|s| s.0 % 2 == 0 && s.1 >= 15_000), "only the grounded ones miss");
    }

    #[test]
    fn no_two_vehicles_or_hazards_share_a_stream() {
        let mut firsts = std::collections::BTreeSet::new();
        for id in ["link-loss", "gnss-degraded", "motor-loss", "weak-pack", "wind-upset", "fog-strike"] {
            for u in 1..=5000u32 {
                firsts.insert(Rng(key(11, &["hazard", id, &u.to_string()])).next());
            }
        }
        assert_eq!(firsts.len(), 6 * 5000, "every (hazard, vehicle) its own stream");
        // the bridge's collision: "hazards:10" and "hazards:26"
        assert_ne!(key(11, &["hazards:10"]), key(11, &["hazards:26"]));
        assert_ne!(key(11, &["ab", "c"]), key(11, &["a", "bc"]), "parts are kept apart");
    }

    #[test]
    fn a_wind_hazard_rises_with_the_gust_and_bites_only_beyond_the_limit() {
        let w = When::Gust { above_mps: 11.0, at_mps: 15.0, cap_mps: 20.0, below_agl_m: f64::INFINITY };
        let wx = |g: f64| Wx { gust_mps: Some(g), visibility_m: Some(10_000.0) };
        assert_eq!(w.factor(&wx(9.0), 60.0), 0.0);
        assert!((w.factor(&wx(13.0), 60.0) - 0.5).abs() < 1e-9);
        assert!((w.factor(&wx(15.0), 60.0) - 1.0).abs() < 1e-9);
        assert!((w.factor(&wx(30.0), 60.0) - w.factor_max()).abs() < 1e-9, "capped");
        let v = When::Visibility { below_m: 1500.0, at_m: 800.0, floor_m: 0.0, below_agl_m: 30.0 };
        let fog = Wx { gust_mps: None, visibility_m: Some(800.0) };
        assert!((v.factor(&fog, 10.0) - 1.0).abs() < 1e-9);
        assert_eq!(v.factor(&fog, 60.0), 0.0, "only low down");
        // a gust read only near the ground: the zone's exposure scales it, within reach of the zone
        let cat = Catalog::default().with_shelters(vec![Shelter { lat: 37.80, lon: -122.44, factor: 0.55 }]);
        assert_eq!(cat.low_exposure(37.80, -122.44), 0.55);
        assert_eq!(cat.low_exposure(37.81, -122.44), 1.0, "a kilometre off");
        let low = When::Gust { above_mps: 8.0, at_mps: 10.0, cap_mps: 16.0, below_agl_m: 30.0 };
        assert!(low.low_gust(10.0) && !low.low_gust(40.0) && !w.low_gust(10.0));
        // the scripted gust in the truth, as the rules read it
        let text = "[weather]\nwind_east_mps = 3.0\nwind_north_mps = 0.5\nvisibility_m = 12000\n\
                    [[weather.timeline]]\nat_s = 0.0\nvalues = { gust_mps = 7.0 }\n[[weather.timeline]]\nat_s = 100.0\nvalues = { gust_mps = 17.0 }\n\
                    [[fault]]\nid = \"stratus\"\ntype = \"fog\"\nat_s = 40\nduration_s = 100\ncircle = { lat = 37.80, lon = -122.44, radius_m = 1000 }\neffect = { weather = \"fog\", visibility_m = 700.0 }\n\
                    [[hazard]]\nid = \"wind\"\nper = \"flight_hour\"\nrate = 600\nwhen = { gust_above_mps = 11, at_mps = 15, cap_mps = 20 }\neffect = { vehicle = \"upset\" }\n";
        let cat = Arc::new(Catalog::parse(text).and_then(|c| c.with_weather(Path::new("."), 0.0, 1.0)).expect("parses"));
        let wx = cat.weather.as_ref().expect("weather");
        assert_eq!(wx.at(37.80, -122.44, 50.0).gust_mps, Some(12.0));
        assert_eq!(wx.at(37.80, -122.44, 50.0).visibility_m, Some(700.0), "in the fog bank");
        assert_eq!(wx.at(37.90, -122.44, 50.0).visibility_m, Some(12_000.0), "outside it");
        // 600 per flight hour at 15 m/s: in the calm first half almost nothing, past the limit plenty
        let mut h = VehicleHazards::new(cat, 11, 1, "delivery_drone", 15.0).expect("selected");
        let (mut calm, mut windy, mut now) = (0, 0, 0.0);
        while now < 200.0 {
            now += 0.1;
            for e in h.tick(now, &Status { lat: 37.80, lon: -122.44, ..flying(0.1) }) {
                if matches!(e, Event::Effect(Effect::Upset { .. }, _)) {
                    if now < 35.0 { calm += 1 } else if now > 110.0 { windy += 1 }
                }
            }
        }
        assert_eq!(calm, 0, "a gust of 7 to 10.5 m/s is within the limit");
        assert!(windy > 0, "a gust of 17 m/s is past it");
    }

    /// A hazard priced, not drawn (`draw = false`): its exposure rises with the visibility below the
    /// limit as a drawn one's would, and it never strikes or misses, however high its rate.
    #[test]
    fn a_hazard_priced_not_drawn_has_exposure_and_no_strike() {
        let text = "[weather]\nwind_east_mps = 3.0\nwind_north_mps = 0.5\nvisibility_m = 3000\n\
                    [[hazard]]\nid = \"unseen\"\nper = \"flight_hour\"\nrate = 600\ndraw = false\n\
                    when = { visibility_below_m = 8000, at_m = 5000, floor_m = 5000 }\neffect = { vehicle = \"obstacle_strike\" }\n";
        let cat = Arc::new(Catalog::parse(text).and_then(|c| c.with_weather(Path::new("."), 0.0, 1.0)).expect("parses"));
        assert!(!cat.hazards[0].drawn);
        assert_eq!(cat.hazards[0].json()["drawn"], json!(false));
        let mut h = VehicleHazards::new(cat, 11, 1, "delivery_drone", 15.0).expect("selected");
        let (mut events, mut now) = (0, 0.0);
        while now < 360.0 {
            now += 0.1;
            events += h.tick(now, &flying(0.1)).len();
        }
        assert_eq!(events, 0, "never drawn");
        // under the reference (3,000 m against 5,000), held at the floor: the full 600 an hour, 0.1 h
        let x: std::collections::BTreeMap<&str, f64> = h.exposure().into_iter().collect();
        assert!((x["unseen"] - 60.0).abs() < 0.1, "{}", x["unseen"]);
        let bad = "[[hazard]]\nid = \"x\"\nper = \"flight_hour\"\nrate = 1\ndraw = false\ncompress = 10\neffect = { vehicle = \"obstacle_strike\" }\n";
        assert!(Catalog::parse(bad).is_err(), "a hazard never drawn is never compressed");
    }

    #[test]
    fn a_placed_fault_waits_for_flight_and_an_obstacle_strikes_once() {
        let cat = Arc::new(Catalog::parse(&events()).expect("parses"));
        let mut h = VehicleHazards::new(cat, 1, 3, "delivery_boat", 5.0).expect("selected");
        // on the ground at 60 s: the false landing waits
        assert!(h.tick(61.0, &Status { dt: 0.1, ..Status::default() }).iter().all(|s| !matches!(s, Event::Effect(Effect::FalseLanding, _))));
        let s = Status { lat: 37.80, lon: -122.44, ..flying(0.1) };
        let got = h.tick(62.0, &s);
        assert!(got.iter().any(|s| matches!(s, Event::Effect(Effect::FalseLanding, _))), "in the air now");
        assert!(got.iter().any(|s| matches!(s, Event::Obstacle(_))), "inside the crane, below its top");
        assert!(!h.tick(62.1, &s).iter().any(|s| matches!(s, Event::Obstacle(_))), "once");
    }

    #[test]
    fn a_fault_of_a_release_strikes_every_carrier_in_turn_and_a_lot_hazard_only_its_own() {
        let text = "[[fault]]\nid = \"cm\"\nrelease = \"4.2.1\"\nuids = [3]\nat_s = 50\nspacing_s = 90\neffect = { vehicle = \"false_landing\" }\n\
                    [[hazard]]\nid = \"lot\"\npack_batch = \"PB-1\"\nper = \"flight_hour\"\nrate = 1.0\neffect = { vehicle = \"battery_gap\", health = 0.5 }\n\
                    [recovery]\nlanded_away_s = 600\n";
        let tag = |r: &str, p: &str| Tags { release: Some(r.into()), batch: None, pack_batch: Some(p.into()) };
        let fleet = [(1, tag("4.2.1", "PB-1")), (2, tag("4.1.9", "PB-1")), (3, tag("4.2.1", "PB-2")), (4, tag("4.2.1", "PB-2"))];
        let cat = Catalog::parse(text).expect("parses").with_fleet(&fleet);
        assert_eq!(cat.faults[0].uids, vec![3, 1, 4], "the one named, then the other carriers in uid order");
        assert_eq!(cat.hazards[0].carriers, Some(vec![1, 2]));
        assert_eq!(cat.recovery_s, Some(600.0));
        let cat = Arc::new(cat);
        // the third carrier's turn is 50 + 2 x 90 s, once in the air
        let mut four = VehicleHazards::new(cat.clone(), 1, 4, "delivery_drone", 12.0).expect("a carrier");
        assert!(!four.tick(229.0, &flying(0.1)).iter().any(|s| matches!(s, Event::Effect(Effect::FalseLanding, _))));
        assert!(four.tick(231.0, &Status { dt: 0.1, ..Status::default() }).iter().all(|s| !matches!(s, Event::Effect(Effect::FalseLanding, _))), "kept on the ground: not yet");
        assert!(four.tick(400.0, &flying(0.1)).iter().any(|s| matches!(s, Event::Effect(Effect::FalseLanding, _))), "flown later: it meets it");
        // 2026-12-06: inspected on the ground before it flies again, it never meets it
        let mut inspected = VehicleHazards::new(cat.clone(), 1, 4, "delivery_drone", 12.0).expect("a carrier");
        assert!(inspected.tick(231.0, &Status { dt: 0.1, ..Status::default() }).is_empty());
        assert_eq!(inspected.inspected(240.0, "DRONE 4"), vec!["cm".to_string()]);
        assert!(!inspected.tick(400.0, &flying(0.1)).iter().any(|s| matches!(s, Event::Effect(Effect::FalseLanding, _))), "put right");
        assert!(inspected.take_records().iter().any(|r| r["phase"] == "inspected" && r["id"] == "cm"));
        // 2026-12-07: a drawn hazard of a release or batch is put right too, a pack lot's is not
        let text = "[[hazard]]\nid = \"rel\"\nrelease = \"4.2.1\"\nper = \"flight_hour\"\nrate = 1.0\neffect = { vehicle = \"false_landing\" }\n\
                    [[hazard]]\nid = \"lot\"\npack_batch = \"PB-1\"\nper = \"flight_hour\"\nrate = 1.0\neffect = { vehicle = \"battery_gap\", health = 0.5 }\n";
        let drawn = Arc::new(Catalog::parse(text).expect("parses").with_fleet(&fleet));
        let mut one = VehicleHazards::new(drawn, 1, 1, "delivery_drone", 12.0).expect("a carrier of both");
        assert_eq!(one.inspected(10.0, "DRONE 1"), vec!["rel".to_string()]);
        one.tick(36_000.0, &flying(1.0));
        let x: Vec<(&str, f64)> = one.exposure();
        assert_eq!(x.iter().find(|(id, _)| *id == "rel").map(|(_, v)| *v), Some(0.0), "no exposure once put right");
        assert!(x.iter().find(|(id, _)| *id == "lot").is_some_and(|(_, v)| *v > 0.0), "the lot's still accrues");
        // vehicle 3 carries no PB-1 pack: the lot's hazard draws nothing for it
        let three = VehicleHazards::new(cat, 1, 3, "delivery_drone", 12.0).expect("the fault's");
        assert!(three.streams.is_empty());
        // a fault naming neither vehicles nor what they carry is refused
        assert!(Catalog::parse("[[fault]]\nid = \"x\"\nat_s = 1\neffect = { vehicle = \"false_landing\" }\n").is_err());
    }
}
