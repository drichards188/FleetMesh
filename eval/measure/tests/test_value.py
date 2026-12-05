"""Value delivered (METRICS.md section 2) on synthetic logs."""

import pytest

from eval.measure import compute
from eval.measure.stats import decay_factor

from .logkit import Log

STANDARD = [[0, 1.0], [10800, 0.4]]
URGENT = [[0, 1.0], [900, 0.5], [1800, 0.0]]


def test_decay_factor():
    assert decay_factor(STANDARD, -100) == 1.0
    assert decay_factor(STANDARD, 0) == 1.0
    assert decay_factor(STANDARD, 3600) == pytest.approx(0.8)
    assert decay_factor(STANDARD, 10800) == pytest.approx(0.4)
    assert decay_factor(STANDARD, 99999) == pytest.approx(0.4)
    assert decay_factor(URGENT, 450) == pytest.approx(0.75)
    assert decay_factor(URGENT, 900) == pytest.approx(0.5)
    assert decay_factor(URGENT, 2700) == 0.0


def _delivered(log, pid, t_ready, t_deliver, iid, **job):
    log.job(t_ready, pid, **job)
    log.intent(t_ready + 1, iid, "pickup", parcel=pid)
    log.done(t_ready + 2, iid)
    log.loaded(t_ready + 2, pid)
    log.intent(t_ready + 3, iid + 1, "deliver", parcel=pid)
    log.done(t_deliver, iid + 1)
    log.delivered(t_deliver, pid)


def test_on_time_late_failed_carried(tmp_path):
    log = Log()
    log.run_event()
    _delivered(log, "p-1", 10, 500, 1, price=10.0, due_in_s=1800)                       # on time
    _delivered(log, "p-2", 10, 1810 + 3600, 3, price=10.0, due_in_s=1800)               # 1 h late: 0.8
    _delivered(log, "p-3", 10, 1810 + 900, 5, price=8.0, due_in_s=1800, cls="urgent")   # 15 min late: 0.5
    log.job(20, "p-4", price=6.0)
    log.intent(21, 7, "deliver", parcel="p-4", failed=["ENERGY_INSUFFICIENT"])
    log.failed(22, "p-4", "rejected", 7, ["ENERGY_INSUFFICIENT"])
    log.job(6000, "p-5", price=5.0, due_in_s=1800)    # open, due after the end: carried
    log.job(100, "p-6", price=7.0, due_in_s=600)      # open, past due: offered, earns nothing
    d = log.write(tmp_path / "r", run={"end_s": 7200.0, "duration_s": 7200.0})
    v = compute(d, write=False)["value"]
    assert v["available"]
    assert v["jobs"] == 6 and v["jobs_offered"] == 5 and v["jobs_carried"] == 1
    assert v["jobs_by_state"] == {"on_time": 1, "late": 2, "failed": 1, "open_past_due": 1, "carried": 1}
    assert v["value_offered_usd"] == pytest.approx(10 + 10 + 8 + 6 + 7)
    assert v["value_earned_usd"] == pytest.approx(10 + 8 + 4)
    assert v["value_carried_usd"] == pytest.approx(5.0)
    assert v["capture_ratio"] == pytest.approx(22 / 41, abs=1e-4)
    assert v["operator_hours"] == pytest.approx(2.0)
    assert v["value_per_operator_hour_usd"] == pytest.approx(11.0)
    assert v["on_time_fraction"] == pytest.approx(1 / 3, abs=1e-4)
    lost = v["value_lost_by_cause_usd"]
    assert lost["refused_checks"] == pytest.approx(6.0)
    assert lost["open_at_end"] == pytest.approx(7.0)
    assert sum(lost.values()) == pytest.approx(v["value_lost_usd"], abs=0.02)


def test_operators_scale_operator_hours(tmp_path):
    log = Log()
    _delivered(log, "p-1", 10, 500, 1, price=12.0)
    d = log.write(tmp_path / "r", run={"end_s": 1800.0, "operators": 2})
    v = compute(d, write=False)["value"]
    assert v["operator_hours"] == pytest.approx(1.0)
    assert v["value_per_operator_hour_usd"] == pytest.approx(12.0)


def test_nobody_on_duty(tmp_path):
    log = Log()
    _delivered(log, "p-1", 10, 500, 1, price=12.0)
    d = log.write(tmp_path / "r", run={"end_s": 1800.0, "operators": 0})
    m = compute(d, write=False)
    assert m["value"]["value_per_operator_hour_usd"] is None
    assert m["value"]["value_per_hour_usd"] == pytest.approx(24.0)
    assert m["oversight"]["load"]["items_per_operator_hour"] is None
    assert "no operator" in m["header"]["operators_note"]


