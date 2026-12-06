//! Inbox alerts, from what the bridge already detects: a lost link (no telemetry for more
//! than 3 expected intervals: 3 s when streaming, 60 s for an AUV reporting by
//! HIGH_LATENCY2 over its acoustic link; see `link::STALE_INTERVALS`), NOT MOVING, a vehicle
//! that left its task, a failed task, an ACK timeout, and (rules 5) a vehicle that may run an
//! order nothing confirmed: its start went out before the link was lost (op `unconfirmed`),
//! and it is in that order's mode now, or still out of contact.
//!
//! Derived from the current state on every read, so an alert clears itself when its cause
//! does (the link comes back, the vehicle gets a new task). Op alerts look only at each
//! vehicle's latest op: an old failure stops mattering once the vehicle has been re-tasked.
//! Acknowledge and snooze are console work (C.5).

use serde::Serialize;

use crate::tasks::{OpSnapshot, OpState};

/// One of ours silent this long, s, raises `silent_long` beside its `lost_link` (2026-12-02): the
/// lost link is a notice of what its failsafe does, the officer's to settle; a silence this long
/// asks the person whether the vehicle may be lost (they flag it for the Review, or wait). Silence
/// alone never presumes a loss in the engine (rules 30): this only asks.
pub const SILENT_ASK_S: f64 = 300.0;

/// The alerts that put a decision to the person now (the console's `DECISION_ALERTS` names the
/// same): a return that failed its tries, an order nothing confirmed that may be running, one of
/// ours silent five minutes, a vessel whose own sensors contradict its position, and from rules 25
/// a vehicle down, a hub out of power, an area published or closed ahead of a vehicle, a vehicle on
/// the ground away from a hub, and the weather past a hard limit at a hub; from rules 26 a pack
/// whose voltage disagrees with its gauge.
pub const DECISION_KINDS: &[&str] =
    &["return_failed", "may_be_running", "silent_long", "spoof_suspected", "vehicle_down", "hub_outage", "restriction_ahead", "landed_away", "hub_weather", "pack_suspect"];
use crate::vehicle::{Uid, VehicleCell};

#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum Severity {
    High,
    Medium,
    /// Something the operator may want to know that asks nothing of them (`identify_meanwhile`,
    /// `node_lost`): listed after the rest, never counted as a warning.
    Info,
}

#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct Alert {
    /// Stable while the condition lasts: `link:<uid>` or `op:<op id>`.
    pub id: String,
    /// lost_link | not_moving | left_task | task_failed | ack_timeout | may_be_running |
    /// restore_pending (rules 6: a platform's own lost-link failsafe not confirmed back after
    /// way home crosses land) | identify_holding | identify_lost | identify_timed_out |
    /// identify_held (rules 21) | identify_meanwhile (rules 23: another vehicle identified an
    /// out of action; rules 25) | node_lost (rules 30: one of ours confirmed lost, for
    /// information; its lost_link, restore_pending and may_be_running alerts close behind it) |
    /// node_reported_again (rules 30: one confirmed lost reported again, the loss revoked) |
    /// silent_long (one of ours silent past [`SILENT_ASK_S`]: whether it may be lost is the
    /// person's question, beside the lost_link notice its failsafe answers) |
    /// signed for, its fire having ended on the window, the rounds, the target leaving, a cease
    /// or the assessment) | nav_monitor (the navigation monitor proposed a safe order) |
    /// drop_not_clear (a delivery's drop zone did not look clear: the parcel was kept) |
    /// zone_not_approved (parcels wait for a drop zone a person has not approved) |
    /// return_failed (a return to a hub failed and automation stopped trying it) |
    /// delivery_failed (a delivery failed its tries and automation gave the parcel up)
    pub kind: &'static str,
    pub severity: Severity,
    pub uid: Uid,
    pub callsign: Option<String>,
    pub detail: String,
    /// When the condition started (wall clock, seconds).
    pub since_t: f64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub op_id: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub intent_id: Option<u64>,
    /// An issue automation raised (docs/DECISIONS.md 2026-11-25): what the problem is, what
    /// automation already did about it, and the response it recommends. Absent on the alerts the
    /// bridge derives from a vehicle's state, whose kind says as much (the console words them).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub issue: Option<IssueText>,
    /// Rules 3: the traffic track an alert is about (`traffic_*` kinds), as `/api/traffic` names it.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub track_id: Option<String>,
    /// ... and, for `traffic_broadcast_disagrees`, the broadcast's track and the one the company's
    /// sensors see instead, in that order.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub track_ids: Vec<String>,
}

/// What an issue alert tells the person, in three parts.
#[derive(Debug, Clone, PartialEq, Serialize)]
pub struct IssueText {
    /// what happened
    pub problem: String,
    /// what automation already did about it
    pub did: String,
    /// what the person might do (often nothing: automation has done the safe thing)
    pub recommend: String,
}

