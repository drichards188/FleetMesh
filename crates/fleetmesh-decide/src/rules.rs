//! Rules (Phase C.2): pure functions of `(intent, &WorldSnapshot, &RulesConfig)`.
//!
//! Fail-closed: a rule that can't evaluate (vehicle unknown, fact missing or stale, area
//! file not loaded, terrain point unanswered) returns `Fail` and says why. Two
//! exceptions, both recorded in the intent's checks:
//! - `NotEvaluated`: deliberately skipped. The domain rule with no terrain oracle
//!   installed (PLAN.md), and an rtl whose return leg can't be checked (rtl is the safety
//!   command, as in the readiness exemption). Blocks only consequential kinds
//! - `Unverified`: the rule can't verify the condition, and a human must judge it: the
//!   reserves rule on a platform with no endurance figure. It doesn't block the rules
//!   gate, but policy never auto-approves it ([`crate::policy::decide`]).
//!
//! Output order is fixed (rule order, then the intent's uid order) and detail strings use
//! fixed precision, so recomputing a decision gives byte-identical results.
//!
//! Space kinds (collect, cover) target no vehicle, so the vehicle rules don't apply to them;
//! they get their own, which read only the logged space answer ([`crate::space`]):
//! `space_query` (the segment answered this intent's question), then `feasibility` for a
//! collect (an option is chosen and still feasible: pass in the future, lead time and
//! deadline met) or `coverage` for a cover. A rule set that produced no result at all
//! fails ("no rule evaluated"): an empty check list never passes.

use serde::{Deserialize, Serialize};

use crate::areas::Area;
use crate::catalog::{AutopilotKind, Domain};
use crate::geo::haversine_m;
use crate::ids::Uid;
use crate::intent::{IntentSpec, Task, TaskKind};
use crate::route::{Segment, route_for};
use crate::terrain::Surface;
use crate::world::{Fact, NavSource, TerrainInputs, VehicleFacts, WorldSnapshot};

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Hash, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum RuleId {
    Capability,
    Readiness,
    PlatformLimits,
    Domain,
    Geofence,
    Reserves,
    /// Rules 34: a group order: at least its minimum of members can take it (sent or waiting).
    Strength,
    /// Rules 34: a sub member's layer clears the seabed margin at its share's waypoints.
    Depth,
    /// Rules 34: the layout puts no two members of one domain within both minima on their
    /// shares (more members than its layers or rings hold refuses the group).
    Separation,
    /// Delivery orders: what the order itself needs before any rule reads the world: the parcel,
    /// the place, the order it names (delivery-orders.md section 5).
    Order,
    /// Delivery: battery and range reserve with wind (delivery-rules.md section 5).
    Energy,
    /// Delivery: the parcel against the platform's payload limit (section 6).
    Payload,
    /// Delivery: wind, gusts, visibility, precipitation, tide and current (section 7).
    Weather,
    /// Delivery: the drop zone's state and conditions (section 10).
    Dropzone,
    /// Delivery: whether the position fix can be trusted (section 9).
    NavIntegrity,
    /// Delivery: the failsafe plan and the link along the route (section 11).
    LostLink,
}

impl RuleId {
    pub fn as_str(self) -> &'static str {
        match self {
            RuleId::Capability => "capability",
            RuleId::Readiness => "readiness",
            RuleId::PlatformLimits => "platform_limits",
            RuleId::Domain => "domain",
            RuleId::Geofence => "geofence",
            RuleId::Reserves => "reserves",
            RuleId::Strength => "strength",
            RuleId::Depth => "depth",
            RuleId::Separation => "separation",
            RuleId::Order => "order",
            RuleId::Energy => "energy",
            RuleId::Payload => "payload",
            RuleId::Weather => "weather",
            RuleId::Dropzone => "dropzone",
            RuleId::NavIntegrity => "nav_integrity",
            RuleId::LostLink => "lost_link",
        }
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Outcome {
    Pass,
    Fail,
    /// Deliberately skipped (no terrain oracle; an rtl's unchecked return leg). Recorded;
    /// blocks consequential kinds only.
    NotEvaluated,
    /// Could not be verified, and a human must judge it (endurance unknown). Doesn't block
    /// the rules gate (except for consequential kinds); policy routes it to a human and
    /// never auto-approves it.
    Unverified,
    /// A delivery check passed the order's hard limits but found something a person should
    /// judge (a marginal reserve, a gust above its soft limit, an unconfirmed drop zone). It
    /// blocks nothing, and policy never auto-approves an order with one: the order goes to the
    /// inbox whatever its kind's tier says. Unlike `Unverified` (the check could not tell), the
    /// reason codes say what is marginal (delivery-rules.md section 1).
    Hold,
}

/// A change that would make a failing intent pass. Suggested, never applied silently.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(tag = "fix", rename_all = "snake_case")]
pub enum Fix {
    WidenRadius { radius_m: f64 },
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct CheckResult {
    pub rule: RuleId,
    /// The vehicle this result is about (every rule today is per vehicle).
    pub uid: Option<Uid>,
    pub outcome: Outcome,
    pub detail: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub fix: Option<Fix>,
    /// Rules 17: what a person must see though the check passed: a safety command (rtl) whose
    /// way home crosses land goes as ordered, and the bridge raises an inbox alert from this
    /// (`path_crosses_land`) while the order runs.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub warning: Option<String>,
    /// Rules 34: on a group order's failing result for one member, how it classes that member
    /// (waiting or excluded, [`crate::group::MemberClass`]) instead of failing the group, whose
    /// `strength` rule counts what is left. Absent on every other result. Logged as `member`.
    #[serde(default, rename = "member", skip_serializing_if = "Option::is_none")]
    pub class: Option<crate::group::MemberClass>,
    /// Delivery rules: the stable reason codes behind a `hold` or a `fail` (`GEOFENCE_NO_GO`,
    /// `ENERGY_MARGIN_THIN`, ...). `detail` states the numbers; the code is the key a proposer
    /// or a measure reads. Empty on a pass.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub codes: Vec<String>,
    /// Rules 10 ([`CHECK_FACTS_SINCE`]): the numbers behind each of `codes`, as data: what a
    /// person needs to judge the reason (the gust and its limits, the other vehicle and how close)
    /// without reading `detail`. Empty on a pass and under older rules.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub facts: Vec<CheckFact>,
}

/// Rules 10 ([`CHECK_FACTS_SINCE`]): one fact a reason code rests on. The console draws a row from
/// it (who, value, limit) instead of reading the check's sentence; `detail` still says the same in
/// words. Values are rounded to two decimals so a log reads plainly and replays exactly.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct CheckFact {
    /// The reason code it backs (one of the result's `codes`).
    pub code: String,
    /// What the value is: `gust`, `wind`, `visibility`, `precipitation`, `current`, `depth`,
    /// `clearance`, `freeboard`, `battery`, `parcel`, `approach`, `report_age`, `picture_age`,
    /// `people`, `look_age`, `approval`, `confirmed_age`, `accuracy`, `satellites`, `hdop`, `jump`,
    /// `position_age`, `range_error`, `speed`, `link_gap`, `failsafe`, `coverage`, `ahead`.
    pub what: String,
    /// Whom or where it is about, when not the order's own vehicle: another vehicle's uid, a
    /// track's id, a drop zone's or a hub's id.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub about: Option<String>,
    /// `about` in words, where its id is not a name a person knows (a track: "ship ROCK RUNNER").
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub label: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub value: Option<f64>,
    /// The unit of `value`, `soft` and `hard` (`m/s`, `m`, `kg`, `%`, `s`, `count`).
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub unit: String,
    /// Where the rule starts to hold (a soft limit, a marginal band's edge).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub soft: Option<f64>,
    /// Where the rule refuses (a hard limit, a minimum).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub hard: Option<f64>,
    /// The limits are a floor: the value must stay above them (a separation, a battery, a
    /// visibility); otherwise a ceiling.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub floor: bool,
    /// When it happens, seconds after the decision (a closest approach).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub in_s: Option<f64>,
    /// How old the fact behind it is, seconds (a look, a position report).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub age_s: Option<f64>,
    /// A value that is no number (`withdrawn`, `RTL after 10 s`).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub state: Option<String>,
}

/// A figure for a [`CheckFact`]: rounded to two decimals, and none when it is no number.
pub fn fact_num(v: f64) -> Option<f64> {
    v.is_finite().then(|| (v * 100.0).round() / 100.0)
}

impl CheckFact {
    /// A fact for `code` about `what`.
    pub fn new(code: &str, what: &str) -> CheckFact {
        CheckFact { code: code.to_string(), what: what.to_string(), ..CheckFact::default() }
    }

    /// Its value and unit.
    pub fn value(mut self, v: f64, unit: &str) -> CheckFact {
        self.value = fact_num(v);
        self.unit = unit.to_string();
        self
    }

    /// Its limits: where the rule holds and where it refuses.
    pub fn limits(mut self, soft: Option<f64>, hard: Option<f64>) -> CheckFact {
        self.soft = soft.and_then(fact_num);
        self.hard = hard.and_then(fact_num);
        self
    }

    /// The limits are a floor.
    pub fn floor(mut self) -> CheckFact {
        self.floor = true;
        self
    }

    pub fn about(mut self, id: impl Into<String>) -> CheckFact {
        self.about = Some(id.into());
        self
    }

    pub fn label(mut self, words: impl Into<String>) -> CheckFact {
        self.label = Some(words.into());
        self
    }

    pub fn in_s(mut self, s: f64) -> CheckFact {
        self.in_s = fact_num(s);
        self
    }

    pub fn age_s(mut self, s: f64) -> CheckFact {
        self.age_s = fact_num(s);
        self
    }

    pub fn state(mut self, words: impl Into<String>) -> CheckFact {
        self.state = Some(words.into());
        self
    }
}

impl CheckResult {
    pub fn new(rule: RuleId, uid: Option<&Uid>, outcome: Outcome, detail: impl Into<String>) -> Self {
        CheckResult {
            rule,
            uid: uid.cloned(),
            outcome,
            detail: detail.into(),
            fix: None,
            warning: None,
            class: None,
            codes: Vec::new(),
            facts: Vec::new(),
        }
    }

