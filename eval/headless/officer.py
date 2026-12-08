"""The AI watch officer in a headless run: `--officer none|ai|fake` (eval/headless/run.py).

In a live run the watch officer (agents/watch_officer.py, rules 7, docs/design/watch-officer.md)
triages every held order and alert before the person: while it is on watch the bridge routes each
new item to it first, it settles the notices the policy lets it settle, turns down some of the
dispatcher's held orders, escalates the rest with a one-line recommendation, recommends plays,
and approves nothing; an item it leaves reaches the person at its deadline (`[officer.deadline_s]`)
marked untriaged, and when it makes no MCP call for `absent_after_s` everything it holds goes to
the person. Here the same officer runs beside any operator arm, so that "the person alone" and
"the person with the officer" are two arms of one batch:

    none   no officer: nothing is routed for triage (the bridge's Inbox as before)
    ai     the model officer, as live as it can be made: agents/watch/prompt.md with the
           scenario's title and brief (`watch_officer.build_prompt`, no operator tasking, the CLI's
           tool prefix), the wake table and budgets (agents/watch/wake.py `Waker`), the update it
           is woken with (agents/watch/picture.py `Poller`, `compose`, `render_mine`), the CLI
           (agents/watch/claude.py `ClaudeBackend`: one long-lived `claude -p` on the user's own
           login, the stronger model's consult in a process of its own) and the policy's
           `[officer] agent` (`agent-watch`). Its CLI reaches the bridge's MCP tools through
           eval/headless/mcp_relay.py, and each call is answered by the bridge's own `/mcp`
           service in the episode (the `mcp_http` op), so the bridge sees the officer exactly as
           it sees a live one: its calls keep it on watch, its verdicts are checked against the
           policy and logged (`triage.*`).
    fake   a deterministic stand-in, no model: at each wake it reads `get_inbox` and gives every
           item that waits for it a verdict, soonest deadline first: `handled` for an alert the
           policy lets it settle (`[officer.handle] alerts`; a failed delivery of an urgent or
           medical parcel excepted, which it passes on); `turned_down` for a dispatcher's held
           order the policy lets it turn down (`[officer.handle] turn_down`), unless its parcel is
           urgent or it turned that parcel down before; `escalated` with a fixed line for the rest.
           Pattern first (2026-12-06), it recommends the play its table (eval/headless/plays.toml,
           patterns.py) gives each pattern: a limits play for marginal conditions well inside the
           hard limits, a ground stop at them or worsening, the controls the bridge offers for a
           fault family, none for the rest; and the controls its rule table gives each decision
           alert. It posts no summary. For tests and script batches that need triage without a
           model. Its turns take the model officer's measured time (below).
    fake-instant
           the same fake on the old instant charge (a check of its rules, never a result).

Where the fake differs from the model officer's prompt (agents/watch/prompt.md), as of 2026-12-07,
so a fake result is read for what it is. Differences left, none of which changes what a scripted
person does with a card: it posts no situation summary (no script reads it); it reads no order's
detail, so every escalation it makes without a rule is "Not read:" (the follower then decides by
its own careful rules, as with no stance); it settles every notice the policy lets it settle
without weighing whether the facts can be trusted (the prompt's fourth test; its kind list says
the same notices are the officer's); on a `play_expired` it judges whether what the play guarded
against still stands from the Inbox alone (patterns.py `play_cause_stands`: a stand-down or closure
always, a ground stop or limits play while its hub shows a pattern of its codes or its weather past a
hard limit), as the careful person does, where the prompt asks it to weigh more; it recommends a failed return be
landed where it is (`[land]`) and a suspect fix be held (`[hold]`), stances the prompt leaves to
the officer; and for weather past a limit it recommends the ground stop and names the courier
condition in its line, but does not come back to recommend the couriers once the weather has
stood that long. Closed on 2026-12-07 because they changed a measured outcome: advice on what goes
to the person at once (rules 28's `advise`, which it gave none of); a parcel at risk a courier can
save, passed on with `[courier]` when its stake is worth one, not settled; an urgent parcel in a
pattern named on its own, outside the pattern's play; a turn-down weighed against the parcel's
stake (a cut-off within 20 min with a miss charge is escalated with it); and a thin battery or
payload margin still well inside its band escalated with "Send", not turned down (both now read
the card's facts as the careful person does). What it does as the prompt says: settle the
policy's notices, look up the parcel before settling a failed delivery and escalate an urgent or
medical one, turn down only for the policy's codes and never an urgent parcel or a last try,
soonest deadline first, one play per pattern from its table, the controls its rule table names on
decision alerts (a closure only where a vehicle struck something, the stand-down its card offers
for a fault (bounded after one down, recalling on evidence from rules 31), a
weak pack out of service, a recalling ground stop for the gusts), and (rules 31) one verdict for a
pattern (`incident:<id>`) where most of its waiting items take the same one, the odd ones out given
theirs first.

A recorded officer served again (`ReplayOfficer`, 2026-12-07; the what-if, eval/headless/whatif.py):
`make_officer(replay_from=<run dir>)` makes no model call. It polls as an officer does and makes
the recorded run's calls that changed something (model_calls.jsonl, each with its instant `at`)
again at their instants; with a limit (`replay_calls`, `replay_until_s`) the fake officer takes the
watch from that instant, because the calls recorded after it name the items of a world that has
since changed. A verdict can be forced the same way in a replay or in the fake
(`force = {"officer:<item>#<n>": "escalated"}`, its n-th verdict on the item).

The run's group is the arm with the officer named (`label`): `ai+officer`, `silent+officer`,
`approve-all+fake-officer`; run.json's `arm` is that label (eval/measure groups by variant and
arm), `operator_arm` the operator's arm, and `officer` what the officer was.

## One clock, two actors

The runner (run.py `Stepper`) stops the simulated clock at the operator's instants (its grid,
the truth samples, the instants its decisions land) and at the officer's (a poll every `poll_s`,
2 s as the live driver's, which also keeps it on watch). At an officer stop it reads what
changed (`get_changes`) and the wake table says whether to wake; a wake starts a turn at that
instant, t0, unless a turn is running.

While the officer thinks the world goes on, and so does the operator:

- **Charged clock, by tokens (2026-12-06).** A turn is charged what its tokens say (latency.py:
  `a_s` per model call, plus its input and output tokens and its tool calls), never the wall time
  its CLI took, so a result does not depend on the API's latency or the machine's load. The CLI
  reports a turn's tokens only when the turn ends, so the k-th tool call inside a turn is answered
  at t0 plus k times the run's own token charge per tool call so far (the earlier turns' charges
  over their calls; `a_s + c_s` before the first turn), and the turn ends at t0 plus its own token
  charge, or at its last call when that came later. Before answering a call, the runner moves the
  world to its instant, stopping at every operator stop and officer poll on the way: the operator
  reads its Inbox, decides, and its decisions land meanwhile, so the officer's turn never freezes
  the operator. The officer may wake again from the turn's end. The wall time is recorded beside
  each turn's charge (`wall_s`, `own_wall_s`) for comparison, and charges nothing.
- **The operator's charge** is unchanged (its arm's: latency.py's token charge for the ai arm,
  `handling_s` for the scripts): its look starts at its stop and lands later, whatever the
  officer is doing.
- **Before 2026-12-06** the model officer was charged its wall time at 1x less its waits on the
  runner (`charge_basis` "wall" in model_calls.jsonl), so its runs depended on the API's latency;
  the token charge was recorded beside it.
- **The fake officer** (2026-12-06) is charged as the model officer's turns were, so that it does
  not flatter what an officer can do in time: its k-th call at t0 + `first_s` + `per_call_s` x k,
  the turn ending at its last call (fake_officer_time.toml: 12 s and 8.7 s a call, fitted to the
  98 model turns there are), one turn at a time. `fake-instant` is the old charge, `a_s` before
  its first call, `c_s` between and `a_s` after the last (latency.toml: 2 s and 0.5 s), a check of
  its rules with its time taken out. Both are deterministic.
- **Paused clock.** The world waits for both: every call of a turn is answered at t0 and the
  turn ends there.
- A call past the run's end is answered at the end.

## Records and budgets

`officer.jsonl` (one line per wake, turn, verdict refused or stop, with the simulated time),
`model_calls.jsonl` lines with `"actor": "officer"` (one per turn: its update's hash, the model,
the CLI's usage and cost estimate, the wall and the charge, every tool call with its simulated
instant and result), `model_prompts.jsonl` (each update's text, `"actor": "officer"`),
`officer_prompt.md` (the system prompt), and in run.json `officer` (what it was) and
`officer_spend` (wakes, turns, verdicts, tokens, cost, time). The live budgets apply on the
simulated clock (wakes per hour and per run, tool turns per wake, consults of the stronger model),
with `max_tokens` and `max_usd` (the CLI's own estimate) per run. When a budget is spent, or the
CLI stops (a usage limit, three crashes in ten minutes, a lockdown breach, no MCP tools), the
officer goes off watch: it makes no more MCP calls, so the bridge hands what it holds to the
person `absent_after_s` later, as in a live run.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import queue
import shutil
import sys
import tempfile
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Iterator

from . import REPO
from . import patterns as plays_by_pattern
from .latency import Latency

if str(REPO / "agents") not in sys.path:
    sys.path.insert(0, str(REPO / "agents"))
from watch.backend import BackendCrashed, LimitReached, LockdownBreach, PreflightError, excerpt  # noqa: E402
from watch.picture import Poller, compose, render_mine, render_waiting, waiting_of, with_me  # noqa: E402
from watch.repeats import WINDOW_S, Rulings  # noqa: E402
from watch.wake import Budgets, Wake, Waker, wakes_per_hour, with_policy_wake  # noqa: E402

# `-items`: the same officer triaging item by item (no incidents in its update, no plays: the
# headless arm that pattern-first triage is compared with, 2026-12-05)
OFFICERS = ("none", "ai", "fake", "ai-items", "fake-items", "fake-instant")
# rules 37: the policy's one officer; with [officer.watches], the area officer and a watch's own
ROLES = ("one", "area", "watch")
ROLE_TEXT = {
    "area": """

## Your place: the area officer

You are {agent}, the area officer. Each watch (a site or a hub) has its own officer, an agent named
{agent}-<watch>, which triages the items of its hubs. Yours are the items of no watch and of a watch
whose officer is off, listed under "Waiting for your verdict"; an item with another officer is that
officer's, and you leave it unless its officer is plainly wrong on something grave (you may give a
verdict on any item an officer holds). A pattern of the area (get_inbox `incidents` with `hubs`: one
cause at several hubs at once) is yours to answer: recommend one play for it with recommend_play,
which the person adopts once for every hub it names. You approve nothing, as before.
""",
    "watch": """

## Your place: the officer of one watch

You are {agent}, the officer of the watch {watch}. The items of its hubs come to you and are listed
under "Waiting for your verdict"; an item with another officer is not yours and the bridge refuses
your verdict on it. Over you is the area officer, {lead}, which answers a pattern of the area
(get_inbox `incidents` with `hubs`: one cause at several hubs at once) with one play: do not
recommend a play for such a pattern; give your own items of it their verdicts, each on its own,
saying the area's play covers it where it does. You approve nothing, as before.
""",
}
DEFAULT_AGENT = "agent-watch"
# the fake officer's time, charged as the model officer's turns were (2026-12-06)
FAKE_TIME_FILE = Path(__file__).resolve().parent / "fake_officer_time.toml"


def load_fake_time(path: Path | None = None) -> dict:
    """The fake officer's thinking time (fake_officer_time.toml): `first_s` and `per_call_s`."""
    import tomllib

    p = path or FAKE_TIME_FILE
    raw = tomllib.loads(p.read_text())
    for k in ("first_s", "per_call_s"):
        v = raw.get(k)
        if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
            raise ValueError(f"{p}: {k} must be a number of seconds, 0 or more (got {v!r})")
    return {"first_s": float(raw["first_s"]), "per_call_s": float(raw["per_call_s"]), "source": raw.get("source"),
            "file": str(p), "sha256": hashlib.sha256(p.read_bytes()).hexdigest()}
RESULT_EXCERPT = 400

FAKE_HANDLED = "fake officer: a notice the policy lets the officer settle ({kind}); automation is on it, no action"
FAKE_ESCALATED_NOTE = "fake officer: escalates every held order and every alert it may not settle"
FAKE_RECOMMEND_HELD = "Not read: decide this held order yourself (fake officer)"
# a held return or hold: its button, and why (agents/watch/prompt.md "A held return or hold")
FAKE_RECOMMEND_SAFE = {
    "return_to_hub": "Send home: out on its pack, it comes home for the cause its card gives (fake officer)",
    "hold": "Hold: automation asks it for the cause its card gives, and it is the conservative answer (fake officer)",
}
FAKE_RECOMMEND_ALERT = "Not read: this alert is yours to judge (fake officer)"
FAKE_RECOMMEND_PATTERN = "{line}: part of pattern {incident}{play} (fake officer)"
FAKE_PLAY_WHY = "{why}\n- fake officer: its play table ({table}) for a {family} pattern, from the cards' facts alone"
FAKE_TURNED_DOWN = ("fake officer: held only for {codes}, which the policy lets it turn down; not flying is the "
                    "conservative answer and the parcel is offered again later")
