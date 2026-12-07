"""The careful operator (eval/headless/arms.py `CarefulArm`, its table eval/headless/careful.toml):
the rule table on synthetic cards, the margins it reads, the serial person it is, its play for a
weather pattern, and the table's checks."""

from __future__ import annotations

import pytest

from eval.headless.arms import (CAREFUL_TABLE, CarefulArm, TableError, careful_rule, fact_margins, load_table,
                                make_arm, margins_positive, request_of, shown_of, view_body)

TABLE = load_table()


def card(n: int, codes: dict[str, dict | None], kind: str = "deliver", cell: str | None = None) -> dict:
    """A held order whose checks hold for `codes`, each with its fact (None: no fact)."""
    checks = []
    for code, fact in codes.items():
        ch = {"rule": "r-" + code.lower(), "uid": "7", "outcome": "hold", "codes": [code], "detail": code}
        if fact is not None:
            ch["facts"] = [{"code": code, **fact}]
        checks.append(ch)
    checks.append({"rule": "capability", "uid": "7", "outcome": "pass"})
    policy = {"tier": "human", "rule": "(hold)"}
    if cell:
        policy["matrix"] = {"class": "cargo_only", "band": "marginal", "cell": cell, "codes": list(codes)}
    return {"id": n, "kind": kind, "params": {"parcel": f"p-{n:04d}"}, "uids": ["7"], "state": "pending_approval",
            "checks": checks, "risk": {"class": "cargo_only"}, "policy": policy, "expires_t": 2_000_000_000_000,
            "why": ["policy (hold): x", "a second reason"], "rationale": "dispatcher: p to dz"}


GUST_OK = {"what": "gust", "value": 11.5, "unit": "m/s", "soft": 11.0, "hard": 14.0}      # margin 2.5 of 3
GUST_TIGHT = {"what": "gust", "value": 13.7, "unit": "m/s", "soft": 11.0, "hard": 14.0}   # margin 0.3 of 3
ENERGY_OK = {"what": "battery", "value": 55.0, "soft": 56.0, "hard": 51.0, "floor": True}  # margin 4 of 5
ENERGY_OVER = {"what": "battery", "value": 50.0, "soft": 56.0, "hard": 51.0, "floor": True}


def inbox(*cards, **extra):
    return {"pending": list(cards), "alerts": [], "incidents": [], "plays": [], "recommended_plays": [], **extra}


@pytest.mark.parametrize("codes, kind, rule, action", [
    ({"GEOFENCE_RESTRICTED": None}, "deliver", "restriction-on-route", "reject"),
    ({"DZ_PEOPLE_NEAR": {"what": "people", "value": 2.0}, "DZ_GUST_AT_ZONE": GUST_OK}, "deliver", "people-near-drop", "reject"),
    ({"NAV_RECOVERING": {"what": "trusted_for", "value": 0.0, "soft": 20.0, "floor": True}}, "pickup",
     "navigation-in-doubt", "reject"),
    ({"NAV_UNTRUSTED": None, "NAV_RECOVERING": None}, "return_to_hub", "bring-it-home", "approve"),
    ({"SEP_TRAFFIC_CONFLICT": {"what": "approach", "value": 500.0, "hard": 580.0, "floor": True}}, "deliver",
     "traffic-near-route", "leave"),
    ({"WX_GUST_LIMIT_MARGINAL": GUST_OK}, "pickup", "inside-the-soft-band", "approve"),
    ({"WX_GUST_LIMIT_MARGINAL": GUST_OK, "ENERGY_MARGIN_THIN": ENERGY_OK}, "deliver", "inside-the-soft-band", "approve"),
    ({"WX_GUST_LIMIT_MARGINAL": GUST_TIGHT}, "pickup", "default", "leave"),      # too near the hard limit
    ({"ENERGY_MARGIN_THIN": ENERGY_OVER}, "deliver", "default", "leave"),        # below the floor
    ({"PAYLOAD_NEAR_MAX": None}, "deliver", "default", "leave"),                 # no fact: no margin to read
    # 2026-12-07: a return or hold automation asks for is sent whatever else holds it (the restriction
    # rule is for trips; a return held for one on its way home, or a hold for a jumped fix, used to expire)
    ({"GEOFENCE_RESTRICTED": None, "SEP_TRAFFIC_NONCOOP": None}, "return_to_hub", "bring-it-home", "approve"),
    ({"NAV_UNTRUSTED": None, "NAV_JUMP": None}, "hold", "bring-it-home", "approve"),
])
def test_the_table_decides_by_kind_codes_and_margins(codes, kind, rule, action):
    r = careful_rule(card(1, codes, kind), TABLE)
    assert (r["rule"], r["action"]) == (rule, action)
    assert r["reason"]