pub(super) fn callsign(cell: &VehicleCell) -> Option<String> {
    cell.read(|v| {
        v.identity
            .as_ref()
            .and_then(|i| i.str("callsign"))
            .map(str::to_string)
    })
}

/// What an op's state says, if it needs the operator.
fn op_alert(op: &OpSnapshot) -> Option<(&'static str, Severity)> {
    match op.state {
        OpState::Failed if op.detail.starts_with("no ACK") => Some(("ack_timeout", Severity::High)),
        OpState::Failed if op.detail.starts_with("vehicle left the task") => {
            Some(("left_task", Severity::High))
        }
        OpState::Failed => Some(("task_failed", Severity::Medium)),
        s if !s.is_terminal() && op.detail.starts_with("NOT MOVING") => {
            Some(("not_moving", Severity::High))
        }
        _ => None,
    }
}

/// All current alerts, most severe first, then oldest first.
/// Rules 28: what an alert is about, without the kind its id may carry (`<kind>@<subject>`): the
/// issue's key, the order's or the parcel's alert.
pub fn subject(id: &str) -> &str {
    id.split_once('@').map_or(id, |(_, s)| s)
}

pub fn alerts(
    vehicles: &[std::sync::Arc<VehicleCell>],
    ops: &[OpSnapshot],
    now_wall: f64,
) -> Vec<Alert> {
    // each op's vehicle by uid, not by a search of the fleet for each (bd murmur-jvdc:
    // Saturation's hundreds of alerts each searched 3,602 vehicles)
    let by_uid: std::collections::HashMap<Uid, &std::sync::Arc<VehicleCell>> = vehicles.iter().map(|c| (c.uid, c)).collect();
    let mut out = Vec::new();
    for cell in vehicles {
        // rules 25: a vehicle that reported damage of its own, while the run lasts
        if let Some(d) = cell.read(|v| v.damage) {
            let mut detail = format!("reports {} since t={:.1}", d.describe(), d.since);
            // rules 24: how it came down, and where
            if let Some(how) = d.how {
                detail.push_str(&format!(", by {how}"));
                if let Some((lat, lon)) = d.at {
                    detail.push_str(&format!(" at {lat:.5},{lon:.5}"));
                }
            }
            if d.mobility {
                detail.push_str(": it cannot move, so an order will not move it");
            }
            if d.payload_loss {
                detail.push_str(if d.mobility { "; its payload can't be used" } else { ": its payload can't be used" });
            }
            out.push(Alert {
                id: format!("damaged:{}", cell.uid),
                kind: "damaged",
                severity: Severity::High,
                uid: cell.uid,
                callsign: callsign(cell),
                detail,
                since_t: d.since,
                op_id: None,
                intent_id: None,
                issue: None,
                track_id: None,
                track_ids: Vec::new(),
            });
        }
        let link = cell.link_snapshot(crate::clock::mono());
        if let Some(last) = link.last_rx_t
            && now_wall - last > link.stale_after_s()
        {
            out.push(Alert {
                id: format!("link:{}", cell.uid),
                kind: "lost_link",
                severity: Severity::High,
                uid: cell.uid,
                callsign: callsign(cell),
                detail: format!("no telemetry since t={last:.1}"),
                since_t: last,
                op_id: None,
                intent_id: None,
                issue: None,
                track_id: None,
                track_ids: Vec::new(),
            });
            if now_wall - last >= SILENT_ASK_S {
                out.push(Alert {
                    id: format!("silent:{}", cell.uid),
                    kind: "silent_long",
                    severity: Severity::High,
                    uid: cell.uid,
                    callsign: callsign(cell),
                    detail: format!("no telemetry since t={last:.1}, {:.0} min", (now_wall - last) / 60.0),
                    since_t: last + SILENT_ASK_S,
                    op_id: None,
                    intent_id: None,
                    issue: None,
                    track_id: None,
                    track_ids: Vec::new(),
                });
            }
        }
    }
    for op in ops {
        if op.state == OpState::Unconfirmed {
            if let Some(a) = may_be_running(&by_uid, op, now_wall) {
                out.push(a);
            }
            continue;
        }
        let Some((kind, severity)) = op_alert(op) else {
            continue;
        };
        let since_t = op.history.last().map_or(0.0, |h| h.t);
        out.push(Alert {
            id: format!("op:{}", op.id),
            kind,
            severity,
            uid: op.uid,
            callsign: by_uid.get(&op.uid).and_then(|c| callsign(c)),
            detail: op.detail.clone(),
            since_t,
            op_id: Some(op.id),
            intent_id: (op.intent_id != 0).then_some(op.intent_id),
            issue: None,
            track_id: None,
            track_ids: Vec::new(),
        });
    }
    out.sort_by(|a, b| {
        a.severity
            .cmp(&b.severity)
            .then(a.since_t.total_cmp(&b.since_t))
            .then(a.id.cmp(&b.id))
    });
    out
}

