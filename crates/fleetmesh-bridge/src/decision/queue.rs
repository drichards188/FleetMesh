//! The safe command queue in the bridge (rules 5, murmur-5p4): orders for vehicles the link
//! can't carry them to right now are held, not sent into a dead link, and survive a bridge
//! restart.
//!
//! - **Dispatch or queue.** An approved intent goes to [`fleetmesh_decide::Engine::dispatch_or_queue`]
//!   with the world now: dispatched when every vehicle is reachable (heard within its link's
//!   lost-link time; a mission upload also needs a link that is not an AUV's acoustic modem),
//!   else queued with a deadline (`[queue]` per kind in `sim/policy.toml`). A newer order
//!   queued for a vehicle voids an older queued one (the newest order stands), as a dispatch
//!   already did.
//! - **Dequeue.** Each tick, every queued intent is offered to the engine with a fresh
//!   snapshot ([`fleetmesh_decide::Engine::dequeue`]): still unreachable, nothing happens;
//!   reachable, its checks run on the world then and the engine dispatches it, sends it back
//!   to the inbox, or voids it (also when a newer order for one of its vehicles stands: an
//!   older order never goes over a newer one).
//! - **Requeue.** A dispatched order whose link is lost before its vehicle started it ends
//!   its op `requeued` (`tasks::exec`); when every op of the order ended so, it goes back to
//!   the queue ([`fleetmesh_decide::Engine::requeue`]), re-checked before it is sent again, and
//!   then delivered asking the vehicle what it holds first (`Resume::Verify`). An op that
//!   follows an order its vehicle had started waits for a lost link the kind's queue wait,
//!   120 s at most. A newer order queued for a vehicle stops an older order's op there that
//!   has not started (failed, "abandoned").
//! - **Restart.** The bridge keeps a pointer to its log and the ids it leaves open
//!   (`logs/audit/.resume-<http port>.json`, rewritten when that set changes, with the pid of
//!   the bridge that writes it); a clean shutdown deletes it. A bridge that starts within
//!   `FLEETMESH_RESUME_WINDOW_S` (900 s) of the last write of a pointer left behind (a crash),
//!   whose writer is no longer running, replays that log and carries every open vehicle intent
//!   over (`intent.resumed`): queued (and approved, or dispatched but never started) ones
//!   continue queued, re-checked before they go (a human's approval goes back to the inbox)
//!   and, if they may have been delivered, checked against what the vehicle holds first;
//!   dispatched ones some vehicle had started are followed there (`Resume::Adopt`), never
//!   sent again. The log must match its anchors (a crash leaves no shutdown anchor), each
//!   intent's vehicles must be the same platforms under the same uids in this run's fleet,
//!   and an approval must be by an operator of this run, or that intent is not carried.
//!   `FLEETMESH_RESUME=0` turns this off, `FLEETMESH_RESUME=<log.jsonl>` resumes from that log.
//! - **Reboots.** A vehicle whose time since boot went back is logged (`vehicle.rebooted`);
//!   its running op ends (`tasks::exec`), and its boot instant is a fact the dequeue
//!   re-check compares with the approval.
//! - **Rules 7** (`QUEUE_FOLLOWUPS_SINCE`). Each op logs its start before sending it
//!   ([`Decision::write_ahead_hook`]: `op.state` starting, `ahead`), so a crash right after a
//!   start still leaves the order may-have-started; a mission waits in the queue while its
//!   as a dispatched one does (no fallback).

use std::collections::{BTreeMap, HashMap};
use std::path::{Path, PathBuf};
use std::time::Duration;

use fleetmesh_decide::queue::{self as dq, Reach};
use fleetmesh_decide::replay::{ReplayOptions, RulesAccepted, replay_str_with};
use fleetmesh_decide::{
    Dequeued, DispatchOrder, HandedOverFrom, Intent, IntentId, LonLat, Order, Proposal, Rationale, ResumedFrom,
    Routed, State, Task, TaskKind as DKind,
};
use serde_json::{Value, json};

use super::snapshot::{bridge_uid, duid};
use super::{AuthorizedOrder, Core, Decision, DecisionError, Running, engine_err, task_request};
use crate::clock;
use crate::tasks::{Resume, TaskOrder};
use crate::vehicle::Uid;

/// A bridge that restarts within this long of its previous run's last pointer write carries
/// that run's open intents over (`FLEETMESH_RESUME_WINDOW_S`).
pub const RESUME_WINDOW_S: f64 = 900.0;

/// Where the previous run's open intents come from, at start (`FLEETMESH_RESUME`).
#[derive(Debug, Clone, PartialEq)]
pub enum ResumeFrom {
    /// Not at all (`FLEETMESH_RESUME=0`).
    Off,
    /// The log the pointer file names, if it was written within the window by a bridge that
    /// is no longer running (a clean shutdown deletes the pointer).
    Pointer { window_s: f64 },
    /// This log (`FLEETMESH_RESUME=<path>`).
    Log(PathBuf),
}

/// The pointer file: the log this bridge writes and the intents it leaves open now.
#[derive(Debug, Clone, PartialEq, serde::Serialize, serde::Deserialize)]
pub struct Pointer {
    pub log: PathBuf,
    pub open: Vec<u64>,
    /// The wall clock when it was written (`clock::utc`), s: another run reads it.
    pub t: f64,
    /// The bridge process that writes it (0: unknown).
    #[serde(default)]
    pub pid: u32,
}

