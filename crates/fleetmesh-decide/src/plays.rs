//! Rules 8 ([`crate::rules::PLAYS_SINCE`], docs/design/incidents.md): a person's standing decision
//! for a pattern, a play. Where one cause makes many held orders alike (gusts over the drones'
//! soft limit at one hub), the person answers the pattern once instead of each order:
//!
//! - a **ground stop** at a hub: no agent's pickup or delivery leaves it without a person; from
//!   rules 9 ([`crate::rules::GROUND_STOP_RECALL_SINCE`]) one adopted with `recall` also brings
//!   the hub's vehicles in the air home (the bridge's dispatcher, by returns decided as any is);
//! - **within limits**: an order held only for the codes the play names, whose trip, parcel and
//!   battery are within its limits, goes as the person decided.
//!
//! - from rules 25 ([`crate::rules::FAULT_DECISIONS_SINCE`]): a **closure** (a keep-out round a
//!   place the person publishes, which the bridge adds to the area set the checks read), a
//!   **stand-down** (no agent's pickup or delivery for the vehicles it names: a platform's software
//!   release or a pack batch, until inspected) and a **divert** (a hub's waiting parcels and the
//!   vehicles based there go to another hub or to ground couriers, by the bridge's dispatcher).
//!
//! A parcel at or above the play's `except_priority` is outside it: its order is decided as if there
//! were no play, so an urgent parcel still asks the person. Only a person adopts a play
//! (`play.adopted`, with their session); it ends when the bridge's end condition clears, when a
//! person lifts it, or at its `until_t`. The engine fills the plays in force into each decision's
//! inputs ([`crate::WorldSnapshot::plays`]) and [`route`] reads them; replay checks that each
//! decision read exactly the plays in force and re-derives its routing.

use serde::{Deserialize, Serialize};

use crate::geo::{LonLat, haversine_m};
use crate::ids::{OperatorId, Uid};
use crate::intent::{IntentSpec, Task, TaskKind};
use crate::policy::{PolicyDecision, Tier};
use crate::rules::{CheckResult, Outcome};
use crate::time::Time;
use crate::world::WorldSnapshot;

/// What a play does.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PlayKind {
    /// No agent's pickup or delivery leaves the hub without a person.
    GroundStop,
    /// An order held only for the play's codes, within its limits, goes as the person decided.
    Limits,
    /// Rules 25: a keep-out round a place (its `area`), published by the person: the bridge adds
    /// it to the area set, so routes are planned round it, and one already flying into it is held.
    Closure,
    /// Rules 25: the vehicles it names (`uids`: a platform's release or a pack batch, `scope` in
    /// words) take no agent's pickup or delivery without a person until it is lifted.
    StandDown,
    /// Rules 25: the hub's waiting parcels and the vehicles based there go `to` another hub, or
    /// to ground couriers (`to = "courier"`).
    Divert,
}

impl PlayKind {
    pub fn as_str(self) -> &'static str {
        match self {
            PlayKind::GroundStop => "ground_stop",
            PlayKind::Limits => "limits",
            PlayKind::Closure => "closure",
            PlayKind::StandDown => "stand_down",
            PlayKind::Divert => "divert",
        }
    }

    /// Whether only rules 25 or newer take it.
    pub fn since_rules_25(self) -> bool {
        matches!(self, PlayKind::Closure | PlayKind::StandDown | PlayKind::Divert)
    }
}

/// Rules 25: a closure's area: a circle round a place, and its name in words.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PlayArea {
    pub lat: f64,
    pub lon: f64,
    pub radius_m: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
}

/// A limits play's bounds; one left out does not bound.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct PlayLimits {
    /// The parcel's trip: from the vehicle (or the hub it is picked up at) to its drop zone, m.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_trip_m: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_mass_kg: Option<f64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub min_battery_pct: Option<f64>,
    /// Rules 38 ([`crate::rules::ZONE_GUST_EXPOSURE_SINCE`]): the most gust near the ground at
    /// the order's drop zone, m/s (the area's gust by the zone's exposure).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub max_zone_gust_mps: Option<f64>,
}

