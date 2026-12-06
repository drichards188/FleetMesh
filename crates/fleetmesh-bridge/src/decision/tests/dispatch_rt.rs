//! The delivery runtime's answers to three findings of the first measured runs (2026-12-04):
//!
//! - bd fleetmesh-n15.9: a person's reject of a held pickup or delivery is "not this order now":
//!   the parcel stays at its hub (or its vehicle brings it back) and is offered again after
//!   `retry_after_s`, a try; turned down `max_tries` times it fails, its reason saying a person
//!   turned it down each time. Before, a rejected delivery failed its parcel outright.
//! - bd fleetmesh-7ad: a delivery its vehicle's battery no longer covers with margin is never
//!   proposed to be refused: on the ground at its hub the parcel comes off for another vehicle and
//!   the vehicle gets a fresh pack; in the air the vehicle comes home with it, and it is offered
//!   again at once; a held delivery whose vehicle waits in the air is withdrawn for it once its
//!   margin goes. None is a try.
//! - bd fleetmesh-fzi: one plan offers one parcel per drop zone.

use super::*;

/// Crissy Field hub (`hub-presidio`), where its drones load.
const HUB: (f64, f64) = (37.8040, -122.4650);

/// The shipped policy with a copter's energy reserve raised to 60%: a test drone's 90% then does
/// not cover a delivery across the harbour with margin.
fn short_rig() -> Rig {
    let mut p = Policy::load(&root().join("sim/policy.toml")).expect("policy");
    let mut d = p.rules.delivery.clone().unwrap_or_default();
    d.energy.reserve_pct.copter = 60.0;
    p.rules.delivery = Some(d);
    rig_with(p)
}

/// A held order of the dispatcher's for `uid`'s delivery of `parcel` (a confirmation, which always
/// waits for a person, stands in for a held delivery).
async fn held(r: &Rig, uid: Uid, parcel: &str) -> IntentId {
    let req = IntentRequest {
        task: "confirm_drop_zone".into(),
        uids: vec![uid],
        params: crate::tasks::TaskParams { parcel: Some(parcel.into()), drop_zone: Some("dz-harbour-17".into()), ..Default::default() },
        constraints: Default::default(),
        rationale: Some("a held order of the dispatcher's, for the test".into()),
        group: None,
    };
    let id = r.d.agent_propose(&AgentId::new("dispatcher"), req).await.expect("proposed").id;
    assert_eq!(r.d.lock().engine.intent(id).expect("intent").state(), State::PendingApproval);
    r.d.test_job(&uid.to_string(), parcel, true, id);
    id
}

fn delivery_events(r: &Rig, kind: &str) -> Vec<serde_json::Value> {
    r.log
        .text()
        .lines()
        .filter_map(|l| serde_json::from_str::<serde_json::Value>(l).ok())
        .filter(|e| e["type"] == "delivery.event" && e["kind"] == kind)
        .collect()
}

fn delivers(r: &Rig) -> usize {
    r.d.lock().engine.intents().filter(|i| i.spec().kind() == fleetmesh_decide::TaskKind::Deliver).count()
}

#[tokio::test(start_paused = true)]
async fn a_persons_reject_is_not_now_a_try_and_turned_down_each_time_the_parcel_fails_saying_so() {
    let r = rig();
    r.vehicle(7, Firmware::Copter, "delivery_drone", HUB);
    sleep(Duration::from_millis(500)).await;
    r.d.test_parcel("p-1", "hub-presidio", "dz-harbour-17", 1.0, 1);
    // loaded on its stand, its delivery held for a person, who rejects it
    r.d.test_loaded("7", "p-1");
    let id = held(&r, 7, "p-1").await;
    r.d.reject(&op1(), id.0, Some("not now".into())).expect("rejected");
    r.d.test_follow().await;
    let (state, returns, by_person, packs, waits, failure) = r.d.test_parcel_view("p-1").expect("p-1");
    assert_eq!((state, returns, by_person, packs), ("ready", 1, 1, 0), "back at its hub, a try");
    assert!(waits, "offered again only after retry_after_s");
    assert!(failure.is_none(), "not failed: a reject is not now, not never");
    let said = delivery_events(&r, "turned_down");
    assert_eq!(said.len(), 1, "{said:?}");
    assert_eq!(said[0]["data"]["by"], "op-1");
    assert!(said[0]["detail"].as_str().is_some_and(|d| d.contains("not this order now")), "{}", said[0]);
    // offered again, held again, rejected again: max_tries (2) turned down by a person
    r.d.test_loaded("7", "p-1");
    let again = held(&r, 7, "p-1").await;
    r.d.reject(&op1(), again.0, None).expect("rejected");
    r.d.test_follow().await;
    let (state, returns, by_person, _, _, failure) = r.d.test_parcel_view("p-1").expect("p-1");
    assert_eq!((state, returns, by_person), ("failed", 2, 2));
    let failure = failure.expect("why it failed");
    assert!(failure.contains("a person turned it down each time") && failure.contains("rejected by op-1"), "{failure}");
    r.replays();
}

