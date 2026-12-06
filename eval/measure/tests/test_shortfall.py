"""The shortfall from the schedule by cause (METRICS.md section 2.9) on a synthetic log."""

import pytest

from eval.measure import compute
from eval.measure.logs import read_run_dir
from eval.measure.model import build
from eval.measure.shortfall import CAUSES_PATH, compute_shortfall, load_table
from eval.measure.value import compute_value

from .logkit import Log


def run(tmp_path, extra=None):
    log = Log()
    log.run_event()
    # p-1: on time, nothing lost
    log.job(10, "p-1")
    log.intent(11, 1, "deliver", parcel="p-1")
    log.loaded(11, "p-1")
    log.done(300, 1)
    log.delivered(300, "p-1")
    # p-2: rejected by the person, then failed: a decision
    log.job(20, "p-2", price=10.0)
    log.intent(21, 2, "deliver", parcel="p-2", held=["GEOFENCE_RESTRICTED"])
    log.reject(40, 2, by="op-script")
    log.failed(41, "p-2", "rejected", 2, ["GEOFENCE_RESTRICTED"])
    # p-3: a hold that expired unanswered failed it: waiting for a person
    log.job(30, "p-3", price=8.0)
    log.intent(31, 3, "deliver", parcel="p-3", held=["ENERGY_MARGIN_THIN"])
    log.expire(151, 3)
    log.failed(152, "p-3", "expired", 3)
    # p-4: refused for the gust: conditions
    log.job(40, "p-4", price=6.0)
    log.intent(41, 4, "deliver", parcel="p-4", failed=["WX_GUST_LIMIT"])
    log.failed(42, "p-4", "rejected", 4, ["WX_GUST_LIMIT"])
    # p-5: twenty minutes of wind, then a hold that expired; open at the end: person over conditions
    log.job(50, "p-5", price=7.0, due_in_s=1800)
    log.loaded(51, "p-5")
    log.wait(60, "p-5", ["DZ_GUST_AT_ZONE"])
    log.intent(1260, 5, "deliver", parcel="p-5", held=["WX_GUST_LIMIT_MARGINAL"])
    log.expire(1380, 5)
    # p-6: half an hour of the hub's sequencing, delivered late: capacity
    log.job(60, "p-6", price=10.0, due_in_s=600)
    log.loaded(61, "p-6")
    log.wait(70, "p-6", ["SEP_HUB_ZONE", "SEP_ROUTE_CONFLICT"])
    log.intent(1870, 6, "deliver", parcel="p-6")
    log.done(1900, 6)
    log.delivered(1900, "p-6")
    # p-7: no wait at all, travel outlasted its due time: the fallback
    log.job(70, "p-7", price=10.0, due_in_s=60)
    log.intent(71, 7, "deliver", parcel="p-7")
    log.loaded(71, "p-7")
    log.done(1271, 7)
    log.delivered(1271, "p-7")
    # p-8: its vehicle left the task in flight: harm or failure in flight
    log.job(80, "p-8", price=9.0)
    log.intent(81, 8, "deliver", parcel="p-8")
    log.loaded(81, "p-8")
    log.state(400, 8, "fail", "failed", "vehicle 1: failed (vehicle left the task, now in RTL)")
    log.failed(400, "p-8", "failed", 8)
    # p-9: open at the end, held for a code the table does not name: not explained
    log.job(90, "p-9", price=5.0, due_in_s=600)
    log.loaded(91, "p-9")
    log.wait(100, "p-9", ["SOMETHING_NEW"])
    if extra:
        extra(log)
    return log.write(tmp_path / "r", run={"end_s": 3600.0, "duration_s": 3600.0})


def test_each_parcel_is_charged_to_one_cause_and_the_causes_sum_to_the_shortfall(tmp_path):
    m = compute(run(tmp_path), write=False)
    s = m["shortfall"]
    assert s["available"] and s["schedule_usd"] == pytest.approx(75.0)
    assert s["check"]["difference_usd"] == pytest.approx(0.0, abs=0.01)
    assert s["shortfall_usd"] == pytest.approx(m["value"]["value_lost_usd"], abs=0.01)
    cause = {p: v.get("shortfall_cause") for p, v in m["parcels"].items()}
    assert cause == {"p-1": None, "p-2": "decision", "p-3": "person", "p-4": "conditions", "p-5": "person",
                     "p-6": "capacity", "p-7": "in_progress", "p-8": "in_flight", "p-9": "unexplained"}
    by = s["by_cause"]
    assert by["decision"]["usd"] == pytest.approx(10.0) and by["unexplained"]["usd"] == pytest.approx(5.0)
    assert by["conditions"]["by_detail"] == {"wind": 6.0}
    # p-5 showed wind and an expiry: the precedence charged the person, and says so
    assert by["conditions"]["present_usd"] == pytest.approx(13.0) and by["conditions"]["sole_usd"] == pytest.approx(6.0)
    assert s["contested"]["over"]["person over conditions"] == {"parcels": 1, "usd": 7.0}
    assert s["decisions"]["by_who_usd"] == {"the person (op-script)": 10.0}
    assert s["decision_attributable"]["usd"] == pytest.approx(25.0)


