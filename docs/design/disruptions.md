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
| `gust_low_strike`: pushed into what is beside it | under 30 m, gust above 8 m/s | 0.6 per flight hour (1% a minute) at 10 m/s, capped at 16 (low 0.12, high 3) | judgement: no published rate; the drop zones' descent limits |
| `fog_low_strike`: a wire or a mast not seen | under 30 m, visibility under 1,500 m | 0.6 per flight hour at 800 m, 1.3 at none (low 0.12, high 3) | judgement: no published rate; the copter's visibility limits |

What it does to wind-event (seeds 11 and 12, careful against approve-all, from each run's truth):
approve-all spends 21 to 24 drone-minutes low in a gust over 8 m/s, careful 11 to 14, so
approve-all's expected strikes are 0.43 to 0.46 a run against careful's 0.29 to 0.35; careful holds
more aircraft aloft through the peak, so its expected upsets at cruise are the higher (0.09 to 0.13
against 0.04). Neither seed drew one. At these rates approving into the wind costs a flight in
about a third of such runs (1 - e^-0.45), careful in about a quarter.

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
