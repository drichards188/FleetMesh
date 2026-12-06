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
            cell.send(&crate::mav::command_long(cell.sysid, crate::mav::apm::MavCmd::MAV_CMD_USER_1, 0, [TOW_DONE, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0]));
            let parcel = self.rt().jobs.get(&uid).and_then(|j| j.parcel.clone());
            let name = self.callsign_of(&uid);
            self.log_delivery(
                "vehicle",
                Some(&uid),
                parcel.as_deref(),
                &format!("the tow has brought {name} to its dock{}", parcel.as_deref().map_or(String::new(), |p| format!(" with {p} aboard"))),
                json!({ "action": "tow", "phase": "done", "alert": alert }),
            );
        }
    }
}
