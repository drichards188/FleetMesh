# Rules versioning

Status: design draft, 2026-11-24. Describes a convention the engine already follows and how
FleetMesh applies it from the first commit.

## 1. Purpose

Every decision the engine makes is logged with the exact inputs it read, so that replay can
recompute it from the log alone and compare. That promise has a catch: the code that recomputes the
decision is today's code, and the decision was made by the code that ran then. If the rules change
and old logs are replayed with the new rules, replay reports mismatches that are not tampering,
only history. If replay instead tolerated mismatches, it could no longer detect tampering. Rules
versioning resolves this. It says which behaviour a log was made under, and lets the current code
reproduce that behaviour exactly.

## 2. The rule

1. The engine has one integer, `RULES_VERSION`. A run writes it into `run.started`.
2. **FleetMesh starts at rules version 1.** The earlier project this one was cut from had reached
   a rules version in the thirties; those numbers described behaviour (non-delivery task kinds,
   collection tasking, identification) that no longer exists, and FleetMesh's history starts clean
   with no first commit until the cut is done. Logs from the earlier project are not FleetMesh logs
   and do not replay here. Resetting to 1 says so in the log itself.
3. The delivery behaviour built before the first commit is version 1, with no `*_SINCE`
   constant, because there was no older behaviour to reproduce. The first gated change is rules
   2, `STANDING_APPROVALS_SINCE` (standing approved delivery points, docs/DECISIONS.md
   2026-11-25); rules 3 is `TRAFFIC_SEPARATION_SINCE` (separation from the traffic the fleet does
   not control, the picture of it logged by value; policy schema 3); rules 4 is `HOME_BASE_SINCE`
   (every vehicle has a home base, and the assigner costs a trip's way back to it; the policy
   schema stays 3); rules 5 is `HUB_SEQUENCING_SINCE` (a hub sequences its own arrivals and
   departures: the separation rule predicts the fleet's own vehicles along their dispatched routes,
   or at rest when they are still, leaves a vehicle parked on a hub's stand to the hub for an order
   on, leaving or reaching that hub, and words a hub-zone meeting as the hub's to sequence; a
   pickup or a return may name a point within the hub's radius; the policy schema stays 3); rules 6
   is `FLOOD_ALONG_ROUTE_SINCE` (the weather rule reads the ground and the water, a car's flood
   and a boat's depth, where the order takes the vehicle, not anywhere; the policy schema stays 3).
4. **After the first commit, any change that can alter a decision's outcome, a check's inputs, an
   event's shape or a replay check is gated.** The change adds a named constant
   `<NAME>_SINCE: u32 = N`, where `N` is the new `RULES_VERSION`, and code branches on
   `rules >= NAME_SINCE`. It never branches on a literal version, and never on a date or a build.
5. **The same change teaches replay the gate.** Replay already runs under the version in the log.
   The change adds the behaviour under the constant in the replay path, adds the marker (below),
   and adds a test that a log made before the change replays without a mismatch and a log made
   after it replays without a mismatch.
6. `RULES_VERSION` moves to `N` in that change. One change, one bump; a change that touches two
   independent behaviours is two changes.

## 3. Why

**Replay must be able to reproduce history.** A replay under rules 3 must give the answers rules 3
gave, even when the code is at rules 7. Gating on a constant keeps the old branch alive and tested.

**Named constants can be found.** A literal `if rules >= 9` says nothing. `ROUTE_PLAN_SINCE` can be
searched, documented and deleted when the version it protects is retired. A reader of the code
finds every behaviour that depends on the version by searching for `_SINCE`.

**A change without a gate is invisible and a change with a gate is auditable.** The log says
which rules ran. A change that alters decisions silently looks, in a replay of an old log, like
tampering. A change made through a gate shows up as a new version in the logs made after it.

**Tamper-evidence stays honest.** Replay's job is to say that nothing in the log was edited. If it
could accept mismatches for old logs, an edited log could pass as old. With versions, a mismatch is
always a finding.

**Studies need it.** A study compares runs. Two runs under different rules are not comparable
unless the difference is known. The version in the report header says what changed between them.

**It is cheap.** The cost is one constant, one branch, and a test per change. The benefit is that
nobody has to remember what the rules used to say.

## 4. What counts as a rules change

Gated (bumps the version):

- any check's threshold, formula, outcome mapping or reason code that changes what it returns for
  some input;
- a new check, or a check applied to more order kinds;
- a change to routing that moves an order between tiers by default (policy files are inputs and are
  logged, so changing a policy file is not a rules change; changing how the loader interprets it is);
- a new audit event type that replay checks, or a new field that replay reads;
- a change to what is logged that decision inputs depend on;
- the dispatcher's assignment function, since the plan is replayed;
- the keep-out monitor's stage thresholds, and the attention report's definitions (which carry
  their own version in the report header, bumped with the rules).

Not gated:

- the console, API shapes the engine does not read, documentation, logging of diagnostics that
  replay ignores, performance changes that give the same answer, bug fixes that make the code agree
  with a version's documented behaviour (the fix is the new baseline, and the log text says so).

A bug fix that changes a decision's outcome is gated, not silent. If logs made under the old
behaviour exist, replay needs to reproduce the bug. In the first weeks, before any logs worth
keeping exist, the maintainer may choose to bump without keeping the old branch; that choice is a
decision recorded in DECISIONS.md and the old branch is deleted on purpose.

## 5. Mechanics

In `crates/fleetmesh-decide/src/rules.rs` (renamed with the crate):

```rust
/// The rules version this build writes into new logs.
pub const RULES_VERSION: u32 = 1;
/// The oldest rules version this build can replay. Raising it retires logs.
pub const RULES_OLDEST: u32 = 1;

/// Rules 2: the energy rule counts the hover at the drop zone (the version that added it).
pub const DROP_HOVER_SINCE: u32 = 2;
```

`RulesConfig` carries the version a run (or a replayed log) uses:

```rust
impl RulesConfig {
    pub fn at_least(&self, since: u32) -> bool { self.version >= since }
}
// in the rule
let hover_s = if cfg.at_least(DROP_HOVER_SINCE) { cfg.energy.drop_hover_s } else { 0.0 };
```

**Markers.** Each version that adds an event type or field records it in `RULES_MARKERS`: a list of
(since, name). Rules 2 marks `[rules.delivery.dropzone] standing_approvals` in the logged policy
and a drop zone's `approval` in a decision's delivery inputs; replay's `check_markers` and the
`run.started` check flag either in a log that claims rules 1. Rules 3 marks
`[rules.delivery.separation.traffic]` in the policy and `delivery.picture` in a decision's inputs,
flagged in a log that claims rules 2 or older. Rules 4 marks a candidate's `home` in a
`dispatch.plan`'s input (`dispatch.plan.input.vehicles.home`), flagged in a log that claims rules 3
or older; replay re-runs the assigner under the log's rules (`dispatch::assign_under`). Rules 5
marks a vehicle's `route` in the separation rule's traffic inputs
(`check.result.inputs.delivery.traffic.route`: the bridge fills the fleet's dispatched routes from
rules 5), flagged in a log that claims rules 4 or older. Rules 6 adds no field: the samples were
logged before, and only which ones the rule reads changed, so a rules 5 log given a rules 6 header
is found by its recomputed checks. Rules 7 marks `[officer]` in the logged policy and the
`triage.*` events (the watch officer's triage, docs/design/watch-officer.md), flagged in a log that
claims rules 6 or older; a run under older rules logs no `[officer]` (`Policy::as_logged`). Rules
8 marks `[plays]` in the logged policy and `play.adopted` (a person's play, docs/design/incidents.md),
flagged in a log that claims rules 7 or older; replay checks each decision read exactly the plays in
force. Rules 10 marks a check result's `facts` (`check.result.results.facts`, the facts behind
each reason code), flagged in a log that claims rules 9 or older. Rules 11 marks a check
result's `risk` (`check.result.risk`, who is at risk from the order, docs/design/risk-matrix.md) and
who is aboard in its inputs (a vehicle's `passengers`, a platform's `crew` and `seats`), flagged in
a log that claims rules 10 or older; a run under older rules logs none of them, and replay derives
the class again from the logged inputs. Rules 12 marks `[risk]` in the logged policy, a decision's
`matrix` and `approval.went_on` (the decision matrix, risk-matrix.md section 4), flagged in a log
that claims rules 11 or older; a run under older rules logs no `[risk]` (`Policy::as_logged`).
Rules 13 marks a route plan that goes round the fleet's own aircraft holding on a leg
(`check.result.inputs.route_plans.met fleet`, a plan whose `met` starts `fleet `, delivery-rules.md
section 8), flagged in a log that claims rules 12 or older; replay plans the detour again from the
logged traffic. Rules 14 marks a place in the hub's queue (`check.result.inputs.delivery.traffic.queued_since`
and `queued_to` on one of the fleet's own vehicles), flagged in a log that claims rules 13 or
older. Rules 16 marks an aircraft of ours' climb rate and takeoff height
(`check.result.inputs.delivery.traffic.climb_mps`, `takeoff_m`: its climb-out,
`CLIMB_OUT_SINCE`), flagged in a log that claims rules 15 or older. Rules 17 marks the pad minimum
(`policy.rules.delivery.separation.pad_column_m`, policy schema 7) and a hold at a hub's holding
position (`intent.created.intent.task.at`: `PAD_COLUMN_SINCE`), flagged in a log that claims rules
16 or older. Rules 18 marks the hub's energy figures (`policy.rules.delivery.hub` `turn_s`,
`energy_lead_s`, `release_s`, policy schema 8) and a place in the hub's queue that is energy first
(`check.result.inputs.delivery.traffic.energy_short_at`: `ENERGY_PRIORITY_SINCE`), flagged in a log
that claims rules 17 or older.
Rules 19 marks a vessel's cross-check against its own sensors
(`policy.rules.delivery.nav.cross_check` and the surface track bounds
`policy.rules.delivery.separation.traffic.surface_sigma_mps` and `moored_sigma_m`, policy schema 9;
`check.result.inputs.delivery.nav.dr_offset_m`, `dr_span_s`, `sounded_depth_m`, `chart_depth_m`:
`VESSEL_WATCH_SINCE`), flagged in a log that claims rules 18 or older.
Rules 22 marks a parcel's commitment in the assigner's input (`dispatch.plan.input.parcels.cutoff`
and `stake_usd`: `COMMITMENTS_SINCE`, docs/design/decision-stakes.md), flagged in a log that claims
rules 21 or older. Rules 20 and 21 are not used: the two changes built beside commitments were
numbered 20 and 21 at first and gated below 22, which had shipped first, so a "rules 22" header
could mean three behaviours. They were renumbered on 2026-12-06 to 23 and 24, above it. A log that
says rules 22 now replays as commitments alone; one made between 2026-12-05 and the renumbering
with a vehicle's damage fact in it is flagged by that fact's marker, as a newer log under an older
header is.
Rules 23 adds no field, as rules 6 did not: the watch officer may turn down an order held for a
code `[officer.handle.turn_down]` lists with our own spacing beside it (`TURN_DOWN_SPACING_SINCE`,
docs/design/watch-officer.md section 9), and replay checks each turn-down under the log's rules, so
such a turn-down in a log that claims rules 22 is found as one outside the policy. The same version
gates the incidents' grouping by a whole cause (docs/design/incidents.md section 2: an item whose
codes span families is a pattern of the whole set from rules 23, and of none before), a view
that is never logged but changes what the officer and the person are shown.
Rules 24 marks a vehicle's damage fact in a decision's inputs
(`check.result.inputs.vehicles.damage`: a vehicle that came down, docs/design/disruptions.md
section 3.1: `FAULT_RESPONSE_SINCE`), flagged in a log that claims rules 23 or older; a run under
older rules drops the fact before the decision is logged. Its other behaviour (a hub that reports
itself out closed in the places the checks read, a restriction published during a run in the area
set) changes only inputs that are logged by value, so it needs no marker of its own.
Rules 25 (`FAULT_DECISIONS_SINCE`, policy schema 10) gives the person the controls the fault
decisions need (docs/design/incidents.md section 7): three plays the engine logs and replay
re-derives (`closure`, `stand_down`, `divert`; a `play.adopted` of one of them under older rules is
flagged by its marker), the policy's `[console]` table (dropped from the logged policy under older
rules, and flagged by its marker), and an aircraft's return leg planned round the no-go areas
(`route_plans`, logged by value). The rest is the bridge's and is logged by value or is a view: a
hold by the keep-out monitor that is not a delivery try, a vehicle on the ground away from a hub
that waits for the person, orders declined at intake, a power cut that leaves the hub open, the
`hub_weather` and `landed_away` alerts, every alert logged as raised and cleared.

