# Delivery plan

Status as of 2026-12-04. FleetMesh is a working draft assembled from a pruned copy of an earlier
project (commit f7b1874). Decisions made on the way are in [DECISIONS.md](DECISIONS.md). Work items are tracked in
bd (`bd ready`); this file says what the phases are and how they depend on each other.

The research question the plan serves: does human judgment over consequential decisions stay
meaningful as the fleet scales? Every phase either makes the fleet more like a real one or makes
the answer measurable. The scope is widening from the last mile to most of logistics and passenger
transport (DECISIONS.md, 2026-12-02): semis and drayage, container ships and the port, freighters
and airliners, ferries and robotaxis. The evaluation's headline is value delivered per
operator-hour, per mode, stated at a level of oversight quality and of harm, never blended into
one score ([evaluation.md](design/evaluation.md)), and stated two ways: against the same person at
1:8 and against fixed pass marks. One person oversees every mode by default, split only when the
load is too much; passengers come in with each mode, and who is aboard decides what reaches the
person and what happens if nobody answers ([risk-matrix.md](design/risk-matrix.md)).

## Phase summary

| # | phase | status | design |
| --- | --- | --- | --- |
| 1 | Vehicle-side port | done | [link-and-gnss.md](design/link-and-gnss.md), [WEATHER.md](WEATHER.md) |
| 2 | Engine, bridge and console port | done | [delivery-orders.md](design/delivery-orders.md), [rules-versioning.md](design/rules-versioning.md) |
| 3 | Delivery orders and rules | done (rules v2: standing approvals, management by exception) | [delivery-orders.md](design/delivery-orders.md), [delivery-rules.md](design/delivery-rules.md) |
| 4 | Dispatch, parcels, hubs | done, batching not built; home bases (rules 4); stands and hub sequencing (rules 5); payload room before assignment | [dispatch.md](design/dispatch.md), [fleet-organisation.md](design/fleet-organisation.md) |
| 5 | Keep-out prediction | next | [keep-out.md](design/keep-out.md) |
| 6 | Link and GNSS delivery models | next | [link-and-gnss.md](design/link-and-gnss.md) |
| 7 | Scenarios and console delivery UI | done (harbour-city, wind-event, coastal-boat) | [scenarios.md](design/scenarios.md) |
| 8 | Evaluation: value, oversight quality, harm | started: jobs priced in the log, the measures from a run directory (`eval/measure`), headless arms (nobody, a script, a model) and paired comparison; planted items, the scaling study's scripted operator, the queueing baseline and the pilot protocol next | [evaluation.md](design/evaluation.md), [attention-cost.md](design/attention-cost.md) |
| 9 | Fast forward | optional, after 8 | [FASTFORWARD.md](FASTFORWARD.md) |
| 10 | Rename and first commit | done (first commit 5c1003c) | [DECISIONS.md](DECISIONS.md) |
| 11 | Other traffic and the company's picture of it | phases 1 to 3 done (rules 3: separation from other traffic, automation first); console layer by the console | [traffic.md](design/traffic.md) |
| 12 | External interfaces (identity broadcasts, UTM, ATC and VTS, city and responders) | backlog | [external-interfaces.md](design/external-interfaces.md) |
| 13 | AI watch officer triages the Inbox | built (rules 7): triage, verdicts, the officer, the menu's AI choice, the console; phase 8's arms run headless; one wake takes the batch, a ruling stands 10 minutes, patterns first (2026-12-05); the person's load and the important calls measured (measure-5) | [watch-officer.md](design/watch-officer.md) |
| 14 | Incidents and plays: one decision for a pattern | built (rules 8): incidents in the Inbox, ground stop and limits plays, the officer's recommendation, wind-event's exception and odd one out; rules 9: a ground stop that brings the drones in the air home, and wind-event opening on deliveries in the air; item by item against pattern first is measured headless (`officer-demo.toml`, 2026-12-05) | [incidents.md](design/incidents.md) |
| 15 | Disruptions at real rates | next, beside 8 | [disruptions.md](design/disruptions.md) |
| 16 | The mode framework: one desk, crewed authority, per-mode deadlines, edge arrivals, value per mode, a robotaxi and a water taxi | after 8, 15 and 21 | [modes.md](design/modes.md) |
| 17 | Road: semis, drayage, autonomous trucks, robotaxis, buses | after 16 | [modes.md](design/modes.md) |
| 18 | Water: the port, container ships, ferries | after 17 | [modes.md](design/modes.md) |
| 19 | Air: freighters at OAK, airliners at SFO | after 18 | [modes.md](design/modes.md) |
| 20 | The whole Bay on one desk | after 19 | [modes.md](design/modes.md), [risk-matrix.md](design/risk-matrix.md) |
| 21 | Who is at risk: three classes and the decision matrix | in progress: the classes (rules 11); the matrix on the marginal band, silence and stop (rules 12); the elevated band and the safe action next | [risk-matrix.md](design/risk-matrix.md) |

