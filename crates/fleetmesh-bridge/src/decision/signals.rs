//! Rules 28 ([`fleetmesh_decide::SILENT_SIGNALS_SINCE`], docs/design/disruptions.md section 8):
//! what went silent gets a signal (the officer-chain audit of 2026-12-06, B2).
//!
//! - **A commitment about to be missed** (`parcel_at_risk`): an open parcel whose earliest feasible
//!   arrival is later than its due time (a cut-off class's cut-off) less `[alerts]
//!   at_risk_margin_s` while it still waits at its hub, or later than the due time itself once it
//!   is on its way, is raised once, grouped by hub into a pattern (`commitments`). Where a ground
//!   courier could still bring it in time its card offers that; where nothing can it is a notice.
//! - **A vehicle its battery failsafe brought home** gets a fresh pack: the return job it left
//!   (which the dispatcher no longer re-proposes for a vehicle under its failsafe) ends once it is
//!   on the ground at a hub, the parcel it carried is at that hub again (not a try), and the
//!   vehicle wants a pack.
//! - **A vehicle waiting in the air** (held short of an area for the person, hovering for the
//!   hub's or a drop zone's sequencing, waiting out traffic) is checked against its energy, as an
//!   arrival hold is: one whose spare energy above its reserve and its way home would last less
//!   than `[rules.delivery.hub] energy_lead_s` is brought home with what it carries (not a try)
//!   and the person is told (`hold_energy`), before its own battery failsafe acts wherever it is.
//!
//! Each is the bridge's and logged by value (its `issue` events, the parcel's events, the orders it
//! proposes, decided as any order is): no check or decision input changes.

use std::collections::{BTreeMap, BTreeSet};

use fleetmesh_decide::geo::haversine_m;
use fleetmesh_decide::{LonLat, Time, Uid as DUid};
use serde_json::json;

use super::Decision;
use super::alerts::Severity;
use super::delivery_rt::{Issue, PState, Stage};
use super::snapshot::{bridge_uid, duid};

/// How long a vehicle given a parcel at its hub takes to be off with it, s: loading, the climb out
/// and its turn at the hub (a first-draft planning figure; the runs' pickups take 30 to 90 s).
pub const LAUNCH_S: f64 = 60.0;
/// How long a delivery takes over its drop point, s: the descent, the look and the release (the
/// stand-ins' copter comes down 20 to 40 m at 1.5 m/s and hovers to release).
pub const DROP_S: f64 = 30.0;
/// Rules 28: a vehicle's turn at its hub between two trips, s, when a parcel's wait for a free
/// vehicle is reckoned (landing, a fresh pack on some, the next parcel loaded; first-draft).
pub const ROUND_TURN_S: f64 = 180.0;
/// How long a parcel waits for a vehicle before it can be at risk inside the margin, s: a dispatch
/// round (a parcel given a vehicle at once is not at risk; first-draft).
pub const WAITED_S: f64 = 60.0;
/// How often the commitments are looked at, ms.
const AT_RISK_EVERY_MS: i64 = 5_000;
/// How often the vehicles waiting in the air are looked at, ms.
const AIR_WAIT_EVERY_MS: i64 = 5_000;

/// A parcel raised at risk: whether a ground courier could still bring it in time, and how grave
/// the card is.
#[derive(Clone, Debug, PartialEq)]
pub struct AtRisk {
    pub courier: bool,
    pub severity: Severity,
    pub hub: String,
}