    /// This result with its reason codes.
    pub fn with_codes(mut self, codes: &[&str]) -> Self {
        self.codes = codes.iter().map(|c| (*c).to_string()).collect();
        self
    }
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Default, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum UnknownEndurance {
    /// No endurance figure: the result is `Unverified` ("not evaluated: endurance
    /// unknown"), which policy routes to a human. A battery already below the reserve
    /// still fails.
    #[default]
    Human,
    /// No endurance figure: the reserves rule can't evaluate, so it fails.
    Fail,
    /// No endurance figure: pass if the battery is above the reserve now (a weaker check,
    /// stated in the detail).
    BatteryNow,
}

/// The version of the decision rules: bumped whenever a change alters a decision (a new
/// check, another threshold or model, another detail text), so replay recomputes every log
/// with the rules it was produced under. `run.started` records it. FleetMesh starts at 1;
/// new behaviour is gated on a named `*_SINCE` constant set to the version that adds it
/// (never a literal), and replay is taught the same gate in the same change.
pub const RULES_VERSION: u32 = STREET_WAY_SINCE;

/// Rules 2: delivery points are approved ahead of time and a person is asked only about an
/// exception (docs/DECISIONS.md, 2026-11-25, "Routine deliveries need no person"). A drop zone
/// that carries a standing approval (`approval = "survey"` or `"customer"` in the places file), a
/// hub pad, or a zone a person approved with `confirm_drop_zone` passes the confirmation part of
/// the drop-zone rule with no time limit; any other zone holds `DZ_NOT_APPROVED` (it was
/// `DZ_UNCONFIRMED` within `confirm_valid_s` under rules 1). A `confirm_drop_zone` approves a
/// delivery point and needs no delivery waiting for it. `[rules.delivery.dropzone]
/// standing_approvals = false` restores the rules 1 procedure (the comparison setting).
pub const STANDING_APPROVALS_SINCE: u32 = 2;

/// Rules 3: the fleet keeps clear of the traffic it does not control, as the company's picture
/// shows it (docs/design/traffic.md, docs/DECISIONS.md 2026-11-25, "Other traffic: automation keeps
/// clear, a person hears of issues"). A delivery order's decision reads the picture
/// (`DeliveryInputs::picture`, cut to the tracks and receivers near the order, logged by value),
/// and the separation rule keeps a drone well clear of manned aircraft (2,000 ft and 250 ft) and
/// clear of other drones and of air tracks that broadcast nothing, a boat clear of ships under way
/// (a 0.25 nm closest approach, and out of a ship's way ahead of it) and of other vessels, each
/// along the tracker's prediction widened by its uncertainty; it holds an order whose route the
/// picture no longer covers or whose picture is stale. `[rules.delivery.separation.traffic]` holds
/// the figures (policy schema 3).
pub const TRAFFIC_SEPARATION_SINCE: u32 = 3;

/// Rules 4: every vehicle belongs to a home base, a hub, as a delivery fleet's vehicles belong to
/// their nest, hub or depot (docs/design/fleet-organisation.md, docs/DECISIONS.md 2026-11-25,
/// "The fleet is organised by home base"). The assigner's input names each candidate's home hub
/// (`dispatch.plan`'s `input.vehicles[].home`), and the way back of a trip it costs goes to that
/// hub, or to the hub nearest the drop zone when the battery would not cover the way home (under
/// rules 3 it went to the nearest hub always). No check reads it, and the policy file does not
/// change.
pub const HOME_BASE_SINCE: u32 = 4;

/// Rules 5: a hub sequences its own arrivals and departures, as a vertiport or a nest does, and
/// the separation rule predicts the fleet's own vehicles as they will move (docs/DECISIONS.md
/// 2026-11-25, "Hubs sequence their own traffic"; delivery-rules.md section 8). Who lands or leaves
/// first at a hub is automation's, never a person's:
///
/// - **Prediction.** Another of the fleet's vehicles with a dispatched route
///   (`DeliveryInputs::traffic[..].route`, the bridge fills it from rules 5) is predicted along it
///   at its platform's cruise speed (or faster, as it goes) and at rest at its end; one with no
///   route that is still (on the ground, or under [`STILL_MPS`]) is predicted where it is, never
///   carried off by the noise of its velocity estimate over the horizon; and the position
///   uncertainty that grows with time (`drift_mps`) stops growing once both vehicles of a pair are
///   at rest (the order's at its route's end, the other still or at its own). Before rules 5 every
///   other vehicle was carried along its velocity for the whole horizon, and two vehicles standing
///   still 150 m apart met at +300 s.
/// - **Parked vehicles.** One parked on a hub's stand (still, not in the air, inside the hub's
///   radius) is the hub's: not counted against an order while it is on the same hub's stands, nor
///   against an order that leaves or reaches that hub (its bays, berths and pads keep them clear);
///   one whose route ends on a hub's stand counts as parked there from the time it arrives.
/// - **Stands.** An order that does not move its vehicle (a pickup where it stands) has no route to
///   separate, and a pickup or a return may name a point within the hub's radius (the vehicle's
///   own stand, or a pad automation gave it) instead of the hub's centre point: the order rule
///   accepts a point within `radius_m` of the hub (5 m before rules 5).
/// - **Sequencing.** A meeting within `hub_zone_m` of a hub holds `SEP_HUB_ZONE` as before, and its
///   words say the hub sequences it (before rules 5: "a person decides who waits"); the dispatcher
///   waits it out and never sends the order to a person for it.
///
/// No minimum, threshold or policy key changed; the policy schema stays 3.
pub const HUB_SEQUENCING_SINCE: u32 = 5;

/// Rules 5: a vehicle of the fleet moving slower than this, m/s, with no route, is predicted at
/// rest ([`HUB_SEQUENCING_SINCE`]): a parked or hovering vehicle's velocity estimate is noise of
/// a few decimetres a second, which the old prediction carried for the whole horizon (90 m over
/// 300 s at 0.3 m/s) through a hub. The traffic rule's `underway_mps` for a vessel is the same
/// figure.
pub const STILL_MPS: f64 = 0.5;

/// Rules 6: the weather rule reads the ground and the water where the order takes its vehicle
/// (the samples within [`FLOOD_NEAR_M`] of its position, its route's points and its way back's
/// end), not every sample the world has (docs/DECISIONS.md 2026-11-25): a car's flood check
/// (`WX_FLOOD_RISK`) and a boat's depth under the keel (`TIDE_SHALLOW`, `TIDE_AGROUND`). Under
/// rules 5 and before, a water sample anywhere (a boat dock's seabed, 4 m under the tide) held
/// every car's order `WX_FLOOD_RISK`, and the shallowest water anywhere judged every boat's. The
/// wind, gusts, visibility and current are still the worst of every fresh sample, and no
/// threshold changed.
pub const FLOOD_ALONG_ROUTE_SINCE: u32 = 6;

/// Rules 6: how near the vehicle's position or one of its order's points a weather sample must be
/// for the ground and water checks to read it, m ([`FLOOD_ALONG_ROUTE_SINCE`]): the samples are
/// taken at the hubs, the open drop zones and the vehicles, so this keeps the order's own and
/// leaves a neighbouring dock's seabed out.
pub const FLOOD_NEAR_M: f64 = 60.0;

/// Rules 7: an AI watch officer triages the Inbox (docs/design/watch-officer.md, docs/DECISIONS.md
/// 2026-11-26, "The AI watch officer triages what reaches the person"). With the policy's
/// `[officer]` and its agent on watch (an MCP call within `absent_after_s`), each order waiting for
/// a person and each alert goes to the officer first ([`crate::officer::route`], logged as
/// `triage.routed` with its inputs); the Inbox shows the person only what the officer passed on,
/// what bypasses it, and what was not triaged by its deadline (`triage.released`). No decision's
/// checks or routing changed: an order the officer holds is `pending_approval` as before and
/// expires as before, and the officer approves nothing. The policy grows `[officer]` (schema 4).
pub const OFFICER_TRIAGE_SINCE: u32 = 7;

/// Rules 8: a person answers a pattern once with a play (docs/design/incidents.md, docs/DECISIONS.md
/// 2026-11-27, "One decision for a pattern"). A person adopts a play (`play.adopted`, with their
/// session) for a hub: a ground stop (no agent's pickup or delivery leaves it without a person) or
/// a limits play (an order held only for its codes, among `[plays] codes`, within its trip, mass
/// and battery limits, goes as the person decided). A parcel at or above its `except_priority` is
/// outside it. The engine fills the plays in force into each decision's inputs (`plays`) and the
/// policy routes by them ([`crate::plays::route`]); a play ends when the bridge's end condition
/// clears, when a person lifts it or at its `until_t` (`play.ended`). The policy grows `[plays]`
/// (schema 5), and a parcel's facts its priority and drop zone.
pub const PLAYS_SINCE: u32 = 8;

/// Rules 9: a ground stop may bring the hub's drones in the air home (docs/design/incidents.md
/// section 3, docs/DECISIONS.md 2026-12-02, "A ground stop can bring the fleet home"). A person
/// adopting a ground stop chooses `recall` (`play.adopted`'s play carries it): the dispatcher then
/// brings every vehicle on a delivery that left the play's hub back to its base with the parcel
/// aboard, by a return to the hub decided as any return is, and offers each parcel again once the
/// play lets it go (not a try). A parcel the play excepts (`except_priority`) carries on. Under
/// rules 8 a ground stop held departures only and its vehicles in the air carried on. No check,
/// threshold or policy key changed; the policy schema stays 5.
pub const GROUND_STOP_RECALL_SINCE: u32 = 9;

/// Rules 10: each reason code a delivery check gives carries the facts it rests on as data
/// ([`CheckResult::facts`], docs/DECISIONS.md 2026-12-02, "A decision card shows the minimum"): the
/// value, its unit, the soft and hard limits and whether they are a floor, whom or where it is about
/// (another vehicle, a track, a drop zone, a hub), when, and how old. The console draws a card's
/// rows from them instead of reading the sentence in `detail`, which is unchanged. No outcome,
/// code, threshold or policy key changed; the policy schema stays 5.
pub const CHECK_FACTS_SINCE: u32 = 10;

/// Rules 11: each order gets a class by who is at risk from it ([`crate::risk`],
/// docs/design/risk-matrix.md section 3, docs/DECISIONS.md 2026-12-02, "Who is aboard sets the
/// threshold"): `cargo_only` (no one aboard, beneath or around), `people_near` (a crew aboard
/// (the catalog's `crew`), a route over a `populated` area, a vehicle on a street, dangerous goods
/// aboard or fetched) or `passengers` (people carried for the trip: a vehicle's reported
/// `passengers`, or a platform with `seats` that reported no count), the highest that applies.
/// What cannot be shown clear of people (a route that cannot be placed, no area set) counts as
/// `people_near`. The check logs it with the counts behind it (`check.result.risk`) and replay
/// derives it again from the logged inputs. Nothing routes by it yet: no outcome, code, threshold
/// or policy key changed; the policy schema stays 5.
pub const RISK_CLASS_SINCE: u32 = 11;

/// Rules 12: the decision matrix on today's holds (docs/design/risk-matrix.md section 4, the
/// policy's `[risk]`, schema 6). An order held for a code the policy names as a condition against
/// the vehicle's own limit (`[risk] codes`: the marginal band) gets its class's cell
/// ([`crate::risk::route_matrix`], logged in `policy.decision` as `matrix`): `ask_go` (held, and at
/// its deadline checked again and sent if it still passes and still goes on: `approval.went_on`),
/// `ask_safe` (held, nothing sent at its deadline, as before), `stop` (held, and approved only with
/// a typed reason: an override) or `go` (sent). A hold the policy does not name makes `ask_go` and
/// `go` an `ask_safe`. With no `[risk]`, or for an order with no such hold, nothing changes.
pub const RISK_MATRIX_SINCE: u32 = 12;

/// Rules 13: an aircraft's leg goes round the fleet's own aircraft holding still on it (bd
/// fleetmesh-bbr). Before, a leg the separation rule held for one of ours hovering in its way
/// (its order held for traffic, the weather or a person) waited for it to move, and a return held
/// behind it waited as long, minutes on end in wind-event, often for good. Now the planner
/// ([`crate::plan::holders`]) routes the transit leg of an aircraft's pickup, delivery or return
/// round each of ours in the air, still and with no route, at the height the leg flies and nearer
/// it than the separation rule keeps (the air minimum widened by the drift until the leg reaches
/// it, times the marginal factor) plus a grid cell; the plan is logged with the decision
/// (`route_plans`, its `met` naming the fleet's aircraft), replay plans it again from the logged
/// traffic, and the routed leg is judged by every rule as any leg is (the separation rule names
/// the detour). One within that room of either end of the leg is not gone round: a departure from
/// beside it or an arrival under it is the hub's to sequence (`SEP_HUB_ZONE`, waited out as
/// before). And one of ours holding still that the order's vehicle is already within the
/// minimum of (two drones braked side by side: in wind-event two held a return each 5 m apart for
/// good, since every route starts inside the minimum) is judged from when the route has left it
/// past the marginal band, provided the route never comes nearer to it than three quarters of the
/// distance now; a route through it, or one under way, is judged as before. No minimum,
/// threshold, outcome or policy key changed; the policy schema stays 6.
pub const FLEET_DETOUR_SINCE: u32 = 13;

/// Rules 14: the hub keeps its arrivals in order (bd fleetmesh-r1c). Under rules 13 a return that
/// waited for the hub to sequence it reserved nothing, and every later order whose own check was
/// clear went first: in wind-event one waited nine minutes while later arrivals landed. From rules
/// 14 the bridge marks each of ours whose return waits only on the fleet's own sequencing with
/// since when and where it waits to fly (`TrafficFact::queued_since`, `queued_to`), and the
/// separation rule judges an order against the place of each one queued before its own vehicle
/// (or queued at the same time with the lower uid) as well as against where it hovers: as if it
/// flew to its stand now, at the order's own vehicle's cruise speed and height, parked once there.
/// A later arrival that would meet it in the hub zone waits for it (`SEP_HUB_ZONE`), unless the
/// later one is in its way now (within the marginal band of the air minimum of its way to its
/// stand): that one must move first, and keeping the place against it held both. And an order
/// whose route ends on a hub's stand is parked there from when it arrives: the times after its own
/// arrival are the hub's, as another's are after it arrives (rules 5), so two arrivals no longer
/// hold each other over a meeting that would happen after one has landed. And rules 13's leaving
/// of one of ours holding still applies from within its marginal band too, not only from within
/// the minimum (two braked 65 m apart held each other in wind-event: one marginal at +0 s, the
/// other's way through it). No minimum, threshold, outcome or policy key changed; the policy
/// schema stays 6.
pub const HUB_QUEUE_SINCE: u32 = 14;

/// Rules 15: the separation rule predicts each other aircraft of ours at its own cruise speed and
/// height (bd fleetmesh-fzi). Rules 5 said one with a dispatched route flies it at its platform's
/// cruise speed and height, but the rule read that platform from the world an order's checks are
/// given, which holds only the order's own vehicles: another aircraft of ours was taken at the
/// speed and height it had at the moment (a drone on its stand or climbing off it: still, and
/// below the vertical minimum of the order's cruise), and passed unseen. In harbour-city two drones
/// leaving the Marina together for one drop zone, and others crossing at one height, came within
/// metres. From rules 15 the bridge logs each of ours' cruise speed and height with its traffic
/// fact (`TrafficFact::cruise_mps`, `cruise_alt_m`) and the rule reads them. No minimum, threshold
/// or policy key changed; the policy schema stays 6.
pub const FLEET_CRUISE_SINCE: u32 = 15;

/// Rules 15: a drop zone takes one of ours at a time (bd fleetmesh-fzi). An aircraft comes down to
/// its release height over its zone, so the height two of ours have now does not separate them
/// there: from rules 15, an order whose route ends at a drop zone meets another of ours that is at
/// that zone, or bound for it, whatever their heights (the vertical minimum is not credited while
/// both are within the air minimum of the zone), and the meeting is refused `SEP_ROUTE_CONFLICT`
/// with the zone named, a short delay its fix: the dispatcher waits it out and its parcel loses no
/// try. Under rules 14 a drone over its zone at its 10 m release hover was 70 m below another's
/// cruise and passed, and the second came down onto the first. The other side of the same fact:
/// another of ours bound for a drop zone is taken, once it has arrived there, at no more than the
/// air-over-ground height (`air_over_ground_m`), not at its cruise, so an order passing over that
/// zone at its own cruise is clear of it by height (rules 15's cruise heights alone held every
/// route within the air minimum of a zone where one of ours was bound). No minimum, threshold or
/// policy key changed.
pub const DROP_ZONE_TURNS_SINCE: u32 = 15;

/// Rules 15: the assigner gives a vehicle a parcel only when its battery covers the trip as the
/// energy rule judges it, wind margin and hold band included (bd fleetmesh-7ad). Under rules 14 it
/// asked only that the battery less the trip's energy leave the reserve, so a drone was given a
/// parcel the energy rule then refused or held thin the moment it was loaded (in a silent
/// harbour-city hour five parcels failed that way, refused a second after loading). The fit is now
/// `battery - energy x (1 + wind_margin) >= reserve + hold_band_pct`, the trip costed as before.
/// No check, threshold or policy key changed; replay re-runs the assigner under the log's rules.
pub const ASSIGN_MARGIN_SINCE: u32 = 15;

/// Rules 15: a boat's, sub's or ground vehicle's whole route keeps to its surface (bd
/// fleetmesh-3mq). Under rules 14 the planner ([`crate::plan`]) routed only the transit to a task
/// (and a patrol's or transit's own legs) round land and no-go areas; a delivery's or a reroute's
/// own legs (from the route points its proposer gave, such as a detour round other traffic, to the
/// drop zone) and the return leg home were judged straight, and refused when they met land: in
/// coastal-boat a delivery to the Sausalito mooring by way of a detour crossed Alcatraz, and every
/// delivery out through the Golden Gate had a way home across the Presidio. Now those legs are
/// planned the same way (the same grid, search, clearances and bounds), logged with the decision
/// (`route_plans`) and replanned by replay from their own grids; a delivery or reroute is sent
/// along its routed legs (`intent.dispatched.path`). The return leg's plan is the way home the
/// rules judge (the domain rule, the geofence, the approved area): no order carries it, since the
/// dispatcher sends each vehicle home with a return of its own (planned as any transit), and a
/// firmware's lost-link RTL still runs straight home (rally points and SmartRTL, which would follow
/// it, are not modelled; the domain rule's detail names the routed return). An aircraft's return is
/// not planned (it keeps only to the no-go areas, as before). No minimum, threshold, outcome or
/// policy key changed; the policy schema stays 6.
pub const SURFACE_ROUTE_SINCE: u32 = 15;

/// Rules 16: the separation rule predicts how each of our aircraft climbs out to its cruise (bd
/// fleetmesh-sff). Under rules 15 an aircraft of ours with a route to fly, this order's or
/// another's, was taken at its cruise height from now, the one on its stand and the one climbing
/// off the next stand alike: at a hub whose stands are a few metres apart every departure met the
/// one before it at +0 s (`SEP_HUB_ZONE`) until that one had flown clear of the marginal band, and
/// wind-event's hub launched a drone about every 25 s. From rules 16 the bridge logs each of ours'
/// climb rate (the catalog's `climb_mps`) and, for an aircraft that takes off straight up, the
/// height its mission rises to where it stands before it sets off (`TrafficFact::climb_mps`,
/// `takeoff_m`; the order's own vehicle's in its own fact). The rule then predicts each of ours
/// whose route starts below its cruise: its height rises from where it is at its climb rate to its
/// cruise, and one on the ground first rises where it stands to its takeoff height and sets off
/// along its route only then (its arrival, and the time the pair's uncertainty grows, as much
/// later). Two leaving a few seconds apart are apart by height while both climb and then, on
/// diverging ways, by distance; one rising beside another hovering low, or under one at its
/// cruise, meets it at its height. Without the facts (a log made before rules 16, or a platform
/// with no climb rate) the aircraft is taken at its cruise as before. No minimum, threshold or
/// policy key changed; the policy schema stays 6.
pub const CLIMB_OUT_SINCE: u32 = 16;

/// Rules 17: a hub works as a drone nest does, each aircraft of ours in its own pad column (bd
/// fleetmesh-sff, fleetmesh-3q3). A nest keeps its aircraft a few metres apart, each rising from
/// and coming down to its own pad, which no en-route minimum allows; under rules 16 the 50 m / 30 m
/// air minimum held inside the hub zone too. From rules 17 an aircraft of ours is in its pad column
/// while it rises where it stands at a hub (its takeoff, [`CLIMB_OUT_SINCE`]), while it comes down
/// to or hovers over a hub's pad drop zone it delivers to, while it hovers still in the air within
/// a hub's radius (over a stand or pad), and while it holds at one of a hub's holding positions
/// ([`crate::delivery_rules::holding_positions`]: a ring just outside the hub's pads and zone, a
/// layer above every cruise). Two of ours each in its own column are held to `pad_column_m` apart
/// (`[rules.delivery.separation]`, 4 m: the stands' spacing in the scenarios) and to nothing more;
/// two closer than that are in one column, a meeting whatever their heights, so a column takes one
/// aircraft at a time. The full minimum still holds once either has left its column (its
/// transition to cruise) and against any other aircraft. A delivery to a hub's pad is no longer
/// taken as parked once it arrives (it hovers there to release, and one drone came down onto
/// another hovering there under rules 16), and a `hold` may name a hub's holding position
/// (`Task::Hold::at`): the separation rule judges its way there at the vehicle's cruise and its
/// climb into the holding layer. The policy grows `pad_column_m` (schema 7).
pub const PAD_COLUMN_SINCE: u32 = 17;

/// Rules 18: the hub looks after an aircraft short of energy (bd fleetmesh-pv9). Under rules 17 a
/// holder whose battery would not last its wait was put first in the hub's queue, but a departure
/// from the hub's stands was always "in its way" (its stand lies by the holder's way in) and went
/// before it, so a drone put first could hold for minutes and land short. From rules 18 a place in
/// the hub's queue may be **energy first** (`TrafficFact::energy_short_at`: when its spare energy,
/// the battery above its reserve and its way in, runs out): it goes before every other place, the
/// one short soonest first, and an order whose vehicle is on the ground (a departure from its stand,
/// a visitor leaving another hub) waits for it wherever it meets its way in; only one already in the
/// air in its way goes first, since it must move. The dispatcher marks a holder energy first from
/// the engine's own energy model, `[rules.delivery.hub] energy_lead_s` before its spare would no
/// longer last its expected wait, diverts one that would not last even first to another hub, and
/// after a ground stop or a wind hold at a hub brings that hub's waiting returns in first, by
/// energy, for `release_s` (dispatch.md, "Arrival holds"). The policy grows `[rules.delivery.hub]
/// turn_s`, `energy_lead_s` and `release_s` (schema 8).
pub const ENERGY_PRIORITY_SINCE: u32 = 18;

/// Rules 19: a vessel keeps watch on its own position and on the vessels around it (bd
/// fleetmesh-nwz, fleetmesh-82y; docs/design/link-and-gnss.md section 6.1, delivery-rules.md
/// sections 8.1 and 9).
///
/// - **Its position against its own sensors.** A spoofed receiver reports a good fix (satellites,
///   DOP and fix type stay healthy), so the fix's flags never showed it, and the range check had
///   no range to compare. From rules 19 the bridge keeps, for each of our vessels, a dead
///   reckoning from what the vessel's own compass, speed log (its speed through the water) and
///   the modelled current say, and compares the GNSS track with it (`NavFacts::dr_offset_m` over
///   `dr_span_s`); and the depth its echo sounder reads with the charted depth, tide included, at
///   the position it reports (`sounded_depth_m`, `chart_depth_m`). The navigation rule holds a
///   position untrusted when the track has left the dead reckoning by more than
///   `dr_tol_m + dr_drift_mps x dr_span_s` (`NAV_DR_MISMATCH`), or the sounder and the chart
///   disagree by more than `depth_tol_m + depth_tol_frac x` the charted depth
///   (`NAV_DEPTH_MISMATCH`): `[rules.delivery.nav.cross_check]`. What untrusted means is
///   unchanged (orders that depend on the position are refused, a return is held for a person).
/// - **Other vessels within what a vessel can do.** The tracker's constant-velocity filter grows
///   a track's uncertainty as time to the power one and a half, and a vessel reporting itself moored or
///   at anchor reports every three minutes, so a moored ferry's 1-sigma was 300 m and more and a
///   radar-only small craft's 140 m a minute ahead: boats stopped for a fifth to two fifths of a
///   run. From rules 19 a surface track's predicted 1-sigma grows from its present one at most
///   `surface_sigma_mps` (`[rules.delivery.separation.traffic]`), and one that reports itself
///   moored or at anchor is taken where it is within `moored_sigma_m`. Minimums are unchanged.
///
/// The policy grows `[rules.delivery.nav.cross_check]` and the two traffic keys (schema 9).
pub const VESSEL_WATCH_SINCE: u32 = 19;

/// Rules 22: the dispatcher knows each parcel's commitment (docs/design/decision-stakes.md steps 3
/// and 5, docs/DECISIONS.md 2026-12-05, "Commitments with penalties"). It shipped
/// first of the three changes built together on 2026-12-05, so a log that says rules 22 has this
/// and neither of the others: the officer's turn-down beside our own spacing is rules 23
/// ([`TURN_DOWN_SPACING_SINCE`]) and the response to faults rules 24 ([`FAULT_RESPONSE_SINCE`]).
/// (They were numbered 20 and 21 at first and gated below 22, so one "rules 22" header could mean
/// three behaviours; they were renumbered on 2026-12-06. A log made in between says rules 22 and
/// replays as rules 22: one with a vehicle's damage fact is flagged by its marker.)
///
/// - **The order parcels are placed in.** A parcel's job carries a commitment from the price list
///   (`sim/prices.toml`, measurement only until now): its cut-off (when the commitment is lost) and
///   its stake (its price and what missing the cut-off costs). The bridge puts them in the
///   assigner's input for each open parcel whose class has a cut-off
///   ([`crate::dispatch::OpenParcel::cutoff`], `stake_usd`, logged with the plan), and the assigner
///   places, after the priority 3 parcels (unchanged, first), the parcels within
///   [`crate::dispatch::COMMIT_HORIZON_S`] (or `[dispatch] commit_horizon_s`) of a cut-off not yet
///   passed, nearest the cut-off first and the larger stake on a tie, then the rest as before
///   (priority, due time, id). Only the order changes: every check, margin and fit applies as
///   before, so a parcel is never sent where it would not have been. Under rules 19 the order was
///   priority, due time and id.
/// - **Departures that wait their hub's turn** (bridge, bd fleetmesh-zn2): a loaded vehicle on the
///   ground at its hub whose delivery is held both for the hub's sequencing (`SEP_HUB_ZONE`,
///   `SEP_MARGINAL`) and for a person waits its turn first, and the person is asked once the hub
///   lets it go, so the approval clock runs only while the person is the one it waits on. Under
///   rules 19 it was sent to the Inbox at once and often expired while it waited its turn. And the
///   deliveries retried in one step are tried nearest cut-off first, so the hub's next departure
///   slot goes to the parcel with the most at stake.
///
/// No check, threshold, outcome or policy key changed; the policy schema stays 9.
pub const COMMITMENTS_SINCE: u32 = 22;

/// Rules 23: the watch officer may turn down a dispatcher's order
/// held for one of `[officer.handle.turn_down] codes` with our own fleet's spacing beside it
/// ([`crate::officer::SPACING_CODES`]: the hub's sequencing, our own routes crossing), as that
/// spacing rides along in a pattern (incidents.md section 2): automation keeps it whatever the
/// order, and an order not sent needs none. Under older rules every code had to be listed, so a
/// route into an active restriction that also met the hub's sequencing was the person's (3 of the
/// 22 held orders the AI officer escalated in a one-site harbour-city hour, 3 of 13 in the first
/// half hour at four sites, 2026-12-05). Spacing alone is still never turned down. Logs nothing
/// new: replay checks a turn-down under the log's rules ([`RulesConfig::turn_down_spacing`]).
///
/// The same version gates the incidents' grouping by a whole cause (the bridge's incidents.rs,
/// 2026-12-05): an item whose codes span families is a pattern of that whole set ("traffic and
/// weather") from rules 23, and in no pattern under older rules. A view, never logged, but it
/// changes what the officer and the person are shown, so it moves with a version.
pub const TURN_DOWN_SPACING_SINCE: u32 = 23;

/// Rules 24: the bridge's response to the disruptions of docs/design/disruptions.md (the seeded
/// draw and the faults the simulator puts on the world).
///
/// - **A vehicle that came down.** A vehicle that reports it lost its propulsion in its own words
///   (ArduPilot's "Potential Thrust Loss", "Parachute: Released", a crash check's "Crash:
///   Disarming"), or whose motors stopped while it was in the air, carries its damage fact
///   (`VehicleFacts::damage`, `mobility`), logged with the decision's inputs from rules 24 (older
///   rules' inputs leave it out). The order rule refuses an order that would move it
///   (`ORDER_VEHICLE_DOWN`: a pickup, a delivery, a reroute, a return, an RTL, a swap) until it is
///   recovered; a hold, a landing or an abort stay its own.
/// - **A hub that reports itself out** (its power: no charging, nothing loaded or swapped) is
///   closed in the places the checks and the dispatcher read while it is out (`ORDER_HUB_CLOSED`, as
///   any closed hub), and the person is told (`hub_outage`).
/// - **A pop-up restriction** the authority publishes during a run joins the area set the checks
///   read when it is published (`areas.loaded`), never before; a vehicle whose way ahead enters it
///   is held where it is and the person told (`restriction_ahead`).
/// - A vehicle that came down is raised once (`vehicle_down`) and its other alerts fold into it.
pub const FAULT_RESPONSE_SINCE: u32 = 24;

/// Rules 25: the faults put a decision to the person, and the person has the controls the good
/// decisions need (docs/design/disruptions.md, docs/design/incidents.md section 3, bd
/// fleetmesh-8ab.21). One version for one change: every fault scenario reached the person as a
/// notice, and whatever the person did the run came out the same.
///
/// - **New plays** ([`crate::plays::PlayKind`]), each a person's, logged as `play.adopted` and
///   lifted by a person (`play.ended`): a **closure** (a keep-out the person publishes round a
///   place: the bridge adds it to the area set the checks read, so routes are planned round it or
///   held short), a **stand-down** (no agent's pickup or delivery for the vehicles it names, a
///   platform's release or a pack batch, until a person lifts it: `(stand down)`, routed to a
///   person by [`crate::plays::route_stand_down`]) and a **divert** (a hub's waiting parcels and
///   the vehicles based there go to another hub or to ground couriers: the bridge's dispatcher).
///   A ground stop may lift itself when the visibility at its hub is back over the platforms'
///   minimum (the bridge), as it does when the wind drops.
/// - **The bridge's own response** (no field of a decision's inputs changes shape): a hub whose
///   power is out stays open (its chargers stop, its charged packs are what it has); a vehicle
///   the keep-out monitor holds short is not a delivery try, and its parcel is not offered through
///   the area while the person's `restriction_ahead` stands; a vehicle that landed away from a hub
///   is not moved again without a person (`landed_away`); a vehicle already landing gets no
///   `land_now` card; orders at a hub under a ground stop, a weather hard limit or a closure are
///   declined at intake (logged, no commitment); the alerts the bridge derives are logged whether
///   or not an officer is on watch.
/// - The policy grows `[console]` (schema 10): whether a weather hold's card shows the parcel's
///   stake, and the scripted operators' handling time per item kind.
pub const FAULT_DECISIONS_SINCE: u32 = 25;

/// Rules 26: the bridge reads the evidence the faults leave, so the decisions rules 25 gave the
/// person reach them (docs/design/disruptions.md section 3.3, bd fleetmesh-8ab.21). One version for
/// one change, the last before the officer's measurement: each piece made a fault scenario's
/// decision moot or its record wrong.
///
/// - **A pack whose voltage disagrees with its gauge** (`pack_suspect`, a decision alert): the
///   voltage the vehicle reports (SYS_STATUS) against what its gauge's charge implies on the
///   notional pack, for long enough to be no noise, raised once a vehicle, naming its pack batch,
///   with a stand-down of that batch among its controls. Under rules 25 the voltage was not read.
/// - **A vehicle its own failsafe landed away from a hub** is raised as `landed_away` whatever put
///   it down (a battery failsafe too, which under rules 25 kept it from the dispatcher and so from
///   the person), and one a crew has brought back to a hub waits no more: what it carried is at
///   that hub again (not a try).
/// - **The drop-time look reads the visibility at the drop point**: under the look's minimum it
///   cannot tell whether the point is clear, so the drop waits and the parcel comes home (a missed
///   drop in fog).
/// - **A hub outage's estimate** that slips (the utility's revised time) is put to the person
///   again with the new estimate.
/// - **The bridge's own draws keyed by name** (its demand, a drop zone's busy pattern) fold whole
///   words through the mixer: the old key XORed each byte into the generator's counter, where two
///   names could meet (under seed 11, drop zones dz-wind-03 and dz-wind-10 drew one busy
///   pattern). So a rules 26 run's demand differs from a rules 25 run's on the same seed.
///
/// Nothing here changes a check, a field of a decision's inputs or the plan: every piece is the
/// bridge's and is logged by value (its alerts, the look's result, the parcels and their orders),
/// so, as rules 23, it adds no marker; replay checks each decision under the log's rules.
pub const FAULT_EVIDENCE_SINCE: u32 = 26;

/// Rules 27: a pattern of marginal-condition holds is answered whole by the one decision a person
/// makes for it (docs/design/disruptions.md section 8, docs/design/incidents.md section 3). The
/// officer's measurement of 2026-12-06 found about 780 orders an hour at four sites held for
/// marginal visibility alone or beside other traffic, each a single card, and nothing a person could
/// adopt once to answer them.
///
/// - **A limits play answers the orders of its pattern already waiting** (the bridge): adopted, it
///   has the dispatcher withdraw its own pickups and deliveries waiting for a person that the play
///   would send (from its hub, within its limits, not excepted, held only for its codes and for what
///   automation waits out), not a try, and propose them again, when the engine routes them by the
///   play. Under older rules they stayed with the person.
/// - **What automation waits out beside a play's codes is waited out** (the bridge): an order held
///   for a limits play's codes and for other traffic, a stale picture, the hub's sequencing or a drop
///   zone that does not look clear (`WAIT_OUT`) waits at the hub until only the play's codes hold
///   it, when the play sends it. Under older rules it went to the person with every code.
/// - **Other traffic rides along in the officer's turn-down** ([`crate::officer::TurnDown`]): an
///   order held for a code the officer may turn down may also be held for other traffic or a stale
///   picture ([`crate::officer::WAITED_OUT`]), since not flying is never made riskier by other
///   traffic and automation waits it out either way. Under rules 23 to 26 only our own spacing rode
///   along. Replay checks each turn-down under the log's rules.
/// - The policy grows `[plays] visibility_as_group` (schema 11): whether a person may answer
///   marginal-visibility holds with one limits play (on); off, a limits play may not name
///   `WX_VISIBILITY_MARGINAL` and each such hold is decided on its own. Dropped from the logged
///   policy under older rules and flagged by its marker.
pub const PATTERN_LIMITS_SINCE: u32 = 27;

/// Rules 28: what went silent gets a signal (docs/design/disruptions.md section 8, the officer-chain
/// audit of 2026-12-06, B2). All the bridge's, each logged by value:
///
/// - **A commitment about to be missed** (`parcel_at_risk`): an open parcel whose earliest feasible
///   arrival (from its hub or its vehicle, at the fastest cruise of the platforms based there) is
///   past its due time or cut-off less `[alerts] at_risk_margin_s`, raised once a parcel and grouped
///   by hub into a pattern; one a ground courier could still reach in time offers that control,
///   one nothing can help any more is a notice. Under rules 27 nothing was raised.
/// - **A parcel failed through its returns** (a person's rejections, the officer's turn-downs,
///   lost-link returns, drops not clear) raises `delivery_failed` as any other failure; the last
///   drop not clear says so as `delivery_failed`, never as the settleable `drop_not_clear`.
/// - **Vehicles left to drain**: one its battery failsafe brought home to a hub gets a fresh pack
///   (its return job no longer outlives the return); one idle at a hub under the swap threshold is
///   swapped or charged; one held short of an area or hovering in the hub's sequencing is checked
///   against its energy and raised (`hold_energy`, a new round) before its own failsafe would act;
///   and the hub's sequencing lets a recalled vehicle, or one on a person's safety order, in first.
pub const SILENT_SIGNALS_SINCE: u32 = 28;

/// Rules 28: a vehicle's coming down is read from more than its own words (the audit's B3, B5):
///
/// - **Across a link gap** an aircraft found disarmed when its link returns came down only if its
///   altitude after the gap says it is still up, or its heartbeat says `MAV_STATE_EMERGENCY` (the
///   stand-ins' and ArduPlane's crashed state, which every heartbeat repeats); one on the ground
///   after the gap landed. Under rules 27 the altitude from before the gap was read, and a normal
///   landing during a dropout was "motors stopped in the air".
/// - **A heartbeat's emergency** is damage evidence of its own, so a crash whose one text frame was
///   lost is a vehicle down, never "landed away, fly it on"; a vehicle in emergency is never landed
///   away.
/// - **The cause on a down card** (`cause`) is classified with the pack (its battery failsafe, a
///   pack read low for its gauge: `pack`) and with the bridge's own weather at the place and time (a
///   gust over the platform's soft limit there: `weather`) before the autopilot's words; the card
///   offers the matching remedy (the pack batch's stand-down; a ground stop that recalls, lifted
///   by the gust; the release's and the airframe batch's), and a landing's cause is fixed when it
///   is raised, so its field and its words agree.
pub const DOWN_EVIDENCE_SINCE: u32 = 28;

/// Rules 28: every alert offers a control that changes its outcome, and the loops close (the
/// audit's A2, B4):
///
/// - a failed parcel may be ordered again (`order_again`: back at its hub with fresh tries); a
///   vehicle whose return failed may be landed or sent home by the person (`land`, `home`: their
///   own orders, decided as any is); a vehicle whose position is suspect may be kept stopped until
///   the person releases it (`hold`, `release`); a pattern of lost links at one hub (a tower's
///   outage) offers a ground stop;
/// - a card held short of an area closes once its vehicle no longer waits on it (a recall took
///   it home); a person's own closure sends round it, without a card each, every vehicle whose drop
///   is outside it;
/// - a stand-down lasts up to the policy's `[plays] stand_down_max_s` (a fault's stand-down lasts
///   until its vehicles are inspected, not the hour a ground stop does), refused past it under
///   older rules' `max_s`; a play whose time runs out is raised again (`play_expired`), with the
///   control to adopt it again. The policy key is dropped from the logged policy under older rules
///   and found by its marker (`policy.plays.stand_down_max_s`) under an older header.
pub const ALERT_CONTROLS_SINCE: u32 = 28;

/// Rules 28: the watch officer never delays what it cannot settle (the audit's B6, B8):
///
/// - **Straight to the person, advice after.** An item the officer could only pass on (an alert
///   not in `[officer.handle] alerts`; an order it may not turn down) goes to the person at once
///   ([`crate::officer::route_under`]: `Route::Person` with `advise`), and the officer's verdict on
///   it, an escalation only, is its advice, shown on the card when it comes. Replay re-derives the
///   routing under the log's rules and accepts an escalation on an advised item.
/// - **Presence by turns, not polls.** The officer that polls but has not acted (any call but its
///   change feed's poll) within `[officer] answer_within_s` of an item it holds is off watch, as an
///   absent one is, until it acts again (the bridge's; `triage.watch` logs it).
/// - **Its timings are the policy's.** `[officer.deadline_s]` is set from the measured turn (median
///   36 to 43 s, 90th percentile 95 to 127 s), and the drivers' batching waits are the policy's
///   `[officer.wake]` (logged with the run). Both keys are dropped from the logged policy under
///   older rules and found by their markers under an older header.
pub const OFFICER_ADVISES_SINCE: u32 = 28;

/// Rules 28: triage can change its mind (the audit's B7). An alert whose kind changes on the same
/// subject (an order's alert from `not_moving` to `task_failed`, a parcel's from `drop_not_clear`
/// to `delivery_failed`) is a new alert, its kind in its id (`<kind>@op:<id>`,
/// `<kind>@delivery:<parcel>`), so neither the officer's verdict nor the person's "Seen" on the
/// first carries to the second; an item whose severity changes under the same id is closed
/// (`triage.closed`, why "changed") and routed again, a new triage round; and every change of
/// kind or severity on a subject is logged (an `alert` record, phase `changed`). The bridge's;
/// replay reads the closings and routings as it reads any.
pub const TRIAGE_ROUNDS_SINCE: u32 = 28;

/// Rules 28: a ground courier and a van between hubs take the time the policy's `[couriers]` says
/// (the audit's B9): a courier comes to the hub (`pickup_s`), then rides the streets (`detour`
/// times the straight line at `speed_mps`); under rules 27 a minute's handoff and a straight line
/// at 4.5 m/s made a courier look like it saved parcels no courier could. What a courier can still
/// bring in time, and when its parcel counts delivered, are the bridge's, logged by value (each
/// `parcel` event of state `courier` or `diverted` with its time and its trip). The section is
/// dropped from the logged policy under older rules and found by its marker (`policy.couriers`).
pub const COURIER_TIMES_SINCE: u32 = 28;

/// Rules 28: a condition that comes and goes is one alert, not one each time (the audit's B7 on
/// `traffic_picture_degraded` and `fleet_conflict`): those two stay shown until their condition has
/// been quiet for `[alerts] repeat_quiet_s`, where they went after 20 or 30 s and came back as new
/// alerts, each triaged and counted again. The bridge's, logged by value.
pub const REPEAT_DAMPING_SINCE: u32 = 28;

/// Rules 28: our own drone in a link gap is not traffic (the audit's B1, the "ghost" non-cooperative
/// tracks). The tracker drops sensors' detections of our own vehicles against where the bridge
/// knows them, if that is under five seconds old; in a link gap the bridge's last position grew
/// older, so the drone itself, seen by another's detect-and-avoid, became a track that broadcasts
/// nothing, 7 to 20 m from it, raised as `traffic_noncooperative_near` and kept clear of. From
/// rules 28 a vehicle not heard for a while is given to the tracker where it was last heard and
/// where its last velocity would have taken it, both stamped now, for up to two minutes. The
/// bridge's; the picture it builds is logged by value with each decision.
pub const OWN_IN_GAPS_SINCE: u32 = 28;

/// Rules 28: visibility is read where the order goes (the audit's item 7; the runner's finding that
/// fog anywhere held every order everywhere: 810 of 831 held orders at 4 sites). The weather rule
/// took the lowest visibility of every fresh sample in the run; from rules 28 it takes the lowest
/// within [`VIS_ALONG_M`] of the order's own points (the vehicle, its hub, its drop: the points the
/// rules 6 ground and water checks read), and where no sample is that near, the one nearest to
/// them. Its fact names where it was read and whether that was along the route. Wind, gusts and
/// rain are read as before.
pub const VIS_ALONG_ROUTE_SINCE: u32 = 28;

/// Rules 28: an aircraft's own land detector says whether it is down (the runner's finding:
/// `landed_away` raised with the drone at 4 to 6 m, still descending, under the bridge's 5 m
/// airborne mark). The bridge asks aircraft for EXTENDED_SYS_STATE; where it has a fresh
/// `landed_state`, a vehicle is on the ground for `landed_away` only when that says ON_GROUND, and
/// never while it says IN_AIR, TAKEOFF or LANDING; with none, the 5 m mark as before. The
/// bridge's; the alert and its wait are logged.
pub const LANDED_STATE_SINCE: u32 = 28;

/// Rules 28: a stand-down that ends by inspection, scoped to the evidence (the runner's finding:
/// at 4 sites the careful person stood down a whole release and airframe batch, recalled, until
/// lifted, after each drawn motor loss with no common cause, and lost more than the careless one).
/// The policy's `[plays.stand_down]` ([`crate::plays::StandDownScope`]) says how: a vehicle of a
/// stand-down at a hub, on the ground and disarmed, is inspected by the hub's crew for
/// `inspect_s` and then released from it (`play.released`, the bridge's; the engine takes it out
/// of the play's vehicles, and replay with it); a play whose vehicles are all inspected ends. The
/// bridge offers on a single down a bounded stand-down that recalls nothing (`first_max_s`), and
/// the recalled one until lifted only on a second down of the same release or batch within
/// `widen_within_s`; and a release's (its software) or an airframe batch's (its hardware) only
/// where the down's cause is evidence about it (a motor loss: the batch; motors stopped in the
/// air: the release; a crash into something: neither; unknown: both).
pub const STAND_DOWN_SCOPE_SINCE: u32 = 28;

/// Rules 28: a hub's stands are off the road. An aircraft of ours parked on a hub's stand (on the
/// ground, still, inside the hub's radius) is not traffic for a ground vehicle's order: the
/// runner's car 25, its return to the kerb site beside a drone hub, was held from 449 s to the end
/// of the hour for drones parked on that hub's stands ("closest approach 1.49 of the 10 m
/// minimum"), the kerb being its own site so the same-hub exemption of rules 5 did not reach it.
pub const STANDS_OFF_ROAD_SINCE: u32 = 28;

/// Rules 28: a parcel the plan cannot place does not keep its drop zone's turn. One arrival at a
/// zone at a time offers each plan only the first parcel for a zone (bd fleetmesh-fzi); a parcel
/// first in the assigner's order that no vehicle could take (its range, its battery) was offered
/// first plan after plan and held the zone's turn all hour (the runner's finding). From rules 28 a
/// parcel the last plan left unassigned is still offered but yields its zone's turn to the next
/// parcel for that zone. The bridge's; what each plan is given is logged with it.
pub const ZONE_TURN_YIELD_SINCE: u32 = 28;

/// Rules 28: the look before departure is timed from its own first look. A loaded vehicle whose
/// drop zone does not look clear waits at the hub up to `[automation] depart_wait_s` and then keeps
/// the parcel there; the wait was timed from the job's wait of any kind, so a delivery that had
/// waited for the hub's sequencing found its look's time already spent at its first look (the
/// runner's finding). From rules 28 the look's wait starts at the first look that is not clear and
/// ends when one is. The bridge's.
pub const DEPART_LOOK_TIMER_SINCE: u32 = 28;

/// Rules 28: a parcel moves to another base of its site only when its own cannot carry it soon,
/// once, and to a base that reaches its drop. The dispatcher moved a parcel whenever no vehicle at
/// its base was free with room that second, and moved it again from there: the runner saw parcels
/// moved up to 17 times. From rules 28 a parcel whose own base has a vehicle that carries it waits
/// for it up to the bridge's `MOVE_AFTER_S` (300 s) from when it was ready, moves at most once, and
/// only to a base whose vehicle's platform reaches its drop and back on 80% of its endurance at
/// cruise. The bridge's; what each plan is given is logged with it.
pub const PARCEL_MOVES_SINCE: u32 = 28;

/// Rules 28: one of ours holding behind this one in the same hub's queue is not traffic for this
/// one's arrival. Rules 14 made a later arrival wait for one queued before it; the earlier one was
/// still held by the later one's own position (an aircraft holding near the hub, a fixed wing
/// orbiting there), so two aircraft holding for one hub waited on each other to the end of the hour
/// (the runner's two planes). From rules 28 an order whose vehicle holds a place in a hub's queue
/// passes over the aircraft of ours holding for the same hub behind it (they hold until it is down,
/// as the hub sequences them). The engine's.
pub const QUEUE_BEHIND_SINCE: u32 = 28;

/// Rules 28: a delivery refused only because the vehicle's facts were too old to judge (`cannot
/// evaluate: ... s old`: a link gap) is not a try. A refusal was final, so a delivery proposed as a
/// link gap began failed its parcel at once and sent the vehicle home: on harbour-city-day seed 21
/// twelve parcels (97.5 $ of 143 lost) ended "rejected (cannot evaluate: navigation status is
/// 35.8 s old (limit 10 s))". From rules 28 the dispatcher waits `hold_retry_s` and proposes it
/// again, as it does after a refusal for the vehicle's navigation. The bridge's.
pub const STALE_FACTS_WAIT_SINCE: u32 = 28;

/// Rules 28: the closure offered round where a vehicle came down keeps every hub's departures
/// clear, not only its landing zone. Rules 26 sized it to keep each hub's landing zone out; the
/// geofence rule keeps a route its buffer (30 m for an aircraft, plus the fix's accuracy) from a
/// no-go, so a closure reaching to within that of a hub refused that hub's departures and returns
/// whose first or last leg passed it, each a final refusal: on harbour-city-day seed 21 the careful
/// person's closures round a downed drone by hub-marina (179 m and 300 m) failed 16 parcels. From rules 28 the
/// offer also leaves the aircraft buffer and `CLOSURE_HUB_MARGIN_M` (20 m) clear of every hub's
/// landing zone. The bridge's (what a card offers).
pub const CLOSURE_CLEARS_HUBS_SINCE: u32 = 28;

/// Rules 28: a leg passing within the geofence's buffer of a no-go area is planned round it, as one
/// crossing it is. The planner (rules 22) routed a leg only when it entered a no-go area, while the
/// geofence rule refuses one that comes within its buffer (30 m for an aircraft, plus the fix's
/// accuracy): a delivery whose straight leg grazed a person's closure was refused, a final refusal,
/// and its parcel failed (harbour-city-day seed 21, careful person: 9 parcels, "leg 1 comes within
/// 33 m of no-go closure-3 (251 m along it)"). From rules 28 such a leg is planned too, its end
/// excepted (a drop within the buffer no route can help). The engine's.
pub const NOGO_BUFFER_PLAN_SINCE: u32 = 28;

/// Rules 29: a boat aground, or a boat whose position cannot be trusted, may be brought in by a
/// tow. Under rules 28 an `aground` card offered no control at all (the officer-chain audit's A2: a
/// happening no control of the person's changes): a boat stayed aground until the tide floated it,
/// and fault-gnss-spoof's brief said the console could not send a crew or a tow. From rules 29
/// the `aground` card, and a surface vessel's `spoof_suspected` card, offer `tow`
/// (`POST /api/alerts/{id}/tow`, logged as `operator.action` `alert.tow`): a tow boat reaches it
/// `TOW_S` later (the bridge's, a judgement) and brings it, with what it carries, afloat to its
/// dock. The bridge's (what a card offers, and the tow's word to the stand-ins when it is done).
pub const AGROUND_TOW_SINCE: u32 = 29;

/// Rules 29: a parcel whose drop point a person's closure holds waits at its hub while the closure
/// stands. A parcel taken before the closure was adopted was still offered to the plan, loaded and
/// proposed, and its delivery refused `GEOFENCE_NO_GO` (a final refusal: the parcel failed): on
/// harbour-city-day seed 21 the careful person's closure round a drone down near hub-marina (300 m)
/// failed six parcels whose drop points (dz-city-03 and -17 inside it, dz-city-18 18 m outside its
/// edge, within the geofence's buffer) no route could reach, a medical parcel among them. Intake
/// already declined new orders for a drop inside a closure. From rules 29 a closure holds back
/// (as a ground stop holds back its hub's departures) every parcel whose drop point is inside it or
/// within an aircraft's geofence buffer and the fix's accuracy of its edge, from every hub: the
/// dispatcher offers it nothing and proposes it nothing until the closure is lifted (not a try);
/// one loaded waits at its hub; intake declines new orders for such a drop point. The bridge's.
pub const CLOSURE_HOLDS_DROPS_SINCE: u32 = 29;

/// Rules 29: the watch officer's turn-down of a held pickup or delivery ends as a person's
/// rejection does. Under rules 28 a turned-down delivery kept its parcel aboard and its vehicle on
/// the job for `retry_after_s` (10 min) and a turned-down pickup kept the vehicle out of the plan as
/// long, though the docs and the policy said a turn-down counts as a person's rejection: on
/// harbour-city-marine-layer seed 21 (careful, with the fake officer) PLANE 1, the only vehicle that
/// carries the 2.4 kg medical parcel p-0037, sat loaded with another parcel from 1,204 s to 1,876 s
/// and p-0037 was never delivered (with the person alone the rejection freed the plane and p-0037
/// was delivered at 1,361 s). From rules 29 the parcel stays at its hub (a vehicle on the ground
/// there leaves it) or its vehicle in the air brings it back, the vehicle is free at once, and the
/// parcel is offered again after `retry_after_s`, a try. The bridge's.
pub const TURN_DOWN_AS_REJECTION_SINCE: u32 = 29;

/// Rules 29: a vehicle a person's stand-down names leaves the parcel it carries at its hub and is
/// proposed no delivery. Under rules 28 the stand-down withdrew the dispatcher's held orders for
/// it, and the dispatcher proposed the delivery again every 30 s with the parcel still aboard, each
/// held for a person by the policy's stand-down rule: on harbour-city-day seed 21 at four sites
/// (careful) 145 of the 186 held orders that reached the person were such deliveries ("p-0106 is
/// aboard 171: take it to dz-city-04-pier-4"), left to expire while the parcels waited. From rules 29
/// a stood-down vehicle on the ground at a hub leaves its parcel there, offered to another vehicle at
/// once (not a try); one in the air whose delivery is not under way comes home with it, as a recall
/// (not a try); one whose delivery is under way finishes it unless the play recalls. The bridge's.
pub const STAND_DOWN_UNLOADS_SINCE: u32 = 29;

/// Rules 29: a pack charged where it stands is charged. Under rules 28 the bridge said "a hub with
/// no charged pack in stock charges a waiting vehicle's own pack where it stands" and waited the
/// charge's time, but told the vehicle nothing, so the stand-in drew its idle load all the while:
/// on harbour-city seed 21 (careful, fake officer) DRONE 18 at Marina Green at 3,990 s, its pack at
/// 6% and "ready in about 38 min", ran flat on the ground at 5,750 s, before the charge was done.
/// From rules 29 the bridge tells the vehicle its charger is on (MAV_CMD_USER_2, param1 the
/// seconds a flat pack takes, `[rules.delivery.hub] charge_s`); the stand-in, disarmed on the
/// ground, charges at that rate instead of drawing its idle load until full or armed. The
/// bridge's (its word) and the stand-ins' (the charge).
pub const CHARGE_REACHES_VEHICLE_SINCE: u32 = 29;

/// Rules 29: an order arriving at a hub its weather keeps on the ground waits for the weather,
/// whatever the person answered. Under rules 26 it waited only while the hub's `hub_weather` card
/// stood unanswered, and was declined at once after any answer (acknowledged, or a ground stop),
/// so silence served more customers than a decision: on fault-fog seed 21 nobody answering
/// declined none of 17 orders and the careful person's ground stop 13, and the silent arm came out
/// ahead of the careful one. From rules 29 an order for a hub whose weather is past a hard limit,
/// or under a ground stop that lifts itself when the weather clears (one with `lifts`), waits for
/// up to `INTAKE_WEATHER_WAIT_S` after it was placed, then is declined as before; the rules 26
/// wait is bounded the same way. The bridge's.
pub const WEATHER_ORDERS_WAIT_SINCE: u32 = 29;

/// Rules 30: a landing the bridge orders is over when the vehicle's own land detector says it is
/// down. A return to a hub (a delivery that lands to release, a landing where it is) ended at the
/// bridge's 5 m mark,
/// so the bridge recorded "landed at the hub" with the aircraft still descending and acted on it:
/// on harbour-city seed 21 (careful) DRONE 11, diverted to Pier 39, was "landed" at 3,906 s about
/// 5 m up; its pack was put on a charger it could not take, and its battery failsafe, firing five
/// seconds later in the air, flew it away from the hub. From rules 30, where the vehicle has a
/// fresh `landed_state` (EXTENDED_SYS_STATE, as [`LANDED_STATE_SINCE`] reads it) the landing is
/// over only when that says ON_GROUND; with none, the 5 m mark as before. The bridge's.
pub const TOUCHDOWN_SINCE: u32 = 30;

/// Rules 30: a return to a hub moves the vehicle's home there, so its own failsafe return goes where
/// the bridge sent it. A vehicle's home was where it armed, so a drone the bridge diverted for
/// energy to another hub flew its battery failsafe's RTL back toward its arming home: on
/// harbour-city seed 21 (careful) DRONE 11, diverted to Pier 39 and over it, turned for Marina
/// Green 1.7 km away at 3,911 s and came down short. From rules 30 the task layer sends
/// MAV_CMD_DO_SET_HOME (the hub's point where it lands, at its present home's altitude) as a
/// return starts, unless its home is already within 50 m of it. ArduPilot takes it armed and in
/// the air, and its RTL, battery and lost-link failsafes go to home; the stand-ins take it the same
/// way (rally points, the other way, the stand-ins' RTL does not read). The bridge's.
pub const HOME_AT_HUB_SINCE: u32 = 30;

/// Rules 30: a vehicle its own battery failsafe takes to a hub, or lands where it is, is left to it.
/// The bridge's watch on vehicles waiting in the air (rules 28) brought home any one short of
/// energy, including one already flying its failsafe: on harbour-city seed 21 (careful) DRONE 11,
/// in RTL on its battery failsafe over Pier 39 at 3,912 s, was ordered home to Marina Green
/// 1.7 km away ("short of energy while waiting in the air"), its RTL broken off for the bridge's
/// mission, and came down short at 4,121 s. From rules 30 a vehicle whose battery failsafe has
/// acted and that flies it (RTL, SMART_RTL, QRTL or AUTO_RTL to a home within a hub's catchment,
/// or LAND, QLAND or AUTOLAND) is not ordered anywhere by that watch; its return job ends as
/// rules 28 says once it is on the ground at a hub. And a hold whose mode its battery failsafe
/// overrides ends (failed) rather than waiting for ever: on harbour-city-marine-layer seed 21
/// (silent) DRONE 21's hold for other traffic stayed dispatched under its failsafe RTL, kept it
/// busy after it landed at Marina Green, and its pack ran flat on the pad with no swap. The bridge's.
pub const OWN_FAILSAFE_LEFT_SINCE: u32 = 30;

/// Rules 30: an energy divert goes only to a hub the vehicle's battery reaches above its reserve.
/// Rules 18 diverted a holder that would not last its turn at its own hub to the nearest other hub
/// whose return would go at once, and a return has no energy check: on harbour-city seed 21
/// (careful) DRONE 11, 680 m from Marina Green with 34%, was sent to Pier 39 1,756 m away and
/// arrived at 20%, where its battery failsafe fired. From rules 30 each candidate hub's way in (to
/// the pad it would be given, at its cruise through the wind, the parcel's weight, the descent,
/// the energy rule's wind margin) must leave it above its reserve, by the model the hub's queue
/// already uses; none does: it stays energy first at its own hub, said once, as when none takes
/// it. The bridge's; what each hub tried got is logged with the hold.
pub const DIVERT_REACH_SINCE: u32 = 30;

/// Rules 30: a delivery held for a stale picture is waited for, never sent to a person. The
/// dispatcher waited out `SEP_TRAFFIC_UNKNOWN` (another of ours within reach of the route not heard
/// lately, or no fresh traffic picture) for `hold_retry_max_s` and then proposed the delivery as
/// it was, held for a person whose card offered only to fly blind or not; the careful person left
/// each to expire (proposed again 30 s later), and the watch officer, allowed to turn them down,
/// ended them for `retry_after_s` as a try: on harbour-city-day at four sites (seed 21, careful
/// with the fake officer) 14 deliveries were turned down and penalties rose from 78 to 139 $. From
/// rules 30 a delivery held for it, with nothing beside it but our own spacing or other traffic
/// (which automation waits out whatever the wait), waits for a fresh picture and is tried again
/// every `hold_retry_s`, as a pickup and a return already were; its cause reaches the person as
/// its own alert (`lost_link`, `traffic_picture_degraded`) and a commitment it threatens as
/// `parcel_at_risk`. The bridge's.
pub const STALE_PICTURE_WAITS_SINCE: u32 = 30;

/// Rules 30: one of ours holding still beside this order's aircraft is judged at the height this
/// one sets off from. Rules 13 and 14 let an aircraft fly away from one of ours holding still
/// within the minimum or its marginal band (a route that leaves it, judged from when it is clear),
/// but asked whether the two were within the vertical minimum at this one's cruise height, while
/// the steps that judge the meeting take it from its climb-out's start (rules 16). Two drones
/// hovering low after their drops, 60 m apart, were each "clear by height" for the leaving rule and
/// within the marginal band at +0 s for the steps, so each held the other: on harbour-city-day seed
/// 22 DRONE 26 (for Pier 39) and DRONE 21 (for Marina Green), both at 10 m, held 841 s and 690 s,
/// "0 ahead" in their queues, until DRONE 26's battery failsafe broke the hold and it came down
/// 125 m short of Pier 39, in every arm. From rules 30 the leaving rule reads the height the
/// steps do. The engine's (replayed from the logged traffic facts).
pub const CLIMB_LEAVES_SINCE: u32 = 30;

/// Rules 30: an aircraft energy first is not held by the marginal band of one of ours holding still.
/// Rules 18 put a holder short of energy first in its hub's queue, but the separation rule still
/// held it for a marginal approach (past the minimum, inside its band) to one of ours hovering with
/// no route, which may itself be held by it: the hold could last until its battery failsafe acted.
/// From rules 30 an order whose aircraft is energy first passes such a meeting (the minimum itself
/// still holds or refuses it), and its check says so. The engine's (replayed from the logged
/// traffic facts, whose `energy_short_at` says energy first).
pub const ENERGY_OVER_MARGINAL_SINCE: u32 = 30;

/// Rules 30: a holder short of energy is told of as it goes energy first. Rules 18 raised
/// `hold_energy` for an arrival hold only once its spare would not last one more turn (30 s of
/// hover), after the point where it is diverted (two turns), so a diverted holder was never told
/// of, and one that stayed was told of with half a minute left, too late for any response. From
/// rules 30 it is raised when the holder first goes energy first (its spare short of its expected
/// wait and `[rules.delivery.hub] energy_lead_s`, two to three minutes out), saying how long its
/// spare lasts. The bridge's.
pub const HOLD_ENERGY_EARLY_SINCE: u32 = 30;

/// Rules 30: an aircraft on the ground and disarmed away from a hub is landed away, whatever its mode
/// or load, and away is one bound in the bridge and the measures. The bridge raised `landed_away`
/// only for one in LAND mode or with a parcel aboard, so one its failsafe landed and an order then
/// reached as it touched down sat disarmed in AUTO, empty, unseen (harbour-city-day seed 21,
/// careful with the fake officer: DRONE 14 for 53 minutes); and it called a landing within 1.5
/// times a hub's radius and 30 m "at the hub" where the measures' bound is the radius and 30 m
/// (DRONE 26 down 125 m from Pier 39: home to the bridge, a crew's retrieval to the measures). From
/// rules 30 a flying vehicle disarmed on the ground off every hub's landing zone (its radius and
/// `AT_HUB_MARGIN_M`, the measures' `NEAR_HUB_M`) and not at a drop zone is landed away, and its
/// battery failsafe's return is over only within that zone. The bridge's.
pub const LANDED_AWAY_ANY_SINCE: u32 = 30;

/// Rules 30: a dispatcher's return that expired unanswered is proposed again. A return held for a
/// person (its way crossed a restriction, a marginal meeting) that no one answered ended the
/// vehicle's job, so nothing proposed it again and nothing watched its energy: on
/// harbour-city-marine-layer seed 22 (careful and silent alike) DRONE 25's return from its drop
/// expired at 991 s and it hovered there until its battery failsafe at 1,495 s, then came down
/// 1 km short of its hub. From rules 30 such a return is proposed again after `hold_retry_s`, not
/// a try, its job kept, so the vehicle stays watched (the air-wait energy watch included). A
/// person's rejection still ends it. The bridge's.
pub const RETURN_EXPIRED_AGAIN_SINCE: u32 = 30;

/// Rules 30: one van shuttles between two hubs. A divert sent a van each sweep that found parcels
/// to move, so two vans left one hub for the other 26 s apart, the second with one parcel
/// (fault-hub-outage seed 21, careful), each a trip's cost. From rules 30 a trip opens with its
/// first parcel and loads for half the van's handling (`[couriers] van_handling_s`; the other half
/// is at the far end): a parcel put on it while it loads rides it, ready with its first; one after
/// waits for the next trip, which opens no sooner than `[couriers] van_gather_s` after the last
/// opened (900 s where the policy sets none, a judgement: a shuttle between depots runs every 15
/// to 30 minutes; a van's round trip here is about 25). The bridge's; the policy key is logged
/// from rules 30 (policy schema 13).
pub const VAN_GATHER_SINCE: u32 = 30;

/// Rules 31: a policy cannot give the watch officer a decision that is the person's. `[officer.handle]
/// alerts` listed what the officer may settle and nothing bounded it: a policy that listed
/// `vehicle_down`, `pack_suspect`, `landed_away` and `hub_weather` there had every one settled by
/// the officer, and replay reproduced it (the officer-chain audit of 2026-12-06, finding 15). From
/// rules 31 the decisions for the person (the decision alerts of eval/measure/important.toml, each
/// from its severity: [`crate::officer::PERSON_DECISIONS`]) are never the officer's to settle: a
/// policy whose `[officer.handle] alerts` names a kind that is always one, or whose turn-down codes
/// name a code of the risk matrix's marginal band (an order there is the policy's default or a
/// person's stop), fails validation and so does not load, and replay flags a log of rules 31 that
/// carries one; an alert of a kind the officer may settle below a severity (a parcel at risk, an
/// order nothing confirmed) goes to the person at once at or above it, the officer's advice after.
/// The engine's (`officer::route_under`, replayed).
pub const OFFICER_KEEPS_DECISIONS_SINCE: u32 = 31;

/// Rules 31: a release, airframe batch or pack batch stand-down is offered only where the evidence
/// points at the carrier, and then it brings in those of the carrier in the air. Rules 28 offered a
/// bounded stand-down of the release or batch after any single fault down, and a pack-batch pull on
/// any single weak pack, so on harbour-city-day, whose drawn motor losses and weak packs name no
/// carrier, the careful person stood down sound aircraft for independent faults (audit 2, finding
/// 3a); and the bounded one recalled nothing, while a stand-down in force hid the wider one, so a
/// batch-mate already flying fell after the person's stand-down (fault-motor-loss seed 22, finding
/// 9). From rules 31 a card offers the stand-down of a carrier only with a second event of it within
/// `[plays.stand_down] widen_within_s` (another vehicle carrying it down for a fault its cause points
/// at, or, for a pack batch, another pack read low or a down on its pack) or a known defect notice
/// naming it (`suspect` in the fleet file); it then recalls the carrier's vehicles in the air to the
/// nearest open hub with what they carry, until each is inspected, and a stand-down in force hides
/// it only where it covers the same vehicles and recalls. A single fault down with no such
/// evidence still offers rules 28's bounded inspection as they land (no recall); a single weak pack
/// offers its own vehicle in for a pack from outside its batch. The bridge's.
pub const CARRIER_EVIDENCE_SINCE: u32 = 31;

/// Rules 31: a stand-down for packs ends with a pack from outside the suspect batch. Rules 26 to 30
/// ended a pack-batch pull, as any stand-down, by the airframe inspection and power-cycle, after
/// which each vehicle flew again on a pack of the same batch, still weak (fault-battery-gap, audit
/// 2, finding 3b). From rules 31 the inspection of a vehicle stood down for its pack batch, or whose
/// own pack read low for its gauge, fits it a pack from outside the batch from its hub's stock (the
/// hub's swap time, the pack taken out kept off charge), and only then releases it; with no pack in
/// stock it stays stood down until one is charged. The bridge's (the crew's work, as the
/// power-cycle; the release is the engine's and replayed).
pub const PACK_SWAP_SINCE: u32 = 31;

/// Rules 31: an aircraft is not left hovering for a play or past a hard limit. Rules 8 to 30 held
/// an aircraft in the air whose delivery a play withdrew until the play let it go, proposing it
/// every 30 s (refused each time while the gust at its drop was past the hard limit), so on
/// wind-event four drones hovered 9 to 11 min in gusts past the hard limit until their energy
/// brought them home, and the card's recalling ground stop was hidden while the pattern's stop,
/// which recalls nothing, was in force (audit 2, finding 4). From rules 31 an aircraft in the air
/// whose delivery a play withdraws comes home with its parcel at once (not a try; offered again
/// once the play lets it go), and a stop in force hides the card's only where it recalls too or the
/// card's does not. The bridge's.
pub const WEATHER_HOME_SINCE: u32 = 31;

/// Rules 31: the cards that said "do it yourself" offer the control that does it, and a tow ends
/// cleanly. Rules 28 to 30 told the person of a vehicle waiting for its navigation (`nav_wait`) to
/// order a return or a landing themselves, and of one that may be running an order nothing
/// confirmed (`may_be_running`), with only an acknowledgement on either card; a tow put the boat at
/// its dock, a jump its dead reckoning then read as a spoofed receiver, so a boat towed in was
/// stopped as spoofed (audit 2, finding 6). From rules 31 `nav_wait` offers an aircraft's landing
/// where it is (the person's land-now order) or a boat's tow, `may_be_running` its return (and an
/// aircraft's landing), sent once it is heard; a tow done starts the boat's dead reckoning again at
/// its dock and lifts a stop the cross-check put on it; and a boat aground, its tow called, its tow
/// arrived and its refloating (by the tow or the tide) are logged with the water under its keel
/// (`disruption` events, phases `aground`, `aground_depth`, `tow_called`, `tow`, `refloated`). The
/// bridge's.
pub const WAIT_CONTROLS_SINCE: u32 = 31;

/// Rules 31: an aircraft short of energy on its way home is not held for traffic's uncertainty, and
/// one that still cannot get home is landed before its battery failsafe. Rules 17 to 30 put an
/// aircraft short of energy first at its hub, but the traffic monitor held its return for other
/// drones' predicted tracks widened by their uncertainty, again and again, and on
/// harbour-city-marine-layer seed 21 DRONE 2 hovered for them until its battery failsafe set it down
/// 1 km from Pier 39 (audit 2, finding 9). From rules 31 an aircraft on its return with less hover
/// left above its reserve and its way in than the hub's energy lead keeps on home past traffic whose
/// own predicted track, without its uncertainty, stays outside the minimum (`traffic` event,
/// `energy_first`); and one brought home short of energy and still waiting in the air, once going
/// home would leave it under half its reserve, has its landing where it is proposed by the
/// dispatcher (a landing away is the person's to approve), announced on its `hold_energy` card. The
/// bridge's.
pub const ENERGY_FIRST_SINCE: u32 = 31;

/// Rules 31: a parcel at risk is raised while a remedy still works, and only then. Rules 28 to 30
/// projected a parcel's earliest arrival as though its hub's drones could leave now, so under a
/// weather stop or an outage it said there was time to spare while nothing could take off, and
/// raised it inside a 10 min margin shorter than any ground courier takes: of 466 raises on the
/// audited runs none offered a courier, and each was a card that asked nothing (audit 2, finding
/// 5). From rules 31 a parcel not yet in the air waits out its hub's hold in the projection (an
/// outage's own estimate left; a weather or ground stop as long as it has lasted, at least the
/// five minutes its lift waits), so it is raised while a courier still makes it; one at a held hub
/// is looked at without waiting a dispatch round; a card is raised only where something can be done
/// (a courier in time) or its lateness is a harm, and is withdrawn once the courier can no longer
/// make it; any other likely late is logged (`at_risk`, phase `late_projected`), no card. Its card
/// carries what is at stake and what a courier takes. The bridge's.
pub const AT_RISK_EARLY_SINCE: u32 = 31;

/// Rules 31: the officer may give one verdict for a pattern. Rules 7 to 30 took a verdict on each
/// item, and the alerts of the fleet's own spacing and of parcels no vehicle could take grouped with
/// nothing, so on wind-event the officer, one call per item, fell behind: 98 items reached the
/// person untriaged at their deadline, 94 of them alerts (audit 2, finding 7). From rules 31
/// `triage_item` with item `incident:<id>` gives its verdict (handled or escalated, never a
/// turn-down) to each of the pattern's items waiting with the officer, each logged as its own
/// verdict, refusing and naming any it may not give that one (a decision for the person settled);
/// and `fleet_conflict` is of the `separation` family, `parcel_no_vehicle` of its hub's
/// `commitments`. The bridge's (each verdict is logged and replayed as before).
pub const PATTERN_VERDICTS_SINCE: u32 = 31;

/// Rules 31: an aircraft that gives way to traffic is not held on top of another of ours holding.
/// Rules 13 to 30 held each aircraft the traffic watch found in conflict where it was, and a hold
/// is checked against nothing (it has no way to separate): two of ours giving way to the same
/// aircraft were held side by side, and a fixed wing holds on its loiter circle round where it
/// began to hold, so on harbour-city-day seed 21 two delivery planes held 120 m and 250 m apart at
/// one height circled to 1.8 m. From rules 31 one whose hold would come within the fleet's air
/// minimum of another of ours holding in the air within the vertical minimum (a holder's circle
/// reaching twice its loiter radius from where it is, this one's its radius; one held earlier in
/// the same look counted) keeps on where the traffic's own predicted track, without its
/// uncertainty, stays outside the minimum (`traffic` event, `holds_apart`); where it does not, it
/// holds as before. The bridge's.
pub const HOLDS_APART_SINCE: u32 = 31;

/// Rules 31: a pack charged in place is swapped onto its vehicle only while the vehicle still waits
/// for it. Rules 28 to 30 proposed the swap when the charge was due whatever the vehicle did since,
/// and made its job the swap: on harbour-city-day seed 21 DRONE 31 had left on a delivery with the
/// charge it took meanwhile, was ordered to swap packs in the air, and with its delivery's job gone
/// nothing released its parcel: it hovered over the drop zone for 18 min until its battery failsafe
/// set it down short of its hub. From rules 31 one given other work since (a job that is not the
/// swap's wait) or in the air is left to it (`hub` event, `charge_in_place` with `left`). The
/// bridge's.
pub const SWAP_WAITING_ONLY_SINCE: u32 = 31;

/// Rules 32: an aircraft of ours climbing to its cruise reaches its first waypoint no sooner than its
/// height. A copter's waypoint is reached only at the waypoint's height (ArduCopter's 3-D leg; the
/// stand-ins fly to it level and hover there climbing), but the separation rule moved one of ours
/// along its route at its cruise speed from the moment it set off, whatever it still had to climb:
/// on harbour-city seed 32 (careful) DRONE 1, hovering at 13 m after its drop, set off home 4 s after
/// DRONE 10 with a first waypoint 210 m away, spent 9 s climbing over it, and the two, predicted
/// 150 m apart, met at the same height at 2.7 m. From rules 32 an aircraft's climb-out
/// ([`CLIMB_OUT_SINCE`]) hovers over its first waypoint until its climb to the cruise is done (this
/// order's own and each of ours it is judged against), and its route ends that much later. The
/// engine's (replayed from the logged traffic facts).
pub const CLIMB_TO_WAYPOINT_SINCE: u32 = 32;

/// Rules 32: one of ours holding on another's way is traffic where it holds. Rules 28 passed over
/// every aircraft of ours holding for the same hub behind this one's place, wherever it held, so on
/// wind-event at four sites (seed 33, careful) DRONE 31, energy first, climbed out through DRONE 15
/// hovering 1 km from their hub (1.1 m apart), and the rules 13 planner, judging the leg at its
/// cruise, did not go round a holder 40 m below it that the climb passed through. From rules 32 one
/// behind this one is passed over only while it holds within the hub's holding ring
/// ([`crate::delivery_rules::holding_ring_m`]: the hub's own airspace, where the hub sequences the
/// two and the runner's two planes waited on each other); farther out it is judged where it holds,
/// still, as any holder is, and the planner ([`crate::plan::holders`]) goes round one of ours
/// holding within the vertical minimum of the height this one climbs through as it passes it. The
/// engine's (replayed, the planner too).
pub const HOLDERS_ON_THE_WAY_SINCE: u32 = 32;

/// Rules 32: every height of ours is read on one datum. A cruise over 50 m is flown at that height on
/// the datum whatever the home's (the bridge's `tasks::mission_alt`: 80 m less the home's height,
/// above home), but each of ours' height (`TrafficFact::alt_m`) is above its own home, and the
/// separation rule compared one with the other: at four sites, where hubs stand at 3 m to 57 m, an
/// aircraft of ours at its 80 m cruise from a 57 m hub read 23 m and was "clear by height" of every
/// route at 80 m (wind-event seed 21, careless: DRONE 144 flew through DRONE 122 holding there, 3.1
/// m apart; seed 34, careful: 1.0 m). From rules 32 the bridge logs each of ours' home height on
/// the datum with its traffic fact (`home_alt_m`), and the separation rule and the planner read
/// each height of ours as its height above its home plus that (its climb-out, a pad or drop zone's
/// release height and a holding layer, each flown above its home, likewise). The engine's
/// (replayed from the logged traffic facts) and the bridge's (the fact).
pub const ONE_DATUM_SINCE: u32 = 32;

/// Rules 32: a hub's holding position keeps clear of the whole circle of one of ours orbiting. Rules
/// 17 to 31 skipped a holding position within 200 m of where an aircraft of ours orbiting near the
/// holding layer's height was at the moment, but a fixed wing's loiter circle reaches up to twice its
/// radius from where it is: on harbour-city seed 36 (careful) DRONE 16 was sent to hold 258 m from
/// PLANE 33, which was circling the hub at 120 m, and the plane's circle passed over the drone at 115
/// m, 3.2 m apart. From rules 32 a holding position is skipped within twice the orbiting aircraft's
/// loiter radius (its catalog's) and the marginal band of the air minimum of where it is. The
/// bridge's (the hold's position is logged with its order).
pub const ORBIT_CLEAR_SINCE: u32 = 32;

/// Rules 33: a courier is a vehicle where the scenario has courier bases, and the marketplace
/// chooses the mode. A ground courier was a timer (rules 25 and 28: a parcel handed over counted
/// delivered after the policy's `[couriers]` time), and a base that could not take an order declined
/// it. A scenario's dispatch file may now name, for a base, the base whose vehicles are couriers
/// (`[couriers] bases`: people driving their own cars from the kerb beside a drone nest, as a
/// marketplace's couriers do). From rules 33, for a parcel of such a base: a hand-over to a courier
/// (a person's `courier` control, a divert to couriers) moves it to the courier base, where the
/// dispatcher gives it to a courier's vehicle after the policy's `[couriers] pickup_s` (the courier
/// accepts and comes to the counter); an order its base cannot take at intake (the base closed, under
/// a ground stop or past a hard weather limit, the order over every aircraft's payload room there,
/// or its drop point one the scenario lists as served by ground only) goes by courier and is not
/// declined; and, where the scenario sets `[couriers] auto_after_s`, a parcel that waits that long
/// at its base with no vehicle, or that came back undelivered, fails over to a courier by itself.
/// The rules 28 move between a site's bases is not made to or from a courier base. The bridge's;
/// each is logged by value (a `parcel` event of state `courier` with `by`, `base` and `reason`).
pub const COURIER_BASES_SINCE: u32 = 33;

/// Rules 34: an aircraft that lives on a charging pad and loads and delivers from a hover, as its
/// catalog entry says (sim/platforms.toml `load_alt_m`, `load_hover_s`, `drop_alt_m`,
/// `drop_hover_s`, `cruise_agl_m`, `pad_charge_s`; [`crate::catalog::NestFacts`]). The bridge gives
/// the task layer each vehicle's entry with its order, and the task layer flies it: at its own
/// cruise height, and with its two hovers, up from the pad to the loading height and held there
/// while the order is hung on its line, and at the drop point down to the delivery height and held
/// while the line lowers it, where every multirotor went straight to 10 m and let go at once. One
/// with `pad_charge_s` is never given a pack swap and is not kept from work under the swap
/// threshold: it charges whenever it stands disarmed on a pad of a base that has power (the
/// bridge's word to it, each dispatch step), a flat pack full in `pad_charge_s`, and the energy
/// rule alone says whether what it holds covers an order. A `hub` event says when one begins to
/// charge.
pub const NEST_AIRCRAFT_SINCE: u32 = 34;

/// Rules 35: an aircraft whose catalog entry says `terrain_follow` flies its heights above the
/// ground under it. Until now every height the task layer sent was above the vehicle's home, so a
/// "50 m" cruise over a hill 40 m higher than its base passed 10 m above the roofs and a "7 m"
/// delivery hover over it was under the ground. The task layer sends such a vehicle's mission in
/// the terrain frame (MAV_FRAME_GLOBAL_TERRAIN_ALT), which is how ArduPilot is told to follow
/// terrain, and the autopilot does the following: the bridge plans no heights of its own. The
/// bridge also takes a vehicle's own land detector's word for whether it is in the air where it has
/// a fresh one, since a height above home no longer says (a hover in a valley below its base reads
/// under zero).
pub const TERRAIN_FOLLOW_SINCE: u32 = 35;

/// Rules 36: an aircraft whose catalog entry gives a line (`tether_m`) delivers with its winch.
/// Until now the delivery hover was a timer and the order was let go from the hover's height by
/// the gripper, whatever was under it. The task layer has the winch deliver (MAV_CMD_DO_WINCH,
/// the action WINCH_DELIVER): the line pays out, the hook lets go once the order is on the
/// ground, and the line reels in; the aircraft holds its hover until the line is home. An order
/// the line did not get to the ground (the hover higher than the line is long, no line, nothing on
/// the hook) is not let go: the op fails `order not lowered`, and the dispatcher brings the order
/// home as it does one whose drop zone did not look clear. An aircraft that says its line is gone
/// (pulled off with the order as it lowered it, or abandoned by a jammed winch) is raised
/// `line_lost` once and given no order until it says a line is loaded, which the bridge tells it
/// `tether_refit_s` after it is back on the ground at a base. The bridge's and the task layer's.
pub const TETHER_SINCE: u32 = 36;

/// Rules 37 (policy schema 14, docs/design/watch-officer.md section 13): a hierarchy of watch
/// officers. Until now one officer triaged the whole Inbox, and at four sites in a busy hour a
/// model officer's turns (a median 36 to 43 s) could not keep up: items reached the person
/// untriaged, and one cause across hubs reached them as a pattern per hub. With
/// `[officer.watches]` each watch (a site of the scenario, or a hub) has its own officer, which
/// triages the items of its hubs; the policy's `agent` is the area officer over them, which takes
/// what belongs to no watch and a watch whose officer is off, may give a verdict on any item an
/// officer holds, and answers one cause at several hubs as one pattern of the area
/// (`triage.routed` names the officer, `to`; each officer's `triage.watch` is its own; replay
/// re-derives the routing from the officers on watch). An item's input carries its `watch`. No
/// layer does more than `[officer.handle]` lets one officer do, and none approves anything.
/// Without `[officer.watches]`, and under older rules, one officer as before.
pub const OFFICER_WATCHES_SINCE: u32 = 37;

/// Rules 38 (2026-12-08): the gust near the ground differs by place. A drop zone's
/// `gust_exposure` (the places file; absent: 1) scales the gust the zone check reads
/// (`DZ_GUST_AT_ZONE`: a sheltered doorstep against an open kerb under the same wind), and a
/// limits play may name `max_zone_gust_mps`, the most gust at an order's drop zone it lets go.
/// Until then every zone read the area's gust, so a limits play in gusts could not tell a
/// sheltered zone from an exposed one and the world's low-level gust hazard
/// (sim/world-hazards.toml `gust-low-strike`, which reads the same factor) charged every trip it
/// released alike. Under older rules the factor is not read and no play takes the limit.
pub const ZONE_GUST_EXPOSURE_SINCE: u32 = 38;

/// Rules 39 (2026-12-09): a pickup and a return to a named hub may name the way there, as a
/// deliver names its route (bd fleetmesh-6y9: a ground vehicle's way along the streets, which the
/// dispatcher takes from the run's road file). The points are the order's path before its site, so
/// the geofence, the surface, the time and the energy are judged along them. Until then both went
/// in a straight line (or by the planner's grid) and a car drove home across the blocks. Under
/// older rules an order that names one is refused (`ORDER_WAY_IN`).
pub const STREET_WAY_SINCE: u32 = 39;

/// Rules 28: how far from the order's points a visibility sample still counts, m: the weather
/// grid's spacing (sim/scenarios' `[terrain]`, about a kilometre), so the cell an order crosses is
/// read and no other.
pub const VIS_ALONG_M: f64 = 1_000.0;


/// The fields each rules version added to what a log carries: (the version that added it, where
/// it is). Replay flags a log whose `run.started` claims an older version but that carries one of
/// them (an event that could not have existed then: a newer log given an older header).
pub const RULES_MARKERS: &[(u32, &str)] = &[
    (STANDING_APPROVALS_SINCE, "policy.rules.delivery.dropzone.standing_approvals"),
    (STANDING_APPROVALS_SINCE, "check.result.inputs.delivery.places.drop_zones.approval"),
    (TRAFFIC_SEPARATION_SINCE, "policy.rules.delivery.separation.traffic"),
    (TRAFFIC_SEPARATION_SINCE, "check.result.inputs.delivery.picture"),
    (HOME_BASE_SINCE, "dispatch.plan.input.vehicles.home"),
    (HUB_SEQUENCING_SINCE, "check.result.inputs.delivery.traffic.route"),
    (OFFICER_TRIAGE_SINCE, "policy.officer"),
    (OFFICER_TRIAGE_SINCE, "triage.routed"),
    (PLAYS_SINCE, "policy.plays"),
    (PLAYS_SINCE, "play.adopted"),
    (GROUND_STOP_RECALL_SINCE, "play.adopted.play.recall"),
    (CHECK_FACTS_SINCE, "check.result.results.facts"),
    (RISK_CLASS_SINCE, "check.result.risk"),
    (RISK_CLASS_SINCE, "check.result.inputs.vehicles.passengers"),
    (RISK_CLASS_SINCE, "check.result.inputs.vehicles.platform.crew"),
    (RISK_CLASS_SINCE, "check.result.inputs.vehicles.platform.seats"),
    (RISK_MATRIX_SINCE, "policy.risk"),
    (RISK_MATRIX_SINCE, "policy.decision.decision.matrix"),
    (RISK_MATRIX_SINCE, "approval.went_on"),
    (FLEET_DETOUR_SINCE, "check.result.inputs.route_plans.met fleet"),
    (HUB_QUEUE_SINCE, "check.result.inputs.delivery.traffic.queued_since"),
    (FLEET_CRUISE_SINCE, "check.result.inputs.delivery.traffic.cruise_mps"),
    (SURFACE_ROUTE_SINCE, "check.result.inputs.route_plans.leg return leg"),
    (SURFACE_ROUTE_SINCE, "check.result.inputs.route_plans.leg task path leg of a delivery or reroute"),
    (CLIMB_OUT_SINCE, "check.result.inputs.delivery.traffic.climb_mps"),
    (PAD_COLUMN_SINCE, "policy.rules.delivery.separation.pad_column_m"),
    (PAD_COLUMN_SINCE, "intent.created.intent.task.at a hold's holding position"),
    (ENERGY_PRIORITY_SINCE, "policy.rules.delivery.hub.energy_lead_s"),
    (ENERGY_PRIORITY_SINCE, "check.result.inputs.delivery.traffic.energy_short_at"),
    (VESSEL_WATCH_SINCE, "policy.rules.delivery.nav.cross_check"),
    (VESSEL_WATCH_SINCE, "policy.rules.delivery.separation.traffic.surface_sigma_mps"),
    (VESSEL_WATCH_SINCE, "check.result.inputs.delivery.nav.dr_offset_m"),
    (COMMITMENTS_SINCE, "dispatch.plan.input.parcels.cutoff"),
    (COMMITMENTS_SINCE, "dispatch.plan.input.parcels.stake_usd"),
    (FAULT_RESPONSE_SINCE, "check.result.inputs.vehicles.damage"),
    (FAULT_DECISIONS_SINCE, "policy.console"),
    (FAULT_DECISIONS_SINCE, "play.adopted.play.kind closure, stand_down or divert"),
    (PATTERN_LIMITS_SINCE, "policy.plays.visibility_as_group"),
    (SILENT_SIGNALS_SINCE, "policy.alerts"),
    (ALERT_CONTROLS_SINCE, "policy.plays.stand_down_max_s"),
    (STAND_DOWN_SCOPE_SINCE, "policy.plays.stand_down"),
    (STAND_DOWN_SCOPE_SINCE, "play.released"),
    (OFFICER_ADVISES_SINCE, "policy.officer.answer_within_s"),
    (OFFICER_ADVISES_SINCE, "policy.officer.wake"),
    (OFFICER_ADVISES_SINCE, "triage.routed.route.advise"),
    (COURIER_TIMES_SINCE, "policy.couriers"),
    (AGROUND_TOW_SINCE, "operator.action.action alert.tow"),
    (VAN_GATHER_SINCE, "policy.couriers.van_gather_s"),
    (ONE_DATUM_SINCE, "check.result.inputs.delivery.traffic.home_alt_m"),
    (OFFICER_WATCHES_SINCE, "policy.officer.watches"),
    (OFFICER_WATCHES_SINCE, "triage.routed.input.watch"),
    (OFFICER_WATCHES_SINCE, "triage.routed.route.to"),
    (ZONE_GUST_EXPOSURE_SINCE, "play.adopted.play.limits.max_zone_gust_mps"),
    (STREET_WAY_SINCE, "intent.created.intent.task.route of a pickup or a return to a hub"),
];

/// The newest decision rules this build can decide under and replay: [`RULES_VERSION`] itself,
/// except on a branch that builds the next version in stages. Replay accepts a log of any
/// version up to this one and flags one newer.
pub const RULES_NEWEST: u32 = RULES_VERSION;

/// How far a collect's space answer may have been computed from the check that decides on
/// it, ms: the engine takes an answer prepared outside its lock only within this, and from
/// the `space_query` rule fails a collect whose logged answer
/// was computed farther from its check (a cover's question does not depend on when it was
/// asked, so its age is no concern).
pub const PREPARED_SPACE_MAX_AGE_MS: i64 = 5_000;

/// The version of the policy file's schema: bumped when a key is added, renamed or removed.
/// A renamed or removed key stays an optional field of its own, so an old log both parses
/// and re-serializes byte for byte; `run.started` records it (absent: 1), and replay checks
/// This is the one a run of the default rules logs; a run under older rules logs the schema they
/// logged ([`RulesConfig::policy_schema`]: 9 under rules 34, 8 under rules 33, 7 below them, whose
/// keys it does not log). Schema 2 (rules 2, [`STANDING_APPROVALS_SINCE`]) adds
/// `[rules.delivery.dropzone] standing_approvals`; schema 3 (rules 3,
/// [`TRAFFIC_SEPARATION_SINCE`]) adds `[rules.delivery.separation.traffic]`.
pub const POLICY_SCHEMA: u32 = VAN_GATHER_SCHEMA;

/// The policy schema rules 30 logs: `[couriers] van_gather_s` ([`VAN_GATHER_SINCE`]).
pub const VAN_GATHER_SCHEMA: u32 = 13;

/// The policy schema rules 28 logs: `[alerts]` ([`SILENT_SIGNALS_SINCE`]).
pub const SILENT_SIGNALS_SCHEMA: u32 = 12;

/// The policy schema rules 27 logs: `[plays] visibility_as_group` ([`PATTERN_LIMITS_SINCE`]).
pub const PATTERN_LIMITS_SCHEMA: u32 = 11;

/// The policy schema rules 25 logs: `[console]` ([`FAULT_DECISIONS_SINCE`]).
pub const FAULT_DECISIONS_SCHEMA: u32 = 10;

/// The policy schema rules 19 logs: `[rules.delivery.nav.cross_check]` and
/// `[rules.delivery.separation.traffic] surface_sigma_mps`, `moored_sigma_m`
/// ([`VESSEL_WATCH_SINCE`]).
pub const VESSEL_WATCH_SCHEMA: u32 = 9;

/// The policy schema rules 18 logs: `[rules.delivery.hub] turn_s`, `energy_lead_s` and
/// `release_s` ([`ENERGY_PRIORITY_SINCE`]).
pub const ENERGY_PRIORITY_SCHEMA: u32 = 8;

/// The policy schema rules 17 logs: `[rules.delivery.separation] pad_column_m`
/// ([`PAD_COLUMN_SINCE`]).
pub const PAD_COLUMN_SCHEMA: u32 = 7;

/// The policy schema rules 12 logs: `[risk]` ([`RISK_MATRIX_SINCE`]).
pub const RISK_MATRIX_SCHEMA: u32 = 6;

/// The policy schema rules 8 logs: `[plays]` ([`PLAYS_SINCE`]).
pub const PLAYS_SCHEMA: u32 = 5;

/// The policy schema rules 7 logs: `[officer]` ([`OFFICER_TRIAGE_SINCE`]).
pub const OFFICER_TRIAGE_SCHEMA: u32 = 4;

/// The policy schema rules 3 logs: [`STANDING_APPROVALS_SCHEMA`] and the traffic figures.
pub const TRAFFIC_SEPARATION_SCHEMA: u32 = 3;

/// The policy schema rules 2 logs: [`POLICY_SCHEMA_V1`] and `standing_approvals`.
pub const STANDING_APPROVALS_SCHEMA: u32 = 2;

/// The policy schema rules 1 logged.
pub const POLICY_SCHEMA_V1: u32 = 1;

/// The newest policy schema this build reads and replay accepts: [`POLICY_SCHEMA`], or the one
/// rules being built behind [`RULES_NEWEST`] add (none now).
pub const POLICY_SCHEMA_NEWEST: u32 = POLICY_SCHEMA;

fn current_rules_version() -> u32 {
    RULES_VERSION
}

/// Rule settings, from `[rules]` in `sim/policy.toml`. Logged with the policy at run start.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct RulesConfig {
    /// The rules version the checks run under: [`RULES_VERSION`] for a run, the logged one
    /// in a replay. Not a policy key, and not logged with the policy (`run.started` carries
    /// it on its own).
    #[serde(skip, default = "current_rules_version")]
    pub rules_version: u32,
    /// A fact older than this (against the snapshot time) can't be relied on.
    pub max_fact_age_s: u32,
    /// Link-aware freshness: a vehicle's limit is the larger of `max_fact_age_s` and this many
    /// of its expected reporting intervals (3 x 20 s = 60 s on an acoustic link). Absent: no
    /// scaling, `max_fact_age_s` for everyone (the behaviour before the key existed).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub fact_age_intervals: Option<u32>,
    /// Orbit radius must be at least this times the minimum turn radius.
    pub orbit_radius_margin: f64,
    /// For fixed-wing platforms with no catalog turn figures: ArduPlane's WP_LOITER_RAD default.
    pub fixed_wing_default_min_turn_radius_m: f64,
    /// Endurance left after the task, percent of full endurance.
    pub reserve_pct: f64,
    /// Time on task assumed by the reserves estimate (orbits and patrols loop until told
    /// otherwise, so the estimate needs a horizon).
    pub task_duration_s: u32,
    pub unknown_endurance: UnknownEndurance,
    /// Rules 33 (policy schema 8): `[rules.silent]`, the figures for a silent vehicle (its
    /// drift); the defaults (today's constants) when absent. Not logged under older rules.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub silent: Option<crate::silent::SilentRules>,
    /// `[rules.delivery]`: the numbers of the delivery rules (docs/design/delivery-rules.md);
    /// the first-draft defaults when absent.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub delivery: Option<crate::delivery::DeliveryRules>,
}

impl RulesConfig {
    /// `[rules.delivery]`, or its defaults.
    pub fn delivery_rules(&self) -> crate::delivery::DeliveryRules {
        self.delivery.clone().unwrap_or_default()
    }

