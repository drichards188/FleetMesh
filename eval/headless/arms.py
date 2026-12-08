"""The operator arms of a headless run (eval/headless/run.py): who answers the Inbox, and how.

One small interface. The runner gives an arm the Inbox (`GET /api/inbox`, as the API gives it)
and the simulated clock (seconds into the run) at each stop; the arm returns the actions to
apply now. An arm that is busy deciding says when it wants the clock stopped next
(`wake_at`), so a decision lands at its own instant and not at the next grid step.

    silent        nobody answers. Every held order runs to its deadline and the policy's default
                  on expiry; nothing else is touched.
    approve-all   a scripted operator (`op-script`) that approves every held order.
    reject-all    a scripted operator (`op-script`) that rejects every held order.
    careful       a scripted operator (`op-script`) that reads each held order's card and decides
                  it by a written rule table (eval/headless/careful.toml, `CarefulArm`).
    cautious      the same, by a table turned toward caution (eval/headless/cautious.toml): every
                  trip held for a margin turned down, a recalling ground stop at the first sign.
    careless      the same serial person by a table that approves every held order and acknowledges
                  every alert that asks for a decision, and takes no protective action: no play, no
                  closure, stand-down or divert (eval/headless/careless.toml).
    careful-follows
                  the same serial person who does what the AI watch officer's recommendation says:
                  "Send" approves and "Don't send" rejects a held order, a recommended play is
                  adopted, a control recommended for an alert is taken; where the officer takes no
                  stance it decides by the careful table's own rules (eval/headless/careful-follows.toml,
                  `then`; until 2026-12-06 it left the order and acknowledged the alert). Without an
                  officer on watch it is the careful person.
    ai            a model decides (eval/headless/operator_ai.py, `op-ai`).

The script arms model one person: decisions are serial. The person takes the top undecided
order of the Inbox (the API lists pending orders soonest deadline first), spends `handling_s`
simulated seconds on it, answers it, and only then takes the next; orders that arrive meanwhile
queue, and a surge waits. An order that leaves the Inbox while the person is on it (it expired,
was voided, or the dispatcher withdrew it) is dropped at the next stop and recorded as dropped;
the person moves on at once. On a paused clock (`clock = "paused"`) the world waits for the
decider, so the handling time is 0 and every order is answered at the stop it is first seen.

The table arms' person (`make_arm(person=...)`, the runner's `--person`): `ideal` is the person as
described here, with a fixed time for each kind of item, who misses nothing and takes the officer's
advice always (careful-follows) or never. `fitted` (eval/headless/person.py, person.toml; a
charged clock only) draws each task's time about a published mean, adds the cost of switching to
another kind of task or of coming back from an idle spell, lets an alert or a notice go unnoticed
at a look (more often one the officer on watch said nothing of, and later in the watch), and
takes the officer's stance on an item with a published probability: each arm decides by its own
table, or by the follower's rules then its own where it takes the stance. An archetype is its
table and its place in each published range.

The what-if (eval/headless/whatif.py, 2026-12-07): each decision a table arm makes is a point
(`<item>#<n>`, the n-th time this person decides the item) recorded with the options it had, the
one taken and the one the officer advised (decisions.jsonl `whatif`); `make_arm(force=...)`, the
runner's `--force <point>=<option>`, makes one point take another option (or `delay:<s>`, the same
decision later) and leaves every other decision to the table, so a run with one decision forced is
the same hour up to that decision and what would have followed it after.

What the script arms do with the rest of the Inbox, decided deliberately:

- **Held orders** (`pending`): approve-all approves, reject-all rejects, each with a stated
  reason. Approve-all types its reason into the approval's note only where one is required (a
  policy stop, `policy.matrix.cell == "stop"`, rules 12: an override); reject-all always sends
  its reason as the rejection's note. Neither reads the card: they bound what any reader could
  do.
- **Alerts**: nothing (approve-all, reject-all). From decision rules 25 the bridge offers the
  person controls on the alerts that ask for a decision (`controls`: a closure, a stand-down, a
  divert, a vehicle's choice, an acknowledgement); the table arms (careful, cautious, careless,
  careful-follows) read those alerts by their table's `[[alert]]` rules, each costing the
  person `alert` seconds and each control taken `control` seconds; from 2026-12-06 so is any
  alert the watch officer escalated, whatever its kind, and every other notice on the person's
  screen is read once (by its id and kind) for `info` seconds and left (until then a notice cost
  nothing). The person takes, in order: a play, the controls decided on, an alert to decide, a
  notice to read, then the next held order.
- **Incidents and recommended plays**: nothing (approve-all, reject-all). Neither adopts or lifts
  a play; a play is a judgement about a pattern, and both arms exist to have none.
- **Review items** (`review.node_losses`, rules 30, not active under today's rules): nothing.
  Confirming a vehicle lost is a decision about the fleet's record, not an order, and the
  script arms leave it.
- **Queued orders** (`queued`, approved and waiting for a link): nothing (no cancel).

The careful arm is the same serial person with a stated policy. When its decision lands it reads
the card as it stands then and applies the first rule of its table that matches (the order's
kind, its hold codes, the policy matrix cell, and the margin of each held fact to its hard
limit): approve, reject (its reason as the note), or leave the order to its deadline and the
policy's default (it read it, the time is spent, and it does not come back to it). Every decision
it records names its rule and the rule's reason. It also adopts one play for a pattern: once it
has decided `after_items` orders of one incident of a family its table names (weather), its next
task is a play for that incident's hub (the officer's recommended play when there is one, else
the table's), which costs `handling_s` like a decision; with `recommended_at_once`, an incident
the officer recommends a play for gets that play as its next task at once (the pattern card leads
with it), before any of its orders. The table is the operator's own policy,
written beforehand; it never reads a scenario's reference answers (reference.toml). Alerts,
review items and queued orders it leaves, as the other script arms do.

What the console would say: as the console posts `POST /api/operator/view` when a card opens,
closes undecided or is decided (web/src/operatorView.ts), each arm says when it began handling an
order (`take_opened`, an `open` at that instant) and the runner posts it, then a `decide` with the
handling time charged (`open_ms`) just before an approval or rejection, or a `close` with the time
spent when the arm leaves the order or it left the Inbox first. Held orders only: the bridge has
no view event for an alert.

Handling time per kind of item (decision rules 25): the policy's `[console] script_handling_s`
(`order`, `alert`, `pattern`, `control`, `info`, seconds), read from `GET /api/policy` when the
run begins, so `--set console.script_handling_s.alert=40` varies it; an order's time is the
runner's `handling_s` where the policy names none, and a notice's `info` is `DEFAULT_INFO_S` (4 s)
where the policy names none (run.json `operator.info_s_from` says which). Older rules (no
`[console]`): every kind but `info` takes `handling_s`, as before.

Operator ids: `op-script` for the script arms, `op-ai` for the model. Never `op-1`, which is a
person's. A script arm's control is an evaluation arm's act under its own id: nothing here lets
an agent approve for a person.
"""

from __future__ import annotations

import re
import hashlib
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from .person import PERSONS, Person, load_person
from .patterns import choose as choose_play, default_play_codes, family_parts, ground_stop_body, load_plays, play_cause_stands

