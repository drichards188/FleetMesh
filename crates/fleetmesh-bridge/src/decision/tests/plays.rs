//! Rules 8 through the bridge (docs/design/incidents.md): a person adopts a play; the dispatcher
//! withdraws its own held orders the play holds back (never an urgent parcel's, never as a try);
//! the plays show in the fleet view and the Inbox; a person lifts it; and the log replays.

use super::*;
use crate::decision::plays::PlayAsk;
use fleetmesh_decide::plays::{PlayKind, PlayLimits};

fn ground_stop(hub: &str) -> PlayAsk {
    PlayAsk { kind: PlayKind::GroundStop, hub: hub.into(), codes: vec![], limits: PlayLimits::default(), except_priority: Some(3), for_s: Some(600), lift: None, recall: false, area: None, scope: None, to: None }
}

/// A held order of the dispatcher's for vehicle 7's delivery of `parcel` (a confirmation, which
/// always waits for a person, stands in for a held delivery).
async fn held(r: &Rig, parcel: &str) -> IntentId {
    let zone = r.d.places().drop_zones.keys().next().expect("a drop zone").clone();
    let req = IntentRequest {
        task: "confirm_drop_zone".into(),
        uids: vec![7],
        params: crate::tasks::TaskParams { parcel: Some(parcel.into()), drop_zone: Some(zone), ..Default::default() },
        constraints: Default::default(),
        rationale: Some("a held order of the dispatcher's, for the test".into()),
        group: None,
    };
    let id = r.d.agent_propose(&fleetmesh_decide::AgentId::new("dispatcher"), req).await.expect("proposed").id;
    r.d.test_job("7", parcel, true, id);
    id
}

fn state(r: &Rig, id: IntentId) -> fleetmesh_decide::State {
    r.d.lock().engine.intent(id).expect("intent").state()
}

#[tokio::test(start_paused = true)]
async fn a_ground_stop_withdraws_the_dispatchers_held_orders_but_an_urgent_parcels() {
    let r = rig();
    r.vehicle(7, Firmware::Copter, "delivery_drone", (LAT, LON));
    sleep(Duration::from_millis(500)).await;
    let zone = r.d.places().drop_zones.keys().next().expect("a drop zone").clone();
    r.d.test_parcel("p-1", "hub-presidio", &zone, 1.0, 1);
    let id = held(&r, "p-1").await;
    assert_eq!(state(&r, id), fleetmesh_decide::State::PendingApproval);
    let play = r.d.adopt_play(&op1(), ground_stop("hub-presidio")).expect("adopted");
    assert_eq!(play["kind"], "ground_stop");
    assert_eq!(state(&r, id), fleetmesh_decide::State::Voided, "the dispatcher withdrew it for the play");
    assert_eq!(r.d.test_by_play("7"), Some(true), "withdrawn for a play: not a try");
    // in force: in the fleet view's base, in the Inbox, and listed
    let base = r.d.fleet_json()["bases"].as_array().expect("bases").iter().find(|b| b["id"] == "hub-presidio").cloned().expect("hub");
    assert_eq!(base["plays"].as_array().map(Vec::len), Some(1));
    assert_eq!(r.d.inbox_json()["plays"].as_array().map(Vec::len), Some(1));
    // an urgent parcel's held order stays the person's
    r.d.test_parcel("p-2", "hub-presidio", &zone, 1.0, 3);
    let urgent = held(&r, "p-2").await;
    let other = fleetmesh_decide::plays::Play { id: 9, ..serde_json::from_value(play.clone()).expect("a play") };
    r.d.apply_play(&other);
    assert_eq!(state(&r, urgent), fleetmesh_decide::State::PendingApproval, "urgent: outside the play");
    // lifted by a person
    let pid = play["id"].as_u64().expect("id");
    r.d.lift_play(&op1(), pid).expect("lifted");
    assert!(r.d.plays_json()["plays"].as_array().expect("plays").is_empty());
    assert!(r.d.lift_play(&op1(), pid).is_err(), "lifted already");
    r.replays();
}