    /// Freshness limit in ms for a vehicle reporting every `interval_ms` (None: unknown), and
    /// whether the link-aware part set it.
    pub fn fact_age_limit_ms(&self, interval_ms: Option<u32>) -> (i64, bool) {
        let base = i64::from(self.max_fact_age_s) * 1000;
        match (self.fact_age_intervals, interval_ms) {
            (Some(n), Some(i)) if i64::from(n) * i64::from(i) > base => {
                (i64::from(n) * i64::from(i), true)
            }
            _ => (base, false),
        }
    }


    /// `[rules.silent]`, or its defaults.
    pub fn silent_rules(&self) -> crate::silent::SilentRules {
        self.silent.clone().unwrap_or_default()
    }

    /// Rules 26 ([`FAULT_EVIDENCE_SINCE`]): the bridge reads the evidence faults leave (a pack's
    /// voltage against its gauge, a landing after a battery failsafe, the visibility at a drop, a
    /// hub's slipping estimate) and keys its own draws by whole words.
    pub fn fault_evidence(&self) -> bool {
        self.at_least(FAULT_EVIDENCE_SINCE)
    }

    /// How fast the water or the wind carries one of ours that makes no way, by domain: the
    /// policy's `[rules.silent] drift_mps`.
    pub fn silent_drift(&self) -> crate::silent::SilentDrift {
        self.silent_rules().drift_mps
    }