Rules 26 (`FAULT_EVIDENCE_SINCE`) has the bridge read the evidence the faults leave, so the
decisions rules 25 gave the person reach them: a pack whose voltage reads low for its gauge's
charge (`pack_suspect`, naming its pack batch, with a stand-down of that batch, a scope refused
under older rules), a vehicle its battery failsafe set down away from a hub raised as
`landed_away` with that cause (rules 25 kept it from the dispatcher and so from the person), one a
crew brought back to a hub waiting no more, a drop-time look that cannot see the drop point in fog,
an order arriving at a hub closed by its weather waiting for the person's pending decision on the
hub instead of being declined, a hub outage's slipping estimate raised again, several recommended
controls kept for one alert, and the bridge's own draws (its demand, a zone's busy pattern) keyed
by whole words (the old key could give two names one stream, so a rules 26 run's demand differs
from a rules 25 run's on one seed). All of it is the bridge's and logged by value: no marker, and a
rules 26 log replays clean under its own header and under rules 25's.

Rules 27 (`PATTERN_LIMITS_SINCE`, 2026-12-06, disruptions.md section 8) lets a person answer a
pattern of marginal conditions with one decision that holds. The engine's part: the watch
officer may turn down an order held for its turn-down codes with other traffic or a stale picture
beside them (`officer.rs` `WAITED_OUT`; replay checks the verdict under the log's rules), and a
limits play may name `WX_VISIBILITY_MARGINAL` while the policy's `[plays] visibility_as_group` is
on (policy schema 11: the key is dropped from the logged policy under older rules and found by
its marker, `policy.plays.visibility_as_group`, under an older header). The bridge's part,
logged by value: an adopted limits play also sends the pattern's orders already waiting (each
withdrawn for the play, not as a try, and proposed again under it), the dispatcher waits out other
traffic and our own spacing beside a play's codes before the play sends the order, a play may lift
by the pattern's own codes (`lift = "codes"`: each condition back inside its soft limit, as the
weather rule reads it, for five minutes; a ground stop's codes are its lift's alone), and the
alert kinds that grouped
with nothing have a family (`pack_suspect` by its pack batch, two a pattern; `spoof_suspected`,
`hold_energy`, `may_be_running`, `landed_away`, `aground`), a view that decides nothing.

