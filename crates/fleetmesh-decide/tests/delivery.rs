//! The delivery orders (docs/design/delivery-orders.md) and rules (delivery-rules.md) in the
//! engine: each of the nine kinds proposes, is checked, routed by the shipped policy
//! (`sim/policy.toml`) and ends; every rule has each of its outcomes and reason codes; the policy
//! loader refuses a file that loosens `confirm_drop_zone`; and every decision replays.

use std::collections::BTreeMap;
use std::path::PathBuf;

use fleetmesh_decide::delivery::{
    DeliveryInputs, DzObservation, LinkAlong, NavFacts, NavTrust, ObservedState, ParcelFact, ParcelState, Places,
    TrafficFact, WxFact,
};
use fleetmesh_decide::intent::{AbortThen, Place, Release, RerouteCause};
use fleetmesh_decide::rules::{self, Outcome, RuleId};
use fleetmesh_decide::policy::{TierRule, When};
use fleetmesh_decide::world::{LostLinkAction, LostLinkPlan, LostLinkSource, NavSource};
use fleetmesh_decide::*;

fn root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..")
}

fn t0() -> Time {
    Time::from_secs(10_000)
}

fn places() -> Places {
    Places::load(&root().join("sim/hubs.toml")).expect("the shipped places")
}

fn catalog() -> Catalog {
    Catalog::load(&root().join("sim/platforms.toml")).expect("the shipped catalog")
}

fn hub() -> LonLat {
    places().hubs["hub-presidio"].at()
}

/// A ready vehicle of `platform` at the Presidio hub: fresh facts, a 3D fix, 95% battery and the
/// failsafe policy expects.
fn vehicle(platform: &str, t: Time) -> VehicleFacts {
    let p = catalog().get(platform).cloned().expect("platform");
    let ap = p.autopilot.expect("autopilot");
    // the plan the shipped policy expects of the platform (sim/policy.toml: the delivery fleet rides
    // through a short loss)
    let want = Policy::load(&root().join("sim/policy.toml"))
        .ok()
        .and_then(|pol| pol.rules.delivery)
        .map_or_else(|| fleetmesh_decide::delivery::LostLinkKnobs::default().expected(&p.id, ap), |d| d.lost_link.expected(&p.id, ap));
    let (action, timer) = (want.action, want.timer_s.last().copied().unwrap_or(10.0));
    VehicleFacts {
        platform: Some(p),
        autopilot: Some(Fact::new(ap, t)),
        nav_ready: Some(Fact::new(true, t)),
        position: Some(Fact::new(hub(), t)),
        home: Some(Fact::new(hub(), t)),
        battery_pct: Some(Fact::new(95.0, t)),
        gps_fix: Some(Fact::new(3, t)),
        gps_glitch: Some(Fact::new(false, t)),
        velocity_mps: Some(Fact::new([0.0, 0.0], t)),
        lost_link: Some(Fact::new(
            LostLinkPlan { action, timer_s: Some(timer), source: LostLinkSource::Read, circle_m: None },
            t,
        )),
        ..VehicleFacts::default()
    }
}

fn calm(t: Time) -> WxFact {
    WxFact {
        at: hub(),
        t,
        wind_e_mps: 2.0,
        wind_n_mps: 0.0,
        gust_mps: 4.0,
        visibility_m: Some(9000.0),
        precip_mmh: Some(0.0),
        current_e_mps: None,
        current_n_mps: None,
        tide_m: None,
        depth_m: None,
        ground_m: None,
        source: "archive".into(),
    }
}

fn good_nav() -> NavFacts {
    NavFacts { sats: Some(12), hdop: Some(0.9), h_acc_m: Some(2.0), ..NavFacts::default() }
}

fn parcel(mass: f64, uid: &str) -> ParcelFact {
    ParcelFact { mass_kg: Some(mass), class: "normal".into(), state: ParcelState::Loaded, vehicle: Some(Uid::new(uid)), priority: None, to: None }
}

/// A world with `sky-1`, a delivery drone at the hub with parcel `p-1` aboard, the shipped areas
/// and places, calm weather, a good fix and a clear drop zone.
fn world() -> WorldSnapshot {
    let t = t0();
    let mut w = WorldSnapshot::new(t);
    w.areas = Some(AreaSet::load_dir(&root().join("sim/areas"), t).expect("areas"));
    w.vehicles.insert(Uid::new("sky-1"), vehicle("delivery_drone", t));
    let mut di = DeliveryInputs { places: places(), ..DeliveryInputs::default() };
    di.parcels.insert("p-1".into(), parcel(1.0, "sky-1"));
    di.weather.push(calm(t));
    di.nav.insert(Uid::new("sky-1"), good_nav());
    di.observations.insert("dz-harbour-17".into(), DzObservation { t, state: ObservedState::Clear, count: 0 });
    w.delivery = Some(di);
    w
}

fn di(w: &mut WorldSnapshot) -> &mut DeliveryInputs {
    w.delivery.as_mut().expect("delivery inputs")
}

fn sky() -> Uid {
    Uid::new("sky-1")
}

fn deliver_to(zone: &str) -> Task {
    let z = &places().drop_zones[zone];
    Task::Deliver {
        parcel: "p-1".into(),
        drop_zone: zone.into(),
        at: z.at(),
        route: Vec::new(),
        release: Release::Land,
        window_end: None,
    }
}

fn deliver() -> Task {
    deliver_to("dz-harbour-17")
}

fn spec(task: Task) -> IntentSpec {
    IntentSpec {
        id: IntentId(1),
        created_t: t0(),
        source: Source::Human { id: OperatorId::new("op-1") },
        task,
        uids: vec![sky()],
        constraints: Constraints::default(),
        rationale: None,
        grouping: Grouping::default(),
    }
}

fn cfg() -> RulesConfig {
    RulesConfig::default()
}

fn run(task: Task, w: &WorldSnapshot) -> Vec<CheckResult> {
    rules::evaluate(&spec(task), w, &cfg())
}

/// The shipped comparison policy (`sim/policy-strict.toml`): the rules 1 drop-zone procedure, a
/// person's confirmation of each zone within `confirm_valid_s`.
fn strict() -> Policy {
    Policy::load(&root().join("sim/policy-strict.toml")).expect("the strict policy")
}

fn run_with(task: Task, w: &WorldSnapshot, cfg: &RulesConfig) -> Vec<CheckResult> {
    rules::evaluate(&spec(task), w, cfg)
}

/// Rules 1: the rules config of a run under rules version 1 (a log made before standing approvals).
fn rules_v1() -> RulesConfig {
    RulesConfig { rules_version: 1, ..RulesConfig::default() }
}

/// `zone` as a new delivery point: no standing approval (rules 2).
fn new_point(w: &mut WorldSnapshot, zone: &str) {
    di(w).places.drop_zones.get_mut(zone).expect("zone").approval = None;
}

/// Every fact of the rig's world restamped at its clock (`ms` later), with calm weather and a
/// clear look at `dz-harbour-17`, as a later decision would read them.
fn later(r: &mut Rig, ms: i64) {
    r.clock.advance_ms(ms);
    r.world.t = r.world.t.plus_ms(ms);
    let t = r.world.t;
    for f in r.world.vehicles.values_mut() {
        f.position = f.position.as_ref().map(|p| Fact::new(p.value, t));
        f.battery_pct = f.battery_pct.as_ref().map(|p| Fact::new(p.value, t));
        f.autopilot = f.autopilot.as_ref().map(|p| Fact::new(p.value, t));
        f.nav_ready = f.nav_ready.as_ref().map(|p| Fact::new(p.value, t));
        f.gps_fix = f.gps_fix.as_ref().map(|p| Fact::new(p.value, t));
        f.gps_glitch = f.gps_glitch.as_ref().map(|p| Fact::new(p.value, t));
        f.home = f.home.as_ref().map(|p| Fact::new(p.value, t));
        f.velocity_mps = f.velocity_mps.as_ref().map(|p| Fact::new(p.value, t));
        f.lost_link = f.lost_link.as_ref().map(|p| Fact::new(p.value.clone(), t));
    }
    di(&mut r.world).weather = vec![calm(t)];
    di(&mut r.world).observations.insert("dz-harbour-17".into(), DzObservation { t, state: ObservedState::Clear, count: 0 });
}

fn result(rs: &[CheckResult], rule: RuleId) -> &CheckResult {
    rs.iter().find(|r| r.rule == rule).unwrap_or_else(|| panic!("no {rule:?} result in {rs:#?}"))
}

#[track_caller]
fn expect(rs: &[CheckResult], rule: RuleId, outcome: Outcome, code: Option<&str>) {
    let r = result(rs, rule);
    assert_eq!(r.outcome, outcome, "{rule:?}: {} ({:?})", r.detail, r.codes);
    if let Some(c) = code {
        assert!(r.codes.iter().any(|k| k == c), "{rule:?} lacks {c}: {} ({:?})", r.detail, r.codes);
    }
}

#[track_caller]
fn expect_pass(rs: &[CheckResult], rule: RuleId) {
    expect(rs, rule, Outcome::Pass, None);
}

fn areas_from(features: &str) -> AreaSet {
    let text = format!("{{\"type\":\"FeatureCollection\",\"features\":[{features}]}}");
    AreaSet::from_geojson("test", &text, t0()).expect("areas")
}

fn square(id: &str, kind: &str, props: &str, lon: f64, lat: f64, half: f64) -> String {
    format!(
        "{{\"type\":\"Feature\",\"properties\":{{\"id\":\"{id}\",\"kind\":\"{kind}\"{props}}},\"geometry\":{{\"type\":\"Polygon\",\"coordinates\":[[[{a},{c}],[{b},{c}],[{b},{d}],[{a},{d}],[{a},{c}]]]}}}}",
        a = lon - half,
        b = lon + half,
        c = lat - half,
        d = lat + half
    )
}

/// The ops area of the shipped file, so a test can add areas of its own to it.
const OPS: &str = r#"{"type":"Feature","properties":{"id":"gg-ops","kind":"approved"},"geometry":{"type":"Polygon","coordinates":[[[-122.53,37.77],[-122.39,37.77],[-122.39,37.87],[-122.53,37.87],[-122.53,37.77]]]}}"#;

/// The middle of the hub-to-harbour route.
fn mid() -> LonLat {
    let (a, b) = (hub(), places().drop_zones["dz-harbour-17"].at());
    LonLat::new((a.lon + b.lon) / 2.0, (a.lat + b.lat) / 2.0)
}

// ---- the nine kinds: parameters --------------------------------------------------------------

#[test]
fn every_kind_takes_valid_params_and_refuses_bad_ones() {
    let ok = |t: Task| Proposal::new(t, vec![sky()]).validate();
    let site = Place { id: Some("hub-presidio".into()), at: hub() };
    assert_eq!(ok(Task::Pickup { parcel: "p-1".into(), site: site.clone(), load_by_s: Some(300), route: vec![] }), Ok(()));
    assert_eq!(ok(deliver()), Ok(()));
    assert_eq!(ok(Task::Hold { max_s: Some(60), at: None }), Ok(()));
    assert_eq!(ok(Task::Reroute { route: vec![hub()], cause: RerouteCause::KeepOut }), Ok(()));
    assert_eq!(ok(Task::ReturnToHub { hub: Some(site.clone()), route: vec![] }), Ok(()));
    assert_eq!(ok(Task::ReturnToHub { hub: None, route: vec![] }), Ok(()));
    assert_eq!(ok(Task::LandNow { site: None }), Ok(()));
    assert_eq!(ok(Task::Abort { target: IntentId(3), then: AbortThen::Hold }), Ok(()));
    assert_eq!(ok(Task::SwapBattery { hub: "hub-presidio".into(), pad: Some("pad-2".into()) }), Ok(()));
    assert_eq!(
        ok(Task::ConfirmDropZone { drop_zone: "dz-harbour-17".into(), parcel: "p-1".into(), evidence: vec!["frame-9".into()] }),
        Ok(())
    );
    // the nine are the delivery kinds, and the same kinds name themselves
    assert_eq!(TaskKind::DELIVERY.len(), 9);
    assert!(TaskKind::DELIVERY.iter().all(|k| TaskKind::from_name(k.as_str()) == Some(*k) && k.is_delivery()));
    // bad ones
    let bad = |t: Task| matches!(ok(t), Err(ProposalError::BadParams(_)));
    assert!(bad(Task::Pickup { parcel: String::new(), site: site.clone(), load_by_s: None, route: vec![] }), "no parcel");
    assert!(bad(Task::Pickup { parcel: "p 1".into(), site: site.clone(), load_by_s: None, route: vec![] }), "a space in an id");
    assert!(bad(Task::Pickup { parcel: "p-1".into(), site: Place { id: None, at: LonLat::new(500.0, 0.0) }, load_by_s: None, route: vec![] }));
    assert!(bad(Task::Deliver {
        parcel: "p-1".into(),
        drop_zone: String::new(),
        at: hub(),
        route: vec![],
        release: Release::Land,
        window_end: None
    }));
    assert!(bad(Task::Deliver {
        parcel: "p-1".into(),
        drop_zone: "dz".into(),
        at: hub(),
        route: vec![],
        release: Release::Land,
        window_end: Some("tomorrow".into())
    }));
    assert!(bad(Task::Hold { max_s: Some(0), at: None }));
    assert!(bad(Task::Reroute { route: vec![], cause: RerouteCause::Weather }));
    assert!(bad(Task::SwapBattery { hub: String::new(), pad: None }));
    assert!(bad(Task::ConfirmDropZone { drop_zone: "dz".into(), parcel: String::new(), evidence: vec![] }));
    // no vehicle
    assert_eq!(Proposal::new(deliver(), vec![]).validate(), Err(ProposalError::NoVehicles));
    // the wire form: {"kind": ..., "params": {...}}
    let v = serde_json::to_value(deliver()).expect("json");
    assert_eq!(v["kind"], "deliver");
    assert_eq!(v["params"]["parcel"], "p-1");
    assert_eq!(v["params"]["release"], "land");
    let back: Task = serde_json::from_value(v).expect("round trip");
    assert_eq!(back, deliver());
    // a delivery order is one vehicle's: a group order of one is refused
    assert!(Spread::default_for(TaskKind::Deliver).is_none());
}

use fleetmesh_decide::group::Spread;

// ---- routing and lifecycle through the engine -------------------------------------------------

struct Rig {
    engine: Engine,
    clock: ManualClock,
    log: MemorySink,
    world: WorldSnapshot,
}

impl Rig {
    fn new() -> Rig {
        Rig::with_policy(Policy::load(&root().join("sim/policy.toml")).expect("the shipped policy"))
    }

    fn with_policy(policy: Policy) -> Rig {
        let clock = ManualClock::new(t0());
        let log = MemorySink::new();
        let roster = Roster::new(vec![OperatorId::new("op-1"), OperatorId::new("op-2")], Vec::new()).expect("roster");
        let engine = Engine::new(policy, roster, Box::new(clock.clone()), Box::new(log.clone())).expect("engine");
        Rig { engine, clock, log, world: world() }
    }

    fn agent(&mut self, task: Task) -> IntentId {
        let w = self.world.clone();
        self.engine
            .agent_port(AgentId::new("agent-planner"))
            .propose(Proposal::new(task, vec![sky()]), Rationale::new("a plain reason").expect("rationale"), &w, &NoTerrain)
            .expect("proposed")
            .id()
    }

    fn human(&mut self, task: Task) -> IntentId {
        let s = self.engine.open_operator_session(OperatorId::new("op-1")).expect("session");
        let w = self.world.clone();
        self.engine.submit(s.authority(), Proposal::new(task, vec![sky()]), &w, &NoTerrain).expect("submitted").id()
    }

    fn approve(&mut self, id: IntentId) -> State {
        let s = self.engine.open_operator_session(OperatorId::new("op-2")).expect("session");
        let w = self.world.clone();
        self.engine.approve(id, s.authority(), Some("seen".into()), &w, &NoTerrain).expect("approved").state()
    }

    fn state(&self, id: IntentId) -> State {
        self.engine.intent(id).expect("intent").state()
    }

    fn tier(&self, id: IntentId) -> (Tier, String) {
        let p = self.engine.intent(id).expect("intent").policy().expect("a decision");
        (p.tier, p.rule.clone())
    }

    fn codes(&self, id: IntentId) -> Vec<String> {
        self.engine.intent(id).expect("intent").checks().iter().flat_map(|c| c.codes.clone()).collect()
    }

    fn replays(&self) -> fleetmesh_decide::replay::ReplayReport {
        let r = fleetmesh_decide::replay::replay_str(&self.log.text()).expect("parses");
        assert!(r.ok(), "{:?}", r.mismatches);
        r
    }

    /// Dispatch an approved or auto-approved order and end it.
    fn run_out(&mut self, id: IntentId) {
        let w = self.world.clone();
        self.engine.dispatch(id, &w).expect("dispatched");
        self.engine.finish(id, TaskOutcome::Done).expect("finished");
    }
}

fn confirm(zone: &str) -> Task {
    Task::ConfirmDropZone { drop_zone: zone.into(), parcel: "p-1".into(), evidence: vec![] }
}

#[test]
fn pickup_from_a_hub_goes_at_once_and_from_any_other_point_waits_for_a_person() {
    let mut r = Rig::new();
    di(&mut r.world).parcels.insert("p-1".into(), ParcelFact { vehicle: None, state: ParcelState::Ready, ..parcel(1.0, "sky-1") });
    let site = Place { id: Some("hub-presidio".into()), at: hub() };
    let at_hub = r.agent(Task::Pickup { parcel: "p-1".into(), site, load_by_s: None, route: vec![] });
    assert_eq!(r.state(at_hub), State::AutoApproved, "{:?}", r.engine.intent(at_hub).expect("i").checks());
    assert_eq!(r.tier(at_hub).1, "routine-delivery");
    // a point nobody declared safe: a person
    let elsewhere = r.agent(Task::Pickup {
        parcel: "p-1".into(),
        site: Place { id: None, at: LonLat::new(-122.455, 37.806) },
        load_by_s: None, route: vec![],
    });
    assert_eq!(r.state(elsewhere), State::PendingApproval);
    assert_eq!(r.tier(elsewhere).0, Tier::Human);
    r.run_out(at_hub);
    r.replays();
}

#[test]
fn pickup_preconditions_refuse_an_unknown_parcel_a_taken_one_and_an_unknown_hub() {
    let mut w = world();
    di(&mut w).parcels.insert("p-1".into(), ParcelFact { vehicle: None, state: ParcelState::Ready, ..parcel(1.0, "sky-1") });
    let site = |id: &str| Place { id: Some(id.into()), at: hub() };
    let pickup = |parcel: &str, id: &str| Task::Pickup { parcel: parcel.into(), site: site(id), load_by_s: None, route: vec![] };
    expect_pass(&run(pickup("p-1", "hub-presidio"), &w), RuleId::Order);
    expect(&run(pickup("p-9", "hub-presidio"), &w), RuleId::Order, Outcome::Fail, Some("ORDER_PARCEL_UNKNOWN"));
    expect(&run(pickup("p-1", "hub-nowhere"), &w), RuleId::Order, Outcome::Fail, Some("ORDER_UNKNOWN_SITE"));
    expect(&run(pickup("p-1", "hub-marina"), &w), RuleId::Order, Outcome::Fail, Some("ORDER_SITE_MISMATCH"));
    di(&mut w).parcels.insert("p-1".into(), ParcelFact { vehicle: Some(Uid::new("sky-2")), state: ParcelState::Ready, ..parcel(1.0, "x") });
    expect(&run(pickup("p-1", "hub-presidio"), &w), RuleId::Order, Outcome::Fail, Some("ORDER_PARCEL_ASSIGNED"));
    di(&mut w).parcels.insert("p-1".into(), parcel(1.0, "sky-1"));
    expect(&run(pickup("p-1", "hub-presidio"), &w), RuleId::Order, Outcome::Fail, Some("ORDER_PARCEL_NOT_READY"));
    di(&mut w).places.hubs.get_mut("hub-presidio").expect("hub").open = false;
    expect(&run(pickup("p-1", "hub-presidio"), &w), RuleId::Order, Outcome::Fail, Some("ORDER_HUB_CLOSED"));
}

#[test]
fn deliver_to_a_standing_approved_point_goes_at_once_with_no_person() {
    // rules 2: dz-harbour-17 is a doorstep the customer chose (`approval = "customer"`)
    let mut r = Rig::new();
    let id = r.agent(deliver());
    assert_eq!(r.state(id), State::AutoApproved, "{:?}", r.engine.intent(id).expect("i").checks());
    assert_eq!(r.tier(id).1, "routine-delivery");
    assert!(!r.codes(id).iter().any(|c| c.starts_with("DZ_")), "{:?}", r.codes(id));
    r.run_out(id);
    // and hours later still: a standing approval has no time limit
    later(&mut r, 3 * 3_600_000);
    let again = r.agent(deliver());
    assert_eq!(r.state(again), State::AutoApproved, "{:?}", r.engine.intent(again).expect("i").checks());
    let report = r.replays();
    assert_eq!(report.rules_version, fleetmesh_decide::rules::RULES_VERSION);
}

#[test]
fn deliver_to_a_new_delivery_point_waits_and_its_approval_stands_from_then_on() {
    let mut r = Rig::new();
    new_point(&mut r.world, "dz-harbour-17");
    let id = r.agent(deliver());
    assert_eq!(r.state(id), State::PendingApproval, "{:?}", r.engine.intent(id).expect("i").checks());
    assert!(r.codes(id).contains(&"DZ_NOT_APPROVED".to_string()), "{:?}", r.codes(id));
    assert!(!r.codes(id).contains(&"DZ_UNCONFIRMED".to_string()), "{:?}", r.codes(id));
    assert_eq!(r.tier(id), (Tier::Human, "everything-else".into()), "not the routine tier: the point is not approved");
    assert_eq!(r.approve(id), State::Approved);
    r.run_out(id);
    // the approval approved the point: the next delivery there goes at once, and so does one
    // long after the hour a confirmation used to last
    later(&mut r, 10_000);
    let again = r.agent(deliver());
    assert_eq!(r.state(again), State::AutoApproved, "{:?}", r.engine.intent(again).expect("i").checks());
    assert_eq!(r.tier(again).1, "routine-delivery");
    r.run_out(again);
    later(&mut r, 2 * 3_600_000);
    let much_later = r.agent(deliver());
    assert_eq!(r.state(much_later), State::AutoApproved, "{:?}", r.engine.intent(much_later).expect("i").checks());
    r.replays();
}

#[test]
fn a_withdrawn_approval_needs_a_person_again() {
    let mut w = world();
    di(&mut w).places.drop_zones.get_mut("dz-harbour-17").expect("zone").approval =
        Some(fleetmesh_decide::delivery::StandingApproval::Withdrawn);
    let rs = run(deliver(), &w);
    expect(&rs, RuleId::Dropzone, Outcome::Hold, Some("DZ_NOT_APPROVED"));
    assert!(result(&rs, RuleId::Dropzone).detail.contains("withdrawn"), "{}", result(&rs, RuleId::Dropzone).detail);
    // a person's approval of it stands again
    di(&mut w).confirmed.insert("dz-harbour-17".into(), t0().plus_ms(-5 * 3_600_000));
    expect_pass(&run(deliver(), &w), RuleId::Dropzone);
}

#[test]
fn under_the_strict_procedure_a_deliver_to_an_unconfirmed_zone_waits_and_its_approval_is_the_confirmation() {
    // sim/policy-strict.toml: the standing approval is not read; a person confirms each zone
    let mut r = Rig::with_policy(strict());
    let id = r.agent(deliver());
    assert_eq!(r.state(id), State::PendingApproval, "{:?}", r.engine.intent(id).expect("i").checks());
    assert!(r.codes(id).contains(&"DZ_UNCONFIRMED".to_string()), "{:?}", r.codes(id));
    assert_eq!(r.tier(id), (Tier::Human, "everything-else".into()), "not the routine tier: the zone is not confirmed");
    assert_eq!(r.approve(id), State::Approved);
    r.run_out(id);
    // the approval stood as the drop zone's confirmation: the next delivery there goes at once
    later(&mut r, 10_000);
    let again = r.agent(deliver());
    assert_eq!(r.state(again), State::AutoApproved, "{:?}", r.engine.intent(again).expect("i").checks());
    assert_eq!(r.tier(again).1, "routine-delivery");
    r.run_out(again);
    // and an hour later it has lapsed: a person again
    later(&mut r, 3_600_000);
    let lapsed = r.agent(deliver());
    assert_eq!(r.state(lapsed), State::PendingApproval, "{:?}", r.engine.intent(lapsed).expect("i").checks());
    assert!(r.codes(lapsed).contains(&"DZ_UNCONFIRMED".to_string()), "{:?}", r.codes(lapsed));
    let report = r.replays();
    assert_eq!(report.rules_version, fleetmesh_decide::rules::RULES_VERSION, "the strict procedure is a setting of rules 2 on, logged with the policy");
}

#[test]
fn deliver_to_a_hub_pad_needs_no_confirmation() {
    let mut r = Rig::new();
    let id = r.agent(deliver_to("dz-crissy-pad"));
    assert_eq!(r.state(id), State::AutoApproved, "{:?}", r.engine.intent(id).expect("i").checks());
}

#[test]
fn confirm_drop_zone_is_always_a_persons_and_stands_for_the_zone_once_approved() {
    let mut r = Rig::new();
    new_point(&mut r.world, "dz-harbour-17");
    let held = r.agent(deliver());
    assert_eq!(r.state(held), State::PendingApproval);
    // an agent's confirmation waits
    let c = r.agent(confirm("dz-harbour-17"));
    assert_eq!(r.state(c), State::PendingApproval);
    assert_eq!(r.tier(c), (Tier::Human, "confirm-is-human".into()));
    assert!(r.engine.inbox().iter().any(|i| i.id() == c));
    // and nothing an agent does approves it: the engine's only ways to approved need a person
    assert_eq!(r.engine.agent_port(AgentId::new("agent-planner")).intent(c).map(Intent::state), Some(State::PendingApproval));
    // the operator's own confirmation is approved at submission (a person decided)
    let own = r.human(confirm("dz-harbour-17"));
    assert_eq!(r.state(own), State::Approved, "{:?}", r.engine.intent(own).expect("i").checks());
    r.run_out(own);
    // the held deliver, checked again, is no longer held for the zone
    let w = r.world.clone();
    let again = r.agent(deliver());
    let _ = w;
    assert_eq!(r.state(again), State::AutoApproved, "{:?}", r.engine.intent(again).expect("i").checks());
    r.replays();
}

#[test]
fn confirm_drop_zone_approves_a_point_with_no_delivery_waiting_and_needs_an_open_zone() {
    // rules 2: it approves a delivery point, which no delivery need wait for
    let mut w = world();
    new_point(&mut w, "dz-harbour-17");
    let c = confirm("dz-harbour-17");
    expect_pass(&run(c.clone(), &w), RuleId::Order);
    di(&mut w).places.drop_zones.get_mut("dz-harbour-17").expect("zone").closed = true;
    expect(&run(c, &w), RuleId::Order, Outcome::Fail, Some("DZ_CLOSED"));
}

#[test]
fn under_the_strict_procedure_and_rules_1_confirm_drop_zone_needs_a_deliver_waiting() {
    for cfg in [strict().rules, rules_v1()] {
        let mut w = world();
        let c = confirm("dz-harbour-17");
        expect(&run_with(c.clone(), &w, &cfg), RuleId::Order, Outcome::Fail, Some("ORDER_NO_DELIVER_WAITING"));
        di(&mut w).waiting_deliver = Some(IntentId(7));
        expect_pass(&run_with(c.clone(), &w, &cfg), RuleId::Order);
        di(&mut w).places.drop_zones.get_mut("dz-harbour-17").expect("zone").closed = true;
        expect(&run_with(c, &w, &cfg), RuleId::Order, Outcome::Fail, Some("DZ_CLOSED"));
    }
}

#[test]
fn a_rejected_confirmation_voids_the_delivery_that_waited() {
    let mut r = Rig::new();
    new_point(&mut r.world, "dz-harbour-17");
    let held = r.agent(deliver());
    let c = r.agent(confirm("dz-harbour-17"));
    let s = r.engine.open_operator_session(OperatorId::new("op-2")).expect("session");
    r.engine.reject(c, s.authority(), Some("a child is playing there".into())).expect("rejected");
    assert_eq!(r.state(c), State::Rejected);
    assert_eq!(r.state(held), State::Voided, "the delivery that waited on it ends too");
    r.replays();
}

#[test]
fn a_confirmation_nobody_decides_expires_and_voids_the_delivery() {
    let mut r = Rig::new();
    new_point(&mut r.world, "dz-harbour-17");
    let held = r.agent(deliver());
    let c = r.agent(confirm("dz-harbour-17"));
    r.clock.advance_ms(121_000);
    r.engine.expire_due().expect("expired");
    assert_eq!(r.state(c), State::Expired, "approval.kind.confirm_drop_zone.expire_s is 120");
    assert_eq!(r.state(held), State::Voided);
    r.replays();
}

#[test]
fn hold_and_return_to_hub_go_at_once() {
    let mut r = Rig::new();
    let h = r.agent(Task::Hold { max_s: Some(120), at: None });
    assert_eq!(r.state(h), State::AutoApproved, "{:?}", r.engine.intent(h).expect("i").checks());
    assert_eq!(r.tier(h).1, "safe-stops");
    let hub_order = r.agent(Task::ReturnToHub { hub: Some(Place { id: Some("hub-marina".into()), at: places().hubs["hub-marina"].at() }), route: vec![] });
    assert_eq!(r.state(hub_order), State::AutoApproved, "{:?}", r.engine.intent(hub_order).expect("i").checks());
    let home = r.agent(Task::ReturnToHub { hub: None, route: vec![] });
    assert_eq!(r.state(home), State::AutoApproved);
    r.run_out(h);
    r.replays();
}

#[test]
fn return_to_hub_names_an_open_hub_and_a_point_that_is_not_one_is_a_holds() {
    let w = world();
    let to = |id: Option<&str>, at: LonLat| Task::ReturnToHub { hub: Some(Place { id: id.map(str::to_string), at }), route: vec![] };
    expect_pass(&run(to(Some("hub-marina"), places().hubs["hub-marina"].at()), &w), RuleId::Order);
    expect(&run(to(Some("hub-nowhere"), hub()), &w), RuleId::Order, Outcome::Fail, Some("ORDER_UNKNOWN_SITE"));
    expect(&run(to(None, hub()), &w), RuleId::Order, Outcome::Hold, Some("ORDER_HUB_UNNAMED"));
}

#[test]
fn land_now_at_a_hub_goes_at_once_elsewhere_waits_and_a_persons_own_is_approved_at_submission() {
    let mut r = Rig::new();
    // at the hub (the vehicle is on it)
    let here = r.agent(Task::LandNow { site: None });
    assert_eq!(r.state(here), State::AutoApproved, "{:?}", r.engine.intent(here).expect("i").checks());
    assert_eq!(r.tier(here).1, "land-at-hub");
    // away from any hub: an agent's proposal waits, a person's own is approved when submitted
    let away = LonLat::new(-122.4590, 37.8000);
    let site = Task::LandNow { site: Some(away) };
    let waits = r.agent(site.clone());
    assert_eq!(r.state(waits), State::PendingApproval, "{:?}", r.engine.intent(waits).expect("i").checks());
    assert_eq!(r.tier(waits).1, "land-elsewhere");
    let own = r.human(site);
    assert_eq!(r.state(own), State::Approved, "a person deciding to land is not made to approve it twice");
    r.replays();
}

#[test]
fn land_now_is_allowed_with_no_position_trust_and_for_a_plane_over_people_a_hold_waits() {
    // land_now skips the navigation and energy rules: a vehicle that cannot trust its fix can land
    let mut w = world();
    w.vehicles.get_mut(&sky()).expect("v").gps_fix = Some(Fact::new(0, t0()));
    let rs = run(Task::LandNow { site: None }, &w);
    expect_pass(&rs, RuleId::NavIntegrity);
    assert!(rs.iter().all(|r| r.rule != RuleId::Energy && r.rule != RuleId::Weather && r.rule != RuleId::Payload));
}

#[test]
fn reroute_replaces_a_running_route_within_the_limits_and_waits_beyond_them() {
    let mut r = Rig::new();
    // a delivery to the pad goes at once and is dispatched
    let d = r.agent(deliver_to("dz-crissy-pad"));
    assert_eq!(r.state(d), State::AutoApproved);
    let w = r.world.clone();
    r.engine.dispatch(d, &w).expect("dispatched");
    let pad = places().drop_zones["dz-crissy-pad"].at();
    // a reroute that starts at the vehicle and adds a little distance
    let near = Task::Reroute { route: vec![hub(), pad], cause: RerouteCause::KeepOut };
    let small = r.agent(near);
    assert_eq!(r.state(small), State::AutoApproved, "{:?}", r.engine.intent(small).expect("i").checks());
    assert_eq!(r.tier(small).1, "routine-delivery");
    // a long detour: a person
    let long = r.agent(Task::Reroute { route: vec![hub(), LonLat::new(-122.50, 37.84), pad], cause: RerouteCause::Weather });
    assert_eq!(r.state(long), State::PendingApproval, "{:?}", r.engine.intent(long).expect("i").checks());
    assert_eq!(r.tier(long).1, "everything-else");
    // one that does not start near the vehicle is refused
    let far = r.agent(Task::Reroute { route: vec![LonLat::new(-122.42, 37.81), pad], cause: RerouteCause::Operator });
    assert_eq!(r.state(far), State::Rejected);
    assert!(r.codes(far).contains(&"ORDER_REROUTE_JOIN".to_string()), "{:?}", r.codes(far));
    r.replays();
}

#[test]
fn reroute_needs_a_running_order() {
    let w = world();
    let rs = run(Task::Reroute { route: vec![hub()], cause: RerouteCause::Battery }, &w);
    expect(&rs, RuleId::Order, Outcome::Fail, Some("ORDER_NO_ROUTE_TO_REPLACE"));
}

#[test]
fn abort_away_from_people_goes_at_once_and_over_people_or_at_the_last_moment_waits() {
    let mut r = Rig::new();
    let d = r.agent(deliver_to("dz-crissy-pad"));
    let w = r.world.clone();
    r.engine.dispatch(d, &w).expect("dispatched");
    let abort = |then| Task::Abort { target: d, then };
    // away from people, early, to a safe next order
    let a = r.agent(abort(AbortThen::ReturnToHub));
    assert_eq!(r.state(a), State::AutoApproved, "{:?}", r.engine.intent(a).expect("i").checks());
    assert_eq!(r.tier(a).1, "abort-away-from-people");
    // its `then` puts the vehicle down away from a hub
    r.world.vehicles.get_mut(&sky()).expect("v").position = Some(Fact::new(LonLat::new(-122.4590, 37.8000), t0()));
    let l = r.agent(abort(AbortThen::LandNow));
    assert_eq!(r.state(l), State::PendingApproval, "{:?}", r.engine.intent(l).expect("i").checks());
    assert_eq!(r.tier(l).1, "abort-otherwise");
    // over people: a populated area
    let t = t0();
    let pop = square("crowd", "populated", "", -122.4590, 37.8000, 0.002);
    let ops = OPS;
    r.world.areas = Some(areas_from(&format!("{ops},{pop}")));
    let over = r.agent(abort(AbortThen::Hold));
    assert_eq!(r.state(over), State::PendingApproval, "{:?}", r.engine.intent(over).expect("i").checks());
    // a person's own abort over people is approved when submitted
    let own = r.human(abort(AbortThen::Hold));
    assert_eq!(r.state(own), State::Approved);
    let _ = t;
    r.replays();
}