    /// The policy schema a run under these rules logs (`run.started`'s `policy_schema`): 9 from
    /// rules 19 (`[rules.delivery.nav.cross_check]`, the surface traffic keys), 8 from
    /// rules 18 (the hub's energy figures), 7 from rules 17 (`pad_column_m`), 6 from rules 12
    /// (`[risk]`), 5 from rules 8 (`[plays]`), 4 from rules 7 (`[officer]`), 3 from rules 3 (the
    /// traffic figures), 2 from rules 2 (`standing_approvals`), 1 before.
    pub fn policy_schema(&self) -> u32 {
        if self.at_least(VAN_GATHER_SINCE) {
            VAN_GATHER_SCHEMA
        } else if self.at_least(SILENT_SIGNALS_SINCE) {
            SILENT_SIGNALS_SCHEMA
        } else if self.at_least(PATTERN_LIMITS_SINCE) {
            PATTERN_LIMITS_SCHEMA
        } else if self.at_least(FAULT_DECISIONS_SINCE) {
            FAULT_DECISIONS_SCHEMA
        } else if self.at_least(VESSEL_WATCH_SINCE) {
            VESSEL_WATCH_SCHEMA
        } else if self.at_least(ENERGY_PRIORITY_SINCE) {
            ENERGY_PRIORITY_SCHEMA
        } else if self.at_least(PAD_COLUMN_SINCE) {
            PAD_COLUMN_SCHEMA
        } else if self.at_least(RISK_MATRIX_SINCE) {
            RISK_MATRIX_SCHEMA
        } else if self.at_least(PLAYS_SINCE) {
            PLAYS_SCHEMA
        } else if self.at_least(OFFICER_TRIAGE_SINCE) {
            OFFICER_TRIAGE_SCHEMA
        } else if self.at_least(TRAFFIC_SEPARATION_SINCE) {
            TRAFFIC_SEPARATION_SCHEMA
        } else if self.at_least(STANDING_APPROVALS_SINCE) {
            STANDING_APPROVALS_SCHEMA
        } else {
            POLICY_SCHEMA_V1
        }
    }

