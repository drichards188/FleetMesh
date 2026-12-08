# The AI watch officer: triage before the person

Status: design draft, 2026-11-26. The maintainer's direction: deterministic code raises the
alerts and holds; the AI watch officer triages them; only what it cannot confidently handle
reaches the person's Inbox, with its recommendation; the person audits everything else in the
order log. Section 11 is the build order.

## 1. Purpose

FleetMesh asks whether human judgment over consequential decisions stays meaningful as one
person supervises more and more vehicles. Under rules 2 to 6 the answer so far is management by
exception: routine deliveries run with no person, automation waits out what it can, and the rest
reaches the person as an Inbox item (a held order, or an issue alert). At 54 vehicles that is
already a steady stream; at thousands it is more than one person can read.

The watch officer is the second filter. It reads every item the engine and automation raise,
handles the ones it can within fixed limits, and passes on the rest with a recommendation. The
person sees fewer items, each with a pre-read. The cost to measure (phase 8) is the officer's
misses: what it handled that a person should have decided.

This changes what reaches the person; it does not change who may approve. The officer never
approves anything.

## 2. The flow

```
rules and policy (fleetmesh-decide)      automation (delivery_rt.rs)
  held order: tier "human"                 issue: drop_not_clear, delivery_failed, ...
            \                                /
             +--------- triage queue -------+
                            |
                    the watch officer
             /              |                 \
        handled         escalated            not triaged in time
   (logged, in the    (Inbox, with the      (Inbox, marked untriaged:
    order log only)    officer's note)       the deadline is deterministic)
```

Every item a person would have seen enters the triage queue first. The officer takes it, then
either handles it (section 4), or escalates it with a recommendation. An item the officer has not
triaged by its deadline goes to the Inbox anyway (section 5). With no officer on the run (the
menu's AI: none), there is no triage queue and the Inbox works as it does today; the two are the
arms phase 8 compares.

## 3. What the officer may handle

A deviation is the officer's to handle only when it passes all four tests; failing any one sends
it to the person:

1. **The response is already decided.** The policy or a standing instruction covers the case, or
   the answer is the conservative default (hold, keep the parcel, return to the hub). Handling it
   carries out a decision already made.
2. **It is cheap to undo.** A parcel delayed is recoverable; a boat over a shoal at low water,
   a release over people, a vehicle landed off-site are not.
3. **It accepts no new risk**, for the fleet or for anyone outside it. A held order is the
   engine saying this order crosses the line the policy pre-accepted; going ahead with it is
   someone accepting that risk, which is the person's.
4. **Its inputs can be trusted.** With navigation untrusted, a spoof suspected, sensors that
   disagree or a degraded traffic picture, the officer reasons from the same bad data, so its
   confidence is worth nothing.

The policy sets the most the officer may handle (which item kinds and reason codes it may take at
all, section 6). The officer's own confidence can only lower that, never raise it: an officer
unsure of an item escalates it.

How the current items sort (the policy file settles each; disruptions.md section 8 has every
alert kind, held code, pattern family and disruption, and the load behind each choice):

| The officer handles | The person decides |
| --- | --- |
| `drop_not_clear`, `delivery_failed`: a retry later, or another approved delivery point (an urgent parcel's failure is the person's) | `TIDE_SHALLOW`: send the boat or wait; a hold for marginal weather (risk against service, one limits play for a pattern) |
| `parcel_no_vehicle`, `zone_not_approved`: wait, or offer the parcel again | `ENERGY_MARGIN_THIN` on an urgent parcel: service against safety |
| many alerts with one cause (a tower out, a gust front): one incident | a suspected spoof or jam, `spoof_suspected` (rules 19: a vessel's own sensors contradict its position; the stronger model wakes at once): the inputs are in doubt |
| a traffic conflict automation is already waiting out; `fleet_conflict`, `return_held` | `traffic_broadcast_disagrees`, a degraded picture: the inputs are in doubt |
| the notices (2026-12-02): `lost_link` its failsafe answers, `not_moving`, `left_task`, `task_failed`, `ack_timeout`, `traffic_noncooperative_near` automation keeps clear of; from 2026-12-06 `nav_monitor` (the monitor's own order is decided as any order is) and `hold_energy` (automation put the aircraft first into its hub) | a vehicle silent past the limit: a loss to confirm (the Review); `return_failed`, a vehicle automation stopped bringing home (the officer's until 2026-12-06) |
| a held order it turns down (section 4): `GEOFENCE_RESTRICTED`, `ENERGY_MARGIN_THIN`, `PAYLOAD_NEAR_MAX`, and from 2026-12-06 `TIDE_DOCK_LEVEL` (`SEP_TRAFFIC_UNKNOWN` from 2026-12-06 to rules 30, when automation began to wait for a fresh picture itself) (the gust's margin left the list: that is the person's call) | a `land_now` away from a hub or landing area; an `abort` |
| | anything where rules conflict, or its own proposal was refused |

## 4. What the officer may do

- **Act through orders.** It proposes orders (`propose_intent`, as today), which go through the
  rules and the policy like anyone's: an order in an auto tier runs, one in a human tier waits for
  the person like any agent's proposal.
- **Group.** It turns many held orders with one cause into one group order (one decision covering
  many vehicles: the 30 drones held for gusts become "return all 30 to the hub"), which reaches
  the person as one item. A group order is one ordinary order naming several vehicles
  (`Engine::grouping`, rules 34); MCP's `make_group` only makes the console's groups and is not
  this.
- **Turn down the dispatcher's held order** that adds exposure (a `deliver` or a `pickup`), with
  its reason, optionally proposing the safer order that replaces it. The officer
  gains no authority over another's order: the dispatcher (the bridge's own automation, agent
  `dispatcher`) withdraws its own proposal, which it may already do (`AgentPort::withdraw`, owner
  only), with the officer's reason. The job's next proposal waits the scenario's `retry_after_s`
  (under rules 28 the vehicle waited with it, a turned-down delivery's parcel still aboard; from
  rules 29, `TURN_DOWN_AS_REJECTION_SINCE`, it ends as a person's rejection does: the parcel stays
  at its hub or comes back, and the vehicle is free at once), and the turn-down counts as
  one of the parcel's tries, so a parcel that never improves fails after its tries (a
  `delivery_failed` issue) rather than being offered for ever. Only the dispatcher's orders, never an operator's or another
  agent's, and never a safety order (`land_now`, `abort`, `return_to_hub`, `hold`): withdrawing
  one can raise exposure, so those always reach the person. The policy grants it per kind and
  reason code (section 6).
