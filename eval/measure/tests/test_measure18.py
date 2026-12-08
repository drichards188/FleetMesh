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