#[tokio::test(start_paused = true)]
async fn a_recalling_ground_stop_brings_the_hubs_deliveries_home_but_an_urgent_parcels() {
    let r = rig();
    // on their way from the Crissy Field hub (hub-presidio), about 2 km out
    r.vehicle(7, Firmware::Copter, "delivery_drone", (37.8000, -122.4420));
    r.vehicle(8, Firmware::Copter, "delivery_drone", (37.8010, -122.4430));
    sleep(Duration::from_millis(500)).await;
    let zone = r.d.places().drop_zones.keys().next().expect("a drop zone").clone();
    r.d.test_parcel("p-1", "hub-presidio", &zone, 1.0, 1);
    r.d.test_parcel("p-2", "hub-presidio", &zone, 1.0, 3);
    r.d.test_loaded("7", "p-1");
    r.d.test_loaded("8", "p-2");
    // the recalls the log says, as (vehicle, parcel, detail)
    let recalled = |r: &Rig| -> Vec<(String, String, String)> {
        r.log
            .text()
            .lines()
            .filter_map(|l| serde_json::from_str::<serde_json::Value>(l).ok())
            .filter(|e| e["type"] == "delivery.event" && e["kind"] == "recalled")
            .map(|e| (e["uid"].as_str().unwrap_or("").to_string(), e["parcel"].as_str().unwrap_or("").to_string(), e["detail"].as_str().unwrap_or("").to_string()))
            .collect()
    };
    // a ground stop for departures only leaves the vehicles in the air on their way (rules 8)
    let stop = r.d.adopt_play(&op1(), ground_stop("hub-presidio")).expect("adopted");
    assert!(stop.get("recall").is_none(), "{stop}");
    r.d.test_recall().await;
    assert!(recalled(&r).is_empty(), "departures only");
    r.d.lift_play(&op1(), stop["id"].as_u64().expect("id")).expect("lifted");
    // one that recalls brings 7 home with its parcel (its return is decided as any return: here it
    // waits out the test vehicle's unknown navigation); 8's urgent parcel is outside it
    let play = r.d.adopt_play(&op1(), PlayAsk { recall: true, ..ground_stop("hub-presidio") }).expect("adopted");
    assert_eq!(play["recall"], true);
    r.d.test_recall().await;
    let got = recalled(&r);
    assert_eq!(got.len(), 1, "{got:?}");
    assert_eq!((got[0].0.as_str(), got[0].1.as_str()), ("7", "p-1"));
    assert!(got[0].2.contains(&format!("play {}", play["id"])), "{got:?}");
    let listed = r.d.plays_json()["plays"][0].clone();
    assert_eq!((listed["recalled"]["total"].as_u64(), listed["recalled"]["under_way"].as_u64()), (Some(1), Some(1)), "{listed}");
    // a step later, nothing more: 7's delivery is a return now
    r.d.test_recall().await;
    assert_eq!(recalled(&r).len(), 1);
    r.replays();
}