- **Mark an issue handled**, with what it did (the orders it proposed, or "no action, because")
  and why.
- **Escalate**, with a recommendation the person can check in seconds: bottom line first, the
  facts with their ages, what it would do and why it did not.
- **Never approve.** The engine refuses an approval from any agent, as it does today.

## 5. When the officer is slow, stalled or gone

The triage deadline is deterministic and the bridge's, never the officer's: an item not triaged
within `triage_deadline_s` of entering the queue (a policy value; a first draft of 60 s for an
issue, 30 s for a held order, less than `approval.expire_s`; `sim/policy.toml` gives 90 s and 60 s, since a model's turn with its tool calls takes tens of seconds) goes to the Inbox marked
"untriaged". The same holds for every item at once when the officer's session drops, its budget
is spent or it hits a usage limit: nothing waits on a silent officer. An urgent item (a safety
order, a high-severity alert) bypasses triage and goes straight to the person.

From rules 28 (`OFFICER_ADVISES_SINCE`, disruptions.md section 8.9) the officer delays nothing it
cannot settle: an alert outside `[officer.handle] alerts` and an order it may not turn down go to
the person at once (`triage.routed` with `advise`), and its escalation on one is advice the card
shows when it comes. Presence is read from its answers as well as its polls: an officer that holds
an item and makes no call but its change feed's poll for `[officer] answer_within_s` is off watch
until it acts again. The deadlines (`sim/policy.toml`: 150 s for an order, 300 s for an alert)
and the drivers' batching (`[officer.wake]`) are set from the measured turn (median 36 to 43 s,
90th percentile 95 to 127 s).

## 6. The policy

The policy file says what the officer may take, so the limit is the maintainer's, logged at the
start of every run and replayed like every other routing decision. A draft shape:

```toml
[officer]
enabled = true                 # with no officer on the run, nothing is queued for triage
triage_deadline_s = { issue = 60, held = 30 }
# the issues it may handle (the rest escalate untouched)
issues = ["drop_not_clear", "delivery_failed", "parcel_no_vehicle", "return_failed", "traffic_conflict"]
# held orders it may reject or replace, by kind and reason code; never a safety kind
reject = { kinds = ["deliver", "pickup"], codes = ["ENERGY_MARGIN_THIN", "PAYLOAD_NEAR_MAX", "WX_GUST_LIMIT_MARGINAL"] }
# straight to the person, never queued
bypass = { kinds = ["land_now", "abort"], severity = ["high"] }
```

## 7. What the person sees

- **The Inbox** holds only what was escalated or not triaged in time. An escalated card leads
  with the officer's recommendation (bottom line, facts with ages), then the engine's checks as
  today. An untriaged card says so. Its Needs you holds only what the person must decide now
  (2026-12-02): approvals, losses to confirm, a play the officer recommends, and the alerts where
  automation stopped and left a choice; a notice of what automation or a vehicle is already doing
  is For information, folded while the officer is on the run, and the officer's to settle.
- **The order log** lists every order and every triaged item, with a filter for "handled by the
  officer": what the item was, what the officer did (the orders it proposed or had withdrawn, with
  their ids), its reason, and the time it took. That is the person's audit, by hand, whenever they
  choose. Nothing the officer handled is sampled into the Inbox (the maintainer's choice); phase 8
  measures the officer's misses against the scenarios' reference decisions. Today the Inbox's
  Decisions tab shows only the latest 50 orders (`PUSH_INTENTS`) with no filter, and the Log is
  the command log of dispatched orders, with no proposer: the audit view is new work (a
  `GET /api/triage` history and the full `GET /api/intents`, filtered by who handled what).
- **The Officer drawer** (TaskingPanel) stays the person's channel to the officer: requests, and
  its answers.
- **The officer's summary** (2026-12-02, `post_summary`) heads the Inbox: what is happening,
  what it settled and is watching, and what the person must decide now, with its age. It is how
  the person keeps up with what the officer settles; it decides nothing, and a decision still
  reaches the person as its own item.
- **A long silence asks the person** (2026-12-02): one of ours silent five minutes raises
  `silent_long` beside its lost link, straight to the person, whose card offers to flag it for the
  Review or keep waiting. The lost link itself is a notice the officer settles.

## 8. The log and replay

Each triage step is a logged event, so replay re-derives what reached the person and when:
the item entering the queue, the officer's verdict (handled, escalated, turned down) with its
reason, and the deadline passing. Alerts are derived from state on every read and never logged
today (only an issue's raising is, as a `delivery.event`), so the bridge keeps a triage record of
its own, keyed by the alert's id (stable while its condition lasts) or the order's id. The routing (queued, bypassed, deadline) is deterministic
from the logged policy and the logged times; the officer's verdicts are inputs, logged by value,
as an operator's decisions are. The behaviour is gated on a named constant
(`OFFICER_TRIAGE_SINCE`) and replay learns it in the same change (docs/design/rules-versioning.md).

## 9. The officer's side

`agents/watch_officer.py` as ported, with:

- **Its wake table** (`agents/watch/wake.py`) extended to the triage queue: a new item wakes it;
  items that arrive together are given to it together, so it can see one cause behind many.
- **Its prompt** (`agents/watch/prompt.md`) given section 3's tests, the handle-or-escalate duty,
  and the shape of an escalation.
- **New tools** for the verdicts (handle an issue, escalate an item, reject or replace a held
  order), each refused by the bridge outside what the policy grants.
- **Its model:** the routine model triages; the stronger one takes what the wake table escalates
  (a suspected spoof), as today.

It runs on the person's own Claude Code or Codex login, as before; FleetMesh never sees the
credentials.

**Handling more, waking less (2026-12-05).** A wake costs a model turn, and a busy fleet raises
an item every twenty seconds or so; an officer woken per item spent its hourly budget in half an
hour and left the rest to reach the person untriaged. Three changes, all on the officer's side
(no rules change):

- **One wake takes the batch.** A triage item does not wake the officer at once: it waits up to
  20 s (a held order) or 45 s (an alert) for others to arrive with it, never later than 30 s
  before its own deadline, and a grave one (a lost link, a failsafe) wakes it after the usual 3 s
  coalescing. The wake reads the whole Inbox and its prompt opens with every item now waiting for
  a verdict, soonest deadline first, grouped under the patterns they belong to, and asks for a
  verdict on each in that turn (`agents/watch/picture.py` `render_waiting`).
- **A ruling stands for 10 minutes.** An alert that comes back within 600 s of the officer's own
  ruling on it (a flapping lost link, a conflict that clears and returns) is given the same verdict
  by the officer's driver without a new model turn, its note saying so and quoting the ruling
  (`agents/watch/repeats.py`). Only a model's ruling starts the window; held orders are never
  repeated (each is a new order). Each repeat is logged in the officer's log (`repeat.verdict`,
  `repeat.refused` when the bridge refuses it, which leaves the item to the next wake).
- **Budget from evidence.** The heartbeat is 300 s, not 60 (a busy fleet always has news, so a
  60 s heartbeat woke the officer every minute with nothing new to triage), and the hourly wake
  budget 90: with batching, the busiest hour of the fake officer's nine headless runs (three
  scenarios, three seeds, no budget) took 65 wakes and coastal-boat's 31; 60 ran out before
  harbour-city's hour did.

