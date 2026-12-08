//! The watch officer's triage (rules 7, [`crate::rules::OFFICER_TRIAGE_SINCE`];
//! docs/design/watch-officer.md).
//!
//! While an AI watch officer is on watch, every item that would reach the person's Inbox (an
//! order waiting for a person, an alert) goes to the officer first. The officer handles what it
//! can within the policy's limits and passes the rest on with a recommendation; an item it has
//! not triaged by its deadline reaches the person anyway, marked untriaged. Some items never wait
//! for it at all (the policy's `[officer.bypass]`: an emergency landing, an operator's own order).
//!
//! This module is the policy's `[officer]` section and [`route`], the pure function that sends an
//! item to the officer or straight to the person and sets its deadline. The bridge calls it as an
//! item appears and logs the result (`triage.routed`, with the item's inputs by value); replay
//! calls it again on the logged inputs and the logged policy and compares. The officer's own
//! verdicts are inputs to the log, as a person's decisions are; they decide nothing here.

use serde::{Deserialize, Serialize};
use std::collections::BTreeMap;

use crate::Time;

/// `[officer]` in the policy file (policy schema 4, rules 7). Absent: no triage, whatever runs.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct OfficerPolicy {
    /// The agent that triages (its MCP id). Only it is the officer; its presence on MCP is what
    /// puts the run on watch.
    #[serde(default = "default_agent")]
    pub agent: String,
    /// The officer counts as gone when it has made no MCP call for this long, s: every item it
    /// holds then goes to the person at once.
    #[serde(default = "default_absent_after_s")]
    pub absent_after_s: u32,
    #[serde(default)]
    pub deadline_s: Deadlines,
    #[serde(default)]
    pub bypass: Bypass,
    #[serde(default)]
    pub handle: Handle,
    /// Rules 28 ([`crate::rules::OFFICER_ADVISES_SINCE`]): the officer that polls but has not acted
    /// within this long of an item it holds is off watch until it acts again, s (absent: polls
    /// alone keep it on watch, as under older rules).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub answer_within_s: Option<u32>,
    /// Rules 28: how the drivers batch the officer's turns (absent: the drivers' own).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub wake: Option<Wake>,
    /// Rules 37 ([`crate::rules::OFFICER_WATCHES_SINCE`], policy schema 14): the Inbox divided
    /// among several officers, one a watch, under this one (absent: one officer triages it all).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub watches: Option<Watches>,
}

/// `[officer.watches]` (rules 37, docs/design/watch-officer.md section 13): a hierarchy of
/// officers. Each watch (a site of the scenario, or a hub) has its own officer, the agent
/// `<agent_prefix><watch id>`, which triages the items of its hubs; the policy's `agent` is the
/// area officer over them: it takes what belongs to no watch and a watch whose officer is off,
/// may give a verdict on any item an officer holds, and answers a pattern that spans hubs. No
/// layer may do more than `[officer.handle]` lets one officer do, and none approves anything.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Watches {
    /// What a watch is: a `site` of the scenario (its dispatch file's `[[site]]`; a hub of no
    /// site is a watch of its own), or each `hub`.
    pub by: WatchBy,
    /// A watch's officer is the agent `<agent_prefix><watch id>`.
    pub agent_prefix: String,
    /// One cause at this many hubs at once is one pattern of the area, answered once (0: never).
    pub area_min_hubs: u32,
    /// The causes hubs can share (an incident's family): a weather cell, a backhaul's outage.
    pub area_families: Vec<String>,
    /// Watches named here, each with its hubs, before `by` is asked (a hub in none is by `by`):
    /// an operation whose watches are not its scenario's sites (one officer over several).
    #[serde(skip_serializing_if = "BTreeMap::is_empty")]
    pub groups: BTreeMap<String, Vec<String>>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum WatchBy {
    Site,
    Hub,
}

impl Default for Watches {
    fn default() -> Self {
        Watches { by: WatchBy::Site, agent_prefix: "agent-watch-".into(), area_min_hubs: 2, area_families: vec!["weather".into(), "link".into()], groups: BTreeMap::new() }
    }
}

impl Watches {
    /// The agent that keeps the watch `watch`.
    pub fn agent_of(&self, watch: &str) -> String {
        format!("{}{watch}", self.agent_prefix)
    }

    /// The watch `[officer.watches.groups]` names for a hub, if any.
    pub fn group_of(&self, hub: &str) -> Option<&str> {
        self.groups.iter().find(|(_, hubs)| hubs.iter().any(|h| h == hub)).map(|(w, _)| w.as_str())
    }
}