FAKE_FAILED_URGENT = "Order again: {parcel} is {what} and its delivery failed [order_again] (fake officer)"
# rules 28: advice on an item that is the person's already (the note the bridge asks for beside it)
FAKE_ADVICE_NOTE = "fake officer: the person's already (the policy keeps it for them); this is its advice"
# rules 28: a parcel about to miss its commitment that a courier can still save, when the stake is
# worth a courier (agents/watch/prompt.md "A commitment about to be missed")
AT_RISK = "parcel_at_risk"
FAKE_AT_RISK_COURIER = "Send it by courier: {parcel} is {what} and a drone cannot make it [courier] (fake officer)"
FAKE_AT_RISK_HARM = ("Tell whoever waits: {parcel} is {what} and nothing brings it in time; order it another way "
                     "if one exists (fake officer)")
# a parcel whose lateness is harm to someone outside the fleet: never turned down, never settled
URGENT_PRIORITY = 3
# The fake officer's rule table for the alerts that ask the person to decide (decision rules 25 and
# 26): the first rule an alert matches gives the controls it recommends, by the alert's own control
# ids, those it offers, in order. A stand-in for judgement written from what each control is for
# (agents/watch/prompt.md), never from a scenario's reference answers. A play (closure, stand-down,
# divert, ground stop) is recommended with `recommend_play` on `alert:<id>`; a vehicle's action
# (send it round, fly it on, keep it for the crew) is named in the recommendation's first line as
# `[id]`, which a follower reads (eval/headless/arms.py `careful-follows`).
FAKE_ALERT_RULES: tuple[dict, ...] = (
    {"kinds": ("vehicle_down",), "causes": ("impact",), "controls": ("closure",),
     "line": "Close round where it came down: it hit something, people may be near"},
    # rules 28: a down's cause read from its evidence (agents/watch/prompt.md): its pack (pull the
    # pack batch its card offers) or the gust where it came down (the card's recalling ground stop,
    # lifted by the gusts), never its release's or batch's stand-down. 2026-12-07: a closure only
    # where it struck something (what it struck is still there); a failure of the aircraft leaves no
    # hazard in the air, and the crew recovering it keeps people clear on the ground
    # rules 31: a carrier's stand-down only where the card offers it (a second event, or a defect
    # notice); `none` is the line when it offers none of the rule's controls (an isolated fault)
    {"kinds": ("vehicle_down",), "causes": ("pack",), "controls": ("stand_down_pack_batch",),
     "line": "Pull its pack batch: its pack was low when it came down, and not the only one",
     "none": "Recover it: its pack failed it; no other pack of its batch points at the batch yet"},
    {"kinds": ("vehicle_down",), "causes": ("weather",), "controls": ("ground_stop",),
     "line": "Bring the hub's drones home until the gusts drop: the weather's, not a fault"},
    # 2026-12-06: one that came down while its hub's gusts were past the soft limit is the weather's
    # (an upset reads "motor" on its card, docs/design/disruptions.md section 8): no stand-down
    {"kinds": ("vehicle_down",), "in_gusts": True, "controls": ("ground_stop",),
     "body": {"ground_stop": {"recall": True, "lift": "codes", "codes": ["WX_GUST_LIMIT_MARGINAL"]}},
     "line": "Stop the hub, drones home: it came down in gusts, not its release's fault"},
    {"kinds": ("vehicle_down",), "controls": ("stand_down_release", "stand_down_batch"),
     "line": "Take the inspection its card offers: the others of its release or batch may share the fault"},
    # 2026-12-07: the couriers only once the weather has stood as long as one takes (a courier is
    # slow: the card says about how long); the fake does not come back to recommend them later
    {"kinds": ("hub_weather",), "controls": ("ground_stop",),
     "line": "Bring the hub's drones home now; couriers only if it stands as long as a courier takes"},
    {"kinds": ("hub_outage",), "longer_than_s": 900.0, "controls": ("divert_hub",),
     "line": "Move the hub's parcels and drones: its estimate is longer than its packs last"},
    {"kinds": ("hub_outage",), "controls": (),
     "line": "Keep flying on the packs it has: back soon by its own estimate"},
    {"kinds": ("pack_suspect",), "controls": ("stand_down_pack_batch|stand_down_vehicle",),
     "line": "Take its pack out of service: the batch where another points at it, else this one in"},
    {"kinds": ("restriction_ahead",), "controls": ("deliver|home",),
     "line": "Send it round, its new way planned clear of the area; home if its drop is inside it"},
    {"kinds": ("landed_away",), "causes": ("battery",), "controls": ("hold",),
     "line": "Keep it for the recovery crew: its pack set it down"},
    {"kinds": ("landed_away",), "controls": ("deliver",),
     "line": "Fly it on once its navigation is trusted"},
    # rules 28's alert controls (agents/watch/prompt.md): a suspect fix kept stopped until it is
    # found by other means; a vehicle automation stopped bringing home, landed where it is (its
    # return failed three times, and it hovers on its pack meanwhile)
    {"kinds": ("spoof_suspected",), "controls": ("hold",),
     "line": "Keep it stopped until it is found by other means: its fix disagrees with its own reckoning"},
    {"kinds": ("return_failed",), "controls": ("land",),
     "line": "Land it where it is: its return failed three times and it hovers on its pack meanwhile"},
    # rules 29: a boat aground is brought to its dock by a tow (about 30 minutes)
    {"kinds": ("aground",), "controls": ("tow",),
     "line": "Call a tow: aground, it stays there until the tide floats it"},
    # rules 31: the waiting cards' controls (agents/watch/prompt.md), and a play that ran out:
    # adopted again while what it guarded against stands (a stand-down or closure until dealt with,
    # a ground stop or limits play while its hub shows its cause: patterns.py `play_cause_stands`);
    # otherwise seen, with why
    {"kinds": ("nav_wait",), "controls": ("land|tow",),
     "line": "Land it where it is (a boat: a tow): it has waited too long for its navigation"},
    {"kinds": ("may_be_running",), "controls": ("home",),
     "line": "Bring it home once it is heard: nothing confirmed the order it may be running"},
    {"kinds": ("play_expired",), "stands": True, "controls": ("adopt_again",),
     "line": "Adopt it again: its time ran out, not what it guards against"},
    {"kinds": ("play_expired",), "controls": (),
     "line": "Mark it seen, with why: what it guarded against no longer shows at its hub; a pattern that comes back is answered again"},
)
FAKE_ALERT_WHY = "{line}\n- fake officer: its rule for {kind} alerts, from the alert's facts alone"


# the codes of a weather pattern that say the gusts at its hub are past the soft limit
GUST_CODES = ("WX_GUST_LIMIT_MARGINAL", "WX_WIND_LIMIT_MARGINAL", "DZ_GUST_AT_ZONE")


def alert_hub(alert: dict) -> str | None:
    """The hub an alert's controls name (its plays are adopted for it)."""
    for c in alert.get("controls") or []:
        b = c.get("body") if isinstance(c, dict) else None
        if isinstance(b, dict) and b.get("hub"):
            return str(b["hub"])
    return None


def gusty_hubs(view: dict) -> set[str]:
    """The hubs whose gusts are past the soft limit, as get_inbox shows it: a weather pattern there
    held for a gust or wind code, or a hub_weather alert."""
    out: set[str] = set()
    for inc in view.get("incidents") or []:
        if not isinstance(inc, dict) or "weather" not in plays_by_pattern.family_parts(inc.get("family")):
            continue
        if any(c in GUST_CODES for c in inc.get("codes") or []):
            out.add(str(inc.get("hub")))
    for a in view.get("alerts") or []:
        if isinstance(a, dict) and a.get("kind") == "hub_weather" and alert_hub(a):
            out.add(str(alert_hub(a)))
    return out


def stood_down(body: dict, plays: list[dict]) -> bool:
    """Whether a stand-down's scope is already in force (a play whose scope names each of its
    release, batch and pack batch): recommending it again is stale advice."""
    sc = body.get("scope") if isinstance(body.get("scope"), dict) else {}
    keys = [str(sc[k]) for k in ("release", "batch", "pack_batch") if sc.get(k)]
    return bool(keys) and any(isinstance(p, dict) and p.get("kind") == "stand_down"
                              and all(k in str(p.get("scope") or "") for k in keys) for p in plays)


def fake_alert_rule(alert: dict, gusty: set[str] | frozenset[str] = frozenset(), view: dict | None = None) -> dict | None:
    """The first of [`FAKE_ALERT_RULES`] an alert matches (None: no rule); `gusty`, the hubs whose
    gusts are past the soft limit; `view`, the officer's Inbox (whether an expired play's cause
    stands)."""
    for r in FAKE_ALERT_RULES:
        if alert.get("kind") not in r["kinds"]:
            continue
        if "causes" in r and alert.get("cause") not in r["causes"]:
            continue
        play = alert.get("play") if isinstance(alert.get("play"), dict) else {}
        if "play_kinds" in r and play.get("kind") not in r["play_kinds"]:
            continue
        if r.get("in_gusts") and (alert_hub(alert) or play.get("hub")) not in gusty:
            continue
        if r.get("stands") and not plays_by_pattern.play_cause_stands(play, view or {}):
            continue
        # a hub out longer than this by its own estimate (none given: longer)
        est = alert.get("restore_in_s")
        if "longer_than_s" in r and isinstance(est, (int, float)) and est <= r["longer_than_s"]:
            continue
        return r
    return None


def fake_alert_advice(alert: dict, gusty: set[str] | frozenset[str] = frozenset(),
                      plays: list[dict] | None = None, view: dict | None = None) -> tuple[list[dict], str | None]:
    """What the fake officer recommends for an alert: the plays to recommend (the controls, each
    by `recommend_play` with its body) and its recommendation's first line, every control named
    as `[id]`. `gusty`: the hubs whose gusts are past the soft limit; `plays`: those in force (a
    stand-down already in force is not recommended again)."""
    r = fake_alert_rule(alert, gusty, view)
    if r is None:
        return [], None
    offered = {str(c.get("id")): c for c in alert.get("controls") or [] if isinstance(c, dict)}
    # each a control id, or alternatives `a|b`: the first of them the alert offers
    picks = [next((x for x in c.split("|") if x in offered), None) for c in r["controls"]]
    taken = [offered[c] for c in picks if c is not None]
    if not taken and r.get("none"):
        # rules 31: the card offers none of them (an isolated fault): say so, recommend nothing
        return [], f"{r['none']} (fake officer)"
    # a rule's own reading of a control's body (a ground stop that recalls, lifted by the gusts)
    extra = r.get("body") or {}
    taken = [{**c, "body": {**(c.get("body") or {}), **extra[str(c.get("id"))]}} if str(c.get("id")) in extra else c
             for c in taken]
    taken = [c for c in taken if not stood_down(c.get("body") or {}, plays or [])]
    if not taken and r["controls"]:
        return [], f"{r['line']}: what it offers is in force already (fake officer)"
    plays = [c for c in taken if c.get("path") == "/api/plays"]
    ids = " ".join(f"[{c.get('id')}]" for c in taken)
    return plays, f"{r['line']} {ids}".strip() + " (fake officer)"


def pattern_items(tool: str, args: dict, out: dict) -> list[str] | None:
    """Decision rules 31: the items a pattern's verdict (`triage_item` on `incident:<id>`) settled,
    as the bridge answered; None for any other call."""
    if tool != "triage_item" or not isinstance(args, dict) or not str(args.get("item") or "").startswith("incident:"):
        return None
    if out.get("is_error") or "protocol_error" in out:
        return []
    return [str(i) for i in (out.get("structured") or {}).get("items") or []]


def base_kind(officer: str) -> str:
    """`ai-items` -> `ai`, `fake-items` -> `fake`; the others as they are."""
    return officer[: -len("-items")] if officer.endswith("-items") else officer


def patterns_of(officer: str) -> bool:
    """Whether the officer triages pattern first (every kind but `-items`)."""
    return not officer.endswith("-items")


def label(arm: str, officer: str) -> str:
    """The run's group name: the operator's arm, and the officer when there is one."""
    if officer == "none":
        return arm
    if officer == "fake-instant":
        return f"{arm}+fake-instant-officer"
    name = "officer" if base_kind(officer) == "ai" else "fake-officer"
    return f"{arm}+{name}{'' if patterns_of(officer) else '-items'}"