    /// Whether these rules include the behaviour a `*_SINCE` constant names (rules-versioning.md
    /// section 5): the one way code branches on the version.
    pub fn at_least(&self, since: u32) -> bool {
        self.rules_version >= since
    }

    /// Rules 2: whether a drop zone's standing approval stands in for a person's confirmation
    /// ([`STANDING_APPROVALS_SINCE`]): from rules 2 unless the policy sets
    /// `[rules.delivery.dropzone] standing_approvals = false` (the rules 1 procedure, kept as the
    /// comparison setting); never under rules 1.
    pub fn standing_approvals(&self) -> bool {
        self.at_least(STANDING_APPROVALS_SINCE)
            && self.delivery.as_ref().is_none_or(|d| d.dropzone.standing_approvals != Some(false))
    }

    /// Rules 23: whether our own spacing may stand beside the codes the officer may turn an order
    /// down for ([`TURN_DOWN_SPACING_SINCE`], [`crate::officer::TurnDown::allows_codes`]).
    pub fn turn_down_spacing(&self) -> bool {
        self.at_least(TURN_DOWN_SPACING_SINCE)
    }

    /// Rules 27: whether other traffic and a stale picture may stand beside the codes the officer
    /// may turn an order down for ([`PATTERN_LIMITS_SINCE`], [`crate::officer::TurnDown::allows_codes`]),
    /// and whether a limits play answers its pattern whole (the bridge).
    pub fn pattern_limits(&self) -> bool {
        self.at_least(PATTERN_LIMITS_SINCE)
    }

