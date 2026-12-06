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
//! - **Rules 31.** The offer only on evidence about the carrier ([`Decision::carrier_evidence`]),
//!   recalling those in the air; a vehicle stood down for its packs is fitted a pack from outside
//!   the batch ([`Decision::fit_spare_pack`]) before it is released.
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

/// Rules 31: what a vehicle carries that a fault may share with others: its software release, its
/// airframe batch, or its pack batch.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(super) enum Carrier {
    Release,
    Batch,
    Packs,
}

impl Carrier {
    /// Its key in the fleet file (and a `suspect` list's word for it).
    pub(super) fn key(self) -> &'static str {
        match self {
            Carrier::Release => "release",
            Carrier::Batch => "batch",
            Carrier::Packs => "pack_batch",
        }
    }
}

/// Rules 31: the pack a crew fits in place of a suspect one, in words.
fn spare_words(batch: &str) -> String {
    if batch.is_empty() { "a fresh pack".into() } else { format!("a pack from outside pack batch {batch}") }
}

/// How far back a second event of a carrier counts where the policy names no
/// `[plays.stand_down] widen_within_s`, s (as the shipped policy's).
pub(super) const WIDEN_WITHIN_DEFAULT_S: u32 = 7200;

impl Decision {
    /// Rules 31 ([`fleetmesh_decide::CARRIER_EVIDENCE_SINCE`]): what points at `uid`'s `carrier` as
    /// the cause of its fault, in words: a known defect notice naming it (the fleet file's
    /// `suspect`), or a second event of another vehicle carrying it within the policy's
    /// `widen_within_s` (a down for a fault whose cause is evidence about that carrier; for a pack
    /// batch, another pack read low for its gauge, or a down on its pack). None: an isolated fault,
    /// which no stand-down of the carrier answers.
    pub(super) fn carrier_evidence(&self, uid: &DUid, carrier: Carrier, now: Time) -> Option<String> {
        let (platform, release, batch) = self.roster_of(uid);
        let label = match carrier {
            Carrier::Release => release,
            Carrier::Batch => batch,
            Carrier::Packs => self.pack_batch_of(uid),
        }?;
        let what = match carrier {
            Carrier::Release => format!("release {label}"),
            Carrier::Batch => format!("airframe batch {label}"),
            Carrier::Packs => format!("pack batch {label}"),
        };
        let b = bridge_uid(uid)?;
        if self.world.manifest().extras.get(&b).is_some_and(|e| e.suspect.iter().any(|k| k == carrier.key())) {
            return Some(format!("a known defect notice names {what}"));
        }
        let within_ms = i64::from(self.stand_down_policy().map_or(WIDEN_WITHIN_DEFAULT_S, |sd| sd.widen_within_s)) * 1000;
        let recent = |t: i64| now.0 - t <= within_ms;
        let (downs, packs): (Vec<(DUid, Option<&'static str>)>, Vec<DUid>) = {
            let rt = self.rt();
            (
                rt.controls.down_at.iter().filter(|(u, t)| *u != uid && recent(**t)).map(|(u, _)| (u.clone(), rt.controls.down_causes.get(u).copied())).collect(),
                // a weak pack counts for the batch it was of when it read low
                rt.controls
                    .pack_raised_at
                    .iter()
                    .filter(|(u, (b, t))| *u != uid && recent(*t) && b.as_deref() == Some(label.as_str()))
                    .map(|(u, _)| u.clone())
                    .collect(),
            )
        };
        let shares = |o: &DUid| match carrier {
            Carrier::Packs => self.pack_batch_of(o).as_deref() == Some(label.as_str()),
            _ => {
                let (p, r, bt) = self.roster_of(o);
                p == platform && (if carrier == Carrier::Release { r } else { bt }).as_deref() == Some(label.as_str())
            }
        };
        let points = |c: Option<&'static str>| match carrier {
            Carrier::Packs => c == Some("pack"),
            Carrier::Release => !matches!(c, Some("pack" | "weather")) && evidence_of(c).0,
            Carrier::Batch => !matches!(c, Some("pack" | "weather")) && evidence_of(c).1,
        };
        if let Some((o, _)) = downs.iter().find(|(o, c)| points(*c) && shares(o)) {
            return Some(format!("{} of {what} came down too", self.callsign_of(o)));
        }
        if carrier == Carrier::Packs
            && let Some(o) = packs.first()
        {
            return Some(format!("{}'s pack of {what} reads low for its gauge too", self.callsign_of(o)));
        }
        None
    }

