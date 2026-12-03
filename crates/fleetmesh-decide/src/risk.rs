//! Rules 11 ([`crate::rules::RISK_CLASS_SINCE`]): who is at risk from an order
//! (docs/design/risk-matrix.md section 3). Each order gets a class, the highest that applies:
//!
//! - `passengers`: people carried for the trip on one of its vehicles (the vehicle's reported
//!   `passengers`, or a platform with `seats` whose vehicle reported no count: not known is
//!   never none).
//! - `people_near`: a crew aboard (the catalog's `crew`), a vehicle on a street (every ground
//!   vehicle: the roads are not modelled), a vehicle over a `populated` area now or a route that
//!   crosses one, or dangerous goods (a `hazmat` parcel) aboard or named by the order. What
//!   cannot be shown clear of people counts here too: a vehicle with no facts, no area set, a
//!   route that cannot be placed.
//! - `cargo_only`: none of these.
//!
//! The class is derived from the decision's inputs alone, so replay derives it again from the
//! logged inputs. The check logs it with the counts behind it (`check.result.risk`); the card and
//! the harm report read the counts, and the routing (the matrix, section 4) will read the class
//! only.

use std::collections::BTreeSet;

use serde::{Deserialize, Serialize};

use crate::areas::{Area, AreaKind};
use crate::catalog::Domain;
use crate::delivery::ParcelState;
use crate::geo::LonLat;
use crate::ids::Uid;
use crate::intent::{IntentSpec, Task};
use crate::route::{along, route_for};
use crate::rules::RulesConfig;
use crate::world::WorldSnapshot;

/// Who is at risk from an order, lowest first: the order of the variants is the order of
/// precedence (the highest that applies wins).
#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RiskClass {
    /// No one aboard, beneath or around.
    CargoOnly,
    /// A crew aboard, people beneath or around, or dangerous goods aboard.
    PeopleNear,
    /// People carried for the trip.
    Passengers,
}

impl RiskClass {
    pub fn as_str(self) -> &'static str {
        match self {
            RiskClass::CargoOnly => "cargo_only",
            RiskClass::PeopleNear => "people_near",
            RiskClass::Passengers => "passengers",
        }
    }
}

/// An order's class and what it rests on, as `check.result` logs it.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Risk {
    pub class: RiskClass,
    /// People carried for the trip on its vehicles, as they report them.
    #[serde(default, skip_serializing_if = "is_zero")]
    pub passengers: u32,
    /// Its vehicles with seats that reported no count of passengers: counted as carrying them.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub passengers_unknown: Vec<Uid>,
    /// Crew aboard its vehicles, by their platforms.
    #[serde(default, skip_serializing_if = "is_zero")]
    pub crew: u32,
    /// The `hazmat` parcels it carries or names.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub hazmat: Vec<String>,
    /// The populated areas its vehicles are over now or its route crosses.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub over: Vec<String>,
    /// Its vehicles on a street (every ground vehicle).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub road: Vec<Uid>,
    /// Its vehicles not shown clear of people: no facts, no area set, no position where it
    /// stays, or a route that cannot be placed.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub unplaced: Vec<Uid>,
}

fn is_zero(n: &u32) -> bool {
    *n == 0
}

/// The class of `spec` on `world`, and what it rests on.
pub fn classify(spec: &IntentSpec, world: &WorldSnapshot, cfg: &RulesConfig) -> Risk {
    let populated: Vec<&Area> = world
        .areas
        .iter()
        .flat_map(|s| s.areas.iter())
        .filter(|a| a.kind == AreaKind::Populated && a.active_at(world.t))
        .collect();
    let mut passengers = 0u32;
    let mut passengers_unknown = Vec::new();
    let mut crew = 0u32;
    let mut over = BTreeSet::new();
    let mut road = Vec::new();
    let mut unplaced = Vec::new();
    for uid in &spec.uids {
        let Some(v) = world.vehicles.get(uid) else {
            unplaced.push(uid.clone());
            continue;
        };
        let platform = v.platform.as_ref();
        crew = crew.saturating_add(platform.map_or(0, |p| p.crew));
        match &v.passengers {
            Some(n) => passengers = passengers.saturating_add(n.value),
            None if platform.is_some_and(|p| p.seats > 0) => passengers_unknown.push(uid.clone()),
            None => {}
        }
        if platform.is_some_and(|p| p.domain == Domain::Ground) {
            road.push(uid.clone());
        }
        // people beneath or around: where it is and where the order takes it
        if world.areas.is_none() {
            unplaced.push(uid.clone());
            continue;
        }
        if populated.is_empty() {
            continue;
        }
        let Some(points) = points_of(spec, uid, world, cfg) else {
            unplaced.push(uid.clone());
            continue;
        };
        for a in &populated {
            if points.iter().any(|p| a.contains(*p)) {
                over.insert(a.id.clone());
            }
        }
    }
    let hazmat = hazmat_of(spec, world);
    let class = if passengers > 0 || !passengers_unknown.is_empty() {
        RiskClass::Passengers
    } else if crew > 0 || !road.is_empty() || !over.is_empty() || !hazmat.is_empty() || !unplaced.is_empty() {
        RiskClass::PeopleNear
    } else {
        RiskClass::CargoOnly
    };
    Risk { class, passengers, passengers_unknown, crew, hazmat, over: over.into_iter().collect(), road, unplaced }
}

