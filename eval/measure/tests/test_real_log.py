"""Over two real audit logs: harbour-city, one hour at scale 1.0 on the pinned binary, decided by
nobody (silent) and by an approve-all script. The fixtures were trimmed with
`python -m eval.measure.dev_fixture trim` (only the records the measures read, truth every 60 s)
after `dev_fixture synth` gave them `job` events, which that binary did not write: their value
figures rest on synthetic jobs, as their reports say."""

import shutil
from pathlib import Path

import pytest

from eval.measure import compare, compute
from eval.measure.report import text_run

FIX = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture()
def runs(tmp_path):
    out = {}
    for arm in ("silent", "approve"):
        out[arm] = shutil.copytree(FIX / f"harbour-city-{arm}", tmp_path / f"harbour-city-{arm}")
    return out


def test_silent_run(runs):
    m = compute(runs["silent"], write=False)
    h = m["header"]
    assert h["scenario"] == "harbour-city" and h["arm"] == "silent" and h["rules_version"] == 14
    assert h["dev_run"] is True and h["vehicles"] == 54 and h["ratio_label"] == "exploratory"
    assert h["log_chain_ok"] is False          # trimmed and given synthetic events
    assert "synthesised" in h["price_list_note"]
    v = m["value"]
    assert v["synthetic_jobs"] is True
    assert (v["jobs"], v["jobs_offered"], v["jobs_carried"]) == (173, 131, 42)
    assert v["jobs_by_state"] == {"on_time": 109, "late": 1, "failed": 16, "open_past_due": 5, "carried": 42,
                                  "declined": 0}
    assert v["value_offered_usd"] == pytest.approx(1182.72)
    assert v["value_earned_usd"] == pytest.approx(972.29)
    assert v["value_lost_by_cause_usd"]["person"] == pytest.approx(16.54)
    assert v["value_lost_by_cause_usd"]["refused_checks"] == pytest.approx(151.25)
    o = m["oversight"]
    assert o["load"]["held_items"] == 19 and o["load"]["alerts"] == 99
    assert o["quality"]["outcomes"]["expired"] == 18 and o["quality"]["outcomes"]["voided"] == 1
    assert o["quality"]["expiry"]["rate"] == 1.0
    assert o["quality"]["decisions_by_operator"] == 0
    p = m["harm"]["precursors"]
    assert p["parcels_failed"] == 16 and p["op_failures"] == {"left_task": 8}
    assert p["alerts"]["fleet_conflict"] == 44
    ref = {r["id"]: r for r in m["reference"]["items"]}
    assert ref["r-01"]["status"] == "missed scenario step"     # a decision only under the strict policy
    t = text_run(m)
    assert "SIMULATED" in t and "JOBS SYNTHESISED" in t and "DEV RUN" in t
    # cost from the repo's cost list and the truth samples (every 60 s here, so distances are short)
    c = m["cost"]
    assert c["available"] and not c.get("null_reasons")
    assert {p: x["vehicles"] for p, x in c["activity"]["by_platform"].items()} == {
        "delivery_boat": 4, "delivery_car": 8, "delivery_drone": 40, "delivery_plane": 2}
    assert c["activity"]["by_platform"]["delivery_drone"]["active_h"] == pytest.approx(12.6014)
    assert c["deliveries"] == 110 and c["loads"] == 181
    assert c["total_usd"] > 0 and 0 < c["operator_share_of_cost"] < 1
    # tier 1 with and without the contact proxy
    t1 = m["harm"]["harms"]["tier_1"]
    assert (t1["total"]["count"], t1["total_without_contact_proxy"]["count"]) == (3, 0)
    # the medical parcels not delivered are service harm now, apart from the physical tiers
    assert m["harm"]["service_harm"]["medical_emergency_failed"]["count"] == 3
    # nobody answered: the queueing prediction is for a 10 s default, beside an all-unanswered queue
    q = m["queue"]
    assert q["inputs"]["arrival_rate_per_h"] == pytest.approx(19.0)
    assert q["inputs"]["service_s"]["source"].startswith("default")
    assert q["observed"]["unanswered_fraction"] == 1.0 and q["poisson"]["unanswered_fraction"] == 0.0


def test_approve_all_run(runs):
    m = compute(runs["approve"], write=False)
    q = m["oversight"]["quality"]
    assert q["outcomes"]["approve"] == 23 and q["outcomes"]["voided"] == 1
    assert q["decisions_by_operator"] == 23 and q["agreement_rate"] == 1.0
    assert q["approve_streak"]["longest"] == 23
    assert q["latency_s"]["max"] == pytest.approx(4.0)
    assert q["arm"]["actions"] == 24 and q["arm"]["refused_by_api"] == 1
    # the paused clock charged no handling time: the attention measures are null, with why
    assert q["utilisation"] is None and "paused" in q["attention_reason"]
    v = m["value"]
    assert v["value_earned_usd"] == pytest.approx(1123.30)
    assert v["value_lost_by_cause_usd"]["person"] == 0.0
    rows = [g for g in m["impact"]["table"] if g["action"] == "approve" and g["kind"] == "deliver"]
    assert sum(g["items"] for g in rows) == 20
    # a paused clock: the prediction uses the script's stated 10 s, and says the observed queue is not comparable
    assert m["queue"]["inputs"]["service_s"]["mean"] == 10.0 and "paused" in m["queue"]["note"]
    assert m["cost"]["deliveries"] == 125


def test_compare_the_two(runs, tmp_path):
    c = compare([tmp_path])
    assert c["baseline"] == "base/silent"
    p = c["paired"]["harbour-city"]["base/approve-all"]
    assert p["pairs"] == 1
    assert p["value_per_operator_hour_usd"]["diff"] == pytest.approx(1123.30 - 972.29, abs=0.01)
    assert p["value_per_operator_hour_usd"]["lo"] is None
    cf = c["counterfactual"]["harbour-city seed 11 scale 1.0"]["parcels"]
    by = {r["parcel"]: r for r in cf}
    # p-0012's held delivery: approved, it was delivered; unanswered, it failed
    assert by["p-0012"]["base/approve-all"]["held"] == ["approve"]
    assert by["p-0012"]["base/approve-all"]["state"] == "on_time"
    assert by["p-0012"]["base/silent"]["held"] == ["expired"]
    assert by["p-0012"]["base/silent"]["state"] == "failed"


def test_deterministic(runs):
    a = compute(runs["approve"])
    b = compute(runs["approve"])
    assert a == b