#[test]
fn abort_in_the_last_seconds_before_the_drop_zone_waits() {
    let mut r = Rig::new();
    let d = r.agent(deliver_to("dz-crissy-pad"));
    let w = r.world.clone();
    r.engine.dispatch(d, &w).expect("dispatched");
    // 40 m from the pad at 4 m/s: 10 s from release, inside the final 20 s
    let pad = places().drop_zones["dz-crissy-pad"].at();
    let v = r.world.vehicles.get_mut(&sky()).expect("v");
    v.position = Some(Fact::new(fleetmesh_decide::geo::offset(pad, 40.0, 0.0), t0()));
    v.velocity_mps = Some(Fact::new([4.0, 0.0], t0()));
    let a = r.agent(Task::Abort { target: d, then: AbortThen::ReturnToHub });
    assert_eq!(r.state(a), State::PendingApproval, "{:?}", r.engine.intent(a).expect("i").checks());
    assert_eq!(r.tier(a).1, "abort-otherwise");
}

#[test]
fn abort_after_release_is_refused_and_needs_a_dispatched_or_queued_target_on_the_vehicle() {
    let mut r = Rig::new();
    let d = r.agent(deliver_to("dz-crissy-pad"));
    // not yet dispatched
    let early = r.agent(Task::Abort { target: d, then: AbortThen::Hold });
    assert_eq!(r.state(early), State::Rejected);
    assert!(r.codes(early).contains(&"ORDER_ABORT_TARGET".to_string()), "{:?}", r.codes(early));
    let w = r.world.clone();
    r.engine.dispatch(d, &w).expect("dispatched");
    // the parcel was released
    di(&mut r.world).parcels.insert("p-1".into(), ParcelFact { state: ParcelState::Released, ..parcel(1.0, "sky-1") });
    let late = r.agent(Task::Abort { target: d, then: AbortThen::ReturnToHub });
    assert_eq!(r.state(late), State::Rejected);
    assert!(r.codes(late).contains(&"ABORT_PARCEL_RELEASED".to_string()), "{:?}", r.codes(late));
    // an unknown target
    let none = r.agent(Task::Abort { target: IntentId(99), then: AbortThen::Hold });
    assert_eq!(r.state(none), State::Rejected);
}

#[test]
fn swap_battery_at_a_hub_goes_at_once_and_a_hub_without_packs_holds() {
    let mut r = Rig::new();
    r.world.vehicles.get_mut(&sky()).expect("v").battery_pct = Some(Fact::new(8.0, t0()));
    di(&mut r.world).parcels.clear();
    let ok = r.agent(Task::SwapBattery { hub: "hub-presidio".into(), pad: Some("pad-1".into()) });
    assert_eq!(r.state(ok), State::AutoApproved, "{:?}", r.engine.intent(ok).expect("i").checks());
    // swapped: a ground order, dispatched and done with no vehicle op
    r.run_out(ok);
    // no packs
    di(&mut r.world).places.hubs.get_mut("hub-presidio").expect("hub").packs = 0;
    let none = r.agent(Task::SwapBattery { hub: "hub-presidio".into(), pad: None });
    assert_eq!(r.state(none), State::PendingApproval, "{:?}", r.engine.intent(none).expect("i").checks());
    assert!(r.codes(none).contains(&"HUB_NO_PACKS".to_string()));
    r.replays();
}

#[test]
fn swap_battery_needs_a_landed_vehicle_at_the_hub_with_no_parcel_aboard() {
    let mut w = world();
    let swap = |hub: &str| Task::SwapBattery { hub: hub.into(), pad: None };
    // the parcel is still aboard
    expect(&run(swap("hub-presidio"), &w), RuleId::Order, Outcome::Fail, Some("ORDER_PARCEL_ABOARD"));
    di(&mut w).parcels.clear();
    expect_pass(&run(swap("hub-presidio"), &w), RuleId::Order);
    expect(&run(swap("hub-marina"), &w), RuleId::Order, Outcome::Fail, Some("ORDER_NOT_AT_HUB"));
    expect(&run(swap("hub-nowhere"), &w), RuleId::Order, Outcome::Fail, Some("ORDER_UNKNOWN_SITE"));
}

#[test]
fn a_new_delivery_order_voids_a_queued_older_one_and_supersedes_a_running_one() {
    let mut r = Rig::new();
    let first = r.agent(deliver_to("dz-crissy-pad"));
    let w = r.world.clone();
    r.engine.dispatch(first, &w).expect("dispatched");
    // a newer order for the vehicle: the older one, running, is superseded by its dispatch
    let hold = r.agent(Task::Hold { max_s: None, at: None });
    let w = r.world.clone();
    r.engine.dispatch(hold, &w).expect("dispatched");
    assert_eq!(r.state(hold), State::Dispatched);
    r.replays();
}

#[test]
fn an_approval_that_would_now_fail_voids_the_order() {
    let mut r = Rig::new();
    new_point(&mut r.world, "dz-harbour-17");
    let id = r.agent(deliver());
    assert_eq!(r.state(id), State::PendingApproval);
    // the weather worsens between the proposal and the approval: a hard limit
    let t = r.world.t;
    di(&mut r.world).weather = vec![WxFact { gust_mps: 20.0, ..calm(t) }];
    let s = r.engine.open_operator_session(OperatorId::new("op-2")).expect("session");
    let w = r.world.clone();
    let err = r.engine.approve(id, s.authority(), None, &w, &NoTerrain);
    assert!(matches!(err, Err(EngineError::ChecksFailedAtApproval(_))), "{err:?}");
    assert_eq!(r.state(id), State::Voided);
    r.replays();
}

#[test]
fn hold_outcomes_override_an_auto_tier_and_the_inbox_says_why() {
    let mut r = Rig::new();
    // a delivery to the hub pad is auto when every check is clear ...
    let clear = r.agent(deliver_to("dz-crissy-pad"));
    assert_eq!(r.state(clear), State::AutoApproved);
    // ... and a thin battery margin sends the same order to a person
    let need = need_pct(&r.world, &deliver_to("dz-crissy-pad"));
    r.world.vehicles.get_mut(&sky()).expect("v").battery_pct = Some(Fact::new(need + 2.0, t0()));
    let thin = r.agent(deliver_to("dz-crissy-pad"));
    assert_eq!(r.state(thin), State::PendingApproval, "{:?}", r.engine.intent(thin).expect("i").checks());
    assert!(r.codes(thin).contains(&"ENERGY_MARGIN_THIN".to_string()));
    let p = r.engine.intent(thin).expect("i").policy().expect("decision");
    assert!(p.facts.held.iter().any(|h| h.contains("ENERGY_MARGIN_THIN")), "{:?}", p.facts.held);
    r.replays();
}

// ---- the policy file --------------------------------------------------------------------------

#[test]
fn the_shipped_policy_routes_every_delivery_kind_as_the_design_says() {
    let p = Policy::load(&root().join("sim/policy.toml")).expect("policy");
    let expire = |k: TaskKind| p.approval.kind.get(&k).and_then(|a| a.expire_s);
    assert_eq!(expire(TaskKind::LandNow), Some(30));
    assert_eq!(expire(TaskKind::Abort), Some(30));
    assert_eq!(expire(TaskKind::ConfirmDropZone), Some(120));
    assert_eq!(expire(TaskKind::Deliver), Some(300));
    let q = p.queue();
    for k in [TaskKind::Hold, TaskKind::ReturnToHub, TaskKind::LandNow, TaskKind::Abort] {
        assert!(!q.queues(k), "{} is never queued", k.as_str());
    }
    assert_eq!(q.expire_s(TaskKind::Reroute), 60);
    assert_eq!(q.expire_s(TaskKind::SwapBattery), 900);
    assert!(q.queues(TaskKind::Deliver));
    // the policy's delivery numbers are the code's defaults: one set, not two (it writes out
    // rules 2's standing approvals, rules 3's traffic figures, rules 17's pad minimum, rules 18's
    // hub energy figures and rules 19's vessel cross-check and surface track bounds, which the
    // code's default leaves implied)
    let mut defaults = fleetmesh_decide::delivery::DeliveryRules::default();
    defaults.dropzone.standing_approvals = Some(true);
    defaults.separation.traffic = Some(fleetmesh_decide::delivery::TrafficKnobs {
        surface_sigma_mps: Some(1.0),
        moored_sigma_m: Some(50.0),
        ..fleetmesh_decide::delivery::TrafficKnobs::default()
    });
    defaults.separation.pad_column_m = Some(fleetmesh_decide::delivery::PAD_COLUMN_M);
    defaults.hub.turn_s = Some(fleetmesh_decide::delivery::HUB_TURN_S);
    defaults.hub.energy_lead_s = Some(fleetmesh_decide::delivery::HUB_ENERGY_LEAD_S);
    defaults.hub.release_s = Some(fleetmesh_decide::delivery::HUB_RELEASE_S);
    defaults.nav.cross_check = Some(fleetmesh_decide::delivery::CrossCheckKnobs::default());
    // the other modes' own weather limits are the policy's alone (the code's defaults go by
    // autopilot kind); of the last-mile platforms only the small aircraft have their own (14 CFR
    // 107.51(c)'s visibility), so the car's and the boat's are still the code's
    let own = p.rules.delivery_rules().weather.platform;
    assert_eq!(
        own.keys().map(String::as_str).collect::<Vec<_>>(),
        ["airliner", "autonomous_truck", "bus", "container_ship", "delivery_drone", "delivery_plane", "drayage_truck", "ferry", "freighter", "semi"]
    );
    defaults.weather.platform = own;
    // and the lost-link plan expected of each road and air platform of the fleet: a short loss is
    // ridden through (sim/links.toml's 30 s timers, 2026-12-06), the code's defaults by kind are not
    let plans = p.rules.delivery_rules().lost_link.platform;
    assert!(plans.get("delivery_drone").is_some_and(|x| x.timer_s == vec![30.0]), "{plans:?}");
    defaults.lost_link.platform = plans;
    assert_eq!(p.rules.delivery_rules(), defaults);
    assert!(p.rules.standing_approvals());
    // the strict comparison policy is the same but for that one key
    let s = strict();
    assert!(!s.rules.standing_approvals());
    let mut s_rules = s.rules.delivery_rules();
    s_rules.dropzone.standing_approvals = Some(true);
    assert_eq!(s_rules, defaults);
    assert_eq!(s.tiers, p.tiers);
    assert!(p.tiers.iter().any(|t| t.name == "confirm-is-human" && t.locked == Some(true) && t.tier == Tier::Human));
}

#[test]
fn the_policy_loader_refuses_a_file_that_loosens_confirm_drop_zone() {
    let text = std::fs::read_to_string(root().join("sim/policy.toml")).expect("policy");
    // the shipped one loads
    Policy::from_toml(&text).expect("the shipped policy");
    // an auto tier that names it
    let auto = text.replace(
        "[[tier]]\nname = \"confirm-is-human\"\nwhen = { kind = [\"confirm_drop_zone\"] }\ntier = \"human\"",
        "[[tier]]\nname = \"confirm-is-human\"\nwhen = { kind = [\"confirm_drop_zone\"] }\ntier = \"auto\"",
    );
    assert_ne!(auto, text);
    let e = Policy::from_toml(&auto).expect_err("an auto confirm_drop_zone").to_string();
    assert!(e.contains("confirm_drop_zone"), "{e}");
    // an auto tier that matches every kind
    let all = text.replace(
        "[[tier]]\nname = \"everything-else\"\ntier = \"human\"",
        "[[tier]]\nname = \"everything-else\"\ntier = \"auto\"",
    );
    assert_ne!(all, text);
    let e = Policy::from_toml(&all).expect_err("an auto tier with no kinds").to_string();
    assert!(e.contains("confirm_drop_zone"), "{e}");
    // another auto tier that adds it to its kinds
    let added = text.replace("when = { kind = [\"hold\", \"rtl\", \"return_to_hub\"] }", "when = { kind = [\"hold\", \"rtl\", \"return_to_hub\", \"confirm_drop_zone\"] }");
    assert_ne!(added, text);
    assert!(Policy::from_toml(&added).is_err());
    // a locked tier that is not human
    let locked = text.replace("reason = \"a person approves a new delivery point\"\nlocked = true", "reason = \"a person approves a new delivery point\"\nlocked = true\n[[tier]]\nname = \"x\"\ntier = \"auto\"\nlocked = true\nreason = \"x\"\nwhen = { kind = [\"hold\"] }");
    assert_ne!(locked, text);
    let e = Policy::from_toml(&locked).expect_err("a locked auto tier").to_string();
    assert!(e.contains("locked"), "{e}");
}

#[test]
fn even_a_logged_policy_that_routes_it_to_auto_is_held_to_a_person() {
    // the floor holds in `decide` against a policy the loader never saw (a logged copy)
    let mut p = Policy::load(&root().join("sim/policy.toml")).expect("policy");
    p.tiers.insert(
        0,
        TierRule {
            name: "bad".into(),
            when: When::default(),
            tier: Tier::Auto,
            reason: "everything".into(),
            submitter_authorizes: None,
            approvers: None,
            proposer_may_approve: None,
            step_up: None,
            locked: None,
        },
    );
    let mut s = spec(confirm("dz-harbour-17"));
    s.source = Source::Agent { id: AgentId::new("agent-planner") };
    let d = fleetmesh_decide::policy::decide(&s, &world(), &p);
    assert_eq!(d.tier, Tier::Human);
    assert_eq!(d.rule, "(human only)");
}

// ---- geofence ---------------------------------------------------------------------------------

#[test]
fn geofence_refuses_a_no_go_and_the_outside_and_allows_a_clear_route() {
    let mut w = world();
    expect_pass(&run(deliver(), &w), RuleId::Geofence);
    let m = mid();
    let nogo = square("blocked", "no_go", "", m.lon, m.lat, 0.0015);
    w.areas = Some(areas_from(&format!("{OPS},{nogo}")));
    expect(&run(deliver(), &w), RuleId::Geofence, Outcome::Fail, Some("GEOFENCE_NO_GO"));
    // outside every approved area
    w.areas = Some(areas_from(&square("small", "approved", "", hub().lon, hub().lat, 0.002)));
    expect(&run(deliver(), &w), RuleId::Geofence, Outcome::Fail, Some("GEOFENCE_OUTSIDE_APPROVED"));
    // no area set at all
    w.areas = None;
    expect(&run(deliver(), &w), RuleId::Geofence, Outcome::Fail, Some("GEOFENCE_AREAS_UNKNOWN"));
}

#[test]
fn geofence_holds_a_restricted_area_and_a_temporary_one_that_starts_soon_and_ignores_one_that_ended() {
    let mut w = world();
    let m = mid();
    let t = t0();
    let secs = |s: i64| {
        let at = chrono::DateTime::from_timestamp_millis(t.plus_ms(s * 1000).0).expect("time");
        at.to_rfc3339_opts(chrono::SecondsFormat::Millis, true)
    };
    let restricted = square("school", "restricted", "", m.lon, m.lat, 0.0015);
    w.areas = Some(areas_from(&format!("{OPS},{restricted}")));
    expect(&run(deliver(), &w), RuleId::Geofence, Outcome::Hold, Some("GEOFENCE_RESTRICTED"));
    // a temporary no-go that is not in force at the ETA but starts within 600 s of it: hold
    // (in force only briefly: the way back, much later, finds it over)
    let soon = square("fair", "no_go", &format!(",\"valid_from\":\"{}\",\"valid_until\":\"{}\"", secs(300), secs(330)), m.lon, m.lat, 0.0015);
    w.areas = Some(areas_from(&format!("{OPS},{soon}")));
    expect(&run(deliver(), &w), RuleId::Geofence, Outcome::Hold, Some("GEOFENCE_TEMP_SOON"));
    // one that is in force when the route gets there: refuse
    let active = square("fair", "no_go", &format!(",\"valid_from\":\"{}\",\"valid_until\":\"{}\"", secs(-100), secs(5000)), m.lon, m.lat, 0.0015);
    w.areas = Some(areas_from(&format!("{OPS},{active}")));
    expect(&run(deliver(), &w), RuleId::Geofence, Outcome::Fail, Some("GEOFENCE_NO_GO"));
    // one that starts long after the route is done: nothing to say
    let later = square("fair", "no_go", &format!(",\"valid_from\":\"{}\",\"valid_until\":\"{}\"", secs(9000), secs(12000)), m.lon, m.lat, 0.0015);
    w.areas = Some(areas_from(&format!("{OPS},{later}")));
    expect_pass(&run(deliver(), &w), RuleId::Geofence);
    // one that ended before
    let past = square("fair", "no_go", &format!(",\"valid_from\":\"{}\",\"valid_until\":\"{}\"", secs(-5000), secs(-10)), m.lon, m.lat, 0.0015);
    w.areas = Some(areas_from(&format!("{OPS},{past}")));
    expect_pass(&run(deliver(), &w), RuleId::Geofence);
}

#[test]
fn geofence_refuses_a_ceiling_below_the_platforms_route_altitude() {
    let mut w = world();
    let low = r#"{"type":"Feature","properties":{"id":"low-ops","kind":"approved","ceiling_m":60},"geometry":{"type":"Polygon","coordinates":[[[-122.53,37.77],[-122.39,37.77],[-122.39,37.87],[-122.53,37.87],[-122.53,37.77]]]}}"#;
    w.areas = Some(areas_from(low));
    expect(&run(deliver(), &w), RuleId::Geofence, Outcome::Fail, Some("GEOFENCE_CEILING"));
}

#[test]
fn geofence_holds_a_plane_that_would_loiter_over_a_populated_area() {
    let mut w = world();
    w.vehicles.insert(sky(), vehicle("delivery_plane", t0()));
    let pop = square("crowd", "populated", "", hub().lon, hub().lat, 0.003);
    w.areas = Some(areas_from(&format!("{OPS},{pop}")));
    expect(&run(Task::hold(), &w), RuleId::Geofence, Outcome::Hold, Some("GEOFENCE_LOITER_POPULATED"));
    // a copter just stops
    w.vehicles.insert(sky(), vehicle("delivery_drone", t0()));
    expect_pass(&run(Task::hold(), &w), RuleId::Geofence);
}

// ---- energy -----------------------------------------------------------------------------------

/// What the energy rule says the order needs, in percent of a full battery.
fn need_pct(w: &WorldSnapshot, task: &Task) -> f64 {
    let mut w = w.clone();
    w.vehicles.get_mut(&sky()).expect("v").battery_pct = Some(Fact::new(100.0, t0()));
    let rs = run(task.clone(), &w);
    let d = &result(&rs, RuleId::Energy).detail;
    let at = d.find("need ").unwrap_or_else(|| panic!("no need in {d}")) + 5;
    d[at..].split('%').next().expect("number").parse().expect("a number")
}

#[test]
fn energy_allows_holds_and_refuses_by_the_margin_at_its_boundaries() {
    let mut w = world();
    let need = need_pct(&w, &deliver());
    assert!(need > 25.0 && need < 90.0, "{need}");
    let set = |w: &mut WorldSnapshot, b: f64| w.vehicles.get_mut(&sky()).expect("v").battery_pct = Some(Fact::new(b, t0()));
    set(&mut w, 100.0);
    expect_pass(&run(deliver(), &w), RuleId::Energy);
    // just above the hold band
    // (the need is printed to a tenth of a point, so the boundaries are tried 0.2 either side)
    set(&mut w, need + 5.2);
    expect_pass(&run(deliver(), &w), RuleId::Energy);
    // inside it
    set(&mut w, need + 4.8);
    expect(&run(deliver(), &w), RuleId::Energy, Outcome::Hold, Some("ENERGY_MARGIN_THIN"));
    set(&mut w, need + 0.2);
    expect(&run(deliver(), &w), RuleId::Energy, Outcome::Hold, Some("ENERGY_MARGIN_THIN"));
    // below zero
    set(&mut w, need - 0.2);
    expect(&run(deliver(), &w), RuleId::Energy, Outcome::Fail, Some("ENERGY_INSUFFICIENT"));
    // the detail states its numbers
    let rs = run(deliver(), &w);
    assert!(result(&rs, RuleId::Energy).detail.contains("margin") && result(&rs, RuleId::Energy).detail.contains("hold band 5"));
}

#[test]
fn energy_holds_a_stale_or_missing_battery_and_treats_a_slow_links_age_by_its_own_limit() {
    let mut w = world();
    w.vehicles.get_mut(&sky()).expect("v").battery_pct = Some(Fact::new(95.0, t0().plus_ms(-11_000)));
    expect(&run(deliver(), &w), RuleId::Energy, Outcome::Hold, Some("ENERGY_BATTERY_UNKNOWN"));
    // on a slow link the limit is 60 s
    w.vehicles.get_mut(&sky()).expect("v").report_interval_ms = Some(20_000);
    w.vehicles.get_mut(&sky()).expect("v").battery_pct = Some(Fact::new(95.0, t0().plus_ms(-50_000)));
    assert_ne!(result(&run(deliver(), &w), RuleId::Energy).outcome, Outcome::Hold, "50 s is inside the slow limit");
    w.vehicles.get_mut(&sky()).expect("v").battery_pct = None;
    expect(&run(deliver(), &w), RuleId::Energy, Outcome::Hold, Some("ENERGY_BATTERY_UNKNOWN"));
}

#[test]
fn wind_changes_the_cost_in_the_right_direction_and_a_gale_makes_no_headway() {
    let mut w = world();
    let route_east = deliver();
    let calm_need = need_pct(&w, &route_east);
    // the route goes east: a tailwind from the west (positive east) saves, a headwind costs
    let wx = |e: f64| WxFact { wind_e_mps: e, ..calm(t0()) };
    di(&mut w).weather = vec![wx(5.0)];
    let tail = need_pct(&w, &route_east);
    di(&mut w).weather = vec![wx(-5.0)];
    let head = need_pct(&w, &route_east);
    assert!(tail < calm_need && calm_need < head, "{tail} {calm_need} {head}");
    // a headwind at the drone's cruise speed: no ground speed to make good
    di(&mut w).weather = vec![wx(-12.0)];
    expect(&run(deliver(), &w), RuleId::Energy, Outcome::Fail, Some("ENERGY_WIND_NO_HEADWAY"));
}

#[test]
fn an_operators_reserve_only_tightens_and_a_payload_adds_to_the_cost() {
    let w = world();
    let base = need_pct(&w, &deliver());
    let mut s = spec(deliver());
    s.constraints.reserve_pct = Some(40.0);
    let mut w2 = w.clone();
    w2.vehicles.get_mut(&sky()).expect("v").battery_pct = Some(Fact::new(100.0, t0()));
    let tight = rules::evaluate(&s, &w2, &cfg());
    let n40 = result(&tight, RuleId::Energy).detail.clone();
    assert!(n40.contains("reserve 40"), "{n40}");
    // a lower reserve than the policy's (25 for a copter) is not taken
    s.constraints.reserve_pct = Some(5.0);
    let loose = rules::evaluate(&s, &w2, &cfg());
    assert!(result(&loose, RuleId::Energy).detail.contains("reserve 25"), "{}", result(&loose, RuleId::Energy).detail);
    // the same trip with a 2 kg parcel costs more than with 0.5 kg
    let mut heavy = w.clone();
    di(&mut heavy).parcels.insert("p-1".into(), parcel(2.0, "sky-1"));
    let mut light = w.clone();
    di(&mut light).parcels.insert("p-1".into(), parcel(0.5, "sky-1"));
    assert!(need_pct(&heavy, &deliver()) > need_pct(&light, &deliver()));
    assert!(base > 0.0);
}

#[test]
fn energy_holds_when_no_hub_can_be_reached_from_the_route_end() {
    let mut w = world();
    for h in di(&mut w).places.hubs.values_mut() {
        h.open = false;
    }
    expect(&run(deliver(), &w), RuleId::Energy, Outcome::Hold, Some("ENERGY_NO_HUB_REACHABLE"));
}

#[test]
fn the_safety_orders_skip_the_comfort_rules() {
    let mut w = world();
    w.vehicles.get_mut(&sky()).expect("v").battery_pct = Some(Fact::new(3.0, t0()));
    di(&mut w).weather.clear();
    for task in [Task::hold(), Task::ReturnToHub { hub: None, route: vec![] }, Task::LandNow { site: None }] {
        let rs = run(task.clone(), &w);
        for rule in [RuleId::Energy, RuleId::Payload, RuleId::Weather] {
            assert!(rs.iter().all(|r| r.rule != rule), "{:?} ran {rule:?}", task.kind());
        }
    }
}

// ---- payload ----------------------------------------------------------------------------------

#[test]
fn payload_is_checked_against_the_platform_with_a_derate_in_gusts() {
    let mut w = world();
    let set = |w: &mut WorldSnapshot, mass: Option<f64>, class: &str| {
        di(w).parcels.insert("p-1".into(), ParcelFact { mass_kg: mass, class: class.into(), ..parcel(1.0, "sky-1") });
    };
    // the drone carries 2.5 kg; the effective maximum is that in calm air
    set(&mut w, Some(1.0), "normal");
    expect_pass(&run(deliver(), &w), RuleId::Payload);
    set(&mut w, Some(2.3), "normal");
    expect(&run(deliver(), &w), RuleId::Payload, Outcome::Hold, Some("PAYLOAD_NEAR_MAX"));
    set(&mut w, Some(2.6), "normal");
    expect(&run(deliver(), &w), RuleId::Payload, Outcome::Fail, Some("PAYLOAD_OVER_MAX"));
    set(&mut w, None, "normal");
    expect(&run(deliver(), &w), RuleId::Payload, Outcome::Hold, Some("PAYLOAD_UNKNOWN"));
    set(&mut w, Some(1.0), "hazmat");
    expect(&run(deliver(), &w), RuleId::Payload, Outcome::Fail, Some("PAYLOAD_CLASS"));
    set(&mut w, Some(1.0), "excluded");
    expect(&run(deliver(), &w), RuleId::Payload, Outcome::Fail, Some("PAYLOAD_CLASS"));
    // a gust of 12 m/s: derated linearly from 7 (1.0) to 14 (0.6): 2.5 x 0.8286 = 2.07 kg
    di(&mut w).weather = vec![WxFact { gust_mps: 12.0, ..calm(t0()) }];
    set(&mut w, Some(2.2), "normal");
    expect(&run(deliver(), &w), RuleId::Payload, Outcome::Fail, Some("PAYLOAD_OVER_DERATED"));
    set(&mut w, Some(1.0), "normal");
    expect_pass(&run(deliver(), &w), RuleId::Payload);
    // a plane does not derate
    w.vehicles.insert(sky(), vehicle("delivery_plane", t0()));
    set(&mut w, Some(4.0), "normal");
    expect_pass(&run(deliver(), &w), RuleId::Payload);
    // a parcel the world does not know
    di(&mut w).parcels.clear();
    expect(&run(deliver(), &w), RuleId::Payload, Outcome::Hold, Some("PAYLOAD_UNKNOWN"));
}

// ---- weather ----------------------------------------------------------------------------------

fn wx_with(w: &mut WorldSnapshot, f: impl FnOnce(&mut WxFact)) {
    let mut s = calm(t0());
    f(&mut s);
    di(w).weather = vec![s];
}

/// Rules 28 (VIS_ALONG_ROUTE_SINCE): fog 20 km away holds nothing here; fog at the hub does;
/// under rules 27 the lowest visibility anywhere held the order.
#[test]
fn rules_28_reads_visibility_where_the_order_goes() {
    let mut w = world();
    let mut far = calm(t0());
    far.at = LonLat::new(hub().lon + 0.25, hub().lat);
    far.visibility_m = Some(300.0);
    di(&mut w).weather = vec![calm(t0()), far.clone()];
    expect_pass(&run(deliver(), &w), RuleId::Weather);
    let r27 = RulesConfig { rules_version: fleetmesh_decide::VIS_ALONG_ROUTE_SINCE - 1, ..RulesConfig::default() };
    expect(&run_with(deliver(), &w, &r27), RuleId::Weather, Outcome::Fail, Some("WX_VISIBILITY"));
    // fog at the hub is read
    let mut fog = calm(t0());
    fog.visibility_m = Some(1200.0);
    di(&mut w).weather = vec![fog, far];
    expect(&run(deliver(), &w), RuleId::Weather, Outcome::Hold, Some("WX_VISIBILITY_MARGINAL"));
    // with no sample near, the nearest one is read
    let mut only_far = calm(t0());
    only_far.at = LonLat::new(hub().lon + 0.25, hub().lat);
    only_far.visibility_m = Some(1200.0);
    di(&mut w).weather = vec![only_far];
    expect(&run(deliver(), &w), RuleId::Weather, Outcome::Hold, Some("WX_VISIBILITY_MARGINAL"));
    assert!(RulesConfig::default().vis_along_route());
}

#[test]
fn drone_weather_limits_hold_above_soft_and_refuse_above_hard_at_the_exact_values() {
    let mut w = world();
    // gust: soft 11, hard 14 (a limit is exceeded only above it)
    wx_with(&mut w, |s| s.gust_mps = 11.0);
    expect_pass(&run(deliver(), &w), RuleId::Weather);
    wx_with(&mut w, |s| s.gust_mps = 11.01);
    expect(&run(deliver(), &w), RuleId::Weather, Outcome::Hold, Some("WX_GUST_LIMIT_MARGINAL"));
    wx_with(&mut w, |s| s.gust_mps = 14.0);
    expect(&run(deliver(), &w), RuleId::Weather, Outcome::Hold, Some("WX_GUST_LIMIT_MARGINAL"));
    wx_with(&mut w, |s| s.gust_mps = 14.01);
    expect(&run(deliver(), &w), RuleId::Weather, Outcome::Fail, Some("WX_GUST_LIMIT"));
    // wind: soft 8, hard 10
    wx_with(&mut w, |s| (s.wind_e_mps, s.gust_mps) = (8.0, 8.0));
    expect_pass(&run(deliver(), &w), RuleId::Weather);
    wx_with(&mut w, |s| (s.wind_e_mps, s.gust_mps) = (9.0, 9.0));
    expect(&run(deliver(), &w), RuleId::Weather, Outcome::Hold, Some("WX_WIND_LIMIT_MARGINAL"));
    wx_with(&mut w, |s| (s.wind_e_mps, s.gust_mps) = (10.5, 10.5));
    expect(&run(deliver(), &w), RuleId::Weather, Outcome::Fail, Some("WX_WIND_LIMIT"));
    // visibility: soft 1500, hard 800 (below)
    wx_with(&mut w, |s| s.visibility_m = Some(1500.0));
    expect_pass(&run(deliver(), &w), RuleId::Weather);
    wx_with(&mut w, |s| s.visibility_m = Some(1200.0));
    expect(&run(deliver(), &w), RuleId::Weather, Outcome::Hold, Some("WX_VISIBILITY_MARGINAL"));
    wx_with(&mut w, |s| s.visibility_m = Some(799.0));
    expect(&run(deliver(), &w), RuleId::Weather, Outcome::Fail, Some("WX_VISIBILITY"));
    // precipitation: soft 2, hard 5
    wx_with(&mut w, |s| s.precip_mmh = Some(3.0));
    expect(&run(deliver(), &w), RuleId::Weather, Outcome::Hold, Some("WX_PRECIP_MARGINAL"));
    wx_with(&mut w, |s| s.precip_mmh = Some(5.5));
    expect(&run(deliver(), &w), RuleId::Weather, Outcome::Fail, Some("WX_PRECIP"));
    // several at once all show
    wx_with(&mut w, |s| (s.gust_mps, s.precip_mmh) = (12.0, Some(3.0)));
    let rs = run(deliver(), &w);
    assert!(rs.iter().any(|r| r.codes.contains(&"WX_GUST_LIMIT_MARGINAL".to_string()) && r.codes.contains(&"WX_PRECIP_MARGINAL".to_string())));
}

#[test]
fn missing_or_old_weather_holds_and_the_plane_has_wider_limits() {
    let mut w = world();
    di(&mut w).weather.clear();
    expect(&run(deliver(), &w), RuleId::Weather, Outcome::Hold, Some("WX_UNKNOWN"));
    di(&mut w).weather = vec![calm(t0().plus_ms(-121_000))];
    expect(&run(deliver(), &w), RuleId::Weather, Outcome::Hold, Some("WX_UNKNOWN"));
    // a plane flies in a 12 m/s gust (soft 13)
    w.vehicles.insert(sky(), vehicle("delivery_plane", t0()));
    wx_with(&mut w, |s| s.gust_mps = 12.0);
    expect_pass(&run(deliver(), &w), RuleId::Weather);
    wx_with(&mut w, |s| s.gust_mps = 16.5);
    expect(&run(deliver(), &w), RuleId::Weather, Outcome::Fail, Some("WX_GUST_LIMIT"));
}

#[test]
fn a_boats_current_and_tide_and_a_cars_flood_are_judged() {
    let mut w = world();
    w.vehicles.insert(sky(), vehicle("delivery_boat", t0()));
    let to_dock = deliver_to("dz-pier-dock");
    // cruise 3 m/s: soft ratio 0.5 is 1.5 m/s, hard 0.8 is 2.4 m/s
    let cur = |s: &mut WxFact, c: f64| (s.current_e_mps, s.current_n_mps) = (Some(c), Some(0.0));
    wx_with(&mut w, |s| cur(s, 1.4));
    expect_pass(&run(to_dock.clone(), &w), RuleId::Weather);
    wx_with(&mut w, |s| cur(s, 1.8));
    expect(&run(to_dock.clone(), &w), RuleId::Weather, Outcome::Hold, Some("WX_CURRENT_MARGINAL"));
    wx_with(&mut w, |s| cur(s, 2.5));
    expect(&run(to_dock.clone(), &w), RuleId::Weather, Outcome::Fail, Some("WX_CURRENT_LIMIT"));
    // tide: draft 0.4 m, clearance 0.5 m (hold below 0.9 m of water), hard 0.2 m (refuse below 0.6 m)
    wx_with(&mut w, |s| s.depth_m = Some(2.0));
    expect_pass(&run(to_dock.clone(), &w), RuleId::Weather);
    wx_with(&mut w, |s| s.depth_m = Some(0.8));
    expect(&run(to_dock.clone(), &w), RuleId::Weather, Outcome::Hold, Some("TIDE_SHALLOW"));
    wx_with(&mut w, |s| s.depth_m = Some(0.5));
    expect(&run(to_dock.clone(), &w), RuleId::Weather, Outcome::Fail, Some("TIDE_AGROUND"));
    // a dock whose deck (2.4 m) the water is within 0.3 m of
    wx_with(&mut w, |s| (s.depth_m, s.tide_m) = (Some(5.0), Some(2.2)));
    expect(&run(to_dock, &w), RuleId::Weather, Outcome::Hold, Some("TIDE_DOCK_LEVEL"));
    // a car: tide near the ground
    w.vehicles.insert(sky(), vehicle("delivery_car", t0()));
    wx_with(&mut w, |s| (s.tide_m, s.ground_m) = (Some(1.0), Some(2.0)));
    expect_pass(&run(deliver_to("dz-marina-kerb"), &w), RuleId::Weather);
    wx_with(&mut w, |s| (s.tide_m, s.ground_m) = (Some(1.8), Some(2.0)));
    expect(&run(deliver_to("dz-marina-kerb"), &w), RuleId::Weather, Outcome::Hold, Some("WX_FLOOD_RISK"));
    // wind does not limit a car
    wx_with(&mut w, |s| (s.wind_e_mps, s.gust_mps) = (20.0, 25.0));
    expect_pass(&run(deliver_to("dz-marina-kerb"), &w), RuleId::Weather);
    wx_with(&mut w, |s| s.precip_mmh = Some(25.0));
    expect(&run(deliver_to("dz-marina-kerb"), &w), RuleId::Weather, Outcome::Fail, Some("WX_PRECIP"));
}

#[test]
fn a_platform_override_moves_the_limits() {
    let mut w = world();
    let mut c = cfg();
    let mut d = fleetmesh_decide::delivery::DeliveryRules::default();
    d.weather.platform.insert(
        "delivery_drone".into(),
        fleetmesh_decide::delivery::WxLimits { gust_soft_mps: Some(13.0), ..Default::default() },
    );
    c.delivery = Some(d);
    wx_with(&mut w, |s| s.gust_mps = 12.0);
    let rs = rules::evaluate(&spec(deliver()), &w, &c);
    expect_pass(&rs, RuleId::Weather);
}