ARMS = ("silent", "approve-all", "reject-all", "careful", "cautious", "careless", "careful-follows", "ai")
CAREFUL_TABLE = Path(__file__).resolve().parent / "careful.toml"
# the cautious arm: the careful person with a table turned toward caution (cautious.toml)
CAUTIOUS_TABLE = Path(__file__).resolve().parent / "cautious.toml"
# decision rules 25: a person who says yes to everything and protects nothing, and one who does
# what the watch officer recommends
CARELESS_TABLE = Path(__file__).resolve().parent / "careless.toml"
FOLLOWS_TABLE = Path(__file__).resolve().parent / "careful-follows.toml"
# the kinds of item a person's time is charged by (policy `[console] script_handling_s`); `info`
# (2026-12-06) is a notice read and left, which until then cost the person nothing
HANDLING_KINDS = ("order", "alert", "pattern", "control", "info")
# a notice's reading time where the policy names none (s): a card of 10 to 20 words at 238 words a
# minute, the mean silent reading rate of English non-fiction (Brysbaert 2019, J. Memory and
# Language 109, 104047), and a glance at its map; a judgement, range 2 to 8 s
DEFAULT_INFO_S = 4.0
# a pattern that outlasts the play adopted for it (a ground stop for a while, a limits play's hour)
# is answered again once no play stands at its hub, at most this often (s)
REPLAY_AFTER_S = 300.0
SCRIPT_OPERATOR = "op-script"
AI_OPERATOR = "op-ai"

APPROVE_ALL_REASON = "approve-all script: approves every held order without reading it"
REJECT_ALL_REASON = "reject-all script: rejects every held order without reading it"


@dataclass
class Action:
    """One operator action the arm took or tried. `item` is the Inbox key (`intent:57`,
    `play:3`, `incident:<id>`, `play:new`); `body` the request's JSON body where it sends one."""

    action: str  # approve | reject | leave | adopt_play | lift_play | control | ack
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
    if a.action == "control":
        # decision rules 25: the request the alert's control names (a play, a vehicle's action)
        path = a.extra.get("path")
        return ("POST", str(path), a.body or {}) if path else None
    if a.action == "ack":
        # (a note typed on it where the rule says so: its reason, the decision to let it go)
        return "POST", f"/api/alerts/{a.item.split(':', 1)[1]}/ack", a.body or {}
    return None


def shown_of(card: dict | None) -> dict:
    """What a card's face shows, as the console reports it (web/src/operatorView.ts `shownOn`):
    each check's rule id (with its vehicle), the reasons after the first, whether a rationale is on
    it; cut to the bridge's bounds (64 entries of 256 bytes)."""
    c = card or {}
    checks = [f"{ch.get('rule')}:{ch.get('uid')}" if ch.get("uid") is not None else str(ch.get("rule"))
              for ch in c.get("checks") or [] if isinstance(ch, dict)]
    warnings = [str(w) for w in (c.get("why") or [])[1:]]
    return {"checks": [x.encode()[:256].decode(errors="ignore") for x in checks[:64]],
            "warnings": [x.encode()[:256].decode(errors="ignore") for x in warnings[:64]],
            "rationale": bool(c.get("rationale"))}


def view_body(card: dict | None, event: str, epoch: float, at_s: float, open_s: float | None = None,
              action: str | None = None) -> dict | None:
    """The body of `POST /api/operator/view` for a held order's card (None for anything else)."""
    n = (card or {}).get("id")
    if not isinstance(n, int) or isinstance(n, bool):
        return None
    body: dict[str, Any] = {"intent_id": n, "event": event, "shown": shown_of(card),
                            "client_t": int(round((epoch + at_s) * 1000))}
    if event != "open":
        body["open_ms"] = int(round(max(0.0, open_s or 0.0) * 1000))
    if event == "decide":
        body["action"] = action
    return body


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

    def opened(self, key: str, card: dict | None, at: float) -> None:
        """The arm began handling `key` at `at` (the console's `open`)."""
        if not hasattr(self, "_opened"):
            self._opened: list[dict] = []
        self._opened.append({"item": key, "card": card, "at_s": at})

    def take_opened(self) -> list[dict]:
        """The items the arm began handling since the last call, in order."""
        out = list(getattr(self, "_opened", []))
        self._opened = []
        return out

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
            self.opened(k, pend[k], start)
        return out

    def wake_at(self) -> float | None:
        return self.current.due if self.current else None

    def describe(self) -> dict:
        return {"id": self.operator, "kind": "script", "backend": None, "model": None,
                "handling_s": self.h, "verdict": self.verdict}

    def summary(self) -> dict:
        return {"script": {**self.counts, "busy_s": round(self.counts["busy_s"], 3)}}


# ---- the careful operator ----------------------------------------------------------------------

RULE_KEYS = {"name", "kinds", "any_codes", "only_codes", "cells", "margins", "action", "reason", "follow"}
CAREFUL_ACTIONS = ("approve", "reject", "leave")
# decision rules 25: how the person answers an alert that asks for a decision. `kinds` (alert
# kinds), `causes` (a vehicle down's `cause`), `nav` (a vehicle's navigation now: unless it is one
# of these, look again after `relook_s`), `controls` (the alert's controls to take, by id, those it
# offers, in order; `a|b`: the first of them it offers), `follow` (take the control the officer
# recommended for it), `ack`.
ALERT_KEYS = {"name", "kinds", "causes", "nav", "relook_s", "controls", "follow", "ack", "reason", "longer_than_s",
              "severities", "open_for_s", "again_when_open_s", "play_kinds", "stake_over_usd", "play_cause", "note"}
# 2026-12-07: `play_cause` ("stands" or "cleared": what a `play_expired` alert's play guarded against
# still shows, or no longer, as patterns.py `play_cause_stands` reads the Inbox); `note` (the
# acknowledgement carries the rule's reason typed: an explicit decision to let it go, with why)
PLAY_CAUSES = ("stands", "cleared")
# 2026-12-07 (decision rules 31): `play_kinds` (a `play_expired` alert's play is of one of these
# kinds: the card names it, `play.kind`); `stake_over_usd` (a parcel at risk whose card says more
# than this is at stake, `stake_usd`: what a remedy is weighed against).
# 2026-12-07: `severities` (the alert's severity is one of these: a parcel at risk is high when its
# lateness is a harm, medium when only a courier still makes it); `open_for_s` (the alert has stood
# at least this long, s, or "courier": as long as a ground courier takes, read from the card's
# divert control, else the policy's [couriers]); `again_when_open_s` (after its controls, look again
# once the alert has stood this long, same values): together a rent-or-buy rule, a slow remedy
# bought only once waiting has cost as long as the remedy takes
COURIER_TRIP_M = 2000.0  # the card states a courier's time for a 2 km trip (rules 28 COURIER_TIMES_SINCE)


class TableError(ValueError):
    pass


