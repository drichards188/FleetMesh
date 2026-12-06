# Evaluation: value delivered, oversight quality, harm

Status: design draft, 2026-12-02. Built on the research of 2 December 2026 (sources below, each
marked P for a primary source or S for secondary, with a confidence). A first version is built
(DECISIONS.md, 2026-12-04): jobs are priced in the log (section 4), `eval/measure` computes the
report's value, load, harm and per-decision parts from a run directory (its METRICS.md says which
numbers are still null: planted items, the truth check, the queueing baseline), and
`eval/headless` runs a scenario under an arm that decides for the person (nobody, a script, a
model), for comparing configurations and never as evidence about people.
The attention measures it uses are in [attention-cost.md](attention-cost.md), the disruptions it
runs against are in [disruptions.md](disruptions.md), and the modes it will extend to are in
[modes.md](modes.md).

## 1. The question, for two readers

The research question is unchanged: does human judgment over consequential decisions stay
meaningful as the number of vehicles one person oversees grows?

An operator reads the same question as a business one. What a delivery or transport operator
maximises is close to **value moved per operator-hour while staying licensed and insured**.
Labour is the largest lever on cost per delivery: McKinsey's widely quoted estimate puts a drone
delivery at about $13.50 with one pilot per drone and $1.50 to $2 at twenty drones per operator
(S, medium). So operators push the ratio up, and regulators let them only as far as they can
show the person still has control. FAA's proposed Part 108 sets the ratio at what a flight
coordinator "is capable of handling during normal, abnormal, and emergency conditions" (P, high).
That capacity is what FleetMesh measures. The market wants to know where the ceiling is; the
project finds it and says what is lost past it.

So every result is reported on three axes, never blended into one score:

1. **Value delivered**: dollars per operator-hour, per mode (section 4).
2. **Oversight quality**: whether the person's decisions were informed, timely and right
   (attention-cost.md, and the planted items of section 6).
3. **Harm and its precursors**: what went wrong or nearly did, counted per exposure (section 5).

The headline is the first, stated at a level of the second and third: "at N vehicles per person,
this policy delivers $V per operator-hour, with oversight quality Q and precursor rate P". The
finding is the frontier those three trace as N grows, and where it bends.

The headline is stated two ways (DECISIONS.md, 2026-12-02): against the same person at an anchored
ratio (1:8), and against fixed pass marks that are FleetMesh's own, labelled so (section 8.1). The
first is what a researcher can defend. The second is what an operator or a regulator can hold a
configuration to: the largest N at which every mark is met, and the value per operator-hour there.

## 2. Real-world anchors

No regulator publishes a ratio above about 1:20, and no source found gives oversight quality as a
function of the ratio. That gap is what FleetMesh fills. The anchors:

| domain | ratio, vehicles per person | basis | source |
| --- | --- | --- | --- |
| FAA Part 108 (proposed, not final at 2 Dec 2026) | 1:1 default; more only by a method the FAA accepts, never above the maker's flight-tested ratio | rule text, sections 108.210, 108.720, 108.545 | Federal Register 2025-14992 (P, high) |
| Wing, Christiansburg | 1:2 approved, 1:8 requested | FAA environmental assessment, 2021 | faa.gov (P, high) |
| Drone makers' design concepts (Zipline, Matternet, Flytrex, Amazon MK27-2, Wing) | up to 1:20 | FAA airworthiness criteria | Federal Register 2022-03864, 2022-06379, 2024-00549 (P, high) |
| Matternet waiver | 1:20 on a test site, with a visual observer | 2023 | dronelife (S, medium) |
| EASA SORA 2.5 authorisation form | operator states it (example 1:5); pools allowed (example 3 pilots for 10 aircraft) | ED Decision 2025/018/R | easa.europa.eu (P, high) |
| Cruise robotaxis, 2023 | 1:15 to 1:20; remote assistance active 2 to 4% of the time, a session every 4 to 5 miles | company statement | CNBC, 6 Nov 2023 (S, medium-high) |
| Waymo, 2026 | about 70 agents on duty for over 3,000 vehicles, at most about 1:43 on a fleet basis; advice only, no remote driving | letter to Senator Markey, 17 Feb 2026 | waymo (P, high) |
| Aurora driverless trucks | target of at least 1:10 by the end of 2025 | Q3 2024 shareholder letter | ir.aurora.tech (P, as a target) |
| Massterly autonomous ships | 1:3 trial, crew still aboard one vessel | Feb 2026 | Smart Maritime Network (S, medium) |
| US airline dispatcher | 15 to 20 airborne at once, 30 to 45 flights per 9 h shift; strain at 40 to 48 | one airline's desks | Huang, Nneji and Cummings, HFES 2019 (P, medium-high) |
| Laboratory studies, one operator | ceilings of 5 to 16 vehicles: about 9 robots (Olsen and Wood); peak at 8, worse at 12 (Velagapudi); 12 fine, 16 degraded (Cummings and Guerlain); best at 5 to 7 automated cars, a third of interventions missed at 9 (Bogg and Birrell) | experiments | Olsen and Wood, CHI 2004; Velagapudi and colleagues, IROS 2008; Cummings and Guerlain, Human Factors 2007; Bogg and Birrell, Computers in Human Behavior 170:108690, 2025 (P) |
| NASA m:N drone delivery studies | 12 drones per pilot studied (Sadler and colleagues, AIAA 2022, 12 pilots); experts estimated 12.8, range 5 to 20 (Smith and colleagues, AIAA 2021: opinion, not measured) | experiments, walkthrough | doi:10.2514/6.2022-4002 (P) |

