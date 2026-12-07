//! Surface vessel (ArduRover, boat frame): ArduRover's mode semantics through `rover::Nav`,
//! as the ground vehicle and the sailboat have them, checked against the motorboat SITL
//! (sim/tests/standins_vs_sitl_plane_boat_sub.py): AUTO with AP_Mission's texts, "Reached
//! destination" in RTL, LOITER holding station within LOIT_RADIUS, HOLD stopping the motors
//! (the current then carries it), MIS_DONE_BEHAVE's loiter at the mission's end, the mission
//! reset on a disarm outside AUTO, arming refused in RTL.
//!
//! Movement: makes good the leg to the goal at the mission's speed (the catalog cruise, or a
//! DO_CHANGE_SPEED): it steers for a point a little ahead on the line from the leg's start, the
//! heading crabbed into the current's set, as ArduRover's navigation tracks the line on its GPS
//! (AR_WPNav's cross-track correction; until 2026-12-07 it pointed its bow at the waypoint and a
//! cross current carried it hundreds of metres down-current of the planned line, onto a shoal the
//! route had kept clear of). It speeds up and slows at its catalog handling (`accel_mps2`, `decel_mps2`;
//! ACCEL_MPS2 for a platform without them), turns at the catalog rate (or, with a
//! `turn_radius_m`, no tighter than that at its speed: a ship turns only under way), brakes to
//! stop at a point it holds; drifts with the current and runs aground (marine.rs).
//!
//! A hold ordered under way (LOITER or HOLD entered moving) on a platform with a stopping rate
//! is its stop now: it runs on at its speed for `stop_delay_s` (a ship's engine going astern),
//! then slows at `stop_decel_mps2` (a container ship's crash stop, IMO MSC.137(76): track reach
//! within 15 ship lengths), and holds where it comes to rest, not where the order found it: a
//! ship does not turn back a mile to the point. A ship (a `turn_radius_m`: no thrusters, no
//! turning standing still) then lies at anchor there. A platform without them stops as before.

use mavlink::dialects::ardupilotmega::{MavParamType, MavType};

use super::marine::{self, Hull};
use super::rover::{self, Goal, Nav, STOPPED_MPS, StopNow};
use super::{Behavior, Tick, modes};
use crate::config::Spec;
use crate::geo::{bearing_deg, distance_m};
use crate::kinematics::{State, Want, integrate, turn_and_change_speed};

/// A hull's acceleration and braking, m/s/s (estimate).
const ACCEL_MPS2: f64 = 0.5;

/// How far ahead on its leg it steers for, s at its speed (an L1-style look-ahead: NAVL1_PERIOD's
/// order), and at least LOOK_MIN_M (estimate).
const LOOK_S: f64 = 10.0;
const LOOK_MIN_M: f64 = 20.0;

pub struct Boat {
    nav: Nav,
    stopping: StopNow,
    /// the leg it is making good: (from, to) (lat, lon)
    leg: Option<((f64, f64), (f64, f64))>,
}

impl Boat {
    pub fn new() -> Boat {
        Boat {
            nav: Nav::new(true, "LOIT_RADIUS"),
            stopping: StopNow::default(),
            leg: None,
        }
    }

    /// The leg to `to`: from the waypoint it reached last when that was this leg's start (the
    /// line the route was planned on), else from where it is (a new mission, a new mode).
    fn leg_to(&mut self, at: (f64, f64), to: (f64, f64)) -> (f64, f64) {
        match self.leg {
            Some((from, was)) if was == to => from,
            prev => {
                let reached = prev.is_some_and(|(_, was)| distance_m(was.0, was.1, self.nav.origin.0, self.nav.origin.1) < 1.0);
                let from = if reached { self.nav.origin } else { at };
                self.leg = Some((from, to));
                from
            }
        }
    }
}

/// The heading that makes good the line `from` -> `to` at `speed` through the water: the bearing
/// of a point `look` m ahead of it on the line (`to` itself once nearer), turned into the water's
/// `set` (east, north m/s) by the angle that cancels its cross component (all it can, if the set
/// is the stronger).
fn making_good(at: (f64, f64), from: (f64, f64), to: (f64, f64), speed: f64, look: f64, set: (f64, f64)) -> f64 {
    let (tn, te) = rover::local(from, to);
    let (pn, pe) = rover::local(from, at);
    let len = tn.hypot(te);
    let course = if len < 1.0 || distance_m(at.0, at.1, to.0, to.1) <= look {
        bearing_deg(at.0, at.1, to.0, to.1)
    } else {
        let along = ((pn * tn + pe * te) / len + look).clamp(0.0, len) / len;
        (te * along - pe).atan2(tn * along - pn).to_degrees().rem_euclid(360.0)
    };
    if speed < 0.5 {
        return course;
    }
    let (s, c) = course.to_radians().sin_cos();
    let right = set.0 * c - set.1 * s;
    (course + (-right / speed).clamp(-1.0, 1.0).asin().to_degrees()).rem_euclid(360.0)
}

