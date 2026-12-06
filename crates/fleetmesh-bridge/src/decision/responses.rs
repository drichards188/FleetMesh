//! Rules 28 ([`fleetmesh_decide::ALERT_CONTROLS_SINCE`], docs/design/disruptions.md section 8.9):
//! every alert offers a control that changes its outcome, and the loops close (the officer-chain
//! audit of 2026-12-06, A2 and B4).
//!
//! - A failed parcel may be ordered again (`order_again`): it is back at its hub with fresh tries.
//! - A vehicle whose return failed may be landed where it is or sent home again by the person
//!   (`land`, `home`): the person's own orders, decided as any order is.
//! - A vehicle whose position is suspect may be kept stopped until the person releases it
//!   (`hold`, `release`), whatever its fix says meanwhile.
//! - A card held short of an area closes once a recall took its vehicle home, and a person's own
//!   closure sends round it, without a card each, every vehicle whose drop point is outside it.
//! - A play whose time ran out is raised again (`play_expired`), with the control to adopt it again.
//!
//! Each control is logged as `operator.action` `alert.<control>`, naming the alert.

use fleetmesh_decide::plays::{Play, PlayKind};
use fleetmesh_decide::{Time, Uid as DUid};
use serde_json::{Value, json};

use super::delivery_rt::{Issue, Job, PState, Stage};
use super::snapshot::bridge_uid;
use super::{Actor, Decision, DecisionError, IntentRequest};

/// The kind of a play's alert once its time ran out.
pub const PLAY_EXPIRED: &str = "play_expired";

/// A job waiting while the person keeps its vehicle stopped (its position suspect).
pub const SPOOF_HOLD: &str = "spoof_hold";

impl Decision {
    /// Rules 28: a play whose time ran out, raised again with the control to adopt it again.
    pub(super) fn raise_play_expired(&self, p: Play) {
        let id = format!("{PLAY_EXPIRED}:{}", p.id);
        let what = match (&p.scope, &p.area) {
            (Some(s), _) => format!("the stand-down of {s}"),
            (None, Some(a)) => format!("the closure {}", a.name.clone().unwrap_or_else(|| format!("round {:.5},{:.5}", a.lat, a.lon))),
            _ => format!("the {} at {}", p.kind.as_str().replace('_', " "), self.hub_name(&p.hub)),
        };
        let held = match p.kind {
            PlayKind::StandDown => "its vehicles take trips again",
            PlayKind::GroundStop => "its hub's departures go again",
            PlayKind::Closure => "routes may cross the area again",
            PlayKind::Divert => "the hub's parcels and vehicles are its own again",
            PlayKind::Limits => "the orders it answered are held for a person again",
        };
        self.rt().controls.expired_plays.insert(id.clone(), p.clone());
        self.raise(
            id,
            Issue {
                kind: PLAY_EXPIRED,
                uid: p.uids.first().cloned(),
                problem: format!("{what} (play {}, by {}) ended at its time limit, not lifted: {held}", p.id, p.by),
                did: "nothing: the play's time ran out".into(),
                recommend: "adopt it again if what it guarded against still stands (the vehicles not yet inspected, the conditions not yet clear); otherwise mark it seen".into(),
                at_wall_s: crate::clock::wall(),
                until_ms: None,
                intent: None,
                track_ids: Vec::new(),
            },
        );
    }

    /// Rules 28: an expired play's alert closes once a play of its kind and hub (and its vehicles)
    /// is in force again.
    pub(super) fn settle_play_expired(&self) {
        let plays = self.plays_in_force();
        let mut rt = self.rt();
        let done: Vec<String> = rt
            .controls
            .expired_plays
            .iter()
            .filter(|(_, e)| plays.iter().any(|p| p.kind == e.kind && p.hub == e.hub && p.uids == e.uids && p.area == e.area))
            .map(|(k, _)| k.clone())
            .collect();
        for k in done {
            rt.controls.expired_plays.remove(&k);
            rt.issues.remove(&k);
            rt.controls.clear_why.insert(k, "a play of its kind is in force again".into());
        }
    }

    /// Rules 28: the request that adopts an expired play again, as the person asked for it.
    pub(super) fn play_again_body(&self, p: &Play) -> Value {
        let mut b = json!({ "kind": p.kind, "hub": p.hub });
        if !p.codes.is_empty() {
            b["codes"] = json!(p.codes);
        }
        if !p.limits.is_empty() {
            b["limits"] = json!(p.limits);
        }
        if p.recall {
            b["recall"] = json!(true);
        }
        if let Some(a) = &p.area {
            b["area"] = json!(a);
        }
        if !p.uids.is_empty() {
            b["scope"] = json!({ "uids": p.uids });
        }
        if let Some(t) = &p.to {
            b["to"] = json!(t);
        }
        b
    }

