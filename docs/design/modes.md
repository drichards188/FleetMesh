# Modes: from the last mile to most of logistics

Status: design draft, 2026-12-02, from the research of that day (sources marked P or S, with a
confidence). Nothing here is built. The decision to widen the scope is in
[DECISIONS.md](../DECISIONS.md) (2026-12-02); the plan's phases are in [PLAN.md](../PLAN.md).

## 1. Purpose

FleetMesh began with the last mile: drones, cars, small boats and small planes from hubs on the
San Francisco waterfront. The aim now is most of logistics and passenger transport: middle-mile
semis and drayage, container ships and the port, freighters and airliners, ferries and
robotaxis, as well as the last mile. The question is the same in each: does one person's judgment
over consequential decisions stay meaningful as the number of vehicles they oversee grows, with
automation and AI proposing and a policy routing what reaches them?

This document says what the person supervises in each mode, what changes in the engine to carry
it, where the modes run, and in what order they come.

## 2. What the person supervises, mode by mode

| mode | in the Bay today | who has final authority aboard | what the operations centre decides in a disruption | timescale | human-run baseline |
| --- | --- | --- | --- | --- | --- |
| last mile: drones, robots, vans | FleetMesh's own fleet (harbour-city: 54 vehicles at two sites) | no one aboard: the remote person | hold, reroute, abort, land, ground a platform, recover a downed vehicle | seconds to minutes | Part 108 default 1:1, Wing 1:2 approved, makers' concept 1:20 (evaluation.md section 2) |
| robotaxis | over 600 Waymo vehicles in the Bay (Jun 2025, S) | no one aboard; remote assistance advises, the driving system decides | clear a stopped vehicle, reroute, recover, answer a rider | seconds to minutes | Cruise 1:15 to 1:20 (2023); Waymo at most 1:43 (2026) |
| semis, truckload and LTL | I-880 carries about 9,700 trucks between 7 am and 6 pm, 37% port-related (BAAQMD 2009, S, old) | the driver keeps the safety call | relay or repower after a breakdown, renegotiate appointments, wait or leave at detention, replace an out-of-service driver or truck | minutes to hours | 15 to 50 trucks per dispatcher (vendor and trade claims, S, low); 28 at one carrier (MIT CTL, S, low) |
| autonomous trucks | none yet | no one aboard; remote assistance and a terminal team | clear a stopped truck to resume, swap at a terminal | seconds to minutes | Aurora's target of at least 1:10 (P, as a target) |
| container ships and the port | Port of Oakland: 2.25 million TEU in 2025, about 1,000 calls a year; 2,934 vessel arrivals to the Bay in 2024 (P, high) | the master | speed up or slow steam, skip a port, blank a sailing, sail before loading ends, re-berth; VTS sets entry and departure times in fog | hours to days (VTS: minutes) | no published vessels-per-operator; CMA CGM's three fleet centres watch about 740 ships (S, low); Massterly 1:3 remote (S, medium) |
| ferries | about 300 transits a day, two-thirds of all VTS-tracked transits (Harbor Safety Plan 2025, P) | the master | cancel a sailing, substitute a vessel or buses, hold in fog | minutes to hours | not found |
| freighters and airliners | SFO 54.5 million passengers (2025) and 358,142 t of cargo (FY24/25); OAK with FedEx's regional hub | the pilot in command, with the dispatcher sharing responsibility for the release (14 CFR 121.533, P, high) | delay, cancel, divert, swap an aircraft, call out a reserve crew, accept a deferred defect, protect connections | minutes to hours | 15 to 20 flights airborne per dispatcher, 30 to 45 a shift, strain at 40 to 48 (HFES 2019, P, medium-high); no FAA limit on flights per dispatcher (121.465 limits hours only) |

Four things stand out.

1. **The airline dispatcher is the only quantified human baseline.** It is already "one person,
   many vehicles", with legal joint authority, and it strains at about 45 flights a shift. A
   FleetMesh desk with hundreds of vehicles is far past every human-run baseline found; results
   are reported against that anchor.