impl Default for Boat {
    fn default() -> Self {
        Boat::new()
    }
}

impl Behavior for Boat {
    fn mav_type(&self) -> MavType {
        MavType::MAV_TYPE_SURFACE_BOAT
    }

    fn modes(&self) -> &'static [(u32, &'static str)] {
        modes::ROVER
    }

    fn hold_mode(&self) -> &'static str {
        "HOLD"
    }

    /// Holding station on the water, armed, in LOITER (the bridge's hold for a boat: HOLD only
    /// stops the motors, and the current would carry it off).
    fn start_on_station(&mut self, _spec: &Spec, st: &mut State) {
        st.armed = true;
        st.mode = "LOITER";
        st.hold_point = (st.lat, st.lon);
    }

    fn accepts_mode(&self, name: &str) -> bool {
        rover::accepts_mode(name)
    }

    fn arming_refusal(&self, st: &State) -> Option<&'static str> {
        rover::arming_refusal(st.mode)
    }

    fn wants_conditions(&self) -> bool {
        true
    }

    /// sim/params/boat.parm's WP_RADIUS, which the SITL boats get from their defaults file
    fn extra_params(&self, _spec: &Spec) -> Vec<(&'static str, MavParamType, f32)> {
        vec![("WP_RADIUS", MavParamType::MAV_PARAM_TYPE_REAL32, 8.0)]
    }

    fn step(&mut self, t: &mut Tick) {
        let goal = self.nav.goal(t);
        let h = &t.spec.handling;
        let accel = h.accel_mps2.filter(|a| *a > 0.0).unwrap_or(ACCEL_MPS2);
        let decel = h.decel_mps2.filter(|d| *d > 0.0).unwrap_or(accel);
        let turn_dps = h.steered_dps_at(t.st.speed).unwrap_or_else(|| t.spec.turn_dps());
        if let Some(rate) = self.stopping.rate(t, &["LOITER", "HOLD"]) {
            // stopping now: on along its heading, then slowing at its stopping rate; it holds
            // where it comes to rest
            let st = &mut *t.st;
            st.speed = (st.speed - rate * t.dt).max(0.0);
            st.demand = 0.0;
            if st.mode == "LOITER" {
                st.hold_point = (st.lat, st.lon);
            }
            let drift = marine::water(t, Hull::Surface { draft_m: marine::hull_draft_m(t.spec) });
            let (e, n) = marine::settle(t, drift);
            integrate(t.st, t.dt, e, n);
            return;
        }
        if h.turn_radius_m.is_some() && matches!(t.st.mode, "LOITER" | "HOLD") && t.st.armed && t.st.speed.abs() <= STOPPED_MPS {
            // a ship has no thrusters to hold station with and cannot turn standing still: on a
            // hold, once stopped, it lies at anchor where it came to rest (the last of its way
            // off at its stopping rate)
            let rate = h.stop_decel_mps2.filter(|d| *d > 0.0).unwrap_or(decel);
            t.st.speed = (t.st.speed.abs() - rate * t.dt).max(0.0);
            t.st.demand = 0.0;
            t.st.hold_point = (t.st.lat, t.st.lon);
            integrate(t.st, t.dt, 0.0, 0.0);
            return;
        }
        let set = t.water.filter(|c| c.in_area()).map_or((0.0, 0.0), |c| (c.current_east(), c.current_north()));
        let at = (t.st.lat, t.st.lon);
        let st = &*t.st;
        let brake = |d: f64| (2.0 * decel * (d - 1.0).max(0.0)).sqrt();
        let (heading, speed) = match goal {
            Goal::Stop => (st.heading, 0.0),
            Goal::Go {
                lat,
                lon,
                speed,
                stop,
            } => {
                let d = distance_m(st.lat, st.lon, lat, lon);
                let v = if stop { speed.min(brake(d)) } else { speed };
                let look = (speed * LOOK_S).max(LOOK_MIN_M).max(h.turn_radius_m.unwrap_or(0.0));
                let from = self.leg_to(at, (lat, lon));
                (making_good(at, from, (lat, lon), v, look, set), v)
            }
            Goal::Loiter { lat, lon, radius } => {
                // outside the loiter radius: back to the point, and stop there
                let d = distance_m(st.lat, st.lon, lat, lon);
                if d > radius {
                    let v = t.spec.cruise_mps.min(brake(d));
                    (bearing_deg(st.lat, st.lon, lat, lon), v)
                } else {
                    (st.heading, 0.0)
                }
            }
            Goal::Circle {
                lat,
                lon,
                radius,
                speed,
            } => (rover::ring_heading(st.lat, st.lon, lat, lon, radius), speed),
        };
        let want = Want {
            speed,
            heading,
            alt: st.alt,
        };
        turn_and_change_speed(t.st, &want, t.dt, turn_dps, accel, decel);
        let drift = marine::water(
            t,
            Hull::Surface {
                draft_m: marine::hull_draft_m(t.spec),
            },
        );
        let (e, n) = marine::settle(t, drift);
        integrate(t.st, t.dt, e, n);
    }
}