def test_margins_on_both_sides_of_a_limit():
    m = fact_margins(card(1, {"WX_GUST_LIMIT_MARGINAL": GUST_TIGHT, "ENERGY_MARGIN_THIN": ENERGY_OK}))
    assert m["WX_GUST_LIMIT_MARGINAL"][0]["margin"] == pytest.approx(0.3)
    assert m["WX_GUST_LIMIT_MARGINAL"][0]["frac"] == pytest.approx(0.1)
    assert m["ENERGY_MARGIN_THIN"][0]["margin"] == pytest.approx(4.0)   # a floor: value above hard
    assert m["ENERGY_MARGIN_THIN"][0]["frac"] == pytest.approx(0.8)
    ok, read = margins_positive(card(1, {"WX_GUST_LIMIT_MARGINAL": GUST_TIGHT}), 0.0)
    assert ok and len(read) == 1                                     # any margin above zero
    assert not margins_positive(card(1, {"WX_GUST_LIMIT_MARGINAL": GUST_TIGHT}), 0.2)[0]


def test_a_serial_person_who_records_the_rule_and_types_the_reason():
    arm = CarefulArm(TABLE, handling_s=20)
    a = card(1, {"GEOFENCE_RESTRICTED": None})
    b = card(2, {"WX_GUST_LIMIT_MARGINAL": GUST_OK}, kind="pickup", cell="stop")
    c = card(3, {"PAYLOAD_NEAR_MAX": None})
    assert arm.step(inbox(a, b, c), 0.0) == []
    assert [o["item"] for o in arm.take_opened()] == ["intent:1"]
    out = arm.step(inbox(a, b, c), 20.0)
    assert [(x.action, x.item, x.extra["rule"], x.handling_s) for x in out] == [
        ("reject", "intent:1", "restriction-on-route", 20.0)]
    assert out[0].body == {"note": out[0].reason}
    out = arm.step(inbox(b, c), 40.0)
    # a policy stop is sent only with its reason typed (rules 12)
    assert [(x.action, x.extra["rule"], x.body) for x in out] == [("approve", "inside-the-soft-band", {"note": out[0].reason})]
    out = arm.step(inbox(c), 60.0)
    assert [(x.action, x.extra["rule"], x.body) for x in out] == [("leave", "default", None)]
    assert arm.wake_at() is None
    s = arm.summary()["script"]
    assert s["decided"] == 3 and s["by_rule"] == {"restriction-on-route": 1, "inside-the-soft-band": 1, "default": 1}
    assert arm.describe()["table"]["name"] == "careful-1"


def test_it_reads_the_card_as_it_stands_when_the_decision_lands():
    arm = CarefulArm(TABLE, handling_s=10)
    arm.step(inbox(card(1, {"WX_GUST_LIMIT_MARGINAL": GUST_OK}, "pickup")), 0.0)
    out = arm.step(inbox(card(1, {"WX_GUST_LIMIT_MARGINAL": GUST_TIGHT}, "pickup")), 10.0)
    assert out[0].action == "leave" and out[0].extra["rule"] == "default"


