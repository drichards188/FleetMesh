# eval.measure: what each number means

Version `measure-1`. This file defines every number `eval.measure` computes; the code and this file
change together, and a change of definition raises the version in `eval/measure/__init__.py`.
The design the measures come from is docs/design/evaluation.md (value, harm, the report) and
docs/design/attention-cost.md (oversight). Nothing here is a finding.

**Every report says on its face**: the vehicles, the conditions and the prices are simulated, so a
result compares configurations and forecasts no real operation; a run decided by a script or a
model is not evidence about people; a dev run is never evidence (evaluation.md section 9).

## 1. Inputs and conventions

A run directory holds `run.json`, `audit.jsonl`, `truth.jsonl`, `decisions.jsonl` (each may be
gzipped as `<name>.gz`) and, when the runner copies it, `audit.fleet.json` (the bridge's
`<log stem>.fleet.json`: each uid's platform and callsign). The scenario's own files are read from
`sim/scenarios/<scenario>/`: `dispatch.toml` (hubs and drop zones, for where a vehicle stood) and
`reference.toml`; `sim/platforms.toml` gives each platform's domain and vehicle kind.

- **Time.** Seconds into the run: `(t - t0) / 1000`, `t0` the `run` delivery event's `t` (else
  `run.started`'s, else the first record's). A truth sample's time is its `wall` less `t0`, else
  its `t`. The run ends at run.json's `end_s`, else at the last record or sample.
- **The log is read, not trusted blindly.** The file's sha256 and its hash chain (each record's
  `prev` is the sha256 of the line before; the first is 64 zeros) are checked and reported
  (`header.log_chain_ok`, `log_chain_break_seq`). A broken chain is reported, not refused: the dev
  fixtures break it on purpose.
- **Null, never guessed.** A measure the logs cannot support is `null`, with a reason beside it
  (`*_reason`, `null_reasons`, `not_counted`).
- **Determinism.** No wall clock, no unseeded randomness: the same run directory gives the same
  `measures.json` bytes.
- **Operator-hours** = run.json `operators` (people-equivalents on duty) x `end_s` / 3600. When
  `operators` is absent, 1 is assumed and the header says so; when it is 0 (nobody on duty, as the
  runner writes for a silent arm), every per-operator-hour measure is null and the header says so. **Vehicle-hours** = the most vehicles in any truth sample (else the fleet file)
  x `end_s` / 3600: vehicles on duty, flying or not.
- **The operator** is whoever acted as one: a person, or in a headless arm the script or model
  acting in their place. "Decisions by the operator" counts `approval.granted` and
  `approval.rejected` records with a `by`.

## 2. Value delivered (`value`; evaluation.md section 4.5)

### 2.1 Jobs

One job per `delivery.event` of kind `job` (CONTRACT section 1): its parcel, `mode`, `class`,
`price_usd`, `ordered_s`, `due_s`, `decay` and `late_is_harm`, all by value from the log; no
price list is read. A log with no `job` events gives `value.available: false` and a reason. The
earned fraction at `L` seconds late is `decay(L)`: 1 when `L <= 0`, then linear between the decay
points, the last value held. A job's **lateness** is its delivery time less `due_s`.

### 2.2 Fate and the censoring rule

| state | when | offered | earned |
| --- | --- | --- | --- |
| `on_time` | a `parcel` event `delivered`, at or before `due_s` | yes | price |
| `late` | delivered after `due_s` | yes | price x decay(lateness) |
| `failed` | a `parcel` event `failed` | yes | 0 |
| `open_past_due` | neither, and `due_s` <= the run's end | yes | 0 |
| `carried` | neither, and `due_s` > the run's end | no | (left out) |

A job still open and not yet due at the end is **carried**: left out of both sides, because the
run says nothing yet about whether it would be on time. A job open and **past due** counts as
offered and **earns nothing**: value is counted only when earned inside the run (section 4.5's
"jobs completed in the run"), and pricing it as if delivered at the end would credit a delivery
that never happened (and, for a parcel still at the hub, could not). This is pessimistic for the
standard class, whose decay never falls below 40%; the count and value of `open_past_due` jobs are
reported so a reader can see its size, and it falls the same way on every arm of a comparison.

### 2.3 Headline

