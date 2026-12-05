//! The ground a task commits one vehicle to, in three parts: the **transit** leg from where
//! the vehicle is to the task's first waypoint, the **task path** itself, and the
//! **return** leg from where the task ends to home (what RTL flies, in a straight line).
//!
//! | kind          | transit                 | task path | return               |
//! |---------------|-------------------------|-----------|----------------------|
//! | orbit, patrol | position to waypoint 1  | yes       | task end to home     |
//! | transit       | position to waypoint 1  | yes, open | its last point home  |
//! | rtl           | none                    | none      | position to home     |
//! | hold, track   | none                    | none      | none                 |
//!
//!
//! A looped task (orbit, patrol) ends where it closes, at waypoint 1. An RTL commanded
//! mid-loop flies home from wherever the vehicle is; that sweep is not checked (README).
//!
//! Rules 17 ([`crate::rules::ROUTE_SURFACE_SINCE`]): the domain rule judges land or water at
//! points along every straight leg of a route ([`Route::legs`], [`along`]): every
//! [`LEG_STEP_M`] from the leg's far end back to its start, the ends themselves excluded (a
//! waypoint is answered exactly, as before; the vehicle is where it is; home is where it came
//! from).
//!
//! Rules 15 ([`crate::rules::SURFACE_ROUTE_SINCE`]): a plan in the world may also route a
//! delivery's or a reroute's own legs ([`Route::path_via`], as a patrol's) and a surface vehicle's
//! return leg ([`Route::ret_via`]); each routed leg is judged part by part.

use std::collections::BTreeMap;

use crate::geo::{LonLat, TaskPath, haversine_m};
use crate::intent::{IntentSpec, Task};
use crate::rules::{RulesConfig, fresh, required_surface};
use crate::world::{VehicleFacts, WorldSnapshot};

/// Rules 17: how far apart the domain rule judges the points along a leg, m (the spacing of
/// the baked land/water grid, eval/headless/bake_world.py).
pub const LEG_STEP_M: f64 = 20.0;

/// Rules 17: a leg from the vehicle may start on the wrong surface for this far, and a leg to
/// home may end on it for this far, m: a pier or a slipway, or a grid edge that reads the
/// vehicle's own berth ashore. Only while it has not yet reached (or no longer meets) the
/// right one: a crossing farther along still counts.
pub const LEG_ENDS_M: f64 = 40.0;

/// Rules 17: the farthest from a point along a leg that a source may answer it from, m (the
/// bridge's tidewater cache holds the points fetched just before the decision, and the vehicle
/// may have moved since; the baked grid and tests answer every point itself).
pub const LEG_NEAR_M: f64 = 25.0;

/// Rules 17: a leg longer than this is not sampled, m (the rule cannot evaluate it): no boat,
/// sub or ground vehicle here is sent so far in one leg, and the log carries a letter a point.
pub const LEG_MAX_M: f64 = 200_000.0;

/// Which part of a route a problem is on. Detail strings name it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum LegKind {
    Transit,
    Task,
    Return,
}

impl LegKind {
    pub fn as_str(self) -> &'static str {
        match self {
            LegKind::Transit => "transit leg",
            LegKind::Task => "task path",
            LegKind::Return => "return leg",
        }
    }
}

/// One straight leg between two labelled points.
#[derive(Clone, Debug, PartialEq)]
pub struct Segment {
    pub kind: LegKind,
    pub from: LonLat,
    pub to: LonLat,
    pub from_label: String,
    pub to_label: String,
    /// Starts at the vehicle's current position (not a point the task chose).
    pub from_vehicle: bool,
}

impl Segment {
    /// `"transit leg (position to waypoint 1)"`.
    pub fn name(&self) -> String {
        format!(
            "{} ({} to {})",
            self.kind.as_str(),
            self.from_label,
            self.to_label
        )
    }
}

/// Rules 17: one straight leg of a route as the domain rule judges it.
#[derive(Clone, Debug, PartialEq)]
pub struct RouteLeg {
    /// `"transit leg (position to waypoint 1)"`, `"task path leg 3-4"`, `"return leg (waypoint 1
    /// to home)"`.
    pub name: String,
    pub from: LonLat,
    pub to: LonLat,
    /// Starts at the vehicle's position: it may leave the wrong surface it stands on
    /// ([`LEG_ENDS_M`]).
    pub departs: bool,
    /// Ends at home: it may arrive on the wrong surface there ([`LEG_ENDS_M`]).
    pub arrives_home: bool,
}

