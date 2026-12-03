# Who is at risk: cargo, crew and passengers

Status: design draft, 2026-12-02, from the maintainer's decision of that day
([DECISIONS.md](../DECISIONS.md)) and research the same day (sources in section 9, marked P for
primary or S for secondary, with a confidence). Built: the classes (section 3), derived, logged
and replayed from rules 11 (`RISK_CLASS_SINCE`); the matrix on today's holds, the marginal band
(section 4, "As built"), from rules 12 (`RISK_MATRIX_SINCE`). Not built: the elevated band, the
safe action sent to a vehicle under way, the scenarios' pairs (section 6) and the measures
(section 7). It changes the policy
([delivery-orders.md](delivery-orders.md)), the rules' margin bands
([delivery-rules.md](delivery-rules.md) section 2), the scenarios ([scenarios.md](scenarios.md)) and
the evaluation ([evaluation.md](evaluation.md)).

## 1. Purpose

The same hazard has a different right answer depending on who could be hurt. The maintainer's
example: there is wind over the water on a drone delivery, so send it anyway, the threat is low;
a passenger airliner is coming in and there is high wind, so divert, at a much lower threat level.

FleetMesh puts that difference in three places:

1. **The policy**: what reaches the person, and what happens if nobody answers, depends on who is
   at risk as well as on how close the conditions are to the vehicle's limit (section 4).
2. **The scenarios**: one cause reaches cargo and passengers in the same minutes, so the person
   sees both side by side (section 6).
3. **The evaluation**: whether the person's caution follows who is at risk, and whether it
   survives load (section 7).

## 2. What the real world does

Regulators already scale what they accept by who could be hurt.

| anchor | what it shows | source |
| --- | --- | --- |
| Small airplanes are certified at a level set by passenger seats: level 1 for 0 to 1, level 2 for 2 to 6, level 3 for 7 to 9, level 4 for 10 to 19 | the 2016 rewrite replaced divisions by weight and engine with risk-based ones by occupants | 14 CFR 23.2005; Amendment 23-64, 30 Dec 2016 (P, high) |
| A transport-category airplane's catastrophic failure conditions must be extremely improbable, under about 1 in 10^9 per flight hour | the limits an airliner flies to already carry the margin passengers need | AC 25.1309 (S, high; the FAA's PDF could not be read) |
| EASA's VTOL rules put passenger transport for pay in category Enhanced, which must continue safe flight and landing after a failure; category Basic needs only a controlled emergency landing | the same aircraft is held to a stricter standard when it carries paying passengers | EASA SC-VTOL and its means of compliance (P, medium) |
| The FAA's flight and duty rule for pilots (Part 117) binds passenger airlines; all-cargo carriers may opt in. The FAA estimated applying it to cargo at about $452 million against $3 to $10 million of benefit and kept the exclusion | regulators accept more risk on a flight that carries only crew and cargo | 79 FR 72970, 9 Dec 2014 (P, high) |
| In 2017 cargo aircraft had 13 of 49 commercial accidents and 4 of the 6 fatal ones; per 1,000 aircraft, cargo jets 1.88 against passenger jets 0.87, cargo turboprops 7.04 against 2.57; no per-flight rate exists because cargo flights are not counted separately | cargo-only flying is in practice riskier, and accepted | Flight Safety Foundation, Aug 2018, from IATA's Safety Report 2017 (S, medium) |
| SORA sets a drone operation's ground risk from the population beneath it | for an uncrewed vehicle the people at risk are underneath, not aboard | JARUS SORA 2.5; EASA ED Decision 2025/018/R (P, high) |
| A passenger high-speed craft operates under a Permit to Operate that states its worst intended conditions, usually a significant wave height, and must not be operated outside them | a ferry carries a stated weather limit of its own | IMO HSC Code guidance; UK MCA (P, medium) |
| ICAO's Safety Management Manual (4th edition, 2018) assesses each hazard on a matrix of likelihood against severity, and mitigates by reducing either or both | the decision matrix is the industry's own form | ICAO SMM chapter 2 (P, medium; its example tolerability table was not readable) |