impl PlayLimits {
    pub fn is_empty(&self) -> bool {
        self.max_trip_m.is_none() && self.max_mass_kg.is_none() && self.min_battery_pct.is_none() && self.max_zone_gust_mps.is_none()
    }
}

/// A play in force, as adopted.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Play {
    pub id: u64,
    pub kind: PlayKind,
    /// The hub whose departures it answers.
    pub hub: String,
    /// A limits play: the held codes it answers (each among the policy's `[plays] codes`).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub codes: Vec<String>,
    #[serde(default, skip_serializing_if = "PlayLimits::is_empty")]
    pub limits: PlayLimits,
    /// Parcels at or above this priority are outside the play (an urgent one still asks).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub except_priority: Option<u8>,
    /// When it ends at the latest.
    pub until_t: Time,
    /// Its end condition in words, as the bridge watches it ("gusts under 11 m/s for 5 min").
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub lifts: Option<String>,
    /// Rules 9: a ground stop that brings the hub's vehicles in the air home as well (absent:
    /// departures only, as under rules 8).
    #[serde(default, skip_serializing_if = "is_false")]
    pub recall: bool,
    /// Rules 25: a closure's area.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub area: Option<PlayArea>,
    /// Rules 25: a stand-down's vehicles.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub uids: Vec<Uid>,
    /// Rules 25: what a stand-down is of, in words ("delivery_drone release 4.2.1").
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub scope: Option<String>,
    /// Rules 25: where a divert sends the hub's parcels and vehicles: another hub, or `courier`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub to: Option<String>,
    /// The person who adopted it.
    pub by: OperatorId,
}

impl Play {
    /// Whether it carries anything only rules 25 or newer log (rules markers).
    pub fn rules_25(&self) -> bool {
        self.kind.since_rules_25() || self.area.is_some() || !self.uids.is_empty() || self.scope.is_some() || self.to.is_some()
    }
}

fn is_false(b: &bool) -> bool {
    !*b
}

/// What a person asks for: the engine gives the play its id, its operator and its `until_t`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PlayRequest {
    pub kind: PlayKind,
    pub hub: String,
    #[serde(default)]
    pub codes: Vec<String>,
    #[serde(default)]
    pub limits: PlayLimits,
    #[serde(default)]
    pub except_priority: Option<u8>,
    /// How long at most, s (at most `[plays] max_s`).
    pub for_s: u32,
    #[serde(default)]
    pub lifts: Option<String>,
    /// Rules 9: a ground stop that brings the hub's vehicles in the air home as well.
    #[serde(default)]
    pub recall: bool,
    /// Rules 25: a closure's area.
    #[serde(default)]
    pub area: Option<PlayArea>,
    /// Rules 25: a stand-down's vehicles.
    #[serde(default)]
    pub uids: Vec<Uid>,
    /// Rules 25: what a stand-down is of, in words.
    #[serde(default)]
    pub scope: Option<String>,
    /// Rules 25: a divert's destination: another hub, or `courier`.
    #[serde(default)]
    pub to: Option<String>,
}

/// The farthest a closure reaches round its place, m.
pub const CLOSURE_MAX_M: f64 = 5_000.0;