## 1. Vehicle-side port (done)

What is in the tree and clean: `crates/fleetmesh-weather` (replayable archived surface weather),
`crates/fleetmesh-linkemu` (the link emulator: link classes, cellular with height falloff, main and
backup failover, terrain line of sight), `crates/fleetmesh-space` (the satellite remnant: SGP4, DOP,
access, scenario clock), `crates/fleetmesh-standins` (lightweight stand-in vehicles with GNSS
reception, navigation truth against estimate, failsafes and battery), `tidewater/` (real terrain,
tide, current and wind for the Golden Gate and the Bay region), `sim/platforms.toml` (four delivery
platforms), `sim/links.toml`, `sim/areas/`, `sim/fleets/`, `sim/link-events/`.

Known gaps carried forward, each marked `FLEETMESH-REVIEW` in the code: SATCOM runs on fixed static
parameters (no availability model); GNSS uses a fixed sky (14 satellites, HDOP 1.0). Phase 6. See
Open items for the full list.

Exit: done. Further changes belong to the phases that use it.

## 2. Engine, bridge and console port (done)

Port the decision engine (`fleetmesh-decide`: intents, queue, authority, audit, replay), the bridge
(`fleetmesh-bridge`: REST, MCP, task layer, WebSocket) and the console from the earlier project, cut
to what a delivery fleet needs. The cut is compiler-driven (DECISIONS.md): remove what has no
delivery meaning, let the compiler list what breaks, repeat. The state machine, the authority
types (agents cannot approve), the hash-chained log and replay are kept as they are.

Needs: nothing. Blocks phases 3, 4, 5, 8.

Exit: `make check` passes; the bridge starts with the delivery demo fleet; the console shows
vehicles and an inbox; an order proposed by an agent over MCP waits in the inbox; an operator
approves it; the log replays with no mismatch. Inherited task kinds are gone. The rules version is 1.

## 3. Delivery orders and rules (done)

Replace the inherited task kinds with the nine delivery kinds, and the inherited checks with the
delivery rules: geofences and temporary restrictions, energy with wind, payload, weather, separation,
drop zone, navigation integrity, lost link. Add `Outcome::Hold`. Write the policy file and the rules
config. Build the inbox card from the logged checks.

Design: [delivery-orders.md](design/delivery-orders.md), [delivery-rules.md](design/delivery-rules.md).

Needs: phase 2 far enough that the engine builds. Blocks 4, 5, 7, 8.

Exit: every kind proposes, checks, routes and dispatches against stand-ins; each rule has tests at
its boundaries; replay re-derives every decision; defaults match the design documents or the
documents are updated in the same change.

## 4. Dispatch (done, except batching)

Parcels, hubs, drop zones, the deterministic greedy assigner with energy and wind costs, the plan
log event, and the proposals the dispatcher makes as an agent. The fleet is organised by home base
(rules 4, [fleet-organisation.md](design/fleet-organisation.md)): every vehicle returns to its base,
the assigner costs the way back to it, and the console lists and maps the fleet by base and by
operational state. From rules 5 each vehicle parks on its own stand and the hub sequences its own
arrivals and departures (no person decides who lands first); rules 6 reads the ground and the
water where an order goes (DECISIONS.md, 2026-11-25). v2 (optional): an adapter to VROOM
or OR-Tools as a second proposer.

Design: [dispatch.md](design/dispatch.md).

Needs: phase 3 (orders and the shared energy model). Blocks 7 and 8.

Exit: a seeded demand run assigns all parcels with the greedy assigner, replay re-derives the plans,
and the assigner scales to the thousand-vehicle test.

## 5. Keep-out prediction (next)

The monitor that predicts route entries into areas and weather cells and proposes `hold` and
`reroute`. Option A integration (geofences from Flight Blender) later and only if a scenario needs
it.

