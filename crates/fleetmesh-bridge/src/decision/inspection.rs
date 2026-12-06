//! Rules 28 ([`fleetmesh_decide::STAND_DOWN_SCOPE_SINCE`]): a stand-down scoped to the evidence
//! and ended by inspection (the policy's `[plays.stand_down]`).
//!
//! - **The offer.** On a vehicle down for a fault, the stand-down a card offers for its release or
//!   airframe batch is the bounded one while no other vehicle of that release or batch came down
//!   for a fault within `widen_within_s`: it recalls nothing (those out finish their trip) and
//!   lapses after `first_max_s`. On a second such down it is the wide one: those out come home now,
//!   until a person lifts it.
//! - **The inspection.** A vehicle a stand-down names, on the ground at a hub and disarmed, is
//!   inspected by the hub's crew for `inspect_s` (an `inspection` delivery event when it starts and
//!   when it is done); then the crew power-cycles it (MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN, param1 1,
//!   which the autopilot refuses armed or in the air: the stand-ins put right there a fault its
//!   release or batch carries that has not yet struck it), and the engine releases it from the play
//!   (`play.released`). A play whose vehicles are all inspected, or down, ends.
//!
//! The crew's power-cycle is not an order of the fleet's (nothing moves; it is what a crew does by
//! hand at the end of an inspection), so it is sent as the bridge's own message, as its telemetry
//! requests are; what it decides (the release) is the engine's and is replayed.

use fleetmesh_decide::geo::haversine_m;
use fleetmesh_decide::plays::{PlayKind, StandDownScope};
use fleetmesh_decide::{LonLat, Time, Uid as DUid};
use serde_json::json;

use super::Decision;
use super::snapshot::bridge_uid;

/// Rules 28: what a down's cause is evidence about: (its software release, its airframe batch). A
/// motor or propulsion loss is about the hardware (the batch); motors stopped in the air (an
/// autopilot that decided it had landed: the MK30 case) about the software (the release); a crash
/// into something about neither (a closure and a ground stop answer it); an unknown cause about
/// both.
pub(super) fn evidence_of(cause: Option<&str>) -> (bool, bool) {
    match cause {
        Some("motor") => (false, true),
        Some("disarmed_aloft") => (true, false),
        Some("impact") => (false, false),
        _ => (true, true),
    }
}

impl Decision {
    /// Rules 28: the policy's `[plays.stand_down]`, under rules that read it.
    pub(super) fn stand_down_policy(&self) -> Option<StandDownScope> {
        if !self.rules.stand_down_scope() {
            return None;
        }
        self.lock().engine.policy().plays.as_ref().and_then(|p| p.stand_down.clone())
    }

    /// Rules 28: whether another vehicle of `uid`'s release (`by_release`) or airframe batch came
    /// down for a fault (not its pack, not the weather) within `within_s` of now.
    pub(super) fn second_fault_down(&self, uid: &DUid, by_release: bool, now: Time, within_s: u32) -> bool {
        let (platform, release, batch) = self.roster_of(uid);
        let key = if by_release { release } else { batch };
        let Some(key) = key else { return false };
        let others: Vec<DUid> = {
            let rt = self.rt();
            rt.controls
                .down_at
                .iter()
                .filter(|(u, at)| *u != uid && now.0 - **at <= i64::from(within_s) * 1000)
                .filter(|(u, _)| {
                    let c = rt.controls.down_causes.get(*u).copied();
                    let (r, b) = evidence_of(c);
                    !matches!(c, Some("pack" | "weather")) && if by_release { r } else { b }
                })
                .map(|(u, _)| u.clone())
                .collect()
        };
        others.iter().any(|o| {
            let (p, r, b) = self.roster_of(o);
            p == platform && (if by_release { r } else { b }).as_deref() == Some(key.as_str())
        })
    }

