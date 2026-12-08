"""When to wake the model, and when to wake the stronger one. Deterministic: the model is
woken by the trigger table below (or the slow heartbeat), never by its own choice, and never
for nothing.

The bridge's `get_changes` feed (crates/fleetmesh-bridge/src/mcp/changes.rs) says what changed
since a cursor; the live driver adds `tasking.*` changes from the operator's tasking (`GET /api/tasking`), and this module adds
`condition.flapping`. Each change kind has a row: whether it wakes the model, whether it
escalates to the stronger model, and why. A change that does neither is a note: it rides along
with the next update.

- Bursts are coalesced: a wake fires `coalesce_s` after the first waking change, later if
  more keep coming (up to `coalesce_max_s`), and never sooner than `min_gap_s` after the last
  wake. A heartbeat that comes due while a waking change coalesces wakes for the change (and
  escalates if it does).
- A condition that came and went once inside one batch (a link lost and back, an alert
  raised and cleared, a GPS glitch flagged and cleared; the first live run woke the model
  twice for a 2-second link flap) stays a note. One that does it a second
  time within `flap_window_s` becomes a waking `condition.flapping` change (escalating for a
  GPS glitch): intermittent glitching is
  what jamming and spoofing look like. While a condition is flapping its own raises are
  covered by the flapping change (notes).
- A subject is what a change is about: its kind, its vehicle or alert, and the
  instance where there is one (a flapping condition, an
  intent's new state). One subject wakes the model at most once per `per_subject_s` and
  escalates at most once per `escalate_cooldown_s`, so one vehicle whose condition keeps
  reappearing cannot spend the run's escalations or the hour's wakes. A condition that clears
  ends its subject's wake interval (unless it is flapping): it raised again is news and
  wakes. Its escalation cooldown ends only on its first come-and-go within the cooldown, so
  a condition that keeps coming and going slower than `flap_window_s` (a boat at the
  edge of radio range) escalates at most once per
  cooldown and cannot spend the run's escalations either.
- A repeat inside its subject's interval is held back: one per item (the kind and its
  vehicle, alert or intent), the newest whatever its instance, with a count
  (`holding`), never used as filler by another wake. When the interval ends it is a trigger
  of its own, delivered with how many repeats were held back. Any newer change of the item
  that is not itself held back (waking or not: navigation back on GNSS, an estimate gone to
  neutral) supersedes it: a newer one of the same subject that may wake is delivered with
  the count, anything else after the held one, which becomes a note; a clear of its
  condition makes it a note too. So a held repeat is never told as a trigger once the item
  has moved on, and a contact whose estimate wobbles every poll holds one change, not
  thousands.
- The run's escalations: `max_escalations` of them, and one subject escalates at most
  `max_escalations_per_subject` times a run, so repeated triggers cannot spend the whole budget.
- Operator tasking (the live driver only, `Officer.tasking_loop` in agents/watch_officer.py; the
  headless officer reads none): an instruction the operator posts wakes the routine model, never
  the stronger one, at once (`tasking.posted`; its subject is the item, each post its own, so a
  second post is never held behind the first): no coalescing, no gap since the last wake, and
  neither tasking's share nor the hour's cap holds it back (the person asked; only the run's cap
  does). A turn already running finishes first. A request the model had and left unanswered
  when its turn finished wakes it once more (`tasking.unanswered`, once a request:
  `Officer.unanswered`), within tasking's share of the wakes. Guidance
  withdrawn is a note (`tasking.retired`): the model acts only when woken, so withdrawn guidance
  cannot steer it meanwhile, the next update no longer lists it and carries the note, and a
  withdrawal that woke would let posting and withdrawing spend two wakes an item. Posted and
  withdrawn again before the wake, it is a note too (it came and went). Tasking takes at most a
  quarter of the hour's wakes and of the run's, and never the hour's last quarter (kept for
  triggers, as for heartbeats): past that a post is a note (news, so the heartbeat's back-off
  starts again), told with the next update, so an operator posting again and again spends a
  quarter of the wakes at most and cannot hold back a trigger or an escalation.
- The heartbeat backs off (doubling up to `heartbeat_max_s`) while nothing new arrives:
  autopilot chatter, vehicles joining and repeats of a subject just reported are not news.
  Heartbeats never take the last quarter of the hour's wakes: those are kept for triggers.
- A change that cannot be judged (malformed) is dropped and listed in `dropped`, for the
  driver to log: one bad change never stops the watch. Notes kept for the next update are
  bounded (`MAX_PENDING`; the oldest notes go first, and the update says how many).
- Budgets (`Budgets`) cap wakes per hour, escalations per run and wakes per run.
- Triage items are batched (2026-12-05, bd fleetmesh-ic4.8): an item waiting for a verdict
  (`triage.item`) wakes the model only once it has waited `triage_batch_s` (an alert,
  `triage_batch_alert_s`) for others to join it, and never later than `triage_lead_s` before its
  own deadline, so one wake reads everything waiting and settles it together, and the model
  still has a turn's time before the first deadline. Any wake that comes sooner (another
  trigger, a heartbeat) takes the waiting items with it. An item that left before its wake
  (`triage.gone`: decided, cleared, released) wakes nothing. Each is its own decision, so a
  triage item is never held back as a repeat of an earlier one: the driver settles a returning
  alert it ruled on lately itself (agents/watch/repeats.py), and one it never ruled on waits for
  a verdict like any other. From rules 28 the three figures are the run's policy's
  `[officer.wake]` (`with_policy_wake`): both drivers read them from the policy, so the batching
  and the deadlines it is set against (`[officer.deadline_s]`) are logged and changed together.
"""