Design: [keep-out.md](design/keep-out.md).

Needs: phase 3 (area set with temporary restrictions, the geofence sampler). Blocks scenario 2.

Exit: predictions and stages as designed, logged and replayed; scenario 1's street-fair restriction
produces the expected proposals.

## 6. Link and GNSS delivery models (next)

Replace the two placeholders: a delivery SATCOM availability model and a delivery GNSS availability
model (sky view). Give the bridge the link and navigation display in
[link-and-gnss.md](design/link-and-gnss.md), section 8. Resolve the plane's main link.

Design: [link-and-gnss.md](design/link-and-gnss.md).

Needs: phase 2 for the bridge display. Blocks scenario 3 in full (a scripted version can start
without the models).

Exit: no `FLEETMESH-REVIEW` placeholder left in `sat.rs` and `gnss.rs`; the operator sees link and
navigation state with ages; scenario 3's failover and interference run end to end.

## 7. Scenarios (done)

The three first scenarios as files under `sim/scenarios/`, a `scenario check` command, scripted
reference decisions. Fleet files take a scale factor so the same scenario runs from 10 to 3,000
vehicles.

Design: [scenarios.md](design/scenarios.md).

Needs: phases 3, 4, 5 and (for scenario 3) 6. Blocks 8.

Exit: each scenario runs headless for its duration with a scripted operator, its log replays, and
its reference table is produced.

## 8. Evaluation: value, oversight quality, harm (next)

Three axes from the log alone: value delivered per operator-hour (each job priced by a notional
price list when it is created, logged by value), oversight quality (the attention-cost measures,
signal detection on planted items), and harm by severity tier with its precursors, per exposure.
The new log events, the replay tool that computes the report, the scripted operator, the queueing
baseline, the scaling sweep over fleet size and arrival rate, the four arms (person alone or with
the officer, item by item or with plays), the harness for sessions with people. The `eval/`
directory holds the harness; the headless simulator produces golden episodes.

Built (DECISIONS.md, 2026-12-04): each job's price, class, due time and decay in the log
(`sim/prices.toml`); `eval/measure`, which computes value, the load on the person, harms and
precursors and the fate of each decision from a run directory and compares runs paired by seed
(its METRICS.md defines every number and says which are still null); `eval/headless/run.py` and
`batch.py`, which run a scenario in the headless simulator under an arm (nobody answers, a script
approves or rejects everything, a careful script decides by a rule table, a model makes every
operator decision), with or without the watch officer, with policy overrides,
scales and seeds as variants. `make headless CONFIG=eval/headless/batches/first-measure.toml` runs
the first batch.

Design: [evaluation.md](design/evaluation.md), [attention-cost.md](design/attention-cost.md).

Needs: phases 3, 4 and 7; phase 15 for realistic runs; phase 21 for paired items. Blocks any
claim about people.

Exit: a sweep report from the scripted operator at six fleet sizes, reproducible from the logs,
with value, oversight quality and harm per point, per class, and the anchored ratios marked; the
headline both ways, against 1:8 and against the fixed pass marks (evaluation.md section 8.1); the
queueing baseline beside it; a pilot protocol for human sessions, with hypotheses and analysis
plan, written down.

## 9. Fast forward (optional)

A world clock with a rate that changes during a run, dropping to 1x whenever something needs the
operator. Useful for long scenarios and for sweeps. Never in a credentials run, so never in a study
with people.

Design: [FASTFORWARD.md](FASTFORWARD.md).

Needs: phases 2 and 8. Not on the critical path.

## 10. Rename and first commit

The rename is done (2026-11-25, [DECISIONS.md](DECISIONS.md)): crates, `FLEETMESH_*` environment
variables, headers, paths and text. What is left is the first commit. Nothing is committed before
the cut is done, so the history starts clean. The commit message and DECISIONS.md say what the tree
was cut from.

Needs: the open items below settled or filed; `make check` green on a fresh checkout.

Exit: `git log` shows one clean first commit, linear history after it, `make check` green on a
fresh checkout, `docs/` carries no reference to removed features.

## 13. AI watch officer (built)