    /// Rules 28: whether the bridge raises what went silent before ([`SILENT_SIGNALS_SINCE`]): a
    /// parcel at risk, a parcel failed through its returns, a vehicle left to drain.
    pub fn silent_signals(&self) -> bool {
        self.at_least(SILENT_SIGNALS_SINCE)
    }

    /// Rules 28: whether a coming down is read across link gaps, from a heartbeat's emergency, and
    /// classified by the pack and the weather ([`DOWN_EVIDENCE_SINCE`]).
    pub fn down_evidence(&self) -> bool {
        self.at_least(DOWN_EVIDENCE_SINCE)
    }

    /// Rules 28: whether every alert offers a control that changes its outcome and the loops close
    /// ([`ALERT_CONTROLS_SINCE`]).
    pub fn alert_controls(&self) -> bool {
        self.at_least(ALERT_CONTROLS_SINCE)
    }

    /// Rules 28: whether what the watch officer cannot settle goes straight to the person, its
    /// advice after ([`OFFICER_ADVISES_SINCE`]).
    pub fn officer_advises(&self) -> bool {
        self.at_least(OFFICER_ADVISES_SINCE)
    }

    /// Rules 28: whether triage can change its mind: the kind in an alert's id, a new round on a
    /// change of severity ([`TRIAGE_ROUNDS_SINCE`]).
    pub fn triage_rounds(&self) -> bool {
        self.at_least(TRIAGE_ROUNDS_SINCE)
    }

    /// Rules 28: whether a courier and a van take the policy's `[couriers]` times
    /// ([`COURIER_TIMES_SINCE`]).
    pub fn courier_times(&self) -> bool {
        self.at_least(COURIER_TIMES_SINCE)
    }

    /// Rules 28: whether a flapping picture or fleet wait stays one alert ([`REPEAT_DAMPING_SINCE`]).
    pub fn repeat_damping(&self) -> bool {
        self.at_least(REPEAT_DAMPING_SINCE)
    }

    /// Rules 28: whether our own vehicle in a link gap is kept out of the traffic picture
    /// ([`OWN_IN_GAPS_SINCE`]).
    pub fn own_in_gaps(&self) -> bool {
        self.at_least(OWN_IN_GAPS_SINCE)
    }

