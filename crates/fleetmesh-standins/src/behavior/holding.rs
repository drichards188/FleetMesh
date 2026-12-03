//! An aircraft's holding pattern (FAA AIM 5-3-8; docs/design/modes.md section 6): a racetrack
//! of right turns with the inbound leg ending at the fix, straight legs flown for the platform's
//! `hold_leg_s` at its holding speed (one minute at or below 14,000 ft MSL, a minute and a half
//! above), turns at a standard rate or the platform's bank, whichever is less. An airliner told
//! to hold, or to stop, cannot stop in the air: it flies this.
//!
//! The pattern is flown as a vector field in its own frame (x along the inbound course from the
//! fix, y to its right): past the fix, the turn round the near centre; beyond the far end of
//! the legs, the turn round the far centre; between them, the inbound leg on the near side and
//! the outbound leg on the far side, each steered back onto its line within a turn radius.

use crate::geo::{bearing_deg, distance_m};

/// A holding pattern: where it is anchored and how big it is.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Racetrack {
    /// the fix, (lat, lon): where the inbound leg ends
    pub fix: (f64, f64),
    /// the inbound course, deg true
    pub course: f64,
    /// the turns' radius, m
    pub radius_m: f64,
    /// the straight legs' length, m
    pub leg_m: f64,
}

impl Racetrack {
    /// The pattern an aircraft holding at `speed` m/s, turning at `turn_dps`, with straight legs
    /// of `leg_s`, flies at `fix` entered on `course`.
    pub fn new(fix: (f64, f64), course: f64, speed: f64, turn_dps: f64, leg_s: f64) -> Racetrack {
        let rate = turn_dps.max(0.1).to_radians();
        Racetrack {
            fix,
            course: course.rem_euclid(360.0),
            radius_m: speed / rate,
            leg_m: speed * leg_s.max(0.0),
        }
    }

    /// The farthest any point of the pattern is from its fix, m: the far turn's outside.
    pub fn reach_m(&self) -> f64 {
        self.leg_m.hypot(self.radius_m) + self.radius_m
    }

    /// (x, y) of a position in the pattern's frame, m.
    pub fn local(&self, lat: f64, lon: f64) -> (f64, f64) {
        let d = distance_m(self.fix.0, self.fix.1, lat, lon);
        if d < 1e-6 {
            return (0.0, 0.0);
        }
        let a = (bearing_deg(self.fix.0, self.fix.1, lat, lon) - self.course).to_radians();
        (d * a.cos(), d * a.sin())
    }

    /// The heading to fly at a position to follow the pattern, deg true.
    pub fn heading(&self, lat: f64, lon: f64) -> f64 {
        let (x, y) = self.local(lat, lon);
        let r = self.radius_m.max(1.0);
        let along = if x > 0.0 {
            turn(x, y, 0.0, r, r)
        } else if x < -self.leg_m {
            turn(x, y, -self.leg_m, r, r)
        } else if y < r {
            leg(y, 0.0, 1.0, r)
        } else {
            leg(y, 2.0 * r, -1.0, r)
        };
        (self.course + along).rem_euclid(360.0)
    }
}

/// A right turn round (cx, cy) of radius `r`: along the circle, steered back onto it.
fn turn(x: f64, y: f64, cx: f64, cy: f64, r: f64) -> f64 {
    let (dx, dy) = (x - cx, y - cy);
    let out = (dx.hypot(dy) - r) / r * 90.0;
    dy.atan2(dx).to_degrees() + 90.0 + out.clamp(-90.0, 90.0)
}

/// Along a leg on the line y = `line`, flying +x (`dir` 1) or -x (-1), steered back onto it.
fn leg(y: f64, line: f64, dir: f64, r: f64) -> f64 {
    (-(y - line) / r).atan2(dir).to_degrees()
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::geo::{M_PER_DEG, wrap180};

    const FIX: (f64, f64) = (37.6, -122.3);

    /// Flown point by point at `speed` for `seconds`: the positions, in the pattern's frame.
    fn fly(rt: &Racetrack, heading0: f64, speed: f64, turn_dps: f64, seconds: f64) -> Vec<(f64, f64)> {
        let (mut lat, mut lon, mut hdg) = (FIX.0, FIX.1, heading0);
        let dt = 0.1;
        let mut out = Vec::new();
        for _ in 0..(seconds / dt) as usize {
            let want = rt.heading(lat, lon);
            hdg += wrap180(want - hdg).clamp(-turn_dps * dt, turn_dps * dt);
            lat += speed * dt * hdg.to_radians().cos() / M_PER_DEG;
            lon += speed * dt * hdg.to_radians().sin() / (M_PER_DEG * lat.to_radians().cos());
            out.push(rt.local(lat, lon));
        }
        out
    }

    /// An airliner holding at 220 kt with one-minute legs and 25 degrees of bank (2.3 deg/s):
    /// right turns of about 2.8 km, legs of 6.8 km, the whole within its reach of the fix, and
    /// it comes back over the fix every circuit (about four minutes).
    #[test]
    fn an_airliner_flies_a_racetrack_of_right_turns_through_its_fix() {
        let (speed, rate) = (113.0, 2.32);
        let rt = Racetrack::new(FIX, 300.0, speed, rate, 60.0);
        assert!((rt.radius_m - 2791.0).abs() < 10.0, "{}", rt.radius_m);
        assert!((rt.leg_m - 6780.0).abs() < 1.0);
        let track = fly(&rt, 300.0, speed, rate, 20.0 * 60.0);
        let reach = rt.reach_m();
        assert!(track.iter().all(|(x, y)| x.hypot(*y) <= reach + 300.0), "within its reach of the fix");
        // right of the inbound course only (y >= 0, a little slack for the turns' entry), and
        // out past the far end of the legs
        assert!(track.iter().all(|(_, y)| *y > -300.0), "right turns");
        assert!(track.iter().any(|(x, _)| *x < -rt.leg_m), "flies the far turn");
        assert!(track.iter().any(|(_, y)| *y > 1.8 * rt.radius_m), "flies the outbound leg");
        // back over the fix: within 300 m of it at least three more times in 20 minutes
        let passes = track.windows(2).filter(|w| w[0].0 < 0.0 && w[1].0 >= 0.0 && w[1].1.abs() < 300.0).count();
        assert!(passes >= 3, "{passes} passes over the fix");
    }
}
