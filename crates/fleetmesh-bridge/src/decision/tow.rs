//! Rules 29 ([`fleetmesh_decide::AGROUND_TOW_SINCE`], docs/design/disruptions.md section 8.10): a
//! boat aground, or one whose position cannot be trusted, may be brought in by a tow.
//!
//! - **The control.** An `aground` card, and a surface vessel's `spoof_suspected` card, offer `tow`
//!   (`POST /api/alerts/{id}/tow`), logged as `operator.action` `alert.tow` naming the alert, while
//!   no tow is on its way to that boat, and "Seen" once it is. Under rules 28 an `aground` card
//!   offered no control: a boat stayed aground until the tide floated it.
//! - **The tow.** A tow boat reaches it [`TOW_S`] later (a judgement) and brings it, with what it
//!   carries, afloat to its dock: a `vehicle` delivery event when it is called and when it is done.
//!   Then the bridge sends the boat the tow's word (MAV_CMD_USER_1, param1 1): no autopilot has such
//!   a command, so it is the bridge's own message, as the inspection's power-cycle is (inspection.rs);
//!   the stand-ins take it as the tow having brought the boat in (they put it at its dock, afloat).
//!   What the boat does next (its delivery proposed again from the dock) is the dispatcher's, as ever.
//!
//! The money is the measures' (sim/costs.toml `[aground]`): a tow's cost, charged when one is called.

use fleetmesh_decide::{Time, Uid as DUid};
use serde_json::{Value, json};

use super::snapshot::bridge_uid;
use super::{Actor, Decision, DecisionError};

/// How long a tow takes to reach a boat and bring it to its dock, s: a judgement. A harbour's
/// commercial towing answers in about half an hour to an hour (BoatUS and Sea Tow publish no figure;
/// their per-hour pricing, $300 an hour, is sim/costs.toml's), an operator's own launch sooner; 30
/// minutes, range 15 to 60.
pub const TOW_S: u32 = 1800;

/// The tow's word to the stand-ins: MAV_CMD_USER_1 with this as param1.
pub const TOW_DONE: f32 = 1.0;

/// Rules 31: how often the water under a boat aground is logged while it is, s: a judgement, often
/// enough to follow a tide's rise (about 0.3 m an hour at its fastest in a 2 m range) in steps of a
/// few centimetres.
pub const AGROUND_SAMPLE_S: i64 = 300;

/// Rules 31: how often the boats aground are looked at to see one float, s.
const AGROUND_LOOK_S: i64 = 10;

impl Decision {
    /// Rules 29: whether `uid` is a boat (what a tow can bring in).
    pub(super) fn is_boat(&self, uid: &DUid) -> bool {
        bridge_uid(uid)
            .and_then(|b| self.world.vehicles().into_iter().find(|c| c.uid == b))
            .is_some_and(|c| c.read(|v| v.kind == Some(crate::mav::Kind::Boat)))
    }

    /// Rules 29: the `tow` control of an alert about `uid`, while none is on its way to it.
    pub(super) fn tow_control(&self, alert: &str, uid: &DUid) -> Option<Value> {
        if !self.rules.aground_tow() || !self.is_boat(uid) || self.rt().controls.tows.contains_key(uid) {
            return None;
        }
        Some(json!({
            "id": "tow",
            "label": format!("Call a tow to bring {} to its dock (about {} min)", self.callsign_of(uid), TOW_S / 60),
            "why": "a tow boat comes out, pulls it off or takes it in hand, and brings it with what it carries to its dock (a tow's cost); until it comes, it stays where it is",
            "method": "POST",
            "path": format!("/api/alerts/{}/tow", super::controls::path_segment(alert)),
            "body": {},
        }))
    }

