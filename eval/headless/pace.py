"""The pace of a served run (`python -m eval.headless.run <scenario> --arm silent --serve PORT`):
the console attached to the simulator, a person watching and deciding, the clock moved faster
than real time between the items that need them.

The simulator's clock moves only when the driver steps it (crates/fleetmesh-headless). Here the
driver steps it against the wall clock:

- at the rate asked for (the console's `POST /api/clock`, 1x at the start) while nothing needs
  the person;
- at real time while something does: an approval waiting, a review item, an alert that asks for
  a decision, a play the watch officer recommends (`needs_person`, the console's own count,
  web/src/needsYou.ts). The time a person takes over a decision is then real, whatever the rate;
- as fast as the simulator goes when the console asks to skip to the next alert, until an item
  needs the person or the scenario's time is up.

Every change of pace is a line of `pace.jsonl` in the run directory (the simulated second, the
rate, why), so a reader of the audit log can say which stretches ran faster than real time. A
served run is a dev run and never evidence about people: nobody chose what the person saw
between two alerts at 20x.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

# wall seconds between the clock's moves at a steady pace: the console sees a move 10 times a second
SLICE_S = 0.1
# simulated seconds a move covers while skipping: the Inbox is read after each, so a skip
# overshoots the item that ends it by at most this
SKIP_SLICE_S = 1.0
# wall seconds between reads of the Inbox at real time (faster, it is read before every move)
INBOX_EVERY_S = 0.5
# a pace that fell behind (the officer's model call held the clock) catches up at most this many
# wall seconds' worth, then runs on from where it is
CATCH_UP_S = 5.0

# The alerts that ask the person to decide now, and the least severity at which each does:
# web/src/inboxOrder.ts `DECISION_ALERTS` (eval/headless/tests/test_pace.py holds the two together)
DECISION_ALERTS = {
    "return_failed": "medium",
    "may_be_running": "high",
    "silent_long": "high",
    "spoof_suspected": "high",
    "vehicle_down": "high",
    "hub_outage": "high",
    "restriction_ahead": "high",
    "landed_away": "high",
    "hub_weather": "high",
    "pack_suspect": "high",
    "parcel_at_risk": "high",
    "play_expired": "medium",
}


def _stage(x: dict) -> str | None:
    t = x.get("triage")
    return t.get("stage") if isinstance(t, dict) else None


def needs_person(inbox: Any, acked: Any = ()) -> int:
    """How many items of `GET /api/inbox` need the person now, as the console counts them
    (web/src/needsYou.ts), less what the watch officer still holds and what is acknowledged.
    `acked`: the ids of the alerts the console has acknowledged (it keeps them in the browser, the
    bridge does not record them, so it names them to the pace: `POST /api/clock`)."""
    if not isinstance(inbox, dict):
        return 0
    approvals = sum(1 for c in inbox.get("pending") or [] if isinstance(c, dict) and _stage(c) != "with_officer")
    losses = ((inbox.get("review") or {}).get("node_losses") or [])
    on_review = {str(n.get("uid")) for n in losses if isinstance(n, dict) and n.get("uid") is not None}
    decide = 0
    for a in inbox.get("alerts") or []:
        if not isinstance(a, dict) or a.get("folded_into") or a.get("acked") or a.get("id") in acked or _stage(a) == "with_officer":
            continue
        least = DECISION_ALERTS.get(str(a.get("kind")))
        if least is None or (a.get("kind") == "silent_long" and str(a.get("uid")) in on_review):
            continue
        if a.get("severity") == "high" or (a.get("severity") == "medium" and least == "medium"):
            decide += 1
    recommended = {str(r.get("incident")) for r in inbox.get("recommended_plays") or [] if isinstance(r, dict)}
    plays = sum(1 for i in inbox.get("incidents") or []
                if isinstance(i, dict) and not i.get("items") and str(i.get("id")) in recommended)
    return approvals + len(losses) + decide + plays


class PacedSim:
    """A `Sim` whose `step` moves the clock at the pace in force. Everything else is the
    simulator's own (the stepper, the arm and the officer use it as they use a `Sim`)."""

    def __init__(self, sim: Any, log_path: Path, rate: float = 1.0, stop: Callable[[], None] | None = None,
                 head_start_s: float = 0.0,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep):
        self._sim = sim
        self._clock = clock
        self._sleep = sleep
        self._stop = stop or (lambda: None)
        self._log = open(log_path, "w")
        self.rate = float(rate)
        # a scenario's head start (scenario.toml `head_start_s`): the clock runs flat out to this
        # scenario time before the person's pace applies, so the console opens on a fleet at work
        self.head_start_s = float(head_start_s or 0.0)
        self.skip = False
        self.waiting = 0
        self.ended = False
        # what the clock is moving at, and why (None before the first move)
        self.effective: float | None = None
        self.why = ""
        self._a_sim = float(sim.t)
        self._a_real = clock()
        self._inbox_at = -1e9
        self._acked: frozenset[str] = frozenset()
        ask = self._sim.rpc({"op": "pace", "rate": self.rate, "effective": self.rate, "waiting": False, "t": sim.t})
        self._take(ask)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._sim, name)

    def close(self) -> None:
        self._log.close()

    # ---- what is asked for, and what the person has in front of them ----

    def _take(self, ans: dict) -> None:
        self.rate = float(ans.get("rate") or self.rate)
        self.skip = bool(ans.get("skip"))
        self._acked = frozenset(a for a in ans.get("acked") or [] if isinstance(a, str))

    def _read(self, force: bool = False) -> None:
        """The pace the console asks for and whether an item needs the person, read at the instant
        the clock stands at."""
        now = self._clock()
        if not force and now - self._inbox_at < INBOX_EVERY_S:
            return
        self._inbox_at = now
        status, inbox = self._sim.api("GET", "/api/inbox")
        self.waiting = needs_person(inbox, self._acked) if status == 200 else 0
        done = self.skip and (self.waiting > 0 or self.ended)
        self._take(self._sim.rpc({"op": "pace", "effective": self._rate_now()[0], "waiting": self.waiting > 0,
                                  "t": self._sim.t, "ended": self.ended, "skip_done": done}))

    def _rate_now(self) -> tuple[float, str]:
        if self.waiting > 0:
            return 1.0, f"real time: {self.waiting} item{'s' if self.waiting != 1 else ''} need{'s' if self.waiting == 1 else ''} the person"
        if self.ended:
            return 1.0, "real time: the scenario's time is up"
        if float(self._sim.t) < self.head_start_s:
            return 0.0, "head start: to the scenario's first busy minutes"
        if self.skip:
            return 0.0, "skipping to the next item that needs the person"
        return self.rate, f"{self.rate:g}x: nothing needs the person" if self.rate != 1.0 else "real time"

    def _note(self, rate: float, why: str) -> None:
        if (rate, why) == (self.effective, self.why):
            return
        self.effective, self.why = rate, why
        self._a_sim, self._a_real = float(self._sim.t), self._clock()
        self._log.write(json.dumps({"t_s": round(float(self._sim.t), 3), "rate": rate if rate > 0 else "max", "why": why},
                                   separators=(",", ":")) + "\n")
        self._log.flush()

    def _move(self, t: float) -> None:
        """The clock to `t`, now (a `Sim.step` waits for the next request to carry it)."""
        self._sim.t = max(float(t), float(self._sim.t))
        self._sim.rpc({"op": "step", "t": self._sim.t})

    # ---- the clock ----

    def step(self, target: float) -> float:
        target = float(target)
        while self._sim.t < target - 1e-9:
            # the run's end, taken up here between two requests (the runner's `stop` raises)
            self._stop()
            rate, why = self._rate_now()
            # faster than real time: the Inbox is read before every move, so the clock is at real
            # time within a move of an item arriving
            self._read(force=rate != 1.0)
            rate, why = self._rate_now()
            self._note(rate, why)
            t = float(self._sim.t)
            if rate <= 0.0:
                # skipping: no wait; the Inbox is read after each move
                self._move(min(target, t + SKIP_SLICE_S))
                continue
            now = self._clock()
            # behind by more than the catch-up (a model call held the clock): run on from here
            if self._a_sim + rate * (now - self._a_real - CATCH_UP_S) > t:
                self._a_sim, self._a_real = t, now - CATCH_UP_S
            nxt = min(target, t + rate * SLICE_S)
            due = self._a_real + (nxt - self._a_sim) / rate
            if due > now:
                self._sleep(min(due - now, SLICE_S))
                if self._clock() < due - 1e-4:
                    continue
            self._move(nxt)
        return float(self._sim.t)

    def idle(self) -> None:
        """After the scenario's time is up: the episode goes on at real time, for inspection,
        until it is ended."""
        self.ended = True
        while True:
            self.step(float(self._sim.t) + 1.0)