    /// Rules 28: a failed parcel ordered again by the person: back at its hub, ready, with fresh
    /// tries (a parcel lost with its vehicle is made up again at its hub).
    pub(super) fn order_again(&self, by: &Actor, alert: &str, parcel: &str, now: Time) -> Result<Value, DecisionError> {
        let hub = {
            let rt = self.rt();
            let Some(r) = rt.parcels.get(parcel) else { return Err(DecisionError::new(404, format!("no parcel {parcel}"))) };
            if r.state != PState::Failed {
                return Err(DecisionError::new(409, format!("{parcel} has not failed (it is {})", r.state.name())));
            }
            r.spec.from.clone()
        };
        let detail = json!({ "alert": alert, "kind": "delivery_failed", "control": "order_again", "parcel": parcel }).to_string();
        self.record_action(by, "alert.order_again", &detail)?;
        {
            let mut rt = self.rt();
            if let Some(r) = rt.parcels.get_mut(parcel) {
                r.state = PState::Ready;
                r.vehicle = None;
                r.assigned_ms = None;
                r.loaded_ms = None;
                r.tries = 0;
                r.returns = 0;
                r.pack_returns = 0;
                r.person_rejections = 0;
                r.failure = None;
                r.not_before_ms = now.0;
            }
            rt.issues.remove(super::alerts::subject(alert));
        }
        self.log_delivery(
            "parcel",
            None,
            Some(parcel),
            &format!("parcel {parcel} ordered again by {}: ready at {} with fresh tries", by.operator(), self.hub_name(&hub)),
            json!({ "state": "ready", "again": true, "by": by.operator().as_str(), "alert": alert, "hub": hub }),
        );
        Ok(json!({ "alert": alert, "control": "order_again", "parcel": parcel }))
    }

    /// Rules 28: a vehicle whose return failed, landed where it is (`land`: the person's own
    /// land-now order, decided as any order is) or sent home again (`home`: the dispatcher proposes
    /// its return afresh).
    pub(super) async fn after_return_failed(&self, by: &Actor, alert: &str, uid: &DUid, control: &str, now: Time) -> Result<Value, DecisionError> {
        self.land_or_home(by, alert, "return_failed", uid, control, now).await
    }

    /// Rules 28 (`return_failed`), rules 31 ([`fleetmesh_decide::WAIT_CONTROLS_SINCE`]: `nav_wait`,
    /// `may_be_running`): the vehicle an alert of `kind` is about landed where it is (`land`: the
    /// person's own land-now order) or brought home (`home`: the dispatcher proposes its return
    /// afresh, with what it carries; one not heard is sent once it is).
    pub(super) async fn land_or_home(&self, by: &Actor, alert: &str, kind: &str, uid: &DUid, control: &str, now: Time) -> Result<Value, DecisionError> {
        let Some(b) = bridge_uid(uid) else { return Err(DecisionError::new(404, format!("no vehicle {uid}"))) };
        let detail = json!({ "alert": alert, "kind": kind, "control": control, "uid": uid.as_str() }).to_string();
        self.record_action(by, &format!("alert.{control}"), &detail)?;
        self.rt().issues.remove(alert);
        let why = match kind {
            "nav_wait" => "it waits for its navigation",
            "may_be_running" => "it may be running an order nothing confirmed",
            _ => "its return failed",
        };
        if control == "land" {
            let req = IntentRequest {
                task: "land_now".into(),
                uids: vec![b],
                params: Default::default(),
                constraints: Default::default(),
                rationale: Some(format!("{}: land {} where it is: {why} ({alert})", by.operator(), self.callsign_of(uid))),
                group: None,
            };
            let out = self.submit(by, req).await?;
            return Ok(json!({ "alert": alert, "control": control, "intent": out.id.0, "state": format!("{:?}", out.state) }));
        }
        let parcel = self.rt().jobs.get(uid).and_then(|j| j.parcel.clone());
        {
            let mut rt = self.rt();
            rt.return_failures.remove(uid);
            rt.jobs.insert(uid.clone(), Job::new(parcel.clone(), Stage::Return, None, now.0));
        }
        self.log_delivery("vehicle", Some(uid), parcel.as_deref(), &format!("{} by {}: its return proposed again", self.callsign_of(uid), by.operator()), json!({ "action": "home", "by": by.operator().as_str(), "alert": alert }));
        Ok(json!({ "alert": alert, "control": control }))
    }

