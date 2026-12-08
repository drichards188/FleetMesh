//! Rules 25 ([`fleetmesh_decide::FAULT_DECISIONS_SINCE`], docs/design/incidents.md section 7): the
//! decisions the faults put to the person, and the controls those decisions need.
//!
//! Each control is a play (`POST /api/plays`, logged as `play.adopted`, lifted by a person) or an
//! action on one vehicle or one alert (`POST /api/vehicles/{uid}/{deliver|hold|home}`,
//! `POST /api/alerts/{id}/ack`, logged as `operator.action`). Every alert that puts a decision to
//! the person carries the controls that fit it (`controls`: a label, why, and the request to make),
//! so the console draws its buttons and the scripted operators take them from data, never from a
//! scenario's name.
//!
//! - **A closure** (play `closure`): a keep-out round a place, in the area set the checks read
//!   while it stands, so a route is planned round it; a vehicle whose way ahead enters it is held
//!   short (the keep-out monitor, as for a restriction the authority publishes).
//! - **A stand-down** (play `stand_down`): the vehicles of one platform and software release, or
//!   of one pack batch, take no agent's pickup or delivery until a person lifts it (the engine,
//!   `(stand down)`), and with `recall` those in the air come home with what they carry.
//! - **A divert** (play `divert`): a hub's waiting parcels go to another hub (a van, ready there
//!   after the drive) or to ground couriers (delivered from the hub by bike), and the vehicles
//!   based there are based at the other hub while it stands.
//! - **A vehicle that waits for the person** (`restriction_ahead`, `landed_away`): the dispatcher
//!   sends it nothing until they choose: on to its drop (round the area), hold, or home.
//!
//! The bridge's own response, beside them: an order arriving at a hub that is not taking orders (a
//! ground stop, the weather past a hard limit, a closure) is declined at intake; a hub whose power
//! is out stays open on the packs it has; the weather past a hard limit at a hub is the person's to
//! know (`hub_weather`); and every alert is logged as it is raised and cleared, with or without a
//! watch officer.

use std::collections::{BTreeMap, BTreeSet};

use fleetmesh_decide::Clock as _;
use fleetmesh_decide::geo::haversine_m;
use fleetmesh_decide::plays::{Play, PlayKind};
use fleetmesh_decide::{AgentId, LonLat, Time, Uid as DUid};
use serde_json::{Value, json};

use super::alerts::Severity;
use super::delivery_rt::{DISPATCHER, Issue, NAV_MONITOR, PState, ParcelSpec, Stage, TryEnd};
use super::snapshot::{bridge_uid, duid};
use super::{Actor, Decision, DecisionError};

/// A closure the console offers round where a vehicle came down, m.
pub const CLOSURE_OFFER_M: f64 = 300.0;
/// Rules 26: the narrowest closure offered (one that would have to be narrower to keep a hub out is
/// not offered: the vehicle came down at the hub).
pub const CLOSURE_MIN_M: f64 = 50.0;
/// Rules 28 ([`fleetmesh_decide::CLOSURE_CLEARS_HUBS_SINCE`]): what an offered closure leaves clear
/// of a hub's landing zone beyond the geofence's aircraft buffer, m (the fix's accuracy, a judgement).
pub const CLOSURE_HUB_MARGIN_M: f64 = 20.0;
/// A ground courier's speed through the city, m/s (a bike courier, about 16 km/h), and the time it
/// takes to come to the hub and take a parcel, s: first-draft planning figures.
pub const COURIER_MPS: f64 = 4.5;
pub const COURIER_HANDOFF_S: f64 = 60.0;
/// A van between two hubs: its speed, m/s, and the loading at both ends, s.
pub const VAN_MPS: f64 = 6.0;
pub const VAN_HANDLING_S: f64 = 180.0;

impl Decision {
    /// A courier's time from the call to the drop for a straight line of `d_m`, s: rules 28's
    /// `[couriers]`, else the first-draft figures rules 27 used.
    pub(super) fn courier_s(&self, d_m: f64) -> f64 {
        if self.rules.courier_times() {
            return self.lock().engine.policy().couriers.clone().unwrap_or_default().courier_s(d_m);
        }
        COURIER_HANDOFF_S + d_m / COURIER_MPS
    }

    /// A van's time from loading at one hub to ready at the other, s (as [`Self::courier_s`]).
    pub(super) fn van_s(&self, d_m: f64) -> f64 {
        if self.rules.courier_times() {
            return self.lock().engine.policy().couriers.clone().unwrap_or_default().van_s(d_m);
        }
        VAN_HANDLING_S + d_m / VAN_MPS
    }
}
/// How long the visibility at a hub must stay over its minimum before a ground stop that lifts by
/// it lifts itself, s.
pub const VIS_CLEAR_S: i64 = 120;

/// Rules 30 ([`fleetmesh_decide::LANDED_AWAY_ANY_SINCE`]): how far beyond a hub's radius a vehicle
/// on the ground is still at the hub, m: the measures' `NEAR_HUB_M` (eval/measure/harm.py), so the
/// bridge and the measures call the same landings away.
pub const AT_HUB_MARGIN_M: f64 = 30.0;

/// Rules 29: how long an order for a hub its weather keeps on the ground waits for the weather
/// before it is declined, s: ten minutes, about as long as an on-demand service shows an order
/// "delayed" before telling the customer it cannot be served (a judgement; no published figure).
pub const INTAKE_WEATHER_WAIT_S: f64 = 600.0;

/// Rules 27: the marginal-condition codes a play may be lifted by (`lift: "codes"`): those read
/// from the weather at a hub. A boat's current is read on the water, not at a hub, so a play for
/// it lasts its time.
pub const LIFT_CODES: [&str; 5] = ["WX_VISIBILITY_MARGINAL", "WX_GUST_LIMIT_MARGINAL", "WX_WIND_LIMIT_MARGINAL", "DZ_GUST_AT_ZONE", "WX_PRECIP_MARGINAL"];

/// What the controls keep between steps (in the delivery runtime).
#[derive(Default)]
pub struct ControlsState {
    /// The alerts logged as raised, by id, with their kind (rules 25: with or without an officer).
    pub alerts_logged: BTreeMap<String, &'static str>,
    /// Rules 28: each alert subject's latest kind and severity (`alerts::subject`), for the record
    /// of a change.
    pub alert_kinds: BTreeMap<String, (&'static str, Severity)>,
    /// Rules 28: the van trips diverts have made (each sweep that moves parcels is one).
    pub van_trips: u64,
    /// Rules 30 ([`fleetmesh_decide::VAN_GATHER_SINCE`]): the latest van from one hub to another
    /// (from, to): its trip and when it leaves (engine ms).
    pub vans: BTreeMap<(String, String), (String, i64)>,
    /// Rules 28: why an alert was withdrawn, by its subject, when what withdrew it said so (a
    /// control the person took, automation's own clearing); and the alerts raised as issues.
    pub clear_why: BTreeMap<String, String>,
    pub logged_issue: BTreeSet<String>,
    /// The closures in the area set, by play id: the area's id.
    pub closures: BTreeMap<u64, String>,
    /// Parcels handed to couriers: when each is delivered (ms).
    pub couriers: BTreeMap<String, i64>,
    /// Hubs whose power is out (open, on the packs they have).
    pub power_out: BTreeSet<String>,
    /// A hub out of action: when it went out (ms) and its own estimate of when it is back, s.
    pub outage_est: BTreeMap<String, (i64, Option<f64>)>,
    /// Hubs told of their weather past a hard limit.
    pub weather_raised: BTreeSet<String>,
    /// Vehicles on the ground away from a hub, waiting for the person.
    pub landed: BTreeSet<DUid>,
    /// Vehicles the person sent on from where they landed: not waiting again until they next fly.
    pub released: BTreeSet<DUid>,
    /// Rules 26: (area, vehicle) the person sent round an area it was held short of: its order is
    /// the dispatcher's again (refused, it is tried again and then brought home, as any refusal),
    /// never again a silent wait for a person who has already answered.
    pub sent_round: BTreeSet<(String, DUid)>,
    /// Alerts a person acknowledged: by whom, and when (ms).
    pub acked: BTreeMap<String, (String, i64)>,
    /// Land-now cards the navigation monitor withdrew, the vehicle landing on its own.
    pub moot: BTreeSet<DUid>,
    /// Rules 26: since when (ms) each pack has read low for the charge its gauge claims, and the
    /// vehicles whose pack has been raised (`pack_suspect`, once each).
    pub pack_low: BTreeMap<DUid, i64>,
    pub pack_raised: BTreeSet<DUid>,
    /// Rules 31: the batch each was of and when it was raised (the engine's ms), so a second weak
    /// pack of a batch points at the batch ([`fleetmesh_decide::CARRIER_EVIDENCE_SINCE`]), even
    /// after the first was swapped out of it.
    pub pack_raised_at: BTreeMap<DUid, (Option<String>, i64)>,
    /// Rules 31 ([`fleetmesh_decide::PACK_SWAP_SINCE`]): the stand-downs adopted for a pack batch
    /// (play id, batch), whose inspection fits each vehicle a pack from outside it, and the vehicles
    /// told they wait for one (none in stock at their hub).
    pub pack_plays: BTreeMap<u64, String>,
    pub pack_wait_said: BTreeSet<DUid>,
    /// Rules 31: the batch each vehicle's suspect pack was swapped out of.
    pub swapped_out: BTreeMap<DUid, String>,
    /// Rules 31 ([`fleetmesh_decide::WAIT_CONTROLS_SINCE`]): each boat aground (since when, and when
    /// the water under it was last logged, ms) and when they were last looked at to see one float.
    pub aground_since: BTreeMap<DUid, (i64, i64)>,
    pub aground_look_ms: i64,
    /// Rules 31 ([`fleetmesh_decide::ENERGY_FIRST_SINCE`]): aircraft short of energy told they keep
    /// on home past traffic's uncertainty (once each), and those landed where they were before their
    /// battery failsafe.
    pub energy_first_said: BTreeSet<DUid>,
    /// Rules 31 ([`fleetmesh_decide::HOLDS_APART_SINCE`]): those told they keep on rather than hold
    /// on top of another of ours holding (once for each pair).
    pub apart_said: BTreeSet<(DUid, DUid)>,
    pub energy_landed: BTreeSet<DUid>,
    pub energy_land_asked: BTreeMap<DUid, fleetmesh_decide::IntentId>,
    /// Rules 31 ([`fleetmesh_decide::AT_RISK_EARLY_SINCE`]): since when each hub's departures have
    /// been held (ms), and the parcels logged as likely late with nothing to be done (no card).
    pub hub_held_since: BTreeMap<String, i64>,
    pub at_risk_quiet: BTreeSet<String>,
    /// Rules 28: the parcels raised at risk of missing their commitment, and when they were last
    /// looked at (ms).
    pub at_risk: BTreeMap<String, super::signals::AtRisk>,
    pub at_risk_checked_ms: i64,
    /// Rules 28: an issue's severity where its kind does not set it (a parcel at risk: high when its
    /// lateness is a harm, medium when a courier can save it, else for information).
    pub severity: BTreeMap<String, super::alerts::Severity>,
    /// Rules 28: when the vehicles waiting in the air were last looked at (ms), and the ones
    /// brought home short of energy (until they are on the ground again).
    pub air_wait_checked_ms: i64,
    pub air_short: BTreeSet<DUid>,
    /// Rules 28: vehicles whose own pack a hub with none in stock charges where they stand: when
    /// it is ready (ms), and the hub.
    pub charging_in_place: BTreeMap<DUid, (i64, String)>,
    /// Rules 34: aircraft charging on their pads (said once a stay).
    pub on_pad: BTreeSet<DUid>,
    /// Rules 36: aircraft whose lost line was said to the person, and since when each has stood
    /// on the ground at a base without one (ms).
    pub line_said: BTreeSet<DUid>,
    pub line_since: BTreeMap<DUid, i64>,
    /// Rules 28: why each vehicle that came down did (`pack`, `weather`, else its words), and why
    /// each one landed away did (`battery`, `failsafe`), fixed when it was raised.
    pub down_causes: BTreeMap<DUid, &'static str>,
    /// Rules 28 ([`fleetmesh_decide::STAND_DOWN_SCOPE_SINCE`]): when each came down (the engine's
    /// ms), so a second down of the same release or batch widens a stand-down; and the vehicles a
    /// hub's crew is inspecting, for which play and since when.
    pub down_at: BTreeMap<DUid, i64>,
    pub inspecting: BTreeMap<DUid, (u64, i64)>,
    pub landed_causes: BTreeMap<DUid, &'static str>,
    /// Rules 28: the plays whose time ran out, by their alert's id (adopted again from it), and the
    /// vehicles a person keeps stopped, their position suspect.
    pub expired_plays: BTreeMap<String, Play>,
    pub spoof_held: BTreeSet<DUid>,
    /// Rules 29: the tows on their way: when each brings its boat in (the engine's ms), and the
    /// alert it was called from.
    pub tows: BTreeMap<DUid, (i64, String)>,
}

/// Rules 26: the notional pack every platform here carries (crates/fleetmesh-standins battery.rs,
/// first-draft values): 12 Li-ion cells, 3.3 V empty to 4.15 V full, linear in the charge, and a
/// sag of 0.036 V an amp under load. What the gauge's charge implies the pack should read.
pub const PACK_CELLS: f64 = 12.0;
pub const PACK_CELL_EMPTY_V: f64 = 3.3;
pub const PACK_CELL_FULL_V: f64 = 4.15;
pub const PACK_SAG_V_PER_A: f64 = 0.036;
/// A pack that reads this much under what its gauge implies (0.1 V a cell: well past the gauge's
/// 1% steps and a cell's spread), for `PACK_LOW_S` together, holds less than its gauge says.
pub const PACK_LOW_V: f64 = 1.2;
pub const PACK_LOW_S: i64 = 10;
/// Rules 26: the visibility at a drop point under which the drop-time look cannot tell whether it is
/// clear (a camera looking down from the hover at 20 to 40 m and round the point: a judgement).
pub const DROP_LOOK_MIN_VIS_M: f64 = 150.0;
/// Rules 29: what a drop point keeps from a person's closure's edge beyond an aircraft's geofence
/// buffer before it is held back with the closure, m: the fix's accuracy the geofence rule adds to
/// its buffer (a judgement, as the planner's margin).
pub const CLOSURE_DROP_MARGIN_M: f64 = 10.0;

/// Rules 28: what a person may send with an alert's control: a note, and for a courier the parcels
/// of the pattern it takes (none: the alert's own).
#[derive(Debug, Default, serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ControlBody {
    #[serde(default)]
    pub note: Option<String>,
    #[serde(default)]
    pub parcels: Vec<String>,
}