/// Where the order has vehicle `uid`: its position now and every point along the route the
/// rules judge (sampled every [`crate::route::LEG_STEP_M`]). `None` where that cannot be placed:
/// no fresh position or home for a route, a leg too long to sample, or no position for an
/// order that keeps the vehicle where it is.
fn points_of(spec: &IntentSpec, uid: &Uid, world: &WorldSnapshot, cfg: &RulesConfig) -> Option<Vec<LonLat>> {
    let v = world.vehicles.get(uid)?;
    let route = route_for(spec, v, world, cfg).ok()?;
    let mut points: Vec<LonLat> = v.position.iter().map(|p| p.value).collect();
    let legs = route.legs();
    if legs.is_empty() && points.is_empty() {
        return None;
    }
    for leg in legs {
        points.push(leg.from);
        points.extend(along(leg.from, leg.to)?.into_iter().map(|(p, _)| p));
        points.push(leg.to);
    }
    Some(points)
}

/// The `hazmat` parcels `spec` names (the one a pickup fetches, a delivery releases) or its
/// vehicles carry, by id.
fn hazmat_of(spec: &IntentSpec, world: &WorldSnapshot) -> Vec<String> {
    let Some(di) = world.delivery.as_ref() else {
        return Vec::new();
    };
    let named = match &spec.task {
        Task::Pickup { parcel, .. } | Task::Deliver { parcel, .. } => Some(parcel.as_str()),
        _ => None,
    };
    di.parcels
        .iter()
        .filter(|(_, p)| p.class == "hazmat")
        .filter(|(id, p)| {
            named == Some(id.as_str())
                || (matches!(p.state, ParcelState::Loading | ParcelState::Loaded)
                    && p.vehicle.as_ref().is_some_and(|u| spec.uids.contains(u)))
        })
        .map(|(id, _)| id.clone())
        .collect()
}

// ---- rules 12: the decision matrix (risk-matrix.md section 4) ----------------------------------

/// How close the conditions are to the vehicle's own limit. Rules 12 reads the marginal band from
/// the holds the policy names (`[risk] codes`); the elevated band needs thresholds the checks do
/// not report yet.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Band {
    Elevated,
    Marginal,
}

/// What the matrix does with an order at a band.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Cell {
    /// Sent at once, as an auto tier.
    Go,
    /// Held for the person; at its deadline, checked again and sent if it still passes.
    AskGo,
    /// Held for the person; at its deadline nothing is sent.
    AskSafe,
    /// Held, and a person may send it only with a typed reason (an override, logged and
    /// counted); at its deadline nothing is sent.
    Stop,
}

impl Cell {
    pub fn as_str(self) -> &'static str {
        match self {
            Cell::Go => "go",
            Cell::AskGo => "ask_go",
            Cell::AskSafe => "ask_safe",
            Cell::Stop => "stop",
        }
    }
}

/// A class's cells: what the elevated and the marginal bands do.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ClassCells {
    pub elevated: Cell,
    pub marginal: Cell,
}

/// `[risk]` in the policy file (rules 12, schema 6).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RiskPolicy {
    /// Shares of the vehicle's own limit where the elevated and marginal bands start.
    pub elevated_from: f64,
    pub marginal_from: f64,
    /// The hold codes that are conditions against the vehicle's own limit: a hold for one of
    /// these is the marginal band. Any other hold is not the matrix's.
    pub codes: Vec<String>,
    /// The cells of each class; all three are required.
    pub class: std::collections::BTreeMap<RiskClass, ClassCells>,
}

