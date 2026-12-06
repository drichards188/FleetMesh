//! Rules 19 ([`fleetmesh_decide::VESSEL_WATCH_SINCE`]): each of our vessels' position against what
//! its own sensors say (docs/design/link-and-gnss.md section 6.1, delivery-rules.md section 9).
//!
//! A spoofed GNSS receiver keeps its fix, satellites and DOP healthy and walks its position off
//! the truth, and the EKF follows it, so nothing in the fix's flags shows it. A vessel has what a
//! navigator would check it against without GNSS:
//!
//! - **dead reckoning**: its compass heading and its speed through the water (its log), plus the
//!   current the bridge's model gives where it reports itself, integrated once a second. Over
//!   [`fleetmesh_decide::delivery::CrossCheckKnobs::window_s`] the reported track and the dead
//!   reckoning must move together; once they part by more than the tolerance (which grows with the
//!   span: what dead reckoning cannot know), the dead reckoning is kept from the window's start (the
//!   last point both agreed on) until the reported position comes back to it, as a spoofed one
//!   does when the spoof ends. The distance between them and the span are the facts the
//!   navigation rule reads (`NavFacts::dr_offset_m`, `dr_span_s`).
//! - **the echo sounder against the chart**: the depth it reads with its draft added, against the
//!   charted depth (tide included) at the reported position (`sounded_depth_m`,
//!   `chart_depth_m`).
//!
//! Nothing here reads the simulator's truth: the inputs are the vessel's own reports (position,
//! heading, log, sounder) and the bridge's own model of the water. Bridge measurement, not a
//! decision: the rule that reads the facts is in `fleetmesh_decide::delivery_rules::nav_state`,
//! and the facts are logged with every decision that reads them.

use std::collections::VecDeque;

use fleetmesh_decide::LonLat;
use fleetmesh_decide::delivery::CrossCheckKnobs;
use fleetmesh_decide::geo::enu;

/// A gap between two readings longer than this starts the dead reckoning again, s: a vessel whose
/// reports stopped for that long cannot be reckoned across the gap (once the track and the dead
/// reckoning have parted, the dead reckoning is carried across a gap on its last velocity).
pub const MAX_GAP_S: f64 = 10.0;
/// The reported track and the dead reckoning are not compared over less than this, s.
pub const MIN_SPAN_S: f64 = 10.0;
/// A log or sounder reading older than this is not used, s. Both come once a second, but a
/// vessel at the edge of its cell loses a few in a row, and neither changes fast on a boat.
pub const SENSOR_MAX_AGE_S: f64 = 10.0;
/// The chart's depth is read from a water sample within this of the reported position, m: the
/// samples taken at the vessel's own position every few seconds, not a hub's or a zone's 60 m off
/// on a sloping bottom (which raised a false NAV_DEPTH_MISMATCH).
pub const CHART_NEAR_M: f64 = 20.0;
/// The sounder and the chart are reported apart only once they have stayed so this long, s: a
/// vessel at speed over a steep bottom reads a few metres off the last sample for a few seconds
/// (a false NAV_DEPTH_MISMATCH in coastal-boat), a false position stays off.
pub const DEPTH_APART_S: f64 = 10.0;

/// The reason codes the navigation rule gives for a position its vessel's own sensors contradict.
pub const CROSS_CODES: [&str; 2] = ["NAV_DR_MISMATCH", "NAV_DEPTH_MISMATCH"];

/// The reason codes that say a vessel has no satellite fix to spoof (none, stale, or reckoning on
/// its own): its own sensors disagreeing with its position then is not a spoof.
pub const FIXLESS_CODES: [&str; 3] = ["NAV_NO_FIX", "NAV_STALE_POSITION", "NAV_DEAD_RECKONING"];

/// What the watch has of one vessel now, for the navigation rule's facts.
#[derive(Clone, Copy, Debug, Default, PartialEq)]
pub struct Cross {
    pub apart: Option<Apart>,
    /// its echo sounder's depth of the water (the sounding plus its draft), m
    pub sounded_depth_m: Option<f64>,
    /// the chart's (tide included) where it reports itself, m: 0 where the chart has land
    pub chart_depth_m: Option<f64>,
}