#[tokio::test(start_paused = true)]
async fn a_rejected_delivery_under_way_comes_back_with_its_parcel_and_a_rejected_pickup_waits() {
    let r = rig();
    // in the field, away from every hub: its vehicle brings the parcel back
    r.vehicle(8, Firmware::Copter, "delivery_drone", (LAT, LON));
    sleep(Duration::from_millis(500)).await;
    r.d.test_parcel("p-2", "hub-presidio", "dz-harbour-17", 1.0, 1);
    r.d.test_loaded("8", "p-2");
    let id = held(&r, 8, "p-2").await;
    r.d.reject(&op1(), id.0, None).expect("rejected");
    r.d.test_follow().await;
    assert_eq!(r.d.test_job_state("8").map(|(s, _)| s), Some("Return".to_string()), "8 comes back with it");
    let (state, returns, by_person, _, _, failure) = r.d.test_parcel_view("p-2").expect("p-2");
    assert_eq!((state, returns, by_person), ("loaded", 0, 1), "the try is counted once it is back");
    assert!(failure.is_none());
    r.d.test_parcel_back("p-2", "hub-presidio");
    let (state, returns, _, _, waits, _) = r.d.test_parcel_view("p-2").expect("p-2");
    assert_eq!((state, returns, waits), ("ready", 1, true));
    // a held pickup a person rejects: the parcel waits at its hub as long, a try
    r.vehicle(9, Firmware::Copter, "delivery_drone", HUB);
    sleep(Duration::from_millis(500)).await;
    r.d.test_parcel("p-3", "hub-presidio", "dz-harbour-17", 1.0, 1);
    let id = held(&r, 9, "p-3").await;
    r.d.test_job("9", "p-3", false, id);
    r.d.reject(&op1(), id.0, None).expect("rejected");
    r.d.test_follow().await;
    let (state, returns, by_person, _, waits, _) = r.d.test_parcel_view("p-3").expect("p-3");
    assert_eq!((state, returns, by_person, waits), ("ready", 1, 1, true));
    r.replays();
}

#[tokio::test(start_paused = true)]
async fn a_battery_short_of_a_delivery_brings_its_parcel_off_or_home_for_a_pack_and_no_try() {
    let r = short_rig();
    // on its stand, loaded: the zone looks clear, but 90% does not cover the delivery over a 60%
    // reserve; the parcel comes off for another vehicle and 7 gets a fresh pack
    r.vehicle(7, Firmware::Copter, "delivery_drone", HUB);
    sleep(Duration::from_millis(500)).await;
    let t = fleetmesh_decide::Clock::now(&r.clock);
    r.d.feed().observations.insert("dz-harbour-17".into(), fleetmesh_decide::delivery::DzObservation { t, state: fleetmesh_decide::delivery::ObservedState::Clear, count: 0 });
    r.d.test_parcel("p-1", "hub-presidio", "dz-harbour-17", 1.0, 1);
    r.d.test_loaded("7", "p-1");
    r.d.test_propose_deliver("7", "p-1").await;
    assert_eq!(delivers(&r), 0, "nothing proposed for the energy check to refuse");
    let (state, returns, _, packs, waits, failure) = r.d.test_parcel_view("p-1").expect("p-1");
    assert_eq!((state, returns, packs, waits), ("ready", 0, 1, false), "off at its hub, offered again at once, not a try");
    assert!(failure.is_none());
    assert_eq!(r.d.test_pack("p-1", "7"), (false, true), "7 wants a fresh pack");
    let said = delivery_events(&r, "wait");
    assert!(said.iter().any(|e| e["data"]["energy"] == true && e["data"]["codes"][0] == "ENERGY_INSUFFICIENT"), "{said:?}");
    // in the air (away from every hub), loaded: it comes home with the parcel, offered again once
    // it is there, at once and not a try
    r.vehicle(8, Firmware::Copter, "delivery_drone", (LAT, LON));
    sleep(Duration::from_millis(500)).await;
    let t = fleetmesh_decide::Clock::now(&r.clock);
    r.d.feed().observations.insert("dz-harbour-17".into(), fleetmesh_decide::delivery::DzObservation { t, state: fleetmesh_decide::delivery::ObservedState::Clear, count: 0 });
    r.d.test_parcel("p-2", "hub-presidio", "dz-harbour-17", 1.0, 1);
    r.d.test_loaded("8", "p-2");
    r.d.test_propose_deliver("8", "p-2").await;
    assert_eq!(delivers(&r), 0);
    assert_eq!(r.d.test_job_state("8").map(|(s, _)| s), Some("Return".to_string()), "8 comes home with it");
    assert!(r.d.test_pack("p-2", "8").0);
    r.d.test_parcel_back("p-2", "hub-presidio");
    let (state, returns, _, packs, waits, _) = r.d.test_parcel_view("p-2").expect("p-2");
    assert_eq!((state, returns, packs, waits), ("ready", 0, 1, false), "home for a pack is no try");
    r.replays();
}