impl OfficerPolicy {
    /// Whether `agent` is one of this policy's officers: the officer itself, or (rules 37, with
    /// `[officer.watches]`) a watch's.
    pub fn is_officer(&self, agent: &str) -> bool {
        agent == self.agent || self.watches.as_ref().is_some_and(|w| agent.len() > w.agent_prefix.len() && agent.starts_with(&w.agent_prefix))
    }

    /// Rules 37: the officer an item of `watch` goes to, among those on watch (`on`): its watch's
    /// own, else the area officer, else none (the item is the person's, as with no officer).
    pub fn officer_for(&self, watch: Option<&str>, on: &std::collections::BTreeSet<String>) -> Option<String> {
        let own = self.watches.as_ref().zip(watch).map(|(w, id)| w.agent_of(id)).filter(|a| on.contains(a));
        own.or_else(|| on.contains(&self.agent).then(|| self.agent.clone()))
    }
}

/// `[officer.wake]` (rules 28): how long a driver gathers items before it starts the officer's
/// turn, and how long before the earliest deadline it starts one whatever it has gathered, s. The
/// drivers (agents/watch/wake.py, eval/headless/officer.py) read them from `get_policy`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Wake {
    /// Gather held orders this long after the first arrives.
    pub batch_held_s: u32,
    /// Gather alerts this long after the first arrives.
    pub batch_alert_s: u32,
    /// Start a turn this long before the earliest deadline among the items gathered: at least a
    /// slow turn's length, or the deadline passes during it.
    pub lead_s: u32,
}

impl Default for Wake {
    fn default() -> Self {
        Wake { batch_held_s: 20, batch_alert_s: 60, lead_s: 130 }
    }
}

fn default_agent() -> String {
    "agent-watch".into()
}

fn default_absent_after_s() -> u32 {
    20
}

/// `[officer.deadline_s]`: how long an item waits for the officer's verdict before it goes to the
/// person, s.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Deadlines {
    /// An order waiting for a person.
    pub held: u32,
    /// An alert.
    pub alert: u32,
    /// An order also reaches the person at least this long before its approval expires, so a
    /// person always has time to decide it; one that expires sooner than this goes to the person
    /// at once.
    pub before_expiry_s: u32,
}

impl Default for Deadlines {
    fn default() -> Self {
        Deadlines { held: 30, alert: 60, before_expiry_s: 15 }
    }
}

/// `[officer.bypass]`: what never waits for the officer.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Bypass {
    /// Order kinds that go straight to the person (`land_now`, `abort`: their approval expires in
    /// seconds and a delay can cost the vehicle).
    pub kinds: Vec<String>,
    /// Alert kinds that go straight to the person.
    pub alerts: Vec<String>,
    /// Alert severities that go straight to the person (`high`, `medium`, `info`).
    pub severity: Vec<String>,
}

/// `[officer.handle]`: what the officer may settle without the person (docs/design/watch-officer.md
/// section 6). Everything else it may only pass on, with its recommendation.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct Handle {
    /// Alert kinds it may mark handled.
    pub alerts: Vec<String>,
    /// The dispatcher's held orders it may turn down: by kind, and only when every holding
    /// check's code is one of `codes` (from rules 23, our own spacing may stand beside them:
    /// [`TurnDown::allows_codes`]). Never a safety kind ([`SAFETY_KINDS`]).
    pub turn_down: TurnDown,
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct TurnDown {
    pub kinds: Vec<String>,
    pub codes: Vec<String>,
}

/// Our own fleet's spacing: the hub's sequencing and our own routes crossing or close, which
/// automation keeps whatever the order (delivery-rules.md; the "separation" family of
/// incidents.md section 2). Other traffic (`SEP_TRAFFIC_*`) is not ours to keep and is not here.
pub const SPACING_CODES: [&str; 3] = ["SEP_HUB_ZONE", "SEP_MARGINAL", "SEP_ROUTE_CONFLICT"];

/// Rules 27: other traffic and a picture too old or too thin to read it by, which the dispatcher
/// waits out on the ground (the bridge's `TRAFFIC_CODES` and `SEP_TRAFFIC_UNKNOWN`). Beside a code
/// the officer may turn an order down for they add no question for the person: not flying is never
/// made riskier by other traffic.
pub const WAITED_OUT: [&str; 6] = ["SEP_TRAFFIC_CONFLICT", "SEP_TRAFFIC_NONCOOP", "SEP_TRAFFIC_UNKNOWN", "SEP_SHIP_CPA", "SEP_SHIP_AHEAD", "SEP_PICTURE_DEGRADED"];