#[tokio::test(start_paused = true)]
async fn a_drone_with_a_parcel_aboard_is_proposed_its_delivery_only_once_it_has_reported() {
    // the first second of a run: the fleet file names drone 21, which starts in the air with its
    // parcel, but it has sent nothing yet (2026-12-02: six such deliveries were refused for want
    // of a position, a battery and a receiver reading, and their parcels failed at once)
    let r = rig();
    r.world.insert_vehicle(crate::tasks::tests::silent_cell(21));
    let zone = r.d.places().drop_zones.keys().next().expect("a drop zone").clone();
    r.d.test_parcel("p-air-01", "hub-presidio", &zone, 1.0, 1);
    r.d.test_loaded("21", "p-air-01");
    r.d.test_propose_deliver("21", "p-air-01").await;
    let delivers = r.d.lock().engine.intents().filter(|i| i.spec().kind() == fleetmesh_decide::TaskKind::Deliver).count();
    assert_eq!(delivers, 0, "nothing proposed before it has reported");
    assert_eq!(r.d.test_job_state("21"), Some(("Deliver".to_string(), false)), "its delivery waits");
    assert!(!r.log.text().contains("\"failed\""), "its parcel has not failed");
    // its position, battery and GPS figures come a moment before its navigation says it has a
    // position (a live run refused DRONE 29's for NAV_NO_FIX): it still waits
    let cell = r.world.vehicles().into_iter().find(|c| c.uid == 21).expect("drone 21");
    cell.write(|v| {
        v.pos = Some((37.8000, -122.4420));
        v.battery_pct = Some(90);
        v.gps_hdop = Some(0.8);
    });
    r.d.test_propose_deliver("21", "p-air-01").await;
    let delivers = r.d.lock().engine.intents().filter(|i| i.spec().kind() == fleetmesh_decide::TaskKind::Deliver).count();
    assert_eq!(delivers, 0, "nothing proposed before its navigation has a position");
    // once it reports, its delivery is proposed
    r.vehicle(7, Firmware::Copter, "delivery_drone", (37.8000, -122.4420));
    sleep(Duration::from_millis(500)).await;
    r.d.test_parcel("p-air-02", "hub-presidio", &zone, 1.0, 1);
    r.d.test_loaded("7", "p-air-02");
    r.d.test_propose_deliver("7", "p-air-02").await;
    let proposed = r.d.lock().engine.intents().filter(|i| i.spec().kind() == fleetmesh_decide::TaskKind::Deliver && i.spec().uids.iter().any(|u| u.as_str() == "7")).count();
    assert_eq!(proposed, 1, "a drone that has reported is proposed its delivery: {:?}", r.d.test_job_state("7"));
    r.replays();
}

#[tokio::test(start_paused = true)]
async fn a_play_is_refused_for_an_unknown_hub_or_outside_the_policy() {
    let r = rig();
    assert!(r.d.adopt_play(&op1(), ground_stop("hub-nowhere")).is_err());
    assert!(r.d.adopt_play(&op1(), PlayAsk { for_s: Some(99_999), ..ground_stop("hub-presidio") }).is_err(), "longer than [plays] max_s");
    assert!(r.d.adopt_play(&op1(), PlayAsk { kind: PlayKind::Limits, ..ground_stop("hub-presidio") }).is_err(), "a limits play names its codes and limits");
    let limits = PlayLimits { max_trip_m: Some(1500.0), ..PlayLimits::default() };
    let codes = vec!["WX_GUST_LIMIT_MARGINAL".to_string()];
    assert!(r.d.adopt_play(&op1(), PlayAsk { kind: PlayKind::Limits, codes, limits, recall: true, ..ground_stop("hub-presidio") }).is_err(), "only a ground stop recalls");
    r.replays();
}

/// Rules 27: a ground stop for a pattern lifts by the pattern's own codes (`lift: "codes"`), not
/// by the wind: the codes are its lift's (the engine's ground stop takes none), shown with the
/// play, and only conditions read at a hub may be named.
#[tokio::test(start_paused = true)]
async fn a_ground_stop_for_a_pattern_lifts_by_its_own_codes_from_rules_27() {
    let r = rig();
    let fog = vec!["WX_VISIBILITY_MARGINAL".to_string()];
    let ask = PlayAsk { lift: Some("codes".into()), codes: fog.clone(), ..ground_stop("hub-presidio") };
    assert!(r.d.adopt_play(&op1(), PlayAsk { codes: vec![], ..ask.clone() }).is_err(), "a codes lift names its codes");
    assert!(r.d.adopt_play(&op1(), PlayAsk { codes: vec!["TIDE_SHALLOW".into()], ..ask.clone() }).is_err(), "not read at a hub");
    let play = r.d.adopt_play(&op1(), ask).expect("adopted");
    assert_eq!(play["kind"], "ground_stop");
    assert!(play.get("codes").is_none_or(|c| c.as_array().is_some_and(Vec::is_empty)), "the engine's ground stop holds every departure: {play}");
    assert!(play["lifts"].as_str().is_some_and(|l| l.contains("WX_VISIBILITY_MARGINAL")), "{play}");
    let shown = r.d.plays_json()["plays"][0]["lift"].clone();
    assert_eq!(shown["codes"], json!(fog), "{shown}");
    r.replays();
}