2. **Deadlines run from seconds to days.** A robotaxi blocking a junction needs an answer in
   seconds; a ship's port skip can wait hours. One Inbox must order items by time to harm, and
   each mode needs its own deadlines in the policy (the officer's `[officer.deadline_s]` is the
   pattern).
3. **Authority moves.** In every crewed mode the person aboard keeps the final say. Autonomy moves
   that authority to the remote person. That shift is the condition FleetMesh tests, so it has to
   be modelled, not assumed away.
4. **Who is aboard changes the answer.** A drone over the water can fly in a gust an airliner full
   of passengers should divert from, and regulators scale what they accept the same way (Part 23
   certifies by seats; all-cargo carriers are outside the pilots' rest rule). Each movement has a
   class, `cargo_only`, `people_near` or `passengers`, and the class decides what reaches the
   person and what happens if nobody answers ([risk-matrix.md](risk-matrix.md)).

## 3. Crewed and uncrewed

In an uncrewed mode the remote person holds the authority a crew would; that is the model the
engine has now. In a crewed mode the operations centre's order is a request: the master, pilot or
driver may accept it, refuse it or ask for something else. So:

- **A crew stand-in** answers each order to a crewed vehicle, by script (a scenario can make a
  master refuse to sail into fog), with a logged reason. The crew's own decisions are not studied.
- **The engine records whose authority an order rests on**: the person's, a policy's, or the
  crew's acceptance. The authority types already separate agents from people (agents never
  approve); a crew's acceptance is a third kind of consent.
- **Reference answers account for it**: an order the master would refuse is not a right answer
  just because the checks pass.
- **Each decision is tagged with the role it replaces** (dispatcher, maintenance control, crew
  scheduling, VTS-like traffic coordination, remote assistance, remote pilot). Real centres split
  these roles; a one-person desk merges them, and the tags let the evaluation measure what the
  merge costs.

## 4. Where they run

The Bay already holds every mode at real volumes, and tidewater's `bay-region-2026-06` covers it
(Bodega Bay to Monterey Bay, 90 m terrain) beside the finer `golden-gate-2026-06`. The traffic
simulator already flies arrivals and departures at SFO and OAK and moves ships and ferries in the
Bay as other traffic (traffic.md); extending a mode turns some of that traffic into the fleet's own.

Legs that leave the region (a transpacific voyage, an inbound flight, a long-haul load) are not
simulated end to end. They **enter at the region's edge as scheduled arrivals carrying their
lateness**, drawn at real rates: 46.6% of ships on schedule in October 2026, late ships 6.34 days
late on average (Sea-Intelligence, P, high); 0.9 to 2.1% of US flights cancelled, late-arriving
aircraft the largest delay cause (BTS, P, high). A late ship at the edge becomes the port's, the
drayage's and the last mile's problem in turn.

The chain is what makes the modes one network: a container off a ship at Oakland goes by drayage
truck to a warehouse, then by van, robot or drone; a FedEx freighter's cargo at OAK goes the same
way; a ferry's or an airliner's passengers connect to robotaxis. A disruption early in the chain
is a cascade later (disruptions.md, principle 2).

## 5. One desk, and session time against mode time

**One person over every mode is the default** (DECISIONS.md, 2026-12-02). Real centres split the
work by role; FleetMesh starts from the opposite end, one desk over the whole network, because
that is what automation at scale promises and it is the strongest test of the question. The desk
is split only when the load is too much: when the person's load passes the attention budget
(attention-cost.md: utilisation over 0.7, or more than 12 items an hour) or the run misses the
pass marks (evaluation.md section 8.1). A split is then a condition of its own, compared with the
one desk at the same load: passengers apart from cargo first, because it protects the decisions
with people aboard and draws one boundary, then by mode, as real centres do. What a split costs is
measured too: a late ship is the port's, the drayage's and the last mile's problem in turn, and
across desks it becomes a handoff.