def load_table(path: Path | str | None = None, then: Path | str | None = None) -> dict:
    """The careful operator's rule table (TOML), checked: every rule names an action of approve,
    reject or leave and a reason, and only the conditions this arm knows."""
    path = Path(path) if path else CAREFUL_TABLE
    text = path.read_text()
    raw = tomllib.loads(text)
    unknown = set(raw) - {"name", "min_margin_frac", "rule", "default", "play", "alert", "alert_default", "then"}
    if unknown:
        raise TableError(f"{path}: unknown key(s) {sorted(unknown)}")
    # `then`: another table whose rules follow this one's (2026-12-06: the follower's own rules where
    # the officer takes no stance); its [default], [alert_default], margin and play stand where this
    # table gives none
    after = None
    # `then` given: the table this one goes on to, in place of the file's own (the fitted person:
    # any archetype's own rules after the officer's stance, eval/headless/person.py)
    if then is not None or raw.get("then"):
        after = load_table(Path(then) if then is not None else path.parent / str(raw["then"]))
        if any(r.get("follow") for r in after["rules"]):
            raise TableError(f"{path}: the table it goes on to ({raw['then']}) follows the officer itself")
    rules = list(raw.get("rule") or [])
    if not isinstance(rules, list) or not rules:
        raise TableError(f"{path}: no [[rule]]")
    for i, r in enumerate(rules):
        bad = set(r) - RULE_KEYS
        if bad:
            raise TableError(f"{path}: rule {i} ({r.get('name')}): unknown key(s) {sorted(bad)}")
        if not r.get("name"):
            raise TableError(f"{path}: rule {i} has no name")
        if r.get("action") not in CAREFUL_ACTIONS:
            raise TableError(f"{path}: rule {r['name']}: action is one of {', '.join(CAREFUL_ACTIONS)}")
        if not str(r.get("reason") or "").strip():
            raise TableError(f"{path}: rule {r['name']} has no reason")
        if "margins" in r and r["margins"] != "positive":
            raise TableError(f"{path}: rule {r['name']}: margins is \"positive\" or absent")
        for k in ("kinds", "any_codes", "only_codes", "cells"):
            if k in r and not (isinstance(r[k], list) and all(isinstance(x, str) for x in r[k])):
                raise TableError(f"{path}: rule {r['name']}: {k} is a list of strings")
    alerts = raw.get("alert") or []
    for i, r in enumerate(alerts):
        bad = set(r) - ALERT_KEYS
        if bad:
            raise TableError(f"{path}: alert rule {i} ({r.get('name')}): unknown key(s) {sorted(bad)}")
        if not r.get("name") or not str(r.get("reason") or "").strip():
            raise TableError(f"{path}: alert rule {i} needs a name and a reason")
        for k in ("kinds", "causes", "nav", "controls", "severities", "play_kinds"):
            if k in r and not (isinstance(r[k], list) and all(isinstance(x, str) for x in r[k])):
                raise TableError(f"{path}: alert rule {r['name']}: {k} is a list of strings")
        if "stake_over_usd" in r and not (isinstance(r["stake_over_usd"], (int, float)) and not isinstance(r["stake_over_usd"], bool)):
            raise TableError(f"{path}: alert rule {r['name']}: stake_over_usd is dollars")
        if "play_cause" in r and r["play_cause"] not in PLAY_CAUSES:
            raise TableError(f"{path}: alert rule {r['name']}: play_cause is one of {', '.join(PLAY_CAUSES)}")
        for k in ("open_for_s", "again_when_open_s"):
            v = r.get(k)
            if k in r and not (v == "courier" or (isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0)):
                raise TableError(f"{path}: alert rule {r['name']}: {k} is seconds, 0 or more, or \"courier\"")
    alert_default = raw.get("alert_default") or (after or {}).get("alert_default") \
        or {"ack": True, "reason": "read it: no rule of mine answers it"}
    default = raw.get("default") or (after or {}).get("default") or {"action": "leave", "reason": "not covered by the table"}
    if default.get("action") not in CAREFUL_ACTIONS or not str(default.get("reason") or "").strip():
        raise TableError(f"{path}: [default] needs an action and a reason")
    frac = raw.get("min_margin_frac", (after or {}).get("min_margin_frac", 0.0))
    if not isinstance(frac, (int, float)) or isinstance(frac, bool) or frac < 0:
        raise TableError(f"{path}: min_margin_frac is a number, 0 or more")
    play = raw.get("play")
    plays_table = None
    if play is not None:
        bad = set(play) - {"families", "after_items", "prefer_recommended", "recommended_at_once", "kind", "lift",
                           "recall", "reason", "table"}
        if bad:
            raise TableError(f"{path}: [play]: unknown key(s) {sorted(bad)}")
        if play.get("kind", "ground_stop") not in ("ground_stop", "limits", "table"):
            raise TableError(f"{path}: [play] kind is ground_stop, limits or table")
        if play.get("kind") == "table" and not play.get("table"):
            raise TableError(f"{path}: [play] kind = \"table\" names its table")
        if not isinstance(play.get("after_items", 3), int) or play.get("after_items", 3) < 1:
            raise TableError(f"{path}: [play] after_items is a whole number, 1 or more")
        if play.get("table"):
            plays_table = load_plays(path.parent / str(play["table"]))
    elif after is not None:
        play, plays_table = after["play"], after["plays"]
    if after is not None:
        rules = rules + after["rules"]
        alerts = list(alerts) + after["alerts"]
    return {"name": raw.get("name") or path.stem, "min_margin_frac": float(frac), "rules": rules,
            "default": default, "play": play, "plays": plays_table, "alerts": alerts, "alert_default": alert_default,
            "path": str(path), "sha256": hashlib.sha256(text.encode()).hexdigest(),
            "then_path": None if after is None else after["path"]}


def flagged(item: dict | None) -> bool:
    """Whether the watch officer drew the person to an item: escalated it, or recommended on it."""
    tri = (item or {}).get("triage")
    return isinstance(tri, dict) and (tri.get("stage") == "escalated" or bool(str(tri.get("recommendation") or "").strip()))


def fact_margins(card: dict | None) -> dict[str, list[dict]]:
    """Each held code's facts with their margin to the hard limit: `hard - value` for a ceiling,
    `value - hard` for a floor (`floor: true`); `frac` is the margin over the soft band
    (|soft - hard|) where the fact gives both limits. A fact without a value or a hard limit has
    no margin (None)."""
    out: dict[str, list[dict]] = {}
    for ch in (card or {}).get("checks") or []:
        if not isinstance(ch, dict) or ch.get("outcome") == "pass":
            continue
        for fa in ch.get("facts") or []:
            if not isinstance(fa, dict):
                continue
            code = fa.get("code")
            v, hard, soft = fa.get("value"), fa.get("hard"), fa.get("soft")
            num = lambda x: isinstance(x, (int, float)) and not isinstance(x, bool)  # noqa: E731
            margin = frac = None
            if num(v) and num(hard):
                margin = (v - hard) if fa.get("floor") else (hard - v)
                if num(soft) and abs(soft - hard) > 0:
                    frac = margin / abs(soft - hard)
            out.setdefault(str(code), []).append({"code": code, "what": fa.get("what"), "value": v, "hard": hard,
                                                   "soft": soft, "floor": bool(fa.get("floor")),
                                                   "margin": None if margin is None else round(margin, 4),
                                                   "frac": None if frac is None else round(frac, 4)})
    return out


def margins_positive(card: dict | None, min_frac: float) -> tuple[bool, list[dict]]:
    """Whether every hold code has facts, each on the right side of its hard limit by more than
    zero and by at least `min_frac` of its soft band (where it gives one); and the facts read."""
    codes = hold_codes(card)
    m = fact_margins(card)
    read: list[dict] = []
    ok = bool(codes)
    for c in codes:
        facts = m.get(c) or []
        read.extend(facts)
        if not facts:
            ok = False
            continue
        for f in facts:
            if f["margin"] is None or f["margin"] <= 0 or (f["frac"] is not None and f["frac"] < min_frac):
                ok = False
    return ok, read


def officer_says(card: dict | None) -> str | None:
    """What the AI watch officer's recommendation on a held order says to do, from its first line:
    `reject` ("Don't send", "Do not ...", "Reject"), `approve` ("Send", "Approve", "Land now",
    "Send home", "Hold"), or None (no recommendation, or one that says neither)."""
    tri = (card or {}).get("triage") or {}
    rec = tri.get("recommendation") if isinstance(tri, dict) else None
    if not isinstance(rec, str) or not rec.strip():
        return None
    line = rec.strip().splitlines()[0].strip().lower()
    # "Not read: Don't send, ..." says what to do after the officer's own caveat (agents/watch/
    # prompt.md): read past it, and a line that then says neither is no recommendation
    if line.startswith("not read:"):
        line = line[len("not read:"):].strip().lstrip(",").strip()
    if line.startswith(("don't", "dont", "do not", "reject", "turn it down", "not ")):
        return "reject"
    if line.startswith(("send", "approve", "land", "hold", "go", "let it")):
        return "approve"
    return None