def parse_label(name: str) -> tuple[str, str]:
    """`ai+officer` -> ("ai", "ai"); `silent+fake-officer` -> ("silent", "fake");
    `careful+officer-items` -> ("careful", "ai-items"); `ai` -> ("ai", "none");
    `careful+fake-instant-officer` -> ("careful", "fake-instant")."""
    for suffix, officer in (("+fake-officer-items", "fake-items"), ("+officer-items", "ai-items"),
                            ("+fake-instant-officer", "fake-instant"), ("+fake-officer", "fake"), ("+officer", "ai")):
        if name.endswith(suffix):
            return name[: -len(suffix)], officer
    return name, "none"


def policy_officer(policy: dict) -> dict | None:
    """The policy's `[officer]` table (parsed TOML), or None when it has none."""
    o = policy.get("officer")
    return o if isinstance(o, dict) else None


@dataclass
class OfficerConfig:
    kind: str = "none"
    backend: str = "claude"
    model: str = "sonnet"
    effort: str = "medium"
    strong_model: str | None = None  # the consult's model (default: the routine one)
    strong_effort: str = "high"
    escalation: bool = True
    poll_s: float = 2.0
    # the live officer's own defaults (agents/watch/wake.py Budgets), so both drivers wake alike
    max_wakes: int = Budgets.max_wakes
    max_wakes_per_hour: int = Budgets.max_wakes_per_hour
    max_turns_per_wake: int = Budgets.max_turns_per_wake
    max_escalations: int = Budgets.max_escalations
    heartbeat_s: float = Budgets.heartbeat_s
    coalesce_s: float = Budgets.coalesce_s
    min_gap_s: float = Budgets.min_gap_s
    max_tokens: int = 40_000_000
    max_usd: float | None = None
    turn_timeout_s: float = 900.0  # wall seconds; the runner's own waits are inside it
    error_backoff_s: float = 30.0  # simulated seconds after a failed turn, doubling
    error_backoff_max_s: float = 900.0
    allow_other_auth: bool = False
    claude_bin: str = "claude"
    # pattern first (False: item by item, the `-items` kinds)
    patterns: bool = True
    # triage items in batches, and an alert that comes back settled by the model's last ruling
    # (agents/watch/wake.py, agents/watch/repeats.py). None: the run's policy's `[officer.wake]`
    # (rules 28), read at `begin` as the live driver reads it from get_policy, else the driver's own
    triage_batch_s: float | None = None
    triage_batch_alert_s: float | None = None
    triage_lead_s: float | None = None
    repeat_window_s: float = WINDOW_S
    # the fake's time: `model` (charged as the model officer's turns were, fake_officer_time.toml)
    # or `instant` (latency.toml's a_s and c_s: `--officer fake-instant`)
    timing: str = "model"

    def triage_given(self) -> dict[str, float]:
        """The triage batching set by hand (the Budgets fields), which the policy does not override."""
        return {f: float(v) for f in ("triage_batch_s", "triage_batch_alert_s", "triage_lead_s")
                if (v := getattr(self, f)) is not None}

    def budgets(self) -> Budgets:
        return Budgets(max_wakes_per_hour=self.max_wakes_per_hour, max_turns_per_wake=self.max_turns_per_wake,
                       max_escalations=self.max_escalations, max_wakes=self.max_wakes, heartbeat_s=self.heartbeat_s,
                       coalesce_s=self.coalesce_s, min_gap_s=self.min_gap_s, **self.triage_given())


class Intervals:
    """A union of wall-clock intervals (when the officer waited on the runner)."""

    def __init__(self) -> None:
        self.spans: list[tuple[float, float]] = []

    def add(self, a: float, b: float) -> None:
        if b > a:
            self.spans.append((a, b))

    def covered(self, lo: float, hi: float) -> float:
        """How much of [lo, hi] the union covers."""
        cut = sorted((max(a, lo), min(b, hi)) for a, b in self.spans if b > lo and a < hi)
        total, cur_a, cur_b = 0.0, None, None
        for a, b in cut:
            if cur_b is None or a > cur_b:
                if cur_b is not None:
                    total += cur_b - cur_a
                cur_a, cur_b = a, b
            else:
                cur_b = max(cur_b, b)
        if cur_b is not None:
            total += cur_b - cur_a
        return total


def own_time(w0: float, w: float, held: Intervals) -> float:
    """The officer's own time from the turn's start w0 to wall instant w: the wall time less
    what it spent waiting on the runner."""
    return max(0.0, (w - w0) - held.covered(w0, w))


@dataclass
class Lane:
    """The back-off of one model (routine or consult), on the simulated clock."""

    streak: int = 0
    wait_s: float = 0.0
    until: float = 0.0  # epoch seconds (simulated)

    def reset(self) -> None:
        self.streak, self.wait_s, self.until = 0, 0.0, 0.0


@dataclass
class TurnRecord:
    n: int
    wake: int
    purpose: str  # wake | consult | renamed
    t_s: float
    end_s: float = 0.0
    model: str | None = None
    calls: list[dict] = field(default_factory=list)
    usage: dict | None = None
    usd: float | None = None
    num_turns: int | None = None
    wall_s: float = 0.0
    own_wall_s: float = 0.0
    held_wall_s: float = 0.0
    charge_s: float = 0.0
    charge_basis: str = "wall"
    token_charge_s: float | None = None
    stop: str | None = None
    error: str | None = None
    text: str = ""
    update_sha256: str | None = None


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def _tokens(usage: dict | None) -> dict[str, int]:
    u = usage or {}
    return {"input": int(u.get("input_tokens") or 0), "cache_write": int(u.get("cache_creation_input_tokens") or 0),
            "cache_read": int(u.get("cache_read_input_tokens") or 0), "output": int(u.get("output_tokens") or 0)}


def to_advise(tri: Any) -> bool:
    """Whether an item's triage says it is the person's already and waits for the officer's advice
    (rules 28 OFFICER_ADVISES_SINCE: `stage` bypassed, `advice` pending)."""
    return isinstance(tri, dict) and tri.get("stage") == "bypassed" and tri.get("advice") == "pending"


def advise_items(inbox: dict, me: str | None = None) -> set[str]:
    """The items of a `get_inbox` answer that are the person's already and wait for the officer's
    advice (rules 28)."""
    out: set[str] = set()
    for x in (inbox.get("pending") or []) + (inbox.get("alerts") or []):
        tri = x.get("triage") if isinstance(x, dict) else None
        if to_advise(tri) and tri.get("item") and with_me(tri, me):
            out.add(str(tri["item"]))
    return out


def waiting_items(inbox: dict, deadlines: dict[str, float] | None = None,
                  me: str | None = None) -> list[tuple[str, str, str]]:
    """The items of a `get_inbox` answer (the officer's view) that wait for its verdict:
    (item, class, kind), soonest deadline first where the wake said it (`triage.item` changes'
    `deadline_t`), else in the Inbox's order; then (rules 28) those that are the person's already
    and wait only for its advice, which no deadline holds (`advise_items`)."""
    out: list[tuple[str, str, str, bool, float, int]] = []
    dl = deadlines or {}
    n = 0
    for cls, xs in (("held", inbox.get("pending") or []), ("alert", inbox.get("alerts") or [])):
        for x in xs:
            tri = x.get("triage") if isinstance(x, dict) else None
            if not (isinstance(tri, dict) and tri.get("item")) or not with_me(tri, me):
                continue
            advise = to_advise(tri)
            if tri.get("stage") == "with_officer" or advise:
                out.append((tri["item"], cls, str(x.get("kind")), advise, dl.get(tri["item"], float("inf")), n))
                n += 1
    out.sort(key=lambda x: (x[3], x[4], x[5]))
    return [(k, c, kind) for k, c, kind, _, _, _ in out]


def fake_verdict(item: str, cls: str, kind: str, handle_alerts: set[str]) -> dict:
    """The fake officer's verdict on one item (the `triage_item` arguments). A held return or hold
    (2026-12-07) is passed on with its button, "Send home" or "Hold": automation asks for it for the
    cause its card gives and the vehicle is out on its pack meanwhile (agents/watch/prompt.md), as the
    careful person sends it."""
    if cls == "alert" and kind in handle_alerts:
        return {"item": item, "verdict": "handled", "note": FAKE_HANDLED.format(kind=kind)}
    rec = FAKE_RECOMMEND_ALERT if cls == "alert" else FAKE_RECOMMEND_SAFE.get(kind, FAKE_RECOMMEND_HELD)
    return {"item": item, "verdict": "escalated", "note": FAKE_ESCALATED_NOTE, "recommendation": rec}


def turn_down_codes_of(card: dict | None, turn_down: dict) -> list[str] | None:
    """The codes a held order's card may be turned down for under the policy's
    `[officer.handle] turn_down` (the dispatcher's order, of a kind it names, every holding code
    listed, or our own spacing or, from rules 27, other traffic beside a listed one; the bridge
    checks again under the run's rules), or None."""
    from eval.measure.flood import PATTERN_LIMITS_SINCE, turn_down_codes

    c = card or {}
    src = c.get("source") or {}
    if not (isinstance(src, dict) and src.get("kind") == "agent" and src.get("id") == "dispatcher"):
        return None
    if c.get("kind") not in (turn_down.get("kinds") or []):
        return None
    held: list[str] = []
    for ch in c.get("checks") or []:
        if isinstance(ch, dict) and ch.get("outcome") == "fail":
            return None
        if isinstance(ch, dict) and ch.get("outcome") != "pass":
            held.extend(x for x in ch.get("codes") or [] if x not in held)
    return held if held and turn_down_codes(held, turn_down.get("codes") or [], PATTERN_LIMITS_SINCE) else None


def urgent(parcel: dict | None) -> str | None:
    """Why a parcel's lateness is harm to someone outside the fleet (priority 3, a medical class),
    or None."""
    p = parcel or {}
    cls = str(p.get("class") or "")
    if cls.startswith("medical"):
        return cls.replace("_", " ")
    if isinstance(p.get("priority"), int) and p["priority"] >= URGENT_PRIORITY:
        return "urgent (priority 3)"
    return None


# the turn-down codes whose card gives a margin to a hard limit (a battery, a payload): one held only
# for these, every fact well inside its band, is the person's to send, not the officer's to turn down
MARGIN_TURN_DOWN = ("ENERGY_MARGIN_THIN", "PAYLOAD_NEAR_MAX")


def well_inside(card: dict | None, codes: list[str], frac: float) -> bool:
    """Whether a held order's turn-down codes are all margin codes (`MARGIN_TURN_DOWN`) whose every
    fact is on the safe side of its hard limit by at least `frac` of its soft band, as the careful
    person and the play table read a card (eval/headless/arms.py `fact_margins`)."""
    from .arms import fact_margins

    mine = [c for c in codes if c in MARGIN_TURN_DOWN]
    if not mine or any(c not in MARGIN_TURN_DOWN for c in codes if not c.startswith(("SEP_",))):
        return False
    m = fact_margins(card)
    for c in mine:
        facts = m.get(c) or []
        if not facts or any(f["frac"] is None or f["frac"] < frac for f in facts):
            return False
    return True


def worth_a_courier(parcel: dict | None) -> str | None:
    """Why a parcel at risk is worth a courier (agents/watch/prompt.md: an urgent or medical
    parcel, a cut-off with a miss charge; a standard parcel's late charge is less than a courier),
    or None. Read from `get_parcels` (its `priority`, `class` and `job`)."""
    what = urgent(parcel)
    if what:
        return what
    job = (parcel or {}).get("job") or {}
    if not isinstance(job, dict):
        return None
    if job.get("late_is_harm"):
        return "a parcel whose lateness is a harm"
    miss = job.get("miss_usd")
    if job.get("cut_off") and isinstance(miss, (int, float)) and miss > 0:
        return f"due by a cut-off (${miss:.2f} if it is missed)"
    # rules 31: a late charge whose cap is more than a courier's fee (rent or buy, as the careful
    # person's table weighs the card's stake_usd)
    cap = job.get("late_cap_usd")
    if isinstance(cap, (int, float)) and cap > COURIER_FEE_USD:
        return f"late at up to ${cap:.2f}, more than a courier"
    return None


# a ground courier's fee as the prompt and the careful table weigh it (sim/costs.toml [courier]:
# DoorDash Drive's base fee within 5 miles)
COURIER_FEE_USD = 9.75


# a cut-off this near, with a miss charge, is not turned down (the parcel is offered again only
# after the scenario's retry wait and a trip): a judgement, as the prompt's "near"
CUT_OFF_NEAR_MIN = 20.0