from __future__ import annotations

import json
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Callable

Change = dict
NEVER = float("-inf")
# Changes kept for the next update; past this the oldest notes (never a waking change) are
# dropped and counted (with the heartbeat off, notes could otherwise pile up for hours).
MAX_PENDING = 1000


def _d(v: Any) -> dict:
    return v if isinstance(v, dict) else {}


def _mine(c: Change) -> bool:
    return c.get("mine") is True


# States of its own proposals that someone or something decided, worth its attention. Not
# `done`: a task that finished as asked needs no decision (a note).
DECIDED = ("approved", "rejected", "voided", "expired", "failed", "aborted", "queued", "dispatched",
           "effected")
# new operator tasking (the live driver's change; its share of the wakes: `Waker.tasking_room`)
TASKING = "tasking.posted"
# a request the model had and left unanswered (the live driver's, once a request), in the same share
UNANSWERED = "tasking.unanswered"
TASKING_WAKES = (TASKING, UNANSWERED)


@dataclass(frozen=True)
class Row:
    kind: str
    wake: Callable[[Change], bool]
    escalate: Callable[[Change], bool]
    why: str


def always(_: Change) -> bool:
    return True


def never(_: Change) -> bool:
    return False


def _flap_escalates(c: Change) -> bool:
    return c.get("condition") == "gps_glitch"


# Triage items the stronger model takes: the navigation monitor acted on a vehicle whose fix is in
# doubt (a spoof or a jam looks like this), or found a vessel's position contradicted by its own
# sensors (rules 19: a suspected spoof).
GRAVE_TRIAGE = ("nav_monitor", "spoof_suspected")

# The trigger table. `wake`: the change wakes the model. `escalate`: that wake goes to the
# stronger model (a suspected spoof). Kinds not listed are notes.
TRIGGERS: tuple[Row, ...] = (
    # our own vehicles: link and navigation
    Row("vehicle.link_lost", always, never, "a vehicle lost its link"),
    Row("vehicle.gps_glitch", lambda c: c.get("glitch") is True, lambda c: c.get("glitch") is True,
        "a vehicle's navigation filter flags its GPS as glitching (possible spoof or jamming)"),
    # navigation not ready, or off GNSS
    Row("vehicle.nav",
        lambda c: _d(c.get("to")).get("ready") is False
        or _d(c.get("to")).get("source") in ("dead_reckoning", "none"),
        never, "a vehicle's navigation is not ready or lost GNSS"),
    Row("vehicle.event", lambda c: c.get("event_kind") == "failsafe", never, "a failsafe"),
    Row("alert.raised", lambda c: c.get("severity") == "high", never, "a high-severity alert"),
    # the same alert, now graver (an order that may be running, say)
    Row("alert.changed",
        lambda c: c.get("severity") == "high" and _d(c.get("from")).get("severity") != "high",
        never, "an alert became high-severity"),
    # a condition coming and going again and again (see the module's notes)
    Row("condition.flapping", always, _flap_escalates, "a condition keeps coming and going"),
    # the model's own proposals: the operator or the rules decided; a proposal decided before
    # the driver saw it pending arrives as new in its decided state
    Row("intent.state", lambda c: _mine(c) and c.get("to") in DECIDED, never,
        "one of your proposals changed state"),
    Row("intent.new", lambda c: _mine(c) and c.get("state") in DECIDED, never,
        "one of your proposals changed state"),
    # the bridge restarted under us (a cursor from an earlier bridge)
    Row("feed.reset", always, never, "the bridge restarted: read the picture again"),
    # operator tasking (the live driver, from GET /api/tasking): new guidance, within tasking's
    # share of the wakes (`Waker.tasking_room`); guidance withdrawn (`tasking.retired`) is a note
    Row(TASKING, always, never, "the operator posted new tasking"),
    Row(UNANSWERED, always, never, "a request of the operator's has no answer from you yet"),
    # rules 7: an Inbox item waits for your triage (docs/design/watch-officer.md); each is its own
    # subject, so a second item is never held behind the first. A navigation alert (a suspected
    # spoof or jam) goes to the stronger model. One that left you without a verdict is a note.
    Row("triage.item", always, lambda c: c.get("item_kind") in GRAVE_TRIAGE,
        "an Inbox item waits for your triage verdict"),
    # rules 37: one cause at several hubs is one pattern of the area (the area officer's feed only)
    Row("pattern.area", always, never, "one cause at several hubs is a pattern of the area: one play answers it"),
)
ROWS = {r.kind: r for r in TRIGGERS}