/// Rules 17: the points along a straight leg the domain rule judges, in travel order, each with
/// how far along the leg it is (m): every [`LEG_STEP_M`] from `to` back toward `from`, both ends
/// excluded, on the straight line in longitude and latitude ([`crate::geo`]). Measured from the
/// the points were fetched finds each one near where it was. `None` for a leg longer than
/// [`LEG_MAX_M`].
pub fn along(from: LonLat, to: LonLat) -> Option<Vec<(LonLat, f64)>> {
    let len = haversine_m(from, to);
    if len.is_nan() || len > LEG_MAX_M {
        return None;
    }
    let mut out = Vec::new();
    let mut k = 1u32;
    loop {
        let back = f64::from(k) * LEG_STEP_M;
        if back >= len {
            break;
        }
        let f = back / len;
        out.push((
            LonLat::new(to.lon + (from.lon - to.lon) * f, to.lat + (from.lat - to.lat) * f),
            len - back,
        ));
        k += 1;
    }
    out.reverse();
    Some(out)
}

#[derive(Clone, Debug, Default, PartialEq)]
pub struct Route {
    pub transit: Option<Segment>,
    pub task: Option<TaskPath>,
    pub ret: Option<Segment>,
    /// Rules 22 ([`crate::plan`]): the waypoints a plan routes the transit through.
    pub transit_via: Vec<LonLat>,
    /// Rules 22: the waypoints a plan routes each task path leg through, by the leg's index (the
    /// leg from point `i` to point `i + 1`, the last one back to the first).
    pub path_via: BTreeMap<usize, Vec<LonLat>>,
    /// Rules 15 ([`crate::rules::SURFACE_ROUTE_SINCE`]): the waypoints a plan routes a surface
    /// vehicle's return leg through (the way home the rules judge; no order carries it).
    pub ret_via: Vec<LonLat>,
}

/// One leg split at a plan's waypoints: each part's ends.
fn parts(from: LonLat, to: LonLat, via: &[LonLat]) -> Vec<(LonLat, LonLat)> {
    let mut pts = vec![from];
    pts.extend_from_slice(via);
    pts.push(to);
    pts.windows(2).map(|w| (w[0], w[1])).collect()
}

impl Route {
    pub fn is_empty(&self) -> bool {
        self.transit.is_none() && self.task.is_none() && self.ret.is_none()
    }

    /// The single legs, transit (rules 22: each part a plan routes it through) then return (rules
    /// 15: each part a plan routes a surface vehicle's way home through).
    pub fn segments(&self) -> Vec<Segment> {
        let split = |s: &Segment, via: &[LonLat], out: &mut Vec<Segment>| {
            let ps = parts(s.from, s.to, via);
            let n = ps.len();
            for (k, (a, b)) in ps.into_iter().enumerate() {
                out.push(Segment {
                    kind: s.kind,
                    from: a,
                    to: b,
                    from_label: if k == 0 { s.from_label.clone() } else { format!("routed waypoint {k}") },
                    to_label: if k + 1 == n { s.to_label.clone() } else { format!("routed waypoint {}", k + 1) },
                    from_vehicle: k == 0 && s.from_vehicle,
                });
            }
        };
        let mut out = Vec::new();
        if let Some(t) = &self.transit {
            split(t, &self.transit_via, &mut out);
        }
        if let Some(r) = &self.ret {
            split(r, &self.ret_via, &mut out);
        }
        out
    }

    /// Rules 22: the task path with the waypoints a plan routes its legs through (none: the path).
    pub fn task_routed(&self) -> Option<TaskPath> {
        let path = self.task.as_ref()?;
        if self.path_via.is_empty() {
            return Some(path.clone());
        }
        let n = path.points.len();
        let mut points = Vec::new();
        for (i, p) in path.points.iter().enumerate() {
            points.push(*p);
            if (i + 1 < n || path.closed)
                && let Some(v) = self.path_via.get(&i)
            {
                points.extend_from_slice(v);
            }
        }
        Some(TaskPath { points, closed: path.closed })
    }

    /// The transit's length, m (rules 22: through a plan's waypoints).
    pub fn transit_m(&self) -> f64 {
        self.transit
            .as_ref()
            .map_or(0.0, |t| parts(t.from, t.to, &self.transit_via).iter().map(|(a, b)| haversine_m(*a, *b)).sum())
    }