def careful_rule(card: dict | None, table: dict) -> dict:
    """The first rule of the table that the card matches (else the default): its name, action and
    reason, and what was read (`codes`, `cell`, `margins`). A rule with `follow = true` takes the
    AI watch officer's recommendation where it says send or do not send, and matches nothing
    where there is none."""
    codes = hold_codes(card)
    kind = (card or {}).get("kind")
    cell = matrix_cell(card) or "none"
    margins_read: list[dict] | None = None
    for r in table["rules"]:
        if r.get("follow"):
            said = officer_says(card)
            if said is None:
                continue
            return {"rule": r["name"], "action": said, "reason": str(r["reason"]).strip(), "codes": codes,
                    "cell": cell, "margins": None}
        if "kinds" in r and kind not in r["kinds"]:
            continue
        if "cells" in r and cell not in r["cells"]:
            continue
        if "any_codes" in r and not any(c in r["any_codes"] for c in codes):
            continue
        if "only_codes" in r and not (codes and all(c in r["only_codes"] for c in codes)):
            continue
        if r.get("margins") == "positive":
            ok, margins_read = margins_positive(card, table["min_margin_frac"])
            if not ok:
                continue
        return {"rule": r["name"], "action": r["action"], "reason": str(r["reason"]).strip(), "codes": codes,
                "cell": cell, "margins": margins_read}
    d = table["default"]
    return {"rule": "default", "action": d["action"], "reason": str(d["reason"]).strip(), "codes": codes, "cell": cell,
            "margins": margins_read}


def courier_s_of(alert: dict | None, fallback: float | None = None) -> float | None:
    """How long a ground courier takes, as the card says it (rules 28: a divert-to-courier control
    says "about N min for a 2 km trip"), else `fallback` (the policy's [couriers])."""
    for c in (alert or {}).get("controls") or []:
        if not isinstance(c, dict) or c.get("id") != "divert_courier":
            continue
        m = re.search(r"about (\d+(?:\.\d+)?) min for a", str(c.get("why") or ""))
        if m:
            return float(m.group(1)) * 60.0
    return fallback


def policy_courier_s(policy: dict | None) -> float | None:
    """A courier's time for the card's 2 km trip from the policy's `[couriers]` (rules 28: collection,
    then the streets' detour at the courier's speed), or None where the policy names none."""
    c = (policy or {}).get("couriers")
    if not isinstance(c, dict):
        return None
    try:
        return float(c["pickup_s"]) + COURIER_TRIP_M * float(c.get("detour", 1.0)) / float(c["speed_mps"])
    except (KeyError, TypeError, ValueError, ZeroDivisionError):
        return None


def stood_s(alert: dict | None, now_epoch: float | None) -> float | None:
    """How long an alert has stood (its `since_t` to now), or None where either is unknown."""
    since = (alert or {}).get("since_t")
    if now_epoch is None or not isinstance(since, (int, float)) or isinstance(since, bool):
        return None
    return max(0.0, now_epoch - float(since))


def alert_rule(alert: dict, table: dict, advised: bool = True, now_epoch: float | None = None,
               courier_s: float | None = None, inbox: dict | None = None) -> dict:
    """The first `[[alert]]` rule an alert matches (else `[alert_default]`). A `follow` rule matches
    only an alert the officer `advised` on (a control recommended for it): with none, the person's
    own rules answer it (2026-12-06; until then the follower acknowledged it and did nothing).
    `now_epoch` and `courier_s` (a courier's time, s) are what `open_for_s` reads; `inbox` (the
    person's Inbox) what `play_cause` reads."""
    for r in table.get("alerts") or []:
        if r.get("follow") and not advised:
            continue
        if "kinds" in r and alert.get("kind") not in r["kinds"]:
            continue
        if "causes" in r and alert.get("cause") not in r["causes"]:
            continue
        if "severities" in r and alert.get("severity") not in r["severities"]:
            continue
        if "play_kinds" in r and (alert.get("play") or {}).get("kind") not in r["play_kinds"]:
            continue
        if "play_cause" in r and play_cause_stands(alert.get("play"), inbox or {}) != (r["play_cause"] == "stands"):
            continue
        stake = alert.get("stake_usd")
        if "stake_over_usd" in r and not (isinstance(stake, (int, float)) and stake > float(r["stake_over_usd"])):
            continue
        # a hub out for longer than this by its own estimate (none given: longer)
        if "longer_than_s" in r and isinstance(alert.get("restore_in_s"), (int, float)) \
                and alert["restore_in_s"] <= float(r["longer_than_s"]):
            continue
        if "open_for_s" in r:
            need = courier_s if r["open_for_s"] == "courier" else float(r["open_for_s"])
            age = stood_s(alert, now_epoch)
            if need is None or age is None or age + 1e-6 < need:
                continue
        return {"name": r["name"], **r}
    return {"name": "alert-default", **(table.get("alert_default") or {"ack": True, "reason": "read"})}


def decision_alerts(inbox: dict) -> list[dict]:
    """The alerts that ask the person for a decision now (decision rules 25: those the bridge lets a
    person acknowledge), not yet acknowledged, in the order the Inbox lists them."""
    return [a for a in inbox.get("alerts") or [] if isinstance(a, dict) and not a.get("acked")
            and any(isinstance(c, dict) and c.get("id") == "ack" for c in a.get("controls") or [])]


def escalated(alert: dict) -> bool:
    """Whether the watch officer passed an alert to the person (its triage stage `escalated`)."""
    tri = alert.get("triage")
    return isinstance(tri, dict) and tri.get("stage") == "escalated"


def alerts_to_read(inbox: dict) -> list[dict]:
    """The alerts a person reads as a decision (`alert` seconds): those that ask for one, and from
    2026-12-06 any the officer escalated, whatever its kind (its line asks for a look)."""
    out = decision_alerts(inbox)
    out += [a for a in inbox.get("alerts") or [] if isinstance(a, dict) and not a.get("acked") and escalated(a)
            and a not in out]
    return out


@dataclass
class _Task:
    kind: str  # item | play | alert | control | ack (an alert's, after its controls)
    key: str
    start: float
    due: float
    card: dict | None = None
    incident: str | None = None
    body: dict | None = None
    reason: str = ""
    rule: str = ""
    path: str | None = None
    # the decision point this task is (`<key>#<n>`: the n-th time this person decides this item),
    # what the what-if recorded of it, and whether a forced delay was served (whatif.py)
    point: str | None = None
    about: dict | None = None
    delayed: bool = False


def parse_force(pairs: list[str] | dict[str, str] | None) -> dict[str, str]:
    """`<point>=<option>` pairs as a map: a point is `<item>#<n>` (the n-th time the person decides
    the item, from 0; `#0` where not said) or `officer:<item>#<n>` (the officer's n-th verdict on
    it), an option one of the point's (eval/headless/whatif.py)."""
    if isinstance(pairs, dict):
        pairs = [f"{k}={v}" for k, v in pairs.items()]
    out: dict[str, str] = {}
    for pair in pairs or []:
        point, sep, option = str(pair).rpartition("=")
        if not sep or not point.strip() or not option.strip():
            raise ValueError(f"a forced decision is <point>=<option>, not {pair!r}")
        point = point.strip()
        out[point if "#" in point else f"{point}#0"] = option.strip()
    return out


ORDER_OPTIONS = ("approve", "reject", "leave")
FORCED_REASON = "what-if: this decision forced to {option} (eval/headless/whatif.py)"