Nothing is silently dropped: an item the officer has not settled by its deadline still reaches
the person, marked untriaged, as before.

**Pattern first.** When items waiting share one cause at one hub (an incident, incidents.md), the
officer recommends the play for it once (`recommend_play`), escalates the items of it with one
line naming the pattern and the play, and triages the odd ones out at that hub on their own. The
incident carries the officer's own open items of it (`waiting`, 2026-12-05) so a wake can answer
the pattern in one go. Our own fleet's spacing (`SEP_HUB_ZONE`, `SEP_MARGINAL`, codes the
automation waits out) rides along with another cause in grouping: a delivery held for the gust at
its zone and the hub's sequencing is the gust's (incidents.md section 2). The incident view is not
logged, so this changes no replay. Where no pattern covers an item and the call is the person's,
it escalates the item on its own with its recommendation. The officer never adopts a play. A watch
can be run item by item (`--officer ai-items`, `fake-items` headless): the prompt loses its
incidents section and `recommend_play` is withheld, which is the arm a pattern-first watch is
measured against.

**Cutting the person's load (2026-12-05, bd fleetmesh-1bm, fleetmesh-enc).** In harbour-city the
AI officer, pattern first, left the person's cards where they were (36 an hour alone, 35 with it).
What reached Needs you were held orders the policy keeps for the person, which no verdict but an
escalation can pass on; of 85 single cards in three AI run-hours, 26 were the dock's boats held
together for the current and a ship's closest approach (two families, so in no pattern), 32 low
visibility in the hour's last ten minutes (alone, or beside other traffic, or before its pattern
had formed), and 14 routes into the street fair's restriction, which the careful person rejects
every time and the officer escalated with "Don't send". Its escalations the person did not need
were notices: 22 `traffic_conflict` and 7 `traffic_noncooperative_near` alerts about a silent
aircraft lingering at the Marina, each escalated with "Look at the silent aircraft". Five changes:

- **A pattern of several causes** (incidents.md section 2): items held for the same mix of
  families at one hub are a pattern of their own, so the boats are one card a time.
- **The policy lets the officer turn down a route into an active restriction**
  (`GEOFENCE_RESTRICTED` in `[officer.handle.turn_down] codes`): not flying answers it, and a
  turn-down counts as a try as the person's rejection does. A hold of it beside other traffic is
  still the person's.
- **Our own spacing rides along in a turn-down** (rules 23, `TURN_DOWN_SPACING_SINCE`): an order
  held for a code the officer may turn down and for the hub's sequencing or our own routes
  (`SEP_HUB_ZONE`, `SEP_MARGINAL`, `SEP_ROUTE_CONFLICT`) is the officer's to turn down, as that
  spacing rides along in a pattern; spacing alone never is. In the first AI runs with the changes
  above it was 3 of the 22 held orders escalated in a one-site hour and 3 of 13 in half an hour at
  four sites. Replay checks a turn-down under the log's rules.
- **The prompt** settles other traffic automation keeps clear of even when it lingers (said once
  in the summary), turns down what the policy lets it turn down when not sending is plainly right,
  escalates a pattern of several causes with one line, and names an order offered again for the
  same reasons ("Don't send again: the same current and ship as at 12:04").