#[cfg(test)]
mod tests {
    use mavlink::dialects::ardupilotmega::{MISSION_ITEM_INT_DATA, MavCmd, MavFrame};

    use super::super::auto::testkit::{Sim, offset};

    /// The motorboat SITL's mission step in sim/tests/standins_vs_sitl_plane_boat_sub.py:
    /// two passes over a waypoint, a DO_CHANGE_SPEED, a waypoint, a hold-time waypoint and a
    /// DO_JUMP. MISSION_ITEM_REACHED for 2 (the DO item takes waypoint 1's), 3 and 4 on
    /// each pass; AP_Mission's texts in order.
    #[test]
    #[allow(deprecated)]
    fn two_passes_over_a_mission_with_do_items_report_as_ardurover() {
        let mut s = Sim::new("boat", 12.0, Some(10.0));
        let at = |seq: u16, cmd: MavCmd, n: f64, e: f64, p1: f32, p2: f32| {
            let (lat, lon) = offset(n, e);
            let located = (n, e) != (0.0, 0.0);
            MISSION_ITEM_INT_DATA {
                seq,
                command: cmd,
                frame: MavFrame::MAV_FRAME_GLOBAL_RELATIVE_ALT_INT,
                x: if located { (lat * 1e7) as i32 } else { 0 },
                y: if located { (lon * 1e7) as i32 } else { 0 },
                param1: p1,
                param2: p2,
                ..Default::default()
            }
        };
        s.mission.install(vec![
            at(0, MavCmd::MAV_CMD_NAV_WAYPOINT, 0.0, 0.0, 0.0, 0.0),
            at(1, MavCmd::MAV_CMD_NAV_WAYPOINT, 0.0, 150.0, 0.0, 0.0),
            at(2, MavCmd::MAV_CMD_DO_CHANGE_SPEED, 0.0, 0.0, 1.0, 6.0),
            at(3, MavCmd::MAV_CMD_NAV_WAYPOINT, 150.0, 150.0, 0.0, 0.0),
            at(4, MavCmd::MAV_CMD_NAV_WAYPOINT, 150.0, 0.0, 5.0, 0.0),
            at(5, MavCmd::MAV_CMD_DO_JUMP, 0.0, 0.0, 1.0, 1.0),
        ]);
        s.st.armed = true;
        s.st.mode = "AUTO";
        s.mission.start_or_resume(false);
        let t = s.until(400.0, |s| s.said("Mission Complete"));
        assert!(t.is_some(), "{:?}", s.said);
        assert_eq!(s.reached, vec![2, 3, 4, 2, 3, 4], "{:?}", s.said);
        let pass = [
            "Mission: 1 WP",
            "Reached waypoint #1",
            "Mission: 2 ChangeSpeed",
            "speed: 6.0 m/s",
            "Mission: 3 WP",
            "Reached waypoint #3",
            "Mission: 4 WP",
            "Reached waypoint #4. Loiter for 5 seconds",
        ];
        let mut want: Vec<&str> = pass.to_vec();
        want.push("Mission: 5 Jump 1/1");
        want.extend(pass);
        want.push("Mission Complete");
        assert_eq!(s.said, want);
    }

    /// A 2 km leg due north at 3 m/s through a 0.75 m/s set to the east: it holds the line within
    /// a few metres (pointing at the waypoint, it was carried some 400 m off it).
    #[test]
    fn it_makes_good_its_leg_across_a_current() {
        use super::super::rover::{ahead, local};
        let from = (37.80, -122.40);
        let to = ahead(from.0, from.1, 0.0, 2000.0);
        let (mut at, mut worst) = (from, 0.0_f64);
        for _ in 0..1200 {
            let h = super::making_good(at, from, to, 3.0, 30.0, (0.75, 0.0)).to_radians();
            let (n, e) = (3.0 * h.cos(), 3.0 * h.sin() + 0.75);
            at = ahead(at.0, at.1, e.atan2(n).to_degrees(), n.hypot(e));
            worst = worst.max(local(from, at).1.abs());
            if crate::geo::distance_m(at.0, at.1, to.0, to.1) < 5.0 {
                break;
            }
        }
        assert!(crate::geo::distance_m(at.0, at.1, to.0, to.1) < 5.0, "it gets there");
        assert!(worst < 5.0, "{worst:.1} m off its line");
    }
}