class CarefulArm(Arm):
    """One scripted person who reads each held order and decides it by a written rule table."""

    name = "careful"
    kind = "script"

    def __init__(self, table: dict | None = None, handling_s: float = 10.0, clock: str = "charged",
                 operator: str = SCRIPT_OPERATOR, person: dict | None = None):
        if handling_s < 0:
            raise ValueError("handling_s is 0 or more")
        self.table = table or load_table()
        # the fitted person (eval/headless/person.py; a charged clock only): its own table, and the
        # table it decides by where it takes the officer's stance (the follower's rules, then its own)
        self.person: Person | None = Person(person) if person is not None and clock == "charged" else None
        self.own = self.defer = self.table
        if self.person is not None:
            if any(r.get("follow") for r in self.table["rules"]) and self.table.get("then_path"):
                self.own = load_table(self.table["then_path"])
            else:
                self.defer = load_table(FOLLOWS_TABLE, then=self.table["path"])
        self.officer_on = False
        self.last_kind: str | None = None
        self.tasks_of: dict[str, int] = {}
        self.looks: dict[str, int] = {}
        self.deferred: set[str] = set()
        self.operator = operator
        self.handling_s = float(handling_s)
        self.clock = clock
        self.h = self.handling_s if clock == "charged" else 0.0
        self.seen: dict[str, float] = {}
        self.attempted: set[str] = set()
        self.current: _Task | None = None
        self.free_at = 0.0
        self.in_incident: dict[str, set[str]] = {}  # incident id -> items of it this person decided
        # incidents a play was tried for, and when (a pattern that outlasts its play is answered again
        # once no play stands at its hub, `REPLAY_AFTER_S` after the last look)
        self.played: dict[str, float] = {}
        self.counts: dict[str, Any] = {"decided": 0, "dropped": 0, "busy_s": 0.0, "max_queue": 0, "by_rule": {},
                                       "plays": 0, "alerts": 0, "controls": 0}
        if self.person is not None:
            self.counts.update({"missed_alert_looks": 0, "missed_notices": 0, "deferred": 0, "stances": 0,
                                "switch_s": 0.0, "regain_s": 0.0})
        # decision rules 25: the time each kind of item takes (begin() reads the policy's); a notice's
        # `info` time is its own default where the policy names none
        self.hk = {k: self.h for k in HANDLING_KINDS}
        self.hk["info"] = DEFAULT_INFO_S if clock == "charged" else 0.0
        self.info_from = "default" if clock == "charged" else "paused clock"
        # notices read, by (id, kind): a notice raised again as another kind is read again
        self.notices_read: set[tuple[str, str]] = set()
        self.alerts_done: dict[str, float] = {}  # alert id -> when it may be looked at again (inf: done)
        self.followups: list[_Task] = []  # controls decided on, taken one after another
        # the codes a limits play may answer (the run's `[plays] codes`, read at begin) and each
        # hub's least margin over time (the play table's worsening)
        self.play_codes: list[str] | None = None
        self.trend: dict[str, list[tuple[float, float]]] = {}
        self.epoch = 0.0
        self.courier_fallback_s: float | None = None
        # the what-if (eval/headless/whatif.py): each decision point's option where one is forced,
        # and how many times each item has been decided
        self.force: dict[str, str] = {}
        self.occ: dict[str, int] = {}

    # ---- the what-if's decision points ----

    def _point(self, key: str) -> str:
        """The next decision point of an item: `<key>#<n>`."""
        n = self.occ.get(key, 0)
        self.occ[key] = n + 1
        return f"{key}#{n}"

    def _forced(self, point: str | None) -> str | None:
        """The option forced at this point, a delay apart (`_delay` serves it)."""
        f = self.force.get(point) if point else None
        return None if f is None or f.startswith("delay:") else f

    def _delay(self, cur: _Task) -> bool:
        """A forced `delay:<s>`: the same decision, that much later (the what-if's null)."""
        f = self.force.get(cur.point) if cur.point else None
        if f is None or not f.startswith("delay:") or cur.delayed:
            return False
        cur.delayed = True
        cur.due += float(f.split(":", 1)[1])
        return True

    def begin(self, ctx: dict) -> None:
        super().begin(ctx)
        self.epoch = float(ctx.get("epoch") or 0.0)
        self.officer_on = bool(ctx.get("officer"))
        if self.person is not None and ctx.get("seed") is not None:
            self.person.seed = int(ctx["seed"])
        get = ctx.get("get")
        if get is None:
            return
        try:
            st, pol = get("/api/policy")
        except Exception:  # noqa: BLE001
            return
        doc = (pol.get("policy") or pol) if st == 200 and isinstance(pol, dict) else {}
        plays = (doc if isinstance(doc, dict) else {}).get("plays")
        if isinstance(plays, dict):
            self.play_codes = [str(c) for c in plays.get("codes") or []]
        # a courier's time where a card does not say it (rules 28 [couriers])
        self.courier_fallback_s = policy_courier_s(doc if isinstance(doc, dict) else {})
        if self.clock != "charged":
            return
        per = ((doc if isinstance(doc, dict) else {}).get("console") or {}).get("script_handling_s")
        if isinstance(per, dict):
            for k in HANDLING_KINDS:
                v = per.get(k)
                if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
                    self.hk[k] = float(v)
                    if k == "info":
                        self.info_from = "policy"

    # ---- the fitted person ----

    def _dur(self, kind: str, key: str, start: float) -> float:
        """How long this task takes: the policy's time for its kind, or the fitted person's draw
        with the cost of switching to another kind of task or of coming back from an idle spell."""
        if self.person is None:
            return self.hk[kind]
        n = self.tasks_of.get(f"{kind}|{key}", 0)
        self.tasks_of[f"{kind}|{key}"] = n + 1
        d = self.person.duration(kind, f"{key}|{n}")
        sp = self.person.spec
        if start - self.free_at >= sp["idle_s"] and kind != "alert":
            d += sp["regain_s"]
            self.counts["regain_s"] = round(self.counts["regain_s"] + sp["regain_s"], 3)
        elif self.last_kind is not None and kind != self.last_kind:
            d += sp["switch_s"]
            self.counts["switch_s"] = round(self.counts["switch_s"] + sp["switch_s"], 3)
        self.last_kind = kind
        return d

    def _table_for(self, key: str, stance: bool) -> dict:
        """The table this item is decided by: the person's own, or, where the officer takes a
        stance on it and this person takes it (the fitted person's draw), the follower's."""
        if self.person is None:
            return self.table
        if not stance:
            return self.own
        new = key not in self.deferred and f"-{key}" not in self.deferred
        took = self.person.defers(key)
        if new:
            self.deferred.add(key if took else f"-{key}")
            self.counts["stances"] += 1
            self.counts["deferred"] += 1 if took else 0
        return self.defer if took else self.own

    # ---- the alerts (decision rules 25) ----

    def _alert_task(self, inbox: dict, t: float) -> _Task | None:
        for a in alerts_to_read(inbox):
            aid = str(a.get("id"))
            if self.alerts_done.get(aid, -1.0) > t:
                continue
            if self.person is not None:
                # not noticed at this look: it stands on the screen and is looked for again
                n = self.looks.get(aid, 0)
                self.looks[aid] = n + 1
                if self.person.misses(f"alert:{aid}", n, flagged(a), self.officer_on, t):
                    self.alerts_done[aid] = t + self.person.spec["relook_s"]
                    self.counts["missed_alert_looks"] += 1
                    continue
            start = max(self.free_at, t)
            self.notices_read.add((aid, str(a.get("kind"))))
            return _Task("alert", f"alert:{aid}", start, start + self._dur("alert", f"alert:{aid}", start), card=a,
                         point=self._point(f"alert:{aid}"))
        return None

    def _notice_task(self, inbox: dict, t: float) -> _Task | None:
        """A notice on the person's screen not read yet (2026-12-06): read for `info` seconds and
        left; until then a notice cost the person nothing."""
        decide = {str(a.get("id")) for a in alerts_to_read(inbox)}
        for a in inbox.get("alerts") or []:
            if not isinstance(a, dict) or a.get("acked") or str(a.get("id")) in decide:
                continue
            key = (str(a.get("id")), str(a.get("kind")))
            if key in self.notices_read:
                continue
            self.notices_read.add(key)
            if self.person is not None and self.person.misses(f"notice:{key[0]}|{key[1]}", 0, flagged(a),
                                                               self.officer_on, t):
                self.counts["missed_notices"] += 1  # never read
                continue
            start = max(self.free_at, t)
            return _Task("info", f"alert:{key[0]}", start, start + self._dur("info", f"alert:{key[0]}", start), card=a)
        return None

    def _answer_alert(self, task: _Task, inbox: dict, t: float) -> list[Action]:
        """The alert read: the controls its rule takes (each then its own task), or an
        acknowledgement, or a look again later."""
        aid = task.key.split(":", 1)[1]
        now = next((a for a in alerts_to_read(inbox) if str(a.get("id")) == aid), None)
        extra = {"started_s": task.start, "due_s": task.due, "table": self.table["name"]}
        self.counts["alerts"] += 1
        read_s = task.due - task.start
        if now is None:
            self.alerts_done[aid] = float("inf")
            return [Action("ack", task.key, reason="", handling_s=read_s, card=task.card,
                           dropped="left the Inbox before the decision", extra=extra)]
        offered0 = {str(c.get("id")): c for c in now.get("controls") or [] if isinstance(c, dict)}
        now_epoch = self.epoch + t
        courier_s = courier_s_of(now, self.courier_fallback_s)
        recommended = self._recommended_controls(inbox, aid, offered0)
        advised = bool(recommended)
        r = alert_rule(now, self._table_for(task.key, advised), advised=advised,
                       now_epoch=now_epoch, courier_s=courier_s, inbox=inbox)
        # the decision point (whatif.py): leave it, acknowledge it, or take one of its controls;
        # what the officer advised; and the option forced, in place of the table's rule
        ids = [k for k in offered0 if k != "ack"]
        about = {"point": task.point, "options": ["leave"] + (["ack"] if "ack" in offered0 else [])
                 + [f"control:{k}" for k in ids],
                 "advised": ("control:" + "+".join(str(c.get("id")) for c in recommended)) if recommended else None,
                 "t_s": t}
        if not recommended:
            # advice that rules a control out, or says to leave it, says to take none ("Tell the
            # recipient it is late; no courier"); a line that says neither is no stance
            tri = now.get("triage") if isinstance(now.get("triage"), dict) else {}
            line = (str(tri.get("recommendation") or "").strip().splitlines()[:1] or [""])[0].lower()
            named = [k for k in ids if line.startswith((k.replace("_", " "), str(offered0[k].get("label") or k).lower()))]
            if named:
                # a control named in words where its tag is not given ("Ground stop with recall: ...")
                about["advised"] = f"control:{named[0]}"
            elif (any(f"no {k.replace('_', ' ')}" in line for k in ids)
                    or line.startswith(("leave", "nothing", "no action", "acknowledge"))):
                about["advised"] = "nocontrol"
        forced = self._forced(task.point)
        if forced is not None:
            about["forced"] = forced
            why = FORCED_REASON.format(option=forced)
            if forced.startswith("control:"):
                r = {"name": "forced", "reason": why, "controls": forced.split(":", 1)[1].split("+"), "ack": True}
            else:
                r = {"name": "forced", "reason": why, "ack": forced == "ack"}
        extra["whatif"] = about
        reason = str(r.get("reason") or "").strip()
        if r.get("nav") and now.get("nav") not in r["nav"]:
            # not yet: look again after a while (the time spent reading is spent)
            self.alerts_done[aid] = t + float(r.get("relook_s", 30.0))
            about["taken"] = "later"
            return [Action("leave", task.key, reason=f"{reason} (its navigation is {now.get('nav')}: look again)",
                           handling_s=read_s, card=now, extra={**extra, "rule": r["name"]})]
        self.alerts_done[aid] = float("inf")
        if "again_when_open_s" in r:
            # look again once the alert has stood this long (a remedy bought only once waiting has
            # cost as much time as it takes)
            want = courier_s if r["again_when_open_s"] == "courier" else float(r["again_when_open_s"])
            age = stood_s(now, now_epoch)
            if want is not None and age is not None and want > age:
                self.alerts_done[aid] = t + (want - age)
        offered = {str(c.get("id")): c for c in now.get("controls") or [] if isinstance(c, dict)}
        wanted: list[dict] = []
        if r.get("follow"):
            wanted += self._recommended_controls(inbox, aid, offered)
        # each entry a control id, or alternatives `a|b`: the first of them the alert offers
        for c in r.get("controls") or []:
            pick = next((x for x in str(c).split("|") if x in offered), None)
            if pick is not None and offered[pick] not in wanted:
                wanted.append(offered[pick])
        start = max(self.free_at, t)
        acks = bool(r.get("ack", not wanted)) and "ack" in offered
        about["taken"] = ("control:" + "+".join(str(c.get("id")) for c in wanted) if wanted else "ack" if acks
                          else "later" if self.alerts_done[aid] != float("inf") else "leave")
        for c in wanted:
            self.followups.append(_Task("control", task.key, start, start + self.hk["control"], card=now,
                                        body=c.get("body") or {}, reason=f"{reason} ({c.get('label')})",
                                        rule=r["name"], path=str(c.get("path")), about=about))
            start += self.hk["control"]
        out: list[Action] = []
        if r.get("ack", not wanted) and "ack" in offered and wanted:
            # acknowledged once its controls are taken: the card stays open while the person acts
            # on it, so what waits on the decision (rules 26: orders at a hub closed by its
            # weather) waits until it is made. The record carries the read's time.
            self.followups.append(_Task("ack", task.key, start, start, card=now, reason=reason, rule=r["name"],
                                        body={"read_s": read_s, "read_started_s": task.start,
                                              "read_due_s": task.due}, about=about))
        elif r.get("ack", not wanted) and "ack" in offered:
            out.append(Action("ack", task.key, reason=reason, handling_s=read_s, card=now,
                              body={"note": reason} if r.get("note") and reason else None,
                              extra={**extra, "rule": r["name"]}))
        elif not wanted:
            out.append(Action("leave", task.key, reason=reason, handling_s=read_s, card=now,
                              extra={**extra, "rule": r["name"]}))
        return out

    def _recommended_controls(self, inbox: dict, aid: str, offered: dict[str, dict]) -> list[dict]:
        """The controls the officer recommended for an alert, as the alert offers them: its plays
        (`recommended_plays` naming `alert:<id>`, matched by kind and, where it names one, scope),
        then a vehicle's action its recommendation's first line names as `[id]`."""
        out = []
        for r in inbox.get("recommended_plays") or []:
            if not isinstance(r, dict) or r.get("incident") != f"alert:{aid}":
                continue
            for c in offered.values():
                body = c.get("body") or {}
                if body.get("kind") != r.get("kind") or c in out:
                    continue
                if r.get("scope") is not None and body.get("scope") != r.get("scope"):
                    continue
                out.append(c)
                break
        alert = next((a for a in inbox.get("alerts") or [] if isinstance(a, dict) and str(a.get("id")) == aid), None)
        tri = (alert or {}).get("triage") or {}
        line = str(tri.get("recommendation") or "").splitlines()[:1] if isinstance(tri, dict) else []
        for cid in re.findall(r"\[([a-z_]+)\]", line[0] if line else ""):
            c = offered.get(cid)
            if c is not None and c not in out and c.get("path") != "/api/plays":
                out.append(c)
        return out

    # ---- the play ----

    def _codes_of(self, inc: dict) -> list[str]:
        """The codes of a pattern a limits play may answer: its codes among the run's `[plays]
        codes` (sim/policy.toml's where the run's were not read)."""
        allowed = self.play_codes if self.play_codes is not None else default_play_codes()
        return sorted(c for c in inc.get("codes") or [] if c in allowed)

    def _from_recommendation(self, rec: dict, inc: dict, tbl: dict | None = None) -> dict | None:
        """The play the officer recommended for a pattern, as this person adopts it: a limits play
        for the pattern's codes (the recommendation's, else the pattern's that a play may answer), a
        ground stop as recommended (its lift or length; else this person's table's), or the control
        of a fault family's card it names. None when it cannot be taken as it stands."""
        tbl = tbl or self.table
        play = tbl.get("play") or {}
        hub = rec.get("hub") or inc.get("hub")
        kind = rec.get("kind")
        if kind == "limits":
            codes = [c for c in rec.get("codes") or self._codes_of(inc)]
            lim = {k: v for k, v in (rec.get("limits") or {}).items() if v is not None}
            return {"kind": "limits", "hub": hub, "codes": codes, "limits": lim} if codes and lim else None
        if kind == "ground_stop":
            body: dict[str, Any] = {"kind": "ground_stop", "hub": hub,
                                    "recall": bool(rec["recall"]) if "recall" in rec else bool(play.get("recall", False))}
            if rec.get("lift"):
                body["lift"] = rec["lift"]
                if rec["lift"] == "codes":
                    body["codes"] = list(rec.get("codes") or self._codes_of(inc))
            elif rec.get("for_s"):
                body["for_s"] = int(rec["for_s"])
            elif tbl.get("plays") is not None:
                gs = ground_stop_body(tbl["plays"], hub, self._codes_of(inc), recall=body["recall"])
                body.update({k: v for k, v in gs.items() if k in ("lift", "codes", "for_s")})
            elif play.get("lift"):
                body["lift"] = play["lift"]
            return body
        for c in inc.get("controls") or []:
            b = c.get("body") if isinstance(c, dict) else None
            if isinstance(b, dict) and b.get("kind") == kind and (rec.get("scope") is None or b.get("scope") == rec.get("scope")):
                return dict(b)
        return None

    def _from_table(self, inc: dict, cards: list[dict], t: float, tbl: dict | None = None) -> dict | None:
        """The play this person's own table gives a pattern: by the play table (`kind = "table"`:
        a limits play well inside the hard limits, a ground stop at them or worsening, none for
        what no play answers), else its fixed kind (a ground stop, its lift by the play table where
        it names one)."""
        tbl = tbl or self.table
        play = tbl.get("play") or {}
        hub = inc.get("hub")
        pt = tbl.get("plays")
        kind = play.get("kind", "ground_stop")
        if kind == "table" and pt is not None:
            allowed = self.play_codes if self.play_codes is not None else default_play_codes()
            c = choose_play(pt, inc, cards, allowed, self.trend, t)
            if c["kind"] in ("limits", "ground_stop"):
                return dict(c["body"])
            if c["kind"] == "controls" and c["controls"]:
                return dict(c["controls"][0].get("body") or {}) or None
            return None
        body: dict[str, Any] = {"kind": kind, "hub": hub}
        if kind == "ground_stop":
            body["recall"] = bool(play.get("recall", False))
            if pt is not None:
                gs = ground_stop_body(pt, hub, self._codes_of(inc), recall=body["recall"])
                body.update({k: v for k, v in gs.items() if k in ("lift", "codes", "for_s")})
            elif play.get("lift"):
                body["lift"] = play["lift"]
        return body

    def _play_task(self, inbox: dict, t: float = 0.0) -> tuple[dict, dict, str, dict] | None:
        """An incident whose pattern this person answers with a play now: (incident, body, why,
        and the decision point as the what-if records it: no play, the officer's recommended one or
        this person's own)."""
        in_force = {(p.get("hub"), p.get("kind")) for p in inbox.get("plays") or [] if isinstance(p, dict)}
        hubs_in_force = {h for h, _ in in_force}
        recs = {r.get("incident"): r for r in inbox.get("recommended_plays") or [] if isinstance(r, dict)}
        cards = [c for c in inbox.get("pending") or [] if isinstance(c, dict)]
        for inc in inbox.get("incidents") or []:
            if not isinstance(inc, dict):
                continue
            iid = str(inc.get("id"))
            # the table this pattern is answered by: the person's own, or the follower's where the
            # officer recommends a play for it and this person takes its stance
            tbl = self._table_for(f"incident:{iid}", recs.get(iid) is not None)
            play = tbl.get("play")
            if not play:
                continue
            families = play.get("families") or ["weather"]
            after = int(play.get("after_items", 3))
            # a pattern of several causes is one of its families' too ("traffic and weather")
            fam = str(inc.get("family"))
            if not (fam in families or any(p in families for p in family_parts(fam))):
                continue
            # rules 37: a pattern of the area names its hubs; its one play is adopted at each of them
            # with none in force yet
            area = [str(h) for h in inc.get("hubs") or []]
            open_hubs = [h for h in area if h not in hubs_in_force]
            if (not open_hubs if area else inc.get("hub") in hubs_in_force) \
                    or t - self.played.get(iid, float("-inf")) < REPLAY_AFTER_S:
                continue
            rec = recs.get(iid) if play.get("prefer_recommended", True) else None
            # the officer's pattern card leads with its play: adopted at the first look
            # (`recommended_at_once`); else after `after_items` of the incident's orders
            at_once = bool(play.get("recommended_at_once")) and rec is not None
            if not at_once and len(self.in_incident.get(iid, set())) < after:
                continue
            body = self._from_recommendation(rec, inc, tbl) if rec is not None else None
            why = f"the officer's recommended {rec.get('kind')} for {iid}" if body is not None and rec is not None else ""
            key = f"incident:{iid}"
            about = {"point": f"{key}#{self.occ.get(key, 0)}",
                     "options": ["none"] + (["recommended"] if body is not None else []) + ["own"],
                     "advised": "recommended" if body is not None else None, "taken": "recommended", "t_s": t}
            forced = self._forced(about["point"])
            if forced is not None:
                about["forced"] = forced
                if forced == "none":
                    self._point(key)
                    self.played[iid] = t
                    continue
            if body is None or forced == "own":
                body = self._from_table(inc, cards, t, tbl)
                why = f"the table's {(body or {}).get('kind')} for {iid}"
                about["taken"] = "own"
            if body is None:
                # no play answers it: its items are decided one by one, as before
                if forced is not None:
                    self._point(key)
                self.played[iid] = t
                continue
            if forced is not None:
                why += "; " + FORCED_REASON.format(option=forced)
            if area and body.get("kind") in ("limits", "ground_stop"):
                body = {**{k: v for k, v in body.items() if k != "hub"}, "hubs": open_hubs}
                why += f"; one play for its {len(open_hubs)} hubs"
            return inc, body, f"{str(play.get('reason') or 'one decision for the pattern').strip()} ({why})", about
        return None

    # ---- the interface ----

    def step(self, inbox: dict, t: float) -> list[Action]:
        cards = [c for c in inbox.get("pending") or [] if isinstance(c, dict)]
        pend = {item_key(c): c for c in cards}
        for k in pend:
            self.seen.setdefault(k, t)
        # an alert that left the Inbox and is raised again under the same id is a new one, read
        # afresh (2026-12-07: until then a second failed return of one vehicle was never read)
        present = {str(a.get("id")) for a in inbox.get("alerts") or [] if isinstance(a, dict)}
        for aid in [a for a in self.alerts_done if a not in present]:
            del self.alerts_done[aid]
        self.notices_read = {k for k in self.notices_read if k[0] in present}
        self.counts["max_queue"] = max(self.counts["max_queue"], sum(1 for k in pend if k not in self.attempted))
        incidents = [i for i in inbox.get("incidents") or [] if isinstance(i, dict)]
        out: list[Action] = []
        while True:
            cur = self.current
            if cur is not None:
                extra = {"started_s": cur.start, "due_s": cur.due, "table": self.table["name"]}
                if cur.kind == "item" and cur.key not in pend:
                    spent = max(0.0, min(t, cur.due) - cur.start)
                    self.counts["dropped"] += 1
                    self.counts["busy_s"] += spent
                    out.append(Action("leave", cur.key, reason="", seen_s=self.seen.get(cur.key), handling_s=spent,
                                      card=cur.card, dropped="left the Inbox before the decision", extra=extra))
                    self.attempted.add(cur.key)
                    self.free_at = min(t, cur.due)
                    self.current = None
                    continue
                if t + 1e-9 < cur.due:
                    break
                if self._delay(cur):
                    break
                self.free_at = cur.due
                self.current = None
                spent = cur.due - cur.start
                self.counts["busy_s"] += spent
                if cur.kind == "play":
                    self.counts["plays"] += 1
                    out.append(Action("adopt_play", cur.key, reason=cur.reason, handling_s=spent, body=cur.body,
                                      extra={**extra, "rule": cur.rule, "incident": cur.incident,
                                             "whatif": cur.about}))
                    continue
                if cur.kind == "alert":
                    out.extend(self._answer_alert(cur, inbox, t))
                    continue
                if cur.kind == "info":
                    self.counts["notices"] = self.counts.get("notices", 0) + 1
                    out.append(Action("leave", cur.key, reason="read: a notice, nothing asked of me", handling_s=spent,
                                      card=cur.card, extra={**extra, "rule": "notice", "read": "info"}))
                    continue
                if cur.kind == "ack":
                    read = cur.body or {}
                    out.append(Action("ack", cur.key, reason=cur.reason, handling_s=float(read.get("read_s") or 0.0),
                                      card=cur.card, extra={"started_s": read.get("read_started_s"),
                                                            "due_s": read.get("read_due_s"), "acked_s": cur.due,
                                                            "table": self.table["name"], "rule": cur.rule,
                                                            "whatif": cur.about}))
                    continue
                if cur.kind == "control":
                    self.counts["controls"] += 1
                    out.append(Action("control", cur.key, reason=cur.reason, handling_s=spent, card=cur.card,
                                      body=cur.body, extra={**extra, "rule": cur.rule, "path": cur.path,
                                                            "whatif": cur.about}))
                    continue
                card = pend[cur.key]  # the card as it stands when the decision lands
                says = officer_says(card)
                r = careful_rule(card, self._table_for(cur.key, says is not None))
                # the decision point (whatif.py): send it, turn it down, or leave it to its deadline
                about = {"point": cur.point, "options": list(ORDER_OPTIONS), "advised": says, "taken": r["action"],
                         "t_s": t}
                forced = self._forced(cur.point)
                if forced in ORDER_OPTIONS:
                    about.update({"forced": forced, "taken": forced})
                    r = {**r, "action": forced, "rule": "forced", "reason": FORCED_REASON.format(option=forced)}
                self.attempted.add(cur.key)
                self.counts["decided"] += 1
                self.counts["by_rule"][r["rule"]] = self.counts["by_rule"].get(r["rule"], 0) + 1
                for inc in incidents:
                    if cur.key in (inc.get("items") or []):
                        self.in_incident.setdefault(str(inc.get("id")), set()).add(cur.key)
                body = None
                if r["action"] == "reject" or (r["action"] == "approve" and needs_typed_reason(card)):
                    body = {"note": r["reason"]}
                out.append(Action(r["action"], cur.key, reason=r["reason"], seen_s=self.seen.get(cur.key),
                                  handling_s=spent, card=card, body=body,
                                  extra={**extra, "rule": r["rule"], "cell": r["cell"], "margins": r["margins"],
                                         "whatif": about}))
                continue
            play = self._play_task(inbox, t)
            if play is not None:
                inc, body, reason, about = play
                iid = str(inc.get("id"))
                self.played[iid] = t
                start = max(self.free_at, t)
                self.current = _Task("play", f"incident:{iid}", start,
                                     start + self._dur("pattern", f"incident:{iid}", start), incident=iid,
                                     body=body, reason=reason, rule=f"play:{inc.get('family')}",
                                     point=self._point(f"incident:{iid}"), about=about)
                continue
            # decision rules 25: the controls decided on, then an alert that asks for a decision
            if self.followups:
                nxt = self.followups.pop(0)
                nxt.start = max(self.free_at, t)
                nxt.due = nxt.start + (0.0 if nxt.kind == "ack" else self._dur("control", f"{nxt.key}|{nxt.path}", nxt.start))
                self.current = nxt
                continue
            task = self._alert_task(inbox, t) or self._notice_task(inbox, t)
            if task is not None:
                self.current = task
                continue
            waiting = [k for k in pend if k not in self.attempted]
            if not waiting:
                break
            k = waiting[0]
            start = max(self.free_at, self.seen[k])
            self.current = _Task("item", k, start, start + self._dur("order", k, start), card=pend[k],
                                 point=self._point(k))
            self.opened(k, pend[k], start)
        return out

    def applied(self, a: Action, status: int | None, answer: Any, t: float) -> None:
        return None

    def wake_at(self) -> float | None:
        if self.current:
            return self.current.due
        # an alert to look at again
        later = [v for v in self.alerts_done.values() if v != float("inf")]
        return min(later) if later else None

    def describe(self) -> dict:
        return {"id": self.operator, "kind": "script", "backend": None, "model": None, "handling_s": self.h,
                "handling_by_kind": dict(self.hk), "info_s_from": self.info_from, "verdict": "by rule",
                "person": self.person.describe() if self.person is not None else {"person": "ideal"}, "table": {"name": self.table["name"], "path": self.table["path"],
                                               "sha256": self.table["sha256"],
                                               "rules": [r["name"] for r in self.table["rules"]]}}

    def summary(self) -> dict:
        return {"script": {**{k: v for k, v in self.counts.items()}, "busy_s": round(self.counts["busy_s"], 3)}}