impl Cross {
    /// Into the navigation rule's facts (to a decimetre).
    pub fn fill(&self, n: &mut fleetmesh_decide::delivery::NavFacts) {
        let r1 = |x: f64| (x * 10.0).round() / 10.0;
        n.dr_offset_m = self.apart.map(|a| r1(a.offset_m));
        n.dr_span_s = self.apart.map(|a| r1(a.span_s));
        n.sounded_depth_m = self.sounded_depth_m.map(r1);
        n.chart_depth_m = self.chart_depth_m.map(r1);
    }
}

/// The water sample the bridge holds nearest `at` within `near_m`, among `samples`.
pub fn nearest<'a>(samples: impl Iterator<Item = &'a fleetmesh_decide::delivery::WxFact>, at: LonLat, near_m: f64) -> Option<&'a fleetmesh_decide::delivery::WxFact> {
    samples
        .map(|w| (fleetmesh_decide::geo::haversine_m(w.at, at), w))
        .filter(|(d, _)| *d <= near_m)
        .min_by(|a, b| a.0.total_cmp(&b.0))
        .map(|(_, w)| w)
}

/// The chart's depth in a water sample: its depth, or 0 where it gives ground and no water.
pub fn chart_depth(w: &fleetmesh_decide::delivery::WxFact) -> Option<f64> {
    w.depth_m.or(w.ground_m.map(|_| 0.0))
}

/// One second's reading of a vessel's own sensors and the water where it says it is.
#[derive(Clone, Copy, Debug)]
pub struct Reading {
    /// the bridge's clock, s
    pub t_s: f64,
    /// the reported (GNSS) position
    pub at: LonLat,
    /// its compass heading, degrees true
    pub heading_deg: f64,
    /// its speed through the water from its log, m/s
    pub stw_mps: f64,
    /// the modelled current where it reports itself, or, once the track has parted from the dead
    /// reckoning, where the dead reckoning puts it (east, north), m/s; none counted when its own
    /// sounder says it is aground (the water does not carry it)
    pub current_en: [f64; 2],
}

impl Reading {
    /// The velocity over ground dead reckoning gives (east, north), m/s.
    fn velocity(&self) -> [f64; 2] {
        let h = self.heading_deg.to_radians();
        [self.stw_mps * h.sin() + self.current_en[0], self.stw_mps * h.cos() + self.current_en[1]]
    }
}

#[derive(Clone, Copy, Debug)]
struct Point {
    t_s: f64,
    at: LonLat,
    /// the dead reckoning's displacement since it started (east, north), m
    dr: [f64; 2],
}

/// What the watch makes of a vessel now: how far the reported track is from the dead reckoning,
/// m, and over how long, s.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Apart {
    pub offset_m: f64,
    pub span_s: f64,
    /// the dead reckoning is held from an earlier point (the two parted, and have not agreed since)
    pub held: bool,
}

/// One vessel's dead reckoning against its reported track.
#[derive(Clone, Debug, Default)]
pub struct DeadReckoning {
    last: Option<Reading>,
    dr: [f64; 2],
    window: VecDeque<Point>,
    /// where the two last agreed, once they have parted
    held: Option<Point>,
}

impl DeadReckoning {
    /// Forget everything: the next reading starts again (no fix, no log, at the berth).
    pub fn reset(&mut self) {
        *self = DeadReckoning::default();
    }

    /// Where the dead reckoning puts the vessel, once the reported track has parted from it: the
    /// current is read there, not at a position that may be false.
    pub fn reckoned(&self) -> Option<LonLat> {
        let h = self.held?;
        Some(fleetmesh_decide::geo::offset(h.at, self.dr[0] - h.dr[0], self.dr[1] - h.dr[1]))
    }