impl RiskPolicy {
    /// Why the file's `[risk]` is refused, if it is.
    pub fn validate(&self) -> Result<(), String> {
        let (e, m) = (self.elevated_from, self.marginal_from);
        if !(e.is_finite() && m.is_finite() && 0.0 < e && e < m && m < 1.0) {
            return Err(format!("[risk] needs 0 < elevated_from < marginal_from < 1, got {e} and {m}"));
        }
        if self.codes.is_empty() || self.codes.iter().any(|c| c.trim().is_empty()) {
            return Err("[risk] codes names at least one code, and no empty one".into());
        }
        for c in [RiskClass::CargoOnly, RiskClass::PeopleNear, RiskClass::Passengers] {
            if !self.class.contains_key(&c) {
                return Err(format!("[risk.class.{}] is missing", c.as_str()));
            }
        }
        Ok(())
    }

    pub fn cell(&self, class: RiskClass, band: Band) -> Cell {
        let c = self.class.get(&class).copied().unwrap_or(ClassCells { elevated: Cell::AskSafe, marginal: Cell::AskSafe });
        match band {
            Band::Elevated => c.elevated,
            Band::Marginal => c.marginal,
        }
    }
}

/// The matrix's answer for an order, as `policy.decision` logs it (`matrix`).
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
pub struct Matrix {
    pub class: RiskClass,
    pub band: Band,
    pub cell: Cell,
    /// Its holds the policy names as the band's (`[risk] codes`).
    pub codes: Vec<String>,
    /// Its other holds, which keep silence from sending it (`ask_go` and `go` become
    /// `ask_safe`).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub other: Vec<String>,
}

/// Rules 12: where an order held only for a person (`decision` human, by its holds) is held for
/// codes `[risk] codes` names, its class's cell at the marginal band decides how it waits, and
/// the decision says so (`matrix`, and its reason). It stays the `(hold)` rule unless the cell
/// sends it (`go`: `(risk go)`). Nothing changes for an order with no such hold.
pub fn route_matrix(
    spec: &IntentSpec,
    world: &WorldSnapshot,
    checks: &[crate::rules::CheckResult],
    policy: &crate::policy::Policy,
    d: &mut crate::policy::PolicyDecision,
) {
    let Some(rp) = &policy.risk else { return };
    let mut codes = BTreeSet::new();
    let mut other = BTreeSet::new();
    for c in checks.iter().filter(|c| c.outcome == crate::rules::Outcome::Hold) {
        for code in &c.codes {
            if rp.codes.contains(code) {
                codes.insert(code.clone());
            } else {
                other.insert(code.clone());
            }
        }
    }
    if codes.is_empty() {
        return;
    }
    let class = classify(spec, world, &policy.rules).class;
    let mut cell = rp.cell(class, Band::Marginal);
    if !other.is_empty() && matches!(cell, Cell::Go | Cell::AskGo) {
        cell = Cell::AskSafe;
    }
    let list = |s: &BTreeSet<String>| s.iter().cloned().collect::<Vec<_>>().join(", ");
    let near = format!("{} near its limit ({})", class.as_str(), list(&codes));
    match cell {
        Cell::Go => {
            d.tier = crate::policy::Tier::Auto;
            d.rule = "(risk go)".into();
            d.reason = format!("{near}: the matrix sends it");
            d.submitter_authorizes = false;
        }
        Cell::AskGo => {
            d.reason = format!("{near}: a person may stop it; with no answer by its deadline it is checked again and goes on");
        }
        Cell::AskSafe => {
            let why = if other.is_empty() { String::new() } else { format!(" (and held for {}, which no deadline sends)", list(&other)) };
            d.reason = format!("{near}{why}: a person decides; with no answer by its deadline nothing is sent");
        }
        Cell::Stop => {
            d.reason = format!("{near}: stopped; a person may send it only with a typed reason (an override)");
            // a person's own submission is no override: it waits for one with a reason
            d.submitter_authorizes = false;
        }
    }
    d.matrix = Some(Matrix { class, band: Band::Marginal, cell, codes: codes.into_iter().collect(), other: other.into_iter().collect() });
}