impl TurnDown {
    /// Whether an order held for `codes` may be turned down by its codes (its kind and proposer
    /// are checked beside this): every code is one of `codes`, or, from rules 23
    /// ([`crate::rules::TURN_DOWN_SPACING_SINCE`]), our own spacing ([`SPACING_CODES`]) beside at
    /// least one that is, and from rules 27 ([`crate::rules::PATTERN_LIMITS_SINCE`]) other traffic
    /// and a stale picture ([`WAITED_OUT`]) too. The bridge asks under its rules, replay under the
    /// log's.
    pub fn allows_codes(&self, held: &[String], rules: &crate::rules::RulesConfig) -> bool {
        let listed = |c: &String| self.codes.contains(c);
        let spacing = |c: &String| rules.turn_down_spacing() && SPACING_CODES.contains(&c.as_str());
        let traffic = |c: &String| rules.pattern_limits() && WAITED_OUT.contains(&c.as_str());
        held.iter().any(listed) && held.iter().all(|c| listed(c) || spacing(c) || traffic(c))
    }
}

/// The dispatcher's agent id (the bridge's own automation): the only proposer whose held orders
/// the officer may turn down, by having it withdraw them.
pub const DISPATCHER: &str = "dispatcher";

/// Order kinds the officer may never turn down: withdrawing one can raise a vehicle's exposure.
pub const SAFETY_KINDS: [&str; 5] = ["land_now", "abort", "return_to_hub", "hold", "rtl"];

/// Rules 31 ([`crate::rules::OFFICER_KEEPS_DECISIONS_SINCE`]): the alerts that are a decision for
/// the person, as eval/measure/important.toml's `[class.decision_alert]` names them (version 2):
/// (its kind, the severity from which it is one, whether the kind is also raised below that
/// severity, as a notice). The officer may advise on each, never settle one; a kind raised below
/// its severity (a parcel at risk no courier can save, an order nothing confirmed whose vehicle is
/// only silent) is a notice there, and may be the officer's.
pub const PERSON_DECISIONS: [(&str, &str, bool); 12] = [
    ("vehicle_down", "high", false),
    ("hub_outage", "high", false),
    ("restriction_ahead", "high", false),
    ("landed_away", "high", false),
    ("hub_weather", "high", false),
    ("pack_suspect", "high", false),
    ("return_failed", "medium", false),
    ("may_be_running", "high", true),
    ("silent_long", "high", false),
    ("spoof_suspected", "high", false),
    ("parcel_at_risk", "high", true),
    ("play_expired", "medium", false),
];

/// A severity's rank (high above medium above info); an unknown one ranks lowest.
fn severity_rank(s: &str) -> u8 {
    match s {
        "high" => 3,
        "medium" => 2,
        "info" => 1,
        _ => 0,
    }
}

/// Rules 31: whether an alert of `kind` at `severity` (none: its kind's lowest) is a decision for
/// the person ([`PERSON_DECISIONS`]).
pub fn is_person_decision(kind: &str, severity: Option<&str>) -> bool {
    PERSON_DECISIONS.iter().any(|(k, floor, below)| *k == kind && (!below || severity.is_some_and(|s| severity_rank(s) >= severity_rank(floor))))
}

impl OfficerPolicy {
    /// Rules 31 ([`crate::rules::OFFICER_KEEPS_DECISIONS_SINCE`]): a policy may not give the officer
    /// a decision that is the person's: an alert kind that is always one ([`PERSON_DECISIONS`]) in
    /// `[officer.handle] alerts`, or a turn-down code of the risk matrix's marginal band (`risk_codes`,
    /// the policy's `[risk] codes`: an order held only there is the policy's default answer, or a
    /// person's stop). Checked under the rules a run decides by, and by replay under the log's.
    pub fn keeps_decisions(&self, risk_codes: &[String]) -> Result<(), String> {
        if let Some((k, floor, _)) = PERSON_DECISIONS.iter().find(|(k, _, below)| !below && self.handle.alerts.iter().any(|a| a == k)) {
            return Err(format!(
                "officer.handle.alerts: {k} is a decision for the person from {floor} (eval/measure/important.toml): the officer may advise on it, never settle it"
            ));
        }
        if let Some(c) = self.handle.turn_down.codes.iter().find(|c| risk_codes.contains(c)) {
            return Err(format!(
                "officer.handle.turn_down.codes: {c} is a marginal-band code of the risk matrix: an order held there is the policy's default answer or a person's stop, never the officer's to turn down"
            ));
        }
        Ok(())
    }