/// `[plays]` in the policy file (rules 8, policy schema 5). Absent: no play may be adopted.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PlaysPolicy {
    /// The held codes a limits play may answer: soft-band holds a person may decide for a pattern
    /// (never a refusal: a play sends nothing the checks refuse).
    pub codes: Vec<String>,
    /// A play's longest life, s.
    pub max_s: u32,
    /// Rules 27 ([`crate::rules::PATTERN_LIMITS_SINCE`], policy schema 11): whether a person may
    /// answer marginal-visibility holds ([`VISIBILITY_MARGINAL`]) as a group, with one limits play
    /// (absent: yes, as `codes` says). False: a limits play may not name it, and each such hold is
    /// decided on its own. A pending decision of the maintainer's (docs/design/disruptions.md
    /// section 8), kept as a named value a study can turn off.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub visibility_as_group: Option<bool>,
    /// Rules 28 ([`crate::rules::ALERT_CONTROLS_SINCE`]): a stand-down's longest life, s (absent:
    /// `max_s`, as every play's). A stand-down for a fault lasts until its vehicles are inspected,
    /// which a ground stop's hour does not cover.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub stand_down_max_s: Option<u32>,
    /// Rules 28 ([`crate::rules::STAND_DOWN_SCOPE_SINCE`]): how a stand-down ends by inspection,
    /// and how wide the bridge offers one (absent: as under rules 27, until a person lifts it).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub stand_down: Option<StandDownScope>,
}

/// Rules 28 ([`crate::rules::STAND_DOWN_SCOPE_SINCE`], `[plays.stand_down]`): a stand-down scoped
/// to the evidence and ended by inspection. Judgement figures, each a study can vary.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct StandDownScope {
    /// A hub crew's inspection of a stood-down vehicle on the ground (motors, ESCs, airframe, its
    /// logs), s; then it is released from the stand-down.
    pub inspect_s: u32,
    /// The stand-down offered on a single down: it recalls nothing (those out finish their trip and
    /// are inspected when they land), and lapses after this, s.
    pub first_max_s: u32,
    /// A second down of the same release or airframe batch within this of the first widens the
    /// offer: those out come home now, until a person lifts it, s.
    pub widen_within_s: u32,
}

impl StandDownScope {
    pub fn validate(&self) -> Result<(), String> {
        if !(60..=86_400).contains(&self.inspect_s) {
            return Err("plays.stand_down.inspect_s must be 60 to 86400".into());
        }
        if !(300..=86_400).contains(&self.first_max_s) {
            return Err("plays.stand_down.first_max_s must be 300 to 86400".into());
        }
        if !(60..=604_800).contains(&self.widen_within_s) {
            return Err("plays.stand_down.widen_within_s must be 60 to 604800".into());
        }
        Ok(())
    }
}

/// The hold for visibility in the marginal band (over the hard limit, under the soft one).
pub const VISIBILITY_MARGINAL: &str = "WX_VISIBILITY_MARGINAL";