def test_an_order_that_left_first_is_dropped():
    arm = CarefulArm(TABLE, handling_s=10)
    arm.step(inbox(card(1, {"GEOFENCE_RESTRICTED": None})), 0.0)
    out = arm.step(inbox(), 5.0)
    assert out[0].dropped and out[0].handling_s == 5.0


def weather_incident(items, hub="hub-crissy", codes=("WX_GUST_LIMIT_MARGINAL",), family="weather"):
    return {"id": f"{family}@{hub}", "family": family, "hub": hub, "items": items, "codes": list(codes)}


def test_a_play_for_a_weather_pattern_after_its_items():
    arm = CarefulArm(TABLE, handling_s=10)
    cards = [card(n, {"WX_GUST_LIMIT_MARGINAL": GUST_TIGHT}, "pickup") for n in (1, 2, 3, 4)]
    inc = [weather_incident([f"intent:{n}" for n in (1, 2, 3, 4)])]
    t = 0.0
    acts = []
    for _ in range(6):
        acts += arm.step(inbox(*[c for c in cards if f"intent:{c['id']}" not in {a.item for a in acts}],
                               incidents=inc), t)
        t += 10.0
    kinds = [(a.action, a.item) for a in acts]
    # three items of the incident decided, then the play, then the fourth item
    assert kinds[:4] == [("leave", "intent:1"), ("leave", "intent:2"), ("leave", "intent:3"),
                         ("adopt_play", "incident:weather@hub-crissy")]
    play = acts[3]
    # the gust a tenth of its soft band from the hard limit: a ground stop, lifted once the gust
    # is back inside its soft limit (rules 27: the pattern's own codes)
    assert play.body == {"kind": "ground_stop", "hub": "hub-crissy", "lift": "codes", "codes": ["WX_GUST_LIMIT_MARGINAL"],
                         "recall": False}
    assert play.extra["rule"] == "play:weather" and play.handling_s == 10.0
    assert ("leave", "intent:4") in kinds[4:]
    assert sum(1 for a in acts if a.action == "adopt_play") == 1


VIS_OK = {"what": "visibility", "value": 6500.0, "unit": "m", "soft": 8047.0, "hard": 4828.0, "floor": True}
VIS_TIGHT = {"what": "visibility", "value": 5000.0, "unit": "m", "soft": 8047.0, "hard": 4828.0, "floor": True}


def test_a_marginal_pattern_well_inside_its_limits_gets_a_limits_play_and_one_at_them_a_ground_stop():
    """The play table (plays.toml): limits for the visibility pattern's own code, the tightest limits
    the table gives it; at the hard limit a ground stop that lasts its time (no wind to lift it), and
    a pattern of several causes is the weather's too."""
    def adopted(fact, family="weather"):
        arm = CarefulArm(TABLE, handling_s=0, clock="paused")
        arm.play_codes = ["WX_GUST_LIMIT_MARGINAL", "WX_VISIBILITY_MARGINAL"]
        cards = [card(n, {"WX_VISIBILITY_MARGINAL": fact}, "pickup") for n in (1, 2, 3)]
        inc = [weather_incident(["intent:1", "intent:2", "intent:3"], codes=["WX_VISIBILITY_MARGINAL"], family=family)]
        acts = []
        for t in (0.0, 1.0, 2.0, 3.0):
            acts += arm.step(inbox(*[c for c in cards if f"intent:{c['id']}" not in {a.item for a in acts}],
                                   incidents=inc), t)
        return [a for a in acts if a.action == "adopt_play"]
    play = adopted(VIS_OK)
    assert play and play[0].body == {"kind": "limits", "hub": "hub-crissy", "codes": ["WX_VISIBILITY_MARGINAL"],
                                     "limits": {"max_trip_m": 4000.0, "min_battery_pct": 40.0}}
    play = adopted(VIS_TIGHT)
    assert play and play[0].body == {"kind": "ground_stop", "hub": "hub-crissy", "recall": False, "lift": "codes",
                                     "codes": ["WX_VISIBILITY_MARGINAL"]}
    assert adopted(VIS_OK, family="traffic and weather")[0].body["kind"] == "limits"