#[tokio::test(start_paused = true)]
async fn a_delivery_held_for_a_person_is_withdrawn_once_its_vehicles_margin_goes_in_the_air() {
    let r = short_rig();
    r.vehicle(8, Firmware::Copter, "delivery_drone", (LAT, LON));
    sleep(Duration::from_millis(500)).await;
    r.d.test_parcel("p-2", "hub-presidio", "dz-harbour-17", 1.0, 1);
    r.d.test_loaded("8", "p-2");
    let id = held(&r, 8, "p-2").await;
    r.d.test_follow().await;
    assert_eq!(r.d.lock().engine.intent(id).expect("intent").state(), State::Voided, "the dispatcher withdrew it");
    assert!(r.d.test_pack("p-2", "8").0, "8 comes home with it for a pack");
    let (state, returns, by_person, packs, _, failure) = r.d.test_parcel_view("p-2").expect("p-2");
    assert_eq!((state, returns, by_person, packs), ("loaded", 0, 0, 1));
    assert!(failure.is_none());
    assert!(delivery_events(&r, "withdrawn").iter().any(|e| e["data"]["energy"] == true));
    r.replays();
}

/// Rules 18: vehicle 8 in the air with its parcel, its delivery held back by a ground stop at its
/// hub, its battery no longer covering the delivery with margin (a 60% reserve): from rules 18 it
/// comes home for a pack (not a try); under rules 17 it waited in the air for the play to end.
#[tokio::test(start_paused = true)]
async fn from_rules_18_one_a_ground_stop_holds_back_in_the_air_comes_home_once_its_margin_goes() {
    for (version, home) in [(fleetmesh_decide::PAD_COLUMN_SINCE, false), (fleetmesh_decide::ENERGY_PRIORITY_SINCE, true)] {
        let mut p = Policy::load(&root().join("sim/policy.toml")).expect("policy");
        let mut d = p.rules.delivery.clone().unwrap_or_default();
        d.energy.reserve_pct.copter = 60.0;
        p.rules.delivery = Some(d);
        p.rules.rules_version = version;
        let r = rig_with(p);
        r.vehicle(8, Firmware::Copter, "delivery_drone", (LAT, LON));
        sleep(Duration::from_millis(500)).await;
        r.d.test_parcel("p-2", "hub-presidio", "dz-harbour-17", 1.0, 1);
        r.d.test_loaded("8", "p-2");
        let stop = crate::decision::plays::PlayAsk {
            kind: fleetmesh_decide::plays::PlayKind::GroundStop,
            hub: "hub-presidio".into(),
            codes: vec![],
            limits: Default::default(),
            except_priority: Some(3),
            for_s: Some(600),
            lift: None,
            recall: false,
            area: None,
            scope: None,
            to: None,
        };
        r.d.adopt_play(&op1(), stop).expect("adopted");
        r.d.test_propose_deliver("8", "p-2").await;
        assert_eq!(delivers(&r), 0, "rules {version}: nothing proposed under the stop");
        let job = r.d.test_job_state("8").map(|(s, _)| s);
        if home {
            assert_eq!(job, Some("Return".to_string()), "rules {version}: 8 comes home with it");
            assert!(r.d.test_pack("p-2", "8").0, "for a fresh pack");
            assert!(delivery_events(&r, "wait").iter().any(|e| e["data"]["energy"] == true));
        } else {
            assert_eq!(job, Some("Deliver".to_string()), "rules {version}: 8 waits in the air for the play");
        }
        let opts = replay::ReplayOptions { rules: replay::RulesAccepted::AtLeast(version), ..replay::ReplayOptions::default() };
        let report = replay::replay_str_with(&r.log.text(), &opts).expect("log parses");
        assert!(report.ok(), "rules {version}: replay mismatches: {:?}", report.mismatches);
    }
}