    /// The bounds a policy file must meet ([`crate::Policy::validate`]).
    pub fn validate(&self) -> Result<(), String> {
        if self.agent.trim().is_empty() {
            return Err("officer.agent must name an agent".into());
        }
        if self.absent_after_s == 0 {
            return Err("officer.absent_after_s must be > 0".into());
        }
        if self.answer_within_s == Some(0) {
            return Err("officer.answer_within_s must be > 0".into());
        }
        if self.deadline_s.held == 0 || self.deadline_s.alert == 0 {
            return Err("officer.deadline_s.held and .alert must be > 0".into());
        }
        if let Some(k) = self.handle.turn_down.kinds.iter().find(|k| SAFETY_KINDS.contains(&k.as_str())) {
            return Err(format!("officer.handle.turn_down.kinds: {k} is a safety order, which the officer may never turn down"));
        }
        if let Some(s) = self.bypass.severity.iter().find(|s| !matches!(s.as_str(), "high" | "medium" | "info")) {
            return Err(format!("officer.bypass.severity: {s} is not high, medium or info"));
        }
        if let Some(w) = &self.watches {
            if w.agent_prefix.trim().is_empty() || w.agent_prefix == self.agent {
                return Err("officer.watches.agent_prefix must be set and differ from officer.agent (a watch's officer is <prefix><watch id>)".into());
            }
            if w.area_min_hubs == 1 {
                return Err("officer.watches.area_min_hubs must be 0 (no area patterns) or at least 2".into());
            }
        }
        Ok(())
    }
}

/// What kind of Inbox item it is.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ItemClass {
    /// An order waiting for a person (`pending_approval`).
    Held,
    /// An alert (derived from the state; an issue automation raised is one).
    Alert,
}

/// What [`route`] reads of an item, logged by value in `triage.routed`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct TriageInput {
    pub class: ItemClass,
    /// The order's task kind, or the alert's kind.
    pub kind: String,
    /// An alert's severity.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub severity: Option<String>,
    /// An order's source: `human`, `agent` or `handover`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source: Option<String>,
    /// An order's proposing agent, when an agent proposed it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub agent: Option<String>,
    /// The codes of an order's holding checks.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub codes: Vec<String>,
    /// When an order's approval expires.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub expires_t: Option<Time>,
    /// Rules 37: the watch its vehicle's hub belongs to (`[officer.watches]`; absent: none, or a
    /// policy with one officer).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub watch: Option<String>,
}

/// Where an item goes: to the officer, with the time it reaches the person if the officer has not
/// triaged it, or straight to the person, with why.
#[derive(Clone, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(tag = "route", rename_all = "snake_case")]
pub enum Route {
    Officer {
        deadline_t: Time,
        /// Rules 37: the officer it goes to (absent: the policy's one officer).
        #[serde(default, skip_serializing_if = "Option::is_none")]
        to: Option<String>,
    },
    /// Rules 28: `advise`: the officer could only pass it on, so it is the person's at once and
    /// the officer's verdict on it (an escalation) is advice shown when it comes.
    Person {
        why: String,
        #[serde(default, skip_serializing_if = "is_false")]
        advise: bool,
        /// Rules 37: the officer whose advice it takes (absent: the policy's one officer).
        #[serde(default, skip_serializing_if = "Option::is_none")]
        to: Option<String>,
    },
}

impl Route {
    /// The officer the item is with or takes advice from, `lead` where the route names none.
    pub fn officer<'a>(&'a self, lead: &'a str) -> &'a str {
        match self {
            Route::Officer { to, .. } | Route::Person { to, .. } => to.as_deref().unwrap_or(lead),
        }
    }
}

fn is_false(b: &bool) -> bool {
    !*b
}

/// Rules 28: whether the officer could settle an item itself (mark an alert handled, or have the
/// dispatcher withdraw an order it may turn down), rather than only pass it on.
pub fn can_settle(p: &OfficerPolicy, item: &TriageInput, rules: &crate::rules::RulesConfig) -> bool {
    match item.class {
        // rules 31: never a decision for the person, whatever the policy lists
        ItemClass::Alert => p.handle.alerts.contains(&item.kind) && !(rules.officer_keeps_decisions() && is_person_decision(&item.kind, item.severity.as_deref())),
        ItemClass::Held => {
            let t = &p.handle.turn_down;
            item.agent.as_deref() == Some(DISPATCHER) && t.kinds.contains(&item.kind) && !SAFETY_KINDS.contains(&item.kind.as_str()) && t.allows_codes(&item.codes, rules)
        }
    }
}