    /// Rules 28: inspect the vehicles of the stand-downs in force that are on the ground at a hub,
    /// release each once inspected, and end a stand-down whose vehicles are all inspected or down.
    pub(super) fn step_inspections(&self) {
        let Some(sd) = self.stand_down_policy() else { return };
        let now = fleetmesh_decide::Clock::now(&self.clock);
        let plays: Vec<_> = self.plays_in_force().into_iter().filter(|p| p.kind == PlayKind::StandDown).collect();
        // inspections of a play no longer in force, or of a vehicle it no longer names, stop
        {
            let mut rt = self.rt();
            rt.controls.inspecting.retain(|u, (id, _)| plays.iter().any(|p| p.id == *id && p.uids.contains(u)));
        }
        for play in &plays {
            let mut left = 0usize;
            for u in &play.uids {
                let uid = u.clone();
                let Some(b) = bridge_uid(&uid) else { continue };
                let Some(cell) = self.world.vehicles().into_iter().find(|c| c.uid == b) else { continue };
                let (pos, down, armed, up) = cell.read(|v| {
                    (v.pos, v.damage.is_some_and(|d| d.mobility) || v.emergency_since.is_some(), v.armed, v.airborne())
                });
                if down {
                    continue;
                }
                left += 1;
                let at_hub = pos.and_then(|(lat, lon)| {
                    let at = LonLat::new(lon, lat);
                    self.places.hubs.values().find(|h| haversine_m(at, h.at()) <= h.radius_m * 1.5 + 30.0).map(|h| h.id.clone())
                });
                let started = self.rt().controls.inspecting.get(&uid).map(|(_, t)| *t);
                let ready = at_hub.is_some() && !armed && !up;
                match (started, ready) {
                    (None, true) => {
                        self.rt().controls.inspecting.insert(uid.clone(), (play.id, now.0));
                        let hub = at_hub.unwrap_or_default();
                        self.log_delivery(
                            "inspection",
                            Some(&uid),
                            None,
                            &format!("{}'s crew inspects {} ({} min) for play {}: {}", self.hub_name(&hub), self.callsign_of(&uid), sd.inspect_s / 60, play.id, play.scope.as_deref().unwrap_or("stood down")),
                            json!({ "phase": "started", "play": play.id, "hub": hub, "inspect_s": sd.inspect_s }),
                        );
                    }
                    (Some(_), false) => {
                        // it was moved or armed before the crew was done: the inspection starts over
                        self.rt().controls.inspecting.remove(&uid);
                        self.log_delivery("inspection", Some(&uid), None, &format!("{}'s inspection stopped: it left the ground or the hub", self.callsign_of(&uid)), json!({ "phase": "stopped", "play": play.id }));
                    }
                    (Some(t), true) if now.0 - t >= i64::from(sd.inspect_s) * 1000 => {
                        self.rt().controls.inspecting.remove(&uid);
                        cell.send(&crate::mav::command_long(cell.sysid, crate::mav::apm::MavCmd::MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN, 0, [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]));
                        let why = format!("inspected by {}'s crew", self.hub_name(at_hub.as_deref().unwrap_or("")));
                        let released = self.lock().engine.release_from_play(play.id, u, &why);
                        match released {
                            Ok(()) => {
                                left -= 1;
                                self.log_delivery(
                                    "inspection",
                                    Some(&uid),
                                    None,
                                    &format!("{} inspected and power-cycled: released from play {}", self.callsign_of(&uid), play.id),
                                    json!({ "phase": "done", "play": play.id, "reboot": true }),
                                );
                            }
                            Err(e) => eprintln!("decision: play {}: release {uid}: {e}", play.id),
                        }
                    }
                    _ => {}
                }
            }
            if left == 0 {
                let ended = self.lock().engine.end_play(play.id, "every vehicle of it inspected (or down)", None);
                if let Err(e) = ended {
                    eprintln!("decision: play {}: {e}", play.id);
                }
            }
        }
    }
}