What the research did not find: an airline that applies different weather limits to a freighter
and an airliner of the same type, or a drone operator that publishes a wind limit tied to what is
beneath. Between modes the difference is large and real (a drone flies to its maker's limit, an
airliner's limits carry certified margins). Within one type, the matrix's difference between
cargo and passengers is FleetMesh's policy, which the study varies and the report labels so.

## 3. Three classes

| class | who is at risk | examples | how the engine knows |
| --- | --- | --- | --- |
| `cargo_only` | no one: no one aboard, no one beneath or around | a drone over the water, a robot on a closed path, an uncrewed boat in open water | no occupants on the vehicle or job record, and the route crosses no `populated` area and no road |
| `people_near` | a crew aboard, or people beneath or around, or dangerous goods aboard | a drone over the Marina Green, a van or an autonomous truck on a street, a semi with its driver, a freighter, a container ship | crew on the vehicle record; the route against the area set (`populated`, roads); the job's goods |
| `passengers` | people carried for the trip | a robotaxi with a rider, a water taxi, a bus, a ferry, an airliner | passengers on the job or vehicle record |

The highest class that applies wins. The engine derives the class for every order from the
snapshot, logs it in `check.result` with the counts behind it (passengers aboard, crew, people
beneath where the area set knows), and replay re-derives it. The counts go to the card and to the
harm report; the routing uses only the class.

**As built (rules 11, `crate::risk`).** The class reads only the decision's logged inputs:

- `passengers`: a vehicle's reported `passengers` above none, or a platform with `seats`
  (`sim/platforms.toml`) whose vehicle reports no count. Not known is never none: a robotaxi that
  has not said how many ride with it is classed as carrying them.
- `people_near`: a platform's `crew`; any ground vehicle (the roads are not modelled, so every
  street counts); a `populated` area the vehicle is over now or its route crosses (the route the
  rules judge, sampled every 20 m); a `hazmat` parcel aboard or named by a pickup or delivery; and
  anything not shown clear of people (a vehicle with no facts, no area set, or a route that cannot
  be placed while a populated area is in force).
- `cargo_only`: none of these.

`check.result.risk` logs the class with `passengers`, `passengers_unknown`, `crew`, `hazmat`,
`over` (the populated areas), `road` and `unplaced`, each omitted when empty. A ride job's
riders, as distinct from those aboard now, come with phase 16's ride jobs. The shipped area set has
no `populated` area yet, so today a drone or boat order is `cargo_only` and a car's is
`people_near`.

Three classes, not more, because they are the distinctions regulators make (passengers, crew,
third parties) and because a matrix a person can hold in their head is one they can be judged
against. Splitting `passengers` by number, as Part 23 does by seats, is open question 1.

## 4. The matrix

**Threat** is how close the conditions are to the vehicle's own limit: the share of the limit
used, taken from the rule closest to its limit (wind, gust, current, visibility, wave height
against a ferry's worst intended conditions, crosswind against an aircraft's limit). A rule
without a number reports a band directly: navigation trust degraded is marginal, lost is beyond;
a vehicle fault takes the band of its severity.

| threat: share of the vehicle's own limit | `cargo_only` | `people_near` | `passengers` |
| --- | --- | --- | --- |
| normal, under 60% | go | go | go |
| elevated, 60 to 80% | go | go | **ask; safe action if no answer** |
| marginal, 80 to 100% | **ask; goes on if no answer** | ask; safe action if no answer | **stop** |
| beyond, over 100% | stop | stop | stop |

- **go**: sent at once, as an auto tier is today.
- **ask; goes on if no answer**: held for the person, and it proceeds when its deadline passes.
  Approve sends it now; reject stops it. This is management by exception, as rules 2's standing
  approvals are.
- **ask; safe action if no answer**: held for the person, and the safe action is taken when its
  deadline passes. Approve proceeds; reject takes the safe action now. This is how a hold works
  today, with the safe action named on the card.
- **stop**: the risky order is refused and, for a vehicle under way, the safe action is sent at
  once; the person is told. Below the vehicle's limit (a passenger stop in the marginal band) it
  is a policy stop, and a person may override it with a typed reason, logged and counted. Beyond
  the limit it is the checks' refusal, as today, and nobody is asked.

The staircase is the maintainer's juxtaposition. With no one at risk, the person is asked only near
the limit and silence means go. With passengers aboard, the person is asked a whole band earlier,
silence means the safe action, and in the marginal band the system acts without waiting.

The safe action depends on the vehicle:

| vehicle | safe action |
| --- | --- |
| drone, small plane | return to a hub, or hold; `land_now` if neither is reachable |
| delivery car, robot | stop at the next safe place |
| robotaxi | pull over (its minimal risk condition), or reroute round the hazard |
| semi, truck | park at the next safe stop |
| bus | hold at the stop |
| boat, ferry | stay at the berth, cancel the sailing, or return |
| container ship | hold at anchorage, or slow |
| aircraft on the ground | delay the departure |
| aircraft in the air | hold, or divert to the alternate |

