"""The operator arms of a headless run (eval/headless/run.py): who answers the Inbox, and how.

One small interface. The runner gives an arm the Inbox (`GET /api/inbox`, as the API gives it)
and the simulated clock (seconds into the run) at each stop; the arm returns the actions to
apply now. An arm that is busy deciding says when it wants the clock stopped next
(`wake_at`), so a decision lands at its own instant and not at the next grid step.

    silent        nobody answers. Every held order runs to its deadline and the policy's default
                  on expiry; nothing else is touched.
    approve-all   a scripted operator (`op-script`) that approves every held order.
    reject-all    a scripted operator (`op-script`) that rejects every held order.
    ai            a model decides (eval/headless/operator_ai.py, `op-ai`).

The script arms model one person: decisions are serial. The person takes the top undecided
order of the Inbox (the API lists pending orders soonest deadline first), spends `handling_s`
simulated seconds on it, answers it, and only then takes the next; orders that arrive meanwhile
queue, and a surge waits. An order that leaves the Inbox while the person is on it (it expired,
was voided, or the dispatcher withdrew it) is dropped at the next stop and recorded as dropped;
the person moves on at once. On a paused clock (`clock = "paused"`) the world waits for the
decider, so the handling time is 0 and every order is answered at the stop it is first seen.

What the script arms do with the rest of the Inbox, decided deliberately:

- **Held orders** (`pending`): approve-all approves, reject-all rejects, each with a stated
  reason. Approve-all types its reason into the approval's note only where one is required (a
  policy stop, `policy.matrix.cell == "stop"`, rules 12: an override); reject-all always sends
  its reason as the rejection's note. Neither reads the card: they bound what any reader could
  do.
- **Alerts**: nothing. The bridge has no operator action on an alert (no acknowledge route):
  an alert says what automation is already doing. They cost the script operator no time, which
  a person reading them would spend; that is a known simplification.
- **Incidents and recommended plays**: nothing. Neither script arm adopts or lifts a play; a
  play is a judgement about a pattern, and both arms exist to have none.
- **Review items** (`review.node_losses`, rules 30, not active under today's rules): nothing.
  Confirming a vehicle lost is a decision about the fleet's record, not an order, and the
  script arms leave it.
- **Queued orders** (`queued`, approved and waiting for a link): nothing (no cancel).

Operator ids: `op-script` for the script arms, `op-ai` for the model. Never `op-1`, which is a
person's.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable

ARMS = ("silent", "approve-all", "reject-all", "ai")
SCRIPT_OPERATOR = "op-script"
AI_OPERATOR = "op-ai"

APPROVE_ALL_REASON = "approve-all script: approves every held order without reading it"
REJECT_ALL_REASON = "reject-all script: rejects every held order without reading it"


@dataclass
class Action:
    """One operator action the arm took or tried. `item` is the Inbox key (`intent:57`,
    `play:3`, `incident:<id>`, `play:new`); `body` the request's JSON body where it sends one."""

    action: str  # approve | reject | leave | adopt_play | lift_play
    item: str
    reason: str = ""
    seen_s: float | None = None
    handling_s: float = 0.0
    card: dict | None = None
    body: dict | None = None
    relook_s: float | None = None
    model: dict | None = None
    error: str | None = None  # why it was recorded this way (a malformed answer, ...)
    dropped: str | None = None  # not sent, and why (the item left the Inbox first)
    extra: dict = field(default_factory=dict)


# ---- what an Inbox card says ----------------------------------------------------------------

def item_key(card: dict) -> str:
    return f"intent:{card.get('id')}"


def intent_id(key: str) -> int | None:
    if key.startswith("intent:"):
        try:
            return int(key.split(":", 1)[1])
        except ValueError:
            return None
    return None


def hold_codes(card: dict | None) -> list[str]:
    """The codes of the card's checks that did not pass."""
    out: list[str] = []
    for ch in (card or {}).get("checks") or []:
        if ch.get("outcome") != "pass":
            for c in ch.get("codes") or []:
                if c not in out:
                    out.append(c)
    return out


def matrix_cell(card: dict | None) -> str | None:
    m = (((card or {}).get("policy") or {}).get("matrix")) or {}
    return m.get("cell")


def needs_typed_reason(card: dict | None) -> bool:
    """Rules 12: a policy stop is sent only by an override, its reason typed."""
    return matrix_cell(card) == "stop"


def at_deadline(card: dict | None) -> str:
    """What happens when nobody answers by the deadline (risk-matrix.md section 4)."""
    cell = matrix_cell(card)
    if cell == "ask_go":
        return "checked again at the deadline and sent if it still passes"
    if cell == "stop":
        return "nothing is sent (a policy stop: only an override with a typed reason sends it)"
    return "nothing is sent: the order expires"


def risk_class(card: dict | None) -> str | None:
    c = card or {}
    return ((c.get("risk") or {}).get("class")
            or (((c.get("policy") or {}).get("matrix") or {}).get("class")))


def parcel_of(card: dict | None) -> str | None:
    return ((card or {}).get("params") or {}).get("parcel")


def deadline_s(card: dict | None, epoch: float) -> float | None:
    """The card's deadline, seconds into the run (`expires_t` is milliseconds since the epoch)."""
    e = (card or {}).get("expires_t")
    if not isinstance(e, (int, float)) or isinstance(e, bool):
        return None
    return e / 1000.0 - epoch