def cut_off_near(parcel: dict | None) -> str | None:
    """The stake line when a parcel's cut-off is near and a miss costs something (`get_parcels`'
    `job`), else None."""
    job = (parcel or {}).get("job") or {}
    if not isinstance(job, dict) or not job.get("cut_off"):
        return None
    left, miss = job.get("minutes_left"), job.get("miss_usd")
    if not (isinstance(left, (int, float)) and isinstance(miss, (int, float))) or miss <= 0 or left > CUT_OFF_NEAR_MIN:
        return None
    return f"{max(0.0, left):.0f} min to a ${miss:.2f} cut-off"


def offers(alert: dict | None, control: str) -> bool:
    """Whether an alert's card offers a control (by id)."""
    return any(isinstance(c, dict) and c.get("id") == control for c in (alert or {}).get("controls") or [])


default_play_codes = plays_by_pattern.default_play_codes


class HeadlessOfficer:
    """The officer of one headless run. The runner calls `begin`, then at each officer stop
    `poll(t)` and `due(t)`, and for a wake `turn(wake, stepper)`; `next_stop(t)` says when it
    wants the clock stopped next (None: off watch)."""

    def __init__(self, cfg: OfficerConfig, clock: str = "charged", latency: Latency | None = None,
                 backend: Any = None, keep_prompts: bool = True, agent: str | None = None, role: str = "one",
                 watch: str | None = None):
        if role not in ROLES:
            raise ValueError(f"an officer's role is one of {', '.join(ROLES)}, not {role!r}")
        # rules 37 (docs/design/watch-officer.md section 13): `one` is the policy's one officer;
        # with [officer.watches], `area` is that agent over the watches' officers and `watch` the
        # officer of one watch (`agent`, its id; `watch`, its watch's name)
        self.role = role
        self.watch = watch
        self.agent_given = agent
        if cfg.kind not in ("ai", "fake"):
            raise ValueError(f"an officer is ai or fake, not {cfg.kind!r}")
        if clock not in ("charged", "paused"):
            raise ValueError(f"clock is charged or paused, not {clock!r}")
        if cfg.poll_s <= 0:
            raise ValueError("the officer's poll_s must be above 0")
        self.cfg = cfg
        self.kind = cfg.kind
        self.clock = clock
        self.latency = latency or Latency.load()
        if cfg.timing not in ("model", "instant"):
            raise ValueError(f"the fake officer's timing is model or instant, not {cfg.timing!r}")
        self.fake_time = load_fake_time() if cfg.kind == "fake" and cfg.timing == "model" else None
        self.keep_prompts = keep_prompts
        self.waker = Waker(cfg.budgets(), escalation=cfg.escalation and cfg.kind == "ai")
        self.backend = backend
        self.agent = DEFAULT_AGENT
        self.policy: dict = {}
        self.policy_wake: dict[str, float] = {}
        self.handle_alerts: set[str] = set()
        self.ctx: dict = {}
        self.sim: Any = None
        self.session: Any = None
        self.poller: Poller | None = None
        self.aio: asyncio.AbstractEventLoop | None = None
        self.loop_thread: Any = None
        self.relay: Any = None
        self.cli_dir: Path | None = None
        self.prompt_text: str | None = None
        self.next_poll = 0.0
        self.busy = False
        self.off: dict | None = None
        self.lanes = {"routine": Lane(), "consult": Lane()}
        self.crashes: list[float] = []
        self.consult_notes: list[str] = []
        self.init_logged = False
        self.bridge_tools: set[str] = set()
        self.preflight_info: dict | None = None
        self.n = 0
        self.wake_deadlines: dict[str, float] = {}
        # rules 28: the items that came to it only for advice (the person's already), and its
        # verdicts on them (an escalation each: its advice), counted apart from its own triage
        self.advise_seen: set[str] = set()
        self.advice = {"given": 0, "refused": 0}
        self.fake_done: set[str] = set()
        self.fake_recs: set[tuple[str, str]] = set()  # (alert, control body) it recommended
        # pattern first (2026-12-06): the play table, the codes a play may answer (the run's
        # `[plays] codes`), the turn-down the policy allows, each hub's margin over time, and the
        # parcels it turned down (a second turn-down would fail one: passed on instead)
        self.play_table = plays_by_pattern.load_plays()
        self.play_codes: list[str] | None = None
        self.turn_down: dict = {}
        self.play_trend: dict[str, list[tuple[float, float]]] = {}
        self.fake_turned_down: set[str] = set()
        self._fake_t = 0.0
        self._deferred_logged = False
        self.rulings = Rulings(cfg.repeat_window_s)
        self.totals: dict[str, Any] = {
            "wakes": 0, "turns": 0, "consults": 0, "failed_turns": 0, "model_calls": 0, "tool_calls": 0,
            "input": 0, "cache_write": 0, "cache_read": 0, "output": 0, "usd": None,
            "wall_s": 0.0, "own_wall_s": 0.0, "charge_s": 0.0, "token_charge_s": 0.0, "polls": 0,
            "poll_errors": 0, "busy_s": 0.0, "deferrals": 0, "repeat_verdicts": 0, "repeat_refused": 0,
            "items_in_updates": 0}
        self.verdicts: dict[str, dict[str, int]] = {}
        self.other_tools: dict[str, int] = {}
        self._files: dict[str, Any] = {}
        self._shared_files = False
        # the model's token charge so far and the tool calls it covered: the step between a turn's
        # calls (`call_step_s`)
        self.charged_calls = 0
        self.charged_call_s = 0.0
        # the what-if (eval/headless/whatif.py): the verdict forced at a point (`officer:<item>#<n>`,
        # its n-th verdict on the item), and how many verdicts each item has had
        self.force: dict[str, str] = {}
        self.verdict_n: dict[str, int] = {}

    @property
    def me(self) -> str | None:
        """The agent whose items this officer triages: its own with several officers, any with one."""
        return None if self.role == "one" else self.agent

    def call_step_s(self) -> float:
        """The simulated seconds between two tool calls inside a turn: the run's token charge per
        tool call over its turns so far, else one model call's least (`a_s + c_s`). Read from
        tokens alone, so the same model output gives the same instants on any machine."""
        if self.charged_calls > 0:
            return self.charged_call_s / self.charged_calls
        return self.latency.a_s + self.latency.c_s

    # ---- lifecycle ------------------------------------------------------------------------

    def preflight(self) -> dict:
        """The CLI and its login (no model call), as the live driver's `--preflight`."""
        if self.kind == "fake":
            self.preflight_info = {"backend": "fake"}
            return self.preflight_info
        # the endpoint and prompt are not read by a preflight (the CLI's version and login only)
        backend = self.backend or self._make_backend(Path(tempfile.gettempdir()), "http://127.0.0.1:1/mcp",
                                                     Path(tempfile.gettempdir()) / "unused-prompt.md")
        self.preflight_info = asyncio.run(backend.preflight())
        return self.preflight_info

    def _make_backend(self, run_dir: Path, url: str, prompt_path: Path):
        if self.cfg.backend != "claude":
            raise NotImplementedError(
                f"the headless officer runs on claude only, not {self.cfg.backend!r} (agents/watch/codex.py "
                "would need its MCP endpoint relayed the same way)")
        from watch.claude import ClaudeBackend, ClaudeConfig

        cfg = ClaudeConfig(bin=self.cfg.claude_bin, model=self.cfg.model, effort=self.cfg.effort,
                           strong_model=self.cfg.strong_model or self.cfg.model, strong_effort=self.cfg.strong_effort,
                           max_budget_usd=None, allow_other_auth=self.cfg.allow_other_auth)
        return ClaudeBackend(cfg, run_dir, url, self.agent, None, prompt_path, max_turns=self.cfg.max_turns_per_wake)

    def begin(self, ctx: dict) -> None:
        """`ctx`: `sim` (the episode), `epoch`, `run_dir`, `scenario` (title, brief), `end_s`,
        `policy` (the run's parsed policy)."""
        self.ctx = ctx
        self.sim = ctx["sim"]
        off = policy_officer(ctx.get("policy") or {})
        if off is None:
            raise ValueError("the run's policy has no [officer]: nothing would be routed to an officer")
        self.agent = self.agent_given or str(off.get("agent") or DEFAULT_AGENT)
        self.policy = off
        self.handle_alerts = set(((off.get("handle") or {}).get("alerts")) or [])
        self.turn_down = dict(((off.get("handle") or {}).get("turn_down")) or {})
        plays = (ctx.get("policy") or {}).get("plays")
        self.play_codes = list((plays or {}).get("codes") or []) if isinstance(plays, dict) else []
        # rules 28: the triage batching the run's policy asks of the drivers (`[officer.wake]`),
        # where not set by hand, as the live driver takes it from get_policy
        self.policy_wake = with_policy_wake(self.waker.budgets, ctx.get("policy") or {}, self.cfg.triage_given())
        run_dir = ctx.get("run_dir")
        if ctx.get("files") is not None:
            # a team's officers write the same files, each record under its agent (OfficerTeam)
            self._files, self._shared_files = ctx["files"], True
        elif run_dir is not None:
            self._files["log"] = open(Path(run_dir) / "officer.jsonl", "a")
            self._files["calls"] = open(Path(run_dir) / "model_calls.jsonl", "a")
            if self.keep_prompts:
                self._files["prompts"] = open(Path(run_dir) / "model_prompts.jsonl", "a")
        from .sim import HeadlessSession

        self.session = HeadlessSession(self.sim, self.agent, via="http")
        self.poller = Poller(lambda: self.session)
        self.aio = asyncio.new_event_loop()
        info = self.aio.run_until_complete(self.poller.open())
        self.bridge_tools = set(info.get("tools") or [])
        self.log("connected", t_s=0.0, agent=self.agent, cursor=info.get("cursor"), tools=sorted(self.bridge_tools),
                 policy_wake=self.policy_wake)
        if self.kind == "ai":
            self._start_cli(ctx)

    def _start_cli(self, ctx: dict) -> None:
        from watch_officer import build_prompt, make_run_dir
        from watch.claude import FLEETMESH_PREFIX

        from .mcp_relay import LoopThread, Relay, bridge_instructions

        sc = ctx.get("scenario") or {}
        # the brief as scripts/up.sh writes it for a live officer: the title, then the scenario's brief
        brief = f"# {sc.get('title') or ''}\n\n{(sc.get('brief') or '').strip()}"
        self.prompt_text = build_prompt(brief, tasking=False, tool_prefix=FLEETMESH_PREFIX, patterns=self.cfg.patterns)
        if self.role != "one":
            self.prompt_text += ROLE_TEXT[self.role].format(agent=self.agent, watch=self.watch,
                                                            lead=str(self.policy.get("agent") or DEFAULT_AGENT))
        self.cli_dir = make_run_dir(None)
        prompt_path = self.cli_dir / "system-prompt.md"
        prompt_path.write_text(self.prompt_text)
        run_dir = ctx.get("run_dir")
        if run_dir is not None:
            (Path(run_dir) / "officer_prompt.md").write_text(self.prompt_text)
            if self._files.get("prompts"):
                self._write("prompts", {"actor": "officer", "n": 0, "kind": "system", "sha256": _sha(self.prompt_text),
                                        "text": self.prompt_text})
        self.loop_thread = LoopThread("officer")
        defs = self.sim.tool_defs()
        if not self.cfg.patterns:
            # item by item: the model is offered no play to recommend
            defs = [d for d in defs if d.get("name") != "recommend_play"]
        self.relay = Relay(defs, self.agent, bridge_instructions())
        url = self.loop_thread.run(self.relay.start(), timeout=30)
        if self.backend is None:
            self.backend = self._make_backend(self.cli_dir, url, prompt_path)
        else:  # an injected backend (tests) is told where the endpoint is
            for k, v in (("url", url), ("run_dir", self.cli_dir), ("prompt_path", prompt_path)):
                if hasattr(self.backend, k):
                    setattr(self.backend, k, v)
        if hasattr(self.backend, "fleetmesh_tools"):
            self.backend.fleetmesh_tools = set(self.bridge_tools)
        started = self.loop_thread.run(self.backend.start(), timeout=60)
        self.log("backend.start", t_s=0.0, url=url, **{k: v for k, v in (started or {}).items() if k != "argv"})

    def close(self) -> None:
        if self.loop_thread is not None:
            try:
                if self.backend is not None and hasattr(self.backend, "stop"):
                    self.loop_thread.run(self.backend.stop(), timeout=30)
            except Exception as e:  # noqa: BLE001 (closing is best effort)
                self.log("close.error", error=f"{type(e).__name__}: {e}")
            try:
                if self.relay is not None:
                    self.loop_thread.run(self.relay.stop(), timeout=10)
            except Exception:  # noqa: BLE001
                pass
            self.loop_thread.close()
            self.loop_thread = None
        if self.aio is not None:
            self.aio.close()
            self.aio = None
        if self.cli_dir is not None:
            shutil.rmtree(self.cli_dir, ignore_errors=True)
            self.cli_dir = None
        for f in ([] if self._shared_files else self._files.values()):
            try:
                f.close()
            except OSError:
                pass
        self._files = {}

    # ---- records ---------------------------------------------------------------------------

    def _write(self, which: str, rec: dict) -> None:
        f = self._files.get(which)
        if f is not None:
            if self.role != "one":
                rec = {**rec, "agent": self.agent}
            f.write(json.dumps(rec, default=str, ensure_ascii=False) + "\n")
            f.flush()

    def log(self, kind: str, **fields: Any) -> None:
        self._write("log", {"kind": kind, **fields})

    def describe(self) -> dict:
        b = self.backend.describe() if self.backend is not None and hasattr(self.backend, "describe") else None
        return {"id": self.agent, "role": self.role, "watch": self.watch,
                "kind": "model" if self.kind == "ai" else "fake", "backend": self.cfg.backend if self.kind == "ai" else "fake",
                "model": self.cfg.model if self.kind == "ai" else None,
                "strong_model": (self.cfg.strong_model or self.cfg.model) if self.kind == "ai" else None,
                "effort": self.cfg.effort if self.kind == "ai" else None, "escalation": self.waker.escalation,
                "clock": self.clock, "charge": ("tokens (latency.py): each turn its token charge, its k-th call at k "
                                                 "times the run's token charge per call so far" if self.kind == "ai"
                                                 else "as the model officer's turns (fake_officer_time.toml): its k-th "
                                                      "call at first_s + per_call_s x k, the turn ending at its last"
                                                 if self.fake_time is not None
                                                 else "instant (fake-instant): a_s before the first call, c_s between, "
                                                      "a_s after the last"),
                "timing": None if self.kind == "ai" else self.cfg.timing, "fake_time": self.fake_time,
                "latency": self.latency.as_dict(), "poll_s": self.cfg.poll_s, "budgets": asdict(self.waker.budgets),
                "triage_batching_from": {f: ("given" if f in self.cfg.triage_given() else
                                             "policy [officer.wake]" if f in self.policy_wake else "the driver's own")
                                         for f in ("triage_batch_s", "triage_batch_alert_s", "triage_lead_s")},
                "patterns": self.cfg.patterns, "repeat_window_s": self.cfg.repeat_window_s,
                "max_tokens": self.cfg.max_tokens, "max_usd": self.cfg.max_usd,
                "turn_timeout_s": self.cfg.turn_timeout_s,
                "prompt_sha256": _sha(self.prompt_text) if self.prompt_text else None,
                "policy_officer": self.policy or None, "cli": b, "preflight": self.preflight_info}

    def summary(self) -> dict:
        tt = self.totals
        tokens = tt["input"] + tt["cache_write"] + tt["cache_read"] + tt["output"]
        return {"officer_spend": {
            "wakes": tt["wakes"], "turns": tt["turns"], "consults": tt["consults"], "failed_turns": tt["failed_turns"],
            "model_calls": tt["model_calls"], "tool_calls": tt["tool_calls"], "polls": tt["polls"],
            "deferrals": tt["deferrals"],
            "poll_errors": tt["poll_errors"],
            "input_tokens": tt["input"], "cache_write_tokens": tt["cache_write"], "cache_read_tokens": tt["cache_read"],
            "output_tokens": tt["output"], "tokens": tokens,
            "usd": None if tt["usd"] is None else round(tt["usd"], 6),
            "usd_is": "the CLI's own estimate (total_cost_usd); a subscription is not billed by it",
            "wall_s": round(tt["wall_s"], 2), "own_wall_s": round(tt["own_wall_s"], 2),
            "charge_s": round(tt["charge_s"], 2), "token_charge_s": round(tt["token_charge_s"], 2),
            "busy_s": round(tt["busy_s"], 2),
            "verdicts": self.verdicts, "other_tools": self.other_tools,
            # rules 28: of those verdicts, the escalations on items that were the person's already
            # (advice, never a delay), apart; `items` the items it was asked to advise on
            "advice": {**self.advice, "items": len(self.advise_seen)},
            "repeat_verdicts": tt["repeat_verdicts"], "repeat_refused": tt["repeat_refused"],
            "items_in_updates": tt["items_in_updates"],
            "off_watch": self.off, "budget": {"max_tokens": self.cfg.max_tokens, "max_usd": self.cfg.max_usd,
                                              "max_wakes": self.cfg.max_wakes,
                                              "max_wakes_per_hour": self.cfg.max_wakes_per_hour},
            "relay": None if self.relay is None else {"calls": self.relay.n_calls, "refused": self.relay.refused}}}

    # ---- the runner's hooks ------------------------------------------------------------------

    def epoch_s(self, t: float) -> float:
        return float(self.ctx.get("epoch") or 0.0) + t

    def next_stop(self, t: float) -> float | None:
        """The next instant after `t` the officer wants the clock stopped (its poll), or None
        when it is off watch."""
        if self.off is not None:
            return None
        return self.next_poll if self.next_poll > t + 1e-9 else t + self.cfg.poll_s

    def poll(self, t: float) -> None:
        """Read what changed (as agent, through `/mcp`: it keeps the officer on watch)."""
        if self.off is not None:
            return
        self.next_poll = t + self.cfg.poll_s
        self.totals["polls"] += 1
        try:
            changes = self.aio.run_until_complete(self.poller.poll())
        except Exception as e:  # noqa: BLE001 (the watch goes on; a few misses in a row are logged)
            self.totals["poll_errors"] += 1
            if self.totals["poll_errors"] in (1, 5) or self.totals["poll_errors"] % 30 == 0:
                self.log("poll.error", t_s=round(t, 3), error=f"{type(e).__name__}: {e}")
            return
        for c in changes:
            if isinstance(c, dict) and c.get("kind") == "triage.item" and isinstance(c.get("deadline_t"), (int, float)):
                self.wake_deadlines[str(c.get("item"))] = float(c["deadline_t"])
                self.fake_done.discard(str(c.get("item")))  # routed again: a new round to triage
            elif isinstance(c, dict) and c.get("kind") == "triage.item" and c.get("advise") is True:
                # rules 28: the person's already; only its advice is asked for
                self.advise_seen.add(str(c.get("item")))
                self.fake_done.discard(str(c.get("item")))
        changes = self.settle_repeats(changes, t)
        if changes:
            self.waker.add(changes, self.epoch_s(t))
            for change, error in self.waker.take_dropped():
                self.log("change.dropped", t_s=round(t, 3), error=error, change=str(change)[:500])

    def settle_repeats(self, changes: list, t: float) -> list:
        """An alert that came back within the window of the model's own verdict on it gets the same
        verdict at once, from the driver, at this instant (agents/watch/repeats.py); the rest go to
        the wake table. A refused verdict leaves the item to the model."""
        settle, out = self.rulings.split(changes, self.epoch_s(t))
        for c, args in settle:
            try:
                res = self.sim.mcp_http(self.agent, (self.agent, "0.1"), "triage_item", args)
                ok = not res.get("is_error") and "protocol_error" not in res
            except Exception as e:  # noqa: BLE001 (left to the model)
                res, ok = {"error": f"{type(e).__name__}: {e}"}, False
            if not ok:
                self.totals["repeat_refused"] += 1
                self.log("repeat.refused", t_s=round(t, 3), item=args["item"], verdict=args["verdict"],
                         result=excerpt(json.dumps(res.get("structured", res), default=str), RESULT_EXCERPT))
                out.append(c)
                continue
            self.rulings.applied(args["item"])
            self.totals["repeat_verdicts"] += 1
            # in the verdicts too, apart from the officer's own: the audit log's `triage.verdict`
            # records are the officer's (`accepted`) and the driver's repeats (`repeated`, no model call)
            c = self.verdicts.setdefault(str(args.get("verdict")), {"accepted": 0, "refused": 0, "repeated": 0})
            c["repeated"] = c.get("repeated", 0) + 1
            self.log("repeat.verdict", t_s=round(t, 3), item=args["item"], verdict=args["verdict"], note=args["note"])
        return out

    def due(self, t: float) -> Wake | None:
        """The wake to run now, if any (the live driver's choice, on the simulated clock)."""
        if self.off is not None or self.busy:
            return None
        end_s = self.ctx.get("end_s")
        if end_s is not None and t + 1e-9 >= float(end_s):
            return None  # the run ends here: a turn now could act on nothing
        now = self.epoch_s(t)
        if self.waker.exhausted():
            self.go_off(t, "budget: wakes per run")
            return None
        routine = self.lanes["routine"]
        if now < routine.until:
            if now >= self.lanes["consult"].until:
                return self.waker.due(now, escalating_only=True)
            return None
        wake = self.waker.due(now)
        if wake is None and self.waker.deferred and not self._deferred_logged:
            # as the live driver logs it: the hour's wakes are spent; it stays on watch, and what
            # it holds reaches the person at each item's deadline
            self._deferred_logged = True
            self.totals["deferrals"] += 1
            self.log("budget.deferred", t_s=round(t, 3), what="wakes per hour",
                     max_wakes_per_hour=self.waker.budgets.max_wakes_per_hour, pending=len(self.waker.pending))
        if wake is not None:
            self._deferred_logged = False
        return wake

    def go_off(self, t: float, why: str) -> None:
        if self.off is None:
            self.off = {"at_s": round(t, 3), "why": why}
            self.log("off_watch", t_s=round(t, 3), why=why)

    # ---- one wake ------------------------------------------------------------------------

    def turn(self, wake: Wake, rt: Any) -> None:
        """Run the wake's turn on the runner `rt` (`t`, `end_s`, `advance_to(t)`): its tool calls
        at their simulated instants, the world moving meanwhile."""
        self.busy = True
        t0 = rt.t
        try:
            self._wake(wake, rt)
        finally:
            self.busy = False
            self.totals["busy_s"] += rt.t - t0

    def _wake(self, wake: Wake, rt: Any) -> None:
        t0 = rt.t
        now = self.epoch_s(t0)
        self.totals["wakes"] += 1
        escalate = bool(wake.escalate) and now >= self.lanes["consult"].until
        if wake.escalate and not escalate:
            self.waker.unescalate(wake)
        try:
            mine = render_mine(self.aio.run_until_complete(self.poller.mine()), now)
        except Exception:  # noqa: BLE001 (the update goes out without the list)
            mine = ["(could not read your intents: use get_intents with mine)"]
        notes = [] if escalate else list(self.consult_notes)
        # everything waiting for its verdict now, grouped by pattern unless item by item (the
        # driver's read, as the live driver's: it takes none of the officer's time)
        try:
            inbox = self.aio.run_until_complete(self.session.call("get_inbox"))
        except Exception:  # noqa: BLE001 (the update goes out without the list)
            inbox = None
        waiting = render_waiting(inbox, now, patterns=self.cfg.patterns, me=self.me)
        n_waiting = len(waiting_of(inbox, self.me)) if isinstance(inbox, dict) else 0
        self.totals["items_in_updates"] += n_waiting
        text = compose(wake, mine, self.budget_line(wake), notes, now, first=wake.reason == "start",
                       tasking=None, me=self.agent, can_reply=False, waiting=waiting)
        if escalate:
            from watch_officer import CONSULT_HEAD

            text = CONSULT_HEAD.format(why="; ".join(wake.escalate_why), agent=self.agent) + text
        self.log("wake", t_s=round(t0, 3), n=wake.n, reason=wake.reason, why=wake.why, escalated=escalate,
                 escalate_why=wake.escalate_why if escalate else [], changes=len(wake.changes),
                 waiting=n_waiting, update_sha256=_sha(text))
        if self.kind == "fake":
            self._fake_turn(wake, t0, rt, text)
            return
        rec, outcome, err = self._cli_turn(wake, t0, rt, text, escalate, "consult" if escalate else "wake")
        self._after(wake, rec, outcome, err, escalate, rt, text)

    def budget_line(self, wake: Wake) -> str:
        b = self.waker.budgets
        left = max(0, b.max_escalations - self.waker.escalations)
        return (f"Budget: this is wake {wake.n} of at most {b.max_wakes} this run ({b.max_wakes_per_hour} an "
                f"hour); you have up to {b.max_turns_per_wake} tool turns for this update; "
                f"{left} escalations to the senior model left.")

    # ---- a tool call at its instant -------------------------------------------------------

    def _serve(self, rt: Any, at: float, tool: str, args: dict, rec: TurnRecord) -> dict:
        """Move the world to `at` (never back, never past the end), then run the call as the
        officer through the bridge's `/mcp`."""
        at = min(max(at, rt.t), rt.end_s)
        rt.advance_to(at)
        point = forced = None
        if tool == "triage_item" and isinstance(args, dict) and args.get("item") is not None:
            # a verdict is a decision point of the what-if: its n-th on this item, forced where asked
            item = str(args["item"])
            n = self.verdict_n.get(item, 0)
            self.verdict_n[item] = n + 1
            point = f"officer:{item}#{n}"
            forced = self.force.get(point)
            if forced is not None:
                args = {"item": item, "verdict": forced,
                        "note": f"what-if: this verdict forced to {forced} (eval/headless/whatif.py)"}
        try:
            out = self.sim.mcp_http(self.agent, (self.agent, "0.1"), tool, args)
            out = {k: v for k, v in out.items() if k != "ok"}
        except Exception as e:  # noqa: BLE001 (a failed request is the CLI's tool error, not the run's)
            out = {"is_error": True, "structured": {"error": f"{type(e).__name__}: {e}"}}
        self._count(tool, args, out)
        settled = pattern_items(tool, args, out)
        if tool == "triage_item" and not out.get("is_error") and "protocol_error" not in out and isinstance(args, dict):
            # decision rules 31: a pattern's verdict is a ruling on each item it settled
            for item in settled if settled is not None else [args.get("item")]:
                self.rulings.record({**args, "item": item}, self.epoch_s(rt.t))
        call = {"t_s": round(rt.t, 3), "name": tool, "input": args,
                "is_error": bool(out.get("is_error")) or "protocol_error" in out,
                "result": excerpt(json.dumps(out.get("structured", out.get("protocol_error")), default=str), RESULT_EXCERPT)}
        if settled is not None:
            call["settled"] = len(settled)
        # the instant in full (a replay serves the call at exactly this instant), and its point
        call["at"] = rt.t
        if point is not None:
            call["point"] = point
            if settled is not None:
                call["settled_items"] = list(settled)
        if forced is not None:
            call["forced"] = forced
        rec.calls.append(call)
        return out

    def _count(self, tool: str, args: dict, out: dict) -> None:
        self.totals["tool_calls"] += 1
        ok = not out.get("is_error") and "protocol_error" not in out
        if tool == "triage_item":
            v = str(args.get("verdict"))
            c = self.verdicts.setdefault(v, {"accepted": 0, "refused": 0, "repeated": 0})
            settled = pattern_items(tool, args, out)
            if settled is not None:
                # decision rules 31: one call for a pattern, a verdict for each item it settled
                c["accepted"] += len(settled)
                c["refused"] += len((out.get("structured") or {}).get("refused") or [])
                self.totals["pattern_verdicts"] = self.totals.get("pattern_verdicts", 0) + 1
                return
            c["accepted" if ok else "refused"] += 1
            if isinstance(args, dict) and str(args.get("item")) in self.advise_seen:
                self.advice["given" if ok else "refused"] += 1
        else:
            key = tool if ok else f"{tool} (refused)"
            self.other_tools[key] = self.other_tools.get(key, 0) + 1

    # ---- the fake officer -----------------------------------------------------------------

    def _fake_calls(self) -> Iterator[tuple[str, dict]]:
        inbox = yield ("get_inbox", {})
        view = (inbox or {}).get("structured") or {}
        items = waiting_items(view, self.wake_deadlines, self.me)
        ok = lambda out: not (out or {}).get("is_error") and "protocol_error" not in (out or {})  # noqa: E731
        cards = {f"intent:{c.get('id')}": c for c in view.get("pending") or [] if isinstance(c, dict)}
        # rules 28: the items that are the person's already and wait only for advice
        adv = advise_items(view, self.me)
        self.advise_seen |= adv
        alert_of = {str((a.get("triage") or {}).get("item") or f"alert:{a.get('id')}"): a
                    for a in view.get("alerts") or [] if isinstance(a, dict)}
        # the parcels, read once when an item needs one (a turn-down, a failed delivery, a parcel
        # at risk a courier could save)
        # (and, pattern first, a held order of a pattern: an urgent parcel's is named on its own)
        in_pattern = {str(k) for inc in view.get("incidents") or [] if isinstance(inc, dict)
                      for k in inc.get("waiting") or []} if self.cfg.patterns else set()
        needs = any((cls == "held" and item not in adv and turn_down_codes_of(cards.get(item), self.turn_down) is not None)
                    or (cls == "held" and item in in_pattern)
                    or (cls == "alert" and kind == "delivery_failed" and kind in self.handle_alerts)
                    or (cls == "alert" and kind == AT_RISK and offers(alert_of.get(item), "courier"))
                    for item, cls, kind in items if item not in self.fake_done)
        parcels: dict[str, dict] = {}
        if needs:
            out = yield ("get_parcels", {})
            for p in ((out or {}).get("structured") or {}).get("parcels") or []:
                if isinstance(p, dict) and p.get("id"):
                    parcels[str(p["id"])] = p
        pattern: dict[str, str] = {}  # item -> the play line its escalation gives
        if self.cfg.patterns:
            # pattern first: the play its table gives each incident with items waiting, recommended
            # once while none is recommended or in force at its hub, before any verdict; each item
            # of an incident escalated naming it
            # rules 37: a pattern of the area (`hubs`) is the area officer's to answer, once for all
            # its hubs, again when it reaches another; a watch's officer leaves the play to it and
            # gives its own items their verdicts
            rec_hubs = {r.get("incident"): set(r.get("hubs") or []) for r in view.get("recommended_plays") or []
                        if isinstance(r, dict)}
            recs = set(rec_hubs)
            hubs = {p.get("hub") for p in view.get("plays") or [] if isinstance(p, dict)}
            codes = self.play_codes if self.play_codes is not None else default_play_codes()
            pending = list(cards.values())
            mine = {k for k, _, _ in items}
            for inc in view.get("incidents") or []:
                if not isinstance(inc, dict) or not inc.get("waiting"):
                    continue
                iid = str(inc.get("id"))
                area = [str(h) for h in inc.get("hubs") or []]
                if self.role == "watch" and not mine & {str(k) for k in inc["waiting"]}:
                    continue
                if area and iid in recs and not set(area) <= rec_hubs[iid]:
                    recs.discard(iid)  # it reached another hub: recommended again for all of them
                choice = plays_by_pattern.choose(self.play_table, inc, pending, codes, self.play_trend, self._fake_t)
                play = ""
                if all(h in hubs for h in area or [inc.get("hub")]):
                    play = "; a play is in force at its hub"
                elif area and self.role == "watch":
                    play = ("; the area officer's play for it covers it" if iid in recs
                            else "; one pattern of the area, the area officer's to answer")
                elif choice["kind"] in ("limits", "ground_stop"):
                    body = choice["body"]
                    if iid not in recs:
                        why = FAKE_PLAY_WHY.format(why=choice["why"], table=self.play_table.get("name"), family=inc.get("family"))
                        args = {"incident": iid, "kind": body["kind"], "why": why,
                                "control": {k: v for k, v in body.items() if k in ("codes", "lift", "for_s", "recall")}}
                        if body.get("limits"):
                            args["limits"] = body["limits"]
                        if ok((yield ("recommend_play", args))):
                            recs.add(iid)
                    if iid in recs:
                        play = f"; the {body['kind'].replace('_', ' ')} play recommended for it covers it"
                elif choice["kind"] == "controls" and iid not in recs and not (area and self.role == "watch"):
                    # a fault family: the controls the bridge offers on its card, one call each
                    for c in choice["controls"]:
                        b = c.get("body") or {}
                        if ok((yield ("recommend_play", {"incident": iid, "kind": b.get("kind"), "control": b,
                                                         "why": FAKE_PLAY_WHY.format(why=choice["why"], table=self.play_table.get("name"),
                                                                                     family=inc.get("family"))}))):
                            recs.add(iid)
                for k in inc.get("waiting") or []:
                    # an urgent parcel stays outside any play: named on its own (the prompt's odd one out)
                    p = str(((cards.get(str(k)) or {}).get("params") or {}).get("parcel") or "")
                    if p and urgent(parcels.get(p)):
                        continue
                    pattern[str(k)] = FAKE_RECOMMEND_PATTERN.format(line=choice["line"], incident=iid, play=play)
        # decision rules 25 and 26: the controls it recommends for each decision alert in its view,
        # before any verdict (the person's card leads with them): those waiting for it, and those
        # the policy sends straight to the person (`[officer.bypass]`), which it may still advise on
        advice: dict[str, str] = {}
        gusty = gusty_hubs(view)
        in_force = [p for p in view.get("plays") or [] if isinstance(p, dict)]
        for a in view.get("alerts") or []:
            if not isinstance(a, dict) or a.get("kind") in self.handle_alerts or a.get("acked"):
                continue
            tri = a.get("triage") if isinstance(a.get("triage"), dict) else {}
            item = str(tri.get("item") or f"alert:{a.get('id')}")
            if item in self.fake_done:
                continue
            plays, line = fake_alert_advice(a, gusty, in_force, view)
            for c in plays:
                body = c.get("body") or {}
                key = (str(a.get("id")), json.dumps(body, sort_keys=True))
                if key in self.fake_recs:
                    continue
                why = FAKE_ALERT_WHY.format(line=line, kind=a.get("kind"))
                out = yield ("recommend_play", {"incident": f"alert:{a.get('id')}", "kind": body.get("kind"),
                                                "control": body, "why": why})
                if not (out or {}).get("is_error") and "protocol_error" not in (out or {}):
                    self.fake_recs.add(key)
            if line:
                advice[item] = line
        # decision rules 31: the verdicts, given at the end, one per pattern where every item of it
        # waiting gets the same one (the prompt's "one verdict for a pattern")
        verdicts: list[tuple[str, dict]] = []
        for item, cls, kind in items:
            # the bridge's view (decision/mod.rs `inbox_json`) marks an alert the officer handled
            # as with_officer again; the fake remembers its own verdicts and does not repeat one
            if item in self.fake_done:
                continue
            card = cards.get(item)
            parcel = str(((card or {}).get("params") or {}).get("parcel") or "")
            advise = item in adv
            # an item that is the person's already takes only advice (an escalation): it is never
            # turned down or settled (the bridge would refuse either)
            td = turn_down_codes_of(card, self.turn_down) if cls == "held" and not advise else None
            # a parcel already brought back once (a failed drop, a turn-down, a rejection) fails at
            # its next return: not the officer's to end (2026-12-06, fault-failed-delivery)
            last_try = int((parcels.get(parcel) or {}).get("returns") or 0) >= 1
            # a thin battery or payload margin still well inside its band is what the person sends:
            # passed on with "Send", not turned down (2026-12-07; the prompt's "so the person would
            # decide the same")
            inside = td is not None and well_inside(card, td, float(self.play_table.get("inside_frac", 0.2)))
            # a cut-off near with a miss charge: turning it down can cost the miss (the prompt's
            # "What waiting costs": escalated with the stake on line 1)
            staked = cut_off_near(parcels.get(parcel)) if td is not None else None
            if td is not None and not inside and not staked and parcel not in self.fake_turned_down and not last_try \
                    and not urgent(parcels.get(parcel)):
                # not flying is the conservative answer the policy lets it give (the bridge checks
                # again under the run's rules; refused, it passes the order on)
                v = {"item": item, "verdict": "turned_down", "note": FAKE_TURNED_DOWN.format(codes=", ".join(td))}
                if ok((yield ("triage_item", v))):
                    self.fake_done.add(item)
                    if parcel:
                        self.fake_turned_down.add(parcel)
                    continue
            v = fake_verdict(item, cls, kind, set() if advise else self.handle_alerts)
            if advise:
                v["note"] = FAKE_ADVICE_NOTE
            if v["verdict"] == "handled" and kind == AT_RISK:
                # a parcel a courier can still bring in time, whose stake is worth one, is passed
                # on with the courier named; one whose lateness is a harm is passed on whatever its
                # card offers (whoever waits for it is told; agents/watch/prompt.md); any other is
                # a notice
                p = str(item).split("at_risk:", 1)[-1]
                what = worth_a_courier(parcels.get(p))
                # (the bridge raises it high when its lateness is a harm)
                harm = (alert_of.get(item) or {}).get("severity") == "high" or urgent(parcels.get(p))
                if what and offers(alert_of.get(item), "courier"):
                    v = {"item": item, "verdict": "escalated", "note": FAKE_ESCALATED_NOTE,
                         "recommendation": FAKE_AT_RISK_COURIER.format(parcel=p, what=what)}
                elif harm:
                    v = {"item": item, "verdict": "escalated", "note": FAKE_ESCALATED_NOTE,
                         "recommendation": FAKE_AT_RISK_HARM.format(parcel=p, what=what or "late is a harm")}
            if v["verdict"] == "handled" and kind == "delivery_failed":
                # a failed delivery of a parcel whose lateness is harm is never a notice
                p = str(item).split("delivery:", 1)[-1]
                what = urgent(parcels.get(p))
                if what:
                    v = {"item": item, "verdict": "escalated", "note": FAKE_ESCALATED_NOTE,
                         "recommendation": FAKE_FAILED_URGENT.format(parcel=p, what=what)}
            # a decision alert keeps its own advice inside a pattern (its card leads with its controls)
            if v["verdict"] == "escalated" and item in advice:
                v["recommendation"] = advice[item]
            elif v["verdict"] == "escalated" and item in pattern and kind not in FAKE_RECOMMEND_SAFE:
                v["recommendation"] = pattern[item]
            elif v["verdict"] == "escalated" and cls == "held" and item in in_pattern and urgent(parcels.get(parcel)):
                v["recommendation"] = (f"Not read: {parcel} is {urgent(parcels.get(parcel))}, at a pattern's hub: "
                                       "outside any play, yours to weigh (fake officer)")
            elif v["verdict"] == "escalated" and td is not None:
                if inside:
                    v["recommendation"] = (f"Send: held only for {', '.join(td)}, well inside its band over the hard "
                                           "limit (fake officer)")
                elif staked:
                    v["recommendation"] = f"Send? {staked}; held for {', '.join(td)} (fake officer)"
                elif urgent(parcels.get(parcel)):
                    v["recommendation"] = f"Not read: an urgent parcel held for {', '.join(td)}: yours to weigh (fake officer)"
                elif last_try:
                    v["recommendation"] = (f"Not read: its last try, held for {', '.join(td)}; not sending it fails "
                                           "the parcel: yours to weigh (fake officer)")
                else:
                    v["recommendation"] = f"Don't send again: held for {', '.join(td)} as before (fake officer)"
            verdicts.append((item, v))
        by_item = dict(verdicts)
        if self.cfg.patterns:
            for inc in view.get("incidents") or []:
                if not isinstance(inc, dict):
                    continue
                waiting = [str(k) for k in inc.get("waiting") or [] if str(k) in by_item]
                if self.role != "one" and len(waiting) != len(inc.get("waiting") or []):
                    # rules 37: a pattern's one verdict is for every item of it waiting; with
                    # another officer's among them, each of this officer's gets its own
                    continue
                groups: dict[tuple, list[str]] = {}
                for k in waiting:
                    groups.setdefault((by_item[k]["verdict"], by_item[k].get("note"), by_item[k].get("recommendation")), []).append(k)
                main = max(groups.values(), key=len) if groups else []
                if len(main) < 2 or by_item[main[0]]["verdict"] == "turned_down":
                    continue
                # the odd ones out first, on their own (the prompt's step 3), then the pattern's
                odd_ok = True
                for k in [k for k in waiting if k not in main]:
                    if ok((yield ("triage_item", by_item[k]))):
                        self.fake_done.add(k)
                        by_item.pop(k, None)
                    else:
                        odd_ok = False
                if not odd_ok:
                    continue
                out = yield ("triage_item", {**by_item[main[0]], "item": f"incident:{inc.get('id')}"})
                if not ok(out):
                    continue  # (older rules: each on its own, below)
                refused = {str(r.get("item")) for r in ((out or {}).get("structured") or {}).get("refused") or []
                           if isinstance(r, dict)}
                for k in main:
                    if k not in refused:
                        self.fake_done.add(k)
                        by_item.pop(k, None)
        for item, v in verdicts:
            if item in by_item and ok((yield ("triage_item", v))):
                self.fake_done.add(item)

    def _fake_turn(self, wake: Wake, t0: float, rt: Any, text: str) -> None:
        self.n += 1
        rec = TurnRecord(n=self.n, wake=wake.n, purpose="wake", t_s=round(t0, 3), model="fake",
                         charge_basis="fake" if self.clock == "charged" else "paused", update_sha256=_sha(text))
        if self.clock != "charged":
            first, c, after = 0.0, 0.0, 0.0
        elif self.fake_time is not None:
            # as the model officer's turns were charged (fake_officer_time.toml): its k-th call at
            # t0 + first_s + per_call_s * k, the turn ending at its last call
            first = self.fake_time["first_s"] + self.fake_time["per_call_s"]
            c, after = self.fake_time["per_call_s"], 0.0
        else:
            first, c, after = self.latency.a_s, self.latency.c_s, self.latency.a_s
        self._fake_t = t0
        gen = self._fake_calls()
        offset = first
        last = None
        try:
            tool, args = next(gen)
            while True:
                out = self._serve(rt, t0 + offset, tool, args, rec)
                last = offset
                offset += c
                tool, args = gen.send(out)
        except StopIteration:
            pass
        if self.clock != "charged":
            end = t0
        elif last is None:
            end = t0 + (self.fake_time["first_s"] if self.fake_time is not None else 0.0)
        else:
            end = t0 + last + after
        rt.advance_to(min(max(end, rt.t), rt.end_s))
        rec.end_s = round(rt.t, 3)
        rec.charge_s = round(rt.t - t0, 3)
        rec.stop = "success"
        rec.text = f"fake officer: {sum(1 for x in rec.calls if x['name'] == 'triage_item')} verdicts"
        self.totals["turns"] += 1
        self.totals["charge_s"] += rec.charge_s
        self._record_turn(rec, text)

    # ---- the model officer ----------------------------------------------------------------

    async def _cli(self, text: str, deadline: float, escalate: bool):
        try:
            if escalate:
                turn = await self.backend.escalate(text, deadline)
            else:
                turn = await self.backend.turn(text, deadline)
            return turn, None, time.monotonic()
        except BaseException as e:  # noqa: BLE001 (handed to the runner's thread)
            return getattr(e, "turn", None), e, time.monotonic()

    def _cli_turn(self, wake: Wake, t0: float, rt: Any, text: str, escalate: bool, purpose: str):
        """One CLI turn: serve its calls as they come, the k-th at t0 plus k times the run's token
        charge per call so far; the turn ends at t0 plus its own token charge (the module's
        docstring: the clock never reads the wall)."""
        self.n += 1
        rec = TurnRecord(n=self.n, wake=wake.n, purpose=purpose, t_s=round(t0, 3),
                         charge_basis="tokens" if self.clock == "charged" else "paused", update_sha256=_sha(text))
        if self._files.get("prompts"):
            self._write("prompts", {"actor": "officer", "n": self.n, "kind": "update", "sha256": rec.update_sha256,
                                    "text": text})
        held = Intervals()
        w0 = time.monotonic()
        fut = self.loop_thread.submit(self._cli(text, time.time() + self.cfg.turn_timeout_s, escalate))
        calls: "queue.Queue" = self.relay.calls
        step = self.call_step_s()
        k = 0
        while True:
            try:
                call = calls.get(timeout=0.05)
            except queue.Empty:
                if fut.done():
                    break
                continue
            k += 1
            at = t0 + k * step if self.clock == "charged" else t0
            out = self._serve(rt, at, call.tool, call.args, rec)
            call.answer(out)
            held.add(call.wall, call.answered_wall or time.monotonic())
        turn, err, w_end = fut.result()
        # anything still waiting is from a turn that ended without it (interrupted): refused
        while True:
            try:
                left = calls.get_nowait()
            except queue.Empty:
                break
            left.answer({"protocol_error": "the officer's turn ended before this call was run"})
        own_total = own_time(w0, w_end, held)
        rec.wall_s = round(w_end - w0, 3)
        rec.own_wall_s = round(own_total, 3)
        rec.held_wall_s = round(held.covered(w0, w_end), 3)
        if turn is not None:
            rec.model = getattr(turn, "model", None)
            rec.usage = getattr(turn, "usage", None) or None
            rec.num_turns = getattr(turn, "num_turns", None)
            rec.stop = getattr(turn, "stop", None)
            rec.error = getattr(turn, "error", None)
            rec.text = getattr(turn, "text", "") or ""
        if err is not None:
            rec.error = f"{type(err).__name__}: {err}"
        tok = _tokens(rec.usage)
        n_model = int(rec.num_turns or (1 if turn is not None else 0))
        # its token charge (latency.py); a turn with no usage reported (it failed) is charged a_s,
        # as a failed model call is
        rec.token_charge_s = round(self.latency.a_s * max(0, n_model - 1) + self.latency.call_s(tok, len(rec.calls))
                                   if rec.usage else self.latency.a_s, 3)
        end = t0 + max(rec.token_charge_s, k * step) if self.clock == "charged" else t0
        rt.advance_to(min(max(end, rt.t), rt.end_s))
        rec.end_s = round(rt.t, 3)
        rec.charge_s = round(rt.t - t0, 3)
        if rec.usage and rec.calls:
            self.charged_calls += len(rec.calls)
            self.charged_call_s += rec.token_charge_s
        spent_before = self.totals["usd"] or 0.0
        spent_now = (getattr(self.backend, "session_cost_usd", 0.0) or 0.0) + (getattr(self.backend, "consult_cost_usd", 0.0) or 0.0)
        if spent_now or self.totals["usd"] is not None:
            rec.usd = round(max(0.0, spent_now - spent_before), 6)
            self.totals["usd"] = spent_now
        tt = self.totals
        tt["turns"] += 1
        tt["consults"] += 1 if escalate else 0
        tt["model_calls"] += n_model
        for k in ("input", "cache_write", "cache_read", "output"):
            tt[k] += tok[k]
        tt["wall_s"] += rec.wall_s
        tt["own_wall_s"] += rec.own_wall_s
        tt["charge_s"] += rec.charge_s
        tt["token_charge_s"] += rec.token_charge_s or 0.0
        self._record_turn(rec, text)
        return rec, turn, err

    def _record_turn(self, rec: TurnRecord, text: str) -> None:
        d = asdict(rec)
        d["actor"] = "officer"
        d["tokens"] = _tokens(rec.usage)
        self._write("calls", d)
        self.log("turn", t_s=rec.t_s, end_s=rec.end_s, n=rec.n, wake=rec.wake, purpose=rec.purpose, model=rec.model,
                 calls=[f"{c['t_s']:.1f} {c['name']}{' (refused)' if c['is_error'] else ''}" for c in rec.calls],
                 stop=rec.stop, error=rec.error, charge_s=rec.charge_s, text=excerpt(rec.text, 600))

    # ---- after a turn: the live driver's handling, on the simulated clock ------------------

    def _failed(self, t: float, crashed: bool, lane: str) -> str | None:
        now = self.epoch_s(t)
        if crashed:
            self.crashes = [x for x in self.crashes if now - x < 600] + [now]
            if len(self.crashes) > 3:
                return "crashes: the CLI died more than three times in ten minutes"
        state = self.lanes[lane]
        ceiling = self.cfg.error_backoff_max_s
        if lane == "routine" and state.streak and state.wait_s >= ceiling:
            return f"errors: turns kept failing after a {ceiling:.0f} s wait ({state.streak + 1} in a row)"
        state.streak += 1
        state.wait_s = min(self.cfg.error_backoff_s * 2 ** (state.streak - 1), ceiling)
        state.until = now + state.wait_s
        self.log("backoff", t_s=round(t, 3), model=lane, wait_s=state.wait_s, failures_in_a_row=state.streak,
                 crashed=crashed)
        return None

    def _after(self, wake: Wake, rec: TurnRecord, turn: Any, err: BaseException | None, escalate: bool, rt: Any,
               text: str) -> None:
        t = rt.t
        lane = "consult" if escalate else "routine"
        if isinstance(err, LimitReached):
            self.totals["failed_turns"] += 1
            self.go_off(t, f"usage limit: {excerpt(str(err), 300)}")
            return
        if isinstance(err, LockdownBreach):
            self.totals["failed_turns"] += 1
            self.go_off(t, f"lockdown breach: {excerpt(str(err), 300)}")
            return
        if err is not None:  # a crash (BackendCrashed) or anything else the turn raised
            self.totals["failed_turns"] += 1
            self.waker.give_back(wake, self.epoch_s(t))
            stop = self._failed(t, crashed=True, lane=lane)
            if stop:
                self.go_off(t, stop)
                return
            if not escalate:
                try:
                    self.loop_thread.run(self.backend.restart(), timeout=60)
                    self.log("backend.restart", t_s=round(t, 3), why="crashed")
                except Exception as e:  # noqa: BLE001
                    self.go_off(t, f"the CLI could not be restarted: {type(e).__name__}: {e}")
            return
        from watch_officer import misnamed, rename_note

        prefix = getattr(self.backend, "tool_prefix", "")
        bad = misnamed(list(getattr(turn, "refused", []) or []), self.bridge_tools, prefix)
        for r in getattr(turn, "refused", []) or []:
            self.log("lockdown.refused", t_s=round(t, 3), tool=r.get("name"), input=r.get("input"))
        if bad and getattr(turn, "stop", None) != "error":
            self.log("tools.renamed", t_s=round(t, 3), tools=bad)
            note = rename_note(bad, prefix)
            rec2, turn2, err2 = self._cli_turn(wake, rt.t, rt, note, escalate, "renamed")
            if isinstance(err2, (LimitReached, LockdownBreach)):
                self.go_off(rt.t, f"{type(err2).__name__}: {excerpt(str(err2), 300)}")
                return
        if getattr(turn, "stop", None) == "error":
            self.totals["failed_turns"] += 1
            self.waker.give_back(wake, self.epoch_s(t))
            stop = self._failed(t, crashed=False, lane=lane)
            if stop:
                self.go_off(t, stop)
            return
        self.lanes[lane].reset()
        if not escalate and not self.init_logged and getattr(self.backend, "init", None):
            self.init_logged = True
            init = self.backend.init or {}
            self.log("backend.init", t_s=round(t, 3), **{k: v for k, v in init.items() if k != "tools"},
                     fleetmesh_tools=sorted(x for x in init.get("tools") or [] if str(x).startswith("mcp__fleetmesh__")))
            if not self._mcp_ok(init):
                self.go_off(t, "the model cannot reach the bridge's MCP tools (the relay's server is not connected)")
                return
        if escalate:
            calls = ", ".join(c["name"] for c in rec.calls) or "none"
            self.consult_notes.append(
                f"While you were not woken, the senior watch officer ({rec.model}) handled update {wake.n} "
                f"({'; '.join(wake.escalate_why)}). Its tool calls: {calls}. It said: {(rec.text or '').strip()[:800]}")
        else:
            self.consult_notes = []
        tt = self.totals
        tokens = tt["input"] + tt["cache_write"] + tt["cache_read"] + tt["output"]
        if tokens >= self.cfg.max_tokens:
            self.go_off(rt.t, f"budget: max_tokens ({tokens} of {self.cfg.max_tokens})")
        elif self.cfg.max_usd is not None and (tt["usd"] or 0.0) >= self.cfg.max_usd:
            self.go_off(rt.t, f"budget: max_usd ({tt['usd']:.2f} of {self.cfg.max_usd:.2f}, the CLI's estimate)")

    @staticmethod
    def _mcp_ok(init: dict) -> bool:
        if "mcp_servers" not in init:
            return True
        servers = {s.get("name"): s.get("status") for s in init.get("mcp_servers") or [] if isinstance(s, dict)}
        tools = init.get("tools") or []
        return servers.get("fleetmesh") == "connected" and any(str(t).startswith("mcp__fleetmesh__") for t in tools)


