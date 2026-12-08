"""measure-18 (METRICS.md): the models' spend in the bottom line, risk as a rate, the people a
fleet needs, what a decision not to send avoided, and the scale charts."""

import pytest

from eval.measure import compute
from eval.measure.risk import model_spend_line

from .logkit import Log, sample, vehicle

CITY = (37.7900, -122.4200)     # on land, away from every harbour-city hub and drop zone


def flown(d, run=None, decisions=None, gust=6.0, hours=1.0, hazards=None):
    """A run of one delivery drone airborne over the city for `hours`, one order delivered."""
    lat, lon = CITY
    s = [sample(t, [vehicle(2, lat, lon, alt=60, armed=True, in_air=True, gust_mps=gust, above_home_m=60.0,
                            platform="delivery_drone")])
         for t in range(0, int(3600 * hours) + 10, 10)]
    log = Log()
    log.run_event()
    log.job(10, "p-1", price=10.0)
    log.intent(11, 1, "deliver", parcel="p-1", uids=["2"])
    log.done(300, 1)
    log.delivered(300, "p-1", uid="2")
    base = {"end_s": 3600.0, "disruptions": {"hazards": hazards or []}}
    return compute(log.write(d, run={**base, **(run or {})}, truth=s, decisions=decisions), write=False)


def test_the_models_spend_is_a_line_of_the_bottom_line_with_measure_17s_beside_it(tmp_path):
    spend = {"model_spend": {"calls": 4, "usd": 0.5, "usd_is": "the CLI's estimate"},
             "officer_spend": {"turns": 9, "usd": 1.25, "usd_is": "the CLI's estimate"}}
    m = flown(tmp_path / "a", run=spend)
    r = m["risk"]
    b = r["bottom_line"]
    assert r["model_spend"]["usd"] == pytest.approx(1.75)
    assert r["model_spend"]["by_actor_usd"] == {"operator": 0.5, "officer": 1.25}
    assert b["lines_usd"]["model_spend"] == pytest.approx(-1.75)
    assert b["usd"] == pytest.approx(b["without_model_spend"]["usd"] - 1.75, abs=0.01)
    # it is no judged line: the sensitivity moves the others and keeps it whole
    for k in ("low", "high"):
        assert b["sensitivity"][k]["usd"] == pytest.approx(b["without_model_spend"]["sensitivity"][k] - 1.75, abs=0.01)
    # a run with no model has nothing to charge
    none = flown(tmp_path / "b")["risk"]
    assert none["model_spend"]["usd"] == 0.0 and none["bottom_line"]["usd"] == none["bottom_line"]["without_model_spend"]["usd"]


def test_an_actor_that_called_a_model_with_no_dollars_is_listed_not_guessed():
    got = model_spend_line({"by_actor": {"operator": None, "officer": {"turns": 3, "usd": None}}})
    assert got["usd"] == 0.0 and got["unpriced_actors"] == ["officer"] and "floor" in got["note"]
    # the scripted officer calls no model: nothing to price, nothing unpriced
    assert model_spend_line({"by_actor": {"officer": {"turns": 0, "usd": None}}})["unpriced_actors"] == []


WIND = {"id": "wind-upset", "type": "wind_upset", "per": "flight_hour", "rate": 0.09, "rate_low": 0.03,
        "rate_high": 0.3, "compress": 1.0, "when": {"gust_above_mps": 11.0, "at_mps": 14.0, "cap_mps": 20.0},
        "platforms": ["delivery_drone"]}