def test_the_officers_recommended_play_is_preferred_and_a_play_in_force_is_left():
    arm = CarefulArm(TABLE, handling_s=0, clock="paused")
    cards = [card(n, {"WX_GUST_LIMIT_MARGINAL": GUST_TIGHT}, "pickup") for n in (1, 2, 3)]
    inc = [weather_incident(["intent:1", "intent:2", "intent:3"])]
    rec = [{"incident": "weather@hub-crissy", "hub": "hub-crissy", "kind": "limits",
            "limits": {"max_trip_m": 2000, "max_mass_kg": None, "min_battery_pct": 60}}]
    out = arm.step(inbox(*cards, incidents=inc, recommended_plays=rec), 0.0)
    play = [a for a in out if a.action == "adopt_play"]
    # a limits play names the codes it answers: the pattern's that a play may answer
    assert play and play[0].body == {"kind": "limits", "hub": "hub-crissy", "codes": ["WX_GUST_LIMIT_MARGINAL"],
                                     "limits": {"max_trip_m": 2000, "min_battery_pct": 60}}
    arm2 = CarefulArm(TABLE, handling_s=0, clock="paused")
    out = arm2.step(inbox(*cards, incidents=inc, plays=[{"id": 1, "hub": "hub-crissy", "kind": "ground_stop"}]), 0.0)
    assert not [a for a in out if a.action == "adopt_play"]


def test_the_officers_stance_is_read_past_its_not_read_caveat():
    """2026-12-06: "Not read:" opens an escalation the officer did not judge (agents/watch/prompt.md);
    it was read as "not ...", so careful-follows rejected every order the fake officer passed on."""
    from eval.headless.arms import officer_says

    def says(rec):
        return officer_says({"triage": {"recommendation": rec}})
    assert says("Not read: decide this held order yourself (fake officer)") is None
    assert says("Not read: Don't send, the gust is rising") == "reject"
    assert says("Not read: Send, it is well inside") == "approve"
    assert says("Don't send: weather pattern at its limits") == "reject"
    assert says("Send under the limits play I recommend: weather pattern well inside its hard limits") == "approve"
    assert says(None) is None


def test_the_table_is_checked(tmp_path):
    bad = tmp_path / "t.toml"
    bad.write_text('[[rule]]\nname = "x"\naction = "maybe"\nreason = "r"\n')
    with pytest.raises(TableError, match="action"):
        load_table(bad)
    bad.write_text('[[rule]]\nname = "x"\naction = "reject"\nreason = "r"\nwhen = 1\n')
    with pytest.raises(TableError, match="unknown"):
        load_table(bad)
    bad.write_text('[[rule]]\nname = "x"\naction = "reject"\n')
    with pytest.raises(TableError, match="reason"):
        load_table(bad)
    good = tmp_path / "g.toml"
    good.write_text('name = "mine"\n[[rule]]\nname = "all"\naction = "approve"\nreason = "yes"\n')
    arm = make_arm("careful", handling_s=5, table=good)
    assert arm.table["name"] == "mine" and arm.table["sha256"]
    assert load_table()["path"] == str(CAREFUL_TABLE)


def test_the_table_reads_no_reference_answers():
    """The careful operator's policy is its own: nothing in it names a scenario's reference."""
    text = CAREFUL_TABLE.read_text()
    body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert "reference" not in body and "scenarios" not in body