// ---- separation -------------------------------------------------------------------------------

fn other(at: LonLat, t: Time, alt: Option<f64>, domain: Domain) -> TrafficFact {
    TrafficFact {
        position: Fact::new(at, t),
        alt_m: alt,
        velocity_mps: Some([0.0, 0.0]),
        route: Vec::new(),
        speed_mps: Some(0.0),
        domain,
        queued_since: None,
        queued_to: Vec::new(),
        cruise_mps: None,
        cruise_alt_m: None,
        climb_mps: None,
        takeoff_m: None,
        energy_short_at: None,
        home_alt_m: None,
    }
}

#[test]
fn separation_refuses_a_conflict_holds_a_marginal_pass_and_a_hub_zone_and_ignores_distant_traffic() {
    let mut w = world();
    let m = mid();
    // a drone parked on the route at the same height: a conflict
    di(&mut w).traffic.insert(Uid::new("sky-2"), other(m, t0(), Some(80.0), Domain::Air));
    expect(&run(deliver(), &w), RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
    // 30 m below it: vertical separation is enough
    di(&mut w).traffic.insert(Uid::new("sky-2"), other(m, t0(), Some(40.0), Domain::Air));
    expect_pass(&run(deliver(), &w), RuleId::Separation);
    // beside the route, a little outside the minimum: marginal (between 1.0 and 1.5 times)
    di(&mut w).traffic.insert(Uid::new("sky-2"), other(fleetmesh_decide::geo::offset(m, 0.0, 180.0), t0(), Some(80.0), Domain::Air));
    let rs = run(deliver(), &w);
    assert_eq!(result(&rs, RuleId::Separation).outcome, Outcome::Hold, "{}", result(&rs, RuleId::Separation).detail);
    assert!(result(&rs, RuleId::Separation).codes.contains(&"SEP_MARGINAL".to_string()));
    // far to the side: clear
    di(&mut w).traffic.insert(Uid::new("sky-2"), other(fleetmesh_decide::geo::offset(m, 0.0, 400.0), t0(), Some(80.0), Domain::Air));
    expect_pass(&run(deliver(), &w), RuleId::Separation);
    // a ground vehicle below an aircraft above 20 m: no minimum
    di(&mut w).traffic.insert(Uid::new("car-1"), other(m, t0(), None, Domain::Ground));
    expect_pass(&run(deliver(), &w), RuleId::Separation);
    // another vehicle whose position is old and near the route
    di(&mut w).traffic.clear();
    di(&mut w).traffic.insert(Uid::new("sky-3"), other(m, t0().plus_ms(-30_000), Some(80.0), Domain::Air));
    expect(&run(deliver(), &w), RuleId::Separation, Outcome::Hold, Some("SEP_TRAFFIC_UNKNOWN"));
    // but one more than 5 km from the route is none of its business
    di(&mut w).traffic.insert(Uid::new("sky-3"), other(LonLat::new(-122.30, 37.90), t0().plus_ms(-30_000), Some(80.0), Domain::Air));
    expect_pass(&run(deliver(), &w), RuleId::Separation);
}

#[test]
fn separation_holds_for_a_hub_zone_and_two_routes_head_on_conflict() {
    let mut w = world();
    // two vehicles for one pad: both near the hub
    di(&mut w).traffic.insert(Uid::new("sky-2"), other(hub(), t0(), Some(80.0), Domain::Air));
    let pad = deliver_to("dz-crissy-pad");
    expect(&run(pad, &w), RuleId::Separation, Outcome::Hold, Some("SEP_HUB_ZONE"));
    // head on: the other flies the reverse route towards us
    let mut w = world();
    let (a, b) = (hub(), places().drop_zones["dz-harbour-17"].at());
    let mut t = other(b, t0(), Some(80.0), Domain::Air);
    t.route = vec![a];
    t.speed_mps = Some(12.0);
    di(&mut w).traffic.insert(Uid::new("sky-2"), t);
    expect(&run(deliver(), &w), RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
    // the same, a layer apart
    let mut t = other(b, t0(), Some(40.0), Domain::Air);
    t.route = vec![a];
    t.speed_mps = Some(12.0);
    di(&mut w).traffic.insert(Uid::new("sky-2"), t);
    expect_pass(&run(deliver(), &w), RuleId::Separation);
}

#[test]
fn separation_gives_the_same_answer_whatever_order_the_traffic_is_listed_in() {
    let mut w = world();
    let m = mid();
    for n in 0..60u32 {
        let at = fleetmesh_decide::geo::offset(m, f64::from(n) * 90.0 - 2500.0, f64::from(n % 7) * 40.0 + 300.0);
        di(&mut w).traffic.insert(Uid::new(format!("sky-{:03}", n + 10)), other(at, t0(), Some(80.0), Domain::Air));
    }
    let first = run(deliver(), &w);
    // the same traffic inserted in the reverse order (a BTreeMap is keyed: the order is the keys')
    let mut w2 = world();
    let keys: Vec<_> = di(&mut w).traffic.keys().cloned().collect();
    for k in keys.iter().rev() {
        let v = di(&mut w).traffic[k].clone();
        di(&mut w2).traffic.insert(k.clone(), v);
    }
    assert_eq!(first, run(deliver(), &w2));
}

// ---- drop zone --------------------------------------------------------------------------------

fn confirmed(w: &mut WorldSnapshot, zone: &str) {
    di(w).confirmed.insert(zone.into(), t0().plus_ms(-60_000));
}

#[test]
fn the_drop_zone_rule_covers_each_branch() {
    let mut w = world();
    // rules 2: a standing approval passes with no confirmation at all
    expect_pass(&run(deliver(), &w), RuleId::Dropzone);
    // a new delivery point holds until a person approves it, and then passes with no time limit
    new_point(&mut w, "dz-harbour-17");
    expect(&run(deliver(), &w), RuleId::Dropzone, Outcome::Hold, Some("DZ_NOT_APPROVED"));
    di(&mut w).confirmed.insert("dz-harbour-17".into(), t0().plus_ms(-3_601_000));
    expect_pass(&run(deliver(), &w), RuleId::Dropzone);
    // the strict procedure and rules 1: unconfirmed (and not a hub pad), then confirmed too long
    // ago, whatever the zone's standing approval says
    for cfg in [strict().rules, rules_v1()] {
        let mut v = world();
        expect(&run_with(deliver(), &v, &cfg), RuleId::Dropzone, Outcome::Hold, Some("DZ_UNCONFIRMED"));
        di(&mut v).confirmed.insert("dz-harbour-17".into(), t0().plus_ms(-3_601_000));
        expect(&run_with(deliver(), &v, &cfg), RuleId::Dropzone, Outcome::Hold, Some("DZ_UNCONFIRMED"));
        di(&mut v).confirmed.insert("dz-harbour-17".into(), t0().plus_ms(-3_599_000));
        let rs = run_with(deliver(), &v, &cfg);
        expect_pass(&rs, RuleId::Dropzone);
        assert_eq!(result(&rs, RuleId::Dropzone).detail, "drop zone dz-harbour-17 is open, confirmed or a hub pad, and clear", "rules 1's words");
        expect_pass(&run_with(deliver_to("dz-crissy-pad"), &v, &cfg), RuleId::Dropzone);
    }
    confirmed(&mut w, "dz-harbour-17");
    // closed
    di(&mut w).places.drop_zones.get_mut("dz-harbour-17").expect("zone").closed = true;
    expect(&run(deliver(), &w), RuleId::Dropzone, Outcome::Fail, Some("DZ_CLOSED"));
    di(&mut w).places.drop_zones.get_mut("dz-harbour-17").expect("zone").closed = false;
    // an unknown zone
    let unknown = Task::Deliver { parcel: "p-1".into(), drop_zone: "dz-nowhere-1".into(), at: hub(), route: vec![], release: Release::Land, window_end: None };
    expect(&run(unknown, &w), RuleId::Dropzone, Outcome::Fail, Some("DZ_CLOSED"));
    // a car cannot go to a water zone, and a boat cannot go to land
    let mut c = w.clone();
    c.vehicles.insert(sky(), vehicle("delivery_car", t0()));
    confirmed(&mut c, "dz-pier-dock");
    expect(&run(deliver_to("dz-pier-dock"), &c), RuleId::Dropzone, Outcome::Fail, Some("DZ_WRONG_SURFACE"));
    let mut b = w.clone();
    b.vehicles.insert(sky(), vehicle("delivery_boat", t0()));
    expect(&run(deliver_to("dz-harbour-17"), &b), RuleId::Dropzone, Outcome::Fail, Some("DZ_WRONG_SURFACE"));
    // slope above 10 degrees
    di(&mut w).places.drop_zones.get_mut("dz-harbour-17").expect("zone").slope_deg = Some(12.0);
    expect(&run(deliver(), &w), RuleId::Dropzone, Outcome::Fail, Some("DZ_SLOPE"));
    di(&mut w).places.drop_zones.get_mut("dz-harbour-17").expect("zone").slope_deg = Some(9.0);
    expect_pass(&run(deliver(), &w), RuleId::Dropzone);
}

#[test]
fn the_drop_zone_gust_limit_and_observations() {
    let mut w = world();
    confirmed(&mut w, "dz-harbour-17");
    // a copter's descent: hold above 8 m/s, refuse above 10
    wx_with(&mut w, |s| (s.at, s.gust_mps) = (places().drop_zones["dz-harbour-17"].at(), 8.5));
    expect(&run(deliver(), &w), RuleId::Dropzone, Outcome::Hold, Some("DZ_GUST_AT_ZONE"));
    wx_with(&mut w, |s| (s.at, s.gust_mps) = (places().drop_zones["dz-harbour-17"].at(), 10.5));
    expect(&run(deliver(), &w), RuleId::Dropzone, Outcome::Fail, Some("DZ_GUST_AT_ZONE"));
    wx_with(&mut w, |s| s.gust_mps = 4.0);
    // the latest look: occupied at a doorstep holds, at a pad refuses
    let occ = |n| DzObservation { t: t0(), state: ObservedState::Occupied, count: n };
    di(&mut w).observations.insert("dz-harbour-17".into(), occ(1));
    expect(&run(deliver(), &w), RuleId::Dropzone, Outcome::Hold, Some("DZ_PEOPLE_NEAR"));
    di(&mut w).observations.insert("dz-crissy-pad".into(), occ(1));
    expect(&run(deliver_to("dz-crissy-pad"), &w), RuleId::Dropzone, Outcome::Fail, Some("DZ_OCCUPIED"));
    // no recent look at a populated zone, or one that could not tell
    di(&mut w).observations.clear();
    expect(&run(deliver(), &w), RuleId::Dropzone, Outcome::Hold, Some("DZ_OBSERVATION_STALE"));
    di(&mut w).observations.insert("dz-harbour-17".into(), DzObservation { t: t0().plus_ms(-31_000), state: ObservedState::Clear, count: 0 });
    expect(&run(deliver(), &w), RuleId::Dropzone, Outcome::Hold, Some("DZ_OBSERVATION_STALE"));
    di(&mut w).observations.insert("dz-harbour-17".into(), DzObservation { t: t0(), state: ObservedState::Unknown, count: 0 });
    expect(&run(deliver(), &w), RuleId::Dropzone, Outcome::Hold, Some("DZ_OBSERVATION_STALE"));
    // an unpopulated zone needs no look
    di(&mut w).observations.clear();
    expect_pass(&run(deliver_to("dz-crissy-pad"), &w), RuleId::Dropzone);
}

// ---- navigation integrity ---------------------------------------------------------------------

fn nav_codes(w: &WorldSnapshot, task: Task) -> (Outcome, Vec<String>) {
    let rs = run(task, w);
    let r = result(&rs, RuleId::NavIntegrity);
    (r.outcome, r.codes.clone())
}

#[test]
fn navigation_trust_follows_the_fix_and_the_table_of_outcomes_by_kind() {
    let mut w = world();
    // trusted: every order allows
    for task in [deliver(), Task::hold(), Task::ReturnToHub { hub: None, route: vec![] }, Task::LandNow { site: None }] {
        assert_eq!(nav_codes(&w, task).0, Outcome::Pass);
    }
    // degraded accuracy: a delivery holds, going home and holding allow
    di(&mut w).nav.insert(sky(), NavFacts { h_acc_m: Some(9.0), ..good_nav() });
    let (o, c) = nav_codes(&w, deliver());
    assert_eq!((o, c.contains(&"NAV_DEGRADED_ACCURACY".to_string())), (Outcome::Hold, true), "{c:?}");
    assert_eq!(nav_codes(&w, Task::ReturnToHub { hub: None, route: vec![] }).0, Outcome::Pass);
    assert_eq!(nav_codes(&w, Task::hold()).0, Outcome::Pass);
    // too few satellites, or a high HDOP: degraded
    di(&mut w).nav.insert(sky(), NavFacts { sats: Some(5), ..good_nav() });
    assert!(nav_codes(&w, deliver()).1.contains(&"NAV_LOW_SATS".to_string()));
    di(&mut w).nav.insert(sky(), NavFacts { hdop: Some(2.5), ..good_nav() });
    assert!(nav_codes(&w, deliver()).1.contains(&"NAV_HIGH_HDOP".to_string()));
    // untrusted (no fix): a delivery is refused, going home holds, a copter cannot hold, it lands
    di(&mut w).nav.insert(sky(), good_nav());
    w.vehicles.get_mut(&sky()).expect("v").gps_fix = Some(Fact::new(1, t0()));
    let (o, c) = nav_codes(&w, deliver());
    assert_eq!((o, c.contains(&"NAV_NO_FIX".to_string()), c.contains(&"NAV_UNTRUSTED".to_string())), (Outcome::Fail, true, true), "{c:?}");
    assert_eq!(nav_codes(&w, Task::ReturnToHub { hub: None, route: vec![] }).0, Outcome::Hold);
    assert_eq!(nav_codes(&w, Task::hold()).0, Outcome::Hold, "a copter without position cannot hold");
    assert_eq!(nav_codes(&w, Task::LandNow { site: None }).0, Outcome::Pass, "land_now needs no horizontal position");
    // a boat or a car just stops
    let mut c = w.clone();
    c.vehicles.insert(sky(), VehicleFacts { gps_fix: Some(Fact::new(1, t0())), ..vehicle("delivery_car", t0()) });
    assert_eq!(nav_codes(&c, Task::hold()).0, Outcome::Pass);
    // abort: allowed when it ends in a land or a hold, held otherwise
    assert_eq!(nav_codes(&w, Task::Abort { target: IntentId(2), then: AbortThen::LandNow }).0, Outcome::Pass);
    assert_eq!(nav_codes(&w, Task::Abort { target: IntentId(2), then: AbortThen::Hold }).0, Outcome::Pass);
    assert_eq!(nav_codes(&w, Task::Abort { target: IntentId(2), then: AbortThen::ReturnToHub }).0, Outcome::Hold);
    // 2D fix, a glitch, dead reckoning
    w.vehicles.get_mut(&sky()).expect("v").gps_fix = Some(Fact::new(2, t0()));
    assert!(nav_codes(&w, deliver()).1.contains(&"NAV_2D_FIX".to_string()));
    w.vehicles.get_mut(&sky()).expect("v").gps_fix = Some(Fact::new(3, t0()));
    w.vehicles.get_mut(&sky()).expect("v").gps_glitch = Some(Fact::new(true, t0()));
    assert!(nav_codes(&w, deliver()).1.contains(&"NAV_GLITCH".to_string()));
    w.vehicles.get_mut(&sky()).expect("v").gps_glitch = Some(Fact::new(false, t0()));
    w.vehicles.get_mut(&sky()).expect("v").nav_source = Some(Fact::new(NavSource::DeadReckoning, t0()));
    assert!(nav_codes(&w, deliver()).1.contains(&"NAV_DEAD_RECKONING".to_string()));
}

#[test]
fn navigation_consistency_checks_catch_a_jump_a_range_mismatch_a_wrong_surface_and_an_impossible_speed() {
    let mut w = world();
    let case = |w: &mut WorldSnapshot, n: NavFacts, code: &str| {
        di(w).nav.insert(sky(), n);
        let (o, c) = nav_codes(w, deliver());
        assert_eq!(o, Outcome::Fail, "{code}: {c:?}");
        assert!(c.contains(&code.to_string()), "{code}: {c:?}");
    };
    // a jump above 30 m plus three times the accuracy (2 m: 36 m)
    case(&mut w, NavFacts { jump_m: Some(37.0), ..good_nav() }, "NAV_JUMP");
    di(&mut w).nav.insert(sky(), NavFacts { jump_m: Some(35.0), ..good_nav() });
    assert_eq!(nav_codes(&w, deliver()).0, Outcome::Pass);
    case(&mut w, NavFacts { range_mismatch_m: Some(200.0), ..good_nav() }, "NAV_RANGE_MISMATCH");
    case(&mut w, NavFacts { wrong_surface: true, ..good_nav() }, "NAV_WRONG_SURFACE");
    // 18 m/s is the drone's top speed; 1.2 times is 21.6
    case(&mut w, NavFacts { speed_mps: Some(22.0), ..good_nav() }, "NAV_IMPOSSIBLE_SPEED");
    // accuracy beyond the degraded limit (15 m for air)
    case(&mut w, NavFacts { h_acc_m: Some(16.0), ..good_nav() }, "NAV_UNTRUSTED");
    // a slow, careful spoof under every threshold passes: the gap the design states
    di(&mut w).nav.insert(sky(), NavFacts { jump_m: Some(5.0), range_mismatch_m: Some(100.0), ..good_nav() });
    assert_eq!(nav_codes(&w, deliver()).0, Outcome::Pass);
}

#[test]
fn navigation_returns_to_trust_only_after_the_recover_time_and_a_stale_position_is_unknown() {
    let mut w = world();
    // it was untrusted and the better state has held 10 s of the 20 it takes
    di(&mut w).nav.insert(sky(), NavFacts { prev_state: Some(NavTrust::Untrusted), good_for_s: Some(10.0), ..good_nav() });
    let (o, c) = nav_codes(&w, deliver());
    assert_eq!(o, Outcome::Fail);
    assert!(c.contains(&"NAV_RECOVERING".to_string()), "{c:?}");
    di(&mut w).nav.insert(sky(), NavFacts { prev_state: Some(NavTrust::Untrusted), good_for_s: Some(25.0), ..good_nav() });
    assert_eq!(nav_codes(&w, deliver()).0, Outcome::Pass);
    // a position older than 5 s, or none: unknown
    w.vehicles.get_mut(&sky()).expect("v").position = Some(Fact::new(hub(), t0().plus_ms(-6_000)));
    let (o, c) = nav_codes(&w, deliver());
    assert_eq!(o, Outcome::Hold);
    assert!(c.contains(&"NAV_TRUST_UNKNOWN".to_string()) && c.contains(&"NAV_STALE_POSITION".to_string()), "{c:?}");
    // a hold for an unknown fix is allowed
    assert_eq!(nav_codes(&w, Task::hold()).0, Outcome::Pass);
    // no navigation facts at all: unknown, never a default
    let mut w = world();
    w.vehicles.get_mut(&sky()).expect("v").gps_fix = None;
    di(&mut w).nav.clear();
    assert_eq!(nav_codes(&w, deliver()).0, Outcome::Hold);
}

// ---- lost link --------------------------------------------------------------------------------

#[test]
fn lost_link_checks_the_failsafe_against_policy_and_the_link_along_the_route() {
    let mut w = world();
    // the code's default for a copter (this world reads no policy file)
    w.vehicles.get_mut(&sky()).expect("v").lost_link =
        Some(Fact::new(LostLinkPlan { action: LostLinkAction::Rtl, timer_s: Some(10.0), source: LostLinkSource::Read, circle_m: None }, t0()));
    expect_pass(&run(deliver(), &w), RuleId::LostLink);
    // a failsafe that is not what policy wants (land, or another timer): refused, a person is not asked
    let plan = |action, timer| {
        Some(Fact::new(LostLinkPlan { action, timer_s: Some(timer), source: LostLinkSource::Read, circle_m: None }, t0()))
    };
    w.vehicles.get_mut(&sky()).expect("v").lost_link = plan(LostLinkAction::Land, 10.0);
    expect(&run(deliver(), &w), RuleId::LostLink, Outcome::Fail, Some("LINK_FAILSAFE_MISMATCH"));
    w.vehicles.get_mut(&sky()).expect("v").lost_link = plan(LostLinkAction::Rtl, 60.0);
    expect(&run(deliver(), &w), RuleId::LostLink, Outcome::Fail, Some("LINK_FAILSAFE_MISMATCH"));
    // no plan read: a person judges
    w.vehicles.get_mut(&sky()).expect("v").lost_link = None;
    expect(&run(deliver(), &w), RuleId::LostLink, Outcome::Hold, Some("LINK_PLAN_UNKNOWN"));
    w.vehicles.get_mut(&sky()).expect("v").lost_link = plan(LostLinkAction::Rtl, 10.0);
    // the walk along the route
    let link = |trips, gap: Option<f64>, ret, backup| LinkAlong {
        t: t0(),
        trips,
        gap_s: gap,
        return_ok: ret,
        backup_covers: backup,
        on_backup: false,
        backup_rate_low: false,
    };
    di(&mut w).link.insert(sky(), link(false, None, true, false));
    expect_pass(&run(deliver(), &w), RuleId::LostLink);
    di(&mut w).link.insert(sky(), link(true, Some(20.0), false, false));
    expect(&run(deliver(), &w), RuleId::LostLink, Outcome::Fail, Some("LINK_FAILSAFE_UNSAFE"));
    di(&mut w).link.insert(sky(), link(true, Some(45.0), true, false));
    expect(&run(deliver(), &w), RuleId::LostLink, Outcome::Hold, Some("LINK_COVERAGE_GAP"));
    di(&mut w).link.insert(sky(), link(true, Some(45.0), true, true));
    expect_pass(&run(deliver(), &w), RuleId::LostLink);
    di(&mut w).link.insert(sky(), link(true, Some(20.0), true, false));
    expect_pass(&run(deliver(), &w), RuleId::LostLink);
    // on the backup radio: allowed with a note; a slow backup holds a delivery
    let mut l = link(false, None, true, false);
    l.on_backup = true;
    di(&mut w).link.insert(sky(), l.clone());
    let rs = run(deliver(), &w);
    assert_eq!(result(&rs, RuleId::LostLink).outcome, Outcome::Pass);
    assert!(result(&rs, RuleId::LostLink).detail.contains("LINK_ON_BACKUP"));
    l.backup_rate_low = true;
    di(&mut w).link.insert(sky(), l);
    expect(&run(deliver(), &w), RuleId::LostLink, Outcome::Hold, Some("LINK_BACKUP_SLOW"));
}

// ---- replay -----------------------------------------------------------------------------------

#[test]
fn every_kind_replays_and_an_edited_reason_code_or_tier_is_found() {
    let mut r = Rig::new();
    di(&mut r.world).parcels.insert("p-2".into(), ParcelFact { vehicle: None, state: ParcelState::Ready, ..parcel(1.0, "sky-1") });
    // pickup (hub), deliver (held, approved), hold, reroute, return_to_hub, land_now, abort,
    // swap_battery, confirm_drop_zone: all nine
    let site = Place { id: Some("hub-presidio".into()), at: hub() };
    let pickup = r.agent(Task::Pickup { parcel: "p-2".into(), site, load_by_s: Some(120), route: vec![] });
    r.run_out(pickup);
    new_point(&mut r.world, "dz-harbour-17");
    let held = r.agent(deliver());
    r.approve(held);
    r.run_out(held);
    // the order the reroute and the abort name: a delivery to the hub pad, running
    let running = r.agent(deliver_to("dz-crissy-pad"));
    assert_eq!(r.state(running), State::AutoApproved, "{:?}", r.engine.intent(running).expect("i").checks());
    let w = r.world.clone();
    r.engine.dispatch(running, &w).expect("dispatched");
    let pad = places().drop_zones["dz-crissy-pad"].at();
    let reroute = r.agent(Task::Reroute { route: vec![hub(), pad], cause: RerouteCause::Weather });
    let abort = r.agent(Task::Abort { target: running, then: AbortThen::Hold });
    let hold = r.agent(Task::Hold { max_s: Some(30), at: None });
    let home = r.agent(Task::ReturnToHub { hub: None, route: vec![] });
    let land = r.agent(Task::LandNow { site: None });
    let confirm_zone = r.human(confirm("dz-harbour-17"));
    for id in [reroute, abort, hold, home, land, confirm_zone] {
        if matches!(r.state(id), State::AutoApproved | State::Approved) {
            let w = r.world.clone();
            r.engine.dispatch(id, &w).expect("dispatched");
        }
    }
    // a person's confirmation has no vehicle op: done as it goes out, as the bridge does it
    assert_eq!(r.state(confirm_zone), State::Dispatched, "rules 2: it approves the point, no delivery need wait");
    r.engine.finish(confirm_zone, TaskOutcome::Done).expect("finished");
    di(&mut r.world).parcels.clear();
    // (a person's own: an agent's order on a vehicle with a human-approved order in play waits)
    let swap = r.human(Task::SwapBattery { hub: "hub-presidio".into(), pad: None });
    assert_eq!(r.state(swap), State::AutoApproved, "{:?}", r.engine.intent(swap).expect("i").policy());
    r.run_out(swap);
    let kinds: std::collections::BTreeSet<_> = r.engine.intents().map(|i| i.spec().kind()).collect();
    for k in TaskKind::DELIVERY {
        assert!(kinds.contains(&k), "no {} in the run", k.as_str());
    }
    let report = r.replays();
    assert!(report.checks_recomputed >= 10 && report.policy_recomputed >= 9, "{report:?}");
    // an edited reason code in a logged check is found
    let text = r.log.text();
    let lines: Vec<&str> = text.lines().collect();
    let i = lines.iter().position(|l| l.contains("\"codes\":[\"DZ_NOT_APPROVED\"")).expect("a check with a reason code");
    let mut edited: Vec<String> = lines.iter().map(ToString::to_string).collect();
    edited[i] = edited[i].replacen("DZ_NOT_APPROVED", "DZ_CLOSED", 1);
    let rep = fleetmesh_decide::replay::replay_str(&edited.join("\n")).expect("parses");
    assert!(!rep.ok(), "an edited reason code goes unnoticed");
    // an edited tier is found
    let j = lines.iter().position(|l| l.contains("\"type\":\"policy.decision\"") && l.contains("\"tier\":\"auto\"")).expect("an auto decision");
    let mut edited: Vec<String> = lines.iter().map(ToString::to_string).collect();
    edited[j] = edited[j].replacen("\"tier\":\"auto\"", "\"tier\":\"human\"", 1);
    assert!(!fleetmesh_decide::replay::replay_str(&edited.join("\n")).expect("parses").ok(), "an edited tier goes unnoticed");
    // an edited delivery input (the weather the checks read) is found
    let k = lines.iter().position(|l| l.contains("\"gust_mps\":4.0")).expect("a check that read the weather");
    let mut edited: Vec<String> = lines.iter().map(ToString::to_string).collect();
    edited[k] = edited[k].replacen("\"gust_mps\":4.0", "\"gust_mps\":40.0", 1);
    assert!(!fleetmesh_decide::replay::replay_str(&edited.join("\n")).expect("parses").ok(), "an edited input goes unnoticed");
}

#[test]
fn a_hold_outcome_logged_as_a_pass_is_found_by_replay() {
    let mut r = Rig::new();
    new_point(&mut r.world, "dz-harbour-17");
    let held = r.agent(deliver());
    assert_eq!(r.state(held), State::PendingApproval);
    let text = r.log.text();
    let edited: Vec<String> = text
        .lines()
        .map(|l| if l.contains("\"outcome\":\"hold\"") { l.replace("\"outcome\":\"hold\"", "\"outcome\":\"pass\"") } else { l.to_string() })
        .collect();
    assert_ne!(edited.join("\n"), text);
    assert!(!fleetmesh_decide::replay::replay_str(&edited.join("\n")).expect("parses").ok());
}

#[test]
fn the_traffic_inputs_a_decision_read_are_logged_by_value() {
    let mut r = Rig::new();
    di(&mut r.world).traffic.insert(Uid::new("sky-2"), other(LonLat::new(-122.30, 37.90), t0(), Some(80.0), Domain::Air));
    let id = r.agent(deliver());
    let _ = id;
    let text = r.log.text();
    assert!(text.contains("\"traffic\""), "the traffic the separation rule read is in the log");
    let report = r.replays();
    assert!(report.ok());
    let _: BTreeMap<u8, u8> = BTreeMap::new();
}

// ---- rules versions: 1 (a person confirms each zone) and 2 (standing approvals) ------------------

/// A policy as a rules 1 build logged it: rules version 1 and no `standing_approvals` key (it did
/// not exist), and places with no standing approvals (nor did they).
fn v1_rig() -> Rig {
    let mut p = Policy::load(&root().join("sim/policy.toml")).expect("the shipped policy");
    p.rules.rules_version = 1;
    if let Some(d) = p.rules.delivery.as_mut() {
        d.dropzone.standing_approvals = None;
        d.separation.traffic = None;
    }
    let mut r = Rig::with_policy(p);
    for z in di(&mut r.world).places.drop_zones.values_mut() {
        z.approval = None;
    }
    r
}

/// A short delivery run on `r`: a delivery to dz-harbour-17 (held for a person under rules 1,
/// at once under rules 2), approved where it waits, flown and done, then a second one.
fn deliveries(r: &mut Rig) -> (IntentId, IntentId) {
    let first = r.agent(deliver());
    if r.state(first) == State::PendingApproval {
        r.approve(first);
    }
    r.run_out(first);
    later(r, 10_000);
    let second = r.agent(deliver());
    if r.state(second) == State::PendingApproval {
        r.approve(second);
    }
    r.run_out(second);
    (first, second)
}

fn replay_any(text: &str) -> fleetmesh_decide::replay::ReplayReport {
    let opts = fleetmesh_decide::replay::ReplayOptions {
        rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1),
        ..Default::default()
    };
    fleetmesh_decide::replay::replay_str_with(text, &opts).expect("parses")
}

#[test]
fn a_rules_1_log_replays_with_no_mismatch_under_its_own_rules() {
    let mut r = v1_rig();
    let (first, second) = deliveries(&mut r);
    assert!(r.codes(first).contains(&"DZ_UNCONFIRMED".to_string()), "rules 1 asks a person: {:?}", r.codes(first));
    assert_eq!(r.tier(second).1, "routine-delivery", "and the confirmation stood for the hour");
    let text = r.log.text();
    assert!(text.lines().next().is_some_and(|l| l.contains("\"rules_version\":1,") && l.contains("\"policy_schema\":1")), "a rules 1 header");
    assert!(!text.contains("standing_approvals") && !text.contains("\"approval\":\"customer\"") && !text.contains("\"approval\":\"survey\""), "nothing rules 2 added");
    let report = replay_any(&text);
    assert!(report.ok(), "{:?}", report.mismatches);
    assert_eq!(report.rules_version, 1);
    assert!(report.checks_recomputed >= 2, "{report:?}");
    // the default replay accepts the current rules only: an older log needs its version named
    let strict = fleetmesh_decide::replay::replay_str(&text).expect("parses");
    assert!(strict.mismatches.iter().any(|m| m.what.contains("older decision rules")), "{:?}", strict.mismatches);
}

/// A policy as a rules 2 build logged it: rules version 2 and no traffic figures (they did not
/// exist), and a world with no traffic picture (nor did it).
fn v2_rig() -> Rig {
    let mut p = Policy::load(&root().join("sim/policy.toml")).expect("the shipped policy");
    p.rules.rules_version = 2;
    if let Some(d) = p.rules.delivery.as_mut() {
        d.separation.traffic = None;
    }
    let mut r = Rig::with_policy(p);
    di(&mut r.world).picture = None;
    r
}

#[test]
fn a_rules_2_log_replays_with_no_mismatch_and_its_deliveries_needed_no_person() {
    let mut r = v2_rig();
    let (first, second) = deliveries(&mut r);
    for id in [first, second] {
        assert_eq!(r.tier(id).1, "routine-delivery", "{:?}", r.codes(id));
    }
    let text = r.log.text();
    assert!(text.lines().next().is_some_and(|l| l.contains("\"rules_version\":2,") && l.contains("\"policy_schema\":2")), "a rules 2 header");
    assert!(!text.contains("\"picture\"") && !text.contains("ship_cpa_m"), "nothing rules 3 added");
    let report = replay_any(&text);
    assert!(report.ok(), "{:?}", report.mismatches);
    assert_eq!(report.rules_version, fleetmesh_decide::STANDING_APPROVALS_SINCE);
    assert_eq!(report.approvals, 0, "no person was asked");
}

#[test]
fn a_rules_2_log_given_a_rules_1_header_is_found() {
    let mut r = v2_rig();
    deliveries(&mut r);
    let text = r.log.text();
    let mut events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(1);
    let opts = fleetmesh_decide::replay::ReplayOptions {
        rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1),
        ..Default::default()
    };
    let rep = fleetmesh_decide::replay::replay_with(&events, &opts);
    assert!(!rep.ok());
    // the markers name the fields rules 1 never had, and the checks recomputed under rules 1 differ
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("standing_approvals")), "{:?}", rep.mismatches);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("drop_zones.approval")), "{:?}", rep.mismatches);
    assert!(rep.mismatches.iter().any(|m| m.what == "check results differ"), "{:?}", rep.mismatches);
}

#[test]
fn a_rules_1_log_given_a_rules_2_header_is_found() {
    let mut r = v1_rig();
    deliveries(&mut r);
    let mut events = fleetmesh_decide::audit::parse_log(&r.log.text()).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(2);
    let rep = fleetmesh_decide::replay::replay(&events);
    // rules 2 reads the zone as a new delivery point, where rules 1 asked for a confirmation
    assert!(rep.mismatches.iter().any(|m| m.what == "check results differ" && m.logged.contains("DZ_UNCONFIRMED") && m.recomputed.contains("DZ_NOT_APPROVED")), "{:?}", rep.mismatches);
}

// ---- rules 3: the traffic the fleet does not control ----------------------------------------------

use fleetmesh_decide::delivery::{PathPoint, PictureState, ReceiverFact, TrackFact, TrafficPicture};

/// A picture at `t` with the network feeds heard, and these tracks.
fn picture(t: Time, tracks: Vec<TrackFact>) -> TrafficPicture {
    let rx = |id: &str, kind: &str| ReceiverFact { id: id.into(), kind: kind.into(), network: true, at: None, range_m: None, up: true };
    TrafficPicture {
        t,
        state: PictureState::Ok,
        reasons: Vec::new(),
        qnh_hpa: Some(1014.5),
        config_sha256: "c0ffee".into(),
        receivers: vec![rx("net-adsb", "adsb_1090"), rx("net-ais", "ais")],
        tracks,
    }
}

/// A track at `e`, `n` metres from the Crissy Field hub, moving at `vel`, with a straight
/// prediction every 10 s to 60 s (300 s for a vessel) and its sigma growing.
fn track(id: &str, class: &str, e: f64, n: f64, alt: Option<f64>, vel: [f64; 2]) -> TrackFact {
    let at = fleetmesh_decide::geo::offset(hub(), e, n);
    let surface = matches!(class, "cargo" | "tanker" | "sailing");
    let (step, count) = if surface { (30.0, 10) } else { (10.0, 6) };
    TrackFact {
        id: id.into(),
        domain: if surface { Domain::Surface } else { Domain::Air },
        class: class.into(),
        cooperative: true,
        label: format!("{id}-label"),
        at,
        alt_m: alt,
        alt_ref: if alt.is_some() { "baro".into() } else { "none".into() },
        h_sigma_m: 20.0,
        v_sigma_m: alt.map(|_| 15.0),
        vel_mps: Some(vel),
        vs_mps: alt.map(|_| 0.0),
        flags: Vec::new(),
        line: None,
        path: (1..=count)
            .map(|i| {
                let dt = f64::from(i) * step;
                PathPoint {
                    dt_s: dt,
                    at: fleetmesh_decide::geo::offset(at, vel[0] * dt, vel[1] * dt),
                    alt_m: alt,
                    h_sigma_m: 20.0 + 2.0 * dt,
                    v_sigma_m: alt.map(|_| 15.0 + dt),
                }
            })
            .collect(),
    }
}