impl PlaysPolicy {
    /// Why a request is refused under this policy, if it is.
    pub fn refuse(&self, r: &PlayRequest) -> Option<String> {
        if r.hub.trim().is_empty() {
            return Some("a play names its hub".into());
        }
        let (max, key) = match (r.kind, self.stand_down_max_s) {
            (PlayKind::StandDown, Some(m)) => (m, "stand_down_max_s"),
            _ => (self.max_s, "max_s"),
        };
        if r.for_s == 0 || r.for_s > max {
            return Some(format!("a play lasts 1 to {max} s ([plays] {key}), not {}", r.for_s));
        }
        let extras = r.area.is_some() || !r.uids.is_empty() || r.scope.is_some() || r.to.is_some();
        if !matches!(r.kind, PlayKind::GroundStop | PlayKind::StandDown) && r.recall {
            return Some("only a ground stop or a stand-down brings vehicles home (recall)".into());
        }
        match r.kind {
            PlayKind::GroundStop => {
                if !r.codes.is_empty() || !r.limits.is_empty() || extras {
                    return Some("a ground stop takes no codes, limits, area, vehicles or destination".into());
                }
            }
            PlayKind::Closure => {
                if !r.codes.is_empty() || !r.limits.is_empty() || !r.uids.is_empty() || r.to.is_some() {
                    return Some("a closure takes an area and nothing else".into());
                }
                let Some(a) = &r.area else { return Some("a closure names its area (a circle: lat, lon, radius_m)".into()) };
                if !(a.lat.is_finite() && a.lon.is_finite() && (-90.0..=90.0).contains(&a.lat) && (-180.0..=180.0).contains(&a.lon)) {
                    return Some("a closure's centre is a latitude and a longitude".into());
                }
                if !(a.radius_m.is_finite() && a.radius_m > 0.0 && a.radius_m <= CLOSURE_MAX_M) {
                    return Some(format!("a closure's radius is above 0 and at most {CLOSURE_MAX_M} m"));
                }
            }
            PlayKind::StandDown => {
                if !r.codes.is_empty() || !r.limits.is_empty() || r.area.is_some() || r.to.is_some() {
                    return Some("a stand-down takes its vehicles and nothing else".into());
                }
                if r.uids.is_empty() {
                    return Some("a stand-down names its vehicles".into());
                }
            }
            PlayKind::Divert => {
                if !r.codes.is_empty() || !r.limits.is_empty() || r.area.is_some() || !r.uids.is_empty() {
                    return Some("a divert takes where to and nothing else".into());
                }
                match r.to.as_deref().map(str::trim) {
                    None | Some("") => return Some("a divert names where to: another hub, or courier".into()),
                    Some(t) if t == r.hub => return Some("a divert goes to another hub than its own".into()),
                    _ => {}
                }
            }
            PlayKind::Limits => {
                if extras {
                    return Some("a limits play takes no area, vehicles or destination".into());
                }
                if r.codes.is_empty() {
                    return Some("a limits play names the held codes it answers".into());
                }
                if let Some(c) = r.codes.iter().find(|c| !self.codes.contains(c)) {
                    return Some(format!("{c} is not among the codes a play may answer ([plays] codes: {:?})", self.codes));
                }
                if self.visibility_as_group == Some(false) && r.codes.iter().any(|c| c == VISIBILITY_MARGINAL) {
                    return Some(format!("{VISIBILITY_MARGINAL} is decided hold by hold here ([plays] visibility_as_group = false)"));
                }
                if r.limits.is_empty() {
                    return Some("a limits play names its limits (trip, mass or battery)".into());
                }
                let bad = |v: Option<f64>| v.is_some_and(|x| !x.is_finite() || x < 0.0);
                if bad(r.limits.max_trip_m) || bad(r.limits.max_mass_kg) || bad(r.limits.min_battery_pct) || bad(r.limits.max_zone_gust_mps) || r.limits.min_battery_pct.is_some_and(|b| b > 100.0) {
                    return Some("a limit is a finite number, 0 or more (a battery 100% at most)".into());
                }
            }
        }
        None
    }
}

/// The plays in force at `t`: adopted, not ended, before their `until_t`.
pub fn in_force(plays: &[Play], t: Time) -> Vec<Play> {
    plays.iter().filter(|p| t < p.until_t).cloned().collect()
}

/// How far from a hub's centre a vehicle is at it: the larger of three times its radius and
/// 150 m (as the bridge's catchment).
fn catchment_m(radius_m: f64) -> f64 {
    (radius_m * 3.0).max(150.0)
}

/// Whether `spec` is a departure from `hub`: a pickup at it, or a delivery whose vehicles are all
/// at it.
pub fn departs_from(spec: &IntentSpec, world: &WorldSnapshot, hub: &str) -> bool {
    let Some(di) = world.delivery.as_ref() else { return false };
    let Some(h) = di.places.hubs.get(hub) else { return false };
    match &spec.task {
        Task::Pickup { site, .. } => site.id.as_deref() == Some(hub),
        Task::Deliver { .. } => {
            !spec.uids.is_empty()
                && spec.uids.iter().all(|u| {
                    world
                        .vehicles
                        .get(u)
                        .and_then(|v| v.position.as_ref())
                        .is_some_and(|p| haversine_m(p.value, LonLat::new(h.lon, h.lat)) <= catchment_m(h.radius_m))
                })
        }
        _ => false,
    }
}