/// A vehicle as this run's fleet names it (the manifest; a connected vehicle's own identity
/// and home): what an order carried over a restart must find again under its uid. Written
/// beside the audit log (`<log>.fleet.json`) as the run goes.
#[derive(Debug, Clone, PartialEq, serde::Serialize, serde::Deserialize)]
pub struct VehicleIdentity {
    pub platform: Option<String>,
    pub callsign: Option<String>,
    /// Its home, [lat, lon]: the manifest's spawn point, or where it reported its home.
    pub home: Option<[f64; 2]>,
    /// Rules 29: the starting task its fleet gave it (the manifest's `start`), as the engine
    /// task handed over at the start: what replay checks each `intent.handed_over` against.
    /// Absent for a vehicle without one, so a fleet without starting tasks writes the file it
    /// always did.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub start: Option<Task>,
    /// 2026-12-06: its software release, airframe batch and pack batch as the fleet file names
    /// them (null where it names none): what a stand-down's scope matches, kept for every vehicle
    /// so a run's record says which vehicles shared what. The record only: no check reads them.
    #[serde(default)]
    pub release: Option<String>,
    #[serde(default)]
    pub airframe_batch: Option<String>,
    #[serde(default)]
    pub pack_batch: Option<String>,
}

/// The fleet a run had, by uid.
pub type FleetIdentity = BTreeMap<Uid, VehicleIdentity>;

/// Two homes this close are the same vehicle's (a respawn of the same fleet), m.
pub const HOME_TOLERANCE_M: f64 = 200.0;

/// What a carry-over is checked against besides the log itself: the previous log's anchor
/// file and its fleet identity. `None`: not checked (the caller decided: tests, or
/// `FLEETMESH_RESUME_UNVERIFIED=1`).
#[derive(Debug, Clone, Default)]
pub struct CarryCheck {
    pub anchors: Option<String>,
    pub fleet: Option<FleetIdentity>,
}

/// A resumed intent some vehicle had started, waiting for its vehicles to connect before
/// the follow tasking starts.
pub(super) struct PendingFollow {
    /// Each vehicle's last op state in the previous run.
    ops: BTreeMap<fleetmesh_decide::Uid, String>,
    /// When it was carried over (monotonic s): its vehicles have the kind's queue wait to
    /// connect.
    since: f64,
}

impl Decision {
    /// How long an op following an order its vehicle had started (after a bridge restart)
    /// waits for a lost link, and how long a resumed order's vehicles have to connect: the
    /// kind's queue wait, 120 s at most; zero under rules before 5.
    pub(super) fn patience(&self, kind: DKind) -> Duration {
        Duration::from_secs(u64::from(self.queue_cfg.in_flight_patience_s(kind)))
    }

    /// Whether a link lost before the vehicle started an order of `kind` sends the order back
    /// to the queue (rules 5, a kind the policy queues), instead of failing it.
    pub(super) fn requeues(&self, kind: DKind) -> bool {
        true && self.queue_cfg.queues(kind)
    }

    /// A vehicle intent the engine approved: dispatched to its vehicles if the link can carry
    /// it to each, else queued (older queued orders on those vehicles are voided). One sent
    /// before (a human approved it again after it came back to the inbox) is delivered
    /// asking each vehicle what it holds first, as from the queue.
    pub(super) fn dispatch_vehicles(
        &self,
        core: &mut Core,
        id: IntentId,
    ) -> Result<(), DecisionError> {
        let world = self.snapshot();
        let resume = core.engine.intent(id).map(resume_modes).unwrap_or_default();
        match core.engine.dispatch_or_queue(id, &world).map_err(engine_err)? {
            Routed::Dispatched(Order::Vehicles(released)) => {
                self.run_order(core, id, released, &resume);
                Ok(())
            }
            Routed::Queued { .. } => {
                let uids = core
                    .engine
                    .intent(id)
                    .map(|i| i.spec().uids.clone())
                    .unwrap_or_default();
                self.supersede_queued(core, id, &uids);
                Ok(())
            }
        }
    }

    /// Hand a released order to the task layer (the one place it happens for vehicle
    /// intents): with the kind's patience for a lost link and, after a restart, how each
    /// vehicle's op delivers it. Older orders waiting for these vehicles are superseded.
    pub(super) fn run_order(
        &self,
        core: &mut Core,
        id: IntentId,
        released: DispatchOrder,
        resume: &HashMap<Uid, Resume>,
    ) {
        let fleet = self.fleet();
        let mut order = match task_request(&released.task, &released.uids)
            .and_then(|r| TaskOrder::new(r, &fleet).map_err(|e| e.to_string()))
        {
            Ok(o) => o,
            Err(e) => {
                if let Err(err) = core.engine.finish(
                    id,
                    fleetmesh_decide::TaskOutcome::Failed {
                        detail: format!("the task layer refused the order: {e}"),
                    },
                ) {
                    eprintln!("decision: finish {id}: {err}");
                }
                return;
            }
        };
        order.patience = self.patience(released.task.kind());
        order.requeue = self.requeues(released.task.kind());
        order.resume = resume.clone();
        // rules 22: each vehicle's transit as the engine routed it
        order.params.via = bridge_via(&released.via);
        // rules 34: a group member's share as logged, and no slots of the task layer's own
        order.params.share = released.share.as_deref().map(crate::tasks::MemberShare::from);
        order.stack = false;
        // rules 7: each vehicle's start in the audit log before it goes out, for the kinds the
        // engine takes a start ahead for (`queue::vehicle_task`): rules 27's lay order is not one
        // of them, and the engine refuses its start logged ahead, so a lay went out failed
        order.ahead = if fleetmesh_decide::queue::vehicle_task(released.task.kind()) { self.write_ahead_hook() } else { None };
        // a delivery looks at its drop zone before it lets go (the zone's observation feed)
        order.look = self.drop_look_hook(&released.task);
        // rules 30: a landing it orders is over at the vehicle's own touchdown
        order.touchdown = self.rules.touchdown();
        // rules 30: a return to a hub moves the vehicle's home there, for its own failsafe
        order.home_at_hub = self.rules.home_at_hub();
        order.own_failsafe_left = self.rules.own_failsafe_left();
        // rules 34: each vehicle's loading and delivery hovers, as its platform's entry gives them
        if self.rules.nest_aircraft() {
            order.nest = order
                .vehicles
                .iter()
                .filter_map(|c| {
                    let platform = c.read(|v| v.identity.as_ref().and_then(|i| i.str("platform")).map(str::to_string))?;
                    let mut nest = self.catalog.get(&platform)?.nest.clone()?;
                    // rules 35: its heights above the ground under it
                    nest.terrain_follow &= self.rules.terrain_follow();
                    // rules 36: its line and winch
                    if !self.rules.tether() {
                        nest.tether_m = None;
                        nest.tether_refit_s = None;
                    }
                    Some((c.uid, nest))
                })
                .collect();
        }
        // a pickup by a vehicle already on the hub's pads loads it there
        self.pickup_in_place(&released.task, &mut order);
        let tasking = self.world.tasks.dispatch(AuthorizedOrder {
            intent: released.intent,
            order,
        });
        core.taskings.insert(id, tasking.clone());
        core.running.insert(
            id,
            Running {
                tasking,
                reported: HashMap::new(),
                lost: Default::default(),
            },
        );
        self.supersede(core, id, &released.uids);
        // rules 5: its route is the fleet's at once, for the next order decided
        self.route_dispatched(core);
    }