/// [`route`] under the run's rules: from rules 28 ([`crate::rules::OFFICER_ADVISES_SINCE`]) an
/// item the officer could only pass on goes to the person at once, its advice after.
pub fn route_under(p: &OfficerPolicy, item: &TriageInput, now: Time, rules: &crate::rules::RulesConfig) -> Route {
    let r = route(p, item, now);
    if rules.officer_advises() && matches!(r, Route::Officer { .. }) && !can_settle(p, item, rules) {
        let what = match item.class {
            ItemClass::Alert => format!("the officer may not settle a {} alert", item.kind),
            ItemClass::Held => format!("the officer may not turn this {} order down", item.kind),
        };
        return Route::Person { why: format!("{what}: the person's at once, its advice after"), advise: true, to: None };
    }
    r
}

/// Rules 37 ([`crate::rules::OFFICER_WATCHES_SINCE`]): [`route_under`] among several officers.
/// `on` is the officers on watch now. An item goes to its watch's officer, else to the area
/// officer; with neither on watch it is not triaged at all (`None`: the person's, as with no
/// officer). Under older rules, or a policy with one officer, `on` holds that officer or nothing.
pub fn route_among(p: &OfficerPolicy, item: &TriageInput, now: Time, rules: &crate::rules::RulesConfig, on: &std::collections::BTreeSet<String>) -> Option<Route> {
    if !(rules.officer_watches() && p.watches.is_some()) {
        return on.contains(&p.agent).then(|| route_under(p, item, now, rules));
    }
    let officer = p.officer_for(item.watch.as_deref(), on)?;
    Some(match route_under(p, item, now, rules) {
        Route::Officer { deadline_t, .. } => Route::Officer { deadline_t, to: Some(officer) },
        Route::Person { why, advise: true, .. } => Route::Person { why, advise: true, to: Some(officer) },
        r => r,
    })
}

/// Where an item that appeared at `now` goes (docs/design/watch-officer.md sections 2 and 5).
pub fn route(p: &OfficerPolicy, item: &TriageInput, now: Time) -> Route {
    let person = |why: String| Route::Person { why, advise: false, to: None };
    match item.class {
        ItemClass::Held => {
            if p.bypass.kinds.contains(&item.kind) {
                return person(format!("a {} goes straight to the person", item.kind));
            }
            // an operator's own order, or one a fleet file handed over, is the person's already
            if item.source.as_deref() != Some("agent") {
                return person("an operator's own order".into());
            }
            let mut deadline = now.plus_ms(i64::from(p.deadline_s.held) * 1000);
            if let Some(exp) = item.expires_t {
                let latest = exp.plus_ms(-i64::from(p.deadline_s.before_expiry_s) * 1000);
                if latest.0 <= now.0 {
                    return person("its approval expires too soon to wait for the officer".into());
                }
                if latest.0 < deadline.0 {
                    deadline = latest;
                }
            }
            Route::Officer { deadline_t: deadline, to: None }
        }
        ItemClass::Alert => {
            if p.bypass.alerts.contains(&item.kind) {
                return person(format!("a {} alert goes straight to the person", item.kind));
            }
            if let Some(s) = &item.severity
                && p.bypass.severity.iter().any(|b| b == s)
            {
                return person(format!("a {s}-severity alert goes straight to the person"));
            }
            Route::Officer { deadline_t: now.plus_ms(i64::from(p.deadline_s.alert) * 1000), to: None }
        }
    }
}

/// The officer's verdict on an item it holds (`triage.verdict`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Verdict {
    /// Settled without the person, within `[officer.handle]`: an alert it dealt with (by the
    /// orders it proposed, or no action, with why).
    Handled,
    /// Passed on to the person, with its recommendation.
    Escalated,
    /// A dispatcher's held order it had the dispatcher withdraw (within
    /// `[officer.handle.turn_down]`).
    TurnedDown,
}

/// Why an item the officer held reached the person without its verdict (`triage.released`).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Release {
    /// Its deadline passed.
    Deadline,
    /// The officer went off watch (no MCP call for `absent_after_s`).
    OfficerAbsent,
}

#[cfg(test)]
mod tests {
    use super::*;

    fn policy() -> OfficerPolicy {
        toml::from_str(
            r#"
            [bypass]
            kinds = ["land_now", "abort"]
            alerts = ["traffic_noncooperative_near"]
            severity = []
            [handle]
            alerts = ["drop_not_clear"]
            turn_down = { kinds = ["deliver"], codes = ["ENERGY_MARGIN_THIN"] }
            "#,
        )
        .expect("policy")
    }

    fn held(kind: &str, source: &str, expires_s: Option<i64>) -> TriageInput {
        TriageInput {
            class: ItemClass::Held,
            kind: kind.into(),
            severity: None,
            source: Some(source.into()),
            agent: (source == "agent").then(|| "dispatcher".into()),
            codes: vec!["ENERGY_MARGIN_THIN".into()],
            expires_t: expires_s.map(Time::from_secs),
            watch: None,
        }
    }