def make_arm(name: str, handling_s: float = 10.0, clock: str = "charged",
             ai_factory: Callable[[], Arm] | None = None, table: str | Path | None = None,
             person: str = "ideal", person_sets: dict[str, Any] | None = None,
             force: dict[str, str] | None = None) -> Arm:
    """`person`: `ideal` (the table arms as scripted: fixed times, nothing missed, advice always or
    never taken) or `fitted` (eval/headless/person.toml, the archetype of the arm's name)."""
    if person not in PERSONS:
        raise ValueError(f"unknown person {person!r} (one of {', '.join(PERSONS)})")
    fit = (lambda arch: load_person(arch, person_sets)) if person == "fitted" else (lambda arch: None)
    mine = {k: v for k, v in (force or {}).items() if not k.startswith("officer:")}
    if mine and name not in ("careful", "cautious", "careless", "careful-follows"):
        raise ValueError(f"a forced decision needs a table arm (careful, cautious, careless, careful-follows), not {name}")
    if name == "silent":
        return SilentArm()
    if name == "approve-all":
        return ScriptArm("approve", handling_s, clock)
    if name == "reject-all":
        return ScriptArm("reject", handling_s, clock)
    if name == "careful":
        arm = CarefulArm(load_table(table), handling_s, clock, person=fit("careful"))
        arm.force = mine
        return arm
    if name == "cautious":
        arm = CarefulArm(load_table(CAUTIOUS_TABLE), handling_s, clock, person=fit("cautious"))
        arm.name = "cautious"
        arm.force = mine
        return arm
    if name in ("careless", "careful-follows"):
        arm = CarefulArm(load_table(CARELESS_TABLE if name == "careless" else FOLLOWS_TABLE), handling_s, clock,
                         person=fit(name))
        arm.name = name
        arm.force = mine
        return arm
    if name == "ai":
        if ai_factory is None:
            raise ValueError("the ai arm needs its backend (eval/headless/operator_ai.py)")
        return ai_factory()
    raise ValueError(f"unknown arm {name!r} (one of {', '.join(ARMS)})")