    /// Rules 17: every straight leg in travel order: the transit, the task path's legs (the
    /// closing one of a loop included), the return.
    pub fn legs(&self) -> Vec<RouteLeg> {
        let seg = |s: &Segment| RouteLeg {
            name: s.name(),
            from: s.from,
            to: s.to,
            departs: s.from_vehicle,
            arrives_home: s.kind == LegKind::Return,
        };
        // rules 22: a leg a plan routes is judged part by part
        let routed = |name: String, from: LonLat, to: LonLat, via: &[LonLat], departs: bool| -> Vec<RouteLeg> {
            if via.is_empty() {
                return vec![RouteLeg { name, from, to, departs, arrives_home: false }];
            }
            let ps = parts(from, to, via);
            let n = ps.len();
            ps.into_iter()
                .enumerate()
                .map(|(k, (a, b))| RouteLeg {
                    name: format!("{name}, routed part {} of {n}", k + 1),
                    from: a,
                    to: b,
                    departs: departs && k == 0,
                    arrives_home: false,
                })
                .collect()
        };
        let mut out: Vec<RouteLeg> = Vec::new();
        if let Some(t) = &self.transit {
            out.extend(routed(t.name(), t.from, t.to, &self.transit_via, t.from_vehicle));
        }
        if let Some(path) = &self.task {
            let n = path.points.len();
            for (i, a, b) in path.legs() {
                let name = format!("{} leg {}-{}", LegKind::Task.as_str(), i + 1, (i + 1) % n + 1);
                let via = self.path_via.get(&i).map_or(&[][..], Vec::as_slice);
                out.extend(routed(name, a, b, via, false));
            }
            // rules 22: a two-point patrol's way back, routed the same way round as its leg
            if path.closed && n == 2
                && let Some(via) = self.path_via.get(&1)
            {
                let name = format!("{} leg 2-1", LegKind::Task.as_str());
                out.extend(routed(name, path.points[1], path.points[0], via, false));
            }
        }
        // rules 15: a surface vehicle's way home routed as its transit is, judged part by part (the
        // last arrives home)
        match &self.ret {
            Some(r) if !self.ret_via.is_empty() => {
                let mut parts = routed(r.name(), r.from, r.to, &self.ret_via, r.from_vehicle);
                if let Some(last) = parts.last_mut() {
                    last.arrives_home = true;
                }
                out.extend(parts);
            }
            Some(r) => out.push(seg(r)),
            None => {}
        }
        out
    }

    /// Rules 22: the legs as straight, unrouted (what a plan starts from).
    pub fn straight_legs(&self) -> Vec<RouteLeg> {
        Route {
            transit_via: Vec::new(),
            path_via: BTreeMap::new(),
            ret_via: Vec::new(),
            ..self.clone()
        }
        .legs()
    }

    /// Which parts exist, for pass details: `"transit, task path, return"`.
    pub fn parts(&self) -> String {
        let mut v = Vec::new();
        if self.transit.is_some() {
            v.push("transit");
        }
        if self.task.is_some() {
            v.push("task path");
        }
        if self.ret.is_some() {
            v.push("return");
        }
        v.join(", ")
    }
}

/// The route `spec` commits vehicle `v` to. Needs a fresh position and a known home for
/// any kind that moves the vehicle; `Err` says why not ("cannot evaluate: ...").
pub fn route_for(
    spec: &IntentSpec,
    v: &VehicleFacts,
    world: &WorldSnapshot,
    cfg: &RulesConfig,
) -> Result<Route, String> {
    let task = spec.task.path();
    let moves = task.is_some() || matches!(spec.task, Task::Rtl {});
    if !moves {
        return Ok(Route::default());
    }
    let pos = *fresh(&v.position, v, "position", world, cfg)?;
    let home = v
        .home
        .as_ref()
        .ok_or("cannot evaluate: no home position")?
        .value;
    let home_leg = |from: LonLat, from_label: String, from_vehicle: bool| Segment {
        kind: LegKind::Return,
        from,
        to: home,
        from_label,
        to_label: "home".into(),
        from_vehicle,
    };
    let Some(path) = task else {
        // rtl: straight home from where the vehicle is.
        return Ok(Route {
            ret: Some(home_leg(pos, "position".into(), true)),
            ..Route::default()
        });
    };
    let (Some(first), Some((end_n, end))) = (path.points.first().copied(), path.end()) else {
        return Err("cannot evaluate: task path has no waypoints".into());
    };
    let mut route = Route {
        transit: Some(Segment {
            kind: LegKind::Transit,
            from: pos,
            to: first,
            from_label: "position".into(),
            to_label: "waypoint 1".into(),
            from_vehicle: true,
        }),
        ret: Some(home_leg(end, format!("waypoint {end_n}"), false)),
        task: Some(path),
        ..Route::default()
    };
    // rules 22: the legs a plan in the world routes (crate::plan, logged with the decision)
    if !world.route_plans.is_empty() {
        if let Some(p) = crate::plan::leg_plan(&world.route_plans, pos, first) {
            route.transit_via = p.via.clone();
        }
        // rules 15: a delivery's and a reroute's own legs, and a surface vehicle's way home
        let surface = cfg.at_least(crate::rules::SURFACE_ROUTE_SINCE);
        if surface
            && let Some(p) = crate::plan::leg_plan(&world.route_plans, end, home).filter(|p| p.leg.starts_with(LegKind::Return.as_str()))
        {
            route.ret_via = p.via.clone();
        }
        let own_legs = matches!(spec.task, Task::Patrol { .. } | Task::Transit { .. })
            || (surface && matches!(spec.task, Task::Deliver { .. } | Task::Reroute { .. }));
        if own_legs
            && let Some(path) = &route.task
        {
            for (i, a, b) in path.legs() {
                if let Some(p) = crate::plan::leg_plan(&world.route_plans, a, b).filter(|p| !p.via.is_empty()) {
                    route.path_via.insert(i, p.via.clone());
                }
            }
            // a patrol of two points flies its one leg back: the way back goes the same way round
            if path.closed && path.points.len() == 2
                && let Some(v) = route.path_via.get(&0).cloned()
            {
                route.path_via.insert(1, v.into_iter().rev().collect());
            }
        }
    }
    Ok(route)
}