    fn alert(kind: &str, severity: &str) -> TriageInput {
        TriageInput { class: ItemClass::Alert, kind: kind.into(), severity: Some(severity.into()), source: None, agent: None, codes: vec![], expires_t: None, watch: None }
    }

    /// Rules 28 (OFFICER_ADVISES_SINCE): what the officer could only pass on is the person's at
    /// once, its advice after; what it can settle waits for it as before; rules 27 sent both to it.
    #[test]
    fn what_the_officer_cannot_settle_goes_to_the_person_at_once_from_rules_28() {
        let p = policy();
        let now = Time::from_secs(1000);
        let r28 = crate::rules::RulesConfig { rules_version: crate::rules::OFFICER_ADVISES_SINCE, ..Default::default() };
        let r27 = crate::rules::RulesConfig { rules_version: crate::rules::OFFICER_ADVISES_SINCE - 1, ..Default::default() };
        let failed = alert("return_failed", "high");
        assert!(matches!(route_under(&p, &failed, now, &r28), Route::Person { advise: true, .. }));
        assert!(matches!(route_under(&p, &failed, now, &r27), Route::Officer { .. }));
        assert!(matches!(route_under(&p, &alert("drop_not_clear", "medium"), now, &r28), Route::Officer { .. }), "a notice it settles");
        assert!(matches!(route_under(&p, &held("deliver", "agent", Some(1300)), now, &r28), Route::Officer { .. }), "an order it may turn down");
        let other = TriageInput { codes: vec!["WX_GUST_LIMIT_MARGINAL".into()], ..held("deliver", "agent", Some(1300)) };
        assert!(matches!(route_under(&p, &other, now, &r28), Route::Person { advise: true, .. }), "one it may not turn down");
        let logged = serde_json::to_value(route_under(&p, &failed, now, &r28)).expect("json");
        assert_eq!(logged["advise"], true);
        assert!(serde_json::to_value(route(&p, &failed, now)).expect("json").get("advise").is_none(), "older logs unchanged");
    }

    /// Rules 31 (OFFICER_KEEPS_DECISIONS_SINCE): a policy that lets the officer settle a decision
    /// for the person fails; one of a kind settled below its severity is the person's at it.
    #[test]
    fn the_officer_never_settles_a_decision_for_the_person_from_rules_31() {
        let mut p = policy();
        p.validate().expect("the drafts' own");
        p.keeps_decisions(&[]).expect("no decision listed");
        p.handle.alerts.extend(["vehicle_down".to_string(), "parcel_at_risk".to_string()]);
        assert!(p.keeps_decisions(&[]).expect_err("vehicle_down").contains("decision for the person"));
        p.handle.alerts.retain(|k| k != "vehicle_down");
        p.keeps_decisions(&[]).expect("a parcel at risk is a notice below high");
        let marginal = vec!["WX_GUST_LIMIT_MARGINAL".to_string()];
        let mut q = p.clone();
        q.handle.turn_down.codes.push("WX_GUST_LIMIT_MARGINAL".into());
        assert!(q.keeps_decisions(&marginal).expect_err("a marginal code").contains("risk matrix"));
        let now = Time::from_secs(1000);
        let r31 = crate::rules::RulesConfig::default();
        let r30 = crate::rules::RulesConfig { rules_version: crate::rules::OFFICER_KEEPS_DECISIONS_SINCE - 1, ..r31.clone() };
        let high = alert("parcel_at_risk", "high");
        assert!(matches!(route_under(&p, &high, now, &r31), Route::Person { advise: true, .. }), "a harm parcel at risk is the person's");
        assert!(matches!(route_under(&p, &high, now, &r30), Route::Officer { .. }), "rules 30 let the officer settle it");
        assert!(matches!(route_under(&p, &alert("parcel_at_risk", "medium"), now, &r31), Route::Officer { .. }), "below high, a notice");
        assert!(is_person_decision("return_failed", Some("medium")) && !is_person_decision("may_be_running", Some("medium")));
    }

    /// The table is eval/measure/important.toml's, which the measures freeze: the decision alerts
    /// and their severities, and the safety orders.
    #[test]
    fn the_person_decisions_are_the_measures_important_calls() {
        let path = concat!(env!("CARGO_MANIFEST_DIR"), "/../../eval/measure/important.toml");
        let text = std::fs::read_to_string(path).expect("important.toml");
        let t: toml::Table = toml::from_str(&text).expect("toml");
        let alerts = t["class"]["decision_alert"]["alerts"].as_table().expect("alerts");
        let mut want: Vec<(String, String)> = alerts.iter().map(|(k, v)| (k.clone(), v.as_str().unwrap_or_default().to_string())).collect();
        let mut have: Vec<(String, String)> = PERSON_DECISIONS.iter().map(|(k, f, _)| (k.to_string(), f.to_string())).collect();
        want.sort();
        have.sort();
        assert_eq!(have, want, "PERSON_DECISIONS against important.toml [class.decision_alert]");
        for k in t["class"]["safety_order"]["kinds"].as_array().expect("kinds") {
            assert!(SAFETY_KINDS.contains(&k.as_str().unwrap_or_default()), "{k} a safety order the officer may turn down");
        }
    }

