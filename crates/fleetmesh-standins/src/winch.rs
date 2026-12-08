//! A delivery winch: the line an aircraft lowers its order on from a hover, and what goes wrong
//! with one.
//!
//! ArduPilot drives a winch with MAV_CMD_DO_WINCH (AP_Winch; the actions are MAVLink's
//! WINCH_ACTIONS). The stand-in models the three a delivery uses and the two that end a line:
//!
//! - **deliver** (4): the line pays out at its rate until the order is on the ground, the hook
//!   lets go by itself once the weight is off it, and the line reels back in. Wing: "The drone
//!   automatically releases the package, retracts the tether".
//! - **load payload** (9): the line goes down to the person at the pad, who hangs the order on
//!   its hook, and comes back up.
//! - **load line** (7): a crew fits a new line, on the ground.
//! - **abandon line** (8): the line is let go.
//!
//! Its limits and faults:
//!
//! - **The line has a length.** An aircraft that hovers higher above the ground than its line is
//!   long never gets the order down: the line runs out, nothing is released, and it reels the
//!   order back in. Only an aircraft that knows the ground under it hovers at the height it thinks.
//! - **It cannot leave with its line out.** The hover lasts as long as the line takes, whatever
//!   its mission's hold time says (as a delivery script on the autopilot would hold the mission).
//! - **A pull on the line** (`tether_pull`, hazard.rs): a person or a snag pulls it while it
//!   lowers an order. The line lets go at the aircraft, with the order on it (Wing: "the tether
//!   would release itself with the package and the drone would return to the site"). The aircraft
//!   has no line until a crew fits one.
//! - **A jam** (`winch_jam`): the winch stops part way back up. After [`JAM_S`] the line is
//!   abandoned (a judgement: nothing is published; flying off with a line hanging is the worse
//!   choice), with the same result for the aircraft. The order was delivered.
//!
//! Not modelled: the order swinging in wind, tension, a line cut by a propeller, a hook that does
//! not let go, WINCH_STATUS telemetry (the stand-in says what its winch does in STATUSTEXT).

use mavlink::dialects::ardupilotmega::MavSeverity;

/// WINCH_ACTIONS (MAVLink common).
pub const DELIVER: u8 = 4;
pub const LOAD_LINE: u8 = 7;
pub const ABANDON_LINE: u8 = 8;
pub const LOAD_PAYLOAD: u8 = 9;

/// The order rests on the ground this long before the hook has let go, s (a judgement).
pub const SETTLE_S: f64 = 2.0;
/// The person at the pad takes this long to hang an order on the hook, s (a judgement: with the
/// line's way down and up it makes the published 30 s loading hover).
pub const HOOK_S: f64 = 5.0;
/// A jammed winch is given this long before its line is abandoned, s (a judgement).
pub const JAM_S: f64 = 10.0;
/// A pull comes once this much line is out, m: the order is within a person's reach.
pub const PULL_AT_M: f64 = 3.0;

#[derive(Debug, Clone, Copy, PartialEq)]
pub enum Phase {
    /// reeled in and locked
    Home,
    /// paying out; `deliver`: an order on the hook to put down (false: an empty hook to load)
    Lowering { deliver: bool },
    /// on the ground: the hook letting go, or a person hanging an order on it
    Settling { left: f64, deliver: bool },
    /// reeling in; `loaded`: the order still on it (the line ran out before the ground);
    /// `delivered`: after an order was put down (a jam waits for that)
    Raising { loaded: bool, delivered: bool },
    Jammed { left: f64 },
    /// no line: pulled off or abandoned, until a crew loads one
    Lost,
}

#[derive(Debug, Clone)]
pub struct Winch {
    /// the line's length, m
    pub line_m: f64,
    /// how fast it pays out and reels in, m/s
    pub rate_mps: f64,
    /// line out now, m
    pub out_m: f64,
    pub phase: Phase,
    /// a pull waits for its next delivery (hazard.rs `tether_pull`)
    pub pull: bool,
    /// a jam waits for its next reel-in (`winch_jam`)
    pub jam: bool,
}

/// What a step did: what it says, and whether the order left the aircraft.
#[derive(Debug, Default)]
pub struct Step {
    pub texts: Vec<(MavSeverity, String)>,
    pub released: bool,
}