    /// Rules 29: a tow called for `uid` from alert `alert` (of kind `kind`).
    pub(super) fn call_tow(&self, by: &Actor, alert: &str, kind: &str, uid: &DUid, now: Time) -> Result<Value, DecisionError> {
        if !self.is_boat(uid) {
            return Err(DecisionError::new(409, format!("{} is not a boat: a tow brings in boats only", self.callsign_of(uid))));
        }
        if self.rt().controls.tows.contains_key(uid) {
            return Err(DecisionError::new(409, format!("a tow is on its way to {} already", self.callsign_of(uid))));
        }
        let detail = json!({ "alert": alert, "kind": kind, "control": "tow", "uid": uid.as_str(), "tow_s": TOW_S }).to_string();
        self.record_action(by, "alert.tow", &detail)?;
        let due = now.0 + i64::from(TOW_S) * 1000;
        self.rt().controls.tows.insert(uid.clone(), (due, alert.to_string()));
        let parcel = self.rt().jobs.get(uid).and_then(|j| j.parcel.clone());
        let name = self.callsign_of(uid);
        if self.rules.wait_controls() {
            let mut rec = self.keel_record(uid, now);
            rec["phase"] = json!("tow_called");
            rec["by"] = json!(by.operator().as_str());
            rec["alert"] = json!(alert);
            rec["tow_s"] = json!(TOW_S);
            self.log_delivery("disruption", Some(uid), parcel.as_deref(), &format!("a tow called for {name}"), rec);
        }
        self.log_delivery(
            "vehicle",
            Some(uid),
            parcel.as_deref(),
            &format!("a tow called for {name} by {}: it brings {name} to its dock in about {} min", by.operator(), TOW_S / 60),
            json!({ "action": "tow", "phase": "called", "by": by.operator().as_str(), "alert": alert, "tow_s": TOW_S }),
        );
        Ok(json!({ "alert": alert, "control": "tow", "uid": uid.as_str(), "due_in_s": TOW_S }))
    }

    /// Rules 29: each tow whose time is done brings its boat in (the tow's word to the stand-ins).
    pub(super) fn step_tows(&self) {
        if !self.rules.aground_tow() {
            return;
        }
        let now = fleetmesh_decide::Clock::now(&self.clock);
        let done: Vec<(DUid, String)> = {
            let rt = self.rt();
            rt.controls.tows.iter().filter(|(_, (due, _))| now.0 >= *due).map(|(u, (_, a))| (u.clone(), a.clone())).collect()
        };
        for (uid, alert) in done {
            self.rt().controls.tows.remove(&uid);
            let Some(b) = bridge_uid(&uid) else { continue };
            let Some(cell) = self.world.vehicles().into_iter().find(|c| c.uid == b) else { continue };
            let parcel = self.rt().jobs.get(&uid).and_then(|j| j.parcel.clone());
            let name = self.callsign_of(&uid);
            if self.rules.wait_controls() {
                // rules 31: the tow reaches it and takes it off (one time in this model), logged
                // with the water under it where it lay
                let mut rec = self.keel_record(&uid, now);
                rec["phase"] = json!("tow");
                rec["alert"] = json!(alert);
                self.log_delivery("disruption", Some(&uid), parcel.as_deref(), &format!("the tow reaches {name}"), rec.clone());
                rec["phase"] = json!("refloated");
                rec["by"] = json!("tow");
                self.log_delivery("disruption", Some(&uid), parcel.as_deref(), &format!("{name} is afloat again, in the tow's hands"), rec);
                self.rt().controls.aground_since.remove(&uid);
                // the tow puts it at its dock: a jump its own dead reckoning would read as a spoofed
                // receiver; the reckoning starts again there and a stop the cross-check put on it
                // is lifted (the person's own hold stays theirs)
                let lifted = {
                    let mut rt = self.rt();
                    rt.vessel_dr.remove(&uid);
                    rt.depth_apart_since.remove(&uid);
                    rt.suspect_stops.remove(&uid).is_some()
                };
                if lifted {
                    cell.write(|v| v.position_suspect = false);
                    self.rt().issues.remove(&format!("spoof_suspected:{uid}"));
                    self.log_delivery("nav", Some(&uid), None, &format!("{uid} was towed to its dock: its reckoning starts again there, and the stop for its suspect position is lifted"), json!({ "state": "cross_check_clear", "tow": true }));
                }
            }
            cell.send(&crate::mav::command_long(cell.sysid, crate::mav::apm::MavCmd::MAV_CMD_USER_1, 0, [TOW_DONE, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]));
            self.log_delivery(
                "vehicle",
                Some(&uid),
                parcel.as_deref(),
                &format!("the tow has brought {name} to its dock{}", parcel.as_deref().map_or(String::new(), |p| format!(" with {p} aboard"))),
                json!({ "action": "tow", "phase": "done", "alert": alert }),
            );
        }
        self.look_for_floating(now);
    }