#[tokio::test(start_paused = true)]
async fn the_officer_writes_the_situation_summary_and_no_one_else_does() {
    let r = rig();
    let officer = fleetmesh_decide::AgentId::new("agent-watch");
    let text = "Wind rising at Crissy Field hub; deliveries going out\n- DRONE 25 lost its link; its failsafe brings it home\n- nothing needs you now";
    assert!(r.d.post_summary(&fleetmesh_decide::AgentId::new("agent-planner"), text).is_err(), "only the watch officer");
    assert!(r.d.post_summary(&officer, "  ").is_err(), "it says something");
    assert!(r.d.post_summary(&officer, &"x".repeat(crate::decision::SUMMARY_MAX_CHARS + 1)).is_err(), "a few lines");
    assert!(r.d.triage_json()["summary"].is_null(), "none yet");
    r.d.post_summary(&officer, text).expect("posted");
    r.d.post_summary(&officer, "Calm\n- nothing needs you now").expect("replaced");
    let s = r.d.triage_json()["summary"].clone();
    assert_eq!((s["text"].as_str(), s["by"].as_str()), (Some("Calm\n- nothing needs you now"), Some("agent-watch")), "the latest only: {s}");
    assert_eq!(r.log.text().matches("officer.summary").count(), 2, "each logged as the officer's action");
    r.replays();
}

#[tokio::test(start_paused = true)]
async fn the_officer_recommends_a_play_for_an_incident_it_sees_and_no_one_else_does() {
    let r = rig();
    // at the Crissy Field hub (hub-presidio in sim/hubs.toml)
    r.vehicle(7, Firmware::Copter, "delivery_drone", (37.8040, -122.4650));
    sleep(Duration::from_millis(500)).await;
    for k in ["a", "b", "c"] {
        let until = fleetmesh_decide::Clock::now(&r.clock).plus_ms(600_000);
        r.d.raise(
            format!("traffic:{k}"),
            crate::decision::delivery_rt::Issue {
                kind: "traffic_noncooperative_near",
                uid: Some(fleetmesh_decide::Uid::new("7")),
                problem: "a drone broadcasting nothing near the hub".into(),
                did: "automation keeps clear of it".into(),
                recommend: "nothing for safety".into(),
                at_wall_s: clock::wall(),
                until_ms: Some(until.0),
                intent: None,
                track_ids: Vec::new(),
            },
        );
    }
    r.d.tick();
    let view = r.d.inbox_json();
    let inc = view["incidents"].as_array().and_then(|l| l.first()).cloned().expect("an incident");
    assert_eq!((inc["id"].as_str(), inc["alerts"].as_u64()), (Some("traffic@hub-presidio"), Some(3)), "{inc}");
    let officer = fleetmesh_decide::AgentId::new("agent-watch");
    let stop = || PlayLimits::default();
    assert!(r.d.recommend_play(&fleetmesh_decide::AgentId::new("agent-planner"), "traffic@hub-presidio", PlayKind::GroundStop, stop(), "why").is_err(), "only the watch officer");
    assert!(r.d.recommend_play(&officer, "weather@hub-presidio", PlayKind::GroundStop, stop(), "why").is_err(), "an incident it does not see");
    r.d.recommend_play(&officer, "traffic@hub-presidio", PlayKind::GroundStop, stop(), "three drones with no Remote ID by the hub: hold departures until they go").expect("recommended");
    let recs = r.d.inbox_json()["recommended_plays"].clone();
    assert_eq!(recs.as_array().map(Vec::len), Some(1), "{recs}");
    assert_eq!(recs[0]["kind"], "ground_stop");
    assert!(r.log.text().contains("play.recommended"), "logged as the officer's action");
    r.replays();
}