    /// A newer order queued for these vehicles: older queued ones on them are voided, and an
    /// older order's op there that its vehicle has not started (waiting for a fix or a link,
    /// mid-exchange) is stopped (the newest order stands, as at a dispatch). Never a newer one.
    pub(super) fn supersede_queued(&self, core: &mut Core, id: IntentId, uids: &[fleetmesh_decide::Uid]) {
        let stale: Vec<(IntentId, fleetmesh_decide::Uid)> = core
            .engine
            .intents()
            .filter(|i| i.id() < id && i.state() == State::Queued)
            .filter_map(|i| {
                let u = i.spec().uids.iter().find(|u| uids.contains(u))?;
                Some((i.id(), u.clone()))
            })
            .collect();
        for (other, uid) in stale {
            let why = format!("superseded: {id} was queued for vehicle {uid} (the newest order stands)");
            if let Err(e) = core.engine.void(other, &why) {
                eprintln!("decision: void {other}: {e}");
            }
        }
        for u in uids {
            let Some(b) = bridge_uid(u) else { continue };
            let detail = format!(
                "abandoned before the vehicle started it: {id} was queued for vehicle {u} (the newest order stands)"
            );
            self.world.tasks.abandon_unstarted(b, id.0, &detail);
        }
    }

    /// Each tick: offer every queued intent to the engine on the world now.
    pub(super) fn follow_queue(&self, core: &mut Core) {
        let queued: Vec<IntentId> = core
            .engine
            .intents()
            .filter(|i| i.state() == State::Queued)
            .map(Intent::id)
            .collect();
        if queued.is_empty() {
            return;
        }
        let world = self.snapshot();
        for id in queued {
            // an older one may have been superseded by a younger one's dispatch this tick
            if core.engine.intent(id).map(Intent::state) != Some(State::Queued) {
                continue;
            }
            // its vehicles must be in the fleet for the task layer to take it
            let Some(intent) = core.engine.intent(id) else {
                continue;
            };
            let resume = resume_modes(intent);
            match core.engine.dequeue(id, &world, &self.terrain.oracle()) {
                Ok(Dequeued::Dispatched(Order::Vehicles(o))) => {
                    self.run_order(core, id, o, &resume);
                }
                Ok(_) => {}
                Err(e) => eprintln!("decision: dequeue {id}: {e}"),
            }
        }
    }

    /// The queued intents for the console: each with why it waits now (its vehicles' reach on
    /// the world now; display only, nothing logged) and its deadline.
    pub(super) fn queued_json(&self, core: &Core) -> Vec<Value> {
        let queued: Vec<&Intent> = core
            .engine
            .intents()
            .filter(|i| i.state() == State::Queued)
            .collect();
        if queued.is_empty() {
            return Vec::new();
        }
        let world = self.snapshot();
        queued
            .into_iter()
            .map(|i| {
                // as its dequeue would judge it (rules 7: a platform still owed its own
                // lost-link values holds a mission)
                let reach: Vec<Reach> = core
                    .engine
                    .reach_now(i.id(), &world)
                    .unwrap_or_else(|| dq::reach(i.spec(), &world, &self.queue_cfg, &self.rules));
                let mut v = super::intent_json(i, None, self.tol());
                v["reach_now"] = json!(reach);
                v
            })
            .collect()
    }

    /// The waypoints of queued intents, for the terrain cache (a dequeue re-check reads
    /// them from it inside the lock).
    pub(super) fn queued_paths(&self) -> Vec<(fleetmesh_decide::Task, Vec<fleetmesh_decide::Uid>)> {
        self.lock()
            .engine
            .intents()
            .filter(|i| i.state() == State::Queued)
            .map(|i| (i.spec().task.clone(), i.spec().uids.clone()))
            .collect()
    }

    /// Reboots the vehicles reported since the last tick, to the audit log.
    pub(super) fn log_reboots(&self, core: &mut Core) {
        for cell in self.world.vehicles() {
            let reboots: Vec<_> = cell.write(|v| v.reboots.drain(..).collect());
            for r in reboots {
                if let Err(e) = core.engine.record_reboot(
                    &duid(cell.uid),
                    r.boot_ms_before,
                    r.boot_ms,
                    super::snapshot::ms(r.booted_wall),
                    r.booted_before_wall.map(super::snapshot::ms),
                ) {
                    eprintln!("decision: reboot: {e}");
                }
            }
        }
    }

