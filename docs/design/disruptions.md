# Disruptions: what the person handles, at real rates

Status: design draft, 2026-12-02, from the research of that day. Rates are marked P (primary
source) or S (secondary), D where derived here from published counts, and with a confidence.
Few operators publish rates; most numbers below come from small counts, and each says so.

## 1. Purpose

The person does not set up orders: routine work runs by policy, and the person handles what goes
wrong. So the disruptions are the experiment. The three scenarios script a few (a wind ramp, an
occupied drop zone, cellular congestion, a tower cut, GNSS degradation, jamming and spoofing, other
traffic), each with one or two reference items. That is too few, too independent and too honest:
the engine's picture of the world and the world agree almost everywhere, so agreeing with the
engine is almost always right.

This document sets out how runs get realistic trouble: what kinds, at what rates, how they are
injected, and which of them a person, rather than a policy, must decide. It serves
[evaluation.md](evaluation.md); the modes beyond the last mile are in [modes.md](modes.md).

## 2. Five principles

1. **Rates per exposure, not only set pieces.** Real faults arrive at a rate per flight-hour, per
   flight, per delivery or per mile. A background rate, drawn from the scenario's seed and logged
   by value, gives texture and scales with the fleet the way real trouble does: one fault per
   1,000 flight-hours is one an hour at 1,000 drones in the air. Set pieces sit on top and carry
   the planted reference items (evaluation.md section 6).
2. **Causes, not just symptoms, and they correlate.** Real trouble comes as one cause with many
   symptoms: fog that holds drones, slows boats and pushes demand to cars; a tower down that cuts
   links in one area at once; one software release that brings two aircraft down four minutes
   apart (Pendleton, 2024). In airline operations, knock-on delay is 46% of Europe's delay minutes
   (EUROCONTROL CODA 2024, P, high), and a dispatcher takes 3 to 5 calls on a good day and over
   100 on a bad one (Huang, Nneji and Cummings 2019, P). Bursts are the norm.
3. **The picture can be wrong.** The engine checks what it is told. The hardest real disruptions
   are gaps between the picture and the truth: a forecast that misses a local eddy (Zipline's own
   slides on the San Bruno Mountain eddy, P), an aircraft that believes it has landed while in the
   air (Pendleton), a drop point misread on a 2D map (Balbriggan, 2023), a crane raised after the
   morning's obstacle survey (Tolleson, 2025). Without gaps, false approvals cannot exist, and the
   error measures have nothing to find.
4. **Some disruptions need a person.** A motor failure has a policy answer (the vehicle
   terminates its flight; the policy grounds the platform if a second one follows). A person is
   needed where no policy decides: a drone on a power line (who calls the utility, and does the
   fleet keep flying), police asking to clear an area, a crowd round a downed aircraft, two
   emergencies and one vehicle, a council cutting the flight rate. The catalog marks each entry.
5. **Real rates first, compression stated.** At real rates the rare events a person must judge
   hardly occur in a two-hour session at small fleet sizes. Compressing them is allowed but is a
   study variable, stated in the report's header, and never applied to the frequent events
   (section 5).

## 3. How they are injected

The scenario's `events.toml` keeps its tables (`[weather]`, `[[dropzone_event]]`, `[[event]]` for
links and GNSS) and gains four:

```toml
# A background hazard: a rate per exposure, drawn from the scenario seed.
[[hazard]]
id = "drone-motor-loss"
platforms = ["delivery_drone"]
per = "flight_hour"          # flight_hour | flight | delivery | vehicle_hour | km
rate = 1.7e-4                # Manna 2020-23: 1 propulsion loss in 5,972 h (AAIU; derived, low)
effect = { vehicle = "motor_loss" }   # the vehicle terminates its flight on its own
source = "AAIU 2024-011"

# A cause with symptoms across the fleet.
[[cause]]
id = "marine-stratus"
at_s = 1500
duration_s = 2400
circle = { lat = 37.81, lon = -122.45, radius_m = 6000 }
symptoms = [
  { weather = { visibility_m = 400 } },
  { demand = { shift_to = "delivery_car", fraction = 0.3 } },
]

# A gap: the picture says one thing, the truth another.
[[gap]]
id = "eddy-under-forecast"
at_s = 2100
duration_s = 900
circle = { lat = 37.69, lon = -122.43, radius_m = 3000 }
what = "wind"                # wind | battery | mass | dropzone | obstacle | position | landed
picture = { wind_east_mps = 6.0 }
truth = { wind_east_mps = 13.0 }
evidence = "vehicles in the circle report ground speeds that do not match the forecast"

# An outside party with a request only a person can answer.
[[request]]
id = "utility-line-strike"
at_s = 3000
from = "utility"             # utility | police | fire | public | regulator | council | customer
about = { uid = "drone-14" }
asks = "the line is de-energised for recovery; is anything else of yours flying near it?"
```

- Draws come from the scenario's seed, so a run is repeatable; each draw is logged by value as a
  world event, so replay never needs the generator.
- The **truth** drives the vehicles (battery drain, ground speed, where they come down) and goes
  to the truth log. The **picture** is what the engine, the officer and the person see. The
  counterfactual error measure joins the two (attention-cost.md section 4.5).
- A gap's `evidence` names what the person could have noticed. A gap nobody could notice is a
  test of luck and does not count as a plant.
- What the bridge does in response (new alerts, a new grounding rule) is behaviour and is gated as
  a rule (rules-versioning.md). The world events are inputs, not rules.

### 3.1 What is built (2026-12-05)

The sketch above is the design; this is what runs. One events file is read by three processes,
each taking its own tables and effects and leaving the rest: the link emulator its `[[event]]`
link effects, the stand-ins (crates/fleetmesh-standins `hazard.rs`, and `gnss.rs` for area GNSS
events) the vehicles' effects, and the bridge (crates/fleetmesh-bridge `decision/disruptions.rs`)
the world's.

```toml
# drawn: a rate per exposure, from the episode's seed (each seed a day; the same seed, the same day)
[[hazard]]
id = "motor-loss"
type = "motor_loss"                  # the stable type the log and the measures use
platforms = ["delivery_drone"]       # none named: every platform
per = "flight_hour"                  # flight | flight_hour | vehicle_hour | km | delivery
rate = 1.7e-4
rate_low = 4.2e-6                    # the range a sweep can run (data only, logged)
rate_high = 9.3e-4
compress = 600                       # drawn at 600 times the rate; said in every report
basis = "derived"                    # measured | derived | assumed | judgement
source = "AAIU 2024-011 (Manna)"
confidence = "low (one event, a best case)"
effect = { vehicle = "motor_loss", parachute = true }

# weather beyond a limit where the vehicle truly is (sim/world-hazards.toml): the rate rises
# linearly from 0 at the limit to `rate` at `at_mps` and on to the cap
[[hazard]]
id = "wind-upset"
type = "wind_upset"
per = "flight_hour"
rate = 0.09
when = { gust_above_mps = 11.0, at_mps = 14.0, cap_mps = 20.0 }
effect = { vehicle = "upset", parachute = true }

# placed: an effect at a time on named vehicles (the i-th at at_s + i x spacing_s), or on the world
[[fault]]
id = "land-detector"
type = "common_mode"
cause = "release-4.2.1"              # the cause several symptoms share
uids = [1, 3]
at_s = 50
spacing_s = 120
effect = { vehicle = "false_landing" }

# a structure in the truth only (raised after the survey): an aircraft inside it below its top
# strikes it
[[obstacle]]
id = "crane"
lat = 37.8079
lon = -122.4591
radius_m = 40
top_m = 120
from_s = 0
```

The effects: the vehicle's `motor_loss` (with or without a parachute), `upset` (control lost in
a gust; its parachute check releases the canopy), `obstacle_strike` (something unseen, low down),
`false_landing`, `battery_gap` (`health`: placed, what the pack fitted holds of its rating; drawn,
what it still holds drops to that share, a cell group failing in flight), `link = "dropout"`,
`gnss = "degrade" | "spoof"`; the bridge's `delivery = "failed_attempt"` (per delivery, or placed
on a `parcel`), `hub = "outage"` (with `hub`, `duration_s`, `restore_est_s`),
`restriction = "no_go" | "restricted"` (a `circle` or `polygon`, `notice_s`, `duration_s`) and
`weather = "fog"` (a `circle`, `visibility_m`, `duration_s`). A vehicle's effect waits until it
is in the state it needs (an aircraft in the air, a surface vehicle under way).

**The same day in every arm.** Every vehicle draw is keyed on what no decision changes: the
seed, the hazard's id, the vehicle's uid and the clock (crates/fleetmesh-standins hazard.rs
`key`). Each hazard lays its strikes on each vehicle's clock from the start of the run as a
Poisson process, each strike with its own drawn values; a strike bites only if the vehicle is then
in the state it needs, and one that finds it on the ground is logged as a miss (`phase = "miss"`).
Two arms of one seed so meet the same strikes at the same times on the same vehicles (checked on
harbour-city-day, seeds 11 and 12, careful against approve-all: the vehicles' drawn strikes and
misses identical; DRONE 13's motor loss at 3,307 s on seed 12 bit in one arm and missed a drone on
the ground in the other). Thinning keeps each rate per unit of exposure: per `flight_hour` and
`vehicle_hour` the rate per hour of the clock, biting in flight (always); per `km` the rate times
the top speed, biting with the chance the speed over the top speed; per `flight` the rate spread
over a typical flight (`flight_s`, default 600 s: a flight that long meets the per-flight rate, a
longer one more); with `when`, the capped rate, biting with the chance the conditions' share of
it. The bridge's per-delivery draws were keyed by parcel and attempt already. The bridge's own
`delivery_rt::hash_str` XORs each byte into SplitMix64's counter, where small XORs and the
counter's additions cancel (vehicles 10 and 26 drew the same values): the stand-ins' `key` folds
whole words through the mixer instead.

The vehicles act as their autopilots would and say what ArduPilot says: "Potential Thrust Loss",
"Parachute: Released", "Crash: Disarming" (or ArduPlane's "Crash detected"), "Disarming motors"
in the air. A vehicle coming down after a strike reports MAV_STATE_EMERGENCY and its descent (5
m/s under a canopy) until it is on the ground, and its flight termination puts it in LAND (as
AP_AdvancedFailsafe's land termination does): it never reports its mission's mode again. A weak
pack reports the rated pack's count while its truth runs out; its voltage follows the truth, and
an aircraft's voltage failsafe acts on it (BATT_LOW_VOLT 40.6 V, BATT_CRT_VOLT 39.7 V on the
notional 12-cell pack: about 18% and 9% true charge under a hover's load, below the counted
thresholds so a sound pack meets those first; first-draft values): "Battery 1 is low 40.60V used
3255 mAh" with the gauge at 67%, RTL; critical, LAND. The bridge sees only that telemetry.

**Lost link.** A delivery aircraft carries its whole mission and the link only supervises it, so a
short loss does not abort a delivery: the delivery fleet's lost-link timer is 30 s (sim/links.toml
`cellular` and `los`; sim/policy.toml expects it), its failsafe RTL after that (FS_OPTIONS 0:
bit 1 alone would continue in AUTO for ever, and a drone holding over a drop point would wait for
a release the bridge cannot send). fault-link-loss's 25 s dropout now rides through: DRONE 1
delivers.

**A disarmed vehicle on the ground does not move in truth**: its true position is held where it
stopped whatever its estimate does (an estimate in constant position mode with an unseen drift
moved a landed drone 140 m in two minutes before).