/// Rules 25 (incidents.md section 7): a person's closure is a no-go area while it stands, an order
/// at a hub inside it is declined at intake, and lifting it takes it out again.
#[tokio::test(start_paused = true)]
async fn a_closure_is_in_the_area_set_while_it_stands_and_declines_orders_inside_it() {
    let r = rig();
    let hub = r.d.places().hubs.get("hub-presidio").cloned().expect("hub");
    let ask = PlayAsk {
        kind: PlayKind::Closure,
        area: Some(fleetmesh_decide::plays::PlayArea { lat: hub.lat, lon: hub.lon, radius_m: 300.0, name: Some("round the hub".into()) }),
        ..ground_stop("hub-presidio")
    };
    let play = r.d.adopt_play(&op1(), ask).expect("adopted");
    let pid = play["id"].as_u64().expect("id");
    let aid = format!("closure-{pid}");
    assert!(r.d.areas().areas.iter().any(|a| a.id == aid), "in the area set");
    let zone = r.d.places().drop_zones.keys().next().expect("a drop zone").clone();
    let spec = crate::decision::delivery_rt::ParcelSpec {
        id: "p-9".into(),
        from: "hub-presidio".into(),
        to: zone,
        mass_kg: 1.0,
        ready_s: 0.0,
        due_s: 900.0,
        priority: 1,
        class: "standard".into(),
        aboard: None,
        service: None,
        due_named: false,
            merchant: None,
            placed_s: None,
            prep_s: None,
    };
    assert_eq!(r.d.intake_refusal(&spec).map(|(why, _)| why), Some("closure"), "the hub is inside it");
    // a closure takes an area and nothing else
    assert!(r.d.adopt_play(&op1(), PlayAsk { kind: PlayKind::Closure, ..ground_stop("hub-presidio") }).is_err());
    r.d.lift_play(&op1(), pid).expect("lifted");
    r.d.controls_step(r.d.clock.now()).await;
    assert!(!r.d.areas().areas.iter().any(|a| a.id == aid), "lifted: gone from the area set");
    assert_eq!(r.d.intake_refusal(&spec).map(|(why, _)| why), None);
}

/// Rules 25: a stand-down names its vehicles and the dispatcher offers them nothing while it
/// stands; a person's action on a vehicle that waits for nothing is refused.
#[tokio::test(start_paused = true)]
async fn a_stand_down_names_its_vehicles_and_a_vehicle_action_needs_a_vehicle_that_waits() {
    let r = rig();
    r.vehicle(7, Firmware::Copter, "delivery_drone", (LAT, LON));
    sleep(Duration::from_millis(500)).await;
    let scope = crate::decision::plays::StandDownScope { uids: vec!["7".into()], ..Default::default() };
    let play = r.d.adopt_play(&op1(), PlayAsk { kind: PlayKind::StandDown, scope: Some(scope), recall: true, ..ground_stop("hub-presidio") }).expect("adopted");
    assert_eq!(play["uids"], serde_json::json!(["7"]));
    assert!(r.d.stood_down().contains(&fleetmesh_decide::Uid::new("7")));
    let err = r.d.vehicle_action(&op1(), 7, "deliver", None).await.expect_err("nothing waits");
    assert_eq!(err.status, 409);
}