fn parcel_of(spec: &IntentSpec) -> Option<&str> {
    match &spec.task {
        Task::Pickup { parcel, .. } | Task::Deliver { parcel, .. } => Some(parcel),
        _ => None,
    }
}

/// Whether the order's parcel is outside the play: at or above its `except_priority`.
pub fn excepted(p: &Play, spec: &IntentSpec, world: &WorldSnapshot) -> bool {
    let Some(min) = p.except_priority else { return false };
    let prio = parcel_of(spec).and_then(|id| world.delivery.as_ref()?.parcels.get(id)).and_then(|f| f.priority);
    prio.is_some_and(|x| x >= min)
}

/// What a limits play reads of an order.
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct OrderFacts {
    pub trip_m: Option<f64>,
    pub mass_kg: Option<f64>,
    pub battery_pct: Option<f64>,
    /// The gust near the ground at its drop zone, m/s (the nearest fresh sample's, by the zone's
    /// exposure).
    pub zone_gust_mps: Option<f64>,
}

/// The gust near the ground at a drop zone as the world's weather samples say it: the nearest
/// sample's gust by the zone's exposure. None with no sample.
pub fn zone_gust(zone: &crate::delivery::DropZone, wx: &[crate::delivery::WxFact]) -> Option<f64> {
    let at = zone.at();
    wx.iter()
        .min_by(|a, b| haversine_m(at, a.at).total_cmp(&haversine_m(at, b.at)))
        .map(|s| s.gust_mps * zone.gust_exposure.filter(|f| f.is_finite() && *f >= 0.0).unwrap_or(1.0))
}

/// What a limits play reads of an order: its trip, its parcel's mass, its vehicles' lowest
/// battery, the gust at its drop zone. None where the inputs do not say.
pub fn order_facts(spec: &IntentSpec, world: &WorldSnapshot) -> OrderFacts {
    let di = world.delivery.as_ref();
    let parcel = parcel_of(spec).and_then(|id| di?.parcels.get(id));
    let mass = parcel.and_then(|f| f.mass_kg);
    let battery = spec
        .uids
        .iter()
        .map(|u| world.vehicles.get(u).and_then(|v| v.battery_pct.as_ref()).map(|f| f.value))
        .collect::<Option<Vec<f64>>>()
        .and_then(|b| b.into_iter().reduce(f64::min));
    let zone_at = |id: &str| di.and_then(|d| d.places.drop_zones.get(id)).map(|z| z.at());
    let to_zone = match &spec.task {
        Task::Deliver { drop_zone, .. } => Some(drop_zone.as_str()),
        Task::Pickup { .. } => parcel.and_then(|f| f.to.as_deref()),
        _ => None,
    };
    let zone_gust_mps = to_zone.and_then(|id| di?.places.drop_zones.get(id)).and_then(|z| zone_gust(z, &di?.weather));
    let trip = match &spec.task {
        Task::Deliver { at, .. } => spec
            .uids
            .first()
            .and_then(|u| world.vehicles.get(u))
            .and_then(|v| v.position.as_ref())
            .map(|p| haversine_m(p.value, *at)),
        Task::Pickup { site, .. } => {
            parcel.and_then(|f| f.to.as_deref()).and_then(zone_at).map(|z| haversine_m(site.at, z))
        }
        _ => None,
    };
    OrderFacts { trip_m: trip, mass_kg: mass, battery_pct: battery, zone_gust_mps }
}