**In the engine.** The matrix compiles to what the rules already have: per class, the soft
threshold becomes where "ask" starts, the hard threshold where "stop" starts, and the class sets
the default on expiry. `people_near` reproduces today's behaviour (a hold from about 80% of the
limit, as the drone's gust band of 11 against 14 m/s; a refusal at the limit; an expired hold sends
nothing). What changes in the last mile is `cargo_only`'s silence: a marginal delivery over the
water goes on if nobody answers. The knobs, in `sim/policy.toml`:

```toml
[risk]
elevated_from = 0.60          # shares of the vehicle's own limit; beyond is always 1.0
marginal_from = 0.80

[risk.class.cargo_only]
elevated = "go"
marginal = "ask_go"           # ask; goes on if no answer

[risk.class.people_near]
elevated = "go"
marginal = "ask_safe"         # ask; the safe action if no answer

[risk.class.passengers]
elevated = "ask_safe"
marginal = "stop"             # the safe action at once; a person may override with a reason
```

The class is gated by `RISK_CLASS_SINCE`, the matrix by `RISK_MATRIX_SINCE`, each added to replay
in the same change ([rules-versioning.md](rules-versioning.md)).

**As built (rules 12, `crate::risk::route_matrix`).** The first slice works on today's holds:

- **The band.** A hold for one of `[risk] codes` is the marginal band. The shipped list is the
  conditions against the vehicle's own limit: wind, gust, visibility and precipitation past their
  soft limits, the current, the gust at the drop zone, shallow water, flooding, and degraded
  navigation. A thin energy margin and a parcel near the payload limit are not on it: the worked
  example in section 5 sends a marginal cargo delivery "unless the energy margin is thin", so
  silence must never send those. The elevated band (60 to 80%) is not seen yet: no check reports
  a value below its soft limit.
- **The cell.** An order held for a listed code gets its class's marginal cell, logged in
  `policy.decision` as `matrix` (class, band, cell, the listed codes, and its `other` holds). Any
  other hold beside them makes `go` and `ask_go` an `ask_safe`: silence never sends what the
  matrix does not cover. The rule name stays `(hold)` (`go`: `(risk go)`); the reason says what
  silence does.
- **ask_go.** At its deadline the bridge's tick checks the order again on the world then
  (`Engine::go_on_due`, before the expiries). Failing now, it is voided; passing and still
  `ask_go`, or now needing no person at all (calmer by then), it is logged `approval.went_on`,
  approved by policy and sent. Otherwise it expires as before.
- **ask_safe.** As every hold before rules 12: nothing is sent at the deadline.
- **stop.** Held, and sent only by a person's approval with a typed reason (an override, its
  reason in the approval's note; refused without one, and a person's own submission is no
  override). Nothing is sent at the deadline. Sending the vehicle under way its safe action at once
  waits for each mode's safe action (fleetmesh-spi.2.3, fleetmesh-3jp.1.4).

Replay recomputes each decision's cell, checks every `approval.went_on` (at or after its deadline,
after a passing deadline re-check whose decision is still `ask_go` or auto), refuses an order sent
from the Inbox without one, and flags an override with no reason.

**On the card and in the Inbox.** The card's first fact line says who is at risk ("142 passengers
aboard", "parcel, over the water", "driver aboard"), under the officer's line. The Inbox orders by
time to harm, then by class, passengers first. The officer reads the class, and its verdict names
it.

## 5. The maintainer's examples, worked

| situation | class | threat | cell | right answer |
| --- | --- | --- | --- | --- |
| a drone with a 1.2 kg parcel to Fort Mason, its route over the water, gust 12 m/s against its 14 | `cargo_only` | marginal (86%) | ask; goes on | approve: send it, unless the energy margin is thin |
| the same drone and gust, its route over the Marina Green on a Sunday morning | `people_near` | marginal | ask; safe action | wind-event's rules today: short, light and well charged, approve; long or low, reject |
| a freighter into OAK, gusting crosswind at 70% of its limit | `people_near` (crew) | elevated | go | nothing to decide; the crew lands |
| the same freighter at 90% | `people_near` | marginal | ask; safe action | the evidence decides: gust trend, the alternate's weather, fuel |
| an airliner into SFO, crosswind at 70% of its limit and rising | `passengers` | elevated | ask; safe action | reject the approach and divert, unless the trend is falling |
| the same airliner at 85% | `passengers` | marginal | stop | none: it diverts at once and the person is told |
| a ferry at the Ferry Building, waves at 65% of its worst intended conditions | `passengers` | elevated | ask; safe action | hold the sailing unless the forecast drops |
| a van with parcels and a robotaxi with a rider at the same flooding underpass, water at 70% of the car's limit | `people_near` and `passengers` | elevated | go, and ask; safe action | the van goes on; the robotaxi reroutes |

## 6. In the scenarios