    // ---- restart ----------------------------------------------------------------------

    /// Carry the previous run's open intents into this one: replay `text` (the log named
    /// `name`), and resume every vehicle intent it leaves open. Refused (nothing carried) if
    /// it does not replay, was written under rules before 5, or does not match its anchor
    /// file (`anchors`, when there is one; a missing shutdown anchor is a crash, the case this
    /// is for), and nothing from a run that authenticated its operators otherwise (dev or
    /// credentials; a log of rules before 7 counts as dev). An intent is not carried when
    /// one of its vehicles is not the same platform under its uid in this run's fleet, or
    /// when a human approved it who is not an operator of this run.
    pub fn carry_over(
        &self,
        name: &str,
        text: &str,
        check: &CarryCheck,
    ) -> Result<Vec<IntentId>, String> {
        if let Some(a) = &check.anchors
            && let Some(why) = anchors_refuse(text, a)
        {
            return Err(format!(
                "{name} does not match its anchors ({why}): nothing carried over"
            ));
        }
        let report = replay_str_with(
            text,
            &ReplayOptions {
                rules: RulesAccepted::AtLeast(1),
                // its own carried-over intents were checked when it started; the lost-link
                // values it carried (rules 6) never were, and are trusted here too (murmur-cq3)
                trust_resumed: true,
                ..ReplayOptions::default()
            },
        )
        .map_err(|e| format!("{name}: {e}"))?;
        if !report.ok() {
            return Err(format!(
                "{name} does not replay ({} mismatch(es), first: {}): nothing carried over",
                report.mismatches.len(),
                report.mismatches.first().map_or("", |m| m.what.as_str())
            ));
        }
        // rules 8: only between runs that authenticate operators alike (an approval made on
        // asserted ids never stands in a credentials run, nor a person's in a dev run; a log
        // of earlier rules asserted its ids)
        let was = fleetmesh_decide::authority::effective_mode(report.auth);
        if was != self.auth {
            return Err(format!(
                "{name} was a {} run and this is a {} run: approvals are carried only between runs that authenticate operators alike; nothing carried over",
                was.as_str(),
                self.auth.as_str()
            ));
        }
        let head = report.head_sha256.clone().unwrap_or_default();
        let platforms = self.fleet_platforms();
        let fleet_now = self.fleet_identity();
        let mut carried = Vec::new();
        {
            let mut guard = self.lock();
            let core = &mut *guard;
            core.engine.reserve_ids(report.next_intent);
            for open in &report.open {
                let why = refuse_carry(open, &platforms, &self.operators).or_else(|| {
                    check
                        .fleet
                        .as_ref()
                        .and_then(|was| other_vehicle(&open.spec.uids, was, &fleet_now))
                });
                if let Some(why) = why {
                    eprintln!("decision: {} not carried over: {why}", open.spec.id);
                    continue;
                }
                let from = ResumedFrom {
                    log: name.to_string(),
                    head: head.clone(),
                    seq: report.last_seq,
                    was: open.state,
                    auth: report.auth,
                };
                match core.engine.resume(open, from) {
                    Ok(id) => {
                        carried.push(id);
                        if open.resumes_as() == State::Dispatched {
                            core.follow.insert(
                                id,
                                PendingFollow {
                                    ops: open.ops.clone(),
                                    since: clock::mono(),
                                },
                            );
                        }
                    }
                    Err(e) => eprintln!("decision: resume {}: {e}", open.spec.id),
                }
            }
        }
        self.publish();
        Ok(carried)
    }

    /// Rules 29: hand over the fleet's starting tasks (the manifest's `start` per vehicle, from
    /// the fleet file its `fleet` names), each one vehicle's order carried in queued
    /// ([`fleetmesh_decide::Engine::hand_over`]): the queue re-checks it on the world when the
    /// vehicle can be reached and dispatches it ([`Decision::follow_queue`]). Returns how many
    /// were handed over; a start the engine refuses is said, never fatal.
    pub fn hand_over_starts(&self) -> Result<usize, String> {
        let manifest = &self.world.cfg.manifest;
        let Some(doc) = std::fs::read(manifest)
            .ok()
            .and_then(|b| serde_json::from_slice::<Value>(&b).ok())
        else {
            return Ok(0);
        };
        let Some((from, starts)) =
            manifest_starts(&doc).map_err(|e| format!("{}: {e}", manifest.display()))?
        else {
            return Ok(0);
        };
        let mut handed = 0;
        let mut refused: Vec<String> = Vec::new();
        {
            let mut core = self.lock();
            for (uid, task) in starts {
                let task = match task {
                    Ok(t) => t,
                    Err(e) => {
                        refused.push(format!("vehicle {uid}: {e}"));
                        continue;
                    }
                };
                let mut proposal = Proposal::new(task, vec![duid(uid)]);
                proposal.rationale = Rationale::new(format!(
                    "starting task from the fleet file {}: the previous watch's order",
                    from.fleet
                ))
                .ok();
                match core.engine.hand_over(proposal, from.clone()) {
                    Ok(_) => handed += 1,
                    Err(e) => refused.push(format!("vehicle {uid}: {e}")),
                }
            }
        }
        if !refused.is_empty() {
            eprintln!(
                "decision: {} starting task(s) not handed over (first: {})",
                refused.len(),
                refused[..refused.len().min(3)].join("; ")
            );
        }
        self.publish();
        Ok(handed)
    }