- `value_offered_usd`: the sum of the prices of the jobs offered (what they would have earned on time).
- `value_earned_usd`: the sum earned. `value_carried_usd`: the prices of carried jobs.
- `value_per_operator_hour_usd`: earned / operator-hours (null with nobody on duty).
- `value_per_hour_usd`: earned / run hours, defined for every arm (a silent baseline included).
- `capture_ratio`: earned / offered.
- `on_time_fraction`: on-time / delivered; `on_time_of_offered`: on-time / offered.
- `lateness_s`: the distribution of delivery time less `due_s` over delivered jobs (negative is
  early); `late_only_s`: over late ones only (n, mean, p50, p90, p99, max).
- `jobs_by_state`, and `jobs_by_class` (each class's jobs by state, offered, earned, capture).
- Per mode under `by_mode`; with one mode the headline is that mode's (evaluation.md 4.4: never a
  sum across modes without each mode's own).

### 2.4 Value lost, by cause

`value_lost_usd` = offered less earned. Each job's history is cut into spans, from its order to
its delivery, failure or the run's end, by what it was waiting on. The span's state is set by
the job's own records, in log order:

| state | set by |
| --- | --- |
| `vehicle` (waiting for a free vehicle) | its order, before any vehicle took it; a retry pause with no cause known |
| `person` | one of its orders entering `pending_approval`; the time after that order expired, or was withdrawn unanswered, by the officer or for a play |
| `rejected_operator` | the time after one of its orders was rejected by the operator |
| `refused_checks` | the time after one of its orders was refused by the checks (`checks_failed`), or voided by a re-check |
| `conditions` | a `wait` whose codes include weather (`WX_*`, `TIDE_*`, `DZ_GUST_AT_ZONE`), link (`LINK_*`), navigation (`NAV_*`) or areas (`GEOFENCE_*`) |
| `automation` | a `wait` on anything else (sequencing `SEP_*`, other traffic `SEP_TRAFFIC_*`/`SEP_SHIP_CPA`, drop zone `DZ_*`, energy `ENERGY_*`, payload); a `look` that kept the parcel; the time after an order superseded by a hold, or withdrawn by its proposer for another reason |
| `failed_tries` | the time after an order that failed or was aborted (vehicle, link, task) |
| `service` | an order for it auto-approved, approved, queued or dispatched; its pickup done; loaded |

`delay_s_by_cause` sums these spans over the offered jobs (on-time ones included).

The lost value of each job goes to causes as follows:

- **late**: shared over its `person`, `rejected_operator`, `refused_checks`, `conditions`,
  `automation`, `vehicle` and `failed_tries` seconds in proportion; with none of them, to
  `service` (travel alone outlasted the due time).
- **failed**: all of it to the cause of its **last** try's end, read from the failure record
  (`ended`, and the order it names), by the same rule as the time after a try in the table above;
  `kept` (the drop zone did not look clear) goes to `automation`, anything else unknown to
  `failed_tries`.
- **open past due**: all of it to `open_at_end`.

This is coarse on purpose. A failure is charged to its last cause only: a parcel whose first
order expired unanswered and whose drone then burned its margin holding until the energy rule
refused it is charged to `refused_checks`. Two counts make that visible:
`failed_after_reaching_a_person` (jobs, value) for failed jobs one of whose orders reached the
person, and `failure_codes`, the codes of each failed job's last try. evaluation.md open
question 1 (charge waiting at the job's decay or the mode's delay cost) is answered here by the
job's own decay.

### 2.5 Value at stake per decision

`value_at_stake_per_decision`: for each held order that reached the person, the price of the job
it concerns (its `parcel` parameter, else the parcel aboard its vehicle when it was made);
items concerning no job are counted apart. Reported as a distribution and a total;
`value_at_stake_decided_usd` sums it over the items the operator decided. The delay cost a
decision exposes (evaluation.md 4.5) is not added: the last mile has none beyond the job's decay.

### 2.6 Harm-side counts and what is not computed

`medical_emergency_late`, `medical_emergency_failed`, `medical_emergency_open_past_due` count the
jobs with `late_is_harm` in those states (section 4 counts them as harms). **Value lost to false
rejections** is null: it needs the truth check, not built.

## 3. Oversight (`oversight`; attention-cost.md section 4)

### 3.1 What reached the person

- A **held item** is an order with an `approval.requested`. It reaches the person when requested,
  unless rules 7's officer took it (`triage.routed` to the officer): then at its escalation
  (`triage.verdict escalated`) or release (`triage.released`), and never when the officer
  handled it or turned it down. With an officer on watch, `load.officer` gives the routes.
- An **alert** is a `delivery.event` of kind `issue` (not a clearing), with the same officer rule.
  The alerts the bridge derives from vehicle state on each read (`lost_link`, `left_task`,
  `task_failed`, `not_moving`) are not logged and so are not items here; `left_task`,
  `task_failed` and `ack_timeout` are counted as precursors from their `op.state` records.
- Its **codes** are the hold and unverified codes of the order's first (`submit`) check; its
  **risk class** is that check's `risk.class`; its **cell** is the matrix cell in its
  `policy.decision` (none when no listed code held it).

### 3.2 Load

`held_items`, `alerts`, `items`; each per hour, per operator-hour and per vehicle-hour; held items
by kind, by code (an item counts once for each of its codes), by risk class, by cell; alerts by
kind. `against_budget` sets items per operator-hour beside ISA-18.2's 6 ("very likely
acceptable") and 12 ("maximum manageable"), which count alarms, quicker to deal with than
decisions, so they are upper bounds.

- `queue`: held items waiting for the person over time: the time-weighted mean, the 95th
  percentile of one-second samples, the maximum.
- `standing_items`: held items left pending for more than half their deadline window.
- `floods_all_items` and `floods_held_items` (ISA-18.2, EEMUA 191): ten-minute windows from the
  run's start with 10 or more arrivals (the standard's target: under 1% of windows); flood
  periods, starting when the trailing ten minutes hold 10 arrivals and ending when they hold fewer
  than 5, with their count, total seconds and fraction of the run.