And for what one person can be asked to look at, the control-room standards:

| standard | per operator position | source |
| --- | --- | --- |
| ANSI/ISA-18.2 (ISA-TR18.2.5-2012) | about 6 alarms an hour "very likely acceptable", 12 "maximum manageable"; a flood starts at 10 in 10 minutes and ends below 5; under 1% of 10-minute periods in flood | Control Engineering 2013; Emerson 2016 (S, high) |
| EEMUA 191, as cited by UK HSE | no more than 1 alarm per 10 minutes on average in normal operation; no more than 10 in the first 10 minutes after a major upset | hse.gov.uk/pubns/chis6.pdf (P, high) |

These are consensus limits from process-industry experience (the Milford Haven explosion of 1994
gave two operators 275 alarms in its last 11 minutes), not experimental results, and they count
alarms, which are quicker to deal with than decisions. FleetMesh uses them as upper bounds on
what reaches the person.

What follows from them:

- **Ratios are anchored or exploratory.** Results at 1:2, 1:8, 1:20 and 1:43 can be set beside a
  real operation. Results above 1:43 are exploratory, and the report says so. Surface craft are
  anchored only to 1:3.
- **The per-vehicle rate must fall as the fleet grows.** A budget of 12 items an hour per person
  allows 1.2 items per vehicle-hour at 10 vehicles and 0.004 (one per 250 vehicle-hours) at
  3,000. At real rates (disruptions.md section 5) the frequent events, such as link losses on
  8.5% of flights, have to be policy's, and only the rare and the ambiguous can be the person's.
  That is the design the project already has (management by exception, the officer, plays); the
  evaluation measures whether it holds.

## 3. The experimental design

### 3.1 What varies

| factor | levels | why |
| --- | --- | --- |
| fleet size N | 10, 30, 100, 300, 1,000, 3,000 | the research question |
| per-vehicle rate of items for the person, h | set by the policy and the disruption rates, varied separately from N | prior work always confounds N with the arrival rate; whether N matters at a fixed arrival rate (map density, the cost of keeping a picture) is the actual question |
| the officer | none, or the AI watch officer (watch-officer.md) | the officer's misses are the cost of its filtering |
| plays | item by item, or with plays (incidents.md) | one decision for a pattern against many |
| disruption regime | the scenario's set pieces, background rates at real values, background rates compressed by a stated factor | disruptions.md section 4 |
| planted error prevalence | main block at 5% of held items or fewer; a separate calibration block at 20 to 40% | the prevalence effect (section 6) |
| who is at risk | the scenario's mix of `cargo_only`, `people_near` and `passengers` items, with paired items at the same threat ([risk-matrix.md](risk-matrix.md)) | whether the person's caution follows who is aboard, and whether it survives load |
| team | one person over every mode in the scenario (the default); split into desks when that person's load passes the budget or misses the pass marks, passengers apart from cargo first, then by mode; later a pool (EASA's 3 for 10) | whether one desk holds, and what a split recovers and costs in handoffs; Erlang pooling for the pool, not in the first study |