    /// The platform under each uid in this run's fleet: the manifest file's, or the
    /// identity of a vehicle already connected (which wins).
    fn fleet_platforms(&self) -> BTreeMap<fleetmesh_decide::Uid, String> {
        let mut out = BTreeMap::new();
        if let Some(data) = std::fs::read(&self.world.cfg.manifest)
            .ok()
            .and_then(|b| serde_json::from_slice::<Value>(&b).ok())
        {
            let (m, _) = crate::world::Manifest::parse(&data);
            for (uid, identity) in &m.identities {
                if let Some(p) = identity.str("platform") {
                    out.insert(duid(*uid), p.to_string());
                }
            }
        }
        for cell in self.world.vehicles() {
            if let Some(p) = cell.read(|v| {
                v.identity
                    .as_ref()
                    .and_then(|i| i.str("platform").map(str::to_string))
            }) {
                out.insert(duid(cell.uid), p);
            }
        }
        out
    }

    /// This run's fleet as it stands: the manifest's entries (platform, callsign, spawn
    /// point), and a connected vehicle's own identity and reported home where the manifest
    /// has none.
    pub fn fleet_identity(&self) -> FleetIdentity {
        // the manifest file itself: its entries carry the spawn point the world's identities
        // leave out
        let mut out: FleetIdentity = std::fs::read(&self.world.cfg.manifest)
            .ok()
            .and_then(|b| serde_json::from_slice::<Value>(&b).ok())
            .map(|data| manifest_identities(&data))
            .unwrap_or_default();
        for cell in self.world.vehicles() {
            let (identity, home) = cell.read(|v| (v.identity.clone(), v.home));
            let now = identity_of_opt(identity.as_deref(), home);
            let e = out.entry(cell.uid).or_insert_with(|| now.clone());
            e.platform = e.platform.clone().or(now.platform);
            e.callsign = e.callsign.clone().or(now.callsign);
            e.home = e.home.or(now.home);
        }
        // the release and batches the world read from the fleet file, for every vehicle in it
        let m = self.world.manifest();
        for (uid, e) in out.iter_mut() {
            if let Some(x) = m.extras.get(uid) {
                e.release = e.release.clone().or_else(|| x.release.clone());
                e.airframe_batch = e.airframe_batch.clone().or_else(|| x.batch.clone());
                e.pack_batch = e.pack_batch.clone().or_else(|| x.pack_batch.clone());
            }
        }
        drop(m);
        out
    }

    /// Keep the fleet identity beside the audit log (`<log>.fleet.json`) as it changes: what
    /// a next run checks a carried-over order's vehicles against.
    pub(super) fn write_fleet(&self, core: &mut Core) {
        let Some(path) = self.fleet_file.get() else {
            return;
        };
        // looked at every few seconds: the manifest can be large
        let now = clock::mono();
        if core.fleet_looked.is_some_and(|t| now - t < FLEET_LOOK_S) {
            return;
        }
        core.fleet_looked = Some(now);
        let fleet = self.fleet_identity();
        if core.fleet_written.as_ref() == Some(&fleet) {
            return;
        }
        let json = serde_json::to_vec_pretty(&fleet).unwrap_or_default();
        let tmp = path.with_extension("tmp");
        match std::fs::write(&tmp, json).and_then(|()| std::fs::rename(&tmp, path)) {
            Ok(()) => core.fleet_written = Some(fleet),
            Err(e) => eprintln!("decision: {}: {e}", path.display()),
        }
    }

    /// Each tick: resumed intents a vehicle had started get their follow tasking once all
    /// their vehicles are connected; one whose vehicles don't connect within the kind's wait
    /// ends failed.
    pub(super) fn follow_resumed(&self, core: &mut Core) {
        if core.follow.is_empty() {
            return;
        }
        let fleet = self.fleet();
        let ids: Vec<IntentId> = core.follow.keys().copied().collect();
        for id in ids {
            let Some(intent) = core.engine.intent(id) else {
                core.follow.remove(&id);
                continue;
            };
            if intent.state() != State::Dispatched {
                core.follow.remove(&id);
                continue;
            }
            let spec = intent.spec().clone();
            let connected = spec
                .uids
                .iter()
                .all(|u| bridge_uid(u).is_some_and(|b| fleet.contains_key(&b)));
            // a newer order for one of its vehicles stands: the older one is not followed
            if let Some((newer, uid)) = core.engine.newer_order(id) {
                core.follow.remove(&id);
                let detail = format!(
                    "after the bridge restart: {newer} is a newer order for vehicle {uid}: not followed, not sent again"
                );
                if let Err(e) = core
                    .engine
                    .finish(id, fleetmesh_decide::TaskOutcome::Failed { detail })
                {
                    eprintln!("decision: finish {id}: {e}");
                }
                continue;
            }
            let committed = intent.committed().clone();
            let maybe_started = intent.maybe_started().clone();
            let Some(pending) = core.follow.get(&id) else {
                continue;
            };
            if !connected {
                if clock::mono() - pending.since > self.patience(spec.kind()).as_secs_f64() {
                    core.follow.remove(&id);
                    let detail = "after the bridge restart its vehicles did not connect: not followed, not sent again".to_string();
                    if let Err(e) =
                        core.engine
                            .finish(id, fleetmesh_decide::TaskOutcome::Failed { detail })
                    {
                        eprintln!("decision: finish {id}: {e}");
                    }
                }
                continue;
            }
            let resume: HashMap<Uid, Resume> = spec
                .uids
                .iter()
                .filter_map(|u| {
                    // started (in any run before: the set is sticky) and not ended: followed;
                    // its start went out unconfirmed: followed only if the vehicle runs it
                    let mode = match pending.ops.get(u).map(String::as_str) {
                        Some(s) if dq::committed_op(s) => Resume::Adopt,
                        _ if committed.contains(u) => Resume::Adopt,
                        _ if maybe_started.contains(u) => Resume::Confirm,
                        Some(s) if dq::ended_op(s) => Resume::Ended,
                        _ => Resume::Undelivered,
                    };
                    Some((bridge_uid(u)?, mode))
                })
                .collect();
            core.follow.remove(&id);
            let released = DispatchOrder {
                intent: id,
                task: spec.task.clone(),
                uids: spec.uids.clone(),
                // a follow of what the vehicle already holds: no plan is carried over a restart
                via: Default::default(),
                share: spec.share().cloned().map(Box::new),
            };
            self.run_order(core, id, released, &resume);
        }
    }