# the tools that change nothing (a replay does not serve them again; the polls keep it on watch)
READ_TOOLS = ("get_", "explain_", "preview_")


def recorded_calls(run_dir: Path | str) -> list[dict]:
    """The officer's tool calls of a run that changed something, in the order it made them, each
    with the instant it was served at (`at`; `t_s`, rounded to the millisecond, in a run from
    before 2026-12-07)."""
    out: list[dict] = []
    path = Path(run_dir) / "model_calls.jsonl"
    if not path.exists():
        return out
    with open(path) as f:
        for line in f:
            rec = json.loads(line) if line.strip() else {}
            if rec.get("actor") != "officer":
                continue
            for c in rec.get("calls") or []:
                if isinstance(c, dict) and not str(c.get("name")).startswith(READ_TOOLS):
                    out.append({**c, "at": float(c["at"] if "at" in c else c["t_s"])})
    return out


class ReplayOfficer(HeadlessOfficer):
    """The officer of a run that was, served again (the what-if, eval/headless/whatif.py): it polls
    as an officer does and makes the recorded run's calls again at their instants, the first
    `calls` of them and none from `until_s` on; from `until_s` the fake officer takes the watch
    (the recorded calls name the items of a world that has since changed). With neither limit it
    serves the whole run again, which a deterministic episode answers as it did."""

    def __init__(self, cfg: OfficerConfig, run_dir: Path | str, calls: int | None = None,
                 until_s: float | None = None, clock: str = "charged", keep_prompts: bool = True):
        super().__init__(cfg, clock=clock, keep_prompts=keep_prompts)
        self.source = str(run_dir)
        self.recorded = recorded_calls(run_dir)
        if calls is not None:
            self.recorded = self.recorded[: max(0, int(calls))]
        self.until_s = None if until_s is None else float(until_s)
        self.i = 0
        self.replaying = True
        self.served = 0
        self.rec: TurnRecord | None = None

    def describe(self) -> dict:
        return {**super().describe(), "replayed": {"from": self.source, "calls": len(self.recorded),
                                                    "served": self.served, "until_s": self.until_s,
                                                    "then": "fake" if self.until_s is not None else None}}

    def next_stop(self, t: float) -> float | None:
        nxt = super().next_stop(t)
        if self.replaying and nxt is not None:
            if self.i < len(self.recorded):
                nxt = min(nxt, max(self.recorded[self.i]["at"], t + 1e-6))
            if self.until_s is not None and self.until_s > t + 1e-9:
                nxt = min(nxt, self.until_s)
        return nxt

    def poll(self, t: float) -> None:
        if t + 1e-9 >= self.next_poll:
            super().poll(t)
        if not self.replaying:
            return
        rt = type("At", (), {"t": t, "end_s": float("inf"), "advance_to": staticmethod(lambda _t: None)})()
        while self.i < len(self.recorded) and self.recorded[self.i]["at"] <= t + 1e-9:
            c = self.recorded[self.i]
            self.i += 1
            if self.rec is None:
                self.n += 1
                self.rec = TurnRecord(n=self.n, wake=0, purpose="replay", t_s=round(t, 3), model="replay",
                                      charge_basis="replay")
            self._serve(rt, t, str(c["name"]), c.get("input") or {}, self.rec)
            self.served += 1
        if self.until_s is not None and t + 1e-9 >= self.until_s:
            self.replaying = False
            self.log("replay.end", t_s=round(t, 3), served=self.served, then="fake")
        if self.rec is not None and (not self.replaying or self.i >= len(self.recorded)):
            self.rec.end_s = round(t, 3)
            self.rec.stop = "success"
            self.rec.text = f"replay of {self.source}: {len(self.rec.calls)} calls"
            self._record_turn(self.rec, "")
            self.rec = None

    def due(self, t: float) -> Wake | None:
        return None if self.replaying else super().due(t)

    def close(self) -> None:
        if self.rec is not None:
            self.rec.stop = "success"
            self._record_turn(self.rec, "")
            self.rec = None
        super().close()