def test_what_the_console_would_post():
    c = card(9, {"GEOFENCE_RESTRICTED": None})
    s = shown_of(c)
    assert s == {"checks": ["r-geofence_restricted:7", "capability:7"], "warnings": ["a second reason"], "rationale": True}
    assert view_body(c, "open", 1000.0, 5.0) == {"intent_id": 9, "event": "open", "shown": s, "client_t": 1_005_000}
    d = view_body(c, "decide", 1000.0, 15.0, open_s=10.0, action="reject")
    assert d["open_ms"] == 10_000 and d["action"] == "reject"
    assert view_body({"id": "x"}, "open", 0.0, 0.0) is None


def down_alert(cause: str = "motor") -> dict:
    """A vehicle_down alert as the bridge offers it under decision rules 25."""
    def play(cid, body):
        return {"id": cid, "label": cid, "why": "", "method": "POST", "path": "/api/plays", "body": body}
    return {"id": "down:1", "kind": "vehicle_down", "severity": "high", "uid": 1, "cause": cause, "controls": [
        play("closure", {"kind": "closure", "hub": "hub-crissy", "area": {"lat": 37.8, "lon": -122.4, "radius_m": 300}}),
        play("stand_down_batch", {"kind": "stand_down", "hub": "hub-crissy", "scope": {"batch": "A-0526"}, "recall": True}),
        play("ground_stop", {"kind": "ground_stop", "hub": "hub-crissy"}),
        {"id": "ack", "label": "Seen", "why": "", "method": "POST", "path": "/api/alerts/down:1/ack", "body": {}}]}


def run_arm(arm, box, until=200.0):
    out, t = [], 0.0
    while t <= until:
        out += arm.step(box, t)
        w = arm.wake_at()
        t = w if w is not None and w > t else t + 5.0
    return out


def test_alerts_cost_the_person_time_and_the_tables_tell_careful_from_careless():
    # decision rules 25: careful reads the alert (its alert time), then takes the stand-down its
    # rule names (its control time); 2026-12-07: a closure only for a down that struck something
    # (a fault leaves no hazard in the air); careless acknowledges and does nothing else
    careful = make_arm("careful", handling_s=10.0)
    careful.hk.update({"alert": 20.0, "control": 15.0})
    acts = run_arm(careful, inbox(alerts=[down_alert()]))
    taken = [(a.action, (a.body or {}).get("kind"), round(a.extra.get("due_s", 0.0))) for a in acts if not a.dropped]
    assert ("ack", None, 20) in taken
    assert [x for x in taken if x[0] == "control"] == [("control", "stand_down", 35)]
    careful = make_arm("careful", handling_s=10.0)
    careful.hk.update({"alert": 20.0, "control": 15.0})
    acts = run_arm(careful, inbox(alerts=[down_alert("impact")]))
    assert [(a.action, (a.body or {}).get("kind")) for a in acts if a.action == "control"] == [("control", "closure")]
    careless = make_arm("careless", handling_s=10.0)
    acts = run_arm(careless, inbox(alerts=[down_alert()]))
    assert [a.action for a in acts] == ["ack"], "no protective action"
    # careful-follows takes what the officer recommended for the alert, and nothing else
    follows = make_arm("careful-follows", handling_s=10.0)
    rec = {"incident": "alert:down:1", "hub": "hub-crissy", "kind": "closure", "why": "x", "by": "officer", "t": 1.0}
    acts = run_arm(follows, inbox(alerts=[down_alert()], recommended_plays=[rec]))
    assert [(a.action, (a.body or {}).get("kind")) for a in acts if a.action == "control"] == [("control", "closure")]


