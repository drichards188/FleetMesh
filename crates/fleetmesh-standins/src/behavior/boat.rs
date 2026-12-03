//! Surface vessel (ArduRover, boat frame): ArduRover's mode semantics through `rover::Nav`,
//! as the ground vehicle and the sailboat have them, checked against the motorboat SITL
//! (sim/tests/standins_vs_sitl_plane_boat_sub.py): AUTO with AP_Mission's texts, "Reached
//! destination" in RTL, LOITER holding station within LOIT_RADIUS, HOLD stopping the motors
//! (the current then carries it), MIS_DONE_BEHAVE's loiter at the mission's end, the mission
//! reset on a disarm outside AUTO, arming refused in RTL.
//!
//! Movement: heads for the goal at the mission's speed (the catalog cruise, or a
//! DO_CHANGE_SPEED), speeds up and slows at its catalog handling (`accel_mps2`, `decel_mps2`;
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

pub struct Boat {
    nav: Nav,
    stopping: StopNow,
}

impl Boat {
    pub fn new() -> Boat {
        Boat {
            nav: Nav::new(true, "LOIT_RADIUS"),
            stopping: StopNow::default(),
        }
    }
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
                (bearing_deg(st.lat, st.lon, lat, lon), v)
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
}
