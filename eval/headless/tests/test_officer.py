"""The watch officer in a headless run (eval/headless/officer.py) and how it shares the simulated
clock with the operator (eval/headless/run.py `Stepper`): on synthetic inboxes with a stand-in
for the episode, the CLI's accounting with a stand-in backend (short real sleeps, no model), the
MCP relay with the MCP SDK's own client on 127.0.0.1, and the fake officer over a real short
episode on the headless binary. No test calls a model or leaves the machine."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from eval.headless.arms import ScriptArm
from eval.headless.officer import (FAKE_RECOMMEND_HELD, HeadlessOfficer, Intervals, OfficerConfig, fake_alert_advice,
                                   fake_verdict, label, own_time, parse_label, waiting_items)
from eval.headless.latency import Latency
from eval.headless.run import PY, RunConfig, Stepper, resolve_binary, run_episode
from watch.backend import Turn
from watch.wake import Wake

EPOCH = 1_781_456_400.0
POLICY = {"officer": {"agent": "agent-watch", "absent_after_s": 20,
                      "deadline_s": {"held": 60, "alert": 90, "before_expiry_s": 15},
                      "handle": {"alerts": ["lost_link", "drop_not_clear"], "turn_down": {"kinds": [], "codes": []}}}}


def held_card(n: int, stage: str | None = None) -> dict:
    c = {"id": n, "kind": "deliver", "params": {"parcel": f"p-{n:04d}"}, "uids": ["7"], "state": "pending_approval",
         "checks": [{"rule": "energy", "uid": "7", "outcome": "hold", "codes": ["ENERGY_MARGIN_THIN"]}],
         "policy": {"tier": "human"}, "expires_t": (EPOCH + 1000) * 1000, "why": ["policy (hold)"], "rationale": "x"}
    if stage:
        c["triage"] = {"stage": stage, "item": f"intent:{n}"}
    return c


class FakeEpisode:
    """A stand-in for `Sim`: a held order and an alert appear at t=10 and go to the officer; an
    escalation puts the order in the person's Inbox. Every request is logged with the clock."""

    tools = ["get_changes", "get_policy", "get_inbox", "get_intents", "triage_item"]

    def __init__(self, at: float = 10.0):
        self.t = 0.0
        self.at = at
        self.events: list[tuple] = []
        self.escalated: set[str] = set()
        self.settled: set[str] = set()
        self.approved: list[tuple[float, int]] = []
        self.cursor = 0

    def step(self, t: float) -> float:
        assert t >= self.t - 1e-9, f"the clock went back: {self.t} -> {t}"
        self.t = t
        return t

    def rpc(self, req: dict) -> dict:
        assert req["op"] == "truth"
        return {"ok": True, "t": self.t, "ours": []}

    def api(self, method: str, path: str, body=None, operator=None):
        self.events.append(("api", self.t, method, path))
        if path == "/api/inbox":
            pend = [held_card(5, "escalated")] if "intent:5" in self.escalated and not self.approved else []
            return 200, {"pending": pend, "alerts": [], "incidents": [], "plays": [], "recommended_plays": []}
        if path == "/api/operator/view":
            return 200, {"ok": True}
        if path.endswith("/approve"):
            self.approved.append((self.t, int(path.split("/")[3])))
            return 200, {"dispatched": True, "intent": {"state": "approved"}}
        return 404, {"detail": path}

    def mcp_http(self, agent, client, tool, args):
        self.events.append(("mcp", self.t, tool, json.dumps(args, sort_keys=True)))
        assert agent == "agent-watch"
        if tool == "get_policy":
            return {"ok": True, "is_error": False, "structured": {"policy": POLICY}}
        if tool == "get_changes":
            changes = []
            if self.t + 1e-9 >= self.at and self.cursor == 0:
                self.cursor = 1
                changes = [{"kind": "triage.item", "item": "intent:5", "class": "held", "item_kind": "deliver",
                            "deadline_t": EPOCH + self.at + 60, "t": EPOCH + self.at},
                           {"kind": "triage.item", "item": "alert:a1", "class": "alert", "item_kind": "lost_link",
                            "deadline_t": EPOCH + self.at + 90, "t": EPOCH + self.at}]
            return {"ok": True, "is_error": False, "structured": {"cursor": f"c:{self.cursor}", "run": "r", "changes": changes}}
        if tool == "get_intents":
            return {"ok": True, "is_error": False, "structured": {"intents": []}}
        if tool == "get_inbox":
            pend, alerts = [], []
            if self.t + 1e-9 >= self.at:
                if "intent:5" not in self.escalated:
                    pend.append(held_card(5, "with_officer"))
                if "alert:a1" not in self.settled:
                    alerts.append({"id": "a1", "kind": "lost_link", "triage": {"stage": "with_officer", "item": "alert:a1"}})
            return {"ok": True, "is_error": False, "structured": {"pending": pend, "alerts": alerts}}
        if tool == "triage_item":
            (self.escalated if args["verdict"] == "escalated" else self.settled).add(args["item"])
            return {"ok": True, "is_error": False, "structured": {"item": args["item"], "verdict": args["verdict"]}}
        return {"ok": True, "protocol_error": f"unknown tool {tool}"}