Deterministic code raises the alerts and holds; the AI watch officer triages them; only what it
cannot confidently handle reaches the person, with its recommendation; the rest is in the Officer
log. Rules 7 (2026-11-26, DECISIONS.md): the triage queue with deterministic deadlines and the
officer's absence, the `triage_item` verdicts (a turn-down is the dispatcher's own withdrawal),
the officer woken by `triage.item` with the four tests in its prompt, `AI=claude|codex` on
`make start` and the menu, the console's escalated and untriaged cards and its Officer log, and
replay of every step. The officer now runs in headless runs beside any operator arm and the
measures report its triage (DECISIONS.md, 2026-12-04). Since 2026-12-05 one wake triages every
item waiting, a ruling on an alert stands for 10 minutes, the budget is sized from evidence (a 300 s
heartbeat, 90 wakes an hour), and the officer answers a pattern first: one recommended play, the
items of it escalated naming it, the odd ones out on their own. The person's load beside throughput
and risk and whether the important calls reached them are measured (eval/measure/METRICS.md
sections 3.9 and 3.10), and `eval/headless/batches/officer-demo.toml` compares the person alone,
with the officer item by item, and with it pattern first. Next: the planted items and their
scoring (fleetmesh-ivb.7).

Design: [watch-officer.md](design/watch-officer.md). Needs: phases 2 to 4. Feeds phase 8.

## 15. Disruptions at real rates (next, beside 8)

Background hazards drawn per exposure from the scenario seed, causes with correlated symptoms,
gaps between the picture and the truth (the truth drives the vehicles, the picture goes to the
checks, the officer and the person), and requests from outside parties, each logged by value. The
catalog sets each rate from real incident reports and operators' data, with its source and
confidence. Planted reference items at 5% or less in the main block.

Design: [disruptions.md](design/disruptions.md).

Needs: phases 3, 4 and 7. Feeds 8.

Exit: a scenario that runs on background rates at real values with set pieces and plants on top;
the truth and picture layers for wind, battery and obstacles; the report states the regime and any
compression.

## 16 to 20. Other modes

One framework, then the modes by medium, each stage bringing a cargo and a passenger variant onto
the same desk. The framework (16): one person over every mode, split only when the load passes the
budget or misses the pass marks; crewed authority (a crew stand-in that accepts or refuses an
order, the authority an order rests on, decisions tagged by the role they replace); per-mode
deadlines in one Inbox ordered by time to harm; long legs entering at the region's edge with their
lateness; value per mode; and the first passenger variants on platforms that exist, a robotaxi on
the car and a water taxi on the boat. Then road: semis, drayage, an autonomous truck, robotaxis
and buses (17); water: the port, container ships and ferries (18); air: freighters at OAK and
airliners at SFO under the same weather (19); and the whole Bay on one desk, one cause crossing
every mode at real volumes, with the desk splits as conditions (20). Passengers are not last:
nothing is connected to anything real, and the juxtaposition of cargo and passengers is what each
stage tests. All in the Bay region, which holds every mode at real volumes. Vehicles beyond the
small autonomous ones are stand-ins with performance tables; the person decides at the network
level.

Design: [modes.md](design/modes.md), [risk-matrix.md](design/risk-matrix.md).

Needs: 8, 15 and 21, so the method is proven on the last mile first.

Exit for each mode: its order kinds, checks, classes, safe actions, value and disruption rates; a
scenario with its reference items and its cargo and passenger pairs; the evaluation report per
mode and for the desk, with its human-run baseline beside it.

## 21. Who is at risk (next, beside 8 and 15)

Each order gets a class from who could be hurt: `cargo_only` (no one aboard or beneath),
`people_near` (a crew aboard, or people beneath or around, or dangerous goods), `passengers`. A
matrix of class against threat (the share of the vehicle's own limit the conditions use) decides
what reaches the person and what happens if nobody answers: with no one at risk, the person is
asked only near the limit and silence means go; with passengers aboard, the person is asked a band
earlier, silence means the safe action, and near the limit the system acts at once. Compiled onto
the rules' soft and hard thresholds per class, gated by `RISK_CLASS_SINCE`. The card says who is
at risk; the Inbox orders by time to harm, then class. Paired items (one cause, two classes, the
same threat) measure whether the person's caution follows who is aboard.

Design: [risk-matrix.md](design/risk-matrix.md).

Needs: phases 3 and 7. Feeds 8 (paired items, class sensitivity) and 16.

Exit: the class derived, logged and replayed for every order; the matrix in policy with the
default on expiry per class; wind-event's first pair (a drone over the water against one over the
Marina Green at the same gust) scored by the report.