def test_risk_is_a_rate_per_flight_hour_beside_the_target_never_in_the_money(tmp_path):
    r = flown(tmp_path / "a", gust=14.0, hazards=[WIND])["risk"]
    rt = r["rates"]
    assert rt["available"] and rt["flight_hours"] == pytest.approx(1.0, rel=0.02)
    # 0.09 canopy descents in the city an hour, each killing 0.00719 x 0.1 x 3.35 m2 x 0.02 people
    per = 0.00719 * 0.1 * 3.35 * 0.02
    assert rt["expected_fatalities"]["central"] == pytest.approx(0.09 * per, rel=0.02)
    assert rt["fatalities_per_million_flight_hours"]["central"] == pytest.approx(0.09 * per * 1e6, rel=0.03)
    # every input at its low (the rate's 0.03, a canopy's chance of killing 0) and at its high together
    assert rt["expected_fatalities"]["low"] == 0.0
    hi = 0.3 * 0.00719 * 0.3 * 7.4 * 0.86
    assert rt["expected_fatalities"]["high"] == pytest.approx(hi, rel=0.02)
    assert rt["target_fatalities_per_flight_hour"] == 1e-6
    assert rt["times_the_target"]["central"] == pytest.approx(0.09 * per / 1e-6, rel=0.03)
    # a strike in the city is no tier 1 event (that is near people)
    assert rt["expected_tier_1_events"]["central"] == 0.0
    # the money is as it was: the rate is beside it
    assert "rates" not in r["bottom_line"]["lines_usd"]


def test_people_killed_per_strike_follow_the_place_and_the_level():
    from eval.measure.cost import load_costs
    from eval.measure.risk import fatal_per_strike

    costs, _, _ = load_costs()
    city = fatal_per_strike(costs, "fall", "city")
    assert city == pytest.approx(0.00719 * 0.1 * 3.35 * 0.5)
    assert fatal_per_strike(costs, "fall", "near") == pytest.approx(2.0 * city)
    assert fatal_per_strike(costs, "fall", "water") == 0.0 and fatal_per_strike(costs, "fall", "controlled") == 0.0
    # the controlled ground's high (0.25 of the city's density) counts at the high level
    assert fatal_per_strike(costs, "fall", "controlled", "high") == pytest.approx(0.00719 * 0.25 * 0.3 * 7.4 * 1.0)
    assert fatal_per_strike(costs, None, "city") == 0.0, "a failsafe's landing strikes no one"


def test_one_person_in_the_pool_is_the_queueing_baseline():
    import random

    from eval.measure.queue import simulate
    from eval.measure.staffing import simulate_pool

    rng = random.Random(3)
    arr = sorted((rng.uniform(0, 3000), 0.0) for _ in range(60))
    jobs = [(a, a + rng.choice((30.0, 90.0, 300.0)), True) for a, _ in arr]
    svc = [40.0] * len(jobs)
    one = simulate([(a, e) for a, e, _ in jobs], lambda: 40.0, 3600.0)
    fate, busy = simulate_pool(jobs, svc, 1, 3600.0)
    assert fate.count("answered") == one["answered"] and fate.count("expired") == one["expired"]
    assert busy == pytest.approx(one["busy_s"])
    # more people answer no fewer
    assert simulate_pool(jobs, svc, 3, 3600.0)[0].count("answered") >= one["answered"]


def test_a_burst_of_held_orders_needs_as_many_people_as_answer_it_in_time(tmp_path):
    """Ten held orders at once, each with 60 s to its deadline and 50 s of the arm's handling: one
    person answers one, and the 5% mark needs all ten answered, so ten people; the staffed bottom
    line pays ten operators' wages where the run paid one."""
    lat, lon = CITY
    s = [sample(t, [vehicle(2, lat, lon, alt=60, armed=True, in_air=True, above_home_m=60.0,
                            platform="delivery_drone")]) for t in range(0, 3610, 10)]
    log = Log()
    log.run_event()
    looks = []
    for n in range(1, 11):
        log.job(90, f"p-{n}", price=10.0)
        log.intent(100, n, "deliver", parcel=f"p-{n}", uids=["2"], held=["WX_GUST"], expire_in_s=60.0)
        looks.append({"t_s": 150.0, "started_s": 100.0, "item": f"intent:{n}", "action": "approve", "handling_s": 50.0})
    for n in range(1, 11):
        log.expire(160, n)
    m = compute(log.write(tmp_path / "r", run={"end_s": 3600.0, "clock": "charged"}, truth=s, decisions=looks),
                write=False)
    st = m["staffing"]
    assert st["available"], st
    assert st["items"]["held"] == 10 and st["items"]["held_by_risk_class"] == {"cargo_only": 10}
    first = st["by_people"][0]
    assert first["people"] == 1 and first["unanswered_by_class"]["cargo_only"] == pytest.approx(0.9)
    need = st["people_needed"]
    assert need["central"] == 10 and need["low"] == need["high"] == 10, "the same handling in every replication"
    assert st["vehicles_per_person_needed"]["central"] == pytest.approx(0.1)
    b = m["risk"]["bottom_line"]
    each = m["cost"]["components_usd"]["operator"]
    assert b["staffed"]["people"] == 10 and b["staffed"]["usd"] == pytest.approx(b["usd"] - 9 * each, abs=0.02)