def test_a_notice_costs_its_reading_and_an_escalated_one_is_read_as_a_decision():
    """2026-12-06: every card on the person's screen costs time. A notice (no decision asked) is read
    once for `info` seconds; one the officer escalated is read as an alert whatever its kind."""
    careful = make_arm("careful", handling_s=10.0)
    careful.hk.update({"alert": 20.0, "info": 4.0})
    notice = {"id": "traffic:9", "kind": "traffic_picture_degraded", "severity": "info", "controls": []}
    esc = {"id": "op:3", "kind": "not_moving", "severity": "warn", "controls": [],
           "triage": {"stage": "escalated", "recommendation": "Look at it: stalled 4 min"}}
    acts = run_arm(careful, inbox(card(5, {"PAYLOAD_NEAR_MAX": None}), alerts=[notice, esc]))
    order = [(a.item, a.action, round(a.extra.get("due_s", 0.0))) for a in acts if not a.dropped]
    # the escalated one first (20 s), then the notice (4 s), then the held order (10 s)
    assert order == [("alert:op:3", "leave", 20), ("alert:traffic:9", "leave", 24), ("intent:5", "leave", 34)]
    assert careful.describe()["handling_by_kind"]["info"] == 4.0
    # read once: the same notice again costs nothing more
    assert run_arm(careful, inbox(alerts=[notice]), until=400.0) == []


def test_the_follower_decides_by_its_own_rules_where_the_officer_takes_no_stance():
    """2026-12-06: careful-follows with no stance from the officer is the careful person (in
    f-failed-delivery it left a last try the officer passed on unread to expire, failing the parcel)."""
    follows = make_arm("careful-follows", handling_s=10.0)
    unread = card(5, {"WX_GUST_LIMIT_MARGINAL": GUST_OK})
    unread["triage"] = {"stage": "escalated", "recommendation": "Not read: its last try: yours to weigh (fake officer)"}
    said = card(6, {"WX_GUST_LIMIT_MARGINAL": GUST_OK})
    said["triage"] = {"stage": "escalated", "recommendation": "Don't send: the gusts are rising"}
    acts = {a.item: (a.action, a.extra.get("rule")) for a in run_arm(follows, inbox(unread, said))}
    assert acts["intent:5"] == ("approve", "inside-the-soft-band"), "its own rule, as careful"
    assert acts["intent:6"] == ("reject", "follow-the-officer")
    # an alert the officer recommended nothing for gets the careful person's own controls
    acts = run_arm(follows, inbox(alerts=[down_alert()]))
    assert [(a.action, (a.body or {}).get("kind")) for a in acts if a.action == "control"] == [("control", "stand_down")]


def test_the_careful_person_waits_a_weather_stop_out_until_it_outlasts_a_courier():
    """2026-12-07: weather past a hard limit at a hub: the ground stop at once, the couriers only once
    the weather has stood as long as the card says a courier takes (a rent-or-buy rule); a parcel at
    risk goes by courier only when its lateness is a harm; a suspect fix is held."""
    careful = make_arm("careful", handling_s=10.0)
    careful.hk.update({"alert": 20.0, "control": 15.0})
    careful.epoch = 1000.0

    def play(cid, body, why=""):
        return {"id": cid, "label": cid, "why": why, "method": "POST", "path": "/api/plays", "body": body}
    wx = {"id": "weather:hub-crissy", "kind": "hub_weather", "severity": "high", "since_t": 1000.0, "controls": [
        play("ground_stop", {"kind": "ground_stop", "hub": "hub-crissy", "recall": True, "lift": "conditions"}),
        play("divert_courier", {"kind": "divert", "hub": "hub-crissy", "to": "courier"},
             "each goes by bike from the hub, about 30 min for a 2 km trip (a courier's collection and ride)"),
        {"id": "ack", "label": "Seen", "why": "", "method": "POST", "path": "/api/alerts/weather/ack", "body": {}}]}
    acts = run_arm(careful, inbox(alerts=[wx]), until=600.0)
    assert [(a.action, (a.body or {}).get("kind")) for a in acts if not a.dropped] == [("control", "ground_stop")]
    assert careful.wake_at() == pytest.approx(1800.0), "looked at again once it has stood 30 min"
    # still past its limits then (the stop in force: its control no longer offered): the couriers
    later = {**wx, "controls": wx["controls"][1:]}
    acts = run_arm(careful, inbox(alerts=[later]), until=1900.0)
    assert [(a.action, (a.body or {}).get("kind")) for a in acts if not a.dropped] == [("control", "divert"), ("ack", None)]
    # a parcel at risk: a courier only when its lateness is a harm
    def at_risk(sev):
        return {"id": f"at_risk:p-{sev}", "kind": "parcel_at_risk", "severity": sev, "controls": [
            {"id": "courier", "label": "x", "why": "", "method": "POST", "path": f"/api/alerts/at_risk:p-{sev}/courier", "body": {}},
            {"id": "ack", "label": "Seen", "why": "", "method": "POST", "path": f"/api/alerts/at_risk:p-{sev}/ack", "body": {}}]}
    acts = run_arm(make_arm("careful", handling_s=10.0), inbox(alerts=[at_risk("high"), at_risk("medium")]))
    assert [(a.item, a.action) for a in acts if not a.dropped] == [
        ("alert:at_risk:p-high", "control"), ("alert:at_risk:p-high", "ack"), ("alert:at_risk:p-medium", "ack")]
    spoof = {"id": "spoof:4", "kind": "spoof_suspected", "severity": "high", "controls": [
        {"id": "hold", "label": "x", "why": "", "method": "POST", "path": "/api/alerts/spoof:4/hold", "body": {}},
        {"id": "ack", "label": "Seen", "why": "", "method": "POST", "path": "/api/alerts/spoof:4/ack", "body": {}}]}
    acts = run_arm(make_arm("careful", handling_s=10.0), inbox(alerts=[spoof]))
    assert [(a.action, a.extra.get("path")) for a in acts if a.action == "control"] == [("control", "/api/alerts/spoof:4/hold")]