def classify(c: Change) -> tuple[bool, bool, str | None]:
    """(wakes, escalates, why) for one change, by the table alone."""
    row = ROWS.get(str(c.get("kind")))
    if row is None:
        return False, False, None
    wakes = bool(row.wake(c))
    return wakes, wakes and bool(row.escalate(c)), row.why if wakes else None


def _h(v: Any) -> Any:
    """A hashable form of any value (a dict or a list as its sorted JSON)."""
    if v is None or isinstance(v, (str, int, float, bool)):
        return v
    try:
        return json.dumps(v, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return repr(v)


def subject(c: Change) -> tuple:
    """What a change is about, for the per-subject limits: its kind, the item (a triage item,
    alert, vehicle, operator tasking or intent) and, where there is one, the instance: a
    flapping condition, an intent's new state, a tasking item's posting time (a bridge restarted
    numbers its items again). Hashable whatever the change holds."""
    k = _h(c.get("kind"))
    if str(k).startswith("intent."):
        return ("intent", _h(c.get("intent")), _h(c.get("to") or c.get("state")))
    item: tuple = ()
    for name in ("item", "alert", "uid", "tasking"):
        if c.get(name) is not None:
            item = (name, _h(c.get(name)))
            break
    instance = None
    if k == "condition.flapping":
        instance = _h(c.get("condition"))
    elif str(k).startswith("tasking."):
        instance = _h(c.get("at_t"))
    return (k, *item, instance)


def _pair(c: Change) -> tuple[tuple, bool] | None:
    """For a condition that can come and go: (its key, whether this change raises it)."""
    k = c.get("kind")
    if k in ("vehicle.link_lost", "vehicle.link_restored"):
        return ("link", _h(c.get("uid"))), k == "vehicle.link_lost"
    if k in ("alert.raised", "alert.cleared"):
        return ("alert", _h(c.get("alert"))), k == "alert.raised"
    if k == "vehicle.gps_glitch":
        return ("gps_glitch", _h(c.get("uid"))), c.get("glitch") is True
    if k in (TASKING, "tasking.retired"):
        # one posting: an item comes and goes once, so it never flaps
        return ("tasking", _h(c.get("tasking")), _h(c.get("at_t"))), k == TASKING
    return None


def come_go_pairs(changes: list[Change]) -> list[tuple[int, int]]:
    """(raise, clear) index pairs of conditions raised and cleared again within the batch."""
    open_: dict[tuple, int] = {}
    pairs: list[tuple[int, int]] = []
    for i, c in enumerate(changes):
        p = _pair(c)
        if p is None:
            continue
        key, raises = p
        if raises:
            open_[key] = i
        elif key in open_:
            pairs.append((open_.pop(key), i))
    return pairs


def came_and_went(changes: list[Change]) -> set[int]:
    """Indices of changes whose condition was raised and cleared again within the batch (a
    2-second acoustic link flap, an alert that cleared itself): notes, not a reason to wake."""
    open_: dict[tuple, int] = {}
    gone: set[int] = set()
    for i, c in enumerate(changes):
        p = _pair(c)
        if p is None:
            continue
        key, raises = p
        if raises:
            open_[key] = i
        elif key in open_:
            gone.update((open_.pop(key), i))
    return gone


def live(changes: list[Change]) -> list[Change]:
    """The changes still in force at the end of the batch."""
    gone = came_and_went(changes)
    return [c for i, c in enumerate(changes) if i not in gone]


@dataclass
class Budgets:
    # 90 (2026-12-05, bd fleetmesh-ic4.8): the busiest hour of the fake officer's nine headless runs
    # (three scenarios, three seeds, batched, no budget) took 65 wakes; 60 ran out before the hour did
    max_wakes_per_hour: int = 90
    max_turns_per_wake: int = 12
    max_escalations: int = 6
    max_wakes: int = 400  # total for the run
    heartbeat_s: float = 300.0  # 0: off; 300 (2026-12-05): a busy fleet always has news, and a minute's
    # heartbeat spent most of the hour's wakes on nothing to triage (bd fleetmesh-ic4.8)
    heartbeat_max_s: float = 300.0  # quiet heartbeats back off to this
    coalesce_s: float = 3.0
    coalesce_max_s: float = 10.0
    min_gap_s: float = 10.0
    per_subject_s: float = 300.0  # one subject wakes the model at most this often
    escalate_cooldown_s: float = 1800.0  # and escalates at most this often
    flap_window_s: float = 300.0  # a second come-and-go within this is flapping
    max_escalations_per_subject: int = 2  # a run's escalations for one subject
    # triage items wait this long for others before they wake the model (held orders, alerts),
    # and never later than `triage_lead_s` before their own deadline (0 and 0: wake at once). The
    # drivers' own, for a policy that names none: from rules 28 the run's policy's `[officer.wake]`
    # sets them (`with_policy_wake`; sim/policy.toml: 20, 60 and 130 s), unless given by hand
    triage_batch_s: float = 20.0
    triage_batch_alert_s: float = 45.0
    triage_lead_s: float = 30.0


# Rules 28: the run's policy says how the drivers batch the officer's turns (`[officer.wake]`,
# OfficerPolicy::wake in crates/fleetmesh-decide/src/officer.rs), read from `get_policy` (the live
# driver) or the run's policy file (the headless one); each key sets the Budgets field beside it.
POLICY_WAKE = {"batch_held_s": "triage_batch_s", "batch_alert_s": "triage_batch_alert_s", "lead_s": "triage_lead_s"}


def policy_wake(policy: Any) -> dict[str, float]:
    """The triage batching a run's policy asks of the drivers, as the Budgets fields it sets (`{}`
    where it names none, as a policy before rules 28 does). `policy`: get_policy's answer (the
    policy under its `policy`) or the parsed policy file."""
    doc = _d(policy)
    doc = _d(doc.get("policy")) or doc
    w = _d(_d(doc.get("officer")).get("wake"))
    out: dict[str, float] = {}
    for key, name in POLICY_WAKE.items():
        v = w.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and v >= 0:
            out[name] = float(v)
    return out


def with_policy_wake(b: Budgets, policy: Any, given: Any = ()) -> dict[str, float]:
    """Set `b`'s triage batching from the policy's `[officer.wake]`, except the fields in `given`
    (set by hand on the driver's command line, which wins); returns the fields it set."""
    keep = set(given or ())
    got = {k: v for k, v in policy_wake(policy).items() if k not in keep}
    for k, v in got.items():
        setattr(b, k, v)
    return got


def wakes_per_hour(sites: int, triage_batch_s: float = Budgets.triage_batch_s) -> int:
    """The hourly wake budget for a fleet of `sites` (2026-12-05), for both drivers (the live one
    watches one site). At one site `Budgets.max_wakes_per_hour` (90: the busiest one-site hour took
    65 batched wakes). With more sites more items arrive than one wake per 40 s can take in time,
    and a budget spent early leaves the rest of the hour's items to reach the person untriaged; but
    batching never wakes the officer more often than once per held order's batch wait, 3600 /
    `triage_batch_s` an hour (180 at 20 s), which is the budget from two sites up. With no budget
    the scripted officer took 82 wakes in a four-site harbour-city hour and 117 in an eight-site one
    (docs/design/watch-officer.md section 9)."""
    if sites <= 1:
        return Budgets.max_wakes_per_hour
    return max(Budgets.max_wakes_per_hour, int(3600.0 / max(1.0, triage_batch_s)))


@dataclass
class Wake:
    n: int
    reason: str  # start | changes | heartbeat
    changes: list[Change]
    why: list[str]
    escalate: bool
    escalate_why: list[str]
    t: float
    # repeats held back (each subject's newest is kept and wakes on its own when its interval
    # ends), as "why (n repeats)"
    held: list[str] = field(default_factory=list)
    # the subjects this wake woke and escalated on (to give them back if the turn fails)
    woke_subjects: list = field(default_factory=list)
    escalated_subjects: list = field(default_factory=list)
    # older notes not kept since the last update (MAX_PENDING)
    notes_dropped: int = 0
    # operator tasking woke it (it counts in tasking's share; given back if the turn fails)
    tasking: bool = False


def item_of(c: Change) -> tuple:
    """A change's kind and item (its subject without the instance)."""
    return subject(c)[:-1]


def _superseded(c: Change) -> Change:
    """A held repeat the item has moved on from: a note (it never wakes)."""
    return {**c, "superseded": True}


@dataclass
class HeldRepeat:
    """One item's repeats held back inside its interval: the newest, and how many."""

    change: Change
    count: int
    first_t: float  # when the first of them arrived
    last_t: float  # when the newest arrived


def _with_held(c: Change, h: HeldRepeat) -> Change:
    """The change to deliver, saying what was held back of its subject."""
    return {**c, "held_back": {"repeats": h.count, "first_t": h.first_t, "latest_t": h.last_t}}


def _held_text(c: Change, now: float) -> str:
    hb = c.get("held_back")
    if not isinstance(hb, dict):
        return ""
    n = hb.get("repeats") or 0
    first = hb.get("first_t")
    over = f" over the last {now - first:.0f} s" if isinstance(first, (int, float)) else ""
    return f" ({n} repeat{'s' if n != 1 else ''} held back{over}; the latest is shown)"


@dataclass
class Judged:
    wakes: bool  # wakes the model now
    escalates: bool  # and escalates now
    why: str | None
    since: float  # since when it may wake (NEVER: at once)
    held: bool  # a waking kind held back as a repeat (not yet eligible)


@dataclass
class Waker:
    """Collects changes and says when to wake. Pure logic over an injected clock."""

    budgets: Budgets
    escalation: bool = True  # False: never use the stronger model
    pending: list[Change] = field(default_factory=list)
    arrived: list[float] = field(default_factory=list)  # when each pending change came
    first_wake_t: float | None = None  # when the first waking change may wake
    last_change_t: float | None = None
    last_wake_t: float | None = None
    wakes: int = 0
    escalations: int = 0
    recent: deque = field(default_factory=deque)  # wake times in the last hour
    quiet: int = 0  # heartbeats in a row with nothing new
    deferred: bool = False  # the hourly cap is holding a wake back (logged once)
    started: bool = False
    woke: dict = field(default_factory=dict)  # subject -> when it last woke the model
    escalated: dict = field(default_factory=dict)  # subject -> when it last escalated
    raised: dict = field(default_factory=dict)  # come-and-go key -> its open raise
    cycles: dict = field(default_factory=dict)  # come-and-go key -> its clears in the flap window
    clears: dict = field(default_factory=dict)  # come-and-go key -> its clears in the cooldown
    flapped: dict = field(default_factory=dict)  # come-and-go key -> when flapping was said
    dropped: list = field(default_factory=list)  # (change, error) that could not be judged
    holding: dict = field(default_factory=dict)  # item (item_of) -> HeldRepeat
    notes_dropped: int = 0  # notes not kept since the last wake (MAX_PENDING)
    escalated_runs: dict = field(default_factory=dict)  # subject -> escalations this run
    tasking_recent: deque = field(default_factory=deque)  # wakes operator tasking woke, last hour
    tasking_wakes: int = 0  # and this run
    triage_due_t: float | None = None  # when the waiting triage items' batch is due (next_check)

    # ---- judging one change ---------------------------------------------------------------

    def _covered(self, c: Change, now: float) -> bool:
        """A raise of a condition that is flapping now: the flapping change covers it."""
        p = _pair(c)
        return bool(p and p[1] and now - self.flapped.get(p[0], NEVER) < self.budgets.flap_window_s)

    def tasking_room(self, now: float) -> bool:
        """Whether new operator tasking may wake the model now: tasking woke it fewer times than a
        quarter of the hour's wakes in the last hour and of the run's, and more than the hour's
        last quarter is left (those are kept for triggers, as from heartbeats). Past that a post is
        a note, told with the next update."""
        b = self.budgets
        while self.tasking_recent and self.tasking_recent[0] <= now - 3600:
            self.tasking_recent.popleft()
        quarter = b.max_wakes_per_hour // 4
        return (len(self.tasking_recent) < max(1, quarter) and self.tasking_wakes < max(1, b.max_wakes // 4)
                and self.hourly_left(now) > quarter)

    def judge(self, c: Change, now: float) -> Judged:
        wakes, esc, why = classify(c)
        if (not wakes or c.get("superseded") or self._covered(c, now)
                or (c.get("kind") == UNANSWERED and not self.tasking_room(now))):
            return Judged(False, False, None, NEVER, False)
        subj = subject(c)
        last = self.woke.get(subj)
        since = NEVER if last is None else last + self.budgets.per_subject_s
        if now < since and c.get("kind") != "triage.item":
            # a repeat inside its interval is held back; never a triage item, each of which is a
            # decision waiting for a verdict (the module's notes)
            return Judged(False, False, why, since, True)
        b = self.budgets
        esc_now = (esc and now - self.escalated.get(subj, NEVER) >= b.escalate_cooldown_s
                   and self.escalated_runs.get(subj, 0) < b.max_escalations_per_subject)
        return Judged(True, esc_now, why, since, False)

    def wakes_now(self, c: Change, now: float) -> bool:
        return self.judge(c, now).wakes

    def escalates_now(self, c: Change, now: float) -> bool:
        return self.judge(c, now).escalates

    def _drop_unjudgeable(self, now: float) -> None:
        keep_c, keep_t = [], []
        for c, t in zip(self.pending, self.arrived):
            try:
                self.judge(c, now)
                _pair(c)
            except Exception as e:  # noqa: BLE001 (one bad change never stops the watch)
                self.dropped.append((c, f"{type(e).__name__}: {e}"))
                continue
            keep_c.append(c)
            keep_t.append(t)
        self.pending, self.arrived = keep_c, keep_t

    # ---- conditions that come and go -------------------------------------------------------

    def _pairs(self, c: Change, now: float) -> list[Change]:
        """Track one change's condition: a clear ends its raise's interval (it raised again is
        news) unless the condition is flapping; a second come-and-go within `flap_window_s`
        is a `condition.flapping` change (said once a window per condition)."""
        p = _pair(c)
        if p is None:
            return []
        key, raises = p
        if raises:
            self.raised[key] = c
            return []
        first = self.raised.pop(key, None)
        if first is None:
            return []
        subj = subject(first)
        self._unhold(item_of(first))  # a raise held back that has since cleared: a note
        window = self.budgets.flap_window_s
        q = self.cycles.setdefault(key, deque())
        q.append(now)
        while q and q[0] < now - window:
            q.popleft()
        long = self.clears.setdefault(key, deque())
        long.append(now)
        while long and long[0] < now - self.budgets.escalate_cooldown_s:
            long.popleft()
        if len(q) < 2:
            # not flapping: the raise's wake interval ends with it, so a raise again is news;
            # its escalation cooldown ends only if this is its first come-and-go in the
            # cooldown (one coming and going slower than the flap window keeps it)
            self.woke.pop(subj, None)
            if len(long) < 2:
                self.escalated.pop(subj, None)
            return []
        if now - self.flapped.get(key, NEVER) < window:
            return []
        self.flapped[key] = now
        keep = {k: first.get(k) for k in ("uid", "callsign", "platform", "alert",
                                          "alert_kind", "severity") if first.get(k) is not None}
        return [{"kind": "condition.flapping", "t": c.get("t", now), "condition": key[0],
                 "cycles": len(q), "window_s": window, **keep}]

    # ---- the clock -------------------------------------------------------------------------

    def news(self, c: Change, now: float) -> bool:
        """Whether a change is news for the heartbeat's back-off: not autopilot chatter, not
        a vehicle joining, not a repeat of a subject the model was just told about."""
        if c.get("kind") in ("vehicle.event", "vehicle.joined", "vehicle.events_truncated"):
            return False
        try:
            return not self.judge(c, now).held
        except Exception:  # noqa: BLE001
            return False

    def _hold(self, c: Change, at: float) -> None:
        """Keep a repeat inside its subject's interval: one per item, the newest, counted."""
        key = item_of(c)
        h = self.holding.get(key)
        if h is None:
            self.holding[key] = HeldRepeat(c, 1, at, at)
            return
        h.count += 1
        h.first_t = min(h.first_t, at)
        if at >= h.last_t:
            h.change, h.last_t = c, at

    def _unhold(self, key) -> None:
        """A held raise whose condition cleared: back with the notes, before the clear (so
        the two read as came and went)."""
        h = self.holding.pop(key, None)
        if h is not None:
            self.pending.append(_superseded(h.change))
            self.arrived.append(h.last_t)

    def _bound(self, now: float) -> None:
        """Past MAX_PENDING, the oldest notes go (counted); a waking change is always kept, and
        a condition that came and went goes with both its raise and its clear."""
        excess = len(self.pending) - MAX_PENDING
        if excess <= 0:
            return
        partner: dict[int, int] = {}
        for a, b in come_go_pairs(self.pending):
            partner[a], partner[b] = b, a
        drop: set[int] = set()
        for i, c in enumerate(self.pending):
            if excess <= 0:
                break
            if i in drop or (i not in partner and self.wakes_now(c, now)):
                continue
            both = {i, partner[i]} if i in partner else {i}
            drop |= both
            excess -= len(both)
        self.notes_dropped += len(drop)
        keep = [(c, t) for i, (c, t) in enumerate(zip(self.pending, self.arrived)) if i not in drop]
        self.pending, self.arrived = [c for c, _ in keep], [t for _, t in keep]

    def add(self, changes: list[Change], now: float) -> None:
        if not changes:
            return
        accepted: list[Change] = []
        for c in changes:
            try:
                if not isinstance(c, dict):
                    raise TypeError(f"a change is a dict, not {type(c).__name__}")
                extra = self._pairs(c, now)
                j = self.judge(c, now)
                subj = subject(c)
            except Exception as e:  # noqa: BLE001 (one bad change never stops the watch)
                self.dropped.append((c, f"{type(e).__name__}: {e}"))
                continue
            if j.held:
                self._hold(c, now)  # not news, and not a change for coalescing
            else:
                h = self.holding.pop(item_of(c), None)
                if h is not None:
                    # a newer change of an item with a repeat held back supersedes it: one that
                    # wakes is told with the count; one of another instance, or one that does
                    # not wake (the item moved on), comes after the held one, a note
                    if subject(h.change) != subj or not j.wakes:
                        accepted.append(_superseded(h.change))
                    if j.wakes:
                        c = _with_held(c, h)
                accepted.append(c)
            accepted.extend(extra)
        if not accepted:
            return
        self.pending.extend(accepted)
        self.arrived.extend([now] * len(accepted))
        self._bound(now)
        self.last_change_t = now
        if any(self.news(c, now) for c in accepted):
            self.quiet = 0
        if self.first_wake_t is None and any(self.wakes_now(c, now) for c in accepted
                                             if c.get("kind") != "triage.item"):
            self.first_wake_t = now
        for c in accepted:
            if c.get("kind") == "triage.item" and self.wakes_now(c, now):
                due = self.triage_ready(c, now)
                self.triage_due_t = due if self.triage_due_t is None else min(self.triage_due_t, due)

    def heartbeat_every(self) -> float:
        b = self.budgets
        if b.heartbeat_s <= 0:
            return float("inf")
        return min(b.heartbeat_s * (2 ** self.quiet), max(b.heartbeat_max_s, b.heartbeat_s))

    def hourly_left(self, now: float) -> int:
        while self.recent and self.recent[0] <= now - 3600:
            self.recent.popleft()
        return self.budgets.max_wakes_per_hour - len(self.recent)

    def exhausted(self) -> bool:
        return self.wakes >= self.budgets.max_wakes

    def _live_indices(self) -> set[int]:
        gone = came_and_went(self.pending)
        return {i for i in range(len(self.pending)) if i not in gone}

    def triage_ready(self, c: Change, at: float) -> float:
        """When a triage item that arrived at `at` wakes the model: once it has waited its batch
        (`triage_batch_s` for a held order, `triage_batch_alert_s` for an alert), and no later than
        `triage_lead_s` before its deadline; a grave one (GRAVE_TRIAGE) at once."""
        b = self.budgets
        if c.get("item_kind") in GRAVE_TRIAGE:
            return at + b.coalesce_s
        ready = at + (b.triage_batch_s if c.get("class") == "held" else b.triage_batch_alert_s)
        dl = c.get("deadline_t")
        if isinstance(dl, (int, float)) and not isinstance(dl, bool):
            ready = min(ready, float(dl) - b.triage_lead_s)
        # never sooner than any change's coalescing (a batch of 0 wakes as every trigger does)
        return max(at + b.coalesce_s, ready)

    def _gone_triage(self) -> dict:
        """Each triage item the feed said left the officer (`triage.gone`), with when it arrived."""
        out: dict = {}
        for c, at in zip(self.pending, self.arrived):
            if c.get("kind") == "triage.gone" and c.get("item") is not None:
                out[_h(c.get("item"))] = max(at, out.get(_h(c.get("item")), NEVER))
        return out

    @staticmethod
    def _left(c: Change, at: float, gone: dict) -> bool:
        """Whether this triage item left the officer after it came (it waits for nothing now)."""
        return gone.get(_h(c.get("item")), NEVER) >= at

    def due(self, now: float, escalating_only: bool = False) -> Wake | None:
        """The wake to run now, if any (and record it). `escalating_only`: only a wake that
        goes to the stronger model (the routine model is waiting after failed turns; its
        opening update, if not yet told, waits with it)."""
        b = self.budgets
        if self.exhausted():
            return None
        self._drop_unjudgeable(now)
        if not self.started and not escalating_only:
            return self._take(now, "start")
        live_i = self._live_indices()
        gone = self._gone_triage()
        # each waking change from when it may wake: a held-back repeat from when its interval
        # ended, so it becomes a trigger of its own; a triage item once its batch is due
        judged = [self.judge(self.pending[i], now) for i in sorted(live_i)]
        times = [self.arrived[i] for i in sorted(live_i)]
        changes = [self.pending[i] for i in sorted(live_i)]
        held_next = [j.since for j in judged if j.held]
        for h in self.holding.values():
            j = self.judge(h.change, now)
            judged.append(j)
            times.append(h.last_t)
            changes.append(h.change)
            if j.held:
                held_next.append(j.since)
        waking = [(t, j) for t, j, c in zip(times, judged, changes) if j.wakes and c.get("kind") != "triage.item"]
        eligible = [max(t, j.since) for t, j in waking]
        # triage items (the module's notes): due at the soonest batch's end, never later than the
        # lead before a deadline; one that left meanwhile wakes nothing
        triage_due = [self.triage_ready(c, t) for t, j, c in zip(times, judged, changes)
                      if j.wakes and c.get("kind") == "triage.item" and not self._left(c, t, gone)]
        self.triage_due_t = min(triage_due) if triage_due else None
        waking += [(t, j) for t, j, c in zip(times, judged, changes)
                   if j.wakes and c.get("kind") == "triage.item" and not self._left(c, t, gone)]
        # an instruction the person posted wakes at once (no coalescing, gap or hourly cap)
        asked = any(self.pending[i].get("kind") == TASKING and self.judge(self.pending[i], now).wakes for i in live_i)
        self.first_wake_t = min(eligible) if eligible else None
        if held_next:
            # when the next held-back repeat becomes a trigger (for next_check)
            self.first_wake_t = min([self.first_wake_t or float("inf"), min(held_next)])
        if self.last_wake_t is not None and now - self.last_wake_t < b.min_gap_s and not asked:
            return None
        reason = None
        if eligible:
            first = min(eligible)
            settled = self.last_change_t is None or now - self.last_change_t >= b.coalesce_s \
                or self.last_change_t <= first
            if asked or (now - first >= b.coalesce_s and settled) or now - first >= b.coalesce_max_s:
                reason = "changes"
        if reason is None and self.triage_due_t is not None and now + 1e-9 >= self.triage_due_t:
            reason = "changes"
        if reason is None and self.last_wake_t is not None and now - self.last_wake_t >= self.heartbeat_every():
            # a heartbeat that finds a waking change coalescing wakes for the change
            reason = "changes" if waking else "heartbeat"
        if reason is None:
            return None
        escalates = self.escalation and self.escalations < b.max_escalations and any(j.escalates for _, j in waking)
        if escalating_only and not (escalates and reason == "changes"):
            return None
        if self.hourly_left(now) <= 0 and not escalates and not asked:
            self.deferred = True
            return None
        if reason == "heartbeat" and self.hourly_left(now) <= b.max_wakes_per_hour // 4:
            return None  # the last quarter of the hour's wakes is kept for triggers
        if reason == "heartbeat" and not any(self.news(c, now) for c in self.pending):
            self.quiet += 1
        return self._take(now, reason, escalates)

    def _take(self, now: float, reason: str, escalates: bool = False) -> Wake:
        if reason == "start":
            self.started = True
        live_i = self._live_indices()
        deliver: list[Change] = []
        why: list[str] = []
        esc_why: list[str] = []
        woke_s: list = []
        esc_s: list = []
        # every change judged before any is recorded, so changes of one subject in this
        # update are told together (none held back by another of the same update)
        items: list[tuple[float, Change, Judged | None]] = []
        for i, (c, at) in enumerate(zip(self.pending, self.arrived)):
            items.append((at, c, self.judge(c, now) if i in live_i else None))
        for key, h in list(self.holding.items()):
            j = self.judge(h.change, now)
            if j.held:
                continue  # its interval goes on: it stays held
            del self.holding[key]
            items.append((h.last_t, _with_held(h.change, h), j))
        items.sort(key=lambda x: x[0])  # oldest first (stable: pending in arrival order)
        # each item's newest change told in this update: a repeat of it held back before that
        # is no longer the item's state (a note), one after it is
        told: dict[tuple, float] = {}
        for at, c, j in items:
            if j is None or not j.held:
                told[item_of(c)] = max(at, told.get(item_of(c), NEVER))
        notes_of_told: list[Change] = []  # waking kinds told as notes (superseded)
        for at, c, j in items:
            if j is None:
                deliver.append(c)  # came and went: a note
                continue
            if j.held:
                if told.get(item_of(c), NEVER) >= at:
                    deliver.append(_superseded(c))
                    notes_of_told.append(c)
                else:
                    self._hold(c, at)  # a repeat inside its interval: held, a trigger later
                continue
            deliver.append(c)
            if c.get("superseded") and classify(c)[0]:
                notes_of_told.append(c)
            if not j.wakes:
                continue
            text = (j.why or "") + _held_text(c, now)
            if text and text not in why:
                why.append(text)
            subj = subject(c)
            if escalates and j.escalates:
                self.escalated[subj] = now
                if subj not in esc_s:  # once a wake per subject
                    self.escalated_runs[subj] = self.escalated_runs.get(subj, 0) + 1
                    esc_s.append(subj)
                if j.why and j.why not in esc_why:
                    esc_why.append(j.why)
            self.woke[subj] = now
            woke_s.append(subj)
        # a superseded repeat told as a note beside a trigger of its item: told too (its next
        # repeat is held), so an estimate flipping between two values wakes once an interval
        trig_items = {item_of(c) for c in deliver if c.get("held_back") is not None or subject(c) in woke_s}
        for c in notes_of_told:
            if item_of(c) in trig_items:
                self.woke[subject(c)] = now
                woke_s.append(subject(c))
        counts: dict[str, int] = {}
        for h in self.holding.values():
            k = classify(h.change)[2] or str(h.change.get("kind"))
            counts[k] = counts.get(k, 0) + h.count
        held = [f"{k} ({n} repeat{'s' if n != 1 else ''})" for k, n in counts.items()]
        self.pending, self.arrived = [], []
        self.first_wake_t = None
        self.triage_due_t = None
        self.last_wake_t = now
        self.recent.append(now)
        self.wakes += 1
        self.deferred = False
        if escalates:
            self.escalations += 1
        tasking = any(s and s[0] in TASKING_WAKES for s in woke_s)
        if tasking:
            self.tasking_recent.append(now)
            self.tasking_wakes += 1
        dropped, self.notes_dropped = self.notes_dropped, 0
        return Wake(self.wakes, reason, deliver, why, escalates, esc_why, now, held, woke_s, esc_s, dropped,
                    tasking)

    def give_back(self, wake: Wake, now: float) -> None:
        """A wake whose turn failed: its changes come back (to be told again), its subjects
        may wake again, and an escalation it spent, or tasking's share, is returned."""
        for s in wake.woke_subjects:
            self.woke.pop(s, None)
        self.unescalate(wake)
        if wake.tasking:
            wake.tasking = False
            self.tasking_wakes = max(0, self.tasking_wakes - 1)
            if wake.t in self.tasking_recent:
                self.tasking_recent.remove(wake.t)
        if wake.reason == "start":
            self.started = False  # the opening update is told again, as the opening
        self.notes_dropped += wake.notes_dropped
        self.pending = list(wake.changes) + self.pending
        self.arrived = [now] * len(wake.changes) + self.arrived
        self.last_change_t = now
        if any(self.wakes_now(c, now) for c in live(self.pending)):
            self.first_wake_t = now

    def unescalate(self, wake: Wake) -> None:
        """A wake that did not go to the stronger model after all (its turn failed, or the
        stronger model was limited): its escalation and the subjects' cooldowns come back."""
        for s in wake.escalated_subjects:
            self.escalated.pop(s, None)
            if self.escalated_runs.get(s):
                self.escalated_runs[s] -= 1
        if wake.escalate:
            self.escalations = max(0, self.escalations - 1)
        wake.escalate = False
        wake.escalated_subjects = []

    def take_dropped(self) -> list:
        out, self.dropped = self.dropped, []
        return out

    def next_check(self, now: float) -> float:
        """When `due` could next say yes (the caller polls at least this often)."""
        b = self.budgets
        times = []
        if self.first_wake_t is not None:
            times.append(self.first_wake_t + b.coalesce_s)
        if self.triage_due_t is not None:
            times.append(self.triage_due_t)
        if self.last_wake_t is not None:
            times.append(self.last_wake_t + max(b.min_gap_s, min(self.heartbeat_every(), 1e9)))
        return max(now, min(times)) if times else now + 1.0