    /// Keep the pointer file (`logs/audit/.resume-<port>.json`) on the intents this run leaves
    /// open, when that set changed.
    pub(super) fn write_pointer(&self, core: &mut Core) {
        let Some(path) = self.pointer.get() else {
            return;
        };
        let open: Vec<u64> = core
            .engine
            .intents()
            .filter(|i| {
                dq::queueable(i.spec().kind())
                    && matches!(
                        i.state(),
                        State::Queued | State::Approved | State::AutoApproved | State::Dispatched
                    )
            })
            .map(|i| i.id().0)
            .collect();
        // rewritten when the set changes, and now and then so its time says the run is alive
        // (the next run reads that time against its own wall clock: `utc`, not this run's
        // clock, which keeps the monotonic rate)
        let stale = core
            .pointer_written
            .as_ref()
            .is_none_or(|(ids, at)| *ids != open || clock::mono() - at > 60.0);
        if !stale {
            return;
        }
        let p = Pointer {
            log: self.audit_path.clone(),
            open: open.clone(),
            t: clock::utc(),
            pid: std::process::id(),
        };
        match write_atomic(path, &p) {
            Ok(()) => core.pointer_written = Some((open, clock::mono())),
            Err(e) => eprintln!("decision: {}: {e}", path.display()),
        }
    }
}

/// How an intent dispatched before (in this run, before its link was lost, or in a run
/// before a restart; and now out of the queue, or approved again in the inbox) is delivered:
/// each op asks its vehicle what it holds first (`Verify`); where its start went out and
/// nothing confirmed it, it is only followed if the vehicle runs it (`Confirm`: never
/// started again on its own). The engine's `confirming` set is the same.
pub(super) fn resume_modes(intent: &Intent) -> HashMap<Uid, Resume> {
    if !intent.dispatched_before() {
        return HashMap::new();
    }
    intent
        .spec()
        .uids
        .iter()
        .filter_map(|u| {
            let mode = if intent.maybe_started().contains(u) {
                Resume::Confirm
            } else {
                Resume::Verify
            };
            Some((bridge_uid(u)?, mode))
        })
        .collect()
}

/// Why an open intent of the previous run is not carried into this one, if it isn't: a vehicle
/// that is another platform under its uid now (or not in this run's fleet), or an approval
/// by someone who is not an operator of this run.
fn refuse_carry(
    open: &dq::OpenIntent,
    platforms: &BTreeMap<fleetmesh_decide::Uid, String>,
    operators: &[fleetmesh_decide::OperatorId],
) -> Option<String> {
    for u in &open.spec.uids {
        let now = platforms.get(u);
        match (open.platforms.get(u), now) {
            (Some(was), Some(now)) if was == now => {}
            (Some(was), Some(now)) => {
                return Some(format!(
                    "vehicle {u} was a {was}, is a {now} in this run's fleet"
                ));
            }
            (Some(was), None) => {
                return Some(format!("vehicle {u} (a {was}) is not in this run's fleet"));
            }
            (None, _) => {
                return Some(format!(
                    "the previous log does not say which platform vehicle {u} was"
                ));
            }
        }
    }
    if let Some(a) = &open.approval
        && !operators.contains(&a.by)
    {
        return Some(format!(
            "approved by {}, who is not an operator of this run",
            a.by
        ));
    }
    None
}

/// A manifest identity as a [`VehicleIdentity`]; its home from the manifest's spawn point
/// (`home`: [lat, lon, alt, heading]), else `reported`.
fn identity_of(i: &crate::vehicle::Identity, reported: Option<(f64, f64)>) -> VehicleIdentity {
    let spawn = i.0.get("home").and_then(Value::as_array).and_then(|a| {
        Some([a.first()?.as_f64()?, a.get(1)?.as_f64()?])
    });
    VehicleIdentity {
        platform: i.str("platform").map(str::to_string),
        callsign: i.str("callsign").map(str::to_string),
        home: spawn.or(reported.map(|(la, lo)| [la, lo])),
        // a connected vehicle's own identity has none: the manifest's entry gives it
        start: None,
        release: i.str("release").map(str::to_string),
        airframe_batch: i.str("batch").map(str::to_string),
        pack_batch: i.str("pack_batch").map(str::to_string),
    }
}

/// How often the fleet identity beside the log is brought up to date, s.
const FLEET_LOOK_S: f64 = 5.0;

/// The fleet manifest's vehicles (`sim/run/fleet.json`: `vehicles`, each with its `uid`
/// (else its sysid), `platform`, `callsign` and spawn point `home` [lat, lon, alt, heading]).
pub fn manifest_identities(data: &Value) -> FleetIdentity {
    let mut out = FleetIdentity::new();
    for v in data
        .get("vehicles")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
    {
        let Some(uid) = v
            .get("uid")
            .and_then(Value::as_u64)
            .or_else(|| v.get("sysid").and_then(Value::as_u64))
        else {
            continue;
        };
        let home = v.get("home").and_then(Value::as_array).and_then(|a| {
            Some([a.first()?.as_f64()?, a.get(1)?.as_f64()?])
        });
        out.insert(
            uid,
            VehicleIdentity {
                platform: v.get("platform").and_then(Value::as_str).map(str::to_string),
                callsign: v.get("callsign").and_then(Value::as_str).map(str::to_string),
                home,
                start: v.get("start").and_then(|s| start_task(s).ok()),
                release: v.get("release").and_then(Value::as_str).map(str::to_string),
                airframe_batch: v.get("batch").and_then(Value::as_str).map(str::to_string),
                pack_batch: v.get("pack_batch").and_then(Value::as_str).map(str::to_string),
            },
        );
    }
    out
}