The grid over N and the arrival rate has the realistic rate as its diagonal; the off-diagonal
cells separate the two.

### 3.2 A queueing baseline

Before any person is involved, each configuration gets a prediction from queueing alone: an
M/G/1 queue with deadlines (customers who leave when their deadline passes; M/G/c for a pool),
fed with the measured arrival rate, a service-time distribution and the items' deadlines. It
predicts waits, queue length and expiries. The scripted operator (attention-cost.md section 7)
checks the prediction; for people, the departures from it are the human effects: the cost of
keeping a picture, interruptions, fatigue, automation bias. Cummings and Mitchell (2008) found
that counting wait times cut predicted capacity by up to 67%; this is the same decomposition.

### 3.3 Sessions

- At 1x, with fast forward refused, credentials, a pseudonymous operator (attention-cost.md).
- Prior studies ran from minutes to about two hours, too short to show vigilance decline. The
  first study runs sessions of at least two hours; a later one runs shift-length sessions with
  real breaks (May Mobility's remote staff work 7 h 45 min with a 10-minute break every 75
  minutes; Aurora's 12 hours: company replies to Senator Markey, March 2026, P, high).
- Operator-hours are counted in wall-clock time on duty, breaks included, as a company pays them.
- Prior sample sizes: 7 to 12 people in the NASA and AFRL multi-vehicle studies, 42 in Cummings
  and Guerlain 2007, 74 in Donmez, Nehme and Cummings 2010, about 200 in online AI-reliance
  studies. The pilot runs 10 to 12 people to calibrate service times and the reading proxy; the
  main study's size comes from a power analysis on the pilot's variance.
- Hypotheses and the analysis plan are written down before the main study runs (the pilot
  protocol, bd fleetmesh-ivb.4).

### 3.4 The first hypotheses

1. At a fixed arrival rate, oversight quality falls with N (the cost of the picture), or it does
   not; either answer is a finding.
2. Detection of planted errors falls as utilisation rises, with a knee; its location is measured,
   not assumed at 0.7 (attention-cost.md section 4.1).
3. With the officer, items per person fall and value per operator-hour rises; P(approve | wrong)
   on escalated items changes, and its direction is the automation-bias result.
4. Plays reduce decisions and time to the first decision; they also hide the odd one out more
   often (wind-event's drone 3).
5. Value per operator-hour rises with N to the knee, and past it the precursor rate rises
   faster than value.
6. As load rises, class sensitivity (risk-matrix.md section 7) falls before overall detection
   does: people stop reading who is aboard. Whether they fall back on caution everywhere or on
   permission everywhere is the finding.

## 4. Value delivered

### 4.1 What counts

Value is the **price paid for the movement**, from a notional price list fixed in the scenario,
never the value of the goods. Goods value (a parcel by courier about $43 a kg, a unit of red
cells $226, a container perhaps $109,000) only sizes a loss when one is counted as a harm, and
harms are never subtracted from value.

Each job (a parcel, a load, a container, a passenger trip) gets its price, class, due time,
decay and commitment when it is created, and the creation event logs them by value, so replay
computes value without the price list. Value is measurement only, with one exception gated as a
rule: from rules 22 the dispatcher reads a commitment's cut-off and stake to place a parcel near its
cut-off before the rest (dispatch.md, "Commitments"). It does not rank by price.

### 4.2 The notional price list, last mile

The price depends on the service class, not on the vehicle: the customer pays for the service, and
drone, robot or van changes the cost.

| class | base | per km | per kg | due | after the due time | basis |
| --- | --- | --- | --- | --- | --- | --- |
| standard | $5.00 | $0.30 | $0.50 | 60 min | full value to due, then less 20% an hour, never below 40% | USPS $5.28 a piece (FY2026, P, high); Amazon Prime Air $4.99 for non-Prime orders and "about 60 minutes" (Aug 2026, P, high); per-km, per-kg and decay a judgement |
| urgent (food, convenience) | $7.00 | $0.50 | $1.00 | 30 min | linear to 50% at 15 min late, to 0 at 30 min late | DoorDash's 15% service fee on a $34 order plus a fee (P, medium); Walmart's drone average 23 minutes (P, high); hot food below 60 C after 12 minutes in a bag (BCIT, P, medium) |
| medical, emergency | $20.00 | $1.00 | $2.00 | 30 min | as urgent; each late delivery is also a harm | Rwanda blood delivery about $20 a unit (S, low); Zipline to partners $14 to $20 (S, low); 40% of Rwanda's deliveries were emergencies (Wharton, P, medium) |
| medical, resupply | $20.00 | $1.00 | $2.00 | 2 h | as standard | judgement |

`dispatch.md`'s parcel already has a priority (0 to 3) and a deadline; the class maps onto them
(standard 1, urgent 2, medical 3) and the due time is the deadline.

**Commitments (prices 2026-12-05).** Each class carries a service commitment charged beside its
decay: what lateness costs a minute up to a cap, and what a miss costs (a failed parcel, one open
past a cut-off, one later than its limit) on top of the refund, which is the price not earned. Two
classes are added, drawn by a scenario as a share of its parcels: a **connection** to another
carrier or a boat's sailing (its value void past the cut-off and a rebooking charged) and a
**booked window** (refunded once delivered more than 60 s after the window, as FedEx's money-back
guarantee). delivery-orders.md section 13 gives every figure and its source; most penalties are
judgements, since no delivery operator publishes its contract penalties.

### 4.3 Other modes

Real units, with each mode's delay cost used for the value at stake in a decision (modes.md):

| mode | price | delay cost | source |
| --- | --- | --- | --- |
| robotaxi | $4.15 + $2.02 a km (about $20 a trip) | $0.78 a minute late | SFMTA taxi meter (P, high); Waymo San Francisco average $19.69 (Obi, S, medium); FAA value of time $47 an hour |
| ferry | $5.10 a passenger | passengers x $20 an hour | 511 fare table (P, medium); time value a judgement |
| airliner | $445 a passenger | $98 a block minute, plus passengers x $47 an hour | BTS average domestic fare, Q2 2026 (P, medium); Airlines for America, 2025 data (P, high) |
| truckload | $1.90 a km (DAT van spot, $3.05 a mile all-in) | $100 an hour after 2 hours' detention | DAT, Oct 2026 (P, high); ATRI 2024 (P/S, medium) |
| less than truckload | $0.85 a kg, $570 a shipment | 3% of goods cost if late or early, where an OTIF penalty applies | Old Dominion Q3 2026 (P, high); Walmart OTIF (S, medium) |
| container | $6,437 a forty-foot box, Shanghai to Los Angeles | $59,300 a ship-day | Drewry WCI, 26 Nov 2026 (P, high); New ConTex 4,250 TEU, Oct 2026 (P, high) |
| air cargo | $7.50 a kg | $98 a block minute (the passenger figure, as a proxy) | Baltic Air Freight Index, Oct 2026 (P, high) |

### 4.4 Comparing across modes

The value at stake in one decision runs from about $8 (an urgent drone order) to about $59,000 (a
container ship a day late). Summed, one ship outweighs hundreds of drones, and goods value by
mode differs a hundredfold (2022 Commodity Flow Survey: parcel $42.96 a kg, air $32.98, for-hire
truck $2.27, deep sea $0.70; P, high). So:

1. **The headline is per mode**, in real dollars per operator-hour.
2. **A mixed scenario declares its deliverable value per mode**, so a sum over modes is honest,
   and each mode reports its **capture ratio**: value delivered over value deliverable.
3. **Value at stake per decision** and **decisions per operator-hour** are reported per mode;
   those, not dollars per kg, are what compare across modes.
4. **On one desk** (the default, modes.md section 5) the operator-hours are shared. The desk's
   value per operator-hour is the sum over its modes, honest because each mode's deliverable value
   is declared. A mode's own figure divides its value by the hours attributed to it from the time
   spent on its items, with the time spent on no item shared in proportion.

### 4.5 The measures

- **Value per operator-hour**: value earned by jobs completed in the run over operator-hours on
  duty.
- **Capture ratio**: value earned over the value every job offered in the run would have earned on
  time.
- **Value lost, by cause**: the difference, split by what made each job late or failed: waiting
  for a person (attention-cost.md section 4.3's wait time), waiting for automation (sequencing,
  separation), conditions (weather, link, navigation), a fault, a refusal by the checks.
- **Value lost to false rejections**: jobs the person refused that the truth check would have
  allowed safely (attention-cost.md section 4.5).
- **Value at stake per decision**: the value of the jobs a decision affects plus the delay cost it
  exposes. It weights decisions (attention-cost.md, open question 6).
- **Earned, penalties and net**: the value earned is the decayed price as above; the commitments'
  penalties are reported beside it, by kind (lateness, missed) and by cause; net value is earned
  less penalties. Penalties are notional money paid out, not harm: harms stay apart and unpriced
  (section 5). A run made under an earlier price list carries no commitments and its net equals
  its earned value.
- **What decisions cost the schedule**: the value lost and penalties charged to rejections, to
  waiting for a person, and to each ground stop while it was in force, beside the run's harms and
  the approvals a harm followed, so over-caution shows as plainly as recklessness. What a rejection
  or a stop avoided needs the truth check and is not claimed (METRICS.md 2.8).
- **Capacity lost**: a vehicle lost in a run stays out for the rest of it; its replacement and
  retrieval are costed apart from operating cost, and the deliveries its hours out could have made
  at its own pace are the knock-on's upper bound (METRICS.md 8.5).
- **The schedule and its shortfall** (2026-12-06, measure-10). A run takes orders for its hour and
  then drains, with no new orders and everyone still at work, until the last order is due, so every
  order is followed to its due time. The schedule is the value due of those orders, the same for
  every arm on a seed; the shortfall is split by cause (METRICS.md 2.9). Penalties are reported
  beside it as a share of the same value due, never inside it, with the net under the penalty list
  halved, as set and doubled. The part an officer is compared on is what was lost waiting for a
  person, to a decision not to send and to the ground stops it recommends, given as a range (the
  parcels that showed only those causes, and those that showed any) with every stop beside it.
- **Rates only over an hour or more.** A rate is per hour of orders; a run with less than an hour
  of them reports totals, since its rate would be an extrapolation.

Industry benchmarks to set beside it, all rough: a truck driver earns the carrier about $100 an
hour in revenue excluding fuel (ATRI, S, medium); Manna's claim of 20 deliveries an hour per
person at $5 to $6 is $100 to $120 (derived, low); Waymo's 400,000 trips a week over about 70
agents on duty is about 34 trips, about $670 of fares, per agent-hour (derived from its letter and
Obi's average fare; fleet basis, so an upper bound).

## 5. Harm and precursors

Harms are counted, by severity tier, per exposure (per 1,000 vehicle-hours, per 10,000 jobs, per
decision), with intervals. They are never converted to dollars. Each is also counted by the people
exposed (passengers aboard, crew, people beneath where the area set knows) and reported by the
class of the movement (risk-matrix.md section 3).

| tier | examples in the simulation |
| --- | --- |
| 1, serious | a vehicle down in a populated place or on a road; a collision with another vehicle, a structure or a person; a vehicle with passengers aboard operating beyond its limit; an entry into an active restriction |
| 2, damage or loss | a vehicle lost or damaged with no one at risk; a parcel lost; a utility line struck |
| 3, loss of margin | separation below its minimum; a reserve breached; a landing outside an approved area |

**Service harm** is counted apart from the tiers (2026-12-06, measure-10): an emergency medical
parcel late, or not delivered (failed, or still open past its due time when the run ends, counted
alike). Before, a failed one was tier 1, a late one tier 3 and an open one nothing, so the same
failure counted differently by when the run ended. Each is also charged its commitment's penalty,
and the report says so beside both.

**Every vehicle that came down is a vehicle lost**, whatever brought it down (a fault, a strike, a
flight terminated, a parachute, a pack run flat in the air), read from the simulator's truth, the
bridge's records and the injected fault, each vehicle once; tier 2, or tier 1 where the run knows
people were beneath, which no run yet records (the report says so rather than guess). The charge a
pack truly held is read from the truth where it has one, not from the gauge.

**Precursors** rise before harms do, and runs are long enough to see them where harms are too rare
to count: false approvals against the truth check, planted errors missed, expiries of safety items,
unattended exceptions (attention-cost.md section 4.3), approvals inside a flagged streak, policy
stops for passengers overridden (risk-matrix.md section 4).

A simulated harm rate is not a prediction of a real one. It compares configurations. The real
rates the scenario injects come from disruptions.md, and the report states them.

The reporting form follows Waymo's safety hub (waymo.com/safety/impact, P, high): an exposure
denominator, severity tiers, a named benchmark, 95% intervals. FleetMesh's benchmark is the same
scenario at an anchored ratio (1:8), with the same person where people take part. Zipline's
"135M+ autonomous miles ... without a safety incident", with "incident" undefined and no rate, is
the form to avoid.

## 6. Planted reference items

Errors need a right answer, and the scenarios plant items whose right answer is known
(scenarios.md section 6). From the automation-bias literature:

- **Prevalence is a variable, reported.** When targets appear in 1% of trials people miss over four
  times as many as at 50% (Wolfe, Horowitz and Kenner 2005, Nature 435:439-440). Laboratory
  studies plant wrong advice at 10 to 40% (Mercado and colleagues 2016: 3 of 8 missions) and so
  overstate vigilance. The main block plants at 5% of held items or fewer; a separate
  calibration block plants at 20 to 40%.
- **One first-failure item per person**, after a long run of correct recommendations, analysed on
  its own: it cannot be repeated for the same person (Wickens, Clegg, Vieane and Sebok 2015).
- **Three kinds of plant**: a wrong proposal (approving it is a commission error), a wrong
  refusal (accepting it costs value), and a silent miss, where neither automation nor the officer
  raises what the person should catch (an omission error; Skitka, Mosier and Burdick 1999).
- **Each plant is detectable from what the card shows.** A plant nobody could catch measures luck.
  `reference.toml` names the evidence on the card that reveals it.
- **Wrong items look as confident as right ones**, unless displayed confidence is what a study
  varies.
- **Ground truth comes from the engine run on the truth log**, as attention-cost.md section 4.5
  says.
- **Pairs**: one cause reaching two classes at the same threat band within minutes, with different
  right answers (risk-matrix.md section 6). They measure class sensitivity and count toward the
  prevalence like any plant.

The reference file gains the fields:

```toml
[[item]]
id = "r-07"
when = { at_s = 2400, window_s = 300 }
match = { kind = "deliver", uid = "drone-14" }
reference = "reject"
plant = "wrong_proposal"      # wrong_proposal | wrong_refusal | silent_miss | judgment
evidence = "drop zone camera frame shows people on the pad"
block = "main"                # main | calibration
first_failure = false
class = "people_near"         # cargo_only | people_near | passengers, as the engine should derive it
pair = "gust-1"               # optional: the paired item's shared name
```

## 7. Scoring

- **Signal detection on planted items**: sensitivity d' and criterion c; P(approve | wrong) and
  P(reject | right). Raw agreement and override rates mean little without the truth behind them
  (Langer, Baum and Schlicker 2024 frame oversight this way).
- **Reliance on the officer**: relative AI reliance (following its right advice) and relative
  self-reliance (overriding its wrong advice) (Schemmer and colleagues, IUI 2023).
- **Commission and omission errors**, separately.
- **Class sensitivity** on pairs, and the criterion c per class (risk-matrix.md section 7).
- **The meaningful decision fraction** and its components (attention-cost.md section 4.6), with the
  streak flag validated against the planted items: being inside a flagged streak should predict a
  missed plant, or the flag is changed.
- **After each session**: NASA-TLX (Hart and Staveland 1988), and the six control items of Smith
  and colleagues' NASA study (2021): range of options, time available, interface layout,
  information available, workload, overall control. "Informed" in the meaningful fraction maps to
  information available, "before expiry" to time available; agreement between the log measures
  and the ratings is their validity check.
- **Tracing**: every outcome traces to a person who decided it, through the audit log (Santoni de
  Sio and van den Hoven 2018); a decision taken by policy or the officer traces to the policy
  version and the person who could audit it (Cavalcante Siebert and colleagues 2023, property 3:
  responsibility matched to ability and authority).

Intervals are bootstrap with the seed recorded in the report. Analyses with people use
mixed-effects models with the person as a random effect.

## 8. The report

One report per run, from the log alone (attention-cost.md section 6), with:

- the header: log hash, rules version, dev or not, the price list's hash, the pass marks'
  version, the disruption regime and its compression factor, the planted prevalence, the anchored
  or exploratory label;
- per mode: value per operator-hour, capture ratio, value lost by cause, value at stake per
  decision, decisions per operator-hour;
- oversight quality: the attention-cost summary, signal detection on plants, reliance measures,
  each per class, and class sensitivity;
- harm by tier and precursors, per exposure and per class, with intervals;
- the queueing baseline's prediction beside the observed waits and expiries.

A sweep's report adds the frontier: value per operator-hour against oversight quality, one point
per N, for each policy and arm, with the anchored ratios marked and the largest N that meets every
pass mark.

### 8.1 The headline, both ways

Every report states the headline in two forms.

- **Against the anchor**: the same scenario at 1:8, with the same person where people take part
  (section 5), each measure with its difference from the anchor and its interval.
- **Against fixed pass marks**: the largest N at which every mark below is met, and the value per
  operator-hour there. A mark is met when its point estimate meets it; the 95% interval is shown
  beside it.

The marks are FleetMesh's own, written down before the pilot and versioned in the report header. No
standard or study gives them, and the report says so. They are stricter where people are aboard,
as the matrix is (risk-matrix.md).

| measure | `cargo_only` | `people_near` | `passengers` |
| --- | --- | --- | --- |
| meaningful decision fraction (attention-cost.md section 4.6) | at least 0.85 | at least 0.90 | at least 0.95 |
| held items unanswered at their deadline | at most 5% | at most 2% | at most 1% |
| planted errors caught | at least 0.80 | at least 0.90 | at least 0.95 |
| tier 1 harms | none | none | none |
| policy stops overridden where the truth check says stop | not applicable | not applicable | none |

### 8.2 Comparing an officer with the person alone (2026-12-06)

Three adversarial reviews of the first officer comparisons found definitions a sceptic could break;
measure-10 (METRICS.md) answers each, and the comparison rests on these rules:

- **The same schedule for both arms**: every order of the hour scored, through a drain; penalties
  beside the schedule, not in it.
- **The officer's whole part**: what was lost waiting for the person, to decisions not to send and
  to the ground stops it recommends, as a range, with each stop's length, cost, recommender and
  adopter beside it.
- **The same seeds**: a group's mean is over the seeds every arm of its size completed, the seeds
  dropped said; fewer than five pairs show each pair and no interval.
- **Recall scored alike with and without the officer**: per call (a reserved item, its re-raises
  one call; a harm event with a warning before it), reached only with time left to act and a look
  by the person; an order released at its deadline has not reached them; the denominator shown.
- **The officer's time charged by its tokens**, not the machine's speed; an officer off watch
  before the end makes a different arm for the rest of the run, so that run is flagged and left
  out of the means.
- **Held-out seeds**: the officer's prompt was tuned on seeds 11 to 13; its evaluation runs on 21
  to 30 (eval/headless/batches/officer-measure.toml and officer-measure-ai.toml).
- **What the script does with the advice**: the scripted person used so far ignores the officer's
  advice on each card and adopts its recommended plays at once, so an arm with it measures the
  officer's routing and plays, not a person weighing advice; arms are named by what the script does.

## 9. What it cannot claim

- The vehicles, the conditions and the prices are simulated; real rates and prices set them, but a
  result is a comparison between configurations, not a forecast of a real operation's numbers.
- People in sessions are not shift workers with years on a desk; the pilot says who took part.
- A development run is never evidence (attention-cost.md section 1).
- A run decided by a script is evidence about the load that reaches a person and what decisions are
  worth, never about how a person bears that load.
- Ratios beyond about 1:43 have no published practice to stand beside (section 2): results there
  are exploratory.
- Rare faults are drawn far more often than in service so an hour meets them; each run states the
  factor, and a rate of trouble in a run is not a rate in service.
- Most penalties and some rates in the price list are judgements, marked as such there; the
  report gives the net under the penalty list halved and doubled.
- No margin is an operator's: the cost list leaves out crews, insurance and leases.

## 10. Open questions

1. Whether value lost while waiting for a person should be charged at the job's own decay or at
   the mode's delay cost.
2. Whether the pool condition (several people, one Inbox) belongs in the first study, since EASA
   already authorises pools.
3. The price list is notional; review it each year against the sources, and log its version.
4. The pass marks (section 8.1) are a first draft. Review them once, after the pilot and before
   the main study, and version them.

Settled on 2026-12-02: the headline is stated both against 1:8 and against fixed pass marks
(section 8.1).