const INFO: MavSeverity = MavSeverity::MAV_SEVERITY_INFO;
const WARN: MavSeverity = MavSeverity::MAV_SEVERITY_WARNING;

impl Winch {
    pub fn new(line_m: f64, rate_mps: f64) -> Winch {
        Winch { line_m, rate_mps: rate_mps.max(0.05), out_m: 0.0, phase: Phase::Home, pull: false, jam: false }
    }

    /// Whether its line is out or moving: the aircraft holds its hover.
    pub fn busy(&self) -> bool {
        !matches!(self.phase, Phase::Home | Phase::Lost)
    }

    pub fn lost(&self) -> bool {
        self.phase == Phase::Lost
    }

    /// Its state as WINCH_STATUS carries it (MAV_WINCH_STATUS_FLAG): healthy 1, fully retracted
    /// 2, moving 4, locked 16, dropping 32, arresting 64, ground sense 128, retracting 256,
    /// abandon line 1024, load payload 8192. One with no line is not healthy.
    pub fn flags(&self) -> u32 {
        match self.phase {
            Phase::Home => 1 | 2 | 16,
            Phase::Lowering { deliver: true } => 1 | 4 | 32,
            Phase::Lowering { deliver: false } => 1 | 4 | 8192,
            Phase::Settling { .. } => 1 | 128,
            Phase::Raising { .. } => 1 | 4 | 256,
            Phase::Jammed { .. } => 64,
            Phase::Lost => 1024,
        }
    }

    /// MAV_CMD_DO_WINCH `action`. Ok: what it says as it starts; Err: why it does not.
    pub fn command(&mut self, action: u8, airborne: bool, loaded: bool) -> Result<String, String> {
        match action {
            LOAD_LINE if airborne => Err("Winch: a line is loaded on the ground".into()),
            LOAD_LINE => {
                self.phase = Phase::Home;
                self.out_m = 0.0;
                Ok("Winch: line loaded".into())
            }
            ABANDON_LINE => {
                self.phase = Phase::Lost;
                self.out_m = 0.0;
                Ok("Winch: line abandoned".into())
            }
            DELIVER | LOAD_PAYLOAD if self.lost() => Err("Winch: no line".into()),
            // the same command again while it does it (a retransmission): taken, nothing new
            DELIVER if matches!(self.phase, Phase::Lowering { deliver: true } | Phase::Settling { deliver: true, .. }) => Ok("Winch: lowering".into()),
            LOAD_PAYLOAD if matches!(self.phase, Phase::Lowering { deliver: false } | Phase::Settling { deliver: false, .. }) => Ok("Winch: lowering its hook".into()),
            DELIVER | LOAD_PAYLOAD if self.busy() => Err("Winch: busy".into()),
            DELIVER | LOAD_PAYLOAD if !airborne => Err("Winch: not in a hover".into()),
            DELIVER if !loaded => Err("Winch: nothing on its hook".into()),
            DELIVER => {
                self.phase = Phase::Lowering { deliver: true };
                Ok("Winch: lowering".into())
            }
            LOAD_PAYLOAD => {
                self.phase = Phase::Lowering { deliver: false };
                Ok("Winch: lowering its hook".into())
            }
            other => Err(format!("Winch: action {other} not supported")),
        }
    }