#[tokio::test(start_paused = true)]
async fn one_plan_offers_one_parcel_per_drop_zone_the_most_urgent_first() {
    let r = rig();
    let offered = r.d.test_one_per_zone(&[("p-a", "dz-harbour-17", 1), ("p-b", "dz-harbour-17", 3), ("p-c", "dz-marina-kerb", 1)]);
    assert_eq!(offered, vec!["p-b".to_string(), "p-c".to_string()]);
    let said = delivery_events(&r, "wait");
    assert_eq!(said.len(), 1, "{said:?}");
    assert_eq!((said[0]["parcel"].as_str(), said[0]["data"]["codes"][0].as_str()), (Some("p-a"), Some("DZ_IN_USE")));
    // logged once while it waits
    r.d.test_one_per_zone(&[("p-a", "dz-harbour-17", 1), ("p-b", "dz-harbour-17", 3)]);
    assert_eq!(delivery_events(&r, "wait").len(), 1);
}

/// Rules 28 (`ZONE_TURN_YIELD_SINCE`): a parcel the last plan left unassigned is offered again but
/// yields its zone's turn, so the next parcel for that zone is offered beside it.
#[tokio::test(start_paused = true)]
async fn a_parcel_the_last_plan_could_not_place_yields_its_zones_turn() {
    let r = rig();
    r.d.rt().zone_yield.insert("p-b".into());
    let offered = r.d.test_one_per_zone(&[("p-a", "dz-harbour-17", 1), ("p-b", "dz-harbour-17", 3)]);
    assert_eq!(offered, vec!["p-a".to_string(), "p-b".to_string()]);
    assert!(fleetmesh_decide::RulesConfig::default().at_least(fleetmesh_decide::ZONE_TURN_YIELD_SINCE));
}

