"""A served run's pace (eval/headless/pace.py): the clock against the wall clock at the rate asked
for, real time while an item needs the person, and a skip that ends at the next one."""

import re
from pathlib import Path

from eval.headless import REPO
from eval.headless.pace import DECISION_ALERTS, PacedSim, needs_person


class FakeSim:
    """A simulator whose Inbox gets one approval at `alert_s`, and what the console asks for."""

    def __init__(self, alert_s: float):
        self.t = 0.0
        self.alert_s = alert_s
        self.decided = False
        self.ask = {"rate": 1.0, "skip": False}
        self.said: list[dict] = []

    def rpc(self, req: dict) -> dict:
        if req["op"] == "step":
            self.t = max(self.t, req["t"])
            return {"ok": True, "t": self.t}
        assert req["op"] == "pace"
        self.said.append(req)
        if req.get("rate"):
            self.ask["rate"] = req["rate"]
        if req.get("skip_done"):
            self.ask["skip"] = False
        return {"ok": True, **self.ask}

    def api(self, method: str, path: str):
        waiting = self.t >= self.alert_s and not self.decided
        return 200, {"pending": [{"id": 1}] if waiting else [], "alerts": []}


class Wall:
    def __init__(self):
        self.now = 100.0

    def clock(self) -> float:
        return self.now

    def sleep(self, s: float) -> None:
        self.now += s


def paced(sim: FakeSim, tmp_path: Path, rate: float) -> tuple[PacedSim, Wall]:
    wall = Wall()
    return PacedSim(sim, tmp_path / "pace.jsonl", rate=rate, clock=wall.clock, sleep=wall.sleep), wall


def test_the_clock_runs_at_the_rate_until_an_item_needs_the_person_then_at_real_time(tmp_path):
    sim = FakeSim(alert_s=50.0)
    p, wall = paced(sim, tmp_path, 10.0)
    p.step(50.0)
    # 50 simulated seconds at 10x: about 5 wall seconds
    assert 4.5 < wall.now - 100.0 < 6.0
    t0 = wall.now
    p.step(60.0)
    # the approval waits: the next 10 simulated seconds take about 10 wall seconds (the move
    # under way when it arrived, a simulated second, still passes at the rate)
    assert 8.5 < wall.now - t0 < 11.0
    assert sim.said[-1]["waiting"] is True and sim.said[-1]["effective"] == 1.0
    sim.decided = True
    t0 = wall.now
    p.step(160.0)
    assert 9.0 < wall.now - t0 < 12.0
    whys = [line for line in (tmp_path / "pace.jsonl").read_text().splitlines()]
    assert len(whys) == 3 and '"rate":10.0' in whys[0] and "needs the person" in whys[1] and '"rate":10.0' in whys[2]


def test_a_skip_runs_flat_out_and_ends_at_the_next_item(tmp_path):
    sim = FakeSim(alert_s=900.0)
    p, wall = paced(sim, tmp_path, 1.0)
    sim.ask["skip"] = True
    p.step(905.0)
    # no wall time spent on the way; it stops within a slice of the item and is at real time after
    assert wall.now - 100.0 < 6.0
    assert sim.ask["skip"] is False and p.waiting == 1
    assert 900.0 <= sim.t <= 905.0


def test_the_alerts_that_need_the_person_are_the_consoles_own():
    ts = (REPO / "web" / "src" / "inboxOrder.ts").read_text()
    body = ts.split("export const DECISION_ALERTS", 1)[1].split("\n}\n", 1)[0]
    assert dict(re.findall(r"^\s*(\w+): '(high|medium)',", body, re.M)) == DECISION_ALERTS
    inbox = {"pending": [{"id": 1}, {"id": 2, "triage": {"stage": "with_officer"}}],
             "alerts": [{"kind": "hub_weather", "severity": "high"}, {"kind": "hub_weather", "severity": "medium"},
                        {"kind": "play_expired", "severity": "medium"}, {"kind": "link_lost", "severity": "high"},
                        {"kind": "vehicle_down", "severity": "high", "acked": True}],
             "review": {"node_losses": [{"uid": 7}]},
             "incidents": [{"id": "i1", "items": []}, {"id": "i2", "items": ["intent:1"]}],
             "recommended_plays": [{"incident": "i1"}, {"incident": "i2"}]}
    # one approval of the person's, two alerts to decide, one review item, one recommended play
    assert needs_person(inbox) == 5
    # an alert acknowledged in the console (the browser keeps it, and names it to the pace)
    inbox["alerts"][0]["id"] = "weather:hub-1"
    assert needs_person(inbox, {"weather:hub-1"}) == 4
