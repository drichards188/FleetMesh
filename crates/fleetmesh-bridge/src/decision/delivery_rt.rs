//! The delivery runtime: what makes deliveries happen in a run (docs/design/dispatch.md).
//!
//! A scenario (`FLEETMESH_SCENARIO_DIR`: `scenario.toml`, `dispatch.toml`, `events.toml`) gives the
//! run its parcels and its scripted conditions. Once a second [`Decision::delivery_step`]
//!
//! 1. releases the parcels whose time has come, and feeds the rules what the bridge does not
//!    measure itself: the weather at the hubs, the drop zones and the vehicles (the weather crate's
//!    archive and scripted gusts, tidewater's tide and current; each sample is a [`WxFact`] and
//!    the decisions log it by value), a drop zone's observation (scripted, or seeded per zone),
//!    and the link predicted along a vehicle's trip, main and backup;
//! 2. follows the orders it has proposed (a pickup, a deliver, a return to the hub, a battery
//!    swap) and moves the parcels and the vehicles on: loaded, delivered, free again;
//! 3. runs the greedy assigner ([`fleetmesh_decide::dispatch::assign_under`]) every `tick_s` and
//!    proposes the first order of each assignment as the agent `dispatcher`, through the same port
//!    as any agent's proposal: policy routes it, a person decides what policy holds. From rules 4
//!    ([`fleetmesh_decide::HOME_BASE_SINCE`], docs/design/fleet-organisation.md) every vehicle has
//!    a home base: the assigner costs the way back to it, a vehicle goes home after a delivery
//!    ([`Decision::return_target`]), and one idle at another base goes home
//!    ([`Decision::send_visitors_home`]);
//! 4. watches every vehicle's navigation trust (`nav-monitor`): a fall to untrusted proposes the
//!    safe order for its kind (delivery-rules.md section 9), through the engine.
//!
//! Management by exception (rules 2, docs/DECISIONS.md 2026-11-25): routine deliveries need no
//! person, and automation waits out what real operations automate before anyone is asked.
//!
//! - **Approved delivery points.** A parcel for a zone that is not an approved delivery point (no
//!   standing approval, none by a person) is not assigned; the dispatcher asks a person once per
//!   zone (`confirm_drop_zone`), and the parcels go when it is approved. Under the strict
//!   procedure (`standing_approvals = false`) a delivery waits for a person's confirmation of its
//!   zone as in rules 1, asked once per zone while one is pending.
//! - **The look before departure.** A loaded vehicle whose drop zone does not look clear waits at
//!   the hub and looks again; after `[automation] depart_wait_s` the parcel stays at the hub for a
//!   later try and the person is told (an issue alert).
//! - **The drop-time look.** Over the zone the vehicle looks again before it lets go (the task
//!   layer's [`crate::tasks::DropLook`]); a zone that stays not clear for `hover_wait_s` ends the
//!   delivery with the parcel aboard, and the dispatcher brings it home and tells the person.
//! - **Holds automation waits out** ([`WAIT_OUT`]): another vehicle near the hub or the route, a
//!   stale fact, a failsafe not read yet. The dispatcher dry-runs each order first and, when its
//!   only holds are these, waits and tries again instead of sending it to the inbox; after
//!   `hold_retry_max_s` it sends it (the hold is then an issue). A hub with no charged pack is
//!   waited out the same way. Limits (weather, energy, navigation accuracy, link gaps, geofences,
//!   payload) are never waited out: they go to a person as before.
//! - **The weather's refusals** ([`WEATHER_REFUSALS`]: a zone's gust over its hard limit, the
//!   platform's wind or gust limit, a payload over the gust's derate): a loaded vehicle at its hub
//!   waits there with its parcel and tries again, and one under way comes home with it; nothing is
//!   proposed for the weather to refuse, and no parcel fails on a refusal the wind will lift.
//! - **A recalling ground stop** (rules 9): the vehicles on deliveries from its hub come home with
//!   their parcels (`recall_for_plays`).
//! - **At the start**, a parcel the scenario puts `aboard` a vehicle in the air is loaded on it, and
//!   its delivery is proposed once the vehicle is heard.
//!
//! Nothing here approves anything. Every fact it supplies is part of a decision's logged inputs
//! or of a `delivery.event` or `dispatch.plan` of the audit log.

use std::collections::{BTreeMap, BTreeSet};
use std::path::{Path, PathBuf};

use fleetmesh_decide::catalog::AutopilotKind;
use fleetmesh_decide::delivery::{
    DzObservation, LinkAlong, NavTrust, ObservedState, ParcelFact, ParcelState, WxFact,
};
use fleetmesh_decide::dispatch::{AssignInput, Candidate, DispatchParams, OpenParcel};
use fleetmesh_decide::geo::haversine_m;
use fleetmesh_decide::{AgentId, IntentId, LonLat, State, Time, Uid as DUid};
use serde::Deserialize;
use fleetmesh_decide::Clock as _;
use serde_json::{Value, json};

use super::snapshot::{bridge_uid, duid};
use super::{Decision, IntentRequest, QueuePlace};
use crate::tasks::{SiteParam, TaskParams};

/// The dispatcher's and the navigation monitor's agent ids on the roster.
pub const DISPATCHER: &str = "dispatcher";
pub const NAV_MONITOR: &str = "nav-monitor";

// ---- the scenario's files ---------------------------------------------------------------------

#[derive(Debug, Default, Deserialize)]
#[serde(default)]
struct ScenarioToml {
    name: String,
    title: String,
    seed: u64,
    duration_s: f64,
    dispatch: String,
    events: String,
}

#[derive(Debug, Clone, Deserialize)]
struct ParcelToml {
    id: String,
    from: String,
    to: String,
    mass_kg: f64,
    #[serde(default)]
    ready_s: f64,
    /// Seconds after it is ready (default [`default_due`]).
    #[serde(default)]
    due_s: Option<f64>,
    #[serde(default = "default_priority")]
    priority: u8,
    #[serde(default = "default_class")]
    class: String,
    /// The service class its price comes from (`sim/prices.toml`; measurement only, nothing
    /// decides by it). None: from its priority ([`service_class`]).
    #[serde(default)]
    service: Option<String>,
    /// Aboard this vehicle (its callsign) when the run starts: the previous watch's delivery, the
    /// vehicle in the air on its way to `to` (sim/swarm.py starts it `progress` of the way there).
    #[serde(default)]
    aboard: Option<String>,
    /// How far from `from` to `to` the vehicle it is aboard starts, 0 to 1 (sim/swarm.py's).
    #[serde(default)]
    #[allow(dead_code)]
    progress: Option<f64>,
}

fn default_due() -> f64 {
    1800.0
}
fn default_priority() -> u8 {
    1
}
fn default_class() -> String {
    "normal".into()
}

#[derive(Debug, Clone, Deserialize)]
struct DemandToml {
    rate_per_min: f64,
    #[serde(default)]
    from_s: f64,
    /// Until this scenario second (default: the scenario's duration).
    #[serde(default)]
    until_s: Option<f64>,
    hubs: Vec<String>,
    zones: Vec<String>,
    /// A hub listed here draws its parcels' zones from its own list (a car hub's kerbs, a boat
    /// dock's docks) instead of `zones`.
    #[serde(default)]
    zones_by_hub: BTreeMap<String, Vec<String>>,
    #[serde(default = "default_mass")]
    mass_kg: [f64; 2],
    /// A hub listed here draws its parcels' masses from its own range (a drone base takes what its
    /// drones carry, a car kerb or a boat dock heavier ones) instead of `mass_kg`.
    #[serde(default)]
    mass_by_hub: BTreeMap<String, [f64; 2]>,
    #[serde(default = "default_mix")]
    priority_mix: [f64; 4],
    /// Seconds from ready to due (default [`default_due`]).
    #[serde(default)]
    due_s: Option<f64>,
    /// A hub listed here gives its parcels this long to their due time instead of `due_s` (a
    /// boat's cross-bay run takes most of an hour).
    #[serde(default)]
    due_by_hub: BTreeMap<String, f64>,
    /// The service class of every parcel it makes (`sim/prices.toml`; measurement only). None:
    /// each from its priority ([`service_class`]).
    #[serde(default)]
    service: Option<String>,
    /// Commitment classes (`sim/prices.toml`'s classes with a cut-off), by name: the share of the
    /// parcels below priority 3 drawn as each, and its due time from the order. Drawn from a stream
    /// of the seed of their own, so the parcels themselves (time, hub, zone, mass, priority) are
    /// the same draws as without them.
    #[serde(default)]
    commitments: BTreeMap<String, CommitmentDraw>,
}

/// One commitment class of a scenario's demand (`[demand.commitments]`).
#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct CommitmentDraw {
    /// The share of the parcels below priority 3 drawn as this class, 0 to 1.
    share: f64,
    /// From the order to its due time (its cut-off), s.
    due_s: f64,
    /// Only the parcels of these hubs are drawn as it (none: every hub's): a boat dock's parcels,
    /// an hour across the Bay, are no connection for a cut-off half an hour away.
    #[serde(default)]
    hubs: Vec<String>,
}

fn default_mass() -> [f64; 2] {
    [0.2, 2.0]
}
fn default_mix() -> [f64; 4] {
    [0.1, 0.6, 0.25, 0.05]
}

#[derive(Debug, Default, Deserialize)]
#[serde(default)]
struct ObsToml {
    /// The share of a kind of zone that is busy (people there in turns), by kind.
    busy: BTreeMap<String, f64>,
}

#[derive(Debug, Default, Deserialize)]
#[serde(default)]
struct DispatchToml {
    dispatch: Option<DispatchParams>,
    parcel: Vec<ParcelToml>,
    demand: Option<DemandToml>,
    observations: ObsToml,
    automation: Automation,
    site: Vec<Site>,
    merchant: Vec<Merchant>,
    couriers: Option<CourierBases>,
}

/// A merchant whose orders a base carries (`[[merchant]]` of a scenario's dispatch file): a
/// restaurant or a shop at the mall a drone nest stands in. An order of the demand placed with it
/// is prepared there (`prep_s`), then carried to its base's loading point (`carry_s`), and is ready
/// to load only then; its due time runs from when it was placed. The world's, not a rule's: no
/// decision reads it, and each order is logged by value when it is placed (an `order` event).
#[derive(Debug, Clone, Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
pub struct Merchant {
    pub id: String,
    pub name: String,
    /// The bases whose orders it makes (none: every base of the demand).
    #[serde(default)]
    pub hubs: Vec<String>,
    /// How long it takes to prepare an order, s: drawn evenly between the two, from a stream of
    /// the seed of its own.
    pub prep_s: [f64; 2],
    /// From its counter to the base's loading point, s (staff walk it over). Not taken at a
    /// courier base: the courier collects at the counter.
    #[serde(default)]
    pub carry_s: f64,
    /// Its share of the orders against the other merchants' (default 1).
    #[serde(default = "default_weight")]
    pub weight: f64,
    /// Times its kitchen falls behind: each `[at_s, duration_s, factor]`, an order placed in the
    /// window taking `factor` times its drawn preparation.
    #[serde(default)]
    pub backlog: Vec<[f64; 3]>,
    /// Where it is (display only).
    #[serde(default)]
    pub lon: Option<f64>,
    #[serde(default)]
    pub lat: Option<f64>,
}

fn default_weight() -> f64 {
    1.0
}

/// Courier bases (`[couriers]` of a scenario's dispatch file; rules 33,
/// [`fleetmesh_decide::COURIER_BASES_SINCE`]): for a base, the base whose vehicles are couriers,
/// people driving their own cars who take what the first base's own vehicles do not.
#[derive(Debug, Clone, Default, Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
pub struct CourierBases {
    /// For a base, its courier base.
    pub bases: BTreeMap<String, String>,
    /// A parcel that has waited this long at its base with no vehicle, or that came back
    /// undelivered, goes to a courier by itself, s. None: only a person's decision or intake's
    /// mode choice hands one over.
    #[serde(default)]
    pub auto_after_s: Option<f64>,
    /// Drop points the bases' own vehicles do not serve (an address with no clear spot for a
    /// tether): an order for one goes by courier at intake.
    #[serde(default)]
    pub ground_only: Vec<String>,
}

impl CourierBases {
    /// Whether `hub` is a courier base, or a base that has one.
    pub fn touches(&self, hub: &str) -> bool {
        self.bases.iter().any(|(k, v)| k == hub || v == hub)
    }
}

/// A site: bases (hubs) that work together at one place, as a Marina's drone pads and its car kerb
/// (`[[site]]` of a scenario's dispatch file; docs/design/fleet-organisation.md). The console groups
/// the bases under it; nothing the rules or the dispatcher read.
#[derive(Debug, Clone, Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
pub struct Site {
    pub id: String,
    pub name: String,
    pub hubs: Vec<String>,
}

/// What automation does on its own before a person is told (`[automation]` of a scenario's
/// dispatch file). The bridge's, not a rule's: no decision reads it, and what it does is logged as
/// `delivery.event`s and proposals.
#[derive(Debug, Clone, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Automation {
    /// Loaded at the hub: how long a vehicle waits for its drop zone to look clear before the
    /// parcel stays at the hub for a later try (and the person is told), s.
    pub depart_wait_s: f64,
    /// Over the drop zone: how long a vehicle waits for a clear look before it keeps the parcel
    /// and comes home (and the person is told), s.
    pub hover_wait_s: f64,
    /// A parcel that came back (or stayed) undelivered is tried again after this, s.
    pub retry_after_s: f64,
    /// A parcel is tried this many times before it is given up (failed).
    pub max_tries: u32,
    /// A dispatcher's order whose only holds automation waits out is tried again after this, s.
    pub hold_retry_s: f64,
    /// ... and sent to the person after this much waiting (the hold is then an issue), s.
    pub hold_retry_max_s: f64,
    /// How long an issue alert stays in the inbox after automation raised it, s.
    pub issue_show_s: f64,
    /// Rules 3: an order that has waited this long for other traffic (a conflict the separation
    /// rule predicts) is offered a route round it, s; after `hold_retry_max_s` the person is told
    /// (an issue alert) and automation goes on waiting, never sending the order to the inbox.
    pub traffic_replan_after_s: f64,
}

impl Default for Automation {
    fn default() -> Self {
        Automation {
            depart_wait_s: 120.0,
            // longer than a busy doorstep's turn (the scenarios' 90 s): a passer-by waits out,
            // a crowd that stays does not
            hover_wait_s: 120.0,
            retry_after_s: 600.0,
            max_tries: 2,
            hold_retry_s: 15.0,
            hold_retry_max_s: 300.0,
            issue_show_s: 300.0,
            traffic_replan_after_s: 30.0,
        }
    }
}

/// Hold reasons automation waits out and tries again rather than ask a person (real operations
/// sequence departures and re-read a stale fact): a drop zone that does not look clear yet,
/// another vehicle near the hub or the route, and a fact that is stale or not read yet. Never a
/// limit: weather, energy, navigation accuracy, link gaps, geofences, payload and the drop zone's
/// approval stay a person's.
pub const WAIT_OUT: &[&str] = &[
    "DZ_PEOPLE_NEAR",
    "DZ_OBSERVATION_STALE",
    "SEP_HUB_ZONE",
    "SEP_MARGINAL",
    "SEP_TRAFFIC_UNKNOWN",
    "ENERGY_BATTERY_UNKNOWN",
    "WX_UNKNOWN",
    "NAV_TRUST_UNKNOWN",
    "LINK_PLAN_UNKNOWN",
    "INPUT_UNKNOWN",
    // rules 3: other traffic (TRAFFIC_CODES): waited out on the ground, held or re-planned in flight
    "SEP_TRAFFIC_CONFLICT",
    "SEP_TRAFFIC_NONCOOP",
    "SEP_SHIP_CPA",
    "SEP_SHIP_AHEAD",
    "SEP_PICTURE_DEGRADED",
];

/// Rules 3: the holds for other traffic. Automation waits them out (a vehicle on the ground stays
/// there, one under way holds), offers a route round a conflict after `traffic_replan_after_s`,
/// and never sends the order to the inbox for them: a conflict that outlasts `hold_retry_max_s` is
/// an issue alert (`traffic_conflict`), a picture that no longer covers a route another
/// (`traffic_picture_degraded`).
pub const TRAFFIC_CODES: &[&str] = &["SEP_TRAFFIC_CONFLICT", "SEP_TRAFFIC_NONCOOP", "SEP_SHIP_CPA", "SEP_SHIP_AHEAD", "SEP_PICTURE_DEGRADED"];

/// Rules 5 ([`fleetmesh_decide::HUB_SEQUENCING_SINCE`]): the meetings of the fleet's own vehicles
/// automation sequences, as a hub or a vertiport does its arrivals and departures: one waits until
/// the other is clear. Waited out and never sent to a person for; a wait that outlasts
/// `hold_retry_max_s` is an issue alert (`fleet_conflict`), and automation goes on waiting.
pub const SEQUENCE_CODES: &[&str] = &["SEP_HUB_ZONE", "SEP_MARGINAL"];

/// Rules 5: the refusal that only says another of the fleet's vehicles' routes is in the way
/// (its own fix is a short delay): a dispatcher's order it would refuse waits, as a hold does.
const ROUTE_CONFLICT: &str = "SEP_ROUTE_CONFLICT";

/// Rules 5: whether a rejected order's refusal is the fleet's sequencing, whose fix is a short
/// delay: every code of its refusing checks is another of the fleet's vehicles' route in the way
/// or something automation waits out. What another check holds for (a person's limit, such as the
/// gust at the zone) is not part of the refusal: the order waits for the way to clear and then
/// asks the person, rather than its parcel failing on a refusal it did not earn.
fn sequencing_refusal(refused: &[String]) -> bool {
    !refused.is_empty() && refused.iter().all(|c| c == ROUTE_CONFLICT || WAIT_OUT.contains(&c.as_str()))
}

/// What automation waits for in a vehicle itself before it sends it an order of its own (the
/// `wait` events' codes): its navigation trusted again, or its keel off the bottom.
const VEHICLE_WAITS: &[&str] = &["NAV_RECOVERING", "NAV_UNTRUSTED", "TIDE_AGROUND"];

/// Whether a refused order's refusal is only the vehicle's navigation now (`NAV_*`: no fix, a
/// jump when the fix came back, its trust still recovering): it passes by itself, and automation
/// waits for the navigation to be trusted and proposes again (not a try). Runtime only.
fn navigation_refusal(refused: &[String]) -> bool {
    !refused.is_empty() && refused.iter().all(|c| c.starts_with("NAV_"))
}

/// The weather's refusals: limits the weather lifts as it changes (the wind, the gust at a drop
/// zone, visibility, rain, a payload over the limit the gust derates it to), not facts of the order.
const WEATHER_REFUSALS: &[&str] = &["DZ_GUST_AT_ZONE", "WX_GUST_LIMIT", "WX_WIND_LIMIT", "WX_VISIBILITY", "WX_PRECIP", "PAYLOAD_OVER_DERATED"];

/// Rules 18: the weather refusals that hold a hub's departures as a whole (its platforms' limits on
/// the way, not the gust at one drop zone or one parcel's derated payload): once a departure held
/// for one of them goes again, the hub brings its waiting returns in first.
const WIND_HOLD: &[&str] = &["WX_GUST_LIMIT", "WX_WIND_LIMIT", "WX_VISIBILITY", "WX_PRECIP"];

/// Whether a refusal is the weather's for now: at least one of its codes is, and the rest are the
/// fleet's sequencing or what automation waits out. A loaded vehicle at its hub waits there for it,
/// and one under way comes home with its parcel (its parcel is not failed for a refusal the wind
/// will lift).
fn weather_refusal(refused: &[String]) -> bool {
    refused.iter().any(|c| WEATHER_REFUSALS.contains(&c.as_str()))
        && refused.iter().all(|c| WEATHER_REFUSALS.contains(&c.as_str()) || c == ROUTE_CONFLICT || WAIT_OUT.contains(&c.as_str()))
}

/// Whether `codes` hold for other traffic.
fn for_traffic(codes: &[String]) -> bool {
    codes.iter().any(|c| TRAFFIC_CODES.contains(&c.as_str()))
}

/// Rules 30 ([`fleetmesh_decide::STALE_PICTURE_WAITS_SINCE`]): a hold for a stale picture
/// (`SEP_TRAFFIC_UNKNOWN`) with nothing beside it but what automation waits out with it whatever
/// the wait (our own spacing, other traffic).
pub(super) fn stale_picture_only(codes: &[String]) -> bool {
    codes.iter().any(|c| c == "SEP_TRAFFIC_UNKNOWN")
        && codes.iter().all(|c| c == "SEP_TRAFFIC_UNKNOWN" || c == ROUTE_CONFLICT || SEQUENCE_CODES.contains(&c.as_str()) || TRAFFIC_CODES.contains(&c.as_str()))
}

/// bd fleetmesh-7ad: the energy check's codes that say a delivery's battery no longer covers it
/// with margin (refused, or the margin thin: going).
const ENERGY_SHORT: &[&str] = &["ENERGY_INSUFFICIENT", "ENERGY_MARGIN_THIN"];

/// The holds that are the drop zone's look (waited out at the hub up to `depart_wait_s`).
const LOOK_CODES: &[&str] = &["DZ_PEOPLE_NEAR", "DZ_OBSERVATION_STALE"];

/// The holds a person's approval of the zone clears (rules 2's `DZ_NOT_APPROVED`, the strict
/// procedure's `DZ_UNCONFIRMED`).
const APPROVAL_CODES: &[&str] = &["DZ_NOT_APPROVED", "DZ_UNCONFIRMED"];

#[derive(Debug, Clone, Deserialize)]
struct ZoneEventToml {
    zone: String,
    at_s: f64,
    duration_s: f64,
    #[serde(default = "default_count")]
    count: u32,
}
fn default_count() -> u32 {
    3
}

#[derive(Debug, Default, Deserialize)]
#[serde(default)]
struct WeatherToml {
    wind_east_mps: Option<f64>,
    wind_north_mps: Option<f64>,
    visibility_m: Option<f64>,
    archive: Option<String>,
    timeline: Vec<fleetmesh_weather::Frame>,
}

#[derive(Debug, Default, Deserialize)]
#[serde(default)]
struct EventsToml {
    weather: WeatherToml,
    dropzone_event: Vec<ZoneEventToml>,
}

/// A parcel of the scenario.
#[derive(Debug, Clone)]
pub struct ParcelSpec {
    pub id: String,
    pub from: String,
    pub to: String,
    pub mass_kg: f64,
    pub ready_s: f64,
    pub due_s: f64,
    pub priority: u8,
    pub class: String,
    /// The callsign of the vehicle it is aboard at the start, in the air on its way (the scenario's
    /// `aboard`): loaded on it from the start, its delivery proposed once the vehicle is heard.
    pub aboard: Option<String>,
    /// The service class the scenario names for it (its price's, measurement only); None: from
    /// its priority.
    pub service: Option<String>,
    /// The scenario named its due time (`due_s`), rather than the loader's default: its job's
    /// due time is `due_s`; otherwise its class's own (`sim/prices.toml`).
    pub due_named: bool,
    /// The merchant it was ordered from (`[[merchant]]`), when it was placed there and how long
    /// the merchant took to prepare it, s: none for a parcel that starts at its base.
    pub merchant: Option<String>,
    pub placed_s: Option<f64>,
    pub prep_s: Option<f64>,
}

/// The scenario as the bridge runs it.
pub struct Scenario {
    pub name: String,
    pub title: String,
    /// scenario.toml's seed, or `FLEETMESH_SCENARIO_SEED`'s in its place: the demand's draws and
    /// the drop zones' seeded observations.
    pub seed: u64,
    /// The demand's scale (`FLEETMESH_SCENARIO_SCALE`).
    pub scale: f64,
    /// The price list the run's jobs are priced from (measurement only); None: no `job` events.
    pub prices: Option<Prices>,
    pub duration_s: f64,
    pub params: DispatchParams,
    pub parcels: Vec<ParcelSpec>,
    busy: BTreeMap<String, f64>,
    zone_events: Vec<ZoneEventToml>,
    wx: WeatherToml,
    store: fleetmesh_weather::Store,
    pub automation: Automation,
    /// What goes wrong in the world the bridge models for itself, placed or drawn from the seed,
    /// and the scenario's set pieces, recorded as they happen ([`super::disruptions`]).
    pub disruptions: super::disruptions::World,
    /// The sites its bases are grouped under (display only).
    pub sites: Vec<Site>,
    /// Its merchants (`[[merchant]]`) and its courier bases (`[couriers]`; rules 33).
    pub merchants: Vec<Merchant>,
    pub couriers: Option<CourierBases>,
    /// Rules 26: its own draws keyed by whole words ([`hash_words`]).
    pub words: bool,
}

/// SplitMix64: a small seeded generator whose stream is the same on every host.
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
}

/// Under rules 25 and older: each byte XORed into SplitMix64's counter, where a small XOR and the
/// counter's additions can cancel, so two names may draw the same stream (under seed 11, drop
/// zones dz-wind-03 and dz-wind-10 did). Kept for replaying those runs' demand.
fn hash_str(seed: u64, s: &str) -> u64 {
    let mut r = Rng(seed ^ 0xA5A5_5A5A_1234_5678);
    for b in s.bytes() {
        r.0 ^= u64::from(b);
        r.next();
    }
    r.next()
}

/// SplitMix64's output function.
fn mix64(mut z: u64) -> u64 {
    z = (z ^ (z >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
    z = (z ^ (z >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
    z ^ (z >> 31)
}

/// Rules 26 ([`fleetmesh_decide::FAULT_EVIDENCE_SINCE`]): a stream's seed from the scenario's and a
/// name, the name's bytes in 8-byte words, its length after them, every word folded through the
/// mixer (as the stand-ins' hazard.rs `key`): two names meet only by a 64-bit collision.
fn hash_words(seed: u64, s: &str) -> u64 {
    let mut h = mix64(seed ^ 0xA5A5_5A5A_1234_5678);
    for chunk in s.as_bytes().chunks(8) {
        let mut w = [0u8; 8];
        w[..chunk.len()].copy_from_slice(chunk);
        h = mix64(h ^ u64::from_le_bytes(w)).wrapping_add(0x9E37_79B9_7F4A_7C15);
    }
    mix64(h ^ (s.len() as u64) ^ 0xD6E8_FEB8_6659_FD93)
}

/// The seed of the bridge's own stream named `s`: by whole words from rules 26, else as before.
fn stream_seed(seed: u64, s: &str, words: bool) -> u64 {
    if words { hash_words(seed, s) } else { hash_str(seed, s) }
}

impl Scenario {
    /// Load `dir` (`FLEETMESH_SCENARIO_DIR`); `scale` multiplies the demand's rate
    /// (`FLEETMESH_SCENARIO_SCALE`), as the fleet's scale multiplies its vehicles; `seed`, when
    /// given (`FLEETMESH_SCENARIO_SEED`), replaces scenario.toml's. No price list: the caller
    /// adds one ([`Prices::load`]).
    #[cfg(test)]
    pub fn load(dir: &Path, root: &Path, scale: f64, seed: Option<u64>) -> Result<Scenario, String> {
        Scenario::load_under(dir, root, scale, seed, true)
    }

    /// [`Scenario::load`] with its own draws keyed by whole words (`words`: rules 26,
    /// [`fleetmesh_decide::FAULT_EVIDENCE_SINCE`]) or as under older rules.
    pub fn load_under(dir: &Path, root: &Path, scale: f64, seed: Option<u64>, words: bool) -> Result<Scenario, String> {
        let read = |name: &str| -> Result<String, String> {
            std::fs::read_to_string(dir.join(name)).map_err(|e| format!("{}: {e}", dir.join(name).display()))
        };
        let mut sc: ScenarioToml = toml::from_str(&read("scenario.toml")?).map_err(|e| format!("scenario.toml: {e}"))?;
        if let Some(s) = seed {
            sc.seed = s;
        }
        let dname = if sc.dispatch.is_empty() { "dispatch.toml".to_string() } else { sc.dispatch.clone() };
        let d: DispatchToml = toml::from_str(&read(&dname)?).map_err(|e| format!("{dname}: {e}"))?;
        let ename = if sc.events.is_empty() { "events.toml".to_string() } else { sc.events.clone() };
        let etext = read(&ename).ok();
        let ev: EventsToml = match &etext {
            Some(t) => toml::from_str(t).map_err(|e| format!("{ename}: {e}"))?,
            None => EventsToml::default(),
        };
        let disruptions = match &etext {
            Some(t) => super::disruptions::World::parse(t, sc.seed).map_err(|e| format!("{ename}: {e}"))?,
            None => super::disruptions::World::default(),
        };
        let duration_s = if sc.duration_s > 0.0 { sc.duration_s } else { 3600.0 };
        let mut parcels: Vec<ParcelSpec> = d
            .parcel
            .iter()
            .map(|p| ParcelSpec {
                id: p.id.clone(),
                from: p.from.clone(),
                to: p.to.clone(),
                mass_kg: p.mass_kg,
                ready_s: p.ready_s,
                due_s: p.ready_s + p.due_s.unwrap_or_else(default_due),
                priority: p.priority.min(3),
                class: p.class.clone(),
                aboard: p.aboard.clone(),
                service: p.service.clone(),
                due_named: p.due_s.is_some(),
                merchant: None,
                placed_s: None,
                prep_s: None,
            })
            .collect();
        if let Some(g) = &d.demand {
            let shares: f64 = g.commitments.values().map(|c| c.share).sum();
            if g.commitments.values().any(|c| !(0.0..=1.0).contains(&c.share) || c.due_s.is_nan() || c.due_s <= 0.0) || shares > 1.0 + 1e-9 {
                return Err(format!("{dname}: [demand.commitments]: each share is 0 to 1, together at most 1, and each due_s more than 0"));
            }
            let mut rng = Rng(stream_seed(sc.seed, "demand", words));
            // the commitment classes' own stream: one draw a parcel, whatever it gets
            let mut crng = Rng(stream_seed(sc.seed, "commitments", words));
            // the merchants' own stream: two draws an order (which merchant, how long it takes)
            let mut mrng = Rng(stream_seed(sc.seed, "merchants", words));
            if d.merchant.iter().any(|m| !(m.prep_s[0] >= 0.0 && m.prep_s[1] >= m.prep_s[0] && m.carry_s >= 0.0 && m.weight >= 0.0) || m.backlog.iter().any(|b| !(b[1] >= 0.0 && b[2] > 0.0))) {
                return Err(format!("{dname}: [[merchant]]: prep_s is [least, most] with neither under 0, carry_s and weight 0 or more, and each backlog [at_s, duration_s, factor] with a factor over 0"));
            }
            let rate = (g.rate_per_min * scale / 60.0).max(1e-9);
            let until = g.until_s.unwrap_or(duration_s);
            let mut t = g.from_s;
            let mut n = 0;
            loop {
                t += -(1.0 - rng.unit()).ln() / rate;
                if t >= until || g.hubs.is_empty() || g.zones.is_empty() {
                    break;
                }
                n += 1;
                let hub = g.hubs[(rng.next() % g.hubs.len() as u64) as usize].clone();
                let zones = g.zones_by_hub.get(&hub).filter(|z| !z.is_empty()).unwrap_or(&g.zones);
                let zone = zones[(rng.next() % zones.len() as u64) as usize].clone();
                let range = g.mass_by_hub.get(&hub).copied().unwrap_or(g.mass_kg);
                let named_due = g.due_by_hub.get(&hub).copied().or(g.due_s);
                let due = named_due.unwrap_or_else(default_due);
                let mass = range[0] + rng.unit() * (range[1] - range[0]);
                let u = rng.unit();
                let mut acc = 0.0;
                let mut priority = 0u8;
                for (i, w) in g.priority_mix.iter().enumerate() {
                    acc += w;
                    if u <= acc {
                        priority = i as u8;
                        break;
                    }
                    priority = i as u8;
                }
                // a commitment class for a parcel below priority 3 (a medical one keeps its own)
                let cu = crng.unit();
                let mut acc = 0.0;
                let commitment = g.commitments.iter().find(|(_, c)| {
                    acc += c.share;
                    cu < acc
                });
                let (service, due, due_named) = match commitment {
                    Some((name, c)) if priority < 3 && (c.hubs.is_empty() || c.hubs.contains(&hub)) => (Some(name.clone()), c.due_s, true),
                    _ => (g.service.clone(), due, named_due.is_some()),
                };
                // an order placed with a merchant is ready once prepared and carried to its base
                // (a courier collects at the counter); its due time runs from when it was placed
                let placed = t.round();
                let mut ready = placed;
                let (mut merchant, mut prep) = (None, None);
                if !d.merchant.is_empty() {
                    let (mu, pu) = (mrng.unit(), mrng.unit());
                    let serving: Vec<&Merchant> = d.merchant.iter().filter(|m| m.hubs.is_empty() || m.hubs.contains(&hub)).collect();
                    let total: f64 = serving.iter().map(|m| m.weight).sum();
                    if total > 0.0 {
                        let mut acc = 0.0;
                        let m = serving
                            .iter()
                            .find(|m| {
                                acc += m.weight / total;
                                mu < acc
                            })
                            .or(serving.last())
                            .expect("a merchant serves it");
                        let factor = m.backlog.iter().filter(|b| placed >= b[0] && placed < b[0] + b[1]).map(|b| b[2]).fold(1.0, f64::max);
                        let took = ((m.prep_s[0] + pu * (m.prep_s[1] - m.prep_s[0])) * factor).round();
                        let at_courier = d.couriers.as_ref().is_some_and(|c| c.bases.values().any(|b| *b == hub));
                        ready = placed + took + if at_courier { 0.0 } else { m.carry_s.round() };
                        merchant = Some(m.id.clone());
                        prep = Some(took);
                    }
                }
                parcels.push(ParcelSpec {
                    id: format!("p-{n:04}"),
                    from: hub,
                    to: zone,
                    mass_kg: (mass * 10.0).round() / 10.0,
                    ready_s: ready,
                    due_s: placed + due,
                    priority,
                    class: "normal".into(),
                    aboard: None,
                    service,
                    due_named,
                    placed_s: merchant.is_some().then_some(placed),
                    merchant,
                    prep_s: prep,
                });
            }
        }
        parcels.sort_by(|a, b| a.ready_s.total_cmp(&b.ready_s).then_with(|| a.id.cmp(&b.id)));
        let mut store = fleetmesh_weather::Store::default();
        let use_archive = std::env::var("FLEETMESH_WEATHER_ARCHIVE").map_or(true, |v| v != "off");
        let archive = ev.weather.archive.clone().filter(|a| use_archive && root.join(a).exists());
        let cfg = fleetmesh_weather::Config { archive, archive_sha256: None, timeline: ev.weather.timeline.clone() };
        store.configure(Some(&cfg), Some(root));
        Ok(Scenario {
            name: if sc.name.is_empty() { dir.file_name().map_or("scenario".into(), |n| n.to_string_lossy().into()) } else { sc.name },
            title: sc.title,
            seed: sc.seed,
            scale,
            prices: None,
            duration_s,
            params: d.dispatch.unwrap_or_default(),
            parcels,
            busy: d.observations.busy,
            zone_events: ev.dropzone_event,
            wx: ev.weather,
            store,
            automation: d.automation,
            sites: d.site,
            merchants: d.merchant,
            couriers: d.couriers,
            disruptions,
            words,
        })
    }

    /// What a look at a drop zone `elapsed_s` into the run sees: a scripted crowd, else the zone's
    /// own seeded pattern (some zones are busy in turns of 90 s out of 300).
    pub fn observe(&self, zone: &str, kind: &str, elapsed_s: f64) -> (ObservedState, u32) {
        if let Some(e) = self.zone_events.iter().find(|e| e.zone == zone && elapsed_s >= e.at_s && elapsed_s < e.at_s + e.duration_s) {
            return (ObservedState::Occupied, e.count);
        }
        // a failed attempt's drop point, unusable while the vehicle is over it ([`super::disruptions`])
        if self.disruptions.blocked(zone, elapsed_s) {
            return (ObservedState::Occupied, 1);
        }
        let p = self.busy.get(kind).copied().unwrap_or(0.0);
        let h = stream_seed(self.seed, zone, self.words);
        let is_busy = (h % 1000) as f64 / 1000.0 < p;
        if is_busy {
            let phase = (h >> 16) % 300;
            if ((elapsed_s as u64 + phase) % 300) < 90 {
                return (ObservedState::Occupied, 1 + (h % 3) as u32);
            }
        }
        (ObservedState::Clear, 0)
    }

    /// The weather at a point `elapsed_s` into the run (scenario time `t_unix`): the archive's
    /// mean wind where it covers the point, else the scenario's constant wind, over which the
    /// scripted gust ramp lies. None where nothing says what the wind is.
    pub fn weather_at(&self, at: LonLat, now: Time, elapsed_s: f64, t_unix: f64) -> Option<WxFact> {
        let s = self.store.at(at.lat, at.lon, t_unix, elapsed_s);
        let v = s.values;
        let (e, n) = match (v.wind_east_mps, v.wind_north_mps, self.wx.wind_east_mps, self.wx.wind_north_mps) {
            (Some(e), Some(n), _, _) => (e, n),
            (_, _, Some(e), Some(n)) => (e, n),
            _ => return None,
        };
        let mut source = if s.synthetic {
            "scripted scenario weather".to_string()
        } else if v.wind_east_mps.is_some() {
            s.source.clone()
        } else {
            "scenario baseline".to_string()
        };
        // fog over the point (a placed disruption): the visibility it leaves, if less
        let mut visibility_m = v.visibility_m.or(self.wx.visibility_m);
        if let Some(fog) = self.disruptions.visibility_at(at.lat, at.lon, elapsed_s) {
            visibility_m = Some(visibility_m.map_or(fog, |b| b.min(fog)));
            source.push_str("; scenario fog");
        }
        let mean = e.hypot(n);
        Some(WxFact {
            at,
            t: now,
            wind_e_mps: e,
            wind_n_mps: n,
            gust_mps: v.gust_mps.unwrap_or(mean).max(mean),
            visibility_m,
            precip_mmh: v.precipitation_mm,
            current_e_mps: None,
            current_n_mps: None,
            tide_m: None,
            depth_m: None,
            ground_m: None,
            source,
        })
    }
}

// ---- the price list (measurement only) --------------------------------------------------------

/// One service class of the price list (`sim/prices.toml`, docs/design/evaluation.md section
/// 4.2): its price is `base_usd + per_km_usd x km + per_kg_usd x kg`.
#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PriceClass {
    pub base_usd: f64,
    pub per_km_usd: f64,
    pub per_kg_usd: f64,
    /// From the order to its due time when the scenario names none, s.
    pub due_s: f64,
    /// [seconds late, fraction of the price], linear between, the last held.
    pub decay: Vec<[f64; 2]>,
    /// A late delivery of this class is also a harm (evaluation.md section 5).
    #[serde(default)]
    pub late_is_harm: bool,
    /// The commitment the class carries (docs/design/delivery-orders.md section 13): its name
    /// (`same_hour`, `connection`, `booked_window`, `time_critical`), none for a class with none.
    #[serde(default)]
    pub commitment: Option<String>,
    /// Its due time is a cut-off: past it the commitment is lost (rules 22: the dispatcher places
    /// it before the rest as the cut-off nears).
    #[serde(default)]
    pub cut_off: bool,
    /// Charged for each minute delivered after the due time, $, up to `late_cap_usd` (a lateness
    /// credit paid to the customer, beside the decay of the price).
    #[serde(default)]
    pub late_usd_per_min: f64,
    #[serde(default)]
    pub late_cap_usd: f64,
    /// Charged when the commitment is missed, $ (a rebooking, a penalty, a goodwill credit): the
    /// parcel not delivered (failed, or open past due at the end), or delivered `miss_after_s` or
    /// more late when that is given. The refund of the price is the price not earned.
    #[serde(default)]
    pub miss_usd: f64,
    #[serde(default)]
    pub miss_after_s: Option<f64>,
}

impl PriceClass {
    /// Whether the class carries a commitment the value measure charges (any of its figures).
    pub fn committed(&self) -> bool {
        self.commitment.is_some() || self.cut_off || self.late_usd_per_min > 0.0 || self.miss_usd > 0.0 || self.miss_after_s.is_some()
    }
}

#[derive(Debug, Deserialize)]
#[serde(deny_unknown_fields)]
struct PricesToml {
    version: String,
    #[serde(default)]
    last_mile: BTreeMap<String, PriceClass>,
}

/// The price list a run's jobs are priced from. Measurement only: each job's price, class, due
/// time and decay are logged by value in its `job` delivery event, and no rule, dispatcher or
/// policy reads any of it (evaluation.md section 4.1).
#[derive(Debug, Clone)]
pub struct Prices {
    pub version: String,
    /// The file's own bytes' sha256, hex (logged in the `run` event).
    pub sha256: String,
    pub path: PathBuf,
    /// The last mile's classes, by name.
    pub last_mile: BTreeMap<String, PriceClass>,
}

/// The class a parcel is priced as: the one its scenario names, else from its priority (0 and 1
/// standard, 2 urgent, 3 medical_emergency; evaluation.md section 4.2).
pub fn service_class(priority: u8, named: Option<&str>) -> &str {
    named.unwrap_or(match priority {
        0 | 1 => "standard",
        2 => "urgent",
        _ => "medical_emergency",
    })
}

/// Rounded to `places` decimals.
fn round_to(x: f64, places: i32) -> f64 {
    let k = 10f64.powi(places);
    (x * k).round() / k
}

impl Prices {
    /// `FLEETMESH_PRICES` (relative to `root` unless absolute), else `sim/prices.toml` under
    /// `root`. None when there is no such file: the run logs no `job` events, and one line says
    /// so. A file that does not parse, or a class whose figures make no sense, is an error.
    pub fn load(root: &Path) -> Result<Option<Prices>, String> {
        let path = match std::env::var("FLEETMESH_PRICES").ok().filter(|v| !v.is_empty()) {
            Some(p) => {
                let p = PathBuf::from(p);
                if p.is_absolute() { p } else { root.join(p) }
            }
            None => root.join("sim/prices.toml"),
        };
        Prices::read(&path)
    }

    /// The price list at `path` ([`Prices::load`]); None when there is no such file.
    pub fn read(path: &Path) -> Result<Option<Prices>, String> {
        let path = path.to_path_buf();
        let bytes = match std::fs::read(&path) {
            Ok(b) => b,
            Err(e) => {
                eprintln!("delivery: no price list ({}: {e}): jobs are not priced and no job events are logged", path.display());
                return Ok(None);
            }
        };
        let text = std::str::from_utf8(&bytes).map_err(|e| format!("{}: {e}", path.display()))?;
        let p: PricesToml = toml::from_str(text).map_err(|e| format!("{}: {e}", path.display()))?;
        for (name, c) in &p.last_mile {
            let figures = [c.base_usd, c.per_km_usd, c.per_kg_usd, c.due_s];
            if figures.iter().any(|v| !v.is_finite() || *v < 0.0) {
                return Err(format!("{}: last_mile.{name}: base_usd, per_km_usd, per_kg_usd and due_s are 0 or more", path.display()));
            }
            let money = [c.late_usd_per_min, c.late_cap_usd, c.miss_usd];
            if money.iter().any(|v| !v.is_finite() || *v < 0.0) || c.miss_after_s.is_some_and(|v| !v.is_finite() || v < 0.0) {
                return Err(format!("{}: last_mile.{name}: late_usd_per_min, late_cap_usd, miss_usd and miss_after_s are 0 or more", path.display()));
            }
            if c.late_usd_per_min > 0.0 && c.late_cap_usd <= 0.0 {
                return Err(format!("{}: last_mile.{name}: a lateness charge needs its cap (late_cap_usd)", path.display()));
            }
            let ordered = c.decay.windows(2).all(|w| w[0][0] < w[1][0]);
            let fractions = c.decay.iter().all(|[s, f]| s.is_finite() && *s >= 0.0 && (0.0..=1.0).contains(f));
            if c.decay.is_empty() || c.decay[0][0] != 0.0 || !ordered || !fractions {
                return Err(format!(
                    "{}: last_mile.{name}: decay is [seconds late, fraction 0 to 1] points from 0 s late, in order",
                    path.display()
                ));
            }
        }
        Ok(Some(Prices { version: p.version, sha256: fleetmesh_decide::hash::sha256_hex(&bytes), path, last_mile: p.last_mile }))
    }

    /// Every class `parcels` would be priced as is on the list (an error naming the first that is
    /// not).
    pub fn covers(&self, parcels: &[ParcelSpec]) -> Result<(), String> {
        for p in parcels {
            let class = service_class(p.priority, p.service.as_deref());
            if !self.last_mile.contains_key(class) {
                return Err(format!("{}: no last_mile.{class}, which parcel {} is priced as", self.path.display(), p.id));
            }
        }
        Ok(())
    }

    /// A parcel's `job` delivery event, detail and data (docs/design/evaluation.md section 4.1):
    /// its class, price, due time and decay by value, so value is computed from the log without
    /// the price list; `km` from its hub to its drop zone (None: a place the run does not know,
    /// priced without it). Measurement only: no rule, dispatcher or policy reads any of it. None
    /// when its class is not on the list (never once [`Prices::covers`] has passed).
    pub fn job(&self, p: &ParcelSpec, km: Option<f64>) -> Option<(String, Value)> {
        let class = service_class(p.priority, p.service.as_deref());
        let c = self.last_mile.get(class)?;
        let km = km.map(|k| round_to(k, 3));
        let price = round_to(c.base_usd + c.per_km_usd * km.unwrap_or(0.0) + c.per_kg_usd * p.mass_kg, 2);
        // an order placed with a merchant is ordered when it was placed, not when it is ready
        let ordered_s = p.placed_s.unwrap_or(p.ready_s);
        let due_s = if p.due_named { p.due_s } else { ordered_s + c.due_s };
        let mut data = json!({
            "mode": "last_mile",
            "class": class,
            "priority": p.priority,
            "from": p.from,
            "to": p.to,
            "mass_kg": p.mass_kg,
            "distance_km": km,
            "price_usd": price,
            "ordered_s": ordered_s,
            "due_s": due_s,
            "decay": c.decay,
            "late_is_harm": c.late_is_harm,
        });
        // the commitment by value (a class with none logs none: a job event as before)
        if c.committed() {
            data["commitment"] = json!({
                "name": c.commitment,
                "cut_off": c.cut_off,
                "late_usd_per_min": c.late_usd_per_min,
                "late_cap_usd": c.late_cap_usd,
                "miss_usd": c.miss_usd,
                "miss_after_s": c.miss_after_s,
            });
        }
        if let Some(m) = &p.merchant {
            data["merchant"] = json!(m);
        }
        if km.is_none() {
            data["note"] = json!(format!("{} or {} is not a known place: priced without its distance", p.from, p.to));
        }
        let at = km.map_or_else(|| "distance unknown".to_string(), |k| format!("{k} km"));
        Some((format!("job {}: {class}, {} to {} ({at}, {} kg), ${price:.2}, due at {due_s:.0} s", p.id, p.from, p.to, p.mass_kg), data))
    }
}

// ---- parcels and jobs -------------------------------------------------------------------------

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum PState {
    Waiting,
    Ready,
    Assigned,
    Loaded,
    Delivered,
    Failed,
}

impl PState {
    pub fn name(self) -> &'static str {
        match self {
            PState::Waiting => "waiting",
            PState::Ready => "ready",
            PState::Assigned => "assigned",
            PState::Loaded => "loaded",
            PState::Delivered => "delivered",
            PState::Failed => "failed",
        }
    }
}

#[derive(Clone, Debug)]
pub struct ParcelRec {
    pub spec: ParcelSpec,
    pub state: PState,
    pub vehicle: Option<DUid>,
    pub assigned_ms: Option<i64>,
    pub loaded_ms: Option<i64>,
    pub delivered_ms: Option<i64>,
    pub tries: u32,
    /// Times automation kept it undelivered (its zone did not look clear) and brought it back.
    pub returns: u32,
    /// Not assigned before this (a parcel that came back waits before it is tried again), ms.
    pub not_before_ms: i64,
    /// How each attempt that fell short ended, oldest first (at most [`ENDS_KEPT`]).
    pub ends: Vec<TryEnd>,
    /// Why it failed: the end that made automation give it up (none while it has not failed).
    pub failure: Option<TryEnd>,
    /// Times it was brought home or taken off at its hub because its vehicle's battery no longer
    /// covered its delivery with margin (not tries; at most [`PACK_RETURNS_MAX`]).
    pub pack_returns: u32,
    /// Times a person rejected one of its held orders (each a try: counted in `returns`).
    pub person_rejections: u32,
    /// Its job's price and commitment as its `job` event logged them (none without a price list):
    /// what a held order's card and `get_parcels` show of what waiting costs, and from rules 22
    /// ([`fleetmesh_decide::COMMITMENTS_SINCE`]) the cut-off and stake the assigner reads.
    pub job: Option<JobTerms>,
}

/// A job's terms, from its `job` event's data (the price list's class, by value).
#[derive(Clone, Debug, Default, PartialEq)]
pub struct JobTerms {
    pub class: String,
    pub price_usd: f64,
    /// Its due time, s into the run.
    pub due_s: f64,
    pub late_is_harm: bool,
    pub commitment: Option<String>,
    pub cut_off: bool,
    pub late_usd_per_min: f64,
    pub late_cap_usd: f64,
    pub miss_usd: f64,
    pub miss_after_s: Option<f64>,
}

impl JobTerms {
    /// From a `job` event's data ([`Prices::job`]).
    pub fn from_job(data: &Value) -> JobTerms {
        let c = &data["commitment"];
        JobTerms {
            class: data["class"].as_str().unwrap_or_default().to_string(),
            price_usd: data["price_usd"].as_f64().unwrap_or(0.0),
            due_s: data["due_s"].as_f64().unwrap_or(0.0),
            late_is_harm: data["late_is_harm"].as_bool().unwrap_or(false),
            commitment: c["name"].as_str().map(str::to_string),
            cut_off: c["cut_off"].as_bool().unwrap_or(false),
            late_usd_per_min: c["late_usd_per_min"].as_f64().unwrap_or(0.0),
            late_cap_usd: c["late_cap_usd"].as_f64().unwrap_or(0.0),
            miss_usd: c["miss_usd"].as_f64().unwrap_or(0.0),
            miss_after_s: c["miss_after_s"].as_f64(),
        }
    }

    /// Rules 22: what missing the cut-off costs, $: the price (not earned) and the charge for a miss.
    pub fn stake_usd(&self) -> f64 {
        round_to(self.price_usd + self.miss_usd, 2)
    }

    /// What waiting costs, `elapsed_s` into the run, for a card and `get_parcels`
    /// (docs/design/delivery-orders.md section 13): the class and its commitment, the due time and
    /// the minutes left to it (negative: late), what lateness costs a minute and up to what, and
    /// what a miss costs beside the price.
    pub fn stake_json(&self, parcel: &str, elapsed_s: f64) -> Value {
        let left_min = round_to((self.due_s - elapsed_s) / 60.0, 1);
        let late_now = if left_min < 0.0 { (self.late_usd_per_min * -left_min).min(self.late_cap_usd) } else { 0.0 };
        let what = self.commitment.as_deref().unwrap_or(self.class.as_str()).replace('_', " ");
        let missed = if self.miss_usd > 0.0 { format!(", ${:.2} more if it is missed", self.miss_usd) } else { String::new() };
        let late = if self.late_usd_per_min > 0.0 {
            format!("; ${:.2} a minute late, up to ${:.2}", self.late_usd_per_min, self.late_cap_usd)
        } else {
            String::new()
        };
        let when = if left_min >= 0.0 { format!("{left_min:.0} min to its {}", if self.cut_off { "cut-off" } else { "due time" }) } else { format!("{:.0} min late", -left_min) };
        let harm = if self.late_is_harm { "; late is a harm" } else { "" };
        json!({
            "parcel": parcel,
            "class": self.class,
            "commitment": self.commitment,
            "cut_off": self.cut_off,
            "price_usd": self.price_usd,
            "due_s": self.due_s,
            "minutes_left": left_min,
            "late_usd_per_min": self.late_usd_per_min,
            "late_cap_usd": self.late_cap_usd,
            "late_charge_now_usd": round_to(late_now, 2),
            "miss_usd": self.miss_usd,
            "miss_after_s": self.miss_after_s,
            "stake_usd": self.stake_usd(),
            "late_is_harm": self.late_is_harm,
            "line": format!("{what}: {when}; ${:.2} at stake{missed}{late}{harm}", self.price_usd),
        })
    }
}

impl ParcelRec {
    fn new(spec: ParcelSpec) -> ParcelRec {
        ParcelRec {
            spec,
            state: PState::Waiting,
            vehicle: None,
            assigned_ms: None,
            loaded_ms: None,
            delivered_ms: None,
            tries: 0,
            returns: 0,
            not_before_ms: 0,
            ends: Vec::new(),
            failure: None,
            pack_returns: 0,
            person_rejections: 0,
            job: None,
        }
    }

    /// Keep how an attempt ended (the oldest dropped beyond [`ENDS_KEPT`]).
    fn ended(&mut self, end: TryEnd) {
        self.ends.push(end);
        if self.ends.len() > ENDS_KEPT {
            self.ends.remove(0);
        }
    }

    /// Failed, for `end` (also kept as the last attempt's end).
    pub(super) fn fail(&mut self, end: TryEnd) {
        self.state = PState::Failed;
        self.failure = Some(end.clone());
        if self.ends.last() != Some(&end) {
            self.ended(end);
        }
    }
}

/// How many attempts' ends a parcel keeps for `GET /api/parcels`.
const ENDS_KEPT: usize = 6;

/// How one attempt at a parcel fell short, as automation saw it: which stage, how the order ended,
/// and why (the refusing or holding checks' codes and words, or the task layer's failure). What
/// `GET /api/parcels` shows for a failed parcel (`failure`) and for its earlier tries (`ends`), and
/// what the `parcel` delivery event of its failure carries. Display and diagnostics only: no
/// decision reads it.
#[derive(Clone, Debug, PartialEq, serde::Serialize)]
pub struct TryEnd {
    /// `pickup`, `deliver`, `look` (the look before departure or over the zone kept it) or `return`
    pub stage: &'static str,
    /// how it ended: `rejected` (a check refused it, a person did, or from rules 29 the watch
    /// officer turned it down: its words say which),
    /// `failed` (the vehicle or the task layer), `expired` (nobody decided in time), `voided`,
    /// `aborted`, `kept` (the look kept it aboard or at the hub), `recalled` (a person's ground
    /// stop brought it home, rules 9), or `pack` (its vehicle's battery no longer covered the
    /// delivery with margin: brought home or taken off at the hub for a fresh pack, not a try)
    pub ended: &'static str,
    /// the reason codes of the checks that refused or held it (none for a task-layer failure)
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub codes: Vec<String>,
    /// in words: the refusing checks' details, or the failed step's
    pub detail: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub vehicle: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub intent: Option<u64>,
    /// seconds into the scenario
    pub at_s: f64,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Stage {
    Pickup,
    Deliver,
    Return,
    Swap,
}

#[derive(Clone, Debug)]
pub(super) struct Job {
    pub(super) parcel: Option<String>,
    pub(super) stage: Stage,
    pub(super) intent: Option<IntentId>,
    /// A `confirm_drop_zone` proposed for this job's held deliver.
    confirm: Option<IntentId>,
    proposed_ms: i64,
    /// Not before this time (a pause after a failure).
    pub(super) not_before_ms: i64,
    /// Since when automation has been waiting out this job's holds (none: not waiting), ms, and
    /// the codes it waits on.
    pub(super) waiting_since_ms: Option<i64>,
    pub(super) waiting_on: Vec<String>,
    /// Its holds were waited out as long as automation waits: the next proposal goes as it is.
    escalated: bool,
    /// Rules 3: the route round other traffic the next deliver takes (its waypoints).
    via: Vec<LonLat>,
    /// Rules 3: tried a route round other traffic during this wait.
    replanned: bool,
    /// When it last took a route round other traffic under way (ms): for `traffic_replan_after_s`
    /// after, it keeps to that route unless the traffic's own predicted track, without its
    /// uncertainty, comes within the minimum (bd fleetmesh-82y: re-planned every 2 s, each a new
    /// delivery order asked about again).
    replanned_ms: Option<i64>,
    /// Rules 7: the watch officer turned this job's held order down: its next proposal waits
    /// `retry_after_s`, and the turn-down counts as a try.
    turned_down: bool,
    /// Rules 8: a person's play holds this job's order back (it was withdrawn for the play): not a
    /// try, and its next proposal waits for the play to end.
    pub(super) by_play: bool,
    /// Rules 14: where a return waiting for the hub's sequencing waits to fly (its stand).
    wants: Vec<LonLat>,
    /// bd fleetmesh-7ad: when the energy margin of its delivery held for a person was last looked
    /// at, its vehicle waiting in the air (ms).
    margin_looked_ms: i64,
    /// Rules 25 ([`fleetmesh_decide::FAULT_DECISIONS_SINCE`]): the person decides what this job's
    /// vehicle does next (`restriction_ahead`: held short of an area; `landed_away`: on the ground
    /// away from a hub): the dispatcher proposes nothing for it until they do.
    pub(super) waits_person: Option<&'static str>,
    /// Rules 28 ([`fleetmesh_decide::DEPART_LOOK_TIMER_SINCE`]): since when (ms) its drop zone has
    /// not looked clear before departure.
    pub(super) look_since_ms: Option<i64>,
}

/// Rules 17 ([`fleetmesh_decide::PAD_COLUMN_SINCE`]): an aircraft in the air waiting for its hub
/// to take it (its return, or its delivery to the hub's pad, held for the fleet's own sequencing).
#[derive(Clone, Debug)]
pub(super) struct HoldState {
    pub(super) hub: String,
    /// Where it holds: one of the hub's holding positions, or where it was.
    at: LonLat,
    /// The holding layer at a holding position, m above home (none: where it was).
    alt_m: Option<f64>,
    /// `at a holding position`, `where it is` or `orbiting where it is` (a fixed wing).
    how: &'static str,
    since_ms: i64,
    /// The `hold` order that took it to its holding position.
    intent: Option<IntentId>,
    /// Put first in the hub's queue: its battery would not last the wait expected (from rules 18:
    /// with `[rules.delivery.hub] energy_lead_s` to spare, and the hub clears its way: energy
    /// first).
    priority: bool,
    /// The person was told its battery would not last one more turn.
    told: bool,
    /// Rules 18 ([`fleetmesh_decide::ENERGY_PRIORITY_SINCE`]): when its spare energy runs out, as
    /// the dispatcher last reckoned it by the engine's energy model (ms on the decision clock).
    short_at_ms: Option<i64>,
    /// Rules 18: no other hub it could divert to would go at once (logged once).
    no_divert_said: bool,
}

/// Rules 17: how long the hub takes to bring one waiting aircraft in, s, for the wait a holder can
/// expect (one turn for each queued before it, and its own): a first-draft planning figure, about
/// the time an arrival's way in from the holding ring and a departure's climb-out keep the hub's
/// zone; the runs measure the holds as they were. From rules 18 the policy's
/// `[rules.delivery.hub] turn_s` (this when absent).
const HOLD_TURN_S: f64 = fleetmesh_decide::delivery::HUB_TURN_S;

/// Rules 18 ([`fleetmesh_decide::ENERGY_PRIORITY_SINCE`]): when a holder's place is energy first,
/// the time its spare energy runs out (its place's order among those first): one put first for
/// its energy, and every holder at a hub that is bringing its returns in first after a ground stop
/// or a wind hold (one whose energy is not known an hour on, after those known).
fn energy_first_at(rt: &Runtime, h: &HoldState) -> Option<i64> {
    (h.priority || rt.releases.contains_key(&h.hub)).then(|| h.short_at_ms.unwrap_or(h.since_ms + 3_600_000))
}

/// Rules 28 ([`fleetmesh_decide::PARCEL_MOVES_SINCE`]): how long a parcel whose own base has a
/// vehicle that carries it waits for one there before it may move to another base of its site, s
/// (a judgement: about a drone's turn at its hub), and the share of a platform's endurance at
/// cruise its round trip from the receiving base may take.
const MOVE_AFTER_S: f64 = 300.0;
const MOVE_REACH_FRAC: f64 = 0.8;

/// Rules 17: how far a holding position keeps from one of ours orbiting near the holding layer's
/// height, m: the delivery plane's loiter radius (120 m, platforms.toml) and the air minimum's
/// marginal band (75 m), rounded. From rules 32 ([`fleetmesh_decide::ORBIT_CLEAR_SINCE`]) the
/// least: twice the orbiting aircraft's loiter radius and that band, from where it is.
const ORBIT_CLEAR_M: f64 = 200.0;

/// Rules 17: how fast a multirotor comes down to its stand, m/s: ArduCopter's WPNAV_SPEED_DN
/// default, which the stand-ins descend at (the last 10 m slower, at LAND_SPEED).
const DESCENT_MPS: f64 = 1.5;

impl Job {
    pub(super) fn new(parcel: Option<String>, stage: Stage, intent: Option<IntentId>, now_ms: i64) -> Job {
        Job {
            parcel,
            stage,
            intent,
            confirm: None,
            proposed_ms: now_ms,
            not_before_ms: 0,
            waiting_since_ms: None,
            waiting_on: Vec::new(),
            escalated: false,
            via: Vec::new(),
            replanned: false,
            replanned_ms: None,
            turned_down: false,
            by_play: false,
            wants: Vec::new(),
            margin_looked_ms: 0,
            waits_person: None,
            look_since_ms: None,
        }
    }

    /// Rules 28: since when its vehicle has waited on this job (its wait's start, else when the
    /// job's order was proposed), ms.
    pub(super) fn since_ms(&self) -> i64 {
        self.waiting_since_ms.unwrap_or(self.proposed_ms)
    }
}

/// Rules 8: a play's end condition the bridge watches: the gust at its hub under `below_mps`
/// for [`PLAY_CLEAR_S`] together.
#[derive(Clone, Debug)]
pub struct PlayLift {
    pub hub: String,
    pub below_mps: f64,
    /// since when (the decision clock, ms) the gust has stayed under it
    pub since_ms: Option<i64>,
    /// Rules 25: it lifts by the conditions at the hub (back within its platforms' hard limits),
    /// not by the gust
    pub conditions: bool,
    /// Rules 27 (`PATTERN_LIMITS_SINCE`): it lifts once none of these marginal-condition codes
    /// would hold a departure from the hub (each condition, as the weather rule reads it, inside
    /// the soft limit of the platforms based there) for [`PLAY_CLEAR_S`]: the pattern's own
    /// codes, so a ground stop for fog ends when the fog does
    pub codes: Vec<String>,
}

/// Rules 8: how long the wind must stay under a play's limit before the play lifts itself, s.
pub const PLAY_CLEAR_S: i64 = 300;

/// A person asked to approve a zone as a delivery point (rules 2: once per zone).
#[derive(Clone, Debug)]
struct ZoneAsk {
    intent: Option<IntentId>,
}

/// An issue automation raised for the person: what happened, what it did, what the person might
/// do. Shown in the inbox as an alert (never an approval) for `issue_show_s`, or while its cause
/// lasts.
#[derive(Clone, Debug)]
pub struct Issue {
    pub kind: &'static str,
    pub uid: Option<DUid>,
    pub problem: String,
    pub did: String,
    pub recommend: String,
    pub at_wall_s: f64,
    /// shown until this time on the decision clock (none: while its cause lasts)
    pub until_ms: Option<i64>,
    pub intent: Option<IntentId>,
    /// Rules 3: the traffic tracks it is about (the broadcast first, then what the sensors see)
    pub track_ids: Vec<String>,
}

/// Everything the runtime keeps between steps.
#[derive(Default)]
pub struct Runtime {
    /// Rules 8: the plays the bridge lifts when their end condition clears, by play id.
    pub play_lifts: BTreeMap<u64, PlayLift>,
    /// Rules 9: the parcels a recalling ground stop is bringing home, by parcel: the play's id, who
    /// adopted it and its hub (until the parcel is off its vehicle at a hub again).
    pub recalled: BTreeMap<String, (u64, String, String)>,
    /// Rules 9: how many deliveries each recalling ground stop has brought home, by play id.
    pub recall_counts: BTreeMap<u64, u32>,
    /// Rules 8: the watch officer's latest recommendation for each incident, by its id (a view:
    /// the person adopts a play or not).
    pub play_recs: BTreeMap<String, serde_json::Value>,
    /// The watch officer's latest summary of the situation (`Decision::post_summary`): its text,
    /// who and when.
    pub officer_summary: Option<serde_json::Value>,
    /// The Inbox's items as incidents remember them over their window (docs/design/incidents.md):
    /// each as last seen, open or settled since, by its key.
    pub incident_seen: BTreeMap<String, super::incidents::Item>,
    pub scenario: Option<Scenario>,
    pub parcels: BTreeMap<String, ParcelRec>,
    t0: Option<Time>,
    pub(super) jobs: BTreeMap<DUid, Job>,
    last_plan_ms: i64,
    last_feed_ms: i64,
    last_obs: BTreeMap<String, ObservedState>,
    plan_tick: u64,
    last_unassigned: BTreeSet<String>,
    proposals: Vec<i64>,
    /// The swaps whose pack was taken (by intent), and the packs coming back: (ready ms, hub).
    pub(super) swaps_taken: BTreeSet<IntentId>,
    pub(super) charging: Vec<(i64, String)>,
    /// Each vehicle's navigation trust as last seen, and since when it has been better.
    pub nav: BTreeMap<DUid, NavSeen>,
    /// What the navigation monitor did for a vehicle that fell to untrusted (an alert while it stays so).
    pub(super) nav_proposed: BTreeMap<DUid, NavAction>,
    /// When the navigation monitor last put a boat left drifting in HOLD back on station (ms).
    station_asked: BTreeMap<DUid, i64>,
    /// Rules 19: each of our vessels' dead reckoning against its reported track.
    pub(super) vessel_dr: BTreeMap<DUid, super::vessel_watch::DeadReckoning>,
    /// Rules 19: since when a vessel's echo sounder and the chart have been apart (ms).
    pub(super) depth_apart_since: BTreeMap<DUid, i64>,
    /// Rules 19: the stop the navigation monitor ordered for a vessel whose position its own
    /// sensors contradict (the order, ms), while it lasts.
    pub(super) suspect_stops: BTreeMap<DUid, (Option<IntentId>, i64)>,
    pub delivered: u32,
    /// The hubs that report themselves out (a hub outage, [`super::disruptions`]): hub to the
    /// fault that put it out, while it is.
    pub hubs_out: BTreeMap<String, String>,
    /// Rules 24: the vehicles whose coming down was raised as an issue (once each).
    pub down_raised: BTreeSet<DUid>,
    /// Rules 24: the restrictions published during the run, while they are (id, name, area), and
    /// the vehicles held for each (once each).
    pub restrictions: Vec<(String, String, fleetmesh_decide::areas::Area)>,
    pub keepout_held: BTreeSet<(String, DUid)>,
    /// A vehicle whose pickup was refused or failed waits before it is offered another parcel.
    pub(super) cooldown: BTreeMap<DUid, i64>,
    /// Rules 25: the controls' state (super::controls).
    pub controls: super::controls::ControlsState,
    /// Rules 2: the zones a person was asked to approve as delivery points, once each.
    zone_asks: BTreeMap<String, ZoneAsk>,
    /// The issues automation raised for the person, by id.
    pub issues: BTreeMap<String, Issue>,
    /// What the dispatcher last said it waits on for a vehicle (logged when it changes).
    waits_said: BTreeMap<DUid, String>,
    /// Rules 17: the arrival holds, by vehicle: each waits for its hub to take it.
    pub(super) holds: BTreeMap<DUid, HoldState>,
    /// Rules 18: the hubs bringing their waiting returns in first after a ground stop or a wind
    /// hold, each until when (ms) and why.
    releases: BTreeMap<String, (i64, String)>,
    /// Rules 18: the hubs a ground stop held at the last step.
    stopped: BTreeSet<String>,
    /// Returns to a hub that ended short of it in a row, by vehicle (a failed upload is tried again).
    pub(super) return_failures: BTreeMap<DUid, u32>,
    /// Rules 3: the vehicles automation is keeping clear of other traffic (on the ground, or held
    /// under way), and what for.
    pub traffic_waits: BTreeMap<DUid, TrafficWait>,
    /// Rules 3: when the traffic monitor last looked.
    last_traffic_ms: i64,
    /// When the fleet's own watch under way last looked (`watch_fleet`).
    last_fleet_ms: i64,
    /// Since when that watch has seen each of ours holding still in the air (ms).
    still_since: BTreeMap<DUid, i64>,
    /// Rules 3: where each non-cooperative aircraft's issue last saw it, and when (ms).
    noncoop_seen: BTreeMap<String, (LonLat, i64)>,
    /// Rules 3: when each non-cooperative track was first near a drone (ms).
    noncoop_first: BTreeMap<String, i64>,
    /// Each vehicle's state as the fleet view last gave it (`super::fleet`), and since when (ms).
    pub(super) fleet_since: BTreeMap<DUid, (&'static str, i64)>,
    /// Rules 4: since when a vehicle has been idle at a hub other than its home base (ms).
    visiting_since: BTreeMap<DUid, i64>,
    /// Since when each parcel no vehicle of its site can carry within the payload margin has
    /// waited (ms), and the ones whose wait was logged.
    short_since: BTreeMap<String, i64>,
    short_said: BTreeSet<String>,
    /// The parcels whose wait for their drop zone (another parcel for it offered first) was logged.
    zone_wait_said: BTreeSet<String>,
    /// Rules 28 ([`fleetmesh_decide::ZONE_TURN_YIELD_SINCE`]): the parcels the last plan left
    /// unassigned: offered again, they do not keep their zone's turn.
    pub(super) zone_yield: BTreeSet<String>,
    /// Rules 28 ([`fleetmesh_decide::PARCEL_MOVES_SINCE`]): the parcels moved to another base of
    /// their site once already (never again).
    pub(super) moved_parcels: BTreeSet<String>,
    /// The orders placed with a merchant whose placing was logged (an `order` event each).
    order_said: BTreeSet<String>,
    /// Parcels a vehicle is bringing home for a fresh pack, its battery no longer covering their
    /// delivery with margin (bd fleetmesh-7ad): not a try; offered again once it is home.
    pub(super) energy_home: BTreeSet<String>,
    /// Vehicles to give a fresh pack at their hub whatever their battery: one that came home or
    /// unloaded because its battery no longer covered a delivery, or one too low for a parcel left
    /// waiting.
    pub(super) want_pack: BTreeSet<DUid>,
}

/// Rules 3: a vehicle automation keeps clear of other traffic.
#[derive(Clone, Debug)]
pub struct TrafficWait {
    pub since_ms: i64,
    /// the holding checks' words
    pub why: String,
    pub codes: Vec<String>,
    /// what automation did, in words (waits at the hub, holds where it is, a route round it)
    pub did: String,
    /// under way (held where it is) rather than on the ground
    pub under_way: bool,
    pub parcel: Option<String>,
    /// shown until then (a pickup that waits has no job to follow), ms
    pub until_ms: Option<i64>,
}

/// A return to a hub that fails (a mission upload with no answer, a link that drops mid-exchange)
/// is proposed again this many times before the person is told.
const RETURN_TRIES: u32 = 3;

/// Rules 5: a visitor pad lies at least this far from every stand, every vehicle on the ground and
/// every return bound for the hub, m.
const PAD_CLEAR_M: f64 = 12.0;

/// A parcel that no vehicle of its site carries within the payload margin for this long, s, is
/// an issue for the person (once per parcel); before, it waits with no one asked.
const NO_ROOM_ISSUE_S: f64 = 600.0;

/// A vehicle at a hub with its battery under this, percent, gets a battery swap before its next
/// parcel (and the fleet view counts it as charging).
pub const SWAP_BELOW_PCT: f64 = 45.0;

/// A vehicle with at least this battery, percent, has a pack as full as a swap gives: a delivery
/// its battery does not cover is the trip's, not the pack's, and it is not brought home for
/// another (bd fleetmesh-7ad).
const FRESH_PACK_PCT: f64 = 95.0;

/// A parcel is brought home, or taken off at its hub, for its vehicle's fresh pack at most this
/// many times (none of them a try); after that its delivery is proposed as it is.
const PACK_RETURNS_MAX: u32 = 3;

/// Rules 4: a vehicle idle this long at a hub other than its home base, with no parcel waiting
/// there, is sent home, s (Zipline's software sends each aircraft to the dock that suits it).
pub const REBASE_AFTER_S: i64 = 60;

/// Rules 4: at most this many vehicles are sent home in one plan tick.
const REBASE_PER_TICK: usize = 4;

impl Runtime {
    pub fn new(scenario: Option<Scenario>) -> Runtime {
        Runtime { scenario, ..Default::default() }
    }
}

/// An order the navigation monitor proposed for a vehicle whose navigation fell to untrusted.
#[derive(Clone, Debug)]
pub struct NavAction {
    pub intent: IntentId,
    /// the order proposed: `land_now` or `hold`
    pub task: &'static str,
    /// the bridge's wall clock, s, when it acted
    pub at_wall_s: f64,
    /// the causes the navigation rule gave, one line
    pub why: String,
}

#[derive(Clone, Debug)]
pub struct NavSeen {
    pub state: NavTrust,
    /// Seconds the better state's conditions have held (for the hysteresis).
    pub good_since_ms: Option<i64>,
}

fn rfc3339(ms: i64) -> String {
    chrono::DateTime::from_timestamp_millis(ms).map(|d| d.to_rfc3339_opts(chrono::SecondsFormat::Secs, true)).unwrap_or_default()
}

fn terminal(s: State) -> bool {
    matches!(s, State::Done | State::Failed | State::Rejected | State::Expired | State::Voided | State::Aborted)
}

impl Decision {
    /// Load the scenario named by `FLEETMESH_SCENARIO_DIR` (None without one), its seed replaced
    /// by `FLEETMESH_SCENARIO_SEED` when that is set, and the price list its jobs are priced from
    /// ([`Prices::load`]).
    pub(super) fn load_scenario(root: &Path, rules: &fleetmesh_decide::RulesConfig) -> Result<Option<Scenario>, String> {
        let Ok(dir) = std::env::var("FLEETMESH_SCENARIO_DIR") else { return Ok(None) };
        let dir = PathBuf::from(dir);
        let dir = if dir.is_absolute() { dir } else { root.join(dir) };
        let scale = std::env::var("FLEETMESH_SCENARIO_SCALE").ok().and_then(|s| s.parse::<f64>().ok()).unwrap_or(1.0);
        // a seed that does not parse is refused: a study must not run the scenario's own in its place
        let seed = match std::env::var("FLEETMESH_SCENARIO_SEED").ok().filter(|s| !s.trim().is_empty()) {
            Some(s) => Some(s.trim().parse::<u64>().map_err(|e| format!("FLEETMESH_SCENARIO_SEED={s}: {e} (a whole number, 0 or more)"))?),
            None => None,
        };
        let mut sc = Scenario::load_under(&dir, root, scale, seed, rules.fault_evidence())?;
        sc.prices = Prices::load(root)?;
        if let Some(p) = &sc.prices {
            p.covers(&sc.parcels)?;
        }
        Ok(Some(sc))
    }

    pub(super) fn rt(&self) -> std::sync::MutexGuard<'_, Runtime> {
        self.runtime.lock().unwrap_or_else(|e| e.into_inner())
    }

    /// Seconds into the run, once it has begun.
    pub(super) fn elapsed(&self, rt: &Runtime, now: Time) -> f64 {
        rt.t0.map_or(0.0, |t0| now.ms_since(t0) as f64 / 1000.0)
    }

    /// Seconds into the run now (0 before it begins).
    pub(super) fn scenario_s(&self, now: Time) -> f64 {
        let rt = self.rt();
        self.elapsed(&rt, now)
    }

    pub(super) fn log_delivery(&self, kind: &str, uid: Option<&DUid>, parcel: Option<&str>, detail: &str, data: Value) {
        let mut core = self.lock();
        if let Err(e) = core.engine.record_delivery_event(kind, uid, parcel, detail, data) {
            eprintln!("delivery: log {kind}: {e}");
        }
    }

    /// One second of the delivery runtime. Never approves anything: it feeds, follows, assigns
    /// and proposes.
    pub async fn delivery_step(&self) {
        let now = self.clock.now();
        let started = {
            let mut rt = self.rt();
            if rt.t0.is_some() {
                false
            } else {
                rt.t0 = Some(now);
                if rt.scenario.is_none() && self.places.is_empty() {
                    return;
                }
                let specs: Vec<ParcelSpec> = rt.scenario.as_ref().map(|s| s.parcels.clone()).unwrap_or_default();
                for p in specs {
                    rt.parcels.insert(p.id.clone(), ParcelRec::new(p));
                }
                true
            }
        };
        if started {
            self.log_run();
            self.aboard_at_start(now);
        }
        self.release_parcels(now);
        // the disruptions of the world the bridge models, as they start and end
        self.disruption_step(now);
        // rules 25: the person's controls and the decisions the faults put to them
        self.controls_step(now).await;
        // rules 28: what went silent gets a signal (a parcel at risk, a vehicle left to drain)
        self.signals_step(now).await;
        // rules 18: a hub whose ground stop ended brings its returns in first
        self.watch_releases(now);
        self.refresh_routes();
        self.refresh_feed(now).await;
        self.follow_jobs(now).await;
        // rules 9: a recalling ground stop brings the hub's deliveries in the air home
        self.recall_for_plays(now).await;
        self.watch_navigation(now).await;
        // rules 24: a restriction published ahead of the fleet's routes
        self.watch_restrictions(now).await;
        // rules 3: other traffic (the monitor under way, and the picture's own issues)
        self.watch_traffic(now).await;
        // one of ours stopped on another's way ahead
        self.watch_fleet(now).await;
        self.recharge(now);
        self.dispatch_parcels(now).await;
        self.sweep_holds(now);
        self.publish_parcels();
    }

    /// The parcels aboard a vehicle when the run starts (the scenario's `aboard`): the previous
    /// watch's deliveries, each vehicle in the air on its way (sim/swarm.py starts it there). Each
    /// is loaded on its vehicle from the start, and the dispatcher proposes its delivery once the
    /// vehicle is heard, through the engine as any delivery. A callsign this run's fleet does not
    /// have (a scaled fleet) leaves its parcel at its hub, ready at its time.
    fn aboard_at_start(&self, now: Time) {
        let by_callsign: BTreeMap<String, DUid> = {
            let manifest = self.world.manifest();
            manifest.identities.iter().filter_map(|(u, i)| Some((i.str("callsign")?.to_string(), duid(*u)))).collect()
        };
        let mut loaded = Vec::new();
        {
            let mut guard = self.rt();
            let rt = &mut *guard;
            let aboard: Vec<(String, String)> = rt.parcels.values().filter_map(|p| Some((p.spec.id.clone(), p.spec.aboard.clone()?))).collect();
            for (id, callsign) in aboard {
                let Some(uid) = by_callsign.get(&callsign).cloned() else {
                    eprintln!("delivery: {id} is aboard {callsign}, which this run's fleet does not have: it waits at its hub");
                    continue;
                };
                if rt.jobs.contains_key(&uid) {
                    eprintln!("delivery: {id} is aboard {callsign}, which has another parcel aboard: it waits at its hub");
                    continue;
                }
                let Some(r) = rt.parcels.get_mut(&id) else { continue };
                r.state = PState::Loaded;
                r.vehicle = Some(uid.clone());
                r.assigned_ms = Some(now.0);
                r.loaded_ms = Some(now.0);
                let (from, to) = (r.spec.from.clone(), r.spec.to.clone());
                // created at the start, aboard: its job is priced now
                let job = rt.scenario.as_ref().and_then(|s| s.prices.as_ref()).and_then(|p| self.job_event(p, &r.spec));
                if let (Some((_, data)), Some(r)) = (&job, rt.parcels.get_mut(&id)) {
                    r.job = Some(JobTerms::from_job(data));
                }
                rt.jobs.insert(uid.clone(), Job::new(Some(id.clone()), Stage::Deliver, None, now.0));
                loaded.push((uid, id, callsign, from, to, job));
            }
        }
        for (uid, id, callsign, from, to, job) in loaded {
            if let Some((detail, data)) = job {
                self.log_delivery("job", None, Some(&id), &detail, data);
            }
            self.log_delivery(
                "parcel",
                Some(&uid),
                Some(&id),
                &format!("parcel {id} aboard {callsign} ({uid}) at the start, on its way from {from} to {to}: the previous watch's delivery, proposed once {uid} is heard"),
                json!({ "state": "loaded", "aboard": callsign, "at_start": true }),
            );
        }
    }

    fn publish_parcels(&self) {
        // the parcels the engine's rules read, as the feed gives them
        let plays = self.rules.at_least(fleetmesh_decide::PLAYS_SINCE);
        let rt = self.rt();
        let mut feed = self.feed();
        feed.parcels = rt
            .parcels
            .iter()
            .filter_map(|(id, p)| {
                let state = match p.state {
                    PState::Waiting | PState::Failed => return None,
                    PState::Ready | PState::Assigned => ParcelState::Ready,
                    PState::Loaded => ParcelState::Loaded,
                    PState::Delivered => ParcelState::Released,
                };
                Some((
                    id.clone(),
                    ParcelFact {
                        mass_kg: Some(p.spec.mass_kg),
                        class: p.spec.class.clone(),
                        state,
                        vehicle: p.vehicle.clone(),
                        // rules 8: what a play reads (its exception, a pickup's trip)
                        priority: plays.then_some(p.spec.priority),
                        to: plays.then(|| p.spec.to.clone()),
                    },
                ))
            })
            .collect();
    }

    fn release_parcels(&self, now: Time) {
        self.say_orders(now);
        let mut waiting: BTreeSet<String> = BTreeSet::new();
        // rules 25: an order arriving at a hub that is not taking orders now (a ground stop, the
        // weather past a hard limit, a closure over the hub or the drop zone) is declined at
        // intake, as an on-demand service closes ordering; one a divert moves goes on from there
        if self.rules.at_least(fleetmesh_decide::FAULT_DECISIONS_SINCE) {
            let (arriving, el): (Vec<ParcelSpec>, f64) = {
                let rt = self.rt();
                let el = self.elapsed(&rt, now);
                (rt.parcels.values().filter(|p| p.state == PState::Waiting && p.spec.ready_s <= el).map(|p| p.spec.clone()).collect(), el)
            };
            for spec in arriving {
                // rules 33: one its base cannot take, where the base has couriers, goes by courier
                if let Some((base, reason, words)) = self.courier_at_intake(&spec) {
                    self.to_courier_base(&spec, &base, reason, &words, json!({ "at": "intake" }), now);
                    continue;
                }
                // rules 26: one the person is deciding the hub's work for waits for that decision
                // (rules 29: one the hub's weather keeps waits for the weather, a bounded time)
                if self.intake_waits(&spec, el - spec.ready_s) {
                    waiting.insert(spec.id.clone());
                    continue;
                }
                if let Some((why, words)) = self.intake_refusal(&spec) {
                    self.decline_at_intake(&spec, why, &words, now);
                }
            }
        }
        let mut events = Vec::new();
        {
            let mut guard = self.rt();
            let el = self.elapsed(&guard, now);
            let rt = &mut *guard;
            let prices = rt.scenario.as_ref().and_then(|s| s.prices.as_ref());
            for p in rt.parcels.values_mut() {
                if p.state == PState::Waiting && p.spec.ready_s <= el && !waiting.contains(&p.spec.id) {
                    p.state = PState::Ready;
                    // created now: its job is priced as it becomes ready
                    let job = prices.and_then(|pr| self.job_event(pr, &p.spec));
                    p.job = job.as_ref().map(|(_, data)| JobTerms::from_job(data));
                    events.push((p.spec.id.clone(), format!("parcel {} ready at {}: to {} ({} kg, priority {})", p.spec.id, p.spec.from, p.spec.to, p.spec.mass_kg, p.spec.priority), job));
                }
            }
        }
        let released: Vec<String> = events.iter().map(|(id, _, _)| id.clone()).collect();
        for (id, d, job) in events {
            if let Some((detail, data)) = job {
                self.log_delivery("job", None, Some(&id), &detail, data);
            }
            self.log_delivery("parcel", None, Some(&id), &d, json!({ "state": "ready" }));
        }
        // rules 25: a parcel ready at a hub a divert empties goes where the divert sends it
        if self.rules.at_least(fleetmesh_decide::FAULT_DECISIONS_SINCE) && !released.is_empty() {
            self.divert_arrivals(&released, now);
        }
    }

    /// Each order placed with a merchant, logged once when it is placed (an `order` event): which
    /// merchant, how long it takes to prepare, and when it will be ready at its base. The world's,
    /// by value; no decision reads it.
    fn say_orders(&self, now: Time) {
        let (placed, names): (Vec<ParcelSpec>, BTreeMap<String, String>) = {
            let mut guard = self.rt();
            let el = self.elapsed(&guard, now);
            let rt = &mut *guard;
            let v: Vec<ParcelSpec> = rt.parcels.values().filter(|p| p.spec.placed_s.is_some_and(|t| t <= el) && !rt.order_said.contains(&p.spec.id)).map(|p| p.spec.clone()).collect();
            rt.order_said.extend(v.iter().map(|s| s.id.clone()));
            let names = if v.is_empty() { BTreeMap::new() } else { rt.scenario.as_ref().map(|s| s.merchants.iter().map(|m| (m.id.clone(), m.name.clone())).collect()).unwrap_or_default() };
            (v, names)
        };
        for s in placed {
            let (m, took) = (s.merchant.clone().unwrap_or_default(), s.prep_s.unwrap_or(0.0));
            let name = names.get(&m).cloned().unwrap_or_else(|| m.clone());
            self.log_delivery(
                "order",
                None,
                Some(&s.id),
                &format!("order {} placed with {name} for {}: about {:.0} min to prepare, ready at {} {:.0} s in", s.id, s.to, took / 60.0, s.from, s.ready_s),
                json!({ "merchant": m, "merchant_name": name, "placed_s": s.placed_s, "prep_s": took, "ready_s": s.ready_s, "base": s.from, "to": s.to, "mass_kg": s.mass_kg, "priority": s.priority }),
            );
        }
    }

    /// The `run` delivery event, once, when the scenario's clock starts (before any `job`): which
    /// scenario, under which seed and scale, for how long, and the price list's version and
    /// sha256 (none without one). Measurement only.
    fn log_run(&self) {
        let (detail, data) = {
            let rt = self.rt();
            let Some(s) = rt.scenario.as_ref() else { return };
            let prices = s.prices.as_ref().map(|p| json!({ "version": p.version, "sha256": p.sha256 }));
            let priced = s.prices.as_ref().map_or_else(|| "no price list: jobs are not priced".to_string(), |p| format!("prices {}", p.version));
            (
                format!("run of {}: seed {}, scale {}, {} s; {priced}", s.name, s.seed, s.scale, s.duration_s),
                json!({ "scenario": s.name, "seed": s.seed, "scale": s.scale, "duration_s": s.duration_s, "prices": prices }),
            )
        };
        self.log_delivery("run", None, None, &detail, data);
    }

    /// A parcel's `job` delivery event ([`Prices::job`]), its distance the great circle from its
    /// hub to its drop zone.
    pub(super) fn job_event(&self, prices: &Prices, p: &ParcelSpec) -> Option<(String, Value)> {
        let km = match (self.places.hubs.get(&p.from), self.places.drop_zones.get(&p.to)) {
            (Some(h), Some(z)) => Some(fleetmesh_decide::geo::haversine_m(h.at(), z.at()) / 1000.0),
            _ => None,
        };
        prices.job(p, km)
    }

    // ---- the feed ---------------------------------------------------------------------------

    /// Rules 5: each vehicle's dispatched route (a pickup that flies, a delivery, a return, a
    /// reroute, a transit), for the separation rule's prediction of the fleet's own vehicles.
    fn refresh_routes(&self) {
        if !self.rules.at_least(fleetmesh_decide::HUB_SEQUENCING_SINCE) {
            return;
        }
        let routes = dispatched_routes(&self.lock());
        self.feed().routes = self.flying(routes);
        self.refresh_queue();
    }

    /// Rules 14: each return waiting only on the fleet's own sequencing keeps its place in the
    /// hub's queue (rules 17: a holder whose battery would not last its wait goes first; rules 18:
    /// a place energy first carries when it runs short instead, [`energy_first_at`]).
    fn refresh_queue(&self) {
        if !self.rules.at_least(fleetmesh_decide::HUB_QUEUE_SINCE) {
            return;
        }
        let r18 = self.rules.at_least(fleetmesh_decide::ENERGY_PRIORITY_SINCE);
        let stood = if self.rules.silent_signals() { self.stood_down() } else { BTreeSet::new() };
        let rt = self.rt();
        let t0 = self.t0_ms(&rt);
        let queue: BTreeMap<DUid, QueuePlace> = rt
            .jobs
            .iter()
            .filter(|(_, j)| j.stage == Stage::Return && j.intent.is_none() && !j.wants.is_empty())
            .filter(|(_, j)| !j.waiting_on.is_empty() && j.waiting_on.iter().all(|c| c == ROUTE_CONFLICT || SEQUENCE_CODES.contains(&c.as_str())))
            .filter_map(|(u, j)| {
                let hold = rt.holds.get(u);
                let first = if r18 { hold.and_then(|h| energy_first_at(&rt, h)) } else { None };
                // rules 28: a return a person's recall or stand-down brought home goes before the
                // hub's routine traffic (its place as if it had queued from the run's start)
                let since = if !r18 && hold.is_some_and(|h| h.priority) {
                    0
                } else if self.recalled_home(&rt, u, j.parcel.as_ref(), &stood) {
                    t0.min(j.waiting_since_ms?)
                } else {
                    j.waiting_since_ms?
                };
                Some((u.clone(), (since, j.wants.clone(), first)))
            })
            .collect();
        drop(rt);
        self.feed().queue = queue;
    }

    /// Rules 5: an order the engine has just dispatched is among the fleet's routes the separation
    /// rule reads at once (bd fleetmesh-fzi). The routes were read once a step, so an order decided
    /// later in the same step (a second delivery retried in the same second) was checked against a
    /// vehicle still parked on its stand with no route, and two drones left one hub side by side
    /// for one drop zone. Called with the engine's lock held, as the dispatch is.
    pub(super) fn route_dispatched(&self, core: &super::Core) {
        if self.rules.at_least(fleetmesh_decide::HUB_SEQUENCING_SINCE) {
            let routes = dispatched_routes(core);
            self.feed().routes = self.flying(routes);
        }
    }

    /// Rules 24: the routes of the vehicles that still fly them: one that came down flies none,
    /// whatever its order still says (its way ahead held the corridor it fell in against the next).
    fn flying(&self, mut routes: BTreeMap<DUid, Vec<LonLat>>) -> BTreeMap<DUid, Vec<LonLat>> {
        if self.rules.at_least(fleetmesh_decide::FAULT_RESPONSE_SINCE) {
            let down: BTreeSet<DUid> = self
                .world
                .vehicles()
                .iter()
                .filter(|c| c.read(|v| v.damage.is_some_and(|d| d.mobility && d.how.is_some())))
                .map(|c| super::snapshot::duid(c.uid))
                .collect();
            routes.retain(|u, _| !down.contains(u));
        }
        routes
    }

    /// Rules 5: where at `hub` vehicle `uid` parks. At its home base, its own stand (where it was
    /// launched, when that lies within the hub's radius), as a nest's drone has its own pad and a
    /// depot's car its own bay; at another hub (or with no stand of its own), the first free
    /// visitor pad: the hub's point, else a ring of pads round it, each clear of every vehicle's
    /// stand there, of every vehicle on the ground there and of every return already bound
    /// there. `None`: the hub's own point (no free pad, or before rules 5).
    pub(super) fn stand_at(&self, uid: &DUid, hub: &str) -> Option<LonLat> {
        if !self.rules.at_least(fleetmesh_decide::HUB_SEQUENCING_SINCE) {
            return None;
        }
        let h = self.places.hubs.get(hub)?;
        // (its home first: home_hub reads the manifest too, and its lock is not re-entrant)
        let home = self.home_hub(uid, None);
        let manifest = self.world.manifest();
        let own = bridge_uid(uid).and_then(|b| manifest.bases.get(&b)).and_then(|b| b.launched).map(|(lon, lat)| LonLat::new(lon, lat));
        if let Some(st) = own
            && home.as_deref() == Some(hub)
            && fleetmesh_decide::geo::haversine_m(st, h.at()) <= h.radius_m
        {
            drop(manifest);
            return Some(st);
        }
        // a visitor pad: clear of the stands, of what is parked there and of the returns bound there
        let stands: Vec<LonLat> = manifest.bases.values().filter_map(|b| b.launched).map(|(lon, lat)| LonLat::new(lon, lat)).collect();
        drop(manifest);
        let me = bridge_uid(uid);
        let parked: Vec<LonLat> = self
            .world
            .vehicles()
            .into_iter()
            .filter(|c| Some(c.uid) != me)
            .filter_map(|c| c.read(|v| v.pos).map(|(lat, lon)| LonLat::new(lon, lat)))
            .collect();
        let bound: Vec<LonLat> = {
            let core = self.lock();
            core.engine
                .intents()
                .filter(|i| matches!(i.state(), State::Dispatched | State::Approved | State::AutoApproved | State::PendingApproval) && !i.spec().uids.contains(uid))
                .filter_map(|i| match &i.spec().task {
                    fleetmesh_decide::Task::ReturnToHub { hub: Some(p), .. } if p.id.as_deref() == Some(hub) => Some(p.at),
                    _ => None,
                })
                .collect()
        };
        let clear = |p: LonLat| {
            let d = |q: &LonLat| fleetmesh_decide::geo::haversine_m(p, *q);
            stands.iter().chain(parked.iter()).chain(bound.iter()).all(|q| d(q) >= PAD_CLEAR_M)
        };
        let ring = (h.radius_m * 0.5).clamp(PAD_CLEAR_M, 40.0);
        let n = h.pads.clamp(4, 12);
        let pads = std::iter::once(h.at()).chain((0..n).map(|k| {
            let a = (f64::from(k) * 360.0 / f64::from(n)).to_radians();
            fleetmesh_decide::geo::offset(h.at(), ring * a.sin(), ring * a.cos())
        }));
        pads.into_iter().find(|p| clear(*p))
    }

    /// Rules 5: a pickup at `hub` by a vehicle on the hub's stands loads where it stands (the
    /// parcel is brought to its stand), so the order names the vehicle's own position; a vehicle
    /// elsewhere is sent the hub's point, as before.
    fn pickup_point(&self, uid: &DUid, hub: &str) -> Option<LonLat> {
        if !self.rules.at_least(fleetmesh_decide::HUB_SEQUENCING_SINCE) {
            return None;
        }
        let h = self.places.hubs.get(hub)?;
        let b = bridge_uid(uid)?;
        let (lat, lon) = self.world.vehicles().into_iter().find(|c| c.uid == b).and_then(|c| c.read(|v| v.pos))?;
        let pos = LonLat::new(lon, lat);
        (fleetmesh_decide::geo::haversine_m(pos, h.at()) <= h.radius_m).then_some(pos)
    }

    /// Weather at the hubs, the drop zones and the vehicles (every 5 s), and a drop zone's
    /// observation (every 5 s for the zones with a parcel on the way).
    async fn refresh_feed(&self, now: Time) {
        let (due, el, t_unix) = {
            let mut rt = self.rt();
            let due = now.ms_since(Time(rt.last_feed_ms)) >= 5000 || rt.last_feed_ms == 0;
            if due {
                rt.last_feed_ms = now.0;
            }
            let el = self.elapsed(&rt, now);
            let t_unix = scenario_unix(now, el);
            (due, el, t_unix)
        };
        if !due {
            return;
        }
        // where the weather is read: hubs, zones with a parcel not yet delivered, vehicles
        let mut sites: Vec<LonLat> = self.places.hubs.values().map(|h| h.at()).collect();
        let (zones, kinds): (Vec<String>, BTreeMap<String, String>) = {
            let rt = self.rt();
            let open: BTreeSet<String> = rt
                .parcels
                .values()
                .filter(|p| matches!(p.state, PState::Ready | PState::Assigned | PState::Loaded))
                .map(|p| p.spec.to.clone())
                .collect();
            let kinds = open
                .iter()
                .filter_map(|z| self.places.drop_zones.get(z).map(|d| (z.clone(), format!("{:?}", d.kind).to_lowercase())))
                .collect();
            (open.into_iter().collect(), kinds)
        };
        for z in &zones {
            if let Some(d) = self.places.drop_zones.get(z) {
                sites.push(d.at());
            }
        }
        let vehicle_sites: Vec<LonLat> = self
            .world
            .vehicles()
            .iter()
            .filter_map(|c| c.read(|v| v.pos).map(|(lat, lon)| LonLat::new(lon, lat)))
            .take(80)
            .collect();
        sites.extend(vehicle_sites);
        // rules 19: where the dead reckoning puts a vessel whose reported track has parted from it
        sites.extend(self.rt().vessel_dr.values().filter_map(|dr| dr.reckoned()));
        let mut facts: Vec<WxFact> = {
            let rt = self.rt();
            match &rt.scenario {
                Some(s) => sites.iter().filter_map(|p| s.weather_at(*p, now, el, t_unix)).collect(),
                None => Vec::new(),
            }
        };
        // tidewater: the water's level and current, the depth and the ground, and the wind where
        // no scenario says it
        if let Some(extra) = self.tidewater_sample(&sites).await {
            for (i, x) in extra.iter().enumerate() {
                let Some(site) = sites.get(i) else { break };
                let f = match facts.iter_mut().find(|f| f.at == *site) {
                    Some(f) => f,
                    None => {
                        let Some(w) = x.wind else { continue };
                        facts.push(WxFact {
                            at: *site,
                            t: now,
                            wind_e_mps: w[0],
                            wind_n_mps: w[1],
                            gust_mps: w[0].hypot(w[1]),
                            visibility_m: None,
                            precip_mmh: None,
                            current_e_mps: None,
                            current_n_mps: None,
                            tide_m: None,
                            depth_m: None,
                            ground_m: None,
                            source: "tidewater".into(),
                        });
                        facts.last_mut().expect("just pushed")
                    }
                };
                if let Some(c) = x.current {
                    f.current_e_mps = Some(c[0]);
                    f.current_n_mps = Some(c[1]);
                }
                f.tide_m = x.level;
                f.depth_m = x.depth.filter(|d| *d > 0.0);
                f.ground_m = x.ground;
            }
        }
        // a drop zone's look (the vehicle reports it on arrival; before that the zone's own feed)
        let mut seen = Vec::new();
        {
            let rt = self.rt();
            if let Some(s) = &rt.scenario {
                for z in &zones {
                    let kind = kinds.get(z).map_or("doorstep", String::as_str);
                    let (state, count) = s.observe(z, kind, el);
                    seen.push((z.clone(), state, count));
                }
            }
        }
        let mut changed = Vec::new();
        {
            let mut rt = self.rt();
            let mut feed = self.feed();
            feed.weather = facts;
            for (z, state, count) in seen {
                feed.observations.insert(z.clone(), DzObservation { t: now, state, count });
                if rt.last_obs.insert(z.clone(), state) != Some(state) {
                    changed.push((z, state, count));
                }
            }
        }
        for (z, state, count) in changed {
            self.log_delivery(
                "observation",
                None,
                None,
                &format!("drop zone {z} looked at: {state:?}, {count} seen"),
                json!({ "zone": z, "state": format!("{state:?}").to_lowercase(), "count": count }),
            );
        }
    }

    async fn tidewater_sample(&self, sites: &[LonLat]) -> Option<Vec<TwSample>> {
        let tw = super::terrain::Tidewater::from_env()?;
        let raw = tw.conditions(sites).await.ok()?;
        Some(
            raw.iter()
                .map(|s| TwSample {
                    wind: pair(s, "wind_east", "wind_north"),
                    current: pair(s, "current_east", "current_north"),
                    level: s["water_level_m"].as_f64(),
                    depth: s["water_depth_m"].as_f64(),
                    ground: s["elevation_m"].as_f64(),
                })
                .collect(),
        )
    }

    /// The predicted link along `from` to `to` for a vehicle: its own link as the order
    /// answers, and its backup radio along the same route (the coverage predictor).
    async fn link_along(&self, uid: &DUid, from: LonLat, to: LonLat, backup: Option<&str>, now: Time) -> Option<LinkAlong> {
        let buid = bridge_uid(uid)?;
        let mut q = json!({ "uid": buid, "route": [[from.lon, from.lat], [to.lon, to.lat]], "from_vehicle": false });
        q["speed_mps"] = json!(12.0);
        let main = crate::coverage::query(&self.world, self, &q).await.ok()?;
        if main["predicted"] != json!(true) {
            return None;
        }
        let holds = main["holds"].as_bool().unwrap_or(true);
        let gap = main["trip_down"]["down"]["seconds"].as_f64().or(main["first_down"]["down"]["seconds"].as_f64());
        let backup_covers = match backup {
            Some(b) => {
                let q = json!({ "class": b, "route": [[from.lon, from.lat], [to.lon, to.lat]], "from_vehicle": false });
                crate::coverage::query(&self.world, self, &q).await.ok().and_then(|a| a["holds"].as_bool()).unwrap_or(false)
            }
            None => false,
        };
        let on_backup = main["active_profile"].is_string() && main["active_profile"] != main["profile"];
        Some(LinkAlong {
            t: now,
            trips: !holds,
            gap_s: gap,
            return_ok: true,
            backup_covers,
            on_backup,
            backup_rate_low: backup.is_some_and(|b| b.contains("iridium")),
        })
    }

    /// The QNH now, hPa, for the traffic picture: the weather archive's pressure at the hubs (on
    /// the shore, a few metres above sea level: their surface pressure is the sea-level pressure
    /// within half a hectopascal), the middle of them. None where the weather gives none (no
    /// archive, a point it does not cover): the picture then says standard pressure was used.
    pub(super) fn qnh_now(&self) -> Option<f64> {
        let now = self.clock.now();
        let rt = self.rt();
        let s = rt.scenario.as_ref()?;
        let el = self.elapsed(&rt, now);
        let t_unix = scenario_unix(now, el);
        let mut p: Vec<f64> = self
            .places
            .hubs
            .values()
            .filter_map(|h| s.store.at(h.lat, h.lon, t_unix, el).values.pressure_hpa)
            .filter(|p| (900.0..=1100.0).contains(p))
            .collect();
        if p.is_empty() {
            return None;
        }
        p.sort_by(f64::total_cmp);
        Some(p[p.len() / 2])
    }

    // ---- the vehicles' state ---------------------------------------------------------------

    /// Each vehicle that is idle at a hub, with its battery and what it is.
    fn free_vehicles(&self, world: &fleetmesh_decide::WorldSnapshot, busy: &BTreeSet<DUid>, threshold_pct: f64) -> Vec<Candidate> {
        let mut out = Vec::new();
        let stood = self.stood_down();
        for (uid, v) in &world.vehicles {
            if busy.contains(uid) {
                continue;
            }
            let (Some(platform), Some(ap), Some(pos), Some(batt)) =
                (v.platform.clone(), v.autopilot.as_ref().map(|a| a.value), v.position.as_ref().map(|p| p.value), v.battery_pct.as_ref())
            else {
                continue;
            };
            // rules 34: one that charges on its pad has no swap to wait for: the energy rule alone
            // says whether what it holds covers an order
            if world.t.ms_since(batt.t) > 30_000 || (batt.value < threshold_pct && !self.pad_charged(v)) {
                continue;
            }
            // rules 34: nor one that said a motor failed, until that is cleared
            if self.motor_failed(uid) {
                continue;
            }
            // rules 36: nor one with no line, until a crew has fitted one
            if self.line_lost(uid).is_some() {
                continue;
            }
            if self.rt().cooldown.get(uid).is_some_and(|until| world.t.0 < *until) {
                continue;
            }
            // rules 24: one that came down (it reported its propulsion lost) is offered nothing
            if self.rules.at_least(fleetmesh_decide::FAULT_RESPONSE_SINCE) && v.damage.as_ref().is_some_and(|d| d.value.mobility) {
                continue;
            }
            // rules 25: nor one a person's stand-down names, nor one waiting for the person
            if self.rules.at_least(fleetmesh_decide::FAULT_DECISIONS_SINCE) && (stood.contains(uid) || self.rt().controls.landed.contains(uid) || self.battery_failsafe(uid)) {
                continue;
            }
            // an aircraft just down on its stand and still armed disarms in a moment: an order
            // started now races its disarm (the motors stop under a mission that is starting)
            if let Some(b) = bridge_uid(uid)
                && let Some(cell) = self.world.vehicles().into_iter().find(|c| c.uid == b)
                && cell.read(|v| v.armed && v.kind.is_some_and(|k| k.flying()) && !v.airborne())
            {
                continue;
            }
            // trusted navigation, not flying away from a hub
            let trust = self.rt().nav.get(uid).map(|n| n.state);
            if matches!(trust, Some(NavTrust::Untrusted | NavTrust::Degraded)) {
                continue;
            }
            // nor a boat aground (its pickup would be refused TIDE_AGROUND, again and again)
            if self.aground_depth(uid, world).is_some() {
                continue;
            }
            let Some((hub, d)) = self.places.nearest_hub(pos) else { continue };
            if d > hub_catchment(hub.radius_m) {
                continue;
            }
            // rules 4: its home base, which the assigner costs the way back to
            let home = if self.rules.at_least(fleetmesh_decide::HOME_BASE_SINCE) {
                self.home_hub(uid, v.home.as_ref().map(|h| h.value))
            } else {
                None
            };
            out.push(Candidate { uid: uid.clone(), hub: hub.id.clone(), platform, kind: ap, battery_pct: batt.value, home });
        }
        out
    }

    /// An intent's state and the reason codes of its checks that did not pass.
    pub(super) fn intent_state(&self, id: IntentId) -> Option<(State, Vec<String>)> {
        let core = self.lock();
        core.engine.intent(id).map(|i| {
            (i.state(), i.checks().iter().filter(|c| c.outcome != fleetmesh_decide::Outcome::Pass).flat_map(|c| c.codes.clone()).collect())
        })
    }

    /// The reason codes of an intent's refusing checks (those that failed).
    fn refusal_codes(&self, id: IntentId) -> Vec<String> {
        let core = self.lock();
        core.engine
            .intent(id)
            .map(|i| i.checks().iter().filter(|c| c.outcome == fleetmesh_decide::Outcome::Fail).flat_map(|c| c.codes.clone()).collect())
            .unwrap_or_default()
    }

    /// Rules 28 ([`fleetmesh_decide::STALE_FACTS_WAIT_SINCE`]): whether every check that refused
    /// `id` did so only because a fact of the vehicle's was too old to judge (a link gap).
    fn stale_refusal(&self, id: IntentId) -> bool {
        let core = self.lock();
        core.engine.intent(id).is_some_and(|i| {
            let failed: Vec<_> = i.checks().iter().filter(|c| c.outcome == fleetmesh_decide::Outcome::Fail).collect();
            !failed.is_empty() && failed.iter().all(|c| c.codes.is_empty() && c.detail.starts_with("cannot evaluate:") && c.detail.contains(" s old (limit "))
        })
    }

    pub(super) fn vehicle_payload(&self, uid: &DUid) -> Option<&'static str> {
        let b = bridge_uid(uid)?;
        self.world.vehicles().into_iter().find(|c| c.uid == b).and_then(|c| c.read(|v| v.payload()))
    }

    // ---- following the orders ---------------------------------------------------------------

    async fn follow_jobs(&self, now: Time) {
        let snapshot: Vec<(DUid, Job)> = self.rt().jobs.iter().map(|(u, j)| (u.clone(), j.clone())).collect();
        for (uid, job) in snapshot {
            let Some(id) = job.intent else {
                continue;
            };
            let Some((state, codes)) = self.intent_state(id) else {
                self.rt().jobs.remove(&uid);
                continue;
            };
            if state == State::PendingApproval && job.stage == Stage::Deliver {
                // a delivery held for its zone's approval: a person is asked about the zone, once
                // (rules 2: a new delivery point; the strict procedure: a confirmation, one
                // pending at a time per zone)
                if codes.iter().any(|c| APPROVAL_CODES.contains(&c.as_str()))
                    && let Some(p) = job.parcel.clone()
                {
                    self.ask_about_zone(&uid, &p).await;
                }
                // ... and once the zone is approved, the held delivery goes again (its other
                // holds, if any, are ones automation waits out or a person's)
                if let Some(zone) = job.parcel.as_ref().and_then(|p| self.rt().parcels.get(p).map(|r| r.spec.to.clone()))
                    && codes.iter().all(|c| APPROVAL_CODES.contains(&c.as_str()) || WAIT_OUT.contains(&c.as_str()))
                    && codes.iter().any(|c| APPROVAL_CODES.contains(&c.as_str()))
                    && self.zone_approved_now(&zone, now)
                    && self.agent_withdraw(&AgentId::new(DISPATCHER), id.0, "its drop zone is approved now: the delivery goes again", Some("pending_approval")).is_ok()
                {
                    self.log_delivery("withdrawn", Some(&uid), job.parcel.as_deref(), &format!("{id} withdrawn: {zone} is approved now, the delivery is proposed again"), json!({ "intent": id.0, "zone": zone }));
                    if let Some(j) = self.rt().jobs.get_mut(&uid) {
                        j.intent = None;
                        j.not_before_ms = now.0;
                    }
                    continue;
                }
            }
            // bd fleetmesh-7ad: a delivery held for a person while its vehicle waits in the air: once
            // its battery no longer covers it with margin, home for a fresh pack
            if state == State::PendingApproval && job.stage == Stage::Deliver && self.watch_held_margin(&uid, &job, id, now).await {
                continue;
            }
            // a held order that nobody has decided for too long is withdrawn, and the parcel
            // goes back to the assigner
            if state == State::PendingApproval && matches!(job.stage, Stage::Pickup | Stage::Deliver) {
                let (limit, waited) = {
                    let rt = self.rt();
                    let limit = rt.scenario.as_ref().map_or(120, |s| s.params.hold_reassign_s);
                    (limit, now.ms_since(Time(job.proposed_ms)) / 1000)
                };
                if job.stage == Stage::Pickup && waited >= i64::from(limit) {
                    if self.agent_withdraw(&AgentId::new(DISPATCHER), id.0, "held in the inbox too long: the parcel is reassigned", Some("pending_approval")).is_ok() {
                        self.log_delivery("withdrawn", Some(&uid), job.parcel.as_deref(), &format!("{id} withdrawn after {waited} s unanswered"), json!({ "intent": id.0 }));
                    }
                    continue;
                }
            }
            if !terminal(state) {
                continue;
            }
            self.job_ended(&uid, &job, id, state, now).await;
        }
    }

    /// Rules 7: the watch officer turned down the dispatcher's held order `id`
    /// (docs/design/watch-officer.md section 4). The officer gains no authority over it: the
    /// dispatcher withdraws its own proposal, with the officer's reason, and the job's next
    /// proposal waits `retry_after_s` with the turn-down counted as a try (so a parcel that never
    /// improves fails after its tries, an issue, rather than being offered for ever). Only a
    /// pickup or a deliver the dispatcher holds for a job now.
    pub(super) fn officer_turn_down(&self, id: IntentId, officer: &AgentId, why: &str) -> Result<(), String> {
        let (uid, job) = {
            let rt = self.rt();
            rt.jobs
                .iter()
                .find(|(_, j)| j.intent == Some(id))
                .map(|(u, j)| (u.clone(), j.clone()))
                .ok_or_else(|| format!("{id} is not an order the dispatcher holds for a delivery now"))?
        };
        if !matches!(job.stage, Stage::Pickup | Stage::Deliver) {
            return Err(format!("{id} is the dispatcher's {:?}: only a pickup or a deliver can be turned down", job.stage).to_lowercase());
        }
        let reason = format!("turned down by the watch officer {officer}: {why}");
        self.agent_withdraw(&AgentId::new(DISPATCHER), id.0, &reason, Some("pending_approval")).map_err(|e| e.detail)?;
        if let Some(j) = self.rt().jobs.get_mut(&uid) {
            j.turned_down = true;
        }
        self.log_delivery(
            "withdrawn",
            Some(&uid),
            job.parcel.as_deref(),
            &format!("{id} withdrawn: the watch officer {officer} turned it down ({why}); the parcel waits {:.0} min", self.auto().retry_after_s / 60.0),
            json!({ "intent": id.0, "officer": officer.as_str(), "turned_down": true }),
        );
        Ok(())
    }

    /// Rules 8: the plays in force (none under older rules).
    pub(super) fn plays_in_force(&self) -> Vec<fleetmesh_decide::plays::Play> {
        if !self.rules.at_least(fleetmesh_decide::PLAYS_SINCE) {
            return Vec::new();
        }
        self.lock().engine.plays()
    }

    /// Rules 8: the play that holds a departure from `hub` to `zone` back from the dispatcher, if
    /// one does: a ground stop there, or a limits play whose trip or mass limit, or (rules 38) its
    /// limit on the gust at the zone, it is outside (its battery is the engine's to judge, vehicle
    /// by vehicle). A parcel at or above the play's
    /// `except_priority` is never held: it still asks the person.
    pub(super) fn play_holding(&self, plays: &[fleetmesh_decide::plays::Play], hub: &str, zone: &str, mass_kg: f64, priority: u8) -> Option<u64> {
        use fleetmesh_decide::plays::{OrderFacts, PlayKind, PlayLimits, within, zone_gust};
        // rules 29: a person's closure holds back what goes to a drop point it holds, from any hub
        if let Some(id) = self.closure_holding_drop(zone)
            && plays.iter().any(|p| p.id == id && p.kind == PlayKind::Closure && !p.except_priority.is_some_and(|m| priority >= m))
        {
            return Some(id);
        }
        for p in plays.iter().filter(|p| p.hub == hub) {
            if p.except_priority.is_some_and(|m| priority >= m) {
                continue;
            }
            match p.kind {
                PlayKind::GroundStop => return Some(p.id),
                // rules 25: a divert empties its hub: nothing leaves it while it stands
                PlayKind::Divert => return Some(p.id),
                PlayKind::Closure | PlayKind::StandDown => {}
                PlayKind::Limits => {
                    let trip = match (self.places.hubs.get(hub), self.places.drop_zones.get(zone)) {
                        (Some(h), Some(z)) => Some(fleetmesh_decide::geo::haversine_m(h.at(), z.at())),
                        _ => None,
                    };
                    let l = PlayLimits { min_battery_pct: None, ..p.limits.clone() };
                    let zone_gust_mps = l.max_zone_gust_mps.and_then(|_| zone_gust(self.places.drop_zones.get(zone)?, &self.feed().weather));
                    if !within(&l, OrderFacts { trip_m: trip, mass_kg: Some(mass_kg), battery_pct: None, zone_gust_mps }) {
                        return Some(p.id);
                    }
                }
            }
        }
        None
    }

    /// Rules 27 ([`fleetmesh_decide::PATTERN_LIMITS_SINCE`]): the limits play in force that would
    /// send the dispatcher's order `spec`, held for `held`, once what automation waits out
    /// ([`WAIT_OUT`]) has cleared (`fleetmesh_decide::plays::limits_cover`): its id, or None (none
    /// would, or older rules).
    fn play_covers(&self, spec: &fleetmesh_decide::IntentSpec, held: &[String], plays: Vec<fleetmesh_decide::plays::Play>) -> Option<u64> {
        if !self.rules.at_least(fleetmesh_decide::PATTERN_LIMITS_SINCE) || !plays.iter().any(|p| p.kind == fleetmesh_decide::plays::PlayKind::Limits) {
            return None;
        }
        let mut world = self.snapshot();
        world.plays = plays;
        fleetmesh_decide::plays::limits_cover(spec, &world, held, |c| WAIT_OUT.contains(&c)).map(|p| p.id)
    }

    /// Rules 27: whether the limits play just adopted answers the dispatcher's order `id` waiting
    /// for a person: held only for the play's codes and what automation waits out, a departure
    /// from its hub within its limits. The dispatcher then withdraws it and proposes it again, when
    /// the engine routes it by the play (and waits out the rest first).
    fn play_answers_waiting(&self, play: &fleetmesh_decide::plays::Play, id: IntentId) -> bool {
        if play.kind != fleetmesh_decide::plays::PlayKind::Limits || !self.rules.at_least(fleetmesh_decide::PATTERN_LIMITS_SINCE) {
            return false;
        }
        let (spec, held) = {
            let core = self.lock();
            let Some(i) = core.engine.intent(id).filter(|i| i.state() == State::PendingApproval) else { return false };
            let held: Vec<String> = i
                .checks()
                .iter()
                .filter(|c| matches!(c.outcome, fleetmesh_decide::Outcome::Hold | fleetmesh_decide::Outcome::Unverified))
                .flat_map(|c| c.codes.clone())
                .collect();
            if i.checks().iter().any(|c| c.outcome == fleetmesh_decide::Outcome::Fail) {
                return false;
            }
            (i.spec().clone(), held)
        };
        self.play_covers(&spec, &held, vec![play.clone()]).is_some()
    }

    /// Rules 27: the dispatcher's request `req` as the spec a play reads (its task, its vehicles),
    /// for [`Self::play_covers`].
    fn dispatch_spec(&self, req: &IntentRequest) -> Option<fleetmesh_decide::IntentSpec> {
        let p = self.agent_proposal(req).ok()?;
        Some(fleetmesh_decide::IntentSpec {
            id: IntentId(0),
            created_t: self.clock.now(),
            source: fleetmesh_decide::Source::Agent { id: AgentId::new(DISPATCHER) },
            task: p.task,
            uids: p.uids,
            constraints: p.constraints,
            rationale: p.rationale,
            grouping: Default::default(),
        })
    }

    /// Rules 8: a play was adopted: the dispatcher withdraws its own orders waiting for a person
    /// that the play holds back (not a try: each is offered again once the play lets it go). From
    /// rules 27 ([`fleetmesh_decide::PATTERN_LIMITS_SINCE`]) a limits play also answers the orders of
    /// its pattern already waiting: each it would send is withdrawn the same way and proposed
    /// again, when the engine routes it by the play.
    pub(super) fn apply_play(&self, play: &fleetmesh_decide::plays::Play) {
        // rules 25: the new plays act through the controls (super::controls)
        if play.kind.since_rules_25() {
            self.apply_control(play);
            return;
        }
        let jobs: Vec<(DUid, IntentId, Option<String>)> = self
            .rt()
            .jobs
            .iter()
            .filter(|(_, j)| matches!(j.stage, Stage::Pickup | Stage::Deliver))
            .filter_map(|(u, j)| j.intent.map(|i| (u.clone(), i, j.parcel.clone())))
            .collect();
        let plays = [play.clone()];
        for (uid, id, parcel) in jobs {
            let Some(spec) = parcel.as_ref().and_then(|p| self.rt().parcels.get(p).map(|r| r.spec.clone())) else { continue };
            let reason = if self.play_holding(&plays, &spec.from, &spec.to, spec.mass_kg, spec.priority).is_some() {
                format!("play {} by {}: {} at {}", play.id, play.by, if play.kind == fleetmesh_decide::plays::PlayKind::GroundStop { "a ground stop" } else { "outside the play's limits" }, play.hub)
            } else if self.play_answers_waiting(play, id) {
                // rules 27: a limits play answers the orders of its pattern already waiting: this
                // one goes again under it, as the person decided
                format!("play {} by {}: within its limits at {}, it goes again under the play", play.id, play.by, play.hub)
            } else {
                continue;
            };
            if self.agent_withdraw(&AgentId::new(DISPATCHER), id.0, &reason, Some("pending_approval")).is_ok() {
                if let Some(j) = self.rt().jobs.get_mut(&uid) {
                    j.by_play = true;
                }
                self.log_delivery("withdrawn", Some(&uid), parcel.as_deref(), &format!("{id} withdrawn: {reason}; offered again once the play lets it go"), json!({ "intent": id.0, "play": play.id }));
            }
        }
    }

    /// Rules 9 ([`fleetmesh_decide::GROUND_STOP_RECALL_SINCE`]): a ground stop a person adopted
    /// with `recall` brings its hub's deliveries home. Each vehicle on a delivery that left the
    /// play's hub, with its parcel still aboard, is sent back to its base with it by a return the
    /// engine decides as any return (its newer order supersedes the delivery); a delivery still
    /// waiting for a person is withdrawn first. One loaded on the hub's ground that has not set
    /// off is held there by the stop already. A parcel the play excepts carries on. Each step, so
    /// a delivery proposed after the stop (a vehicle heard late) is brought home too.
    async fn recall_for_plays(&self, now: Time) {
        if !self.rules.at_least(fleetmesh_decide::GROUND_STOP_RECALL_SINCE) {
            return;
        }
        let plays: Vec<fleetmesh_decide::plays::Play> = self
            .plays_in_force()
            .into_iter()
            .filter(|p| p.recall && matches!(p.kind, fleetmesh_decide::plays::PlayKind::GroundStop | fleetmesh_decide::plays::PlayKind::StandDown))
            .collect();
        if plays.is_empty() {
            return;
        }
        let jobs: Vec<(DUid, Job, ParcelSpec)> = {
            let rt = self.rt();
            rt.jobs
                .iter()
                .filter(|(_, j)| j.stage == Stage::Deliver)
                .filter_map(|(u, j)| Some((u.clone(), j.clone(), rt.parcels.get(j.parcel.as_deref()?)?.spec.clone())))
                .collect()
        };
        for (uid, job, spec) in jobs {
            let Some(play) = plays.iter().find(|p| match p.kind {
                // rules 25: a stand-down brings its own vehicles home, whatever they carry
                fleetmesh_decide::plays::PlayKind::StandDown => p.uids.contains(&uid),
                _ => p.hub == spec.from && !p.except_priority.is_some_and(|m| spec.priority >= m),
            }) else {
                continue;
            };
            if self.vehicle_payload(&uid) == Some("released") {
                continue;
            }
            let state = job.intent.and_then(|id| self.intent_state(id)).map(|(s, _)| s);
            let going = matches!(state, Some(State::Dispatched | State::Approved | State::AutoApproved | State::Queued));
            // on the hub's ground and not set off: the stop holds it there (propose_deliver)
            let stand_down = play.kind == fleetmesh_decide::plays::PlayKind::StandDown;
            if (self.vehicle_hub(&uid).as_deref() == Some(play.hub.as_str()) || (stand_down && self.vehicle_hub(&uid).is_some())) && !going {
                continue;
            }
            let p = spec.id.clone();
            let reason = if stand_down {
                format!("play {} by {}: {} stood down: it comes home", play.id, play.by, play.scope.as_deref().unwrap_or("the vehicle"))
            } else {
                format!("play {} by {}: a ground stop at {} brings its drones home", play.id, play.by, play.hub)
            };
            if let Some(id) = job.intent
                && state == Some(State::PendingApproval)
                && self.agent_withdraw(&AgentId::new(DISPATCHER), id.0, &reason, Some("pending_approval")).is_err()
            {
                continue;
            }
            let at_s = self.elapsed(&self.rt(), now);
            {
                let mut rt = self.rt();
                rt.jobs.remove(&uid);
                rt.recalled.insert(p.clone(), (play.id, play.by.to_string(), play.hub.clone()));
                *rt.recall_counts.entry(play.id).or_insert(0) += 1;
                if let Some(r) = rt.parcels.get_mut(&p) {
                    r.ended(TryEnd {
                        stage: "deliver",
                        ended: "recalled",
                        codes: Vec::new(),
                        detail: reason.clone(),
                        vehicle: Some(uid.to_string()),
                        intent: job.intent.map(|i| i.0),
                        at_s,
                    });
                }
            }
            self.log_delivery(
                "recalled",
                Some(&uid),
                Some(&p),
                &format!("{uid} is brought home with {p} on its way to {}: {reason}", spec.to),
                json!({ "play": play.id, "hub": play.hub, "intent": job.intent.map(|i| i.0), "was": state.map(|s| format!("{s:?}").to_lowercase()) }),
            );
            self.propose_return(&uid, now, Some(&p)).await;
        }
    }

    /// Rules 9: what a recalling play has done, for `GET /api/plays`: how many deliveries it
    /// brought home, and how many are still on their way back.
    pub(super) fn recall_view(&self, play: u64) -> (u32, u32) {
        let rt = self.rt();
        let total = rt.recall_counts.get(&play).copied().unwrap_or(0);
        let under_way = rt.recalled.values().filter(|(id, _, _)| *id == play).count() as u32;
        (total, under_way)
    }

    /// A dispatcher job for the tests: `intent` held for `uid`'s pickup or delivery of `parcel`.
    #[cfg(test)]
    pub(super) fn test_job(&self, uid: &str, parcel: &str, deliver: bool, intent: IntentId) {
        let stage = if deliver { Stage::Deliver } else { Stage::Pickup };
        let now = self.clock.now();
        self.rt().jobs.insert(DUid::new(uid), Job::new(Some(parcel.into()), stage, Some(intent), now.0));
    }

    /// A parcel for the tests, ready at `from` for `to`.
    #[cfg(test)]
    pub(super) fn test_parcel(&self, id: &str, from: &str, to: &str, mass_kg: f64, priority: u8) {
        let spec = ParcelSpec { id: id.into(), from: from.into(), to: to.into(), mass_kg, ready_s: 0.0, due_s: 1800.0, priority, class: "normal".into(), aboard: None, service: None, due_named: true, merchant: None, placed_s: None, prep_s: None };
        let mut r = ParcelRec::new(spec);
        r.state = PState::Ready;
        self.rt().parcels.insert(id.into(), r);
    }

    /// The tests' parcel `parcel` loaded on `uid`, on its way (a delivery job not yet proposed).
    #[cfg(test)]
    pub(super) fn test_loaded(&self, uid: &str, parcel: &str) {
        let now = self.clock.now();
        let mut rt = self.rt();
        if let Some(r) = rt.parcels.get_mut(parcel) {
            r.state = PState::Loaded;
            r.vehicle = Some(DUid::new(uid));
        }
        let mut j = Job::new(Some(parcel.into()), Stage::Deliver, None, now.0);
        j.not_before_ms = i64::MAX;
        rt.jobs.insert(DUid::new(uid), j);
    }

    /// The dispatcher's proposal of `parcel`'s delivery by `uid`, for the tests.
    #[cfg(test)]
    pub(super) async fn test_propose_deliver(&self, uid: &str, parcel: &str) {
        let now = self.clock.now();
        self.propose_deliver(&DUid::new(uid), parcel, now).await;
    }

    /// The tests' job for `uid` as one that has waited since `since_ms` for `code` (the hub's
    /// sequencing, say), before its drop zone's look.
    #[cfg(test)]
    pub(super) fn test_job_waited(&self, uid: &str, since_ms: i64, code: &str) {
        if let Some(j) = self.rt().jobs.get_mut(&DUid::new(uid)) {
            j.waiting_since_ms = Some(since_ms);
            j.waiting_on = vec![code.to_string()];
        }
    }

    /// The tests' job for `uid`: since when its drop zone has not looked clear before departure
    /// (rules 28), and the `depart_wait_s` the look waits.
    #[cfg(test)]
    pub(super) fn test_look_since(&self, uid: &str) -> (Option<i64>, f64) {
        let since = self.rt().jobs.get(&DUid::new(uid)).and_then(|j| j.look_since_ms);
        (since, self.auto().depart_wait_s)
    }

    /// The tests' job for `uid`: its stage's name and whether an order is out for it.
    #[cfg(test)]
    pub(super) fn test_job_state(&self, uid: &str) -> Option<(String, bool)> {
        self.rt().jobs.get(&DUid::new(uid)).map(|j| (format!("{:?}", j.stage), j.intent.is_some()))
    }

    /// The recall's step, for the tests.
    #[cfg(test)]
    pub(super) async fn test_recall(&self) {
        let now = self.clock.now();
        self.recall_for_plays(now).await;
    }

    /// Whether the tests' job for `uid` was withdrawn for a play.
    #[cfg(test)]
    pub(super) fn test_by_play(&self, uid: &str) -> Option<bool> {
        self.rt().jobs.get(&DUid::new(uid)).map(|j| j.by_play)
    }

    /// Whether the tests' job for `uid` was turned down by the officer.
    #[cfg(test)]
    pub(super) fn test_turned_down(&self, uid: &str) -> Option<bool> {
        self.rt().jobs.get(&DUid::new(uid)).map(|j| j.turned_down)
    }

    /// The runtime's following of its jobs, one step, for the tests.
    #[cfg(test)]
    pub(super) async fn test_follow(&self) {
        let now = self.clock.now();
        self.follow_jobs(now).await;
    }

    /// The tests' view of a parcel: its state, its tries back at the hub (`returns`), how many a
    /// person turned down, how many times it went home for a pack, whether it waits past now, and
    /// its failure's words.
    #[cfg(test)]
    #[allow(clippy::type_complexity)]
    pub(super) fn test_parcel_view(&self, id: &str) -> Option<(&'static str, u32, u32, u32, bool, Option<String>)> {
        let now = self.clock.now();
        self.rt().parcels.get(id).map(|r| (r.state.name(), r.returns, r.person_rejections, r.pack_returns, r.not_before_ms > now.0, r.failure.as_ref().map(|f| f.detail.clone())))
    }

    /// Whether the tests' parcel is on its way home for its vehicle's fresh pack, and whether the
    /// vehicle wants one.
    #[cfg(test)]
    pub(super) fn test_pack(&self, parcel: &str, uid: &str) -> (bool, bool) {
        let rt = self.rt();
        (rt.energy_home.contains(parcel), rt.want_pack.contains(&DUid::new(uid)))
    }

    /// The tests' parcel back at `hub` from its vehicle's return.
    #[cfg(test)]
    pub(super) fn test_parcel_back(&self, parcel: &str, hub: &str) {
        let now = self.clock.now();
        self.parcel_back(parcel, Some(hub), now, "brought back");
    }

    /// The tests' plan input: the open parcels grouped for one zone at a time, as the dispatcher
    /// would offer them (each parcel's id, by group).
    #[cfg(test)]
    pub(super) fn test_one_per_zone(&self, parcels: &[(&str, &str, u8)]) -> Vec<String> {
        let ps: Vec<OpenParcel> = parcels
            .iter()
            .map(|(id, zone, priority)| OpenParcel { id: (*id).into(), hub: "hub-presidio".into(), zone: (*zone).into(), mass_kg: 1.0, class: "normal".into(), priority: *priority, due: Time(0), cutoff: None, stake_usd: None })
            .collect();
        let mut out: Vec<String> = self.one_per_zone(vec![(Vec::new(), ps)], self.clock.now(), &DispatchParams::default()).into_iter().flat_map(|(_, ps)| ps.into_iter().map(|p| p.id)).collect();
        out.sort();
        out
    }

    async fn job_ended(&self, uid: &DUid, job: &Job, id: IntentId, state: State, now: Time) {
        let ok = state == State::Done;
        match job.stage {
            Stage::Pickup => {
                let p = job.parcel.clone().unwrap_or_default();
                let payload = self.vehicle_payload(uid);
                if ok && matches!(payload, Some("loaded") | None) {
                    {
                        let mut rt = self.rt();
                        if let Some(r) = rt.parcels.get_mut(&p) {
                            r.state = PState::Loaded;
                            r.loaded_ms = Some(now.0);
                        }
                        rt.jobs.remove(uid);
                    }
                    self.log_delivery("parcel", Some(uid), Some(&p), &format!("parcel {p} loaded on {uid}"), json!({ "state": "loaded", "payload": payload }));
                    self.propose_deliver(uid, &p, now).await;
                } else if state == State::Rejected
                    && let Some(by) = self.rejected_by(id)
                {
                    // bd fleetmesh-n15.9: a person's reject: not now, a try, offered again later
                    self.person_turned_down(uid, Stage::Pickup, id, &p, &by, true, now).await;
                } else if job.turned_down && state != State::Done && self.rules.turn_down_as_rejection() {
                    // rules 29: the watch officer's turn-down, as a person's reject
                    let by = self.turned_down_by(id);
                    self.person_turned_down(uid, Stage::Pickup, id, &p, &by, false, now).await;
                } else {
                    let end = self.order_end("pickup", uid, id, state, now);
                    {
                        let mut rt = self.rt();
                        if let Some(r) = rt.parcels.get_mut(&p) {
                            r.state = PState::Ready;
                            r.vehicle = None;
                            r.ended(end);
                        }
                        rt.jobs.remove(uid);
                    }
                    // rules 7: turned down by the watch officer, the vehicle waits longer before
                    // it is offered a parcel again
                    let pause = if job.by_play { 30_000 } else if job.turned_down { (self.auto().retry_after_s * 1000.0) as i64 } else { 120_000 };
                    self.rt().cooldown.insert(uid.clone(), now.0 + pause);
                    self.log_delivery("parcel", Some(uid), Some(&p), &format!("pickup of {p} by {uid} ended {state:?}: the parcel is open again"), json!({ "state": "ready" }));
                }
            }
            Stage::Deliver => {
                let p = job.parcel.clone().unwrap_or_default();
                let payload = self.vehicle_payload(uid);
                if ok && matches!(payload, Some("released") | None) {
                    {
                        let mut rt = self.rt();
                        if let Some(r) = rt.parcels.get_mut(&p) {
                            r.state = PState::Delivered;
                            r.delivered_ms = Some(now.0);
                        }
                        rt.delivered += 1;
                        rt.jobs.remove(uid);
                    }
                    self.log_delivery("parcel", Some(uid), Some(&p), &format!("parcel {p} delivered by {uid}"), json!({ "state": "delivered", "payload": payload }));
                    self.propose_return(uid, now, None).await;
                    return;
                }
                // the drop-time look: the zone stayed not clear, the parcel is still aboard. The
                // safe thing is done already (nothing was let go); bring it home and tell the person
                // (rules 36: or its line did not get the order to the ground)
                let not_lowered = crate::tasks::NOT_LOWERED;
                if let Some(why) = self.op_failure(id).filter(|d| d.starts_with("drop zone not clear") || (self.rules.tether() && d.starts_with(not_lowered)))
                    && state == State::Failed
                {
                    let line = why.starts_with(not_lowered);
                    let why = why.trim_start_matches(not_lowered).trim_start_matches(": ").to_string();
                    let zone = self.rt().parcels.get(&p).map(|r| r.spec.to.clone()).unwrap_or_default();
                    let mut end = self.order_end("look", uid, id, state, now);
                    end.ended = "kept";
                    end.codes = vec![if line { "ORDER_NOT_LOWERED" } else { "DROP_NOT_CLEAR" }.into()];
                    self.parcel_ended(&p, end);
                    self.log_delivery(
                        "look",
                        Some(uid),
                        Some(&p),
                        &format!("{uid} kept {p}: {why}; it comes home with it"),
                        json!({ "zone": zone, "where": "over the zone", "kept": true }),
                    );
                    self.rt().jobs.remove(uid);
                    let home = self.propose_return(uid, now, Some(&p)).await;
                    let a = self.auto();
                    let again = self.rt().parcels.get(&p).is_some_and(|r| r.returns + 1 < a.max_tries);
                    // rules 28: the last drop not clear fails the parcel: it is said as the failure
                    // it is, never as the settleable notice of a retry
                    let last = !again && self.rules.silent_signals();
                    self.raise(
                        if last { self.failed_id(&p) } else { format!("delivery:{p}") },
                        Issue {
                            kind: if last { "delivery_failed" } else { "drop_not_clear" },
                            uid: Some(uid.clone()),
                            problem: format!("{p} was not delivered: over {zone}, {}", why.trim_start_matches("drop zone not clear: ")),
                            did: format!(
                                "{uid} did not let it go and is bringing it back{}",
                                home.map_or(String::new(), |h| format!(" to {h}")),
                            ),
                            recommend: if again {
                                format!("nothing is needed for safety; automation tries {p} again in {:.0} min. If {zone} is not fit, have the customer choose another spot (a new spot needs your approval)", a.retry_after_s / 60.0)
                            } else {
                                format!("{p} has been tried {} times and will not be sent again: contact the customer, or order it to another approved spot", a.max_tries)
                            },
                            at_wall_s: crate::clock::wall(),
                            until_ms: Some(now.0 + (a.issue_show_s * 1000.0) as i64),
                            intent: Some(id),
                            track_ids: Vec::new(),
                        },
                    );
                    return;
                }
                // bd fleetmesh-n15.9: a person's reject is "not this order now": the parcel stays at
                // the hub or comes back, and is offered again later, a try (not a failure outright)
                if state == State::Rejected
                    && let Some(by) = self.rejected_by(id)
                {
                    self.person_turned_down(uid, Stage::Deliver, id, &p, &by, true, now).await;
                    return;
                }
                // rules 29: the watch officer's turn-down ends as a person's reject does: the parcel
                // stays at the hub or comes back, the vehicle is free, a try. Under rules 28 the
                // vehicle kept it aboard and waited `retry_after_s` with it
                if job.turned_down && self.rules.turn_down_as_rejection() {
                    let by = self.turned_down_by(id);
                    self.person_turned_down(uid, Stage::Deliver, id, &p, &by, false, now).await;
                    return;
                }
                // bd fleetmesh-7ad: refused because its battery no longer covers it (its dry run
                // passed a moment before): home for a fresh pack, not a failure
                if state == State::Rejected
                    && self.refusal_codes(id).iter().any(|c| c == "ENERGY_INSUFFICIENT")
                    && self.pack_would_help(uid, &p)
                {
                    let why = {
                        let core = self.lock();
                        core.engine
                            .intent(id)
                            .map(|i| i.checks().iter().filter(|c| c.rule == fleetmesh_decide::RuleId::Energy).map(|c| c.detail.clone()).collect::<Vec<_>>().join("; "))
                            .unwrap_or_default()
                    };
                    self.home_for_pack(uid, &p, vec!["ENERGY_INSUFFICIENT".into()], &why, now).await;
                    return;
                }
                // rules 25: held short of an area published or closed ahead of it (the keep-out
                // monitor's hold superseded the delivery): not a try, and nothing is sent through
                // the area while the person's restriction_ahead stands: they choose round, wait or
                // home
                if self.rules.at_least(fleetmesh_decide::FAULT_DECISIONS_SINCE) && self.held_short(uid) {
                    let end = self.order_end("deliver", uid, id, state, now);
                    if let Some(r) = self.rt().parcels.get_mut(&p) {
                        r.ended(end);
                    }
                    // rules 28: held short only of the person's own closures, its drop outside
                    // them: it goes round, as their closure planned (no card, not a try)
                    if self.round_own_closures(uid) {
                        if let Some(j) = self.rt().jobs.get_mut(uid) {
                            j.intent = None;
                            j.not_before_ms = now.0;
                        }
                        self.log_delivery(
                            "wait",
                            Some(uid),
                            Some(&p),
                            &format!("{uid} goes round the person's closure ahead with {p} aboard: not a try"),
                            json!({ "waits": "none", "why": "own_closure", "round": true }),
                        );
                        return;
                    }
                    if let Some(j) = self.rt().jobs.get_mut(uid) {
                        j.intent = None;
                        j.waits_person = Some("restriction_ahead");
                    }
                    self.log_delivery(
                        "wait",
                        Some(uid),
                        Some(&p),
                        &format!("{uid} is held short of an area ahead with {p} aboard: not a try; it waits for the person (round it, wait, or home)"),
                        json!({ "waits": "person", "why": "restriction_ahead" }),
                    );
                    return;
                }
                // rules 31: an aircraft in the air whose delivery a play withdrew comes home with
                // its parcel now (not a try; offered again once the play lets it go), not left
                // hovering for the play
                if job.by_play && self.rules.weather_home() && self.aloft(uid) {
                    let spec = self.rt().parcels.get(&p).map(|r| r.spec.clone());
                    let plays = self.plays_in_force();
                    let holding = spec.as_ref().and_then(|s| self.play_holding(&plays, &s.from, &s.to, s.mass_kg, s.priority));
                    if let Some(play) = holding.and_then(|h| plays.into_iter().find(|pl| pl.id == h)) {
                        let reason = format!("play {} by {} holds its delivery: it comes home with its parcel rather than wait in the air", play.id, play.by);
                        let at_s = self.elapsed(&self.rt(), now);
                        {
                            let mut rt = self.rt();
                            rt.jobs.remove(uid);
                            rt.recalled.insert(p.clone(), (play.id, play.by.to_string(), play.hub.clone()));
                            *rt.recall_counts.entry(play.id).or_insert(0) += 1;
                            if let Some(r) = rt.parcels.get_mut(&p) {
                                r.ended(TryEnd { stage: "deliver", ended: "recalled", codes: Vec::new(), detail: reason.clone(), vehicle: Some(uid.to_string()), intent: Some(id.0), at_s });
                            }
                        }
                        self.log_delivery("recalled", Some(uid), Some(&p), &format!("{uid} is brought home with {p}: {reason}"), json!({ "play": play.id, "hub": play.hub, "aloft": true }));
                        self.propose_return(uid, now, Some(&p)).await;
                        return;
                    }
                }
                // not released: try again twice, then bring it home. A refusal is final, except
                // one for a predicted conflict with moving traffic, whose fix is a short delay
                // (delivery-rules.md section 8: the dispatcher re-proposes with the fix)
                let end = self.order_end("deliver", uid, id, state, now);
                let refused = self.refusal_codes(id);
                let sequencing = state == State::Rejected && sequencing_refusal(&refused);
                // a refusal only for the vehicle's navigation now (a jump, a fix that is back but
                // not yet trusted) is not a try either: the next proposal waits for the navigation
                // to be trusted (runtime only)
                let navigation = state == State::Rejected && navigation_refusal(&refused);
                // rules 28: nor one only for facts too old to judge (a link gap): proposed again
                let navigation = navigation || (state == State::Rejected && self.rules.stale_facts_wait() && self.stale_refusal(id));
                let sequencing = sequencing || navigation;
                // rules 5: a refusal only for another of the fleet's vehicles' route is sequencing,
                // not a try: the next proposal waits it out (its dry run)
                let counts = !(sequencing && (navigation || self.rules.at_least(fleetmesh_decide::HUB_SEQUENCING_SINCE))) && !job.by_play;
                let tries = {
                    let mut rt = self.rt();
                    let r = rt.parcels.get_mut(&p);
                    r.map_or(9, |r| {
                        if counts {
                            r.tries += 1;
                        }
                        r.ended(end.clone());
                        r.tries
                    })
                };
                self.log_delivery("parcel", Some(uid), Some(&p), &format!("delivery of {p} by {uid} ended {state:?} before the parcel was released (try {tries})"), json!({ "state": "loaded", "ended": format!("{state:?}") }));
                if job.by_play || (tries < 3 && (state != State::Rejected || sequencing)) {
                    // rules 7: an order the watch officer turned down waits retry_after_s; rules
                    // 8: one a play withdrew is offered again once the play lets it go
                    let pause = if job.by_play {
                        30_000
                    } else if job.turned_down {
                        (self.auto().retry_after_s * 1000.0) as i64
                    } else if sequencing {
                        (self.auto().hold_retry_s * 1000.0) as i64
                    } else {
                        30_000
                    };
                    let mut rt = self.rt();
                    if let Some(j) = rt.jobs.get_mut(uid) {
                        j.intent = None;
                        j.not_before_ms = now.0 + pause;
                    }
                } else if let Some((spec, base)) = self.courier_for_given_up(&p) {
                    // rules 33: its base has couriers: one takes the order the vehicle is given up
                    // on (unloaded at the base, or brought back to it), and the vehicle goes home
                    {
                        let mut rt = self.rt();
                        if let Some(r) = rt.parcels.get_mut(&p) {
                            r.state = PState::Ready;
                            r.vehicle = None;
                        }
                        rt.jobs.remove(uid);
                    }
                    let words = format!("not delivered by {uid} after {tries} tries, the last {}{}", end.ended, if end.codes.is_empty() { String::new() } else { format!(" ({})", end.codes.join(", ")) });
                    self.to_courier_base(&spec, &base, "given_up", &words, json!({ "at": "failover", "codes": end.codes }), now);
                    self.propose_return(uid, now, None).await;
                } else {
                    {
                        let mut rt = self.rt();
                        if let Some(r) = rt.parcels.get_mut(&p) {
                            r.fail(end.clone());
                        }
                        rt.jobs.remove(uid);
                    }
                    self.log_delivery(
                        "parcel",
                        Some(uid),
                        Some(&p),
                        &format!("parcel {p} failed: not delivered after {tries} tries, the last {} ({}{}), {uid} is sent home", end.ended, if end.codes.is_empty() { String::new() } else { format!("{}: ", end.codes.join(", ")) }, end.detail),
                        json!({ "state": "failed", "reason": end }),
                    );
                    let why = self.op_failure(id).unwrap_or_else(|| format!("its order ended {state:?}").to_lowercase());
                    let home = self.propose_return(uid, now, None).await;
                    let a = self.auto();
                    self.raise(
                        format!("delivery:{p}"),
                        Issue {
                            kind: "delivery_failed",
                            uid: Some(uid.clone()),
                            problem: format!("{p} was not delivered after {tries} tries: the last ended {} ({why})", format!("{state:?}").to_lowercase()),
                            did: format!("automation tried it again after each failure, then gave it up and sent {uid} back{}", home.map_or(String::new(), |h| format!(" to {h}"))),
                            recommend: format!("look at why it failed (the vehicle's link, the route's checks); order {p} again yourself if it should still go"),
                            at_wall_s: crate::clock::wall(),
                            until_ms: Some(now.0 + (a.issue_show_s * 1000.0) as i64),
                            intent: Some(id),
                            track_ids: Vec::new(),
                        },
                    );
                }
            }
            Stage::Return => {
                self.rt().jobs.remove(uid);
                // a return that failed on its way out (an upload with no answer, a link that
                // dropped mid-exchange) is tried again: going home is the safe default
                if matches!(state, State::Failed | State::Voided) && self.vehicle_hub(uid).is_none() && !self.heard(uid) {
                    // its link is down: its own failsafe has it; the return is proposed again once
                    // it is heard (not a try)
                    self.log_delivery("retry", Some(uid), job.parcel.as_deref(), &format!("{uid}'s return ended {state:?} while it is not heard: proposed again once it is"), json!({ "order": "return_to_hub", "not_heard": true }));
                    let mut j = Job::new(job.parcel.clone(), Stage::Return, None, now.0);
                    j.not_before_ms = now.0 + (self.auto().hold_retry_s * 1000.0) as i64;
                    self.rt().jobs.insert(uid.clone(), j);
                    return;
                }
                // rules 30: a return left unanswered (it expired) is not the end of the way home:
                // proposed again after hold_retry_s, not a try, its job kept so the vehicle stays
                // watched (its energy too); under rules 29 it hovered with no job until its battery
                // failsafe acted
                if self.rules.return_expired_again() && state == State::Expired && self.vehicle_hub(uid).is_none() {
                    self.log_delivery("retry", Some(uid), job.parcel.as_deref(), &format!("{uid}'s return expired unanswered: proposed again (not a try)"), json!({ "order": "return_to_hub", "expired": true }));
                    let mut j = Job::new(job.parcel.clone(), Stage::Return, None, now.0);
                    j.not_before_ms = now.0 + (self.auto().hold_retry_s * 1000.0) as i64;
                    self.rt().jobs.insert(uid.clone(), j);
                    return;
                }
                if matches!(state, State::Failed | State::Voided) && self.vehicle_hub(uid).is_none() {
                    let n = {
                        let mut rt = self.rt();
                        let n = rt.return_failures.entry(uid.clone()).or_insert(0);
                        *n += 1;
                        *n
                    };
                    let why = self.op_failure(id).unwrap_or_else(|| format!("it ended {state:?}").to_lowercase());
                    if n < RETURN_TRIES {
                        self.log_delivery("retry", Some(uid), job.parcel.as_deref(), &format!("{uid}'s return failed ({why}): proposed again (try {})", n + 1), json!({ "order": "return_to_hub", "try": n + 1 }));
                        // at once: the vehicle holds where it is meanwhile
                        let j = Job::new(job.parcel.clone(), Stage::Return, None, now.0);
                        self.rt().jobs.insert(uid.clone(), j);
                        return;
                    }
                    self.rt().return_failures.remove(uid);
                    let a = self.auto();
                    self.raise(
                        format!("return:{uid}"),
                        Issue {
                            kind: "return_failed",
                            uid: Some(uid.clone()),
                            problem: format!("{} could not be sent home: its return failed {RETURN_TRIES} times ({})", self.callsign_of(uid), plain_causes(&why)),
                            did: "automation proposed the return again after each failure and has stopped trying; the vehicle holds where it is, and its own lost-link failsafe brings it home if its link drops".into(),
                            recommend: "look at its link and its position; order a return to a hub or a landing yourself".into(),
                            at_wall_s: crate::clock::wall(),
                            until_ms: Some(now.0 + (a.issue_show_s * 1000.0) as i64),
                            intent: Some(id),
                            track_ids: Vec::new(),
                        },
                    );
                    // a parcel aboard stays aboard: the person decides where the vehicle goes
                    return;
                }
                if state == State::Done {
                    self.rt().return_failures.remove(uid);
                }
                // rules 9: a recalled parcel its vehicle let go before the return reached it was
                // delivered after all
                if let Some(p) = job.parcel.clone()
                    && self.rt().recalled.contains_key(&p)
                    && self.vehicle_payload(uid) == Some("released")
                {
                    {
                        let mut rt = self.rt();
                        rt.recalled.remove(&p);
                        if let Some(r) = rt.parcels.get_mut(&p) {
                            r.state = PState::Delivered;
                            r.delivered_ms = Some(now.0);
                            r.vehicle = None;
                        }
                        rt.delivered += 1;
                    }
                    self.log_delivery("parcel", Some(uid), Some(&p), &format!("parcel {p} delivered by {uid} before the recall reached it"), json!({ "state": "delivered", "recalled": true }));
                    return;
                }
                // a parcel it brought back: off the vehicle at the hub, tried again later (one it
                // brought home for a fresh pack: at once, and the vehicle gets the pack)
                if let Some(p) = job.parcel.clone() {
                    let hub = self.vehicle_hub(uid);
                    if self.rt().energy_home.contains(&p) {
                        self.rt().want_pack.insert(uid.clone());
                    }
                    self.parcel_back(&p, hub.as_deref(), now, "brought back");
                }
            }
            Stage::Swap => {
                self.rt().jobs.remove(uid);
            }
        }
    }

    /// A parcel that was not delivered and is at a hub again (brought back, or never set off):
    /// open for a later try after `retry_after_s`, or failed after `max_tries`.
    pub(super) fn parcel_back(&self, p: &str, hub: Option<&str>, now: Time, how: &str) {
        let a = self.auto();
        // rules 9: one a ground stop brought home is not a try: it waits at the hub for the play
        let recalled = self.rt().recalled.remove(p);
        if let Some((play, _, _)) = recalled {
            {
                let mut rt = self.rt();
                let Some(r) = rt.parcels.get_mut(p) else { return };
                r.vehicle = None;
                if let Some(h) = hub {
                    r.spec.from = h.to_string();
                }
                r.state = PState::Ready;
                r.not_before_ms = now.0;
            }
            let at = hub.map_or(String::new(), |h| format!(" at {h}"));
            self.log_delivery("parcel", None, Some(p), &format!("parcel {p} {how}{at} by play {play}'s recall: offered again once the play lets it go (not a try)"), json!({ "state": "ready", "play": play }));
            return;
        }
        // bd fleetmesh-7ad: one brought home for its vehicle's fresh pack is not a try: offered
        // again at once
        if self.rt().energy_home.remove(p) {
            {
                let mut rt = self.rt();
                let Some(r) = rt.parcels.get_mut(p) else { return };
                r.vehicle = None;
                if let Some(h) = hub {
                    r.spec.from = h.to_string();
                }
                r.state = PState::Ready;
                r.not_before_ms = now.0;
            }
            let at = hub.map_or(String::new(), |h| format!(" at {h}"));
            self.log_delivery("parcel", None, Some(p), &format!("parcel {p} {how}{at} for its vehicle's fresh pack: offered again at once (not a try)"), json!({ "state": "ready", "pack": true }));
            return;
        }
        let failed = {
            let mut rt = self.rt();
            let Some(r) = rt.parcels.get_mut(p) else { return };
            r.returns += 1;
            r.vehicle = None;
            if let Some(h) = hub {
                r.spec.from = h.to_string();
            }
            if r.returns >= a.max_tries {
                let mut end = r.ends.last().cloned().unwrap_or_else(|| TryEnd {
                    stage: "return",
                    ended: "kept",
                    codes: Vec::new(),
                    detail: how.to_string(),
                    vehicle: None,
                    intent: None,
                    at_s: 0.0,
                });
                // bd fleetmesh-n15.9: whether a person turned it down each time
                if r.person_rejections > 0 {
                    let each = if r.person_rejections >= r.returns { "each time".to_string() } else { format!("{} of {} times", r.person_rejections, r.returns) };
                    end.detail = format!("a person turned it down {each}; the last: {}", end.detail);
                }
                r.fail(end);
                true
            } else {
                r.state = PState::Ready;
                r.not_before_ms = now.0 + (a.retry_after_s * 1000.0) as i64;
                false
            }
        };
        let at = hub.map_or(String::new(), |h| format!(" at {h}"));
        if failed {
            let reason = self.rt().parcels.get(p).and_then(|r| r.failure.clone());
            let why = reason.as_ref().map_or(String::new(), |e| format!(" (the last: {}{})", if e.codes.is_empty() { String::new() } else { format!("{}: ", e.codes.join(", ")) }, e.detail));
            self.log_delivery("parcel", None, Some(p), &format!("parcel {p} {how}{at}: tried {} times, not sent again{why}", a.max_tries), json!({ "state": "failed", "reason": reason }));
            // rules 28: a parcel failed through its returns (a person's rejections, the officer's
            // turn-downs, lost-link returns, drops not clear) is raised as any failure is; under
            // older rules it was logged only
            let id = self.failed_id(p);
            let raised = self.rt().issues.get(&id).is_some_and(|i| i.kind == "delivery_failed");
            if self.rules.silent_signals() && !raised {
                let uid = reason.as_ref().and_then(|e| e.vehicle.clone()).map(DUid::new);
                let last = reason.as_ref().map_or_else(|| how.to_string(), |e| format!("{}{}", if e.codes.is_empty() { String::new() } else { format!("{}: ", e.codes.join(", ")) }, e.detail));
                self.raise(
                    id,
                    Issue {
                        kind: "delivery_failed",
                        uid,
                        problem: format!("{p} was not delivered: it came back {} times and will not be sent again (the last: {last})", a.max_tries),
                        did: format!("automation offered it again after each return, then gave it up; it waits{at}"),
                        recommend: format!("order {p} again (by air, or by ground courier) if it should still go, or tell the customer"),
                        at_wall_s: crate::clock::wall(),
                        until_ms: Some(now.0 + (a.issue_show_s * 1000.0) as i64),
                        intent: reason.as_ref().and_then(|e| e.intent).map(IntentId),
                        track_ids: Vec::new(),
                    },
                );
            }
        } else {
            self.log_delivery("parcel", None, Some(p), &format!("parcel {p} {how}{at}: tried again in {:.0} s", a.retry_after_s), json!({ "state": "ready", "retry_s": a.retry_after_s }));
        }
    }

    /// Whether a vehicle is heard now (its telemetry within its link's stale limit, as the inbox's
    /// `lost_link` alert reads it). One not heard is left to its own lost-link failsafe: the
    /// dispatcher proposes it nothing until it is heard again (each order would be decided on
    /// stale facts, and voided when the bridge calls it lost).
    pub(super) fn heard(&self, uid: &DUid) -> bool {
        let Some(b) = bridge_uid(uid) else { return true };
        let Some(cell) = self.world.vehicles().into_iter().find(|c| c.uid == b) else { return true };
        let link = cell.link_snapshot(crate::clock::mono());
        let wall = crate::clock::wall();
        // its position too: a link that still carries heartbeats but no position for longer than
        // the rules' fact age decides every order on stale facts
        let fresh = cell.read(|v| v.seen.position).is_none_or(|t| wall - t <= f64::from(self.rules.max_fact_age_s));
        link.last_rx_t.is_none_or(|t| wall - t <= link.stale_after_s()) && fresh
    }

    /// Whether a vehicle has reported what a delivery's checks read: its position, its battery, its
    /// receiver's accuracy and that its navigation has a position, from its own telemetry. One the
    /// fleet file names that has sent none of it yet (the first seconds of a run) is known to the
    /// bridge but not yet [`Self::heard`] in any useful sense.
    fn reported(&self, uid: &DUid) -> bool {
        let Some(b) = bridge_uid(uid) else { return false };
        self.world
            .vehicles()
            .into_iter()
            .find(|c| c.uid == b)
            .is_some_and(|c| {
                c.read(|v| {
                    v.pos.is_some()
                        && v.battery_pct.is_some()
                        && (v.gps_hdop.is_some() || v.gps_h_acc_m.is_some())
                        // its navigation says it has a position (the readiness check's fact): a
                        // drone in the air at the start reports GPS figures a moment before it does
                        && v.nav_ready_fact(crate::clock::mono()).is_some_and(|(ready, _)| ready)
                })
            })
    }

    /// Why automation waits before it sends `uid` an order of its own for its navigation, if it
    /// does: its position is not trusted now (no fix under a jammer, a jump, a range mismatch), or
    /// was not and its trust is coming back (the rules keep the worse state for `nav.recover_s`
    /// after the conditions clear: `NAV_RECOVERING`). A delivery proposed then is refused
    /// (`NAV_UNTRUSTED`), and a refusal used to fail its parcel at once, the moment a jammer
    /// ended; waiting costs at most the recovery. Degraded accuracy is a person's to judge (the
    /// order goes and is held for it) unless it is only recovering. `recovering_only`: wait only
    /// while it recovers (a return, which a person judges while the position is still bad,
    /// scenarios.md section 5). Runtime only: no decision changes.
    fn nav_wait(&self, uid: &DUid, recovering_only: bool) -> Option<String> {
        let seen = self.rt().nav.get(uid).cloned()?;
        let recover_s = self.rules.delivery_rules().nav.recover_s;
        let now = self.clock.now();
        match (seen.state, seen.good_since_ms) {
            (NavTrust::Untrusted | NavTrust::Degraded, Some(since)) => {
                let left = (recover_s - now.ms_since(Time(since)) as f64 / 1000.0).max(0.0);
                Some(format!("its navigation is trusted again: its fix is good, and is trusted after {recover_s:.0} s of it ({left:.0} s to go)"))
            }
            (NavTrust::Untrusted, None) if !recovering_only => Some("its navigation is trusted again: it is untrusted now (its position cannot be relied on)".into()),
            _ => None,
        }
    }

    /// Whether `uid` is a boat its own EKF failsafe left in HOLD with a good fix again: ArduRover's
    /// EKF failsafe (FS_EKF_ACTION 1) puts a boat that loses its position in HOLD, which stops the
    /// motors (the current then carries it), and nothing takes it out of HOLD when the fix comes
    /// back. Nor does its lost-link failsafe act in HOLD (FS_OPTIONS bit 0 clear). Armed, in HOLD,
    /// its navigation has a position again, and no order of its own running.
    fn drifting_in_hold(&self, uid: &DUid) -> bool {
        let Some(b) = bridge_uid(uid) else { return false };
        let Some(cell) = self.world.vehicles().into_iter().find(|c| c.uid == b) else { return false };
        let mono = crate::clock::mono();
        let held = cell.read(|v| {
            v.kind == Some(crate::mav::Kind::Boat)
                && v.armed
                && v.mode.as_deref() == Some("HOLD")
                && v.nav_ready_fact(mono).is_some_and(|(ready, _)| ready)
                // rules 19: one stopped because its position is suspect stays stopped
                && !v.position_suspect
        });
        if !held {
            return false;
        }
        let core = self.lock();
        !core.engine.intents().any(|i| i.state() == State::Dispatched && i.spec().uids.contains(uid))
    }

    /// The depth of the water at `uid`'s position when it is a boat aground there: the fresh tide
    /// and depth samples within `FLOOD_NEAR_M` of where it is (those the weather rule reads for
    /// it) give less than its draft plus the hard keel clearance (the rule's `TIDE_AGROUND`).
    pub(super) fn aground_depth(&self, uid: &DUid, world: &fleetmesh_decide::WorldSnapshot) -> Option<(f64, f64)> {
        let v = world.vehicles.get(uid)?;
        let platform = v.platform.as_ref()?;
        if platform.domain != fleetmesh_decide::Domain::Surface {
            return None;
        }
        let pos = v.position.as_ref()?.value;
        let d = self.rules.delivery_rules();
        let draft = platform.draft_m.unwrap_or(0.0);
        // its own echo sounder first, which reads where the hull is (a spoofed position puts the
        // chart's depth somewhere else)
        let wall = crate::clock::wall();
        let sounded = bridge_uid(uid)
            .and_then(|b| self.world.vehicles().into_iter().find(|c| c.uid == b))
            .and_then(|c| c.read(|x| x.sounding_m))
            .filter(|(_, t)| wall - t <= super::vessel_watch::SENSOR_MAX_AGE_S)
            .map(|(s, _)| s + draft);
        if let Some(depth) = sounded {
            return (depth < draft + d.weather.keel_hard_m).then_some((depth, draft));
        }
        let depth = self
            .feed()
            .weather
            .iter()
            .filter(|w| world.t.ms_since(w.t) as f64 / 1000.0 <= d.weather.max_age_s)
            .filter(|w| fleetmesh_decide::geo::haversine_m(w.at, pos) <= fleetmesh_decide::rules::FLOOD_NEAR_M)
            .filter_map(|w| w.depth_m)
            .fold(f64::INFINITY, f64::min);
        (depth.is_finite() && depth < draft + d.weather.keel_hard_m).then_some((depth, draft))
    }

    /// A boat aground: automation offers it no parcel and sends it no order of its own while it
    /// is (an order would be refused `TIDE_AGROUND`, or a return dispatched that it cannot sail),
    /// and the person hears of it once, while it lasts. Whether it floats again is the tide's.
    fn keep_aground_issue(&self, uid: &DUid, depth: f64, draft: f64, now: Time) {
        // rules 31: logged with the water under it, for the measure (tow.rs)
        self.note_aground(uid, depth, draft, now);
        let a = self.auto();
        let parcel = self.rt().jobs.get(uid).and_then(|j| j.parcel.clone());
        let keel = self.rules.delivery_rules().weather.keel_hard_m;
        self.keep_issue(
            format!("aground:{uid}"),
            Issue {
                kind: "aground",
                uid: Some(uid.clone()),
                problem: format!("{uid} is aground: the water where it is is {depth:.2} m deep, under its draft of {draft:.2} m and {keel:.2} m of keel clearance"),
                did: format!(
                    "automation offers it no parcel and sends it no order while it is aground{}",
                    parcel.map_or(String::new(), |p| format!("; {p} stays aboard and goes on once it floats"))
                ),
                recommend: "it may float again as the tide rises; if it does not, have it recovered, and take any parcel aboard off it".into(),
                at_wall_s: crate::clock::wall(),
                until_ms: None,
                intent: None,
                track_ids: Vec::new(),
            },
            (a.hold_retry_s * 4.0 * 1000.0) as i64,
            now,
        );
    }

    /// One of the dispatcher's orders for `uid` waits for something of the vehicle's own that
    /// passes by itself (its navigation's trust, its keel off the bottom; runtime only): the vehicle
    /// stays where it is and the order is tried again after `hold_retry_s` (or when the recovery is
    /// done), never refused for it and never sent to a person for it. A navigation wait that lasts
    /// over `hold_retry_max_s` is an issue (`nav_wait`); automation goes on waiting.
    fn wait_for_vehicle(&self, uid: &DUid, parcel: Option<&str>, stage: Stage, code: &str, why: &str, now: Time) {
        let a = self.auto();
        let since = {
            let mut rt = self.rt();
            let j = rt.jobs.entry(uid.clone()).or_insert_with(|| Job::new(parcel.map(str::to_string), stage, None, now.0));
            j.stage = stage;
            j.intent = None;
            // its own start: a wait for something else before it (other traffic) is not this one
            if !j.waiting_on.iter().any(|c| VEHICLE_WAITS.contains(&c.as_str())) {
                j.waiting_since_ms = Some(now.0);
            }
            let since = *j.waiting_since_ms.get_or_insert(now.0);
            j.waiting_on = vec![code.to_string()];
            j.not_before_ms = now.0 + (a.hold_retry_s.min(5.0) * 1000.0) as i64;
            since
        };
        let what = match stage {
            Stage::Return => "its return",
            Stage::Pickup => "its pickup",
            _ => "its delivery",
        };
        self.say_wait(uid, parcel, format!("{uid} holds where it is: {what} waits until {why}"), json!({ "codes": [code], "order": match stage { Stage::Return => "return_to_hub", Stage::Pickup => "pickup", _ => "deliver" }, "vehicle": true }));
        let waited_s = (now.0 - since) as f64 / 1000.0;
        if code.starts_with("NAV_") && waited_s >= a.hold_retry_max_s {
            self.keep_issue(
                format!("nav_wait:{uid}"),
                Issue {
                    kind: "nav_wait",
                    uid: Some(uid.clone()),
                    problem: format!("{uid}'s {} has waited {:.0} min for its navigation: {why}", what.trim_start_matches("its "), waited_s / 60.0),
                    did: format!("{uid} holds where it is (a boat in HOLD drifts with the current) and {what} is tried again once its position is trusted; it is never failed for this"),
                    recommend: "if it should not wait, order it a return or a landing yourself".into(),
                    at_wall_s: crate::clock::wall(),
                    until_ms: None,
                    intent: None,
                    track_ids: Vec::new(),
                },
                self.repeat_tail_ms(30_000),
                now,
            );
        }
    }

    /// Rules 28: how long a flapping alert stays after its condition was last seen, ms: the policy's
    /// `[alerts] repeat_quiet_s` ([`fleetmesh_decide::REPEAT_DAMPING_SINCE`]), else `older`.
    fn repeat_tail_ms(&self, older: i64) -> i64 {
        if self.rules.repeat_damping() {
            return (self.alerts_policy().repeat_quiet_s * 1000.0) as i64;
        }
        older
    }

    /// The hub a vehicle is at, if it is at one.
    pub(super) fn vehicle_hub(&self, uid: &DUid) -> Option<String> {
        let b = bridge_uid(uid)?;
        let pos = self.world.vehicles().into_iter().find(|c| c.uid == b).and_then(|c| c.read(|v| v.pos))?;
        let (hub, d) = self.places.nearest_hub(LonLat::new(pos.1, pos.0))?;
        (d <= hub_catchment(hub.radius_m)).then(|| hub.id.clone())
    }

    /// Rules 31 ([`fleetmesh_decide::ENERGY_FIRST_SINCE`]): whether `uid` is short of energy for
    /// its way home: less hover left above its reserve and its way in to its home hub than the hub's
    /// energy lead.
    pub(super) fn energy_critical(&self, uid: &DUid) -> bool {
        let lead = self.rules.delivery_rules().hub.energy_lead();
        let Some(home) = self.home_hub(uid, None) else { return false };
        self.spare_energy(uid, &home).is_some_and(|(_, _, spare, draw)| spare / draw < lead)
    }

    /// Rules 31: whether `uid` is an aircraft in the air, undamaged.
    pub(super) fn aloft(&self, uid: &DUid) -> bool {
        let Some(b) = bridge_uid(uid) else { return false };
        self.world.vehicles().into_iter().find(|c| c.uid == b).is_some_and(|c| c.read(|v| v.airborne() && v.damage.is_none()))
    }

    /// The detail of the failed op of an intent, if one failed.
    fn op_failure(&self, id: IntentId) -> Option<String> {
        let core = self.lock();
        let t = core.taskings.get(&id)?.snapshot();
        t.ops.into_iter().find(|o| o.state == crate::tasks::OpState::Failed).map(|o| o.detail)
    }

    /// How one of the dispatcher's orders for a parcel ended, for the parcel's record
    /// ([`TryEnd`]): its end in a word, the codes of the checks that refused it (or, for one that
    /// expired or was withdrawn, held it), and why in words (those checks' details, the task
    /// layer's failed step, or the state change's own reason).
    fn order_end(&self, stage: &'static str, uid: &DUid, id: IntentId, state: State, now: Time) -> TryEnd {
        let ended = match state {
            State::Rejected => "rejected",
            State::Failed => "failed",
            State::Expired => "expired",
            State::Voided => "voided",
            State::Aborted => "aborted",
            _ => "ended",
        };
        let (codes, words, reason) = {
            let core = self.lock();
            core.engine.intent(id).map_or_else(Default::default, |i| {
                let counts = |o: fleetmesh_decide::Outcome| match state {
                    State::Rejected => o == fleetmesh_decide::Outcome::Fail,
                    State::Failed | State::Aborted => false,
                    _ => o != fleetmesh_decide::Outcome::Pass,
                };
                let bad: Vec<&fleetmesh_decide::CheckResult> = i.checks().iter().filter(|c| counts(c.outcome)).collect();
                let mut codes: Vec<String> = Vec::new();
                for c in bad.iter().flat_map(|c| c.codes.iter()) {
                    if !codes.contains(c) {
                        codes.push(c.clone());
                    }
                }
                let words = bad.iter().map(|c| c.detail.clone()).filter(|d| !d.is_empty()).collect::<Vec<_>>().join("; ");
                (codes, words, i.history().last().map(|h| h.reason.clone()).unwrap_or_default())
            })
        };
        let failed_step = if state == State::Failed { self.op_failure(id) } else { None };
        let detail = failed_step.or((!words.is_empty()).then_some(words)).unwrap_or(reason);
        let at_s = self.elapsed(&self.rt(), now);
        TryEnd { stage, ended, codes, detail, vehicle: Some(uid.to_string()), intent: Some(id.0), at_s }
    }

    /// Keep `end` on parcel `p`'s record.
    fn parcel_ended(&self, p: &str, end: TryEnd) {
        if let Some(r) = self.rt().parcels.get_mut(p) {
            r.ended(end);
        }
    }

    // ---- automation: what it waits out, what it asks, what it tells -------------------------

    pub(super) fn auto(&self) -> Automation {
        self.rt().scenario.as_ref().map(|s| s.automation.clone()).unwrap_or_default()
    }

    /// What a zone's latest look says: `Ok(what was seen)` when it is clear enough, else
    /// `Err(why not)`. `at_zone`: the drop-time look, which needs a fresh clear look whatever the
    /// zone. Else the look before departure, read as the drop-zone rule reads it: people there, or
    /// a populated zone with no recent look that could tell.
    pub(super) fn zone_look(&self, zone: &str, now: Time, at_zone: bool) -> Result<String, String> {
        let max_age = self.rules.delivery_rules().dropzone.obs_max_age_s;
        let populated = self.places.drop_zones.get(zone).is_some_and(|z| z.populated);
        let obs = self.feed().observations.get(zone).cloned();
        let fresh = obs.filter(|o| now.ms_since(o.t) as f64 / 1000.0 <= max_age);
        match fresh {
            Some(o) if o.state == ObservedState::Clear => Ok("clear".into()),
            Some(o) if o.state == ObservedState::Occupied => Err(format!("occupied, {} seen", o.count)),
            Some(_) if at_zone || populated => Err("the look could not tell".into()),
            Some(_) => Ok("the look could not tell, and the zone is not populated".into()),
            None if at_zone || populated => Err(format!("no look within {max_age:.0} s")),
            None => Ok("no recent look, and the zone is not populated".into()),
        }
    }

    /// The drop-time look of a delivery the task layer flies ([`crate::tasks::DropLook`]): the
    /// zone's observation feed, read while the vehicle is over it, for `hover_wait_s` at most.
    pub(super) fn drop_look_hook(&self, task: &fleetmesh_decide::Task) -> Option<crate::tasks::DropLook> {
        let fleetmesh_decide::Task::Deliver { drop_zone, parcel, .. } = task else { return None };
        let zone = drop_zone.clone();
        let parcel = parcel.clone();
        let me = self.me.clone();
        let wait = std::time::Duration::from_secs_f64(self.auto().hover_wait_s.max(0.0));
        // whether this attempt finds the drop point unusable (a failed attempt, drawn or placed:
        // [`super::disruptions`]), decided at its first look and held for the attempt
        let fate: std::sync::Arc<std::sync::Mutex<Option<Option<String>>>> = std::sync::Arc::new(std::sync::Mutex::new(None));
        Some(crate::tasks::DropLook {
            look: std::sync::Arc::new(move || match me.upgrade() {
                Some(d) => {
                    let blocked = {
                        let mut f = fate.lock().unwrap_or_else(|e| e.into_inner());
                        f.get_or_insert_with(|| d.attempt_fate(&parcel, &zone)).clone()
                    };
                    match blocked {
                        Some(why) => Err(why),
                        None => match d.drop_fog(&zone) {
                            Some(why) => Err(why),
                            None => d.zone_look(&zone, d.clock.now(), true),
                        },
                    }
                }
                None => Err("the decision layer is gone".into()),
            }),
            wait,
        })
    }

    /// Rules 26: the visibility at a drop point too low for the drop-time look to tell whether it
    /// is clear ([`super::controls::DROP_LOOK_MIN_VIS_M`]): why, in words. None under older rules,
    /// or with the point in sight. The drop then waits and the parcel comes home, as for a zone
    /// that does not look clear: a missed drop in fog.
    pub(super) fn drop_fog(&self, zone: &str) -> Option<String> {
        if !self.rules.fault_evidence() {
            return None;
        }
        let z = self.places.drop_zones.get(zone)?;
        let at = z.at();
        let v = self.weather_point_json(at.lat, at.lon)?["visibility_m"].as_f64()?;
        (v < super::controls::DROP_LOOK_MIN_VIS_M)
            .then(|| format!("the look cannot see the drop point: visibility {v:.0} m there, under the {:.0} m it needs", super::controls::DROP_LOOK_MIN_VIS_M))
    }

    /// A pickup at a hub by a vehicle already inside the hub's landing zone (on one of its pads)
    /// is loaded where the vehicle stands: the task layer flies it no route (a parcel is brought to
    /// the pad). Without this a vehicle a few metres from the hub's centre point took off and
    /// hovered over that point to load, and loaded drones bunched there at cruise height, each
    /// holding the others' departures (`SEP_HUB_ZONE`). The decision is unchanged: only where
    /// the task layer has it load.
    pub(super) fn pickup_in_place(&self, task: &fleetmesh_decide::Task, order: &mut crate::tasks::TaskOrder) {
        let fleetmesh_decide::Task::Pickup { site, .. } = task else { return };
        let Some(hub) = site.id.as_ref().and_then(|h| self.places.hubs.get(h)) else { return };
        let [cell] = order.vehicles.as_slice() else { return };
        let Some((lat, lon)) = cell.read(|v| v.pos) else { return };
        if fleetmesh_decide::geo::haversine_m(LonLat::new(lon, lat), hub.at()) <= hub.radius_m {
            order.params.route = Some(vec![[lon, lat]]);
        }
    }

    /// Whether a delivery to `zone` may go with no person: rules 2's approved delivery point (a
    /// standing approval, a hub pad, a person's approval once); under the strict procedure, a
    /// confirmation within `confirm_valid_s` or a hub pad.
    pub(super) fn zone_approved_now(&self, zone: &str, now: Time) -> bool {
        let Some(z) = self.places.drop_zones.get(zone) else { return false };
        let core = self.lock();
        let seen = core.engine.drop_zone_confirmations().get(zone).copied();
        if self.rules.standing_approvals() {
            z.standing_approved() || seen.is_some()
        } else {
            z.hub_pad() || seen.is_some_and(|t| now.ms_since(t) <= i64::from(self.rules.delivery_rules().dropzone.confirm_valid_s) * 1000)
        }
    }

    /// Ask a person about a parcel's zone (`confirm_drop_zone`): rules 2, to approve it as a new
    /// delivery point, once per zone; the strict procedure, to confirm it for a delivery that
    /// waits, while no other request for the zone is pending.
    async fn ask_about_zone(&self, uid: &DUid, parcel: &str) {
        let Some(zone) = self.rt().parcels.get(parcel).map(|p| p.spec.to.clone()) else { return };
        let standing = self.rules.standing_approvals();
        if let Some(ask) = self.rt().zone_asks.get(&zone).cloned() {
            let open = ask.intent.and_then(|i| self.intent_state(i)).is_some_and(|(s, _)| !terminal(s));
            if open || standing {
                return;
            }
        }
        let obs = self.feed().observations.get(&zone).cloned();
        let seen = match &obs {
            Some(o) => format!("{:?} ({} seen) at {}", o.state, o.count, rfc3339(o.t.0)),
            None => "no look yet".into(),
        };
        let how = match self.places.drop_zones.get(&zone).and_then(|z| z.approval) {
            Some(fleetmesh_decide::delivery::StandingApproval::Withdrawn) => "its standing approval was withdrawn",
            _ => "it is not on the approved list",
        };
        let rationale = if standing {
            format!("dispatcher: {zone} is a new delivery point ({how}): approving it lets {parcel} and every later delivery there go with no one asked; the latest look: {seen}")
        } else {
            format!("dispatcher: {zone} has not been confirmed for {parcel}; the latest look: {seen}")
        };
        let params = TaskParams {
            parcel: Some(parcel.into()),
            drop_zone: Some(zone.clone()),
            evidence: Some(obs.iter().map(|o| format!("obs:{zone}:{}", o.t.0)).collect()),
            ..TaskParams::default()
        };
        let req = IntentRequest {
            task: "confirm_drop_zone".into(),
            uids: bridge_uid(uid).into_iter().collect(),
            params,
            constraints: Default::default(),
            rationale: Some(rationale),
            group: None,
        };
        let id = self.propose(DISPATCHER, req, "confirm_drop_zone").await;
        self.rt().zone_asks.insert(zone, ZoneAsk { intent: id });
        if let Some(j) = self.rt().jobs.get_mut(uid) {
            j.confirm = Some(id.unwrap_or(IntentId(0)));
        }
    }

    /// Rules 2: the open parcels whose zone is not an approved delivery point are not assigned;
    /// a person is asked about each such zone once, before any parcel is loaded for it (the
    /// request names an idle vehicle at the first parcel's hub, the one that would carry it: an
    /// order names a vehicle). A zone whose request ended unapproved keeps its parcels at their
    /// hubs, and the person is told.
    async fn hold_for_unapproved_zones(
        &self,
        open: Vec<OpenParcel>,
        world: &fleetmesh_decide::WorldSnapshot,
        busy: &BTreeSet<DUid>,
        now: Time,
    ) -> Vec<OpenParcel> {
        if !self.rules.standing_approvals() {
            return open;
        }
        let mut keep = Vec::new();
        let mut waiting: BTreeMap<String, Vec<String>> = BTreeMap::new();
        let mut hub_of: BTreeMap<String, String> = BTreeMap::new();
        for p in open {
            if self.zone_approved_now(&p.zone, now) {
                keep.push(p);
            } else {
                hub_of.entry(p.zone.clone()).or_insert_with(|| p.hub.clone());
                waiting.entry(p.zone.clone()).or_default().push(p.id.clone());
            }
        }
        let carrier = |hub: &str| -> Option<DUid> {
            world
                .vehicles
                .iter()
                .filter(|(u, _)| !busy.contains(*u))
                .find(|(_, v)| {
                    v.position.as_ref().is_some_and(|p| {
                        self.places.nearest_hub(p.value).is_some_and(|(h, d)| h.id == hub && d <= hub_catchment(h.radius_m))
                    })
                })
                .map(|(u, _)| u.clone())
        };
        for (zone, parcels) in &waiting {
            let ask = self.rt().zone_asks.get(zone).cloned();
            match ask {
                None => {
                    let parcel = parcels[0].clone();
                    let Some(by) = hub_of.get(zone).and_then(|h| carrier(h)).and_then(|u| bridge_uid(&u)) else { continue };
                    let req = IntentRequest {
                        task: "confirm_drop_zone".into(),
                        uids: vec![by],
                        params: TaskParams {
                            parcel: Some(parcel.clone()),
                            drop_zone: Some(zone.clone()),
                            evidence: Some(self.feed().observations.get(zone).map(|o| format!("obs:{zone}:{}", o.t.0)).into_iter().collect()),
                            ..TaskParams::default()
                        },
                        constraints: Default::default(),
                        rationale: Some(format!(
                            "dispatcher: {zone} is a new delivery point (it is not on the approved list): {} parcel(s) wait for it ({}); approving it lets them and every later delivery there go with no one asked",
                            parcels.len(),
                            parcels.join(", ")
                        )),
                        group: None,
                    };
                    let id = self.propose(DISPATCHER, req, "confirm_drop_zone").await;
                    self.log_delivery("ask", None, Some(&parcel), &format!("{zone} is not an approved delivery point: a person is asked once ({} parcel(s) wait)", parcels.len()), json!({ "zone": zone, "intent": id.map(|i| i.0) }));
                    self.rt().zone_asks.insert(zone.clone(), ZoneAsk { intent: id });
                }
                Some(a) => {
                    let ended = a.intent.and_then(|i| self.intent_state(i)).is_none_or(|(s, _)| terminal(s));
                    let key = format!("zone:{zone}");
                    if ended && !self.rt().issues.contains_key(&key) {
                        let a2 = a.intent.and_then(|i| self.intent_state(i)).map(|(s, _)| s);
                        let how = match a2 {
                            Some(State::Rejected) => "its approval was rejected",
                            Some(State::Expired) => "nobody decided on its approval",
                            _ => "it was not approved",
                        };
                        self.raise(
                            key,
                            Issue {
                                kind: "zone_not_approved",
                                uid: None,
                                problem: format!("{} parcel(s) for {zone} cannot go: it is not an approved delivery point and {how}", parcels.len()),
                                did: format!("automation keeps them at their hubs ({}) and sends nothing to {zone}; it does not ask again", parcels.join(", ")),
                                recommend: format!("if {zone} is fit, approve it as a delivery point (a confirm_drop_zone of your own) and they go; if not, have the customers choose another spot"),
                                at_wall_s: crate::clock::wall(),
                                until_ms: None,
                                intent: a.intent,
                                track_ids: Vec::new(),
                            },
                        );
                    }
                }
            }
        }
        // an issue about a zone lasts while parcels wait for it
        self.rt().issues.retain(|k, _| k.strip_prefix("zone:").is_none_or(|z| waiting.contains_key(z)));
        keep
    }

    /// Raise an issue for the person (logged as a `delivery.event`, shown as an alert).
    pub(super) fn raise(&self, id: String, issue: Issue) {
        self.log_delivery(
            "issue",
            issue.uid.as_ref(),
            None,
            &format!("{}: {}; {}; {}", issue.kind, issue.problem, issue.did, issue.recommend),
            json!({ "id": id, "kind": issue.kind, "problem": issue.problem, "did": issue.did, "recommend": issue.recommend }),
        );
        self.rt().issues.insert(id, issue);
    }

    /// What a dispatcher's order would get now, dry run: `None` to send it as it is (auto, a
    /// refusal, or a hold that is a person's), or the hold codes automation waits out.
    async fn wait_out(&self, req: &IntentRequest) -> Option<Vec<String>> {
        self.wait_out_why(req).await.map(|(codes, _)| codes)
    }

    /// [`Self::wait_out`], and what the holding checks said (one line).
    async fn wait_out_why(&self, req: &IntentRequest) -> Option<(Vec<String>, String)> {
        let p = self.agent_dry_run(&AgentId::new(DISPATCHER), req).await.ok()?;
        if p.would_reach != State::PendingApproval {
            return None;
        }
        let holding: Vec<&fleetmesh_decide::CheckResult> = p
            .checks
            .iter()
            .filter(|c| matches!(c.outcome, fleetmesh_decide::Outcome::Hold | fleetmesh_decide::Outcome::Unverified))
            .collect();
        let held: Vec<String> = holding
            .iter()
            .flat_map(|c| if c.codes.is_empty() { vec![format!("{}:{:?}", c.rule.as_str(), c.outcome)] } else { c.codes.clone() })
            .collect();
        let why = holding.iter().map(|c| c.detail.clone()).collect::<Vec<_>>().join("; ");
        if !held.is_empty() && held.iter().all(|c| WAIT_OUT.contains(&c.as_str())) {
            return Some((held, why));
        }
        // rules 27: held also for a limits play's codes, which the person answered by the play:
        // automation waits out the rest, and the play sends it once only its codes hold it
        let rest: Vec<String> = held.iter().filter(|c| WAIT_OUT.contains(&c.as_str())).cloned().collect();
        if rest.is_empty() || p.checks.iter().any(|c| c.outcome == fleetmesh_decide::Outcome::Fail) {
            return None;
        }
        let spec = self.dispatch_spec(req)?;
        self.play_covers(&spec, &held, self.plays_in_force()).map(|_| (rest, why))
    }

    /// What a dispatcher's order would get now, dry run, when the weather refuses it for now
    /// ([`weather_refusal`]): its refusing codes and what the refusing checks said.
    async fn weather_refused_why(&self, req: &IntentRequest) -> Option<(Vec<String>, String)> {
        let p = self.agent_dry_run(&AgentId::new(DISPATCHER), req).await.ok()?;
        if p.would_reach != State::Rejected {
            return None;
        }
        let refusing: Vec<&fleetmesh_decide::CheckResult> = p.checks.iter().filter(|c| c.outcome == fleetmesh_decide::Outcome::Fail).collect();
        let refused: Vec<String> = refusing.iter().flat_map(|c| c.codes.clone()).collect();
        if !weather_refusal(&refused) {
            return None;
        }
        let why = refusing
            .iter()
            .filter(|c| c.codes.iter().any(|x| WEATHER_REFUSALS.contains(&x.as_str())))
            .map(|c| c.detail.clone())
            .collect::<Vec<_>>()
            .join("; ");
        Some((refused, why))
    }

    /// Rules 5: what a dispatcher's order would get now, dry run, when what stops it is the hub's
    /// or another of the fleet's vehicles' (`SEQUENCE_CODES`, other traffic, a refusal only for
    /// another vehicle's route), or, for a return, anything automation waits out: the codes and
    /// what the stopping checks said. `None`: send it as it is (or wait as before rules 5).
    async fn sequenced_why(&self, req: &IntentRequest, stage: Stage, departure: bool) -> Option<(Vec<String>, String)> {
        if !self.rules.at_least(fleetmesh_decide::HUB_SEQUENCING_SINCE) {
            return None;
        }
        let p = self.agent_dry_run(&AgentId::new(DISPATCHER), req).await.ok()?;
        let stopping: Vec<&fleetmesh_decide::CheckResult> = p.checks.iter().filter(|c| c.outcome != fleetmesh_decide::Outcome::Pass).collect();
        let refused: Vec<String> = stopping.iter().filter(|c| c.outcome == fleetmesh_decide::Outcome::Fail).flat_map(|c| c.codes.clone()).collect();
        let held: Vec<String> = stopping
            .iter()
            .filter(|c| matches!(c.outcome, fleetmesh_decide::Outcome::Hold | fleetmesh_decide::Outcome::Unverified))
            .flat_map(|c| if c.codes.is_empty() { vec![format!("{}:{:?}", c.rule.as_str(), c.outcome)] } else { c.codes.clone() })
            .collect();
        let wait_out = |c: &String| WAIT_OUT.contains(&c.as_str());
        // what else may stand with a meeting the hub sequences: other traffic, and another
        // vehicle's position or the picture not fresh (read again in a moment)
        let fleet = |c: &String| SEQUENCE_CODES.contains(&c.as_str()) || TRAFFIC_CODES.contains(&c.as_str()) || c == "SEP_TRAFFIC_UNKNOWN";
        let ok = match p.would_reach {
            // refused only because another of our vehicles' route is in the way (a check that
            // refuses names its holds too: other traffic, the hub, a stale reading)
            // (a person's hold of another check, such as the gust at the zone, is asked once the
            // way is clear)
            State::Rejected => refused.iter().any(|c| c == ROUTE_CONFLICT) && sequencing_refusal(&refused),
            State::PendingApproval => {
                (!held.is_empty() && held.iter().all(wait_out) && (stage == Stage::Return || held.iter().any(|c| SEQUENCE_CODES.contains(&c.as_str())) && held.iter().all(fleet)))
                    // rules 22 (bd fleetmesh-zn2): a departure from its hub's stands held for the
                    // hub's sequencing and for a person waits its turn first; the person is asked
                    // once the hub lets it go, so the approval clock does not run while it waits
                    || (departure
                        && self.rules.at_least(fleetmesh_decide::COMMITMENTS_SINCE)
                        && held.iter().any(|c| SEQUENCE_CODES.contains(&c.as_str())))
            }
            _ => false,
        };
        if !ok {
            return None;
        }
        let mut codes: Vec<String> = refused;
        for c in held {
            if !codes.contains(&c) {
                codes.push(c);
            }
        }
        let why = stopping.iter().map(|c| c.detail.clone()).filter(|d| !d.is_empty()).collect::<Vec<_>>().join("; ");
        Some((codes, why))
    }

    /// Rules 5: one of the dispatcher's orders waits for the hub or for another of the fleet's
    /// vehicles (or a return waits out what automation waits out): the vehicle stays where it is
    /// (at the hub, or held where it is) and the order is tried again every `hold_retry_s`. It is
    /// never sent to a person for it; one that waits longer than `hold_retry_max_s` is an issue
    /// alert (`fleet_conflict`, or `return_held` for a return held by something else), while
    /// automation goes on waiting.
    #[allow(clippy::too_many_arguments)]
    fn wait_for_fleet(&self, uid: &DUid, parcel: Option<&str>, stage: Stage, codes: &[String], why: &str, since: i64, now: Time) {
        let a = self.auto();
        let waited_s = (now.0 - since) as f64 / 1000.0;
        let hub = self.vehicle_hub(uid);
        let did = match &hub {
            Some(h) => format!("{uid} waits at {h}"),
            None => format!("{uid} holds where it is"),
        };
        {
            let mut rt = self.rt();
            let j = rt.jobs.entry(uid.clone()).or_insert_with(|| Job::new(parcel.map(str::to_string), stage, None, now.0));
            j.stage = stage;
            j.waiting_since_ms = Some(since);
            j.waiting_on = codes.to_vec();
            j.intent = None;
            j.not_before_ms = now.0 + (a.hold_retry_s * 1000.0) as i64;
        }
        let what = match stage {
            Stage::Return => "its return",
            Stage::Pickup => "its pickup",
            _ => "its delivery",
        };
        let fleet = codes.iter().any(|c| c == ROUTE_CONFLICT || SEQUENCE_CODES.contains(&c.as_str()));
        let for_what = if fleet { "another of the fleet's vehicles (the hub sequences them)" } else { "what automation waits out" };
        self.say_wait(
            uid,
            parcel,
            format!("{did}: {what} waits for {for_what} ({}): automation tries again", codes.join(", ")),
            json!({ "codes": codes, "order": match stage { Stage::Return => "return_to_hub", Stage::Pickup => "pickup", _ => "deliver" }, "sequenced": true, "why": why }),
        );
        if waited_s >= a.hold_retry_max_s {
            let kind = if fleet { "fleet_conflict" } else { "return_held" };
            self.keep_issue(
                format!("{kind}:{uid}"),
                Issue {
                    kind,
                    uid: Some(uid.clone()),
                    problem: format!("{uid}'s {} has waited {:.0} min for {for_what}: {why}", what.trim_start_matches("its "), waited_s / 60.0),
                    did: format!("{did} and tries {what} again every {:.0} s; it is never sent to you for this", a.hold_retry_s),
                    recommend: "nothing is needed for safety: it goes when the way is clear. If it should not wait, order it another route, a return or a landing yourself".into(),
                    at_wall_s: crate::clock::wall(),
                    until_ms: None,
                    intent: None,
                    track_ids: Vec::new(),
                },
                30_000,
                now,
            );
        }
    }

    /// Rules 17 ([`fleetmesh_decide::PAD_COLUMN_SINCE`]): an aircraft in the air whose return (or
    /// delivery to its hub's pad) the hub cannot take yet, for the fleet's own sequencing, holds
    /// explicitly rather than hovering wherever its last order left it (over a drop zone, or over
    /// the hub's stands). A multirotor beyond the hub's holding ring goes to the nearest free
    /// holding position ([`fleetmesh_decide::delivery_rules::holding_positions`]) at its cruise and
    /// climbs there into the holding layer (a `hold` at it, decided as any order: its way is
    /// separated and it goes only if it would go at once); one inside the ring, or with no free
    /// position the rules pass, holds where it is; a fixed wing orbits where it is (it cannot hover,
    /// and the holding layer over its cruise is above the ceiling). Its place in the hub's queue is
    /// its wait's start (rules 14), and it is put first when its battery would not last the wait it
    /// can expect ([`Self::hold_energy`]). Each hold is logged as `hold` delivery events: its start,
    /// any priority, its end.
    #[allow(clippy::too_many_arguments)]
    async fn arrival_hold(&self, uid: &DUid, hub: &str, stage: Stage, parcel: Option<&str>, codes: &[String], why: &str, now: Time) {
        if !self.rules.at_least(fleetmesh_decide::PAD_COLUMN_SINCE) || !codes.iter().all(|c| c == ROUTE_CONFLICT || SEQUENCE_CODES.contains(&c.as_str())) {
            return;
        }
        // already holding: only its battery is looked at again (from rules 18 it may divert)
        if self.rt().holds.contains_key(uid) {
            if self.hold_energy(uid, now) {
                self.divert(uid, stage, parcel, now).await;
            }
            return;
        }
        let Some(b) = bridge_uid(uid) else { return };
        let Some((lat, lon)) = self.world.vehicles().into_iter().find(|c| c.uid == b).filter(|c| c.read(|v| v.airborne())).and_then(|c| c.read(|v| v.pos)) else {
            return;
        };
        let pos = LonLat::new(lon, lat);
        let Some(h) = self.places.hubs.get(hub).cloned() else { return };
        let world = self.snapshot();
        let platform = world.vehicles.get(uid).and_then(|v| v.platform.clone());
        let fixed_wing = platform.as_ref().and_then(|p| p.autopilot).is_some_and(AutopilotKind::is_fixed_wing);
        let cruise = platform.as_ref().and_then(|p| p.typical_alt_m).unwrap_or(0.0);
        let k = self.rules.delivery_rules().separation;
        let ring = fleetmesh_decide::delivery_rules::holding_ring_m(&h, &k);
        let from_hub = haversine_m(pos, h.at());
        let mut hs = HoldState {
            hub: hub.to_string(),
            at: pos,
            alt_m: None,
            how: if fixed_wing { "orbiting where it is" } else { "where it is" },
            since_ms: now.0,
            intent: None,
            priority: false,
            told: false,
            short_at_ms: None,
            no_divert_said: false,
        };
        // what each holding position tried got instead of going at once (logged with the hold)
        let mut tried: Vec<String> = Vec::new();
        if !fixed_wing && from_hub > ring {
            // the nearest free holding position whose way the rules pass, of the three nearest free
            let taken: Vec<LonLat> = self.rt().holds.values().filter(|o| o.hub == hub && o.alt_m.is_some()).map(|o| o.at).collect();
            let mut free: Vec<LonLat> = fleetmesh_decide::delivery_rules::holding_positions(&h, &k).into_iter().filter(|p| !taken.iter().any(|t| haversine_m(*t, *p) < 1.0)).collect();
            free.sort_by(|x, y| haversine_m(pos, *x).total_cmp(&haversine_m(pos, *y)));
            let layer = fleetmesh_decide::delivery_rules::holding_alt_m(cruise, &k);
            // not where one of ours orbits near the layer's height: a fixed wing waiting has no route
            // and turns round where it is, which the separation rule (taking one with no route as
            // flying straight on) does not see. From rules 32 (`orbit_clear`) clear of all its
            // circle can reach: twice its loiter radius from where it is (its centre is not known)
            // and the marginal band of the air minimum, each height on the datum (the layer is
            // flown above its home, as the other's height is)
            let orbit_clear = self.rules.orbit_clear();
            let my_base = world.delivery.as_ref().and_then(|di| di.traffic.get(uid)).and_then(|t| t.home_alt_m).unwrap_or(0.0);
            let orbiting: Vec<(LonLat, f64)> = world
                .delivery
                .as_ref()
                .map(|di| {
                    di.traffic
                        .iter()
                        .filter(|(u, tf)| *u != uid && tf.domain == fleetmesh_decide::Domain::Air && tf.route.is_empty() && tf.takeoff_m.is_none())
                        .filter(|(_, tf)| tf.alt_m.is_some_and(|a| a > 2.0 && (a + tf.home_alt_m.unwrap_or(0.0) - (my_base + layer)).abs() < k.air_air_v_m))
                        .map(|(u, tf)| {
                            let clear = if orbit_clear {
                                let r = world.vehicles.get(u).and_then(|v| v.platform.as_ref()).map_or(0.0, hold_radius_m);
                                (2.0 * r + k.marginal_factor * k.air_air_h_m).max(ORBIT_CLEAR_M)
                            } else {
                                ORBIT_CLEAR_M
                            };
                            (tf.position.value, clear)
                        })
                        .collect()
                })
                .unwrap_or_default();
            let near_orbit = free.len();
            free.retain(|p| !orbiting.iter().any(|(o, clear)| haversine_m(*o, *p) < *clear));
            if free.len() < near_orbit {
                tried.push(if orbit_clear {
                    format!("{} within reach of the circle of one of ours orbiting", near_orbit - free.len())
                } else {
                    format!("{} within {ORBIT_CLEAR_M:.0} m of one of ours orbiting", near_orbit - free.len())
                });
            }
            if free.is_empty() {
                tried.push("every holding position is taken".to_string());
            }
            for p in free.into_iter().take(3) {
                let req = IntentRequest {
                    task: "hold".into(),
                    uids: vec![b],
                    params: TaskParams { hub: Some(hub.to_string()), at: Some([p.lon, p.lat]), alt_m: Some(layer), ..TaskParams::default() },
                    constraints: Default::default(),
                    rationale: Some(format!(
                        "dispatcher: {hub} cannot take {uid} yet ({}): it holds at {hub}'s holding position {ring:.0} m out, {layer:.0} m up, until its turn",
                        codes.join(", ")
                    )),
                    group: None,
                };
                match self.agent_dry_run(&AgentId::new(DISPATCHER), &req).await {
                    Ok(pv) if pv.would_reach == State::AutoApproved => {
                        if let Some(id) = self.propose(DISPATCHER, req, "hold").await {
                            hs.at = p;
                            hs.alt_m = Some(layer);
                            hs.how = "at a holding position";
                            hs.intent = Some(id);
                        }
                        break;
                    }
                    // why this position would not go at once: its checks' codes, else the policy's
                    Ok(pv) => {
                        let codes: Vec<String> = pv.checks.iter().filter(|c| c.outcome != fleetmesh_decide::Outcome::Pass).flat_map(|c| c.codes.clone()).collect();
                        tried.push(if codes.is_empty() { format!("{:?}", pv.would_reach).to_lowercase() } else { codes.join(",") });
                    }
                    Err(e) => tried.push(e.detail.clone()),
                }
            }
        }
        let battery = self.battery_now(uid);
        let ahead = self.queued_ahead(uid, hub);
        self.rt().holds.insert(uid.clone(), hs.clone());
        self.log_delivery(
            "hold",
            Some(uid),
            parcel,
            &format!(
                "{uid} holds {}{} for {hub} ({}): {} ahead of it in the hub's queue",
                hs.how,
                hs.alt_m.map_or(String::new(), |a| format!(" ({:.0} m from the hub, {a:.0} m up)", haversine_m(hs.at, h.at()))),
                codes.join(", "),
                ahead
            ),
            json!({
                "phase": "start", "hub": hub, "how": hs.how, "at": [hs.at.lon, hs.at.lat], "alt_m": hs.alt_m,
                "from_hub_m": haversine_m(pos, h.at()), "battery_pct": battery, "ahead": ahead,
                "expected_s": (ahead as f64 + 1.0) * self.turn_s(), "codes": codes, "why": why,
                "order": if stage == Stage::Return { "return_to_hub" } else { "deliver" }, "intent": hs.intent.map(|i| i.0), "tried": tried,
            }),
        );
        if self.hold_energy(uid, now) {
            self.divert(uid, stage, parcel, now).await;
        }
    }

    /// Rules 17: how many returns wait in `hub`'s queue before `uid`'s (rules 14's order: since
    /// when each has waited, a holder put first ahead of all; from rules 18 those energy first
    /// ahead of all, the one short soonest first, as the separation rule orders them).
    fn queued_ahead(&self, uid: &DUid, hub: &str) -> usize {
        let stood = if self.rules.silent_signals() { self.stood_down() } else { BTreeSet::new() };
        let rt = self.rt();
        let r18 = self.rules.at_least(fleetmesh_decide::ENERGY_PRIORITY_SINCE);
        let t0 = self.t0_ms(&rt);
        let key = |u: &DUid, j: &Job| {
            // rules 28: a recalled return before routine traffic, as the queue's facts say
            let since = j.waiting_since_ms.map_or(i64::MAX, |s| if self.recalled_home(&rt, u, j.parcel.as_ref(), &stood) { t0.min(s) } else { s });
            let k = match rt.holds.get(u) {
                Some(h) if r18 => energy_first_at(&rt, h).map_or((1, since), |s| (0, s)),
                Some(h) if h.priority => (0, 0),
                _ => (1, since),
            };
            (k, u.clone())
        };
        let Some(me) = rt.jobs.get(uid).map(|j| key(uid, j)) else { return 0 };
        rt.jobs
            .iter()
            .filter(|(u, j)| *u != uid && j.intent.is_none() && j.waiting_since_ms.is_some())
            .filter(|(u, _)| rt.holds.get(*u).is_some_and(|h| h.hub == hub))
            .filter(|(u, j)| key(u, j) < me)
            .count()
    }

    /// The hub's turn, s: from rules 18 the policy's `[rules.delivery.hub] turn_s`, before them
    /// [`HOLD_TURN_S`].
    fn turn_s(&self) -> f64 {
        if self.rules.at_least(fleetmesh_decide::ENERGY_PRIORITY_SINCE) { self.rules.delivery_rules().hub.turn() } else { HOLD_TURN_S }
    }

    /// Rules 18 ([`fleetmesh_decide::ENERGY_PRIORITY_SINCE`]): how much of `uid`'s battery is spare
    /// while it waits for `hub`, by the engine's own energy model
    /// ([`fleetmesh_decide::delivery_rules::way_energy`]): its battery, less its reserve and its way
    /// in (to the stand it waits for, at its cruise through the wind, its draw grown by the parcel
    /// aboard, then down to it at [`DESCENT_MPS`]) grown by the energy rule's wind margin. Returns
    /// (battery, reserve, spare, its hover draw a second), percent; none when the facts are not
    /// there (its draw then unknown).
    pub(super) fn spare_energy(&self, uid: &DUid, hub: &str) -> Option<(f64, f64, f64, f64)> {
        let stand = self.rt().jobs.get(uid).and_then(|j| j.wants.first().copied());
        let stand = stand.or_else(|| self.places.hubs.get(hub).map(|h| h.at()))?;
        self.spare_energy_to(uid, stand)
    }

    /// [`Self::spare_energy`] for its way in to `stand`.
    fn spare_energy_to(&self, uid: &DUid, stand: LonLat) -> Option<(f64, f64, f64, f64)> {
        let world = self.snapshot();
        let v = world.vehicles.get(uid)?;
        let ap = v.platform.as_ref()?.autopilot?;
        let battery = self.battery_now(uid)?;
        let pos = v.position.as_ref()?.value;
        let mass = {
            let rt = self.rt();
            rt.jobs.get(uid).and_then(|j| j.parcel.as_ref()).and_then(|p| rt.parcels.get(p)).map_or(0.0, |r| r.spec.mass_kg)
        };
        let d = self.rules.delivery_rules();
        let (way, draw) = fleetmesh_decide::delivery_rules::way_energy(&[pos, stand], v, &world, &d, mass)?;
        let alt = world.delivery.as_ref().and_then(|di| di.traffic.get(uid)).and_then(|t| t.alt_m).unwrap_or(0.0).max(0.0);
        let reserve = d.energy.reserve_pct.get(ap);
        let need = (way + alt / DESCENT_MPS * draw) * (1.0 + d.energy.wind_margin) + reserve;
        (draw > 0.0).then_some((battery, reserve, battery - need, draw))
    }

    /// Rules 17: whether a holder's battery lasts the wait it can expect. The wait: a turn
    /// ([`HOLD_TURN_S`]) for each return queued before it and one for its own; the battery's use:
    /// its platform's cruise draw (a pack lasts `endurance_h` at it; a hovering multirotor draws
    /// about as much, the stand-ins 0.85 of it), for the wait and for its way in (to its stand at
    /// its cruise speed, and down from where it is at [`DESCENT_MPS`]), above its reserve. Short of
    /// the wait it is put first in the hub's queue (logged once); short of one turn the person is
    /// told as well (an issue), while it waits first. Nothing is silent. From rules 18
    /// ([`Self::hold_energy_18`]) by the engine's energy model, earlier, and with its way cleared;
    /// `true`: it would not last even first, and is to be diverted.
    fn hold_energy(&self, uid: &DUid, now: Time) -> bool {
        if self.rules.at_least(fleetmesh_decide::ENERGY_PRIORITY_SINCE) {
            return self.hold_energy_18(uid, now);
        }
        let Some(hs) = self.rt().holds.get(uid).cloned() else { return false };
        let world = self.snapshot();
        let Some(v) = world.vehicles.get(uid) else { return false };
        let Some(p) = v.platform.as_ref() else { return false };
        let (Some(endurance_h), Some(ap), Some(battery)) = (p.endurance_h.filter(|e| *e > 0.0), p.autopilot, self.battery_now(uid)) else { return false };
        let Some(pos) = v.position.as_ref().map(|f| f.value) else { return false };
        let d = self.rules.delivery_rules();
        let reserve = d.energy.reserve_pct.get(ap);
        let drain = 100.0 / (endurance_h * 3600.0);
        let stand = self.rt().jobs.get(uid).and_then(|j| j.wants.first().copied()).or_else(|| self.places.hubs.get(&hs.hub).map(|h| h.at()));
        let alt = world.delivery.as_ref().and_then(|di| di.traffic.get(uid)).and_then(|t| t.alt_m).unwrap_or(0.0);
        let way_in_s = stand.map_or(0.0, |s| haversine_m(pos, s) / p.cruise_mps.unwrap_or(10.0).max(1.0)) + alt.max(0.0) / DESCENT_MPS;
        let spare = battery - reserve - drain * way_in_s;
        let ahead = self.queued_ahead(uid, &hs.hub);
        let expected_s = (ahead as f64 + 1.0) * HOLD_TURN_S;
        let first = spare < drain * expected_s;
        let short = spare < drain * HOLD_TURN_S;
        if first && !hs.priority {
            if let Some(h) = self.rt().holds.get_mut(uid) {
                h.priority = true;
            }
            self.log_delivery(
                "hold",
                Some(uid),
                None,
                &format!(
                    "{uid}'s battery ({battery:.0}%) would not last its wait for {} (about {expected_s:.0} s, {ahead} ahead) above its {reserve:.0}% reserve and its way in: it goes first",
                    hs.hub
                ),
                json!({ "phase": "priority", "hub": hs.hub, "battery_pct": battery, "reserve_pct": reserve, "spare_pct": spare, "expected_s": expected_s, "ahead": ahead }),
            );
        }
        if short && !hs.told {
            if let Some(h) = self.rt().holds.get_mut(uid) {
                h.told = true;
            }
            let a = self.auto();
            self.raise(
                format!("hold_energy:{uid}"),
                Issue {
                    kind: "hold_energy",
                    uid: Some(uid.clone()),
                    problem: format!("{uid} is holding for {} with {battery:.0}% battery: less than one more turn's wait above its {reserve:.0}% reserve and its way in", hs.hub),
                    did: format!("automation put it first in {}'s queue; it comes in as soon as the hub's traffic lets it", hs.hub),
                    recommend: "if it should not wait at all, order it a landing at a free pad yourself".into(),
                    at_wall_s: crate::clock::wall(),
                    until_ms: Some(now.0 + (a.issue_show_s * 1000.0) as i64),
                    intent: None,
                    track_ids: Vec::new(),
                },
            );
        }
        false
    }

    /// Rules 18 ([`fleetmesh_decide::ENERGY_PRIORITY_SINCE`]): a holder's energy by the engine's
    /// model ([`Self::spare_energy`]): how long its spare lasts at its hover draw, and so when it
    /// runs short (`short_at_ms`, the queue's `energy_short_at`). The wait it can expect is a turn
    /// (`[rules.delivery.hub] turn_s`) for each place ahead of it and one for its own; once its
    /// spare would not last that and `energy_lead_s` more, it is energy first (logged once): the
    /// separation rule puts its place before every other, the one short soonest first, and a
    /// departure that meets its way in waits on its stand. Short of one turn the person is told (an
    /// issue). `true` when, energy first, it would not last even its turn among those first and one
    /// more: it is to be diverted ([`Self::divert`]).
    fn hold_energy_18(&self, uid: &DUid, now: Time) -> bool {
        let Some(hs) = self.rt().holds.get(uid).cloned() else { return false };
        let Some((battery, reserve, spare, draw)) = self.spare_energy(uid, &hs.hub) else { return false };
        let k = self.rules.delivery_rules().hub;
        let (turn, lead) = (k.turn(), k.energy_lead());
        let short_in_s = spare / draw;
        let ahead = self.queued_ahead(uid, &hs.hub);
        let expected_s = (ahead as f64 + 1.0) * turn;
        let first = hs.priority || short_in_s < expected_s + lead;
        if let Some(h) = self.rt().holds.get_mut(uid) {
            h.short_at_ms = Some(now.0 + (short_in_s * 1000.0) as i64);
            h.priority = first;
        }
        if first && !hs.priority {
            self.log_delivery(
                "hold",
                Some(uid),
                None,
                &format!(
                    "{uid}'s spare energy ({spare:.1} points above its {reserve:.0}% reserve and its way in, about {short_in_s:.0} s of hover) would not last its wait for {} (about {expected_s:.0} s, {ahead} ahead) and {lead:.0} s more: it goes energy first, and departures that meet its way in wait",
                    hs.hub
                ),
                json!({
                    "phase": "priority", "hub": hs.hub, "battery_pct": battery, "reserve_pct": reserve, "spare_pct": spare,
                    "short_in_s": short_in_s, "expected_s": expected_s, "lead_s": lead, "ahead": ahead, "energy_first": true,
                }),
            );
        }
        // rules 30: told as it goes energy first, minutes before it is short (under rules 29 only
        // once its spare would not last one more turn, after the point it is diverted at)
        let early = self.rules.hold_energy_early() && first;
        if (short_in_s < turn || early) && !hs.told {
            if let Some(h) = self.rt().holds.get_mut(uid) {
                h.told = true;
            }
            let a = self.auto();
            let problem = if short_in_s < turn {
                format!("{uid} is holding for {} with {battery:.0}% battery: less than one more turn's wait above its {reserve:.0}% reserve and its way in", hs.hub)
            } else {
                format!("{uid} is holding for {} with {battery:.0}% battery: about {short_in_s:.0} s of hover above its {reserve:.0}% reserve and its way in", hs.hub)
            };
            self.raise(
                format!("hold_energy:{uid}"),
                Issue {
                    kind: "hold_energy",
                    uid: Some(uid.clone()),
                    problem,
                    did: format!("automation put it energy first at {}: departures that meet its way in wait, and it is diverted to another hub if one it can reach takes it", hs.hub),
                    recommend: "if it should not wait at all, order it a landing at a free pad yourself".into(),
                    at_wall_s: crate::clock::wall(),
                    until_ms: Some(now.0 + (a.issue_show_s * 1000.0) as i64),
                    intent: None,
                    track_ids: Vec::new(),
                },
            );
        }
        if !first {
            return false;
        }
        // energy first: the wait among those first, a turn for each short sooner and its own
        let firsts = self.queued_ahead(uid, &hs.hub);
        short_in_s < (firsts as f64 + 2.0) * turn
    }

    /// Rules 18: a holder energy first that would not last even its turn among those first is
    /// diverted to another hub: the nearest open hub other than its own whose return (to a free
    /// visitor pad there) would go at once, its energy check passing, of the three nearest that
    /// any aircraft of ours is based at. A return has no energy check of the engine's; from rules
    /// 30 ([`fleetmesh_decide::DIVERT_REACH_SINCE`]) only a hub its battery reaches above its
    /// reserve, by [`Self::spare_energy`]'s model, is one. It is logged (a `hold` event, `divert`, with what each hub
    /// tried got), its hold ends, and its return is the dispatcher's as any (a visitor goes home
    /// once it has a fresh pack). None goes: it stays first, said once. Never an unplanned place:
    /// a drop zone is no landing place for it (its order would land it where it is).
    async fn divert(&self, uid: &DUid, stage: Stage, parcel: Option<&str>, now: Time) {
        if stage != Stage::Return {
            return;
        }
        let Some(hs) = self.rt().holds.get(uid).cloned() else { return };
        let Some(b) = bridge_uid(uid) else { return };
        let world = self.snapshot();
        let Some(pos) = world.vehicles.get(uid).and_then(|v| v.position.as_ref()).map(|f| f.value) else { return };
        // the hubs our aircraft are based at, other than its own
        let based: BTreeSet<String> = world
            .delivery
            .as_ref()
            .map(|di| di.traffic.iter().filter(|(_, tf)| tf.domain == fleetmesh_decide::Domain::Air).filter_map(|(u, _)| self.home_hub(u, None)).collect())
            .unwrap_or_default();
        let mut hubs: Vec<fleetmesh_decide::delivery::Hub> = self.places.hubs.values().filter(|h| h.open && h.id != hs.hub && based.contains(&h.id)).cloned().collect();
        hubs.sort_by(|a, c| haversine_m(pos, a.at()).total_cmp(&haversine_m(pos, c.at())).then_with(|| a.id.cmp(&c.id)));
        let mut tried: Vec<String> = Vec::new();
        let battery = self.battery_now(uid);
        for h in hubs.into_iter().take(3) {
            let at = self.stand_at(uid, &h.id).map(|p| [p.lon, p.lat]);
            // rules 30: only a hub its battery reaches above its reserve (a return has no energy
            // check of the engine's: under rules 29 a hub 2.6 times as far as its own was taken,
            // and it arrived on its battery failsafe)
            if self.rules.divert_reach() {
                let stand = at.map_or_else(|| h.at(), |[lon, lat]| LonLat::new(lon, lat));
                match self.spare_energy_to(uid, stand) {
                    Some((_, reserve, spare, _)) if spare < 0.0 => {
                        tried.push(format!("{}: it would arrive {:.1} points under its {reserve:.0}% reserve", h.id, -spare));
                        continue;
                    }
                    None => {
                        tried.push(format!("{}: its energy there is not known", h.id));
                        continue;
                    }
                    Some(_) => {}
                }
            }
            let req = IntentRequest {
                task: "return_to_hub".into(),
                uids: vec![b],
                params: TaskParams { hub: Some(h.id.clone()), at, ..TaskParams::default() },
                constraints: Default::default(),
                rationale: Some(format!(
                    "dispatcher: {uid} is energy first at {} but would not last its turn there: diverted to a free pad at {}",
                    hs.hub, h.id
                )),
                group: None,
            };
            match self.agent_dry_run(&AgentId::new(DISPATCHER), &req).await {
                Ok(pv) if pv.would_reach == State::AutoApproved => {
                    let from_m = haversine_m(pos, h.at());
                    self.log_delivery(
                        "hold",
                        Some(uid),
                        parcel,
                        &format!("{uid} would not last its turn at {} even first ({}): it diverts to {} ({from_m:.0} m)", hs.hub, battery.map_or(String::new(), |b| format!("{b:.0}% battery")), h.id),
                        json!({ "phase": "divert", "hub": hs.hub, "to": h.id, "to_m": from_m, "battery_pct": battery, "tried": tried }),
                    );
                    self.end_hold(uid, &format!("it diverts to {}", h.id), now);
                    let id = self.propose(DISPATCHER, req, "return_to_hub").await;
                    self.rt().waits_said.remove(uid);
                    if let Some(id) = id {
                        self.rt().jobs.insert(uid.clone(), Job::new(parcel.map(str::to_string), Stage::Return, Some(id), now.0));
                    }
                    return;
                }
                Ok(pv) => {
                    let codes: Vec<String> = pv.checks.iter().filter(|c| c.outcome != fleetmesh_decide::Outcome::Pass).flat_map(|c| c.codes.clone()).collect();
                    tried.push(format!("{}: {}", h.id, if codes.is_empty() { format!("{:?}", pv.would_reach).to_lowercase() } else { codes.join(",") }));
                }
                Err(e) => tried.push(format!("{}: {}", h.id, e.detail)),
            }
        }
        if !hs.no_divert_said {
            if let Some(x) = self.rt().holds.get_mut(uid) {
                x.no_divert_said = true;
            }
            self.log_delivery(
                "hold",
                Some(uid),
                parcel,
                &format!("{uid} would not last its turn at {} even first, and no other hub it can reach takes it at once: it stays energy first there", hs.hub),
                json!({ "phase": "no_divert", "hub": hs.hub, "battery_pct": battery, "tried": tried }),
            );
        }
    }

    /// Rules 17: a hold whose vehicle no longer waits for its hub (its job ended or moved on: a
    /// person's order, a failsafe, a parcel given up) ends too, logged as such, never dropped.
    fn sweep_holds(&self, now: Time) {
        let gone: Vec<DUid> = {
            let rt = self.rt();
            rt.holds.keys().filter(|u| !rt.jobs.get(*u).is_some_and(|j| j.intent.is_none() && j.waiting_since_ms.is_some())).cloned().collect()
        };
        for uid in gone {
            self.end_hold(&uid, "it no longer waits for the hub", now);
        }
    }

    /// Rules 17: `uid`'s hold ends (its order goes, or it is no longer waiting for its hub):
    /// logged with how long it held.
    fn end_hold(&self, uid: &DUid, how: &str, now: Time) {
        let Some(hs) = self.rt().holds.remove(uid) else { return };
        let held_s = (now.0 - hs.since_ms) as f64 / 1000.0;
        let battery = self.battery_now(uid);
        self.log_delivery(
            "hold",
            Some(uid),
            None,
            &format!("{uid}'s hold for {} ended after {held_s:.0} s ({}): {how}", hs.hub, hs.how),
            json!({ "phase": "end", "hub": hs.hub, "how": hs.how, "held_s": held_s, "battery_pct": battery, "priority": hs.priority, "ended": how }),
        );
    }

    /// Rules 18 ([`fleetmesh_decide::ENERGY_PRIORITY_SINCE`]): a hub whose ground stop ended since
    /// the last step opens its release ([`Self::open_release`]); a release past its time ends. Each
    /// step, before the queue is read.
    fn watch_releases(&self, now: Time) {
        if !self.rules.at_least(fleetmesh_decide::ENERGY_PRIORITY_SINCE) {
            return;
        }
        let stops: BTreeSet<String> = self.plays_in_force().into_iter().filter(|p| p.kind == fleetmesh_decide::plays::PlayKind::GroundStop).map(|p| p.hub).collect();
        let ended: Vec<String> = {
            let mut rt = self.rt();
            let ended = rt.stopped.difference(&stops).cloned().collect();
            rt.stopped = stops;
            ended
        };
        for hub in ended {
            self.open_release(&hub, "its ground stop ended", now);
        }
        let over: Vec<(String, String)> = self.rt().releases.iter().filter(|(_, (until, _))| now.0 >= *until).map(|(h, (_, why))| (h.clone(), why.clone())).collect();
        for (hub, why) in over {
            self.rt().releases.remove(&hub);
            self.log_delivery("release", None, None, &format!("{hub}'s release ({why}) ends: its departures go as the hub sequences them"), json!({ "phase": "end", "hub": hub, "why": why }));
        }
    }

    /// Rules 18: after a ground stop at `hub` ends, or the weather lets its departures go again,
    /// the departures held back all try at once, and under rules 17 each went before the returns
    /// waiting in the air (a departure's stand lies by every way in). For `[rules.delivery.hub]
    /// release_s` the hub brings its waiting returns in first: each holder there is energy first,
    /// the one short soonest first, so a departure that meets its way in waits on its stand.
    /// Logged when it opens and when it ends.
    fn open_release(&self, hub: &str, why: &str, now: Time) {
        let release_s = self.rules.delivery_rules().hub.release();
        if release_s <= 0.0 || self.rt().releases.contains_key(hub) {
            return;
        }
        let waiting = self.rt().holds.values().filter(|h| h.hub == hub).count();
        self.rt().releases.insert(hub.to_string(), (now.0 + (release_s * 1000.0) as i64, why.to_string()));
        self.log_delivery(
            "release",
            None,
            None,
            &format!("{hub}: {why}: for {release_s:.0} s its returns come in first, by energy, and departures that meet their ways in wait ({waiting} holding now)"),
            json!({ "phase": "start", "hub": hub, "why": why, "release_s": release_s, "holding": waiting }),
        );
        self.refresh_queue();
    }

    /// Whether an order of the dispatcher's would go at once (auto), dry run.
    async fn goes_auto(&self, req: &IntentRequest) -> bool {
        self.agent_dry_run(&AgentId::new(DISPATCHER), req).await.is_ok_and(|p| p.would_reach == State::AutoApproved)
    }

    /// Log what automation waits on for a vehicle, when it changes.
    fn say_wait(&self, uid: &DUid, parcel: Option<&str>, what: String, data: Value) {
        let changed = self.rt().waits_said.insert(uid.clone(), what.clone()).as_ref() != Some(&what);
        if changed {
            self.log_delivery("wait", Some(uid), parcel, &what, data);
        }
    }

    // ---- dispatch ---------------------------------------------------------------------------

    async fn dispatch_parcels(&self, now: Time) {
        // a held job whose pause is over: propose its deliver again
        let retry: Vec<(DUid, String)> = self
            .rt()
            .jobs
            .iter()
            .filter(|(_, j)| j.stage == Stage::Deliver && j.intent.is_none() && now.0 >= j.not_before_ms && j.waits_person.is_none())
            .filter_map(|(u, j)| j.parcel.clone().map(|p| (u.clone(), p)))
            .collect();
        // one not heard is left to its own failsafe until it is heard again, and one that has not
        // reported yet (a drone in the air at the start) waits until it has
        let mut retry: Vec<(DUid, String)> = retry.into_iter().filter(|(u, _)| self.heard(u) && self.reported(u)).collect();
        // rules 25: a vehicle on the ground away from a hub is not sent on again without a person
        if self.rules.at_least(fleetmesh_decide::FAULT_DECISIONS_SINCE) {
            let mut kept = Vec::new();
            for (u, p) in retry {
                if !self.battery_failsafe(&u) && !self.landed_away_now(&u, Some(&p), now) {
                    kept.push((u, p));
                }
            }
            retry = kept;
        }
        // rules 22: the hub's next departure goes to the parcel nearest its cut-off (then a medical
        // one, then by vehicle as before)
        if self.rules.at_least(fleetmesh_decide::COMMITMENTS_SINCE) {
            let rt = self.rt();
            let key = |p: &str| -> (u8, f64) {
                let r = rt.parcels.get(p);
                let cut = r.and_then(|r| r.job.as_ref()).filter(|j| j.cut_off).map(|j| j.due_s);
                let medical = r.is_some_and(|r| r.spec.priority >= 3);
                (if medical { 0 } else if cut.is_some() { 1 } else { 2 }, cut.unwrap_or(f64::INFINITY))
            };
            retry.sort_by(|a, b| {
                let (ka, kb) = (key(&a.1), key(&b.1));
                ka.0.cmp(&kb.0).then(ka.1.total_cmp(&kb.1)).then_with(|| a.0.cmp(&b.0))
            });
        }
        for (u, p) in retry {
            self.propose_deliver(&u, &p, now).await;
        }
        // a return that waited out a hold: propose it again
        let homes: Vec<(DUid, Option<String>)> = self
            .rt()
            .jobs
            .iter()
            .filter(|(_, j)| j.stage == Stage::Return && j.intent.is_none() && now.0 >= j.not_before_ms && j.waits_person.is_none())
            .map(|(u, j)| (u.clone(), j.parcel.clone()))
            .collect();
        let mut homes: Vec<(DUid, Option<String>)> = homes.into_iter().filter(|(u, _)| self.heard(u)).collect();
        if self.rules.at_least(fleetmesh_decide::FAULT_DECISIONS_SINCE) {
            let mut kept = Vec::new();
            for (u, p) in homes {
                if !self.battery_failsafe(&u) && !self.landed_away_now(&u, p.as_deref(), now) {
                    kept.push((u, p));
                }
            }
            homes = kept;
        }
        for (u, p) in homes {
            self.propose_return(&u, now, p.as_deref()).await;
        }
        let (params, due) = {
            let mut rt = self.rt();
            let params = rt.scenario.as_ref().map_or_else(DispatchParams::default, |s| s.params.clone());
            let due = now.ms_since(Time(rt.last_plan_ms)) >= i64::from(params.tick_s) * 1000 || rt.last_plan_ms == 0;
            if due {
                rt.last_plan_ms = now.0;
            }
            (params, due)
        };
        if !due {
            return;
        }
        // rules 33: what waits too long at a base with couriers, or came back, goes by courier
        self.courier_failover(now);
        let world = self.snapshot();
        let r22 = self.rules.at_least(fleetmesh_decide::COMMITMENTS_SINCE);
        let closed = self.hubs_closed();
        let (open, busy): (Vec<OpenParcel>, BTreeSet<DUid>) = {
            let rt = self.rt();
            let open = rt
                .parcels
                .values()
                // rules 24: a parcel at a hub that is out waits there: nothing can be loaded
                .filter(|p| p.state == PState::Ready && p.vehicle.is_none() && now.0 >= p.not_before_ms && !closed.contains(&p.spec.from))
                .map(|p| {
                    // rules 22: a class with a cut-off gives the assigner its cut-off and stake
                    let commit = p.job.as_ref().filter(|j| r22 && j.cut_off);
                    OpenParcel {
                        id: p.spec.id.clone(),
                        hub: p.spec.from.clone(),
                        zone: p.spec.to.clone(),
                        mass_kg: p.spec.mass_kg,
                        class: p.spec.class.clone(),
                        priority: p.spec.priority,
                        due: Time(self.t0_ms(&rt) + (p.spec.due_s * 1000.0) as i64),
                        cutoff: commit.map(|j| Time(self.t0_ms(&rt) + (j.due_s * 1000.0) as i64)),
                        stake_usd: commit.map(JobTerms::stake_usd),
                    }
                })
                .collect();
            (open, rt.jobs.keys().cloned().collect())
        };
        let busy = self.with_open_orders(busy);
        // rules 2: nothing goes to a zone that is not an approved delivery point
        let open = self.hold_for_unapproved_zones(open, &world, &busy, now).await;
        // rules 8: nor what a person's play holds back (a ground stop, a trip outside its limits)
        let open = {
            let plays = self.plays_in_force();
            open.into_iter().filter(|p| self.play_holding(&plays, &p.hub, &p.zone, p.mass_kg, p.priority).is_none()).collect::<Vec<_>>()
        };
        // a swap for a vehicle that came home low, before the next parcel
        let swap_below = SWAP_BELOW_PCT;
        // rules 34: an aircraft standing on its pad charges there
        self.pad_charging(&world);
        self.line_refit(&world);
        self.propose_swaps(&world, &busy, swap_below, now).await;
        // rules 4: a vehicle idle at another base than its own, with no parcel waiting there, goes home
        let busy = self.send_visitors_home(&world, busy, &open, swap_below, now).await;
        if open.is_empty() {
            return;
        }
        let vehicles = self.free_vehicles(&world, &busy, swap_below);
        let weather = self.feed().weather.clone();
        let places = {
            let mut p = self.places_now();
            for (id, n) in &self.feed().hub_packs {
                if let Some(h) = p.hubs.get_mut(id) {
                    h.packs = *n;
                }
            }
            p
        };
        // each parcel is offered only to the vehicles that carry it inside the payload rule's hold
        // band as the wind is now (a drone's limit derated in the gust, as the rule derates it): a
        // parcel near a drone's limit goes by a vehicle with room. None free at its hub: one free at
        // another base of the same site whose platform reaches its zone takes it (the parcel is
        // carried across the site); none: it waits, and if no vehicle of its site could carry it
        // within the margin at all, the person hears of it once (an issue), never as a pickup to
        // approve. The heaviest go first, to the few that can take them; each group is its own plan
        let groups = self.payload_groups(open, &vehicles, &world, &places, now);
        // one arrival at a drop zone at a time: one parcel per zone in a plan
        let mut groups = self.one_per_zone(groups, now, &params);
        groups.sort_by(|a, b| a.0.len().cmp(&b.0.len()).then_with(|| a.0.cmp(&b.0)));
        let mut taken: BTreeSet<DUid> = BTreeSet::new();
        let mut plans: Vec<(AssignInput, fleetmesh_decide::dispatch::Plan)> = Vec::new();
        for (key, parcels) in groups {
            let input = AssignInput {
                t: now,
                params: params.clone(),
                energy: self.rules.delivery_rules().energy.clone(),
                places: places.clone(),
                weather: weather.clone(),
                parcels,
                vehicles: vehicles.iter().filter(|v| key.contains(&v.uid) && !taken.contains(&v.uid)).cloned().collect(),
            };
            let plan = fleetmesh_decide::dispatch::assign_under(&input, &self.rules);
            taken.extend(plan.assignments.iter().map(|a| a.vehicle.clone()));
            plans.push((input, plan));
        }
        // rules 28: what these plans could not place yields its zone's turn in the next
        if self.rules.zone_turn_yield() {
            self.rt().zone_yield = plans.iter().flat_map(|(_, p)| p.unassigned.iter().map(|(id, _)| id.clone())).collect();
        }
        // bd fleetmesh-7ad: a parcel no free vehicle's battery covers is not left waiting for one to
        // come home fresh: the fullest that could carry it gets a fresh pack
        self.packs_for_waiting(&plans);
        if plans.iter().all(|(_, p)| p.assignments.is_empty() && p.unassigned.is_empty()) {
            return;
        }
        // a plan with nothing new (the same parcels left over for the same reasons) is not logged again
        let sig: BTreeSet<String> = plans.iter().flat_map(|(_, p)| p.unassigned.iter().map(|(p, r)| format!("{p}:{}", r.join(",")))).collect();
        {
            let mut rt = self.rt();
            let fresh = plans.iter().any(|(_, p)| !p.assignments.is_empty()) || sig != rt.last_unassigned;
            rt.last_unassigned = sig;
            if !fresh {
                return;
            }
        }
        for (input, plan) in &plans {
            if plan.assignments.is_empty() && plan.unassigned.is_empty() {
                continue;
            }
            let tick = {
                let mut rt = self.rt();
                rt.plan_tick += 1;
                rt.plan_tick
            };
            let mut core = self.lock();
            if let Err(e) = core.engine.record_dispatch_plan(tick, input.clone(), plan.clone()) {
                eprintln!("dispatch: log plan: {e}");
            }
        }
        for (input, plan) in &plans {
            for a in &plan.assignments {
                {
                    let mut rt = self.rt();
                    if !self.proposal_allowed(&mut rt, now, params.max_proposals_per_min) {
                        return;
                    }
                    if let Some(p) = rt.parcels.get_mut(&a.parcel) {
                        p.state = PState::Assigned;
                        p.vehicle = Some(a.vehicle.clone());
                        p.assigned_ms = Some(now.0);
                    }
                }
                let why = format!(
                    "{} to {}: {} {:.0}% battery, {:.0} min, energy {:.1}%{}",
                    a.parcel,
                    a.zone,
                    a.vehicle,
                    input.vehicles.iter().find(|v| v.uid == a.vehicle).map_or(0.0, |v| v.battery_pct),
                    a.terms.time,
                    a.terms.energy_pct,
                    a.beat.first().map_or(String::new(), |(u, c)| format!("; next best {u} cost {c}")),
                );
                self.propose_pickup(&a.vehicle, &a.parcel, &a.hub, &why, now).await;
            }
        }
    }

    /// The open parcels grouped by the free vehicles that carry each with room (see
    /// [`Self::dispatch_parcels`]): transfers within a site, the parcels that wait for room, and the
    /// issue for one no vehicle of its site can carry within the margin for
    /// [`NO_ROOM_ISSUE_S`].
    fn payload_groups(
        &self,
        open: Vec<OpenParcel>,
        vehicles: &[Candidate],
        world: &fleetmesh_decide::WorldSnapshot,
        places: &fleetmesh_decide::delivery::Places,
        now: Time,
    ) -> Vec<(Vec<DUid>, Vec<OpenParcel>)> {
        use fleetmesh_decide::Domain;
        use fleetmesh_decide::delivery::Surface2;
        let d = self.rules.delivery_rules();
        let hold_frac = d.payload.hold_frac;
        let gust = fleetmesh_decide::delivery_rules::payload_gust(world, &d);
        // what a platform carries within the margin now (none: no limit known, as the rule says)
        let room = |plat: &fleetmesh_decide::PlatformFacts, kind: AutopilotKind| {
            plat.payload_kg.map(|max| fleetmesh_decide::delivery_rules::effective_payload(&d, plat, kind, max, gust) * hold_frac)
        };
        let reaches = |dom: Domain, zone: &str| {
            !matches!((dom, places.drop_zones.get(zone).map(|z| z.surface)), (Domain::Ground, Some(Surface2::Water)) | (Domain::Surface, Some(Surface2::Land)))
        };
        let fits = |plat: &fleetmesh_decide::PlatformFacts, kind: AutopilotKind, p: &OpenParcel| {
            room(plat, kind).is_none_or(|r| p.mass_kg <= r) && reaches(plat.domain, &p.zone)
        };
        // the bases of each parcel's site (its own hub alone when it is in none)
        let sites: Vec<Vec<String>> = self.rt().scenario.as_ref().map(|s| s.sites.iter().map(|x| x.hubs.clone()).collect()).unwrap_or_default();
        let site_of = |hub: &str| sites.iter().find(|h| h.iter().any(|x| x == hub)).cloned().unwrap_or_else(|| vec![hub.to_string()]);
        // every vehicle of the fleet by its base, whatever it is doing (could anyone carry it?)
        let fleet: Vec<(Option<String>, fleetmesh_decide::PlatformFacts, AutopilotKind)> = world
            .vehicles
            .iter()
            .filter_map(|(u, v)| Some((self.home_hub(u, v.home.as_ref().map(|h| h.value)), v.platform.clone()?, v.autopilot.as_ref()?.value)))
            .collect();
        let mut groups: Vec<(Vec<DUid>, Vec<OpenParcel>)> = Vec::new();
        let mut short: BTreeSet<String> = BTreeSet::new();
        // rules 28: a move only when its own base cannot carry it soon, once, to a base that reaches
        let moves_r28 = self.rules.parcel_moves();
        let run_s = self.elapsed(&self.rt(), now);
        let reach = |plat: &fleetmesh_decide::PlatformFacts, hub: &str, zone: &str| {
            let (Some(h), Some(z)) = (places.hubs.get(hub), places.drop_zones.get(zone)) else { return true };
            let (Some(cruise), Some(hours)) = (plat.cruise_mps, plat.endurance_h) else { return true };
            2.0 * fleetmesh_decide::geo::haversine_m(h.at(), z.at()) <= MOVE_REACH_FRAC * cruise * hours * 3600.0
        };
        for mut p in open {
            let mut key: Vec<DUid> = vehicles.iter().filter(|v| v.hub == p.hub && fits(&v.platform, v.kind, &p)).map(|v| v.uid.clone()).collect();
            if key.is_empty() {
                // a vehicle with room free at another base of the same site: the parcel goes there
                let site = site_of(&p.hub);
                // rules 33: a base with couriers, and a courier base, hand over their own way
                let couriers = self.rules.courier_bases() && self.rt().scenario.as_ref().and_then(|s| s.couriers.as_ref()).is_some_and(|c| c.touches(&p.hub));
                let may_move = !couriers && (!moves_r28 || {
                    let (moved, ready_s) = {
                        let rt = self.rt();
                        (rt.moved_parcels.contains(&p.id), rt.parcels.get(&p.id).map_or(run_s, |r| r.spec.ready_s))
                    };
                    let own_carries = fleet.iter().any(|(base, plat, kind)| base.as_deref() == Some(p.hub.as_str()) && fits(plat, *kind, &p));
                    !moved && (!own_carries || run_s - ready_s >= MOVE_AFTER_S)
                });
                let other = if may_move {
                    site.iter()
                        .filter(|h| **h != p.hub)
                        .find(|h| vehicles.iter().any(|v| v.hub == **h && fits(&v.platform, v.kind, &p) && (!moves_r28 || reach(&v.platform, h, &p.zone))))
                        .cloned()
                } else {
                    None
                };
                if let Some(to) = other {
                    if moves_r28 {
                        self.rt().moved_parcels.insert(p.id.clone());
                    }
                    let from = std::mem::replace(&mut p.hub, to.clone());
                    if let Some(r) = self.rt().parcels.get_mut(&p.id) {
                        r.spec.from = to.clone();
                    }
                    self.log_delivery(
                        "transfer",
                        None,
                        Some(&p.id),
                        &format!("{} ({} kg) moves from {from} to {to}: no free vehicle at {from} carries it with room now, and one at {to} does", p.id, p.mass_kg),
                        json!({ "from": from, "to": to, "mass_kg": p.mass_kg, "gust_mps": gust.is_finite().then_some(gust) }),
                    );
                    key = vehicles.iter().filter(|v| v.hub == p.hub && fits(&v.platform, v.kind, &p)).map(|v| v.uid.clone()).collect();
                }
            }
            if key.is_empty() {
                // it waits for room; if no vehicle of its site could carry it now, it is short
                let site = site_of(&p.hub);
                let can = fleet.iter().any(|(base, plat, kind)| base.as_ref().is_some_and(|b| site.contains(b)) && fits(plat, *kind, &p));
                if !can {
                    short.insert(p.id.clone());
                    self.parcel_short(&p, &site, gust, now);
                }
                continue;
            }
            match groups.iter_mut().find(|(k, _)| *k == key) {
                Some((_, ps)) => ps.push(p),
                None => groups.push((key, vec![p])),
            }
        }
        // a parcel that has room again is not short
        let cleared: Vec<String> = {
            let mut rt = self.rt();
            let gone: Vec<String> = rt.short_since.keys().filter(|k| !short.contains(*k)).cloned().collect();
            for k in &gone {
                rt.short_since.remove(k);
            }
            gone
        };
        for k in cleared {
            self.rt().issues.remove(&format!("no_vehicle:{k}"));
        }
        groups
    }

    /// A parcel no vehicle of its site carries within the payload margin now: it waits, and after
    /// [`NO_ROOM_ISSUE_S`] the person is told, once per parcel (an issue alert while it lasts).
    fn parcel_short(&self, p: &OpenParcel, site: &[String], gust: f64, now: Time) {
        let since = *self.rt().short_since.entry(p.id.clone()).or_insert(now.0);
        let waited_s = (now.0 - since) as f64 / 1000.0;
        let first = self.rt().short_said.insert(p.id.clone());
        if first {
            self.log_delivery(
                "wait",
                None,
                Some(&p.id),
                &format!("{} ({} kg) waits at {}: no vehicle of {} carries it within the payload margin now", p.id, p.mass_kg, p.hub, site.join(", ")),
                json!({ "codes": ["PAYLOAD_NO_ROOM"], "order": "assign", "mass_kg": p.mass_kg, "gust_mps": gust.is_finite().then_some(gust) }),
            );
        }
        if waited_s < NO_ROOM_ISSUE_S {
            return;
        }
        let d = self.rules.delivery_rules();
        let wind = if gust.is_finite() { format!(" in a {gust:.1} m/s gust") } else { String::new() };
        self.keep_issue(
            format!("no_vehicle:{}", p.id),
            Issue {
                kind: "parcel_no_vehicle",
                uid: None,
                problem: format!(
                    "{} ({} kg, to {}) has waited {:.0} min at {}: no vehicle of {} carries it within the payload margin{wind} (each limit, derated for the wind, times {:.0}%)",
                    p.id,
                    p.mass_kg,
                    p.zone,
                    waited_s / 60.0,
                    p.hub,
                    site.join(" or "),
                    d.payload.hold_frac * 100.0
                ),
                did: "automation keeps it at the hub and gives it to the first vehicle that carries it with room (a calmer wind, a bigger vehicle back); it has asked no one to judge a drone's margin".into(),
                recommend: "if it should go now, send it another way or split it; to fly it on a drone at the margin, order its pickup yourself (the payload check will ask you). It stays open until it is carried".into(),
                at_wall_s: crate::clock::wall(),
                until_ms: None,
                intent: None,
                track_ids: Vec::new(),
            },
            30_000,
            now,
        );
    }

    /// bd fleetmesh-7ad: for each parcel the plan left waiting because no free vehicle's battery
    /// covers it (`ENERGY_INSUFFICIENT`, the energy rule's margin from rules 15), the fullest free
    /// vehicle at its hub that could carry it, short of a full pack, is given a fresh one (one
    /// such swap at a hub at a time), rather than the parcel waiting for a vehicle to come home.
    fn packs_for_waiting(&self, plans: &[(AssignInput, fleetmesh_decide::dispatch::Plan)]) {
        let assigned: BTreeSet<DUid> = plans.iter().flat_map(|(_, p)| p.assignments.iter().map(|a| a.vehicle.clone())).collect();
        let (swapping, wanting): (Vec<DUid>, Vec<DUid>) = {
            let rt = self.rt();
            (rt.jobs.iter().filter(|(_, j)| j.stage == Stage::Swap).map(|(u, _)| u.clone()).collect(), rt.want_pack.iter().cloned().collect())
        };
        let mut busy_hubs: BTreeSet<String> = swapping.iter().chain(wanting.iter()).filter_map(|u| self.vehicle_hub(u)).collect();
        for (input, plan) in plans {
            for (pid, reasons) in &plan.unassigned {
                if !reasons.iter().any(|r| r == "ENERGY_INSUFFICIENT") {
                    continue;
                }
                let Some(p) = input.parcels.iter().find(|p| &p.id == pid) else { continue };
                if busy_hubs.contains(&p.hub) {
                    continue;
                }
                let best = input
                    .vehicles
                    .iter()
                    .filter(|v| v.hub == p.hub && !assigned.contains(&v.uid) && v.battery_pct < FRESH_PACK_PCT && v.platform.payload_kg.is_some_and(|m| m >= p.mass_kg))
                    .max_by(|a, b| a.battery_pct.total_cmp(&b.battery_pct).then_with(|| b.uid.cmp(&a.uid)));
                if let Some(v) = best {
                    self.rt().want_pack.insert(v.uid.clone());
                    busy_hubs.insert(p.hub.clone());
                }
            }
        }
    }

    /// One arrival at a drop zone at a time (bd fleetmesh-fzi): of the parcels one plan offers for
    /// one zone only the first in the assigner's own order (priority, then due time, then id) is
    /// offered; the rest wait for a later plan, logged once each (`DZ_IN_USE`). Before, each parcel
    /// was planned on its own: two drones loaded in one second for one zone left their hub side by
    /// side and came down on the zone together, metres apart. A parcel offered while another
    /// delivery is bound for its zone is loaded and its delivery waits at its hub until the zone is
    /// free (the separation rule from rules 15, [`fleetmesh_decide::DROP_ZONE_TURNS_SINCE`]: a
    /// refusal the dispatcher waits out, not a try), as an arrival waits its turn at a hub. What
    /// the plan is given is logged with it, so replay re-runs the assigner on the same parcels.
    fn one_per_zone(&self, groups: Vec<(Vec<DUid>, Vec<OpenParcel>)>, now: Time, params: &DispatchParams) -> Vec<(Vec<DUid>, Vec<OpenParcel>)> {
        let mut all: Vec<&OpenParcel> = groups.iter().flat_map(|(_, ps)| ps.iter()).collect();
        // the assigner's own order (rules 22: a commitment near its cut-off first)
        all.sort_by(|a, b| fleetmesh_decide::dispatch::parcel_order(a, b, now, params, &self.rules));
        let mut first: BTreeMap<String, String> = BTreeMap::new();
        let mut offered: BTreeSet<String> = BTreeSet::new();
        let mut waits: Vec<(String, String, String)> = Vec::new();
        // rules 28: one the last plan could not place is offered, yielding its zone's turn
        let yields: BTreeSet<String> = if self.rules.zone_turn_yield() { self.rt().zone_yield.clone() } else { BTreeSet::new() };
        for p in all {
            match first.get(&p.zone) {
                Some(other) => waits.push((p.id.clone(), p.zone.clone(), other.clone())),
                None if yields.contains(&p.id) => {
                    offered.insert(p.id.clone());
                }
                None => {
                    first.insert(p.zone.clone(), p.id.clone());
                    offered.insert(p.id.clone());
                }
            }
        }
        for (p, zone, other) in waits {
            if self.rt().zone_wait_said.insert(p.clone()) {
                self.log_delivery(
                    "wait",
                    None,
                    Some(&p),
                    &format!("{p} waits at its hub: {other} goes to {zone} first, which takes one arrival at a time; {p} is offered in a later plan"),
                    json!({ "codes": ["DZ_IN_USE"], "order": "assign", "zone": zone, "behind": other }),
                );
            }
        }
        // a parcel offered again may wait again later, and is logged again then
        self.rt().zone_wait_said.retain(|p| !offered.contains(p));
        groups
            .into_iter()
            .map(|(key, ps)| (key, ps.into_iter().filter(|p| offered.contains(&p.id)).collect::<Vec<_>>()))
            .filter(|(_, ps)| !ps.is_empty())
            .collect()
    }

    pub(super) fn t0_ms(&self, rt: &Runtime) -> i64 {
        rt.t0.map_or(0, |t| t.0)
    }

    fn proposal_allowed(&self, rt: &mut Runtime, now: Time, per_min: u32) -> bool {
        rt.proposals.retain(|t| now.0 - *t < 60_000);
        if rt.proposals.len() as u32 >= per_min {
            return false;
        }
        rt.proposals.push(now.0);
        true
    }

    /// Vehicles with an order of any kind that is not over.
    fn with_open_orders(&self, mut busy: BTreeSet<DUid>) -> BTreeSet<DUid> {
        let core = self.lock();
        for i in core.engine.intents() {
            if matches!(i.state(), State::Proposed | State::Checked | State::AutoApproved | State::PendingApproval | State::Approved | State::Queued | State::Dispatched) {
                busy.extend(i.spec().uids.iter().cloned());
            }
        }
        busy
    }

    pub(super) async fn propose(&self, agent: &str, req: IntentRequest, what: &str) -> Option<IntentId> {
        // the rules read the parcels as they are now
        self.publish_parcels();
        match self.agent_propose(&AgentId::new(agent), req).await {
            Ok(o) => Some(o.id),
            Err(e) => {
                eprintln!("{agent}: {what}: {}", e.detail);
                self.log_delivery("refused", None, None, &format!("{agent}: {what}: {}", e.detail), Value::Null);
                None
            }
        }
    }

    async fn propose_pickup(&self, uid: &DUid, parcel: &str, hub: &str, why: &str, now: Time) {
        let Some(b) = bridge_uid(uid) else { return };
        // the link along the trip, main and backup, before the rules read it
        let spec = self.rt().parcels.get(parcel).map(|p| p.spec.clone());
        if let (Some(h), Some(spec)) = (self.places.hubs.get(hub), spec)
            && let Some(z) = self.places.drop_zones.get(&spec.to)
        {
            {
                let backup = self.world.vehicles().into_iter().find(|c| c.uid == b).and_then(|c| c.read(|v| v.identity.as_ref().and_then(|i| i.str("backup_link").map(str::to_string))));
                if let Some(l) = self.link_along(uid, h.at(), z.at(), backup.as_deref(), now).await {
                    self.feed().link.insert(uid.clone(), l);
                }
            }
        }
        // rules 5: on the hub's stands it loads where it stands
        let at = self.pickup_point(uid, hub).map(|p| [p.lon, p.lat]);
        let params = TaskParams { parcel: Some(parcel.into()), site: Some(SiteParam::Id(hub.into())), at, ..TaskParams::default() };
        let req = IntentRequest {
            task: "pickup".into(),
            uids: vec![b],
            params,
            constraints: Default::default(),
            rationale: Some(format!("dispatcher: {why}")),
            group: None,
        };
        // a hold automation waits out (another vehicle at the hub, a stale fact): the parcel goes
        // back to the assigner and the vehicle waits a moment, with no one asked
        self.publish_parcels();
        if let Some(codes) = self.wait_out(&req).await {
            let a = self.auto();
            {
                let mut rt = self.rt();
                if let Some(p) = rt.parcels.get_mut(parcel) {
                    p.state = PState::Ready;
                    p.vehicle = None;
                }
                rt.cooldown.insert(uid.clone(), now.0 + (a.hold_retry_s * 1000.0) as i64);
            }
            self.say_wait(uid, Some(parcel), format!("{uid} waits before it loads {parcel} ({}): automation tries again", codes.join(", ")), json!({ "codes": codes, "order": "pickup" }));
            // rules 3: shown with what automation does for other traffic, while it waits
            if for_traffic(&codes) {
                let why = self.wait_out_why(&req).await.map(|(_, w)| w).unwrap_or_default();
                let hub = self.vehicle_hub(uid).unwrap_or_else(|| "its hub".into());
                self.rt().traffic_waits.insert(
                    uid.clone(),
                    TrafficWait {
                        since_ms: now.0,
                        why,
                        codes: codes.clone(),
                        did: format!("{uid} waits on the ground at {hub} before it loads {parcel}"),
                        under_way: false,
                        parcel: Some(parcel.to_string()),
                        until_ms: Some(now.0 + ((a.hold_retry_s + 5.0) * 1000.0) as i64),
                    },
                );
            }
            return;
        }
        let id = self.propose(DISPATCHER, req, "pickup").await;
        let mut rt = self.rt();
        rt.waits_said.remove(uid);
        match id {
            Some(id) => {
                rt.jobs.insert(uid.clone(), Job::new(Some(parcel.into()), Stage::Pickup, Some(id), now.0));
            }
            None => {
                if let Some(p) = rt.parcels.get_mut(parcel) {
                    p.state = PState::Ready;
                    p.vehicle = None;
                }
            }
        }
    }

    pub(super) async fn propose_deliver(&self, uid: &DUid, parcel: &str, now: Time) {
        if bridge_uid(uid).is_none() {
            return;
        }
        // rules 29: a vehicle a person's stand-down names takes no delivery
        if self.rules.stand_down_unloads()
            && let Some(play) = self.plays_in_force().into_iter().find(|p| p.kind == fleetmesh_decide::plays::PlayKind::StandDown && p.uids.contains(uid))
        {
            self.stood_down_unload(uid, parcel, &play, now).await;
            return;
        }
        // rules 8: a person's play holds it back: it waits at the hub, loaded, until the play ends
        let spec = self.rt().parcels.get(parcel).map(|p| p.spec.clone());
        let held = spec.and_then(|p| self.play_holding(&self.plays_in_force(), &p.from, &p.to, p.mass_kg, p.priority));
        if held.is_some() {
            // rules 18: one held back in the air (its delivery withdrawn for the play) is watched as
            // one held for a person is: once its battery no longer covers the delivery with margin it
            // comes home with its parcel for a fresh pack (not a try), while the way home is still
            // well covered. Under rules 17 it hovered until the play ended (a stop of eighteen
            // minutes took one from about 90% to 18%, under its reserve) and then waited as an arrival
            if self.rules.at_least(fleetmesh_decide::ENERGY_PRIORITY_SINCE)
                && self.on_ground_at_hub(uid).is_none()
                && self.heard(uid)
                && self.reported(uid)
                && self.pack_would_help(uid, parcel)
            {
                let via = self.rt().jobs.get(uid).map(|j| j.via.clone()).unwrap_or_default();
                self.publish_parcels();
                if let Some(req) = self.deliver_request(uid, parcel, &via)
                    && let Some((codes, why)) = self.energy_short_why(&req).await
                {
                    self.home_for_pack(uid, parcel, codes, &why, now).await;
                    return;
                }
            }
            // rules 29: a person's closure holds its drop point: on its stand the parcel comes off and
            // waits at the hub until the closure is lifted (not a try), the vehicle free for other work
            let zone = self.rt().parcels.get(parcel).map(|p| p.spec.to.clone()).unwrap_or_default();
            if let Some(cid) = held.filter(|id| self.closure_holding_drop(&zone) == Some(*id))
                && let Some(h) = self.on_ground_at_hub(uid)
            {
                {
                    let mut rt = self.rt();
                    rt.jobs.remove(uid);
                    rt.waits_said.remove(uid);
                    if let Some(r) = rt.parcels.get_mut(parcel) {
                        r.state = PState::Ready;
                        r.vehicle = None;
                        r.spec.from = h.clone();
                        r.not_before_ms = now.0;
                    }
                }
                self.log_delivery(
                    "parcel",
                    None,
                    Some(parcel),
                    &format!("parcel {parcel} off {uid} at {h}: its drop point {zone} is held by closure play {cid}; it waits at the hub until the closure is lifted (not a try)"),
                    json!({ "state": "ready", "closure": cid, "zone": zone }),
                );
                return;
            }
            // rules 29: in the air it comes home with it, as a recall (not a try), rather than hover
            // until its battery is short
            if let Some(cid) = held.filter(|id| self.closure_holding_drop(&zone) == Some(*id))
                && let Some(play) = self.plays_in_force().into_iter().find(|p| p.id == cid)
            {
                let reason = format!("play {cid} by {}: its drop point {zone} is held by the person's closure", play.by);
                let at_s = self.elapsed(&self.rt(), now);
                let intent = self.rt().jobs.get(uid).and_then(|j| j.intent).map(|i| i.0);
                {
                    let mut rt = self.rt();
                    rt.jobs.remove(uid);
                    rt.waits_said.remove(uid);
                    rt.recalled.insert(parcel.to_string(), (cid, play.by.to_string(), play.hub.clone()));
                    *rt.recall_counts.entry(cid).or_insert(0) += 1;
                    if let Some(r) = rt.parcels.get_mut(parcel) {
                        r.ended(TryEnd { stage: "deliver", ended: "recalled", codes: Vec::new(), detail: reason.clone(), vehicle: Some(uid.to_string()), intent, at_s });
                    }
                }
                self.log_delivery("recalled", Some(uid), Some(parcel), &format!("{uid} is brought home with {parcel}: {reason}"), json!({ "play": cid, "closure": cid, "zone": zone }));
                self.propose_return(uid, now, Some(parcel)).await;
                return;
            }
            let mut rt = self.rt();
            let j = rt.jobs.entry(uid.clone()).or_insert_with(|| Job::new(Some(parcel.into()), Stage::Deliver, None, now.0));
            j.stage = Stage::Deliver;
            j.intent = None;
            j.by_play = false;
            j.not_before_ms = now.0 + 30_000;
            return;
        }
        // not reported yet (the first seconds of a run, for a drone that starts in the air with its
        // parcel): proposed once it has, for its checks could judge nothing and their refusal would
        // fail its parcel
        if !self.reported(uid) {
            let mut rt = self.rt();
            let j = rt.jobs.entry(uid.clone()).or_insert_with(|| Job::new(Some(parcel.into()), Stage::Deliver, None, now.0));
            j.stage = Stage::Deliver;
            j.intent = None;
            j.not_before_ms = now.0 + 2_000;
            return;
        }
        // not heard: proposed once it is (its own failsafe has it meanwhile)
        if !self.heard(uid) {
            let mut rt = self.rt();
            let j = rt.jobs.entry(uid.clone()).or_insert_with(|| Job::new(Some(parcel.into()), Stage::Deliver, None, now.0));
            j.stage = Stage::Deliver;
            j.intent = None;
            j.not_before_ms = now.0 + 15_000;
            return;
        }
        // the vehicle's own state for now, passing by itself: a boat left drifting in HOLD by its
        // EKF failsafe is put back on station first; one aground waits to float; one whose
        // navigation is not trusted (or is trusted again only after recover_s) waits for it. Each
        // waits where it is rather than have its delivery refused, which fails the parcel
        if self.drifting_in_hold(uid) {
            self.station_keep(uid, now).await;
            self.wait_for_vehicle(uid, Some(parcel), Stage::Deliver, "NAV_RECOVERING", "it is back on station", now);
            return;
        }
        let world = self.snapshot();
        if let Some((depth, draft)) = self.aground_depth(uid, &world) {
            self.keep_aground_issue(uid, depth, draft, now);
            self.wait_for_vehicle(uid, Some(parcel), Stage::Deliver, "TIDE_AGROUND", "it floats again", now);
            return;
        }
        if let Some(why) = self.nav_wait(uid, false) {
            let code = if why.contains("its fix is good") { "NAV_RECOVERING" } else { "NAV_UNTRUSTED" };
            self.wait_for_vehicle(uid, Some(parcel), Stage::Deliver, code, &why, now);
            return;
        }
        let Some(zone) = self.rt().parcels.get(parcel).map(|p| p.spec.to.clone()) else { return };
        {
            let mut rt = self.rt();
            let j = rt.jobs.entry(uid.clone()).or_insert_with(|| Job::new(Some(parcel.into()), Stage::Deliver, None, now.0));
            j.stage = Stage::Deliver;
            // a wait for the vehicle itself is over (a wait for anything else keeps its start)
            if j.waiting_on.iter().any(|c| VEHICLE_WAITS.contains(&c.as_str())) {
                j.waiting_since_ms = None;
                j.waiting_on.clear();
            }
        }
        let a = self.auto();
        let job = self.rt().jobs.get(uid).cloned();
        let since = job.as_ref().and_then(|j| j.waiting_since_ms);
        let escalated = job.as_ref().is_some_and(|j| j.escalated);
        // the look before departure: a zone that does not look clear makes the loaded vehicle
        // wait at the hub and look again; after depart_wait_s the parcel stays there for later
        // (one under way, held for other traffic or the fleet, looks again over the zone). On the
        // ground at the hub only: one in the air near it (held there for one of ours ahead, bd
        // fleetmesh-sff) is under way, and keeping its parcel "at the hub" left it hovering there
        let at_hub = self.on_ground_at_hub(uid).is_some();
        let look = if at_hub { self.zone_look(&zone, now, false) } else { Ok(String::new()) };
        // rules 28: the look's wait is its own, from its first look that is not clear
        let own_timer = self.rules.depart_look_timer();
        if own_timer && look.is_ok() && let Some(j) = self.rt().jobs.get_mut(uid) {
            j.look_since_ms = None;
        }
        if let Err(why) = look {
            let since = if own_timer {
                let mut rt = self.rt();
                rt.jobs.get_mut(uid).map_or(now.0, |j| *j.look_since_ms.get_or_insert(now.0))
            } else {
                since.unwrap_or(now.0)
            };
            if (now.0 - since) as f64 / 1000.0 >= a.depart_wait_s {
                self.rt().jobs.remove(uid);
                self.rt().waits_said.remove(uid);
                self.log_delivery("look", Some(uid), Some(parcel), &format!("{zone} has not looked clear for {:.0} s ({why}): {parcel} stays at the hub, {uid} is free", a.depart_wait_s), json!({ "zone": zone, "where": "before departure", "kept": true }));
                let hub = self.vehicle_hub(uid);
                let again = self.rt().parcels.get(parcel).is_some_and(|r| r.returns + 1 < a.max_tries);
                let at_s = self.elapsed(&self.rt(), now);
                self.parcel_ended(
                    parcel,
                    TryEnd {
                        stage: "look",
                        ended: "kept",
                        codes: vec!["DROP_NOT_CLEAR".into()],
                        detail: format!("{zone} did not look clear for {:.0} s before departure ({why}): the parcel stayed at the hub", a.depart_wait_s),
                        vehicle: Some(uid.to_string()),
                        intent: None,
                        at_s,
                    },
                );
                self.parcel_back(parcel, hub.as_deref(), now, "kept at the hub");
                self.raise(
                    format!("delivery:{parcel}"),
                    Issue {
                        kind: "drop_not_clear",
                        uid: Some(uid.clone()),
                        problem: format!("{parcel} did not set off: {zone} has not looked clear for {:.0} s ({why})", a.depart_wait_s),
                        did: format!("{uid} did not leave {}; the parcel stays there and {uid} takes other work", hub.as_deref().unwrap_or("the hub")),
                        recommend: if again {
                            format!("nothing is needed for safety; automation tries {parcel} again in {:.0} min. If {zone} stays busy, have the customer choose another spot (a new spot needs your approval)", a.retry_after_s / 60.0)
                        } else {
                            format!("{parcel} has been tried {} times and will not be sent again: contact the customer, or order it to another approved spot", a.max_tries)
                        },
                        at_wall_s: crate::clock::wall(),
                        until_ms: Some(now.0 + (a.issue_show_s * 1000.0) as i64),
                        intent: None,
                        track_ids: Vec::new(),
                    },
                );
                return;
            }
            {
                let mut rt = self.rt();
                if let Some(j) = rt.jobs.get_mut(uid) {
                    j.waiting_since_ms = Some(since);
                    j.intent = None;
                    j.not_before_ms = now.0 + 5_000;
                }
            }
            self.say_wait(uid, Some(parcel), format!("{zone} does not look clear ({why}): {uid} waits at the hub with {parcel} and looks again"), json!({ "zone": zone, "look": why }));
            return;
        }
        let via = job.as_ref().map(|j| j.via.clone()).unwrap_or_default();
        let Some(req) = self.deliver_request(uid, parcel, &via) else { return };
        // a hold automation waits out: the vehicle waits at the hub with the parcel and tries
        // again; after hold_retry_max_s the order goes as it is and a person decides
        self.publish_parcels();
        // bd fleetmesh-7ad: its battery no longer covers the delivery with margin (it waited with
        // the parcel aboard, or was given it short): home for a fresh pack, or off at the hub for
        // one, and the parcel offered again, not a try, rather than a refusal that fails it
        if let Some((codes, why)) = self.energy_short_why(&req).await
            && self.pack_would_help(uid, parcel)
        {
            self.home_for_pack(uid, parcel, codes, &why, now).await;
            return;
        }
        // the weather refuses it now (the gust at its zone over the descent limit, or over the
        // platform's): a loaded vehicle at the hub waits there with its parcel and tries again,
        // rather than its parcel failing on a refusal the wind will lift. Nothing is proposed, so
        // nothing reaches the person for it; the hub's line says the wind
        let weather = self.weather_refused_why(&req).await;
        // under way: it comes home with its parcel, offered again later (a try, as a parcel
        // brought back is)
        if !at_hub && let Some((codes, why)) = &weather {
            self.rt().jobs.remove(uid);
            self.log_delivery("wait", Some(uid), Some(parcel), &format!("the weather refuses its delivery now ({why}): {uid} comes home with {parcel}"), json!({ "codes": codes, "order": "deliver", "weather": true, "home": true }));
            self.propose_return(uid, now, Some(parcel)).await;
            return;
        }
        if let Some((codes, why)) = weather {
            {
                let mut rt = self.rt();
                if let Some(j) = rt.jobs.get_mut(uid) {
                    j.waiting_since_ms = Some(since.unwrap_or(now.0));
                    j.waiting_on = codes.clone();
                    j.intent = None;
                    j.not_before_ms = now.0 + (a.hold_retry_s * 1000.0) as i64;
                }
            }
            self.say_wait(uid, Some(parcel), format!("the weather refuses it now ({why}): {uid} waits at the hub with {parcel} and tries again"), json!({ "codes": codes, "order": "deliver", "weather": true }));
            return;
        }
        // rules 18: the wind (or the sky) held this hub's departures and lets them go again: the
        // hub brings its waiting returns in first
        if self.rules.at_least(fleetmesh_decide::ENERGY_PRIORITY_SINCE)
            && job.as_ref().is_some_and(|j| j.waiting_on.iter().any(|c| WIND_HOLD.contains(&c.as_str())))
            && let Some(hub) = self.on_ground_at_hub(uid)
        {
            self.open_release(&hub, "the weather lets its departures go again", now);
        }
        let held = self.wait_out_why(&req).await;
        // rules 3: other traffic is automation's to wait out, or to go round; the person hears of a
        // conflict that outlasts that, and is never sent the order for it (even one an earlier
        // hold already escalated)
        if let Some((codes, why)) = &held
            && for_traffic(codes)
            && !codes.iter().any(|c| SEQUENCE_CODES.contains(&c.as_str()) && self.rules.at_least(fleetmesh_decide::HUB_SEQUENCING_SINCE))
        {
            let since = since.unwrap_or(now.0);
            self.wait_for_traffic(uid, Some(parcel), Stage::Deliver, &req, codes, why, since, now).await;
            return;
        }
        // rules 5: the hub, or another of the fleet's vehicles, is in the way: sequenced, never a
        // person's
        if let Some((codes, why)) = self.sequenced_why(&req, Stage::Deliver, at_hub).await {
            let since = since.unwrap_or(now.0);
            self.wait_for_fleet(uid, Some(parcel), Stage::Deliver, &codes, &why, since, now);
            // rules 17: one in the air for its hub's own pad holds for its turn as a return does
            if let Some(pad_hub) = self.places.drop_zones.get(&zone).and_then(|z| z.hub.clone())
                && !at_hub
            {
                self.arrival_hold(uid, &pad_hub, Stage::Deliver, Some(parcel), &codes, &why, now).await;
            }
            return;
        }
        if !escalated && let Some((codes, _)) = held {
            let since = since.unwrap_or(now.0);
            // rules 30: a stale picture (another of ours near the route not heard lately, or no
            // fresh traffic picture) is waited for whatever the wait: no answer of a person's
            // freshens it, and the card offered only flying blind or not
            let stale = self.rules.stale_picture_waits() && stale_picture_only(&codes);
            if stale || (now.0 - since) as f64 / 1000.0 < a.hold_retry_max_s {
                {
                    let mut rt = self.rt();
                    if let Some(j) = rt.jobs.get_mut(uid) {
                        j.waiting_since_ms = Some(since);
                        j.waiting_on = codes.clone();
                        j.intent = None;
                        j.not_before_ms = now.0 + (a.hold_retry_s * 1000.0) as i64;
                    }
                }
                let look = codes.iter().all(|c| LOOK_CODES.contains(&c.as_str()));
                let what = if look {
                    format!("{zone} does not look clear")
                } else if stale {
                    "it waits for a fresh traffic picture, never sent to a person for it".into()
                } else {
                    "a hold automation waits out".into()
                };
                self.say_wait(uid, Some(parcel), format!("{what} ({}): {uid} waits at the hub with {parcel} and tries again", codes.join(", ")), json!({ "codes": codes, "order": "deliver" }));
                return;
            }
            self.log_delivery("wait", Some(uid), Some(parcel), &format!("{uid} waited {:.0} s on {} for {parcel}: the delivery goes to a person", a.hold_retry_max_s, codes.join(", ")), json!({ "codes": codes, "escalated": true }));
            if let Some(j) = self.rt().jobs.get_mut(uid) {
                j.escalated = true;
            }
        }
        // rules 17: a hold for the hub's pad ends as its delivery goes
        self.end_hold(uid, "its delivery goes", now);
        let id = self.propose(DISPATCHER, req, "deliver").await;
        let mut rt = self.rt();
        rt.waits_said.remove(uid);
        rt.traffic_waits.remove(uid);
        let job = rt.jobs.entry(uid.clone()).or_insert_with(|| Job::new(Some(parcel.into()), Stage::Deliver, None, now.0));
        job.stage = Stage::Deliver;
        job.intent = id;
        job.confirm = None;
        job.proposed_ms = now.0;
        job.waiting_since_ms = None;
        job.waiting_on.clear();
        job.via.clear();
        job.replanned = false;
        if id.is_none() {
            job.not_before_ms = now.0 + 30_000;
        }
    }

    /// The dispatcher's `deliver` of `parcel` by `uid` (by `via`, a route round other traffic, when
    /// it has one), as it proposes and dry-runs it.
    fn deliver_request(&self, uid: &DUid, parcel: &str, via: &[LonLat]) -> Option<IntentRequest> {
        let b = bridge_uid(uid)?;
        let (zone, due_ms) = {
            let rt = self.rt();
            let p = rt.parcels.get(parcel)?;
            (p.spec.to.clone(), self.t0_ms(&rt) + (p.spec.due_s * 1000.0) as i64)
        };
        // bd fleetmesh-6y9: a ground vehicle goes by the streets, from where it is now
        let street = self.places.drop_zones.get(&zone).and_then(|z| self.street_way(b, z.at()));
        // a route point the vehicle has already passed is not flown again (bd fleetmesh-3mq)
        let via = match &street {
            Some(way) => way.clone(),
            None => self.via_ahead(b, &zone, via.to_vec()),
        };
        let release = self
            .world
            .vehicles()
            .into_iter()
            .find(|c| c.uid == b)
            .and_then(|c| c.read(|v| v.kind))
            .map_or("land", |k| match k {
                crate::mav::Kind::Copter | crate::mav::Kind::Blimp => "winch",
                crate::mav::Kind::Plane | crate::mav::Kind::Vtol => "slip",
                crate::mav::Kind::Boat => "dock",
                _ => "slip",
            });
        let params = TaskParams {
            parcel: Some(parcel.into()),
            drop_zone: Some(zone.clone()),
            release: Some(release.into()),
            window_end: Some(rfc3339(due_ms + 3_600_000)),
            route: (!via.is_empty()).then(|| via.iter().map(|p| [p.lon, p.lat]).collect()),
            ..TaskParams::default()
        };
        Some(IntentRequest {
            task: "deliver".into(),
            uids: vec![b],
            params,
            constraints: Default::default(),
            rationale: Some(if street.is_some() {
                format!("dispatcher: {parcel} is aboard {uid}: take it to {zone} by the streets")
            } else if via.is_empty() {
                format!("dispatcher: {parcel} is aboard {uid}: take it to {zone}")
            } else {
                format!("dispatcher: {parcel} is aboard {uid}: take it to {zone} by a route round other traffic")
            }),
            group: None,
        })
    }

    /// bd fleetmesh-7ad: what a dispatcher's delivery would get from the energy check now, dry run,
    /// when its battery no longer covers it with margin (`ENERGY_INSUFFICIENT`, or
    /// `ENERGY_MARGIN_THIN`: the margin going): those codes and what the check said.
    async fn energy_short_why(&self, req: &IntentRequest) -> Option<(Vec<String>, String)> {
        let p = self.agent_dry_run(&AgentId::new(DISPATCHER), req).await.ok()?;
        let short: Vec<&fleetmesh_decide::CheckResult> = p
            .checks
            .iter()
            .filter(|c| c.rule == fleetmesh_decide::RuleId::Energy && c.codes.iter().any(|x| ENERGY_SHORT.contains(&x.as_str())))
            .collect();
        if short.is_empty() {
            return None;
        }
        let mut codes: Vec<String> = Vec::new();
        for c in short.iter().flat_map(|c| c.codes.iter()).filter(|x| ENERGY_SHORT.contains(&x.as_str())) {
            if !codes.contains(c) {
                codes.push(c.clone());
            }
        }
        Some((codes, short.iter().map(|c| c.detail.clone()).collect::<Vec<_>>().join("; ")))
    }

    /// A vehicle's battery now, percent, as it last reported it.
    pub(super) fn battery_now(&self, uid: &DUid) -> Option<f64> {
        let b = bridge_uid(uid)?;
        self.world.vehicles().into_iter().find(|c| c.uid == b).and_then(|c| c.read(|v| v.battery_pct)).map(f64::from)
    }

    /// The hub `uid` is on the ground at, if it is on the ground at one (not in the air over it).
    pub(super) fn on_ground_at_hub(&self, uid: &DUid) -> Option<String> {
        let b = bridge_uid(uid)?;
        let flying = self.world.vehicles().into_iter().find(|c| c.uid == b).is_some_and(|c| c.read(|v| v.airborne()));
        if flying {
            return None;
        }
        self.vehicle_hub(uid)
    }

    /// bd fleetmesh-7ad: whether a fresh pack would make `parcel`'s delivery by `uid` go: its
    /// battery is short of a full pack's, and the parcel has not been brought home for one
    /// [`PACK_RETURNS_MAX`] times already.
    fn pack_would_help(&self, uid: &DUid, parcel: &str) -> bool {
        self.battery_now(uid).is_some_and(|b| b < FRESH_PACK_PCT) && self.rt().parcels.get(parcel).is_some_and(|r| r.pack_returns < PACK_RETURNS_MAX)
    }

    /// bd fleetmesh-7ad: `uid`'s battery no longer covers `parcel`'s delivery with margin
    /// (`codes`, `why`: the energy check's): automation does the safe thing before the margin is
    /// gone. On the ground at a hub the parcel comes off there and is offered again at once; in the
    /// air the vehicle comes home with it (a return, decided as any return) and it is offered again
    /// once it is there. Either way the vehicle gets a fresh pack and it is not a try against the
    /// parcel (`pack` on its record). Before, the vehicle waited on (or was proposed the delivery
    /// regardless), the energy check refused it, and the refusal failed the parcel.
    async fn home_for_pack(&self, uid: &DUid, parcel: &str, codes: Vec<String>, why: &str, now: Time) {
        let at_s = self.elapsed(&self.rt(), now);
        let battery = self.battery_now(uid).map_or(String::new(), |b| format!(" ({b:.0}%)"));
        let hub = self.on_ground_at_hub(uid);
        let did = match &hub {
            Some(h) => format!("{parcel} comes off at {h} and is offered again at once; {uid} gets a fresh pack"),
            None => format!("{uid} comes home with {parcel} for a fresh pack, and {parcel} is offered again once it is there"),
        };
        let intent = self.rt().jobs.get(uid).and_then(|j| j.intent).map(|i| i.0);
        {
            let mut rt = self.rt();
            rt.jobs.remove(uid);
            rt.waits_said.remove(uid);
            rt.traffic_waits.remove(uid);
            if let Some(r) = rt.parcels.get_mut(parcel) {
                r.pack_returns += 1;
                r.ended(TryEnd {
                    stage: "deliver",
                    ended: "pack",
                    codes: codes.clone(),
                    detail: format!("{uid}'s battery{battery} no longer covers the delivery with margin ({why}): {did} (not a try)"),
                    vehicle: Some(uid.to_string()),
                    intent,
                    at_s,
                });
            }
        }
        self.log_delivery(
            "wait",
            Some(uid),
            Some(parcel),
            &format!("{uid}'s battery{battery} no longer covers {parcel}'s delivery with margin ({}): {did} (not a try)", codes.join(", ")),
            json!({ "codes": codes, "order": "deliver", "energy": true, "home": hub.is_none(), "why": why }),
        );
        match hub {
            Some(h) => {
                {
                    let mut rt = self.rt();
                    if let Some(r) = rt.parcels.get_mut(parcel) {
                        r.state = PState::Ready;
                        r.vehicle = None;
                        r.spec.from = h.clone();
                        r.not_before_ms = now.0;
                    }
                    rt.want_pack.insert(uid.clone());
                }
                self.log_delivery("parcel", None, Some(parcel), &format!("parcel {parcel} off {uid} at {h} for its fresh pack: offered again at once (not a try)"), json!({ "state": "ready", "pack": true }));
            }
            None => {
                self.rt().energy_home.insert(parcel.to_string());
                self.propose_return(uid, now, Some(parcel)).await;
            }
        }
    }

    /// bd fleetmesh-7ad: a delivery the dispatcher holds for a person while its vehicle waits in
    /// the air with the parcel aboard is looked at again every `hold_retry_s`: once its battery no
    /// longer covers it with margin, automation withdraws it and brings the vehicle home for a
    /// fresh pack (a person's answer after that would fly it on a margin that is gone; nobody's
    /// answer, an expiry, left it to be refused for energy and its parcel failed).
    async fn watch_held_margin(&self, uid: &DUid, job: &Job, id: IntentId, now: Time) -> bool {
        let a = self.auto();
        if now.0 - job.margin_looked_ms < (a.hold_retry_s * 1000.0) as i64 || self.on_ground_at_hub(uid).is_some() {
            return false;
        }
        if let Some(j) = self.rt().jobs.get_mut(uid) {
            j.margin_looked_ms = now.0;
        }
        let Some(parcel) = job.parcel.clone() else { return false };
        let Some(req) = self.deliver_request(uid, &parcel, &job.via) else { return false };
        self.publish_parcels();
        let Some((codes, why)) = self.energy_short_why(&req).await else { return false };
        if !self.pack_would_help(uid, &parcel) {
            return false;
        }
        let reason = format!("its battery no longer covers the delivery with margin ({}): automation brings {uid} home for a fresh pack", codes.join(", "));
        if self.agent_withdraw(&AgentId::new(DISPATCHER), id.0, &reason, Some("pending_approval")).is_err() {
            return false;
        }
        self.log_delivery("withdrawn", Some(uid), Some(&parcel), &format!("{id} withdrawn: {reason}"), json!({ "intent": id.0, "codes": codes, "energy": true }));
        self.home_for_pack(uid, &parcel, codes, &why, now).await;
        true
    }

    /// bd fleetmesh-n15.9: the operator `by` rejected `uid`'s held `pickup` or `deliver` (`id`) of
    /// `parcel`. A reject is "not this order now": the parcel stays at its hub (a pickup's never
    /// left; a vehicle on the ground there leaves it there), or its vehicle in the air brings it
    /// back by a return decided as any return, and it is offered again after `retry_after_s`,
    /// counted as a try: a parcel rejected `max_tries` times fails, its reason saying a person
    /// turned it down each time. Before, a rejected delivery failed its parcel outright and a
    /// rejected pickup offered it again at once. Rules 29: the watch officer's turn-down ends the
    /// same way (`person` false: `by` is the officer, and it is not counted as a person's).
    #[allow(clippy::too_many_arguments)]
    async fn person_turned_down(&self, uid: &DUid, stage: Stage, id: IntentId, parcel: &str, by: &str, person: bool, now: Time) {
        let a = self.auto();
        let at_s = self.elapsed(&self.rt(), now);
        let what = if stage == Stage::Pickup { "pickup" } else { "delivery" };
        let (codes, words, note) = {
            let core = self.lock();
            core.engine.intent(id).map_or_else(Default::default, |i| {
                let held: Vec<&fleetmesh_decide::CheckResult> = i.checks().iter().filter(|c| c.outcome != fleetmesh_decide::Outcome::Pass).collect();
                let mut codes: Vec<String> = Vec::new();
                for c in held.iter().flat_map(|c| c.codes.iter()) {
                    if !codes.contains(c) {
                        codes.push(c.clone());
                    }
                }
                let words = held.iter().map(|c| c.detail.clone()).filter(|d| !d.is_empty()).collect::<Vec<_>>().join("; ");
                (codes, words, i.history().last().map(|h| h.reason.clone()).unwrap_or_default())
            })
        };
        let n = {
            let mut rt = self.rt();
            rt.jobs.remove(uid);
            rt.waits_said.remove(uid);
            let Some(r) = rt.parcels.get_mut(parcel) else { return };
            if person {
                r.person_rejections += 1;
            }
            let held = if words.is_empty() { String::new() } else { format!(" (it was held for: {words})") };
            r.ended(TryEnd {
                stage: if stage == Stage::Pickup { "pickup" } else { "deliver" },
                ended: "rejected",
                codes: codes.clone(),
                detail: if person { format!("{note}: a person turned its {what} down{held}") } else { format!("{note}{held}") },
                vehicle: Some(uid.to_string()),
                intent: Some(id.0),
                at_s,
            });
            r.person_rejections
        };
        let hub = if stage == Stage::Pickup { None } else { self.on_ground_at_hub(uid) };
        let back = stage == Stage::Pickup || hub.is_some();
        let (did, so_far) = if person { ("rejected", format!(" ({n} turned down by a person so far)")) } else { ("turned down", String::new()) };
        self.log_delivery(
            "turned_down",
            Some(uid),
            Some(parcel),
            &format!(
                "{by} {did} {uid}'s {what} of {parcel} ({id}): not this order now; {}; offered again in {:.0} min, a try{so_far}",
                if back { format!("{parcel} stays at its hub") } else { format!("{uid} brings {parcel} back") },
                a.retry_after_s / 60.0
            ),
            json!({ "intent": id.0, "by": by, "officer": !person, "order": if stage == Stage::Pickup { "pickup" } else { "deliver" }, "codes": codes, "home": !back }),
        );
        if back {
            self.parcel_back(parcel, hub.as_deref(), now, &format!("kept at its hub: {by} {did} its {what}"));
        } else {
            // the try is counted when it is back (`parcel_back`), as for a parcel kept by the look
            self.propose_return(uid, now, Some(parcel)).await;
        }
    }

    /// Rules 29 ([`fleetmesh_decide::STAND_DOWN_UNLOADS_SINCE`]): `uid`, which `play` stands down,
    /// was to take `parcel`. On the ground at a hub the parcel comes off there and is offered to
    /// another vehicle at once; in the air it comes home with it, as a recall. Neither is a try.
    /// Under rules 28 the delivery was proposed again every 30 s with the parcel aboard, each held for
    /// a person by the policy's stand-down rule.
    async fn stood_down_unload(&self, uid: &DUid, parcel: &str, play: &fleetmesh_decide::plays::Play, now: Time) {
        let reason = format!("play {} by {}: {uid} is stood down until inspected", play.id, play.by);
        if let Some(h) = self.on_ground_at_hub(uid) {
            {
                let mut rt = self.rt();
                rt.jobs.remove(uid);
                rt.waits_said.remove(uid);
                if let Some(r) = rt.parcels.get_mut(parcel) {
                    r.state = PState::Ready;
                    r.vehicle = None;
                    r.spec.from = h.clone();
                    r.not_before_ms = now.0;
                }
            }
            self.log_delivery(
                "parcel",
                None,
                Some(parcel),
                &format!("parcel {parcel} off {uid} at {h}: {reason}; offered to another vehicle at once (not a try)"),
                json!({ "state": "ready", "play": play.id, "stood_down": uid.as_str() }),
            );
            return;
        }
        let at_s = self.elapsed(&self.rt(), now);
        let intent = self.rt().jobs.get(uid).and_then(|j| j.intent).map(|i| i.0);
        {
            let mut rt = self.rt();
            rt.jobs.remove(uid);
            rt.waits_said.remove(uid);
            rt.recalled.insert(parcel.to_string(), (play.id, play.by.to_string(), play.hub.clone()));
            *rt.recall_counts.entry(play.id).or_insert(0) += 1;
            if let Some(r) = rt.parcels.get_mut(parcel) {
                r.ended(TryEnd { stage: "deliver", ended: "recalled", codes: Vec::new(), detail: reason.clone(), vehicle: Some(uid.to_string()), intent, at_s });
            }
        }
        self.log_delivery("recalled", Some(uid), Some(parcel), &format!("{uid} is brought home with {parcel}: {reason}"), json!({ "play": play.id, "stood_down": uid.as_str() }));
        self.propose_return(uid, now, Some(parcel)).await;
    }

    /// Rules 29: who turned `id` down, from the dispatcher's withdrawal ("turned down by the watch
    /// officer <id>: <why>"); "the watch officer" when the trail does not say.
    fn turned_down_by(&self, id: IntentId) -> String {
        let core = self.lock();
        let reason = core.engine.intent(id).and_then(|i| i.history().last().map(|h| h.reason.clone())).unwrap_or_default();
        reason
            .find("turned down by ")
            .map(|i| &reason[i + "turned down by ".len()..])
            .and_then(|r| r.split(": ").next())
            .filter(|s| !s.is_empty())
            .unwrap_or("the watch officer")
            .to_string()
    }

    /// bd fleetmesh-n15.9: the operator who rejected `id` while it waited for a person (a refusal
    /// by the checks is not one), from its decision trail.
    fn rejected_by(&self, id: IntentId) -> Option<String> {
        let core = self.lock();
        let i = core.engine.intent(id)?;
        let h = i.history();
        let n = h.len();
        if n < 2 || i.state() != State::Rejected || h[n - 2].state != State::PendingApproval {
            return None;
        }
        Some(h[n - 1].reason.trim_start_matches("rejected by ").to_string())
    }

    /// Send a vehicle back to a hub: from rules 4 its home base ([`Self::return_target`]), before
    /// them the nearest; with `parcel`, one it is bringing back undelivered. Returns the hub. A
    /// hold automation waits out holds it where it is (a safety order is never delayed for long:
    /// after hold_retry_max_s it goes as it is).
    pub(super) async fn propose_return(&self, uid: &DUid, now: Time, parcel: Option<&str>) -> Option<String> {
        let b = bridge_uid(uid)?;
        // rules 24: one that came down goes nowhere by an order (`ORDER_VEHICLE_DOWN`): its
        // recovery is the person's, and the dispatcher lets its job go
        if self.rules.at_least(fleetmesh_decide::FAULT_RESPONSE_SINCE)
            && self.world.vehicles().into_iter().find(|c| c.uid == b).is_some_and(|c| c.read(|v| v.damage.is_some_and(|d| d.mobility)))
        {
            if self.rt().jobs.remove(uid).is_some() {
                // rules 28: every `down` record says whether people were near, either way
                let mut data = json!({ "parcel": parcel });
                if self.rules.down_evidence() {
                    let at = self.world.vehicles().into_iter().find(|c| c.uid == b).and_then(|c| c.read(|v| v.damage.and_then(|d| d.at).or(v.pos)));
                    let near = at.and_then(|(lat, lon)| self.people_near(LonLat::new(lon, lat)));
                    data["over_people"] = json!(near.is_some());
                    data["near_people"] = json!(near);
                }
                self.log_delivery("down", Some(uid), parcel, &format!("{uid} came down: no return is proposed; its recovery is the person's"), data);
            }
            return None;
        }
        // not heard: its own lost-link failsafe has it; the return is proposed once it is heard
        if !self.heard(uid) {
            let mut rt = self.rt();
            let j = rt.jobs.entry(uid.clone()).or_insert_with(|| Job::new(parcel.map(str::to_string), Stage::Return, None, now.0));
            j.stage = Stage::Return;
            j.intent = None;
            j.not_before_ms = now.0 + 15_000;
            return None;
        }
        let (pos, ap_home) = self.world.vehicles().into_iter().find(|c| c.uid == b).map(|c| c.read(|v| (v.pos, v.home)))?;
        let pos = LonLat::new(pos?.1, pos?.0);
        // a boat aground cannot sail home: it waits to float (the person is told once); one whose
        // navigation is trusted again only after recover_s waits for that rather than have a
        // person asked about NAV_RECOVERING (while its position is still bad a person judges the
        // return: scenarios.md section 5). Runtime only
        let world = self.snapshot();
        if let Some((depth, draft)) = self.aground_depth(uid, &world) {
            self.keep_aground_issue(uid, depth, draft, now);
            self.wait_for_vehicle(uid, parcel, Stage::Return, "TIDE_AGROUND", "it floats again", now);
            return self.places.nearest_hub(pos).map(|(h, _)| h.id.clone());
        }
        if let Some(why) = self.nav_wait(uid, true) {
            self.wait_for_vehicle(uid, parcel, Stage::Return, "NAV_RECOVERING", &why, now);
            return self.places.nearest_hub(pos).map(|(h, _)| h.id.clone());
        }
        // a wait for the vehicle itself is over: it holds no place in the hub's queue
        if let Some(j) = self.rt().jobs.get_mut(uid)
            && j.waiting_on.iter().any(|c| VEHICLE_WAITS.contains(&c.as_str()))
        {
            j.waiting_since_ms = None;
            j.waiting_on.clear();
        }
        let (hub, home) = self.return_target(uid, pos, ap_home.map(|h| LonLat::new(h.1, h.0))).await?;
        // rules 5: its own stand at its base, else a free pad
        let at = self.stand_at(uid, &hub).map(|p| [p.lon, p.lat]);
        let params = TaskParams { hub: Some(hub.clone()), at, ..TaskParams::default() };
        let here = self.vehicle_hub(uid).filter(|h| *h != hub);
        let recall = parcel.and_then(|p| self.rt().recalled.get(p).cloned());
        let why = match (parcel, &here) {
            (Some(p), _) if let Some((id, by, at)) = &recall => format!("dispatcher: play {id} by {by}, a ground stop at {at}, brings {uid} home: back to {hub} with {p}"),
            (Some(p), _) => format!("dispatcher: {uid} could not deliver {p}: back to {hub} with it"),
            (None, Some(h)) => format!("dispatcher: {uid} is idle at {h}, away from its base: home to {hub}"),
            (None, None) if home => format!("dispatcher: {uid} is done: home to {hub}"),
            (None, None) => format!("dispatcher: {uid} is done: back to {hub}"),
        };
        let req = IntentRequest {
            task: "return_to_hub".into(),
            uids: vec![b],
            params,
            constraints: Default::default(),
            rationale: Some(why),
            group: None,
        };
        let a = self.auto();
        let job = self.rt().jobs.get(uid).filter(|j| j.stage == Stage::Return).cloned();
        let since = job.as_ref().and_then(|j| j.waiting_since_ms);
        let held = self.wait_out_why(&req).await;
        if let Some((codes, why)) = &held
            && for_traffic(codes)
        {
            let since = since.unwrap_or(now.0);
            if job.is_none() {
                self.rt().jobs.insert(uid.clone(), Job::new(parcel.map(str::to_string), Stage::Return, None, now.0));
            }
            self.wait_for_traffic(uid, parcel, Stage::Return, &req, codes, why, since, now).await;
            return Some(hub);
        }
        // rules 5: a routine return never waits for a person: what automation waits out (the hub's
        // sequencing above all) is waited out for as long as it lasts, and a long wait is an issue
        if let Some((codes, why)) = self.sequenced_why(&req, Stage::Return, false).await {
            let since = since.unwrap_or(now.0);
            self.wait_for_fleet(uid, parcel, Stage::Return, &codes, &why, since, now);
            // rules 14: its place in the hub's queue: the stand it waits to fly to
            let to = req.params.at.map(|[lon, lat]| LonLat::new(lon, lat)).or_else(|| self.places.hubs.get(&hub).map(|h| h.at()));
            if let (Some(j), Some(to)) = (self.rt().jobs.get_mut(uid), to) {
                j.wants = vec![to];
            }
            // rules 17: in the air, it holds for its turn (at a holding position, or where it is)
            self.arrival_hold(uid, &hub, Stage::Return, parcel, &codes, &why, now).await;
            return Some(hub);
        }
        if !job.as_ref().is_some_and(|j| j.escalated)
            && let Some((codes, _)) = held
        {
            let since = since.unwrap_or(now.0);
            if (now.0 - since) as f64 / 1000.0 < a.hold_retry_max_s {
                let mut j = job.unwrap_or_else(|| Job::new(parcel.map(str::to_string), Stage::Return, None, now.0));
                j.waiting_since_ms = Some(since);
                j.waiting_on = codes.clone();
                j.intent = None;
                j.not_before_ms = now.0 + (a.hold_retry_s * 1000.0) as i64;
                self.rt().jobs.insert(uid.clone(), j);
                self.say_wait(uid, parcel, format!("{uid} holds before it heads to {hub} ({}): automation tries again", codes.join(", ")), json!({ "codes": codes, "order": "return_to_hub" }));
                return Some(hub);
            }
        }
        // rules 17: a hold for the hub ends as its return goes
        self.end_hold(uid, "its return goes", now);
        let id = self.propose(DISPATCHER, req, "return_to_hub").await;
        self.rt().waits_said.remove(uid);
        self.rt().traffic_waits.remove(uid);
        match id {
            Some(id) => {
                self.rt().jobs.insert(uid.clone(), Job::new(parcel.map(str::to_string), Stage::Return, Some(id), now.0));
            }
            None => {
                // refused: the parcel, if it had one, is off the job's books where it is
                if let Some(p) = parcel {
                    let at_s = self.elapsed(&self.rt(), now);
                    self.parcel_ended(
                        p,
                        TryEnd {
                            stage: "return",
                            ended: "rejected",
                            codes: Vec::new(),
                            detail: format!("{uid}'s return to {hub} with it was refused"),
                            vehicle: Some(uid.to_string()),
                            intent: None,
                            at_s,
                        },
                    );
                    self.parcel_back(p, None, now, "could not be brought back by order");
                }
                self.rt().jobs.remove(uid);
            }
        }
        Some(hub)
    }

    /// Where a vehicle goes back to, and whether that is its home base. From rules 4
    /// ([`fleetmesh_decide::HOME_BASE_SINCE`]) its home base, unless the way there would not go at
    /// once (its dry run is refused, or held for a limit a person judges: the battery, the
    /// weather): then the hub nearest it, as before rules 4.
    async fn return_target(&self, uid: &DUid, pos: LonLat, ap_home: Option<LonLat>) -> Option<(String, bool)> {
        // rules 24: a hub out is closed: the way back is to an open one
        let places = self.places_now();
        let nearest = places.nearest_hub(pos).map(|(h, _)| h.id.clone());
        if !self.rules.at_least(fleetmesh_decide::HOME_BASE_SINCE) {
            return nearest.map(|h| (h, false));
        }
        let Some(home) = self.home_hub(uid, ap_home).filter(|h| places.hubs.get(h).is_some_and(|x| x.open)) else {
            return nearest.map(|h| (h, false));
        };
        if nearest.as_deref() == Some(home.as_str()) {
            return Some((home, true));
        }
        // rules 31: one a recalling stand-down brings in (its carrier suspect) lands at the nearest
        // open hub, not its home farther on
        if self.rules.carrier_evidence()
            && self.plays_in_force().iter().any(|p| p.kind == fleetmesh_decide::plays::PlayKind::StandDown && p.recall && p.uids.contains(uid))
        {
            return nearest.map(|h| (h, false));
        }
        let b = bridge_uid(uid)?;
        let req = IntentRequest {
            task: "return_to_hub".into(),
            uids: vec![b],
            params: TaskParams { hub: Some(home.clone()), at: self.stand_at(uid, &home).map(|p| [p.lon, p.lat]), ..TaskParams::default() },
            constraints: Default::default(),
            rationale: Some(format!("dispatcher: {uid} home to {home}")),
            group: None,
        };
        self.publish_parcels();
        // rules 5: a way home that the hub or another of ours only delays is still the way home (it
        // waits, and goes): not a reason to send it to another base
        if self.sequenced_why(&req, Stage::Return, false).await.is_some() {
            return Some((home, true));
        }
        let goes = match self.agent_dry_run(&AgentId::new(DISPATCHER), &req).await {
            Ok(p) if p.would_reach == State::AutoApproved => true,
            // held only for what automation waits out (traffic near the hub, a stale reading)
            Ok(p) if p.would_reach == State::PendingApproval => p
                .checks
                .iter()
                .filter(|c| matches!(c.outcome, fleetmesh_decide::Outcome::Hold | fleetmesh_decide::Outcome::Unverified))
                .all(|c| !c.codes.is_empty() && c.codes.iter().all(|x| WAIT_OUT.contains(&x.as_str()))),
            _ => false,
        };
        if goes {
            return Some((home, true));
        }
        let back = nearest?;
        self.log_delivery(
            "home",
            Some(uid),
            None,
            &format!("{uid} cannot go home to {home} at once (its checks would not let it): back to {back} instead"),
            json!({ "home": home, "hub": back }),
        );
        Some((back, false))
    }

    /// Rules 4: a vehicle idle at a hub other than its home base, with no parcel waiting at that
    /// hub, for [`REBASE_AFTER_S`], is sent home (a `return_to_hub` the dispatcher proposes, routed
    /// by policy like any return). Returns `busy` with the ones sent.
    async fn send_visitors_home(
        &self,
        world: &fleetmesh_decide::WorldSnapshot,
        mut busy: BTreeSet<DUid>,
        open: &[OpenParcel],
        below: f64,
        now: Time,
    ) -> BTreeSet<DUid> {
        if !self.rules.at_least(fleetmesh_decide::HOME_BASE_SINCE) {
            return busy;
        }
        let waiting: BTreeSet<&str> = open.iter().map(|p| p.hub.as_str()).collect();
        let places = self.places_now();
        let visiting: BTreeSet<DUid> = self
            .free_vehicles(world, &busy, below)
            .into_iter()
            .filter(|v| {
                v.home.as_ref().is_some_and(|h| *h != v.hub && places.hubs.get(h).is_some_and(|x| x.open)) && !waiting.contains(v.hub.as_str())
            })
            .map(|v| v.uid)
            .collect();
        let due: Vec<DUid> = {
            let mut rt = self.rt();
            rt.visiting_since.retain(|u, _| visiting.contains(u));
            let mut due = Vec::new();
            for u in &visiting {
                let since = *rt.visiting_since.entry(u.clone()).or_insert(now.0);
                if now.0 - since >= REBASE_AFTER_S * 1000 {
                    due.push(u.clone());
                }
            }
            due
        };
        for u in due.into_iter().take(REBASE_PER_TICK) {
            // tried again after another wait, whatever comes of it
            self.rt().visiting_since.insert(u.clone(), now.0);
            let Some(b) = bridge_uid(&u) else { continue };
            let Some((pos, ap_home)) = self.world.vehicles().into_iter().find(|c| c.uid == b).map(|c| c.read(|v| (v.pos, v.home))) else { continue };
            let Some(pos) = pos.map(|p| LonLat::new(p.1, p.0)) else { continue };
            // only when it can go home now (else it stays where it is, ready, and is tried again)
            if !matches!(self.return_target(&u, pos, ap_home.map(|h| LonLat::new(h.1, h.0))).await, Some((_, true))) {
                continue;
            }
            if self.propose_return(&u, now, None).await.is_some() {
                busy.insert(u);
            }
        }
        busy
    }

    /// The dispatcher's work on each vehicle and what automation waits out for it, for the fleet
    /// view ([`super::fleet`]).
    pub(super) fn fleet_work(&self, now: Time) -> (BTreeMap<DUid, super::fleet::Work>, BTreeMap<DUid, String>) {
        let (jobs, parcels, mut holds) = {
            let rt = self.rt();
            let jobs: Vec<(DUid, Job)> = rt.jobs.iter().map(|(u, j)| (u.clone(), j.clone())).collect();
            let parcels: BTreeMap<String, (String, String)> = rt.parcels.iter().map(|(id, p)| (id.clone(), (p.spec.from.clone(), p.spec.to.clone()))).collect();
            let mut holds: BTreeMap<DUid, String> = BTreeMap::new();
            // rules 3: kept clear of other traffic, on the ground or under way
            for (u, w) in &rt.traffic_waits {
                if w.until_ms.is_none_or(|t| now.0 < t) {
                    holds.insert(u.clone(), w.did.clone());
                }
            }
            // a vehicle waiting a moment before it loads (a hold automation waits out)
            for (u, until) in &rt.cooldown {
                if now.0 < *until
                    && let Some(said) = rt.waits_said.get(u)
                {
                    holds.entry(u.clone()).or_insert_with(|| said.clone());
                }
            }
            (jobs, parcels, holds)
        };
        let mut work = BTreeMap::new();
        for (u, j) in jobs {
            let stage = match j.stage {
                Stage::Pickup => super::fleet::Stage::Pickup,
                Stage::Deliver => super::fleet::Stage::Deliver,
                Stage::Return => super::fleet::Stage::Return,
                Stage::Swap => super::fleet::Stage::Swap,
            };
            let (running, hub) = match j.intent {
                Some(id) => {
                    let core = self.lock();
                    core.engine.intent(id).map_or((false, None), |i| {
                        let hub = match &i.spec().task {
                            fleetmesh_decide::Task::ReturnToHub { hub: Some(h), .. } => h.id.clone(),
                            fleetmesh_decide::Task::SwapBattery { hub, .. } => Some(hub.clone()),
                            _ => None,
                        };
                        (i.state() == State::Dispatched, hub)
                    })
                }
                None => (false, None),
            };
            let route = j.parcel.as_ref().and_then(|p| parcels.get(p)).cloned();
            let to = match stage {
                super::fleet::Stage::Deliver => route.as_ref().map(|r| r.1.clone()),
                super::fleet::Stage::Pickup => route.as_ref().map(|r| r.0.clone()),
                _ => hub,
            };
            let zone_at = (stage == super::fleet::Stage::Deliver)
                .then(|| to.as_ref().and_then(|z| self.places.drop_zones.get(z)).map(|z| z.at()))
                .flatten();
            if j.waiting_since_ms.is_some() && !j.escalated {
                let look = !j.waiting_on.is_empty() && j.waiting_on.iter().all(|c| LOOK_CODES.contains(&c.as_str()));
                let what = match (look, &to) {
                    (true, Some(z)) => format!("waits for {z} to look clear"),
                    _ if for_traffic(&j.waiting_on) => "keeps clear of other traffic".to_string(),
                    _ if j.waiting_on.is_empty() => "waits a moment and tries again".to_string(),
                    _ => format!("waits out {}", j.waiting_on.join(", ")),
                };
                holds.entry(u.clone()).or_insert(what);
            }
            work.insert(u, super::fleet::Work { stage, running, parcel: j.parcel.clone(), to, zone_at });
        }
        (work, holds)
    }

    /// A vehicle at a hub with its battery under `below` gets a swap, if the hub has a pack (a
    /// hub with none: the vehicle waits there for one to charge, with no one asked).
    async fn propose_swaps(&self, world: &fleetmesh_decide::WorldSnapshot, busy: &BTreeSet<DUid>, below: f64, now: Time) {
        // bd fleetmesh-7ad: and one that wants a fresh pack for a delivery, whatever its battery
        let want = self.rt().want_pack.clone();
        // rules 24: no swap at a hub that is out (its packs cannot be handed over in the dark)
        let places = self.places_now();
        let low: Vec<(DUid, String)> = world
            .vehicles
            .iter()
            .filter(|(u, _)| !busy.contains(*u))
            // rules 34: one that charges on its pad is never swapped
            .filter(|(_, v)| !self.pad_charged(v))
            .filter_map(|(u, v)| {
                let (pos, batt) = (v.position.as_ref()?.value, v.battery_pct.as_ref()?);
                let (hub, d) = places.nearest_hub(pos)?;
                ((batt.value < below || want.contains(u)) && d <= hub.radius_m * 1.5 + 30.0).then(|| (u.clone(), hub.id.clone()))
            })
            .collect();
        for (uid, hub) in low {
            let Some(b) = bridge_uid(&uid) else { continue };
            let packs = self.feed().hub_packs.get(&hub).copied().unwrap_or_else(|| self.places.hubs.get(&hub).map_or(0, |h| h.packs));
            if packs == 0 {
                // rules 28: the hub charges its own pack where it stands rather than leave it
                // powered on idle until a charged pack comes back (it drained flat waiting)
                if self.rules.silent_signals() && !self.hubs_closed().contains(&hub) && !self.rt().controls.power_out.contains(&hub) {
                    self.charge_in_place(&uid, &hub, now);
                    continue;
                }
                self.say_wait(&uid, None, format!("{uid} waits at {hub} for a charged pack (none in stock): automation swaps it when one is ready"), json!({ "hub": hub, "order": "swap_battery" }));
                continue;
            }
            let params = TaskParams { hub: Some(hub.clone()), ..TaskParams::default() };
            let req = IntentRequest {
                task: "swap_battery".into(),
                uids: vec![b],
                params,
                constraints: Default::default(),
                rationale: Some(if want.contains(&uid) {
                    format!("dispatcher: {uid}'s battery does not cover the delivery waiting for it at {hub}: a fresh pack")
                } else {
                    format!("dispatcher: {uid} is under {below:.0}% at {hub}: swap its battery")
                }),
                group: None,
            };
            let id = self.propose(DISPATCHER, req, "swap_battery").await;
            self.rt().waits_said.remove(&uid);
            self.rt().want_pack.remove(&uid);
            if let Some(id) = id {
                self.rt().jobs.insert(uid.clone(), Job::new(None, Stage::Swap, Some(id), now.0));
            }
        }
    }

    /// Rules 34: whether this vehicle's platform charges on its pad (`pad_charge_s`).
    pub(super) fn pad_charged(&self, v: &fleetmesh_decide::VehicleFacts) -> bool {
        self.rules.nest_aircraft() && v.platform.as_ref().and_then(|p| p.nest.as_ref()).and_then(|n| n.pad_charge_s).is_some()
    }

    /// Rules 34: each aircraft of a pad-charged platform standing at a base that has power is told
    /// its charger is on (MAV_CMD_USER_2, param1 the seconds a flat pack takes: its platform's
    /// `pad_charge_s`); the vehicle charges while it is disarmed on the ground and stops when it is
    /// full or leaves. Said in the log once a stay, with what it holds.
    fn pad_charging(&self, world: &fleetmesh_decide::WorldSnapshot) {
        if !self.rules.nest_aircraft() {
            return;
        }
        let dark: BTreeSet<String> = {
            let rt = self.rt();
            rt.hubs_out.keys().cloned().chain(rt.controls.power_out.iter().cloned()).collect()
        };
        for (uid, v) in &world.vehicles {
            let Some(full_s) = v.platform.as_ref().and_then(|p| p.nest.as_ref()).and_then(|n| n.pad_charge_s) else { continue };
            let Some(cell) = bridge_uid(uid).and_then(|b| self.world.vehicles().into_iter().find(|c| c.uid == b)) else { continue };
            // on the ground at a base with power, and not one that came down there
            let hub = self.on_ground_at_hub(uid).filter(|h| !dark.contains(h) && cell.read(|v| v.damage.is_none()));
            let Some(hub) = hub else {
                // off its pad, or the base's power went while it stood there: the charger is off
                if self.rt().controls.on_pad.remove(uid) && self.on_ground_at_hub(uid).is_some() {
                    cell.send(&crate::mav::command_long(cell.sysid, crate::mav::apm::MavCmd::MAV_CMD_USER_2, 0, [0.0; 7]));
                }
                continue;
            };
            cell.send(&crate::mav::command_long(cell.sysid, crate::mav::apm::MavCmd::MAV_CMD_USER_2, 0, [full_s as f32, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]));
            let battery = v.battery_pct.as_ref().map_or(100.0, |b| b.value);
            if self.rt().controls.on_pad.insert(uid.clone()) && battery < 95.0 {
                self.log_delivery(
                    "hub",
                    Some(uid),
                    None,
                    &format!("{} is on its pad at {} at {battery:.0}%: charging, full in about {:.0} min", self.callsign_of(uid), self.hub_name(&hub), full_s * (1.0 - battery / 100.0) / 60.0),
                    json!({ "hub": hub, "pad_charge": true, "battery_pct": battery.round(), "full_in_s": (full_s * (1.0 - battery / 100.0)).round() }),
                );
            }
        }
    }

    /// Rules 36: an aircraft whose winch said its line is gone (pulled off with the order as it
    /// lowered it, or abandoned by a jammed winch) is said to the person once and given no order
    /// (`free_vehicles`); once it has stood on the ground at a base for its platform's
    /// `tether_refit_s` a crew has fitted a new line: the bridge tells it so (MAV_CMD_DO_WINCH,
    /// WINCH_LOAD_LINE), and it works again when it says the line is loaded.
    fn line_refit(&self, world: &fleetmesh_decide::WorldSnapshot) {
        if !self.rules.tether() {
            return;
        }
        for (uid, v) in &world.vehicles {
            let Some(refit_s) = v.platform.as_ref().and_then(|p| p.nest.as_ref()).filter(|n| n.tether_m.is_some()).map(|n| n.tether_refit_s.unwrap_or(0.0)) else { continue };
            let Some(cell) = bridge_uid(uid).and_then(|b| self.world.vehicles().into_iter().find(|c| c.uid == b)) else { continue };
            let name = self.callsign_of(uid);
            let Some(said) = cell.read(|v| v.line_lost.clone()) else {
                let (told, since) = {
                    let mut rt = self.rt();
                    (rt.controls.line_said.remove(uid), rt.controls.line_since.remove(uid))
                };
                if told && since.is_some() {
                    self.log_delivery("hub", Some(uid), None, &format!("{name} has a new line: it takes orders again"), json!({ "line": "fitted" }));
                }
                continue;
            };
            if self.rt().controls.line_said.insert(uid.clone()) {
                let pulled = said.to_ascii_lowercase().contains("pulled");
                let (problem, recommend) = if pulled {
                    (
                        format!("{name}'s line was pulled as it lowered an order: it let the line go, with the order on it"),
                        "nothing is needed for safety. The order is on the ground with the line: check with the customer that it arrived whole, and have the line collected".to_string(),
                    )
                } else {
                    (
                        format!("{name}'s winch jammed after a delivery and it let its line go"),
                        "nothing is needed for safety. The order was delivered; the line lies at the drop point: have it collected".to_string(),
                    )
                };
                self.log_delivery("vehicle", Some(uid), None, &format!("{problem} ({said})"), json!({ "line": "lost", "pulled": pulled }));
                self.raise(
                    format!("line_lost:{uid}"),
                    Issue {
                        kind: "line_lost",
                        uid: Some(uid.clone()),
                        problem,
                        did: format!("it comes home and is given no order until a crew has fitted a new line (about {:.0} min once it is on its pad)", refit_s / 60.0),
                        recommend,
                        at_wall_s: crate::clock::wall(),
                        until_ms: Some(world.t.0 + (self.auto().issue_show_s * 1000.0) as i64),
                        intent: None,
                        track_ids: Vec::new(),
                    },
                );
            }
            if self.on_ground_at_hub(uid).is_none() {
                self.rt().controls.line_since.remove(uid);
                continue;
            }
            let since = *self.rt().controls.line_since.entry(uid.clone()).or_insert(world.t.0);
            if (world.t.0 - since) as f64 >= refit_s * 1000.0 {
                cell.send(&crate::mav::command_long(cell.sysid, crate::mav::apm::MavCmd::MAV_CMD_DO_WINCH, 0, [1.0, 7.0, 0.0, 0.0, 0.0, 0.0, 0.0]));
            }
        }
    }

    /// Packs: a swap that went out took one from its hub, which charges the spent one again.
    fn recharge(&self, now: Time) {
        let started: Vec<(IntentId, String, DUid)> = {
            let core = self.lock();
            core.engine
                .intents()
                .filter(|i| i.state() == State::Dispatched || i.state() == State::Done)
                .filter_map(|i| match &i.spec().task {
                    fleetmesh_decide::Task::SwapBattery { hub, .. } => Some((i.id(), hub.clone(), i.spec().uids.first()?.clone())),
                    _ => None,
                })
                .collect()
        };
        let mut notes = Vec::new();
        {
            let mut rt = self.rt();
            let charge_s = self.rules.delivery_rules().hub.charge_s;
            for (id, hub, uid) in started {
                if rt.swaps_taken.insert(id) {
                    let mut feed = self.feed();
                    let n = feed.hub_packs.entry(hub.clone()).or_insert_with(|| self.places.hubs.get(&hub).map_or(0, |h| h.packs));
                    *n = n.saturating_sub(1);
                    notes.push((hub.clone(), uid, *n));
                    drop(feed);
                    rt.charging.push((now.0 + i64::from(charge_s) * 1000, hub));
                }
            }
            // a hub without power charges nothing: its packs come back when the power does
            let out: BTreeSet<String> = rt.hubs_out.keys().cloned().collect();
            let (ready, wait): (Vec<_>, Vec<_>) = rt.charging.drain(..).partition(|(t, h)| *t <= now.0 && !out.contains(h));
            rt.charging = wait;
            for (_, hub) in ready {
                let mut feed = self.feed();
                let n = feed.hub_packs.entry(hub.clone()).or_insert_with(|| self.places.hubs.get(&hub).map_or(0, |h| h.packs));
                *n += 1;
                notes.push((hub, DUid::new("-"), *n));
            }
        }
        for (hub, uid, n) in notes {
            self.log_delivery("hub", if uid.as_str() == "-" { None } else { Some(&uid) }, None, &format!("hub {hub} has {n} charged pack(s)"), json!({ "hub": hub, "packs": n }));
        }
    }

    // ---- the navigation monitor -------------------------------------------------------------

    /// Every vehicle's navigation trust, each second (the hysteresis the rules read is kept here),
    /// and a safe order proposed for a vehicle with a running order that falls to untrusted.
    async fn watch_navigation(&self, now: Time) {
        let world = self.snapshot();
        let d = self.rules.delivery_rules();
        let Some(di) = world.delivery.as_ref() else { return };
        // rules 19: each vessel's position against its own dead reckoning and echo sounder
        let cross_on = self.rules.at_least(fleetmesh_decide::VESSEL_WATCH_SINCE);
        let cross = if cross_on { self.watch_vessels(&world, now) } else { BTreeMap::new() };
        let mut suspect: Vec<(DUid, Vec<(&'static str, String)>)> = Vec::new();
        let mut falls: Vec<Fall> = Vec::new();
        {
            let mut rt = self.rt();
            for (uid, v) in &world.vehicles {
                // the conditions as they are now, without the hysteresis the rules add to them
                let mut bare = di.nav.get(uid).cloned();
                if let Some(n) = bare.as_mut() {
                    n.prev_state = None;
                    n.good_for_s = None;
                    if let Some(c) = cross.get(uid) {
                        c.fill(n);
                    }
                }
                let (raw, causes) = fleetmesh_decide::delivery_rules::nav_state(v, bare.as_ref(), &world, &d, cross_on);
                // suspect: its own sensors contradict a position whose fix looks healthy (a vessel
                // with no fix, or reckoning on its own, is already untrusted for that, not spoofed)
                let crossed = causes.iter().any(|(c, _)| super::vessel_watch::CROSS_CODES.contains(c));
                let fixless = causes.iter().any(|(c, _)| super::vessel_watch::FIXLESS_CODES.contains(c));
                if crossed && !fixless {
                    suspect.push((uid.clone(), causes.clone()));
                }
                let seen = rt.nav.entry(uid.clone()).or_insert(NavSeen { state: NavTrust::Unknown, good_since_ms: None });
                if raw >= seen.state || seen.state == NavTrust::Unknown {
                    // a worse (or the same) state at once; the first reading as it is
                    if raw != seen.state && matches!(raw, NavTrust::Degraded | NavTrust::Untrusted) {
                        falls.push((uid.clone(), raw, causes));
                    }
                    *seen = NavSeen { state: raw, good_since_ms: None };
                } else {
                    // a better one only after the conditions hold for recover_s
                    let since = *seen.good_since_ms.get_or_insert(now.0);
                    if now.0 - since >= (d.nav.recover_s * 1000.0) as i64 {
                        *seen = NavSeen { state: raw, good_since_ms: None };
                    }
                }
            }
        }
        // rules 19: a vessel its own sensors contradict is stopped and the person told
        if cross_on {
            self.watch_suspects(&suspect, now).await;
        }
        for (uid, state, causes) in falls {
            let why: Vec<String> = causes.iter().map(|(c, t)| format!("{c}: {t}")).collect();
            if state == NavTrust::Untrusted {
                // a new fall: what was done for an earlier one is not this one's
                self.rt().nav_proposed.remove(&uid);
            }
            self.log_delivery(
                "nav",
                Some(&uid),
                None,
                &format!("{uid} navigation is {}: {}", state.as_str(), why.join("; ")),
                json!({ "state": state.as_str(), "causes": causes.iter().map(|(c, _)| *c).collect::<Vec<_>>() }),
            );
            if state != NavTrust::Untrusted {
                continue;
            }
            // rules 19: a position its own sensors contradict is stopped above, with its own alert
            if causes.iter().any(|(c, _)| super::vessel_watch::CROSS_CODES.contains(c)) {
                continue;
            }
            // only a vehicle with an order running (or about to) needs a safe one
            let running = {
                let core = self.lock();
                core.engine.intents().any(|i| {
                    matches!(i.state(), State::Dispatched | State::Queued | State::Approved | State::AutoApproved | State::PendingApproval)
                        && i.spec().uids.contains(&uid)
                        && matches!(i.spec().kind(), fleetmesh_decide::TaskKind::Pickup | fleetmesh_decide::TaskKind::Deliver | fleetmesh_decide::TaskKind::ReturnToHub | fleetmesh_decide::TaskKind::Reroute)
                })
            };
            if !running {
                continue;
            }
            let Some(b) = bridge_uid(&uid) else { continue };
            let air_copter = matches!(world.vehicles.get(&uid).and_then(|v| v.autopilot.as_ref()).map(|a| a.value), Some(AutopilotKind::Copter));
            let (task, what) = if air_copter { ("land_now", "put down") } else { ("hold", "held where it is") };
            let req = IntentRequest {
                task: task.into(),
                uids: vec![b],
                params: TaskParams::default(),
                constraints: Default::default(),
                rationale: Some(format!("nav-monitor: {uid}'s position fix is untrusted ({}) while an order runs: {what}", why.join("; "))),
                group: None,
            };
            if let Some(id) = self.propose(NAV_MONITOR, req, task).await {
                let action = NavAction { intent: id, task, at_wall_s: crate::clock::wall(), why: why.join("; ") };
                self.rt().nav_proposed.insert(uid, action);
            }
        }
        // what the rules read of each vehicle's trust (the hysteresis)
        let seen: BTreeMap<DUid, NavSeen> = self.rt().nav.clone();
        {
            let mut feed = self.feed();
            feed.nav_hysteresis = seen
                .iter()
                .map(|(u, s)| (u.clone(), (s.state, s.good_since_ms.map_or(0.0, |t| (now.0 - t) as f64 / 1000.0))))
                .collect();
        }
        // a boat its EKF failsafe left drifting in HOLD once its fix is back: back on station,
        // whatever it was doing (one with a job gets its order once its navigation is trusted)
        for uid in seen.keys() {
            if self.drifting_in_hold(uid) {
                self.station_keep(uid, now).await;
            }
        }
        // a boat aground: offered nothing, sent nothing, the person told once while it lasts
        for uid in world.vehicles.keys() {
            if let Some((depth, draft)) = self.aground_depth(uid, &world) {
                self.keep_aground_issue(uid, depth, draft, now);
            }
        }
    }

    /// Put a boat its EKF failsafe left drifting in HOLD ([`Self::drifting_in_hold`]) back on
    /// station: a `hold`, which for a boat is LOITER (it keeps within LOIT_RADIUS of where it is,
    /// as the stand-in and ArduRover do), proposed by the navigation monitor at most every 30 s.
    /// Its lost-link failsafe acts again (it does not in HOLD), and a delivery's check reads its
    /// failsafe as policy wants it (in HOLD it read `Continue`: `LINK_FAILSAFE_MISMATCH`). Runtime
    /// only: the hold is decided as any hold.
    async fn station_keep(&self, uid: &DUid, now: Time) {
        {
            let mut rt = self.rt();
            if rt.station_asked.get(uid).is_some_and(|t| now.0 - t < 30_000) {
                return;
            }
            rt.station_asked.insert(uid.clone(), now.0);
        }
        let Some(b) = bridge_uid(uid) else { return };
        let req = IntentRequest {
            task: "hold".into(),
            uids: vec![b],
            params: TaskParams::default(),
            constraints: Default::default(),
            rationale: Some(format!(
                "nav-monitor: {uid}'s fix is good again, but its EKF failsafe left it in HOLD with its motors stopped, drifting with the current: back on station where it is"
            )),
            group: None,
        };
        if let Some(id) = self.propose(NAV_MONITOR, req, "hold").await {
            self.log_delivery(
                "nav",
                Some(uid),
                None,
                &format!("{uid}'s fix is back and its EKF failsafe left it in HOLD, drifting: it is put back on station (i{})", id.0),
                json!({ "state": "station", "hold": id.0 }),
            );
        }
    }

    /// Rules 19, each second: every vessel's dead reckoning from its own compass, log and the
    /// modelled current against its reported track, and its echo sounder against the chart where
    /// it reports itself ([`super::vessel_watch`]). The facts go to the feed every decision reads
    /// (`NavFacts::dr_offset_m` and the rest) and are returned for the monitor's own reading now.
    /// Only an armed vessel with a 3D fix, a fresh log and heading and a current known where it is
    /// is reckoned; anything else starts its reckoning again.
    fn watch_vessels(&self, world: &fleetmesh_decide::WorldSnapshot, now: Time) -> BTreeMap<DUid, super::vessel_watch::Cross> {
        use super::vessel_watch::{CHART_NEAR_M, Cross, DEPTH_APART_S, Reading, SENSOR_MAX_AGE_S, chart_depth, nearest};
        let d = self.rules.delivery_rules();
        let k = d.nav.cross_check_knobs();
        let weather: Vec<WxFact> = self
            .feed()
            .weather
            .iter()
            .filter(|w| world.t.ms_since(w.t) as f64 / 1000.0 <= d.weather.max_age_s)
            .cloned()
            .collect();
        let near = fleetmesh_decide::rules::FLOOD_NEAR_M;
        let wall = crate::clock::wall();
        let fresh = |x: Option<(f64, f64)>| x.filter(|(_, t)| wall - t <= SENSOR_MAX_AGE_S).map(|(v, _)| v);
        let cells = self.world.vehicles();
        let mut out = BTreeMap::new();
        for (uid, v) in &world.vehicles {
            let Some(p) = v.platform.as_ref().filter(|p| p.domain == fleetmesh_decide::Domain::Surface) else { continue };
            let Some(b) = bridge_uid(uid) else { continue };
            let Some(cell) = cells.iter().find(|c| c.uid == b) else { continue };
            let (armed, heading, stw, sounding) = cell.read(|x| (x.armed, x.yaw.or(x.heading), fresh(x.stw_mps), fresh(x.sounding_m)));
            let pos = v.position.as_ref().map(|f| f.value);
            let sample = pos.and_then(|at| nearest(weather.iter(), at, near));
            // once its track has parted from the dead reckoning, the water is read where the dead
            // reckoning puts it (the reported position may be false)
            let reckoned = self.rt().vessel_dr.get(uid).and_then(|dr| dr.reckoned());
            let water = reckoned.and_then(|at| nearest(weather.iter(), at, near)).or(sample);
            let fix = v.gps_fix.as_ref().is_some_and(|f| f.value >= 3)
                && !matches!(v.nav_source.as_ref().map(|s| s.value), Some(fleetmesh_decide::world::NavSource::DeadReckoning | fleetmesh_decide::world::NavSource::None));
            // aground by its own sounder: the water does not carry it
            let aground = sounding.is_some_and(|s| s < d.weather.keel_hard_m);
            let current = water.and_then(|w| Some([w.current_e_mps?, w.current_n_mps?])).map(|c| if aground { [0.0, 0.0] } else { c });
            let apart = {
                let mut rt = self.rt();
                let dr = rt.vessel_dr.entry(uid.clone()).or_default();
                match (armed && fix, pos, heading, stw, current) {
                    (true, Some(at), Some(heading_deg), Some(stw_mps), Some(current_en)) => {
                        dr.step(Reading { t_s: now.0 as f64 / 1000.0, at, heading_deg, stw_mps, current_en }, &k)
                    }
                    _ => dr.coast(now.0 as f64 / 1000.0, pos, &k),
                }
            };
            let sounded = sounding.filter(|_| armed).map(|s| s + p.draft_m.unwrap_or(0.0));
            // the chart where it reports itself: a sample close enough that the bottom's slope
            // between does not matter (one from the last few seconds at its own position)
            let chart = sounded.and(pos.and_then(|at| nearest(weather.iter(), at, CHART_NEAR_M))).and_then(chart_depth);
            // the two apart for a moment (a steep bottom between the sample and a vessel at speed)
            // are not reported: only once they have stayed apart DEPTH_APART_S
            let (sounded, chart) = {
                let apart_now = matches!((sounded, chart), (Some(s), Some(c)) if (s - c).abs() > k.depth_tolerance_m(c));
                let mut rt = self.rt();
                if apart_now {
                    let since = *rt.depth_apart_since.entry(uid.clone()).or_insert(now.0);
                    if ((now.0 - since) as f64) / 1000.0 < DEPTH_APART_S { (None, None) } else { (sounded, chart) }
                } else {
                    rt.depth_apart_since.remove(uid);
                    (sounded, chart)
                }
            };
            out.insert(uid.clone(), Cross { apart, sounded_depth_m: sounded.filter(|_| chart.is_some()), chart_depth_m: chart });
        }
        self.feed().nav_cross = out.clone();
        out
    }

    /// Rules 19: a vessel whose reported position its own dead reckoning or echo sounder
    /// contradicts (a spoofed receiver keeps a healthy fix) is stopped where it is, motors off
    /// (a hold that keeps station would steer by the suspect position, so the hold is executed as
    /// HOLD, [`crate::vehicle::Vehicle::position_suspect`]), and the person is told with the
    /// evidence (`spoof_suspected`, high: the officer may only pass it on), for as long as its
    /// navigation stays untrusted. Automation sends it nothing of its own meanwhile (its position
    /// is untrusted). Runtime only: the stop is decided as any hold.
    async fn watch_suspects(&self, suspect: &[(DUid, Vec<(&'static str, String)>)], now: Time) {
        let cells = self.world.vehicles();
        let mark = |uid: &DUid, on: bool| {
            if let Some(b) = bridge_uid(uid)
                && let Some(c) = cells.iter().find(|c| c.uid == b)
            {
                c.write(|v| v.position_suspect = on);
            }
        };
        // a vessel whose navigation is trusted again (or degraded): no longer suspect
        let over: Vec<DUid> = {
            let rt = self.rt();
            rt.suspect_stops
                .keys()
                .filter(|u| !suspect.iter().any(|(s, _)| s == *u))
                .filter(|u| rt.nav.get(*u).is_some_and(|n| matches!(n.state, NavTrust::Trusted | NavTrust::Degraded)))
                .cloned()
                .collect()
        };
        for uid in over {
            self.rt().suspect_stops.remove(&uid);
            mark(&uid, false);
            self.log_delivery("nav", Some(&uid), None, &format!("{uid}'s position agrees with its own sensors again"), json!({ "state": "cross_check_clear" }));
        }
        for (uid, causes) in suspect {
            mark(uid, true);
            let evidence: Vec<String> =
                causes.iter().filter(|(c, _)| super::vessel_watch::CROSS_CODES.contains(c)).map(|(c, t)| format!("{c}: {t}")).collect();
            let first = !self.rt().suspect_stops.contains_key(uid);
            if first {
                self.rt().suspect_stops.insert(uid.clone(), (None, now.0));
                self.log_delivery(
                    "nav",
                    Some(uid),
                    None,
                    &format!("{uid}'s reported position is suspect: {}", evidence.join("; ")),
                    json!({ "state": "suspect", "causes": causes.iter().map(|(c, _)| *c).collect::<Vec<_>>() }),
                );
            }
            // stopped once: an armed vessel that steers by its position (under way, or keeping
            // station), again if it is moving on the position some other way
            let Some(b) = bridge_uid(uid) else { continue };
            let steering = cells
                .iter()
                .find(|c| c.uid == b)
                .is_some_and(|c| c.read(|v| v.armed && !matches!(v.mode.as_deref(), Some("HOLD" | "MANUAL" | "ACRO" | "STEERING"))));
            let asked = self.rt().suspect_stops.get(uid).copied();
            let due = steering && asked.is_some_and(|(id, at)| id.is_none() || now.0 - at >= 30_000);
            if due {
                let req = IntentRequest {
                    task: "hold".into(),
                    uids: vec![b],
                    params: TaskParams::default(),
                    constraints: Default::default(),
                    rationale: Some(format!(
                        "nav-monitor: {uid}'s reported position is suspect ({}): stopped where it is, motors off, as keeping station would steer by that position",
                        evidence.join("; ")
                    )),
                    group: None,
                };
                if let Some(id) = self.propose(NAV_MONITOR, req, "hold").await {
                    self.rt().suspect_stops.insert(uid.clone(), (Some(id), now.0));
                }
            }
            let stop = self.rt().suspect_stops.get(uid).and_then(|(id, _)| *id);
            let parcel = self.rt().jobs.get(uid).and_then(|j| j.parcel.clone());
            let a = self.auto();
            self.keep_issue(
                format!("spoof_suspected:{uid}"),
                Issue {
                    kind: "spoof_suspected",
                    uid: Some(uid.clone()),
                    problem: format!(
                        "{uid}'s reported position is suspect, though its fix looks healthy (satellites, accuracy), as a spoofed receiver's does: {}",
                        evidence.join("; ")
                    ),
                    did: format!(
                        "{}; automation sends it no order while its position is untrusted{}",
                        match stop {
                            Some(id) => format!("the navigation monitor stopped it where it is, motors off, drifting with the current (i{}), as keeping station would steer by that position", id.0),
                            None => "it is not steering by its position (stopped, or under manual control)".to_string(),
                        },
                        parcel.map_or(String::new(), |p| format!("; {p} stays aboard"))
                    ),
                    recommend: "confirm where it really is by other means (its camera or radar, someone nearby) and keep it stopped; its position is trusted again once its GNSS agrees with its own dead reckoning and sounder (a spoof ending snaps it back). If it is drifting toward danger, have it recovered".into(),
                    at_wall_s: crate::clock::wall(),
                    until_ms: None,
                    intent: stop,
                    track_ids: Vec::new(),
                },
                (a.hold_retry_s * 2.0 * 1000.0) as i64,
                now,
            );
        }
    }

    // ---- other traffic (rules 3) -------------------------------------------------------------

    /// An issue that lasts while its cause does: raised (and logged) the first time, kept quietly
    /// after, shown until `tail_ms` after the last time it was kept.
    pub(super) fn keep_issue(&self, id: String, mut issue: Issue, tail_ms: i64, now: Time) {
        issue.until_ms = Some(now.0 + tail_ms);
        let first = self.rt().issues.get(&id).map(|i| i.at_wall_s);
        match first {
            Some(at) => {
                issue.at_wall_s = at;
                self.rt().issues.insert(id, issue);
            }
            None => self.raise(id, issue),
        }
    }

    /// Rules 3: one of the dispatcher's orders held for other traffic. The vehicle stays where it
    /// is (on the ground at its hub, or held under way) and the order is tried again every
    /// `hold_retry_s`; a delivery that has waited `traffic_replan_after_s` for a conflict is offered
    /// a route round it once (it goes when the rules pass it); a conflict that outlasts
    /// `hold_retry_max_s` is the person's to hear of (`traffic_conflict`), and the order is never
    /// sent to the inbox for it.
    #[allow(clippy::too_many_arguments)]
    async fn wait_for_traffic(&self, uid: &DUid, parcel: Option<&str>, stage: Stage, req: &IntentRequest, codes: &[String], why: &str, since: i64, now: Time) {
        let a = self.auto();
        let waited_s = (now.0 - since) as f64 / 1000.0;
        let hub = self.vehicle_hub(uid);
        let under_way = hub.is_none();
        let conflict = codes.iter().any(|c| c != "SEP_PICTURE_DEGRADED" && TRAFFIC_CODES.contains(&c.as_str()));
        let mut did = match &hub {
            Some(h) => format!("{uid} waits on the ground at {h}"),
            None => format!("{uid} holds where it is"),
        };
        // a route round it, once in a wait (a delivery: a return names only its hub)
        let replanned = self.rt().jobs.get(uid).is_some_and(|j| j.replanned);
        if stage == Stage::Deliver && conflict && waited_s >= a.traffic_replan_after_s && !replanned {
            if let Some(j) = self.rt().jobs.get_mut(uid) {
                j.replanned = true;
            }
            let dest = req.params.drop_zone.as_ref().and_then(|z| self.places.drop_zones.get(z)).map(|z| z.at());
            if let Some(dest) = dest
                && let Some(wps) = self.traffic_detour(uid, dest)
            {
                let mut alt = req.clone();
                alt.params.route = Some(wps.iter().map(|p| [p.lon, p.lat]).collect());
                if self.goes_auto(&alt).await {
                    if let Some(j) = self.rt().jobs.get_mut(uid) {
                        j.via = wps.clone();
                        j.intent = None;
                        j.not_before_ms = now.0;
                    }
                    self.log_delivery(
                        "traffic",
                        Some(uid),
                        parcel,
                        &format!("{uid} waited {waited_s:.0} s for other traffic ({}): it goes by a route round it, by {}", codes.join(", "), wps.iter().map(|p| format!("{:.5},{:.5}", p.lat, p.lon)).collect::<Vec<_>>().join(" ")),
                        json!({ "response": "replan", "codes": codes, "via": wps.iter().map(|p| [p.lon, p.lat]).collect::<Vec<_>>(), "waited_s": waited_s }),
                    );
                    return;
                }
            }
            did.push_str("; no route round it that the rules pass was found");
        }
        {
            let mut rt = self.rt();
            if let Some(j) = rt.jobs.get_mut(uid) {
                j.waiting_since_ms = Some(since);
                j.waiting_on = codes.to_vec();
                j.intent = None;
                j.not_before_ms = now.0 + (a.hold_retry_s * 1000.0) as i64;
            }
            rt.traffic_waits.insert(
                uid.clone(),
                TrafficWait { since_ms: since, why: why.to_string(), codes: codes.to_vec(), did: did.clone(), under_way, parcel: parcel.map(str::to_string), until_ms: None },
            );
        }
        self.say_wait(uid, parcel, format!("{did} for other traffic ({}): automation tries again", codes.join(", ")), json!({ "codes": codes, "order": if stage == Stage::Return { "return_to_hub" } else { "deliver" }, "traffic": true }));
        if conflict && waited_s >= a.hold_retry_max_s {
            let what = if stage == Stage::Return { "its return" } else { "its delivery" };
            self.keep_issue(
                format!("traffic_conflict:{uid}"),
                Issue {
                    kind: "traffic_conflict",
                    uid: Some(uid.clone()),
                    problem: format!("{uid}'s predicted conflict with other traffic has lasted {:.0} min: {why}", waited_s / 60.0),
                    did: format!("{did} and tries {what} again every {:.0} s{}", a.hold_retry_s, if replanned { "; it looked for a route round it and none clears" } else { "" }),
                    recommend: "nothing is needed for safety: it goes when the traffic has passed. If it should not wait, order it another route or a return yourself".into(),
                    at_wall_s: crate::clock::wall(),
                    until_ms: None,
                    intent: None,
                    track_ids: tracks_named(why),
                },
                30_000,
                now,
            );
        }
    }

    /// Rules 3: a route for `uid` from where it is to `dest` round the first conflict a straight one
    /// meets ([`fleetmesh_decide::traffic::detour`], within the reroute's automatic limit).
    fn traffic_detour(&self, uid: &DUid, dest: LonLat) -> Option<Vec<LonLat>> {
        let b = self.traffic.built()?;
        let world = self.snapshot();
        let v = world.vehicles.get(uid)?;
        let platform = v.platform.as_ref()?;
        let pos = v.position.as_ref()?.value;
        let d = self.rules.delivery_rules();
        let k = d.separation.traffic_knobs();
        let alt = self.cruise_msl(&world, uid);
        let refs = [pos, dest];
        let km = d.separation.relevant_km;
        fleetmesh_decide::traffic::detour(
            pos,
            dest,
            platform.cruise_mps.unwrap_or(0.0).max(0.1),
            alt,
            platform.domain,
            self.vehicle_hub(uid).is_none(),
            &b.picture,
            world.t,
            &k,
            d.separation.step_s,
            d.separation.surface_surface_m,
            d.reroute.auto_added_pct / 100.0,
            |t| fleetmesh_decide::traffic::relevant(t, &refs, km),
        )
    }

    /// A vehicle's cruise altitude above mean sea level, as the separation rule takes it (its
    /// platform's cruise height above home, and home's height), none on the surface.
    fn cruise_msl(&self, world: &fleetmesh_decide::WorldSnapshot, uid: &DUid) -> Option<f64> {
        let v = world.vehicles.get(uid)?;
        let p = v.platform.as_ref()?;
        if p.domain != fleetmesh_decide::Domain::Air {
            return None;
        }
        let rel = world.delivery.as_ref().and_then(|d| d.traffic.get(uid)).and_then(|t| t.alt_m);
        let home = match (v.alt_msl_m.as_ref(), rel) {
            (Some(msl), Some(rel)) => msl.value - rel,
            _ => 0.0,
        };
        Some(p.typical_alt_m.unwrap_or(0.0) + home)
    }

    /// Rules 3, every 2 s: the traffic monitor. A delivery or return under way whose route ahead
    /// the picture predicts a conflict on is held where it is (a drone hovers, a boat stops: a
    /// `hold`, which goes at once) and tried again as soon as it is clear; when the traffic comes
    /// at it where it is, a delivery takes a route round it, or holds and the person hears of it.
    /// And the issues the picture itself raises: a feed or receiver not heard, a broadcast our
    /// sensors contradict, an aircraft that broadcasts nothing near a drone.
    async fn watch_traffic(&self, now: Time) {
        if !self.rules.at_least(fleetmesh_decide::TRAFFIC_SEPARATION_SINCE) || !self.traffic.active() {
            return;
        }
        {
            let mut rt = self.rt();
            if now.0 - rt.last_traffic_ms < 2_000 {
                return;
            }
            rt.last_traffic_ms = now.0;
            // a wait that ended (its order went, or the job is over) is not a wait
            let live: BTreeSet<DUid> = rt.jobs.iter().filter(|(_, j)| j.intent.is_none()).map(|(u, _)| u.clone()).collect();
            rt.traffic_waits.retain(|u, w| live.contains(u) || w.until_ms.is_some_and(|t| now.0 < t));
        }
        let Some(b) = self.traffic.built() else { return };
        let world = self.snapshot();
        self.picture_issues(&b, &world, now);
        let d = self.rules.delivery_rules();
        let k = d.separation.traffic_knobs();
        let a = self.auto();
        // rules 31: ours holding in the air now, and those this look holds as it goes
        let apart = self.rules.holds_apart();
        let mut holding = if apart { fleet_holding(&world, d.separation.max_age_s) } else { Vec::new() };
        let running: Vec<(DUid, Job, IntentId)> = self
            .rt()
            .jobs
            .iter()
            .filter(|(_, j)| matches!(j.stage, Stage::Deliver | Stage::Return))
            .filter_map(|(u, j)| Some((u.clone(), j.clone(), j.intent?)))
            .collect();
        for (uid, job, id) in running {
            let task = {
                let core = self.lock();
                match core.engine.intent(id) {
                    Some(i) if i.state() == State::Dispatched => i.spec().task.clone(),
                    _ => continue,
                }
            };
            let Some(v) = world.vehicles.get(&uid) else { continue };
            let Some(platform) = v.platform.as_ref() else { continue };
            if platform.domain == fleetmesh_decide::Domain::Ground || self.vehicle_hub(&uid).is_some() {
                continue;
            }
            let Some(pos) = v.position.as_ref().map(|p| p.value) else { continue };
            let Some(path) = task.path() else { continue };
            let Some(dest) = path.points.last().copied() else { continue };
            if fleetmesh_decide::geo::haversine_m(pos, dest) < 60.0 {
                continue;
            }
            let ahead = remaining_route(pos, &path.points);
            let alt = match platform.domain {
                fleetmesh_decide::Domain::Air => v.alt_msl_m.as_ref().map(|a| a.value).or_else(|| self.cruise_msl(&world, &uid)),
                _ => None,
            };
            let speed = platform.cruise_mps.unwrap_or(0.0).max(0.1);
            let horizon = if platform.domain == fleetmesh_decide::Domain::Surface { k.surface_horizon_s.max(k.horizon_s) } else { k.horizon_s };
            let mut refs = ahead.clone();
            refs.push(pos);
            let km = d.separation.relevant_km;
            let relevant = |t: &fleetmesh_decide::delivery::TrackFact| fleetmesh_decide::traffic::relevant(t, &refs, km);
            let samples = fleetmesh_decide::traffic::trajectory(&ahead, speed, alt, d.separation.step_s, horizon);
            let found = fleetmesh_decide::traffic::assess(&samples, &ahead, speed, platform.domain, true, &b.picture, world.t, &k, d.separation.surface_surface_m, relevant);
            let Some(c) = found.conflicts.first().cloned() else { continue };
            // a vessel that took a route round other traffic moments ago keeps to it unless the
            // traffic's predicted track itself, without its uncertainty, comes within the minimum
            // (rules 19, bd fleetmesh-82y; before it, each new look could stop it or route it round
            // again); an aircraft is judged afresh each look, as before
            let recent = self.rules.at_least(fleetmesh_decide::VESSEL_WATCH_SINCE)
                && platform.domain == fleetmesh_decide::Domain::Surface
                && job.replanned_ms.is_some_and(|t| now.0 - t < (a.traffic_replan_after_s * 1000.0) as i64);
            if recent {
                let nominal = fleetmesh_decide::delivery::TrafficKnobs { sigma_factor: 0.0, ..k.clone() };
                if fleetmesh_decide::traffic::assess(&samples, &ahead, speed, platform.domain, true, &b.picture, world.t, &nominal, d.separation.surface_surface_m, relevant)
                    .conflicts
                    .is_empty()
                {
                    continue;
                }
            }
            // rules 31: an aircraft on its way home short of energy (less hover left above its
            // reserve and its way in than the hub's energy lead) does not stop for traffic whose
            // own predicted track, without its uncertainty, stays outside the minimum: giving way
            // to the uncertainty again and again left one to its battery failsafe away from a hub
            if self.rules.energy_first()
                && job.stage == Stage::Return
                && platform.domain == fleetmesh_decide::Domain::Air
                && self.energy_critical(&uid)
            {
                let nominal = fleetmesh_decide::delivery::TrafficKnobs { sigma_factor: 0.0, ..k.clone() };
                if fleetmesh_decide::traffic::assess(&samples, &ahead, speed, platform.domain, true, &b.picture, world.t, &nominal, d.separation.surface_surface_m, relevant)
                    .conflicts
                    .is_empty()
                {
                    let said = self.rt().controls.energy_first_said.insert(uid.clone());
                    if said {
                        self.log_delivery(
                            "traffic",
                            Some(&uid),
                            job.parcel.as_deref(),
                            &format!("{uid} keeps on home, short of energy: {}, but its own predicted track stays outside the minimum, so it does not stop for the uncertainty", c.words()),
                            json!({ "response": "energy_first", "track": c.track, "code": c.code, "dt_s": c.dt_s, "ratio": c.ratio }),
                        );
                    }
                    continue;
                }
            }
            let here = fleetmesh_decide::traffic::trajectory(&[pos], 0.0, alt, d.separation.step_s, horizon);
            let hover_ok = fleetmesh_decide::traffic::assess(&here, &[pos], 0.0, platform.domain, true, &b.picture, world.t, &k, d.separation.surface_surface_m, relevant).conflicts.is_empty();
            let stop = if platform.domain == fleetmesh_decide::Domain::Surface { "stops and stands off" } else { "holds where it is" };
            // a route round it, when holding here does not keep it clear
            if !hover_ok
                && !recent
                && job.stage == Stage::Deliver
                && let Some(wps) = fleetmesh_decide::traffic::detour(pos, dest, speed, alt, platform.domain, true, &b.picture, world.t, &k, d.separation.step_s, d.separation.surface_surface_m, d.reroute.auto_added_pct / 100.0, relevant)
                // a boat's waypoint on the water, a car's on land (bd fleetmesh-3mq)
                && self.keeps_surface(&uid, &wps).await
            {
                {
                    let mut rt = self.rt();
                    if let Some(j) = rt.jobs.get_mut(&uid) {
                        j.via = wps.clone();
                        j.intent = None;
                        j.not_before_ms = now.0;
                        j.waiting_since_ms = Some(now.0);
                        j.replanned = true;
                        j.replanned_ms = Some(now.0);
                    }
                }
                self.log_delivery(
                    "traffic",
                    Some(&uid),
                    job.parcel.as_deref(),
                    &format!("{uid} under way: {}: holding there would not keep it clear, so it takes a route round it", c.words()),
                    json!({ "response": "replan", "track": c.track, "code": c.code, "dt_s": c.dt_s, "ratio": c.ratio, "via": wps.iter().map(|p| [p.lon, p.lat]).collect::<Vec<_>>() }),
                );
                continue;
            }
            // rules 31: not held where its hold comes within the fleet's own minimum of another of
            // ours holding: it keeps on where the traffic's own predicted track, without its
            // uncertainty, stays outside the minimum (a hold is checked against nothing)
            let air = platform.domain == fleetmesh_decide::Domain::Air;
            // (rules 32: on the datum, the home's height logged from then)
            let my_h = world.delivery.as_ref().and_then(|di| di.traffic.get(&uid)).and_then(|t| Some(t.alt_m? + t.home_alt_m.unwrap_or(0.0)));
            let my_r = hold_radius_m(platform);
            if apart
                && air
                && let Some(h) = my_h
                && let Some((other, gap)) = holding
                    .iter()
                    .filter(|(o, _, oh, _)| *o != uid && (oh - h).abs() < d.separation.air_air_v_m)
                    .map(|(o, at, _, r)| (o.clone(), haversine_m(*at, pos) - 2.0 * r - my_r))
                    .filter(|(_, gap)| *gap < d.separation.air_air_h_m)
                    .min_by(|x, y| x.1.total_cmp(&y.1))
            {
                let nominal = fleetmesh_decide::delivery::TrafficKnobs { sigma_factor: 0.0, ..k.clone() };
                if fleetmesh_decide::traffic::assess(&samples, &ahead, speed, platform.domain, true, &b.picture, world.t, &nominal, d.separation.surface_surface_m, relevant)
                    .conflicts
                    .is_empty()
                {
                    if self.rt().controls.apart_said.insert((uid.clone(), other.clone())) {
                        self.log_delivery(
                            "traffic",
                            Some(&uid),
                            job.parcel.as_deref(),
                            &format!("{uid} keeps on: {}, but holding here would bring it within the fleet's minimum of {other}, which holds there, and the traffic's own predicted track stays outside the minimum", c.words()),
                            json!({ "response": "holds_apart", "track": c.track, "code": c.code, "dt_s": c.dt_s, "ratio": c.ratio, "other": other.to_string(), "gap_m": gap.round() }),
                        );
                    }
                    continue;
                }
            }
            let Some(b_uid) = bridge_uid(&uid) else { continue };
            let req = IntentRequest {
                task: "hold".into(),
                uids: vec![b_uid],
                params: TaskParams::default(),
                constraints: Default::default(),
                rationale: Some(format!("dispatcher: {}: {uid} {stop} until it is clear (it gives way)", c.words())),
                group: None,
            };
            let Some(hold) = self.propose(DISPATCHER, req, "hold").await else { continue };
            if let (true, Some(h)) = (apart && air, my_h) {
                holding.push((uid.clone(), pos, h, my_r));
            }
            let did = if hover_ok { format!("{uid} {stop} (i{})", hold.0) } else { format!("{uid} {stop} (i{}); it is coming its way and no route round it clears", hold.0) };
            {
                let mut rt = self.rt();
                if let Some(j) = rt.jobs.get_mut(&uid) {
                    j.intent = None;
                    j.waiting_since_ms = Some(now.0);
                    j.waiting_on = vec![c.code.to_string()];
                    j.not_before_ms = now.0 + (a.hold_retry_s * 1000.0) as i64;
                    j.replanned = !hover_ok;
                }
                rt.traffic_waits.insert(uid.clone(), TrafficWait { since_ms: now.0, why: c.words(), codes: vec![c.code.to_string()], did: did.clone(), under_way: true, parcel: job.parcel.clone(), until_ms: None });
            }
            self.log_delivery(
                "traffic",
                Some(&uid),
                job.parcel.as_deref(),
                &format!("{uid} under way: {}: {did}", c.words()),
                json!({ "response": "hold", "hold": hold.0, "track": c.track, "code": c.code, "dt_s": c.dt_s, "ratio": c.ratio, "hover_clear": hover_ok }),
            );
            // the person hears of it if it lasts: the order's own wait raises traffic_conflict
        }
    }

    /// Every 2 s: one of ours under way on a delivery or a return whose way ahead closes on another
    /// of ours holding still in the air (held where it is for other traffic, the weather, a person
    /// or the fleet) is held where it is too (a `hold`, which goes at once), and its order is
    /// proposed again after `hold_retry_s`: the separation rule then routes it round the one holding
    /// (rules 13) or waits it out (bd fleetmesh-sff). An order's route is checked against the fleet
    /// when it is sent, with the others' routes as they were then; one of ours stopped on that way
    /// later was not looked at again, and in harbour-city a drone flew into one held for an
    /// aircraft 48 s before (3 m apart). Only one that stopped after the order was decided (one
    /// holding then was the rule's to go round or wait for), within the traffic horizon, within the
    /// vertical minimum of the heights it flies at, and within the air minimum of its way (the
    /// marginal band held half as many again in harbour-city, with more losses of separation, not
    /// fewer). One holding within a hub's zone is the hub's to sequence (its queue, rules 14), one
    /// over a hub's stands is not held there (it would hover in every departure's way), and a way
    /// that leaves one it is already near is not held (as rules 13 lets it leave). Bridge
    /// behaviour: it issues ordinary orders, each decided as any is.
    ///
    /// From rules 32 ([`fleetmesh_decide::ONE_DATUM_SINCE`], [`fleetmesh_decide::HOLDERS_ON_THE_WAY_SINCE`])
    /// each height is read on one datum (its traffic fact's height above its home plus its home's
    /// height: a cruise is flown on the datum, so at four sites one of ours at its cruise from a hub
    /// 57 m up read 23 m and was passed as clear), and an aircraft on its way to a hub's holding
    /// position is watched as a delivery or a return is: held where it is when one of ours stops on
    /// its way (wind-event seed 21 at four sites, careless: DRONE 96 flew through DRONE 90, held
    /// for an intruder on its way to a holding position 15 s after that order was decided, 0.8 m
    /// apart), and then holds there for its turn.
    async fn watch_fleet(&self, now: Time) {
        if !self.rules.at_least(fleetmesh_decide::HUB_SEQUENCING_SINCE) {
            return;
        }
        {
            let mut rt = self.rt();
            if now.0 - rt.last_fleet_ms < 2_000 {
                return;
            }
            rt.last_fleet_ms = now.0;
        }
        let world = self.snapshot();
        let Some(di) = world.delivery.as_ref() else { return };
        let d = self.rules.delivery_rules();
        let k = &d.separation;
        let horizon = k.traffic_knobs().horizon_s;
        let minimum = k.air_air_h_m;
        let length = |pts: &[LonLat]| pts.windows(2).map(|w| haversine_m(w[0], w[1])).sum::<f64>();
        // ours holding still in the air (no way left to fly), seen lately, and since when this
        // watch has seen each so
        let still: Vec<(DUid, LonLat, f64)> = di
            .traffic
            .iter()
            .filter(|(_, tf)| tf.domain == fleetmesh_decide::Domain::Air && world.t.ms_since(tf.position.t) as f64 <= k.max_age_s * 1000.0)
            .filter(|(_, tf)| tf.speed_mps.or_else(|| tf.velocity_mps.map(|[e, n]| e.hypot(n))).unwrap_or(0.0) < fleetmesh_decide::rules::STILL_MPS)
            .filter(|(_, tf)| length(&std::iter::once(tf.position.value).chain(tf.route.iter().copied()).collect::<Vec<_>>()) < 10.0)
            // (rules 32: on the datum; the bridge logs the home's height from then)
            .filter_map(|(u, tf)| Some((u.clone(), tf.position.value, tf.alt_m.filter(|a| *a > 2.0)? + tf.home_alt_m.unwrap_or(0.0))))
            .collect();
        let since: BTreeMap<DUid, i64> = {
            let mut rt = self.rt();
            rt.still_since.retain(|u, _| still.iter().any(|(s, ..)| s == u));
            for (u, ..) in &still {
                rt.still_since.entry(u.clone()).or_insert(now.0);
            }
            rt.still_since.clone()
        };
        // ... away from the hubs (a hub sequences its own)
        let holders: Vec<(DUid, LonLat, f64, i64)> = still
            .into_iter()
            .filter(|(_, at, _)| !di.places.hubs.values().any(|hb| haversine_m(*at, hb.at()) <= k.hub_zone_m))
            .map(|(u, at, h)| {
                let s = since.get(&u).copied().unwrap_or(now.0);
                (u, at, h, s)
            })
            .collect();
        if holders.is_empty() {
            return;
        }
        let a = self.auto();
        // rules 32: and one on its way to a hub's holding position (its job waits; its hold order
        // flies it there)
        let to_position = self.rules.at_least(fleetmesh_decide::HOLDERS_ON_THE_WAY_SINCE);
        let running: Vec<(DUid, Job, IntentId, bool)> = {
            let rt = self.rt();
            rt.jobs
                .iter()
                .filter(|(_, j)| matches!(j.stage, Stage::Deliver | Stage::Return))
                .filter_map(|(u, j)| match (j.intent, rt.holds.get(u)) {
                    (Some(id), _) => Some((u.clone(), j.clone(), id, false)),
                    (None, Some(h)) if to_position && h.alt_m.is_some() => Some((u.clone(), j.clone(), h.intent?, true)),
                    _ => None,
                })
                .collect()
        };
        for (uid, job, id, positioning) in running {
            let Some(b_uid) = bridge_uid(&uid) else { continue };
            // when its order was decided
            let decided_ms = {
                let core = self.lock();
                match core.engine.intent(id) {
                    Some(i) if i.state() == State::Dispatched => i.spec().created_t.0,
                    _ => continue,
                }
            };
            let Some(me) = di.traffic.get(&uid) else { continue };
            let Some(alt) = me.alt_m else { continue };
            // (rules 32: on the datum, as the holders' heights and its cruise are)
            let base = me.home_alt_m.unwrap_or(0.0);
            // over a hub's stands (rising off its own, or coming down to it) it is the hub's to
            // sequence: held there it would hover over the stands, in every departure's way
            let pos = me.position.value;
            let over_stands = di.places.hubs.values().any(|hb| haversine_m(pos, hb.at()) <= hb.radius_m);
            if me.domain != fleetmesh_decide::Domain::Air || alt <= 2.0 || me.route.is_empty() || over_stands {
                continue;
            }
            // the way it flies from here (the fleet's routes: its planned waypoints included)
            let ahead: Vec<LonLat> = std::iter::once(pos).chain(me.route.iter().copied()).collect();
            let speed = me.cruise_mps.or_else(|| world.vehicles.get(&uid).and_then(|v| v.platform.as_ref()).and_then(|p| p.cruise_mps)).unwrap_or(0.0).max(0.1);
            // the heights it flies at from here: where it is, and its cruise
            let cruise = me.cruise_alt_m.unwrap_or(alt + base);
            // (on its way to a holding position it climbs into the holding layer at its end)
            let top = if positioning { self.rt().holds.get(&uid).and_then(|h| h.alt_m).map_or(cruise, |l| cruise.max(base + l)) } else { cruise };
            let (lo, hi) = ((alt + base).min(cruise) - k.air_air_v_m, (alt + base).max(top) + k.air_air_v_m);
            // only one that stopped after this order was decided: one holding then was the rule's
            // to go round or wait for
            let Some((other, near)) = holders
                .iter()
                .filter(|(o, _, h, s)| *o != uid && *h > lo && *h < hi && *s > decided_ms)
                .filter_map(|(o, at, _, _)| {
                    let near = near_way_m(&ahead, speed * horizon, *at);
                    // closing on it (not one it is leaving), within the air minimum
                    (near < minimum && near < 0.75 * haversine_m(pos, *at)).then(|| (o.clone(), near))
                })
                .min_by(|x, y| x.1.total_cmp(&y.1))
            else {
                continue;
            };
            let req = IntentRequest {
                task: "hold".into(),
                uids: vec![b_uid],
                params: TaskParams::default(),
                constraints: Default::default(),
                rationale: Some(format!("dispatcher: {other} holds {near:.0} m off {uid}'s way ahead: {uid} holds where it is until its way is clear")),
                group: None,
            };
            let Some(hold) = self.propose(DISPATCHER, req, "hold").await else { continue };
            {
                let mut rt = self.rt();
                if positioning {
                    // rules 32: it holds here for its turn instead of at its holding position
                    if let Some(h) = rt.holds.get_mut(&uid) {
                        h.at = pos;
                        h.alt_m = None;
                        h.how = "where it is";
                        h.intent = None;
                    }
                } else if let Some(j) = rt.jobs.get_mut(&uid) {
                    j.intent = None;
                    j.waiting_since_ms = Some(now.0);
                    j.waiting_on = vec![ROUTE_CONFLICT.to_string()];
                    j.not_before_ms = now.0 + (a.hold_retry_s * 1000.0) as i64;
                }
            }
            self.log_delivery(
                "fleet",
                Some(&uid),
                job.parcel.as_deref(),
                &if positioning {
                    format!("{uid} on its way to its holding position: {other} holds {near:.0} m off its way ahead: {uid} holds where it is (i{}) for its turn", hold.0)
                } else {
                    format!("{uid} under way: {other} holds {near:.0} m off its way ahead: {uid} holds where it is (i{}) and tries its order again in {:.0} s", hold.0, a.hold_retry_s)
                },
                if positioning {
                    json!({ "response": "hold", "hold": hold.0, "other": other.to_string(), "near_m": near, "code": ROUTE_CONFLICT, "to_position": true })
                } else {
                    json!({ "response": "hold", "hold": hold.0, "other": other.to_string(), "near_m": near, "code": ROUTE_CONFLICT })
                },
            );
        }
    }

    /// Rules 3: the issues the picture itself raises, each while it lasts (and a minute after).
    fn picture_issues(&self, b: &super::traffic::Built, world: &fleetmesh_decide::WorldSnapshot, now: Time) {
        let d = self.rules.delivery_rules();
        let k = d.separation.traffic_knobs();
        let reach = d.separation.relevant_km * 1000.0;
        let fleet_at: Vec<(DUid, LonLat, bool)> = world
            .vehicles
            .iter()
            .filter_map(|(u, v)| {
                let air = v.platform.as_ref().is_some_and(|p| p.domain == fleetmesh_decide::Domain::Air);
                Some((u.clone(), v.position.as_ref()?.value, air))
            })
            .collect();
        let ops: Vec<LonLat> = fleet_at.iter().map(|(_, p, _)| *p).chain(self.places.hubs.values().map(|h| h.at())).collect();
        let near_ops = |p: LonLat| ops.iter().any(|o| fleetmesh_decide::geo::haversine_m(*o, p) <= reach);
        // the picture degraded: what automation holds for it. Not while it is starting (its feeds
        // connecting: no one is told), and cleared as soon as it is whole again
        let degraded = b.picture.state == fleetmesh_decide::delivery::PictureState::Degraded;
        if !degraded && self.rt().issues.remove("traffic_picture").is_some() {
            self.log_delivery("issue", None, None, "traffic_picture_degraded cleared: the traffic picture is whole again", json!({ "id": "traffic_picture", "kind": "traffic_picture_degraded", "cleared": true }));
        }
        if degraded && !self.traffic.starting() {
            let held: Vec<DUid> = self.rt().traffic_waits.iter().filter(|(_, w)| w.codes.iter().any(|c| c == "SEP_PICTURE_DEGRADED")).map(|(u, _)| u.clone()).collect();
            let did = if held.is_empty() {
                "other receivers or the network feed still cover the fleet's routes: automation holds nothing for it".to_string()
            } else {
                format!(
                    "automation holds the departures whose routes depend on that coverage ({} now: {}) and sends each when a receiver heard covers its route again",
                    held.len(),
                    held.iter().map(DUid::as_str).collect::<Vec<_>>().join(", ")
                )
            };
            self.keep_issue(
                "traffic_picture".into(),
                Issue {
                    kind: "traffic_picture_degraded",
                    uid: None,
                    problem: format!("the traffic picture is degraded: {}", b.picture.reasons.join("; ")),
                    did,
                    recommend: "check the receiver or the feed named; nothing else is needed".into(),
                    at_wall_s: crate::clock::wall(),
                    until_ms: None,
                    intent: None,
                    track_ids: Vec::new(),
                },
                self.repeat_tail_ms(20_000),
                now,
            );
        }
        // a broadcast our own sensors contradict, near operations
        for dis in &b.disagreements {
            let Some(t) = b.raw.iter().find(|t| t.id == dis.track) else { continue };
            // an aircraft's: a marine radar's disagreements with AIS are mostly vessels that move
            // alike, one seen and the other not (the tracker's limit: no detection model), and the
            // separation rule keeps clear of both tracks anyway
            if t.domain != fleetmesh_tracker::Domain::Air || !near_ops(LonLat::new(t.lon, t.lat)) {
                continue;
            }
            let label = t.ids.callsign.clone().map(|c| c.trim().to_string()).filter(|c| !c.is_empty()).or_else(|| t.ids.icao24.clone()).unwrap_or_else(|| t.id.clone());
            let class = serde_json::to_value(t.class).ok().and_then(|v| v.as_str().map(|s| s.replace('_', " "))).unwrap_or_default();
            self.keep_issue(
                format!("traffic_disagree:{label}"),
                Issue {
                    kind: "traffic_broadcast_disagrees",
                    uid: None,
                    problem: format!(
                        "{class} {label} broadcasts a position {:.0} m from where our sensor ({}) sees an aircraft moving as it does, and the sensor sees nothing where it says it is: a faulty or spoofed broadcast",
                        dis.offset_m, dis.sensor
                    ),
                    did: "automation keeps well clear of both: the broadcast position and the one our sensors see each count as a manned aircraft, for departures and for flights under way".into(),
                    recommend: "nothing is needed for safety; if it lasts, report the faulty broadcast (to the aircraft's operator or air traffic control)".into(),
                    at_wall_s: crate::clock::wall(),
                    until_ms: None,
                    intent: None,
                    track_ids: vec![dis.track.clone(), dis.sensed.clone()],
                },
                30_000,
                now,
            );
        }
        // an aircraft that broadcasts nothing near one of our drones (one issue per object: a track
        // that reappears near where an earlier one was is the same issue)
        for t in &b.picture.tracks {
            if fleetmesh_decide::traffic::kind_of(t, &k) != Some(fleetmesh_decide::traffic::TrackKind::Noncoop) {
                continue;
            }
            let line = t.line.as_ref();
            let at = line.map_or(t.at, |l| l.from);
            let near = fleet_at
                .iter()
                .filter(|(_, _, air)| *air)
                .map(|(u, p, _)| (u, fleetmesh_decide::geo::haversine_m(*p, at)))
                .min_by(|a, b| a.1.total_cmp(&b.1));
            let Some((drone, dist)) = near.filter(|(_, d)| *d <= 2.0 * k.noncoop_h_m) else { continue };
            // seen for a while (a sensor's false alarm, and a crossing of two of them, does not last)
            let first = *self.rt().noncoop_first.entry(t.id.clone()).or_insert(now.0);
            if now.0 - first < 10_000 {
                continue;
            }
            let id = {
                let mut rt = self.rt();
                let found = rt
                    .noncoop_seen
                    .iter()
                    .find(|(_, (p, last))| now.0 - *last < 60_000 && fleetmesh_decide::geo::haversine_m(*p, at) <= 500.0)
                    .map(|(id, _)| id.clone());
                let id = found.unwrap_or_else(|| format!("traffic_noncoop:{}", t.id));
                rt.noncoop_seen.insert(id.clone(), (at, now.0));
                rt.noncoop_seen.retain(|_, (_, last)| now.0 - *last < 120_000);
                let live: BTreeSet<String> = b.picture.tracks.iter().map(|x| x.id.clone()).collect();
                rt.noncoop_first.retain(|k, _| live.contains(k));
                id
            };
            let seen = match line {
                Some(l) => format!(
                    "seen only as a bearing ({:.0} degrees from {drone}'s detect-and-avoid, somewhere between {:.0} and {:.0} m out)",
                    l.bearing_deg, l.range_m[0], l.range_m[1]
                ),
                None => format!("{} ({:.0} m from {drone})", t.id, dist),
            };
            self.keep_issue(
                id,
                Issue {
                    kind: "traffic_noncooperative_near",
                    uid: Some(drone.clone()),
                    problem: format!("an aircraft that broadcasts nothing (no ADS-B, no Remote ID) near {drone}: {seen}"),
                    did: format!(
                        "automation keeps drones {:.0} m clear of it and of its uncertainty (a bearing-only one along its whole line): departures and flights whose routes pass near it wait, hold or go round it",
                        k.noncoop_h_m
                    ),
                    recommend: "nothing is needed for safety; if it stays near a hub or the routes, look at it (a drone's camera) and report it if it is a hazard".into(),
                    at_wall_s: crate::clock::wall(),
                    until_ms: None,
                    intent: None,
                    track_ids: vec![t.id.clone()],
                },
                60_000,
                now,
            );
        }
    }

    // ---- reads ------------------------------------------------------------------------------

    /// `GET /api/traffic` and the console's `traffic` message: the picture ([`super::traffic`])
    /// and what automation is doing for other traffic now (`automation`: each vehicle it keeps
    /// clear, since when, why and how), shown and never asked about.
    pub fn traffic_json(&self, bounds: Option<[f64; 4]>) -> Value {
        let mut v = self.traffic.api_json(bounds);
        let now = self.clock.now();
        let waits: Vec<Value> = self
            .rt()
            .traffic_waits
            .iter()
            .map(|(u, w)| {
                json!({
                    "uid": u.as_str(), "since_s": ((now.0 - w.since_ms) as f64 / 1000.0).max(0.0).round(),
                    "codes": w.codes, "why": w.why, "did": w.did, "under_way": w.under_way, "parcel": w.parcel,
                })
            })
            .collect();
        if let Some(o) = v.as_object_mut() {
            o.insert("automation".into(), json!(waits));
        }
        v
    }

    /// `GET /api/parcels` and MCP `get_parcels`.
    /// What waiting costs for a held order (docs/design/delivery-orders.md section 13): the job of
    /// the parcel it concerns (its `parcel` parameter, else the parcel of the dispatcher's job the
    /// order belongs to), with its commitment, the minutes left and what lateness and a miss cost.
    /// None for an order about no priced parcel. A view: nothing decides by it.
    pub fn stake_for(&self, id: IntentId, parcel: Option<&str>) -> Option<Value> {
        let rt = self.rt();
        let pid = match parcel {
            Some(p) => p.to_string(),
            None => rt.jobs.values().find(|j| j.intent == Some(id)).and_then(|j| j.parcel.clone())?,
        };
        let r = rt.parcels.get(&pid)?;
        let el = self.elapsed(&rt, self.clock.now());
        r.job.as_ref().map(|j| j.stake_json(&pid, el))
    }

    pub fn parcels_json(&self) -> Value {
        let rt = self.rt();
        let now = self.clock.now();
        let el = self.elapsed(&rt, now);
        let list: Vec<Value> = rt
            .parcels
            .values()
            .map(|p| {
                json!({
                    "id": p.spec.id,
                    "state": p.state.name(),
                    "from": p.spec.from,
                    "to": p.spec.to,
                    "mass_kg": p.spec.mass_kg,
                    "priority": p.spec.priority,
                    "class": p.spec.class,
                    "ready_s": p.spec.ready_s,
                    "due_s": p.spec.due_s,
                    // the merchant it was ordered from, and when (none: it starts at its base)
                    "merchant": p.spec.merchant,
                    "placed_s": p.spec.placed_s,
                    "vehicle": p.vehicle,
                    "tries": p.tries,
                    "returns": p.returns,
                    // why it failed, and how its earlier tries ended (display only)
                    "failure": p.failure,
                    "ends": p.ends,
                    // its job: price, class and commitment, the minutes left and what lateness
                    // and a miss cost (docs/design/delivery-orders.md section 13; display only)
                    "job": p.job.as_ref().map(|j| j.stake_json(&p.spec.id, el)),
                })
            })
            .collect();
        let mut counts: BTreeMap<&str, u32> = BTreeMap::new();
        for p in rt.parcels.values() {
            *counts.entry(p.state.name()).or_insert(0) += 1;
        }
        json!({
            "scenario": rt.scenario.as_ref().map(|s| json!({"name": s.name, "title": s.title, "seed": s.seed, "duration_s": s.duration_s})),
            "elapsed_s": el,
            "counts": counts,
            "parcels": list,
        })
    }

    /// `GET /api/places`: the hubs (with the packs each has now) and the drop zones, each with the
    /// latest look at it (what the scenario's feed saw, with its age), for the console's map.
    pub fn places_json(&self) -> Value {
        let feed = self.feed();
        let now = self.clock.now();
        let hubs: Vec<Value> = self
            .places
            .hubs
            .values()
            .map(|h| {
                json!({
                    "id": h.id, "name": h.name, "at": [h.lon, h.lat], "radius_m": h.radius_m, "pads": h.pads,
                    "packs": feed.hub_packs.get(&h.id).copied().unwrap_or(h.packs), "open": h.open,
                })
            })
            .collect();
        let zones: Vec<Value> = self
            .places
            .drop_zones
            .values()
            .map(|z| {
                let seen = feed.observations.get(&z.id).map(|o| {
                    json!({
                        "state": match o.state {
                            ObservedState::Clear => "clear",
                            ObservedState::Occupied => "occupied",
                            ObservedState::Unknown => "unknown",
                        },
                        "count": o.count,
                        "age_s": (now.ms_since(o.t) as f64 / 1000.0).max(0.0),
                    })
                });
                json!({
                    "id": z.id, "kind": z.kind, "at": [z.lon, z.lat], "radius_m": z.radius_m, "surface": z.surface,
                    "closed": z.closed, "populated": z.populated, "hub": z.hub, "observation": seen,
                })
            })
            .collect();
        json!({ "hubs": hubs, "drop_zones": zones })
    }

    /// `GET /api/weather/grid`: the weather the rules read, in the shape the console's weather
    /// panel takes. It is the scenario's own sampler (archive, baseline wind and visibility, the
    /// scripted ramp) as `weather_at` uses it, so the panel and the rules never disagree. None
    /// when the run has no delivery scenario.
    pub fn weather_grid_json(&self, bounds: [f64; 4]) -> Option<Value> {
        let now = self.clock.now();
        let rt = self.rt();
        let el = self.elapsed(&rt, now);
        let t_unix = scenario_unix(now, el);
        let s = rt.scenario.as_ref()?;
        let mut regions = s.store.regions(t_unix, el);
        let fill = |v: &mut fleetmesh_weather::Values| {
            if v.wind_east_mps.is_none() || v.wind_north_mps.is_none() {
                v.wind_east_mps = s.wx.wind_east_mps;
                v.wind_north_mps = s.wx.wind_north_mps;
            }
            if v.visibility_m.is_none() {
                v.visibility_m = s.wx.visibility_m;
            }
        };
        fill(&mut regions.outside);
        regions.points.iter_mut().for_each(|p| fill(&mut p.values));
        let sample = s.store.at((bounds[1] + bounds[3]) / 2.0, (bounds[0] + bounds[2]) / 2.0, t_unix, el);
        let known = regions.outside.wind_east_mps.is_some() || regions.points.iter().any(|p| p.values.wind_east_mps.is_some());
        let source = if sample.synthetic || sample.model.is_some() { sample.source } else { "scenario baseline".to_string() };
        Some(json!({
            "available": known,
            "bounds": bounds,
            "nlon": 0, "nlat": 0, "cells": [],
            "t": t_unix, "age_s": 0.0, "stale": false,
            "source": source,
            "model": sample.model,
            "synthetic": sample.synthetic,
            "regions": regions,
        }))
    }

    /// `GET /api/weather` and MCP `get_weather`: the weather the rules read at one point, now
    /// (`Scenario::weather_at`). None when the run has no delivery scenario or no source says.
    pub fn weather_point_json(&self, lat: f64, lon: f64) -> Option<Value> {
        let now = self.clock.now();
        let rt = self.rt();
        let el = self.elapsed(&rt, now);
        let f = rt.scenario.as_ref()?.weather_at(LonLat::new(lon, lat), now, el, scenario_unix(now, el))?;
        Some(json!({
            "available": true, "lat": lat, "lon": lon,
            "wind_east_mps": f.wind_e_mps, "wind_north_mps": f.wind_n_mps, "gust_mps": f.gust_mps,
            "visibility_m": f.visibility_m, "precipitation_mm": f.precip_mmh, "source": f.source,
        }))
    }

    /// `GET /api/nav`: each vehicle's navigation trust as the monitor holds it (`trusted`,
    /// `degraded`, `untrusted`, `unknown`), with what the monitor did for it, if it acted.
    pub fn nav_json(&self) -> Value {
        let rt = self.rt();
        let vehicles: serde_json::Map<String, Value> = rt
            .nav
            .iter()
            .map(|(u, s)| {
                let acted = rt.nav_proposed.get(u).filter(|_| s.state == NavTrust::Untrusted).map(|a| {
                    json!({ "intent": a.intent.0, "task": a.task, "at_wall_s": a.at_wall_s, "why": a.why })
                });
                (u.as_str().to_string(), json!({ "state": s.state.as_str(), "action": acted }))
            })
            .collect();
        json!({ "vehicles": vehicles })
    }

    /// Inbox alerts for what the navigation monitor did: a vehicle whose navigation is untrusted
    /// and for which it proposed a safe order. Derived from the monitor's own record, so it
    /// clears when the vehicle's navigation recovers.
    pub fn nav_alerts(&self) -> Vec<super::alerts::Alert> {
        let rt = self.rt();
        let fleet = self.fleet();
        rt.nav_proposed
            .iter()
            .filter(|(u, _)| rt.nav.get(*u).is_some_and(|s| s.state == NavTrust::Untrusted))
            .filter_map(|(u, a)| {
                let uid = bridge_uid(u)?;
                Some(nav_alert(uid, fleet.get(&uid).and_then(|c| super::alerts::callsign(c)), a))
            })
            .collect()
    }

    /// Whether the dispatcher is about to try a vehicle's order again (a retry is scheduled, or a
    /// newer order than `intent` is out): an alert about that order's op failing is held back
    /// while automation handles it, and the person is told if the retries run out.
    pub fn dispatcher_retrying(&self, uid: crate::vehicle::Uid, intent: Option<u64>) -> bool {
        // only the dispatcher's own orders: a person's or another agent's failure is always shown
        let Some(i) = intent else { return false };
        let ours = {
            let core = self.lock();
            core.engine.intent(IntentId(i)).is_some_and(|x| matches!(&x.spec().source, fleetmesh_decide::Source::Agent { id } if id.as_str() == DISPATCHER))
        };
        if !ours {
            return false;
        }
        let rt = self.rt();
        rt.jobs.get(&DUid::new(uid.to_string())).is_some_and(|j| match j.intent {
            None => true,
            Some(i) => intent.is_some_and(|x| i.0 > x),
        })
    }

    /// Inbox alerts for the issues automation raised ([`Issue`]): what happened, what it did and
    /// what the person might do. Never an approval: the person may act (approve a new spot, order
    /// the parcel elsewhere) or not.
    pub fn issue_alerts(&self) -> Vec<super::alerts::Alert> {
        let now = self.clock.now();
        let fleet = self.fleet();
        let mut rt = self.rt();
        rt.issues.retain(|_, i| i.until_ms.is_none_or(|u| now.0 < u));
        let rt = &*rt;
        rt.issues
            .iter()
            .map(|(id, i)| {
                let uid = i.uid.as_ref().and_then(bridge_uid);
                let callsign = match uid {
                    Some(u) => fleet.get(&u).and_then(|c| super::alerts::callsign(c)),
                    // an issue about a place, or another aircraft: it names the card
                    None => id
                        .strip_prefix("zone:")
                        // a revised outage's `hub:<hub>#<n>` (rules 26) names its hub
                        .or_else(|| id.strip_prefix("hub:").map(|h| h.split('#').next().unwrap_or(h)))
                        .or_else(|| id.strip_prefix("weather:"))
                        .or_else(|| id.strip_prefix("traffic_disagree:"))
                        .map(str::to_string)
                        .or_else(|| (id == "traffic_picture").then(|| "traffic picture".to_string())),
                };
                // rules 28: a severity the issue carries of its own (a parcel at risk), else its kind's
                let severity = match i.kind {
                    _ if rt.controls.severity.contains_key(id) => rt.controls.severity[id],
                    "traffic_conflict" | "traffic_noncooperative_near" | "traffic_broadcast_disagrees" | "spoof_suspected" | "hub_outage" | "vehicle_down" | "restriction_ahead" | "landed_away" | "hub_weather" | "pack_suspect" => {
                        super::alerts::Severity::High
                    }
                    _ => super::alerts::Severity::Medium,
                };
                super::alerts::Alert {
                    id: id.clone(),
                    kind: i.kind,
                    severity,
                    uid: uid.unwrap_or(0),
                    callsign,
                    detail: format!("{}; automation: {}; you: {}", i.problem, i.did, i.recommend),
                    since_t: i.at_wall_s,
                    op_id: None,
                    intent_id: i.intent.map(|x| x.0),
                    issue: Some(super::alerts::IssueText { problem: i.problem.clone(), did: i.did.clone(), recommend: i.recommend.clone() }),
                    track_id: i.track_ids.first().cloned(),
                    track_ids: if i.track_ids.len() > 1 { i.track_ids.clone() } else { Vec::new() },
                }
            })
            .collect()
    }

    /// `GET /api/hubs` and MCP `get_hubs`: each hub with its packs now and who is at it.
    pub fn hubs_json(&self) -> Value {
        let feed = self.feed();
        let hubs: Vec<Value> = self
            .places
            .hubs
            .values()
            .map(|h| {
                json!({
                    "id": h.id, "name": h.name, "at": [h.lon, h.lat], "radius_m": h.radius_m, "pads": h.pads,
                    "packs": feed.hub_packs.get(&h.id).copied().unwrap_or(h.packs), "open": h.open,
                })
            })
            .collect();
        json!({ "hubs": hubs })
    }
}

/// The inbox alert for an action of the navigation monitor.
pub fn nav_alert(uid: crate::vehicle::Uid, callsign: Option<String>, a: &NavAction) -> super::alerts::Alert {
    let did = if a.task == "land_now" { "to put it down" } else { "to hold it where it is" };
    super::alerts::Alert {
        id: format!("nav_monitor:{uid}"),
        kind: "nav_monitor",
        severity: super::alerts::Severity::High,
        uid,
        callsign,
        detail: format!(
            "its navigation is untrusted ({}): the navigation monitor proposed {} {did}; it follows the order's policy and may wait for you",
            a.why,
            a.task.replace('_', " "),
        ),
        since_t: a.at_wall_s,
        op_id: None,
        intent_id: Some(a.intent.0),
        // the sentences in plain words; the codes stay in the details line above
        issue: Some(super::alerts::IssueText {
            problem: format!("its position fix is untrusted ({}) while an order runs", plain_causes(&a.why)),
            did: format!("the navigation monitor proposed {} {did}; a {} over people or away from a hub waits for you in the inbox", a.task.replace('_', " "), a.task.replace('_', " ")),
            recommend: "approve the safe order if it waits for you (or order a hold or land elsewhere); watch the vehicle until its navigation recovers".into(),
        }),
        track_id: None,
        track_ids: Vec::new(),
    }
}

/// Causes as `CODE: words; CODE: words`, in words alone (`no fix; ...`).
pub(super) fn plain_causes(why: &str) -> String {
    why.split("; ")
        .map(|c| match c.split_once(": ") {
            Some((code, words)) if code.chars().all(|ch| ch.is_ascii_uppercase() || ch == '_' || ch.is_ascii_digit()) => words,
            _ => c,
        })
        .collect::<Vec<_>>()
        .join("; ")
}

/// A vehicle whose navigation fell to a worse state, with its causes.
type Fall = (DUid, NavTrust, Vec<(&'static str, String)>);

struct TwSample {
    wind: Option<[f64; 2]>,
    current: Option<[f64; 2]>,
    level: Option<f64>,
    depth: Option<f64>,
    ground: Option<f64>,
}

fn pair(s: &Value, e: &str, n: &str) -> Option<[f64; 2]> {
    Some([s[e].as_f64()?, s[n].as_f64()?])
}

/// The traffic tracks a check's words name (`trk-` and its number), in order, once each.
fn tracks_named(text: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for (i, _) in text.match_indices("trk-") {
        let id: String = text[i..].chars().take_while(|c| c.is_ascii_alphanumeric() || *c == '-').collect();
        if id.len() > 4 && !out.contains(&id) {
            out.push(id);
        }
    }
    out
}

/// Rules 5: each vehicle's dispatched route (a pickup, delivery, return, reroute or transit), from
/// the engine's intents: the transit waypoints the engine routed for it first (round land, a no-go
/// area or one of ours holding: the way it flies, bd fleetmesh-sff), then its task's points.
/// Without the waypoints a drone sent round one of ours holding beside its hub was taken to fly
/// straight, and one leaving after it on nearly the same way caught it up.
fn dispatched_routes(core: &super::Core) -> BTreeMap<DUid, Vec<LonLat>> {
    use fleetmesh_decide::TaskKind as K;
    let mut out = BTreeMap::new();
    let intents = core
        .engine
        .intents()
        // (rules 17: a hold at a hub's holding position flies there; a plain hold has no path)
        .filter(|i| i.state() == State::Dispatched && matches!(i.spec().kind(), K::Pickup | K::Deliver | K::ReturnToHub | K::Reroute | K::Transit | K::Hold));
    for i in intents {
        let Some(path) = i.spec().task.path() else { continue };
        let via = core.taskings.get(&i.id()).and_then(|t| t.params.via.as_ref());
        for u in &i.spec().uids {
            let first = via.and_then(|v| bridge_uid(u).and_then(|b| v.get(&b))).into_iter().flatten().map(|[lon, lat]| LonLat::new(*lon, *lat));
            out.insert(u.clone(), first.chain(path.points.iter().copied()).collect());
        }
    }
    out
}

/// The way ahead of a vehicle at `pos` flying `pts` (its order's transit waypoints and its task's
/// points, without where it set off from): from `pos` to the far end of the leg it is nearest,
/// then on; when it has not reached that leg's start yet (or `pts` is one point), that start too.
/// [`remaining_route`] (for a way from where it set off) cut the first point of such a way when it
/// had not reached it: a planned waypoint, or a car's first stop (bd fleetmesh-sff).
pub fn way_ahead(pos: LonLat, pts: &[LonLat]) -> Vec<LonLat> {
    let mut best = (f64::INFINITY, 0usize, 0.0);
    for (i, w) in pts.windows(2).enumerate() {
        let (ax, ay) = fleetmesh_decide::geo::enu(pos, w[0]);
        let (bx, by) = fleetmesh_decide::geo::enu(pos, w[1]);
        let (dx, dy) = (bx - ax, by - ay);
        let len2 = dx * dx + dy * dy;
        let f = if len2 > 0.0 { (-(ax * dx + ay * dy) / len2).clamp(0.0, 1.0) } else { 0.0 };
        let d = (ax + f * dx).hypot(ay + f * dy);
        if d < best.0 {
            best = (d, i, f);
        }
    }
    let (_, i, f) = best;
    let from = if pts.len() < 2 || f <= 0.0 { i } else { i + 1 };
    std::iter::once(pos).chain(pts.iter().skip(from).copied()).collect()
}

/// How near `p` comes to the first `within_m` metres of the way `pts`, m (`watch_fleet`).
fn near_way_m(pts: &[LonLat], within_m: f64, p: LonLat) -> f64 {
    let Some(first) = pts.first() else { return f64::INFINITY };
    let mut near = haversine_m(*first, p);
    let mut left = within_m;
    for w in pts.windows(2) {
        if left <= 0.0 {
            break;
        }
        let len = haversine_m(w[0], w[1]);
        let (be, bn) = fleetmesh_decide::geo::enu(w[0], w[1]);
        let (pe, pn) = fleetmesh_decide::geo::enu(w[0], p);
        let f_max = if len > 0.0 { (left / len).min(1.0) } else { 0.0 };
        let len2 = be * be + bn * bn;
        let f = if len2 > 0.0 { ((pe * be + pn * bn) / len2).clamp(0.0, f_max) } else { 0.0 };
        near = near.min((pe - f * be).hypot(pn - f * bn));
        left -= len;
    }
    near
}

/// Rules 31: ours holding in the air (aloft, no way left to fly, seen within `max_age_s`): each
/// one's position, height above its home and the radius it holds on ([`hold_radius_m`]).
fn fleet_holding(world: &fleetmesh_decide::WorldSnapshot, max_age_s: f64) -> Vec<(DUid, LonLat, f64, f64)> {
    let Some(di) = world.delivery.as_ref() else { return Vec::new() };
    di.traffic
        .iter()
        .filter(|(_, tf)| tf.domain == fleetmesh_decide::Domain::Air && tf.route.is_empty() && world.t.ms_since(tf.position.t) as f64 <= max_age_s * 1000.0)
        .filter_map(|(u, tf)| {
            let r = world.vehicles.get(u).and_then(|v| v.platform.as_ref()).map_or(0.0, hold_radius_m);
            // (rules 32: on the datum, the home's height logged from then)
            Some((u.clone(), tf.position.value, tf.alt_m.filter(|a| *a > 2.0)? + tf.home_alt_m.unwrap_or(0.0), r))
        })
        .collect()
}

/// The radius an aircraft holds on, m: a fixed wing's loiter circle round where it began to hold
/// (its catalog `loiter_radius_m`, else the default), none for one that hovers.
fn hold_radius_m(p: &fleetmesh_decide::PlatformFacts) -> f64 {
    p.formation.unwrap_or_else(|| fleetmesh_decide::group::Formation::default_for(p)).loiter_m.unwrap_or(0.0)
}

/// The rest of a route `pts` from `pos`: from where the vehicle is to the far end of the leg it
/// is nearest, then on.
pub fn remaining_route(pos: LonLat, pts: &[LonLat]) -> Vec<LonLat> {
    if pts.len() < 2 {
        return std::iter::once(pos).chain(pts.iter().copied()).collect();
    }
    let mut best = (f64::INFINITY, 0usize);
    for (i, w) in pts.windows(2).enumerate() {
        let (ax, ay) = fleetmesh_decide::geo::enu(pos, w[0]);
        let (bx, by) = fleetmesh_decide::geo::enu(pos, w[1]);
        let (dx, dy) = (bx - ax, by - ay);
        let len2 = dx * dx + dy * dy;
        let f = if len2 > 0.0 { (-(ax * dx + ay * dy) / len2).clamp(0.0, 1.0) } else { 0.0 };
        let d = (ax + f * dx).hypot(ay + f * dy);
        if d < best.0 {
            best = (d, i);
        }
    }
    std::iter::once(pos).chain(pts[best.1 + 1..].iter().copied()).collect()
}

/// How far from a hub's point a vehicle still counts as at it (its pads, its dock).
pub fn hub_catchment(radius_m: f64) -> f64 {
    (radius_m * 3.0).max(150.0)
}

/// The scenario's clock `el` seconds into the run, unix seconds: `FLEETMESH_AT` plus the time since
/// the run began times `FLEETMESH_RATE`, else the bridge's own.
fn scenario_unix(now: Time, el: f64) -> f64 {
    fleetmesh_space::scenario_clock::from_env()
        .ok()
        .and_then(|s| Some(s.at_unix()? + el * s.rate))
        .unwrap_or(now.0 as f64 / 1000.0)
}

#[cfg(test)]
mod nav_alert_tests {
    use super::*;

    #[test]
    fn the_monitors_action_is_an_alert_naming_the_order_and_why() {
        let a = NavAction { intent: IntentId(41), task: "land_now", at_wall_s: 100.0, why: "NAV_NO_FIX: no fix".into() };
        let al = nav_alert(7, Some("DRONE 7".into()), &a);
        assert_eq!(al.kind, "nav_monitor");
        assert_eq!(al.id, "nav_monitor:7");
        assert_eq!(al.intent_id, Some(41));
        assert_eq!(al.since_t, 100.0);
        assert!(al.detail.contains("land now") && al.detail.contains("put it down") && al.detail.contains("NAV_NO_FIX"), "{}", al.detail);
        let h = nav_alert(8, None, &NavAction { task: "hold", ..a });
        assert!(h.detail.contains("hold it where it is"), "{}", h.detail);
        // an issue: what happened, what automation did, what the person might do
        let i = al.issue.as_ref().expect("issue text");
        assert!(i.problem.contains("untrusted") && i.did.contains("land now") && i.recommend.contains("approve the safe order"), "{i:?}");
        // plain words in the sentences: no code, no intent id
        assert!(!i.problem.contains("NAV_NO_FIX") && i.problem.contains("no fix") && !i.did.contains("(i41)"), "{i:?}");
    }
}

#[cfg(test)]
mod sequencing_tests {
    use super::*;

    fn codes(c: &[&str]) -> Vec<String> {
        c.iter().map(|s| s.to_string()).collect()
    }

    #[test]
    fn a_refusal_for_the_fleets_routes_is_sequencing_whatever_another_check_holds_for() {
        // the separation check refused for another drone's route and the hub's sequencing; the
        // drop zone's gust hold is a person's, asked once the way is clear (2026-12-02: wind-event
        // failed parcels on their first such refusal as the gust rose)
        assert!(sequencing_refusal(&codes(&["SEP_HUB_ZONE", "SEP_MARGINAL", "SEP_ROUTE_CONFLICT"])));
        assert!(sequencing_refusal(&codes(&["SEP_ROUTE_CONFLICT"])));
        assert!(!sequencing_refusal(&codes(&["SEP_ROUTE_CONFLICT", "WX_GUST_LIMIT"])), "a weather refusal is final");
        assert!(sequencing_refusal(&codes(&["SEP_ROUTE_CONFLICT", "SEP_TRAFFIC_CONFLICT"])), "other traffic is waited out too");
        assert!(!sequencing_refusal(&codes(&["GEO_RESTRICTED"])), "a refusal of another kind is final");
        assert!(!sequencing_refusal(&[]), "no refusing code: not sequencing");
    }

    #[test]
    fn a_refusal_only_for_the_vehicles_navigation_now_is_not_a_try() {
        // coastal-boat: when the jammer ended, deliveries proposed as the fix came back were
        // refused NAV_RECOVERING or NAV_JUMP and their parcels failed at once
        assert!(navigation_refusal(&codes(&["NAV_RECOVERING"])));
        assert!(navigation_refusal(&codes(&["NAV_JUMP", "NAV_UNTRUSTED"])));
        assert!(!navigation_refusal(&codes(&["NAV_JUMP", "LINK_FAILSAFE_MISMATCH"])), "another refusal is final");
        assert!(!navigation_refusal(&codes(&["TIDE_AGROUND"])), "aground is not the navigation");
        assert!(!navigation_refusal(&[]), "no refusing code: not navigation");
    }

    #[test]
    fn a_refusal_the_wind_will_lift_keeps_a_loaded_drone_waiting_and_others_do_not() {
        assert!(weather_refusal(&codes(&["DZ_GUST_AT_ZONE"])));
        assert!(weather_refusal(&codes(&["SEP_ROUTE_CONFLICT", "SEP_HUB_ZONE", "DZ_GUST_AT_ZONE"])), "with the hub's sequencing");
        assert!(weather_refusal(&codes(&["WX_GUST_LIMIT", "WX_WIND_LIMIT"])));
        assert!(weather_refusal(&codes(&["PAYLOAD_OVER_DERATED", "DZ_GUST_AT_ZONE"])), "the gust's derate of the payload");
        assert!(!weather_refusal(&codes(&["DZ_GUST_AT_ZONE", "PAYLOAD_OVER_MAX"])), "a refusal of the order itself is final");
        assert!(!weather_refusal(&codes(&["SEP_ROUTE_CONFLICT"])), "sequencing alone is not the weather's");
        assert!(!weather_refusal(&[]));
    }

    /// bd fleetmesh-sff: the fleet's watch under way reads the way a vehicle flies from where it is,
    /// the planner's waypoints round one of ours holding included, and how near another of ours
    /// holding comes to its next stretch of it.
    #[test]
    fn the_fleet_watch_reads_the_way_ahead_with_its_waypoints_and_how_near_one_holding_is() {
        let o = LonLat::new(-122.43, 37.80);
        let at = |e: f64, n: f64| fleetmesh_decide::geo::offset(o, e, n);
        // a waypoint 100 m north of the straight way east, then the zone 1 km east
        let (wp, zone) = (at(500.0, 100.0), at(1000.0, 0.0));
        // just set off: the waypoint is still ahead (remaining_route, made for a way from where it
        // set off, would cut it)
        let ahead = way_ahead(o, &[wp, zone]);
        assert_eq!(ahead, vec![o, wp, zone]);
        // past it: from where it is to the zone
        let past = at(700.0, 60.0);
        assert_eq!(way_ahead(past, &[wp, zone]), vec![past, zone]);
        // one point (a return home): from where it is to it
        assert_eq!(way_ahead(o, &[zone]), vec![o, zone]);
        // one holding on the straight way, 500 m east: the waypoint keeps it 100 m off
        let holder = at(500.0, 0.0);
        let near = near_way_m(&ahead, 2000.0, holder);
        assert!((near - 100.0).abs() < 3.0, "{near}");
        assert!(near_way_m(&[o, zone], 2000.0, holder) < 1.0, "straight, it flies over it");
        // only the stretch it reaches within the horizon: 300 m of it does not reach the holder
        assert!(near_way_m(&[o, zone], 300.0, holder) > 190.0);
    }
}

#[cfg(test)]
mod prices_tests {
    use super::*;

    fn repo() -> PathBuf {
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..")
    }

    fn parcel(priority: u8, mass_kg: f64, service: Option<&str>, due_named: bool) -> ParcelSpec {
        ParcelSpec {
            id: "p-0042".into(),
            from: "hub-marina".into(),
            to: "dz-city-04".into(),
            mass_kg,
            ready_s: 412.0,
            due_s: 2212.0,
            priority,
            class: "normal".into(),
            aboard: None,
            service: service.map(str::to_string),
            due_named,
            merchant: None,
            placed_s: None,
            prep_s: None,
        }
    }

    #[test]
    fn the_shipped_price_list_prices_a_job_by_its_class_distance_and_mass() {
        let prices = Prices::read(&repo().join("sim/prices.toml")).expect("parses").expect("sim/prices.toml");
        assert_eq!(prices.sha256.len(), 64);
        for c in ["standard", "urgent", "medical_emergency", "medical_resupply"] {
            assert!(prices.last_mile.contains_key(c), "{c}");
        }
        // base + per km x km + per kg x kg, to the cent (evaluation.md section 4.2)
        let (_, d) = prices.job(&parcel(1, 1.2, None, true), Some(1.84)).expect("standard");
        assert_eq!(d["class"], json!("standard"));
        assert_eq!(d["price_usd"], json!(6.15));
        assert_eq!(d["distance_km"], json!(1.84));
        assert_eq!((d["ordered_s"].as_f64(), d["due_s"].as_f64()), (Some(412.0), Some(2212.0)));
        assert_eq!(d["decay"], json!([[0.0, 1.0], [10800.0, 0.4]]));
        assert_eq!(d["late_is_harm"], json!(false));
        let (_, u) = prices.job(&parcel(2, 1.0, None, true), Some(2.0)).expect("urgent");
        assert_eq!((u["class"].as_str(), u["price_usd"].as_f64()), (Some("urgent"), Some(9.0)));
        assert_eq!(u["decay"], json!([[0.0, 1.0], [900.0, 0.5], [1800.0, 0.0]]));
        let (_, m) = prices.job(&parcel(3, 0.5, None, true), Some(3.0)).expect("medical");
        assert_eq!((m["class"].as_str(), m["price_usd"].as_f64()), (Some("medical_emergency"), Some(24.0)));
        assert_eq!(m["late_is_harm"], json!(true));
        // a class the scenario names wins over its priority; a place the run does not know is
        // priced without its distance, and says so
        let (_, r) = prices.job(&parcel(0, 2.0, Some("medical_resupply"), true), None).expect("resupply");
        assert_eq!((r["class"].as_str(), r["price_usd"].as_f64()), (Some("medical_resupply"), Some(24.0)));
        assert!(r["distance_km"].is_null() && r["note"].is_string(), "{r}");
        // with no due time of its own, a job is due its class's time after it was ordered
        let (_, n) = prices.job(&parcel(1, 1.0, None, false), Some(1.0)).expect("standard");
        assert_eq!(n["due_s"].as_f64(), Some(412.0 + 3600.0));
        assert!(prices.job(&parcel(1, 1.0, Some("caviar"), true), Some(1.0)).is_none());
        assert!(prices.covers(&[parcel(1, 1.0, Some("caviar"), true)]).is_err());
    }

    #[test]
    fn a_missing_price_list_is_no_prices_and_a_bad_one_is_refused() {
        let dir = std::env::temp_dir().join(format!("fleetmesh-prices-{}", std::process::id()));
        std::fs::create_dir_all(&dir).expect("dir");
        assert!(Prices::read(&dir.join("none.toml")).expect("not an error").is_none());
        let bad = dir.join("bad.toml");
        std::fs::write(&bad, "version = \"x\"\n[last_mile.standard]\nbase_usd = 5\nper_km_usd = 0.3\nper_kg_usd = 0.5\ndue_s = 3600\ndecay = [[600, 1.0]]\n").expect("write");
        assert!(Prices::read(&bad).is_err(), "decay must start at 0 s late");
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn a_seed_given_replaces_the_scenarios_own_for_its_demand() {
        let root = repo();
        let dir = root.join("sim/scenarios/harbour-city");
        let own = Scenario::load(&dir, &root, 0.25, None).expect("harbour-city");
        let other = Scenario::load(&dir, &root, 0.25, Some(7)).expect("harbour-city, seed 7");
        assert_eq!((own.seed, other.seed), (11, 7));
        assert_eq!(other.scale, 0.25);
        let draw = |s: &Scenario| s.parcels.iter().map(|p| (p.from.clone(), p.to.clone(), p.ready_s)).collect::<Vec<_>>();
        assert_ne!(draw(&own), draw(&other), "another seed draws other demand");
        let again = Scenario::load(&dir, &root, 0.25, Some(7)).expect("again");
        assert_eq!(draw(&other), draw(&again), "the same seed draws the same demand");
        assert!(own.parcels.iter().all(|p| p.due_named), "every harbour-city parcel has its due time");
    }

    #[test]
    fn a_commitment_is_logged_with_its_job_and_drawn_from_its_own_stream() {
        let prices = Prices::read(&repo().join("sim/prices.toml")).expect("parses").expect("sim/prices.toml");
        // a connection: void one second late, a rebooking when missed, its cut-off for rules 22
        let (_, c) = prices.job(&parcel(1, 1.0, Some("connection"), true), Some(2.0)).expect("connection");
        assert_eq!(c["commitment"]["name"], json!("connection"));
        assert_eq!(c["commitment"]["cut_off"], json!(true));
        assert_eq!(c["commitment"]["miss_after_s"].as_f64(), Some(0.0));
        assert!(c["commitment"]["miss_usd"].as_f64().is_some_and(|v| v > 0.0), "{c}");
        let terms = JobTerms::from_job(&c);
        assert!(terms.cut_off && (terms.stake_usd() - (terms.price_usd + terms.miss_usd)).abs() < 1e-9);
        let card = terms.stake_json("p-0042", 412.0 + 600.0);
        assert_eq!(card["minutes_left"].as_f64(), Some(20.0));
        assert!(card["line"].as_str().is_some_and(|l| l.contains("cut-off")), "{card}");
        // a class with no commitment logs none: its job event is as before
        let (_, r) = prices.job(&parcel(0, 2.0, Some("medical_resupply"), true), Some(1.0)).expect("resupply");
        assert!(r.get("commitment").is_none(), "{r}");
        // a lateness charge needs its cap
        let dir = std::env::temp_dir().join(format!("fleetmesh-commit-{}", std::process::id()));
        std::fs::create_dir_all(&dir).expect("dir");
        let bad = dir.join("bad.toml");
        std::fs::write(&bad, "version = \"x\"\n[last_mile.standard]\nbase_usd = 5\nper_km_usd = 0.3\nper_kg_usd = 0.5\ndue_s = 3600\ndecay = [[0, 1.0]]\nlate_usd_per_min = 1.0\n").expect("write");
        assert!(Prices::read(&bad).is_err(), "a lateness charge with no cap");
        let _ = std::fs::remove_dir_all(&dir);
        // harbour-city draws its commitments from a stream of their own: the parcels are the
        // same draws with them as without (times, hubs, zones, masses, priorities)
        let root = repo();
        let src = root.join("sim/scenarios/harbour-city");
        let sc = Scenario::load(&src, &root, 1.0, Some(12)).expect("harbour-city");
        let drawn: Vec<&ParcelSpec> = sc.parcels.iter().filter(|p| matches!(p.service.as_deref(), Some("connection" | "booked_window"))).collect();
        assert!(!drawn.is_empty(), "some parcels are drawn as commitments");
        assert!(drawn.iter().all(|p| p.priority < 3 && p.from != "hub-pier-dock"), "never a medical parcel nor a boat's");
        assert!(prices.covers(&sc.parcels).is_ok());
        let plain = dir.join("plain");
        std::fs::create_dir_all(&plain).expect("dir");
        for f in ["scenario.toml", "events.toml"] {
            std::fs::copy(src.join(f), plain.join(f)).expect("copy");
        }
        let text = std::fs::read_to_string(src.join("dispatch.toml")).expect("dispatch");
        let cut = text.find("[demand.commitments]").expect("commitments");
        let rest = &text[cut..];
        let end = rest.find("\n\n").unwrap_or(rest.len());
        std::fs::write(plain.join("dispatch.toml"), format!("{}{}", &text[..cut], &rest[end..])).expect("write");
        let without = Scenario::load(&plain, &root, 1.0, Some(12)).expect("without commitments");
        let key = |s: &Scenario| s.parcels.iter().map(|p| (p.id.clone(), p.from.clone(), p.to.clone(), p.ready_s, p.mass_kg, p.priority)).collect::<Vec<_>>();
        assert_eq!(key(&sc), key(&without));
        assert!(without.parcels.iter().all(|p| p.service.is_none()));
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn rules_26_keys_the_bridges_own_draws_by_whole_words() {
        // the old key gave two drop zones one busy pattern; the new one parts them, and reads
        // the same name the same way
        assert_eq!(hash_str(11, "dz-wind-03"), hash_str(11, "dz-wind-10"));
        assert_ne!(hash_words(11, "dz-wind-03"), hash_words(11, "dz-wind-10"));
        assert_eq!(hash_words(11, "demand"), stream_seed(11, "demand", true));
        assert_eq!(hash_str(11, "demand"), stream_seed(11, "demand", false));
        let names: Vec<String> = (1..=40).map(|i| format!("dz-wind-{i:02}")).chain((1..=300).map(|i| i.to_string())).collect();
        let keys: BTreeSet<u64> = names.iter().map(|n| hash_words(11, n)).collect();
        assert_eq!(keys.len(), names.len(), "no two names share a stream");
        // a sound pack reads what its gauge implies; a weak one (half its rating, a quarter drawn)
        // reads well under it
        let sound = super::super::controls::pack_v_expected(75.0, 20.0);
        assert!((sound - (12.0 * (3.3 + 0.85 * 0.75) - 0.72)).abs() < 1e-9);
        let weak_soc = (0.5 - 0.25) / 0.5;
        let weak_v = 12.0 * (3.3 + 0.85 * weak_soc) - 0.72;
        assert!(sound - weak_v > super::super::controls::PACK_LOW_V, "{sound} against {weak_v}");
    }

    #[test]
    fn the_class_comes_from_the_priority_unless_named() {
        assert_eq!(service_class(0, None), "standard");
        assert_eq!(service_class(1, None), "standard");
        assert_eq!(service_class(2, None), "urgent");
        assert_eq!(service_class(3, None), "medical_emergency");
        assert_eq!(service_class(3, Some("medical_resupply")), "medical_resupply");
    }
}