/// Rules 29 (`CLOSURE_HOLDS_DROPS_SINCE`): a person's closure holds back a parcel whose drop point
/// lies within an aircraft's geofence buffer of its edge: loaded on its stand, the parcel comes off
/// and waits at its hub (not a try) and intake declines new orders for it. Under rules 28 its
/// delivery was proposed, refused for the no-go and the parcel failed.
#[tokio::test(start_paused = true)]
async fn from_rules_29_a_closure_holds_back_a_parcel_whose_drop_point_it_holds() {
    use fleetmesh_decide::delivery::{DzObservation, ObservedState};
    for version in [fleetmesh_decide::CLOSURE_HOLDS_DROPS_SINCE - 1, fleetmesh_decide::CLOSURE_HOLDS_DROPS_SINCE] {
        let r = super::lost_link::rig_rules(version);
        r.vehicle(7, Firmware::Copter, "delivery_drone", (37.8040, -122.4650));
        sleep(Duration::from_millis(500)).await;
        // a closure whose edge passes 20 m north of the drop point (inside the 30 m buffer)
        let z = r.d.places().drop_zones["dz-harbour-17"].at();
        let c = fleetmesh_decide::geo::offset(z, 0.0, 320.0);
        let ask = PlayAsk {
            kind: PlayKind::Closure,
            area: Some(fleetmesh_decide::plays::PlayArea { lat: c.lat, lon: c.lon, radius_m: 300.0, name: Some("beside the drop".into()) }),
            ..ground_stop("hub-presidio")
        };
        let pid = r.d.adopt_play(&op1(), ask).expect("adopted")["id"].as_u64().expect("id");
        r.d.controls_step(r.d.clock.now()).await;
        let t = fleetmesh_decide::Clock::now(&r.clock);
        r.d.feed().observations.insert("dz-harbour-17".into(), DzObservation { t, state: ObservedState::Clear, count: 0 });
        r.d.test_parcel("p-1", "hub-presidio", "dz-harbour-17", 1.0, 1);
        r.d.test_loaded("7", "p-1");
        r.d.test_propose_deliver("7", "p-1").await;
        r.d.test_follow().await;
        let (state, returns, _, _, _, failure) = r.d.test_parcel_view("p-1").expect("p-1");
        let spec = crate::decision::delivery_rt::ParcelSpec {
            id: "p-9".into(),
            from: "hub-presidio".into(),
            to: "dz-harbour-17".into(),
            mass_kg: 1.0,
            ready_s: 0.0,
            due_s: 900.0,
            priority: 1,
            class: "standard".into(),
            aboard: None,
            service: None,
            due_named: false,
            merchant: None,
            placed_s: None,
            prep_s: None,
        };
        if version < fleetmesh_decide::CLOSURE_HOLDS_DROPS_SINCE {
            assert_eq!(state, "failed", "rules {version}: refused for the no-go, the parcel failed ({failure:?})");
            assert!(failure.as_deref().is_some_and(|f| f.contains("of no-go closure-")), "{failure:?}");
            assert_eq!(r.d.intake_refusal(&spec), None, "rules {version}: the drop is outside the closure");
        } else {
            assert_eq!((state, returns, failure), ("ready", 0, None), "rules {version}: off at its hub, not a try");
            assert_eq!(r.d.test_job_state("7"), None, "the vehicle is free");
            assert_eq!(r.d.closure_holding_drop("dz-harbour-17"), Some(pid));
            assert_eq!(r.d.intake_refusal(&spec).map(|(why, _)| why), Some("closure"));
            // lifted: the drop point is the plan's again
            r.d.lift_play(&op1(), pid).expect("lifted");
            r.d.controls_step(r.d.clock.now()).await;
            assert_eq!(r.d.closure_holding_drop("dz-harbour-17"), None);
        }
        let opts = replay::ReplayOptions { rules: replay::RulesAccepted::AtLeast(version), ..replay::ReplayOptions::default() };
        let report = replay::replay_str_with(&r.log.text(), &opts).expect("log parses");
        assert!(report.ok(), "rules {version}: replay mismatches: {:?}", report.mismatches);
    }
}

/// Rules 29 (`STAND_DOWN_UNLOADS_SINCE`): a vehicle a person's stand-down names, on its stand with
/// a parcel aboard, leaves the parcel at its hub for another vehicle at once (not a try) and is
/// proposed no delivery. Under rules 28 its delivery was proposed (and held for the person by the
/// policy's stand-down rule) with the parcel aboard.
#[tokio::test(start_paused = true)]
async fn from_rules_29_a_stood_down_vehicle_leaves_its_parcel_at_its_hub() {
    use fleetmesh_decide::delivery::{DzObservation, ObservedState};
    for version in [fleetmesh_decide::STAND_DOWN_UNLOADS_SINCE - 1, fleetmesh_decide::STAND_DOWN_UNLOADS_SINCE] {
        let r = super::lost_link::rig_rules(version);
        r.vehicle(7, Firmware::Copter, "delivery_drone", (37.8040, -122.4650));
        sleep(Duration::from_millis(500)).await;
        let scope = crate::decision::plays::StandDownScope { uids: vec!["7".into()], ..Default::default() };
        r.d.adopt_play(&op1(), PlayAsk { kind: PlayKind::StandDown, scope: Some(scope), recall: false, ..ground_stop("hub-presidio") }).expect("stood down");
        let t = fleetmesh_decide::Clock::now(&r.clock);
        r.d.feed().observations.insert("dz-harbour-17".into(), DzObservation { t, state: ObservedState::Clear, count: 0 });
        r.d.test_parcel("p-1", "hub-presidio", "dz-harbour-17", 1.0, 1);
        r.d.test_loaded("7", "p-1");
        r.d.test_propose_deliver("7", "p-1").await;
        let (state, returns, _, _, waits, _) = r.d.test_parcel_view("p-1").expect("p-1");
        if version < fleetmesh_decide::STAND_DOWN_UNLOADS_SINCE {
            assert_eq!(r.d.test_job_state("7"), Some(("Deliver".to_string(), true)), "rules {version}: its delivery proposed with the parcel aboard");
            assert_eq!(state, "loaded", "rules {version}");
        } else {
            assert_eq!(r.d.test_job_state("7"), None, "rules {version}: no delivery for it");
            assert_eq!((state, returns, waits), ("ready", 0, false), "rules {version}: at its hub for another vehicle now, not a try");
            assert!(r.log.text().contains("parcel p-1 off 7 at hub-presidio"), "said");
        }
        let opts = replay::ReplayOptions { rules: replay::RulesAccepted::AtLeast(version), ..replay::ReplayOptions::default() };
        let report = replay::replay_str_with(&r.log.text(), &opts).expect("log parses");
        assert!(report.ok(), "rules {version}: replay mismatches: {:?}", report.mismatches);
    }
}