A study session is two hours at 1x, and fast forward is refused in any run with people
(FASTFORWARD.md). Ships move over days. So a mixed scenario opens on its event (as the scenarios
do since 2026-11-27): the long-horizon modes enter already under way, and give the person a few
decisions with long deadlines, interleaved with the last mile's many short ones. That mix is
realistic for an operations desk, and it is itself a condition worth measuring: does a ship's
two-hour decision get its share of attention among drone holds that expire in a minute?

## 6. What carries over, and what is new

Carries over unchanged: the decision engine (orders, checks, policy routing, holds), the
hash-chained audit and replay, rules versioning, the watch officer, incidents and plays, the
console's Inbox, the traffic picture, tidewater's conditions, the evaluation.

New for each mode:

- **Order kinds**: delay a departure, divert, swap a vehicle, relay or repower a load, skip a
  port, re-berth, cancel or substitute a sailing, hold at anchorage, protect a connection.
- **Checks**: crew duty and hours of service (14 CFR 121.465 for dispatchers; FMCSA hours for
  drivers), berth and depth with the tide for deep-draft ships (tidewater has the tide), airport
  weather minima, VTS entry times.
- **Vehicles**: stand-ins with performance tables. A trucking or airline desk decides at the
  network level, so a semi is a rover with a truck's speeds and stops, and an airliner a plane
  stand-in flying a schedule. ArduPilot's SITL is for the small autonomous vehicles only.
- **Schedules and networks**: timetables, appointments, connections and transshipment.
- **Value**: the mode's price and delay cost (evaluation.md section 4.3).
- **Disruptions**: the mode's rates (disruptions.md section 4.9).
- **Who is at risk**: the class of each movement, the vehicle's limits the matrix measures threat
  against, and its safe action (risk-matrix.md sections 3 and 4).

## 7. Order of the modes

Passengers come in with each mode, not last (DECISIONS.md, 2026-12-02): nothing here is connected
to anything real, and the juxtaposition of cargo and passengers under the same cause is what the
stages are for. Each stage brings a cargo and a passenger variant of the same medium onto the one
desk:

1. **Prove the method on the last mile** (phase 8, the disruption catalog of phase 15, and the
   risk classes of phase 21), on the fleet that exists. `cargo_only` and `people_near` already
   exist there: a drone over the water against one over a crowd.
2. **The mode framework** (16): one desk over every mode, crewed authority and the crew stand-in,
   per-mode deadlines, edge arrivals with lateness, role tags, value per mode; and the first
   passenger variants on the platforms that exist, a robotaxi on the car and a water taxi on the
   boat.
3. **Road** (17): semis and port drayage, an autonomous truck on the same road, robotaxis and
   buses. Ground physics exists (the cars); the driver is the simplest crew; drayage links the port
   to the last mile.
4. **Water** (18): the port and container ships, and the ferries. Tide and current exist; VTS-like
   coordination; the longest deadlines beside the ferries' short ones.
5. **Air** (19): freighters at OAK and airliners at SFO under the same weather. The dispatcher
   baseline is the best anchored; a desk of 15 to 45 flights can be compared directly with a real
   one.
6. **The whole Bay on one desk** (20): one cause crossing every mode, at real volumes, with the
   desk splits as conditions.

## 8. Open questions

1. Uncrewed airliners and container ships are not on any regulator's horizon (the IMO's MASS code
   is voluntary until about 2032). Results for them are exploratory and labelled so.
2. How much fidelity the crew stand-in needs: a scripted reply, or a model that weighs the order
   (which would make runs less repeatable).
3. Whether the region's edge should also take outbound disruptions (a ship sailing late from
   Oakland delays the next port, outside the run) and count them as value lost.

Settled on 2026-12-02: one person over every mode by default, split when the load is too much
(section 5); passengers with each mode, not last (section 7).