## Open items

- SITL gripper and params are untested: the stand-ins are exercised, ArduPilot's own builds are not.
- Batching (several parcels on one vehicle, see [dispatch.md](design/dispatch.md)) is not built.
- The coverage predictor's backup-link counters are not finished.
- Five `FLEETMESH-REVIEW` placeholders remain in the code: SATCOM runs on static parameters
  (`crates/fleetmesh-linkemu/src/sat.rs`) and GNSS uses a fixed sky (`crates/fleetmesh-standins/src/gnss.rs`);
  three neutral defaults for what a start carries (`crates/fleetmesh-bridge/src/decision/mod.rs`,
  `crates/fleetmesh-decide/src/nodes.rs`, `crates/fleetmesh-decide/src/replay.rs`).
- `tidewater/data/cache` is a link to the earlier project's cache (`~/murmur/tidewater/data/cache`); it
  needs its own copy or a fetch before the repository stands alone.
- The catalog decisions in `CATALOG.tsv` (many applied as `auto-judged`) need the maintainer's review.
- External interfaces a real delivery operator's command and control speaks, and FleetMesh does
  not yet: the fleet's own identity broadcasts (Remote ID, ADS-B Out and transponder codes, AIS),
  UTM strategic deconfliction (ASTM F3548 with the InterUSS DSS), NOTAM, TFR and METAR inputs,
  simulated ATC and VTS counterparts, drop-zone video and remote assistance, first-responder
  geofencing directives and curb data, and link authorization; and control real fleet software
  exercises that FleetMesh does not (fleet and zone pauses, vehicle-initiated guidance requests,
  flight termination). The researched, ordered backlog is
  [external-interfaces.md](design/external-interfaces.md).

## Ordering and risks

- The critical path is 2, 3, 4, 7, 8, with 15 and 21 beside 8. Phases 5 and 6 can run beside 4.
  The other modes (16 to 20) wait for 8, 15 and 21: the method is proven on the last mile first.
- Rules start at version 1 and stay at 1 until the first commit. After it, any behaviour change is
  gated ([rules-versioning.md](design/rules-versioning.md)). That favours getting the rules
  settled before the first commit.
- The largest risk is the cut: cutting too little leaves meaningless modules (they invite
  extension); cutting too much removes machinery that delivery needs (the queue for unreachable
  vehicles, group orders, the lost-link ledger idea). Prefer cutting, and restore from the earlier
  project's commit when something turns out to be needed.
- A second risk is a measure that cannot be reproduced. Keep every metric a pure function of the log.
- A third is scope: each mode is an industry of its own. Add a mode only through the framework of
  phase 16, one at a time, and never before its human-run baseline and disruption rates are written
  down.
- A fourth is a headline that hides harm. Value, oversight quality and harm are reported side by
  side; a sum across modes appears only where the scenario declared each mode's deliverable value.
- A fifth is numbers that look like a standard. The matrix's bands and the pass marks are
  FleetMesh's own; the report labels them so, versions them, and the study sweeps the bands.
- Nothing here is connected to anything real. No phase changes that.

## Not in this plan

Real vehicles, real airspace data, regulatory approval, and payments or customer interfaces (the
price list is notional). Simulating legs outside the Bay region end to end. Studying a crew's own
decisions: a crew stand-in answers the operations centre by script. Multi-operator supervision (a
pool of people on one Inbox, as EASA already authorises) is a later condition; the engine's roster
supports it, and no scenario uses it.

## Next (agreed 2026-12-05)

Decisions with real stakes: the shortfall from the schedule by cause, a seeded draw of several
types of disruption at real rates, scheduled commitments with penalties, then the officer measured
again. Plan: [decision-stakes.md](design/decision-stakes.md); results:
[results-2026-12-07.md](results-2026-12-07.md) (for expert review; it replaces
[results-2026-12-05.md](results-2026-12-05.md), whose officer figures predate the officer's policy
covering the disruptions).

Done to 2026-12-07 (rules 27 to 32, measure-12 to 16): the officer's policy and cards cover every
disruption the scenarios contain, twelve short fault scenarios each show one decision, and the
officer's cut in what reaches the person is measured on held-out seeds. Later: full economics, a
dollar ranking of ways of running an hour that separates (the reasons it does not yet are in
section 5 of the results).