def test_a_play_that_ran_out_is_adopted_again_while_its_cause_stands_and_let_go_with_why_once_cleared():
    """2026-12-07: a limits play or ground stop that ran out was only marked seen, no answer on a
    card that offered `adopt_again` (marine-layer: two a run). Now adopted again while its hub still
    shows a pattern of its codes, else acknowledged with the reason typed; the fake officer advises
    the same (patterns.py `play_cause_stands`)."""
    from eval.headless.officer import fake_alert_advice

    def expired(kind):
        return {"id": "play_expired:1", "kind": "play_expired", "severity": "medium",
                "play": {"id": 1, "kind": kind, "hub": "hub-marina", "codes": ["WX_VISIBILITY_MARGINAL"]},
                "controls": [{"id": "adopt_again", "label": "Adopt it again", "path": "/api/alerts/play_expired:1/adopt_again", "body": {}},
                             {"id": "ack", "label": "Seen", "path": "/api/alerts/play_expired:1/ack", "body": {}}]}
    fog = {"id": "i-1", "hub": "hub-marina", "family": "weather", "codes": ["WX_VISIBILITY_MARGINAL"], "items": []}
    for kind in ("limits", "ground_stop"):
        acts = run_arm(make_arm("careful", handling_s=10.0), inbox(alerts=[expired(kind)], incidents=[fog]))
        assert [a.extra.get("path") for a in acts if a.action == "control"] == ["/api/alerts/play_expired:1/adopt_again"]
        acts = run_arm(make_arm("careful", handling_s=10.0), inbox(alerts=[expired(kind)]))
        ack = [a for a in acts if a.action == "ack"]
        assert ack and ack[0].reason and request_of(ack[0])[2] == {"note": ack[0].reason}, "let go, its reason typed"
        assert "[adopt_again]" in fake_alert_advice(expired(kind), view={"incidents": [fog]})[1]
        assert "[adopt_again]" not in fake_alert_advice(expired(kind), view={"incidents": []})[1]
    # a stand-down stays until its vehicles are inspected: adopted again whatever the Inbox shows
    acts = run_arm(make_arm("careful", handling_s=10.0), inbox(alerts=[expired("stand_down")]))
    assert [a.action for a in acts if a.action == "control"] == ["control"]