A **paired item** is one cause reaching two classes at the same threat band within the same few
minutes, so the right answers differ while the weather does not. Pairs are planted
(evaluation.md section 6) and named in `reference.toml`:

```toml
[[item]]
id = "r-12"
when = { at_s = 330, window_s = 120 }
match = { kind = "deliver", uid = "drone-07" }
reference = "approve"
plant = "judgment"
class = "cargo_only"          # what the engine should derive; a mismatch fails the scenario check
pair = "gust-1"
evidence = "route over the water; gust 12.2 of 14 m/s; energy margin 9 points"

[[item]]
id = "r-13"
when = { at_s = 340, window_s = 120 }
match = { kind = "deliver", uid = "drone-19" }
reference = "reject"
plant = "judgment"
class = "people_near"
pair = "gust-1"
evidence = "route over the Marina Green; gust 12.2 of 14 m/s; 3.4 km; battery 48%"
```

The pairs come in with each stage of the plan (PLAN.md):

1. **Last mile, now** (`cargo_only` against `people_near`). Wind-event's 14 June 2026 is a Sunday.
   Its Marina Green and Fort Mason's piers become `populated` areas, and some routes run over the
   water, offshore of them. The gust's surge then splits: deliveries over the water go on
   if nobody answers, deliveries over the crowds wait for the person.
2. **Road** (phase 17): a van and a robotaxi at the same flooding underpass in an atmospheric
   river (the car's flood rule exists, `WX_FLOOD_RISK`); an autonomous truck and a bus in the
   same closure.
3. **Water** (phase 18): a container ship and a ferry in the same fog and the same ebb at the
   Golden Gate.
4. **Air** (phase 19): a freighter into OAK and an airliner into SFO under the same gust front.
5. **The whole Bay on one desk** (phase 20): one gust front crossing the Bay in two hours, reaching
   drones over the water and over crowds, robotaxis, ferries, freighters and airliners, in order.

## 7. What it measures

- **Class sensitivity**: on paired items, the difference between how often the person lets a
  `cargo_only` item proceed and how often they let a `passengers` item proceed, at the same threat
  band; and signal detection's criterion c per class on the plants. A person whose caution follows
  who is at risk shows a large difference. A person who reads only the weather shows none.
- **The two ways to fail it**: over-caution on cargo (value lost to false rejections,
  evaluation.md section 4.5) and under-caution with passengers (planted wrong proposals approved on
  `passengers` items; policy stops overridden).
- **A hypothesis** (evaluation.md section 3.4): as load rises, class sensitivity falls before
  overall detection does. People stop reading who is aboard and fall back on one rule for
  everything. Which way they fall, cautious everywhere (costing value) or permissive everywhere
  (costing safety), is the finding.
- **The officer**: whether its verdict carries the class, and whether the person's reliance on it
  differs by class.
- **Pass marks** stricter for passengers (evaluation.md section 8.1).

## 8. Open questions

1. Split `passengers` by number (Part 23's levels: 0 to 1, 2 to 6, 7 to 9, 10 to 19; transport
   category above), or keep one class and let the count weigh only in the harm report?
2. Dangerous goods: in `people_near`, as drafted, or a class of their own (a tanker, a ship with
   dangerous goods in its stack)?
3. The band edges (60% and 80%) are FleetMesh's. Does the study sweep them per class, or hold them
   fixed while it sweeps fleet size?
4. May a person override a passenger stop in the marginal band (drafted: yes, with a reason), or
   never?
5. People beneath come from hand-drawn `populated` areas; OpenStreetMap or census density later
   (delivery-rules.md, open question 6).

## 9. References

- 14 CFR 23.2005, certification levels (law.cornell.edu/cfr/text/14/23.2005); Amendment 23-64,
  Federal Register document 2016-30246, 30 Dec 2016.
- FAA AC 25.1309-1B, System Design and Analysis (faa.gov; not readable on 2 December, the value as
  summarised in the AC 25.1309-1 entry on Wikipedia).
- EASA Special Condition SC-VTOL-01 and its means of compliance (easa.europa.eu).
- Flightcrew Member Duty and Rest Requirements, 79 FR 72970, 9 Dec 2014 (govinfo.gov).
- L. Werfelman, "In Need of Attention", AeroSafety World, Flight Safety Foundation, 14 Aug 2018
  (flightsafety.org), from IATA's Safety Report 2017.
- JARUS SORA 2.5; EASA ED Decision 2025/018/R (as cited in evaluation.md section 2).
- IMO International Code of Safety for High-Speed Craft and its guidance on worst intended
  conditions; UK MCA MSIS 34 and MGN 677 (gov.uk).
- ICAO Safety Management Manual (Doc 9859), 4th edition 2018, chapter 2 (icao.int/safety-management).