/// An alert id as one segment of a request's path: `#` (a revised outage's `hub:<hub>#<n>`, a
/// round), `%`, `/`, `?` and spaces escaped, so the id reaches the bridge whole (under rules 27 the
/// `#` cut the path and an ack of a revised outage answered 404).
/// Rules 28: why an alert cleared when nothing that withdrew it said so: as its kind says.
fn cleared_by_kind(kind: &str, issue: bool) -> &'static str {
    match kind {
        "lost_link" | "silent_long" => "the vehicle is heard again, or its loss is confirmed",
        "may_be_running" | "ack_timeout" | "task_failed" | "left_task" | "not_moving" => "its order moved on (done, replaced or ended)",
        "damaged" => "the vehicle no longer reports damage",
        _ if issue => "automation withdrew it: its cause ended, or its time to show passed",
        _ => "its condition ended",
    }
}

/// Rules 28: a control an alert offers that acts on what it is about
/// (`POST /api/alerts/{id}/{control}`).
fn alert_control(alert: &str, control: &str, label: String, why: &str) -> Value {
    json!({ "id": control, "label": label, "why": why, "method": "POST", "path": format!("/api/alerts/{}/{control}", path_segment(alert)), "body": {} })
}

pub fn path_segment(id: &str) -> String {
    let mut out = String::with_capacity(id.len());
    for c in id.chars() {
        match c {
            '#' => out.push_str("%23"),
            '%' => out.push_str("%25"),
            '/' => out.push_str("%2F"),
            '?' => out.push_str("%3F"),
            ' ' => out.push_str("%20"),
            c => out.push(c),
        }
    }
    out
}

/// What the gauge's charge (%) implies the notional pack reads under `amps`, V.
pub fn pack_v_expected(pct: f64, amps: f64) -> f64 {
    PACK_CELLS * (PACK_CELL_EMPTY_V + (PACK_CELL_FULL_V - PACK_CELL_EMPTY_V) * (pct / 100.0).clamp(0.0, 1.0)) - amps.max(0.0) * PACK_SAG_V_PER_A
}

/// What a vehicle that came down says of its cause, from its own words and its gauge: `motor` (a
/// thrust loss or a parachute: a motor or a propeller), `disarmed_aloft` (its motors stopped in the
/// air with no loss of thrust: its software believed it had landed), `impact` (its crash check:
/// it struck something or fell), or `unknown`.
pub fn down_cause(how: Option<&str>) -> &'static str {
    match how {
        Some(h) if h.contains("thrust") || h.contains("parachute") => "motor",
        Some(h) if h.contains("motors stopped") => "disarmed_aloft",
        Some(h) if h.contains("crash") => "impact",
        _ => "unknown",
    }
}