    /// Rules 31: a boat aground that floats again with no tow (the tide) is logged so, with the
    /// water under it; one whose tow is on its way is left to the tow.
    fn look_for_floating(&self, now: Time) {
        if !self.rules.wait_controls() {
            return;
        }
        let aground: Vec<DUid> = {
            let mut rt = self.rt();
            if rt.controls.aground_since.is_empty() || now.0 - rt.controls.aground_look_ms < AGROUND_LOOK_S * 1000 {
                return;
            }
            rt.controls.aground_look_ms = now.0;
            rt.controls.aground_since.keys().filter(|u| !rt.controls.tows.contains_key(*u)).cloned().collect()
        };
        let world = self.snapshot();
        for uid in aground {
            if self.aground_depth(&uid, &world).is_some() {
                continue;
            }
            let mut rec = self.keel_record(&uid, now);
            rec["phase"] = json!("refloated");
            rec["by"] = json!("tide");
            self.rt().controls.aground_since.remove(&uid);
            let parcel = self.rt().jobs.get(&uid).and_then(|j| j.parcel.clone());
            self.log_delivery("disruption", Some(&uid), parcel.as_deref(), &format!("{} floats again on the tide", self.callsign_of(&uid)), rec);
        }
    }

    /// Rules 31: a boat aground, as the bridge reads it (`depth` of water where it is against its
    /// `draft`): logged when it first is (`aground`) and every [`AGROUND_SAMPLE_S`] while it stays
    /// (`aground_depth`), for the measure to price a tow against waiting for the tide.
    pub(super) fn note_aground(&self, uid: &DUid, depth: f64, draft: f64, now: Time) {
        if !self.rules.wait_controls() {
            return;
        }
        let phase = {
            let mut rt = self.rt();
            match rt.controls.aground_since.get_mut(uid) {
                None => {
                    rt.controls.aground_since.insert(uid.clone(), (now.0, now.0));
                    "aground"
                }
                Some((_, last)) if now.0 - *last >= AGROUND_SAMPLE_S * 1000 => {
                    *last = now.0;
                    "aground_depth"
                }
                Some(_) => return,
            }
        };
        let mut rec = self.keel_record(uid, now);
        rec["phase"] = json!(phase);
        rec["depth_m"] = json!((depth * 100.0).round() / 100.0);
        rec["draft_m"] = json!((draft * 100.0).round() / 100.0);
        rec["under_keel_m"] = json!(((depth - draft) * 100.0).round() / 100.0);
        let parcel = self.rt().jobs.get(uid).and_then(|j| j.parcel.clone());
        let words = if phase == "aground" { "is aground" } else { "is still aground" };
        self.log_delivery("disruption", Some(uid), parcel.as_deref(), &format!("{} {words}: {depth:.2} m of water under a {draft:.2} m draft", self.callsign_of(uid)), rec);
    }

    /// Rules 31: what the measure reads of a boat aground now: since when (s into the run, and how
    /// long), the depth of water and the tide where it is (the nearest fresh sample of the weather
    /// feed within the flood rule's reach), its draft and what is under its keel.
    pub(super) fn keel_record(&self, uid: &DUid, now: Time) -> Value {
        let since = self.rt().controls.aground_since.get(uid).map(|(s, _)| *s);
        let draft = self.snapshot().vehicles.get(uid).and_then(|v| v.platform.as_ref()).and_then(|p| p.draft_m);
        let pos = bridge_uid(uid).and_then(|b| self.world.vehicles().into_iter().find(|c| c.uid == b)).and_then(|c| c.read(|v| v.pos)).map(|(lat, lon)| fleetmesh_decide::LonLat::new(lon, lat));
        let (depth, tide) = {
            let feed = self.feed();
            let near = pos.and_then(|p| {
                feed.weather
                    .iter()
                    .map(|w| (fleetmesh_decide::geo::haversine_m(w.at, p), w))
                    .filter(|(d, _)| *d <= fleetmesh_decide::rules::FLOOD_NEAR_M)
                    .min_by(|a, b| a.0.total_cmp(&b.0))
                    .map(|(_, w)| (w.depth_m, w.tide_m))
            });
            near.unwrap_or((None, None))
        };
        let r2 = |x: f64| (x * 100.0).round() / 100.0;
        json!({
            "uid": uid.as_str(),
            "aground_since_s": since.map(|s| self.scenario_s(Time(s))),
            "aground_s": since.map(|s| ((now.0 - s) / 1000).max(0)),
            "depth_m": depth.map(r2),
            "tide_m": tide.map(r2),
            "draft_m": draft.map(r2),
            "under_keel_m": depth.zip(draft).map(|(d, k)| r2(d - k)),
        })
    }
}