def test_late_value_shared_over_waits(tmp_path):
    # ready at 0, 300 s waiting for a free vehicle, a hold 600 s pending, 300 s sequencing wait,
    # then delivered late: the lost value is shared over the three waits by their seconds
    log = Log()
    log.job(0, "p-1", price=10.0, due_in_s=1200)
    log.intent(300, 1, "pickup", parcel="p-1")
    log.done(300, 1)
    log.loaded(300, "p-1")
    log.intent(300, 2, "deliver", parcel="p-1", held=["GEOFENCE_RESTRICTED"])
    log.expire(900, 2)
    log.wait(900, "p-1", ["SEP_ROUTE_CONFLICT"])
    log.intent(1200, 3, "deliver", parcel="p-1")
    log.done(1200 + 3600, 3)
    log.delivered(1200 + 3600, "p-1")
    d = log.write(tmp_path / "r", run={"end_s": 7200.0})
    m = compute(d, write=False)
    v = m["value"]
    lost = 10.0 * (1 - 0.8)
    by = v["value_lost_by_cause_usd"]
    assert by["vehicle"] == pytest.approx(lost * 300 / 1200, abs=0.01)
    assert by["person"] == pytest.approx(lost * 600 / 1200, abs=0.01)
    assert by["automation"] == pytest.approx(lost * 300 / 1200, abs=0.01)
    assert v["delay_s_by_cause"]["service"] == pytest.approx(3600.0)
    assert m["parcels"]["p-1"]["reached_person"] is True


@pytest.mark.parametrize("ended,decide,cause", [
    ("expired", "expire", "person"),
    ("rejected", "reject", "rejected_operator"),
])
def test_failure_cause_from_the_last_try(tmp_path, ended, decide, cause):
    log = Log()
    log.job(0, "p-1", price=9.0)
    log.intent(10, 1, "deliver", parcel="p-1", held=["ENERGY_MARGIN_THIN"])
    getattr(log, decide)(100, 1)
    log.failed(101, "p-1", ended, 1, ["ENERGY_MARGIN_THIN"])
    d = log.write(tmp_path / "r")
    v = compute(d, write=False)["value"]
    assert v["value_lost_by_cause_usd"][cause] == pytest.approx(9.0)
    assert v["failed_after_reaching_a_person"] == {"jobs": 1, "value_usd": 9.0}
    assert v["failure_codes"] == {"ENERGY_MARGIN_THIN": 1}


def test_medical_emergency_late_and_failed_counted(tmp_path):
    log = Log()
    _delivered(log, "p-1", 0, 1800 + 60, 1, price=20.0, cls="medical_emergency", late_is_harm=True, priority=3)
    log.job(0, "p-2", price=20.0, cls="medical_emergency", late_is_harm=True, priority=3)
    log.failed(50, "p-2", "kept", None, ["DROP_NOT_CLEAR"])
    d = log.write(tmp_path / "r")
    m = compute(d, write=False)
    assert m["value"]["medical_emergency_late"] == 1
    assert m["value"]["medical_emergency_failed"] == 1
    assert m["harm"]["harms"]["tier_1"]["medical_emergency_failed"]["count"] == 1
    assert m["harm"]["harms"]["tier_3"]["medical_emergency_late"]["count"] == 1


def test_value_at_stake_per_decision(tmp_path):
    log = Log()
    log.job(0, "p-1", price=6.0)
    log.job(0, "p-2", price=20.0)
    log.intent(10, 1, "deliver", parcel="p-1", held=["SEP_MARGINAL"])
    log.intent(10, 2, "deliver", parcel="p-2", held=["SEP_MARGINAL"])
    log.approve(20, 1)
    log.expire(310, 2)
    d = log.write(tmp_path / "r")
    v = compute(d, write=False)["value"]
    s = v["value_at_stake_per_decision"]
    assert s["items_with_a_job"] == 2 and s["total_usd"] == pytest.approx(26.0)
    assert v["value_at_stake_decided_usd"] == pytest.approx(6.0)


def test_no_job_events_is_null_with_a_reason(tmp_path):
    log = Log()
    log.de(10, "parcel", parcel="p-1", detail="parcel p-1 ready at hub-marina: to dz-city-02 (1.0 kg, priority 1)", state="ready")
    d = log.write(tmp_path / "r")
    m = compute(d, write=False)
    assert m["value"]["available"] is False
    assert "job" in m["value"]["reason"]
    assert m["harm"]["precursors"]["parcels_failed"] == 0