- **Due first** (bd fleetmesh-enc): the update names the items within 45 s of their deadline
  (`Due first`, agents/watch/picture.py `due_first`), and the prompt has the officer give them their
  verdicts from the update before it reads anything, several at once. A held order whose codes
  alone say it should not go is turned down there too, after one look at its parcel: in the first
  runs the officer escalated such routes "Not read" when they were due first and turned them down
  when it had time to read them.

**With more sites** (2026-12-05) the headless officer's hourly wake budget is the live driver's 90
at one site and, from two sites, the most its batching can use: one wake per held order's batch
wait, 180 an hour at 20 s (agents/watch/wake.py `wakes_per_hour`). A budget spent before
the hour is out leaves the rest of the hour's items to reach the person untriaged; a larger one is
never used, since an item waits its batch before it wakes the officer. With no budget the scripted
officer took 82 wakes in a four-site harbour-city hour (18 in its busiest ten minutes) and 117 in an
eight-site one (25), so 90 would have run out at four sites in a busy hour and at eight within the
hour. The update lists up to 60 waiting items; the busiest wake of those runs had 35. Its token
budget is 40 million a site (eval/headless/run.py `officer_max_tokens`): each wake reads an update
that grows with the sites, and both four-site AI runs of the expert demo ran out of a flat 40
million at 3,317 s and 3,547 s, after which every item reached the person untriaged. The first
eight-site AI run was stopped by hand after 17 minutes of wall time, when that was seen, since it
would have run out sooner; the batch reported it as failed with the error "running", because a
SIGTERM ended the runner before it wrote anything down. The runner now writes a stop down as the
run's error ("stopped by SIGTERM") and closes the episode and the officer.

**What waiting costs** (rules 22, 2026-12-05): each held order about a priced parcel carries its
`stake` (delivery-orders.md section 13), and the update shows its line after the order ("at stake:
connection: 12 min to its cut-off; $6.80 at stake, $15.00 more if it is missed"; agents/watch/
picture.py, both drivers). The prompt has the officer read it before settling or turning down
anything about that parcel: a turn-down sends the parcel back to wait and can cost the miss, so a
large miss near its cut-off with sending possibly right is escalated with the stake in line 1, and
such an order gets its verdict early. The stake weighs service; it never makes an order safe.

## 10. Measurement (phase 8)

The two arms on the same scenario and seed: the person alone (AI: none), and the person with the
officer. At each fleet size:

- items reaching the person, per hour, and the attention cost of each;
- items the officer handled, and its misses: handled items whose reference decision
  (`reference.toml`) was the person's, or whose outcome went wrong;
- time from an item entering the queue to the person seeing it, and how many hit the deadline;
- the person's decisions on escalated items against the reference;
- the person's reliance on the officer: following its right advice and overriding its wrong
  advice, scored on planted items (evaluation.md sections 6 and 7);
- value per operator-hour and harm in each arm (evaluation.md).