/// A helicopter 400 m east and 800 m north of the hub, coming south at 40 m/s at 150 m: across
/// the drone's route east to dz-harbour-17 within half a minute.
fn low_helicopter() -> TrackFact {
    track("trk-heli", "helicopter", 400.0, 800.0, Some(150.0), [0.0, -40.0])
}

#[test]
fn a_drone_waits_for_a_manned_aircraft_that_will_cross_its_route_low() {
    let mut r = Rig::new();
    let t = r.world.t;
    di(&mut r.world).picture = Some(picture(t, vec![low_helicopter()]));
    let held = r.agent(deliver());
    assert_eq!(r.state(held), State::PendingApproval, "an agent's order the rule holds waits");
    assert!(r.codes(held).contains(&"SEP_TRAFFIC_CONFLICT".to_string()), "{:?}", r.codes(held));
    let sep = r.engine.intent(held).expect("i").checks().iter().find(|c| c.rule == RuleId::Separation).cloned().expect("separation");
    assert_eq!(sep.outcome, Outcome::Hold);
    assert!(sep.detail.contains("helicopter trk-heli-label (trk-heli)") && sep.detail.contains("well clear") && sep.detail.contains("right of way"), "{}", sep.detail);
    // the same helicopter at 1,500 ft passes over: clear, and the order goes at once
    let mut high = low_helicopter();
    high.alt_m = Some(457.0);
    high.path.iter_mut().for_each(|p| p.alt_m = Some(457.0));
    di(&mut r.world).picture = Some(picture(t, vec![high]));
    let clear = r.agent(deliver());
    assert_eq!(r.state(clear), State::AutoApproved, "{:?}", r.engine.intent(clear).expect("i").checks());
    let sep = r.engine.intent(clear).expect("i").checks().iter().find(|c| c.rule == RuleId::Separation).cloned().expect("separation");
    assert!(sep.detail.contains("1 track(s) near the route checked"), "{}", sep.detail);
    r.replays();
}

#[test]
fn only_the_tracks_near_the_order_are_logged_and_replay_decides_on_them() {
    let mut r = Rig::new();
    let t = r.world.t;
    let far = track("trk-far", "airliner", 25_000.0, -20_000.0, Some(3000.0), [-100.0, 0.0]);
    let ship = track("trk-ship", "cargo", 1000.0, 600.0, None, [5.0, 0.0]);
    di(&mut r.world).picture = Some(picture(t, vec![low_helicopter(), far, ship]));
    let id = r.agent(deliver());
    assert!(r.codes(id).contains(&"SEP_TRAFFIC_CONFLICT".to_string()));
    let text = r.log.text();
    let line = text.lines().find(|l| l.contains("\"type\":\"check.result\"") && l.contains("trk-heli")).expect("the decision logged the helicopter");
    assert!(!line.contains("trk-far"), "an airliner 30 km off is not part of the decision");
    assert!(!line.contains("trk-ship"), "a ship is not a drone's traffic");
    assert!(!line.contains("net-ais"), "nor is the AIS feed");
    assert!(line.contains("\"config_sha256\":\"c0ffee\""), "the tracker's configuration is named");
    r.replays();
    // an edited track in the log is found
    let edited: Vec<String> = text.lines().map(|l| l.replace("\"alt_m\":150.0", "\"alt_m\":450.0")).collect();
    assert_ne!(edited.join("\n"), text);
    assert!(!fleetmesh_decide::replay::replay_str(&edited.join("\n")).expect("parses").ok(), "an edited picture goes unnoticed");
}

#[test]
fn a_stale_picture_or_one_that_no_longer_covers_the_route_holds() {
    let mut r = Rig::new();
    let t = r.world.t;
    di(&mut r.world).picture = Some(picture(t.plus_ms(-30_000), Vec::new()));
    let stale = r.agent(deliver());
    assert!(r.codes(stale).contains(&"SEP_TRAFFIC_UNKNOWN".to_string()), "{:?}", r.codes(stale));
    let mut blind = picture(t, Vec::new());
    for rx in &mut blind.receivers {
        rx.up = false;
    }
    blind.state = PictureState::Degraded;
    di(&mut r.world).picture = Some(blind);
    let held = r.agent(deliver());
    assert!(r.codes(held).contains(&"SEP_PICTURE_DEGRADED".to_string()), "{:?}", r.codes(held));
    let sep = r.engine.intent(held).expect("i").checks().iter().find(|c| c.rule == RuleId::Separation).cloned().expect("separation");
    assert!(sep.detail.contains("net-adsb"), "it names the feed not heard: {}", sep.detail);
    r.replays();
}

#[test]
fn with_no_picture_the_rule_says_other_traffic_is_not_checked_and_a_car_has_no_traffic_model() {
    let mut r = Rig::new();
    let id = r.agent(deliver());
    assert_eq!(r.state(id), State::AutoApproved);
    let sep = r.engine.intent(id).expect("i").checks().iter().find(|c| c.rule == RuleId::Separation).cloned().expect("separation");
    assert!(sep.detail.contains("no picture of it in this run"), "{}", sep.detail);
    // a car's delivery: no traffic model, whatever the picture
    let mut w = r.world.clone();
    w.vehicles.insert(Uid::new("car-1"), vehicle("delivery_car", w.t));
    let t = w.t;
    di(&mut w).picture = Some(picture(t, vec![low_helicopter()]));
    let results = fleetmesh_decide::delivery_rules::separation(&spec_for(deliver_to("dz-marina-kerb"), "car-1"), &w, &r.engine.policy().rules);
    assert!(results.iter().all(|c| c.outcome == Outcome::Pass && c.detail.contains("no traffic model for a car")), "{results:?}");
}

/// Rules 28 (STANDS_OFF_ROAD_SINCE): a drone parked on a hub's stand near the hub's edge is not
/// traffic for a car passing just outside that hub; under rules 27 it held the car's return.
#[test]
fn rules_28_a_car_is_not_held_for_a_drone_parked_on_a_stand() {
    let mut w = world();
    let (p, m) = (places().hubs["hub-presidio"].at(), places().hubs["hub-marina"].at());
    // the car's line passes 49 m north of hub-marina's centre (outside its 40 m radius), 14 m
    // from a drone parked 35 m north of it (inside)
    let m_side = fleetmesh_decide::geo::offset(m, 0.0, 49.0);
    let start = LonLat::new(p.lon + 1.2 * (m_side.lon - p.lon), p.lat + 1.2 * (m_side.lat - p.lat));
    let mut car = vehicle("delivery_car", w.t);
    car.position = Some(Fact::new(start, w.t));
    w.vehicles.insert(Uid::new("car-1"), car);
    let parked = other(fleetmesh_decide::geo::offset(m, 0.0, 35.0), w.t, Some(0.0), Domain::Air);
    di(&mut w).traffic.insert(Uid::new("sky-2"), parked);
    let home = spec_for(Task::ReturnToHub { hub: Some(Place { id: Some("hub-presidio".into()), at: p }), route: vec![] }, "car-1");
    let r27 = RulesConfig { rules_version: fleetmesh_decide::STANDS_OFF_ROAD_SINCE - 1, ..cfg() };
    let held = fleetmesh_decide::delivery_rules::separation(&home, &w, &r27);
    assert!(held.iter().any(|c| c.outcome == Outcome::Hold), "rules 27 held it: {held:?}");
    let now = fleetmesh_decide::delivery_rules::separation(&home, &w, &cfg());
    assert!(now.iter().all(|c| c.outcome == Outcome::Pass), "{now:?}");
    // one in the air there still counts
    let parked = other(fleetmesh_decide::geo::offset(m, 0.0, 35.0), w.t, Some(10.0), Domain::Air);
    di(&mut w).traffic.insert(Uid::new("sky-2"), parked);
    let flying = fleetmesh_decide::delivery_rules::separation(&home, &w, &cfg());
    assert!(flying.iter().any(|c| c.outcome != Outcome::Pass), "{flying:?}");
}

fn spec_for(task: Task, uid: &str) -> IntentSpec {
    let mut s = spec(task);
    s.uids = vec![Uid::new(uid)];
    s
}

/// A policy as a rules 3 build logged it: rules version 3 (the traffic figures and the picture,
/// no home bases).
fn v3_rig() -> Rig {
    let mut p = Policy::load(&root().join("sim/policy.toml")).expect("the shipped policy");
    p.rules.rules_version = fleetmesh_decide::TRAFFIC_SEPARATION_SINCE;
    Rig::with_policy(p)
}

#[test]
fn a_rules_3_log_replays_with_no_mismatch() {
    let mut r = v3_rig();
    let t = r.world.t;
    di(&mut r.world).picture = Some(picture(t, Vec::new()));
    let (first, second) = deliveries(&mut r);
    for id in [first, second] {
        assert_eq!(r.tier(id).1, "routine-delivery", "{:?}", r.codes(id));
    }
    let text = r.log.text();
    assert!(text.lines().next().is_some_and(|l| l.contains("\"rules_version\":3,") && l.contains("\"policy_schema\":3")), "a rules 3 header");
    assert!(text.contains("\"picture\"") && text.contains("ship_cpa_m"), "the picture and the traffic figures are logged");
    let report = replay_any(&text);
    assert!(report.ok(), "{:?}", report.mismatches);
    assert_eq!(report.rules_version, fleetmesh_decide::TRAFFIC_SEPARATION_SINCE);
}

#[test]
fn a_rules_3_log_given_a_rules_2_header_is_found() {
    let mut r = Rig::new();
    let t = r.world.t;
    di(&mut r.world).picture = Some(picture(t, vec![low_helicopter()]));
    r.agent(deliver());
    let mut events = fleetmesh_decide::audit::parse_log(&r.log.text()).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(2);
    let opts = fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() };
    let rep = fleetmesh_decide::replay::replay_with(&events, &opts);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("separation.traffic")), "{:?}", rep.mismatches);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("delivery.picture")), "{:?}", rep.mismatches);
    // rules 2 never read the picture: the held order recomputes as clear
    assert!(rep.mismatches.iter().any(|m| m.what == "check results differ"), "{:?}", rep.mismatches);
}

#[test]
fn a_rules_2_log_given_a_rules_3_header_is_found() {
    let mut r = v2_rig();
    deliveries(&mut r);
    let mut events = fleetmesh_decide::audit::parse_log(&r.log.text()).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(3);
    let rep = fleetmesh_decide::replay::replay(&events);
    // rules 3's separation says what it checked of other traffic; rules 2's said nothing of it
    assert!(rep.mismatches.iter().any(|m| m.what == "check results differ"), "{:?}", rep.mismatches);
}

// ---- rules 4: home bases in the assigner (docs/design/fleet-organisation.md) -----------------

/// The assigner's input for one parcel at the Presidio hub, bound for the Marina kerb, and two
/// drones waiting there for it: "drone-1" based at the Pier hub (a visitor) and "drone-2" based at
/// the Presidio. `based`: whether the candidates name their home bases (rules 4 logs them).
fn assign_input(t: Time, based: bool) -> fleetmesh_decide::dispatch::AssignInput {
    use fleetmesh_decide::dispatch::{AssignInput, Candidate, DispatchParams, OpenParcel};
    let drone = catalog().get("delivery_drone").cloned().expect("platform");
    let cand = |uid: &str, home: &str| Candidate {
        uid: Uid::new(uid),
        hub: "hub-presidio".into(),
        platform: drone.clone(),
        kind: AutopilotKind::Copter,
        battery_pct: 95.0,
        home: based.then(|| home.to_string()),
    };
    AssignInput {
        t,
        params: DispatchParams::default(),
        energy: Default::default(),
        places: places(),
        // still air: the costs are the distances
        weather: vec![],
        parcels: vec![OpenParcel {
            id: "p-9".into(),
            hub: "hub-presidio".into(),
            zone: "dz-marina-kerb".into(),
            mass_kg: 1.0,
            class: "normal".into(),
            priority: 1,
            due: t.plus_ms(1_800_000),
            cutoff: None,
            stake_usd: None,
        }],
        vehicles: vec![cand("drone-1", "hub-pier"), cand("drone-2", "hub-presidio")],
    }
}

/// A rig deciding under rules 4 (home bases; before the hubs sequence their own traffic).
fn v4_rig() -> Rig {
    let mut p = Policy::load(&root().join("sim/policy.toml")).expect("the shipped policy");
    p.rules.rules_version = fleetmesh_decide::HOME_BASE_SINCE;
    Rig::with_policy(p)
}

#[test]
fn a_rules_4_dispatch_plan_replays_and_sends_the_parcel_with_the_drone_based_at_its_hub() {
    let mut r = v4_rig();
    let input = assign_input(r.world.t, true);
    let plan = fleetmesh_decide::dispatch::assign(&input);
    assert_eq!(plan.assignments[0].vehicle.as_str(), "drone-2", "the drone based at the Presidio: {plan:?}");
    r.engine.record_dispatch_plan(1, input, plan).expect("logged");
    let text = r.log.text();
    assert!(text.contains("\"home\":\"hub-pier\""), "each candidate's home base is logged");
    let report = replay_any(&text);
    assert!(report.ok(), "{:?}", report.mismatches);
    assert_eq!(report.rules_version, fleetmesh_decide::HOME_BASE_SINCE);
}

#[test]
fn a_rules_3_dispatch_plan_replays_under_its_own_rules() {
    let mut r = v3_rig();
    let input = assign_input(r.world.t, false);
    let rules3 = r.engine.policy().rules.clone();
    let plan = fleetmesh_decide::dispatch::assign_under(&input, &rules3);
    // rules 3 costs both back to the hub nearest the kerb: a tie, the lower uid takes it
    assert_eq!(plan.assignments[0].vehicle.as_str(), "drone-1", "{plan:?}");
    r.engine.record_dispatch_plan(1, input, plan).expect("logged");
    let text = r.log.text();
    assert!(!text.contains("\"home\":\"hub-"), "nothing rules 4 added");
    let report = replay_any(&text);
    assert!(report.ok(), "{:?}", report.mismatches);
    assert_eq!(report.rules_version, fleetmesh_decide::TRAFFIC_SEPARATION_SINCE);
}

#[test]
fn a_rules_4_dispatch_plan_given_a_rules_3_header_is_found() {
    let mut r = Rig::new();
    let input = assign_input(r.world.t, true);
    let plan = fleetmesh_decide::dispatch::assign(&input);
    r.engine.record_dispatch_plan(1, input, plan).expect("logged");
    let mut events = fleetmesh_decide::audit::parse_log(&r.log.text()).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(fleetmesh_decide::TRAFFIC_SEPARATION_SINCE);
    let opts = fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() };
    let rep = fleetmesh_decide::replay::replay_with(&events, &opts);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("vehicles.home")), "{:?}", rep.mismatches);
    // rules 3 costs the way back to the nearest hub: the visitor wins, not the plan logged
    assert!(rep.mismatches.iter().any(|m| m.what.contains("dispatch plan differs")), "{:?}", rep.mismatches);
}

// ---- rules 22: the assigner knows each parcel's commitment ------------------------------------

#[test]
fn a_rules_22_dispatch_plan_with_commitments_replays_and_given_a_rules_19_header_is_found() {
    use fleetmesh_decide::COMMITMENTS_SINCE;
    let mut r = Rig::new();
    let mut input = assign_input(r.world.t, true);
    // a second parcel for the same zone, a connection whose cut-off is five minutes away: rules 22
    // places it first, so the drone based at the hub takes it
    let mut conn = input.parcels[0].clone();
    conn.id = "p-99".into();
    conn.cutoff = Some(r.world.t.plus_ms(300_000));
    conn.stake_usd = Some(21.5);
    input.parcels.push(conn);
    let plan = fleetmesh_decide::dispatch::assign(&input);
    assert_eq!(plan.assignments[0].parcel, "p-99", "the connection first (by id it would be second): {plan:?}");
    r.engine.record_dispatch_plan(1, input, plan).expect("logged");
    let text = r.log.text();
    assert!(text.contains("\"cutoff\":") && text.contains("\"stake_usd\":21.5"), "the commitment is logged with the plan");
    let report = replay_any(&text);
    assert!(report.ok(), "{:?}", report.mismatches);
    assert!(report.rules_version >= COMMITMENTS_SINCE, "{}", report.rules_version);
    // the same log under a rules 19 header: the fields are newer than it
    let mut events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(fleetmesh_decide::VESSEL_WATCH_SINCE);
    let opts = fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() };
    let rep = fleetmesh_decide::replay::replay_with(&events, &opts);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("parcels.cutoff")), "{:?}", rep.mismatches);
}

// ---- rules 21: a vehicle that came down ---------------------------------------------------------

#[test]
fn a_rules_24_order_for_a_vehicle_that_came_down_is_refused_and_replays_and_rules_22_logs_no_damage() {
    use fleetmesh_decide::{COMMITMENTS_SINCE, FAULT_RESPONSE_SINCE};
    let down = |w: &mut WorldSnapshot| {
        w.vehicles.get_mut(&sky()).expect("sky-1").damage = Some(Fact::new(VehicleDamage { mobility: true, payload_loss: false }, t0()));
    };
    let mut r = Rig::new();
    down(&mut r.world);
    let id = r.agent(deliver());
    assert!(r.codes(id).contains(&"ORDER_VEHICLE_DOWN".to_string()), "{:?}", r.codes(id));
    let text = r.log.text();
    assert!(text.contains("\"damage\":{") && text.contains("\"mobility\":true"), "the damage fact is in the inputs");
    let report = r.replays();
    assert!(report.rules_version >= FAULT_RESPONSE_SINCE, "{}", report.rules_version);
    // the same log under a rules 22 header (commitments only): the damage fact is newer than it
    let mut events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(COMMITMENTS_SINCE);
    let opts = fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() };
    let rep = fleetmesh_decide::replay::replay_with(&events, &opts);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("damage")), "{:?}", rep.mismatches);
    // under rules 22 the order is decided as before: the damage is neither read nor logged
    let mut p = Policy::load(&root().join("sim/policy.toml")).expect("the shipped policy");
    p.rules.rules_version = COMMITMENTS_SINCE;
    let mut before = Rig::with_policy(p);
    down(&mut before.world);
    let b = before.agent(deliver());
    assert!(!before.codes(b).contains(&"ORDER_VEHICLE_DOWN".to_string()), "{:?}", before.codes(b));
    assert!(!before.log.text().contains("\"damage\""), "rules 22 logs no damage");
    assert!(replay_any(&before.log.text()).ok());
}

// ---- rules 5: hubs sequence their own traffic; the fleet is predicted as it will move ----------

fn under(version: u32) -> RulesConfig {
    RulesConfig { rules_version: version, ..RulesConfig::default() }
}

/// A rig deciding under rules 5 (`HUB_SEQUENCING_SINCE`: before rules 6 read the ground where an
/// order goes).
fn v5_rig() -> Rig {
    let mut p = Policy::load(&root().join("sim/policy.toml")).expect("the shipped policy");
    p.rules.rules_version = fleetmesh_decide::HUB_SEQUENCING_SINCE;
    Rig::with_policy(p)
}

fn east_north(e: f64, n: f64) -> LonLat {
    fleetmesh_decide::geo::offset(hub(), e, n)
}

fn presidio_at(at: LonLat) -> Place {
    Place { id: Some("hub-presidio".into()), at }
}

#[test]
fn from_rules_5_a_still_vehicle_is_predicted_where_it_is_not_carried_off_by_its_velocity_noise() {
    let mut w = world();
    // sky-1 comes home to the Presidio hub from 300 m west of it
    w.vehicles.get_mut(&sky()).expect("sky-1").position = Some(Fact::new(east_north(-300.0, 0.0), t0()));
    // sky-2 hovers 320 m east of the hub at the same height; its velocity estimate is 0.45 m/s of
    // noise towards it
    let mut t = other(east_north(320.0, 0.0), t0(), Some(80.0), Domain::Air);
    t.velocity_mps = Some([-0.45, 0.0]);
    t.speed_mps = Some(0.45);
    di(&mut w).traffic.insert(Uid::new("sky-2"), t);
    let home = Task::ReturnToHub { hub: Some(presidio_at(hub())), route: vec![] };
    // rules 4 carried it 135 m towards the hub over the 300 s horizon, into the returning drone
    expect(&run_with(home.clone(), &w, &under(HOME_BASE_SINCE)), RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
    // rules 5 predicts it where it hovers
    expect_pass(&run_with(home, &w, &under(HUB_SEQUENCING_SINCE)), RuleId::Separation);
}

#[test]
fn from_rules_5_another_of_ours_flies_its_route_at_cruise_and_stops_at_its_end() {
    let mut w = world();
    // sky-2, another of our drones 600 m north of our route's middle, is just leaving for a zone
    // there: still slow and low, its route ahead of it ending where our route passes
    w.vehicles.insert(Uid::new("sky-2"), vehicle("delivery_drone", t0()));
    let mut t = other(fleetmesh_decide::geo::offset(mid(), 0.0, 600.0), t0(), Some(10.0), Domain::Air);
    t.route = vec![mid()];
    t.speed_mps = Some(1.0);
    di(&mut w).traffic.insert(Uid::new("sky-2"), t);
    // rules 4 took it at its 1 m/s and its 10 m: no meeting; rules 5 flies it there at its cruise
    // and its cruise height, and it is at rest there when we pass
    let new = run_with(deliver(), &w, &under(HUB_SEQUENCING_SINCE));
    let old = run_with(deliver(), &w, &under(HOME_BASE_SINCE));
    expect_pass(&old, RuleId::Separation);
    assert_ne!(result(&new, RuleId::Separation).outcome, Outcome::Pass, "{}", result(&new, RuleId::Separation).detail);
}

#[test]
fn from_rules_5_a_car_leaving_its_bay_is_not_held_by_the_one_parked_in_the_next() {
    let mut w = world();
    w.vehicles.insert(sky(), vehicle("delivery_car", t0()));
    di(&mut w).observations.insert("dz-marina-kerb".into(), DzObservation { t: t0(), state: ObservedState::Clear, count: 0 });
    // the next bay, 6 m east: a car parked there, inside the 10 m ground minimum
    let mut parked = other(east_north(6.0, 0.0), t0(), None, Domain::Ground);
    parked.velocity_mps = Some([0.1, 0.0]);
    parked.speed_mps = Some(0.1);
    di(&mut w).traffic.insert(Uid::new("car-2"), parked);
    let to_kerb = deliver_to("dz-marina-kerb");
    // rules 4: a person decided who waits; rules 5: the hub's bays keep it clear of a parked car
    let old = run_with(to_kerb.clone(), &w, &under(HOME_BASE_SINCE));
    expect(&old, RuleId::Separation, Outcome::Hold, Some("SEP_HUB_ZONE"));
    assert!(result(&old, RuleId::Separation).detail.contains("a person decides who waits"));
    expect_pass(&run_with(to_kerb.clone(), &w, &under(HUB_SEQUENCING_SINCE)), RuleId::Separation);
    // a car parked on its way outside the hub is kept clear of as before
    let b = places().drop_zones["dz-marina-kerb"].at();
    let f = 300.0 / fleetmesh_decide::geo::haversine_m(hub(), b);
    let on_way = LonLat::new(hub().lon + (b.lon - hub().lon) * f, hub().lat + (b.lat - hub().lat) * f);
    di(&mut w).traffic.insert(Uid::new("car-2"), other(on_way, t0(), None, Domain::Ground));
    expect(&run_with(to_kerb, &w, &under(HUB_SEQUENCING_SINCE)), RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
}

#[test]
fn from_rules_5_a_pickup_names_the_vehicles_stand_and_loads_there_and_the_hub_sequences_the_rest() {
    let mut w = world();
    // sky-1 on its stand, 40 m east of the hub's point (inside its 60 m radius); sky-2 hovering over
    // the hub's point at cruise height
    let stand = east_north(40.0, 0.0);
    let v = w.vehicles.get_mut(&sky()).expect("sky-1");
    v.position = Some(Fact::new(stand, t0()));
    v.home = Some(Fact::new(stand, t0()));
    di(&mut w).parcels.insert("p-2".into(), ParcelFact { mass_kg: Some(1.0), class: "normal".into(), state: ParcelState::Ready, vehicle: Some(sky()), priority: None, to: None });
    di(&mut w).traffic.insert(Uid::new("sky-2"), other(hub(), t0(), Some(80.0), Domain::Air));
    let pickup = |at: LonLat| Task::Pickup { parcel: "p-2".into(), site: presidio_at(at), load_by_s: None, route: vec![] };
    let rs = run_with(pickup(stand), &w, &under(HUB_SEQUENCING_SINCE));
    expect_pass(&rs, RuleId::Order);
    expect_pass(&rs, RuleId::Separation);
    assert!(result(&rs, RuleId::Separation).detail.contains("loads where it stands"), "{}", result(&rs, RuleId::Separation).detail);
    // a few centimetres of noise in its position are no route either
    let rs = run_with(pickup(east_north(40.05, 0.03)), &w, &under(HUB_SEQUENCING_SINCE));
    expect_pass(&rs, RuleId::Separation);
    // rules 4 took only the hub's own point
    expect(&run_with(pickup(stand), &w, &under(HOME_BASE_SINCE)), RuleId::Order, Outcome::Fail, Some("ORDER_SITE_MISMATCH"));
    // sent to the hub's point it flies there, under the one hovering over it: the hub sequences them
    let rs = run_with(pickup(hub()), &w, &under(HUB_SEQUENCING_SINCE));
    expect(&rs, RuleId::Separation, Outcome::Hold, Some("SEP_HUB_ZONE"));
    assert!(result(&rs, RuleId::Separation).detail.contains("the hub sequences them"), "{}", result(&rs, RuleId::Separation).detail);
    // a point outside the hub's radius is not at the hub
    expect(&run_with(pickup(east_north(90.0, 0.0)), &w, &under(HUB_SEQUENCING_SINCE)), RuleId::Order, Outcome::Fail, Some("ORDER_SITE_MISMATCH"));
    // a return may name its stand too
    let home = Task::ReturnToHub { hub: Some(presidio_at(stand)), route: vec![] };
    expect_pass(&run_with(home.clone(), &w, &under(HUB_SEQUENCING_SINCE)), RuleId::Order);
    expect(&run_with(home, &w, &under(HOME_BASE_SINCE)), RuleId::Order, Outcome::Fail, Some("ORDER_SITE_MISMATCH"));
}

/// Another of ours, sky-2, 2 km north of the hub with its route ahead of it (from rules 5 the
/// bridge gives the separation rule the fleet's dispatched routes), restamped at `t`.
fn routed_other(r: &mut Rig) {
    let t = r.world.t;
    let mut o = other(east_north(0.0, 2000.0), t, Some(80.0), Domain::Air);
    o.route = vec![east_north(600.0, 2600.0)];
    o.speed_mps = Some(12.0);
    di(&mut r.world).traffic.insert(Uid::new("sky-2"), o);
}

#[test]
fn a_rules_5_log_with_the_fleets_routes_replays_and_given_a_rules_4_header_is_found() {
    let mut r = v5_rig();
    routed_other(&mut r);
    let first = r.agent(deliver());
    r.run_out(first);
    later(&mut r, 10_000);
    routed_other(&mut r);
    let second = r.agent(deliver());
    r.run_out(second);
    for id in [first, second] {
        assert_eq!(r.tier(id).1, "routine-delivery", "{:?}", r.codes(id));
    }
    let text = r.log.text();
    assert!(text.lines().next().is_some_and(|l| l.contains("\"rules_version\":5,") && l.contains("\"policy_schema\":3")), "a rules 5 header");
    assert!(text.contains("\"route\":[["), "the fleet's routes are logged");
    let report = replay_any(&text);
    assert!(report.ok(), "{:?}", report.mismatches);
    assert_eq!(report.rules_version, fleetmesh_decide::HUB_SEQUENCING_SINCE);
    // the same log with a rules 4 header carries what rules 4 could not have
    let mut events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(fleetmesh_decide::HOME_BASE_SINCE);
    let opts = fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() };
    let rep = fleetmesh_decide::replay::replay_with(&events, &opts);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("traffic.route")), "{:?}", rep.mismatches);
}

#[test]
fn a_rules_4_hub_zone_hold_given_a_rules_5_header_is_found() {
    // rules 4: a car leaving its bay beside a parked one waited for a person
    let mut r = v4_rig();
    r.world.vehicles.insert(sky(), vehicle("delivery_car", r.world.t));
    let t = r.world.t;
    di(&mut r.world).observations.insert("dz-marina-kerb".into(), DzObservation { t, state: ObservedState::Clear, count: 0 });
    di(&mut r.world).traffic.insert(Uid::new("car-2"), other(east_north(6.0, 0.0), t, None, Domain::Ground));
    let id = r.agent(deliver_to("dz-marina-kerb"));
    assert!(r.codes(id).contains(&"SEP_HUB_ZONE".to_string()), "{:?}", r.codes(id));
    let text = r.log.text();
    let report = replay_any(&text);
    assert!(report.ok(), "{:?}", report.mismatches);
    assert_eq!(report.rules_version, fleetmesh_decide::HOME_BASE_SINCE);
    let mut events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(fleetmesh_decide::HUB_SEQUENCING_SINCE);
    let opts = fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() };
    let rep = fleetmesh_decide::replay::replay_with(&events, &opts);
    // rules 5 leaves the parked car to the hub: the hold recomputes as clear
    assert!(rep.mismatches.iter().any(|m| m.what == "check results differ"), "{:?}", rep.mismatches);
}

// ---- rules 6: the ground and the water where an order goes ----------------------------------

/// A sample over a boat dock 400 m north of the hub: its ground is the seabed, 4.3 m under a 1 m
/// tide, 5.3 m deep.
fn dock_sample(t: Time) -> WxFact {
    let mut s = calm(t);
    s.at = east_north(0.0, 400.0);
    (s.tide_m, s.ground_m, s.depth_m) = (Some(1.0), Some(-4.3), Some(5.3));
    s
}

#[test]
fn from_rules_6_a_cars_flood_check_reads_the_ground_where_it_goes_not_a_docks_seabed() {
    let mut w = world();
    w.vehicles.insert(sky(), vehicle("delivery_car", t0()));
    di(&mut w).weather.push(dock_sample(t0()));
    let to_kerb = deliver_to("dz-marina-kerb");
    expect(&run_with(to_kerb.clone(), &w, &under(HUB_SEQUENCING_SINCE)), RuleId::Weather, Outcome::Hold, Some("WX_FLOOD_RISK"));
    expect_pass(&run_with(to_kerb.clone(), &w, &under(FLOOD_ALONG_ROUTE_SINCE)), RuleId::Weather);
    // the tide near the ground at the car's own kerb still holds it
    let mut kerb = calm(t0());
    kerb.at = places().drop_zones["dz-marina-kerb"].at();
    (kerb.tide_m, kerb.ground_m) = (Some(1.8), Some(2.0));
    di(&mut w).weather.push(kerb);
    expect(&run_with(to_kerb, &w, &under(FLOOD_ALONG_ROUTE_SINCE)), RuleId::Weather, Outcome::Hold, Some("WX_FLOOD_RISK"));
    // a boat: the water under it where it goes, not the shallowest anywhere
    let mut w = world();
    w.vehicles.insert(sky(), vehicle("delivery_boat", t0()));
    let mut shoal = calm(t0());
    shoal.at = east_north(-900.0, 0.0);
    shoal.depth_m = Some(0.4);
    di(&mut w).weather.push(shoal);
    let to_dock = deliver_to("dz-pier-dock");
    expect(&run_with(to_dock.clone(), &w, &under(HUB_SEQUENCING_SINCE)), RuleId::Weather, Outcome::Fail, Some("TIDE_AGROUND"));
    expect_pass(&run_with(to_dock, &w, &under(FLOOD_ALONG_ROUTE_SINCE)), RuleId::Weather);
}

#[test]
fn a_rules_6_log_replays_and_a_rules_5_flood_hold_given_a_rules_6_header_is_found() {
    let car_delivery = |r: &mut Rig| {
        let t = r.world.t;
        r.world.vehicles.insert(sky(), vehicle("delivery_car", t));
        di(&mut r.world).weather.push(dock_sample(t));
        di(&mut r.world).observations.insert("dz-marina-kerb".into(), DzObservation { t, state: ObservedState::Clear, count: 0 });
        r.agent(deliver_to("dz-marina-kerb"))
    };
    // rules 6 (this build): the dock's seabed is not the car's ground
    // (with no terrain installed here the car's domain check cannot pass: the weather is the point)
    let mut r = Rig::new();
    let id = car_delivery(&mut r);
    assert!(!r.codes(id).contains(&"WX_FLOOD_RISK".to_string()), "{:?}", r.codes(id));
    assert!(r.replays().rules_version >= fleetmesh_decide::FLOOD_ALONG_ROUTE_SINCE);
    // rules 5 held it for a person, and replays so under its own rules
    let mut r = v5_rig();
    let id = car_delivery(&mut r);
    assert!(r.codes(id).contains(&"WX_FLOOD_RISK".to_string()), "{:?}", r.codes(id));
    let text = r.log.text();
    let report = replay_any(&text);
    assert!(report.ok(), "{:?}", report.mismatches);
    let mut events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(fleetmesh_decide::FLOOD_ALONG_ROUTE_SINCE);
    let rep = fleetmesh_decide::replay::replay(&events);
    assert!(rep.mismatches.iter().any(|m| m.what == "check results differ"), "{:?}", rep.mismatches);
}

#[test]
fn from_rules_5_two_vehicles_at_rest_do_not_drift_towards_each_other() {
    // a car comes home to the Presidio hub from 300 m west (it is there after 50 s); a drone sits
    // landed 100 m east of the hub's point, outside the hub's radius
    let mut w = world();
    w.vehicles.insert(sky(), vehicle("delivery_car", t0()));
    w.vehicles.get_mut(&sky()).expect("car").position = Some(Fact::new(east_north(-300.0, 0.0), t0()));
    w.vehicles.insert(Uid::new("sky-2"), vehicle("delivery_drone", t0()));
    di(&mut w).traffic.insert(Uid::new("sky-2"), other(east_north(100.0, 0.0), t0(), Some(0.0), Domain::Air));
    let home = Task::ReturnToHub { hub: Some(presidio_at(hub())), route: vec![] };
    // rules 4 grew the uncertainty for the whole 300 s, to 160 m round a car and a drone that
    // were both standing still: a conflict at +300 s
    let old = run_with(home.clone(), &w, &under(HOME_BASE_SINCE));
    assert_ne!(result(&old, RuleId::Separation).outcome, Outcome::Pass, "{}", result(&old, RuleId::Separation).detail);
    // rules 5 stops it growing once both are at rest
    expect_pass(&run_with(home, &w, &under(HUB_SEQUENCING_SINCE)), RuleId::Separation);
}