    #[test]
    fn the_defaults_are_the_drafts() {
        let p = policy();
        assert_eq!(p.agent, "agent-watch");
        assert_eq!((p.deadline_s.held, p.deadline_s.alert, p.deadline_s.before_expiry_s), (30, 60, 15));
        assert_eq!(p.absent_after_s, 20);
        p.validate().expect("valid");
    }

    #[test]
    fn an_agents_held_order_waits_for_the_officer_until_its_deadline() {
        let now = Time::from_secs(1000);
        assert_eq!(route(&policy(), &held("deliver", "agent", Some(1300)), now), Route::Officer { deadline_t: Time::from_secs(1030), to: None });
    }

    #[test]
    fn the_deadline_leaves_the_person_time_before_expiry() {
        let now = Time::from_secs(1000);
        // expires at 1040: the person must have it by 1025
        assert_eq!(route(&policy(), &held("deliver", "agent", Some(1040)), now), Route::Officer { deadline_t: Time::from_secs(1025), to: None });
        // expires at 1010: too soon to wait
        assert!(matches!(route(&policy(), &held("deliver", "agent", Some(1010)), now), Route::Person { .. }));
    }

    #[test]
    fn some_items_never_wait_for_the_officer() {
        let now = Time::from_secs(1000);
        let p = policy();
        assert!(matches!(route(&p, &held("land_now", "agent", Some(1030)), now), Route::Person { .. }));
        assert!(matches!(route(&p, &held("deliver", "human", Some(1300)), now), Route::Person { .. }));
        assert!(matches!(route(&p, &alert("traffic_noncooperative_near", "high"), now), Route::Person { .. }));
        assert_eq!(route(&p, &alert("drop_not_clear", "medium"), now), Route::Officer { deadline_t: Time::from_secs(1060), to: None });
        let mut sev = p.clone();
        sev.bypass.severity = vec!["high".into()];
        assert!(matches!(route(&sev, &alert("traffic_conflict", "high"), now), Route::Person { .. }));
    }

    #[test]
    fn a_safety_order_can_never_be_turned_down() {
        let mut p = policy();
        p.handle.turn_down.kinds.push("return_to_hub".into());
        assert!(p.validate().expect_err("a safety order").contains("safety order"));
    }

    #[test]
    fn our_own_spacing_rides_along_in_a_turn_down_from_rules_23() {
        let t = TurnDown { kinds: vec!["deliver".into()], codes: vec!["GEOFENCE_RESTRICTED".into()] };
        let codes = |c: &[&str]| c.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        let now = crate::rules::RulesConfig::default();
        let before = crate::rules::RulesConfig { rules_version: crate::rules::TURN_DOWN_SPACING_SINCE - 1, ..now.clone() };
        let with_hub = codes(&["GEOFENCE_RESTRICTED", "SEP_HUB_ZONE"]);
        assert!(t.allows_codes(&with_hub, &now) && !t.allows_codes(&with_hub, &before));
        assert!(t.allows_codes(&codes(&["GEOFENCE_RESTRICTED"]), &before), "a listed code alone, as before");
        assert!(!t.allows_codes(&codes(&["SEP_HUB_ZONE"]), &now), "spacing alone is never turned down");
        let r26 = crate::rules::RulesConfig { rules_version: crate::rules::PATTERN_LIMITS_SINCE - 1, ..now.clone() };
        assert!(!t.allows_codes(&codes(&["GEOFENCE_RESTRICTED", "SEP_TRAFFIC_CONFLICT"]), &r26), "under rules 26 other traffic is the person's");
        assert!(!t.allows_codes(&[], &now));
    }