/// Rules 17: the legs the domain rule judges for `spec` on `world`: those of each vehicle that
/// must keep to water or land ([`required_surface`]) whose route can be worked out, each once
/// (vehicles share a task path's legs), in the intent's uid order and travel order. A vehicle
/// whose route can't be worked out has none here; the rule says why.
pub fn surface_legs(spec: &IntentSpec, world: &WorldSnapshot, cfg: &RulesConfig) -> Vec<RouteLeg> {
    let mut out: Vec<RouteLeg> = Vec::new();
    for uid in &spec.uids {
        let Some(v) = world.vehicles.get(uid) else { continue };
        let needs = v
            .platform
            .as_ref()
            .is_some_and(|p| required_surface(p.domain, p.autopilot).is_some());
        if !needs {
            continue;
        }
        let Ok(route) = route_for(spec, v, world, cfg) else { continue };
        for leg in route.legs() {
            if !out.iter().any(|l| l.from.e7() == leg.from.e7() && l.to.e7() == leg.to.e7()) {
                out.push(leg);
            }
        }
    }
    out
}

/// Rules 17: every point along the legs [`surface_legs`] gives (what the bridge fetches before a
/// decision; the rule judges exactly these). Empty under older rules.
pub fn along_points(spec: &IntentSpec, world: &WorldSnapshot, cfg: &RulesConfig) -> Vec<LonLat> {
    surface_legs(spec, world, cfg)
        .iter()
        .filter_map(|l| along(l.from, l.to))
        .flatten()
        .map(|(p, _)| p)
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn leg(kind: LegKind, from: LonLat, to: LonLat) -> Segment {
        Segment { kind, from, to, from_label: "a".into(), to_label: "b".into(), from_vehicle: kind == LegKind::Transit }
    }

    /// Rules 15: a routed return leg is judged part by part, only its last part arriving home, and
    /// its segments carry the routed waypoints; with no plan it is the one straight leg as before.
    #[test]
    fn a_routed_return_leg_is_judged_part_by_part() {
        let (a, b, c, d) = (LonLat::new(-122.50, 37.80), LonLat::new(-122.49, 37.80), LonLat::new(-122.48, 37.81), LonLat::new(-122.47, 37.81));
        let mut r = Route { ret: Some(leg(LegKind::Return, a, d)), ..Route::default() };
        let straight = r.legs();
        assert_eq!(straight.len(), 1);
        assert!(straight[0].arrives_home);
        assert_eq!(r.segments().len(), 1);
        r.ret_via = vec![b, c];
        let legs = r.legs();
        assert_eq!(legs.len(), 3, "{legs:?}");
        assert_eq!((legs[0].from, legs[0].to, legs[2].to), (a, b, d));
        assert_eq!(legs.iter().map(|l| l.arrives_home).collect::<Vec<_>>(), vec![false, false, true]);
        assert!(legs[1].name.contains("routed part 2 of 3"), "{}", legs[1].name);
        let segs = r.segments();
        assert_eq!(segs.len(), 3);
        assert_eq!(segs[1].from_label, "routed waypoint 1");
        assert_eq!(segs[2].to_label, "b");
        assert_eq!(r.straight_legs().len(), 1);
    }
}
