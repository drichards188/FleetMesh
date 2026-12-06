"""The impact of each decision and reference scoring (METRICS.md section 5)."""

import pytest

from eval.measure import compute
from eval.measure.impact import score_reference, uid_names
from eval.measure.logs import read_run_dir
from eval.measure.model import build

from .logkit import Log, MARINA, sample, vehicle


def _log():
    log = Log()
    # p-1: held, approved, delivered on time; its drone then raises an alert
    log.job(0, "p-1", price=10.0)
    log.intent(10, 1, "deliver", parcel="p-1", uids=["7"], held=["SEP_MARGINAL"])
    log.approve(20, 1)
    log.issue(25, "traffic_conflict", uid="7")
    log.done(300, 1)
    log.delivered(300, "p-1", uid="7")
    # p-2: held, rejected, then failed
    log.job(0, "p-2", price=8.0)
    log.intent(10, 2, "deliver", parcel="p-2", uids=["8"], held=["SEP_MARGINAL"])
    log.reject(30, 2)
    log.failed(31, "p-2", "rejected", 2)
    # p-3: held for DZ_PEOPLE_NEAR, nobody answered, delivered later on time
    log.job(0, "p-3", price=6.0)
    log.intent(400, 3, "deliver", parcel="p-3", uids=["9"], held=["DZ_PEOPLE_NEAR"])
    log.expire(700, 3)
    log.intent(800, 4, "deliver", parcel="p-3", uids=["9"])
    log.done(900, 4)
    log.delivered(900, "p-3", uid="9")
    return log


def test_decision_table(tmp_path):
    d = _log().write(tmp_path / "r", decisions=[
        {"t_s": 20, "seen_s": 12, "item": "intent:1", "action": "approve", "reason": "clear", "status": 200, "handling_s": 0},
        {"t_s": 30, "seen_s": 12, "item": "intent:2", "action": "reject", "reason": "no", "status": 200, "handling_s": 0},
        {"t_s": 50, "seen_s": 50, "item": "alert:x", "kind": "traffic_conflict", "action": "ack", "status": 200}])
    im = compute(d, write=False)["impact"]
    rows = {r["item"]: r for r in im["items"]}
    assert rows["intent:1"]["job"]["state"] == "on_time" and rows["intent:1"]["bad"] is True
    assert rows["intent:1"]["after"] == ["7:alert:traffic_conflict"]
    assert rows["intent:1"]["arm_reason"] == "clear"
    assert rows["intent:2"]["job"]["state"] == "failed" and rows["intent:2"]["job"]["lost"] == pytest.approx(8.0)
    assert rows["intent:3"]["action"] == "expired" and rows["intent:3"]["bad"] is False
    t = {(g["codes"], g["action"]): g for g in im["table"]}
    assert t[("SEP_MARGINAL", "approve")]["value_earned_usd"] == pytest.approx(10.0)
    assert t[("SEP_MARGINAL", "reject")]["failed"] == 1
    assert t[("DZ_PEOPLE_NEAR", "expired")]["on_time"] == 1
    assert im["other_actions"] == [{"item": "alert:x", "kind": "traffic_conflict", "action": "ack", "t_s": 50, "status": 200}]


def test_reference_scoring(tmp_path):
    d = _log().write(tmp_path / "r", truth=[sample(0, [vehicle(9, *MARINA, callsign="DRONE 4")])])
    rd = read_run_dir(d)
    m = build(rd)
    ref = [
        {"id": "r-a", "when": {"at_s": 300, "window_s": 300}, "match": {"kind": "deliver", "reason": "DZ_PEOPLE_NEAR"}, "reference": "reject"},
        {"id": "r-b", "when": {"at_s": 0, "window_s": 100}, "match": {"kind": "deliver", "reason": "SEP_MARGINAL"}, "reference": "approve"},
        {"id": "r-c", "when": {"at_s": 0, "window_s": 3600}, "match": {"kind": "deliver", "reason": "DZ_UNCONFIRMED"}, "reference": "approve"},
        {"id": "r-d", "when": {"at_s": 300, "window_s": 300}, "match": {"kind": "deliver", "uid": "drone-4"}, "reference": "approve"},
        {"id": "r-e", "when": {"at_s": 0, "window_s": 100}, "match": {"kind": "deliver", "uid": "drone-4"}, "reference": "approve"},
        {"id": "r-f", "when": {"at_s": 0, "window_s": 3600}, "match": {"alert": "traffic_conflict"}, "reference": "person"},
    ]
    res = score_reference(m, ref, uid_names(rd.fleet, rd.truth))
    out = {r["id"]: r for r in res["items"]}
    assert out["r-a"]["unanswered"] == 1 and out["r-a"]["status"] == "produced"
    # one reference item scores once however many records it matched: an approval and a rejection
    # of the same planted decision are one mixed item, not one agreement and one disagreement
    assert (out["r-b"]["matches_agree"], out["r-b"]["matches_disagree"]) == (1, 1) and out["r-b"]["score"] == "mixed"
    assert out["r-b"]["agree"] == 0 and out["r-b"]["disagree"] == 0 and res["mixed"] == 1
    # where an alert went is the officer's doing: with no officer it is not applicable
    assert out["r-f"]["score"] == "not applicable" and res["not_applicable"] == 1
    assert out["r-c"]["status"] == "missed scenario step"
    assert out["r-d"]["matches"][0]["item"] == "intent:3"       # drone-4 is uid 9 by its callsign
    assert out["r-e"]["status"] == "missed scenario step"


def test_scenario_reference_is_read(tmp_path):
    ref = compute(_log().write(tmp_path / "r"), write=False)["reference"]
    # harbour-city's reference.toml: r-01 (DZ_PEOPLE_NEAR in 360 to 660 s) matches intent 3 at 400 s
    by = {r["id"]: r for r in ref["items"]}
    assert by["r-01"]["unanswered"] == 1
    assert by["r-02"]["status"] == "missed scenario step"