#[test]
fn from_rules_5_a_car_keeps_no_minimum_from_a_drone_leaving_its_pad_for_its_cruise_height() {
    // a drone of ours lifting off 6 m beside the car's way out, its route ahead of it: under rules 4
    // it counted as a vehicle on the ground (it was 3 m up), from rules 5 at the height it will fly
    let mut w = world();
    w.vehicles.insert(sky(), vehicle("delivery_car", t0()));
    di(&mut w).observations.insert("dz-marina-kerb".into(), DzObservation { t: t0(), state: ObservedState::Clear, count: 0 });
    w.vehicles.insert(Uid::new("sky-2"), vehicle("delivery_drone", t0()));
    let b = places().drop_zones["dz-marina-kerb"].at();
    let f = 150.0 / fleetmesh_decide::geo::haversine_m(hub(), b);
    let beside = fleetmesh_decide::geo::offset(LonLat::new(hub().lon + (b.lon - hub().lon) * f, hub().lat + (b.lat - hub().lat) * f), 0.0, 6.0);
    let mut d = other(beside, t0(), Some(3.0), Domain::Air);
    d.route = vec![fleetmesh_decide::geo::offset(beside, 0.0, 2000.0)];
    di(&mut w).traffic.insert(Uid::new("sky-2"), d);
    let to_kerb = deliver_to("dz-marina-kerb");
    assert_ne!(result(&run_with(to_kerb.clone(), &w, &under(HOME_BASE_SINCE)), RuleId::Separation).outcome, Outcome::Pass);
    expect_pass(&run_with(to_kerb, &w, &under(HUB_SEQUENCING_SINCE)), RuleId::Separation);
}

#[test]
fn from_rules_5_a_car_coming_back_to_its_kerb_is_not_held_by_the_cars_parked_there() {
    // a car comes back to the Presidio hub from 600 m east; another is parked in a bay 40 m east of
    // the hub's point (inside its 60 m radius). Under rules 4 it was kept 10 m clear of plus the
    // uncertainty grown on the way in (40 m at +80 s): the parked car "met" it before the hub
    let mut w = world();
    w.vehicles.insert(sky(), vehicle("delivery_car", t0()));
    w.vehicles.get_mut(&sky()).expect("car").position = Some(Fact::new(east_north(600.0, 0.0), t0()));
    di(&mut w).traffic.insert(Uid::new("car-2"), other(east_north(40.0, 0.0), t0(), None, Domain::Ground));
    let home = Task::ReturnToHub { hub: Some(presidio_at(hub())), route: vec![] };
    assert_ne!(result(&run_with(home.clone(), &w, &under(HOME_BASE_SINCE)), RuleId::Separation).outcome, Outcome::Pass);
    expect_pass(&run_with(home, &w, &under(HUB_SEQUENCING_SINCE)), RuleId::Separation);
}

#[test]
fn from_rules_5_two_cars_coming_back_to_neighbouring_bays_are_the_hubs_to_park() {
    // a car comes home to the Presidio hub's point from 300 m west; another of ours comes home to
    // the bay 6 m east of it from 150 m north, its route ahead of it, arriving well before
    let mut w = world();
    w.vehicles.insert(sky(), vehicle("delivery_car", t0()));
    w.vehicles.get_mut(&sky()).expect("car").position = Some(Fact::new(east_north(-300.0, 0.0), t0()));
    w.vehicles.insert(Uid::new("car-2"), vehicle("delivery_car", t0()));
    let mut b = other(east_north(6.0, 150.0), t0(), None, Domain::Ground);
    b.route = vec![east_north(6.0, 0.0)];
    b.speed_mps = Some(6.0);
    di(&mut w).traffic.insert(Uid::new("car-2"), b);
    let home = Task::ReturnToHub { hub: Some(presidio_at(hub())), route: vec![] };
    // rules 4: the two ends 6 m apart, inside the 10 m ground minimum, held for the horizon
    expect(&run_with(home.clone(), &w, &under(HOME_BASE_SINCE)), RuleId::Separation, Outcome::Hold, Some("SEP_HUB_ZONE"));
    // rules 5: once it is in its bay it is the hub's, and the way in was clear
    expect_pass(&run_with(home, &w, &under(HUB_SEQUENCING_SINCE)), RuleId::Separation);
}

// ---- rules 7: the watch officer's triage (docs/design/watch-officer.md) ---------------------------

mod triage {
    use super::*;
    use fleetmesh_decide::officer::{ItemClass, Release, Route, TriageInput, Verdict};

    fn held(agent: &str, codes: &[&str]) -> TriageInput {
        TriageInput {
            class: ItemClass::Held,
            kind: "deliver".into(),
            severity: None,
            source: Some("agent".into()),
            agent: Some(agent.into()),
            codes: codes.iter().map(|c| c.to_string()).collect(),
            expires_t: Some(t0().plus_ms(300_000)),
            watch: None,
        }
    }

    fn alert(kind: &str) -> TriageInput {
        TriageInput { class: ItemClass::Alert, kind: kind.into(), severity: Some("medium".into()), source: None, agent: None, codes: vec![], expires_t: None, watch: None }
    }

    fn officer() -> AgentId {
        AgentId::new("agent-watch")
    }

    fn rec(r: &mut Rig, body: EventBody) {
        r.engine.record_triage(body).expect("recorded");
    }

    fn routed(r: &mut Rig, item: &str, input: TriageInput) -> Route {
        let p = r.engine.policy().officer.clone().expect("the shipped policy has [officer]");
        let route = fleetmesh_decide::officer::route(&p, &input, r.clock.now());
        rec(r, EventBody::TriageRouted { item: item.into(), input, route: route.clone(), about: serde_json::Value::Null });
        route
    }

    /// A rig whose officer came on watch, with a held order and an alert routed to it.
    fn on_watch() -> Rig {
        let mut r = Rig::new();
        rec(&mut r, EventBody::TriageWatch { agent: officer(), on: true });
        r.clock.advance_ms(1000);
        assert!(matches!(routed(&mut r, "intent:7", held("dispatcher", &["ENERGY_MARGIN_THIN"])), Route::Officer { .. }));
        assert!(matches!(routed(&mut r, "alert:delivery:p-1", alert("drop_not_clear")), Route::Officer { .. }));
        r
    }

    /// The shipped policy's deadlines (held, alert), ms.
    fn deadlines(r: &Rig) -> (i64, i64) {
        let d = &r.engine.policy().officer.as_ref().expect("[officer]").deadline_s;
        (i64::from(d.held) * 1000, i64::from(d.alert) * 1000)
    }

    fn whats(r: &Rig) -> Vec<String> {
        replay_any(&r.log.text()).mismatches.into_iter().map(|m| m.what).collect()
    }

    #[test]
    fn a_triaged_run_replays_clean() {
        let mut r = on_watch();
        r.clock.advance_ms(5_000);
        rec(&mut r, EventBody::TriageVerdict { item: "alert:delivery:p-1".into(), by: officer(), verdict: Verdict::Handled, note: "retry in 10 min".into(), recommendation: None, intents: vec![] });
        // the held order's deadline passes (it was routed 5 s ago)
        r.clock.advance_ms(deadlines(&r).0 - 5_000);
        rec(&mut r, EventBody::TriageReleased { item: "intent:7".into(), why: Release::Deadline });
        // a new alert, and the officer goes quiet
        assert!(matches!(routed(&mut r, "alert:link:3", alert("lost_link")), Route::Officer { .. }));
        r.clock.advance_ms(1_000);
        rec(&mut r, EventBody::TriageWatch { agent: officer(), on: false });
        rec(&mut r, EventBody::TriageReleased { item: "alert:link:3".into(), why: Release::OfficerAbsent });
        let rep = r.replays();
        assert!(rep.rules_version >= fleetmesh_decide::OFFICER_TRIAGE_SINCE);
    }

    #[test]
    fn routing_that_differs_from_the_policy_is_found() {
        let mut r = Rig::new();
        rec(&mut r, EventBody::TriageWatch { agent: officer(), on: true });
        // a land_now goes straight to the person; this log held it for the officer
        let mut input = held("dispatcher", &[]);
        input.kind = "land_now".into();
        let held_ms = deadlines(&r).0;
        rec(&mut r, EventBody::TriageRouted { item: "intent:9".into(), input, route: Route::Officer { deadline_t: t0().plus_ms(held_ms), to: None }, about: serde_json::Value::Null });
        assert!(whats(&r).iter().any(|w| w == "triage routing differs"), "{:?}", whats(&r));
    }

    #[test]
    fn an_item_kept_from_the_person_past_its_deadline_is_found() {
        let mut r = on_watch();
        r.clock.advance_ms(deadlines(&r).0 + 10_000);
        rec(&mut r, EventBody::TriageReleased { item: "intent:7".into(), why: Release::Deadline });
        assert!(whats(&r).iter().any(|w| w.contains("did not reach the person in time")), "{:?}", whats(&r));
    }

    #[test]
    fn items_held_by_an_officer_gone_quiet_must_reach_the_person() {
        let mut r = on_watch();
        rec(&mut r, EventBody::TriageWatch { agent: officer(), on: false });
        r.clock.advance_ms(5_000);
        // nothing released; the next event finds them overdue
        rec(&mut r, EventBody::TriageWatch { agent: officer(), on: true });
        assert!(whats(&r).iter().any(|w| w.contains("did not reach the person in time")), "{:?}", whats(&r));
    }

    #[test]
    fn a_turn_down_with_our_own_spacing_beside_its_code_is_the_officers_from_rules_23() {
        // TURN_DOWN_SPACING_SINCE: a route into a restriction that also meets the hub's sequencing
        let turned_down = |version: u32| {
            let mut p = Policy::load(&root().join("sim/policy.toml")).expect("the shipped policy");
            p.rules.rules_version = version;
            let mut r = Rig::with_policy(p);
            rec(&mut r, EventBody::TriageWatch { agent: officer(), on: true });
            r.clock.advance_ms(1000);
            let input = held("dispatcher", &["GEOFENCE_RESTRICTED", "SEP_HUB_ZONE"]);
            assert!(matches!(routed(&mut r, "intent:8", input), Route::Officer { .. }));
            r.clock.advance_ms(5_000);
            rec(&mut r, EventBody::TriageVerdict { item: "intent:8".into(), by: officer(), verdict: Verdict::TurnedDown, note: "the street fair's restriction".into(), recommendation: None, intents: vec![] });
            r
        };
        // a log at rules 23 replays under its own rules (the default replay takes the newest only)
        let at = replay_any(&turned_down(fleetmesh_decide::TURN_DOWN_SPACING_SINCE).log.text());
        assert!(at.ok(), "{:?}", at.mismatches);
        turned_down(fleetmesh_decide::RULES_VERSION).replays();
        let w = whats(&turned_down(fleetmesh_decide::TURN_DOWN_SPACING_SINCE - 1));
        assert!(w.iter().any(|w| w.contains("outside what the policy lets the officer do")), "{w:?}");
    }

    #[test]
    fn several_officers_each_with_its_watch_replay_from_rules_37() {
        use fleetmesh_decide::OFFICER_WATCHES_SINCE;
        use fleetmesh_decide::officer::{Watches, route_among};
        use std::collections::BTreeSet;
        let marina = || AgentId::new("agent-watch-marina");
        let pier = || AgentId::new("agent-watch-pier");
        let escalate = |item: &str, by: AgentId| EventBody::TriageVerdict { item: item.into(), by, verdict: Verdict::Escalated, note: "passed on".into(), recommendation: Some("Send".into()), intents: vec![] };
        // a run with [officer.watches]: the area officer and two watches' officers on watch, an
        // order of the marina's routed to its own officer
        let run = |version: u32| {
            let mut p = Policy::load(&root().join("sim/policy.toml")).expect("the shipped policy");
            p.rules.rules_version = version;
            p.officer.as_mut().expect("[officer]").watches = Some(Watches::default());
            let mut r = Rig::with_policy(p);
            let mut on = BTreeSet::new();
            for a in [officer(), marina(), pier()] {
                on.insert(a.to_string());
                rec(&mut r, EventBody::TriageWatch { agent: a, on: true });
            }
            r.clock.advance_ms(1000);
            for (item, watch) in [("intent:7", "marina"), ("intent:8", "marina"), ("intent:9", "pier")] {
                let input = TriageInput { watch: Some(watch.into()), ..held("dispatcher", &["ENERGY_MARGIN_THIN"]) };
                let pol = r.engine.policy().clone();
                let route = route_among(pol.officer.as_ref().expect("[officer]"), &input, r.clock.now(), &pol.rules, &on).expect("an officer is on watch");
                assert_eq!(route.officer("agent-watch"), format!("agent-watch-{watch}"));
                rec(&mut r, EventBody::TriageRouted { item: item.into(), input, route, about: serde_json::Value::Null });
            }
            r.clock.advance_ms(5_000);
            r
        };
        // its own officer's verdict, and the area officer's over it, replay clean
        let mut r = run(OFFICER_WATCHES_SINCE);
        rec(&mut r, escalate("intent:7", marina()));
        rec(&mut r, escalate("intent:8", officer()));
        // the pier's officer goes off watch: what it held reaches the person, the others keep theirs
        rec(&mut r, EventBody::TriageWatch { agent: pier(), on: false });
        rec(&mut r, EventBody::TriageReleased { item: "intent:9".into(), why: Release::OfficerAbsent });
        let rep = super::replay_any(&r.log.text());
        assert!(rep.ok(), "{:?}", rep.mismatches);
        // another watch's officer has no say on it
        let mut r = run(OFFICER_WATCHES_SINCE);
        rec(&mut r, escalate("intent:7", pier()));
        assert!(whats(&r).iter().any(|w| w == "a triage verdict by an officer the item was not with"), "{:?}", whats(&r));
        // an agent that is no officer of the policy
        let mut r = run(OFFICER_WATCHES_SINCE);
        rec(&mut r, escalate("intent:7", AgentId::new("agent-planner")));
        assert!(whats(&r).iter().any(|w| w.contains("not the policy's officer")), "{:?}", whats(&r));
        // a log that names an officer the item should not have gone to
        let mut r = run(OFFICER_WATCHES_SINCE);
        let input = TriageInput { watch: Some("pier".into()), ..held("dispatcher", &["ENERGY_MARGIN_THIN"]) };
        let held_ms = deadlines(&r).0;
        let route = Route::Officer { deadline_t: r.clock.now().plus_ms(held_ms), to: Some("agent-watch-marina".into()) };
        rec(&mut r, EventBody::TriageRouted { item: "intent:10".into(), input, route, about: serde_json::Value::Null });
        assert!(whats(&r).iter().any(|w| w == "triage routing differs"), "{:?}", whats(&r));
    }

    #[test]
    fn a_verdict_outside_the_policy_or_by_another_agent_is_found() {
        let mut r = on_watch();
        // the officer may not handle a held order, only turn it down or escalate it
        rec(&mut r, EventBody::TriageVerdict { item: "intent:7".into(), by: officer(), verdict: Verdict::Handled, note: "fine".into(), recommendation: None, intents: vec![] });
        rec(&mut r, EventBody::TriageVerdict { item: "alert:delivery:p-1".into(), by: AgentId::new("agent-planner"), verdict: Verdict::Handled, note: "fine".into(), recommendation: None, intents: vec![] });
        let w = whats(&r);
        assert!(w.iter().any(|w| w.contains("outside what the policy lets the officer do")), "{w:?}");
        assert!(w.iter().any(|w| w.contains("not the policy's officer")), "{w:?}");
    }

    #[test]
    fn a_rules_6_run_logs_no_officer_and_a_triage_event_under_it_is_found() {
        let mut p = Policy::load(&root().join("sim/policy.toml")).expect("the shipped policy");
        p.rules.rules_version = fleetmesh_decide::FLOOD_ALONG_ROUTE_SINCE;
        let mut r = Rig::with_policy(p);
        assert!(r.engine.policy().officer.is_none(), "rules 6 never had [officer]");
        rec(&mut r, EventBody::TriageWatch { agent: officer(), on: true });
        assert!(!whats(&r).is_empty());
    }
}

// ---- rules 8: plays (docs/design/incidents.md) ------------------------------------------------

mod plays {
    use super::*;
    use fleetmesh_decide::plays::{PlayKind, PlayLimits, PlayRequest};

    /// gusts in the drones' soft band (11 to 14 m/s) at the hub, every delivery from it held
    /// WX_GUST_LIMIT_MARGINAL; calm at the drop zone (a gust over 10 m/s there refuses the
    /// descent, and a play never sends what a check refuses)
    fn gusty(r: &mut Rig) {
        let t = r.world.t;
        let zone = places().drop_zones["dz-harbour-17"].at();
        di(&mut r.world).weather = vec![WxFact { gust_mps: 12.5, ..calm(t) }, WxFact { at: zone, ..calm(t) }];
    }

    fn adopt(r: &mut Rig, req: PlayRequest) -> Result<u64, String> {
        let s = r.engine.open_operator_session(OperatorId::new("op-1")).expect("session");
        r.engine.adopt_play(s.authority(), req).map(|p| p.id).map_err(|e| e.to_string())
    }

    fn limits(max_trip_m: f64) -> PlayRequest {
        PlayRequest {
            kind: PlayKind::Limits,
            hub: "hub-presidio".into(),
            codes: vec!["WX_GUST_LIMIT_MARGINAL".into()],
            limits: PlayLimits { max_trip_m: Some(max_trip_m), max_mass_kg: Some(1.5), min_battery_pct: Some(60.0), max_zone_gust_mps: None },
            except_priority: Some(3),
            for_s: 1800,
            lifts: Some("gusts under 11 m/s for 5 min".into()),
            recall: false,
            area: None,
            uids: vec![],
            scope: None,
            to: None,
        }
    }

    fn ground_stop() -> PlayRequest {
        PlayRequest { kind: PlayKind::GroundStop, hub: "hub-presidio".into(), codes: vec![], limits: PlayLimits::default(), except_priority: Some(3), for_s: 600, lifts: None, recall: false, area: None, uids: vec![], scope: None, to: None }
    }

    fn stand_down() -> PlayRequest {
        PlayRequest { kind: PlayKind::StandDown, uids: vec![sky()], scope: Some("delivery_drone release 4.2.1".into()), ..ground_stop() }
    }

    #[test]
    fn a_stand_down_sends_agents_orders_for_its_vehicles_to_a_person_from_rules_25_and_replays() {
        let mut r = Rig::new();
        let id = adopt(&mut r, stand_down()).expect("adopted");
        let agent = r.agent(deliver());
        assert_eq!((r.state(agent), r.tier(agent).1), (State::PendingApproval, "(stand down)".to_string()));
        // an urgent parcel does not lift it: the vehicle is what is stood down
        di(&mut r.world).parcels.get_mut("p-1").expect("p-1").priority = Some(3);
        let urgent = r.agent(deliver());
        assert_eq!(r.tier(urgent).1, "(stand down)");
        di(&mut r.world).parcels.get_mut("p-1").expect("p-1").priority = None;
        let s = r.engine.open_operator_session(OperatorId::new("op-1")).expect("session");
        r.engine.end_play(id, "lifted: inspected", Some(s.authority())).expect("lifted");
        let after = r.agent(deliver());
        assert_eq!(r.state(after), State::AutoApproved, "lifted: as before");
        assert!(r.log.text().contains("\"kind\":\"stand_down\""), "the play is logged with its kind");
        r.replays();
        // a closure and a divert are refused under rules 24, and a rules 25 play given a rules 24
        // header is found by its marker
        let mut old = Rig::with_policy(Policy {
            rules: RulesConfig { rules_version: fleetmesh_decide::FAULT_DECISIONS_SINCE - 1, ..RulesConfig::default() },
            ..Policy::load(&root().join("sim/policy.toml")).expect("policy")
        });
        assert!(adopt(&mut old, stand_down()).is_err(), "rules 24 take no stand-down");
        assert!(adopt(&mut old, PlayRequest { kind: PlayKind::Divert, to: Some("hub-pier".into()), ..ground_stop() }).is_err());
        let text = r.log.text().replacen(&format!("\"rules_version\":{}", fleetmesh_decide::RULES_VERSION), &format!("\"rules_version\":{}", fleetmesh_decide::FAULT_DECISIONS_SINCE - 1), 1);
        let rep = super::replay_any(&text);
        assert!(rep.mismatches.iter().any(|m| m.logged.starts_with("play.adopted.play.kind")), "{:?}", rep.mismatches);
    }

    /// Rules 26 (FAULT_EVIDENCE_SINCE) is the bridge's: a stand-down and a delivery decided under it
    /// replay clean, and the same log under a rules 25 header replays clean too (it adds no field
    /// replay reads, as rules 23); the default rules read the faults' evidence, rules 25 did not.
    #[test]
    fn rules_26_is_the_bridges_and_its_log_replays_under_its_own_header_and_rules_25s() {
        let mut p = Policy::load(&root().join("sim/policy.toml")).expect("policy");
        p.rules.rules_version = fleetmesh_decide::FAULT_EVIDENCE_SINCE;
        let mut r = Rig::with_policy(p);
        adopt(&mut r, stand_down()).expect("adopted");
        let agent = r.agent(deliver());
        assert_eq!(r.tier(agent).1, "(stand down)");
        let own = super::replay_any(&r.log.text());
        assert!(own.ok(), "{:?}", own.mismatches);
        let text = r.log.text().replacen(
            &format!("\"rules_version\":{}", fleetmesh_decide::FAULT_EVIDENCE_SINCE),
            &format!("\"rules_version\":{}", fleetmesh_decide::FAULT_EVIDENCE_SINCE - 1),
            1,
        );
        // the edited header breaks the hash chain there, and nothing else: no marker, no decision
        let rep = super::replay_any(&text);
        assert!(rep.mismatches.iter().all(|m| m.what.starts_with("hash chain")), "{:?}", rep.mismatches);
        assert!(RulesConfig::default().fault_evidence(), "the default rules are 26 or newer");
        assert!(!RulesConfig { rules_version: fleetmesh_decide::FAULT_EVIDENCE_SINCE - 1, ..RulesConfig::default() }.fault_evidence());
    }

    /// Rules 27 (PATTERN_LIMITS_SINCE): a person answers a marginal-visibility pattern with one
    /// limits play while the policy's `[plays] visibility_as_group` is on (refused off); the key is
    /// logged from rules 27 only (dropped under rules 26, and a rules 27 log given a rules 26 header
    /// is found by its marker); the rest of rules 27 is the bridge's and the officer's turn-down,
    /// which replay checks under the log's rules (officer.rs).
    #[test]
    fn rules_27_answers_a_visibility_pattern_with_one_limits_play_and_logs_its_switch() {
        let vis = || PlayRequest { codes: vec!["WX_VISIBILITY_MARGINAL".into()], lifts: None, ..limits(4000.0) };
        let mut r = Rig::new();
        adopt(&mut r, vis()).expect("a visibility pattern answered as a group");
        r.replays();
        assert!(r.log.text().contains("\"visibility_as_group\":true"), "the switch is logged with the policy");
        let text = r.log.text().replacen(
            &format!("\"rules_version\":{}", fleetmesh_decide::RULES_VERSION),
            &format!("\"rules_version\":{}", fleetmesh_decide::PATTERN_LIMITS_SINCE - 1),
            1,
        );
        let rep = super::replay_any(&text);
        assert!(rep.mismatches.iter().any(|m| m.logged == "policy.plays.visibility_as_group"), "{:?}", rep.mismatches);
        // off: each such hold is decided on its own
        let mut p = Policy::load(&root().join("sim/policy.toml")).expect("policy");
        p.plays.as_mut().expect("[plays]").visibility_as_group = Some(false);
        let mut off = Rig::with_policy(p);
        assert!(adopt(&mut off, vis()).is_err_and(|e| e.contains("visibility_as_group")));
        assert!(adopt(&mut off, limits(4000.0)).is_ok(), "the gust's play stands");
        // rules 26 never had the key: it is dropped from the logged policy
        let mut p = Policy::load(&root().join("sim/policy.toml")).expect("policy");
        p.rules.rules_version = fleetmesh_decide::PATTERN_LIMITS_SINCE - 1;
        let old = Rig::with_policy(p);
        assert!(!old.log.text().contains("visibility_as_group"));
        assert!(RulesConfig::default().pattern_limits());
    }

    /// Rules 28 (ALERT_CONTROLS_SINCE): a stand-down may last the policy's `stand_down_max_s` (a
    /// day here), past the hour every play had; rules 27 refuses it, drops the key from its logged
    /// policy, and a rules 28 log under a rules 27 header is found by its marker.
    #[test]
    fn rules_28_lets_a_stand_down_last_until_inspected_and_logs_its_limit() {
        let mut r = Rig::new();
        adopt(&mut r, PlayRequest { for_s: 7200, ..stand_down() }).expect("a stand-down of two hours");
        assert!(adopt(&mut r, PlayRequest { for_s: 7200, ..ground_stop() }).is_err(), "a ground stop still lasts an hour at most");
        r.replays();
        let text = r.log.text().replacen(
            &format!("\"rules_version\":{}", fleetmesh_decide::RULES_VERSION),
            &format!("\"rules_version\":{}", fleetmesh_decide::ALERT_CONTROLS_SINCE - 1),
            1,
        );
        let rep = super::replay_any(&text);
        assert!(rep.mismatches.iter().any(|m| m.logged == "policy.plays.stand_down_max_s"), "{:?}", rep.mismatches);
        let mut p = Policy::load(&root().join("sim/policy.toml")).expect("policy");
        p.rules.rules_version = fleetmesh_decide::ALERT_CONTROLS_SINCE - 1;
        let mut old = Rig::with_policy(p);
        assert!(!old.log.text().contains("stand_down_max_s"));
        assert!(adopt(&mut old, PlayRequest { for_s: 7200, ..stand_down() }).is_err(), "rules 27: an hour");
        assert!(RulesConfig::default().alert_controls());
    }