    #[test]
    fn other_traffic_rides_along_in_a_turn_down_from_rules_27() {
        let t = TurnDown { kinds: vec!["deliver".into()], codes: vec!["GEOFENCE_RESTRICTED".into(), "ENERGY_MARGIN_THIN".into()] };
        let codes = |c: &[&str]| c.iter().map(|s| s.to_string()).collect::<Vec<_>>();
        let now = crate::rules::RulesConfig::default();
        let r26 = crate::rules::RulesConfig { rules_version: crate::rules::PATTERN_LIMITS_SINCE - 1, ..now.clone() };
        let with_traffic = codes(&["GEOFENCE_RESTRICTED", "SEP_TRAFFIC_NONCOOP", "SEP_HUB_ZONE"]);
        assert!(t.allows_codes(&with_traffic, &now) && !t.allows_codes(&with_traffic, &r26));
        assert!(t.allows_codes(&codes(&["ENERGY_MARGIN_THIN", "SEP_TRAFFIC_UNKNOWN"]), &now));
        assert!(!t.allows_codes(&codes(&["SEP_TRAFFIC_NONCOOP"]), &now), "traffic alone is automation's, never a turn-down");
        assert!(!t.allows_codes(&codes(&["ENERGY_MARGIN_THIN", "WX_VISIBILITY_MARGINAL"]), &now), "a weather hold beside it is still the person's");
    }

    #[test]
    fn the_logged_input_round_trips() {
        let i = held("deliver", "agent", Some(1300));
        let back: TriageInput = serde_json::from_value(serde_json::to_value(&i).expect("json")).expect("parse");
        assert_eq!(back, i);
        let r = Route::Officer { deadline_t: Time::from_secs(5), to: None };
        assert_eq!(serde_json::to_value(&r).expect("json")["route"], "officer");
        assert!(serde_json::to_value(&r).expect("json").get("to").is_none(), "one officer: a route as older rules logged it");
    }

    #[test]
    fn an_item_goes_to_its_watchs_officer_then_the_area_officer_from_rules_37() {
        use std::collections::BTreeSet;
        let mut p = policy();
        p.watches = Some(Watches::default());
        p.validate().expect("valid");
        let now = Time::from_secs(1000);
        let r37 = crate::rules::RulesConfig { rules_version: crate::rules::OFFICER_WATCHES_SINCE, ..Default::default() };
        let r36 = crate::rules::RulesConfig { rules_version: crate::rules::OFFICER_WATCHES_SINCE - 1, ..Default::default() };
        let on = |a: &[&str]| a.iter().map(|x| x.to_string()).collect::<BTreeSet<String>>();
        let at = |w: &str| TriageInput { watch: Some(w.into()), ..held("deliver", "agent", Some(1300)) };
        let to = |r: Option<Route>| r.map(|r| r.officer("agent-watch").to_string());
        // its watch's officer while that one is on watch
        assert_eq!(to(route_among(&p, &at("marina"), now, &r37, &on(&["agent-watch", "agent-watch-marina"]))).as_deref(), Some("agent-watch-marina"));
        // the area officer covers a watch whose officer is off, and what belongs to no watch
        assert_eq!(to(route_among(&p, &at("marina"), now, &r37, &on(&["agent-watch", "agent-watch-pier"]))).as_deref(), Some("agent-watch"));
        assert_eq!(to(route_among(&p, &held("deliver", "agent", Some(1300)), now, &r37, &on(&["agent-watch", "agent-watch-marina"]))).as_deref(), Some("agent-watch"));
        // with neither on watch nothing is triaged: the item is the person's
        assert_eq!(route_among(&p, &at("marina"), now, &r37, &on(&["agent-watch-pier"])), None);
        // what the officer can only advise on names the adviser; a bypass names none
        let advise = TriageInput { codes: vec!["WX_GUST_LIMIT_MARGINAL".into()], ..at("marina") };
        assert!(matches!(route_among(&p, &advise, now, &r37, &on(&["agent-watch-marina"])), Some(Route::Person { advise: true, to: Some(ref a), .. }) if a == "agent-watch-marina"));
        assert!(matches!(route_among(&p, &TriageInput { watch: Some("marina".into()), ..held("land_now", "agent", Some(1030)) }, now, &r37, &on(&["agent-watch-marina"])), Some(Route::Person { advise: false, to: None, .. })));
        // older rules, or one officer: as before, and only while that officer is on watch
        assert!(matches!(route_among(&p, &at("marina"), now, &r36, &on(&["agent-watch"])), Some(Route::Officer { to: None, .. })));
        assert_eq!(route_among(&p, &at("marina"), now, &r36, &on(&["agent-watch-marina"])), None);
        assert!(p.is_officer("agent-watch") && p.is_officer("agent-watch-marina") && !p.is_officer("agent-watch-") && !p.is_officer("agent-planner"));
        // a prefix that is the officer's own id, or an area of one hub, does not load
        p.watches = Some(Watches { agent_prefix: "agent-watch".into(), ..Watches::default() });
        assert!(p.validate().is_err());
        p.watches = Some(Watches { area_min_hubs: 1, ..Watches::default() });
        assert!(p.validate().is_err());
    }
}