/// Rules 29 (`WEATHER_ORDERS_WAIT_SINCE`): an order for a hub under a ground stop that lifts itself
/// when its weather clears waits for the weather, for at most `INTAKE_WEATHER_WAIT_S`, instead of
/// being declined at once; one the stop lets through (its priority) and one with no lift are met
/// by intake as before. Under rules 28 intake never waited after the person had answered.
#[tokio::test(start_paused = true)]
async fn from_rules_29_an_order_for_a_hub_its_weather_stops_waits_for_the_weather() {
    use crate::decision::controls::INTAKE_WEATHER_WAIT_S;
    for version in [fleetmesh_decide::WEATHER_ORDERS_WAIT_SINCE - 1, fleetmesh_decide::WEATHER_ORDERS_WAIT_SINCE] {
        let r = super::lost_link::rig_rules(version);
        let zone = r.d.places().drop_zones.keys().next().expect("a drop zone").clone();
        let spec = |priority: u8| crate::decision::delivery_rt::ParcelSpec {
            id: format!("p-{priority}"),
            from: "hub-presidio".into(),
            to: zone.clone(),
            mass_kg: 1.0,
            ready_s: 0.0,
            due_s: 1800.0,
            priority,
            class: "standard".into(),
            aboard: None,
            service: None,
            due_named: false,
            merchant: None,
            placed_s: None,
            prep_s: None,
        };
        let stop = r.d.adopt_play(&op1(), PlayAsk { lift: Some("conditions".into()), ..ground_stop("hub-presidio") }).expect("adopted");
        let waits = version >= fleetmesh_decide::WEATHER_ORDERS_WAIT_SINCE;
        assert_eq!(r.d.intake_waits(&spec(1), 0.0), waits, "rules {version}: a standard order under a stop that lifts with the weather");
        assert!(!r.d.intake_waits(&spec(1), INTAKE_WEATHER_WAIT_S), "rules {version}: not past the bound");
        assert!(!r.d.intake_waits(&spec(3), 0.0), "rules {version}: a priority the stop lets through");
        assert_eq!(r.d.intake_refusal(&spec(1)).map(|(why, _)| why), Some("ground_stop"), "met by intake once it stops waiting");
        r.d.lift_play(&op1(), stop["id"].as_u64().expect("id")).expect("lifted");
        // a stop with no lift is the person's closing of ordering: declined at once
        r.d.adopt_play(&op1(), ground_stop("hub-presidio")).expect("adopted");
        assert!(!r.d.intake_waits(&spec(1), 0.0), "rules {version}: a stop that does not lift with the weather");
        let opts = replay::ReplayOptions { rules: replay::RulesAccepted::AtLeast(version), ..replay::ReplayOptions::default() };
        let report = replay::replay_str_with(&r.log.text(), &opts).expect("log parses");
        assert!(report.ok(), "rules {version}: replay mismatches: {:?}", report.mismatches);
    }
}