/// Whether the order is within a limits play's limits: every limit it names is met, by facts the
/// inputs give (a fact they do not give meets no limit).
pub fn within(l: &PlayLimits, f: OrderFacts) -> bool {
    l.max_trip_m.is_none_or(|m| f.trip_m.is_some_and(|t| t <= m))
        && l.max_mass_kg.is_none_or(|m| f.mass_kg.is_some_and(|x| x <= m))
        && l.min_battery_pct.is_none_or(|m| f.battery_pct.is_some_and(|b| b >= m))
        && l.max_zone_gust_mps.is_none_or(|m| f.zone_gust_mps.is_some_and(|g| g <= m))
}

/// A limits play's word on an order the policy file sent to a person because a check held it
/// (`(hold)`, with `checks` its checks' results): one in force sends it when it is a departure from
/// the play's hub, held only for the play's codes and within its limits (`(play)`). An order for a
/// parcel the play excepts is left to the person.
pub fn route_limits(spec: &IntentSpec, world: &WorldSnapshot, checks: &[CheckResult], d: &mut PolicyDecision) {
    if world.plays.is_empty() || d.rule != "(hold)" || !matches!(spec.kind(), TaskKind::Pickup | TaskKind::Deliver) {
        return;
    }
    if checks.iter().any(|r| r.outcome == Outcome::Fail) {
        return;
    }
    let held: Vec<&str> = checks.iter().filter(|r| r.outcome == Outcome::Hold).flat_map(|r| r.codes.iter().map(String::as_str)).collect();
    if held.is_empty() {
        return;
    }
    for p in world.plays.iter().filter(|p| p.kind == PlayKind::Limits) {
        if held.iter().all(|c| p.codes.iter().any(|x| x == c))
            && departs_from(spec, world, &p.hub)
            && !excepted(p, spec, world)
            && within(&p.limits, order_facts(spec, world))
        {
            d.tier = Tier::Auto;
            d.rule = "(play)".into();
            d.reason = format!("play {} by {}: held only for {} and within its limits, it goes as the person decided", p.id, p.by, held.join(", "));
            d.submitter_authorizes = false;
            return;
        }
    }
}

/// Rules 27 ([`crate::rules::PATTERN_LIMITS_SINCE`]): the limits play in force (`world.plays`) that
/// would send a pickup or delivery held for `held` once what automation waits out (`waited_out`)
/// has cleared: a departure from its hub, not excepted, within its limits, at least one held code
/// among its codes and every other one waited out. The bridge's dispatcher reads it to wait such an
/// order out instead of asking the person, and to have a newly adopted play answer the orders of
/// its pattern already waiting; the engine still routes the order by [`route_limits`] when only the
/// play's codes hold it.
pub fn limits_cover<'a>(spec: &IntentSpec, world: &'a WorldSnapshot, held: &[String], waited_out: impl Fn(&str) -> bool) -> Option<&'a Play> {
    if !matches!(spec.kind(), TaskKind::Pickup | TaskKind::Deliver) || held.is_empty() {
        return None;
    }
    world.plays.iter().filter(|p| p.kind == PlayKind::Limits).find(|p| {
        held.iter().any(|c| p.codes.contains(c))
            && held.iter().all(|c| p.codes.contains(c) || waited_out(c))
            && departs_from(spec, world, &p.hub)
            && !excepted(p, spec, world)
            && within(&p.limits, order_facts(spec, world))
    })
}

/// Rules 25: a stand-down's word on an order the policy routed as `d`: an agent's pickup or
/// delivery for a vehicle a stand-down names goes to a person (`(stand down)`), whatever `d`
/// said. A parcel the play excepts changes nothing: the vehicle is what is stood down.
pub fn route_stand_down(spec: &IntentSpec, world: &WorldSnapshot, d: &mut PolicyDecision) {
    if world.plays.is_empty() || !spec.source.is_agent() || !matches!(spec.kind(), TaskKind::Pickup | TaskKind::Deliver) {
        return;
    }
    if let Some(p) = world.plays.iter().find(|p| p.kind == PlayKind::StandDown && spec.uids.iter().any(|u| p.uids.contains(u))) {
        d.tier = Tier::Human;
        d.rule = "(stand down)".into();
        d.reason = format!(
            "play {} by {}: {} stood down until inspected: no agent's pickup or delivery for it without a person",
            p.id,
            p.by,
            p.scope.as_deref().unwrap_or("the vehicle")
        );
        d.submitter_authorizes = false;
    }
}