/// An op whose start went out unconfirmed (the latest on its vehicle): the vehicle in that
/// order's mode (armed, for a mission) may be running it though nothing confirmed it, and
/// whatever became of its intent; out of contact, it may be. None when the vehicle is heard
/// and in another mode.
fn may_be_running(
    vehicles: &std::collections::HashMap<Uid, &std::sync::Arc<VehicleCell>>,
    op: &OpSnapshot,
    now_wall: f64,
) -> Option<Alert> {
    let cell = *vehicles.get(&op.uid)?;
    let link = cell.link_snapshot(crate::clock::mono());
    let silent = link
        .last_rx_t
        .is_none_or(|last| now_wall - last > link.stale_after_s());
    let (mode, armed, kind) = cell.read(|v| (v.mode.clone(), v.armed, v.kind));
    let caps = kind.and_then(crate::tasks::caps);
    let want = caps.and_then(|c| match op.task {
        crate::tasks::TaskKind::Hold => Some(c.hold),
        crate::tasks::TaskKind::Rtl => c.rtl.or(Some(c.auto)),
        _ => Some(c.auto),
    });
    let mission = !matches!(op.task, crate::tasks::TaskKind::Hold | crate::tasks::TaskKind::Rtl);
    let running = want.is_some() && mode.as_deref() == want && (armed || !mission);
    let (severity, detail) = if running {
        (
            Severity::High,
            format!(
                "in {}{}: it may be running the {} of i{} (its start went out before the link was lost, and nothing confirmed it); look at what the vehicle does",
                mode.as_deref().unwrap_or("?"),
                if armed { ", armed" } else { "" },
                op.task.name(),
                op.intent_id
            ),
        )
    } else if silent {
        (
            Severity::Medium,
            format!(
                "out of contact: it may be running the {} of i{} (its start went out before the link was lost)",
                op.task.name(),
                op.intent_id
            ),
        )
    } else {
        return None;
    };
    Some(Alert {
        id: format!("op:{}", op.id),
        kind: "may_be_running",
        severity,
        uid: op.uid,
        callsign: callsign(cell),
        detail,
        since_t: op.history.last().map_or(0.0, |h| h.t),
        op_id: Some(op.id),
        intent_id: (op.intent_id != 0).then_some(op.intent_id),
        issue: None,
        track_id: None,
        track_ids: Vec::new(),
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::tasks::{HistoryEntry, TaskKind};

    fn op(id: u64, state: OpState, detail: &str) -> OpSnapshot {
        OpSnapshot {
            id,
            tasking: 1,
            intent_id: 7,
            task: TaskKind::Orbit,
            uid: 3,
            sysid: 3,
            state,
            detail: detail.into(),
            progress: None,
            history: vec![HistoryEntry { state, t: 100.0 }],
        }
    }

    #[test]
    fn a_long_silence_asks_beside_the_lost_link() {
        let cell = crate::tasks::tests::heard_cell(3, 1000.0);
        let kinds = |now: f64| alerts(std::slice::from_ref(&cell), &[], now).iter().map(|a| (a.kind, a.since_t)).collect::<Vec<_>>();
        assert_eq!(kinds(1000.0 + SILENT_ASK_S - 1.0), [("lost_link", 1000.0)], "a notice its failsafe answers");
        assert_eq!(kinds(1000.0 + SILENT_ASK_S), [("lost_link", 1000.0), ("silent_long", 1000.0 + SILENT_ASK_S)], "and now the question");
        assert!(kinds(1000.0 + 1.0).is_empty(), "heard a second ago");
    }

    #[test]
    fn op_states_become_alerts() {
        let ops = [
            op(1, OpState::Failed, "no ACK for DO_SET_MODE after 5 tries"),
            op(
                2,
                OpState::Failed,
                "vehicle left the task, now in RTL: Failsafe",
            ),
            op(3, OpState::Failed, "mission rejected"),
            op(
                4,
                OpState::Active,
                "NOT MOVING for 12s (aground or stuck?) · waypoint 1/2",
            ),
            op(5, OpState::Active, "executing"),
            op(6, OpState::Done, "on station"),
        ];
        let a = alerts(&[], &ops, 200.0);
        let kinds: Vec<_> = a.iter().map(|a| a.kind).collect();
        assert_eq!(
            kinds,
            ["ack_timeout", "left_task", "not_moving", "task_failed"]
        );
        assert_eq!(a[0].intent_id, Some(7));
    }
}