/// Rules 28 (`DEPART_LOOK_TIMER_SINCE`): a loaded vehicle on its stand whose drop zone does not
/// look clear waits up to `depart_wait_s` from its own first look that is not clear, and a clear
/// look ends that wait. Under rules 27 the wait was timed from the job's wait of any kind, so one
/// that had waited for the hub's sequencing found the look's time spent at its first look and kept
/// its parcel at once.
#[tokio::test(start_paused = true)]
async fn from_rules_28_the_look_before_departure_is_timed_from_its_own_first_look() {
    use fleetmesh_decide::delivery::{DzObservation, ObservedState};
    let see = |r: &Rig, state: ObservedState| {
        let t = fleetmesh_decide::Clock::now(&r.clock);
        let count = if state == ObservedState::Clear { 0 } else { 2 };
        r.d.feed().observations.insert("dz-harbour-17".into(), DzObservation { t, state, count });
    };
    let kept = |r: &Rig| delivery_events(r, "look").iter().filter(|e| e["data"]["kept"] == true).count();
    for version in [fleetmesh_decide::DEPART_LOOK_TIMER_SINCE - 1, fleetmesh_decide::DEPART_LOOK_TIMER_SINCE] {
        let mut p = Policy::load(&root().join("sim/policy.toml")).expect("policy");
        p.rules.rules_version = version;
        let r = rig_with(p);
        r.vehicle(7, Firmware::Copter, "delivery_drone", HUB);
        sleep(Duration::from_millis(500)).await;
        r.d.test_parcel("p-1", "hub-presidio", "dz-harbour-17", 1.0, 1);
        r.d.test_loaded("7", "p-1");
        // it waited 200 s on its stand for the hub's sequencing before its first look
        let t0 = fleetmesh_decide::Clock::now(&r.clock).0;
        r.d.test_job_waited("7", t0 - 200_000, "SEP_HUB_ZONE");
        let (_, wait_s) = r.d.test_look_since("7");
        assert!(wait_s > 0.0 && wait_s < 200.0, "the test needs a look wait under the 200 s waited ({wait_s})");
        see(&r, ObservedState::Occupied);
        r.d.test_propose_deliver("7", "p-1").await;
        if version < fleetmesh_decide::DEPART_LOOK_TIMER_SINCE {
            // rules 27: the 200 s waited for the sequencing counted as the look's: kept at once
            assert_eq!(kept(&r), 1, "rules {version}: kept at its first look");
            assert_eq!(r.d.test_parcel_view("p-1").expect("p-1").0, "ready", "back at its hub");
            assert_eq!(r.d.test_look_since("7").0, None);
        } else {
            // rules 28: its own first look starts the wait
            assert_eq!(kept(&r), 0, "rules {version}: it waits and looks again");
            assert_eq!(r.d.test_look_since("7").0, Some(t0), "timed from this first look");
            // half the wait later, still not clear: still waiting, the timer unchanged
            sleep(Duration::from_millis((wait_s / 2.0 * 1000.0) as u64)).await;
            r.clock.advance_ms((wait_s / 2.0 * 1000.0) as i64);
            see(&r, ObservedState::Occupied);
            r.d.test_propose_deliver("7", "p-1").await;
            assert_eq!(kept(&r), 0);
            assert_eq!(r.d.test_look_since("7").0, Some(t0));
            // 1 s short of depart_wait_s from its own first look: still waiting; at it: kept
            sleep(Duration::from_millis(((wait_s / 2.0 - 1.0) * 1000.0) as u64)).await;
            r.clock.advance_ms(((wait_s / 2.0 - 1.0) * 1000.0) as i64);
            see(&r, ObservedState::Occupied);
            r.d.test_propose_deliver("7", "p-1").await;
            assert_eq!(kept(&r), 0, "1 s short of depart_wait_s from its own look");
            sleep(Duration::from_millis(1_000)).await;
            r.clock.advance_ms(1_000);
            see(&r, ObservedState::Occupied);
            r.d.test_propose_deliver("7", "p-1").await;
            assert_eq!(kept(&r), 1, "kept depart_wait_s after its own first look");
            assert_eq!(r.d.test_parcel_view("p-1").expect("p-1").0, "ready", "back at its hub");
            // another loaded vehicle: a look that is not clear starts its wait, a clear one ends it
            r.vehicle(8, Firmware::Copter, "delivery_drone", HUB);
            sleep(Duration::from_millis(500)).await;
            r.d.test_parcel("p-2", "hub-presidio", "dz-harbour-17", 1.0, 1);
            r.d.test_loaded("8", "p-2");
            see(&r, ObservedState::Occupied);
            r.d.test_propose_deliver("8", "p-2").await;
            assert!(r.d.test_look_since("8").0.is_some());
            sleep(Duration::from_millis(10_000)).await;
            r.clock.advance_ms(10_000);
            see(&r, ObservedState::Clear);
            r.d.test_propose_deliver("8", "p-2").await;
            assert_eq!(r.d.test_look_since("8").0, None, "a clear look ends the look's wait");
        }
        let opts = replay::ReplayOptions { rules: replay::RulesAccepted::AtLeast(version), ..replay::ReplayOptions::default() };
        let report = replay::replay_str_with(&r.log.text(), &opts).expect("log parses");
        assert!(report.ok(), "rules {version}: replay mismatches: {:?}", report.mismatches);
    }
}

/// Rules 30 (`STALE_PICTURE_WAITS_SINCE`): what a delivery held for a stale picture waits for
/// whatever the wait: the stale picture alone, or beside our own spacing and other traffic; never
/// beside a code that is a person's (a thin margin), and never without it.
#[test]
fn a_stale_picture_alone_is_waited_for() {
    let c = |xs: &[&str]| xs.iter().map(|x| x.to_string()).collect::<Vec<String>>();
    use crate::decision::delivery_rt::stale_picture_only;
    assert!(stale_picture_only(&c(&["SEP_TRAFFIC_UNKNOWN"])));
    assert!(stale_picture_only(&c(&["SEP_TRAFFIC_UNKNOWN", "SEP_MARGINAL", "SEP_TRAFFIC_CONFLICT"])));
    assert!(!stale_picture_only(&c(&["SEP_TRAFFIC_UNKNOWN", "ENERGY_MARGIN_THIN"])));
    assert!(!stale_picture_only(&c(&["SEP_MARGINAL"])));
    let rules = |n: u32| fleetmesh_decide::RulesConfig { rules_version: n, ..fleetmesh_decide::RulesConfig::default() };
    assert!(rules(fleetmesh_decide::STALE_PICTURE_WAITS_SINCE).stale_picture_waits());
    assert!(!rules(fleetmesh_decide::STALE_PICTURE_WAITS_SINCE - 1).stale_picture_waits());
}