    /// Rules 31 ([`fleetmesh_decide::PACK_SWAP_SINCE`]): whether the inspection of `uid` for `play`
    /// fits it a pack from outside its batch (the batch, empty where it has none), and whether that
    /// is all the play asks of it (a pull of its pack batch, or a stand-down of it alone for its own
    /// weak pack: the hub's swap, no airframe inspection).
    pub(super) fn pack_swap_for(&self, play: &fleetmesh_decide::plays::Play, uid: &DUid) -> (Option<String>, bool) {
        if !self.rules.pack_swap() {
            return (None, false);
        }
        let batch = self.pack_batch_of(uid);
        let rt = self.rt();
        let pulled = rt.controls.pack_plays.get(&play.id).is_some_and(|b| batch.as_deref() == Some(b.as_str()));
        let weak = rt.controls.pack_raised.contains(uid);
        if !pulled && !weak {
            return (None, false);
        }
        let only = rt.controls.pack_plays.contains_key(&play.id) || (weak && play.uids.len() == 1);
        (Some(batch.unwrap_or_default()), only)
    }

    /// Rules 31: the crew at `hub` fits `uid` a charged pack from outside `batch` from the hub's
    /// stock (MAV_CMD_BATTERY_RESET, param3 1: a pack of another lot), the pack taken out kept off
    /// charge; the vehicle carries no suspect batch from then on. False, said once, where the hub
    /// has no charged pack: it waits stood down for one.
    pub(super) fn fit_spare_pack(&self, uid: &DUid, hub: &str, batch: &str, play: u64) -> bool {
        let Some(b) = bridge_uid(uid) else { return false };
        let Some(cell) = self.world.vehicles().into_iter().find(|c| c.uid == b) else { return false };
        let left = {
            let mut feed = self.feed();
            let n = feed.hub_packs.entry(hub.to_string()).or_insert_with(|| self.places.hubs.get(hub).map_or(0, |h| h.packs));
            if *n == 0 {
                None
            } else {
                *n -= 1;
                Some(*n)
            }
        };
        let Some(left) = left else {
            if self.rt().controls.pack_wait_said.insert(uid.clone()) {
                self.log_delivery(
                    "inspection",
                    Some(uid),
                    None,
                    &format!("{} waits stood down at {} for {}: none charged in stock", self.callsign_of(uid), self.hub_name(hub), spare_words(batch)),
                    json!({ "phase": "waits", "play": play, "hub": hub, "pack_swap": true }),
                );
            }
            return false;
        };
        cell.send(&crate::mav::command_long(cell.sysid, crate::mav::apm::MavCmd::MAV_CMD_BATTERY_RESET, 0, [255.0, 100.0, 1.0, 0.0, 0.0, 0.0, 0.0]));
        if let Some(e) = self.world.manifest().extras.get_mut(&b) {
            e.pack_batch = None;
            e.suspect.retain(|k| k != "pack_batch");
        }
        {
            let mut rt = self.rt();
            if !batch.is_empty() {
                rt.controls.swapped_out.insert(uid.clone(), batch.to_string());
            }
            rt.controls.pack_raised.remove(uid);
            rt.controls.pack_low.remove(uid);
            rt.controls.pack_wait_said.remove(uid);
        }
        self.log_delivery("hub", Some(uid), None, &format!("hub {hub} has {left} charged pack(s)"), json!({ "hub": hub, "packs": left }));
        true
    }