    /// Rules 28: a vehicle whose position is suspect, kept stopped by the person until they release
    /// it (`hold`): the dispatcher sends it nothing and its job waits, whatever its fix says
    /// meanwhile; `release` lets automation have it again once its position is trusted.
    pub(super) fn spoof_control(&self, by: &Actor, alert: &str, uid: &DUid, control: &str, now: Time) -> Result<Value, DecisionError> {
        let held = self.rt().controls.spoof_held.contains(uid);
        match (control, held) {
            ("hold", true) => return Err(DecisionError::new(409, format!("{} is held already", self.callsign_of(uid)))),
            ("release", false) => return Err(DecisionError::new(409, format!("{} is not held by a person", self.callsign_of(uid)))),
            _ => {}
        }
        let detail = json!({ "alert": alert, "kind": "spoof_suspected", "control": control, "uid": uid.as_str() }).to_string();
        self.record_action(by, &format!("alert.{control}"), &detail)?;
        let name = self.callsign_of(uid);
        let held_id = format!("spoof_held:{uid}");
        if control == "hold" {
            {
                let mut rt = self.rt();
                rt.controls.spoof_held.insert(uid.clone());
                if let Some(j) = rt.jobs.get_mut(uid) {
                    j.waits_person = Some(SPOOF_HOLD);
                }
            }
            self.keep_issue(
                held_id,
                Issue {
                    kind: "spoof_suspected",
                    uid: Some(uid.clone()),
                    problem: format!("{name} is kept stopped by {}: its position was suspect", by.operator()),
                    did: "the dispatcher sends it nothing and its job waits until you release it, whatever its fix says meanwhile".into(),
                    recommend: "release it once you have confirmed where it is by other means, or have it recovered".into(),
                    at_wall_s: crate::clock::wall(),
                    until_ms: None,
                    intent: None,
                    track_ids: Vec::new(),
                },
                i64::MAX / 4,
                now,
            );
        } else {
            let mut rt = self.rt();
            rt.controls.spoof_held.remove(uid);
            if let Some(j) = rt.jobs.get_mut(uid).filter(|j| j.waits_person == Some(SPOOF_HOLD)) {
                j.waits_person = None;
                j.not_before_ms = now.0;
            }
            rt.issues.remove(&held_id);
        }
        self.log_delivery("vehicle", Some(uid), None, &format!("{name} by {}: {control} (its position was suspect)", by.operator()), json!({ "action": control, "by": by.operator().as_str(), "alert": alert }));
        Ok(json!({ "alert": alert, "control": control, "uid": uid.as_str() }))
    }

    /// Rules 28: the cards held short of an area whose vehicle no longer waits on it (a recall or a
    /// stand-down took it home, or its job is over) close.
    pub(super) fn settle_keepout_cards(&self) {
        let stood = self.stood_down();
        let mut rt = self.rt();
        let moot: Vec<String> = rt
            .issues
            .iter()
            .filter(|(k, i)| k.starts_with("keepout:") && i.kind == "restriction_ahead")
            .filter(|(_, i)| {
                i.uid.as_ref().is_some_and(|u| match rt.jobs.get(u) {
                    None => true,
                    Some(j) => stood.contains(u) || j.parcel.as_ref().is_some_and(|p| rt.recalled.contains_key(p)),
                })
            })
            .map(|(k, _)| k.clone())
            .collect();
        for k in moot {
            rt.issues.remove(&k);
            rt.controls.clear_why.insert(k, "its vehicle no longer waits on the area (recalled, stood down, or its job over)".into());
        }
    }

    /// Rules 28: whether a vehicle is held short only of the person's own closures, each with its
    /// drop point outside: then it goes round them (the person's closure planned it so), with no
    /// card of its own. The areas it goes round are marked so.
    pub(super) fn round_own_closures(&self, uid: &DUid) -> bool {
        if !self.rules.alert_controls() {
            return false;
        }
        let held: Vec<String> = {
            let rt = self.rt();
            rt.keepout_held
                .iter()
                .filter(|(aid, u)| u == uid && rt.restrictions.iter().any(|(x, _, _)| x == aid) && !rt.controls.sent_round.contains(&(aid.clone(), u.clone())))
                .map(|(aid, _)| aid.clone())
                .collect()
        };
        if held.is_empty() || held.iter().any(|aid| !aid.starts_with("closure-") || self.drop_inside_area(uid, &format!("keepout:{aid}:{uid}"))) {
            return false;
        }
        let mut rt = self.rt();
        for aid in held {
            rt.controls.sent_round.insert((aid.clone(), uid.clone()));
            rt.issues.remove(&format!("keepout:{aid}:{uid}"));
        }
        true
    }
}