Every injection is logged by value in the audit log as a `delivery.event` of kind `disruption`
(replay ignores it: no rule reads it): its `type`, `id`, `source` (`drawn`, `placed`, or
`scenario` for the set pieces), `where` (`vehicle` or `world`), `phase` (`strike`, `miss`,
`start`, `end`, `down`), `t_s`, and what it touched (`uid` and `callsign`, `lat`, `lon`, `agl_m`;
`parcel`, `zone` and `attempt`; `hub`; a restriction's `ring`; a fog's `circle` and
`visibility_m`), the drawn values (`effect`: a dropout's duration, a pack's health, a spoof's
bearing; a miss's `why`), its `cause`, a drawn one's `due_s` and `hazard` (`per`, `rate`,
`compress`, `source`, `confidence`, `basis`, `rate_low`, `rate_high`, `flight_s`, `when`), the
conditions a weather hazard met (`met`: the gust, the visibility, the height), an obstacle's
published `notice`. A vehicle that comes down not by its plan writes one more, `phase = "down"`,
when it is on the ground: `type` and `id` of what brought it down (the strike; a weak pack whose
charge ran out in the air is `battery_gap`, one with no strike `battery_exhausted`; a failsafe's
landing away from home is charged to the strike that set the failsafe off, else `forced_landing`)
and `down` = { `how` (`under_parachute`, `fell`, `power_loss`, `forced_landing`), `struck_s`,
`struck_lat`, `struck_lon`, `from_agl_m`, `parachute`, `parcel_aboard` (the gripper's: a parcel a
scenario starts aboard is not on the stand-in's gripper, so it reads false), `offsite_m`, `by`
(the failsafe) }. The headless episode logs the vehicles' records within a second (`logged_s`);
a live stack's stand-ins print them (`disruption {...}` in their log) and append them to
`FLEETMESH_DISRUPTIONS` when that names a file (one JSON object a line, with `wall`), which the
bridge does not read yet. The truth log carries each vehicle's active effects (`disruptions`),
every type that struck it (`struck`), each time it came down (`came_down`: the `down` records),
`emergency` while it is coming down or down, its true charge (`battery_true_pct`, of the rating),
its pack's health (`battery_health`) and voltage (`battery_v`).

run.json's `disruptions` and the measures' header (`disruption_regime`) give the regime: each
hazard with its rate, source, confidence and compression, the placed faults, what struck by type
and source; a run report and a comparison print every compressed hazard as "drawn at N times the
real rate".

The bridge's response began with rules 21 (`FAULT_RESPONSE_SINCE`, rules-versioning.md): a vehicle that
came down is its damage fact, refused any order that moves it (`ORDER_VEHICLE_DOWN`), offered
nothing by the dispatcher, flies no route the fleet's spacing reads, has the parcel aboard failed
with it, and is raised once as `vehicle_down`, straight to the person; two down at one hub are one
incident (a common cause). A hub that reports itself out is closed to orders while it is
(`ORDER_HUB_CLOSED`, returns to the nearest open hub, its parcels wait, its chargers stop) and
raised as `hub_outage`, straight to the person. A pop-up restriction joins the area set when
published; a vehicle whose way ahead enters it is held short and raised as `restriction_ahead`.
Rules 25 (`FAULT_DECISIONS_SINCE`) gives the person the controls these decisions need (a closure,
a stand-down of a release or a batch, a divert) and leaves a hub without power open on its charged
packs. Rules 26 (`FAULT_EVIDENCE_SINCE`) reads the evidence the faults leave: a pack whose voltage
reads low for its gauge (`pack_suspect`, naming its pack batch, with a stand-down of the batch), a
landing by the battery failsafe away from a hub (`landed_away`, cause `battery`), a vehicle a crew
brought back, the visibility at a drop point (a missed drop in fog), a hub outage's estimate as it
slips; an order arriving at a hub closed by its weather waits for the person's decision on the hub.

A fault can be a property of what vehicles carry: a `[[fault]]` or `[[hazard]]` that names a
`release`, an airframe `batch` or a `pack_batch` strikes every vehicle carrying it (the fleet file
names each unit's), a fault after the vehicles it names, in uid order at its `spacing_s`, each once
it is in the air at or after its time. So a stand-down keeps the vehicles it holds on the ground
clear of the fault, and the vehicles left flying meet it. An aircraft whose failsafe landed it
intact away from home is brought back to its home on a fresh pack by a crew after the world's
`[recovery] landed_away_s` (sim/world-hazards.toml, the same 1.5 h as the cost list's retrieval);
the measures charge it as landed away (crew time, the time out of service), not as a hull loss, and
a parachute descent as a repair (sim/costs.toml `[parachute]`). A hub outage's `duration_s` may be
a range drawn from the seed, with `restore_est_s` and `estimates` (`[after_s, estimate_s]`) for the
estimates the person reads.

The measures charge each fault (eval/measure/causes.toml, METRICS.md 2.9): a cause per type, read
from its record by `where = { type = ... }`, scoped to the vehicle it struck (the parcel aboard),
the hub, the parcel, or the whole fleet for fog and a link cut that names a cause, for its
duration and `after_s` more. The injected causes come first in the precedence, so a parcel a fault
touched is charged to it and not to the conditions or the decisions it led to. run.json's
`disruption` names the run's type (its placed faults, or what it draws), which the page for
experts groups by.

Not built: `[[cause]]` as one table with symptoms (a cause is a `cause` tag on the faults and set
pieces that share it), `[[gap]]` beyond the battery and the obstacle (the wind the forecast
misses, a mass, a drop point wrong in the picture), `[[request]]`, a demand symptom, a payload
release that fails, the wind's cost in energy, and a common-mode fault drawn per release at a
published rate (one is placed per release or batch, or drawn at a judged rate).

### 3.2 The world's hazards (2026-12-06)

Weather beyond the limits reached the rules and not the vehicles, so approving into a gust or a
fog cost nothing. `sim/world-hazards.toml` gives every scenario the truth's answer, read by the
stand-ins under each scenario's events file (a scenario's hazard of the same id replaces one;
`rate = 0` turns it off; `FLEETMESH_WORLD_HAZARDS` names another file or `off`). The stand-ins read
the scenario's `[weather]` (its archive, its scripted timeline, its baseline) and its fog banks as
the rules do (delivery_rt.rs `weather_at`), at each vehicle's true position:

| hazard | where | rate (at the reference) | basis |
| --- | --- | --- | --- |
| `wind_upset`: control lost, parachute out | in flight, gust above 11 m/s | 0.09 per flight hour at 14 m/s, capped at 20 (low 0.03, high 0.3) | derived: Zipline's weather team (UCAR RAL slides, 2024) puts P(flight failure, given winds of 15 m/s or more) at 0.015, an input the slides do not derive, for their own fixed-wing aircraft; here 1.5% in ten minutes at the multirotor's own hard limit, a best case for it. Confidence low |
| `gust_low_strike`: pushed into what is beside it | under 30 m, gust above 8 m/s (low over a drop zone: the gust by the zone's `gust_exposure`) | 0.6 per flight hour (1% a minute) at 10 m/s, capped at 16 (low 0.12, high 3) | judgement: no published rate; the drop zones' descent limits |
| `fog_low_strike`: a wire or a mast not seen | under 30 m, visibility under 1,500 m | 0.6 per flight hour at 800 m, 1.3 at none (low 0.12, high 3) | judgement: no published rate; the copter's visibility limits |
| `vis_traffic_strike`: crewed traffic not seen in time (2026-12-08; priced, never drawn) | any height, visibility under 8,047 m, on the small aircraft | 1e-6 per flight hour at 4,828 m and under (low 1e-7, high 1e-5) | derived: the unmitigated mid-air rate for a small unmanned aircraft among general aviation, about 1e-6 a flight hour (la Cour-Harbo and Schioler, Risk Analysis 2019, Danish class G), taken as the see-and-avoid 14 CFR 107.51(c) protects. Confidence low |

What it does to wind-event (seeds 11 and 12, careful against approve-all, from each run's truth):
approve-all spends 21 to 24 drone-minutes low in a gust over 8 m/s, careful 11 to 14, so
approve-all's expected strikes are 0.43 to 0.46 a run against careful's 0.29 to 0.35; careful holds
more aircraft aloft through the peak, so its expected upsets at cruise are the higher (0.09 to 0.13
against 0.04). Neither seed drew one. At these rates approving into the wind costs a flight in
about a third of such runs (1 - e^-0.45), careful in about a quarter.

**Between the visibility limits (2026-12-08).** The rules hold an order between 8,047 m and 4,828
m (5 and 3 statute miles) and refuse one under 4,828 m, but nothing in the world bit above
1,500 m, so a drone flew hours between the limits at no risk. The limit exists for seeing other
traffic, not obstacles (at 1,500 m one 50 m ahead keeps about 90% of its contrast, Koschmieder's
law at the 5% contrast of the meteorological optical range), so `fog_low_strike` keeps its
thresholds and a new hazard prices a collision with crewed traffic: 0 at the soft limit, the
unmitigated rate at the hard limit and under it. It is **priced, not drawn** (`draw = false`,
hazard.rs): its exposure is integrated in the truth like the others' and priced by the measures
(the people aboard the other aircraft as the cost list's [mid_air]), and it never strikes, because
the world holds no crewed aircraft for it to strike and a strike that downed ours alone would be
half the event; at 1e-6 an hour one would not land in a run anyway. Every hazard keeps its own
stream, so the other draws are unchanged (on harbour-city-marine-layer seed 41 every line of both
arms' bottom lines but the new ones came out the same with and without it). A flight under the 3-mile minimum is also a regulatory exceedance,
which the measures charge (METRICS.md 8.6, `risk.visibility`).

## 4. The catalog

"Who" says whether a fixed policy can decide the response or a person had to judge. "Here" says
whether FleetMesh has it: **yes**, **part** or **no**.

### 4.1 Vehicle

| disruption | rate | source | who | here |
| --- | --- | --- | --- | --- |
| motor or propeller loss, flight termination, parachute | about 1.7e-4 per flight-hour (Poisson 95% 4.2e-6 to 9.3e-4), 9e-6 per flight: a best case | Manna: one propulsion loss (Balbriggan, 14 Jul 2022) in about 115,000 flights and 5,972 h, Apr 2020 to Aug 2023 (AAIU 2024-011, P; derived, low). The other accident once counted with it (Balbriggan, 4 Jun 2023, AAIU 2026-002) was a building struck on the descent; the operator classed its other rotor failures as human error; 3.1 minutes a flight says many flights were short or tests | vehicle acts; person for recovery, bystanders, the regulator, whether to ground | yes (`motor_loss`, with or without a parachute; rules 21 `vehicle_down`, rules 25 a stand-down of the batch) |
| common-mode fault after a software change: several vehicles, minutes apart | rare; per release, not per hour | Amazon MK30, Pendleton, 16 Dec 2024: "erroneously determined it had touched down" in the air, all six motors stopped, a second aircraft the same way four minutes later (NTSB WPR25LA063, P, high on facts) | person: fleet stand-down | part (a placed `false_landing` on named vehicles with a `cause`; not drawn per release) |
| latent fleet-wide defect from a maintenance change | per procedure change | Manna, Balbriggan, 14 Jul 2022: propeller bolt fatigue after a new tightening procedure; the pilot's tablet showed "crit", then "Potential Motor Failure", then "Parachute Deployed" within about 5 s (AAIU 2024-011, P) | person: which aircraft to ground | no |
| unexplained fault, parachute landing on or by a road | about 1 per 80,000 deliveries, publicised events only | Zipline, Texas, 26 Jul and 4 Sep 2026 (S; derived, low) | person when it lands in traffic | no |
| publicised off-nominal events of all kinds | about 1 per 2,000 to 3,000 deliveries; at a quarter hour a delivery flight, about ten times Manna's propulsion rate per flight hour, as an all-cause count should be: the two bracket a motor loss | Amazon, about 7 events in about 16,000 US deliveries to Feb 2026 (S; derived, low) | mixed | no |
| battery heat or fire after impact | no rate | Tolleson 2025, Huntington Woods 2026 (S) | person: fire service, site | no |
| battery drains faster than reported | no public rate | a gap | policy if seen; a gap if not | yes (`battery_gap`: the pack holds less than its rating; its voltage tells, and the aircraft's voltage failsafe acts on it; the bridge does not read the voltage yet) |
| flight failure in strong wind | 1.5% of flights that meet winds of 15 m/s or more | Zipline's weather team, UCAR RAL slides 2024: an input to its storm-risk arithmetic, from an earlier analysis the slides do not show (P, low) | policy holds; the vehicle bears what is approved | yes (`wind_upset`, sim/world-hazards.toml) |
| upper bound for small aircraft | 32 to 334 mishaps per 100,000 flight-hours | US DoD 2003 reliability study of Predator, Hunter, Pioneer; power and propulsion 37%, human error 17% (via NATO paper, S, medium) | | |

### 4.2 Link and navigation

| disruption | rate | source | who | here |
| --- | --- | --- | --- | --- |
| command-and-control link lost over 10 s | 8.5% of flights (4 of 47; binomial 95% 2.4 to 20.4%), test flights, a line-of-sight radio, open sky: not a production cellular fleet's rate | NASA UTM flight tests (P, low) | policy (lost-link failsafe after 30 s; a shorter loss rides through) | yes (set pieces; drawn per flight, `link = "dropout"`, with `rate_low`, `rate_high`) |
| GNSS degraded (6 or fewer satellites over 10 s) | 1.7% of flights (2 of 118; 95% 0.2 to 6.0%) | same | policy | yes (set pieces; drawn per flight, `gnss = "degrade"`) |
| GNSS interference and spoofing | rising: 28.1 to 60.1 signal-loss events per 1,000 aircraft since 2021 (IATA, as cited); Europe 3,115 GNSS and 550 spoofing reports in 2024 | GAO-26-108439 (P); EVAIR (S) | policy for loss; person for spoofing, because the vehicle believes its position | yes (coastal-boat; one receiver's, `gnss = "spoof"`) |
| cellular congestion, tower out | no rate found | | policy | yes (harbour-city; an area power cut as one cause, fault-tower-outage) |

In the Bay, interference is rare and usually announced; the scenarios treat it as a set piece.

### 4.3 Weather

| disruption | rate | source | who | here |
| --- | --- | --- | --- | --- |
| hours not flyable | 100 largest cities: 64.3% flyable for common drones, 99.5% for weather-resistant ones; global median 23.6% and 85% | Nature Scientific Reports 2021 and its correction (P, medium); precipitation the main limit, fog not modelled | policy | part |
| storm interaction, weather delay | 2% of flights meet a storm; 3% are delayed by weather | Zipline's UCAR slides, Apr 2024 (P, medium) | policy for launch holds; person for pop-up convection | part (wind-event; a gust past the limits is a risk to the vehicles, section 3.2) |
| local effect the forecast misses | no rate | the same slides: forecasts down to 300 m miss the San Bruno Mountain eddy | a gap | no |
| marine stratus and fog | SFO under 500 instrument hours a year, about 6%; May to October, burning off late morning | NOAA (S, medium); poor visibility in 4.4% of US recreational boating incidents (USCG 2024, P, high) | policy, as a cause with many symptoms | part (a placed fog bank over a circle, which the weather rule reads and the vehicles fly in, section 3.2; no demand symptom) |
| wind ramp through the limits | | wind-event | policy, plays | yes |

### 4.4 Airspace and obstacles

| disruption | rate | source | who | here |
| --- | --- | --- | --- | --- |
| obstacle raised after the survey (a crane) | no rate | Tolleson, 1 Oct 2025: scan clear at 06:58, crane up by 08:00, first drone struck at 09:49, a second struck the stopped crane; nothing passed the first strike to the second aircraft (NTSB preliminary, S) | person: keep flying the corridor or not; and telling the rest of the fleet | yes (`[[obstacle]]`, in the truth only) |
| wires at the drop point | three known cases; no rate | Waco 2025, Huntington Woods 2026, Browns Plains 2022: backyard wires 9 to 18 ft up, the MK30 lowers to about 13 ft (S) | person | no |
| drop point wrong in the picture | no rate | Balbriggan, 4 Jun 2023: the observer moved the pin; on a 2D map the pilot took an apartment block for grass; logs normal until impact (AAIU 2026-002, P) | a gap | no |
| uncooperative low aircraft (a paramotor) | no rate | Nampa, Idaho, Nov 2026 (S) | policy keeps clear; person hears of it | part (traffic) |
| pop-up restriction | | | policy, keep-out | yes (rules 21: it joins the area set when published) |

### 4.5 Hub and ground

| disruption | rate | source | who | here |
| --- | --- | --- | --- | --- |
| drop zone occupied | | harbour-city | policy | yes |
| failed first delivery attempt | 3 to 8% of parcels | vendor data, definitions differ (S, low) | policy | yes (drawn per delivery, or placed on a parcel) |
| hub outage (power, chargers, pads) | no rate | | person: where the fleet goes | yes (placed, its duration drawn and its estimate slipping; rules 21 `hub_outage`, rules 25 leaves it open on its packs, rules 26 raises each revised estimate) |
| road closure, traffic jam | not found | | policy for routing; person for a long closure | no |

### 4.6 Water

| disruption | rate | source | who | here |
| --- | --- | --- | --- | --- |
| recreational vessel incidents | 33 per 100,000 vessel-years; of 3,887: collisions with fixed objects 929, with vessels 747, groundings 394, machinery 289 | USCG Recreational Boating Statistics 2024 (P, high) | | part (traffic) |
| a low-profile uncrewed vessel struck while holding | no rate | NOAA USV, Lake Erie, 10 Aug 2024: about a foot of hull above water, monitored passively; the NTSB: monitoring should match the vessel's real autonomy (P) | person | no |

### 4.7 Demand

| disruption | rate | source | who | here |
| --- | --- | --- | --- | --- |
| lunch peak | about 200 orders a minute at noon in one Meituan city; 130 a minute average over 10:30 to 13:30 | arXiv 2502.16862 (P) | policy | part (demand pattern) |
| a delivery operator's busiest hour | 186 deliveries; busy hubs 450 a day | Zipline, UCAR slides (P) | | |
| emergencies among medical deliveries | 40% | Zipline Rwanda (Wharton, MSOM, P/S) | policy to prioritise; person when two emergencies compete for one vehicle | no |
| cancellation after dispatch | "rare" | Meituan paper; no rate found | policy | no |

### 4.8 Outside parties

| disruption | case | who | here |
| --- | --- | --- | --- |
| a utility line struck | Browns Plains, 29 Sep 2022: a "precautionary controlled landing" on an 11 kV line, about 2,000 customers without power for about 45 minutes (S); Huntington Woods, 20 Nov 2026: the utility de-energised a service drop to free the drone (S) | person | no |
| bystanders and a crowd | Balbriggan 2022: a man mowing his lawn cut, about 30 people gathered, the investigator learned of it from social media (AAIU, P) | person | no |
| a regulator or council limit after an incident | Darlington, 2026: the council cut Amazon from 21 to 10 flights an hour, with a CAA cap of 100 deliveries a day (S) | person; the run continues under the cap | no |
| police or fire ask to clear an area | no case found with a rate | person | no |

### 4.9 Other modes, for modes.md

| mode | rate | source |
| --- | --- | --- |
| airline | 0.9% of flights cancelled (Sep 2026), 2.1% (Jan to Sep 2026); 0.3% diverted; late-arriving aircraft the largest delay cause | BTS (P, high) |
| airline, Europe | knock-on delay 46% of delay minutes | EUROCONTROL CODA 2024 (P, high) |
| trucking | a roadside breakdown every 24,000 (truckload) to 46,000 (LTL) miles; a vehicle placed out of service at 22.3% of roadside inspections; detention at 39% of stops, 9.9% over 2 hours | TMC/FleetNet (S, medium); FMCSA SAFER (P, high); ATRI (P/S, medium) |
| container shipping | 46.6% of ships on schedule (Oct 2026), late ships 6.34 days late on average | Sea-Intelligence (P, high) |
| shipping casualties | 2,818 incidents in 2025, 1,505 of them machinery damage, 260 collisions; 43 total losses | Allianz Safety and Shipping Review 2026 (P, high) |
| ferries | 99% of trips run, 97% within 5 minutes | San Francisco Bay Ferry (S, medium) |
| robotaxi | any-injury crash 0.67 per million miles against a human benchmark of 3.77; remote assistance every 4 to 5 miles (Cruise, 2023) | Waymo safety hub (P, high); CNBC (S) |

## 5. Real rates at scale, against a person's budget

The control-room standards allow about 6 items an hour per person, 12 at most (evaluation.md
section 2). At real rates, with the stated assumptions (a drone in service flies one flight and
0.4 flight-hours each vehicle-hour; a robotaxi averages 10 mph):

| events per hour | 300 drones | 3,000 drones | source rate |
| --- | --- | --- | --- |
| motor loss, flight termination | 0.02 | 0.2 | 1.7e-4 per flight-hour (a best case) |
| publicised off-nominal events (Amazon-like) | 0.1 | 1.2 | 1 per 2,500 deliveries |
| link lost over 10 s | 26 | 255 | 8.5% of flights |
| GNSS degraded | 5 | 51 | 1.7% of flights |
| weather delay | 9 | 90 | 3% of flights |

The frequent events are hundreds an hour at 3,000 vehicles: they must be policy's, and are
(the lost-link failsafe, holds automation waits out). The rare events a person must judge stay
at one or two an hour even at 3,000: inside a person's budget, if nothing else reaches them.
That is the question in numbers: whether the filter between the two holds, and what the person
misses of the rare ones when it does not.

The same arithmetic checks against a real operation. A Cruise-like robotaxi asks for help every 4
to 5 miles and spends 2 to 4% of its time in assistance, about 108 s of a person's time per
vehicle-hour; at 70% utilisation one person covers about 23 vehicles. Cruise reported 15 to 20.
Vehicle-level assistance at that rate cannot scale past tens per person; only exception handling
can.

**Compression.** At 300 vehicles a two-hour session sees perhaps one rare event at real rates.
The scenario may compress the rare hazards by a factor k (say 10 to 30), never the frequent ones,
and the report header states k. A compressed run raises the prevalence of trouble and so
overstates vigilance (evaluation.md section 6); the main study needs the realistic regime, with
larger fleets and longer sessions, as well.

## 6. What to build, in order

1. The `[[hazard]]` table and its draw, with the vehicle effects the stand-ins lack: motor loss
   and flight termination, a common-mode fault by platform and software version, a payload
   release that fails. **Built (section 3.1)**, but for the payload release and a common-mode
   fault drawn per release (it is placed).
2. The truth and picture layers: a forecast for the checks beside the truth the vehicles fly in,
   battery truth against report, obstacles in the truth only. **Battery truth, obstacles and the
   weather's risk to the vehicles built** (section 3.2: scripted gusts and fog reach the vehicles
   as risk, not as forces on their physics); the forecast beside the truth is not.
3. `[[cause]]` with symptoms, starting with marine stratus and a tower outage, and a common-mode
   fault. **Part**: fault-fog, fault-tower-outage and fault-common-mode share a `cause` tag; the
   person sees them as one pattern only as far as incidents group them (by family and hub).
4. `[[request]]` from outside parties, with the console's way to answer one.
5. The first scenario that runs on background rates at real values, with set pieces and planted
   items at 5% or less (evaluation.md section 6). **Built**: harbour-city-day (routine hazards
   at published rates, a motor loss at 600 times its rate and a weak pack at 130 times an assumed
   one, about one of each in a careful hour, and said so).

## 7. Open questions

1. Several rates rest on two or three events, or on what the press reported. The hazards now carry
   `rate_low` and `rate_high` beside the rate (data only): should a sweep run all three?
2. Whether a gap may ever be undetectable, to measure how often the person's trust is misplaced;
   if so, it is reported apart from the plants.
3. How to model a crowd, a utility or a regulator: a scripted reply per request, or the officer's
   model speaking as them (which would make runs less repeatable).

## 8. What the officer may do with each (2026-12-06)

The watch officer (watch-officer.md) sees every held order and alert first and gives each a
verdict: it settles a notice (`handled`), turns an order down (`turned_down`), or passes it to the
person (`escalated`) with its advice; for a pattern (incidents.md) it recommends one play. It never
approves or sends an order and never adopts or lifts a play. The policy says what it may settle
(sim/policy.toml `[officer.handle] alerts`), what it may turn down (`[officer.handle.turn_down]`),
what never waits for it (`[officer.bypass]`), and which held codes a person may answer for a whole
pattern with one limits play (`[plays] codes`). The scripted stand-ins read the same split from
tables: eval/headless/plays.toml (which play fits a pattern), officer.py `FAKE_ALERT_RULES` (the
controls for a decision alert), careful.toml (the person). This section is the audit behind
decision rules 27 (`PATTERN_LIMITS_SINCE`, rules-versioning.md).

### 8.1 Where the person's load came from

Before rules 27: the careful person with the fake officer, seeds 21 to 26 of the light officer
batch (about 13 logged hours in each column), what reached the person an hour:

| reaching the person, an hour | harbour-city, 4 sites | harbour-city-day, 1 site | harbour-city-day, 4 sites |
| --- | --- | --- | --- |
| everything | 358.5 | 35.7 | 375.8 |
| held for `WX_VISIBILITY_MARGINAL` alone | 316.7 | 13.9 | 302.0 |
| held for visibility and another code (other traffic, spacing) | 21.3 | 1.3 | 37.2 |
| held for `SEP_TRAFFIC_UNKNOWN` alone | under 0.2 | 2.3 | 8.1 |
| `hold_energy` alerts | 5.5 | 2.6 | 5.6 |
| `nav_monitor` alerts | under 0.2 | 0.6 | 3.0 |
| `landed_away` and `pack_suspect`, one card each | 0.5 | 1.9 | 3.1 |
| held for `TIDE_DOCK_LEVEL` alone | 1.9 | 0.9 | 1.2 |
| the rest (decision alerts, safety orders, mixed holds) | 11 | 12 | 15 |

The gaps, by load:

1. **Marginal visibility** (about 317 an hour at 4 sites). Every cargo-only order held for it is
   in the `ask_go` cell (with no answer by its deadline it is checked again and goes). The
   pattern was seen, about 20 orders to a card, but nothing a person adopted could settle it:
   `[plays] codes` named only the gust and the wind, so no limits play could answer visibility;
   the scripts' ground stop lifted with the wind, five minutes after it began; and a limits play
   adopted at last sent new orders only, never those already waiting. At 4 sites 80 to 83% of
   the held orders reaching the person expired unread, and those in `ask_go` went anyway.
2. **Visibility beside other traffic or our own spacing** (21 to 37 an hour). Automation waits the
   traffic out, but a limits play answered only an order held for its codes alone.
3. **`SEP_TRAFFIC_UNKNOWN` after the wait** (2 to 8 an hour): an order automation waited minutes
   for, still held because another of ours near the route reports an old position or the traffic
   picture is missing. Not flying it is the conservative answer; the officer could not give it.
4. **`hold_energy`** (3 to 6 an hour): a notice of what automation already did (the aircraft
   first into its hub, a divert if it would not last its turn), kept for the person.
5. **`nav_monitor`** (up to 3 an hour): the monitor's hold or landing is itself an order, decided
   and shown as one; its alert told the person the same thing twice.
6. **Fault evidence that never grouped** (1 to 3 an hour): suspect packs of one batch and aircraft
   set down away from a hub reached the person one card each (fault-battery-gap: five).

### 8.2 Alerts, by kind

"Officer" settles a notice (it acts on nothing); "person" means the officer passes it on with its
advice; "straight" means it never waits for the officer (`[officer.bypass]`), though the officer
may still recommend a control on its card. Changed on 2026-12-06 in bold.

| kind | what it says | for | why |
| --- | --- | --- | --- |
| `lost_link` | a vehicle's link is lost; its failsafe brings it home after 30 s | officer | the failsafe is the response |
| `not_moving`, `left_task`, `task_failed`, `ack_timeout` | an order running is stalled, left for a failsafe, failed, or unconfirmed (sent again) | officer | automation retries; nothing to decide |
| `drop_not_clear` | the drop point was not clear; automation waits and looks again | officer | the policy's retry |
| `delivery_failed` | a parcel failed its tries | officer, the person's when the parcel is urgent | lateness of an urgent or medical parcel is harm; the officer looks the parcel up first |
| `parcel_no_vehicle`, `zone_not_approved` | no vehicle can carry it yet; a drop point not approved | officer | kept at the hub until something changes |
| `fleet_conflict`, `return_held` | one of ours waited minutes for another of ours, or a return for traffic | officer | the hub sequences them; nothing is sent to the person for it |
| `traffic_conflict`, `traffic_noncooperative_near` | other traffic automation keeps clear of | officer | automation holds clear and tries again |
| `nav_monitor` | the navigation monitor held or landed a vehicle | **officer** (was the person's) | its order is decided as any order is, and one away from a hub reaches the person as its own card |
| `hold_energy` | automation put an aircraft first into its hub, and diverts it if it would not last; from rules 28 also one that waited in the air short of energy (held short of an area, sequenced at a drop zone), brought home | **officer** (was the person's) | a notice of what automation did; the vehicle that lands away is its own card |
| `parcel_at_risk` (rules 28) | a parcel's earliest arrival by air is past its due time or cut-off less `[alerts] at_risk_margin_s` | officer when its card offers nothing and its lateness is no harm (a notice); the person's when its lateness is a harm (the alert is high: whoever waits is told, or it is ordered another way; 2026-12-07), or when a courier can save it and its stake is worth one | the dispatcher already sends it first; a courier (`courier`) is the one control that changes the outcome |
| `return_failed` | automation stopped bringing a vehicle home | **person** (was the officer's) | where it goes now is a new decision, and nothing else answers it |
| `may_be_running` | an order the vehicle never confirmed may be running | person | what the vehicle is doing is unknown |
| `spoof_suspected` | a healthy-looking fix that disagrees with dead reckoning; the vehicle is stopped | person | its position must be found by other means |
| `aground` | a boat in water shallower than its draft | person | not cheap to undo |
| `nav_wait` | an order has waited minutes for a trusted position | person | whether to bring it home or land it instead |
| `traffic_picture_degraded`, `traffic_broadcast_disagrees` | the traffic picture itself is in doubt | person | the officer's reading is no better than the data |
| `path_crosses_land` | a boat's path crosses land | person | a route to change |
| `restore_pending`, `node_lost` | a failsafe not confirmed back; a vehicle confirmed lost | person | the person's own confirmation |
| `restriction_ahead`, `landed_away`, `hub_weather`, `pack_suspect` | decisions with controls (send round, keep for the crew, divert, pull a pack batch) | person | each a decision of risk against service |
| `vehicle_down`, `hub_outage`, `silent_long`, `damaged`, `node_reported_again`; `land_now`, `abort` | a vehicle down, a hub out, a vehicle presumed lost; safety orders | straight | never delayed by a triage round |

### 8.3 Held orders, by code

An order held for codes of several kinds waits for the strictest of them. "Turn down" is the
officer's only verdict on a held order short of passing it on; a turned-down parcel is offered
again later, and a parcel already brought back once (a failed drop, a turn-down, a rejection)
fails at its next return, so the officer escalates such a parcel's order, and an urgent one's,
instead. (The first check turned down fault-failed-delivery's parcel after its failed drop and
failed it.)

| codes | for | why |
| --- | --- | --- |
| `WX_WIND_LIMIT_MARGINAL`, `WX_GUST_LIMIT_MARGINAL`, `DZ_GUST_AT_ZONE`, `WX_VISIBILITY_MARGINAL`, `WX_PRECIP_MARGINAL`, `WX_CURRENT_MARGINAL` | the person; for a pattern, one limits play (**visibility, rain and the current added to `[plays] codes`**); the officer may never turn one down (**gust removed from `turn_down`**) | risk against service, by the matrix cell (cargo-only `ask_go`, people near `ask_safe`, passengers `stop`) |
| `TIDE_SHALLOW`, `WX_FLOOD_RISK`, `NAV_DEGRADED_ACCURACY` | the person, each on its own | a boat over a shoal or a flood is not cheap to undo; a degraded fix is facts not to be trusted |
| `TIDE_DOCK_LEVEL` | officer may turn down (**added**) | a dock near awash at this tide: wait for the tide |
| `ENERGY_MARGIN_THIN`, `PAYLOAD_NEAR_MAX`, `GEOFENCE_RESTRICTED` | officer may turn down | another vehicle or a fresh pack; a restriction is not flown without knowing why it is there |
| `SEP_TRAFFIC_UNKNOWN` | officer may turn down (**added**); from rules 30 waited for by automation, never the person's, and out of `turn_down` (section 8.11) | held after automation's wait: not flown blind |
| `SEP_TRAFFIC_CONFLICT`, `SEP_TRAFFIC_NONCOOP`, `SEP_SHIP_CPA`, `SEP_SHIP_AHEAD`, `SEP_PICTURE_DEGRADED` | automation waits them out; beside a turn-down code the officer may turn the order down, beside a limits play's codes the play sends it after the wait (**both rules 27**); alone, the person's after the wait | not flying is never riskier for other traffic |
| `SEP_MARGINAL`, `SEP_HUB_ZONE`, `SEP_ROUTE_CONFLICT` | ride along with any other cause (rules 23) | our own spacing, sequenced by the hub |
| `NAV_*` (untrusted, recovering, no fix, a jump) | the person | facts that cannot be trusted |
| `LINK_*`, `DZ_*` (people near, occupied, not approved, unconfirmed, stale), `GEOFENCE_TEMP_SOON`, `GEOFENCE_LOITER_POPULATED`, `HUB_NO_PACKS`, `*_UNKNOWN` | the person | a missing fact or a judgement about people on the ground |

### 8.4 Patterns, by family

| family | play the officer recommends | from |
| --- | --- | --- |
| weather, or several causes with weather among them | a **limits** play for the pattern's play codes when its facts sit well inside the hard limits (each margin at least a fifth of its soft band) and it is not worsening; a **ground stop** at or near them or worsening, lifted when **the pattern's own codes clear** for five minutes, as the checks read the weather (**rules 27 `lift = "codes"`**: until now the scripts' stop lifted with the wind); **none** for a pattern held only for codes no play answers (a dock's tide, a parcel's mass) | plays.toml |
| vehicle down (two of one release or batch) | stand down what they share (2026-12-07: a closure only round one that struck something) | the card's controls |
| pack batch (two suspect packs of one batch; **rules 27**) | pull the pack batch | the card's controls |
| traffic, separation, drop zone, link | none: automation is on it | |
| navigation (a spoof joins it, **rules 27**) | none: the checks refuse what an untrusted fix cannot fly; each held order and each spoof escalated | |
| energy (an energy hold joins it, **rules 27**), airspace | none: turned down where the policy lets it | |
| landed away, aground (**rules 27**) | none: each the person's, by why it happened | |
| commitments (parcels at risk at one hub, **rules 28**) | none; the card's courier for each a courier can still bring in time, when the stakes are worth it | the card's controls |

A hub's weather past its limits (`hub_weather`) is one alert per hub and stays its own card. One
area-wide cause still reaches the person as one pattern per hub (8 to 9 at 4 sites): a play scoped
to several hubs is not built.

### 8.5 Every disruption, and who answers it

| disruption (where) | what reaches whom | the answer |
| --- | --- | --- |
| link dropout (fault-link-loss, harbour-city-day) | `lost_link` to the officer; `silent_long` straight; `may_be_running` the person's | the failsafe RTL; the person confirms a loss |
| tower outage (fault-tower-outage) | many `lost_link` at once: a link pattern | no play; failsafes (rules 28's card offers a ground stop, which stands until lifted: not taken while the checks hold a departure the link cannot carry) |
| GNSS degraded (fault-gnss-degraded, harbour-city-day) | `NAV_*` holds the person's; `nav_monitor` the officer's; the monitor's `land_now` straight | the monitor holds or lands; the person decides each order |
| GNSS spoof (fault-gnss-spoof) | `spoof_suspected` the person's | find it by other means, keep it stopped |
| motor loss (fault-motor-loss, harbour-city-day) | `vehicle_down` straight | the inspection its card offers (rules 28: of its airframe batch, inspected as they land after one down, brought home until inspected after a second); no closure (2026-12-07: a failure of the aircraft leaves no hazard in the air); unless its hub's gusts were past the soft limit, when the weather is the cause: a ground stop that recalls, lifted by the gust |
| common mode (fault-common-mode) | two `vehicle_down`: a vehicle down pattern | stand down the release |
| weak pack (fault-battery-gap, harbour-city-day) | `pack_suspect` the person's (two of a batch a pattern); `landed_away` cause battery the person's; `hold_energy` the officer's | pull the pack batch; keep the aircraft for the crew |
| failed attempt (fault-failed-delivery, harbour-city-day) | `drop_not_clear`, `delivery_failed` the officer's | retried; an urgent parcel's failure escalated ("Order again") |
| hub outage (fault-hub-outage) | `hub_outage` straight | fly on its charged packs if back soon, divert if its estimate is longer than its packs last |
| obstacle (fault-obstacle), fog or gust low strike (every scenario) | `vehicle_down` cause impact straight | close round it |
| restriction (fault-restriction) | `restriction_ahead` the person's; `GEOFENCE_RESTRICTED` holds turned down | send it round, or home |
| fog (fault-fog) and the day's marginal visibility (harbour-city-day) | `WX_VISIBILITY_MARGINAL` holds the person's, as a pattern; `hub_weather` past the hard limit the person's | limits well inside the limits, a ground stop lifted when the visibility clears at or past them; past the hard limit a recalling ground stop at once and the hub's parcels to couriers only once it has stood as long as a courier takes (2026-12-07) |
| wind upset (every scenario) | `vehicle_down` straight | as a motor loss in gusts |
| traffic, ships, tide (harbour-city-day) | waited out by automation; `SEP_TRAFFIC_UNKNOWN` and `TIDE_DOCK_LEVEL` turned down; the rest the person's | as 8.3 |

### 8.6 What the officer is not allowed, and why

- It never approves or sends a held order, and never adopts or lifts a play. A limits play that
  settles 300 orders an hour is still one decision, the person's, logged as theirs.
- It never turns down a hold for marginal weather. Whether to fly a cargo-only order in fog well
  inside the limits is risk against service: the matrix says a person may stop it and silence
  sends it, and an agent picking which of those go would be approving by omission.
- It never turns down a safety order (`land_now`, `abort`), an urgent or medical parcel's order,
  or the order of a parcel on its last try.
- It never settles a notice whose facts it cannot trust (a spoof, a degraded traffic picture, an
  unconfirmed order), a vehicle that stopped coming home (`return_failed`), or a boat aground.
- It never stands between the person and a vehicle down, a hub out, a vehicle presumed lost or a
  safety order: those reach the person at once and the officer only advises.

### 8.7 Decided here, and left open

- **A `default` verdict was not adopted.** The audit of 2026-12-06 proposed one that lets an order
  in an `ask_go` or `ask_safe` cell run to its policy default off the person's screen. For
  `ask_go` that is an agent choosing, order by order, which held orders go without a person
  having seen them: the cell says a person may stop it, so removing the chance is the officer's
  decision to send. For `ask_safe` the default is not sending, which the turn-down already gives
  sooner (the parcel offered again at once, not at its deadline). The limits play answers the same
  flood with a person's decision on record, sends at once instead of at each deadline, and keeps
  the long or low-charge trips for the person. If cargo-only orders in marginal visibility should
  go without anyone, the honest switch is the matrix (`[risk.class.cargo_only] marginal = "go"`),
  a policy change visible in the log.
- **Visibility under Part 107.51** (3 statute miles, 4,828 m) is the drones' hard limit and is
  unchanged; whether the soft limit (8,047 m) belongs where it is is the maintainer's pending
  decision. Until then a person may answer a pattern of marginal-visibility holds as a group:
  `[plays] visibility_as_group = true` (rules 27, schema 11). Set false, a limits play that
  names `WX_VISIBILITY_MARGINAL` is refused and each such hold is decided on its own.
- **Visibility is read as the worst fresh sample anywhere** (delivery_rules.rs `weather`), not
  along the order's route as the ground and the water are (rules 6): one fog bank holds every
  hub's departures at once, at every site, so the 4-site flood is one cause seen at eight hubs.
  Reading it where the order flies is a rules change left for the maintainer. (Done in rules 28,
  `VIS_ALONG_ROUTE_SINCE`, section 8.9; one cause seen at several hubs still makes one pattern
  per hub.) A play lifted by
  its codes reads the weather as the rule does (the worst fresh sample), so it is not lifted while
  departures are still held for the same fog elsewhere: lifted by the hub's own point, the first
  4-site check ended every visibility ground stop in five minutes.
- **The important-call measure moves by construction.** eval/measure/flood.py counts as reserved
  what the run's own policy keeps for the person, so the kinds and codes moved here move the
  recall denominator: `nav_monitor` and `hold_energy` leave it, `return_failed` joins it;
  `TIDE_DOCK_LEVEL` and `SEP_TRAFFIC_UNKNOWN` held alone leave it (now turnable), so does a held
  order whose other codes are only other traffic beside a turn-down code (rules 27);
  `WX_GUST_LIMIT_MARGINAL` held alone (or with turn-down codes) joins it. Freeze the definition
  apart from the run's policy before comparing recall across this change.

### 8.8 What it did (checked 2026-12-06)

The careful person, alone and with the fake officer (scripts, never evidence about people), seeds
21 to 26 at the light batch's lengths; before is the officer-measure-light batch (rules 26 and the
old scripts), after is rules 27 with eval/headless/plays.toml. Means over the six seeds; harms
summed:

| | harbour-city 4 sites, with officer | 4 sites, person alone | harbour-city-day 1 site, with officer | 1 site, person alone |
| --- | --- | --- | --- | --- |
| held orders reaching the person, an hour | 783 to 213 | 777 to 216 | 62.7 to 30.7 | 79.7 to 52.3 |
| cards reaching Needs you, an hour | 100 to 71 | 112 to 100 | 49 to 34 | 55 to 101 |
| the person's decisions, an hour (plays too) | 17.7 to 39.3 | 16.3 to 68.0 | 11.3 to 13.3 | 10.3 to 16.7 |
| held items unanswered at their deadline | 93% to 25% | 90% to 24% | 72% to 31% | 63% to 40% |
| plays a run | 8.8 ground stops; 9.5 limits and 7.3 ground stops | 8.5; 12 and 3.7 | 1.5; 1.3 and 0.5 | 1.2; 1.2 and 0.8 |
| capture ratio | 0.405 to 0.465 | 0.409 to 0.501 | 0.647 to 0.606 | 0.599 to 0.597 |
| value earned, $ | 1,624 to 2,015 | 1,640 to 2,168 | 848 to 794 | 746 to 723 |
| net value an hour, $ | -267 to 306 | -244 to 503 | 501 to 418 | 375 to 365 |
| tier 1 (contact proxy; none without it) | 2 to 4 | 116 to 114 | 1 to 0 | 0 to 0 |
| tier 2 | 5 to 17 | 6 to 12 | 29 to 31 | 19 to 21 |
| vehicles written off | 0 to 0 | 0 to 0 | 0 to 1 | 0 to 0 |
| down under a parachute, repaired | 0 to 0 | 0 to 0 | 12 to 11 | 7 to 9 |
| landed away by a failsafe | 7 to 15 | 6 to 16 | 20 to 20 | 20 to 25 |

How to read it:

- **The person is no longer buried by held orders at 4 sites**: a quarter expire unanswered
  instead of nine in ten, and most that reach the person are answered by a play they adopted
  (seed 21 with the officer: of 173 orders held for a person, 130 answered by plays, 11 turned
  down by the officer, 15 decided one by one, 14 left to their deadline). They still get about 71
  cards an hour, one a minute, and adopt about seven plays an hour: one per hub per pattern,
  because a play covers one hub and one fog is read at every hub (8.7). A play over an area or a
  set of hubs would cut that most.
- **Value**: up a quarter at 4 sites (ground stops now last until the fog the checks read
  clears, 19 minutes each on seed 21 against 5 before, and limits plays send the short trips at
  once). Down 6% at one site: there the old ground stops lasted minutes and 72% of held orders
  expired unread and flew anyway, long trips included; a limits play sends trips within 4 km on
  packs over 40% at once and the dispatcher proposes nothing outside its limits for its hour
  (seed 21: value lost to parcels still open at the end, $67 to $178). The person now owns that
  envelope; its figures are the table's first draft.
- **Harm follows exposure, through gaps this change does not touch.** Airborne hours rose 14 to
  21% at 4 sites. Every added tier 2 harm there is a pack drained on the ground after a battery
  failsafe set a healthy aircraft down away from a hub (the measure counts the idle drain as tier
  2, which the audit of 2026-12-06 calls an artefact). The landings come from aircraft the hub's
  sequencing keeps hovering with no alert and no energy check (seed 21: DRONE 160 hovered 12
  minutes at 10 m waiting for its turn, 63% to 20%, then its failsafe landed it). The one
  vehicle written off at one site is a normal landing during a link dropout that the bridge read
  as "motors stopped in the air". Nothing was written off at 4 sites; tier 1 without the contact
  proxy is 0 throughout.
- **Recall is not comparable across this change**: an order the person's play answered is
  scored a missed call, and the denominator moved with the policy (8.7).
- **The twelve fault scenarios** are unchanged for the careful person with the officer.
  careful-follows fails fault-failed-delivery's parcel: on its last try the officer, which has
  not read it, says it is the person's to weigh, and a follower with no stance leaves it to its
  deadline (the careful table sends it, inside the soft band).

### 8.9 Rules 28: what went silent, and the loops that did not close (2026-12-06)

The officer-chain audit of 2026-12-06 (B1 to B9, A2) found happenings that raised nothing,
alerts whose only control was "Seen", and loops that never closed. Decision rules 28 answers them;
each part has its own named constant (rules-versioning.md) and is the bridge's unless it says so.

**What went silent** (`SILENT_SIGNALS_SINCE`; the policy's `[alerts]`, schema 12):

- *A commitment about to be missed.* Every five seconds the bridge reckons each open parcel's
  earliest arrival by air: from its hub (a minute to launch, `LAUNCH_S`) or from its vehicle, at the
  fastest cruise of the platforms based there, and half a minute over the drop. One still waiting
  for a vehicle after a dispatch round (`WAITED_S`, 60 s) whose earliest arrival leaves less than
  `[alerts] at_risk_margin_s` (600 s, a judgement: room to call a courier or take a play) before
  its due time or cut-off, or one a vehicle has (loading, or on its way) that will arrive after
  it, is raised once (`parcel_at_risk`, id `at_risk:<parcel>`), grouped by its
  hub into a pattern (`commitments`). Its severity says what can help: high when its lateness is a
  harm, medium when a ground courier (a minute to come, 4.5 m/s) could still bring it in time
  (its card offers `courier`, the pattern's card one courier for each it can save), and for
  information when nothing can (a notice the officer settles). It clears once the parcel is
  delivered, failed, handed over or on its way in time. A drone faster than a courier gains on
  it, so a courier saves a parcel only on a drop within about 4.5 km.
- *A parcel failed through its returns* (two rejections, turn-downs, lost-link returns or drops not
  clear) raises `delivery_failed`, as a failure on the way does; the last drop not clear says so
  as `delivery_failed`, never as the settleable `drop_not_clear`.
- *A vehicle its battery failsafe brought home* to a hub is home: its return job ends once it is on
  the ground there (under rules 27 the dispatcher no longer proposed the return, the job outlived
  it, the vehicle stayed busy and was never given a pack), what it carried is offered again (not a
  try), and it wants a fresh pack. A hub with no charged pack in stock charges a waiting vehicle's
  own pack where it stands (`[rules.delivery.hub] charge_s` for a flat pack, less for one partly
  charged) instead of leaving it powered on until one comes back.
- *A vehicle waiting in the air* (held short of an area for the person, sequenced at a drop zone,
  waiting out traffic) is checked every five seconds against its energy by the engine's model, as
  an arrival hold is: one whose spare above its reserve and its way home would last less than
  `[rules.delivery.hub] energy_lead_s` of hover is brought home with what it carries (not a try)
  and the person told (`hold_energy`), before its battery failsafe would set it down where it is.
- *The hub's queue lets a recall in first*: a return a person's recalling ground stop or
  stand-down brought home takes its place in the queue the separation rule reads as if it had
  queued from the run's start, ahead of the hub's routine traffic.

**A coming down read from its evidence** (`DOWN_EVIDENCE_SINCE`; the audit's B3 and B5):

- *Across a link gap.* An aircraft found disarmed when its link comes back is read from its
  altitude after the gap, not before it: an altitude more than `DISARM_FRESH_S` (3 s, three
  report intervals) old when the disarm is seen waits for the next position. Still 5 m or more up
  and disarmed, it came down; on the ground, it landed in the gap (a `landed` vehicle event).
  Under rules 27 a normal landing in a dropout read as "its motors stopped in the air".
- *A heartbeat's emergency.* `MAV_STATE_EMERGENCY` is the crashed state every heartbeat repeats
  (the stand-ins' crashed or downed vehicle, ArduPlane's crash state), so it is damage evidence of
  its own: a crash whose one text frame was lost in the gap is still a vehicle down
  (`its heartbeat reports an emergency`, raised after `EMERGENCY_WORDS_S`, 2 s, so the
  autopilot's own words, which say more, replace it when they come), and a vehicle in emergency
  is never landed away.
- *Its cause, and the remedy that fits.* The `down` record and the card's `cause` are fixed when
  it is raised, from the evidence before the words: `pack` when its battery failsafe acted or its
  pack read low for its gauge (the card offers the pack batch's stand-down, and a down pattern is
  of its pack batch), `weather` when the gust where it came down, as the bridge's own weather reads
  it, was over its platform's soft limit (a ground stop of its hub that recalls, lifted by the
  gust's code; no release or airframe stand-down), else its words (`motor`, `impact`,
  `disarmed_aloft`, `unknown`: a fault, with the release's and the airframe batch's stand-downs).
  A `landed_away`'s cause (`battery`, `failsafe`) is fixed when it is raised, so its field and
  its words agree after a swap. The `down` record's `over_people` is true or false (false: not
  within 60 m of a hub or drop point; a road or a crowd the bridge does not know is not in it).

**A control that changes the outcome, and loops that close** (`ALERT_CONTROLS_SINCE`; the audit's
A2 and B4). Each control is `POST /api/alerts/{id}/{control}`, logged as `operator.action`
`alert.<control>` naming the alert, and every alert that offers one also offers "Seen" (`ack`):

| alert | control | what it does |
|---|---|---|
| `delivery_failed` | `order_again` | the parcel is made up again at its hub, ready at once with fresh tries (a parcel lost with its vehicle too); delivered later, it counts as delivered late |
| `return_failed` | `land`, `home` | the person's own land-now order where it is (decided as any order: a landing away from a hub is theirs to authorise), or its return proposed afresh |
| `spoof_suspected` | `hold`, then `release` | kept stopped: the dispatcher sends it nothing and its job waits, whatever its fix says meanwhile (a card `spoof_held:<uid>` stays until released); released, automation has it again once its position is trusted |
| `play_expired` (new) | `adopt_again` | a play whose time ran out (not lifted) is raised again, to the person; the same play from now |
| a pattern of lost links at one hub (`link`, a tower's outage) | `ground_stop` | departures stop until the person lifts it; those out come home on their own failsafes |

The loops: a `restriction_ahead` card closes once its vehicle no longer waits on the area (a
recall or a stand-down took it home, or its job is over), so its `home` no longer answers 409; a
person's own closure holds each vehicle flying into it and then sends it round, without a card of
its own, when its drop point is outside the closure (the closure's purpose is routes planned round
it), and raises a card only for one whose drop point is inside; an alert id with `#` (a revised
outage) is escaped in its controls' paths (from `SILENT_SIGNALS_SINCE`). A stand-down lasts up to
`[plays] stand_down_max_s` (86400 s: a fault's stand-down lasts until its vehicles are inspected,
which in any run means until a person lifts it), and a stand-down adopted without a time takes it.

**The officer delays nothing it cannot settle** (`OFFICER_ADVISES_SINCE`; the audit's B6, B8).
An item the officer could only pass on (an alert outside `[officer.handle] alerts`, an order it
may not turn down) goes to the person at once, routed with `advise`; the officer's escalation on
it is advice the card shows when it comes (replay accepts an escalation, and only that, on such an
item). So only what it can settle (notices, the turn-downs) waits for it, and the deadlines are
set for those from the measured turn (median 36 to 43 s, 90th percentile 95 to 127 s; judgements):
an order 150 s (a 20 s batch and a slow turn, still `before_expiry_s` ahead of a delivery's 300 s
expiry), an alert 300 s (a 60 s batch and a slow turn, twice). Under rules 27 an order's 60 s was
shorter than a batch and a slow turn, so most reached the person untriaged after the full wait.
Presence is read from answers as well as polls: an officer that holds an item and makes no call
but its change feed's poll for `[officer] answer_within_s` (240 s) is off watch, its items the
person's, until it acts again; polls alone kept a stuck officer on watch. The drivers' batching
is the policy's `[officer.wake]` (gather orders 20 s and alerts 60 s; start a turn 130 s, a slow
turn, before the earliest deadline), which the drivers read from `get_policy`.

**Triage that can change its mind** (`TRIAGE_ROUNDS_SINCE`; the audit's B7). Under rules 27 an
order's alert kept its id (`op:<id>`) from `not_moving` to `task_failed`, and a parcel's
(`delivery:<parcel>`) from `drop_not_clear` to `delivery_failed`, so the officer's "handled" and
the person's "Seen" on the notice carried to the failure, which nobody was shown. From rules 28
those alerts carry their kind in their id (`<kind>@op:<id>`, `<kind>@delivery:<parcel>`): a change
of kind is a new alert, triaged and shown afresh. An item whose severity changes under the same id
closes its round (`triage.closed`, why `changed: ...`) and is routed again, and every change of
kind or severity on a subject is recorded (an `alert` record, phase `changed`, with `from_kind`
and `from_severity`).

**The ways round a drone take a city's time** (`COURIER_TIMES_SINCE`; the audit's B9). A
courier is called and comes to the hub (`[couriers] pickup_s`, 20 min), then rides the streets
(`detour` 1.3 times the straight line at `speed_mps` 4.2): a 2.2 km drop takes some 31 min, where
rules 27's minute and straight line at 4.5 m/s made it 9. A van between hubs: `van_speed_mps` 6
along the roads and `van_handling_s` 10 min at the ends. Judgements each (sim/policy.toml says
why). With these a courier saves a parcel only when no drone is free in time, so a parcel's
earliest arrival reads its hub's queue: one still waiting goes after those of its hub due before
it, the hub's fleet taking them a round trip at a time (out, back, a launch, a drop and a 180 s
turn, `ROUND_TURN_S`). Each `parcel` event of state `courier` carries its time (`eta_s`), its
distance and its trip (`trips` 1); each of state `diverted` by van carries its trip (`trip`
`van-<n>`, one each sweep that moves parcels) and how many rode it (`trip_parcels`).

**A condition that comes and goes is one alert** (`REPEAT_DAMPING_SINCE`; part of the audit's
B7). A degraded traffic picture (`traffic_picture_degraded`) and a fleet wait (`fleet_conflict`,
`return_held`) stay shown until their condition has been quiet for `[alerts] repeat_quiet_s`
(600 s, a judgement); under rules 27 they went 20 or 30 s after it and came back as new alerts,
each triaged and counted again.

**Visibility where the order goes** (`VIS_ALONG_ROUTE_SINCE`; part of the audit's item 7). The
weather rule took the lowest visibility of every fresh sample, so fog over one site held every
order at every site (810 of 831 held orders at 4 sites in the runner's harbour-city-day). From
rules 28 it reads visibility within `VIS_ALONG_M` (1 km, the weather grid's spacing, a judgement)
of the order's own points (the vehicle, its hub, its drop: the points the rules 6 ground and water
checks read), and where no sample is that near, the sample nearest them; its fact names the place
read with "(along the route)". The bridge's lift of a weather stop at a hub reads visibility near
that hub the same way. Wind, gusts and rain are read as before.

**An aircraft's own word on whether it is down** (`LANDED_STATE_SINCE`). `landed_away` took a
copter under the 5 m airborne mark for one on the ground, and fired at 4 to 6 m with the drone
still descending. The bridge now asks aircraft for EXTENDED_SYS_STATE (0.5 Hz on a full link);
from rules 28, where an aircraft said its `landed_state` within 15 s, it is down for `landed_away`
only when that says ON_GROUND, and never while it says IN_AIR, TAKEOFF or LANDING; with no fresh
word the 5 m mark decides as before. One whose heartbeat says EMERGENCY is never landed away
(`DOWN_EVIDENCE_SINCE`).

**A stand-down scoped to the evidence, ended by inspection** (`STAND_DOWN_SCOPE_SINCE`, the
policy's `[plays.stand_down]`). On harbour-city-day at 4 sites the careful person stood down a
whole release and airframe batch, recalled and until lifted, after each drawn motor loss; the
site copies share those tags and the drawn losses have no common cause, so the stand-down only
cost (on time 0.737 against the careless person's 0.900). From rules 28:

| | single fault down (no second of its release or batch within `widen_within_s`, 7200 s) | second fault down of the same release or batch |
|---|---|---|
| offer | `stand_down_release` / `stand_down_batch`: "Inspect ... as they land" | the same ids: "Stand down ... until inspected" |
| those out | finish their trip (`recall: false`) | come home with what they carry (`recall: true`) |
| lasts | `first_max_s` (3600 s), then lapses (no `play_expired`) | until a person lifts it (`stand_down_max_s`) |
| each vehicle | on the ground at a hub and disarmed, inspected by the hub's crew for `inspect_s` (900 s), power-cycled (MAV_CMD_PREFLIGHT_REBOOT_SHUTDOWN, param1 1) and released (`play.released`) | the same |
| the play | ends when every vehicle of it is inspected or down | the same |

What a down is evidence about decides which is offered: a motor or propulsion loss (`motor`) the
airframe batch (its hardware); motors stopped in the air (`disarmed_aloft`, an autopilot that
decided it had landed) the software release; a crash into something (`impact`) neither (the closure
and the ground stop answer it); an unknown cause both. A second down widens only what it is
evidence about too.

Why an operator would accept it: it is what a maintenance organisation does after a single
unexplained failure (inspect the type as it comes in, ground it only on a repeat); a motor fails
now and then on any fleet (about 1.7e-4 per flight-hour, section 7), so one loss is not evidence of
a common cause, and the person sees each step and can widen it at once. The pack and weather
causes keep their own remedies (the pack batch's stand-down, a ground stop). The crew's
power-cycle is not an order of the fleet's (nothing moves; the autopilot refuses it armed or in
the air), so it is the bridge's own message, as its telemetry requests are; the release it leads
to is the engine's and is replayed. The figures are judgements.

**A hub's stands are off the road** (`STANDS_OFF_ROAD_SINCE`). An aircraft of ours parked on a
hub's stand (on the ground, still, inside the hub's radius) is not traffic for a ground vehicle's
order. The runner's car 25, returning to the kerb site beside a drone hub, was held from 449 s to
the end of the hour for drones parked on that hub's stands ("closest approach 1.49 of the 10 m
minimum"): the kerb is its own site, so the rules 5 exemption for an order that leaves or reaches
the parked vehicle's own hub did not reach it. One in the air there still counts.

**A parcel no plan can place yields its zone's turn** (`ZONE_TURN_YIELD_SINCE`). One arrival at
a drop zone at a time offers each plan only the first parcel for a zone; one first in the
assigner's order that no vehicle could take (its range, its battery) was offered first plan after
plan and held the zone's turn all hour. A parcel the last plan left unassigned is still offered,
but the next parcel for its zone is offered beside it.

**The look before departure has its own time** (`DEPART_LOOK_TIMER_SINCE`). A loaded vehicle
whose drop zone does not look clear waits at the hub up to `[automation] depart_wait_s` (120 s)
and then keeps the parcel there. The wait was timed from the job's wait of any kind, so a delivery
that had waited for the hub's sequencing found the look's time spent at its first look. It is now
timed from the first look that is not clear, and ends when one is.

**A parcel moves between a site's bases once, when it must** (`PARCEL_MOVES_SINCE`). The
dispatcher moved a parcel to another base of its site whenever no vehicle at its base was free with
room that second, and moved it again from there (the runner saw parcels moved up to 17 times). Now
a parcel whose own base has a vehicle that carries it waits up to 300 s from when it was ready
(`MOVE_AFTER_S`, a judgement), moves at most once, and only to a base whose vehicle's platform
reaches its drop and back on 80% of its endurance at cruise.

**The first in a hub's queue is not held by those behind it** (`QUEUE_BEHIND_SINCE`). Rules 14
made a later arrival wait for one queued before it, but the earlier one was still held by the later
one's own position (an aircraft holding near the hub, a fixed wing orbiting there), so two aircraft
holding for one hub waited on each other to the end of the hour (the runner's two planes). An order
whose vehicle holds a place in a hub's queue now passes over the aircraft of ours holding for the
same hub behind it; they hold until it is down, as the hub sequences them.

**A refusal for facts too old to judge is not a try** (`STALE_FACTS_WAIT_SINCE`). A refusal was
final, so a delivery proposed as a link gap began (the vehicle's navigation status older than the
10 s the readiness rule allows) failed its parcel at once and sent the vehicle home: on
harbour-city-day seed 21 at one site twelve parcels (97.5 $ of the 143 $ lost) ended that way. The
dispatcher now waits `hold_retry_s` and proposes it again, as after a refusal for the vehicle's
navigation.

**A closure round a downed vehicle keeps the hubs' departures clear** (`CLOSURE_CLEARS_HUBS_SINCE`).
Rules 26 sized the offered closure to keep every hub's landing zone out, but the geofence rule keeps
a route its buffer (30 m for an aircraft, plus the fix's accuracy) from a no-go, so a closure
reaching within that of a hub refused the hub's departures and returns whose first or last leg
passed it, each a final refusal: on harbour-city-day seed 21 the careful person's closures round a
downed drone by hub-marina failed 16 parcels. The offer now leaves the aircraft buffer and 20 m
(`CLOSURE_HUB_MARGIN_M`, a judgement) clear of every hub's landing zone, and is not offered if that
leaves less than 50 m.

**A leg that grazes a no-go is planned round it** (`NOGO_BUFFER_PLAN_SINCE`). The planner
(rules 22) routed a leg only when it entered a no-go area, while the geofence rule refuses one that
comes within its buffer (30 m for an aircraft, plus the fix's accuracy): a delivery whose straight
leg grazed a person's closure was refused, a final refusal, and its parcel failed (harbour-city-day
seed 21, the careful person: 9 parcels, "leg 1 comes within 33 m of no-go closure-3 (251 m along
it)"). Such a leg is now planned too, its end excepted (a drop within the buffer no route helps).

**Our own drone in a link gap is not traffic** (`OWN_IN_GAPS_SINCE`; the audit's B1, the "ghost"
non-cooperative tracks). The cause was the bridge's: the tracker drops sensors' detections of our
own vehicles against where the bridge knows them, if that is under five seconds old, and in a
link gap the bridge's last position grew older, so the drone itself, seen by another's
detect-and-avoid, became a track that broadcasts nothing. In harbour-city-day seed 21 (rules 27's
tracking) every non-cooperative track raised within 20 m of one of ours (5 of 24, at 7 to 20 m)
came during that drone's lost link, raised some 15 to 20 s after the link went. From rules 28 a
vehicle not heard for 4 s to 2 min is given to the tracker where it was last heard and where its
last velocity would have taken it, both stamped now. A real aircraft within the tracker's own
gate of a silent drone's last position is dropped with it for those two minutes: a judgement.

**What the record keeps** (the audit's logging asks; the record only, deciding nothing). The fleet
identity beside the audit log (`<log>.fleet.json`) carries `release`, `airframe_batch` and
`pack_batch` for every vehicle in the fleet file (null where the file names none: a scenario
whose fleet names no batches, as harbour-city-day's generated fleet, has nulls until its fleet
names them). Every `down` record says `over_people` true or false. A control taken from a card
names it: an alert control is `operator.action` `alert.<control>` with the alert; a play or a
vehicle's action taken from an alert's card carries `alert` and `control` in its request, so its
record names the alert (`alert.<control>` beside the play's own record; `vehicle.<act>` with the
alert in its detail), and a pattern's control names the pattern (`incident.<control>`). An
`alert` record of phase `cleared` says why (`why`): what withdrew it, when that said so (the
person's control, automation's clearing of a parcel no longer at risk, a recall), else what its
kind implies.

### 8.10 Rules 29: a tow, and what a closure and a turn-down leave behind (2026-12-06)

Decision rules 29 closes loops rules 28 left open; each part has its own named constant
(rules-versioning.md) and is the bridge's unless it says so.

**A boat aground can be brought in** (`AGROUND_TOW_SINCE`; the officer-chain audit's A2). Under
rules 28 the `aground` card offered no control: a boat stayed aground until the tide floated it,
and fault-gnss-spoof's brief said the console could not send a crew or a tow. The `aground` card,
and a boat's `spoof_suspected` card (a boat whose position cannot be trusted is safest brought in
by a crew that can see it), now offer `tow` ("Call a tow to bring <callsign> to its dock (about
30 min)", `POST /api/alerts/{id}/tow`, no body), logged as `operator.action` `alert.tow`. A tow
boat reaches it `TOW_S` (1,800 s) later and brings it, with what it carries, afloat to its dock:
the stand-in is set down there disarmed, afloat and with its position trusted (a truth record of
type `tow`, phase `towed`). The time is a judgement (BoatUS and Sea Tow publish no response time;
anywhere from 15 to 60 minutes in a harbour is plausible); the price is sim/costs.toml's
`[aground]` tow. The bridge says it with a `vehicle` delivery event (`action` `tow`, phase
`called` and `done`), and tells the stand-in with its own message (MAV_CMD_USER_1, param1 1),
as the inspection's power-cycle is: no autopilot has such a command. Once a tow is on its way
the card offers "Seen" only, and a second call is refused. A run that ends before the tow arrives
(fault-gnss-spoof grounds its boat at 1,140 s of 1,800 s) leaves the boat where it is.

**A closure holds back what goes to a drop point it holds** (`CLOSURE_HOLDS_DROPS_SINCE`). On
harbour-city-day seed 21 at one site the careful person closed 300 m round a drone down near
hub-marina (adopted at 1,285 s, lifted at 4,885 s), and six parcels failed with `GEOFENCE_NO_GO`,
each a final refusal at its first try: p-0024, p-0036 and p-0037 (a medical parcel) at 1,292 to
1,297 s, p-0044 at 1,702 s, p-0077 at 2,652 s and p-0092 at 3,302 s. The cause in each was its
drop point, not the leg between: dz-city-03 and dz-city-17 (the first three) lie inside the closure
(54 m and 97 m), so the leg back from the drop started inside a no-go and the planner found no way
out; dz-city-18 (the last three) lies 18 m outside its edge, within the 30 m buffer the geofence
rule keeps (plus the fix's accuracy), which no route can help and rules 28 excepted from planning.
The first three were taken before the closure; the last three after it, because intake declined
only an order for a drop inside a closure. The dispatcher offered, loaded and proposed all six. Now a person's closure holds back, from every hub, every parcel
whose drop point is inside it or within an aircraft's geofence buffer and 10 m
(`CLOSURE_DROP_MARGIN_M`, the fix's accuracy) of its edge, as a ground stop holds back its hub's:
the dispatcher offers and proposes it nothing until the closure is lifted; one already loaded on its
stand comes off and waits at its hub, the vehicle free; one in the air comes home with it as a
recall; neither is a try. Intake declines new orders for such a drop point, as for one inside.

**The watch officer's turn-down ends as a person's rejection does** (`TURN_DOWN_AS_REJECTION_SINCE`).
The docs and the policy said an officer's turn-down counts as a person's rejection, but under
rules 28 a turned-down delivery kept its parcel aboard and its vehicle on the job for
`retry_after_s` (10 min), and a turned-down pickup kept the vehicle out of the plan as long. On
harbour-city-marine-layer seed 21 (careful, with the fake officer) PLANE 1, the only vehicle that
carries the 2.4 kg medical parcel p-0037, was turned down with another parcel aboard at 1,204 s
and sat loaded until 1,876 s; p-0037 was never delivered. With the person alone the rejection
freed the plane and p-0037 was delivered at 1,361 s. Now the parcel stays at its hub (a vehicle on
the ground there leaves it) or its vehicle in the air brings it back, the vehicle is free at once,
and the parcel is offered again after `retry_after_s`, a try; it is not counted as a person's
rejection, and its record says the officer turned it down.

**A stood-down vehicle leaves its parcel at its hub** (`STAND_DOWN_UNLOADS_SINCE`). A stand-down
withdrew the dispatcher's held orders for its vehicles, and the dispatcher proposed each delivery
again every 30 s with the parcel still aboard, each held for the person by the policy's stand-down
rule ("no agent's pickup or delivery for it without a person"): on harbour-city-day seed 21 at four
sites (careful) 145 of the 186 held orders that reached the person all hour were such deliveries
("p-0106 is aboard 171: take it to dz-city-04-pier-4"), which the careful person left to expire
while the parcels waited. Now a vehicle a stand-down names is proposed no delivery: on the ground
at a hub its parcel comes off there and is offered to another vehicle at once; in the air with its
delivery not under way it comes home with it, as a recall; neither is a try. One whose delivery is
under way finishes it unless the play recalls, as the bounded stand-down says ("those out finish
their trip"); the plan already offered a stood-down vehicle no pickup.

**A pack charged where it stands is charged** (`CHARGE_REACHES_VEHICLE_SINCE`). Rules 28 had a hub
with no charged pack in stock charge a waiting vehicle's own pack where it stands, but only the
bridge knew: it waited the charge's time and told the vehicle nothing, so the stand-in drew its
idle load all the while. On harbour-city seed 21 (careful, with the fake officer) DRONE 18 at
Marina Green, its pack at 6% at 3,990 s and "ready in about 38 min", ran flat on the ground at
5,750 s, before the charge was done. Now the bridge tells the vehicle its charger is on, with its
own message (MAV_CMD_USER_2, param1 the seconds a flat pack takes, `[rules.delivery.hub]
charge_s`: no autopilot has such a command), again each step while the pack charges (a drone home
on its battery failsafe is called home as it descends, before it is down to take the word), and the
stand-in, on the ground, charges at that rate while disarmed instead of drawing its idle load,
until full or in the air. The swap onto its own pack that follows is unchanged.

**An order waits for the weather, not for the person's silence** (`WEATHER_ORDERS_WAIT_SINCE`).
Rules 26 let an order for a hub whose weather is past a hard limit wait while the hub's
`hub_weather` card stood unanswered, so that the person's decision (couriers or not) was not made
for them; any answer, an acknowledgement or a ground stop, had intake decline the hub's orders at
once. Silence therefore served more customers than a decision: on fault-fog seed 21 nobody
answering declined none of 17 orders, the careful person's ground stop 13, and the silent arm came
out ahead of the careful one. Now an order for a hub whose weather is past a hard limit, or under a
ground stop that lifts itself when the weather clears (one with a lift; a stop the person lifts
themself still closes ordering), waits for the weather whatever the person answered, for at most
`INTAKE_WEATHER_WAIT_S` (600 s after it was placed: about as long as an on-demand service shows an
order delayed before telling the customer it cannot serve it, a judgement), then is met by intake
as before. The rules 26 wait is bounded the same way, so an order no one decides for no longer
waits for ever (and, unreleased at the run's end, out of the measures' sight). A priority the stop
lets through is taken at once, as before.

### 8.11 Rules 30: a landing that is a landing, and a failsafe that goes where it was sent (2026-12-06)

The integration pass of 2026-12-06 traced the forced landings that decided most arm orderings
within $100 (about $48 each) to one chain, on harbour-city seed 21 (careful) DRONE 11: diverted for
energy to Pier 39, a hub that was not its arming home, the bridge logged "landed at the hub" at
3,906 s with the drone still about 5 m up; its battery failsafe fired at 3,911 s in the air and
turned it back toward Marina Green, its arming home 1.7 km away; the bridge then ordered it home
there too, and it came down away at 4,121 s. Each link is closed by its own part.

**A landing is over at touchdown** (`TOUCHDOWN_SINCE`). A return to a hub, a delivery that lands to
release and a landing where it is ended at the bridge's 5 m mark, so the bridge acted on a landing
(a charger it could not take, its job over) while the aircraft was still descending. Now, where the
vehicle has a fresh `landed_state` (EXTENDED_SYS_STATE, which the bridge asks aircraft for since
rules 28), the landing is over only when it says ON_GROUND; with none, the 5 m mark as before.

**A failsafe goes where the bridge sent the vehicle** (`HOME_AT_HUB_SINCE`). A vehicle's home was
where it armed, so a drone diverted to another hub flew its battery failsafe's RTL back toward its
arming home. Now a return to a hub moves the vehicle's home there as it starts
(MAV_CMD_DO_SET_HOME at the point it lands, at its present home's altitude so its heights keep
their datum), unless its home is already within 50 m of it (a hub's pads lie within its radius, a
judgement). ArduPilot takes the command armed and in the air, and its RTL, battery and lost-link
failsafes go to home; the stand-ins take it the same way. Rally points at the hubs were the other
way (ArduPilot's RTL goes to the nearest of them or home); the stand-ins' RTL does not read them,
and a rally point nearest the vehicle is not always the hub it was sent to, so home it is.

**A vehicle on its own failsafe is left to it** (`OWN_FAILSAFE_LEFT_SINCE`). The bridge's watch
on vehicles waiting in the air (rules 28) brought home any one short of energy, including one its
battery failsafe already flew: DRONE 11, in RTL over Pier 39, was ordered home to Marina Green and
its RTL broken off for the bridge's mission. Now a vehicle whose battery failsafe has acted and
that flies it to a home within a hub's catchment (RTL and its kin), or lands where it is (LAND and
its kin), is not ordered anywhere by that watch; its return job ends once it is on the ground at a
hub, as rules 28 says. One whose mission the bridge runs, or whose home is at no hub, is watched as
before. And a hold whose mode the battery failsafe overrides ends (failed) rather than waiting for
ever: on harbour-city-marine-layer seed 21 (silent) DRONE 21's hold for other traffic stayed
dispatched under its failsafe RTL, kept it busy once it had landed at Marina Green, and its pack ran
flat on the pad with no swap.

**An energy divert goes only where the battery reaches** (`DIVERT_REACH_SINCE`). Rules 18 diverted
a holder that would not last its turn at its own hub to the nearest other hub whose return would go
at once, and a return has no energy check of the engine's: DRONE 11, 680 m from Marina Green with
34%, was sent to Pier 39 1,756 m away and arrived at 20%, where its battery failsafe fired. Now each
candidate hub's way in (to the pad it would be given, at its cruise through the wind, with the
parcel's weight, the descent and the energy rule's wind margin: the model the hub's queue already
uses) must leave the vehicle above its reserve; where none does it stays energy first at its own
hub, whose departures that meet its way in wait, said once, as when no hub takes it. What each hub
tried got is logged with the hold ("it would arrive 8.7 points under its 25% reserve").

**When the person hears of it.** The report that found the chain said `hold_energy` reached the
person only once the drone was flying home on its failsafe. That card came from the watch on
vehicles waiting in the air, misled by the early "landed" (the drone, still up, had a charge job);
the parts above remove it. The hub queue's own `hold_energy` is raised once the holder's spare
would not last one turn (30 s of hover above its reserve), after the point where it is diverted
(two turns), so a diverted holder's person heard nothing, and one that stays first hears with half
a minute left. Raising it earlier is cheap but offers nothing to do: the card's only advice is to
order a landing at a free pad, which is what automation already does, and the officer handles the
kind. A response of the person's would need a card raised when the holder first goes energy first
(its spare short of its expected wait and `energy_lead_s`, two to three minutes out) with controls
to send it to a named pad or hub and the energy each would leave; that is a new decision card, not
a change of threshold, and is left open.

**A stale picture is waited for, not asked about** (`STALE_PICTURE_WAITS_SINCE`). The dispatcher
waited out `SEP_TRAFFIC_UNKNOWN` (another of ours within reach of the route not heard lately, or no
fresh traffic picture) for `hold_retry_max_s` and then proposed the delivery as it was, held for a
person. Its card offered only to fly blind or not, and neither freshens the picture: the careful
person left each to expire (proposed again 30 s later), and the watch officer, allowed to turn them
down, ended each for `retry_after_s` as a try, more cautious than the person's own default and at a
cost in deliveries (harbour-city-day at four sites, seed 21, careful with the fake officer: 14
turned down, penalties 78 to 139 $). Now a delivery held for it, with nothing beside it but our own
spacing or other traffic, waits for a fresh picture and is tried again every `hold_retry_s`, as a
pickup and a return already did; it reaches neither the officer nor the person. Its cause reaches
the person as its own alert (`lost_link` for one of ours not heard, `traffic_picture_degraded` for
the feeds) and a commitment it threatens as `parcel_at_risk`. `SEP_TRAFFIC_UNKNOWN` left the
policy's `turn_down` codes by the argument that removed the gust's margin: it may still stand
beside a listed code (rules 27). A turn-down retried after `hold_retry_s` for a waited-out cause,
the other way considered, would have kept the item on the officer's queue for nothing it can
change. The vehicle's own unknown facts (`ENERGY_BATTERY_UNKNOWN`, `NAV_TRUST_UNKNOWN` and the
like) still reach the person after the wait: a vehicle that cannot report its battery or its
navigation for minutes may be broken, and what to do with it is a person's call.

**Two of ours holding beside each other let each other go** (`CLIMB_LEAVES_SINCE`,
`ENERGY_OVER_MARGINAL_SINCE`). An independent audit of main found that of 37 battery-failsafe
landings in 51 ordinary-hour runs only 16 followed a divert; the other 21 came from two of our own
drones holding for each other in the air. On harbour-city-day seed 22, in every arm, DRONE 26 (for
Pier 39) and DRONE 21 (for Marina Green) hovered at 10 m after their drops, 60 m apart, each "0
ahead" in its hub's queue and each held `SEP_MARGINAL` by the other ("closest approach 1.19 of the
50 m minimum at +0 s") for 841 and 690 s, until DRONE 26's battery failsafe broke the hold and it
came down short of Pier 39. Rules 13 and 14 already let an aircraft fly away from one of ours
holding still within the minimum or its marginal band; that rule asked whether the two were within
the vertical minimum at this one's cruise height (70 m over the other: "clear by height", so the
rule did not apply), while the steps that judge the meeting took it from its climb-out's start
(rules 16), 10 m, where the two were level. Now the leaving rule reads the height the steps do, and
each flies away from the other. And an aircraft energy first is no longer held by the marginal band
(past the minimum) of one of ours holding still, which may itself be held by it: its check says it
passes it; the minimum itself still holds or refuses as before. Both are the engine's, replayed
from the logged traffic facts.

**A holder short of energy is told of early** (`HOLD_ENERGY_EARLY_SINCE`). The hub queue's
`hold_energy` came once the holder's spare would not last one more turn, after the point it is
diverted at; now it comes as the holder first goes energy first (its spare short of its expected
wait and `energy_lead_s`: two to three minutes of hover out), saying how long its spare lasts, while
a landing at a free pad (the card's advice) can still be ordered. The air-wait watch (rules 28)
still leaves arrival holds to the queue's own energy logic, which acts sooner than it would (energy
first at the wait and two minutes, a divert at two turns, against the watch's two minutes alone).

**A vehicle down off a hub is landed away, by one bound** (`LANDED_AWAY_ANY_SINCE`). The bridge
raised `landed_away` only for an aircraft in LAND mode or with a parcel aboard: one its failsafe
set down and an order then reached as it touched down sat disarmed in AUTO, empty and unseen
(harbour-city-day seed 21, careful with the fake officer: DRONE 14, 53 minutes). And it called a
landing within 1.5 times a hub's radius and 30 m "at the hub" where the measures' bound is the
radius and 30 m. Now any flying vehicle disarmed on the ground off every hub's landing zone (its
radius and `AT_HUB_MARGIN_M`, 30 m, the measures' `NEAR_HUB_M`), and not at a drop zone, is landed
away, and a battery failsafe's return is over only within that zone. From measure-14 the measures
charge no crew for a failsafe landing within it (the hub's handlers bring it in).

**A return no one answered is asked again** (`RETURN_EXPIRED_AGAIN_SINCE`). A dispatcher's return
held for a person (its way crossed a restriction, a marginal meeting) that no one answered ended the
vehicle's job: nothing proposed it again and nothing watched its energy. On
harbour-city-marine-layer seed 22, careful and silent alike, DRONE 25's return from its drop
expired at 991 s; it hovered there until its battery failsafe at 1,495 s and came down 1 km short
of its hub. Now such a return is proposed again after `hold_retry_s`, not a try, its job kept, so
the vehicle stays watched (the air-wait energy watch included); a person's rejection still ends it.

**One van shuttles between two hubs** (`VAN_GATHER_SINCE`, `[couriers] van_gather_s`). A divert
sent a van each sweep that found parcels to move: on fault-hub-outage seed 21 the careful person's
divert of Crissy Field sent one van at 200 s with five parcels and another at 226 s with the one
that came ready meanwhile, each a trip's cost. A dispatcher holds a van at the dock while it loads
and runs the next when it is back. Now a trip opens with its first parcel and loads for half the
van's handling (the other half is at the far end); a parcel put on it while it loads rides it,
ready with its first; one after waits for the next trip, which opens no sooner than `van_gather_s`
(900 s, a judgement: a shuttle between depots runs every 15 to 30 minutes, and this van's round
trip is about 25) after the last. On that seed the second parcel rides the first van: one trip.

### 8.12 Rules 31: from what happened to a response that helps (2026-12-07)

The second audit of the officer chain (2026-12-06, logs/audits/audit2-report.md) followed each
happening to the control that answers it and found the chain broken in ten places. Each part below
closes one, by a named constant of rules 31.

**A decision for the person is never the officer's** (`OFFICER_KEEPS_DECISIONS_SINCE`). The
policy's `[officer.handle] alerts` listed what the officer may settle and nothing bounded it: a
variant that listed `vehicle_down`, `pack_suspect`, `landed_away` and `hub_weather` had the officer
settle every one, and replay reproduced it. Now the decision alerts of eval/measure/important.toml,
each from its severity (`officer::PERSON_DECISIONS`, checked against that file by a test), are the
person's whatever a policy says: a policy that names a kind that is always one, or a turn-down code
of the risk matrix's marginal band, does not load, and replay flags a rules 31 log that carries one.
A kind raised below its severity as a notice (a parcel at risk no courier can save, an order
nothing confirmed whose vehicle is only silent) may still be the officer's there; at or above it,
it goes to the person at once with the officer's advice after.

**A carrier is stood down on evidence about it, and its vehicles come in**
(`CARRIER_EVIDENCE_SINCE`). Rules 28 offered a bounded stand-down of a release or batch after any
single fault down, and the pull of a pack batch on any single weak pack. On a day whose motor
losses and weak packs are independent draws, the careful person stood down sound aircraft for
them; the bounded stand-down recalled nothing, and while it was in force the card hid the wider one,
so a batch-mate already flying came down after the person had acted. Now the card offers a stand-down
of the carrier only where something points at it: a second event of the same carrier within
`widen_within_s` (another vehicle carrying it down for a fault whose cause is evidence about it, or
for a pack batch another pack read low for its gauge or a down on one), or a known defect notice
naming it (a manufacturer's bulletin or recall, `suspect = "batch"` and the like in the fleet file's
unit). Its `why` says which. It recalls those of the carrier in the air to the nearest open hub with
what they carry, each inspected there before it flies again, and one in force hides it only where it
covers the same vehicles and recalls too. A single fault down with nothing else pointing at its
carrier still offers rules 28's bounded inspection as they land (no recall, it lapses): a cheap
check that catches a carrier's fault before it strikes again (2026-12-07: offering nothing after a
first down cost the careful arm a second aircraft on fault-motor-loss and on harbour-city-day,
whose drawn faults are often a carrier's). A single weak pack offers that vehicle in for a pack
from outside its batch.

**A pack pulled is replaced by a pack from outside its batch** (`PACK_SWAP_SINCE`). A pull of a
pack batch ended, as any stand-down, with the airframe inspection and power-cycle, and each vehicle
flew again on a pack of the same batch, as weak as before. Now the crew fits a vehicle stood down for
its pack batch, or whose own pack read low for its gauge, a charged pack from outside the batch from
its hub's stock, in the hub's swap time (the airframe is inspected too where the stand-down was for
its release or batch), and only then is it released; the pack taken out stays off charge. A hub with
no charged pack keeps it stood down until one is ready, said once (`inspection` with phase
`waits`). Its `inspection` events carry `pack_swap`.

**No aircraft hovers for a play** (`WEATHER_HOME_SINCE`). The pattern's ground stop recalls
nothing; while it was in force a `hub_weather` card at the hard limit could not offer the stop that
does, and an aircraft in the air whose delivery the stop withdrew waited where it was, proposed
again every 30 s and refused each time for the gust at its drop, until its energy brought it home
nine to eleven minutes later. Now that aircraft comes home with its parcel at once (a `recalled`
event with `aloft`; not a try, the parcel offered again once the play lets it go), and a stop in
force hides the card's only where it recalls as well, so the person can still bring the rest in.

**A card that says "do it yourself" offers the control that does it** (`WAIT_CONTROLS_SINCE`). A
vehicle that has waited minutes for its navigation (`nav_wait`) told the person to order a return
or a landing themselves, and one that may be running an order nothing confirmed (`may_be_running`)
offered only an acknowledgement. Now the first offers an aircraft's landing where it is (the
person's land-now order) or a boat's tow, and the second its return, sent once it is heard, and an
aircraft's landing. A play that ran out names itself on its card (`play`: kind, hub, codes, scope),
so whether to adopt it again can be weighed there. A tow put the boat at its dock in one jump, which
its own dead reckoning read as a spoofed receiver, so a boat towed in was stopped as spoofed: now
the tow starts its reckoning again at the dock and lifts that stop (a person's own hold stays
theirs). For the measure to weigh a tow against the tide, a boat aground is logged when it grounds
and every five minutes while it stays (`disruption`, phases `aground` and `aground_depth`), and its
tow called (`tow_called`), the tow reaching it (`tow`) and its refloating (`refloated`, `by` the tow
or the tide), each with how long it has been aground, the depth of water and the tide where it lies,
its draft and what is under its keel. In this model the tow reaches the boat and takes it off at one
time, `TOW_S` after the call.

**An aircraft short of energy goes home first, or lands before its failsafe does**
(`ENERGY_FIRST_SINCE`). On harbour-city-marine-layer seed 21 a drone short of energy was put first
at its hub, but on its way in the traffic monitor stopped it four times in five minutes for other
drones whose predicted tracks, widened by their uncertainty, came near its way, until its battery
failsafe set it down 1 km from Pier 39. Now an aircraft on its return with less hover left than the
hub's energy lead keeps on past traffic whose own predicted track, without its uncertainty, stays
outside the minimum (said once, a `traffic` event with `energy_first`); with the uncertainty the
picture is still conservative for one with energy to spare, and the minimum itself is never given
up. One that still waits in the air after being brought home short of energy has its landing where
it is proposed once going home would leave it under half its reserve: a precautionary landing,
decided as any landing away from a hub is (by the person), announced on its `hold_energy` card;
turned down or left, it is automation's again.

**A parcel at risk is raised while a remedy works, and only then** (`AT_RISK_EARLY_SINCE`). The
projection of a parcel's earliest arrival assumed its hub's drones could leave now, so under a
weather stop or an outage it showed time to spare while nothing could take off, and the margin it
was raised inside (10 min) is shorter than any ground courier (20 min to collect, then the ride):
of 466 raises in the audited runs none offered a courier, and each card asked nothing. Now a parcel
not yet in the air waits out its hub's hold in the projection: an outage's own estimate of what is
left, else as long as the hold has lasted (one that has lasted long is likely to last as long again)
and at least the five minutes a stop's lift waits for. A parcel at a held hub is looked at at once.
The card is raised only where a courier still brings it in time (medium) or its lateness is a harm
(high, whatever it offers), is withdrawn once a courier can no longer make it for a parcel whose
lateness is no harm, and carries what is at stake (`stake_usd`: a cut-off's price and miss charge,
else the late charge's cap) and what a courier takes (`courier_s`), so the person can rent the
courier or buy the loss. Any other parcel likely late is logged once (`at_risk`, phase
`late_projected`) for the measure, with no card.

**One verdict for a pattern** (`PATTERN_VERDICTS_SINCE`). The officer gave a verdict on each item,
one call each, and the alerts of the fleet's own spacing (`fleet_conflict`) and of parcels no
vehicle could take grouped with nothing; on wind-event it fell behind, and 98 items reached the
person untriaged at their deadline, 94 of them alerts. Now a pattern's items waiting with the
officer take one verdict (`triage_item` with item `incident:<id>`, handled or escalated, never a
turn-down), each logged as its own so replay and the measure read them as before, any it may not
take refused and named; the fleet's spacing waits are a `separation` pattern of their hub, and a
parcel no vehicle can take is of its hub's `commitments`. Grouping across hubs (an area) is not
done here: a pattern is still of one hub.