    /// A second with the reported position `at` but without the rest of a reading (no log,
    /// heading or current known now, the fix lost): once the two have parted, the dead reckoning
    /// goes on at its last velocity (a navigator's dead reckoning across a gap) so the vessel stays
    /// held apart until its position comes back; else it starts again.
    pub fn coast(&mut self, t_s: f64, at: Option<LonLat>, k: &CrossCheckKnobs) -> Option<Apart> {
        match (self.held, self.last, at) {
            (Some(_), Some(last), Some(at)) => self.step(Reading { t_s, at, ..last }, k),
            (Some(_), _, _) => None,
            _ => {
                self.reset();
                None
            }
        }
    }

    /// One reading. None while the span is too short to say.
    pub fn step(&mut self, r: Reading, k: &CrossCheckKnobs) -> Option<Apart> {
        match self.last {
            Some(prev) if r.t_s > prev.t_s && r.t_s - prev.t_s <= MAX_GAP_S => {
                let dt = r.t_s - prev.t_s;
                let (a, b) = (prev.velocity(), r.velocity());
                self.dr[0] += 0.5 * (a[0] + b[0]) * dt;
                self.dr[1] += 0.5 * (a[1] + b[1]) * dt;
            }
            Some(prev) if r.t_s <= prev.t_s => return None,
            Some(prev) if self.held.is_some() => {
                // a gap while they are apart: carried across on the last velocity
                let (dt, a) = (r.t_s - prev.t_s, prev.velocity());
                self.dr[0] += a[0] * dt;
                self.dr[1] += a[1] * dt;
            }
            Some(_) => {
                // a gap: what happened in it is not known
                self.reset();
            }
            None => {}
        }
        self.last = Some(r);
        let here = Point { t_s: r.t_s, at: r.at, dr: self.dr };
        self.window.push_back(here);
        while self.window.len() >= 2 && self.window[1].t_s <= r.t_s - k.window_s {
            self.window.pop_front();
        }
        let apart = |from: &Point| -> Apart {
            let (e, n) = enu(from.at, here.at);
            let (de, dn) = (here.dr[0] - from.dr[0], here.dr[1] - from.dr[1]);
            Apart { offset_m: (e - de).hypot(n - dn), span_s: here.t_s - from.t_s, held: false }
        };
        if let Some(h) = self.held {
            let a = apart(&h);
            if a.offset_m <= k.dr_tolerance_m(a.span_s) {
                // together again: a fresh window from here
                self.held = None;
                self.window.clear();
                self.window.push_back(here);
                return Some(a);
            }
            return Some(Apart { held: true, ..a });
        }
        let from = *self.window.front()?;
        let a = apart(&from);
        if a.span_s < MIN_SPAN_S {
            return None;
        }
        if a.offset_m > k.dr_tolerance_m(a.span_s) {
            self.held = Some(from);
            return Some(Apart { held: true, ..a });
        }
        Some(a)
    }
}

#[cfg(test)]
mod tests {
    use fleetmesh_decide::geo::offset;

    use super::*;

    fn origin() -> LonLat {
        LonLat::new(-122.45, 37.82)
    }

    /// A vessel on a straight course at 3 m/s through a 0.5 m/s current, reported once a second,
    /// its reported position walked off at `walk` (east, north) m/s from `from_s` to `to_s`.
    fn run(walk: [f64; 2], from_s: f64, to_s: f64, secs: usize) -> Vec<Option<Apart>> {
        let k = CrossCheckKnobs::default();
        let mut dr = DeadReckoning::default();
        let (stw, heading, current) = (3.0, 45.0_f64, [0.5, 0.0]);
        let v = [stw * heading.to_radians().sin() + current[0], stw * heading.to_radians().cos() + current[1]];
        let mut off = [0.0, 0.0];
        (0..secs)
            .map(|i| {
                let t = i as f64;
                if t > from_s && t <= to_s {
                    off[0] += walk[0];
                    off[1] += walk[1];
                } else if t > to_s {
                    off = [0.0, 0.0];
                }
                let truth = offset(origin(), v[0] * t, v[1] * t);
                let at = offset(truth, off[0], off[1]);
                dr.step(Reading { t_s: t, at, heading_deg: heading, stw_mps: stw, current_en: current }, &k)
            })
            .collect()
    }