class OfficerTeam:
    """The officers of one run under `[officer.watches]` (rules 37): the area officer (the policy's
    `agent`) and one officer per watch, each a `HeadlessOfficer` with its own agent id, session,
    wakes and budgets. They write the run's officer files together, each record under its `agent`,
    and their spend is summed (`officer_spend`, with each officer's own under `by_officer`). The
    runner steps them with `TeamStepper` (run.py): their turns overlap in simulated time."""

    def __init__(self, lead: HeadlessOfficer, watches: dict[str, HeadlessOfficer], by: str):
        self.lead = lead
        self.watches = watches
        self.by = by
        self.members: list[HeadlessOfficer] = [lead, *watches.values()]
        self._files: dict[str, Any] = {}

    @property
    def kind(self) -> str:
        return self.lead.kind

    @property
    def off(self) -> dict | None:
        """The first officer that went off watch before the others, if any (the run is flagged)."""
        offs = [{**m.off, "agent": m.agent} for m in self.members if m.off is not None]
        return min(offs, key=lambda o: o["at_s"]) if offs else None

    def set_end(self, end_s: float) -> None:
        for m in self.members:
            m.ctx["end_s"] = end_s

    def preflight(self) -> dict:
        # one CLI, one login: checked once
        info = self.lead.preflight()
        for m in self.members[1:]:
            m.preflight_info = info
        return info

    def begin(self, ctx: dict) -> None:
        run_dir = ctx.get("run_dir")
        if run_dir is not None:
            self._files["log"] = open(Path(run_dir) / "officer.jsonl", "a")
            self._files["calls"] = open(Path(run_dir) / "model_calls.jsonl", "a")
            if self.lead.keep_prompts:
                self._files["prompts"] = open(Path(run_dir) / "model_prompts.jsonl", "a")
        for m in self.members:
            m.begin({**ctx, "files": self._files if run_dir is not None else None})

    def describe(self) -> dict:
        return {**self.lead.describe(),
                "team": {"by": self.by, "area": self.lead.agent, "watches": {w: m.agent for w, m in self.watches.items()},
                         "officers": len(self.members)},
                "officers": [m.describe() for m in self.members]}

    def summary(self) -> dict:
        each = {m.agent: m.summary()["officer_spend"] for m in self.members}
        total = _sum_spend(list(each.values()))
        total["off_watch"] = self.off
        total["budget"] = {"each": True, **each[self.lead.agent]["budget"]}
        total["by_officer"] = each
        return {"officer_spend": total}

    def close(self) -> None:
        for m in self.members:
            try:
                m.close()
            except Exception:  # noqa: BLE001 (closing is best effort)
                pass
        for f in self._files.values():
            try:
                f.close()
            except OSError:
                pass
        self._files = {}


