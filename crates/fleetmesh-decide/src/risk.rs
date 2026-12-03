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