def drive(clock: str, end_s: float = 40.0, handling_s: float = 10.0, batch: bool = False, timing: str = "instant"):
    """The episode with the fake officer and a script person. Without `batch`, triage items wake
    the officer as any trigger does (a 3 s coalesce); with it, at the officer's batching. The
    clock's mechanics are tested on the instant fake (`fake-instant`) unless `timing` says not."""
    ep = FakeEpisode()
    cfg = OfficerConfig(kind="fake", timing=timing) if batch else OfficerConfig(
        kind="fake", timing=timing, triage_batch_s=0.0, triage_batch_alert_s=0.0, triage_lead_s=0.0)
    officer = HeadlessOfficer(cfg, clock=clock)
    officer.begin({"sim": ep, "epoch": EPOCH, "policy": POLICY, "end_s": end_s})
    arm = ScriptArm("approve", handling_s=handling_s, clock=clock)
    op_stops: list[float] = []
    state = {"truth": 0.0}

    def operator_stop(t: float) -> None:
        op_stops.append(t)
        ep.events.append(("operator_stop", t))
        if t + 1e-9 >= state["truth"]:
            state["truth"] += 10.0
        st, inbox = ep.api("GET", "/api/inbox")
        for a in arm.step(inbox, t):
            ep.api("POST", f"/api/intents/{a.item.split(':')[1]}/{a.action}", operator="op-script")

    def next_operator_stop(t: float) -> float:
        nxt = min((int(t // 5) + 1) * 5.0, state["truth"], end_s)
        w = arm.wake_at()
        return min(nxt, w) if w is not None and w > t + 1e-9 else nxt

    st = Stepper(ep, end_s, operator_stop, next_operator_stop, officer)
    st.run()
    officer.close()
    return ep, officer, op_stops, st


def test_the_officer_thinks_while_the_operator_carries_on():
    ep, officer, op_stops, st = drive("charged")
    triage = [(e[1], json.loads(e[3])["item"], json.loads(e[3])["verdict"]) for e in ep.events
              if e[0] == "mcp" and e[2] == "triage_item"]
    # woken at 14 (the items came at 10: a 3 s coalesce, polled every 2 s); it thinks a_s = 2 s
    # before its first call (get_inbox at 16), c_s = 0.5 s between calls, soonest deadline first
    assert triage == [(16.5, "intent:5", "escalated"), (17.0, "alert:a1", "handled")]
    first = [e for e in ep.events if e[0] == "mcp" and e[2] == "get_inbox"]
    # the driver reads what waits at each wake (for the update), the fake 2 s later
    assert [e[1] for e in first][:4] == [0.0, 2.0, 14.0, 16.0]
    # the operator's stop at 15 ran inside the officer's turn, before its verdicts
    i15 = ep.events.index(("operator_stop", 15.0))
    i_verdict = next(i for i, e in enumerate(ep.events) if e[0] == "mcp" and e[2] == "triage_item")
    assert i15 < i_verdict
    assert op_stops[:5] == [0.0, 5.0, 10.0, 15.0, 20.0]
    # the person sees the escalated order at their next stop and approves it after handling_s
    assert ep.approved == [(30.0, 5)]
    spend = officer.summary()["officer_spend"]
    assert spend["verdicts"] == {"escalated": {"accepted": 1, "refused": 0, "repeated": 0},
                                 "handled": {"accepted": 1, "refused": 0, "repeated": 0}}
    assert spend["wakes"] >= 2 and spend["turns"] == spend["wakes"]
    # its first turn ran from 0 to 4 (2 s, the call, 2 s), the second from 14 to 19
    assert spend["busy_s"] >= 9.0 - 1e-6


def test_one_wake_takes_the_batch():
    """With the officer's batching (agents/watch/wake.py): the held order and the alert came at 10;
    the order's 20 s batch is due at 30, and that one wake settles both."""
    ep, officer, op_stops, st = drive("charged", end_s=60.0, batch=True)
    triage = [(e[1], json.loads(e[3])["item"]) for e in ep.events if e[0] == "mcp" and e[2] == "triage_item"]
    assert triage == [(32.5, "intent:5"), (33.0, "alert:a1")]
    assert officer.summary()["officer_spend"]["wakes"] == 2, "the start, then one for both items"
    assert ep.approved == [(45.0, 5)]


def test_the_fake_officer_takes_the_model_officers_time():
    """2026-12-06: the fake is charged as the model officer's turns were (fake_officer_time.toml),
    not 2 s and 0.5 s: what an officer can do in time is not flattered."""
    from eval.headless.officer import load_fake_time

    ft = load_fake_time()
    ep, officer, op_stops, st = drive("charged", end_s=90.0, timing="model")
    calls = [(e[1], e[2]) for e in ep.events if e[0] == "mcp" and e[2] in ("get_inbox", "triage_item")]
    # its first turn (the start, at 0) still thinking when the items come at 10: its read of the
    # Inbox first_s + per_call_s in, then a verdict each per_call_s after
    at = ft["first_s"] + ft["per_call_s"]
    assert (pytest.approx(at), "get_inbox") in [(t, n) for t, n in calls]
    triage = [t for t, n in calls if n == "triage_item"]
    assert triage == [pytest.approx(at + ft["per_call_s"]), pytest.approx(at + 2 * ft["per_call_s"])]
    assert officer.describe()["timing"] == "model" and officer.describe()["fake_time"]["per_call_s"] == ft["per_call_s"]


def test_on_a_paused_clock_the_whole_turn_is_at_its_wake():
    ep, officer, op_stops, st = drive("paused", handling_s=10.0)
    triage = [e[1] for e in ep.events if e[0] == "mcp" and e[2] == "triage_item"]
    assert triage == [14.0, 14.0]
    # the script person answers at once on a paused clock
    assert ep.approved == [(15.0, 5)]


def test_no_officer_leaves_the_operators_stops_as_they_were():
    ep = FakeEpisode()
    stops: list[float] = []
    st = Stepper(ep, 30.0, lambda t: stops.append(t), lambda t: min((int(t // 5) + 1) * 5.0, 30.0), None)
    st.run()
    assert stops == [0.0, 5.0, 10.0, 15.0, 20.0, 25.0, 30.0]
    assert not [e for e in ep.events if e[0] == "mcp"]


def test_intervals_and_own_time():
    held = Intervals()
    held.add(1.0, 3.0)
    held.add(2.0, 4.0)
    held.add(6.0, 7.0)
    assert held.covered(0.0, 10.0) == pytest.approx(4.0)
    assert held.covered(3.5, 6.5) == pytest.approx(1.0)
    assert own_time(0.0, 10.0, held) == pytest.approx(6.0)
    assert own_time(0.0, 2.0, held) == pytest.approx(1.0)


def test_labels():
    assert label("ai", "none") == "ai" and label("ai", "ai") == "ai+officer"
    assert label("silent", "fake") == "silent+fake-officer"
    assert parse_label("ai+officer") == ("ai", "ai") and parse_label("careful+fake-officer") == ("careful", "fake")
    assert parse_label("approve-all") == ("approve-all", "none")
    assert label("careful", "ai-items") == "careful+officer-items" and label("careful", "fake-items") == "careful+fake-officer-items"
    assert parse_label("careful+officer-items") == ("careful", "ai-items")
    assert parse_label("careful+fake-officer-items") == ("careful", "fake-items")


def test_the_officers_hourly_wakes_grow_with_sites_to_what_batching_can_use():
    from eval.headless.run import officer_wakes_per_hour

    assert officer_wakes_per_hour(1, 20.0) == 90, "one site: the live driver's"
    assert officer_wakes_per_hour(2, 20.0) == officer_wakes_per_hour(8, 20.0) == 180, "one wake per batch wait"
    assert officer_wakes_per_hour(4, 60.0) == 90, "never below the live driver's"
    cfg = RunConfig(scenario="harbour-city", arm="careful", out=Path("x"), sites=8, officer="fake")
    assert cfg.officer_config().max_wakes_per_hour == 180
    cfg.officer_max_wakes_per_hour = 50
    assert cfg.officer_config().max_wakes_per_hour == 50, "a budget given is kept"
    assert cfg.officer_config().max_tokens == 320_000_000, "40 million tokens a site"
    cfg.officer_max_tokens = 1_000
    assert cfg.officer_config().max_tokens == 1_000


class PatternEpisode:
    """A get_inbox with a weather incident of two held orders and an odd one out, for the fake
    officer's turn; records its calls."""

    def __init__(self, recommended: bool = False):
        self.calls: list[tuple[str, dict]] = []
        self.recommended = recommended

    def mcp_http(self, agent, client, tool, args):
        self.calls.append((tool, args))
        if tool == "get_inbox":
            gust = [{"rule": "weather", "uid": "7", "outcome": "hold", "codes": ["WX_GUST_LIMIT_MARGINAL"],
                     "facts": [{"code": "WX_GUST_LIMIT_MARGINAL", "what": "gust", "value": 11.5, "soft": 11.0, "hard": 14.0}]}]
            pend = [{**held_card(1, "with_officer"), "checks": gust}, {**held_card(2, "with_officer"), "checks": gust},
                    held_card(3, "with_officer")]
            return {"ok": True, "is_error": False, "structured": {
                "pending": pend, "alerts": [],
                "incidents": [{"id": "weather@hub-a", "family": "weather", "hub": "hub-a", "held": 3, "alerts": 0,
                               "waiting": ["intent:1", "intent:2"], "items": [], "codes": ["WX_GUST_LIMIT_MARGINAL"],
                               "others": ["intent:3"]}],
                "recommended_plays": [{"incident": "weather@hub-a"}] if self.recommended else [], "plays": []}}
        if tool == "get_parcels":
            # 2026-12-07: the urgent parcel of a pattern is named on its own
            return {"ok": True, "is_error": False, "structured": {"parcels": [
                {"id": "p-0001", "priority": 1}, {"id": "p-0002", "priority": 3}, {"id": "p-0003", "priority": 1}]}}
        return {"ok": True, "is_error": False, "structured": {}}


class Rt:
    def __init__(self):
        self.t, self.end_s = 100.0, 1000.0

    def advance_to(self, t):
        self.t = max(self.t, t)


@pytest.mark.parametrize("patterns", [True, False])
def test_the_fake_officer_answers_a_pattern_first(patterns):
    officer = HeadlessOfficer(OfficerConfig(kind="fake", patterns=patterns), clock="charged")
    officer.sim = PatternEpisode()
    officer.handle_alerts = set()
    wake = Wake(n=1, reason="changes", changes=[], why=["x"], escalate=False, escalate_why=[], t=0.0)
    officer._fake_turn(wake, 100.0, Rt(), "update")
    tools = [t for t, _ in officer.sim.calls]
    verdicts = {a["item"]: a for t, a in officer.sim.calls if t == "triage_item"}
    if patterns:
        # its parcels read first (an urgent parcel stays outside the pattern's play)
        assert tools == ["get_inbox", "get_parcels", "recommend_play", "triage_item", "triage_item", "triage_item"]
        rec = officer.sim.calls[2][1]
        # the gust well inside its hard limit (2.5 of a 3 m/s band): a limits play for its code
        assert rec["incident"] == "weather@hub-a" and rec["kind"] == "limits" and rec["why"]
        assert rec["control"]["codes"] == ["WX_GUST_LIMIT_MARGINAL"] and rec["limits"]["max_trip_m"] == 3000.0
        assert "pattern weather@hub-a" in verdicts["intent:1"]["recommendation"]
        assert verdicts["intent:1"]["recommendation"].startswith("Send under the limits play")
        assert verdicts["intent:3"]["recommendation"] == FAKE_RECOMMEND_HELD, "the odd one out on its own"
        assert "outside any play" in verdicts["intent:2"]["recommendation"], "the urgent one on its own"
    else:
        assert "recommend_play" not in tools
        assert all(v["recommendation"] == FAKE_RECOMMEND_HELD for v in verdicts.values())
    # a play already recommended is not recommended again
    officer = HeadlessOfficer(OfficerConfig(kind="fake"), clock="charged")
    officer.sim = PatternEpisode(recommended=True)
    officer._fake_turn(wake, 100.0, Rt(), "update")
    assert "recommend_play" not in [t for t, _ in officer.sim.calls]


def test_what_the_fake_officer_does():
    inbox = {"pending": [held_card(3, "with_officer"), held_card(4, "escalated")],
             "alerts": [{"id": "x", "kind": "not_moving", "triage": {"stage": "with_officer", "item": "alert:x"}},
                        {"id": "y", "kind": "silent_long", "triage": {"stage": "with_officer", "item": "alert:y"}}]}
    items = waiting_items(inbox, {"alert:y": 5.0})
    assert items == [("alert:y", "alert", "silent_long"), ("intent:3", "held", "deliver"), ("alert:x", "alert", "not_moving")]
    handle = {"not_moving"}
    assert fake_verdict("alert:x", "alert", "not_moving", handle)["verdict"] == "handled"
    v = fake_verdict("alert:y", "alert", "silent_long", handle)
    assert v["verdict"] == "escalated" and v["recommendation"]
    v = fake_verdict("intent:3", "held", "deliver", handle)
    assert v == {"item": "intent:3", "verdict": "escalated", "note": v["note"], "recommendation": FAKE_RECOMMEND_HELD}


def test_the_fake_officer_turns_down_what_the_policy_lets_it_unless_the_parcel_is_urgent():
    """2026-12-06: the dispatcher's order held only for turn-down codes (other traffic beside them,
    rules 27) is turned down; an urgent parcel's, or one it turned down before, is passed on; a
    failed delivery of a medical parcel is never settled."""
    from eval.headless.officer import turn_down_codes_of, urgent

    td = {"kinds": ["deliver", "pickup"], "codes": ["GEOFENCE_RESTRICTED", "ENERGY_MARGIN_THIN"]}
    c = {**held_card(5, "with_officer"), "source": {"kind": "agent", "id": "dispatcher"},
         "checks": [{"rule": "geofence", "outcome": "hold", "codes": ["GEOFENCE_RESTRICTED"]},
                    {"rule": "separation", "outcome": "hold", "codes": ["SEP_TRAFFIC_NONCOOP"]}]}
    assert turn_down_codes_of(c, td) == ["GEOFENCE_RESTRICTED", "SEP_TRAFFIC_NONCOOP"]
    assert turn_down_codes_of({**c, "source": {"kind": "agent", "id": "agent-planner"}}, td) is None, "only the dispatcher's"
    vis = {**c, "checks": [{"rule": "weather", "outcome": "hold", "codes": ["WX_VISIBILITY_MARGINAL"]}]}
    assert turn_down_codes_of(vis, td) is None, "a marginal-weather hold is the person's"
    assert urgent({"priority": 3}) and urgent({"class": "medical_emergency"}) and not urgent({"priority": 1})

    class Ep:
        def __init__(self, parcel):
            self.calls, self.parcel = [], parcel

        def mcp_http(self, agent, client, tool, args):
            self.calls.append((tool, args))
            if tool == "get_inbox":
                return {"ok": True, "is_error": False, "structured": {"pending": [c], "alerts": [], "incidents": []}}
            if tool == "get_parcels":
                return {"ok": True, "is_error": False, "structured": {"parcels": [self.parcel]}}
            return {"ok": True, "is_error": False, "structured": {}}

    wake = Wake(n=1, reason="changes", changes=[], why=["x"], escalate=False, escalate_why=[], t=0.0)
    # a parcel already brought back once fails at its next return: escalated, not turned down
    for parcel, want in (({"id": "p-0005", "priority": 1}, "turned_down"), ({"id": "p-0005", "priority": 3}, "escalated"),
                         ({"id": "p-0005", "priority": 1, "returns": 1}, "escalated")):
        officer = HeadlessOfficer(OfficerConfig(kind="fake"), clock="charged")
        officer.sim, officer.turn_down = Ep(parcel), td
        officer._fake_turn(wake, 100.0, Rt(), "update")
        verdicts = [a for t, a in officer.sim.calls if t == "triage_item"]
        assert [v["verdict"] for v in verdicts] == [want], verdicts


def test_the_fake_officers_rule_table_for_decision_alerts():
    def ctl(cid, path="/api/plays", **body):
        return {"id": cid, "path": path, "body": body}
    down = {"id": "down:1", "kind": "vehicle_down", "cause": "fault",
            "controls": [ctl("closure", kind="closure"), ctl("stand_down_release", kind="stand_down", scope={"release": "4.2.1"}),
                         ctl("ground_stop", kind="ground_stop"), ctl("ack", path="/api/alerts/down:1/ack")]}
    plays, line = fake_alert_advice(down)
    # 2026-12-07: a fault down takes the inspection its card offers and no closure (a failure of the
    # aircraft leaves no hazard in the air); the batch one is not offered; no ground stop
    assert [c["id"] for c in plays] == ["stand_down_release"]
    assert "[stand_down_release]" in line
    plays, line = fake_alert_advice({**down, "cause": "impact"})
    assert [c["id"] for c in plays] == ["closure"], "what it struck is still there"
    # 2026-12-06: in gusts past the soft limit at its hub it is the weather's: a recalling ground
    # stop lifted by the gusts, no stand-down; and a scope already stood down is not advised again
    gusty = {**down, "controls": [{**c, "body": {**c["body"], "hub": "hub-a"}} for c in down["controls"]]}
    plays, line = fake_alert_advice(gusty, {"hub-a"})
    assert [c["id"] for c in plays] == ["ground_stop"] and "gusts" in line
    assert plays[0]["body"] == {"kind": "ground_stop", "hub": "hub-a", "recall": True, "lift": "codes",
                                "codes": ["WX_GUST_LIMIT_MARGINAL"]}
    plays, line = fake_alert_advice(down, plays=[{"kind": "stand_down", "scope": "delivery drone release 4.2.1"}])
    assert plays == [] and "in force already" in line
    # rules 28: a down on its pack pulls the pack batch; a suspect fix is kept stopped
    pack = {"id": "down:2", "kind": "vehicle_down", "cause": "pack",
            "controls": [ctl("closure", kind="closure"), ctl("stand_down_pack_batch", kind="stand_down", scope={"pack_batch": "PB-1"})]}
    assert [c["id"] for c in fake_alert_advice(pack)[0]] == ["stand_down_pack_batch"]
    spoof = {"id": "spoof:4", "kind": "spoof_suspected", "controls": [ctl("hold", path="/api/alerts/spoof:4/hold")]}
    plays, line = fake_alert_advice(spoof)
    assert plays == [] and "[hold]" in line
    hub = {"id": "hub:a", "kind": "hub_outage", "restore_in_s": 600,
           "controls": [ctl("divert_hub", kind="divert", to="hub-b"), ctl("divert_courier", kind="divert", to="courier")]}
    assert fake_alert_advice(hub)[0] == [], "back soon by its estimate: keep flying"
    plays, _ = fake_alert_advice({**hub, "id": "hub:a#2", "restore_in_s": 5400})
    assert [c["id"] for c in plays] == ["divert_hub"], "the estimate slipped: move the work"
    landed = {"id": "landed:3", "kind": "landed_away", "cause": "battery",
              "controls": [ctl("hold", path="/api/vehicles/3/hold"), ctl("deliver", path="/api/vehicles/3/deliver")]}
    plays, line = fake_alert_advice(landed)
    assert plays == [] and line.endswith("[hold] (fake officer)"), "a vehicle's action is named, not recommended as a play"
    assert fake_alert_advice({"id": "z", "kind": "not_moving"}) == ([], None)


# ---- the model officer's accounting, with a stand-in CLI ----------------------------------------

class SlowRunner:
    """The runner's side of a turn: moving the world takes `delay_s` of wall time (an operator's
    model call, say), which is not the officer's."""

    def __init__(self, delay_s: float):
        self.t = 100.0
        self.end_s = 1000.0
        self.delay_s = delay_s
        self.moves: list[float] = []

    def advance_to(self, target: float) -> None:
        if target > self.t:
            time.sleep(self.delay_s)
            self.moves.append(target)
            self.t = target


class CliStandIn:
    """A CLI turn: think, call, think, call, think; each call through the relay's queue."""

    def __init__(self, relay, think_s: tuple[float, float, float]):
        self.relay = relay
        self.think_s = think_s
        self.init = None

    async def call(self, tool: str, args: dict) -> dict:
        from eval.headless.mcp_relay import Call

        loop = asyncio.get_running_loop()
        c = Call(tool=tool, args=args, wall=time.monotonic(), loop=loop, future=loop.create_future())
        self.relay.calls.put(c)
        return await c.future

    async def turn(self, text: str, deadline: float) -> Turn:
        await asyncio.sleep(self.think_s[0])
        await self.call("get_inbox", {})
        await asyncio.sleep(self.think_s[1])
        await self.call("post_summary", {"text": "quiet"})
        await asyncio.sleep(self.think_s[2])
        return Turn(model="stand-in", text="no action", stop="success", num_turns=3,
                    usage={"input_tokens": 10, "cache_read_input_tokens": 1000, "output_tokens": 50})


class FakeRelay:
    def __init__(self):
        import queue

        self.calls = queue.Queue()
        self.n_calls = 0
        self.refused: list = []


class EchoEpisode:
    def mcp_http(self, agent, client, tool, args):
        return {"ok": True, "is_error": False, "structured": {"tool": tool}}


def test_the_officers_time_is_its_token_charge_whatever_the_wall():
    """The clock reads tokens, never the wall: two turns that think for different wall times give
    the same simulated instants (2026-12-06)."""
    from eval.headless.mcp_relay import LoopThread

    lat = Latency(a_s=2.0, b_in_s=2e-5, b_out_s=0.02, c_s=0.5)
    got = []
    for think in ((0.3, 0.2, 0.1), (0.05, 0.6, 0.0)):
        officer = HeadlessOfficer(OfficerConfig(kind="ai"), clock="charged", latency=lat)
        officer.sim = EchoEpisode()
        officer.relay = FakeRelay()
        officer.loop_thread = LoopThread("test")
        officer.backend = CliStandIn(officer.relay, think)
        rt = SlowRunner(delay_s=0.2)
        wake = Wake(n=1, reason="changes", changes=[], why=["x"], escalate=False, escalate_why=[], t=0.0)
        try:
            rec, turn, err = officer._cli_turn(wake, rt.t, rt, "update", False, "wake")
            rec2, _, _ = officer._cli_turn(wake, rt.t, rt, "update", False, "wake")
        finally:
            officer.loop_thread.close()
        assert err is None and turn.text == "no action" and rec.charge_basis == "tokens"
        got.append(([(c["name"], c["t_s"]) for c in rec.calls], rec.end_s, [c["t_s"] for c in rec2.calls], rec2.end_s))
        # the wall is recorded beside it, and charges nothing
        assert rec.wall_s > 0 and rec.own_wall_s == pytest.approx(rec.wall_s - rec.held_wall_s, abs=2e-3)
        spend = officer.summary()["officer_spend"]
        assert spend["model_calls"] == 6 and spend["tool_calls"] == 4
    assert got[0] == got[1]
    calls, end, calls2, end2 = got[0]
    assert [n for n, _ in calls] == ["get_inbox", "post_summary"]
    # before any turn the step is a_s + c_s; the turn ends at its token charge:
    # a_s x 2 more model calls + a_s + b_in x 1,010 + b_out x 50 + c_s x 2 calls
    assert [t for _, t in calls] == pytest.approx([102.5, 105.0])
    charge = 2.0 * 2 + 2.0 + 2e-5 * 1010 + 0.02 * 50 + 0.5 * 2
    assert end == pytest.approx(100.0 + charge, abs=1e-3)
    # the next turn's calls step by the charge per call so far
    assert calls2 == pytest.approx([end + charge / 2, end + charge], abs=1e-3)
    assert end2 == pytest.approx(end + charge, abs=1e-3)


def test_the_relay_answers_the_sdk_client_with_the_runners_answers():
    """tools/list is the bridge's definitions; tools/call waits for the runner, whose answer the
    client reads as the bridge's (text and structured content), and a protocol error as one."""
    from eval.headless.mcp_relay import LoopThread, Relay, result_of
    from policy_agent import AgentSession

    defs = [{"name": "get_inbox", "description": "the inbox", "inputSchema": {"type": "object", "properties": {}},
             "_meta": {"anthropic/maxResultSizeChars": 150000}}]
    lt = LoopThread("relay-test")
    relay = Relay(defs, "agent-watch", "instructions")
    try:
        url = lt.run(relay.start(), timeout=20)
        got: dict = {}

        async def client():
            async with AgentSession(url, "agent-watch") as s:
                got["tools"] = list(s.tools)
                got["inbox"] = await s.call("get_inbox")
                try:
                    await s.call("nope")
                except Exception as e:  # noqa: BLE001
                    got["error"] = str(e)

        fut = lt.submit(client())
        served = []
        deadline = time.monotonic() + 20
        while not fut.done() and time.monotonic() < deadline:
            try:
                c = relay.calls.get(timeout=0.05)
            except Exception:  # noqa: BLE001
                continue
            served.append(c.tool)
            c.answer({"is_error": False, "structured": {"pending": [1]}} if c.tool == "get_inbox"
                     else {"protocol_error": "unknown tool \"nope\""})
        fut.result(5)
        lt.run(relay.stop(), timeout=10)
    finally:
        lt.close()
    assert got["tools"] == ["get_inbox"] and served == ["get_inbox", "nope"]
    assert got["inbox"] == {"pending": [1]}
    assert "unknown tool" in got["error"]
    r = result_of({"is_error": True, "structured": {"error": "no"}})
    assert r == {"content": [{"type": "text", "text": '{"error":"no"}'}], "structuredContent": {"error": "no"},
                 "isError": True}


def test_the_bridges_instructions_are_read_from_its_source():
    from eval.headless.mcp_relay import bridge_instructions

    text = bridge_instructions()
    assert text and text.startswith("FleetMesh's decision layer") and "  " not in text
    assert "only an operator revokes a loss" in text


# ---- the fake officer over a real episode ------------------------------------------------------

BINARY = resolve_binary(None)
needs_binary = pytest.mark.skipif(not BINARY.exists() or not PY.exists(),
                                  reason=f"needs {BINARY} (cargo build --release -p fleetmesh-headless) and {PY}")


def lines(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


@needs_binary
def test_the_fake_officer_over_a_real_episode(tmp_path):
    out = tmp_path / "run"
    cfg = RunConfig(scenario="wind-event", arm="approve-all", officer="fake", out=out, scale=1.0, end_s=720.0,
                    port_slot=4, measure=False, quiet=True, env={"FLEETMESH_WEATHER_ARCHIVE": "off"})
    info = run_episode(cfg)
    assert info["ok"], info["error"]
    run = json.loads((out / "run.json").read_text())
    assert run["arm"] == "approve-all+fake-officer" and run["operator_arm"] == "approve-all"
    assert run["officer"]["id"] == "agent-watch" and run["officer"]["kind"] == "fake"
    audit = lines(out / "audit.jsonl")
    watch = [e for e in audit if e["type"] == "triage.watch"]
    assert watch and watch[0]["on"] is True
    verdicts = [e for e in audit if e["type"] == "triage.verdict"]
    assert verdicts and all(e["by"] == "agent-watch" for e in verdicts)
    routed = {e["item"]: e for e in audit if e["type"] == "triage.routed"}
    td = run["officer"]["policy_officer"]["handle"]["turn_down"]
    # rules 28: an item the officer could only pass on is the person's at once (routed with advise)
    advise = {k for k, e in routed.items() if (e.get("route") or {}).get("advise") is True}
    assert advise, "the wind's held orders the officer may not turn down go to the person at once"
    advised = 0
    for v in verdicts:
        kind = routed[v["item"]]["input"]["kind"]
        cls = routed[v["item"]]["input"]["class"]
        handle = set(run["officer"]["policy_officer"]["handle"]["alerts"])
        if v["item"] in advise:
            # its only verdict there is advice (an escalation), never a settlement or a turn-down
            assert v["verdict"] == "escalated" and v["recommendation"], v
            advised += 1
            continue
        if v["verdict"] == "turned_down":
            # 2026-12-06: the dispatcher's order held for codes the policy lets it turn down
            assert cls == "held" and kind in td["kinds"], v
            assert any(c in td["codes"] for c in routed[v["item"]]["input"]["codes"]), v
            continue
        if cls == "alert" and kind in handle and v["verdict"] == "escalated":
            # a notice it passes on when the stake says so: an urgent parcel's failure, a parcel at
            # risk a courier can save (agents/watch/prompt.md)
            assert kind in ("delivery_failed", "parcel_at_risk"), v
            continue
        assert v["verdict"] == ("handled" if cls == "alert" and kind in handle else "escalated"), v
    spend = run["officer_spend"]
    # the fake gives its advice on what went to the person at once, as the prompt asks of the model
    # officer, and counts it apart from its own triage
    # (its driver may repeat advice on an alert that comes back soon, as it repeats any verdict)
    assert 1 <= spend["advice"]["given"] <= advised, (spend["advice"], advised)
    assert spend["verdicts"].get("escalated", {}).get("accepted", 0) >= advised
    # every verdict in the log is the officer's own (in a turn) or the driver's repeat of one on an
    # alert that came back within its window (no model call); the spend record has both
    own = sum(c["accepted"] for c in spend["verdicts"].values())
    repeated = sum(c.get("repeated", 0) for c in spend["verdicts"].values())
    assert repeated == spend["repeat_verdicts"] and own + repeated == len(verdicts)
    turns = lines(out / "model_calls.jsonl")
    # (decision rules 31: a pattern's one call settles each of its items, `settled`)
    assert own == sum(c.get("settled", 1) for t in turns for c in t["calls"] if c["name"] == "triage_item" and not c["is_error"])
    # each turn: get_inbox first_s + per_call_s after its wake, then a call every per_call_s (the
    # model officer's measured time, 2026-12-06); none past the run's end (its window and drain)
    ft = run["officer"]["fake_time"]
    step, first = ft["per_call_s"], ft["first_s"] + ft["per_call_s"]
    assert turns and all(t["actor"] == "officer" and t["model"] == "fake" for t in turns)
    for t in turns:
        assert t["calls"][0]["name"] == "get_inbox"
        assert t["calls"][0]["t_s"] == pytest.approx(min(t["t_s"] + first, run["end_s"]))
        for k, c in enumerate(t["calls"][1:], 1):
            assert c["t_s"] == pytest.approx(min(t["t_s"] + first + step * k, run["end_s"]))
    assert lines(out / "officer.jsonl")[0]["kind"] == "connected"
    # the person decides only what the officer passed on (escalated) or left (untriaged)
    for d in lines(out / "decisions.jsonl"):
        assert (d["card"].get("triage") or {}).get("stage") in ("escalated", "untriaged", "bypassed")
    # and the console's views of what the person handled
    # (a decide view for every decision sent, the ones the engine voided at approval as the world
    # had moved on included: the person decided them)
    views = [e for e in audit if e["type"] == "operator.view"]
    decided = [d for d in lines(out / "decisions.jsonl") if d["status"] == 200 or (d["status"] == 409 and d["action"] == "approve")]
    assert len([v for v in views if v["view"]["event"] == "decide"]) == len(decided)
    assert all(v["operator"] == "op-script" for v in views)
    assert run["views"]["refused"] == {}