def request_of(a: Action) -> tuple[str, str, dict | None] | None:
    """The API request an action makes, or None (leave, or a dropped action)."""
    if a.dropped:
        return None
    if a.action in ("approve", "reject"):
        n = intent_id(a.item)
        if n is None:
            return None
        return "POST", f"/api/intents/{n}/{a.action}", a.body
    if a.action == "adopt_play":
        return "POST", "/api/plays", a.body
    if a.action == "lift_play":
        pid = (a.body or {}).get("play_id")
        return "POST", f"/api/plays/{pid}/lift", None
    return None


# ---- the arms ---------------------------------------------------------------------------------

class Arm:
    """The interface. `begin` once before the first step; `step(inbox, t)` at each stop, returning
    the actions to apply now; `applied` with each action's API answer; `wake_at` when the arm next
    wants the clock stopped (None: no wish); `describe` for run.json's `operator`; `summary` for
    run.json at the end."""

    name = "silent"
    kind = "none"
    operator: str | None = None

    def begin(self, ctx: dict) -> None:
        self.ctx = ctx

    def step(self, inbox: dict, t: float) -> list[Action]:
        return []

    def applied(self, a: Action, status: int | None, answer: Any, t: float) -> None:
        return None

    def wake_at(self) -> float | None:
        return None

    def describe(self) -> dict:
        return {"id": self.operator, "kind": self.kind, "backend": None, "model": None, "handling_s": None}

    def summary(self) -> dict:
        return {}


class SilentArm(Arm):
    """Nobody answers."""


@dataclass
class _Current:
    key: str
    start: float
    due: float
    card: dict


class ScriptArm(Arm):
    """One scripted person who answers every held order the same way, one at a time."""

    kind = "script"

    def __init__(self, verdict: str, handling_s: float = 10.0, clock: str = "charged",
                 operator: str = SCRIPT_OPERATOR):
        if verdict not in ("approve", "reject"):
            raise ValueError(f"a script arm approves or rejects, not {verdict!r}")
        if handling_s < 0:
            raise ValueError("handling_s is 0 or more")
        self.verdict = verdict
        self.name = f"{verdict}-all"
        self.operator = operator
        self.handling_s = float(handling_s)
        self.clock = clock
        self.h = self.handling_s if clock == "charged" else 0.0
        self.reason = APPROVE_ALL_REASON if verdict == "approve" else REJECT_ALL_REASON
        self.seen: dict[str, float] = {}
        self.attempted: set[str] = set()
        self.current: _Current | None = None
        self.free_at = 0.0
        self.counts = {"decided": 0, "dropped": 0, "busy_s": 0.0, "max_queue": 0}

    def _decide(self, cur: _Current, at: float) -> Action:
        body: dict | None
        if self.verdict == "reject":
            body = {"note": self.reason}
        else:
            body = {"note": self.reason} if needs_typed_reason(cur.card) else None
        self.attempted.add(cur.key)
        self.counts["decided"] += 1
        self.counts["busy_s"] += self.h
        return Action(self.verdict, cur.key, reason=self.reason, seen_s=self.seen.get(cur.key),
                      handling_s=self.h, card=cur.card, body=body,
                      extra={"started_s": cur.start, "due_s": cur.due})

    def step(self, inbox: dict, t: float) -> list[Action]:
        cards = [c for c in inbox.get("pending") or [] if isinstance(c, dict)]
        pend = {item_key(c): c for c in cards}
        for k in pend:
            self.seen.setdefault(k, t)
        # the orders waiting for this person, the one in hand included
        self.counts["max_queue"] = max(self.counts["max_queue"], sum(1 for k in pend if k not in self.attempted))
        out: list[Action] = []
        while True:
            cur = self.current
            if cur is not None:
                if cur.key not in pend:
                    # the card went away before the person finished with it: they move on
                    spent = max(0.0, min(t, cur.due) - cur.start)
                    self.counts["dropped"] += 1
                    self.counts["busy_s"] += spent
                    out.append(Action(self.verdict, cur.key, reason=self.reason, seen_s=self.seen.get(cur.key),
                                      handling_s=spent, card=cur.card,
                                      dropped="left the Inbox before the decision",
                                      extra={"started_s": cur.start, "due_s": cur.due}))
                    self.attempted.add(cur.key)
                    self.free_at = min(t, cur.due)
                    self.current = None
                    continue
                if t + 1e-9 >= cur.due:
                    cur.card = pend[cur.key]  # the card as it stands when the decision lands
                    out.append(self._decide(cur, t))
                    self.free_at = cur.due
                    self.current = None
                    continue
                break
            waiting = [k for k in pend if k not in self.attempted]
            if not waiting:
                break
            k = waiting[0]  # the top of the Inbox: soonest deadline first, as the API orders it
            start = max(self.free_at, self.seen[k])
            self.current = _Current(k, start, start + self.h, pend[k])
        return out

    def wake_at(self) -> float | None:
        return self.current.due if self.current else None

    def describe(self) -> dict:
        return {"id": self.operator, "kind": "script", "backend": None, "model": None,
                "handling_s": self.h, "verdict": self.verdict}

    def summary(self) -> dict:
        return {"script": {**self.counts, "busy_s": round(self.counts["busy_s"], 3)}}


def make_arm(name: str, handling_s: float = 10.0, clock: str = "charged",
             ai_factory: Callable[[], Arm] | None = None) -> Arm:
    if name == "silent":
        return SilentArm()
    if name == "approve-all":
        return ScriptArm("approve", handling_s, clock)
    if name == "reject-all":
        return ScriptArm("reject", handling_s, clock)
    if name == "ai":
        if ai_factory is None:
            raise ValueError("the ai arm needs its backend (eval/headless/operator_ai.py)")
        return ai_factory()
    raise ValueError(f"unknown arm {name!r} (one of {', '.join(ARMS)})")