/// A vehicle whose job waits while it is in the air: its job's stage and parcel, whom it waits for
/// (a person's choice, or none: automation), and since when (ms).
type AirWait = (DUid, Stage, Option<String>, Option<&'static str>, i64);

/// The kind of a parcel at risk's alert.
pub const AT_RISK: &str = "parcel_at_risk";

/// A parcel's at-risk alert id.
pub fn at_risk_id(parcel: &str) -> String {
    format!("at_risk:{parcel}")
}

impl Decision {
    /// Rules 28: the policy's `[alerts]` (its standing values where the file sets none).
    pub(super) fn alerts_policy(&self) -> fleetmesh_decide::policy::AlertsPolicy {
        self.lock().engine.policy().alerts.clone().unwrap_or_default()
    }

    /// A parcel's failure's alert id.
    pub(super) fn failed_id(&self, parcel: &str) -> String {
        format!("delivery:{parcel}")
    }

    /// Rules 28: whether a vehicle's return goes before the hub's routine traffic: one a person's
    /// ground stop or stand-down recalled (its parcel recalled, or the vehicle stood down), whose
    /// coming home is a safety order.
    pub(super) fn recalled_home(&self, rt: &super::delivery_rt::Runtime, uid: &DUid, parcel: Option<&String>, stood: &BTreeSet<DUid>) -> bool {
        self.rules.silent_signals() && (parcel.is_some_and(|p| rt.recalled.contains_key(p)) || stood.contains(uid))
    }

    /// Rules 28: each second, the signals for what went silent before.
    pub(super) async fn signals_step(&self, now: Time) {
        if !self.rules.silent_signals() {
            return;
        }
        self.failsafe_home(now);
        self.charged_in_place(now).await;
        self.watch_commitments(now);
        self.watch_air_waits(now).await;
    }

    // ---- commitments ----------------------------------------------------------------------

    /// Rules 28: the parcels whose commitment is about to be missed, raised once each
    /// (`parcel_at_risk`), and cleared once delivered, failed, handed to a courier or no longer at
    /// risk.
    fn watch_commitments(&self, now: Time) {
        {
            let mut rt = self.rt();
            if rt.controls.at_risk_checked_ms != 0 && now.0 - rt.controls.at_risk_checked_ms < AT_RISK_EVERY_MS {
                return;
            }
            rt.controls.at_risk_checked_ms = now.0;
        }
        let margin = self.alerts_policy().at_risk_margin_s;
        let el = self.scenario_s(now);
        // the fastest cruise of the platforms based at each hub, and each vehicle's own
        let mut hub_mps: BTreeMap<String, f64> = BTreeMap::new();
        let mut hub_fleet: BTreeMap<String, usize> = BTreeMap::new();
        let mut own: BTreeMap<DUid, (f64, Option<LonLat>, bool)> = BTreeMap::new();
        for c in self.world.vehicles() {
            let u = duid(c.uid);
            let (platform, pos, airborne) = c.read(|v| (v.identity.as_ref().and_then(|i| i.str("platform")).map(str::to_string), v.pos, v.airborne()));
            let Some(mps) = platform.and_then(|p| self.catalog.get(&p).and_then(|f| f.cruise_mps)).filter(|m| *m > 0.0) else { continue };
            own.insert(u.clone(), (mps, pos.map(|(lat, lon)| LonLat::new(lon, lat)), airborne));
            if let Some(h) = self.home_hub(&u, None) {
                *hub_fleet.entry(h.clone()).or_insert(0) += 1;
                let e = hub_mps.entry(h).or_insert(0.0);
                *e = e.max(mps);
            }
        }
        // a hub no vehicle is based at: the fastest of the fleet's
        let any_mps = own.values().map(|x| x.0).fold(0.0, f64::max);
        struct Open {
            id: String,
            hub: String,
            zone: String,
            state: PState,
            vehicle: Option<DUid>,
            due_s: f64,
            ready_s: f64,
            harm: bool,
            class: String,
            cut_off: bool,
        }
        let open: Vec<Open> = {
            let rt = self.rt();
            rt.parcels
                .values()
                .filter(|p| matches!(p.state, PState::Ready | PState::Assigned | PState::Loaded) && !rt.controls.couriers.contains_key(&p.spec.id))
                .map(|p| Open {
                    id: p.spec.id.clone(),
                    hub: p.spec.from.clone(),
                    zone: p.spec.to.clone(),
                    state: p.state,
                    vehicle: p.vehicle.clone(),
                    due_s: p.job.as_ref().map_or(p.spec.due_s, |j| j.due_s),
                    ready_s: p.spec.ready_s,
                    harm: p.job.as_ref().is_some_and(|j| j.late_is_harm) || p.spec.priority >= 3,
                    class: p.job.as_ref().map_or_else(|| p.spec.class.clone(), |j| j.class.clone()).replace('_', " "),
                    cut_off: p.job.as_ref().is_some_and(|j| j.cut_off),
                })
                .collect()
        };
        // rules 28 (COURIER_TIMES_SINCE): a parcel waiting for a vehicle goes after those of its hub
        // due before it, its hub's fleet taking them a round trip at a time
        let queue_aware = self.rules.courier_times();
        let mut waiting_due: BTreeMap<String, Vec<(f64, String)>> = BTreeMap::new();
        for o in open.iter().filter(|o| o.vehicle.is_none()) {
            waiting_due.entry(o.hub.clone()).or_default().push((o.due_s, o.id.clone()));
        }
        for v in waiting_due.values_mut() {
            v.sort_by(|a, b| a.0.total_cmp(&b.0).then(a.1.cmp(&b.1)));
        }
        let ahead_of = |o: &Open| -> usize { waiting_due.get(&o.hub).and_then(|v| v.iter().position(|(_, id)| *id == o.id)).unwrap_or(0) };
        // rules 31: how long each hub held now (its weather past a hard limit, a ground stop, out
        // of action) is likely to keep its departures on the ground, s
        let early = self.rules.at_risk_early();
        let hub_hold = if early { self.hub_holds(now) } else { BTreeMap::new() };
        let ids: BTreeSet<&str> = open.iter().map(|o| o.id.as_str()).collect();
        let gone: Vec<String> = self.rt().controls.at_risk.keys().filter(|k| !ids.contains(k.as_str())).cloned().collect();
        for p in gone {
            self.clear_at_risk(&p, "it is no longer waiting (delivered, failed or handed over)");
        }
        for o in open {
            let (Some(zone), Some(hub)) = (self.places.drop_zones.get(&o.zone).map(|z| z.at()), self.places.hubs.get(&o.hub).map(|h| h.at())) else { continue };
            // where it starts from, how fast, and whether it is already on its way
            let aboard = o.vehicle.as_ref().filter(|_| o.state == PState::Loaded).and_then(|u| own.get(u).map(|x| (u.clone(), *x)));
            let (from, mps, launch, on_way, aboard_of) = match aboard {
                Some((u, (mps, Some(pos), airborne))) => (pos, mps, if airborne { 0.0 } else { LAUNCH_S }, airborne, Some(u)),
                _ => (hub, hub_mps.get(&o.hub).copied().unwrap_or(any_mps), LAUNCH_S, false, None),
            };
            if mps <= 0.0 {
                continue;
            }
            let leg = haversine_m(from, zone);
            // the rounds its hub's fleet makes before one is free for it (none for one a vehicle has)
            let wait = if queue_aware && o.vehicle.is_none() {
                let n = hub_fleet.get(&o.hub).copied().unwrap_or(0).max(1);
                let rounds = (ahead_of(&o) / n) as f64;
                rounds * (2.0 * leg / mps + LAUNCH_S + DROP_S + ROUND_TURN_S)
            } else {
                0.0
            };
            // rules 31: one not yet in the air waits out its hub's hold first
            let hold = if on_way { 0.0 } else { hub_hold.get(&o.hub).copied().unwrap_or(0.0) };
            let earliest = el + wait + hold + launch + leg / mps + DROP_S;
            let slack = o.due_s - earliest;
            // one a vehicle has (on its way, or loading at the hub) is late only if it cannot make
            // it leaving now; one still waiting for a vehicle is at risk inside the margin, once it
            // has waited a dispatch round (one given a vehicle at once is not; rules 31: at once at
            // a hub held, whose departures wait whatever the dispatcher does)
            let has_vehicle = o.vehicle.is_some();
            let at_risk = if has_vehicle { slack < 0.0 } else { slack < margin && (el - o.ready_s >= WAITED_S || hold > 0.0) };
            let raised = self.rt().controls.at_risk.get(&o.id).cloned();
            // a courier takes it only while it waits at its hub, off any vehicle
            let courier_s = self.courier_s(haversine_m(hub, zone));
            let courier = o.state == PState::Ready && o.vehicle.is_none() && el + courier_s <= o.due_s;
            if !at_risk {
                // once a vehicle has it in time, or room again (a margin's half: no flapping)
                if raised.is_some() && (has_vehicle || slack >= margin * 1.5) {
                    self.clear_at_risk(&o.id, "it can arrive in time again");
                }
                continue;
            }
            if let Some(r) = raised {
                // rules 31: a card raised for the courier that can no longer make it, for a parcel
                // whose lateness is no harm, asks nothing any more
                if early && r.courier && !courier && !o.harm {
                    self.clear_at_risk(&o.id, "a ground courier can no longer bring it in time either");
                }
                continue;
            }
            // rules 31: nothing anyone can do (no courier in time, its lateness no harm): logged
            // once for the measure, no card
            if early && !courier && !o.harm {
                if self.rt().controls.at_risk_quiet.insert(o.id.clone()) {
                    self.log_delivery(
                        "at_risk",
                        aboard_of.as_ref(),
                        Some(&o.id),
                        &format!("{} will likely miss its due time ({:.0} s to spare at the earliest) and nothing faster can take it: no card", o.id, slack),
                        json!({ "phase": "late_projected", "hub": o.hub, "due_s": o.due_s, "earliest_s": earliest.round(), "slack_s": slack.round(), "hold_s": hold.round(), "on_way": on_way, "courier": false, "courier_s": courier_s.round() }),
                    );
                }
                continue;
            }
            let severity = if o.harm {
                Severity::High
            } else if courier {
                Severity::Medium
            } else {
                Severity::Info
            };
            let deadline = if o.cut_off { "cut-off" } else { "due time" };
            let hub_name = self.hub_name(&o.hub);
            let when = if slack < 0.0 {
                format!("it can arrive at the earliest {:.0} min after its {deadline}", -slack / 60.0)
            } else {
                format!("it can arrive at the earliest {:.0} min before its {deadline}, inside the {:.0} min margin", slack / 60.0, margin / 60.0)
            };
            let (where_, did) = match &aboard_of {
                Some(u) if on_way => (format!("aboard {} on its way", self.callsign_of(u)), "it is on its way: nothing faster can take it now".to_string()),
                Some(u) => (format!("aboard {} at {hub_name}", self.callsign_of(u)), "it goes as soon as its vehicle may leave".to_string()),
                None => (format!("waiting at {hub_name}"), "the dispatcher sends it with the next vehicle that can carry it, nearest cut-off first".to_string()),
            };
            let recommend = if courier {
                format!("hand it to a ground courier: about {:.0} min from {hub_name}, in time for its {deadline}", courier_s / 60.0)
            } else if o.harm {
                "nothing automation can do brings it in time: its lateness is a harm, so tell whoever waits for it and order it another way if one exists".to_string()
            } else {
                "nothing brings it in time now: no action is needed; the customer may be told it is late".to_string()
            };
            {
                let mut rt = self.rt();
                rt.controls.at_risk.insert(o.id.clone(), AtRisk { courier, severity, hub: o.hub.clone() });
                rt.controls.severity.insert(at_risk_id(&o.id), severity);
            }
            self.raise(
                at_risk_id(&o.id),
                Issue {
                    kind: AT_RISK,
                    uid: aboard_of.clone(),
                    problem: format!("{} (a {} parcel, {where_}) is at risk of missing its {deadline}: {when}", o.id, o.class),
                    did,
                    recommend,
                    at_wall_s: crate::clock::wall(),
                    until_ms: None,
                    intent: None,
                    track_ids: Vec::new(),
                },
            );
            self.log_delivery(
                "at_risk",
                aboard_of.as_ref(),
                Some(&o.id),
                &if slack < 0.0 {
                    format!("{} will miss its {deadline} by {:.0} s at the earliest (earliest arrival {earliest:.0} s, due {:.0} s)", o.id, -slack, o.due_s)
                } else {
                    format!("{} at risk of missing its {deadline}: {:.0} s to spare, inside the {margin:.0} s margin (earliest arrival {earliest:.0} s, due {:.0} s)", o.id, slack, o.due_s)
                },
                json!({ "phase": "raised", "hub": o.hub, "due_s": o.due_s, "earliest_s": earliest.round(), "slack_s": slack.round(), "margin_s": margin, "on_way": on_way, "courier": courier, "courier_s": courier_s.round() }),
            );
        }
    }

    /// Rules 31 ([`fleetmesh_decide::AT_RISK_EARLY_SINCE`]): how long each hub whose departures are
    /// held now is likely to stay held, s. Out of action: what its own estimate has left, else as
    /// long as it has been out; its weather past a hard limit or a person's ground stop: as long as
    /// it has been held (a hold that has lasted long is likely to last as long again), and at least
    /// the five minutes inside the limits a stop's lift waits for.
    pub(super) fn hub_holds(&self, now: Time) -> BTreeMap<String, f64> {
        let floor = super::delivery_rt::PLAY_CLEAR_S as f64;
        let stops: BTreeSet<String> =
            self.plays_in_force().into_iter().filter(|p| p.kind == fleetmesh_decide::plays::PlayKind::GroundStop).map(|p| p.hub).collect();
        let closed = self.hubs_closed();
        let mut rt = self.rt();
        let weather: BTreeSet<String> = rt.controls.weather_raised.clone();
        let held: BTreeSet<String> = stops.iter().chain(weather.iter()).chain(closed.iter()).cloned().collect();
        rt.controls.hub_held_since.retain(|h, _| held.contains(h));
        let mut out = BTreeMap::new();
        for h in held {
            let since = *rt.controls.hub_held_since.entry(h.clone()).or_insert(now.0);
            let lasted = (now.0 - since).max(0) as f64 / 1000.0;
            let est = match rt.controls.outage_est.get(&h).copied().filter(|_| closed.contains(&h)) {
                Some((at, Some(est))) => (est - (now.0 - at).max(0) as f64 / 1000.0).max(0.0),
                _ => lasted.max(floor),
            };
            out.insert(h, est);
        }
        out
    }

    /// Rules 28: a parcel's at-risk alert is withdrawn.
    pub(super) fn clear_at_risk(&self, parcel: &str, why: &str) {
        let had = {
            let mut rt = self.rt();
            let had = rt.controls.at_risk.remove(parcel).is_some();
            rt.issues.remove(&at_risk_id(parcel));
            rt.controls.severity.remove(&at_risk_id(parcel));
            if self.rules.alert_controls() {
                rt.controls.clear_why.insert(at_risk_id(parcel), format!("no longer at risk: {why}"));
            }
            had
        };
        if had {
            self.log_delivery("at_risk", None, Some(parcel), &format!("{parcel} no longer at risk: {why}"), json!({ "phase": "cleared", "why": why }));
        }
    }

    /// Rules 28: the parcels of an at-risk pattern a ground courier could still bring in time.
    pub(super) fn courier_can_save(&self, parcels: &[String]) -> Vec<String> {
        let rt = self.rt();
        parcels.iter().filter(|p| rt.controls.at_risk.get(*p).is_some_and(|a| a.courier)).cloned().collect()
    }

    // ---- a vehicle its battery failsafe brought home --------------------------------------

    /// Rules 28: a vehicle whose battery failsafe brought it to a hub, on the ground there, is
    /// home: its return job ends (the dispatcher no longer proposes it while the failsafe acts, so
    /// under rules 27 it outlived the return, kept the vehicle busy and no pack was ever given), what
    /// it carried is at that hub again (not a try), and it wants a fresh pack.
    fn failsafe_home(&self, now: Time) {
        let waiting: Vec<(DUid, Option<String>)> =
            self.rt().jobs.iter().filter(|(_, j)| j.stage == Stage::Return && j.intent.is_none() && j.waits_person.is_none()).map(|(u, j)| (u.clone(), j.parcel.clone())).collect();
        for (uid, parcel) in waiting {
            if !self.battery_failsafe(&uid) {
                continue;
            }
            let Some(hub) = self.on_ground_at_hub(&uid) else { continue };
            // rules 30: home only within the hub's landing zone (one down short of it is landed away)
            if self.rules.landed_away_any() {
                let pos = bridge_uid(&uid).and_then(|b| self.world.vehicles().into_iter().find(|c| c.uid == b)).and_then(|c| c.read(|v| v.pos));
                if !pos.is_some_and(|(lat, lon)| self.landing_hub(LonLat::new(lon, lat)).is_some()) {
                    continue;
                }
            }
            {
                let mut rt = self.rt();
                rt.jobs.remove(&uid);
                rt.want_pack.insert(uid.clone());
                if let Some(p) = &parcel {
                    rt.energy_home.insert(p.clone());
                }
            }
            let name = self.callsign_of(&uid);
            if let Some(p) = &parcel {
                self.parcel_back(p, Some(&hub), now, &format!("brought home by {name}'s battery failsafe"));
            }
            self.log_delivery(
                "vehicle",
                Some(&uid),
                parcel.as_deref(),
                &format!("{name} is home at {} on its battery failsafe: its return is over, it gets a fresh pack", self.hub_name(&hub)),
                json!({ "home": hub, "failsafe": "battery", "wants_pack": true }),
            );
        }
    }

    // ---- a vehicle idle at a hub with no charged pack there --------------------------------

    /// Rules 28: a vehicle at a hub that wants a fresh pack where none is in stock has its own
    /// pack charged where it stands (a nest's charge in place): it takes no work until the pack is
    /// charged (`[rules.delivery.hub] charge_s` for a flat pack, less for one partly charged), then
    /// its pack is swapped for that charged one without taking from the hub's stock. Under rules 27
    /// it waited, powered on, for a charged pack, and could drain flat.
    pub(super) fn charge_in_place(&self, uid: &DUid, hub: &str, now: Time) {
        if self.rt().controls.charging_in_place.contains_key(uid) {
            return;
        }
        let battery = self.battery_now(uid).unwrap_or(0.0);
        let flat_s = f64::from(self.rules.delivery_rules().hub.charge_s);
        let charge_s = flat_s * (1.0 - battery / 100.0).clamp(0.05, 1.0);
        // rules 29: the vehicle is told its charger is on (MAV_CMD_USER_2, param1 the seconds a flat
        // pack takes), so its pack charges rather than drawing its idle load the while; under rules
        // 28 nothing reached it and a pack near flat could run out on the stand before it was done
        let told = self.tell_charger(uid);
        let ready = now.0 + (charge_s * 1000.0) as i64;
        {
            let mut rt = self.rt();
            rt.controls.charging_in_place.insert(uid.clone(), (ready, hub.to_string()));
            let mut j = super::delivery_rt::Job::new(None, Stage::Swap, None, now.0);
            j.not_before_ms = ready;
            rt.jobs.insert(uid.clone(), j);
            rt.want_pack.remove(uid);
        }
        self.log_delivery(
            "hub",
            Some(uid),
            None,
            &format!("{} has no charged pack in stock: {}'s own pack ({battery:.0}%) is charged where it stands, ready in about {:.0} min", self.hub_name(hub), self.callsign_of(uid), charge_s / 60.0),
            json!({ "hub": hub, "charge_in_place": true, "battery_pct": battery, "ready_in_s": charge_s.round(), "charger_on": told }),
        );
    }

    /// Rules 29: the word to `uid` that its pack is on a charger where it stands (MAV_CMD_USER_2,
    /// param1 the seconds a flat pack takes); whether it was sent. The vehicle takes it only on the
    /// ground, so it is said again each step while the pack charges: one home on its battery
    /// failsafe is called home as it descends, before it is down.
    fn tell_charger(&self, uid: &DUid) -> bool {
        if !self.rules.charge_reaches_vehicle() {
            return false;
        }
        let flat_s = f64::from(self.rules.delivery_rules().hub.charge_s);
        bridge_uid(uid)
            .and_then(|b| self.world.vehicles().into_iter().find(|c| c.uid == b))
            .map(|cell| cell.send(&crate::mav::command_long(cell.sysid, crate::mav::apm::MavCmd::MAV_CMD_USER_2, 0, [flat_s as f32, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0])))
            .is_some()
    }

    /// Rules 28: a pack charged in place that is ready: its vehicle is swapped onto it (a
    /// `swap_battery`, decided as any order is), the hub's stock untouched. Rules 29: each one
    /// still charging is told its charger is on again ([`Self::tell_charger`]).
    async fn charged_in_place(&self, now: Time) {
        let charging: Vec<DUid> = self.rt().controls.charging_in_place.iter().filter(|(_, (t, _))| *t > now.0).map(|(u, _)| u.clone()).collect();
        for uid in &charging {
            self.tell_charger(uid);
        }
        let ready: Vec<(DUid, String)> = self.rt().controls.charging_in_place.iter().filter(|(_, (t, _))| *t <= now.0).map(|(u, (_, h))| (u.clone(), h.clone())).collect();
        for (uid, hub) in ready {
            // rules 31: only one still waiting for it: one given other work since, or in the air,
            // keeps it (it left on the charge it took)
            let left = {
                let mut rt = self.rt();
                rt.controls.charging_in_place.remove(&uid);
                let left = self.rules.swap_waiting_only() && rt.jobs.get(&uid).is_some_and(|j| j.stage != Stage::Swap);
                if rt.jobs.get(&uid).is_some_and(|j| j.stage == Stage::Swap && j.intent.is_none()) {
                    rt.jobs.remove(&uid);
                }
                left
            };
            if left || (self.rules.swap_waiting_only() && self.aloft(&uid)) {
                self.log_delivery(
                    "hub",
                    Some(&uid),
                    None,
                    &format!("{}'s own pack would be charged at {} now, but it has left on other work: no swap", self.callsign_of(&uid), self.hub_name(&hub)),
                    json!({ "hub": hub, "charge_in_place": true, "left": true }),
                );
                continue;
            }
            let Some(b) = bridge_uid(&uid) else { continue };
            let req = super::IntentRequest {
                task: "swap_battery".into(),
                uids: vec![b],
                params: crate::tasks::TaskParams { hub: Some(hub.clone()), ..crate::tasks::TaskParams::default() },
                constraints: Default::default(),
                rationale: Some(format!("dispatcher: {uid}'s own pack is charged at {hub} (no charged pack was in stock): back on it")),
                group: None,
            };
            if let Some(id) = self.propose(super::delivery_rt::DISPATCHER, req, "swap_battery").await {
                let mut rt = self.rt();
                // its own pack: the hub's stock is not taken from
                rt.swaps_taken.insert(id);
                rt.jobs.insert(uid.clone(), super::delivery_rt::Job::new(None, Stage::Swap, Some(id), now.0));
            }
        }
    }

    // ---- vehicles waiting in the air -------------------------------------------------------

    /// Rules 30 ([`fleetmesh_decide::OWN_FAILSAFE_LEFT_SINCE`]): whether `uid`'s own battery
    /// failsafe has acted and flies it somewhere sensible: its return (RTL, SMART_RTL, QRTL,
    /// AUTO_RTL) to a home within a hub's catchment (a return moves its home to its hub from rules
    /// 30), or its landing where it is (LAND, QLAND, AUTOLAND).
    pub(super) fn own_failsafe_has(&self, uid: &DUid) -> bool {
        if !self.battery_failsafe(uid) {
            return false;
        }
        let Some(b) = bridge_uid(uid) else { return false };
        let Some((mode, home)) = self.world.vehicles().into_iter().find(|c| c.uid == b).map(|c| c.read(|v| (v.mode.clone(), v.home))) else {
            return false;
        };
        let at_hub = |(lat, lon): (f64, f64)| self.places.nearest_hub(LonLat::new(lon, lat)).is_some_and(|(h, d)| d <= super::delivery_rt::hub_catchment(h.radius_m));
        match mode.as_deref() {
            Some("LAND" | "QLAND" | "AUTOLAND") => true,
            Some("RTL" | "SMART_RTL" | "QRTL" | "AUTO_RTL") => home.is_some_and(at_hub),
            _ => false,
        }
    }

    /// Rules 28: every vehicle of ours waiting in the air (its job waits, for the person or for
    /// what automation waits out, and it is not one of the hub's arrival holds, which look after
    /// their own energy) is checked against its energy: one whose spare above its reserve and its
    /// way home would last less than `[rules.delivery.hub] energy_lead_s` of hover is brought home
    /// now with what it carries (not a try), and the person is told (`hold_energy`).
    async fn watch_air_waits(&self, now: Time) {
        {
            let mut rt = self.rt();
            if rt.controls.air_wait_checked_ms != 0 && now.0 - rt.controls.air_wait_checked_ms < AIR_WAIT_EVERY_MS {
                return;
            }
            rt.controls.air_wait_checked_ms = now.0;
        }
        let lead = self.rules.delivery_rules().hub.energy_lead();
        let waiting: Vec<AirWait> = {
            let rt = self.rt();
            rt.jobs
                .iter()
                .filter(|(u, j)| (j.intent.is_none() || j.waits_person.is_some()) && !rt.holds.contains_key(*u) && j.waits_person != Some("landed_away") && j.waits_person != Some("recovery"))
                .map(|(u, j)| (u.clone(), j.stage, j.parcel.clone(), j.waits_person, j.since_ms()))
                .collect()
        };
        for (uid, stage, parcel, waits, since) in waiting {
            let Some(b) = bridge_uid(&uid) else { continue };
            let airborne = self.world.vehicles().into_iter().find(|c| c.uid == b).is_some_and(|c| c.read(|v| v.airborne() && v.damage.is_none()));
            if !airborne {
                continue;
            }
            if self.rt().controls.air_short.contains(&uid) {
                // rules 31: brought home short of energy and still waiting in the air for its way:
                // landed where it is once going home would leave it under half its reserve,
                // before its battery failsafe sets it down wherever it is then
                if self.rules.energy_first() && (waits.is_none() || waits == Some(ENERGY_LAND)) && !(self.rules.own_failsafe_left() && self.own_failsafe_has(&uid)) {
                    self.land_short(&uid, parcel.as_deref(), stage, since, now).await;
                }
                continue;
            }
            // rules 30: one its own battery failsafe takes to a hub, or lands where it is, is left
            // to it (ordered home, its RTL was broken off for a hub farther than the one it was over)
            if self.rules.own_failsafe_left() && self.own_failsafe_has(&uid) {
                continue;
            }
            let Some(home) = self.home_hub(&uid, None) else { continue };
            let Some((battery, reserve, spare, draw)) = self.spare_energy(&uid, &home) else { continue };
            let left_s = spare / draw;
            if left_s >= lead {
                continue;
            }
            self.rt().controls.air_short.insert(uid.clone());
            let name = self.callsign_of(&uid);
            let what = match waits {
                Some("restriction_ahead" | "restriction_wait") => "held short of an area for you".to_string(),
                Some(w) => format!("waiting for you ({w})"),
                None => format!("waiting in the air for {}", if stage == Stage::Return { "its way home" } else { "its way to its drop" }),
            };
            let waited_min = (now.0 - since).max(0) as f64 / 60_000.0;
            {
                let mut rt = self.rt();
                rt.jobs.remove(&uid);
                if let Some(p) = &parcel {
                    rt.energy_home.insert(p.clone());
                }
            }
            let to = self.propose_return(&uid, now, parcel.as_deref()).await;
            let a = self.auto();
            self.raise(
                format!("hold_energy:{uid}"),
                Issue {
                    kind: "hold_energy",
                    uid: Some(uid.clone()),
                    problem: format!(
                        "{name} has been {what} for {waited_min:.0} min with {battery:.0}% battery: about {left_s:.0} s of hover left above its {reserve:.0}% reserve and its way home"
                    ),
                    did: format!(
                        "automation brought it home{} with what it carries (not a try), before its own battery failsafe would set it down where it is",
                        to.map_or(String::new(), |h| format!(" to {h}"))
                    ),
                    recommend: "nothing is needed for safety; a parcel it carried is offered again once it is home".into(),
                    at_wall_s: crate::clock::wall(),
                    until_ms: Some(now.0 + (a.issue_show_s * 1000.0) as i64),
                    intent: None,
                    track_ids: Vec::new(),
                },
            );
            self.log_delivery(
                "hold",
                Some(&uid),
                parcel.as_deref(),
                &format!("{name} short of energy while {what}: brought home"),
                json!({ "phase": "energy_home", "battery_pct": battery, "reserve_pct": reserve, "spare_pct": spare, "left_s": left_s.round(), "lead_s": lead, "waited_s": ((now.0 - since).max(0) / 1000) }),
            );
        }
        // one back on the ground may be watched again on its next wait
        let landed: Vec<DUid> = self.rt().controls.energy_landed.iter().cloned().collect();
        for u in landed {
            let grounded = bridge_uid(&u).and_then(|b| self.world.vehicles().into_iter().find(|c| c.uid == b)).is_none_or(|c| c.read(|v| !v.airborne()));
            if grounded {
                self.rt().controls.energy_landed.remove(&u);
                self.rt().controls.energy_first_said.remove(&u);
            }
        }
        let short: Vec<DUid> = self.rt().controls.air_short.iter().cloned().collect();
        for u in short {
            let grounded = bridge_uid(&u).and_then(|b| self.world.vehicles().into_iter().find(|c| c.uid == b)).is_none_or(|c| c.read(|v| !v.airborne()));
            if grounded {
                self.rt().controls.air_short.remove(&u);
            }
        }
    }
}

impl Decision {
    /// Rules 31 ([`fleetmesh_decide::ENERGY_FIRST_SINCE`]): an aircraft brought home short of
    /// energy and still waiting in the air for its way, once going home would leave it under
    /// [`LAND_SHORT_RESERVE_FRAC`] of its reserve: the dispatcher proposes its landing where it is
    /// (a precautionary landing, decided as any landing is: away from a hub, the person's), and
    /// proposes nothing else for it while that stands; the person is told (`hold_energy`). A landing
    /// turned down or left to expire gives it back to automation.
    async fn land_short(&self, uid: &DUid, parcel: Option<&str>, stage: Stage, since: i64, now: Time) {
        let asked = self.rt().controls.energy_land_asked.get(uid).copied();
        if let Some(id) = asked {
            let state = self.intent_state(id).map(|(s, _)| s);
            use fleetmesh_decide::State;
            if matches!(state, Some(State::Rejected | State::Expired | State::Voided | State::Failed | State::Aborted) | None) {
                let mut rt = self.rt();
                rt.controls.energy_land_asked.remove(uid);
                if let Some(j) = rt.jobs.get_mut(uid).filter(|j| j.waits_person == Some(ENERGY_LAND)) {
                    j.waits_person = None;
                    j.not_before_ms = now.0;
                }
            }
            return;
        }
        if self.rt().controls.energy_landed.contains(uid) {
            return;
        }
        let Some(home) = self.home_hub(uid, None) else { return };
        let Some((battery, reserve, spare, draw)) = self.spare_energy(uid, &home) else { return };
        if spare + reserve * (1.0 - LAND_SHORT_RESERVE_FRAC) > 0.0 {
            return;
        }
        let Some(b) = bridge_uid(uid) else { return };
        let name = self.callsign_of(uid);
        let req = super::IntentRequest {
            task: "land_now".into(),
            uids: vec![b],
            params: Default::default(),
            constraints: Default::default(),
            rationale: Some(format!(
                "dispatcher: {name} is short of energy ({battery:.0}%): going home to {home} would leave it under {:.0}% of its {reserve:.0}% reserve; it lands where it is before its battery failsafe does",
                LAND_SHORT_RESERVE_FRAC * 100.0
            )),
            group: None,
        };
        let Some(id) = self.propose(super::delivery_rt::DISPATCHER, req, "land_now").await else { return };
        {
            let mut rt = self.rt();
            rt.controls.energy_landed.insert(uid.clone());
            rt.controls.energy_land_asked.insert(uid.clone(), id);
            if let Some(j) = rt.jobs.get_mut(uid) {
                j.waits_person = Some(ENERGY_LAND);
            }
        }
        let waited_min = (now.0 - since).max(0) as f64 / 60_000.0;
        let what = if stage == Stage::Return { "its way home" } else { "its way to its drop" };
        let a = self.auto();
        self.raise(
            format!("hold_energy:{uid}"),
            Issue {
                kind: "hold_energy",
                uid: Some(uid.clone()),
                problem: format!("{name} has waited {waited_min:.0} min in the air for {what} and is short of energy ({battery:.0}%): going home would leave it under {:.0}% of its reserve", LAND_SHORT_RESERVE_FRAC * 100.0),
                did: format!("the dispatcher proposed its landing where it is (i{}), before its battery failsafe sets it down wherever it is then; it proposes nothing else for it meanwhile", id.0),
                recommend: "approve the landing (a crew recovers it and what it carries), or turn it down to let automation keep trying its way home".into(),
                at_wall_s: crate::clock::wall(),
                until_ms: Some(now.0 + (a.issue_show_s * 1000.0) as i64),
                intent: Some(id),
                track_ids: Vec::new(),
            },
        );
        self.log_delivery(
            "hold",
            Some(uid),
            parcel,
            &format!("{name} short of energy while waiting in the air: its landing where it is proposed (i{})", id.0),
            json!({ "phase": "energy_land", "battery_pct": battery, "reserve_pct": reserve, "spare_pct": spare, "left_s": (spare / draw).round(), "intent": id.0 }),
        );
    }
}

/// Rules 31: how much of its reserve an aircraft must still have on reaching home for the
/// dispatcher not to land it where it is instead ([`Decision::land_short`]): a half, a judgement
/// (the reserve is what covers a go-around, a wind stronger than forecast and the gauge's own
/// error; arriving on less than half of it is what a precautionary landing avoids).
pub const LAND_SHORT_RESERVE_FRAC: f64 = 0.5;

/// A job whose vehicle's precautionary landing is proposed (rules 31).
pub const ENERGY_LAND: &str = "energy_land";

#[cfg(test)]
impl Decision {
    /// The tests' parcel's due time, s into the run; ready a dispatch round ago.
    pub(super) fn test_due(&self, parcel: &str, due_s: f64) {
        if let Some(r) = self.rt().parcels.get_mut(parcel) {
            r.spec.due_s = due_s;
            r.spec.ready_s = -WAITED_S;
        }
    }

    /// The tests' look at the commitments and the failsafe homes now.
    pub(super) fn test_signals(&self) {
        if !self.rules.silent_signals() {
            return;
        }
        let now = fleetmesh_decide::Clock::now(&self.clock);
        self.rt().controls.at_risk_checked_ms = 0;
        self.failsafe_home(now);
        self.watch_commitments(now);
    }

    /// The tests' return job for `uid`, waiting (its order not proposed).
    pub(super) fn test_return_job(&self, uid: &str) {
        let now = fleetmesh_decide::Clock::now(&self.clock);
        self.rt().jobs.insert(DUid::new(uid), super::delivery_rt::Job::new(None, Stage::Return, None, now.0));
    }

    /// Whether `uid` has a job, and wants a fresh pack.
    pub(super) fn test_job_and_pack(&self, uid: &str) -> (bool, bool) {
        let rt = self.rt();
        (rt.jobs.contains_key(&DUid::new(uid)), rt.want_pack.contains(&DUid::new(uid)))
    }
}