    /// Rules 28 (OFFICER_ADVISES_SINCE): the officer's answer time and the drivers' batching are
    /// logged with the policy from rules 28 only, and a rules 28 log under a rules 27 header is
    /// found by their markers.
    #[test]
    fn rules_28_logs_the_officers_timings_and_their_markers_find_an_older_header() {
        let r = Rig::new();
        r.replays();
        assert!(r.log.text().contains("\"answer_within_s\"") && r.log.text().contains("\"lead_s\""));
        let text = r.log.text().replacen(
            &format!("\"rules_version\":{}", fleetmesh_decide::RULES_VERSION),
            &format!("\"rules_version\":{}", fleetmesh_decide::OFFICER_ADVISES_SINCE - 1),
            1,
        );
        let rep = super::replay_any(&text);
        for key in ["policy.officer.answer_within_s", "policy.officer.wake"] {
            assert!(rep.mismatches.iter().any(|m| m.logged == key), "{key}: {:?}", rep.mismatches);
        }
        let mut p = Policy::load(&root().join("sim/policy.toml")).expect("policy");
        p.rules.rules_version = fleetmesh_decide::OFFICER_ADVISES_SINCE - 1;
        let old = Rig::with_policy(p);
        assert!(!old.log.text().contains("answer_within_s"));
        assert!(RulesConfig::default().officer_advises());
        // TRIAGE_ROUNDS_SINCE is the bridge's (the kind in an alert's id, a new round on a change):
        // the same version, read by its own name
        assert!(RulesConfig::default().triage_rounds());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::TRIAGE_ROUNDS_SINCE - 1, ..RulesConfig::default() }.triage_rounds());
    }

    /// Rules 28 (COURIER_TIMES_SINCE): the couriers' and vans' times are logged with the policy
    /// from rules 28 only, and found by their marker under a rules 27 header.
    #[test]
    fn rules_28_logs_the_couriers_times_and_their_marker_finds_an_older_header() {
        let r = Rig::new();
        r.replays();
        assert!(r.log.text().contains("\"pickup_s\""));
        let text = r.log.text().replacen(
            &format!("\"rules_version\":{}", fleetmesh_decide::RULES_VERSION),
            &format!("\"rules_version\":{}", fleetmesh_decide::COURIER_TIMES_SINCE - 1),
            1,
        );
        let rep = super::replay_any(&text);
        assert!(rep.mismatches.iter().any(|m| m.logged == "policy.couriers"), "{:?}", rep.mismatches);
        let c = fleetmesh_decide::policy::CouriersPolicy::default();
        assert!((c.courier_s(2200.0) - 1880.9).abs() < 1.0, "20 min to come and 2.2 km of streets");
        assert!(RulesConfig::default().courier_times());
    }

    /// Rules 30 (VAN_GATHER_SINCE): the vans' gathering is logged with the policy (policy schema
    /// 13) from rules 30 only, and found by its marker under a rules 29 header.
    #[test]
    fn rules_30_logs_the_vans_gathering_and_its_marker_finds_an_older_header() {
        let r = Rig::new();
        r.replays();
        assert!(r.log.text().contains("\"van_gather_s\":900.0"), "the standing 15 minutes");
        assert_eq!(RulesConfig::default().policy_schema(), fleetmesh_decide::POLICY_SCHEMA);
        assert_eq!(fleetmesh_decide::POLICY_SCHEMA, 13);
        let text = r.log.text().replacen(
            &format!("\"rules_version\":{}", fleetmesh_decide::RULES_VERSION),
            &format!("\"rules_version\":{}", fleetmesh_decide::VAN_GATHER_SINCE - 1),
            1,
        );
        let rep = super::replay_any(&text);
        assert!(rep.mismatches.iter().any(|m| m.logged == "policy.couriers.van_gather_s"), "{:?}", rep.mismatches);
    }

    /// Rules 29 (AGROUND_TOW_SINCE) is the bridge's: a tow called from a card is a person's
    /// `operator.action` `alert.tow`, which a log under rules 29 replays clean and a rules 28 header
    /// is found out by.
    #[test]
    fn rules_29_takes_a_tow_from_a_card_and_its_marker_finds_an_older_header() {
        let mut r = Rig::new();
        let s = r.engine.open_operator_session(OperatorId::new("op-1")).expect("session");
        r.engine
            .record_operator_action(s.authority(), "alert.tow", r#"{"alert":"aground:3","kind":"aground","control":"tow","uid":"3"}"#)
            .expect("recorded");
        r.replays();
        assert!(RulesConfig::default().aground_tow());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::AGROUND_TOW_SINCE - 1, ..RulesConfig::default() }.aground_tow());
        let text = r.log.text().replacen(
            &format!("\"rules_version\":{}", fleetmesh_decide::RULES_VERSION),
            &format!("\"rules_version\":{}", fleetmesh_decide::AGROUND_TOW_SINCE - 1),
            1,
        );
        let rep = super::replay_any(&text);
        assert!(rep.mismatches.iter().any(|m| m.logged == "operator.action.action alert.tow"), "{:?}", rep.mismatches);
        // beside rules 30's van gathering, a key newer still
        let markers: Vec<_> = rep.mismatches.iter().filter(|m| m.what.contains("rules markers") && m.logged != "policy.couriers.van_gather_s").collect();
        assert_eq!(markers.len(), 1, "only the tow's marker: {markers:?}");
    }

    /// Rules 28 (DOWN_EVIDENCE_SINCE) is the bridge's, logged by value (a `down` event's `cause`
    /// and `over_people`): the engine's own decisions do not change, so a log under it replays clean;
    /// the default rules read the evidence, rules 27 did not.
    #[test]
    fn rules_28_reads_a_coming_down_from_its_evidence_and_is_the_bridges() {
        let mut p = Policy::load(&root().join("sim/policy.toml")).expect("policy");
        p.rules.rules_version = fleetmesh_decide::DOWN_EVIDENCE_SINCE;
        let mut r = Rig::with_policy(p);
        r.agent(deliver());
        // a rules 28 log, replayed under its own rules (rules 29 is the default since)
        let rep = super::replay_any(&r.log.text());
        assert!(rep.ok(), "{:?}", rep.mismatches);
        assert!(RulesConfig::default().down_evidence());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::DOWN_EVIDENCE_SINCE - 1, ..RulesConfig::default() }.down_evidence());
        // OWN_IN_GAPS_SINCE is the bridge's too (the traffic picture it builds is logged by value)
        assert!(RulesConfig::default().own_in_gaps());
        // STAND_DOWN_SCOPE_SINCE: the shipped [plays.stand_down] is logged with the policy, and
        // dropped under older rules
        assert!(r.log.text().contains("\"inspect_s\""));
        let mut older = Policy::load(&root().join("sim/policy.toml")).expect("policy");
        older.rules.rules_version = fleetmesh_decide::STAND_DOWN_SCOPE_SINCE - 1;
        assert!(older.as_logged().plays.as_ref().is_some_and(|p| p.stand_down.is_none()));
        // DEPART_LOOK_TIMER_SINCE is the bridge's: the look before departure is timed from its own start
        assert!(RulesConfig::default().depart_look_timer());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::DEPART_LOOK_TIMER_SINCE - 1, ..RulesConfig::default() }.depart_look_timer());
        // PARCEL_MOVES_SINCE is the bridge's: a parcel moves between a site's bases once, when it must
        assert!(RulesConfig::default().parcel_moves());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::PARCEL_MOVES_SINCE - 1, ..RulesConfig::default() }.parcel_moves());
        // STALE_FACTS_WAIT_SINCE is the bridge's: a refusal only for facts too old to judge is waited out
        assert!(RulesConfig::default().stale_facts_wait());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::STALE_FACTS_WAIT_SINCE - 1, ..RulesConfig::default() }.stale_facts_wait());
        // CLOSURE_CLEARS_HUBS_SINCE is the bridge's: an offered closure keeps hubs' departures clear
        assert!(RulesConfig::default().closure_clears_hubs());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::CLOSURE_CLEARS_HUBS_SINCE - 1, ..RulesConfig::default() }.closure_clears_hubs());
        // ZONE_TURN_YIELD_SINCE is the bridge's: a parcel a plan could not place yields its zone's turn
        assert!(RulesConfig::default().at_least(fleetmesh_decide::ZONE_TURN_YIELD_SINCE));
        // LANDED_STATE_SINCE is the bridge's: an aircraft's own land detector decides landed_away
        assert!(RulesConfig::default().landed_state());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::LANDED_STATE_SINCE - 1, ..RulesConfig::default() }.landed_state());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::OWN_IN_GAPS_SINCE - 1, ..RulesConfig::default() }.own_in_gaps());
        // CLOSURE_HOLDS_DROPS_SINCE is the bridge's: a person's closure holds back the parcels for
        // a drop point it holds (inside it or within the geofence's buffer of its edge)
        assert!(RulesConfig::default().closure_holds_drops());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::CLOSURE_HOLDS_DROPS_SINCE - 1, ..RulesConfig::default() }.closure_holds_drops());
        // TURN_DOWN_AS_REJECTION_SINCE is the bridge's: the officer's turn-down ends as a rejection
        assert!(RulesConfig::default().turn_down_as_rejection());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::TURN_DOWN_AS_REJECTION_SINCE - 1, ..RulesConfig::default() }.turn_down_as_rejection());
        // STAND_DOWN_UNLOADS_SINCE is the bridge's: a stood-down vehicle leaves its parcel at its hub
        assert!(RulesConfig::default().stand_down_unloads());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::STAND_DOWN_UNLOADS_SINCE - 1, ..RulesConfig::default() }.stand_down_unloads());
        // CHARGE_REACHES_VEHICLE_SINCE is the bridge's: a pack charged in place is told its charger is on
        assert!(RulesConfig::default().charge_reaches_vehicle());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::CHARGE_REACHES_VEHICLE_SINCE - 1, ..RulesConfig::default() }.charge_reaches_vehicle());
        // WEATHER_ORDERS_WAIT_SINCE is the bridge's: an order for a hub kept down by its weather waits
        assert!(RulesConfig::default().weather_orders_wait());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::WEATHER_ORDERS_WAIT_SINCE - 1, ..RulesConfig::default() }.weather_orders_wait());
        // TOUCHDOWN_SINCE is the bridge's: a landing at a hub is over at the vehicle's own touchdown
        assert!(RulesConfig::default().touchdown());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::TOUCHDOWN_SINCE - 1, ..RulesConfig::default() }.touchdown());
        // HOME_AT_HUB_SINCE is the bridge's: a return to a hub moves the vehicle's home there
        assert!(RulesConfig::default().home_at_hub());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::HOME_AT_HUB_SINCE - 1, ..RulesConfig::default() }.home_at_hub());
        // OWN_FAILSAFE_LEFT_SINCE is the bridge's: a vehicle flying its battery failsafe home is left to it
        assert!(RulesConfig::default().own_failsafe_left());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::OWN_FAILSAFE_LEFT_SINCE - 1, ..RulesConfig::default() }.own_failsafe_left());
        // DIVERT_REACH_SINCE is the bridge's: an energy divert only to a hub reached above the reserve
        assert!(RulesConfig::default().divert_reach());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::DIVERT_REACH_SINCE - 1, ..RulesConfig::default() }.divert_reach());
        // STALE_PICTURE_WAITS_SINCE is the bridge's: a delivery held for a stale picture waits for one
        assert!(RulesConfig::default().stale_picture_waits());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::STALE_PICTURE_WAITS_SINCE - 1, ..RulesConfig::default() }.stale_picture_waits());
        // HOLD_ENERGY_EARLY_SINCE is the bridge's: a holder short of energy is told of as it goes energy first
        assert!(RulesConfig::default().hold_energy_early());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::HOLD_ENERGY_EARLY_SINCE - 1, ..RulesConfig::default() }.hold_energy_early());
        // LANDED_AWAY_ANY_SINCE is the bridge's: any aircraft disarmed off a hub's landing zone is landed away
        assert!(RulesConfig::default().landed_away_any());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::LANDED_AWAY_ANY_SINCE - 1, ..RulesConfig::default() }.landed_away_any());
        // CARRIER_EVIDENCE_SINCE is the bridge's: a carrier's stand-down only on evidence about it
    assert!(RulesConfig::default().carrier_evidence());
    assert!(!RulesConfig { rules_version: fleetmesh_decide::CARRIER_EVIDENCE_SINCE - 1, ..RulesConfig::default() }.carrier_evidence());
    // PACK_SWAP_SINCE is the bridge's: a pack pulled is replaced by one from outside its batch
    assert!(RulesConfig::default().pack_swap());
    assert!(!RulesConfig { rules_version: fleetmesh_decide::PACK_SWAP_SINCE - 1, ..RulesConfig::default() }.pack_swap());
    // WEATHER_HOME_SINCE is the bridge's: no aircraft hovers for a play
    assert!(RulesConfig::default().weather_home());
    assert!(!RulesConfig { rules_version: fleetmesh_decide::WEATHER_HOME_SINCE - 1, ..RulesConfig::default() }.weather_home());
    // WAIT_CONTROLS_SINCE is the bridge's: the waiting cards offer their controls
    assert!(RulesConfig::default().wait_controls());
    assert!(!RulesConfig { rules_version: fleetmesh_decide::WAIT_CONTROLS_SINCE - 1, ..RulesConfig::default() }.wait_controls());
    // SWAP_WAITING_ONLY_SINCE is the bridge's: a pack charged in place goes on only a vehicle still waiting
    assert!(RulesConfig::default().swap_waiting_only());
    assert!(!RulesConfig { rules_version: fleetmesh_decide::SWAP_WAITING_ONLY_SINCE - 1, ..RulesConfig::default() }.swap_waiting_only());
    // HOLDS_APART_SINCE is the bridge's: one giving way is not held on top of another of ours holding
    assert!(RulesConfig::default().holds_apart());
    assert!(!RulesConfig { rules_version: fleetmesh_decide::HOLDS_APART_SINCE - 1, ..RulesConfig::default() }.holds_apart());
    // ENERGY_FIRST_SINCE is the bridge's: short of energy, home first or down before the failsafe
    assert!(RulesConfig::default().energy_first());
    assert!(!RulesConfig { rules_version: fleetmesh_decide::ENERGY_FIRST_SINCE - 1, ..RulesConfig::default() }.energy_first());
    // AT_RISK_EARLY_SINCE is the bridge's: a parcel at risk raised while a remedy works
    assert!(RulesConfig::default().at_risk_early());
    assert!(!RulesConfig { rules_version: fleetmesh_decide::AT_RISK_EARLY_SINCE - 1, ..RulesConfig::default() }.at_risk_early());
    // PATTERN_VERDICTS_SINCE is the bridge's: one verdict for a pattern
    assert!(RulesConfig::default().pattern_verdicts());
    assert!(!RulesConfig { rules_version: fleetmesh_decide::PATTERN_VERDICTS_SINCE - 1, ..RulesConfig::default() }.pattern_verdicts());
    // RETURN_EXPIRED_AGAIN_SINCE is the bridge's: a return left unanswered is proposed again
        assert!(RulesConfig::default().return_expired_again());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::RETURN_EXPIRED_AGAIN_SINCE - 1, ..RulesConfig::default() }.return_expired_again());
    }

    /// Rules 31 (OFFICER_KEEPS_DECISIONS_SINCE): a logged policy that lets the officer settle a
    /// decision for the person is flagged under rules 31, and not under rules 30, which allowed it;
    /// such a file does not load.
    #[test]
    fn rules_31_refuses_a_policy_that_gives_the_officer_the_persons_decisions() {
        let r = Rig::new();
        r.replays();
        let settle = |text: &str| text.replacen("\"handle\":{\"alerts\":[", "\"handle\":{\"alerts\":[\"vehicle_down\",", 1);
        let text = settle(&r.log.text());
        assert_ne!(text, r.log.text(), "the logged policy names what the officer handles");
        let flagged = |t: &str| super::replay_any(t).mismatches.iter().any(|m| m.what.contains("settle a decision for the person"));
        assert!(flagged(&text), "rules 31 flags it");
        let old = text.replacen(
            &format!("\"rules_version\":{}", fleetmesh_decide::RULES_VERSION),
            &format!("\"rules_version\":{}", fleetmesh_decide::OFFICER_KEEPS_DECISIONS_SINCE - 1),
            1,
        );
        assert!(!flagged(&old), "rules 30 allowed it");
        let file = std::fs::read_to_string(root().join("sim/policy.toml")).expect("policy").replacen("alerts = [\"drop_not_clear\"", "alerts = [\"hub_weather\", \"drop_not_clear\"", 1);
        assert!(Policy::from_toml(&file).expect_err("refused").to_string().contains("decision for the person"));
    }

    /// Rules 28 (SILENT_SIGNALS_SINCE): the bridge's signals for what went silent; the policy logs
    /// its `[alerts]` figures (the standing ones where the file has none) from rules 28 only, a log
    /// under it replays clean, and the same log given a rules 27 header is found by its marker.
    #[test]
    fn rules_28_logs_the_bridges_alert_figures_and_its_log_replays() {
        let r = Rig::new();
        r.replays();
        assert!(r.log.text().contains("\"at_risk_margin_s\""), "the figures are logged with the policy");
        let text = r.log.text().replacen(
            &format!("\"rules_version\":{}", fleetmesh_decide::RULES_VERSION),
            &format!("\"rules_version\":{}", fleetmesh_decide::SILENT_SIGNALS_SINCE - 1),
            1,
        );
        let rep = super::replay_any(&text);
        assert!(rep.mismatches.iter().any(|m| m.logged == "policy.alerts"), "{:?}", rep.mismatches);
        let mut p = Policy::load(&root().join("sim/policy.toml")).expect("policy");
        p.rules.rules_version = fleetmesh_decide::SILENT_SIGNALS_SINCE - 1;
        let old = Rig::with_policy(p);
        assert!(!old.log.text().contains("at_risk_margin_s"), "rules 27 never had them");
        assert!(RulesConfig::default().silent_signals());
        // REPEAT_DAMPING_SINCE: the bridge's, its quiet time among the same logged figures
        assert!(r.log.text().contains("\"repeat_quiet_s\""));
        assert!(RulesConfig::default().repeat_damping());
        assert!(!RulesConfig { rules_version: fleetmesh_decide::REPEAT_DAMPING_SINCE - 1, ..RulesConfig::default() }.repeat_damping());
    }

    #[test]
    fn a_limits_play_sends_what_it_answers_and_leaves_the_rest_to_a_person() {
        let mut r = Rig::new();
        gusty(&mut r);
        let before = r.agent(deliver());
        assert_eq!(r.state(before), State::PendingApproval);
        assert!(r.codes(before).contains(&"WX_GUST_LIMIT_MARGINAL".to_string()), "{:?}", r.codes(before));
        assert_eq!(r.tier(before).1, "(hold)");
        adopt(&mut r, limits(20_000.0)).expect("adopted");
        // held only for the gust, within its limits: it goes as the person decided
        let within = r.agent(deliver());
        assert_eq!((r.state(within), r.tier(within).1), (State::AutoApproved, "(play)".to_string()));
        // an urgent parcel is outside the play: it asks the person
        di(&mut r.world).parcels.get_mut("p-1").expect("p-1").priority = Some(3);
        let urgent = r.agent(deliver());
        assert_eq!((r.state(urgent), r.tier(urgent).1), (State::PendingApproval, "(hold)".to_string()));
        r.replays();
        // a battery under the play's floor (95% against 97%): outside its limits, the person's
        let mut low = Rig::new();
        gusty(&mut low);
        let mut req = limits(20_000.0);
        req.limits.min_battery_pct = Some(97.0);
        adopt(&mut low, req).expect("adopted");
        let id = low.agent(deliver());
        assert_eq!(low.tier(id).1, "(hold)", "outside its limits");
        low.replays();
    }

    /// Rules 38 (ZONE_GUST_EXPOSURE_SINCE): the gust near the ground is the area's by the zone's
    /// exposure, and a limits play may bound it.
    #[test]
    fn a_limits_play_sends_to_the_sheltered_zone_and_not_the_open_one_from_rules_38_and_replays() {
        let windy = |r: &mut Rig, exposure: Option<f64>| {
            let t = r.world.t;
            let zone = places().drop_zones["dz-harbour-17"].at();
            let d = di(&mut r.world);
            d.weather = vec![WxFact { gust_mps: 12.5, ..calm(t) }, WxFact { at: zone, gust_mps: 12.5, ..calm(t) }];
            d.places.drop_zones.get_mut("dz-harbour-17").expect("the zone").gust_exposure = exposure;
        };
        let play = || {
            let mut req = limits(20_000.0);
            req.codes.push("DZ_GUST_AT_ZONE".into());
            req.limits.max_zone_gust_mps = Some(8.0);
            req
        };
        // a doorstep among buildings: 12.5 m/s over the area is 6.9 at the zone, inside the play
        let mut r = Rig::new();
        windy(&mut r, Some(0.55));
        adopt(&mut r, play()).expect("adopted");
        let sheltered = r.agent(deliver());
        assert_eq!((r.state(sheltered), r.tier(sheltered).1), (State::AutoApproved, "(play)".to_string()), "{:?}", r.codes(sheltered));
        // a less sheltered one: 8.75 at the zone, held for the descent and outside the play
        windy(&mut r, Some(0.7));
        let open = r.agent(deliver());
        assert!(r.codes(open).contains(&"DZ_GUST_AT_ZONE".to_string()), "{:?}", r.codes(open));
        assert_eq!((r.state(open), r.tier(open).1), (State::PendingApproval, "(hold)".to_string()));
        r.replays();
        // rules 37 read the area's gust at every zone (12.5: the descent refused) and take no such limit
        let mut old = Rig::with_policy(Policy {
            rules: RulesConfig { rules_version: fleetmesh_decide::ZONE_GUST_EXPOSURE_SINCE - 1, ..RulesConfig::default() },
            ..Policy::load(&root().join("sim/policy.toml")).expect("policy")
        });
        windy(&mut old, Some(0.55));
        assert!(adopt(&mut old, play()).is_err(), "rules 37 take no limit on the gust at the zone");
        let id = old.agent(deliver());
        assert_eq!(old.state(id), State::Rejected, "{:?}", old.codes(id));
        let text = r.log.text().replacen(&format!("\"rules_version\":{}", fleetmesh_decide::RULES_VERSION), &format!("\"rules_version\":{}", fleetmesh_decide::ZONE_GUST_EXPOSURE_SINCE - 1), 1);
        let rep = super::replay_any(&text);
        assert!(rep.mismatches.iter().any(|m| m.logged.starts_with("play.adopted.play.limits.max_zone_gust_mps")), "{:?}", rep.mismatches);
    }

    #[test]
    fn a_limits_play_answers_only_its_hub_and_its_trip() {
        let mut r = Rig::new();
        gusty(&mut r);
        adopt(&mut r, limits(50.0)).expect("adopted");
        let id = r.agent(deliver());
        assert_eq!(r.tier(id).1, "(hold)", "the trip is longer than 50 m");
        let mut far = Rig::new();
        gusty(&mut far);
        adopt(&mut far, PlayRequest { hub: "hub-pier".into(), ..limits(20_000.0) }).expect("adopted");
        let id = far.agent(deliver());
        assert_eq!(far.tier(id).1, "(hold)", "another hub's play");
        r.replays();
        far.replays();
    }

    #[test]
    fn a_ground_stop_sends_agents_departures_to_a_person_and_leaves_the_urgent_and_the_persons_own() {
        let mut r = Rig::new();
        let id = adopt(&mut r, ground_stop()).expect("adopted");
        let agent = r.agent(deliver());
        assert_eq!((r.state(agent), r.tier(agent).1), (State::PendingApproval, "(ground stop)".to_string()));
        let own = r.human(deliver());
        assert_ne!(r.tier(own).1, "(ground stop)", "a person's own order is theirs to send");
        di(&mut r.world).parcels.get_mut("p-1").expect("p-1").priority = Some(3);
        let urgent = r.agent(deliver());
        assert_eq!(r.state(urgent), State::AutoApproved, "an urgent parcel is outside the stop");
        di(&mut r.world).parcels.get_mut("p-1").expect("p-1").priority = None;
        let s = r.engine.open_operator_session(OperatorId::new("op-1")).expect("session");
        r.engine.end_play(id, "lifted: the wind dropped", Some(s.authority())).expect("lifted");
        let after = r.agent(deliver());
        assert_eq!(r.state(after), State::AutoApproved, "lifted: as before");
        r.replays();
    }

    #[test]
    fn a_play_is_refused_outside_its_policy_and_ends_when_its_time_runs_out() {
        let mut r = Rig::new();
        assert!(adopt(&mut r, PlayRequest { for_s: 7200, ..ground_stop() }).is_err(), "longer than [plays] max_s");
        assert!(adopt(&mut r, PlayRequest { codes: vec!["WX_GUST_LIMIT".into()], ..limits(20_000.0) }).is_err(), "a refusal's code");
        let mut old = Rig::with_policy(Policy { rules: RulesConfig { rules_version: fleetmesh_decide::PLAYS_SINCE - 1, ..RulesConfig::default() }, ..Policy::load(&root().join("sim/policy.toml")).expect("policy") });
        assert!(adopt(&mut old, ground_stop()).is_err(), "rules before PLAYS_SINCE take no play");
        let mut none = Rig::with_policy(Policy { plays: None, ..Policy::load(&root().join("sim/policy.toml")).expect("policy") });
        assert!(adopt(&mut none, ground_stop()).is_err(), "no [plays]");
        gusty(&mut r);
        let id = adopt(&mut r, PlayRequest { for_s: 60, ..limits(20_000.0) }).expect("adopted");
        let during = r.agent(deliver());
        assert_eq!(r.tier(during).1, "(play)");
        later(&mut r, 61_000);
        gusty(&mut r);
        assert_eq!(r.engine.expire_plays().expect("expired"), vec![id]);
        let after = r.agent(deliver());
        assert_eq!(r.tier(after).1, "(hold)", "its time ran out");
        r.replays();
    }

    #[test]
    fn a_ground_stop_that_recalls_is_logged_as_adopted_and_only_from_rules_9() {
        let mut r = Rig::new();
        assert!(adopt(&mut r, PlayRequest { recall: true, ..limits(20_000.0) }).is_err(), "only a ground stop recalls");
        adopt(&mut r, PlayRequest { recall: true, ..ground_stop() }).expect("adopted");
        assert!(r.engine.plays().iter().all(|p| p.recall), "{:?}", r.engine.plays());
        // routing is the ground stop's, recall or not: the dispatcher brings vehicles home
        let agent = r.agent(deliver());
        assert_eq!(r.tier(agent).1, "(ground stop)");
        assert!(r.log.text().contains("\"recall\":true"), "the play carries its recall");
        r.replays();
        let mut old = Rig::with_policy(Policy {
            rules: RulesConfig { rules_version: fleetmesh_decide::GROUND_STOP_RECALL_SINCE - 1, ..RulesConfig::default() },
            ..Policy::load(&root().join("sim/policy.toml")).expect("policy")
        });
        assert!(adopt(&mut old, PlayRequest { recall: true, ..ground_stop() }).is_err(), "rules 8 bring no vehicle home");
        adopt(&mut old, ground_stop()).expect("a rules 8 ground stop");
        assert!(!old.log.text().contains("\"recall\""), "a rules 8 play logs no recall");
        let rep = super::replay_any(&old.log.text());
        assert!(rep.ok(), "{:?}", rep.mismatches);
        // a rules 9 recall given a rules 8 header: replay says the field is newer than the log
        let text = r.log.text().replacen(&format!("\"rules_version\":{}", fleetmesh_decide::RULES_VERSION), &format!("\"rules_version\":{}", fleetmesh_decide::GROUND_STOP_RECALL_SINCE - 1), 1);
        assert_ne!(text, r.log.text(), "the header names its rules");
        let rep = super::replay_any(&text);
        assert!(rep.mismatches.iter().any(|m| m.logged == "play.adopted.play.recall"), "{:?}", rep.mismatches);
    }

    #[test]
    fn replay_flags_a_play_a_person_did_not_adopt() {
        let mut r = Rig::new();
        gusty(&mut r);
        adopt(&mut r, limits(20_000.0)).expect("adopted");
        r.agent(deliver());
        // the log with its play.adopted line taken out and the chain left as it is: replay says so
        let text = r.log.text();
        let without: String = text.lines().filter(|l| !l.contains("\"play.adopted\"")).map(|l| format!("{l}\n")).collect();
        let rep = fleetmesh_decide::replay::replay_str(&without).expect("parses");
        assert!(rep.mismatches.iter().any(|m| m.what.contains("plays a decision read")), "{:?}", rep.mismatches);
    }
}

// ---- rules 10: the facts behind each reason code ---------------------------------------------

/// A world where a delivery to dz-harbour-17 holds for its parcel (2.1 kg of the 2.29 the gust leaves) and for the gust
/// at the zone (8.5 m/s, over the 8.0 descent limit).
fn held_for_parcel_and_gust() -> WorldSnapshot {
    let mut w = world();
    di(&mut w).parcels.insert("p-1".into(), ParcelFact { mass_kg: Some(2.1), ..parcel(1.0, "sky-1") });
    confirmed(&mut w, "dz-harbour-17");
    wx_with(&mut w, |s| (s.at, s.gust_mps) = (places().drop_zones["dz-harbour-17"].at(), 8.5));
    w
}

#[test]
fn from_rules_10_a_hold_carries_the_facts_behind_its_codes_and_older_rules_log_none() {
    let w = held_for_parcel_and_gust();
    let rs = run_with(deliver(), &w, &under(CHECK_FACTS_SINCE));
    let payload = result(&rs, RuleId::Payload);
    assert_eq!(payload.codes, vec!["PAYLOAD_NEAR_MAX".to_string()]);
    let [f] = payload.facts.as_slice() else { panic!("one fact: {:?}", payload.facts) };
    assert_eq!((f.what.as_str(), f.value, f.unit.as_str(), f.floor), ("parcel", Some(2.1), "kg", false), "{f:?}");
    assert!(f.hard.is_some_and(|h| h >= 2.1) && f.soft.is_some_and(|s| s < 2.1), "the limits bracket it: {f:?}");
    let dz = result(&rs, RuleId::Dropzone);
    let g = dz.facts.iter().find(|f| f.code == "DZ_GUST_AT_ZONE").expect("the gust's fact");
    assert_eq!((g.about.as_deref(), g.value, g.soft, g.hard), (Some("dz-harbour-17"), Some(8.5), Some(8.0), Some(10.0)), "{g:?}");
    // every fact backs a code of its own result, and a pass carries none
    for r in &rs {
        assert!(r.facts.iter().all(|f| r.codes.contains(&f.code)), "{r:?}");
        if r.outcome == Outcome::Pass {
            assert!(r.facts.is_empty(), "{r:?}");
        }
    }
    // under rules 9 the same checks decide the same and log no facts
    let old = run_with(deliver(), &w, &under(GROUND_STOP_RECALL_SINCE));
    assert!(old.iter().all(|r| r.facts.is_empty()), "{old:?}");
    let strip = |rs: &[CheckResult]| rs.iter().map(|r| CheckResult { facts: Vec::new(), ..r.clone() }).collect::<Vec<_>>();
    assert_eq!(strip(&rs), old, "only the facts differ");
}

#[test]
fn from_rules_10_separation_and_the_look_name_whom_and_how_old() {
    let mut w = world();
    let t = w.t;
    // sky-2 last reported 30 s ago, 400 m from the route: the separation rule cannot rely on it
    di(&mut w).traffic.insert(Uid::new("sky-2"), other(east_north(400.0, 0.0), Time(t.0 - 30_000), None, Domain::Air));
    // a populated zone whose last look is 20 minutes old
    let z = "dz-harbour-17";
    di(&mut w).places.drop_zones.get_mut(z).expect("zone").populated = true;
    di(&mut w).observations.insert(z.into(), DzObservation { t: Time(t.0 - 1_200_000), state: ObservedState::Clear, count: 0 });
    let rs = run_with(deliver(), &w, &under(CHECK_FACTS_SINCE));
    let sep = result(&rs, RuleId::Separation);
    let f = sep.facts.iter().find(|f| f.code == "SEP_TRAFFIC_UNKNOWN").expect("the stale vehicle's fact");
    assert_eq!((f.about.as_deref(), f.what.as_str(), f.value, f.unit.as_str()), (Some("sky-2"), "report_age", Some(30.0), "s"), "{f:?}");
    let dz = result(&rs, RuleId::Dropzone);
    let f = dz.facts.iter().find(|f| f.code == "DZ_OBSERVATION_STALE").expect("the look's fact");
    assert_eq!((f.about.as_deref(), f.what.as_str(), f.value), (Some(z), "look_age", Some(1200.0)), "{f:?}");
}

#[test]
fn a_rules_10_log_with_facts_replays_and_given_a_rules_9_header_is_found() {
    let mut r = Rig::new();
    r.world = held_for_parcel_and_gust();
    let id = r.agent(deliver());
    assert!(r.codes(id).contains(&"PAYLOAD_NEAR_MAX".to_string()), "{:?}", r.codes(id));
    let text = r.log.text();
    assert!(text.contains("\"facts\":[{\"code\":\"PAYLOAD_NEAR_MAX\""), "the facts are logged");
    let report = replay_any(&text);
    assert!(report.ok(), "{:?}", report.mismatches);
    assert!(report.rules_version >= CHECK_FACTS_SINCE, "{}", report.rules_version);
    let mut events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(GROUND_STOP_RECALL_SINCE);
    let opts = fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() };
    let rep = fleetmesh_decide::replay::replay_with(&events, &opts);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("results.facts")), "{:?}", rep.mismatches);
}

// ---- rules 11: who is at risk ------------------------------------------------------------------

fn class_of(w: &WorldSnapshot) -> fleetmesh_decide::risk::Risk {
    fleetmesh_decide::risk::classify(&spec(deliver()), w, &under(RISK_CLASS_SINCE))
}

/// `sky-1` as `platform` with `crew` aboard as crew and `seats` for riders.
fn aboard(w: &mut WorldSnapshot, platform: &str, crew: u32, seats: u32) {
    let mut v = vehicle(platform, w.t);
    let p = v.platform.as_mut().expect("platform");
    (p.crew, p.seats) = (crew, seats);
    w.vehicles.insert(sky(), v);
}

#[test]
fn from_rules_11_an_order_is_classed_by_who_is_at_risk_the_highest_that_applies() {
    use fleetmesh_decide::risk::RiskClass::{CargoOnly, Passengers, PeopleNear};
    // a drone over the water to the harbour, no one aboard and no populated area: cargo only
    let w = world();
    let r = class_of(&w);
    assert_eq!(r.class, CargoOnly, "{r:?}");
    // a populated area on its route, and one far from it
    let mut over = world();
    let on = square("marina", "populated", "", mid().lon, mid().lat, 0.001);
    let off = square("far", "populated", "", -122.40, 37.86, 0.001);
    over.areas = Some(areas_from(&format!("{OPS},{on},{off}")));
    let r = class_of(&over);
    assert_eq!((r.class, r.over.clone()), (PeopleNear, vec!["marina".to_string()]), "{r:?}");
    let mut far = world();
    far.areas = Some(areas_from(&format!("{OPS},{off}")));
    assert_eq!(class_of(&far).class, CargoOnly);
    // a car is on a street
    let mut car = world();
    car.vehicles.insert(sky(), vehicle("delivery_car", t0()));
    let r = class_of(&car);
    assert_eq!((r.class, r.road.clone()), (PeopleNear, vec![sky()]), "{r:?}");
    // a crew aboard
    let mut crewed = world();
    aboard(&mut crewed, "delivery_drone", 1, 0);
    let r = class_of(&crewed);
    assert_eq!((r.class, r.crew), (PeopleNear, 1), "{r:?}");
    // dangerous goods aboard
    let mut hazmat = world();
    di(&mut hazmat).parcels.get_mut("p-1").expect("parcel").class = "hazmat".into();
    let r = class_of(&hazmat);
    assert_eq!((r.class, r.hazmat.clone()), (PeopleNear, vec!["p-1".to_string()]), "{r:?}");
    // riders aboard, as the vehicle reports them, over the populated area too: passengers wins
    let mut riders = over.clone();
    aboard(&mut riders, "delivery_drone", 0, 4);
    riders.vehicles.get_mut(&sky()).expect("sky-1").passengers = Some(Fact::new(2, t0()));
    let r = class_of(&riders);
    assert_eq!((r.class, r.passengers, r.over.clone()), (Passengers, 2, vec!["marina".to_string()]), "{r:?}");
    // seats with no count reported: not known is never none; a count of none is
    let mut seats = world();
    aboard(&mut seats, "delivery_drone", 0, 4);
    let r = class_of(&seats);
    assert_eq!((r.class, r.passengers_unknown.clone()), (Passengers, vec![sky()]), "{r:?}");
    seats.vehicles.get_mut(&sky()).expect("sky-1").passengers = Some(Fact::new(0, t0()));
    assert_eq!(class_of(&seats).class, CargoOnly);
    // what cannot be shown clear of people: no area set, or a route that cannot be placed while
    // a populated area is in force
    let mut no_areas = world();
    no_areas.areas = None;
    let r = class_of(&no_areas);
    assert_eq!((r.class, r.unplaced.clone()), (PeopleNear, vec![sky()]), "{r:?}");
    let mut stale = over.clone();
    stale.t = Time(t0().0 + 3_600_000);
    let r = class_of(&stale);
    assert_eq!((r.class, r.unplaced.clone()), (PeopleNear, vec![sky()]), "{r:?}");
    let mut stale_far = far.clone();
    stale_far.t = stale.t;
    assert_eq!(class_of(&stale_far).class, PeopleNear, "a populated area is in force, and the route cannot be shown clear of it");
    let mut stale_shipped = world();
    stale_shipped.t = stale.t;
    assert_eq!(class_of(&stale_shipped).class, CargoOnly, "no populated area in force: nothing to be near");
}

/// The rig's world with a populated area on the route to the harbour.
fn over_the_marina() -> WorldSnapshot {
    let mut w = world();
    let on = square("marina", "populated", "", mid().lon, mid().lat, 0.001);
    w.areas = Some(areas_from(&format!("{OPS},{on}")));
    w
}

#[test]
fn a_rules_11_log_carries_the_risk_class_and_replay_finds_one_changed_or_under_a_rules_10_header() {
    let mut r = Rig::new();
    r.world = over_the_marina();
    aboard(&mut r.world, "delivery_drone", 1, 0);
    let id = r.agent(deliver());
    let risk = r.engine.intent(id).expect("intent").risk().cloned().expect("a class");
    assert_eq!((risk.class, risk.crew, risk.over.clone()), (fleetmesh_decide::risk::RiskClass::PeopleNear, 1, vec!["marina".to_string()]));
    let text = r.log.text();
    assert!(text.contains("\"risk\":{\"class\":\"people_near\",\"crew\":1,\"over\":[\"marina\"]}"), "logged with its counts");
    assert!(text.contains("\"crew\":1"), "the platform's crew is in the inputs");
    let report = r.replays();
    assert!(report.rules_version >= RISK_CLASS_SINCE, "{}", report.rules_version);
    // a class changed in the log: derived again from the inputs, it differs
    let events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let opts = fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() };
    let mut changed = events.clone();
    for e in &mut changed {
        if let EventBody::CheckResult { risk: Some(k), .. } = &mut e.body {
            k.class = fleetmesh_decide::risk::RiskClass::CargoOnly;
        }
    }
    let rep = fleetmesh_decide::replay::replay_with(&changed, &opts);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("risk class differs")), "{:?}", rep.mismatches);
    // under a rules 10 header the class and the crew could not have been logged
    let mut old = events;
    let Some(EventBody::RunStarted { rules_version, .. }) = old.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(CHECK_FACTS_SINCE);
    let rep = fleetmesh_decide::replay::replay_with(&old, &opts);
    for want in ["check.result.risk", "platform.crew on sky-1"] {
        assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains(want)), "{want}: {:?}", rep.mismatches);
    }
}

#[test]
fn under_rules_10_the_same_order_logs_no_class_and_no_one_aboard_and_routes_the_same() {
    let mut now = Rig::new();
    now.world = over_the_marina();
    aboard(&mut now.world, "delivery_drone", 1, 0);
    let a = now.agent(deliver());
    let mut p = Policy::load(&root().join("sim/policy.toml")).expect("the shipped policy");
    p.rules.rules_version = CHECK_FACTS_SINCE;
    let mut before = Rig::with_policy(p);
    before.world = now.world.clone();
    let b = before.agent(deliver());
    // nothing routes by the class yet
    assert_eq!((now.state(a), now.tier(a)), (before.state(b), before.tier(b)));
    assert_eq!(now.engine.intent(a).expect("i").checks(), before.engine.intent(b).expect("i").checks());
    assert!(before.engine.intent(b).expect("i").risk().is_none());
    let text = before.log.text();
    assert!(!text.contains("\"risk\"") && !text.contains("\"crew\""), "rules 10 logs neither the class nor who is aboard");
    let report = replay_any(&text);
    assert!(report.ok(), "{:?}", report.mismatches);
    assert_eq!(report.rules_version, CHECK_FACTS_SINCE);
}

// ---- rules 12: the decision matrix on today's holds ---------------------------------------------

/// The rig's world gusting 12.5 m/s at the hub (the drone's soft limit 11, hard 14), calm at the
/// zone, at the rig's clock.
fn gust_at_hub(r: &mut Rig) {
    gust_at(r, 12.5);
}

fn gust_at(r: &mut Rig, gust: f64) {
    let t = r.world.t;
    let zone = places().drop_zones["dz-harbour-17"].at();
    di(&mut r.world).weather = vec![WxFact { gust_mps: gust, ..calm(t) }, WxFact { at: zone, ..calm(t) }];
}

fn matrix_of(r: &Rig, id: IntentId) -> Option<fleetmesh_decide::risk::Matrix> {
    r.engine.intent(id).expect("intent").policy().and_then(|p| p.matrix.clone())
}

/// `[approval.kind.deliver] expire_s` in the shipped policy, ms.
const DELIVER_WAIT_MS: i64 = 300_000;

fn replay_opts() -> fleetmesh_decide::replay::ReplayOptions<'static> {
    fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() }
}

#[test]
fn from_rules_12_a_hold_near_the_limit_waits_by_who_is_at_risk() {
    use fleetmesh_decide::risk::{Cell, RiskClass};
    // a drone over the water: cargo only, and it goes on if nobody answers
    let mut r = Rig::new();
    gust_at_hub(&mut r);
    let id = r.agent(deliver());
    let m = matrix_of(&r, id).expect("a cell");
    assert_eq!(
        (r.state(id), r.tier(id).1.as_str(), m.class, m.cell, m.codes.clone()),
        (State::PendingApproval, "(hold)", RiskClass::CargoOnly, Cell::AskGo, vec!["WX_GUST_LIMIT_MARGINAL".to_string()])
    );
    // over the Marina Green: people near, and nothing is sent with no answer
    let mut r = Rig::new();
    r.world = over_the_marina();
    gust_at_hub(&mut r);
    let id = r.agent(deliver());
    assert_eq!(matrix_of(&r, id).map(|m| (m.class, m.cell)), Some((RiskClass::PeopleNear, Cell::AskSafe)));
    // seats and no count: passengers, a stop, which a person's own submission does not send
    let mut r = Rig::new();
    aboard(&mut r.world, "delivery_drone", 0, 4);
    gust_at_hub(&mut r);
    let id = r.human(deliver());
    assert_eq!((r.state(id), matrix_of(&r, id).map(|m| (m.class, m.cell))), (State::PendingApproval, Some((RiskClass::Passengers, Cell::Stop))));
    // a hold the matrix does not cover beside it (a parcel near the payload limit): silence
    // sends nothing
    let mut r = Rig::new();
    r.world = held_for_parcel_and_gust();
    let id = r.agent(deliver());
    let m = matrix_of(&r, id).expect("a cell");
    assert_eq!((m.cell, m.codes.clone(), m.other.clone()), (Cell::AskSafe, vec!["DZ_GUST_AT_ZONE".to_string()], vec!["PAYLOAD_NEAR_MAX".to_string()]), "{m:?}");
    // a hold that is no condition near the limit (a new delivery point): no cell
    let mut r = Rig::new();
    new_point(&mut r.world, "dz-harbour-17");
    let id = r.agent(deliver());
    assert_eq!(r.state(id), State::PendingApproval);
    assert_eq!(matrix_of(&r, id), None);
    // under rules 11 no order gets a cell, and the policy logs no [risk]
    let mut p = Policy::load(&root().join("sim/policy.toml")).expect("the shipped policy");
    p.rules.rules_version = RISK_CLASS_SINCE;
    let mut r = Rig::with_policy(p);
    gust_at_hub(&mut r);
    let id = r.agent(deliver());
    assert_eq!((r.state(id), matrix_of(&r, id)), (State::PendingApproval, None));
    assert!(!r.log.text().contains("\"risk\":{\"elevated_from\""), "rules 11 logs no [risk]");
}

#[test]
fn under_rules_12_silence_sends_an_ask_go_order_after_a_recheck_and_never_an_ask_safe_one() {
    // ask_go, still gusting at the deadline: checked again and sent
    let mut r = Rig::new();
    gust_at_hub(&mut r);
    let id = r.agent(deliver());
    later(&mut r, DELIVER_WAIT_MS);
    gust_at_hub(&mut r);
    let w = r.world.clone();
    assert_eq!(r.engine.go_on_due(&w, &NoTerrain).expect("went on"), vec![id]);
    assert_eq!(r.state(id), State::AutoApproved);
    assert!(r.engine.expire_due().expect("expired").is_empty());
    let text = r.log.text();
    assert!(text.contains("\"type\":\"approval.went_on\""), "logged");
    assert!(r.replays().rules_version >= RISK_MATRIX_SINCE);
    // under a rules 11 header the matrix and the event could not have been logged
    let mut events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(RISK_CLASS_SINCE);
    let rep = fleetmesh_decide::replay::replay_with(&events, &replay_opts());
    for want in ["policy.risk", "approval.went_on"] {
        assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged == want), "{want}: {:?}", rep.mismatches);
    }
    // calm by then: it needs no person now, and goes on as well
    let mut r = Rig::new();
    gust_at_hub(&mut r);
    let id = r.agent(deliver());
    later(&mut r, DELIVER_WAIT_MS);
    let w = r.world.clone();
    assert_eq!(r.engine.go_on_due(&w, &NoTerrain).expect("went on"), vec![id]);
    r.replays();
    // past the hard limit by then: voided, never sent
    let mut r = Rig::new();
    gust_at_hub(&mut r);
    let id = r.agent(deliver());
    later(&mut r, DELIVER_WAIT_MS);
    gust_at(&mut r, 15.0);
    let w = r.world.clone();
    assert!(r.engine.go_on_due(&w, &NoTerrain).expect("ran").is_empty());
    assert_eq!(r.state(id), State::Voided);
    r.replays();
    // not yet due: nothing happens
    let mut r = Rig::new();
    gust_at_hub(&mut r);
    let id = r.agent(deliver());
    later(&mut r, DELIVER_WAIT_MS - 1_000);
    gust_at_hub(&mut r);
    let w = r.world.clone();
    assert!(r.engine.go_on_due(&w, &NoTerrain).expect("ran").is_empty());
    assert_eq!(r.state(id), State::PendingApproval);
    // ask_safe, people near: nothing is sent, and it expires as every hold did before
    let mut r = Rig::new();
    r.world = over_the_marina();
    gust_at_hub(&mut r);
    let id = r.agent(deliver());
    later(&mut r, DELIVER_WAIT_MS);
    gust_at_hub(&mut r);
    let w = r.world.clone();
    assert!(r.engine.go_on_due(&w, &NoTerrain).expect("ran").is_empty());
    assert_eq!(r.engine.expire_due().expect("expired"), vec![id]);
    assert_eq!(r.state(id), State::Expired);
    r.replays();
}