impl Decision {
    /// Rules 28 ([`fleetmesh_decide::DOWN_EVIDENCE_SINCE`]): why a vehicle came down, from the
    /// evidence before its own words: `pack` (its battery failsafe acted, or its pack read low for
    /// its gauge), `weather` (the gust where it came down, as the bridge's own weather reads it now,
    /// over the soft limit of its platform: the upsets begin there), else its words
    /// ([`down_cause`]). Fixed when it is raised.
    pub(super) fn classify_down(&self, uid: &DUid, d: &crate::vehicle::DamageReport) -> &'static str {
        let pack = self.battery_failsafe(uid) || {
            let rt = self.rt();
            rt.controls.pack_raised.contains(uid) || rt.controls.pack_low.contains_key(uid)
        };
        if pack {
            return "pack";
        }
        let gusty = d.at.and_then(|(lat, lon)| {
            let gust = self.weather_point_json(lat, lon)?["gust_mps"].as_f64()?;
            let b = bridge_uid(uid)?;
            let platform = self.world.vehicles().into_iter().find(|c| c.uid == b)?.read(|v| v.identity.as_ref().and_then(|i| i.str("platform")).map(str::to_string))?;
            let facts = self.catalog.get(&platform)?;
            let soft = fleetmesh_decide::delivery_rules::weather_limits(&self.rules.delivery_rules(), facts, facts.autopilot?).gust_soft_mps?;
            Some(gust > soft)
        });
        if gusty == Some(true) {
            return "weather";
        }
        down_cause(d.how)
    }

    /// Rules 28: why an alert about `id`'s subject is withdrawn, for its `cleared` record.
    pub(super) fn note_cleared(&self, id: &str, why: String) {
        if self.rules.alert_controls() {
            self.rt().controls.clear_why.insert(super::alerts::subject(id).to_string(), why);
        }
    }

    /// Rules 25.
    pub(super) fn r25(&self) -> bool {
        self.rules.at_least(fleetmesh_decide::FAULT_DECISIONS_SINCE)
    }

    /// A hub's name for a sentence (its id when it has none).
    pub(super) fn hub_name(&self, hub: &str) -> String {
        self.places.hubs.get(hub).map(|h| h.name.clone()).filter(|n| !n.is_empty()).unwrap_or_else(|| hub.to_string())
    }

    /// A vehicle's callsign for a sentence (its uid when it has none).
    pub(super) fn callsign_of(&self, uid: &DUid) -> String {
        bridge_uid(uid)
            .and_then(|b| self.world.vehicles().into_iter().find(|c| c.uid == b))
            .and_then(|c| super::alerts::callsign(&c))
            .unwrap_or_else(|| format!("vehicle {uid}"))
    }

    /// A vehicle's platform, software release and pack batch, from the fleet file (the last two
    /// only where it names them).
    pub(super) fn roster_of(&self, uid: &DUid) -> (Option<String>, Option<String>, Option<String>) {
        let Some(b) = bridge_uid(uid) else { return (None, None, None) };
        let m = self.world.manifest();
        let id = m.identities.get(&b);
        let extra = m.extras.get(&b);
        (
            id.and_then(|i| i.str("platform")).map(str::to_string),
            extra.and_then(|e| e.release.clone()),
            extra.and_then(|e| e.batch.clone()),
        )
    }

    /// The vehicles of one platform with one release or batch (either left out: any).
    pub(super) fn roster_match(&self, platform: Option<&str>, release: Option<&str>, batch: Option<&str>) -> Vec<DUid> {
        self.roster_match_packs(platform, release, batch, None)
    }

    /// Rules 26: a vehicle's pack batch, from the fleet file where it names one.
    pub(super) fn pack_batch_of(&self, uid: &DUid) -> Option<String> {
        let b = bridge_uid(uid)?;
        self.world.manifest().extras.get(&b).and_then(|e| e.pack_batch.clone())
    }

    /// [`Decision::roster_match`], and (rules 26) of one pack batch.
    pub(super) fn roster_match_packs(&self, platform: Option<&str>, release: Option<&str>, batch: Option<&str>, packs: Option<&str>) -> Vec<DUid> {
        let m = self.world.manifest();
        let mut out: Vec<DUid> = m
            .identities
            .iter()
            .filter(|(u, i)| {
                let e = m.extras.get(*u);
                platform.is_none_or(|p| i.str("platform") == Some(p))
                    && release.is_none_or(|r| e.and_then(|e| e.release.as_deref()) == Some(r))
                    && batch.is_none_or(|b| e.and_then(|e| e.batch.as_deref()) == Some(b))
                    && packs.is_none_or(|b| e.and_then(|e| e.pack_batch.as_deref()) == Some(b))
            })
            .map(|(u, _)| duid(*u))
            .collect();
        out.sort();
        out
    }

    // ---- each second ----------------------------------------------------------------------

    /// Rules 25: each second, after the disruptions: closures into and out of the area set, diverts
    /// that ended, deliveries by courier, the weather at each hub against its hard limits, land-now
    /// cards a vehicle's own landing made moot, and vehicles held short that may go on.
    pub(super) async fn controls_step(&self, now: Time) {
        if !self.r25() {
            return;
        }
        self.sync_closures(now);
        self.end_diverts();
        self.sweep_diverts(now);
        // rules 28: a card held short of an area whose vehicle a recall took home closes
        if self.rules.alert_controls() {
            self.settle_keepout_cards();
        }
        self.step_couriers(now);
        self.watch_hub_weather(now);
        self.moot_landings();
        self.release_held_short(now);
        if self.rules.fault_evidence() {
            self.watch_packs(now);
            self.watch_landings(now);
        }
    }

    // ---- rules 26: the evidence faults leave ------------------------------------------------

    /// Rules 26: a pack that reads low for the charge its gauge claims, for long enough, is put to
    /// the person once (`pack_suspect`), naming its pack batch: its gauge still says it has charge,
    /// and its battery failsafe will act on the voltage, wherever it is then.
    fn watch_packs(&self, now: Time) {
        let cells = self.world.vehicles();
        for cell in cells {
            let uid = duid(cell.uid);
            if self.rt().controls.pack_raised.contains(&uid) {
                continue;
            }
            let (pct, v, a, damaged) = cell.read(|x| (x.battery_pct, x.battery_v, x.battery_a, x.damage.is_some_and(|d| d.mobility)));
            let (Some(pct), Some(v)) = (pct, v) else { continue };
            let expected = pack_v_expected(f64::from(pct), a.unwrap_or(0.0));
            if damaged || expected - v < PACK_LOW_V {
                self.rt().controls.pack_low.remove(&uid);
                continue;
            }
            let since = *self.rt().controls.pack_low.entry(uid.clone()).or_insert(now.0);
            if now.0 - since < PACK_LOW_S * 1000 {
                continue;
            }
            {
                let mut rt = self.rt();
                rt.controls.pack_raised.insert(uid.clone());
                let batch = self.pack_batch_of(&uid);
                rt.controls.pack_raised_at.insert(uid.clone(), (batch, now.0));
            }
            let name = self.callsign_of(&uid);
            let batch = self.pack_batch_of(&uid);
            let of = batch.as_ref().map_or(String::new(), |b| format!(" (pack batch {b})"));
            let others = batch.as_ref().map_or(0, |b| self.roster_match_packs(None, None, None, Some(b)).len().saturating_sub(1));
            let held = ((v / PACK_CELLS - PACK_CELL_EMPTY_V) / (PACK_CELL_FULL_V - PACK_CELL_EMPTY_V) * 100.0).clamp(0.0, 100.0);
            self.raise(
                format!("pack:{uid}"),
                super::delivery_rt::Issue {
                    kind: "pack_suspect",
                    uid: Some(uid.clone()),
                    problem: format!(
                        "{name}'s pack{of} reads {v:.1} V where its gauge ({pct}%) implies about {expected:.1} V: it holds less than its gauge says, nearer {held:.0}% by its voltage"
                    ),
                    did: "nothing yet: its gauge still shows charge, so its energy checks pass; its own battery failsafe will act on the voltage (home, or a landing where it is)".into(),
                    recommend: match &batch {
                        // rules 31: the batch only on evidence about it
                        Some(b) if self.rules.carrier_evidence() => match self.carrier_evidence(&uid, super::inspection::Carrier::Packs, now) {
                            Some(ev) => format!("{ev}: pull pack batch {b} (its vehicles in for packs from outside it, those out to the nearest hub)"),
                            None => format!("bring {name} in for a pack from outside batch {b}: one weak pack is no pattern of its batch yet"),
                        },
                        Some(b) if others > 0 => format!("pull pack batch {b} from service (stand down the {} vehicles carrying it, those out brought home) until its packs are checked against their gauges", others + 1),
                        Some(b) => format!("pull pack batch {b} from service and bring {name} home on the charge it truly has"),
                        None => format!("bring {name} home on the charge it truly has and have its pack checked"),
                    },
                    at_wall_s: crate::clock::wall(),
                    until_ms: None,
                    intent: None,
                    track_ids: Vec::new(),
                },
            );
            self.log_delivery(
                "pack",
                Some(&uid),
                None,
                &format!("{name}'s pack{of} reads {v:.1} V against {expected:.1} V for its gauge's {pct}%"),
                json!({ "voltage_v": (v * 100.0).round() / 100.0, "expected_v": (expected * 100.0).round() / 100.0, "gauge_pct": pct, "pack_batch": batch }),
            );
        }
    }

    /// Rules 26: a vehicle its own failsafe set down away from a hub is the person's
    /// (`landed_away`) whatever put it down, a battery failsafe too (under rules 25 a vehicle
    /// whose battery failsafe acted had no job of the dispatcher's, so nothing raised it); and one
    /// a crew has brought back to a hub waits no more: what it carried is at that hub again, not a
    /// try.
    fn watch_landings(&self, now: Time) {
        for cell in self.world.vehicles() {
            let uid = duid(cell.uid);
            let r28 = self.rules.down_evidence();
            let own_state = self.rules.landed_state();
            let wall = crate::clock::wall();
            let (pos, known, airborne, flying, landing, damaged, armed) = cell.read(|v| {
                (v.pos, v.alt_rel.is_some(), up_for_landings(v, own_state, wall), v.kind.is_some_and(|k| k.flying()),
                 v.mode.as_deref().is_some_and(|m| m.eq_ignore_ascii_case("LAND")), v.damage.is_some_and(|d| d.mobility) || (r28 && v.emergency_since.is_some()),
                 v.armed)
            });
            // rules 30: one disarmed off a hub is down there whatever its mode (a failsafe that
            // landed it may have been followed by an order as it touched down)
            let landing = landing || (self.rules.landed_away_any() && !armed);
            let Some((lat, lon)) = pos else { continue };
            // one the person sent on from there waits no more once it has flown
            if airborne {
                self.rt().controls.released.remove(&uid);
            }
            // one seen on the ground before its damage report came in (it lost power on its
            // failsafe's descent): vehicle_down's now, its landed_away card withdrawn
            if damaged && self.rt().controls.landed.remove(&uid) {
                self.rt().issues.remove(&format!("landed:{uid}"));
                continue;
            }
            if !flying || !known || airborne || damaged {
                continue;
            }
            let at = LonLat::new(lon, lat);
            let hub = self.landing_hub(at);
            // still where it landed (waiting for the person, or sent on and not yet flown)
            let waiting = {
                let rt = self.rt();
                rt.controls.landed.contains(&uid) || rt.controls.released.contains(&uid)
            };
            match (waiting, hub) {
                (true, Some(hub)) => self.brought_back(&uid, &hub, now),
                (false, None) if landing => {
                    let at_zone = self.places.drop_zones.values().any(|z| haversine_m(at, z.at()) <= z.radius_m + 30.0);
                    if at_zone {
                        continue;
                    }
                    let parcel = self.rt().parcels.values().find(|p| p.vehicle.as_ref() == Some(&uid) && p.state == PState::Loaded).map(|p| p.spec.id.clone());
                    self.landed_away_now(&uid, parcel.as_deref(), now);
                }
                _ => {}
            }
        }
    }

    /// The hub whose landing zone `at` lies in, for a landing: from rules 30
    /// ([`fleetmesh_decide::LANDED_AWAY_ANY_SINCE`]) within its radius and [`AT_HUB_MARGIN_M`], the
    /// measures' own bound; before, within 1.5 times its radius and 30 m.
    pub(super) fn landing_hub(&self, at: LonLat) -> Option<String> {
        let one = self.rules.landed_away_any();
        self.places
            .hubs
            .values()
            .find(|h| haversine_m(at, h.at()) <= if one { h.radius_m + AT_HUB_MARGIN_M } else { h.radius_m * 1.5 + 30.0 })
            .map(|h| h.id.clone())
    }

    /// Rules 26: a vehicle that waited away from a hub is at one again (a crew brought it back): it
    /// waits no more, its alert is withdrawn and what it carried is at that hub again, offered
    /// again at once (not a try).
    fn brought_back(&self, uid: &DUid, hub: &str, now: Time) {
        let parcel = {
            let mut rt = self.rt();
            rt.controls.landed.remove(uid);
            rt.controls.released.remove(uid);
            rt.issues.remove(&format!("landed:{uid}"));
            rt.jobs.remove(uid);
            let p = rt.parcels.values().find(|p| p.vehicle.as_ref() == Some(uid) && p.state == PState::Loaded).map(|p| p.spec.id.clone());
            if let Some(p) = &p {
                rt.energy_home.insert(p.clone());
            }
            p
        };
        let name = self.callsign_of(uid);
        if let Some(p) = &parcel {
            self.parcel_back(p, Some(hub), now, &format!("brought back with {name} by a crew"));
        }
        self.log_delivery("vehicle", Some(uid), parcel.as_deref(), &format!("{name} is back at {} (a crew brought it in): it may fly again", self.hub_name(hub)), json!({ "back": hub }));
    }

    /// The closures in force in the area set, and no other.
    fn sync_closures(&self, now: Time) {
        let plays: BTreeMap<u64, Play> = self.plays_in_force().into_iter().filter(|p| p.kind == PlayKind::Closure).map(|p| (p.id, p)).collect();
        let have: Vec<(u64, String)> = self.rt().controls.closures.iter().map(|(k, v)| (*k, v.clone())).collect();
        for (id, aid) in have.iter().filter(|(id, _)| !plays.contains_key(id)) {
            {
                let mut set = self.areas.write().unwrap_or_else(|e| e.into_inner());
                set.areas.retain(|a| &a.id != aid);
            }
            let mut rt = self.rt();
            rt.restrictions.retain(|(x, _, _)| x != aid);
            rt.keepout_held.retain(|(x, _)| x != aid);
            let prefix = format!("keepout:{aid}:");
            rt.issues.retain(|k, _| !k.starts_with(&prefix));
            rt.controls.closures.remove(id);
            drop(rt);
            self.log_delivery("closure", None, None, &format!("closure {aid} lifted: routes may cross it again"), json!({ "play": id, "area": aid, "phase": "end" }));
        }
        for (id, p) in plays.iter().filter(|(id, _)| !have.iter().any(|(h, _)| h == *id)) {
            let Some(a) = &p.area else { continue };
            let aid = format!("closure-{id}");
            let name = a.name.clone().unwrap_or_else(|| format!("a closure by {}", p.by));
            let ring = super::disruptions::ring_of(a.lat, a.lon, a.radius_m);
            match super::disruptions::restriction_area(&aid, &name, "no_go", &ring, now, None) {
                Ok(area) => {
                    {
                        let mut set = self.areas.write().unwrap_or_else(|e| e.into_inner());
                        set.areas.retain(|x| x.id != aid);
                        set.areas.push(area.clone());
                    }
                    let mut rt = self.rt();
                    rt.restrictions.push((aid.clone(), name.clone(), area));
                    rt.controls.closures.insert(*id, aid.clone());
                    drop(rt);
                    self.log_delivery(
                        "closure",
                        None,
                        None,
                        &format!("{name}: closed {:.0} m round {:.5},{:.5} by {}: routes are planned round it", a.radius_m, a.lat, a.lon, p.by),
                        json!({ "play": id, "area": aid, "phase": "start", "circle": { "lat": a.lat, "lon": a.lon, "radius_m": a.radius_m } }),
                    );
                }
                Err(e) => eprintln!("controls: closure {id}: {e}"),
            }
        }
    }

    /// The vehicles a stand-down in force names.
    pub(super) fn stood_down(&self) -> BTreeSet<DUid> {
        if !self.r25() {
            return BTreeSet::new();
        }
        let mut out: BTreeSet<DUid> = self.plays_in_force().into_iter().filter(|p| p.kind == PlayKind::StandDown).flat_map(|p| p.uids).collect();
        // rules 28: a vehicle a person keeps stopped, its position suspect, takes no trip either
        if self.rules.alert_controls() {
            out.extend(self.rt().controls.spoof_held.iter().cloned());
        }
        out
    }

    /// A play of rules 25 adopted: it acts at once.
    pub(super) fn apply_control(&self, play: &Play) {
        let now = self.clock.now();
        match play.kind {
            PlayKind::Closure => self.sync_closures(now),
            PlayKind::StandDown => {
                // the dispatcher withdraws its own held orders for the vehicles it names (not a try)
                let jobs: Vec<(DUid, fleetmesh_decide::IntentId, Option<String>)> = self
                    .rt()
                    .jobs
                    .iter()
                    .filter(|(u, j)| play.uids.contains(u) && matches!(j.stage, Stage::Pickup | Stage::Deliver))
                    .filter_map(|(u, j)| j.intent.map(|i| (u.clone(), i, j.parcel.clone())))
                    .collect();
                let reason = format!("play {} by {}: {} stood down until inspected", play.id, play.by, play.scope.as_deref().unwrap_or("the vehicle"));
                for (uid, id, parcel) in jobs {
                    if self.agent_withdraw(&AgentId::new(DISPATCHER), id.0, &reason, Some("pending_approval")).is_ok() {
                        if let Some(j) = self.rt().jobs.get_mut(&uid) {
                            j.by_play = true;
                        }
                        self.log_delivery("withdrawn", Some(&uid), parcel.as_deref(), &format!("{id} withdrawn: {reason}"), json!({ "intent": id.0, "play": play.id }));
                    }
                }
            }
            PlayKind::Divert => {
                let Some(to) = play.to.clone() else { return };
                self.diverts.lock().unwrap_or_else(|e| e.into_inner()).insert(play.id, (play.hub.clone(), to.clone()));
                self.divert_parcels(&play.hub, &to, play, None, now);
            }
            _ => {}
        }
    }

    /// Diverts no longer in force: the vehicles go back to their own base.
    fn end_diverts(&self) {
        let live: BTreeSet<u64> = self.plays_in_force().into_iter().filter(|p| p.kind == PlayKind::Divert).map(|p| p.id).collect();
        self.diverts.lock().unwrap_or_else(|e| e.into_inner()).retain(|k, _| live.contains(k));
    }

    /// The hub a divert in force sends `hub`'s parcels and vehicles to.
    pub(super) fn diverted_to(&self, hub: &str) -> Option<(u64, String)> {
        self.diverts.lock().unwrap_or_else(|e| e.into_inner()).iter().find(|(_, (from, _))| from == hub).map(|(id, (_, to))| (*id, to.clone()))
    }

    /// Rules 25: the base a divert gives a vehicle based at its hub, while it stands.
    pub(super) fn rebased(&self, home: Option<String>) -> Option<String> {
        let h = home?;
        match self.diverted_to(&h) {
            Some((_, to)) if to != "courier" && self.places.hubs.contains_key(&to) => Some(to),
            _ => Some(h),
        }
    }

    /// The waiting parcels at `hub` (those named, or all) go `to` another hub by van or to couriers.
    fn divert_parcels(&self, hub: &str, to: &str, play: &Play, only: Option<&[String]>, now: Time) {
        let moving: Vec<ParcelSpec> = {
            let rt = self.rt();
            rt.parcels
                .values()
                .filter(|p| p.spec.from == hub && p.state == PState::Ready && p.vehicle.is_none())
                .filter(|p| only.is_none_or(|o| o.contains(&p.spec.id)))
                .map(|p| p.spec.clone())
                .collect()
        };
        let from_at = self.places.hubs.get(hub).map(|h| h.at());
        // rules 28: the parcels one sweep moves by van ride one trip, named and counted. From rules
        // 30 one van shuttles between two hubs: a trip opens with its first parcel and loads for
        // half the van's handling (the other half is at the far end); a parcel put on it while it
        // loads rides it, ready with its first; one after waits for the next, which opens no sooner
        // than van_gather_s after the last opened
        let (gather_s, load_s) = {
            let c = self.lock().engine.policy().couriers.clone().unwrap_or_default();
            (c.van_gather_s.unwrap_or(fleetmesh_decide::policy::VAN_GATHER_DEFAULT_S), c.van_handling_s / 2.0)
        };
        let van_trip = (self.rules.courier_times() && to != "courier" && !moving.is_empty()).then(|| {
            let mut rt = self.rt();
            let key = (hub.to_string(), to.to_string());
            if self.rules.at_least(fleetmesh_decide::VAN_GATHER_SINCE) {
                let (gather_ms, load_ms) = ((gather_s * 1000.0) as i64, (load_s * 1000.0) as i64);
                let (trip, opens) = match rt.controls.vans.get(&key).cloned() {
                    Some((trip, opens)) if now.0 < opens + load_ms => (trip, opens),
                    Some((_, opens)) => {
                        rt.controls.van_trips += 1;
                        (format!("van-{}", rt.controls.van_trips), now.0.max(opens + gather_ms))
                    }
                    None => {
                        rt.controls.van_trips += 1;
                        (format!("van-{}", rt.controls.van_trips), now.0)
                    }
                };
                rt.controls.vans.insert(key, (trip.clone(), opens));
                (trip, moving.len(), opens)
            } else {
                rt.controls.van_trips += 1;
                (format!("van-{}", rt.controls.van_trips), moving.len(), now.0)
            }
        });
        for spec in moving {
            if to == "courier" {
                self.to_courier(&spec, hub, &format!("by play {}", play.id), json!({ "play": play.id }), now);
            } else {
                let d = match (from_at, self.places.hubs.get(to).map(|h| h.at())) {
                    (Some(a), Some(b)) => haversine_m(a, b),
                    _ => 2_000.0,
                };
                // rules 30: ready with its trip (one loading already, or one that opens later)
                let wait_s = van_trip.as_ref().map_or(0.0, |(_, _, opens)| (opens - now.0) as f64 / 1000.0);
                let drive_s = (wait_s + self.van_s(d)).max(0.0);
                {
                    let mut rt = self.rt();
                    if let Some(r) = rt.parcels.get_mut(&spec.id) {
                        r.spec.from = to.to_string();
                        r.not_before_ms = now.0 + (drive_s * 1000.0) as i64;
                    }
                }
                self.log_delivery(
                    "parcel",
                    None,
                    Some(&spec.id),
                    &format!("parcel {} moved by van from {} to {} by play {}: ready there in about {:.0} min", spec.id, self.hub_name(hub), self.hub_name(to), play.id, drive_s / 60.0),
                    match &van_trip {
                        Some((trip, n, _)) if self.rules.at_least(fleetmesh_decide::VAN_GATHER_SINCE) => {
                            json!({ "state": "diverted", "play": play.id, "from": hub, "to": to, "ready_in_s": drive_s.round(), "by": "van", "trip": trip, "trip_parcels": n, "distance_m": d.round(), "van_wait_s": wait_s.max(0.0).round() })
                        }
                        Some((trip, n, _)) => json!({ "state": "diverted", "play": play.id, "from": hub, "to": to, "ready_in_s": drive_s.round(), "by": "van", "trip": trip, "trip_parcels": n, "distance_m": d.round() }),
                        None => json!({ "state": "diverted", "play": play.id, "from": hub, "to": to, "ready_in_s": drive_s.round() }),
                    },
                );
            }
        }
    }

    /// A parcel waiting at `hub` handed to a ground courier (`how` in words, `extra` the record's
    /// own fields): delivered after the courier's handoff and ride, logged as a `parcel` event of
    /// state `courier` with its trip (one courier trip each).
    pub(super) fn to_courier(&self, spec: &ParcelSpec, hub: &str, how: &str, extra: Value, now: Time) {
        // rules 33: where the hub has a courier base, the courier is one of its vehicles
        if let Some(base) = self.courier_base(hub) {
            self.to_courier_base(spec, &base, "person", how, extra, now);
            return;
        }
        let from_at = self.places.hubs.get(hub).map(|h| h.at());
        let zone = self.places.drop_zones.get(&spec.to).map(|z| z.at());
        let d = match (from_at, zone) {
            (Some(a), Some(b)) => haversine_m(a, b),
            _ => 2_000.0,
        };
        let eta_s = self.courier_s(d);
        {
            let mut rt = self.rt();
            if let Some(r) = rt.parcels.get_mut(&spec.id) {
                r.state = PState::Assigned;
                r.assigned_ms = Some(now.0);
            }
            rt.controls.couriers.insert(spec.id.clone(), now.0 + (eta_s * 1000.0) as i64);
        }
        let mut data = json!({ "state": "courier", "eta_s": eta_s.round(), "from": hub, "to": spec.to, "distance_m": d.round(), "trips": 1 });
        if let (Some(o), Value::Object(e)) = (data.as_object_mut(), extra) {
            o.extend(e);
        }
        self.log_delivery(
            "parcel",
            None,
            Some(&spec.id),
            &format!("parcel {} handed to a ground courier at {} {how}: delivered in about {:.0} min", spec.id, self.hub_name(hub), eta_s / 60.0),
            data,
        );
        // rules 28: one at risk is not at risk any more
        self.clear_at_risk(&spec.id, "handed to a ground courier");
    }

    /// Rules 33 ([`fleetmesh_decide::COURIER_BASES_SINCE`]): the courier base of `hub`, if the
    /// scenario names one (`[couriers] bases`).
    pub(super) fn courier_base(&self, hub: &str) -> Option<String> {
        if !self.rules.courier_bases() {
            return None;
        }
        self.rt().scenario.as_ref()?.couriers.as_ref()?.bases.get(hub).cloned()
    }

    /// Rules 33: a parcel of a base goes to that base's couriers (`base`): it is a parcel of the
    /// courier base from now, offered to a courier's vehicle once one has accepted it and come to
    /// the counter (the policy's `[couriers] pickup_s`), never moved again. Logged as a `parcel`
    /// event of state `courier` (one courier's fee, as the timer's hand-over is) with `by`
    /// `vehicle`, the base, why (`reason`: `person`, `address`, `payload`, `outage`, `ground_stop`,
    /// `weather`, `returned`, `waited`, `held` or `given_up`) and the time the policy gives a courier for the trip.
    pub(super) fn to_courier_base(&self, spec: &ParcelSpec, base: &str, reason: &str, words: &str, extra: Value, now: Time) {
        let from = spec.from.clone();
        let d = match (self.places.hubs.get(base).map(|h| h.at()), self.places.drop_zones.get(&spec.to).map(|z| z.at())) {
            (Some(a), Some(b)) => haversine_m(a, b),
            _ => 2_000.0,
        };
        let pickup_s = self.lock().engine.policy().couriers.clone().unwrap_or_default().pickup_s;
        let eta_s = self.courier_s(d);
        {
            let mut rt = self.rt();
            rt.moved_parcels.insert(spec.id.clone());
            if let Some(r) = rt.parcels.get_mut(&spec.id) {
                r.spec.from = base.to_string();
                r.vehicle = None;
                r.not_before_ms = now.0 + (pickup_s * 1000.0) as i64;
            }
        }
        let mut data = json!({ "state": "courier", "by": "vehicle", "base": base, "from": from, "to": spec.to, "reason": reason, "why": words, "pickup_s": pickup_s.round(), "eta_s": eta_s.round(), "distance_m": d.round(), "trips": 1 });
        if let (Some(o), Value::Object(e)) = (data.as_object_mut(), extra) {
            o.extend(e);
        }
        self.log_delivery(
            "parcel",
            None,
            Some(&spec.id),
            &format!("parcel {} goes by courier from {} ({words}): a courier collects it in about {:.0} min", spec.id, self.hub_name(base), pickup_s / 60.0),
            data,
        );
        self.clear_at_risk(&spec.id, "handed to a courier");
    }

    /// Rules 33: why an order arriving for `spec`'s base goes by courier instead, if the base has
    /// couriers and cannot take it: (the courier base, the reason, in words). Its drop point is
    /// one the scenario serves by ground only; it is over what any aircraft based there carries
    /// with room; the base is out; or the base takes no orders (a ground stop, the weather past
    /// a hard limit). A closure over the base or the drop point declines it as before: no
    /// vehicle of anyone's goes there.
    pub(super) fn courier_at_intake(&self, spec: &ParcelSpec) -> Option<(String, &'static str, String)> {
        let base = self.courier_base(&spec.from)?;
        let ground_only = self.rt().scenario.as_ref().and_then(|s| s.couriers.as_ref()).is_some_and(|c| c.ground_only.contains(&spec.to));
        let hub = self.hub_name(&spec.from);
        if ground_only {
            return Some((base, "address", format!("{} is not served by air", spec.to)));
        }
        if let Some(room) = self.base_room_kg(&spec.from)
            && spec.mass_kg > room
        {
            return Some((base, "payload", format!("{} kg is over the {room:.2} kg an aircraft of {hub} carries with room", spec.mass_kg)));
        }
        if self.hubs_closed().contains(&spec.from) {
            return Some((base, "outage", format!("{hub} is out")));
        }
        match self.intake_refusal(spec) {
            Some((why, words)) if why != "closure" => Some((base, why, words)),
            _ => None,
        }
    }

    /// Rules 33: the parcel `p` and its base's courier base, where the scenario hands parcels over by
    /// itself (`[couriers] auto_after_s`) and `p` has not gone to a courier already: what takes a
    /// delivery automation gives up on rather than the parcel failing.
    pub(super) fn courier_for_given_up(&self, p: &str) -> Option<(ParcelSpec, String)> {
        if !self.rules.courier_bases() {
            return None;
        }
        let rt = self.rt();
        let c = rt.scenario.as_ref()?.couriers.as_ref()?;
        c.auto_after_s?;
        let spec = rt.parcels.get(p)?.spec.clone();
        let base = c.bases.get(&spec.from)?.clone();
        (!rt.moved_parcels.contains(p)).then_some((spec, base))
    }

    /// The most a vehicle based at `hub` carries within the payload rule's hold band in still air,
    /// kg (none: no vehicle based there has a payload limit).
    fn base_room_kg(&self, hub: &str) -> Option<f64> {
        let hold = self.rules.delivery_rules().payload.hold_frac;
        let mut most: Option<f64> = None;
        for c in self.world.vehicles() {
            if self.home_hub(&duid(c.uid), None).as_deref() != Some(hub) {
                continue;
            }
            let Some(p) = c.read(|v| v.identity.as_ref().and_then(|i| i.str("platform")).map(str::to_string)) else { continue };
            let max = self.catalog.get(&p).and_then(|f| f.payload_kg)?;
            most = Some(most.map_or(max * hold, |m: f64| m.max(max * hold)));
        }
        most
    }

    /// Rules 33: the parcels waiting at a base with couriers that go to a courier by themselves,
    /// where the scenario says so (`[couriers] auto_after_s`): one that came back undelivered, one
    /// whose base is out or takes no orders now, and one that has waited that long with no vehicle.
    /// Once each.
    pub(super) fn courier_failover(&self, now: Time) {
        if !self.rules.courier_bases() {
            return;
        }
        let (after, waiting): (f64, Vec<(ParcelSpec, u32, f64)>) = {
            let rt = self.rt();
            let Some(c) = rt.scenario.as_ref().and_then(|s| s.couriers.as_ref()) else { return };
            let Some(after) = c.auto_after_s else { return };
            let el = self.elapsed(&rt, now);
            let waiting = rt
                .parcels
                .values()
                .filter(|p| p.state == PState::Ready && p.vehicle.is_none() && c.bases.contains_key(&p.spec.from) && !rt.moved_parcels.contains(&p.spec.id))
                .map(|p| (p.spec.clone(), p.returns, el - p.spec.ready_s))
                .collect();
            (after, waiting)
        };
        let closed = self.hubs_closed();
        for (spec, returns, waited_s) in waiting {
            let Some(base) = self.courier_base(&spec.from) else { continue };
            let hub = self.hub_name(&spec.from);
            let (reason, words) = if returns > 0 {
                ("returned", format!("it came back to {hub} undelivered"))
            } else if closed.contains(&spec.from) {
                ("outage", format!("{hub} is out"))
            } else if let Some((why, words)) = self.intake_refusal(&spec).filter(|(why, _)| *why != "closure") {
                (why, words)
            } else if waited_s >= after {
                ("waited", format!("it has waited {:.0} min at {hub} with no vehicle", waited_s / 60.0))
            } else {
                continue;
            };
            self.to_courier_base(&spec, &base, reason, &words, json!({ "at": "failover", "waited_s": waited_s.round() }), now);
        }
        // one loaded on a vehicle that has not left: the base cannot fly it now (the weather), or
        // automation has waited out its holds for `auto_after_s` (a drop point not clear, the
        // gust there, the base's own sequencing): it is taken off and a courier has it
        let held: Vec<(fleetmesh_decide::Uid, ParcelSpec, f64, Vec<String>)> = {
            let rt = self.rt();
            rt.jobs
                .iter()
                .filter(|(_, j)| j.stage == Stage::Deliver && j.intent.is_none() && !j.by_play)
                .filter_map(|(uid, j)| {
                    let since = j.waiting_since_ms?;
                    let p = rt.parcels.get(j.parcel.as_ref()?)?;
                    (p.state == PState::Loaded && p.tries == 0 && !rt.moved_parcels.contains(&p.spec.id)).then(|| (uid.clone(), p.spec.clone(), (now.0 - since) as f64 / 1000.0, j.waiting_on.clone()))
                })
                .collect()
        };
        for (uid, spec, held_s, codes) in held {
            let Some(base) = self.courier_base(&spec.from) else { continue };
            if self.vehicle_hub(&uid).as_deref() != Some(spec.from.as_str()) {
                continue;
            }
            let hub = self.hub_name(&spec.from);
            let (reason, words) = if let Some((why, words)) = self.intake_refusal(&spec).filter(|(why, _)| *why != "closure") {
                (why, words)
            } else if held_s >= after {
                ("held", format!("{uid} has waited {:.0} min at {hub} with it aboard ({})", held_s / 60.0, codes.join(", ")))
            } else {
                continue;
            };
            {
                let mut rt = self.rt();
                if let Some(r) = rt.parcels.get_mut(&spec.id) {
                    r.state = PState::Ready;
                    r.vehicle = None;
                }
                rt.jobs.remove(&uid);
            }
            self.to_courier_base(&spec, &base, reason, &words, json!({ "at": "failover", "unloaded_from": uid, "held_s": held_s.round(), "codes": codes }), now);
        }
    }

    /// Parcels waiting at a hub a divert empties (one a recall brought back, one whose try ended
    /// there) go where it sends them.
    fn sweep_diverts(&self, now: Time) {
        let diverts: Vec<(u64, String, String)> = self.diverts.lock().unwrap_or_else(|e| e.into_inner()).iter().map(|(id, (f, t))| (*id, f.clone(), t.clone())).collect();
        if diverts.is_empty() {
            return;
        }
        let plays = self.plays_in_force();
        for (id, from, to) in diverts {
            let Some(play) = plays.iter().find(|p| p.id == id) else { continue };
            self.divert_parcels(&from, &to, play, None, now);
        }
    }

    /// Parcels that became ready at a hub a divert empties go where it sends them.
    pub(super) fn divert_arrivals(&self, released: &[String], now: Time) {
        let diverts: Vec<(u64, String, String)> = self.diverts.lock().unwrap_or_else(|e| e.into_inner()).iter().map(|(id, (f, t))| (*id, f.clone(), t.clone())).collect();
        if diverts.is_empty() {
            return;
        }
        let plays = self.plays_in_force();
        for (id, from, to) in diverts {
            let Some(play) = plays.iter().find(|p| p.id == id) else { continue };
            self.divert_parcels(&from, &to, play, Some(released), now);
        }
    }

    /// Deliveries by courier that are done.
    fn step_couriers(&self, now: Time) {
        let done: Vec<String> = self.rt().controls.couriers.iter().filter(|(_, t)| **t <= now.0).map(|(p, _)| p.clone()).collect();
        for p in done {
            {
                let mut rt = self.rt();
                rt.controls.couriers.remove(&p);
                if let Some(r) = rt.parcels.get_mut(&p) {
                    r.state = PState::Delivered;
                    r.delivered_ms = Some(now.0);
                }
                rt.delivered += 1;
            }
            self.log_delivery("parcel", None, Some(&p), &format!("parcel {p} delivered by a ground courier"), json!({ "state": "delivered", "by": "courier" }));
        }
    }

    // ---- intake ---------------------------------------------------------------------------

    /// Why an order arriving now for `spec` is declined at intake, if it is: (`ground_stop`,
    /// `weather` or `closure`, in words).
    pub(super) fn intake_refusal(&self, spec: &ParcelSpec) -> Option<(&'static str, String)> {
        let hub = self.hub_name(&spec.from);
        // a hub whose work a divert moves takes orders: they go where the divert sends them
        if self.diverted_to(&spec.from).is_some() {
            return None;
        }
        for p in self.plays_in_force() {
            if p.kind == PlayKind::GroundStop && p.hub == spec.from && !p.except_priority.is_some_and(|m| spec.priority >= m) {
                return Some(("ground_stop", format!("{hub} is under a ground stop: it takes no new orders")));
            }
        }
        if let Some(why) = self.hub_hard_weather(&spec.from) {
            return Some(("weather", format!("{hub} is closed to new orders: {why}")));
        }
        let at = |p: LonLat| self.rt().restrictions.iter().any(|(id, _, a)| id.starts_with("closure-") && a.contains(p));
        if let Some(h) = self.places.hubs.get(&spec.from)
            && at(h.at())
        {
            return Some(("closure", format!("{hub} is inside a closure")));
        }
        if let Some(z) = self.places.drop_zones.get(&spec.to)
            && at(z.at())
        {
            return Some(("closure", format!("its drop point {} is inside a closure", spec.to)));
        }
        // rules 29: or so near its edge that no route reaches it
        if self.closure_holding_drop(&spec.to).is_some() {
            return Some(("closure", format!("its drop point {} is within the geofence's buffer of a closure", spec.to)));
        }
        None
    }

    /// Rules 29 ([`fleetmesh_decide::CLOSURE_HOLDS_DROPS_SINCE`]): the play id of a person's closure
    /// that holds drop point `zone`: the drop inside it, or within an aircraft's geofence buffer and
    /// [`CLOSURE_DROP_MARGIN_M`] of its edge (no route reaches it while the closure stands).
    pub(super) fn closure_holding_drop(&self, zone: &str) -> Option<u64> {
        if !self.rules.closure_holds_drops() {
            return None;
        }
        let at = self.places.drop_zones.get(zone)?.at();
        let near = self.rules.delivery_rules().geofence.buffer_m.get(fleetmesh_decide::Domain::Air) + CLOSURE_DROP_MARGIN_M;
        let rt = self.rt();
        let aid = rt
            .restrictions
            .iter()
            .find(|(id, _, a)| id.starts_with("closure-") && (a.contains(at) || fleetmesh_decide::geo::boundary_distance(at, a) < near))
            .map(|(id, _, _)| id.clone())?;
        rt.controls.closures.iter().find(|(_, a)| **a == aid).map(|(id, _)| *id)
    }

    /// Rules 26: whether an order for `hub` waits for the person's decision on the hub's work rather
    /// than meet intake now: the weather is past a hard limit there and its `hub_weather` alert is
    /// open, neither acknowledged nor answered (a divert or a ground stop answers it, and intake
    /// reads those). Under rules 25 intake declined it at once, so what the person was about to
    /// decide (hand the hub's parcels to couriers) was decided for the orders arriving while they
    /// read the card, and how long the card took to reach them set how many.
    ///
    /// Rules 29 ([`fleetmesh_decide::WEATHER_ORDERS_WAIT_SINCE`]): it waits whatever the person
    /// answered while the hub's weather keeps it on the ground (past a hard limit, or under a ground
    /// stop that lifts itself when the weather clears, unless the stop lets its priority through),
    /// for at most [`INTAKE_WEATHER_WAIT_S`] after it was placed (`waited_s`); then intake meets it.
    pub(super) fn intake_waits(&self, spec: &ParcelSpec, waited_s: f64) -> bool {
        if self.rules.weather_orders_wait() {
            if waited_s >= INTAKE_WEATHER_WAIT_S || self.diverted_to(&spec.from).is_some() {
                return false;
            }
            let stopped = self.plays_in_force().into_iter().any(|p| {
                p.kind == PlayKind::GroundStop && p.hub == spec.from && p.lifts.is_some() && !p.except_priority.is_some_and(|m| spec.priority >= m)
            });
            return stopped || self.hub_hard_weather(&spec.from).is_some();
        }
        if !self.rules.fault_evidence() || self.diverted_to(&spec.from).is_some() || self.hub_hard_weather(&spec.from).is_none() {
            return false;
        }
        let id = format!("weather:{}", spec.from);
        let rt = self.rt();
        rt.issues.contains_key(&id) && !rt.controls.acked.contains_key(&id)
    }

    /// An order declined at intake: a lost sale, logged with its reason, with no commitment (no job).
    pub(super) fn decline_at_intake(&self, spec: &ParcelSpec, why: &'static str, words: &str, now: Time) {
        let would = {
            let rt = self.rt();
            rt.scenario.as_ref().and_then(|s| s.prices.as_ref()).and_then(|pr| self.job_event(pr, spec)).map(|(_, d)| d)
        };
        let at_s = self.scenario_s(now);
        {
            let mut rt = self.rt();
            if let Some(r) = rt.parcels.get_mut(&spec.id) {
                r.fail(TryEnd { stage: "intake", ended: "declined", codes: Vec::new(), detail: words.to_string(), vehicle: None, intent: None, at_s: (at_s * 10.0).round() / 10.0 });
            }
        }
        self.log_delivery(
            "parcel",
            None,
            Some(&spec.id),
            &format!("order {} declined at intake: {words}", spec.id),
            json!({ "state": "declined", "reason": why, "why": words, "from": spec.from, "to": spec.to, "priority": spec.priority, "would_be": would }),
        );
    }

    // ---- the weather at a hub against its hard limits -------------------------------------

    /// The strictest hard limits of the platforms based at `hub` (the visibility's highest
    /// minimum, the lowest wind, gust and rain).
    fn hub_hard_limits(&self, hub: &str) -> Option<fleetmesh_decide::delivery::WxLimits> {
        let rules = self.rules.delivery_rules();
        let mut seen = BTreeSet::new();
        let mut out: Option<fleetmesh_decide::delivery::WxLimits> = None;
        for c in self.world.vehicles() {
            if self.home_hub(&duid(c.uid), None).as_deref() != Some(hub) {
                continue;
            }
            let Some(p) = c.read(|v| v.identity.as_ref().and_then(|i| i.str("platform")).map(str::to_string)) else { continue };
            if !seen.insert(p.clone()) {
                continue;
            }
            let Some(facts) = self.catalog.get(&p) else { continue };
            let Some(ap) = facts.autopilot else { continue };
            let l = fleetmesh_decide::delivery_rules::weather_limits(&rules, facts, ap);
            let o = out.get_or_insert_with(Default::default);
            let min = |a: Option<f64>, b: Option<f64>| match (a, b) {
                (Some(x), Some(y)) => Some(x.min(y)),
                (x, y) => x.or(y),
            };
            let max = |a: Option<f64>, b: Option<f64>| match (a, b) {
                (Some(x), Some(y)) => Some(x.max(y)),
                (x, y) => x.or(y),
            };
            o.vis_hard_m = max(o.vis_hard_m, l.vis_hard_m);
            o.gust_hard_mps = min(o.gust_hard_mps, l.gust_hard_mps);
            o.wind_hard_mps = min(o.wind_hard_mps, l.wind_hard_mps);
            o.precip_hard_mmh = min(o.precip_hard_mmh, l.precip_hard_mmh);
            o.vis_soft_m = max(o.vis_soft_m, l.vis_soft_m);
            o.gust_soft_mps = min(o.gust_soft_mps, l.gust_soft_mps);
            o.wind_soft_mps = min(o.wind_soft_mps, l.wind_soft_mps);
            o.precip_soft_mmh = min(o.precip_soft_mmh, l.precip_soft_mmh);
        }
        out
    }

    /// The weather at `hub` past a hard limit of the platforms based there, in words, if it is.
    pub(super) fn hub_hard_weather(&self, hub: &str) -> Option<String> {
        let h = self.places.hubs.get(hub)?;
        let l = self.hub_hard_limits(hub)?;
        let w = self.weather_point_json(h.lat, h.lon)?;
        let mut why = Vec::new();
        if let (Some(v), Some(min)) = (w["visibility_m"].as_f64(), l.vis_hard_m)
            && v < min
        {
            why.push(format!("visibility {v:.0} m, under the {min:.0} m minimum"));
        }
        if let (Some(g), Some(max)) = (w["gust_mps"].as_f64(), l.gust_hard_mps)
            && g > max
        {
            why.push(format!("gusts {g:.1} m/s, over the {max:.0} m/s limit"));
        }
        let wind = w["wind_east_mps"].as_f64().zip(w["wind_north_mps"].as_f64()).map(|(e, n)| e.hypot(n));
        if let (Some(x), Some(max)) = (wind, l.wind_hard_mps)
            && x > max
        {
            why.push(format!("wind {x:.1} m/s, over the {max:.0} m/s limit"));
        }
        if let (Some(r), Some(max)) = (w["precipitation_mm"].as_f64(), l.precip_hard_mmh)
            && r > max
        {
            why.push(format!("rain {r:.1} mm/h, over the {max:.0} mm/h limit"));
        }
        (!why.is_empty()).then(|| why.join("; "))
    }

    /// Rules 27: which of `codes` the weather the checks read is past the soft limit for (the
    /// strictest of the platforms based at `hub`), in words, if any: what a play lifted by its
    /// codes waits out. The weather rule holds a departure on the worst fresh sample of the feed
    /// (the hubs, the open drop zones, the vehicles: delivery_rules.rs `weather`), not on the
    /// hub's own point, so the lift reads the same: a stop for fog lifted by the hub's clear sky
    /// ended in five minutes while every departure was still held for the fog elsewhere.
    pub(super) fn hub_marginal_weather(&self, hub: &str, codes: &[String]) -> Option<String> {
        let l = self.hub_hard_limits(hub)?;
        let now = fleetmesh_decide::Clock::now(&self.clock);
        let max_age_ms = (self.rules.delivery_rules().weather.max_age_s * 1000.0) as i64;
        let (wind, gust, vis, rain) = {
            let feed = self.feed();
            let fresh: Vec<&fleetmesh_decide::delivery::WxFact> = feed.weather.iter().filter(|w| now.ms_since(w.t) <= max_age_ms).collect();
            if fresh.is_empty() {
                // no picture: nothing says it cleared
                return Some("no fresh weather sample".into());
            }
            // rules 28: visibility where the hub's orders go (VIS_ALONG_ROUTE_SINCE): near the hub,
            // else the sample nearest it, as the rule reads it at the order's points
            let vis = match self.places.hubs.get(hub).filter(|_| self.rules.vis_along_route()) {
                None => fresh.iter().filter_map(|w| w.visibility_m).fold(f64::INFINITY, f64::min),
                Some(h) => {
                    let at = h.at();
                    let dist = |w: &fleetmesh_decide::delivery::WxFact| fleetmesh_decide::geo::haversine_m(at, w.at);
                    let near = fresh
                        .iter()
                        .filter(|w| dist(w) <= fleetmesh_decide::VIS_ALONG_M)
                        .filter_map(|w| w.visibility_m)
                        .fold(f64::INFINITY, f64::min);
                    if near.is_finite() {
                        near
                    } else {
                        fresh
                            .iter()
                            .filter(|w| w.visibility_m.is_some())
                            .min_by(|a, b| dist(a).total_cmp(&dist(b)))
                            .and_then(|w| w.visibility_m)
                            .unwrap_or(f64::INFINITY)
                    }
                }
            };
            (
                fresh.iter().map(|w| w.wind_mps()).fold(0.0, f64::max),
                fresh.iter().map(|w| w.gust_mps).fold(0.0, f64::max),
                vis,
                fresh.iter().filter_map(|w| w.precip_mmh).fold(0.0, f64::max),
            )
        };
        let has = |c: &str| codes.iter().any(|x| x == c);
        let mut why = Vec::new();
        if has("WX_VISIBILITY_MARGINAL")
            && let Some(min) = l.vis_soft_m
            && vis < min
        {
            why.push(format!("visibility {vis:.0} m, under {min:.0} m"));
        }
        if (has("WX_GUST_LIMIT_MARGINAL") || has("DZ_GUST_AT_ZONE"))
            && let Some(max) = l.gust_soft_mps
            && gust > max
        {
            why.push(format!("gusts {gust:.1} m/s, over {max:.1} m/s"));
        }
        if has("WX_WIND_LIMIT_MARGINAL")
            && let Some(max) = l.wind_soft_mps
            && wind > max
        {
            why.push(format!("wind {wind:.1} m/s, over {max:.1} m/s"));
        }
        if has("WX_PRECIP_MARGINAL")
            && let Some(max) = l.precip_soft_mmh
            && rain > max
        {
            why.push(format!("rain {rain:.1} mm/h, over {max:.1} mm/h"));
        }
        (!why.is_empty()).then(|| why.join("; "))
    }

    /// The person is told once while the weather at a hub is past a hard limit of its platforms:
    /// departures stop on their own (the weather rule refuses them), but those already out fly in
    /// it, and what is waiting cannot go by air.
    fn watch_hub_weather(&self, now: Time) {
        let hubs: Vec<String> = self.places.hubs.keys().cloned().collect();
        for hub in hubs {
            let id = format!("weather:{hub}");
            match self.hub_hard_weather(&hub) {
                Some(why) => {
                    if !self.rt().controls.weather_raised.insert(hub.clone()) {
                        continue;
                    }
                    let name = self.hub_name(&hub);
                    let (out, waiting, urgent) = {
                        let rt = self.rt();
                        let out = rt.jobs.iter().filter(|(_, j)| j.stage == Stage::Deliver).filter(|(_, j)| j.parcel.as_ref().and_then(|p| rt.parcels.get(p)).is_some_and(|r| r.spec.from == hub)).count();
                        let waiting: Vec<&super::delivery_rt::ParcelRec> = rt.parcels.values().filter(|p| p.spec.from == hub && p.state == PState::Ready && p.vehicle.is_none()).collect();
                        let urgent = waiting.iter().filter(|p| p.spec.priority >= 3 || p.job.as_ref().is_some_and(|j| j.cut_off)).count();
                        (out, waiting.len(), urgent)
                    };
                    self.raise(
                        id,
                        Issue {
                            kind: "hub_weather",
                            uid: None,
                            problem: format!("{why} at {name}: no drone may take off there"),
                            did: format!(
                                "departures from {name} stop on their own and new orders there {}; {out} drone(s) on deliveries from it are still out in it; {waiting} parcel(s) wait there, {urgent} with a commitment",
                                // rules 29: they wait for the weather before intake declines them
                                if let Some(base) = self.courier_base(&hub) {
                                    // rules 33: its couriers take them
                                    format!("go by courier from {}", self.hub_name(&base))
                                } else if self.rules.weather_orders_wait() {
                                    format!("wait up to {:.0} min for it, then are declined", INTAKE_WEATHER_WAIT_S / 60.0)
                                } else {
                                    "are declined".to_string()
                                }
                            ),
                            recommend: "bring the drones in the air home (a ground stop that lifts itself when it clears), and hand the parcels that cannot wait to ground couriers".into(),
                            at_wall_s: crate::clock::wall(),
                            until_ms: None,
                            intent: None,
                            track_ids: Vec::new(),
                        },
                    );
                }
                None => {
                    if self.rt().controls.weather_raised.remove(&hub) {
                        self.rt().issues.remove(&id);
                        self.log_delivery("hub", None, None, &format!("the weather at {} is back within its limits", self.hub_name(&hub)), json!({ "hub": hub, "weather": "within limits" }));
                    }
                }
            }
        }
        let _ = now;
    }

    // ---- vehicles that wait for the person ----------------------------------------------

    /// Rules 25: whether a vehicle's battery failsafe has acted (and no fresh pack has cleared it):
    /// the dispatcher gives it no order, its own failsafe brings it down or home.
    pub(super) fn battery_failsafe(&self, uid: &DUid) -> bool {
        if !self.r25() {
            return false;
        }
        let Some(b) = bridge_uid(uid) else { return false };
        self.world.vehicles().into_iter().find(|c| c.uid == b).is_some_and(|c| c.read(|v| v.battery_failsafe.is_some()))
    }

    /// Rules 36: what the vehicle's winch said when its line went (pulled off or abandoned), until
    /// it says a line is loaded.
    pub(super) fn line_lost(&self, uid: &DUid) -> Option<String> {
        if !self.rules.tether() {
            return None;
        }
        let b = bridge_uid(uid)?;
        self.world.vehicles().into_iter().find(|c| c.uid == b).and_then(|c| c.read(|v| v.line_lost.clone()))
    }

    /// Rules 34: whether the vehicle said a motor failed and it landed under control.
    pub(super) fn motor_failed(&self, uid: &DUid) -> bool {
        if !self.rules.nest_aircraft() {
            return false;
        }
        let Some(b) = bridge_uid(uid) else { return false };
        self.world.vehicles().into_iter().find(|c| c.uid == b).is_some_and(|c| c.read(|v| v.motor_failed.is_some()))
    }

    /// Rules 26: whether the drop point of the parcel a vehicle carries is inside the area of a
    /// `keepout:<area>:<uid>` alert.
    pub(super) fn drop_inside_area(&self, uid: &DUid, alert_id: &str) -> bool {
        let Some(aid) = alert_id.strip_prefix("keepout:").and_then(|r| r.rsplit_once(':')).map(|(a, _)| a.to_string()) else { return false };
        let rt = self.rt();
        let Some(area) = rt.restrictions.iter().find(|(x, _, _)| *x == aid).map(|(_, _, a)| a.clone()) else { return false };
        let zone = rt.parcels.values().find(|p| p.vehicle.as_ref() == Some(uid) && p.state == PState::Loaded).map(|p| p.spec.to.clone());
        drop(rt);
        zone.and_then(|z| self.places.drop_zones.get(&z).map(|z| z.at())).is_some_and(|p| area.contains(p))
    }

    /// Whether a vehicle is held short of an area published or closed ahead of it, now.
    pub(super) fn held_short(&self, uid: &DUid) -> bool {
        let rt = self.rt();
        rt.keepout_held
            .iter()
            .any(|(aid, u)| u == uid && rt.restrictions.iter().any(|(x, _, _)| x == aid) && !rt.controls.sent_round.contains(&(aid.clone(), u.clone())))
    }

    /// Vehicles held short whose area is gone go on (the person may have chosen to wait).
    fn release_held_short(&self, now: Time) {
        let waiting: Vec<DUid> = self
            .rt()
            .jobs
            .iter()
            .filter(|(_, j)| matches!(j.waits_person, Some("restriction_ahead" | "restriction_wait")))
            .map(|(u, _)| u.clone())
            .collect();
        for uid in waiting {
            if self.held_short(&uid) {
                continue;
            }
            if let Some(j) = self.rt().jobs.get_mut(&uid) {
                j.waits_person = None;
                j.not_before_ms = now.0;
            }
            self.log_delivery("wait", Some(&uid), None, &format!("{} goes on: the area ahead of it is gone", self.callsign_of(&uid)), json!({ "waits": "none", "why": "area gone" }));
        }
    }

    /// Whether `uid` is on the ground away from every hub with a job of the dispatcher's: then it
    /// waits for the person (`landed_away`, raised once), and nothing sends it off again without
    /// them. True when it does.
    pub(super) fn landed_away_now(&self, uid: &DUid, parcel: Option<&str>, now: Time) -> bool {
        if self.rt().controls.landed.contains(uid) {
            return true;
        }
        let Some(b) = bridge_uid(uid) else { return false };
        let Some(cell) = self.world.vehicles().into_iter().find(|c| c.uid == b) else { return false };
        // rules 26: one that came down (its damage fact) is vehicle_down's, never landed away;
        // rules 28: nor one whose heartbeat says it is in emergency (crashed), its damage text lost
        if self.rules.fault_evidence() && cell.read(|v| v.damage.is_some_and(|d| d.mobility)) {
            return false;
        }
        if self.rules.down_evidence() && cell.read(|v| v.emergency_since.is_some()) {
            return false;
        }
        // on the ground: its height above home known and under the airborne mark (armed or not: a
        // failsafe landing may leave its motors armed a while)
        let r28 = self.rules.landed_state();
        let wall = crate::clock::wall();
        let (pos, known, airborne, flying, landing) = cell.read(|v| {
            (v.pos, v.alt_rel.is_some(), up_for_landings(v, r28, wall), v.kind.is_some_and(|k| k.flying()),
             // rules 30: or disarmed, whatever its mode
             v.mode.as_deref().is_some_and(|m| m.eq_ignore_ascii_case("LAND")) || (self.rules.landed_away_any() && !v.armed))
        });
        let Some((lat, lon)) = pos else { return false };
        // the person sent it on from there: it waits no more until it has flown again
        if airborne {
            self.rt().controls.released.remove(uid);
        }
        if self.rt().controls.released.contains(uid) {
            return false;
        }
        // (a parcel still aboard, or its own landing mode: not one that set down at a drop zone to
        // release a parcel, which goes home as ever)
        if !flying || !known || airborne || (parcel.is_none() && !landing) {
            return false;
        }
        let at = LonLat::new(lon, lat);
        // away from a hub: outside its landing zone, wherever the hub's wider catchment reaches
        if self.landing_hub(at).is_some() {
            return false;
        }
        {
            let mut rt = self.rt();
            rt.controls.landed.insert(uid.clone());
            if let Some(j) = rt.jobs.get_mut(uid) {
                j.waits_person = Some("landed_away");
                j.intent = None;
            }
        }
        let name = self.callsign_of(uid);
        let near = self.places.nearest_hub(at).map(|(h, d)| format!("{:.1} km from {}", d / 1000.0, self.hub_name(&h.id))).unwrap_or_default();
        let what = parcel.map_or(String::new(), |p| {
            let class = self.rt().parcels.get(p).and_then(|r| r.job.as_ref().map(|j| j.class.replace('_', " "))).unwrap_or_else(|| "parcel".into());
            format!(" with a {class} parcel aboard")
        });
        let nav = self.rt().nav.get(uid).map(|n| n.state.as_str()).unwrap_or("unknown");
        // rules 26: one its battery failsafe set down says so (its pack is low, whatever its gauge)
        let pack = self.rules.fault_evidence() && self.battery_failsafe(uid);
        // rules 28: the cause its card shows is the one its words give, fixed now
        // rules 34: one a failed motor set down under control says so, and does not fly on
        let motor = self.motor_failed(uid);
        if self.rules.down_evidence() {
            self.rt().controls.landed_causes.insert(uid.clone(), if motor { "motor" } else if pack { "battery" } else { "failsafe" });
        }
        let (problem, recommend) = if motor {
            (
                format!("{name} is on the ground away from any hub, {near}{what}: a motor failed and it landed under control, intact"),
                "keep it there for the recovery crew: it does not arm again until they have had it".to_string(),
            )
        } else if pack {
            let of = self.pack_batch_of(uid).map_or(String::new(), |b| format!(" (pack batch {b})"));
            (
                format!("{name} is on the ground away from any hub, {near}{what}: its battery failsafe landed it, its pack{of} too low to go on"),
                "keep it there for the recovery crew: flown again on that pack it may come down on the way".to_string(),
            )
        } else {
            (
                format!("{name} is on the ground away from any hub, {near}{what}: it landed on its own (its failsafe); its navigation is {nav}"),
                "fly it on to its drop or home once its navigation is trusted, or keep it there for the recovery crew".to_string(),
            )
        };
        self.raise(
            format!("landed:{uid}"),
            Issue {
                kind: "landed_away",
                uid: Some(uid.clone()),
                problem,
                did: "it stays where it is: nothing sends it off again without you".into(),
                recommend,
                at_wall_s: crate::clock::wall(),
                until_ms: None,
                intent: None,
                track_ids: Vec::new(),
            },
        );
        self.log_delivery("wait", Some(uid), parcel, &format!("{name} landed away from any hub: it waits for the person"), json!({ "waits": "person", "why": "landed_away", "at": [lon, lat] }));
        let _ = now;
        true
    }

    /// A land-now card the navigation monitor proposed for a vehicle now landing on its own (its
    /// failsafe) is withdrawn: there is nothing left for the person to approve.
    fn moot_landings(&self) {
        let proposed: Vec<(DUid, fleetmesh_decide::IntentId)> =
            self.rt().nav_proposed.iter().filter(|(_, a)| a.task == "land_now").map(|(u, a)| (u.clone(), a.intent)).collect();
        for (uid, id) in proposed {
            if self.rt().controls.moot.contains(&uid) {
                continue;
            }
            let Some(b) = bridge_uid(&uid) else { continue };
            let Some(cell) = self.world.vehicles().into_iter().find(|c| c.uid == b) else { continue };
            let (mode, airborne) = cell.read(|v| (v.mode.clone(), v.airborne()));
            let landing = mode.as_deref().is_some_and(|m| m.eq_ignore_ascii_case("LAND")) || !airborne;
            if !landing {
                continue;
            }
            let pending = self.intent_state(id).is_some_and(|(s, _)| s == fleetmesh_decide::State::PendingApproval);
            self.rt().controls.moot.insert(uid.clone());
            if pending && self.agent_withdraw(&AgentId::new(NAV_MONITOR), id.0, "it is landing on its own (its failsafe): nothing to approve", Some("pending_approval")).is_ok() {
                self.log_delivery("withdrawn", Some(&uid), None, &format!("the land-now card for {} withdrawn: it is landing on its own", self.callsign_of(&uid)), json!({ "intent": id.0, "moot": true }));
            }
        }
    }

    /// `POST /api/vehicles/{uid}/{act}`: the person's choice for a vehicle that waits for them
    /// (`deliver`: on to its drop, round any area ahead; `hold`: it stays (held short until the
    /// area is gone, or on the ground for the recovery crew); `home`: back to its base with what it
    /// carries, not a try). Logged as `operator.action` `vehicle.<act>`. The tests' (no card).
    #[cfg(test)]
    pub async fn vehicle_action(&self, by: &Actor, uid: crate::vehicle::Uid, act: &str, note: Option<&str>) -> Result<Value, DecisionError> {
        self.vehicle_action_from(by, uid, act, note, &super::CardOf::default()).await
    }

    /// The person's choice for a vehicle that waits for them, perhaps taken from an alert's card
    /// (rules 28: its record then names the alert).
    pub async fn vehicle_action_from(&self, by: &Actor, uid: crate::vehicle::Uid, act: &str, note: Option<&str>, card: &super::CardOf) -> Result<Value, DecisionError> {
        if !self.r25() {
            return Err(DecisionError::new(409, format!("these decision rules take no vehicle action (rules {})", fleetmesh_decide::FAULT_DECISIONS_SINCE)));
        }
        if !matches!(act, "deliver" | "hold" | "home") {
            return Err(DecisionError::new(404, format!("{act}: a vehicle action is deliver, hold or home")));
        }
        let u = duid(uid);
        let (job, landed) = {
            let rt = self.rt();
            (rt.jobs.get(&u).cloned(), rt.controls.landed.contains(&u))
        };
        let waits = job.as_ref().and_then(|j| j.waits_person);
        if waits.is_none() && !landed {
            return Err(DecisionError::new(409, format!("{}: nothing waits for you on it", self.callsign_of(&u))));
        }
        let mut detail = json!({ "uid": u.as_str(), "callsign": self.callsign_of(&u), "waited": waits.unwrap_or("landed_away"), "note": note });
        if self.rules.alert_controls() && card.alert.is_some() {
            detail["alert"] = json!(card.alert);
            detail["control"] = json!(card.control.as_deref().unwrap_or(act));
        }
        let detail = detail.to_string();
        self.record_action(by, &format!("vehicle.{act}"), &detail)?;

        let now = self.clock.now();
        let parcel = job.as_ref().and_then(|j| j.parcel.clone());
        {
            let mut rt = self.rt();
            let prefix = format!(":{u}");
            let keys: Vec<String> = rt.issues.keys().filter(|k| (k.starts_with("keepout:") && k.ends_with(&prefix)) || **k == format!("landed:{u}")).cloned().collect();
            for k in keys {
                rt.issues.remove(&k);
                // rules 28: why its card goes, for the record
                if self.rules.alert_controls() {
                    rt.controls.clear_why.insert(k, format!("{} chose {act}", by.operator()));
                }
            }
        }
        match act {
            "deliver" => {
                let mut rt = self.rt();
                if rt.controls.landed.remove(&u) {
                    rt.controls.released.insert(u.clone());
                }
                // rules 26: sent round the areas it was held short of
                if self.rules.fault_evidence() && waits == Some("restriction_ahead") {
                    let held: Vec<(String, DUid)> = rt.keepout_held.iter().filter(|(_, x)| *x == u).cloned().collect();
                    rt.controls.sent_round.extend(held);
                }
                if let Some(j) = rt.jobs.get_mut(&u) {
                    j.waits_person = None;
                    j.not_before_ms = now.0;
                }
            }
            "hold" => {
                let mut rt = self.rt();
                if let Some(j) = rt.jobs.get_mut(&u) {
                    // held short: until the area is gone; on the ground: for the recovery crew
                    j.waits_person = Some(if landed { "recovery" } else { "restriction_wait" });
                }
            }
            _ => {
                {
                    let mut rt = self.rt();
                    if rt.controls.landed.remove(&u) {
                        rt.controls.released.insert(u.clone());
                    }
                    rt.jobs.remove(&u);
                    if let Some(p) = &parcel {
                        // back at its base it is offered again at once: not a try
                        rt.energy_home.insert(p.clone());
                    }
                }
                self.propose_return(&u, now, parcel.as_deref()).await;
            }
        }
        self.log_delivery("vehicle", Some(&u), parcel.as_deref(), &format!("{} by {}: {act}", self.callsign_of(&u), by.operator()), json!({ "action": act, "by": by.operator().as_str() }));
        self.publish();
        Ok(json!({ "uid": u.as_str(), "action": act }))
    }

    /// `POST /api/alerts/{id}/ack`: the person has seen an alert and acts no further on it. Logged
    /// as `operator.action` `alert.ack`; the alert moves from what needs them to what is for
    /// information.
    pub fn ack_alert(&self, by: &Actor, id: &str, note: Option<&str>) -> Result<Value, DecisionError> {
        let alerts = self.current_alerts();
        let Some(a) = alerts.iter().find(|a| a.id == id) else {
            return Err(DecisionError::new(404, format!("no alert {id} now")));
        };
        let mut detail = json!({ "alert": id, "kind": a.kind, "uid": a.uid, "note": note });
        // rules 31: what the card offered when it was acknowledged (for the measure)
        if self.rules.wait_controls() {
            detail["controls"] = json!(self.offered_ids(a));
        }
        self.record_action(by, "alert.ack", &detail.to_string())?;
        self.rt().controls.acked.insert(id.to_string(), (by.operator().to_string(), self.clock.now().0));
        self.publish();
        Ok(json!({ "alert": id, "acked": true }))
    }

    /// Rules 28: `POST /api/alerts/{id}/{control}`: a control an alert offers that acts on what the
    /// alert is about (`ack` is [`Self::ack_alert`]): `courier` hands a parcel at risk (or each of
    /// `parcels` of its pattern) to a ground courier. Logged as `operator.action` `alert.<control>`,
    /// naming the alert.
    pub async fn alert_control(&self, by: &Actor, id: &str, control: &str, body: ControlBody) -> Result<Value, DecisionError> {
        if control == "ack" {
            return self.ack_alert(by, id, body.note.as_deref());
        }
        if !self.rules.silent_signals() {
            return Err(DecisionError::new(404, format!("{control}: these decision rules take no alert control but ack (rules {})", fleetmesh_decide::SILENT_SIGNALS_SINCE)));
        }
        let alerts = self.current_alerts();
        let Some(a) = alerts.iter().find(|a| a.id == id) else {
            return Err(DecisionError::new(404, format!("no alert {id} now")));
        };
        let now = self.clock.now();
        let u = duid(a.uid);
        let r28 = self.rules.alert_controls();
        if r28 {
            self.note_cleared(id, format!("{} took {control}", by.operator()));
        }
        match (a.kind, control) {
            // rules 28: the loops that did not close (`responses.rs`)
            ("delivery_failed", "order_again") if r28 => {
                let p = super::alerts::subject(id).strip_prefix("delivery:").unwrap_or(id).to_string();
                let out = self.order_again(by, id, &p, now)?;
                self.publish();
                Ok(out)
            }
            ("return_failed", "land" | "home") if r28 => {
                let out = self.after_return_failed(by, id, &u, control, now).await?;
                self.publish();
                Ok(out)
            }
            // rules 31: a vehicle waiting for its navigation, or that may be running an order
            ("nav_wait", "land") | ("may_be_running", "land" | "home") if self.rules.wait_controls() => {
                let out = self.land_or_home(by, id, a.kind, &u, control, now).await?;
                self.publish();
                Ok(out)
            }
            ("nav_wait", "tow") if self.rules.wait_controls() => {
                let out = self.call_tow(by, id, a.kind, &u, now)?;
                self.publish();
                Ok(out)
            }
            ("spoof_suspected", "hold" | "release") if r28 => {
                let out = self.spoof_control(by, id, &u, control, now)?;
                self.publish();
                Ok(out)
            }
            // rules 29: a tow brings the boat in (`tow.rs`)
            ("aground" | "spoof_suspected", "tow") if self.rules.aground_tow() => {
                let out = self.call_tow(by, id, a.kind, &u, now)?;
                self.publish();
                Ok(out)
            }
            (super::responses::PLAY_EXPIRED, "adopt_again") if r28 => {
                let Some(p) = self.rt().controls.expired_plays.get(id).cloned() else {
                    return Err(DecisionError::new(404, format!("no expired play {id}")));
                };
                let again = self.play_again_body(&p);
                let ask: super::plays::PlayAsk = serde_json::from_value(again.clone()).map_err(|e| DecisionError::new(422, format!("the play again: {e}")))?;
                let detail = json!({ "alert": id, "kind": a.kind, "control": control, "play": p.id, "body": again, "note": body.note }).to_string();
                self.record_action(by, "alert.adopt_again", &detail)?;
                let out = self.adopt_play(by, ask)?;
                self.settle_play_expired();
                self.publish();
                Ok(json!({ "alert": id, "control": control, "play": out }))
            }
            (super::signals::AT_RISK, "courier") => {
                let own = id.strip_prefix("at_risk:").unwrap_or(id).to_string();
                let asked = if body.parcels.is_empty() { vec![own] } else { body.parcels.clone() };
                let ok = self.courier_can_save(&asked);
                if ok.is_empty() {
                    return Err(DecisionError::new(409, "no parcel asked for is one a ground courier can still bring in time".to_string()));
                }
                let detail = json!({ "alert": id, "kind": a.kind, "control": control, "parcels": ok, "note": body.note }).to_string();
                self.record_action(by, "alert.courier", &detail)?;
                for p in &ok {
                    let Some(spec) = self.rt().parcels.get(p).map(|r| r.spec.clone()) else { continue };
                    let hub = spec.from.clone();
                    self.to_courier(&spec, &hub, &format!("by {}", by.operator()), json!({ "by": by.operator().as_str(), "alert": id }), now);
                }
                self.publish();
                Ok(json!({ "alert": id, "control": control, "parcels": ok }))
            }
            _ => Err(DecisionError::new(404, format!("{control}: not a control the {} alert offers", a.kind))),
        }
    }

    // ---- what each alert offers ------------------------------------------------------------

    /// Rules 31: the ids of the controls an alert's card offers now, `ack` among them where it may
    /// be acknowledged.
    fn offered_ids(&self, a: &super::alerts::Alert) -> Vec<String> {
        let mut ids: Vec<String> = self.controls_for(a).iter().filter_map(|c| c["id"].as_str().map(str::to_string)).collect();
        if self.is_decision(a) && !ids.iter().any(|i| i == "ack") {
            ids.push("ack".into());
        }
        ids
    }

    /// The controls that fit an alert: each a label in plain words, why, and the request that
    /// takes it (`method`, `path`, `body`).
    pub(super) fn controls_for(&self, a: &super::alerts::Alert) -> Vec<Value> {
        if !self.r25() {
            return Vec::new();
        }
        let play = |id: &str, label: String, why: String, body: Value| json!({ "id": id, "label": label, "why": why, "method": "POST", "path": "/api/plays", "body": body });
        let vehicle = |act: &str, label: &str, why: &str| json!({ "id": act, "label": label, "why": why, "method": "POST", "path": format!("/api/vehicles/{}/{act}", a.uid), "body": {} });
        let mut out = Vec::new();
        let u = duid(a.uid);
        match a.kind {
            "vehicle_down" => {
                let hub = self.home_hub(&u, None).unwrap_or_default();
                let name = self.callsign_of(&u);
                let damage = bridge_uid(&u).and_then(|b| self.world.vehicles().into_iter().find(|c| c.uid == b)).and_then(|c| c.read(|v| v.damage));
                let at = damage.and_then(|d| d.at);
                let (platform, release, batch) = self.roster_of(&u);
                let pname = platform.clone().unwrap_or_else(|| "vehicle".into()).replace('_', " ");
                // rules 26: never round a hub (one that came down on or by its pads is the hub
                // crew's to clear; a closure there closes the hub): as wide as keeps every hub's
                // landing zone out, and none narrower than CLOSURE_MIN_M
                let radius = at.map(|(lat, lon)| {
                    if !self.rules.fault_evidence() {
                        return CLOSURE_OFFER_M;
                    }
                    let p = LonLat::new(lon, lat);
                    // rules 28: and the hubs' departures and returns, which keep the geofence's
                    // buffer from a no-go
                    let clear = if self.rules.closure_clears_hubs() {
                        self.rules.delivery_rules().geofence.buffer_m.get(fleetmesh_decide::Domain::Air) + CLOSURE_HUB_MARGIN_M
                    } else {
                        0.0
                    };
                    self.places.hubs.values().map(|h| haversine_m(p, h.at()) - h.radius_m - clear).fold(CLOSURE_OFFER_M, f64::min)
                });
                if let (Some((lat, lon)), Some(r)) = (at, radius)
                    && r >= CLOSURE_MIN_M
                {
                    out.push(play(
                        "closure",
                        format!("Close {r:.0} m round where {name} came down"),
                        "routes are planned round it until you lift it; what flies into it is held short".into(),
                        json!({ "kind": "closure", "hub": hub, "area": { "lat": lat, "lon": lon, "radius_m": r.floor(), "name": format!("round where {name} came down") } }),
                    ));
                }
                // rules 28: the remedy that fits what the evidence says brought it down
                let cause = if self.rules.down_evidence() { self.rt().controls.down_causes.get(&u).copied() } else { None };
                let now_t = fleetmesh_decide::Clock::now(&self.clock);
                // rules 31: a carrier's stand-down only where the evidence points at it
                let r31 = self.rules.carrier_evidence();
                if cause == Some("pack") {
                    if let Some(pb) = self.pack_batch_of(&u) {
                        let n = self.roster_match_packs(None, None, None, Some(&pb)).len();
                        if !r31 {
                            out.push(play(
                                "stand_down_pack_batch",
                                format!("Pull pack batch {pb}: stand down the {n} vehicle(s) carrying it"),
                                "its pack was low when it came down: the others of its batch may be too; those out come home with what they carry".into(),
                                json!({ "kind": "stand_down", "hub": hub, "scope": { "pack_batch": pb }, "recall": true }),
                            ));
                        } else if let Some(ev) = self.carrier_evidence(&u, super::inspection::Carrier::Packs, now_t) {
                            out.push(play(
                                "stand_down_pack_batch",
                                format!("Pull pack batch {pb}: its {n} vehicle(s) in for packs from outside it"),
                                format!("its pack was low when it came down and {ev}: those in the air come to the nearest hub with what they carry, and each flies again on a pack from outside the batch"),
                                json!({ "kind": "stand_down", "hub": hub, "scope": { "pack_batch": pb }, "recall": true }),
                            ));
                        }
                    }
                } else if cause == Some("weather") && !hub.is_empty() {
                    out.push(play(
                        "ground_stop",
                        format!("Bring {}'s drones home until the gusts drop", self.hub_name(&hub)),
                        "the gust where it came down was over its platform's soft limit: a ground stop that brings those out home and lifts itself when the gusts are back inside the soft limit".into(),
                        json!({ "kind": "ground_stop", "hub": hub, "recall": true, "lift": "codes", "codes": ["WX_GUST_LIMIT_MARGINAL"] }),
                    ));
                }
                let fault = !matches!(cause, Some("pack" | "weather"));
                // rules 28: scoped to the evidence: a single down is inspected as they land, a
                // second of the same release or batch brings those out home; and a release (its
                // software) or an airframe batch (its hardware) only where the cause is evidence
                // about it (inspection.rs `evidence_of`)
                let scoped = self.stand_down_policy();
                let (of_release, of_batch) = if scoped.is_some() || r31 { super::inspection::evidence_of(cause) } else { (true, true) };
                let fault_r = fault && of_release;
                let fault_b = fault && of_batch;
                if r31 {
                    // rules 31: the wide one where a second event or a known defect notice points
                    // at the carrier; an isolated fault offers none (the crew recovers that one)
                    use super::inspection::Carrier;
                    for (carrier, label, id) in [(Carrier::Release, release.as_ref().filter(|_| fault_r), "stand_down_release"), (Carrier::Batch, batch.as_ref().filter(|_| fault_b), "stand_down_batch")] {
                        let Some(l) = label else { continue };
                        let (scope, what) = match carrier {
                            Carrier::Release => (json!({ "platform": platform, "release": l }), format!("the {pname}s on release {l}")),
                            _ => (json!({ "platform": platform, "batch": l }), format!("batch {l}")),
                        };
                        let n = self.control_uids(&json!({ "scope": scope })).len();
                        let Some(ev) = self.carrier_evidence(&u, carrier, now_t) else {
                            // one event and no notice: the cheap bounded inspection as they land
                            // (rules 28's), never the recall
                            if let Some(sd) = scoped.as_ref() {
                                let body = json!({ "kind": "stand_down", "hub": hub, "scope": scope, "recall": false, "for_s": sd.first_max_s });
                                out.push(play(
                                    id,
                                    format!("Inspect {what} as they land ({n})"),
                                    format!(
                                        "one down so far and nothing else points at what it shares: those out finish their trip; each is inspected at its hub ({} min) and flies again; it lapses after {} min, and a second event or a defect notice offers the stand-down that brings them in",
                                        sd.inspect_s / 60,
                                        sd.first_max_s / 60
                                    ),
                                    body,
                                ));
                            }
                            continue;
                        };
                        out.push(play(
                            id,
                            format!("Stand down {what} ({n}) until inspected"),
                            format!("{ev}: they take no new trips until each is inspected at its hub; those in the air come to the nearest hub with what they carry"),
                            json!({ "kind": "stand_down", "hub": hub, "scope": scope, "recall": true }),
                        ));
                    }
                }
                if let Some(r) = release.as_ref().filter(|_| fault_r && !r31) {
                    let n = self.roster_match(platform.as_deref(), Some(r), None).len();
                    match scoped.as_ref().filter(|sd| !self.second_fault_down(&u, true, now_t, sd.widen_within_s)) {
                        Some(sd) => out.push(play(
                            "stand_down_release",
                            format!("Inspect the {pname}s on release {r} as they land ({n})"),
                            format!(
                                "one down so far, no second of its release: those out finish their trip; each is inspected at its hub ({} min) and flies again; it lapses after {} min, and a second down of the release widens it",
                                sd.inspect_s / 60,
                                sd.first_max_s / 60
                            ),
                            json!({ "kind": "stand_down", "hub": hub, "scope": { "platform": platform, "release": r }, "recall": false, "for_s": sd.first_max_s }),
                        )),
                        None => out.push(play(
                            "stand_down_release",
                            format!("Stand down the {pname}s on release {r} ({n})"),
                            if scoped.is_some() {
                                "a second down of its release: they take no new trips until you lift it, those out come home with what they carry, and each flies again once inspected".into()
                            } else {
                                "they take no new trips until you lift it; those out come home with what they carry".into()
                            },
                            json!({ "kind": "stand_down", "hub": hub, "scope": { "platform": platform, "release": r }, "recall": true }),
                        )),
                    }
                }
                if let Some(bt) = batch.as_ref().filter(|_| fault_b && !r31) {
                    let n = self.roster_match(platform.as_deref(), None, Some(bt)).len();
                    match scoped.as_ref().filter(|sd| !self.second_fault_down(&u, false, now_t, sd.widen_within_s)) {
                        Some(sd) => out.push(play(
                            "stand_down_batch",
                            format!("Inspect batch {bt} as they land ({n})"),
                            format!(
                                "one down so far, no second of its batch: those out finish their trip; each is inspected at its hub ({} min) and flies again; it lapses after {} min, and a second down of the batch widens it",
                                sd.inspect_s / 60,
                                sd.first_max_s / 60
                            ),
                            json!({ "kind": "stand_down", "hub": hub, "scope": { "platform": platform, "batch": bt }, "recall": false, "for_s": sd.first_max_s }),
                        )),
                        None => out.push(play(
                            "stand_down_batch",
                            format!("Stand down batch {bt} ({n}) until inspected"),
                            if scoped.is_some() {
                                "a second down of its batch: they take no new trips until you lift it, those out come home with what they carry, and each flies again once inspected".into()
                            } else {
                                "they take no new trips until you lift it; those out come home with what they carry".into()
                            },
                            json!({ "kind": "stand_down", "hub": hub, "scope": { "platform": platform, "batch": bt }, "recall": true }),
                        )),
                    }
                }
                if !hub.is_empty() && cause != Some("weather") {
                    out.push(play(
                        "ground_stop",
                        format!("Stop departures from {}", self.hub_name(&hub)),
                        "nothing leaves the hub without you until you lift it".into(),
                        json!({ "kind": "ground_stop", "hub": hub, "recall": false }),
                    ));
                }
            }
            "hub_outage" | "hub_weather" => {
                // `hub:<hub>`, or a revised outage's `hub:<hub>#<n>` (rules 26)
                let hub = a.id.split_once(':').map(|(_, h)| h.split('#').next().unwrap_or(h).to_string()).unwrap_or_default();
                let name = self.hub_name(&hub);
                if a.kind == "hub_weather" {
                    out.push(play(
                        "ground_stop",
                        format!("Bring {name}'s drones home; resume when it clears"),
                        "a ground stop that brings those out home and lifts itself once the weather is back within limits".into(),
                        json!({ "kind": "ground_stop", "hub": hub, "recall": true, "lift": "conditions" }),
                    ));
                }
                if let Some(h) = self.places.hubs.get(&hub) {
                    let other = self
                        .places_now()
                        .hubs
                        .values()
                        .filter(|x| x.id != hub && x.open)
                        .map(|x| (x.id.clone(), haversine_m(h.at(), x.at())))
                        .min_by(|a, b| a.1.total_cmp(&b.1));
                    if let Some((to, d)) = other
                        && a.kind == "hub_outage"
                    {
                        out.push(play(
                            "divert_hub",
                            format!("Move {name}'s parcels and drones to {} ({:.1} km)", self.hub_name(&to), d / 1000.0),
                            "its waiting parcels go by van, its drones are based there until you lift it".into(),
                            json!({ "kind": "divert", "hub": hub, "to": to }),
                        ));
                    }
                }
                // rules 28: what a courier's time is, so a short hold is not answered with a slow trip
                let courier_why = if self.rules.courier_times() {
                    format!(
                        "each goes by bike from the hub, about {:.0} min for a 2 km trip (a courier's collection and ride: slower than a drone); new orders there go the same way while it stands",
                        self.courier_s(2_000.0) / 60.0
                    )
                } else {
                    "each goes by bike from the hub; new orders there go the same way while it stands".into()
                };
                out.push(play(
                    "divert_courier",
                    format!("Hand {name}'s waiting parcels to ground couriers"),
                    courier_why,
                    if a.kind == "hub_weather" { json!({ "kind": "divert", "hub": hub, "to": "courier", "lift": "conditions" }) } else { json!({ "kind": "divert", "hub": hub, "to": "courier" }) },
                ));
            }
            "pack_suspect" => {
                // rules 26: pull the pack batch (the vehicles carrying it stand down, those out come
                // home with what they carry)
                let hub = self.home_hub(&u, None).unwrap_or_default();
                // rules 31: the batch only where a second weak pack of it, a down on one, or a
                // known defect notice points at it; else this one vehicle, in for a pack from
                // outside its batch
                let now_t = fleetmesh_decide::Clock::now(&self.clock);
                let evidence = self.rules.carrier_evidence().then(|| self.carrier_evidence(&u, super::inspection::Carrier::Packs, now_t));
                if let (Some(pb), Some(Some(ev))) = (self.pack_batch_of(&u), &evidence) {
                    let n = self.roster_match_packs(None, None, None, Some(&pb)).len();
                    out.push(play(
                        "stand_down_pack_batch",
                        format!("Pull pack batch {pb}: its {n} vehicle(s) in for packs from outside it"),
                        format!("{ev}: they take no new trips until each flies on a pack from outside the batch; those in the air come to the nearest hub with what they carry"),
                        json!({ "kind": "stand_down", "hub": hub, "scope": { "pack_batch": pb }, "recall": true }),
                    ));
                } else if evidence.is_some() {
                    out.push(play(
                        "stand_down_vehicle",
                        format!("Bring {} in for a pack from outside its batch", self.callsign_of(&u)),
                        "one pack reading low is no pattern of its batch yet: this vehicle takes no new trips, comes to the nearest hub with what it carries if it is out, and flies again on a pack from outside its batch; a second weak pack of the batch offers the batch".into(),
                        json!({ "kind": "stand_down", "hub": hub, "scope": { "uids": [u.as_str()] }, "recall": true }),
                    ));
                } else if let Some(pb) = self.pack_batch_of(&u) {
                    let n = self.roster_match_packs(None, None, None, Some(&pb)).len();
                    out.push(play(
                        "stand_down_pack_batch",
                        format!("Pull pack batch {pb}: stand down the {n} vehicle(s) carrying it"),
                        "they take no new trips until you lift it (their packs checked or replaced); those out come home with what they carry".into(),
                        json!({ "kind": "stand_down", "hub": hub, "scope": { "pack_batch": pb }, "recall": true }),
                    ));
                } else {
                    out.push(play(
                        "stand_down_vehicle",
                        format!("Stand down {} until its pack is checked", self.callsign_of(&u)),
                        "it takes no new trips until you lift it; if it is out it comes home with what it carries".into(),
                        json!({ "kind": "stand_down", "hub": hub, "scope": { "uids": [u.as_str()] }, "recall": true }),
                    ));
                }
            }
            "restriction_ahead" if self.rules.fault_evidence() && self.drop_inside_area(&u, &a.id) => {
                // rules 26: its drop point is inside the area: there is no way round
                out.push(vehicle("hold", "Hold it there", "its drop point is inside the area: it waits where it is until the area is gone"));
                out.push(vehicle("home", "Bring it home", "its drop point is inside the area; back to its base with what it carries (not a try)"));
            }
            "restriction_ahead" => {
                out.push(vehicle("deliver", "Send it round", "on to its drop by a way planned round the area"));
                out.push(vehicle("hold", "Hold it there", "it waits where it is until the area is gone"));
                out.push(vehicle("home", "Bring it home", "back to its base with what it carries (not a try)"));
            }
            "landed_away" if self.motor_failed(&u) => {
                // rules 34: a failed motor set it down: only the crew moves it
                out.push(vehicle("hold", "Keep it for the recovery crew", "a motor failed: it stays where it is, and what it carries waits with it until the crew brings both in"));
            }
            "landed_away" if self.rules.fault_evidence() && self.battery_failsafe(&u) => {
                // rules 26: its battery failsafe set it down: its pack holds less than it needs
                out.push(vehicle("hold", "Keep it for the recovery crew", "its pack set it down: it stays where it is, and what it carries waits with it until the crew brings both in"));
                out.push(vehicle("home", "Fly it home on what its pack has left", "its battery failsafe acted: it may come down again on the way"));
                out.push(vehicle("deliver", "Fly it on to its drop", "its battery failsafe acted: it may come down again on the way"));
            }
            "landed_away" => {
                out.push(vehicle("deliver", "Fly it on to its drop", "it takes off again with what it carries, once its checks pass"));
                out.push(vehicle("home", "Fly it home", "back to its base with what it carries (not a try)"));
                out.push(vehicle("hold", "Keep it for the recovery crew", "it stays where it is; what it carries waits with it"));
            }
            // rules 28: the controls that change these alerts' outcomes (`responses.rs`)
            "delivery_failed" if self.rules.alert_controls() => {
                let p = super::alerts::subject(&a.id).strip_prefix("delivery:").unwrap_or_default();
                if self.rt().parcels.get(p).is_some_and(|r| r.state == super::delivery_rt::PState::Failed) {
                    out.push(alert_control(&a.id, "order_again", format!("Order {p} again"), "it is made up again at its hub and offered at once, with fresh tries (a new trip's cost)"));
                }
            }
            "return_failed" if self.rules.alert_controls() => {
                out.push(alert_control(&a.id, "land", "Land it where it is".into(), "your own land-now order, decided as any order is (a landing away from a hub is yours to authorise)"));
                out.push(alert_control(&a.id, "home", "Try its return again".into(), "the dispatcher proposes its return to a hub afresh"));
            }
            "spoof_suspected" if self.rules.alert_controls() => {
                if self.rt().controls.spoof_held.contains(&u) {
                    out.push(alert_control(&a.id, "release", "Release it".into(), "automation has it again once its position is trusted (you confirmed where it is)"));
                } else {
                    out.push(alert_control(&a.id, "hold", "Keep it stopped until you release it".into(), "the dispatcher sends it nothing and its job waits, whatever its fix says meanwhile"));
                }
                // rules 29: a boat whose position cannot be trusted may be brought in by hand
                out.extend(self.tow_control(&a.id, &u));
            }
            // rules 29: a boat aground may be towed off and brought to its dock
            "aground" => out.extend(self.tow_control(&a.id, &u)),
            // rules 31: a vehicle waiting for its navigation: an aircraft landed where it is, a
            // boat towed in; one that may be running an order nothing confirmed: its return (or
            // its landing), sent once it is heard
            "nav_wait" if self.rules.wait_controls() => {
                if self.is_boat(&u) {
                    out.extend(self.tow_control(&a.id, &u));
                } else {
                    out.push(alert_control(&a.id, "land", "Land it where it is".into(), "your own land-now order, decided as any order is (a landing away from a hub is yours to authorise); it does not wait for its navigation"));
                }
            }
            "may_be_running" if self.rules.wait_controls() && a.uid != 0 => {
                out.push(alert_control(&a.id, "home", "Bring it home".into(), "the dispatcher proposes its return to a hub, sent as soon as it is heard (an order it may be running is replaced)"));
                if !self.is_boat(&u) {
                    out.push(alert_control(&a.id, "land", "Land it where it is".into(), "your own land-now order, sent as soon as it is heard (a landing away from a hub is yours to authorise)"));
                }
            }
            super::responses::PLAY_EXPIRED if self.rules.alert_controls() => {
                out.push(alert_control(&a.id, "adopt_again", "Adopt it again".into(), "the same play, from now, for its full time again"));
            }
            // rules 28: a parcel a ground courier can still bring in time
            super::signals::AT_RISK => {
                let p = a.id.strip_prefix("at_risk:").unwrap_or_default().to_string();
                if !self.courier_can_save(std::slice::from_ref(&p)).is_empty() {
                    out.push(json!({ "id": "courier", "label": format!("Send {p} by ground courier"), "why": "a courier takes it from its hub now and arrives before its deadline (a courier's cost, not the drone's)", "method": "POST", "path": format!("/api/alerts/{}/courier", path_segment(&a.id)), "body": {} }));
                }
            }
            "lost_link" | "silent_long" => {
                if let Some(hub) = self.home_hub(&u, None) {
                    out.push(play(
                        "ground_stop",
                        format!("Stop departures from {} until the links are back", self.hub_name(&hub)),
                        "nothing leaves the hub without you until you lift it".into(),
                        json!({ "kind": "ground_stop", "hub": hub, "recall": false }),
                    ));
                }
            }
            _ => {}
        }
        // a play already in force that does what a control would is not offered again
        let plays = self.plays_in_force();
        out.retain(|c| {
            let b = &c["body"];
            let hub = b["hub"].as_str().unwrap_or_default();
            match b["kind"].as_str() {
                // rules 31: one in force that recalls nothing does not hide one that recalls
                Some("ground_stop") if self.rules.weather_home() => {
                    let recall = b["recall"].as_bool().unwrap_or(false);
                    !plays.iter().any(|p| p.kind == PlayKind::GroundStop && p.hub == hub && (p.recall || !recall))
                }
                Some("ground_stop") => !plays.iter().any(|p| p.kind == PlayKind::GroundStop && p.hub == hub),
                Some("divert") => !plays.iter().any(|p| p.kind == PlayKind::Divert && p.hub == hub),
                // rules 31: by what it does: one in force hides it only where it names every vehicle
                // the control would and recalls if the control does (a bounded one widens)
                Some("stand_down") if self.rules.carrier_evidence() => {
                    let want = self.control_uids(b);
                    let recall = b["recall"].as_bool().unwrap_or(false);
                    !plays.iter().any(|p| p.kind == PlayKind::StandDown && (p.recall || !recall) && want.iter().all(|x| p.uids.contains(x)))
                }
                Some("stand_down") => !plays.iter().any(|p| p.kind == PlayKind::StandDown && p.uids.contains(&u)),
                Some("closure") => {
                    let at = LonLat::new(b["area"]["lon"].as_f64().unwrap_or(0.0), b["area"]["lat"].as_f64().unwrap_or(0.0));
                    !plays.iter().any(|p| p.kind == PlayKind::Closure && p.area.as_ref().is_some_and(|x| haversine_m(at, LonLat::new(x.lon, x.lat)) <= x.radius_m))
                }
                _ => true,
            }
        });
        // rules 28: a control taken from the card names it in the person's record
        if self.rules.alert_controls() {
            for c in out.iter_mut() {
                let path = c["path"].as_str().unwrap_or_default();
                if path == "/api/plays" || path.starts_with("/api/vehicles/") {
                    let cid = c["id"].clone();
                    if let Some(b) = c["body"].as_object_mut() {
                        b.insert("alert".into(), json!(a.id));
                        b.insert("control".into(), cid);
                    }
                }
            }
        }
        // rules 28: a parcel at risk a courier can save is a decision too, as is every alert that
        // offers a control (ALERT_CONTROLS_SINCE)
        // (rules 29: a boat aground stays one to acknowledge once its tow is on its way)
        if super::alerts::DECISION_KINDS.contains(&a.kind)
            || (a.kind == super::signals::AT_RISK && !out.is_empty())
            || (self.rules.alert_controls() && !out.is_empty())
            || (a.kind == "aground" && self.rules.aground_tow())
        {
            let id = if self.rules.silent_signals() { path_segment(&a.id) } else { a.id.clone() };
            out.push(json!({ "id": "ack", "label": "Seen: no action", "why": "you have read it and act no further", "method": "POST", "path": format!("/api/alerts/{id}/ack"), "body": {} }));
        }
        out
    }

    /// Rules 28: whether an alert puts a decision to the person (its kind's, or a parcel at risk a
    /// courier can still save).
    pub(super) fn is_decision(&self, a: &super::alerts::Alert) -> bool {
        super::alerts::DECISION_KINDS.contains(&a.kind) || (a.kind == super::signals::AT_RISK && self.rt().controls.at_risk.get(a.id.strip_prefix("at_risk:").unwrap_or_default()).is_some_and(|x| x.courier))
    }

    // ---- every alert, logged ----------------------------------------------------------------

    /// Rules 25: each alert is logged when it is raised and when it clears (a `delivery.event` of
    /// kind `alert`), whether or not a watch officer is on watch, so a run with the person alone
    /// can be scored on what reached them. No rule reads it.
    pub(super) fn log_alerts(&self, alerts: &[super::alerts::Alert]) {
        if !self.r25() {
            return;
        }
        let now: BTreeMap<String, &super::alerts::Alert> = alerts.iter().map(|a| (a.id.clone(), a)).collect();
        let (raised, cleared): (Vec<super::alerts::Alert>, Vec<(String, &'static str)>) = {
            let mut rt = self.rt();
            let logged = &mut rt.controls.alerts_logged;
            let cleared: Vec<(String, &'static str)> = logged.iter().filter(|(k, _)| !now.contains_key(*k)).map(|(k, v)| (k.clone(), *v)).collect();
            for (k, _) in &cleared {
                logged.remove(k);
            }
            let raised: Vec<super::alerts::Alert> = now.values().filter(|a| !logged.contains_key(&a.id)).map(|a| (*a).clone()).collect();
            for a in &raised {
                logged.insert(a.id.clone(), a.kind);
            }
            (raised, cleared)
        };
        let el = (self.scenario_s(self.clock.now()) * 10.0).round() / 10.0;
        // rules 28: every change of kind or severity on a subject is recorded
        if self.rules.triage_rounds() {
            let changed: Vec<(String, (&'static str, Severity), &super::alerts::Alert)> = {
                let mut rt = self.rt();
                let mut out = Vec::new();
                for a in alerts {
                    let s = super::alerts::subject(&a.id).to_string();
                    let was = rt.controls.alert_kinds.insert(s.clone(), (a.kind, a.severity));
                    if let Some(w) = was.filter(|w| *w != (a.kind, a.severity)) {
                        out.push((s, w, a));
                    }
                }
                out
            };
            for (s, (kind, sev), a) in changed {
                let uid = (a.uid != 0).then(|| duid(a.uid));
                self.log_delivery(
                    "alert",
                    uid.as_ref(),
                    None,
                    &format!("alert on {s} changed: {kind} ({sev:?}) to {} ({:?})", a.kind, a.severity),
                    json!({ "phase": "changed", "id": a.id, "subject": s, "from_kind": kind, "kind": a.kind, "from_severity": sev, "severity": a.severity, "t_s": el }),
                );
            }
        }
        if self.rules.alert_controls() {
            let mut rt = self.rt();
            for a in raised.iter().filter(|a| a.issue.is_some()) {
                rt.controls.logged_issue.insert(a.id.clone());
            }
        }
        for a in raised {
            let uid = (a.uid != 0).then(|| duid(a.uid));
            let detail = format!("alert {} raised: {}", a.kind, a.issue.as_ref().map_or(a.detail.as_str(), |i| i.problem.as_str()));
            let mut data = json!({ "phase": "raised", "id": a.id, "kind": a.kind, "severity": a.severity, "callsign": a.callsign, "t_s": el, "decision": self.is_decision(&a), "issue": a.issue });
            // rules 31: what its card offers as it is raised, for the measure's answers (an
            // acknowledgement is an answer only where the card offered nothing else)
            if self.rules.wait_controls() {
                data["controls"] = json!(self.offered_ids(&a));
            }
            self.log_delivery("alert", uid.as_ref(), None, &detail, data);
        }
        for (id, kind) in cleared {
            // rules 28: why, as what withdrew it said, else as its kind says
            if self.rules.alert_controls() {
                let why = {
                    let mut rt = self.rt();
                    let subject = super::alerts::subject(&id).to_string();
                    let issue = rt.controls.logged_issue.remove(&id);
                    rt.controls.clear_why.remove(&subject).unwrap_or_else(|| cleared_by_kind(kind, issue).to_string())
                };
                self.log_delivery("alert", None, None, &format!("alert {kind} cleared: {why}"), json!({ "phase": "cleared", "id": id, "kind": kind, "t_s": el, "why": why }));
                continue;
            }
            self.log_delivery("alert", None, None, &format!("alert {kind} cleared"), json!({ "phase": "cleared", "id": id, "kind": kind, "t_s": el }));
        }
    }
}

/// Whether `v` is up, for landings away: under rules 28 ([`fleetmesh_decide::LANDED_STATE_SINCE`])
/// its own land detector's word where it has a fresh one (up unless it says ON_GROUND), else its
/// height over the airborne mark.
pub(super) fn up_for_landings(v: &crate::vehicle::Vehicle, own_state: bool, wall: f64) -> bool {
    !v.down(own_state, wall)
}