    /// One physics step, `agl_m` above the ground under it.
    pub fn step(&mut self, dt: f64, agl_m: f64) -> Step {
        let mut s = Step::default();
        let agl = agl_m.max(0.0);
        match self.phase {
            Phase::Home | Phase::Lost => {}
            Phase::Lowering { deliver } => {
                self.out_m += self.rate_mps * dt;
                if deliver && self.pull && self.out_m >= PULL_AT_M.min(agl) {
                    self.pull = false;
                    self.phase = Phase::Lost;
                    self.out_m = 0.0;
                    s.released = true;
                    s.texts.push((WARN, "Winch: line pulled, let go with its payload".into()));
                } else if self.out_m >= agl {
                    self.out_m = agl;
                    self.phase = Phase::Settling { left: if deliver { SETTLE_S } else { HOOK_S }, deliver };
                } else if self.out_m >= self.line_m {
                    self.out_m = self.line_m;
                    self.phase = Phase::Raising { loaded: deliver, delivered: false };
                    let what = if deliver { "payload" } else { "hook" };
                    s.texts.push((WARN, format!("Winch: line out at {:.0} m, {what} not down ({:.0} m short)", self.line_m, agl - self.line_m)));
                }
            }
            Phase::Settling { left, deliver } => {
                if left - dt > 0.0 {
                    self.phase = Phase::Settling { left: left - dt, deliver };
                } else {
                    if deliver {
                        s.released = true;
                        s.texts.push((INFO, "Winch: payload released".into()));
                    }
                    self.phase = Phase::Raising { loaded: false, delivered: deliver };
                }
            }
            Phase::Raising { loaded, delivered } => {
                self.out_m -= self.rate_mps * dt;
                if self.jam && delivered && self.out_m <= agl / 2.0 && self.out_m > 0.0 {
                    self.jam = false;
                    self.phase = Phase::Jammed { left: JAM_S };
                    s.texts.push((WARN, format!("Winch: jammed, {:.1} m of line out", self.out_m)));
                } else if self.out_m <= 0.0 {
                    self.out_m = 0.0;
                    self.phase = Phase::Home;
                    s.texts.push((INFO, if loaded { "Winch: retracted with its payload" } else { "Winch: retracted" }.into()));
                }
            }
            Phase::Jammed { left } => {
                if left - dt > 0.0 {
                    self.phase = Phase::Jammed { left: left - dt };
                } else {
                    self.phase = Phase::Lost;
                    self.out_m = 0.0;
                    s.texts.push((WARN, "Winch: line abandoned".into()));
                }
            }
        }
        s
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Runs it until its line is home or gone; what it said, whether it let go, and how long.
    fn run(w: &mut Winch, agl: f64) -> (Vec<String>, bool, f64) {
        let (mut said, mut released, mut t) = (Vec::new(), false, 0.0);
        while w.busy() && t < 300.0 {
            let s = w.step(0.1, agl);
            released |= s.released;
            said.extend(s.texts.into_iter().map(|x| x.1));
            t += 0.1;
        }
        (said, released, t)
    }

    #[test]
    fn a_delivery_from_seven_metres_takes_about_the_published_half_minute() {
        let mut w = Winch::new(10.0, 0.6);
        w.command(DELIVER, true, true).expect("starts");
        let (said, released, t) = run(&mut w, 7.0);
        assert!(released && said.iter().any(|s| s == "Winch: payload released"), "{said:?}");
        assert!((22.0..30.0).contains(&t), "7 m down, the hook lets go, 7 m up: {t} s");
        assert_eq!(w.phase, Phase::Home);
    }

    #[test]
    fn a_line_shorter_than_the_hover_brings_the_order_back() {
        let mut w = Winch::new(10.0, 0.6);
        w.command(DELIVER, true, true).expect("starts");
        let (said, released, _) = run(&mut w, 18.0);
        assert!(!released, "nothing is let go above the ground");
        assert!(said.iter().any(|s| s.starts_with("Winch: line out at 10 m, payload not down (8 m short)")), "{said:?}");
        assert!(said.iter().any(|s| s == "Winch: retracted with its payload"));
    }

    #[test]
    fn a_pull_takes_the_line_with_the_order_and_a_jam_loses_it_after_the_delivery() {
        let mut w = Winch::new(10.0, 0.6);
        w.pull = true;
        w.command(DELIVER, true, true).expect("starts");
        let (said, released, _) = run(&mut w, 7.0);
        assert!(released && w.lost(), "{said:?}");
        assert_eq!(w.command(DELIVER, true, true), Err("Winch: no line".into()));
        assert!(w.command(LOAD_LINE, true, false).is_err(), "not in the air");
        w.command(LOAD_LINE, false, false).expect("a crew fits one on the ground");
        w.jam = true;
        w.command(DELIVER, true, true).expect("starts");
        let (said, released, _) = run(&mut w, 7.0);
        assert!(released && w.lost());
        assert!(said.iter().any(|s| s == "Winch: payload released") && said.iter().any(|s| s == "Winch: line abandoned"), "{said:?}");
    }
}