    #[test]
    fn a_track_that_agrees_with_dead_reckoning_stays_within_tolerance() {
        let k = CrossCheckKnobs::default();
        for a in run([0.0, 0.0], 0.0, 0.0, 600).into_iter().flatten() {
            assert!(a.offset_m < 1.0 && !a.held, "{a:?}");
            assert!(a.offset_m <= k.dr_tolerance_m(a.span_s));
        }
    }

    #[test]
    fn a_walked_position_parts_from_dead_reckoning_and_is_held_until_it_comes_back() {
        let k = CrossCheckKnobs::default();
        // a 1.5 m/s walk east from 100 s to 700 s, then the true position again
        let out = run([1.5, 0.0], 100.0, 700.0, 900);
        let first = out.iter().position(|a| a.is_some_and(|a| a.offset_m > k.dr_tolerance_m(a.span_s))).expect("detected");
        assert!((120..=180).contains(&first), "detected at {first} s, 20 to 80 s into the walk");
        // held through the walk, the offset the walk's whole length from where they last agreed
        for (t, a) in out.iter().enumerate().take(700).skip(first) {
            let a = a.expect("a reading");
            assert!(a.held && a.offset_m > k.dr_tolerance_m(a.span_s), "at {t}: {a:?}");
        }
        let a = out[650].expect("a reading");
        assert!((a.offset_m - 1.5 * 550.0).abs() < 5.0, "{a:?}");
        // back on the truth: together again, and a fresh window
        let back = out[701].expect("a reading");
        assert!(!back.held && back.offset_m < 5.0, "{back:?}");
        assert!(out[760..].iter().flatten().all(|a| !a.held));
    }

    #[test]
    fn a_slow_walk_inside_the_tolerance_is_not_seen() {
        // 0.2 m/s is under dr_drift_mps over any window: the check's limit, stated in the docs (its
        // end, a 100 m snap back to the truth, is a jump the check does see)
        assert!(run([0.2, 0.0], 50.0, 550.0, 600).into_iter().take(551).flatten().all(|a| !a.held));
    }

    #[test]
    fn once_apart_a_vessel_stays_apart_through_a_gap_in_its_log() {
        let k = CrossCheckKnobs::default();
        let mut dr = DeadReckoning::default();
        let r = |t: f64, at: LonLat| Reading { t_s: t, at, heading_deg: 0.0, stw_mps: 0.0, current_en: [0.0, 0.0] };
        // standing still, its reported position walked 2 m/s east
        let mut held = None;
        for t in 0..120 {
            let walked = offset(origin(), if t > 20 { 2.0 * f64::from(t - 20) } else { 0.0 }, 0.0);
            held = dr.step(r(f64::from(t), walked), &k).filter(|a| a.held).or(held);
        }
        assert!(held.is_some(), "the walk is seen");
        // its log falls silent for 30 s while the walk goes on: still apart
        for t in 120..150 {
            let a = dr.coast(f64::from(t), Some(offset(origin(), 2.0 * f64::from(t - 20), 0.0)), &k).expect("apart");
            assert!(a.held && a.offset_m > k.dr_tolerance_m(a.span_s), "{a:?}");
        }
        // not apart: a gap starts it again
        let mut fresh = DeadReckoning::default();
        fresh.step(r(0.0, origin()), &k);
        assert!(fresh.coast(1.0, Some(origin()), &k).is_none());
        assert!(fresh.step(r(2.0, origin()), &k).is_none(), "started again");
    }

    #[test]
    fn a_gap_in_the_reports_starts_again() {
        let k = CrossCheckKnobs::default();
        let mut dr = DeadReckoning::default();
        let r = |t: f64, at: LonLat| Reading { t_s: t, at, heading_deg: 90.0, stw_mps: 0.0, current_en: [0.0, 0.0] };
        assert!(dr.step(r(0.0, origin()), &k).is_none());
        assert!(dr.step(r(15.0, origin()), &k).is_none(), "the span is 15 s, but a 15 s gap started it again");
        assert!(dr.step(r(20.0, origin()), &k).is_none(), "5 s since it started again");
        assert!(dr.step(r(26.0, origin()), &k).is_some());
    }
}