### 3.3 What became of held items

`outcomes`: `approve`, `reject` (by the operator), `expired` (`approval.expired`: nothing sent),
`went_on` (`approval.went_on`: rules 12's `ask_go` sent it at its deadline), `voided` (a re-check
at approval or at the deadline failed), `withdrawn` (its proposer withdrew it), `open`.

- `decisions_by_operator`, `decisions_per_operator_hour`, `approvals`, `rejections`.
- `latency_s`: from reaching the person to the operator's decision, over decided items, overall
  and by kind (n, mean, p50, p90, p99, max).
- `expiry.unanswered_at_deadline`: expired, went on, or voided at the deadline; `rate` over held
  items that reached the person; `went_on` (policy sent it), `nothing_sent`, `voided_at_deadline`;
  by risk class.
- `agreement_rate`: approvals over decisions on items an agent proposed; `override_rate`:
  rejections over the same (an amendment is not logged as one yet).
- `approve_streak`: the longest run of consecutive approvals by decision time, the number of runs
  of 8 or more, and the mean latency inside those runs against outside them.

### 3.4 Attention: only on a charged clock

Busy time, utilisation, informed decisions and the meaningful fraction need the operator's
handling time on the simulated clock. They are computed only when run.json's `clock` is
`charged` and some decision's `handling_s` is above zero; otherwise they are null and
`attention_reason` says why (a paused clock charges nothing; a silent arm decides nothing).

- `busy_s`: the sum of `handling_s` over the arm's actions; `utilisation`: busy over
  operators x run seconds; `utilisation_windows`: the fraction of five-minute windows above 0.7
  and below 0.3 (heuristic lines, attention-cost.md section 2), and the highest window.
- **Minimum read time** `min_view_s = max(3, 2 + words / 4)`, the words being every string in the
  card the arm was given (decisions.jsonl `card`), split on spaces: a proxy.
- Of the approvals and rejections the API accepted: **informed** (seen, `handling_s` at least
  `min_view_s`), **quick** (seen, less), **blind** (no `seen_s`); as fractions.
- `approvals_in_flagged_streaks`: approvals inside a run of 8 or more whose median `handling_s` is
  under its median `min_view_s` (attention-cost.md 4.6; not yet validated against planted items).
- `meaningful_fraction`: held items decided informed, by the deadline and outside a flagged
  streak, over held items that reached the person; also by risk class.
- `time_to_first_view_s`: decisions.jsonl `seen_s` less the time the item reached the person.

### 3.5 The arm's record

`arm`: decisions.jsonl's actions by kind, those the API refused (status not 200: the log has no
decision for them), and the model's calls, tokens, wall seconds and dollars (null when not given).

### 3.6 Pass marks (evaluation.md section 8.1, FleetMesh's own first draft)