def test_staffing_is_null_with_a_reason_when_nobody_answered(tmp_path):
    m = flown(tmp_path / "a", run={"clock": "charged"})
    assert m["staffing"]["available"] is False and "no handling time" in m["staffing"]["reason"]
    assert m["risk"]["bottom_line"]["staffed"]["available"] is False


def test_a_scale_chart_draws_its_target_and_takes_its_whisker_from_the_sensitivity():
    from eval.measure.expert import CHART_REFS, CHART_SPREAD, CHARTS
    from eval.measure.report import svg_series

    svg = svg_series({"careful": [(36, 0.05), (72, 0.2)]}, "vehicles", "killed per million flight hours",
                     refs=[(1.0, "target level")])
    assert 'stroke-dasharray="2 3"' in svg and "target level" in svg
    # the axis reaches the target even where every point is far under it
    assert ">1</text>" in svg or ">1.00</text>" in svg or ">1.0</text>" in svg
    keys = [k for k, _ in CHARTS]
    assert {"bottom_line_per_hour_usd", "bottom_line_staffed_per_hour_usd", "people_needed", "fatal_pmfh"} <= set(keys)
    assert CHART_SPREAD["bottom_line_per_hour_usd"][:2] == ("bottom_line_high_per_hour_usd",
                                                            "bottom_line_low_per_hour_usd")
    assert CHART_REFS["fatal_pmfh"][0][0] == "fatal_target_pmfh"


def test_the_whatif_gives_each_decision_not_to_send_its_harm_avoided_and_value_forgone():
    from eval.measure.notsent import whatif_points

    def res(usd, lines=None):
        return {"usd": usd, "same_before": True, **({"lines_usd": lines} if lines else {})}
    sent = {"value_earned": 120.0, "penalties": -5.0, "third_party_harm": -300.0, "pause": -50.0}
    kept = {"value_earned": 100.0, "penalties": -5.0, "third_party_harm": 0.0, "pause": 0.0}
    wf = {"floor_usd": 10.0, "points": [
        # a rejection that avoided $350 of harm for $20 of value
        {"point": "intent:7#1", "item": "intent:7", "who": "person", "taken": "reject",
         "results": {"reject": res(-150.0, kept), "approve": res(-480.0, sent)}},
        # a ground stop within the floor: no lines kept
        {"point": "alert:weather:hub-a#0", "item": "alert:weather:hub-a", "who": "person",
         "taken": "control:ground_stop", "results": {"control:ground_stop": res(-100.0), "leave": res(-104.0),
                                                     "ack": res(-108.0)}},
        # a divert moves the work: not a decision not to send
        {"point": "alert:hub:hub-b#0", "item": "alert:hub:hub-b", "who": "person", "taken": "control:divert_hub",
         "results": {"control:divert_hub": res(-1.0), "leave": res(-500.0)}},
        # the officer turned an order down and passing it on would have done better
        {"point": "officer:intent:9#1", "item": "intent:9", "who": "officer", "taken": "turned_down",
         "results": {"turned_down": res(-200.0, kept), "escalated": res(-150.0, kept)}},
    ]}
    got = whatif_points(wf, [])
    assert got["available"] and got["decisions"] == 3 and got["scored"] == 3
    rows = {r["point"]: r for r in got["rows"]}
    rej = rows["intent:7#1"]
    assert rej["better"] == "not sent" and rej["bottom_line_gain_usd"] == pytest.approx(330.0)
    assert rej["value_forgone_usd"] == pytest.approx(20.0) and rej["harm_avoided_usd"] == pytest.approx(350.0)
    assert rows["alert:weather:hub-a#0"]["better"] == "within the floor"
    assert "within the noise floor" in rows["alert:weather:hub-a#0"]["lines"]
    assert rows["officer:intent:9#1"]["better"] == "sent"
    assert (got["better_not_sent"], got["better_sent"], got["within_the_floor"]) == (1, 1, 1)
    assert got["harm_avoided_above_floor"] == 1 and got["harm_avoided_usd"] == pytest.approx(350.0)
    assert whatif_points(None, [])["available"] is False