def test_a_cause_added_in_the_table_charges_parcels_without_a_code_change(tmp_path):
    # an injected fault on vehicle 1 while p-6 waited at the hub: a cause the shipped table lacks
    def fault(log):
        log.add(500, "world.disruption", id="hub-outage", uid="1", duration_s=600)
    d = run(tmp_path, fault)
    toml = tmp_path / "causes.toml"
    text = CAUSES_PATH.read_text().replace('order = [\n', 'order = [\n  "disruption",\n', 1)
    text = text.replace("[labels]\n", '[labels]\ndisruption = "an injected fault"\n', 1)
    text += ('\n[[event]]\ntype = "world.disruption"\nuid_fields = ["uid"]\nduration_fields = ["duration_s"]\n'
             'detail_field = "id"\ncause = "disruption"\n')
    toml.write_text(text)
    rd = read_run_dir(d)
    m = build(rd)
    _, outcomes = compute_value(m, rd.run)
    s = compute_shortfall(m, outcomes, rd.audit.records, load_table(toml))
    charged = {p["parcel"]: (p["cause"], p["detail"]) for p in s["parcels"]}
    assert charged["p-6"] == ("disruption", "hub-outage")
    assert s["check"]["difference_usd"] == pytest.approx(0.0, abs=0.01)
    assert s["by_cause"]["disruption"]["label"] == "an injected fault" and s["causes_in_order"][0] == "disruption"
    assert charged["p-4"][0] == "conditions", "refused before the fault began: as before"


def test_the_shipped_table_charges_the_injected_faults_from_their_own_records(tmp_path):
    # disruptions.md section 3.1: a hub outage at p-6's hub while it waited there, and a scenario's
    # link cut that names no cause, which charges nothing
    def outage(log):
        log.de(500, "disruption", detail="hub_outage (power, placed) starts", type="hub_outage", id="power",
               source="placed", phase="start", hub="hub-marina", duration_s=600)
        log.de(200, "disruption", detail="link_cut (tower, scenario) starts", type="link_cut", id="tower",
               source="scenario", phase="start", duration_s=3000)
    s = compute(run(tmp_path / "a", outage), write=False)["shortfall"]
    charged = {p["parcel"]: (p["cause"], p["detail"]) for p in s["parcels"]}
    assert charged["p-6"] == ("hub_outage", "power")
    assert charged["p-4"][0] == "conditions", "refused before the outage began: as before"
    assert all(c != "link_cut" for c, _ in charged.values()), "a cut with no cause charges nothing"
    assert s["check"]["difference_usd"] == pytest.approx(0.0, abs=0.01)

    # a link loss on the vehicle p-8 was aboard: its order failed within two minutes of its end
    def dropout(log):
        log.de(370, "disruption", uid="1", detail="link_loss (radio, placed) on DRONE 1", type="link_loss",
               id="radio", source="placed", phase="strike", duration_s=25.0)
    s = compute(run(tmp_path / "b", dropout), write=False)["shortfall"]
    charged = {p["parcel"]: (p["cause"], p["detail"]) for p in s["parcels"]}
    assert charged["p-8"] == ("link_loss", "radio")


def test_a_commitment_penalty_is_a_cause_of_its_own_and_the_whole_still_adds_up(tmp_path):
    connection = {"name": "connection", "cut_off": True, "late_usd_per_min": 0.0, "late_cap_usd": 0.0,
                  "miss_usd": 15.0, "miss_after_s": None}

    def missed(log):
        # p-10: a connection whose hold expired unanswered, and which failed: its price and its miss
        log.job(100, "p-10", price=6.0, commitment=connection)
        log.intent(101, 10, "deliver", parcel="p-10", held=["ENERGY_MARGIN_THIN"])
        log.expire(221, 10)
        log.failed(222, "p-10", "expired", 10)
    m = compute(run(tmp_path, missed), write=False)
    s = m["shortfall"]
    assert m["value"]["penalties_usd"] == pytest.approx(15.0)
    assert s["schedule_usd"] == pytest.approx(75.0 + 6.0 + 15.0), "the jobs due, and the penalty on top"
    pen = s["by_cause"]["penalty"]
    assert pen["usd"] == pytest.approx(15.0) and pen["by_detail"] == {"a commitment missed": 15.0}
    assert s["penalties_by_parcel_cause_usd"] == {"person": 15.0}
    assert s["decision_attributable"]["penalties_usd"] == pytest.approx(15.0)
    assert s["by_cause"]["person"]["usd"] == pytest.approx(8.0 + 7.0 + 6.0), "its price is the person's as before"
    assert s["check"]["difference_usd"] == pytest.approx(0.0, abs=0.01)