def _sum_spend(parts: list[dict]) -> dict:
    """Several officers' spend as one: numbers added (a spend no officer reported stays None),
    tables added key by key, the rest the first's."""
    out: dict[str, Any] = {}
    for part in parts:
        for k, v in part.items():
            if isinstance(v, bool) or isinstance(v, str):
                out.setdefault(k, v)
            elif isinstance(v, (int, float)):
                out[k] = round((out.get(k) or 0) + v, 6)
            elif isinstance(v, dict) and all(isinstance(x, (int, float, dict)) or x is None for x in v.values()):
                out[k] = _sum_spend([out[k], v]) if isinstance(out.get(k), dict) else _sum_spend([v])
            else:
                out.setdefault(k, v)
    return out


def make_team(cfg: OfficerConfig, watch_cfg: OfficerConfig, watches: list[str], by: str, prefix: str,
              clock: str = "charged", keep_prompts: bool = True, force: dict[str, str] | None = None) -> OfficerTeam:
    """The area officer (`cfg`) and one officer for each of `watches` (`watch_cfg` each, its agent
    `<prefix><watch>`), all of one kind."""
    from dataclasses import replace

    lead = make_officer(replace(cfg), clock=clock, keep_prompts=keep_prompts, force=force)
    if lead is None:
        raise ValueError("a team of officers needs an officer kind (--officer)")
    lead.role = "area"
    mine = {}
    for w in watches:
        m = make_officer(replace(watch_cfg, kind=cfg.kind, patterns=cfg.patterns, timing=cfg.timing), clock=clock,
                         keep_prompts=keep_prompts, force=force)
        m.role, m.watch, m.agent_given = "watch", w, f"{prefix}{w}"
        mine[w] = m
    return OfficerTeam(lead, mine, by)