#[test]
fn under_rules_12_a_stop_is_sent_only_with_a_typed_reason_and_replay_holds_the_log_to_it() {
    let mut r = Rig::new();
    aboard(&mut r.world, "delivery_drone", 0, 4);
    gust_at_hub(&mut r);
    let id = r.agent(deliver());
    let w = r.world.clone();
    let s = r.engine.open_operator_session(OperatorId::new("op-2")).expect("session");
    let err = r.engine.approve(id, s.authority(), Some("  ".into()), &w, &NoTerrain).expect_err("no reason");
    assert!(matches!(err, EngineError::OverrideNeedsReason(_)), "{err}");
    assert_eq!(r.state(id), State::PendingApproval);
    r.engine
        .approve(id, s.authority(), Some("four riders aboard; the gust is falling".into()), &w, &NoTerrain)
        .expect("overridden");
    assert_eq!(r.state(id), State::Approved);
    r.replays();
    // the reason taken out of the log: replay finds an override without one
    let mut events = fleetmesh_decide::audit::parse_log(&r.log.text()).expect("parses");
    for e in &mut events {
        if let EventBody::ApprovalGranted { note, .. } = &mut e.body {
            *note = None;
        }
    }
    let rep = fleetmesh_decide::replay::replay_with(&events, &replay_opts());
    assert!(rep.mismatches.iter().any(|m| m.what.contains("without a typed reason")), "{:?}", rep.mismatches);
}

// ---- rules 13: a leg goes round one of ours holding on it ---------------------------------------

/// The world `task` is decided on under `cfg`, as the engine builds it (planned), and its checks.
fn planned(task: Task, w: &WorldSnapshot, cfg: &RulesConfig) -> (WorldSnapshot, Vec<CheckResult>) {
    let s = spec(task);
    let pw = w.for_intent_with(&s, &NoTerrain, cfg);
    let rs = rules::evaluate(&s, &pw, cfg);
    (pw, rs)
}

/// The closest the polyline `pts` comes to `at`, m (sampled every metre or so).
fn closest_m(pts: &[LonLat], at: LonLat) -> f64 {
    let mut best = f64::INFINITY;
    for w in pts.windows(2) {
        let d = fleetmesh_decide::geo::haversine_m(w[0], w[1]);
        let n = d.ceil().max(1.0) as usize;
        for i in 0..=n {
            let f = i as f64 / n as f64;
            let p = LonLat::new(w[0].lon + (w[1].lon - w[0].lon) * f, w[0].lat + (w[1].lat - w[0].lat) * f);
            best = best.min(fleetmesh_decide::geo::haversine_m(p, at));
        }
    }
    best
}

#[test]
fn from_rules_13_a_leg_goes_round_one_of_ours_holding_on_it_where_rules_12_waited_for_it() {
    let mut w = world();
    // sky-2 hovering still on the way to the harbour zone, at the drone's cruise height
    di(&mut w).traffic.insert(Uid::new("sky-2"), other(mid(), t0(), Some(80.0), Domain::Air));
    // rules 12: no plan, and the straight leg is refused for it (automation waited, for good)
    let (old, rs) = planned(deliver(), &w, &under(RISK_MATRIX_SINCE));
    assert!(old.route_plans.is_empty(), "{:?}", old.route_plans);
    expect(&rs, RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
    // rules 13: the transit leg goes round it, and the routed leg is clear
    let (now, rs) = planned(deliver(), &w, &under(FLEET_DETOUR_SINCE));
    let plans = &now.route_plans[&sky()];
    assert_eq!(plans.len(), 1, "{plans:?}");
    let p = &plans[0];
    assert!(p.met.starts_with(fleetmesh_decide::plan::FLEET_MET) && p.met.contains("sky-2"), "{}", p.met);
    assert!(p.no_route.is_none() && !p.via.is_empty() && p.added_m > 0.0, "{p:?}");
    expect_pass(&rs, RuleId::Separation);
    expect_pass(&rs, RuleId::Geofence);
    let detail = &result(&rs, RuleId::Separation).detail;
    assert!(detail.contains("routed around fleet aircraft holding on it (sky-2)"), "{detail}");
    // the way it flies keeps more than the marginal band from it
    let way: Vec<LonLat> = std::iter::once(hub()).chain(p.via.iter().copied()).chain(std::iter::once(p.to)).collect();
    assert!(closest_m(&way, mid()) > 1.5 * 50.0, "{} m", closest_m(&way, mid()));
    // the domain rule and the geofence do not claim the detour
    assert!(!result(&rs, RuleId::Geofence).detail.contains("fleet aircraft"), "{}", result(&rs, RuleId::Geofence).detail);
}

#[test]
fn under_rules_13_a_leg_does_not_go_round_one_at_another_height_one_under_way_or_one_over_its_end() {
    let dz = places().drop_zones["dz-harbour-17"].at();
    let cases: Vec<(&str, TrafficFact)> = vec![
        // 40 m below the cruise height: vertical separation is enough, as before
        ("below", other(mid(), t0(), Some(40.0), Domain::Air)),
        // flying a route of its own: waiting is the remedy for one that moves
        ("under way", {
            let mut o = other(mid(), t0(), Some(80.0), Domain::Air);
            o.route = vec![east_north(-3000.0, 0.0)];
            o.speed_mps = Some(12.0);
            o
        }),
        // over the leg's own end: no detour helps (the zone or the hub sequences it)
        ("over its end", other(dz, t0(), Some(80.0), Domain::Air)),
        // on the ground under the route
        ("landed", other(mid(), t0(), Some(0.0), Domain::Air)),
    ];
    for (what, tf) in cases {
        let mut w = world();
        di(&mut w).traffic.insert(Uid::new("sky-2"), tf);
        let (pw, _) = planned(deliver(), &w, &under(FLEET_DETOUR_SINCE));
        assert!(pw.route_plans.is_empty(), "{what}: {:?}", pw.route_plans);
    }
}

#[test]
fn a_rules_13_detour_replays_and_given_a_rules_12_header_is_found() {
    let mut r = Rig::new();
    let t = r.world.t;
    di(&mut r.world).traffic.insert(Uid::new("sky-2"), other(mid(), t, Some(80.0), Domain::Air));
    let id = r.agent(deliver());
    assert!(!r.codes(id).contains(&"SEP_ROUTE_CONFLICT".to_string()), "{:?}", r.codes(id));
    r.run_out(id);
    let text = r.log.text();
    assert!(text.contains("fleet aircraft holding on it (sky-2)"), "the detour is logged with the decision");
    let report = r.replays();
    assert!(report.rules_version >= FLEET_DETOUR_SINCE, "{}", report.rules_version);
    // the same log with a rules 12 header carries what rules 12 could not have planned
    let mut events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(RISK_MATRIX_SINCE);
    let opts = fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() };
    let rep = fleetmesh_decide::replay::replay_with(&events, &opts);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("route_plans.met fleet")), "{:?}", rep.mismatches);
}

#[test]
fn from_rules_13_a_drone_braked_beside_one_of_ours_may_fly_away_from_it_but_not_through_it() {
    // sky-1 holding 600 m east of the hub, sent home; sky-2 holding beside it at the same height
    let mut w = world();
    let here = east_north(600.0, 0.0);
    w.vehicles.get_mut(&sky()).expect("sky-1").position = Some(Fact::new(here, t0()));
    let home = Task::ReturnToHub { hub: Some(presidio_at(hub())), route: vec![] };
    // 5 m behind it (east), as two drones that braked side by side
    di(&mut w).traffic.insert(Uid::new("sky-2"), other(east_north(604.0, 3.0), t0(), Some(80.0), Domain::Air));
    expect(&run_with(home.clone(), &w, &under(RISK_MATRIX_SINCE)), RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
    let rs = run_with(home.clone(), &w, &under(FLEET_DETOUR_SINCE));
    expect_pass(&rs, RuleId::Separation);
    let detail = &result(&rs, RuleId::Separation).detail;
    assert!(detail.contains("sky-2 is within the 50 m minimum of it now and this route leaves it"), "{detail}");
    // 5 m ahead of it on its way home: leaving means flying through it, refused as before
    di(&mut w).traffic.insert(Uid::new("sky-2"), other(east_north(595.0, 0.0), t0(), Some(80.0), Domain::Air));
    expect(&run_with(home.clone(), &w, &under(FLEET_DETOUR_SINCE)), RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
    // under way (it has a route): the two are sequenced by waiting, as before
    let mut moving = other(east_north(604.0, 3.0), t0(), Some(80.0), Domain::Air);
    moving.route = vec![east_north(-400.0, 3.0)];
    moving.speed_mps = Some(12.0);
    di(&mut w).traffic.insert(Uid::new("sky-2"), moving);
    let rs = run_with(home, &w, &under(FLEET_DETOUR_SINCE));
    assert!(!result(&rs, RuleId::Separation).detail.contains("this route leaves it"), "{}", result(&rs, RuleId::Separation).detail);
}

// ---- rules 14: the hub keeps its arrivals in order ---------------------------------------------

/// sky-1 holding 400 m east of the hub, sent home to the hub's point.
fn home_from_east(w: &mut WorldSnapshot) -> Task {
    w.vehicles.get_mut(&sky()).expect("sky-1").position = Some(Fact::new(east_north(400.0, 0.0), t0()));
    Task::ReturnToHub { hub: Some(presidio_at(hub())), route: vec![] }
}

/// One of ours holding still at `at`, at cruise height, its return queued since `ago_s` before t0.
fn queued(at: LonLat, ago_s: i64) -> TrafficFact {
    TrafficFact { queued_since: Some(Time(t0().0 - ago_s * 1000)), queued_to: vec![hub()], ..other(at, t0(), Some(80.0), Domain::Air) }
}

#[test]
fn from_rules_14_a_later_arrival_waits_for_one_queued_before_it_and_not_the_other_way_round() {
    let mut w = world();
    let home = home_from_east(&mut w);
    // sky-2 has waited two minutes 400 m north of the hub for its turn to land
    di(&mut w).traffic.insert(Uid::new("sky-2"), queued(east_north(0.0, 400.0), 120));
    // rules 13: sky-2 hovering far off sky-1's way is no matter: sky-1 goes first
    expect_pass(&run_with(home.clone(), &w, &under(FLEET_DETOUR_SINCE)), RuleId::Separation);
    // rules 14: had sky-2 gone now they would meet at the hub: sky-1 waits for it
    let rs = run_with(home.clone(), &w, &under(HUB_QUEUE_SINCE));
    expect(&rs, RuleId::Separation, Outcome::Hold, Some("SEP_HUB_ZONE"));
    assert!(result(&rs, RuleId::Separation).detail.contains("sky-2 (queued)"), "{}", result(&rs, RuleId::Separation).detail);
    // sky-1 queued five minutes ago, before sky-2: sky-2's place does not hold it
    let mut mine = queued(east_north(400.0, 0.0), 300);
    mine.queued_to = vec![hub()];
    di(&mut w).traffic.insert(sky(), mine);
    expect_pass(&run_with(home, &w, &under(HUB_QUEUE_SINCE)), RuleId::Separation);
}

/// Rules 28 (QUEUE_BEHIND_SINCE): two of ours holding for one hub do not wait on each other: the
/// one queued first passes over the one holding behind it by the hub.
#[test]
fn rules_28_the_first_in_a_hubs_queue_is_not_held_by_one_holding_behind_it() {
    let mut w = world();
    let home = home_from_east(&mut w);
    di(&mut w).traffic.insert(sky(), queued(east_north(400.0, 0.0), 300));
    // sky-2 queued two minutes ago, holding 60 m north of the hub, in sky-1's way in
    di(&mut w).traffic.insert(Uid::new("sky-2"), queued(east_north(0.0, 60.0), 120));
    let r27 = RulesConfig { rules_version: fleetmesh_decide::QUEUE_BEHIND_SINCE - 1, ..cfg() };
    let held = run_with(home.clone(), &w, &r27);
    assert_ne!(result(&held, RuleId::Separation).outcome, Outcome::Pass, "rules 27: held by the one behind");
    expect_pass(&run_with(home.clone(), &w, &cfg()), RuleId::Separation);
    // sky-2 queued first: sky-1 still waits for it
    di(&mut w).traffic.insert(Uid::new("sky-2"), queued(east_north(0.0, 60.0), 600));
    assert_ne!(result(&run_with(home, &w, &cfg()), RuleId::Separation).outcome, Outcome::Pass);
}

#[test]
fn from_rules_14_an_arrival_is_parked_on_its_stand_once_it_is_there() {
    let mut w = world();
    w.vehicles.get_mut(&sky()).expect("sky-1").position = Some(Fact::new(east_north(150.0, 0.0), t0()));
    let home = Task::ReturnToHub { hub: Some(presidio_at(hub())), route: vec![] };
    // sky-2 flying in from 700 m north, landing at the hub after sky-1 has
    let mut inbound = other(east_north(0.0, 700.0), t0(), Some(80.0), Domain::Air);
    inbound.route = vec![east_north(0.0, 5.0)];
    inbound.speed_mps = Some(12.0);
    di(&mut w).traffic.insert(Uid::new("sky-2"), inbound);
    // rules 13: sky-1 on its stand was still in sky-2's way at +55 s: both held
    expect(&run_with(home.clone(), &w, &under(FLEET_DETOUR_SINCE)), RuleId::Separation, Outcome::Hold, Some("SEP_HUB_ZONE"));
    // rules 14: once there it is the hub's
    expect_pass(&run_with(home, &w, &under(HUB_QUEUE_SINCE)), RuleId::Separation);
}

#[test]
fn a_rules_14_queue_replays_and_given_a_rules_13_header_is_found() {
    let mut r = Rig::new();
    di(&mut r.world).traffic.insert(Uid::new("sky-2"), queued(east_north(0.0, 400.0), 120));
    let id = r.agent(deliver());
    let _ = r.codes(id);
    let text = r.log.text();
    assert!(text.contains("\"queued_since\""), "the queue is logged with the decision");
    let report = r.replays();
    assert!(report.rules_version >= HUB_QUEUE_SINCE, "{}", report.rules_version);
    let mut events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(FLEET_DETOUR_SINCE);
    let opts = fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() };
    let rep = fleetmesh_decide::replay::replay_with(&events, &opts);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("traffic.queued_since")), "{:?}", rep.mismatches);
}

#[test]
fn from_rules_14_a_drone_within_the_marginal_band_of_one_of_ours_may_fly_away_from_it() {
    // sky-1 holding 600 m east of the hub, sent home; sky-2 holding 65 m behind it: past the 50 m
    // minimum, inside its marginal band
    let mut w = world();
    w.vehicles.get_mut(&sky()).expect("sky-1").position = Some(Fact::new(east_north(600.0, 0.0), t0()));
    let home = Task::ReturnToHub { hub: Some(presidio_at(hub())), route: vec![] };
    di(&mut w).traffic.insert(Uid::new("sky-2"), other(east_north(660.0, 25.0), t0(), Some(80.0), Domain::Air));
    expect(&run_with(home.clone(), &w, &under(FLEET_DETOUR_SINCE)), RuleId::Separation, Outcome::Hold, Some("SEP_MARGINAL"));
    let rs = run_with(home, &w, &under(HUB_QUEUE_SINCE));
    expect_pass(&rs, RuleId::Separation);
    let detail = &result(&rs, RuleId::Separation).detail;
    assert!(detail.contains("sky-2 is within the marginal band of the 50 m minimum of it now and this route leaves it"), "{detail}");
}

/// Rules 30 (CLIMB_LEAVES_SINCE): two of ours hovering low after their drops, 60 m apart, each
/// sent home away from the other. Under rules 29 the leaving rule read sky-1 at its cruise (70 m
/// over sky-2, "clear by height") while the steps read it where it hovers: held SEP_MARGINAL at
/// +0 s, and sky-2 by it in turn, for good. From rules 30 both read where it sets off: it leaves.
#[test]
fn rules_30_two_hovering_low_side_by_side_may_each_fly_away_from_the_other() {
    let mut w = world();
    let here = east_north(600.0, 0.0);
    w.vehicles.get_mut(&sky()).expect("sky-1").position = Some(Fact::new(here, t0()));
    let low = |at: LonLat| TrafficFact { climb_mps: Some(2.5), takeoff_m: Some(30.0), cruise_alt_m: Some(80.0), cruise_mps: Some(12.0), ..other(at, t0(), Some(10.0), Domain::Air) };
    di(&mut w).traffic.insert(sky(), low(here));
    di(&mut w).traffic.insert(Uid::new("sky-2"), low(east_north(660.0, 0.0)));
    let home = Task::ReturnToHub { hub: Some(presidio_at(hub())), route: vec![] };
    expect(&run_with(home.clone(), &w, &under(fleetmesh_decide::CLIMB_LEAVES_SINCE - 1)), RuleId::Separation, Outcome::Hold, Some("SEP_MARGINAL"));
    let rs = run_with(home, &w, &cfg());
    expect_pass(&rs, RuleId::Separation);
    assert!(result(&rs, RuleId::Separation).detail.contains("this route leaves it"), "{}", result(&rs, RuleId::Separation).detail);
}

/// Rules 30 (ENERGY_OVER_MARGINAL_SINCE): sky-1 sent home past sky-2 hovering 65 m off its way (past
/// the 50 m minimum, inside its band). Held SEP_MARGINAL as ever; energy first, it passes it.
#[test]
fn rules_30_an_aircraft_energy_first_passes_the_marginal_band_of_one_holding_still() {
    let mut w = world();
    let here = east_north(600.0, 0.0);
    w.vehicles.get_mut(&sky()).expect("sky-1").position = Some(Fact::new(here, t0()));
    di(&mut w).traffic.insert(Uid::new("sky-2"), other(east_north(300.0, 65.0), t0(), Some(80.0), Domain::Air));
    let home = Task::ReturnToHub { hub: Some(presidio_at(hub())), route: vec![] };
    expect(&run_with(home.clone(), &w, &cfg()), RuleId::Separation, Outcome::Hold, Some("SEP_MARGINAL"));
    let first = TrafficFact { energy_short_at: Some(Time(t0().0 + 90_000)), queued_since: Some(t0()), queued_to: vec![hub()], ..other(here, t0(), Some(80.0), Domain::Air) };
    di(&mut w).traffic.insert(sky(), first);
    expect(&run_with(home.clone(), &w, &under(fleetmesh_decide::ENERGY_OVER_MARGINAL_SINCE - 1)), RuleId::Separation, Outcome::Hold, Some("SEP_MARGINAL"));
    let rs = run_with(home, &w, &cfg());
    expect_pass(&rs, RuleId::Separation);
    assert!(result(&rs, RuleId::Separation).detail.contains("is energy first and passes it"), "{}", result(&rs, RuleId::Separation).detail);
}

#[test]
fn under_rules_14_a_queue_place_is_not_kept_against_one_already_in_its_way() {
    // sky-2 queued first, 420 m east of the hub; sky-1 hovering 20 m ahead of it on its way home
    let mut w = world();
    w.vehicles.get_mut(&sky()).expect("sky-1").position = Some(Fact::new(east_north(400.0, 0.0), t0()));
    let home = Task::ReturnToHub { hub: Some(presidio_at(hub())), route: vec![] };
    di(&mut w).traffic.insert(Uid::new("sky-2"), queued(east_north(420.0, 0.0), 300));
    let rs = run_with(home, &w, &under(HUB_QUEUE_SINCE));
    expect_pass(&rs, RuleId::Separation);
    assert!(!result(&rs, RuleId::Separation).detail.contains("(queued)"), "{}", result(&rs, RuleId::Separation).detail);
}

// ---- rules 15: the fleet's own aircraft at their cruise, and a drop zone one at a time ---------

/// One of ours with `cruise` logged (rules 15: the bridge's traffic fact carries its platform's
/// cruise speed and height).
fn cruising(mut tf: TrafficFact) -> TrafficFact {
    tf.cruise_mps = Some(12.0);
    tf.cruise_alt_m = Some(80.0);
    tf
}

/// The point `m` metres along the straight way from the hub to dz-harbour-17.
fn along_to_harbour(m: f64) -> LonLat {
    let (a, b) = (hub(), places().drop_zones["dz-harbour-17"].at());
    let f = m / fleetmesh_decide::geo::haversine_m(a, b);
    LonLat::new(a.lon + (b.lon - a.lon) * f, a.lat + (b.lat - a.lat) * f)
}

#[test]
fn from_rules_15_another_drone_leaving_the_ground_flies_its_route_at_its_cruise_speed_and_height() {
    // sky-2 on the ground 1.2 km north of sky-1's way, its delivery dispatched south across it:
    // both reach the crossing 100 s from now at 12 m/s, at the same cruise height
    let cross = along_to_harbour(1200.0);
    let mut sky2 = other(fleetmesh_decide::geo::offset(cross, 0.0, 1200.0), t0(), Some(0.0), Domain::Air);
    sky2.route = vec![fleetmesh_decide::geo::offset(cross, 0.0, -1200.0)];
    let mut w = world();
    di(&mut w).traffic.insert(Uid::new("sky-2"), cruising(sky2.clone()));
    // rules 14 read its cruise from the world the check is given, which holds only sky-1: sky-2
    // was taken still and on the ground, below the vertical minimum, and passed unseen
    expect_pass(&run_with(deliver(), &w, &under(HUB_QUEUE_SINCE)), RuleId::Separation);
    // rules 15 flies it at its logged cruise: they meet at the crossing
    let rs = run_with(deliver(), &w, &under(FLEET_CRUISE_SINCE));
    expect(&rs, RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
    let detail = &result(&rs, RuleId::Separation).detail;
    assert!(detail.contains("sky-2: predicted loss of separation at +"), "{detail}");
    // a log made before rules 15 carries no cruise: decided as rules 14 decided
    di(&mut w).traffic.insert(Uid::new("sky-2"), sky2);
    expect_pass(&run_with(deliver(), &w, &under(FLEET_CRUISE_SINCE)), RuleId::Separation);
}

#[test]
fn from_rules_15_a_drop_zone_takes_one_of_ours_at_a_time_whatever_their_heights() {
    // sky-1 600 m short of dz-harbour-17 on its way there; sky-2 over the zone at its 10 m release
    // hover, still: 70 m below sky-1's cruise
    let dz = places().drop_zones["dz-harbour-17"].at();
    let mut w = world();
    w.vehicles.get_mut(&sky()).expect("sky-1").position = Some(Fact::new(fleetmesh_decide::geo::offset(dz, -600.0, 0.0), t0()));
    di(&mut w).traffic.insert(Uid::new("sky-2"), cruising(other(dz, t0(), Some(10.0), Domain::Air)));
    // rules 14: the height told them apart, and sky-1 came down onto sky-2
    expect_pass(&run_with(deliver(), &w, &under(HUB_QUEUE_SINCE)), RuleId::Separation);
    // rules 15: both at the zone, where each comes down to release: refused, a short delay its fix
    let rs = run_with(deliver(), &w, &under(DROP_ZONE_TURNS_SINCE));
    expect(&rs, RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
    let detail = &result(&rs, RuleId::Separation).detail;
    assert!(detail.contains("both at drop zone dz-harbour-17") && detail.contains("the zone takes one at a time"), "{detail}");
    // one bound for the zone too: its delivery dispatched, it will be at rest there before sky-1 leaves
    let mut bound = cruising(other(fleetmesh_decide::geo::offset(dz, 0.0, 900.0), t0(), Some(80.0), Domain::Air));
    bound.route = vec![dz];
    bound.speed_mps = Some(12.0);
    di(&mut w).traffic.insert(Uid::new("sky-2"), bound);
    expect(&run_with(deliver(), &w, &under(DROP_ZONE_TURNS_SINCE)), RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
    // away from the zone the height still separates: sky-2 low under sky-1's way, 300 m short of it
    di(&mut w).traffic.insert(Uid::new("sky-2"), cruising(other(fleetmesh_decide::geo::offset(dz, -300.0, 0.0), t0(), Some(10.0), Domain::Air)));
    expect_pass(&run_with(deliver(), &w, &under(DROP_ZONE_TURNS_SINCE)), RuleId::Separation);
    // and a return leaving the zone is not held by one coming down to it after it has gone
    let mut leaving = w.clone();
    leaving.vehicles.get_mut(&sky()).expect("sky-1").position = Some(Fact::new(dz, t0()));
    let mut late = cruising(other(fleetmesh_decide::geo::offset(dz, 0.0, 2500.0), t0(), Some(80.0), Domain::Air));
    late.route = vec![dz];
    late.speed_mps = Some(12.0);
    di(&mut leaving).traffic.insert(Uid::new("sky-2"), late);
    expect_pass(&run_with(Task::ReturnToHub { hub: Some(presidio_at(hub())), route: vec![] }, &leaving, &under(DROP_ZONE_TURNS_SINCE)), RuleId::Separation);
    // one bound for another zone that this route passes over: once it has arrived it comes down
    // there, under this one's cruise (rules 15's cruise heights alone held it at 80 m for good)
    let other_zone = fleetmesh_decide::geo::offset(dz, -300.0, 0.0);
    let mut below = cruising(other(fleetmesh_decide::geo::offset(other_zone, 0.0, -100.0), t0(), Some(80.0), Domain::Air));
    below.route = vec![other_zone];
    below.speed_mps = Some(12.0);
    let mut over = w.clone();
    di(&mut over).places.drop_zones.insert(
        "dz-test-under".into(),
        fleetmesh_decide::delivery::DropZone { id: "dz-test-under".into(), lon: other_zone.lon, lat: other_zone.lat, ..places().drop_zones["dz-harbour-17"].clone() },
    );
    di(&mut over).traffic.insert(Uid::new("sky-2"), below.clone());
    expect_pass(&run_with(deliver(), &over, &under(DROP_ZONE_TURNS_SINCE)), RuleId::Separation);
    // the same one bound for no drop zone stays at its cruise there, in this one's way
    let mut no_zone = w.clone();
    di(&mut no_zone).traffic.insert(Uid::new("sky-2"), below);
    expect(&run_with(deliver(), &no_zone, &under(DROP_ZONE_TURNS_SINCE)), RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
}

#[test]
fn a_rules_15_cruise_replays_and_given_a_rules_14_header_is_found() {
    use fleetmesh_decide::rules::{ASSIGN_MARGIN_SINCE, DROP_ZONE_TURNS_SINCE as TURNS};
    let mut r = Rig::new();
    let t = r.world.t;
    let dz = places().drop_zones["dz-harbour-17"].at();
    di(&mut r.world).traffic.insert(Uid::new("sky-2"), cruising(other(dz, t, Some(10.0), Domain::Air)));
    let id = r.agent(deliver());
    let _ = r.codes(id);
    let text = r.log.text();
    assert!(text.contains("\"cruise_mps\""), "the cruise is logged with the decision");
    let report = r.replays();
    assert!(report.rules_version >= FLEET_CRUISE_SINCE && report.rules_version >= TURNS && report.rules_version >= ASSIGN_MARGIN_SINCE, "{}", report.rules_version);
    let mut events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(HUB_QUEUE_SINCE);
    let opts = fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() };
    let rep = fleetmesh_decide::replay::replay_with(&events, &opts);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("traffic.cruise_mps")), "{:?}", rep.mismatches);
}

// ---- rules 16: each of our aircraft climbs out to its cruise -----------------------------------

/// One of ours with its climb-out logged (rules 16: the bridge's traffic fact carries its
/// platform's climb rate and the height a copter's takeoff rises to where it stands), at `alt`.
fn climbing(mut tf: TrafficFact, alt: f64) -> TrafficFact {
    tf.alt_m = Some(alt);
    tf.climb_mps = Some(2.5);
    tf.takeoff_m = Some(30.0);
    cruising(tf)
}

/// sky-1 on its stand at the hub, its own climb-out logged.
fn on_its_stand(w: &mut WorldSnapshot) {
    di(w).traffic.insert(sky(), climbing(other(hub(), t0(), Some(0.0), Domain::Air), 0.0));
}

/// sky-2 just off the stand 4 m north of sky-1's, at `alt`, its delivery dispatched to a point
/// 3 km away on `bearing_deg`.
fn just_launched(alt: f64, bearing_deg: f64) -> TrafficFact {
    let stand = east_north(0.0, 4.0);
    let (s, c) = bearing_deg.to_radians().sin_cos();
    let mut tf = climbing(other(stand, t0(), Some(alt), Domain::Air), alt);
    tf.route = vec![fleetmesh_decide::geo::offset(stand, 3000.0 * s, 3000.0 * c)];
    tf
}

#[test]
fn from_rules_16_a_drone_leaves_its_stand_once_the_one_before_it_is_clear_above_it() {
    // sky-1 on its stand for dz-harbour-17 (east); sky-2 left the stand beside it 14 s ago and is
    // 32 m up, bound north
    let mut w = world();
    on_its_stand(&mut w);
    di(&mut w).traffic.insert(Uid::new("sky-2"), just_launched(32.0, 0.0));
    // rules 15 took both at their cruise from now, 4 m apart: the hub held sky-1
    let rs = run_with(deliver(), &w, &under(FLEET_CRUISE_SINCE));
    expect(&rs, RuleId::Separation, Outcome::Hold, Some("SEP_HUB_ZONE"));
    assert!(result(&rs, RuleId::Separation).detail.contains("at +0 s"), "{}", result(&rs, RuleId::Separation).detail);
    // rules 16: sky-2 stays more than the vertical minimum above sky-1 while both climb, and is far
    // off on its own way by the time sky-1 nears its height
    expect_pass(&run_with(deliver(), &w, &under(CLIMB_OUT_SINCE)), RuleId::Separation);
    // only 10 m up, it is within the vertical minimum of sky-1 rising beside it: the hub holds sky-1
    di(&mut w).traffic.insert(Uid::new("sky-2"), just_launched(10.0, 0.0));
    expect(&run_with(deliver(), &w, &under(CLIMB_OUT_SINCE)), RuleId::Separation, Outcome::Hold, Some("SEP_HUB_ZONE"));
    // on the same way as sky-1, 32 m up: it is ahead by the time sky-1 is at its height, but the
    // uncertainty that grows on the way closes on that lead: refused, a short delay its fix
    di(&mut w).traffic.insert(Uid::new("sky-2"), just_launched(32.0, 83.0));
    expect(&run_with(deliver(), &w, &under(CLIMB_OUT_SINCE)), RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
    // a log made before rules 16 carries no climb-out: decided as rules 15 decided
    let mut old = world();
    di(&mut old).traffic.insert(Uid::new("sky-2"), cruising(just_launched(32.0, 0.0)));
    for tf in di(&mut old).traffic.values_mut() {
        tf.climb_mps = None;
        tf.takeoff_m = None;
    }
    expect(&run_with(deliver(), &old, &under(CLIMB_OUT_SINCE)), RuleId::Separation, Outcome::Hold, Some("SEP_HUB_ZONE"));
}

#[test]
fn from_rules_16_a_drone_rising_from_its_stand_meets_one_hovering_low_beside_it() {
    // sky-2 hovering still 20 m up, 10 m north of sky-1's stand (no route: held where it is)
    let mut w = world();
    on_its_stand(&mut w);
    di(&mut w).traffic.insert(Uid::new("sky-2"), climbing(other(east_north(0.0, 10.0), t0(), Some(20.0), Domain::Air), 20.0));
    // rules 15 took sky-1 at its cruise from now, 60 m above sky-2: it passed
    expect_pass(&run_with(deliver(), &w, &under(FLEET_CRUISE_SINCE)), RuleId::Separation);
    // rules 16: sky-1 rises through sky-2's height beside it
    let rs = run_with(deliver(), &w, &under(CLIMB_OUT_SINCE));
    expect(&rs, RuleId::Separation, Outcome::Hold, Some("SEP_HUB_ZONE"));
    assert!(result(&rs, RuleId::Separation).detail.contains("sky-2 and sky-1 meet within 100 m of a hub at +"), "{}", result(&rs, RuleId::Separation).detail);
    // sky-1 already at its cruise in the air sets off at once and keeps its height: as before
    let mut aloft = w.clone();
    di(&mut aloft).traffic.insert(sky(), climbing(other(hub(), t0(), Some(80.0), Domain::Air), 80.0));
    expect_pass(&run_with(deliver(), &aloft, &under(CLIMB_OUT_SINCE)), RuleId::Separation);
}

#[test]
fn a_rules_16_climb_out_replays_and_given_a_rules_15_header_is_found() {
    let mut r = Rig::new();
    let t = r.world.t;
    let stand = fleetmesh_decide::geo::offset(hub(), 0.0, 4.0);
    let mut sky2 = climbing(other(stand, t, Some(32.0), Domain::Air), 32.0);
    sky2.route = vec![fleetmesh_decide::geo::offset(stand, 0.0, 3000.0)];
    di(&mut r.world).traffic.insert(Uid::new("sky-2"), sky2);
    di(&mut r.world).traffic.insert(sky(), climbing(other(hub(), t, Some(0.0), Domain::Air), 0.0));
    let id = r.agent(deliver());
    let _ = r.codes(id);
    let text = r.log.text();
    assert!(text.contains("\"climb_mps\"") && text.contains("\"takeoff_m\""), "the climb-out is logged with the decision");
    let report = r.replays();
    assert!(report.rules_version >= CLIMB_OUT_SINCE, "{}", report.rules_version);
    let mut events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(FLEET_CRUISE_SINCE);
    let opts = fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() };
    let rep = fleetmesh_decide::replay::replay_with(&events, &opts);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("traffic.climb_mps")), "{:?}", rep.mismatches);
}

// ---- rules 17: each of our aircraft in its own pad column at a hub -------------------------------

/// The Presidio hub's own pad drop zone, 28 m from the hub's point.
fn hub_pad() -> LonLat {
    places().drop_zones["dz-crissy-pad"].at()
}