Built (2026-12-05, eval/measure/METRICS.md sections 3.9 and 3.10, measure-5): the person's load
beside throughput and risk in one table (alerts and holds raised, the share the officer settled,
cards reaching Needs you per hour split into pattern cards and single items, items per pattern
card, the peak in five minutes, untriaged releases, the person's decisions per hour and per
delivery, beside value per hour, capture, cost per delivery and tier 1 and 2 harm), read from the
runner's record of the person's Inbox with the console's own rules; and the important calls: an
item is important when the policy reserves it for the person or simulator truth shows tier 1 or 2
harm on its vehicles after it; recall over those, every miss listed with why, the precision of the
escalations, and what truth says followed what the officer settled. The batch that compares the
person alone, with the officer item by item, and with the officer pattern first is
`eval/headless/batches/officer-demo.toml`. Open: the planted items and their signal detection
scoring (d', criterion), the reliance measures and the person's decisions against the reference
(fleetmesh-ivb.7).

## 11. Build order

Steps 1 to 5 are built (rules 7, 2026-11-26 and 27): the triage in the bridge; `triage_item` with
all three verdicts, a turn-down being the dispatcher's own withdrawal; the officer woken by
`triage.item` changes, with the four tests in its prompt; `AI=claude` or `codex` on `make start`
and `make up` and an AI choice in the menu (`scripts/up.sh` starts the officer once the bridge
answers, after checking its CLI's login, and an officer that stops leaves the stack running); and
the console's escalated and untriaged cards and its Officer log. Step 6 (phase 8's measures) is
built in part (2026-12-05, section 10): the flood and the important calls; the planted items are
open.

1. Policy `[officer]` and the triage queue in the bridge (queue, deadline, bypass), logged, with
   replay, behind `OFFICER_TRIAGE_SINCE`; Inbox filtering. With no officer, no change.
2. The officer's verdict tools over MCP (handle, escalate, reject, replace), refused outside the
   policy; the engine's narrow reject authority.
3. The officer: wake table, prompt, tools.
4. The launcher: an AI choice for each scenario (Claude, Codex, none), starting the officer
   against the scenario's bridge.
5. The console: the escalated card, the untriaged mark, the order log's officer filter.
6. Phase 8 measures for both arms.

## 12. Open questions

1. Which reason codes the officer may reject at first. The table in section 3 is a starting
   point; the policy file is where it is decided.
2. Whether the officer may reject the operator's own held submissions, or only agents' (the
   dispatcher's). The draft: agents' only.
3. Whether a grouped order counts as one item or as many for the attention measure
   (attention-cost.md, open question 6).
4. The deadlines: long enough for a model turn (tens of seconds with tools), short enough that a
   held order does not expire waiting.

## 13. Several officers: a watch each, under an area officer (rules 37)

One officer over one site keeps up. One officer over four sites does not: on a four-site windy
hour the scripted officer was in a turn for 3,462 of the hour's seconds and 367 of its verdicts
were refused because the item had already left it (its deadline passed while it worked through
the others). Its turns are serial, so its load grows with the fleet while each item's deadline
does not. A policy with `[officer.watches]` gives each watch its own officer:

- **A watch** is a site of the scenario, a hub, or a named group of hubs (`groups`). Its officer
  is the agent `<agent_prefix><watch>`. An item is of the watch of its vehicle's hub (an alert:
  of the hub it names); the bridge writes that in the routing record's input (`watch`) and the
  officer it went to in the route (`to`).
- **Routing** (`officer::route_among`): to its watch's officer when that officer is on watch,
  else to the area officer (the policy's `agent`), else to the person as with no officer. Each
  officer's presence is its own: one that stops polling, or polls without answering, is off, and
  only what it held is released to the person.
- **Who may say what.** An officer gives verdicts on its own items. The area officer may give one
  on any item an officer holds. Nobody may do more than `[officer.handle]` allows one officer,
  and no officer approves anything: the hierarchy divides the triage, not the authority.
- **A pattern of the area.** One cause at `area_min_hubs` hubs at once (a family in
  `area_families`: a weather cell, a backhaul's outage) is one incident, `<family>@area`, naming
  its hubs. The area officer is woken for it (the feed's `pattern.area`, again when it reaches
  another hub) and recommends one play; the person adopts it once (`POST /api/plays` with
  `hubs`), which is a play at each hub, each logged and lifted as any other, under one
  `operator.action`. A watch's officer leaves that play to the area officer and gives its own
  items of the pattern their verdicts.
- **Each officer sees its own.** `get_inbox` names each item's officer; an officer's change feed
  carries the triage items that are with it, and the driver's update lists those.
- **Replay** re-derives every routing from the officers on watch at that instant, and checks each
  verdict was by the item's officer or the area officer.

Headless: `--officer-watches site|hub` (run.py) adds the table to the run's policy and puts one
officer of the run's kind on each watch (`OfficerTeam`, officer.py), each with a one-site budget.
With `--sites N` a watch is one copy of the sites. Their turns overlap in simulated time
(`TeamStepper`: one thread a turn, one running at a time, the world moved to the earliest instant
anything waits for), so a run is the same on every machine. `officer_spend` is the officers'
together, each one's own under `by_officer`. Live, each officer is a `watch_officer.py --agent
<id>` whose id the bridge admits (`FLEETMESH_AGENTS` in a dev run).

Not built: a watch officer asking the area officer about one item (it escalates to the person as
before); a console card that shows which officer holds an item; a model officer's prompt for each
place has been written (officer.py `ROLE_TEXT`) and not yet run.