def make_officer(cfg: OfficerConfig, clock: str = "charged", keep_prompts: bool = True,
                 replay_from: str | None = None, replay_calls: int | None = None,
                 replay_until_s: float | None = None, force: dict[str, str] | None = None) -> HeadlessOfficer | None:
    mine = {k: v for k, v in (force or {}).items() if k.startswith("officer:")}
    if replay_from:
        # the recorded officer, then the fake (whatif.py)
        cfg.kind, cfg.patterns = "fake", patterns_of(cfg.kind)
        cfg.timing = "model"
        off: HeadlessOfficer = ReplayOfficer(cfg, replay_from, calls=replay_calls, until_s=replay_until_s,
                                             clock=clock, keep_prompts=keep_prompts)
        off.force = mine
        return off
    if cfg.kind == "none":
        if mine:
            raise ValueError("a forced verdict needs an officer on the run")
        return None
    if cfg.kind not in OFFICERS:
        raise ValueError(f"unknown officer {cfg.kind!r} (one of {', '.join(OFFICERS)})")
    if cfg.kind.endswith("-items"):
        cfg.kind, cfg.patterns = base_kind(cfg.kind), False
    if cfg.kind == "fake-instant":
        cfg.kind, cfg.timing = "fake", "instant"
    off = HeadlessOfficer(cfg, clock=clock, keep_prompts=keep_prompts)
    off.force = mine
    return off


__all__ = ["OFFICERS", "OfficerConfig", "HeadlessOfficer", "Intervals", "own_time", "label", "parse_label",
           "make_officer", "make_team", "OfficerTeam", "ROLES", "ReplayOfficer", "recorded_calls", "waiting_items", "fake_verdict", "policy_officer", "PreflightError", "BackendCrashed",
           "base_kind", "patterns_of", "Budgets", "WINDOW_S", "wakes_per_hour"]