/// A ground stop's word on an order the policy routed as `d`: an agent's pickup or delivery
/// leaving a hub under a ground stop goes to a person (`(ground stop)`), whatever `d` said; one
/// for a parcel the play excepts is left as `d` said.
pub fn route_ground_stop(spec: &IntentSpec, world: &WorldSnapshot, d: &mut PolicyDecision) {
    if world.plays.is_empty() || !spec.source.is_agent() || !matches!(spec.kind(), TaskKind::Pickup | TaskKind::Deliver) {
        return;
    }
    if let Some(p) = world.plays.iter().find(|p| p.kind == PlayKind::GroundStop && departs_from(spec, world, &p.hub) && !excepted(p, spec, world)) {
        d.tier = Tier::Human;
        d.rule = "(ground stop)".into();
        d.reason = format!("play {} by {}: a ground stop at {}: no agent's departure leaves it without a person", p.id, p.by, p.hub);
        d.submitter_authorizes = false;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn policy() -> PlaysPolicy {
        PlaysPolicy { codes: vec!["WX_GUST_LIMIT_MARGINAL".into(), VISIBILITY_MARGINAL.into()], max_s: 3600, visibility_as_group: None, stand_down_max_s: None, stand_down: None }
    }

    #[test]
    fn marginal_visibility_is_answered_as_a_group_unless_the_policy_says_not() {
        let limits = PlayLimits { max_trip_m: Some(4000.0), ..PlayLimits::default() };
        let ask = PlayRequest { codes: vec![VISIBILITY_MARGINAL.into()], limits, ..req(PlayKind::Limits) };
        assert_eq!(policy().refuse(&ask), None, "absent: as [plays] codes says");
        assert_eq!(PlaysPolicy { visibility_as_group: Some(true), ..policy() }.refuse(&ask), None);
        let off = PlaysPolicy { visibility_as_group: Some(false), ..policy() };
        assert!(off.refuse(&ask).is_some_and(|w| w.contains("visibility_as_group")));
        let gust = PlayRequest { codes: vec!["WX_GUST_LIMIT_MARGINAL".into()], ..ask };
        assert_eq!(off.refuse(&gust), None, "the switch is about visibility alone");
    }

    fn req(kind: PlayKind) -> PlayRequest {
        PlayRequest { kind, hub: "hub-crissy".into(), codes: vec![], limits: PlayLimits::default(), except_priority: Some(3), for_s: 1800, lifts: None, recall: false, area: None, uids: vec![], scope: None, to: None }
    }

    #[test]
    fn the_rules_25_plays_take_what_they_need_and_nothing_else() {
        let p = policy();
        let area = Some(PlayArea { lat: 37.8088, lon: -122.4615, radius_m: 300.0, name: Some("round DRONE 1".into()) });
        assert_eq!(p.refuse(&PlayRequest { area: area.clone(), ..req(PlayKind::Closure) }), None);
        assert!(p.refuse(&req(PlayKind::Closure)).is_some(), "a closure names its area");
        assert!(p.refuse(&PlayRequest { area: Some(PlayArea { radius_m: 9000.0, ..area.clone().expect("an area") }), ..req(PlayKind::Closure) }).is_some(), "too wide");
        assert!(p.refuse(&PlayRequest { area: area.clone(), ..req(PlayKind::GroundStop) }).is_some(), "a ground stop takes no area");
        let uids = vec![Uid::new("1"), Uid::new("3")];
        assert_eq!(p.refuse(&PlayRequest { uids: uids.clone(), scope: Some("delivery_drone release 4.2.1".into()), recall: true, ..req(PlayKind::StandDown) }), None);
        assert!(p.refuse(&req(PlayKind::StandDown)).is_some(), "a stand-down names its vehicles");
        assert_eq!(p.refuse(&PlayRequest { to: Some("hub-marina".into()), ..req(PlayKind::Divert) }), None);
        assert_eq!(p.refuse(&PlayRequest { to: Some("courier".into()), ..req(PlayKind::Divert) }), None);
        assert!(p.refuse(&PlayRequest { to: Some("hub-crissy".into()), ..req(PlayKind::Divert) }).is_some(), "not to itself");
        assert!(p.refuse(&PlayRequest { to: Some("hub-marina".into()), recall: true, ..req(PlayKind::Divert) }).is_some(), "a divert recalls nothing");
        assert!(PlayKind::Closure.since_rules_25() && !PlayKind::GroundStop.since_rules_25());
    }

    #[test]
    fn a_request_is_refused_outside_the_policy() {
        let p = policy();
        assert_eq!(p.refuse(&req(PlayKind::GroundStop)), None);
        assert!(p.refuse(&PlayRequest { for_s: 7200, ..req(PlayKind::GroundStop) }).is_some(), "longer than max_s");
        assert!(p.refuse(&req(PlayKind::Limits)).is_some(), "a limits play names its codes");
        let limits = PlayLimits { max_trip_m: Some(1500.0), max_mass_kg: Some(1.0), min_battery_pct: Some(60.0), max_zone_gust_mps: None };
        let ok = PlayRequest { codes: vec!["WX_GUST_LIMIT_MARGINAL".into()], limits: limits.clone(), ..req(PlayKind::Limits) };
        assert_eq!(p.refuse(&ok), None);
        assert!(p.refuse(&PlayRequest { recall: true, ..ok.clone() }).is_some(), "only a ground stop recalls");
        assert_eq!(p.refuse(&PlayRequest { recall: true, ..req(PlayKind::GroundStop) }), None);
        assert!(p.refuse(&PlayRequest { codes: vec!["WX_GUST_LIMIT".into()], ..ok.clone() }).is_some(), "a refusal's code is never a play's");
        assert!(p.refuse(&PlayRequest { limits: PlayLimits::default(), ..ok.clone() }).is_some(), "limits named");
        assert!(p.refuse(&PlayRequest { limits: PlayLimits { min_battery_pct: Some(120.0), ..limits }, ..ok }).is_some());
    }

    #[test]
    fn within_its_limits_means_every_named_limit_met_by_a_known_fact() {
        let l = PlayLimits { max_trip_m: Some(1500.0), max_mass_kg: Some(1.0), min_battery_pct: Some(60.0), max_zone_gust_mps: None };
        let f = |trip_m, mass_kg, battery_pct| OrderFacts { trip_m, mass_kg, battery_pct, zone_gust_mps: None };
        assert!(within(&l, f(Some(900.0), Some(0.8), Some(90.0))));
        assert!(!within(&l, f(Some(1600.0), Some(0.8), Some(90.0))), "too far");
        assert!(!within(&l, f(Some(900.0), None, Some(90.0))), "a mass not known meets no limit");
        assert!(within(&PlayLimits { max_trip_m: Some(1500.0), ..PlayLimits::default() }, f(Some(900.0), None, None)), "one named, one checked");
        // rules 38: the gust at the order's drop zone
        let g = PlayLimits { max_zone_gust_mps: Some(8.0), ..PlayLimits::default() };
        assert!(within(&g, OrderFacts { zone_gust_mps: Some(7.2), ..OrderFacts::default() }), "a sheltered zone");
        assert!(!within(&g, OrderFacts { zone_gust_mps: Some(12.0), ..OrderFacts::default() }), "an exposed one");
        assert!(!within(&g, OrderFacts::default()), "a gust not known meets no limit");
    }
}