def test_a_rejection_is_estimated_from_its_hubs_flights_and_read_beside_the_whatif(tmp_path):
    """One drone flies an hour in gusts over the city; an order of the same hub is rejected at
    the half hour. The estimate is the drone's risk an airborne hour over the window, times the
    order's 2 km out and back at 12 m/s; the what-if beside the run is read and carried."""
    import json

    lat, lon = CITY
    s = [sample(t, [vehicle(2, lat, lon, alt=60, armed=True, in_air=True, gust_mps=16.0, above_home_m=60.0,
                            platform="delivery_drone")]) for t in range(0, 3610, 10)]
    log = Log()
    log.run_event()
    log.job(1700, "p-9", price=12.0)
    log.intent(1750, 9, "deliver", parcel="p-9", uids=["2"], held=["WX_GUST"])
    log.reject(1800, 9)
    d = log.write(tmp_path / "r", run={"end_s": 3600.0, "disruptions": {"hazards": [WIND]}}, truth=s)
    m = compute(d, write=False)
    ns = m["not_sent"]
    assert ns["count"] == 1 and ns["by_kind"]["rejection"]["count"] == 1
    est = ns["decisions"][0]["estimate"]
    assert est["estimated"], est
    # the exposure's own rate: the drone was in the gust the whole hour
    ex = next(h for h in m["risk"]["exposure"]["hazards"] if h["id"] == "wind-upset")
    usd_per_h = ex["expected_airframe_usd"] + ex["expected_third_party_usd"] + ex["expected_pause_usd"]
    planned_h = 2 * 2000.0 / 12.0 / 3600.0
    assert est["planned_flight_h"] == pytest.approx(planned_h, rel=1e-3)
    assert est["central"]["usd"] == pytest.approx(usd_per_h * planned_h, rel=0.05)
    assert est["low"]["window_s"] == [1500.0, 2100.0]
    assert ns["whatif"]["available"] is False
    assert m["value"]["lost_to_decisions"]["harm_beside"]["harm_avoided"]["whatif_usd"] is None
    # with the what-if beside it, the measures read it
    (d / "whatif.json").write_text(json.dumps({"floor_usd": 5.0, "points": [
        {"point": "intent:9#1", "item": "intent:9", "who": "person", "taken": "reject",
         "results": {"reject": {"usd": -10.0, "lines_usd": {"value_earned": 0.0, "third_party_harm": 0.0}},
                     "approve": {"usd": -40.0, "lines_usd": {"value_earned": 12.0, "third_party_harm": -42.0}}}}]}))
    m2 = compute(d, write=False)
    assert m2["not_sent"]["decisions"][0]["whatif"]["better"] == "not sent"
    assert m2["shortfall"]["decisions"]["harm_avoided"]["whatif_usd"] == pytest.approx(42.0)