    /// Rules 31: the vehicles a stand-down control's body names (its scope's carrier, or its uids).
    pub(super) fn control_uids(&self, body: &serde_json::Value) -> Vec<DUid> {
        let s = &body["scope"];
        if let Some(u) = s["uids"].as_array().filter(|u| !u.is_empty()) {
            return u.iter().filter_map(serde_json::Value::as_str).map(DUid::new).collect();
        }
        self.roster_match_packs(s["platform"].as_str(), s["release"].as_str(), s["batch"].as_str(), s["pack_batch"].as_str())
    }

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
                // rules 31: one already fitted a pack from outside the batch this play pulls (for
                // its own weak pack, before the pull) has nothing left to be done for it
                let off_batch = self.rules.pack_swap() && {
                    let rt = self.rt();
                    rt.controls.pack_plays.get(&play.id).is_some_and(|b| rt.controls.swapped_out.get(&uid) == Some(b))
                };
                if off_batch && self.lock().engine.release_from_play(play.id, u, "already on a pack from outside its batch").is_ok() {
                    self.rt().controls.inspecting.remove(&uid);
                    self.log_delivery(
                        "inspection",
                        Some(&uid),
                        None,
                        &format!("{} is already on a pack from outside its batch: released from play {}", self.callsign_of(&uid), play.id),
                        json!({ "phase": "done", "play": play.id, "reboot": false, "pack_swap": false, "already": true }),
                    );
                    continue;
                }
                left += 1;
                let at_hub = pos.and_then(|(lat, lon)| {
                    let at = LonLat::new(lon, lat);
                    self.places.hubs.values().find(|h| haversine_m(at, h.at()) <= h.radius_m * 1.5 + 30.0).map(|h| h.id.clone())
                });
                let started = self.rt().controls.inspecting.get(&uid).map(|(_, t)| *t);
                let ready = at_hub.is_some() && !armed && !up;
                // rules 31: its pack batch's pull, or its own pack read low: a pack from outside
                // the batch (only the swap where that is all the play is for)
                let (pack, pack_only) = self.pack_swap_for(play, &uid);
                let need_s = if pack_only { self.rules.delivery_rules().hub.swap_s } else { sd.inspect_s };
                match (started, ready) {
                    (None, true) => {
                        self.rt().controls.inspecting.insert(uid.clone(), (play.id, now.0));
                        let hub = at_hub.unwrap_or_default();
                        let what = match (&pack, pack_only) {
                            (Some(b), true) => format!("fits {} {} ({} min)", self.callsign_of(&uid), spare_words(b), need_s / 60),
                            (Some(b), false) => format!("inspects {} and fits it {} ({} min)", self.callsign_of(&uid), spare_words(b), need_s / 60),
                            (None, _) => format!("inspects {} ({} min)", self.callsign_of(&uid), need_s / 60),
                        };
                        self.log_delivery(
                            "inspection",
                            Some(&uid),
                            None,
                            &format!("{}'s crew {what} for play {}: {}", self.hub_name(&hub), play.id, play.scope.as_deref().unwrap_or("stood down")),
                            json!({ "phase": "started", "play": play.id, "hub": hub, "inspect_s": need_s, "pack_swap": pack.is_some() }),
                        );
                    }
                    (Some(_), false) => {
                        // it was moved or armed before the crew was done: the inspection starts over
                        self.rt().controls.inspecting.remove(&uid);
                        self.log_delivery("inspection", Some(&uid), None, &format!("{}'s inspection stopped: it left the ground or the hub", self.callsign_of(&uid)), json!({ "phase": "stopped", "play": play.id }));
                    }
                    (Some(t), true) if now.0 - t >= i64::from(need_s) * 1000 => {
                        let hub = at_hub.clone().unwrap_or_default();
                        if let Some(b) = &pack
                            && !self.fit_spare_pack(&uid, &hub, b, play.id)
                        {
                            // no pack in stock: it stays stood down until one is charged
                            continue;
                        }
                        self.rt().controls.inspecting.remove(&uid);
                        if !pack_only {
                            cell.send(&crate::mav::command_long(cell.sysid, crate::mav::apm::MavCmd::MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN, 0, [1.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]));
                        }
                        let why = if pack_only { format!("on a pack from outside its batch, fitted by {}'s crew", self.hub_name(&hub)) } else { format!("inspected by {}'s crew", self.hub_name(&hub)) };
                        let released = self.lock().engine.release_from_play(play.id, u, &why);
                        match released {
                            Ok(()) => {
                                left -= 1;
                                let did = match (&pack, pack_only) {
                                    (Some(_), true) => "on a pack from outside its batch",
                                    (Some(_), false) => "inspected, power-cycled and on a pack from outside its batch",
                                    (None, _) => "inspected and power-cycled",
                                };
                                self.log_delivery(
                                    "inspection",
                                    Some(&uid),
                                    None,
                                    &format!("{} {did}: released from play {}", self.callsign_of(&uid), play.id),
                                    json!({ "phase": "done", "play": play.id, "reboot": !pack_only, "pack_swap": pack.is_some() }),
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