Rules 28 (2026-12-06, disruptions.md section 8.9) answers the officer-chain audit's silent
happenings and open loops, one named constant for each part. `SILENT_SIGNALS_SINCE`: the bridge
raises a parcel about to miss its commitment (`parcel_at_risk`, grouped by hub, with a courier
where one still helps), a parcel failed through its returns, and a vehicle left to drain (one home
on its battery failsafe gets a pack, one waiting in the air short of energy is brought home, a hub
with no charged pack charges a waiting vehicle's own), and lets a recall in first at a hub. The
policy grows `[alerts]` (schema 12), dropped under older rules and found by its marker
(`policy.alerts`) under an older header; the rest is the bridge's, logged by value.
`DOWN_EVIDENCE_SINCE`: a disarm across a link gap is read from the altitude after the gap, a
heartbeat's emergency is a vehicle down and never landed away, and a down's cause (`pack`,
`weather`, else its words) is fixed when raised with the remedy that fits; the bridge's, logged by
value (the `down` record's `cause` and `over_people`). `ALERT_CONTROLS_SINCE`: every alert offers
a control that changes its outcome (a failed parcel ordered again, a failed return landed or
retried, a suspect vehicle held and released, an expired play raised again and adopted again, a
lost-link pattern's ground stop), a card held short of an area closes once a recall took its
vehicle home, a person's own closure sends round it vehicles whose drop is outside it, and a
stand-down lasts up to `[plays] stand_down_max_s`, a policy key dropped under older rules and
found by its marker (`policy.plays.stand_down_max_s`). `OFFICER_ADVISES_SINCE`: what the watch
officer cannot settle goes to the person at once, its advice after (`officer::route_under`, which
replay re-derives under the log's rules; an escalation on an advised item is accepted), presence
is read from its answers as well as its polls, and the policy grows `[officer] answer_within_s`
and `[officer.wake]`, dropped under older rules and found by their markers.
`TRIAGE_ROUNDS_SINCE`: an order's and a parcel's alerts carry their kind in their id, so a change
of kind is a new alert triaged afresh; a change of severity under one id closes the round and
routes it again; each change is recorded. The bridge's: replay reads the closings and routings as
it reads any. `COURIER_TIMES_SINCE`: a courier and a van take the policy's `[couriers]` times,
a waiting parcel's earliest arrival reads its hub's queue, and the courier and van records carry
their times and trips; the section is dropped under older rules and found by its marker
(`policy.couriers`). `REPEAT_DAMPING_SINCE`: a degraded picture and a fleet wait stay one alert
until quiet for `[alerts] repeat_quiet_s`; the bridge's. `OWN_IN_GAPS_SINCE`: an own vehicle not
heard for 4 s to 2 min is given to the tracker where it was last heard and where its last velocity
would have taken it, so its own detections are not non-cooperative traffic; the bridge's.
`VIS_ALONG_ROUTE_SINCE`: the weather rule reads visibility within `VIS_ALONG_M` of the order's
points (else the nearest sample), not the lowest anywhere; the engine's. `LANDED_STATE_SINCE`:
an aircraft's own fresh `landed_state` (EXTENDED_SYS_STATE) decides whether it is down for
`landed_away`, before the 5 m airborne mark; the bridge's. `STAND_DOWN_SCOPE_SINCE`: a
stand-down's vehicles are inspected at a hub and released (`play.released`, replayed: the play no
longer names them), a play all inspected ends, and the bridge offers the bounded stand-down on a
single fault down and the recalled one on a second (`[plays.stand_down]`, marker
`policy.plays.stand_down`). `STANDS_OFF_ROAD_SINCE`: an aircraft parked on a hub's stand is not
traffic for a ground vehicle's order; the engine's. `ZONE_TURN_YIELD_SINCE`: a parcel the last
plan left unassigned yields its drop zone's turn; the bridge's. `DEPART_LOOK_TIMER_SINCE`: the look
before departure is timed from its own first look, not from any earlier wait; the bridge's.
`PARCEL_MOVES_SINCE`: a parcel moves to another base of its site only when its own cannot carry it
within 300 s, once, and to a base that reaches its drop; the bridge's. `QUEUE_BEHIND_SINCE`: an arrival
holding a place in a hub's queue passes over the aircraft holding for that hub behind it; the
engine's. `STALE_FACTS_WAIT_SINCE`: a delivery refused only for facts too old to
judge is proposed again, not a try; the bridge's. `CLOSURE_CLEARS_HUBS_SINCE`: the closure offered round a
downed vehicle leaves the geofence buffer and 20 m clear of every hub's landing zone; the bridge's.
`NOGO_BUFFER_PLAN_SINCE`: a leg passing within the geofence's buffer of a no-go area is planned
round it, as one crossing it is; the engine's (replayed from the logged plan inputs).

Rules 29 (2026-12-06, disruptions.md section 8.10), one named constant for each part.
`AGROUND_TOW_SINCE`: the `aground` card, and a boat's `spoof_suspected` card, offer `tow`, a tow
boat that brings the boat afloat to its dock `TOW_S` (1,800 s) later; the bridge's, its control
logged as `operator.action` `alert.tow`, a marker (`operator.action.action alert.tow`) that
replay finds under an older header. `CLOSURE_HOLDS_DROPS_SINCE`: a person's closure holds back,
from every hub, the parcels for a drop point inside it or within an aircraft's geofence buffer and
10 m of its edge (none offered or proposed; one loaded leaves its vehicle at the hub, one in the
air comes home with it as a recall, neither a try), and intake declines new orders for such a
drop point; the bridge's. `TURN_DOWN_AS_REJECTION_SINCE`: the watch officer's turn-down of a held
pickup or delivery ends as a person's rejection does (the parcel stays at its hub or is brought
back, the vehicle free at once, offered again after `retry_after_s`, a try); the bridge's. `STAND_DOWN_UNLOADS_SINCE`: a vehicle a
person's stand-down names is proposed no delivery: on the ground at a hub its parcel comes off for
another vehicle at once, in the air it comes home with it as a recall, neither a try; the bridge's.
`CHARGE_REACHES_VEHICLE_SINCE`: a pack charged where it stands is told its charger is on
(MAV_CMD_USER_2, param1 the seconds a flat pack takes), and the stand-in charges it at that rate
until full or armed; the bridge's word (its delivery event's `charger_on`) and the stand-ins'
charge. `WEATHER_ORDERS_WAIT_SINCE`: an order for a hub whose weather is past a hard limit, or
under a ground stop that lifts itself when the weather clears, waits for the weather whatever the
person answered, for at most `INTAKE_WEATHER_WAIT_S` (600 s, a judgement), then is met by intake
as before; the rules 26 wait (the hub's card unanswered) is bounded the same way; the bridge's.

Rules 30 (2026-12-06, disruptions.md section 8.11), one named constant for each part.
`TOUCHDOWN_SINCE`: a landing the bridge orders (a return to a hub, a delivery that lands to
release, a landing where it is) is over when the vehicle's own land detector says ON_GROUND, where
it has a fresh `landed_state`; with none, the 5 m mark as before; the bridge's.
`HOME_AT_HUB_SINCE`: a return to a hub moves the vehicle's home there as it starts
(MAV_CMD_DO_SET_HOME, at its present home's altitude), unless it is already within 50 m, so its own
failsafe return goes where it was sent; the bridge's. `OWN_FAILSAFE_LEFT_SINCE`: a vehicle
whose battery failsafe has acted and flies it to a home at a hub, or lands where it is, is not
brought home by the watch on vehicles waiting in the air, and a hold its failsafe overrides ends;
the bridge's. `DIVERT_REACH_SINCE`: an
energy divert goes only to a hub whose way in leaves the vehicle above its reserve, by the hub
queue's energy model; the bridge's (what each hub tried got is logged with the hold).
`STALE_PICTURE_WAITS_SINCE`: a delivery held for a stale picture (`SEP_TRAFFIC_UNKNOWN`), with
nothing beside it but our own spacing or other traffic, waits for a fresh one and is never sent to
a person; the bridge's. `CLIMB_LEAVES_SINCE`: the leaving rule of rules 13 and 14 judges one of
ours holding still at the height this aircraft sets off from (its climb-out's start), the height
the steps judge it at; the engine's. `ENERGY_OVER_MARGINAL_SINCE`: an aircraft energy first is not
held by the marginal band of one of ours holding still; the engine's (both replayed from the
logged traffic facts). `HOLD_ENERGY_EARLY_SINCE`: a holder short of energy is told of as it goes
energy first; the bridge's. `LANDED_AWAY_ANY_SINCE`: any flying vehicle disarmed off every hub's
landing zone (its radius and 30 m, the measures' bound) is landed away; the bridge's.
`RETURN_EXPIRED_AGAIN_SINCE`: a dispatcher's return that expired unanswered is proposed again after
`hold_retry_s`, not a try, its job kept; the bridge's. `VAN_GATHER_SINCE`: one van shuttles
between two hubs: a parcel put on a trip while it loads (half `[couriers] van_handling_s`) rides it,
and the next trip opens no sooner than `[couriers] van_gather_s` (900 s) after the last; the
bridge's, its key logged from rules 30 (`policy.couriers.van_gather_s`, policy schema 13).

Rules 31 (2026-12-07, disruptions.md section 8.12), one named constant for each part.
`OFFICER_KEEPS_DECISIONS_SINCE`: a decision for the person (the decision alerts of
eval/measure/important.toml, each from its severity: `officer::PERSON_DECISIONS`) is never the
watch officer's to settle: a policy whose `[officer.handle] alerts` names a kind that is always one,
or whose turn-down codes name a code of `[risk] codes`, does not load, and replay flags a log of
rules 31 that carries one (`Policy::officer_keeps_decisions`, asked under the log's version); an
alert of a kind settled below a severity goes to the person at once at or above it, the officer's
advice after (`officer::can_settle`, so `route_under`); the engine's.
`CARRIER_EVIDENCE_SINCE`: the stand-down of a release, airframe batch or pack batch that recalls is
offered only on evidence about the carrier (a second event of it within `[plays.stand_down]
widen_within_s`, or a known defect notice: `suspect` in the fleet file's unit), recalls the
carrier's vehicles in the air to the nearest open hub, and is hidden by one in force only where that
covers the same vehicles and recalls; a single fault down still offers rules 28's bounded
inspection as they land; an isolated weak pack offers its own vehicle in for a pack from outside its batch; the
bridge's. `PACK_SWAP_SINCE`: the inspection of a vehicle stood down for its pack batch, or whose own
pack read low, fits it a pack from outside the batch from its hub's stock (the hub's swap time;
MAV_CMD_BATTERY_RESET with param3 1, which the stand-ins read as a pack of another cell lot) before
it is released, and with none in stock it waits stood down; the bridge's. `WEATHER_HOME_SINCE`:
an aircraft in the air whose delivery a play withdrew comes home with its parcel at once (not a
try, offered again once the play lets it go) instead of waiting in the air for the play, and a
ground stop in force hides the card's only where it recalls too or the card's does not; the
bridge's. `WAIT_CONTROLS_SINCE`: `nav_wait` offers an aircraft's `land` or a boat's `tow`,
`may_be_running` offers `home` (and an aircraft's `land`), sent once the vehicle is heard; a
`play_expired` card names its play (`play`); a tow done starts the boat's dead reckoning again at its
dock and lifts a stop its cross-check put on it; a boat aground, the tow called, the tow reaching it
and its refloating (by the tow or the tide) are `disruption` events carrying the water under its
keel and the tide; the bridge's. `ENERGY_FIRST_SINCE`: an aircraft on its return with less
hover left above its reserve and its way in than the hub's energy lead keeps on home past traffic
whose own predicted track, without its uncertainty, stays outside the minimum, and one brought home
short of energy and still waiting in the air has its landing where it is proposed by the dispatcher
once going home would leave it under half its reserve (`LAND_SHORT_RESERVE_FRAC`); the bridge's.
`AT_RISK_EARLY_SINCE`: a parcel not yet in the air waits out its hub's hold in the projection of its
earliest arrival (an outage's own estimate left; a weather or ground stop as long as it has lasted,
at least `PLAY_CLEAR_S`), one at a held hub is looked at without waiting a dispatch round, a
`parcel_at_risk` card is raised only where a courier still makes it or its lateness is a harm and
withdrawn once the courier no longer can, any other likely late is an `at_risk` event of phase
`late_projected` with no card, and the card carries `stake_usd` and `courier_s`; the bridge's.
`PATTERN_VERDICTS_SINCE`: `triage_item` with item `incident:<id>` gives its verdict (handled or
escalated) to each of the pattern's items waiting with the officer, each logged as its own verdict
and refusing any it may not take, and `fleet_conflict` is of the `separation` family,
`parcel_no_vehicle` of its hub's `commitments`; the bridge's. `HOLDS_APART_SINCE`: an aircraft the
traffic watch would hold where its hold comes within the fleet's air minimum of another of ours
holding in the air within the vertical minimum (a fixed wing's loiter circle counted: a holder's
reaching twice its radius from where it is, the new one's its radius; one held earlier in the same
look included) keeps on where the traffic's own predicted track, without its uncertainty, stays
outside the minimum (`traffic` event, `holds_apart`), and holds as before where it does not; the
bridge's. `SWAP_WAITING_ONLY_SINCE`: a pack charged in place is swapped onto its vehicle only while
the vehicle still waits for it; one given other work since, or in the air, is left to it (`hub`
event, `charge_in_place` with `left`); the bridge's.

Rules 32 (2026-12-07), our own aircraft apart by the fleet's minimum the same way everywhere, one
named constant for each part. `CLIMB_TO_WAYPOINT_SINCE`: one of ours climbing out is judged as it
flies, its first waypoint reached at its cruise and held there, climbing, until it is at its height
(it was moved along its route at its cruise speed while it climbed, ahead of where it was); the
engine's. `HOLDERS_ON_THE_WAY_SINCE`: one holding behind in a hub's queue is passed over by the one
queued first only within the hub's holding ring (the rules 28 exemption, and the planner's beside-the-
start one), elsewhere it is traffic where it holds; the engine's and the bridge's traffic watch,
which holds one of ours flying to its holding position where it is when one of ours stops on its
way. `ONE_DATUM_SINCE`: heights of ours are compared above one datum, each one's home's height
added (`traffic.home_alt_m`, logged from then; replay flags an older log that carries it); the
engine's and the bridge's. `ORBIT_CLEAR_SINCE`: a holding position keeps clear of one of ours
orbiting near its layer by twice that one's loiter radius and the air minimum's marginal band (at
least the old 200 m); the bridge's.

Rules 33 (2026-12-08), `COURIER_BASES_SINCE`: a base's couriers are vehicles. Where a scenario's
dispatch file names a courier base for a base (`[couriers] bases`), a hand-over to a courier (a
card's courier, a divert to couriers) moves the parcel to that base, where one of its vehicles
collects it after the policy's `[couriers] pickup_s`, in place of the courier that was a timer;
intake gives the couriers an order the base cannot carry (a drop point listed `ground_only`, a mass
over what the base's vehicles carry with room, the base out, stopped or past a hard weather limit)
where it was declined or left to wait; and with `auto_after_s` set, automation hands over one that
has waited that long with no vehicle, one aboard a vehicle that has waited that long without
leaving, one that came back undelivered and one a vehicle's tries were given up on (which failed
before). No rules 28 move goes to or from a courier base. Each is a `parcel` event of state
`courier` with `by` "vehicle", the base and the reason; the bridge's. An `order` event is logged
when an order is placed with a merchant (`[[merchant]]`: its preparation and the walk to the base
make `ready_s`); a scenario with no merchants logs none.

Rules 34 (2026-12-08), `NEST_AIRCRAFT_SINCE`: an aircraft that lives on a charging pad loads,
delivers and charges as its catalog entry says (`load_alt_m`, `load_hover_s`, `drop_alt_m`,
`drop_hover_s`, `cruise_agl_m`, `pad_charge_s`; the facts carry them as `nest`, absent for every
other platform and in older logs). The task layer flies its cruise height and its two hovers, where
every multirotor took off to 30 m and let go from 10 m at once. One with `pad_charge_s` is never
proposed a pack swap, is not kept from work under the swap threshold, and is told its charger is on
while it stands at a base with power (a `hub` event when it begins); one that said a motor failed
is raised `landed_away` with the cause `motor` and the recovery crew as its only control, and is
offered no work until it says the failure is cleared. All of it is the bridge's; the engine
re-derives each decision from the facts logged with it, which now carry `nest`.

Rules 35 (2026-12-08), `TERRAIN_FOLLOW_SINCE`: an aircraft whose catalog entry says
`terrain_follow` (carried in `nest`) has its missions sent in the terrain frame, climbs to its
cruise height where it is before it moves off, and is flown by its autopilot above the ground
under it; under older rules every height is above its home. From the same version the bridge
takes a vehicle's own land detector's word for whether it is in the air where it has a fresh one.
All of it is the bridge's and the task layer's; no rule reads a height differently.

Rules 36 (2026-12-08), `TETHER_SINCE`: an aircraft whose catalog entry gives a line (`tether_m`,
carried in `nest` with `tether_refit_s`) delivers with its winch (MAV_CMD_DO_WINCH), where the
delivery hover was a timer and the gripper let go from the hover's height. An order the line did
not get to the ground fails the op `order not lowered` and comes home (a `look` event, the code
`ORDER_NOT_LOWERED`); an aircraft whose line is gone is raised `line_lost` and offered no work
until it says a line is loaded. The bridge's and the task layer's; the engine's checks are
unchanged.

Rules 37 (2026-12-08), `OFFICER_WATCHES_SINCE`: a policy's `[officer.watches]` is read: an item is
routed to its watch's officer when that officer is on watch, else to the area officer (the
policy's `agent`), else to the person (`officer::route_among`; `triage.routed` carries the item's
`watch` and the officer it went `to`); each officer is on or off watch on its own and a verdict
is its item's officer's or the area officer's; one cause at several hubs is one pattern of the
area. Under older rules the table is dropped from the policy as logged and there is one officer.

Rules 38 (2026-12-08), `ZONE_GUST_EXPOSURE_SINCE`: a drop zone's `gust_exposure` (the places
file; absent: 1) scales the gust the zone check reads (`DZ_GUST_AT_ZONE`), and a limits play may
name `max_zone_gust_mps`, the most gust near the ground at an order's drop zone it lets go
(`plays::order_facts`; the dispatcher holds back what is outside it). The world's low-level gust
hazard reads the same factor, so the rules and the priced risk agree on which descents are the
exposed ones. Under older rules the factor is not read, every zone has the area's gust, and a
play with the limit is refused (replay finds one by its marker).

Rules 39 (2026-12-09), `STREET_WAY_SINCE`: a pickup and a return to a named hub may name the way
there (`route`, before the site), as a deliver names its route: a ground vehicle's way along the
streets, which the proposer takes from the run's road file. The order's path is the way and then
the site, judged as any path is. Under older rules an order that names one is refused
(`ORDER_WAY_IN`) and replay flags the field.

Replay
flags a log whose version is older than a
marker it contains (an event that
cannot have existed then), which catches a log edited to include newer events under an older
version number, and a log of a newer version that is missing an event the version requires.

**Replay.** `replay --rules N` replays a log under version `N` when the log's header is damaged or
a study wants to see a log under other rules (the earlier project used this after each bump);
without the flag it uses the version in `run.started`. Replay refuses a version outside
`RULES_OLDEST..=RULES_VERSION`.

**Policy and rules config are inputs.** `run.started` logs the policy file, the rules config
(`sim/rules.toml` thresholds), the catalog facts, the area set hash and the roster. Changing a
threshold in a config file does not bump the version, because the log carries the value it used
and replay reads it from the log. Changing how a threshold is applied does.

**The golden episode.** A short recorded run, made by the headless simulator, is stored with its
digest. A change that moves the digest bumps the version, and the golden episode is re-recorded in
the same change with the new digest in the commit message. A digest that moves without a bump is a
failed test.

## 6. A worked change

Suppose, after the first commit, the energy rule should add the hover at the drop zone for
copters (its cost was missed in version 1). The change contains:

1. `pub const DROP_HOVER_SINCE: u32 = 2;` and `RULES_VERSION = 2`.
2. In `energy.rs`: the hover term, applied only when `cfg.at_least(DROP_HOVER_SINCE)`.
3. In `replay.rs`: nothing special if replay calls the same function with the logged config; if
   replay has its own copy of an input (a derived number), the same gate there.
4. In `RULES_MARKERS`: if the change added a logged field (`hover_s` in the energy inputs), the
   marker `(2, "check.result.energy.hover_s")`.
5. Tests: a version-1 log made before the change replays clean under 1 and shows no hover term;
   a fresh log under 2 replays clean; a version-2 log given a version-1 header is reported by the
   marker check.
6. The golden episode is re-recorded; the commit message says so.
7. The design document for the rule is updated in the same change, with the version noted:
   "From rules 2, the energy rule adds `energy.drop_hover_s` per delivery stop."
8. DECISIONS.md gets an entry if the change was a choice, not a fix.

## 7. Tests to write

- `RULES_VERSION` is at least `RULES_OLDEST`, and every `*_SINCE` constant is at most
  `RULES_VERSION` (a test that scans the constants).
- Every `*_SINCE` constant is used in at least one `at_least` call and appears in a replay test
  (a grep-based test fails on a constant that is defined but unused).
- Every marker's version is at most `RULES_VERSION`.
- A log with a marker newer than its header version is flagged.
- Replay under each supported version of a stored fixture log for that version gives no mismatch.
- No source file other than the constants module compares `rules` or `version` against a numeric
  literal (a lint-style test that greps for `version >= <digit>`).
- The golden episode digest matches, and the test fails with a clear message when it moves
  without a version change.

## 8. Open questions

1. Retirement. How long are old versions kept? The draft says: while any log the project still
   cares about uses them, and `RULES_OLDEST` is raised in a commit that says which logs it
   retires.
2. Is a bump per change too fine? One bump per merged change is simple and keeps blame clear.
   Several small changes per release could share a bump if they land together; the draft says no.
3. Should a version bump be allowed to change the attention report's definitions, or should that
   report have a version of its own? The draft ties them together and also records the report
   version in its header.
4. Does the policy loader (its schema) get its own `*_SCHEMA_SINCE` constants, as the earlier
   project had? The draft says yes, since a loader that reads a file differently is a decision change.