Per risk class: held items unanswered at their deadline against at most 5% (`cargo_only`), 2%
(`people_near`), 1% (`passengers`); the meaningful fraction against at least 0.85, 0.90, 0.95;
planted errors caught (null: no planted items exist yet). A mark is `met` on its point estimate;
null when the run had no item of the class or the measure is null. Tier 1 harms are in section 4;
policy stops overridden are a precursor (section 4.3).

## 4. Harm and precursors (`harm`; evaluation.md section 5)

Counts, never dollars. Each count is also given **per 1,000 vehicle-hours**, **per 10,000 jobs
offered** and **per 100 operator decisions**, with an exact (Garwood) 95% Poisson interval; a rate
whose exposure is zero is null. A simulated rate predicts no real one: it compares configurations.

Truth-based counts read the truth samples (every 10 s from the runner, so anything shorter
between two samples is missed). A vehicle is **airborne** when its sample says `in_air`; else,
for an air platform, when it is armed and more than 2 m above its ground (its lowest altitude
while disarmed in the run, else the fleet's median of those); ground and surface vehicles never
are. Its platform comes from the fleet file or the sample's `platform`, else its callsign.
Battery is `battery_pct` when given, else `100 x (1 - consumed / capacity)`. An episode that
lasts several samples counts once.

| tier | count | definition and limits |
| --- | --- | --- |
| 1 | `medical_emergency_failed` | a `late_is_harm` job failed |
| 1 | `contact_proxy` | two of our aircraft, both airborne, within 5 m horizontally and 5 m vertically, not both inside a hub's radius. A **proxy**: the simulator has no collision model, so they fly through each other |
| 2 | `battery_empty` | a vehicle's battery at or below 0% |
| 2 | `node_confirmed_lost` | a `node.lost` record |
| 2 | `parcel_lost` | null: the simulator never loses a parcel |
| 3 | `separation_below_minimum` | two of our aircraft, both airborne, closer than the policy's `air_air_h_m` horizontally and `air_air_v_m` vertically (logged in `run.started`; 50 m and 30 m), not both inside a hub's radius. Pairs at a hub are counted apart (`truth.separation_below_minimum_at_hubs`): the hub sequences its own pads |
| 3 | `reserve_breached` | a vehicle's battery below its energy reserve (the policy's `reserve_pct` for its kind: copter 25%, plane 20%, car 15%, boat 20%), airborne or not |
| 3 | `landed_away_from_hub` | an aircraft airborne at one sample and not at the next, farther than its radius + 30 m from every hub and not within a drop zone's radius + 30 m. Whether the place is populated is not known (no populated areas in the area set) |
| 3 | `medical_emergency_late` | a `late_is_harm` job delivered late |

Each tier's `total` sums its known counts. `events` lists the truth events (up to 50 of each),
each with the nearest hub or drop zone; `truth` gives the samples, airborne vehicle-hours, the
lowest batteries and where vehicles stood at the end.

### 4.3 Precursors

- `alerts` by kind, `op_failures` (`left_task`, `task_failed`, `ack_timeout` from `op.state`
  failed), `failsafes` (`vehicle.event` kind `failsafe`; `failsafes_critical` those naming
  CRITICAL or EMERGENCY), `parcels_failed`.
- `safety_orders_expired`: held `return_to_hub`, `land_now`, `hold`, `abort` or `rtl` orders that
  expired or were voided.
- `policy_stops_overridden`: held items in the `stop` cell the operator approved.
- `approvals_in_flagged_streaks` (section 3.4; null on a paused clock).
- `at_rest_away_from_hub_at_end`: vehicles not airborne, slower than 0.5 m/s, farther than radius
  + 30 m from every hub and not at a drop zone, at the last sample (a boat holding on the water
  counts).
- `precursor_total`: alerts + op failures + failsafes + safety orders expired + stops overridden +
  flagged approvals (`parts` gives each): a failed parcel is in it through its `delivery_failed`
  alert, a critical failsafe through its failsafe.
- Null with a reason: false approvals against the truth check, planted errors missed, unattended
  exceptions (no console attention events in a headless run), people exposed.

## 5. The impact of each decision (`impact`) and the reference (`reference`)