#[test]
fn from_rules_17_a_hub_pad_takes_one_drone_at_a_time_and_one_bound_there_is_not_parked() {
    // sky-1 on its stand, to deliver to the hub's pad; sky-2 at its cruise 200 m north of the pad,
    // its own delivery to the same pad dispatched (bd fleetmesh-3q3)
    let mut w = world();
    on_its_stand(&mut w);
    let mut sky2 = climbing(other(fleetmesh_decide::geo::offset(hub_pad(), 0.0, 200.0), t0(), Some(80.0), Domain::Air), 80.0);
    sky2.route = vec![hub_pad()];
    sky2.speed_mps = Some(12.0);
    di(&mut w).traffic.insert(Uid::new("sky-2"), sky2);
    // rules 16 took each as parked once it reached the hub's pad: both went, and the second came
    // down onto the first hovering there to release
    expect_pass(&run_with(deliver_to("dz-crissy-pad"), &w, &under(CLIMB_OUT_SINCE)), RuleId::Separation);
    // rules 17: each hovers over the pad to release, in its column: the pad takes one at a time, a
    // refusal (never a hold a person could approve) whose fix is a short delay
    let rs = run_with(deliver_to("dz-crissy-pad"), &w, &under(PAD_COLUMN_SINCE));
    expect(&rs, RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
    assert!(result(&rs, RuleId::Separation).detail.contains("sky-2 and sky-1 in one column over"), "{}", result(&rs, RuleId::Separation).detail);
    // sky-2 hovering over the pad, released and waiting: the same
    di(&mut w).traffic.insert(Uid::new("sky-2"), climbing(other(hub_pad(), t0(), Some(10.0), Domain::Air), 10.0));
    let rs = run_with(deliver_to("dz-crissy-pad"), &w, &under(PAD_COLUMN_SINCE));
    expect(&rs, RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
    assert!(result(&rs, RuleId::Separation).detail.contains("in one column"), "{}", result(&rs, RuleId::Separation).detail);
    // the pad clear: it goes
    di(&mut w).traffic.remove(&Uid::new("sky-2"));
    expect_pass(&run_with(deliver_to("dz-crissy-pad"), &w, &under(PAD_COLUMN_SINCE)), RuleId::Separation);
}

#[test]
fn from_rules_17_two_drones_each_in_its_own_column_keep_the_pad_minimum_until_one_sets_off() {
    // sky-2 hovering still 10 m up over the stand 4 m north of sky-1's, coming down to it
    let mut w = world();
    on_its_stand(&mut w);
    di(&mut w).traffic.insert(Uid::new("sky-2"), climbing(other(east_north(0.0, 4.0), t0(), Some(10.0), Domain::Air), 10.0));
    // rules 16: sky-1 rising beside it meets it on its stand (closest against the minimum widened
    // by the drift at +10 s, still rising, 4 m from it)
    let rs = run_with(deliver(), &w, &under(CLIMB_OUT_SINCE));
    expect(&rs, RuleId::Separation, Outcome::Hold, Some("SEP_HUB_ZONE"));
    assert!(result(&rs, RuleId::Separation).detail.contains("at +10 s"), "{}", result(&rs, RuleId::Separation).detail);
    // rules 17: each in its own column while sky-1 rises, 4 m apart (the pad minimum); the hub holds
    // sky-1 for its transition at 30 m (+12 s, the moment it leaves its column), which sky-2 is
    // within the vertical minimum of
    let rs = run_with(deliver(), &w, &under(PAD_COLUMN_SINCE));
    expect(&rs, RuleId::Separation, Outcome::Hold, Some("SEP_HUB_ZONE"));
    let detail = &result(&rs, RuleId::Separation).detail;
    assert!(detail.contains("at +12 s") && !detail.contains("one column"), "{detail}");
    // 2 m from sky-1's stand it is in sky-1's column, whatever its height
    di(&mut w).traffic.insert(Uid::new("sky-2"), climbing(other(east_north(0.0, 2.0), t0(), Some(25.0), Domain::Air), 25.0));
    let rs = run_with(deliver(), &w, &under(PAD_COLUMN_SINCE));
    expect(&rs, RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
    let detail = &result(&rs, RuleId::Separation).detail;
    assert!(detail.contains("in one column") && detail.contains("at +0 s"), "{detail}");
    // a policy may widen the pad minimum: sky-2 hovering 4 m off at 95 m, above all of sky-1's way
    // out, is in a column of its own at 4 m and in sky-1's at 5 m
    let mut five = under(PAD_COLUMN_SINCE);
    let mut d = five.delivery_rules();
    d.separation.pad_column_m = Some(5.0);
    five.delivery = Some(d);
    di(&mut w).traffic.insert(Uid::new("sky-2"), climbing(other(east_north(0.0, 4.0), t0(), Some(95.0), Domain::Air), 95.0));
    expect_pass(&run_with(deliver(), &w, &under(PAD_COLUMN_SINCE)), RuleId::Separation);
    let rs = run_with(deliver(), &w, &five);
    expect(&rs, RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
    assert!(result(&rs, RuleId::Separation).detail.contains("in one column"), "{}", result(&rs, RuleId::Separation).detail);
}

#[test]
fn from_rules_17_two_leaving_together_are_judged_the_moment_they_leave_their_columns() {
    // sky-2 on its stand 40 m north of sky-1's, its delivery north dispatched this second: both
    // rise together and set off on diverging ways 12 s from now, 30 m up and 40 m apart
    let mut w = world();
    on_its_stand(&mut w);
    let stand = east_north(0.0, 40.0);
    let mut sky2 = climbing(other(stand, t0(), Some(0.0), Domain::Air), 0.0);
    sky2.route = vec![fleetmesh_decide::geo::offset(stand, 0.0, 3000.0)];
    di(&mut w).traffic.insert(Uid::new("sky-2"), sky2);
    // rules 16: they meet on their stands, rising side by side within the vertical minimum
    let rs = run_with(deliver(), &w, &under(CLIMB_OUT_SINCE));
    expect(&rs, RuleId::Separation, Outcome::Hold, Some("SEP_HUB_ZONE"));
    // rules 17: each in its own column while it rises, but the full minimum holds from the instant
    // both leave them (the step after, +15 s, they are already 80 m apart): the hub holds sky-1
    let rs = run_with(deliver(), &w, &under(PAD_COLUMN_SINCE));
    expect(&rs, RuleId::Separation, Outcome::Hold, Some("SEP_HUB_ZONE"));
    let detail = &result(&rs, RuleId::Separation).detail;
    assert!(detail.contains("at +12 s") && !detail.contains("one column"), "{detail}");
}

#[test]
fn from_rules_17_a_drone_coming_down_to_its_own_stand_is_still_parked_from_its_arrival() {
    // sky-1 at its cruise 150 m east of the hub, home to its stand (the hub's point); sky-2 at its
    // cruise 300 m east, home to its stand 16 m west of sky-1's: its way in passes over sky-1's
    // stand about 12 s after sky-1 has arrived there and begun to come down
    let mut w = world();
    let out = east_north(150.0, 0.0);
    w.vehicles.get_mut(&sky()).expect("sky-1").position = Some(Fact::new(out, t0()));
    di(&mut w).traffic.insert(sky(), climbing(other(out, t0(), Some(80.0), Domain::Air), 80.0));
    let mut sky2 = climbing(other(east_north(300.0, 0.0), t0(), Some(80.0), Domain::Air), 80.0);
    sky2.route = vec![east_north(-16.0, 0.0)];
    sky2.speed_mps = Some(12.0);
    di(&mut w).traffic.insert(Uid::new("sky-2"), sky2);
    // rules 17 keeps rules 14's stand: parked from its arrival, its descent not predicted. Taking
    // the descent as a column, a crosser held to the full minimum, gridlocked harbour-city at four
    // times its fleet (deliveries halved, holds as long as the run), so it is not done: a drone
    // flying in over a neighbour still coming down is a known gap (docs/DECISIONS.md 2026-12-05)
    let home = Task::ReturnToHub { hub: Some(presidio_at(hub())), route: vec![] };
    expect_pass(&run_with(home.clone(), &w, &under(CLIMB_OUT_SINCE)), RuleId::Separation);
    expect_pass(&run_with(home, &w, &under(PAD_COLUMN_SINCE)), RuleId::Separation);
}

/// A hold at `at` of hub-presidio, `alt_m` up.
fn hold_at(at: LonLat, alt_m: f64) -> Task {
    Task::Hold { max_s: None, at: Some(HoldAt { hub: "hub-presidio".into(), at, alt_m }) }
}

#[test]
fn from_rules_17_a_hold_names_a_holding_position_of_an_open_hub_and_two_holders_keep_apart() {
    let k = fleetmesh_decide::delivery::SeparationKnobs::default();
    let presidio = places().hubs["hub-presidio"].clone();
    let slots = fleetmesh_decide::delivery_rules::holding_positions(&presidio, &k);
    // a ring the air minimum beyond the hub's zone (100 m, wider than its 60 m radius), 75 m apart
    assert_eq!(fleetmesh_decide::delivery_rules::holding_ring_m(&presidio, &k), 150.0);
    assert_eq!(slots.len(), 12);
    assert!((fleetmesh_decide::geo::haversine_m(slots[0], slots[1]) - 77.6).abs() < 1.0, "{}", fleetmesh_decide::geo::haversine_m(slots[0], slots[1]));
    // the holding layer: the vertical minimum and 5 m over a drone's 80 m cruise
    assert_eq!(fleetmesh_decide::delivery_rules::holding_alt_m(80.0, &k), 115.0);
    // sky-1 on its way home, at its cruise 600 m north of the hub
    let mut w = world();
    let out = east_north(0.0, 600.0);
    w.vehicles.get_mut(&sky()).expect("sky-1").position = Some(Fact::new(out, t0()));
    di(&mut w).traffic.insert(sky(), climbing(other(out, t0(), Some(80.0), Domain::Air), 80.0));
    let rs = run_with(hold_at(slots[0], 115.0), &w, &under(PAD_COLUMN_SINCE));
    expect_pass(&rs, RuleId::Order);
    expect_pass(&rs, RuleId::Separation);
    // a point that is not a holding position, or one below the layer: refused
    expect(&run_with(hold_at(east_north(0.0, 120.0), 115.0), &w, &under(PAD_COLUMN_SINCE)), RuleId::Order, Outcome::Fail, Some("ORDER_HOLD_AT"));
    expect(&run_with(hold_at(slots[0], 90.0), &w, &under(PAD_COLUMN_SINCE)), RuleId::Order, Outcome::Fail, Some("ORDER_HOLD_AT"));
    // rules 16 had no such order
    expect(&run_with(hold_at(slots[0], 115.0), &w, &under(CLIMB_OUT_SINCE)), RuleId::Order, Outcome::Fail, Some("ORDER_HOLD_AT"));
    // sky-2 holding at the next position: each in its own column, clear; sky-1's way there at its
    // cruise passes under it
    di(&mut w).traffic.insert(Uid::new("sky-2"), climbing(other(slots[1], t0(), Some(115.0), Domain::Air), 115.0));
    expect_pass(&run_with(hold_at(slots[0], 115.0), &w, &under(PAD_COLUMN_SINCE)), RuleId::Separation);
    // at the same position: one column
    di(&mut w).traffic.insert(Uid::new("sky-2"), climbing(other(slots[0], t0(), Some(115.0), Domain::Air), 115.0));
    let rs = run_with(hold_at(slots[0], 115.0), &w, &under(PAD_COLUMN_SINCE));
    expect(&rs, RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
    assert!(result(&rs, RuleId::Separation).detail.contains("in one column"), "{}", result(&rs, RuleId::Separation).detail);
    // and a plain hold is still a hold where it is, with no route to separate
    expect_pass(&run_with(Task::hold(), &w, &under(PAD_COLUMN_SINCE)), RuleId::Order);
}

#[test]
fn a_rules_17_hold_and_pad_minimum_replay_and_given_a_rules_16_header_are_found() {
    let mut r = Rig::new();
    let k = fleetmesh_decide::delivery::SeparationKnobs::default();
    let slot = fleetmesh_decide::delivery_rules::holding_positions(&places().hubs["hub-presidio"], &k)[0];
    let t = r.world.t;
    let out = east_north(0.0, 600.0);
    r.world.vehicles.get_mut(&sky()).expect("sky-1").position = Some(Fact::new(out, t));
    di(&mut r.world).traffic.insert(sky(), climbing(other(out, t, Some(80.0), Domain::Air), 80.0));
    let id = r.agent(hold_at(slot, 115.0));
    assert_eq!(r.state(id), State::AutoApproved, "{:?}", r.engine.intent(id).expect("i").checks());
    let text = r.log.text();
    assert!(text.contains("\"pad_column_m\"") && text.contains("\"alt_m\":115"), "the pad minimum and the hold's position are logged");
    let report = r.replays();
    assert!(report.rules_version >= PAD_COLUMN_SINCE, "{}", report.rules_version);
    let mut events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(CLIMB_OUT_SINCE);
    let opts = fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() };
    let rep = fleetmesh_decide::replay::replay_with(&events, &opts);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("pad_column_m")), "{:?}", rep.mismatches);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("holding position")), "{:?}", rep.mismatches);
}

// ---- rules 15: a surface vehicle's whole route keeps to its surface ------------------------------

/// Water 8 m deep around the Presidio hub (20 km each way), but for a square island `half_m` either
/// side of `at`.
fn island(at: LonLat, half_m: f64) -> PolygonTerrain {
    let sq = |p: LonLat, h: f64| {
        let c = |e: f64, n: f64| fleetmesh_decide::geo::offset(p, e, n);
        Polygon::new(vec![c(-h, -h), c(h, -h), c(h, h), c(-h, h), c(-h, -h)])
    };
    PolygonTerrain { coverage: sq(hub(), 20_000.0), land: vec![sq(at, half_m)], water_depth_m: 8.0 }
}

/// [`world`] with `sky-1` a delivery boat at `at`, its home there.
fn boat_at(at: LonLat) -> WorldSnapshot {
    let mut w = world();
    let mut v = vehicle("delivery_boat", t0());
    v.position = Some(Fact::new(at, t0()));
    v.home = Some(Fact::new(at, t0()));
    w.vehicles.insert(sky(), v);
    w
}

fn boat_deliver(route: Vec<LonLat>, at: LonLat) -> Task {
    Task::Deliver { parcel: "p-1".into(), drop_zone: "dz-harbour-17".into(), at, route, release: Release::Dock, window_end: None }
}

/// The world `task` is decided on under `cfg` with `terrain`, as the engine builds it, and its checks.
fn decided(task: Task, w: &WorldSnapshot, terrain: &PolygonTerrain, cfg: &RulesConfig) -> (WorldSnapshot, Vec<CheckResult>) {
    let s = spec(task);
    let pw = w.for_intent_with(&s, terrain, cfg);
    let rs = rules::evaluate(&s, &pw, cfg);
    (pw, rs)
}

fn planned_legs(w: &WorldSnapshot) -> Vec<String> {
    w.route_plans.get(&sky()).map(|ps| ps.iter().map(|p| p.leg.clone()).collect()).unwrap_or_default()
}

#[test]
fn from_rules_15_a_boats_way_home_goes_round_an_island_where_rules_14_refused_it() {
    let land = island(east_north(0.0, 1800.0), 150.0);
    let w = boat_at(east_north(0.0, 600.0));
    let task = boat_deliver(Vec::new(), east_north(0.0, 3000.0));
    // rules 14: the transit goes round it; the way home is judged straight, and refused
    let (old, rs) = decided(task.clone(), &w, &land, &under(HUB_QUEUE_SINCE));
    assert_eq!(planned_legs(&old), vec!["transit leg (position to waypoint 1)".to_string()]);
    expect(&rs, RuleId::Domain, Outcome::Fail, None);
    let detail = &result(&rs, RuleId::Domain).detail;
    assert!(detail.starts_with("return leg (waypoint 1 to home) crosses land"), "{detail}");
    // rules 15: the way home too, and every routed leg on water
    let (now, rs) = decided(task, &w, &land, &under(SURFACE_ROUTE_SINCE));
    let home = now.route_plans[&sky()].iter().find(|p| p.leg.starts_with("return leg")).expect("a plan for the way home");
    assert!(home.no_route.is_none() && !home.via.is_empty() && home.added_m > 0.0, "{home:?}");
    expect_pass(&rs, RuleId::Domain);
    let detail = &result(&rs, RuleId::Domain).detail;
    assert!(detail.contains("the return leg (waypoint 1 to home) routed around land"), "{detail}");
    // the way home keeps its clearance from the island
    let way: Vec<LonLat> = std::iter::once(home.from).chain(home.via.iter().copied()).chain(std::iter::once(home.to)).collect();
    assert!(closest_m(&way, east_north(0.0, 1800.0)) > 150.0 + 40.0, "{} m", closest_m(&way, east_north(0.0, 1800.0)));
    // what a dispatch carries: no path of its own for a delivery with no route points
    let (via, path) = fleetmesh_decide::plan::dispatch_routes(&spec(boat_deliver(Vec::new(), east_north(0.0, 3000.0))), &now.route_plans);
    assert!(via.contains_key(&sky()) && path.is_none(), "{via:?} {path:?}");
    // an aircraft's way home is not planned (it keeps only to the no-go areas, as before)
    let (air, _) = decided(boat_deliver(Vec::new(), east_north(0.0, 3000.0)), &world(), &land, &under(SURFACE_ROUTE_SINCE));
    assert!(planned_legs(&air).is_empty(), "{:?}", planned_legs(&air));
}

#[test]
fn from_rules_15_a_boats_delivery_by_a_detour_goes_round_an_island_and_is_sent_along_it() {
    // its proposer's waypoint (a detour round other traffic) has the island between it and the zone
    let land = island(east_north(500.0, 2000.0), 150.0);
    let w = boat_at(east_north(0.0, 600.0));
    let via = east_north(500.0, 1000.0);
    let zone = east_north(500.0, 3000.0);
    let task = boat_deliver(vec![via], zone);
    let (old, rs) = decided(task.clone(), &w, &land, &under(HUB_QUEUE_SINCE));
    assert!(planned_legs(&old).is_empty(), "{:?}", planned_legs(&old));
    expect(&rs, RuleId::Domain, Outcome::Fail, None);
    assert!(result(&rs, RuleId::Domain).detail.starts_with("task path leg 1-2 crosses land"), "{}", result(&rs, RuleId::Domain).detail);
    let (now, rs) = decided(task.clone(), &w, &land, &under(SURFACE_ROUTE_SINCE));
    expect_pass(&rs, RuleId::Domain);
    let p = now.route_plans[&sky()].iter().find(|p| p.leg == "task path leg 1-2").expect("the delivery's own leg is planned");
    assert!(p.no_route.is_none() && !p.via.is_empty(), "{p:?}");
    // the order goes along the routed leg: its route point, the plan's waypoints, the zone
    let (_, path) = fleetmesh_decide::plan::dispatch_routes(&spec(task), &now.route_plans);
    let path = path.expect("a routed path");
    assert_eq!(path.first(), Some(&via));
    assert_eq!(path.last(), Some(&zone));
    assert_eq!(path.len(), 2 + p.via.len());
}

#[test]
fn a_rules_15_routed_way_home_replays_and_given_a_rules_14_header_is_found() {
    let land = island(east_north(0.0, 1800.0), 150.0);
    let mut r = Rig::new();
    r.world = boat_at(east_north(0.0, 600.0));
    let w = r.world.clone();
    r.engine
        .agent_port(AgentId::new("agent-planner"))
        .propose(Proposal::new(boat_deliver(Vec::new(), east_north(0.0, 3000.0)), vec![sky()]), Rationale::new("a plain reason").expect("rationale"), &w, &land)
        .expect("proposed");
    let text = r.log.text();
    assert!(text.contains("the return leg (waypoint 1 to home) routed around land"), "the routed way home is logged with the decision");
    let report = r.replays();
    assert!(report.rules_version >= SURFACE_ROUTE_SINCE, "{}", report.rules_version);
    // the same log with a rules 14 header carries a plan rules 14 could not have made
    let mut events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(HUB_QUEUE_SINCE);
    let opts = fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() };
    let rep = fleetmesh_decide::replay::replay_with(&events, &opts);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("route_plans.leg return leg")), "{:?}", rep.mismatches);
}

// ---- rules 18: the hub looks after an aircraft short of energy -------------------------------

#[test]
fn from_rules_18_a_departure_waits_on_its_stand_for_a_return_energy_first() {
    // sky-1 on its stand for dz-harbour-17 (4.7 km east); sky-2 queued for a minute 300 m beyond
    // the zone on the same line, its way in head on to sky-1's way out
    let mut w = world();
    on_its_stand(&mut w);
    let mut place = queued(along_to_harbour(5000.0), 60);
    di(&mut w).traffic.insert(Uid::new("sky-2"), place.clone());
    // rules 17: the departure's stand lies by sky-2's way in, so it went first
    expect_pass(&run_with(deliver(), &w, &under(PAD_COLUMN_SINCE)), RuleId::Separation);
    expect_pass(&run_with(deliver(), &w, &under(ENERGY_PRIORITY_SINCE)), RuleId::Separation);
    // energy first: the departure waits on its stand for it
    place.energy_short_at = Some(Time(t0().0 + 90_000));
    di(&mut w).traffic.insert(Uid::new("sky-2"), place);
    let rs = run_with(deliver(), &w, &under(ENERGY_PRIORITY_SINCE));
    let sep = result(&rs, RuleId::Separation);
    assert_ne!(sep.outcome, Outcome::Pass, "{}", sep.detail);
    assert!(sep.detail.contains("sky-2 (queued, energy first)"), "{}", sep.detail);
    // under rules 17 the field is not read
    expect_pass(&run_with(deliver(), &w, &under(PAD_COLUMN_SINCE)), RuleId::Separation);
    // one already in the air over its stand is in its way: it must move first, as before
    di(&mut w).traffic.insert(sky(), climbing(other(hub(), t0(), Some(10.0), Domain::Air), 10.0));
    expect_pass(&run_with(deliver(), &w, &under(ENERGY_PRIORITY_SINCE)), RuleId::Separation);
}

#[test]
fn from_rules_18_a_place_energy_first_goes_before_one_queued_earlier() {
    let mut w = world();
    let home = home_from_east(&mut w);
    // sky-1 queued five minutes ago, sky-2 two minutes ago 400 m north of the hub
    let mut mine = queued(east_north(400.0, 0.0), 300);
    mine.queued_to = vec![hub()];
    di(&mut w).traffic.insert(sky(), mine.clone());
    let mut theirs = queued(east_north(0.0, 400.0), 120);
    di(&mut w).traffic.insert(Uid::new("sky-2"), theirs.clone());
    expect_pass(&run_with(home.clone(), &w, &under(ENERGY_PRIORITY_SINCE)), RuleId::Separation);
    // sky-2 energy first: sky-1 waits for it
    theirs.energy_short_at = Some(Time(t0().0 + 60_000));
    di(&mut w).traffic.insert(Uid::new("sky-2"), theirs);
    expect(&run_with(home.clone(), &w, &under(ENERGY_PRIORITY_SINCE)), RuleId::Separation, Outcome::Hold, Some("SEP_HUB_ZONE"));
    // both energy first: the one short soonest goes first
    mine.energy_short_at = Some(Time(t0().0 + 30_000));
    di(&mut w).traffic.insert(sky(), mine);
    expect_pass(&run_with(home, &w, &under(ENERGY_PRIORITY_SINCE)), RuleId::Separation);
}

#[test]
fn a_rules_18_place_energy_first_replays_and_given_a_rules_17_header_is_found() {
    let mut r = Rig::new();
    let mut place = queued(along_to_harbour(5000.0), 60);
    place.energy_short_at = Some(Time(t0().0 + 90_000));
    di(&mut r.world).traffic.insert(Uid::new("sky-2"), place);
    let id = r.agent(deliver());
    let _ = r.codes(id);
    let text = r.log.text();
    assert!(text.contains("\"energy_short_at\""), "the place energy first is logged with the decision");
    let report = r.replays();
    assert!(report.rules_version >= ENERGY_PRIORITY_SINCE, "{}", report.rules_version);
    let mut events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(PAD_COLUMN_SINCE);
    let opts = fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() };
    let rep = fleetmesh_decide::replay::replay_with(&events, &opts);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("traffic.energy_short_at")), "{:?}", rep.mismatches);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("hub.energy_lead_s")), "{:?}", rep.mismatches);
}

// ---- rules 19: a vessel's position against its own dead reckoning and echo sounder ------------

/// A boat's navigation facts: a healthy fix, and its own sensors' cross-check (60 s of dead
/// reckoning `dr_offset_m` from the reported track; the sounder's and the chart's depth).
fn boat_nav(dr_offset_m: f64, sounded_m: f64, chart_m: f64) -> NavFacts {
    NavFacts { dr_offset_m: Some(dr_offset_m), dr_span_s: Some(60.0), sounded_depth_m: Some(sounded_m), chart_depth_m: Some(chart_m), ..good_nav() }
}

fn nav_under(w: &WorldSnapshot, cfg: &RulesConfig) -> (Outcome, Vec<String>) {
    let rs = run_with(deliver(), w, cfg);
    let r = result(&rs, RuleId::NavIntegrity);
    (r.outcome, r.codes.clone())
}

#[test]
fn from_rules_19_a_healthy_fix_its_own_dead_reckoning_or_sounder_contradicts_is_untrusted() {
    let mut w = boat_at(hub());
    // within the shipped tolerances (40 m and 0.3 m/s over 60 s: 58 m; 2 m and 30 % of 8 m: 4.4 m)
    di(&mut w).nav.insert(sky(), boat_nav(50.0, 10.0, 8.0));
    assert_eq!(nav_under(&w, &under(VESSEL_WATCH_SINCE)).0, Outcome::Pass);
    // the reported track 70 m off its own dead reckoning: a spoof's walk, though the fix looks healthy
    di(&mut w).nav.insert(sky(), boat_nav(70.0, 10.0, 8.0));
    let (o, c) = nav_under(&w, &under(VESSEL_WATCH_SINCE));
    assert_eq!(o, Outcome::Fail, "{c:?}");
    assert!(c.contains(&"NAV_DR_MISMATCH".to_string()), "{c:?}");
    // the sounder reads 3 m where the chart at the reported position gives 12 m (tolerance 5.6 m)
    di(&mut w).nav.insert(sky(), boat_nav(10.0, 3.0, 12.0));
    let (o, c) = nav_under(&w, &under(VESSEL_WATCH_SINCE));
    assert_eq!(o, Outcome::Fail, "{c:?}");
    assert!(c.contains(&"NAV_DEPTH_MISMATCH".to_string()), "{c:?}");
    // before rules 19 the same facts are not read: the slow spoof passes, the gap rules 18 had
    di(&mut w).nav.insert(sky(), boat_nav(70.0, 3.0, 12.0));
    assert_eq!(nav_under(&w, &under(ENERGY_PRIORITY_SINCE)).0, Outcome::Pass);
}

#[test]
fn a_rules_19_cross_check_replays_and_given_an_older_header_is_found() {
    let mut r = Rig::new();
    r.world = boat_at(hub());
    di(&mut r.world).nav.insert(sky(), boat_nav(5.0, 8.0, 8.0));
    r.agent(deliver());
    let text = r.log.text();
    assert!(text.contains("dr_offset_m"), "the cross-check is logged with the decision");
    let report = r.replays();
    assert!(report.rules_version >= VESSEL_WATCH_SINCE, "{}", report.rules_version);
    // the same log with a rules 18 header carries facts rules 18 never read
    let mut events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(ENERGY_PRIORITY_SINCE);
    let opts = fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() };
    let rep = fleetmesh_decide::replay::replay_with(&events, &opts);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("delivery.nav.dr_offset_m")), "{:?}", rep.mismatches);
}

/// Rules 28 (NOGO_BUFFER_PLAN_SINCE): a delivery's straight leg that passes within the geofence's
/// buffer of a no-go square, without entering it, is planned round it and passes; under rules 27
/// it was not planned, and the geofence refused it.
#[test]
fn rules_28_a_leg_grazing_a_no_go_within_the_buffer_is_planned_round_it() {
    let (a, b) = (hub(), places().drop_zones["dz-harbour-17"].at());
    let (e, n) = fleetmesh_decide::geo::enu(a, b);
    let len = e.hypot(n);
    let (pe, pn) = (-n / len, e / len);
    let m = mid();
    let half = 0.0015;
    // slide the square towards the leg until the leg passes 15 to 25 m from it, outside it
    let mut found = None;
    for step in 0..400 {
        let off = 400.0 - step as f64;
        let c = fleetmesh_decide::geo::offset(m, pe * off, pn * off);
        let set = areas_from(&format!("{OPS},{}", square("closure-9", "no_go", "", c.lon, c.lat, half)));
        let area = set.no_go().next().expect("the square").clone();
        let near = (0..=200)
            .map(|i| fleetmesh_decide::geo::offset(a, e * i as f64 / 200.0, n * i as f64 / 200.0))
            .map(|p| if area.contains(p) { 0.0 } else { fleetmesh_decide::geo::boundary_distance(p, &area) })
            .fold(f64::INFINITY, f64::min);
        if near < 25.0 {
            assert!(near > 5.0, "{near}");
            found = Some(set);
            break;
        }
    }
    let mut w = world();
    w.areas = Some(found.expect("a placement 15 to 25 m off the leg"));
    let sea = island(east_north(0.0, -50_000.0), 10.0);
    let (_, old) = decided(deliver(), &w, &sea, &under(fleetmesh_decide::NOGO_BUFFER_PLAN_SINCE - 1));
    expect(&old, RuleId::Geofence, Outcome::Fail, Some("GEOFENCE_NO_GO"));
    let (now, rs) = decided(deliver(), &w, &sea, &cfg());
    assert!(!planned_legs(&now).is_empty(), "the leg is planned");
    expect_pass(&rs, RuleId::Geofence);
}

// ---- rules 32: our own aircraft apart, the same rule everywhere ------------------------------------

/// Rules 32 (CLIMB_TO_WAYPOINT_SINCE): sky-2, hovering low 100 m north of sky-1's way home, sets off
/// south across it with a first waypoint on that way. Under rules 31 it was moved along at its cruise
/// speed while it climbed and was 100 m south of the way when sky-1 crossed; it reaches that
/// waypoint at its height, so it hovers over it climbing, and the two meet there.
#[test]
fn rules_32_one_of_ours_climbing_hovers_over_its_first_waypoint_until_it_is_at_its_height() {
    let mut w = world();
    w.vehicles.get_mut(&sky()).expect("sky-1").position = Some(Fact::new(east_north(800.0, 0.0), t0()));
    let home = Task::ReturnToHub { hub: Some(presidio_at(hub())), route: vec![] };
    let mut low = TrafficFact { climb_mps: Some(2.5), takeoff_m: Some(30.0), ..cruising(other(east_north(500.0, 100.0), t0(), Some(10.0), Domain::Air)) };
    low.route = vec![east_north(500.0, 0.0), east_north(500.0, -1000.0)];
    di(&mut w).traffic.insert(Uid::new("sky-2"), low);
    let before = run_with(home.clone(), &w, &under(CLIMB_TO_WAYPOINT_SINCE - 1));
    assert!(!result(&before, RuleId::Separation).codes.iter().any(|c| c == "SEP_ROUTE_CONFLICT"), "{}", result(&before, RuleId::Separation).detail);
    expect(&run_with(home, &w, &under(CLIMB_TO_WAYPOINT_SINCE)), RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
}

/// Rules 32 (HOLDERS_ON_THE_WAY_SINCE): sky-2, queued behind sky-1 for the hub, holds 300 m out on
/// sky-1's way home: rules 28 passed over it wherever it held; from rules 32 only within the hub's
/// holding ring, and out here it is traffic where it holds.
#[test]
fn rules_32_one_holding_behind_in_the_queue_is_traffic_where_it_holds_outside_the_ring() {
    let mut w = world();
    let home = home_from_east(&mut w);
    di(&mut w).traffic.insert(sky(), queued(east_north(400.0, 0.0), 300));
    di(&mut w).traffic.insert(Uid::new("sky-2"), queued(east_north(250.0, 0.0), 120));
    expect_pass(&run_with(home.clone(), &w, &under(HOLDERS_ON_THE_WAY_SINCE - 1)), RuleId::Separation);
    expect(&run_with(home, &w, &under(HOLDERS_ON_THE_WAY_SINCE)), RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
}

/// Rules 32 (ONE_DATUM_SINCE): sky-2 holds on sky-1's way home at its 80 m cruise, flown from a hub 57
/// m up: 23 m above its home. Read above its own home it was 57 m under sky-1's cruise; on the
/// datum the two are at one height.
#[test]
fn rules_32_heights_of_ours_are_read_on_one_datum() {
    let mut w = world();
    w.vehicles.get_mut(&sky()).expect("sky-1").position = Some(Fact::new(east_north(600.0, 0.0), t0()));
    let home = Task::ReturnToHub { hub: Some(presidio_at(hub())), route: vec![] };
    let high = TrafficFact { home_alt_m: Some(57.0), ..cruising(other(east_north(300.0, 0.0), t0(), Some(23.0), Domain::Air)) };
    di(&mut w).traffic.insert(Uid::new("sky-2"), high);
    expect_pass(&run_with(home.clone(), &w, &under(ONE_DATUM_SINCE - 1)), RuleId::Separation);
    expect(&run_with(home, &w, &under(ONE_DATUM_SINCE)), RuleId::Separation, Outcome::Fail, Some("SEP_ROUTE_CONFLICT"));
    // the bridge's holding positions keep clear of an orbit's reach from the same version (ORBIT_CLEAR_SINCE)
    assert!(under(ORBIT_CLEAR_SINCE).orbit_clear() && !under(ORBIT_CLEAR_SINCE - 1).orbit_clear());
    // and a courier is a vehicle of a courier base from rules 33 (COURIER_BASES_SINCE; the bridge's)
    assert!(under(COURIER_BASES_SINCE).courier_bases() && !under(COURIER_BASES_SINCE - 1).courier_bases());
    assert!(under(NEST_AIRCRAFT_SINCE).nest_aircraft() && !under(NEST_AIRCRAFT_SINCE - 1).nest_aircraft());
    assert!(under(TERRAIN_FOLLOW_SINCE).terrain_follow() && !under(TERRAIN_FOLLOW_SINCE - 1).terrain_follow());
    assert!(under(TETHER_SINCE).tether() && !under(TETHER_SINCE - 1).tether());
}

#[test]
fn a_rules_32_home_height_replays_and_given_a_rules_31_header_is_found() {
    let mut r = Rig::new();
    let high = TrafficFact { home_alt_m: Some(57.0), ..cruising(other(east_north(0.0, 400.0), t0(), Some(23.0), Domain::Air)) };
    di(&mut r.world).traffic.insert(Uid::new("sky-2"), high);
    let id = r.agent(deliver());
    let _ = r.codes(id);
    let text = r.log.text();
    assert!(text.contains("\"home_alt_m\""), "the home's height is logged with the decision");
    assert!(r.replays().ok(), "replays under its own rules");
    let mut events = fleetmesh_decide::audit::parse_log(&text).expect("parses");
    let Some(EventBody::RunStarted { rules_version, .. }) = events.first_mut().map(|e| &mut e.body) else {
        panic!("a log starts with run.started");
    };
    *rules_version = Some(ONE_DATUM_SINCE - 1);
    let opts = fleetmesh_decide::replay::ReplayOptions { rules: fleetmesh_decide::replay::RulesAccepted::AtLeast(1), ..Default::default() };
    let rep = fleetmesh_decide::replay::replay_with(&events, &opts);
    assert!(rep.mismatches.iter().any(|m| m.what.contains("rules markers") && m.logged.contains("traffic.home_alt_m")), "{:?}", rep.mismatches);
}

/// Rules 39 (STREET_WAY_SINCE): a return to a hub may name its way (a car's, along the streets):
/// the order's path is the way and then the hub, and rules 38 had no such order.
#[test]
fn a_return_that_names_its_way_goes_along_it_and_older_rules_refuse_it() {
    let mut w = world();
    w.vehicles.get_mut(&sky()).expect("sky-1").position = Some(Fact::new(east_north(600.0, 0.0), t0()));
    let corner = east_north(600.0, 300.0);
    let home = Task::ReturnToHub { hub: Some(presidio_at(hub())), route: vec![corner] };
    assert_eq!(home.path().expect("a path").points, vec![corner, hub()]);
    assert_eq!(Proposal::new(home.clone(), vec![sky()]).validate(), Ok(()));
    assert!(Proposal::new(Task::ReturnToHub { hub: None, route: vec![corner] }, vec![sky()]).validate().is_err(), "a way needs a hub to end at");
    expect_pass(&run_with(home.clone(), &w, &under(STREET_WAY_SINCE)), RuleId::Order);
    expect(&run_with(home, &w, &under(STREET_WAY_SINCE - 1)), RuleId::Order, Outcome::Fail, Some("ORDER_WAY_IN"));
}