    /// Rules 28: whether visibility is read along the order's route ([`VIS_ALONG_ROUTE_SINCE`]).
    pub fn vis_along_route(&self) -> bool {
        self.at_least(VIS_ALONG_ROUTE_SINCE)
    }

    /// Rules 28: whether an aircraft's own landed state decides it is down ([`LANDED_STATE_SINCE`]).
    pub fn landed_state(&self) -> bool {
        self.at_least(LANDED_STATE_SINCE)
    }

    /// Rules 28: whether a stand-down ends by inspection and is scoped to the evidence
    /// ([`STAND_DOWN_SCOPE_SINCE`]).
    pub fn stand_down_scope(&self) -> bool {
        self.at_least(STAND_DOWN_SCOPE_SINCE)
    }

    /// Rules 28: whether a parcel a plan could not place yields its zone's turn
    /// ([`ZONE_TURN_YIELD_SINCE`]).
    pub fn zone_turn_yield(&self) -> bool {
        self.at_least(ZONE_TURN_YIELD_SINCE)
    }

    /// Rules 28: whether the look before departure is timed from its own first look
    /// ([`DEPART_LOOK_TIMER_SINCE`]).
    pub fn depart_look_timer(&self) -> bool {
        self.at_least(DEPART_LOOK_TIMER_SINCE)
    }

    /// Rules 28: whether a parcel moves between a site's bases only when it must, once, to a base
    /// that reaches its drop ([`PARCEL_MOVES_SINCE`]).
    pub fn parcel_moves(&self) -> bool {
        self.at_least(PARCEL_MOVES_SINCE)
    }

    /// Rules 28: whether a refusal only for facts too old to judge is waited out
    /// ([`STALE_FACTS_WAIT_SINCE`]).
    pub fn stale_facts_wait(&self) -> bool {
        self.at_least(STALE_FACTS_WAIT_SINCE)
    }

    /// Rules 28: whether a closure offered round a downed vehicle keeps hubs' departures clear
    /// ([`CLOSURE_CLEARS_HUBS_SINCE`]).
    pub fn closure_clears_hubs(&self) -> bool {
        self.at_least(CLOSURE_CLEARS_HUBS_SINCE)
    }

    /// Rules 28: whether a leg grazing a no-go within the geofence's buffer is planned round it
    /// ([`NOGO_BUFFER_PLAN_SINCE`]).
    pub fn nogo_buffer_plan(&self) -> bool {
        self.at_least(NOGO_BUFFER_PLAN_SINCE)
    }

    /// Rules 29: whether a boat aground, or one whose position cannot be trusted, may be brought
    /// in by a tow ([`AGROUND_TOW_SINCE`]).
    pub fn aground_tow(&self) -> bool {
        self.at_least(AGROUND_TOW_SINCE)
    }

    /// Rules 29: whether a person's closure holds back the parcels whose drop point it holds
    /// ([`CLOSURE_HOLDS_DROPS_SINCE`]).
    pub fn closure_holds_drops(&self) -> bool {
        self.at_least(CLOSURE_HOLDS_DROPS_SINCE)
    }

    /// Rules 29: whether the watch officer's turn-down ends as a person's rejection does
    /// ([`TURN_DOWN_AS_REJECTION_SINCE`]).
    pub fn turn_down_as_rejection(&self) -> bool {
        self.at_least(TURN_DOWN_AS_REJECTION_SINCE)
    }

    /// Rules 29: whether a stood-down vehicle leaves its parcel and is proposed no delivery
    /// ([`STAND_DOWN_UNLOADS_SINCE`]).
    pub fn stand_down_unloads(&self) -> bool {
        self.at_least(STAND_DOWN_UNLOADS_SINCE)
    }

    /// Rules 29: whether the bridge tells a vehicle whose pack it charges in place that its
    /// charger is on ([`CHARGE_REACHES_VEHICLE_SINCE`]).
    pub fn charge_reaches_vehicle(&self) -> bool {
        self.at_least(CHARGE_REACHES_VEHICLE_SINCE)
    }

    /// Rules 29: whether an order for a hub its weather keeps on the ground waits for the weather,
    /// whatever the person answered, for a bounded time ([`WEATHER_ORDERS_WAIT_SINCE`]).
    pub fn weather_orders_wait(&self) -> bool {
        self.at_least(WEATHER_ORDERS_WAIT_SINCE)
    }

    /// Rules 30: whether a landing the bridge orders is over only at the vehicle's own touchdown
    /// ([`TOUCHDOWN_SINCE`]).
    pub fn touchdown(&self) -> bool {
        self.at_least(TOUCHDOWN_SINCE)
    }

    /// Rules 30: whether a return to a hub moves the vehicle's home there ([`HOME_AT_HUB_SINCE`]).
    pub fn home_at_hub(&self) -> bool {
        self.at_least(HOME_AT_HUB_SINCE)
    }

    /// Rules 30: whether a vehicle its own battery failsafe takes somewhere sensible is left to it
    /// ([`OWN_FAILSAFE_LEFT_SINCE`]).
    pub fn own_failsafe_left(&self) -> bool {
        self.at_least(OWN_FAILSAFE_LEFT_SINCE)
    }

    /// Rules 30: whether an energy divert goes only to a hub reached above the reserve
    /// ([`DIVERT_REACH_SINCE`]).
    pub fn divert_reach(&self) -> bool {
        self.at_least(DIVERT_REACH_SINCE)
    }

    /// Rules 30: whether a delivery held for a stale picture waits for a fresh one, never sent to
    /// a person ([`STALE_PICTURE_WAITS_SINCE`]).
    pub fn stale_picture_waits(&self) -> bool {
        self.at_least(STALE_PICTURE_WAITS_SINCE)
    }

    /// Rules 30: whether a holder short of energy is told of as it goes energy first
    /// ([`HOLD_ENERGY_EARLY_SINCE`]).
    pub fn hold_energy_early(&self) -> bool {
        self.at_least(HOLD_ENERGY_EARLY_SINCE)
    }

    /// Rules 30: whether any aircraft disarmed off a hub's landing zone is landed away, by the
    /// measures' bound ([`LANDED_AWAY_ANY_SINCE`]).
    pub fn landed_away_any(&self) -> bool {
        self.at_least(LANDED_AWAY_ANY_SINCE)
    }

    /// Rules 30: whether a dispatcher's return that expired unanswered is proposed again
    /// ([`RETURN_EXPIRED_AGAIN_SINCE`]).
    pub fn return_expired_again(&self) -> bool {
        self.at_least(RETURN_EXPIRED_AGAIN_SINCE)
    }

    /// Rules 31: whether a decision for the person is never the officer's to settle
    /// ([`OFFICER_KEEPS_DECISIONS_SINCE`]).
    pub fn officer_keeps_decisions(&self) -> bool {
        self.at_least(OFFICER_KEEPS_DECISIONS_SINCE)
    }

    /// Rules 31: whether a carrier's stand-down is offered only on evidence about the carrier, and
    /// recalls its vehicles in the air ([`CARRIER_EVIDENCE_SINCE`]).
    pub fn carrier_evidence(&self) -> bool {
        self.at_least(CARRIER_EVIDENCE_SINCE)
    }

    /// Rules 31: whether a stand-down for packs ends with a pack from outside the batch
    /// ([`PACK_SWAP_SINCE`]).
    pub fn pack_swap(&self) -> bool {
        self.at_least(PACK_SWAP_SINCE)
    }

    /// Rules 31: whether an aircraft whose delivery a play withdrew comes home rather than hover
    /// for it, and a recalling stop is offered beside one that does not recall
    /// ([`WEATHER_HOME_SINCE`]).
    pub fn weather_home(&self) -> bool {
        self.at_least(WEATHER_HOME_SINCE)
    }

    /// Rules 31: whether the waiting cards offer their controls and a tow ends cleanly, logged
    /// ([`WAIT_CONTROLS_SINCE`]).
    pub fn wait_controls(&self) -> bool {
        self.at_least(WAIT_CONTROLS_SINCE)
    }

    /// Rules 31: whether an aircraft short of energy goes home first past traffic's uncertainty,
    /// and is landed when it cannot ([`ENERGY_FIRST_SINCE`]).
    pub fn energy_first(&self) -> bool {
        self.at_least(ENERGY_FIRST_SINCE)
    }

    /// Rules 31: whether a parcel at risk is projected through its hub's hold and raised only where
    /// something can be done ([`AT_RISK_EARLY_SINCE`]).
    pub fn at_risk_early(&self) -> bool {
        self.at_least(AT_RISK_EARLY_SINCE)
    }

    /// Rules 31: whether the officer may give one verdict for a pattern
    /// ([`PATTERN_VERDICTS_SINCE`]).
    pub fn pattern_verdicts(&self) -> bool {
        self.at_least(PATTERN_VERDICTS_SINCE)
    }

    /// Rules 31: whether an aircraft giving way to traffic keeps on rather than hold on top of
    /// another of ours holding ([`HOLDS_APART_SINCE`]).
    pub fn holds_apart(&self) -> bool {
        self.at_least(HOLDS_APART_SINCE)
    }

    /// Rules 31: whether a pack charged in place is swapped onto its vehicle only while it still
    /// waits for it ([`SWAP_WAITING_ONLY_SINCE`]).
    pub fn swap_waiting_only(&self) -> bool {
        self.at_least(SWAP_WAITING_ONLY_SINCE)
    }

    /// Rules 32: whether a holding position keeps clear of the whole circle of one of ours orbiting
    /// ([`ORBIT_CLEAR_SINCE`]).
    pub fn orbit_clear(&self) -> bool {
        self.at_least(ORBIT_CLEAR_SINCE)
    }

    /// Rules 33: whether a courier is a vehicle of a scenario's courier base and the marketplace
    /// chooses the mode ([`COURIER_BASES_SINCE`]).
    pub fn courier_bases(&self) -> bool {
        self.at_least(COURIER_BASES_SINCE)
    }

    /// Rules 34: [`NEST_AIRCRAFT_SINCE`].
    pub fn nest_aircraft(&self) -> bool {
        self.at_least(NEST_AIRCRAFT_SINCE)
    }

    /// Rules 35: [`TERRAIN_FOLLOW_SINCE`].
    pub fn terrain_follow(&self) -> bool {
        self.at_least(TERRAIN_FOLLOW_SINCE)
    }

    /// Rules 36: [`TETHER_SINCE`].
    pub fn tether(&self) -> bool {
        self.at_least(TETHER_SINCE)
    }

    /// Rules 37: whether the Inbox may be divided among watch officers under an area officer
    /// (with the policy's `[officer.watches]`).
    pub fn officer_watches(&self) -> bool {
        self.at_least(OFFICER_WATCHES_SINCE)
    }
}

impl Default for RulesConfig {
    fn default() -> Self {
        RulesConfig {
            rules_version: RULES_VERSION,
            max_fact_age_s: 10,
            fact_age_intervals: None,
            orbit_radius_margin: 1.1,
            fixed_wing_default_min_turn_radius_m: 60.0,
            reserve_pct: 20.0,
            task_duration_s: 900,
            unknown_endurance: UnknownEndurance::Human,
            silent: None,
            delivery: None,
        }
    }
}

/// All rules, in order.
pub fn evaluate(spec: &IntentSpec, world: &WorldSnapshot, cfg: &RulesConfig) -> Vec<CheckResult> {
    // rules 34: a group order's check, member by member on each one's own share
    if crate::group::is_group(spec, cfg) {
        return crate::group::evaluate(spec, world, cfg).results;
    }
    // delivery orders (and a hold, where the world gives delivery inputs) have their own rule set
    if crate::delivery_rules::applies(spec, world) {
        return crate::delivery_rules::evaluate(spec, world, cfg);
    }
    let mut out = Vec::new();
    out.extend(capability(spec, world, cfg));
    out.extend(readiness(spec, world, cfg));
    out.extend(platform_limits(spec, world, cfg));
    out.extend(domain(spec, world, cfg));
    out.extend(geofence(spec, world, cfg));
    out.extend(reserves(spec, world, cfg));
    if out.is_empty() {
        out.push(CheckResult::new(
            RuleId::Capability,
            None,
            Outcome::Fail,
            "no rule evaluated (no target)",
        ));
    }
    out
}

/// Whether a set of results lets the intent proceed.
pub fn passed(results: &[CheckResult], kind: TaskKind) -> bool {
    // rules 34: a group member's own failure classes that member (its `class`), and the group's
    // `strength` rule decides whether enough are left
    results.iter().filter(|r| r.class.is_none()).all(|r| match r.outcome {
        Outcome::Pass | Outcome::Hold => true,
        Outcome::Fail => false,
        Outcome::NotEvaluated | Outcome::Unverified => !kind.is_consequential(),
    })
}

/// The results a human must judge (outcome `Unverified`), as `"rule uid: detail"`.
pub fn unverified(results: &[CheckResult]) -> Vec<String> {
    results
        .iter()
        .filter(|r| r.outcome == Outcome::Unverified)
        .map(|r| match &r.uid {
            Some(u) => format!("{} {u}: {}", r.rule.as_str(), r.detail),
            None => format!("{}: {}", r.rule.as_str(), r.detail),
        })
        .collect()
}

/// The results a person must judge because a delivery check came out `hold`, as
/// `"rule uid: CODE, CODE: detail"`. Policy sends such an order to the inbox whatever its tier.
pub fn held(results: &[CheckResult]) -> Vec<String> {
    results
        .iter()
        .filter(|r| r.outcome == Outcome::Hold)
        .map(|r| {
            let who = r.uid.as_ref().map(|u| format!(" {u}")).unwrap_or_default();
            format!("{}{who}: {}: {}", r.rule.as_str(), r.codes.join(", "), r.detail)
        })
        .collect()
}

pub(crate) fn per_vehicle(
    spec: &IntentSpec,
    world: &WorldSnapshot,
    rule: RuleId,
    f: impl Fn(&Uid, &VehicleFacts) -> CheckResult,
) -> Vec<CheckResult> {
    spec.uids
        .iter()
        .map(|uid| match world.vehicles.get(uid) {
            Some(v) => f(uid, v),
            None => CheckResult::new(
                rule,
                Some(uid),
                Outcome::Fail,
                "vehicle not in the world model",
            ),
        })
        .collect()
}

/// A fact that exists and is fresh enough, or why not.
pub(crate) fn fresh<'a, T>(
    fact: &'a Option<Fact<T>>,
    v: &VehicleFacts,
    what: &str,
    world: &WorldSnapshot,
    cfg: &RulesConfig,
) -> Result<&'a T, String> {
    let f = fact
        .as_ref()
        .ok_or_else(|| format!("cannot evaluate: no {what} reported"))?;
    let age_ms = world.t.ms_since(f.t);
    let (max_ms, scaled) = cfg.fact_age_limit_ms(v.report_interval_ms);
    if age_ms > max_ms {
        let why = match (scaled, v.report_interval_ms) {
            (true, Some(i)) => format!(": link reports every {} s", f64::from(i) / 1000.0),
            _ => String::new(),
        };
        return Err(format!(
            "cannot evaluate: {what} is {:.1} s old (limit {} s{why})",
            age_ms as f64 / 1000.0,
            max_ms as f64 / 1000.0
        ));
    }
    Ok(&f.value)
}

pub(crate) fn is_safety_command(kind: TaskKind) -> bool {
    matches!(
        kind,
        TaskKind::Hold | TaskKind::Rtl | TaskKind::ReturnToHub | TaskKind::LandNow | TaskKind::Abort
    )
}

/// The platform kind supports the task (the KINDS table), the platform is in the catalog,
/// and a track target exists. Rules 34: a transit is among a mover's tasks; the list a refusal
/// gives names it under rules 34 only, so an older log's details read as they were.
pub fn capability(spec: &IntentSpec, world: &WorldSnapshot, _cfg: &RulesConfig) -> Vec<CheckResult> {
    let r = RuleId::Capability;
    let kind = spec.kind();
    per_vehicle(spec, world, r, |uid, v| {
        let fail = |d: String| CheckResult::new(r, Some(uid), Outcome::Fail, d);
        let Some(platform) = &v.platform else {
            return fail("cannot evaluate: platform not in the catalog".into());
        };
        let Some(ap) = &v.autopilot else {
            return fail("cannot evaluate: autopilot type unknown (no heartbeat yet)".into());
        };
        let ap = ap.value;
        // rules 27: a ground vehicle or a sub lays mines (a lay order exists from rules 27 only)
        let lays = false && matches!(ap, AutopilotKind::Ugv);
        if !ap.supports(kind) && !lays {
            // rules 34: a transit exists from rules 34 only (refused before the checks under
            // older rules), so their details name none
            let list: Vec<_> = ap
                .tasks()
                .iter()
                .filter(|k| **k != TaskKind::Transit || true)
                .map(|k| k.as_str())
                .collect();
            let can = if list.is_empty() {
                "nothing".to_string()
            } else {
                list.join(", ")
            };
            return fail(format!(
                "{} ({}) can't {}; supports: {}",
                platform.id,
                ap.as_str(),
                kind.as_str(),
                can
            ));
        }
        CheckResult::new(
            r,
            Some(uid),
            Outcome::Pass,
            format!("{} supports {}", ap.as_str(), kind.as_str()),
        )
    })
}

/// Navigation is ready and the status is fresh. Hold and RTL are exempt: they are the
/// safety commands, and the autopilot applies its own checks to them. On dead reckoning (no
/// GNSS fix) a sub passes, a fixed-wing (plane, VTOL) is `Unverified` (a human judges it),
/// anything else fails.
pub fn readiness(spec: &IntentSpec, world: &WorldSnapshot, cfg: &RulesConfig) -> Vec<CheckResult> {
    let r = RuleId::Readiness;
    let kind = spec.kind();
    per_vehicle(spec, world, r, |uid, v| {
        let res = |o, d: String| CheckResult::new(r, Some(uid), o, d);
        // rules 30: one an operator confirmed lost takes no order, a hold or rtl included (no
        // one can command it, and a lost vehicle is out of the keep-outs); a report from it
        // revokes the loss before this reads it
        if let Some(l) = world.nodes_lost.get(uid).filter(|l| l.holds()) {
            return res(
                Outcome::Fail,
                format!("{}: a vehicle confirmed lost takes no order (a report from it revokes the loss)", l.describe()),
            );
        }
        if is_safety_command(kind) || kind.is_ground_order() {
            return res(Outcome::Pass, format!("not required for {}", kind.as_str()));
        }
        match fresh(&v.nav_ready, v, "navigation status", world, cfg) {
            Err(e) => return res(Outcome::Fail, e),
            Ok(false) => return res(Outcome::Fail, "navigation not ready (GPS/EKF)".into()),
            Ok(true) => {}
        }
        // dead reckoning (no GNSS) is how a submerged AUV navigates. A fixed-wing flies on
        // on airspeed dead reckoning (ArduPlane has no EKF failsafe for it), so it stays
        // taskable, out of a jammer for one, but a human judges a position that drifts.
        // Anyone else needs a fix (their EKF gives up the position, as ArduPilot's does).
        let dead_reckoning =
            v.nav_source.as_ref().map(|f| f.value) == Some(NavSource::DeadReckoning);
        let ap = v.autopilot.as_ref().map(|f| f.value);
        let is_sub = false;
        let fixed_wing = ap.is_some_and(AutopilotKind::is_fixed_wing);
        if dead_reckoning && !is_sub && !fixed_wing {
            return res(
                Outcome::Fail,
                "navigation on dead reckoning only (no GNSS fix)".into(),
            );
        }
        if dead_reckoning && fixed_wing {
            return res(
                Outcome::Unverified,
                "navigation on dead reckoning (no GNSS fix): position error grows with time".into(),
            );
        }
        if dead_reckoning {
            return res(
                Outcome::Pass,
                "navigation ready (dead reckoning, no GNSS fix: position error grows with distance)"
                    .into(),
            );
        }
        res(Outcome::Pass, "navigation ready".into())
    })
}