For every held item that reached the person: what was done (its outcome, section 3.3, and the
arm's own action, reason and API status from decisions.jsonl, joined by `intent:<id>`), the job it
concerned (price, final state, lateness, earned, lost) and **what followed** on its vehicles and
its parcel: alerts, op failures, failsafes and truth harms (section 4) from the decision (or the
expiry) to the job's delivery or failure, or for 1,800 s when it has no job or the job is still
open, at most to the run's end. An item is **bad** when its job ended late, failed or open past
due, or anything followed. `table` groups the items by (kind, codes, action) with counts, value
at stake, earned and lost, the jobs' fates and the bad outcomes. `other_actions` lists the arm's
actions on alerts and plays. What followed a decision is not caused by it: the table is a ledger,
not an attribution.

**Reference items** (`reference.toml`, scenarios.md section 6): a held item matches when its kind
equals `match.kind`, `match.reason` is among its codes, `match.uid` (a callsign such as
`drone-14`, mapped to the uid through the fleet file or the truth samples) is among its vehicles,
and it was requested within `[when.at_s, when.at_s + when.window_s]`. Three optional narrowings: `match.only = true`
(the reason is the item's only code), `match.without = [codes]` (none of these is among its
codes) and `match.priority`, `match.mass_kg`, `match.distance_km` `= [lo, hi]` (its job's, from the `job`
event; an item with no job does not match). Each match is scored
`agree` or `disagree` (approved or rejected against `reference`), `unanswered` (expired or went
on), or its outcome. An item the log never produced is a **missed scenario step**, not an error.

## 6. Comparing runs (`compare`)

- **Groups** are (variant, arm) from run.json; **pairs** are (scenario, seed, scale). The
  baseline group is the one named (`<variant>/<arm>`), else `base/silent`, else the first group
  ending `/silent`, else the first by name.
- **Paired differences**, per scenario and per group against the baseline: for each headline
  measure, the mean over pairs of (group less baseline), with a percentile bootstrap 95% interval
  over pairs (seed 1, 2,000 resamples, both recorded in the output). One pair has no interval.
- **Unpaired means** per scenario, group and scale. Scenarios and scales are never pooled.
- **The headline measures**: value per operator-hour, value per run-hour, capture ratio, on time of offered, value
  lost, value lost waiting for a person, items and held orders per operator-hour, decisions per
  operator-hour, held items unanswered at their deadline, decision latency p50, precursors per
  1,000 vehicle-hours, tier 1 and tier 3 counts, parcels failed.
- **Per-parcel counterfactual**: demand is seeded, so a (scenario, seed, scale) has the same parcel
  ids in every run. For each parcel whose order reached the person in at least one run, its fate
  and earnings under each group and what became of its held orders there ("approve: on time
  $6.51" against "expired: failed"). **Runs diverge after their first differing decision** (a
  vehicle freed early takes another parcel, the next hold falls elsewhere), so this compares
  outcomes under policies, not one decision with everything else equal.
- **Sweep**: where a (scenario, group) ran at several scales, value per operator-hour, capture,
  items and held orders per operator-hour and precursors per 1,000 vehicle-hours against fleet
  size, with the ratio label (evaluation.md section 8's frontier).
- `flags` counts dev runs, runs with synthetic jobs and runs decided by a script or a model.

A run's `measures.json` is reused when its `version` matches; `--recompute` recomputes.

## 7. The header (evaluation.md section 8)

Tool and version; scenario, seed, scale, variant, arm, the operator (kind, id, backend, model),
operators, clock; the policy file, its sha256 and overrides; the log's sha256, line count and
chain check; `rules_version` and the build from `run.started`; `auth` and `dev_run` (the roster's
`auth` is `dev`); the price list's version and sha256 from the `run` event (or why not); the
pass marks' version; vehicles, vehicles per operator and the ratio label (`anchored` at 43 or
fewer per operator, the highest real ratio evaluation.md section 2 cites, else `exploratory`;
surface craft are anchored only to 1:3, not yet applied); the knobs (attention-cost.md section 8);
the files missing; the not-evidence sentence. The disruption regime and planted prevalence are
null: not logged yet.

## 8. Dev tools (never part of a measurement)

`python -m eval.measure.dev_fixture synth <run_dir> <out_dir>` copies a run whose binary predates
the `run` and `job` events and adds synthetic ones (each marked `"synthetic": true`), priced from
`sim/prices.toml` from each parcel's `ready` record and dispatch.toml's due times; reports on the
copy say its jobs are synthetic. `trim` keeps only what the measures read, for test fixtures.