/// Rules 29: the fleet file a manifest's starting tasks come from, and each vehicle's task (or
/// why it is not one).
pub type ManifestStarts = (HandedOverFrom, Vec<(u64, Result<Task, String>)>);

/// Rules 29: a manifest's starting tasks (sim/swarm.py: each vehicle's `start`) and the fleet
/// file they come from (its `fleet`: `name` and `sha256`), each task as the engine takes it or
/// why not; `None` when no vehicle has one. Starting tasks without the fleet file are refused.
pub fn manifest_starts(doc: &Value) -> Result<Option<ManifestStarts>, String> {
    let starts: Vec<(u64, Result<Task, String>)> = doc
        .get("vehicles")
        .and_then(Value::as_array)
        .into_iter()
        .flatten()
        .filter_map(|v| Some((v.get("uid")?.as_u64()?, start_task(v.get("start")?))))
        .collect();
    if starts.is_empty() {
        return Ok(None);
    }
    let from = doc
        .get("fleet")
        .and_then(|f| {
            Some(HandedOverFrom {
                fleet: f.get("name")?.as_str()?.to_string(),
                sha256: f.get("sha256")?.as_str()?.to_string(),
            })
        })
        .ok_or_else(|| {
            format!(
                "{} starting task(s) without the fleet file they come from (`fleet`: name and sha256): none handed over",
                starts.len()
            )
        })?;
    Ok(Some((from, starts)))
}

/// Rules 29: a manifest entry's starting task (`start`, sim/swarm.py: `task` orbit with
/// `center` [lon, lat] and `radius_m`, patrol with `route`, or hold) as the engine task handed
/// over for it.
pub fn start_task(v: &Value) -> Result<Task, String> {
    let point = |p: &Value| -> Option<LonLat> {
        let a = p.as_array()?;
        Some(LonLat::new(a.first()?.as_f64()?, a.get(1)?.as_f64()?))
    };
    match v.get("task").and_then(Value::as_str) {
        Some("orbit") => Ok(Task::Orbit {
            center: v.get("center").and_then(point).ok_or("an orbit needs center [lon, lat]")?,
            radius_m: v
                .get("radius_m")
                .and_then(Value::as_f64)
                .unwrap_or(super::DEFAULT_ORBIT_RADIUS_M),
        }),
        Some("patrol") => {
            let route: Option<Vec<LonLat>> = v
                .get("route")
                .and_then(Value::as_array)
                .map(|r| r.iter().map(point).collect())
                .and_then(|r: Option<Vec<LonLat>>| r);
            Ok(Task::Patrol {
                route: route.ok_or("a patrol needs a route of [lon, lat] points")?,
            })
        }
        Some("hold") => Ok(Task::hold()),
        Some(other) => Err(format!("a starting task is an orbit, a patrol or a hold, not {other}")),
        None => Err("a starting task names its task".into()),
    }
}

fn identity_of_opt(
    i: Option<&crate::vehicle::Identity>,
    reported: Option<(f64, f64)>,
) -> VehicleIdentity {
    match i {
        Some(i) => identity_of(i, reported),
        None => VehicleIdentity {
            platform: None,
            callsign: None,
            home: reported.map(|(la, lo)| [la, lo]),
            start: None,
            release: None,
            airframe_batch: None,
            pack_batch: None,
        },
    }
}

/// Why the vehicles under an order's uids in this run are not the ones of the run it comes
/// from, if they are not: another platform or callsign, or a home farther than
/// [`HOME_TOLERANCE_M`] (another vehicle of the same type elsewhere); or one side does not
/// say (it can't be told the same).
fn other_vehicle(
    uids: &[fleetmesh_decide::Uid],
    was: &FleetIdentity,
    now: &FleetIdentity,
) -> Option<String> {
    for u in uids {
        let Some(b) = bridge_uid(u) else {
            return Some(format!("vehicle {u} is not a fleet uid"));
        };
        let (Some(w), Some(n)) = (was.get(&b), now.get(&b)) else {
            return Some(format!(
                "vehicle {u} is not in both runs' fleets (the previous run's fleet identity, this run's manifest)"
            ));
        };
        if w.platform != n.platform || w.callsign != n.callsign {
            return Some(format!(
                "vehicle {u} was {} ({}), is {} ({}) in this run's fleet",
                w.callsign.as_deref().unwrap_or("?"),
                w.platform.as_deref().unwrap_or("?"),
                n.callsign.as_deref().unwrap_or("?"),
                n.platform.as_deref().unwrap_or("?"),
            ));
        }
        match (w.home, n.home) {
            (Some(a), Some(c)) => {
                let d = crate::geo::haversine_m(a[0], a[1], c[0], c[1]);
                if d > HOME_TOLERANCE_M {
                    return Some(format!(
                        "vehicle {u} ({}) has its home {d:.0} m from the previous run's: another vehicle",
                        n.callsign.as_deref().unwrap_or("?")
                    ));
                }
            }
            _ => {
                return Some(format!(
                    "vehicle {u}: no home position on one side, so it can't be told the same vehicle"
                ));
            }
        }
    }
    None
}