/// Orbit radius against the platform's minimum turn radius. Returns a suggested radius
/// instead of widening silently (the Python bridge widened silently).
pub fn platform_limits(
    spec: &IntentSpec,
    world: &WorldSnapshot,
    cfg: &RulesConfig,
) -> Vec<CheckResult> {
    let r = RuleId::PlatformLimits;
    per_vehicle(spec, world, r, |uid, v| {
        let res = |o, d: String| CheckResult::new(r, Some(uid), o, d);
        let Task::Orbit { radius_m, .. } = &spec.task else {
            return res(
                Outcome::Pass,
                format!("no platform limit applies to {}", spec.kind().as_str()),
            );
        };
        let (Some(platform), Some(ap)) = (&v.platform, &v.autopilot) else {
            return res(
                Outcome::Fail,
                "cannot evaluate: platform or autopilot unknown".into(),
            );
        };
        let (min_r, why) = match platform.min_turn_radius_m {
            Some(m) => (m, "minimum turn radius"),
            None if ap.value.is_fixed_wing() => (
                cfg.fixed_wing_default_min_turn_radius_m,
                "default fixed-wing loiter radius",
            ),
            None => {
                return res(
                    Outcome::Pass,
                    format!("{} has no minimum turn radius", ap.value.as_str()),
                );
            }
        };
        let need = (min_r * cfg.orbit_radius_margin).ceil();
        if *radius_m >= need {
            res(
                Outcome::Pass,
                format!(
                    "radius {radius_m:.0} m >= {need:.0} m ({why} {min_r:.0} m x {})",
                    cfg.orbit_radius_margin
                ),
            )
        } else {
            let mut c = res(
                Outcome::Fail,
                format!(
                    "radius {radius_m:.0} m is below {need:.0} m ({why} {min_r:.0} m x {})",
                    cfg.orbit_radius_margin
                ),
            );
            c.fix = Some(Fix::WidenRadius { radius_m: need });
            c
        }
    })
}

/// Which surface a platform's waypoints must be on, if any.
pub fn required_surface(domain: Domain, _autopilot: Option<AutopilotKind>) -> Option<&'static str> {
    match domain {
        Domain::Surface => Some("water"),
        Domain::Ground => Some("land"),
        _ => None,
    }
}

/// Whether the engine needs to ask the terrain oracle for this intent.
pub fn needs_terrain(spec: &IntentSpec, world: &WorldSnapshot) -> bool {
    spec.task.path().is_some()
        && spec.uids.iter().any(|u| {
            world
                .vehicles
                .get(u)
                .and_then(|v| v.platform.as_ref())
                .is_some_and(|p| required_surface(p.domain, p.autopilot).is_some())
        })
}

/// Boats and subs keep to water, UGVs to land: up to rules 16 their waypoints; from rules 17
/// the waypoints and every leg of the route ([`domain_route`]).
pub fn domain(spec: &IntentSpec, world: &WorldSnapshot, cfg: &RulesConfig) -> Vec<CheckResult> {
    domain_route(spec, world, cfg)
}

/// Rules 17: the waypoints as before (each answered exactly), then the points along every
/// straight leg of each vehicle's route ([`crate::route::Route::legs`], [`crate::route::along`]),
/// in travel order: the transit from its position, the task path's legs, the return home (an
/// the wrong surface refuses the order, naming the leg, the point and how far along it is; a leg
/// that starts at the vehicle may leave the wrong surface within [`crate::route::LEG_ENDS_M`],
/// and one that ends at home may reach it there (a pier, a slipway, a grid edge at the berth).
/// A hold or an rtl, the safety commands, are never refused for their way: an rtl whose way home
/// crosses the wrong surface passes with a warning (the bridge alerts on it while it runs), and
/// one whose way can't be checked is not evaluated.
fn domain_route(spec: &IntentSpec, world: &WorldSnapshot, cfg: &RulesConfig) -> Vec<CheckResult> {
    use crate::route::{LEG_ENDS_M, LEG_STEP_M, along};
    let r = RuleId::Domain;
    let kind = spec.kind();
    let safety = is_safety_command(kind);
    per_vehicle(spec, world, r, |uid, v| {
        let res = |o, d: String| CheckResult::new(r, Some(uid), o, d);
        let not_checked = |why: String| {
            if safety {
                res(
                    Outcome::NotEvaluated,
                    format!("path not checked ({} is a safety command): {why}", kind.as_str()),
                )
            } else {
                res(Outcome::Fail, why)
            }
        };
        let Some(platform) = &v.platform else {
            return res(
                Outcome::Fail,
                "cannot evaluate: platform not in the catalog".into(),
            );
        };
        let Some(need) = required_surface(platform.domain, platform.autopilot) else {
            return res(
                Outcome::Pass,
                "no surface constraint for this domain".into(),
            );
        };
        let route = match route_for(spec, v, world, cfg) {
            Ok(route) => route,
            Err(e) => return not_checked(e),
        };
        if route.is_empty() {
            return res(Outcome::Pass, format!("no path for {}", kind.as_str()));
        }
        match &world.terrain {
            TerrainInputs::Unavailable { reason } => {
                return res(
                    Outcome::NotEvaluated,
                    format!("terrain unavailable: {reason}"),
                );
            }
            TerrainInputs::NotQueried | TerrainInputs::NotNeeded => {
                return not_checked("cannot evaluate: terrain was not sampled".into());
            }
            TerrainInputs::Sampled { .. } => {}
        }
        let is = if need == "water" { "not water" } else { "not land" };
        // the waypoints, each answered exactly, as up to rules 16
        let waypoints = route.task.as_ref().map_or(0, |p| p.points.len());
        if let Some(path) = &route.task {
            for (i, p) in path.points.iter().enumerate() {
                let at = format!("waypoint {} ({:.5}, {:.5})", i + 1, p.lon, p.lat);
                let ok = match world.terrain.lookup(*p) {
                    None => {
                        return res(
                            Outcome::Fail,
                            format!("cannot evaluate: no terrain sample for {at}"),
                        );
                    }
                    Some(Surface::OutsideCoverage) => {
                        return res(
                            Outcome::Fail,
                            format!("cannot evaluate: {at} is outside terrain coverage"),
                        );
                    }
                    Some(Surface::Land) => need == "land",
                    Some(Surface::Water { depth_m }) => need == "water" && *depth_m > 0.0,
                };
                if !ok {
                    return res(
                        Outcome::Fail,
                        format!("{at} is {is}; {} needs {need}", platform.id),
                    );
                }
            }
        }
        // the legs, in travel order
        let good = if need == "water" { 'w' } else { 'l' };
        let mut points = 0usize;
        let mut ends: Vec<String> = Vec::new();
        for leg in route.legs() {
            let Some(pts) = along(leg.from, leg.to) else {
                return not_checked(format!(
                    "cannot evaluate: the {} is {:.0} km, longer than the {:.0} km the rule samples",
                    leg.name,
                    haversine_m(leg.from, leg.to) / 1000.0,
                    crate::route::LEG_MAX_M / 1000.0
                ));
            };
            if pts.is_empty() {
                continue;
            }
            let Some(answers) = world.terrain.along_for(leg.from, leg.to) else {
                return not_checked(format!("cannot evaluate: no terrain answers along the {}", leg.name));
            };
            let letters: Vec<char> = answers.surfaces.chars().collect();
            if letters.len() != pts.len() {
                return not_checked(format!(
                    "cannot evaluate: {} terrain answers along the {}, which has {} points",
                    letters.len(),
                    leg.name,
                    pts.len()
                ));
            }
            points += pts.len();
            let len = haversine_m(leg.from, leg.to);
            // a leg from the vehicle may leave the wrong surface it starts on, and one to home
            // may reach it there, each within LEG_ENDS_M and only before (after) the right one
            let first_good = letters.iter().position(|c| *c == good).unwrap_or(letters.len());
            let last_good = letters.iter().rposition(|c| *c == good);
            for (i, ((p, d), c)) in pts.iter().zip(&letters).enumerate() {
                if *c == good {
                    continue;
                }
                if leg.departs && i < first_good && *d <= LEG_ENDS_M {
                    let e = format!("the {} starts off {need} within {LEG_ENDS_M:.0} m of the vehicle", leg.name);
                    if !ends.contains(&e) {
                        ends.push(e);
                    }
                    continue;
                }
                if leg.arrives_home && last_good.is_none_or(|g| i > g) && len - d <= LEG_ENDS_M {
                    let e = format!("the {} ends off {need} within {LEG_ENDS_M:.0} m of home", leg.name);
                    if !ends.contains(&e) {
                        ends.push(e);
                    }
                    continue;
                }
                let at = format!("({:.5}, {:.5}), {d:.0} m along it", p.lon, p.lat);
                if *c == 'o' {
                    return not_checked(format!("cannot evaluate: the {} leaves terrain coverage at {at}", leg.name));
                }
                let crosses = match (need, *c) {
                    ("water", 'd') => "water no deeper than 0 m",
                    ("water", _) => "land",
                    _ => "water",
                };
                let detail = format!("{} crosses {crosses} at {at}; {} needs {need}{}", leg.name, platform.id, plan_note(world, uid, false, false));
                if safety {
                    // the safety command goes as ordered, and a person is told
                    let mut c = res(
                        Outcome::Pass,
                        format!("{detail}: the {} goes as ordered (a safety command)", kind.as_str()),
                    );
                    c.warning = Some(format!(
                        "{} path crosses {crosses} at ({:.5}, {:.5}), {d:.0} m along the {}: send a safer order",
                        kind.as_str(),
                        p.lon,
                        p.lat,
                        leg.name
                    ));
                    return c;
                }
                return res(Outcome::Fail, detail);
            }
        }
        let parts = route.parts();
        let mut detail = if waypoints > 0 {
            format!("all {waypoints} waypoints on {need}, and the {parts} ({points} points every {LEG_STEP_M:.0} m)")
        } else {
            format!("the {parts} on {need} ({points} points every {LEG_STEP_M:.0} m)")
        };
        for e in ends {
            detail.push_str("; ");
            detail.push_str(&e);
        }
        detail.push_str(&plan_note(world, uid, true, false));
        res(Outcome::Pass, detail)
    })
}

/// Rules 22: what the plans for vehicle `uid` did, for a check's detail: `routed` the legs
/// routed around what they met (a passing check), else the ones no route exists for (a failing
/// one), each `"; <summary>"`; `no_go` the ones round a no-go area (the geofence's), else round
/// the wrong surface (the domain rule's); empty when none.
fn plan_note(world: &WorldSnapshot, uid: &Uid, routed: bool, no_go: bool) -> String {
    world
        .route_plans
        .get(uid)
        .into_iter()
        .flatten()
        .filter(|p| p.no_route.is_none() == routed && p.met.starts_with("no-go") == no_go && !p.met.starts_with(crate::plan::FLEET_MET))
        .map(|p| format!("; {}", p.summary()))
        .collect()
}

/// No part of a vehicle's route enters a no-go area: the transit leg from its position to
/// the task, the task path, and the return leg home (see [`crate::route`]). A leg that
/// starts at the vehicle's position inside a no-go area is leaving it, which is allowed
/// (otherwise a vehicle that strayed in could never be brought out). For rtl, a return leg
/// that can't be checked is `NotEvaluated` rather than a failure: rtl is the safety command.
pub fn geofence(spec: &IntentSpec, world: &WorldSnapshot, cfg: &RulesConfig) -> Vec<CheckResult> {
    let r = RuleId::Geofence;
    let kind = spec.kind();
    per_vehicle(spec, world, r, |uid, v| {
        let res = |o, d: String| CheckResult::new(r, Some(uid), o, d);
        let not_checked = |why: String| {
            if kind == TaskKind::Rtl {
                res(
                    Outcome::NotEvaluated,
                    format!("return leg not checked (rtl is a safety command): {why}"),
                )
            } else {
                res(Outcome::Fail, why)
            }
        };
        let route = match route_for(spec, v, world, cfg) {
            Ok(route) => route,
            Err(e) => return not_checked(e),
        };
        if route.is_empty() {
            return res(Outcome::Pass, format!("no path for {}", kind.as_str()));
        }
        let Some(areas) = &world.areas else {
            return not_checked("cannot evaluate: no area set loaded".into());
        };
        let no_go: Vec<&Area> = areas.no_go().collect();
        // rules 22: through the waypoints a plan routes its legs through
        if let Some(path) = &route.task_routed() {
            for area in &no_go {
                if let Some(why) = area.intrusion(path) {
                    return res(
                        Outcome::Fail,
                        format!("task path: {why} (no-go: {}){}", area.name, plan_note(world, uid, false, true)),
                    );
                }
            }
        }
        let mut leaving: Vec<&str> = Vec::new();
        for seg in &route.segments() {
            for area in &no_go {
                if let Some(why) = segment_enters(area, seg) {
                    return res(Outcome::Fail, format!("{why} (no-go: {}){}", area.name, plan_note(world, uid, false, true)));
                }
                if seg.from_vehicle
                    && area.contains(seg.from)
                    && !leaving.contains(&area.id.as_str())
                {
                    leaving.push(&area.id);
                }
            }
        }
        let mut detail = format!("clear of {} no-go areas ({}){}", no_go.len(), route.parts(), plan_note(world, uid, true, true));
        if !leaving.is_empty() {
            detail.push_str(&format!(
                "; starts inside {} and leaves it",
                leaving.join(", ")
            ));
        }
        res(Outcome::Pass, detail)
    })
}

/// Why a single leg enters a no-go area, naming the leg, or None.
fn segment_enters(area: &Area, seg: &Segment) -> Option<String> {
    let name = seg.name();
    if area.contains(seg.to) {
        return Some(format!("{name}: {} is inside {}", seg.to_label, area.id));
    }
    if area.contains(seg.from) {
        if seg.from_vehicle {
            // Already inside: the leg leaves it.
            return None;
        }
        return Some(format!("{name}: {} is inside {}", seg.from_label, area.id));
    }
    if area.segment_touches_boundary(seg.from, seg.to) {
        return Some(format!("{name} crosses {}", area.id));
    }
    None
}

/// Endurance left after the task stays above the reserve. Estimate: the transit leg to
/// waypoint 1, time on task (at least one lap, at least the configured horizon), the return
/// leg home (the same legs the geofence checks), all at cruise speed, against battery x
/// full endurance. Hold and rtl are exempt. With no endurance figure the result depends on
/// `unknown_endurance` (default: `Unverified`, routed to a human).
pub fn reserves(spec: &IntentSpec, world: &WorldSnapshot, cfg: &RulesConfig) -> Vec<CheckResult> {
    let r = RuleId::Reserves;
    per_vehicle(spec, world, r, |uid, v| {
        let res = |o, d: String| CheckResult::new(r, Some(uid), o, d);
        let fail = |d: String| res(Outcome::Fail, d);
        let Some(path) = spec.task.path().filter(|_| !is_safety_command(spec.kind())) else {
            return res(
                Outcome::Pass,
                format!("not required for {}", spec.kind().as_str()),
            );
        };
        let Some(platform) = &v.platform else {
            return fail("cannot evaluate: platform not in the catalog".into());
        };
        let reserve_pct = spec
            .constraints
            .reserve_pct
            .map_or(cfg.reserve_pct, |c| c.max(cfg.reserve_pct));
        let battery = match fresh(&v.battery_pct, v, "battery level", world, cfg) {
            Ok(b) => *b,
            Err(e) => return fail(e),
        };
        let Some(endurance_h) = platform.endurance_h.filter(|e| *e > 0.0) else {
            return match cfg.unknown_endurance {
                UnknownEndurance::Human if battery >= reserve_pct => res(
                    Outcome::Unverified,
                    format!(
                        "not evaluated: endurance unknown for {}; battery {battery:.0}% >= reserve {reserve_pct:.0}% now, task cost not estimated; needs a human",
                        platform.id
                    ),
                ),
                UnknownEndurance::Fail => fail(format!(
                    "cannot evaluate: no endurance figure for {}",
                    platform.id
                )),
                UnknownEndurance::BatteryNow if battery >= reserve_pct => res(
                    Outcome::Pass,
                    format!(
                        "battery {battery:.0}% >= reserve {reserve_pct:.0}% now (no endurance figure, task cost not estimated)"
                    ),
                ),
                UnknownEndurance::Human | UnknownEndurance::BatteryNow => fail(format!(
                    "battery {battery:.0}% below reserve {reserve_pct:.0}%"
                )),
            };
        };
        let Some(cruise) = platform.cruise_mps.filter(|c| *c > 0.0) else {
            return fail(format!(
                "cannot evaluate: no cruise speed for {}",
                platform.id
            ));
        };
        let route = match route_for(spec, v, world, cfg) {
            Ok(route) => route,
            Err(e) => return fail(e),
        };
        let leg_m = |s: &Option<Segment>| s.as_ref().map_or(0.0, |s| haversine_m(s.from, s.to));
        let lap_m: f64 = path
            .legs()
            .iter()
            .map(|(_, a, b)| haversine_m(*a, *b))
            .sum();
        let on_task_s = (lap_m / cruise)
            .max(f64::from(cfg.task_duration_s))
            .max(f64::from(spec.constraints.duration_s.unwrap_or(0)));
        // rules 22: the transit through the waypoints a plan routes it through
        let used_s = route.transit_m() / cruise + on_task_s + leg_m(&route.ret) / cruise;
        let full_s = endurance_h * 3600.0;
        let left_s = battery / 100.0 * full_s - used_s;
        let reserve_s = reserve_pct / 100.0 * full_s;
        let detail = format!(
            "{:.0} min left after task (task {:.0} min, battery {battery:.0}% of {:.0} min), reserve {:.0} min ({reserve_pct:.0}%)",
            left_s / 60.0,
            used_s / 60.0,
            full_s / 60.0,
            reserve_s / 60.0
        );
        if left_s >= reserve_s {
            res(Outcome::Pass, detail)
        } else {
            fail(detail)
        }
    })
}

// ---- space kinds (collect, cover) -------------------------------------------------------