fn write_atomic(path: &Path, p: &Pointer) -> std::io::Result<()> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    let tmp = path.with_extension("tmp");
    std::fs::write(&tmp, serde_json::to_vec_pretty(p).unwrap_or_default())?;
    std::fs::rename(&tmp, path)
}

/// At start: the previous run's log to carry open intents over from, if any (see
/// [`ResumeFrom`]). The pointer must name a log other than ours, have been written within
/// the window, and by a bridge that is no longer running (a clean shutdown deletes it, so a
/// pointer left behind means a crash). Its list of open intents is not trusted to be current
/// (it is rewritten once a tick, and a crash can come between an order and that write): the
/// log says what is open.
pub fn previous_log(from: &ResumeFrom, pointer: Option<&Path>, ours: &Path) -> Option<PathBuf> {
    match from {
        ResumeFrom::Off => None,
        ResumeFrom::Log(p) => Some(p.clone()),
        ResumeFrom::Pointer { window_s } => {
            let text = std::fs::read(pointer?).ok()?;
            let p: Pointer = serde_json::from_slice(&text).ok()?;
            let fresh = clock::utc() - p.t <= *window_s;
            let writer_alive = p.pid != 0
                && p.pid != std::process::id()
                && Path::new("/proc").join(p.pid.to_string()).exists();
            (fresh && !writer_alive && p.log != ours && p.log.exists()).then_some(p.log)
        }
    }
}

/// The fleet identity file beside an audit log: `<log>.fleet.json`.
pub fn fleet_file(log: &Path) -> PathBuf {
    log.with_extension("fleet.json")
}

/// Delete the pointer file if it names `ours` (a clean shutdown: nothing is left to carry
/// over, and the next run starts afresh).
pub fn drop_pointer(pointer: &Path, ours: &Path) {
    let names_ours = std::fs::read(pointer)
        .ok()
        .and_then(|b| serde_json::from_slice::<Pointer>(&b).ok())
        .is_some_and(|p| p.log == ours);
    if names_ours && let Err(e) = std::fs::remove_file(pointer) {
        eprintln!("decision: {}: {e}", pointer.display());
    }
}

/// Why a previous log's anchor file refuses it, if it does: every problem `verify` finds but
/// the missing shutdown anchor (a crashed run, the one a carry-over is for).
pub fn anchors_refuse(log: &str, anchors: &str) -> Option<String> {
    let r = fleetmesh_decide::anchor::verify(log, anchors);
    r.problems
        .iter()
        .find(|p| !p.what.starts_with("no shutdown anchor"))
        .map(|p| format!("seq {}: {}", p.seq, p.what))
}

/// Rules 22: a dispatch's transit waypoints by fleet uid, as the task layer takes them (none when
/// no leg was routed).
pub(super) fn bridge_via(via: &std::collections::BTreeMap<fleetmesh_decide::Uid, Vec<fleetmesh_decide::LonLat>>) -> Option<std::collections::BTreeMap<Uid, Vec<[f64; 2]>>> {
    let out: std::collections::BTreeMap<Uid, Vec<[f64; 2]>> = via
        .iter()
        .filter_map(|(u, v)| Some((bridge_uid(u)?, v.iter().map(|p| [p.lon, p.lat]).collect())))
        .collect();
    (!out.is_empty()).then_some(out)
}

#[cfg(test)]
#[allow(clippy::unwrap_used)]
mod handover_tests {
    use super::*;

    /// What sim/swarm.py writes for a fleet with starting tasks (`manifest_doc`, `fleet_source`).
    #[test]
    fn a_manifests_starting_tasks_and_their_fleet_file_are_read_as_swarm_py_writes_them() {
        let doc = json!({
            "vehicles": [
                {"uid": 1, "callsign": "QUAD 1", "start": {"task": "orbit", "center": [-122.47, 37.82], "radius_m": 80.0}},
                {"uid": 2, "callsign": "PUMA 1", "start": {"task": "patrol", "route": [[-122.5, 37.8], [-122.5, 37.81]]}},
                {"uid": 3, "callsign": "USV 1", "start": {"task": "hold"}},
                {"uid": 4, "callsign": "DRONE 4"},
                {"uid": 5, "callsign": "UGV 1", "start": {"task": "photograph"}},
            ],
            "fleet": {"name": "sim/fleets/x.toml", "sha256": "ab"},
        });
        let (from, starts) = manifest_starts(&doc).unwrap().unwrap();
        assert_eq!(from, HandedOverFrom { fleet: "sim/fleets/x.toml".into(), sha256: "ab".into() });
        assert_eq!(starts.iter().map(|(u, _)| *u).collect::<Vec<_>>(), [1, 2, 3, 5]);
        assert_eq!(starts[0].1, Ok(Task::Orbit { center: LonLat::new(-122.47, 37.82), radius_m: 80.0 }));
        assert!(matches!(&starts[1].1, Ok(Task::Patrol { route }) if route.len() == 2));
        assert_eq!(starts[2].1, Ok(Task::hold()));
        assert!(starts[3].1.as_ref().unwrap_err().contains("not photograph"));
        // the fleet identity beside the log carries each vehicle's start, as replay reads it
        let ids = manifest_identities(&doc);
        assert_eq!(ids[&3].start, Some(Task::hold()));
        assert_eq!(ids[&4].start, None);
        // starting tasks without the fleet file they come from are refused; none at all: nothing
        let mut bare = doc.clone();
        bare.as_object_mut().unwrap().remove("fleet");
        assert!(manifest_starts(&bare).unwrap_err().contains("without the fleet file"));
        assert!(manifest_starts(&json!({"vehicles": [{"uid": 1}]})).unwrap().is_none());
    }
}
