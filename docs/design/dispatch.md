# Dispatch: parcels, hubs, assignment

Status: design draft, 2026-11-24. Nothing here is built yet.

## 1. Purpose

Something has to decide which vehicle carries which parcel, from which hub, in which order. That
something proposes orders; it never approves them. Dispatch is therefore an agent in the engine's
sense: it holds an `AgentPort`, its proposals pass the same checks as anyone's, and policy routes
them ([delivery-orders.md](delivery-orders.md)).

v1 is a deterministic greedy assigner with energy and wind costs, inside the repository. v2 is an
optional external solver (VROOM or OR-Tools, see [RELATED-PROJECTS.md](../RELATED-PROJECTS.md)) used as
another proposer under the same rules.

## 2. Concepts

**Hub.** A place vehicles start and end, with pads, parcels waiting, charged battery packs and
opening hours.

**Parcel.** A thing to move from a hub (or pickup point) to a drop zone, with a mass, a deadline
and a priority.

**Drop zone.** Defined in [delivery-rules.md](delivery-rules.md), section 10.

**Assignment.** A pairing of one vehicle with one or more parcels in a sequence, with a route,
an estimated time and cost. An assignment becomes orders: `pickup` (if the vehicle is not at the
parcel's origin), then `deliver` for each parcel, then `return_to_hub`.

**Dispatcher.** The agent id `dispatcher`, a deterministic program in the bridge. Further agents
(an LLM planner, an external solver adapter) get their own ids and propose through the same port.

## 3. Data shapes

`sim/dispatch/<scenario>.toml` holds the world the dispatcher knows. Parcels may be listed or
generated from a seeded demand model.

```toml
seed = 7                       # logged; same seed, same parcels

[[hub]]
id = "hub-marina"
lon = -122.4350
lat = 37.8070
pads = 6
packs_charged = 8
charge_s = 2400
swap_s = 120
open = "00:00-24:00"
platforms = ["delivery_drone", "delivery_car"]

[[hub]]
id = "hub-pier"
lon = -122.4100
lat = 37.8090
pads = 4
packs_charged = 4
platforms = ["delivery_boat", "delivery_drone"]

[[parcel]]
id = "p-0001"
from = "hub-marina"
to = "dz-fort-mason-3"
mass_kg = 1.2
ready_s = 0                    # seconds since scenario start
deadline_s = 1800
priority = 2                   # 0 low, 1 normal, 2 high, 3 urgent
class = "general"              # general | fragile | hazmat (v1 refuses hazmat)

[demand]                       # optional generator
rate_per_min = 4
mass_kg = { min = 0.2, max = 4.0 }
priority_mix = [0.6, 0.3, 0.08, 0.02]
zones = ["dz-fort-mason-3", "dz-pier-39-1", "dz-aquatic-2"]
```

Vehicle availability, which the dispatcher reads from the snapshot, is derived, not stored:
`idle_at_hub` (landed, disarmed, pad known, battery known), `loaded` (parcel aboard, not
yet dispatched), `en_route`, `returning`, `unavailable` (fault, navigation untrusted, charging,
reserved by a pending order).

## 4. v1: the greedy assigner

A pure function, `assign(snapshot, params) -> Plan`, in its own module (`dispatch`) with no I/O.
It runs on a schedule (`dispatch.tick_s`, default 10 s of scenario time), and also on an event
(a new parcel, a vehicle becoming idle, an order voided or rejected, a drop zone closed).

**Algorithm.**

1. Open parcels are those `ready` and unassigned. Sort by priority descending, then deadline
   ascending, then id (all stable).
2. For each parcel in that order, build candidates: vehicles available now whose platform serves
   the parcel's origin hub and carries the parcel (payload rule, ignoring the weather derate for
   a cheap first filter), and which are within `dispatch.max_range_frac` (0.7) of range.
3. Cost each candidate with the shared model (`energy::trip_cost`, the same function the energy
   rule calls, wind and current taken from the snapshot's samples):

   ```text
   cost = w_energy * energy_pct
        + w_time * eta_s / 60
        + w_late * max(0, eta_s - slack_s) / 60
        + w_hold * expected_hold_penalty
        + w_idle * battery_wear_pct
   ```

   with first-draft weights `w_energy = 1.0`, `w_time = 0.5`, `w_late = 8.0`, `w_hold = 4.0`,
   `w_idle = 0.2`. `slack_s` is the time to deadline. `expected_hold_penalty` is 1 when a
   dry-run check (the `AgentPort::preview` call) returns any hold outcome, else 0, so the
   assigner prefers options that do not wait for a person when there is a comparable one.
4. Drop candidates for which a preview returns refuse. Keep the refuse reasons for the log.
5. Pick the lowest cost; break ties by vehicle uid. Mark the vehicle and the parcel reserved so
   the next parcel in the loop sees them taken.
6. **Batching** (car and boat only, as drones carry one parcel). After choosing a car or boat for
   a parcel, try adding further open parcels from the same hub whose drop zones lie within
   `dispatch.batch_detour_pct` (30) of the route and whose total mass fits. Insert at the cheapest
   position (cheapest insertion). Stop when no insertion lowers the cost per parcel.
7. If a parcel has no candidate, it stays open with the reasons recorded; the dispatcher raises a
   `dispatch.unassigned` note, never an order.

The result is a `Plan`: a list of assignments, each with vehicle, parcels in order, route, ETA,
cost terms, and the candidates it beat with their costs and rejection reasons.

**From plan to orders.** For each assignment the dispatcher calls `AgentPort::propose` with, in
sequence: `pickup` (skipped when the vehicle is at the origin with the parcel loaded), `deliver`
for each parcel, `return_to_hub`. A rationale is generated from the cost terms: "p-0001 to
dz-fort-mason-3: drone-3, 61% battery, 12 min, 4 m/s headwind adds 6% energy; next best drone-5
cost 41.2". Each order is proposed when the one before it is dispatched, not all at once, so
rejected or voided orders do not leave a chain of dead proposals. A rejected, expired or voided
order triggers a new tick for its parcel.

The engine then checks and routes each proposal as in delivery-orders. If a person holds an order
in the inbox, the dispatcher marks the vehicle reserved until the order ends, and reconsiders at
`dispatch.hold_reassign_s` (default 120 s) if the order is still waiting: it may withdraw its
proposal and assign another vehicle. Withdrawing is the agent's own `withdraw`, logged.

**Rate limit.** At most `dispatch.max_proposals_per_min` (default 60) proposals per minute. This
is a control on the demand the dispatcher can place on the inbox, and a knob for the study (see
[attention-cost.md](attention-cost.md)).

**Hub model.** Pads are a resource: an arriving vehicle takes a pad from `eta - 30 s` until it is
swapped or sent out. Packs: `swap_battery` takes one charged pack and returns a spent one to the
charging queue, which refills at `charge_s`. The dispatcher plans a `swap_battery` for any vehicle
returning below `dispatch.swap_below_pct` (default 45) when it will be needed for the next parcel.
All hub state is part of the snapshot and is logged with each plan.

**Re-dispatch triggers.** A vehicle faults or goes untrusted on navigation; a drop zone closes
or its confirmation is rejected; the keep-out monitor holds a vehicle for a restriction; weather
moves the energy cost enough that the rule would now hold (the dispatcher uses preview for this
before each tick, so it learns from the rules without knowing them).

**Payload room (as built 2026-11-25).** The assigner is offered, for each parcel, only the free
vehicles that carry it inside the payload rule's hold band as the wind is now: each platform's
limit derated in the strongest fresh gust exactly as the payload rule derates it
(`delivery_rules::effective_payload`, `payload_gust`), times `payload.hold_frac` (0.9), and whose
platform reaches the parcel's drop zone (no car to a dock, no boat to a kerb). Each group of
parcels with the same vehicles is its own plan, the smallest groups first. A parcel near a drone's
limit therefore goes by a plane or a car, or waits for a calmer gust; it is never given to a drone
whose payload check would hold it for a person (`PAYLOAD_NEAR_MAX`). When no free vehicle at the
parcel's hub has room but one at another base of the same site does (a site groups bases that work
together at one place, fleet-organisation.md section 2), the parcel is carried across the site to
that base (a `transfer` delivery event): harbour-city's Marina parcels near a drone's limit go by
a car from the Marina kerb when the planes are out. A parcel no vehicle of its site could carry
within the margin now (whatever they are doing) waits at its hub, logged once (a `wait` event,
`PAYLOAD_NO_ROOM`), and after `NO_ROOM_ISSUE_S` (600 s) the person is told once per parcel by an
issue alert (`parcel_no_vehicle`): what it is, why nothing carries it, that automation keeps it and
gives it to the first vehicle with room; never a pickup to approve. No payload threshold changed.
Before this, a parcel no free vehicle carried with room was offered to all, a drone took it, and
its pickup waited in the inbox (in a live harbour-city run 18 of 29 inbox items were such pickups).

**Stands and pads (rules 5).** A vehicle at its home base parks on its own stand (where it was
launched) and lands there again; at another hub the dispatcher gives it a free visitor pad (the
hub's point, else a ring of pads round it clear of the stands, the vehicles on the ground and the
returns bound there). A pickup by a vehicle on its hub's stands names its own position: it loads
where it stands. The return and the pickup carry the point (`at`), which the order rule checks lies
within the hub's radius (delivery-rules.md section 8.2). Before rules 5 every return landed on the
hub's point, on top of the vehicles already there, and a vehicle beyond the hub's radius flew to
that point to load and hovered there at cruise height while its delivery waited.

**Waiting, not trying (rules 5).** A dispatcher's order that the hub sequences (`SEP_HUB_ZONE`,
`SEP_MARGINAL`), that is refused only because another of the fleet's vehicles' route is in the way
(`SEP_ROUTE_CONFLICT`, whose fix is a short delay), or, for a return, that is held for anything
automation waits out, waits: its dry run says so, the vehicle stays where it is, and it is tried
every `hold_retry_s`. It is never sent to the inbox for it and a refusal of that kind costs the
parcel no try; a wait longer than `hold_retry_max_s` is an issue alert (`fleet_conflict`,
`return_held`) while automation goes on waiting.

**Why a parcel failed.** Every attempt at a parcel that falls short is kept on its record: the
stage (`pickup`, `deliver`, `look`, `return`), how its order ended (`rejected`, `failed`,
`expired`, `voided`, `aborted`, `kept`), the refusing or holding checks' reason codes, their words
or the task layer's failed step, the vehicle, the order and when. A parcel that fails carries the
end that made automation give it up (`failure`), and `GET /api/parcels` serves both (`failure`, and
the last six attempts' `ends`); the `parcel` delivery event of a failure carries it as `reason`,
and the console's Parcels panel shows it on the failed parcel's card. Display and diagnostics only:
no decision reads it.

**Home bases (rules 4).** Every vehicle belongs to a home base, the hub it returns to
([fleet-organisation.md](fleet-organisation.md)). From rules 4 (`HOME_BASE_SINCE`) the assigner
costs a trip's way back to the candidate's home base (or to the hub nearest the zone when the
battery would not cover the way home), so a vehicle based where the parcel waits wins over a
visitor; the dispatcher sends a vehicle home after a delivery (the nearest hub only when the way
home would not go at once), and sends a visitor idle for 60 s at another hub home. Before rules 4
the way back, and the return, went to the hub nearest the vehicle.

**One arrival at a drop zone at a time (2026-12-04, bd fleetmesh-fzi).** The first measured runs
had two drones loaded in one second for one zone leave their hub side by side and come down on the
zone metres apart. Each plan now offers one parcel per drop zone, the first in the assigner's own
order (priority, then due time, then id); the others wait for a later plan, logged once each (a
`wait` event, `DZ_IN_USE`). A parcel offered while another delivery is bound for its zone is loaded
and its delivery waits at its hub (the separation rule from rules 15 refuses the meeting at the
zone, a delay its fix, which the dispatcher waits out: no try), as an arrival waits its turn at a
hub. The fleet's routes are also the fleet's at once when an order is dispatched (they were read
once a step, so a second delivery checked in the same step did not see the first's route). Bridge
behaviour: what each plan is given is logged with it, and replay re-runs the assigner on it.

**A trip's margin in the assigner (rules 15, `ASSIGN_MARGIN_SINCE`, bd fleetmesh-7ad).** A vehicle
is offered a parcel only when its battery covers the trip with the margin the energy rule asks
(`delivery_rules::battery_covers`: the trip's energy grown by `energy.wind_margin`, and the reserve
plus `energy.hold_band_pct`), as the payload room above copies the payload rule. Before, the
assigner asked only energy plus reserve, so a drone given a parcel was refused
`ENERGY_INSUFFICIENT` by the delivery's own checks a second after it loaded (five of sixteen failed
parcels in a silent harbour-city hour).

**Home for a pack, not a try (2026-12-04, bd fleetmesh-7ad).** When a loaded vehicle's battery no
longer covers its delivery (the dry run answers `ENERGY_INSUFFICIENT` or `ENERGY_MARGIN_THIN`) and
a fresh pack would (a pack at `FRESH_PACK_PCT`, 95%), the dispatcher does not propose the delivery
to be refused: on the ground at a hub the parcel comes off there at once, ready for another vehicle,
and the vehicle is given a battery swap; in the air the vehicle comes home with it, and the parcel
is offered again as soon as it is back. A delivery held for a person whose vehicle waits in the air
is watched every `hold_retry_s` and withdrawn for the same once its margin goes, and a delivery the
checks refuse for energy goes the same way. None of these counts as a try (a `TryEnd` of `pack`,
at most `PACK_RETURNS_MAX`, 3, per parcel); a parcel left unassigned for `ENERGY_INSUFFICIENT`
asks the fullest free vehicle at its hub that could carry it for a swap. Before, an energy refusal
after a wait in the air failed the parcel at once. Bridge behaviour, not a rule.

**Departures, and one of ours stopped ahead (2026-12-04, bd fleetmesh-sff).** Rules 16 lets a hub
launch a drone once the one before it has climbed clear (delivery-rules.md section 8.2), and the
first runs under it showed four gaps in what the separation rule is given, each closed in the
bridge (no rule, outcome or policy key changed; each issues ordinary orders, decided as any is):

- *The fleet's routes are the ways flown.* An order the engine routed round land, a no-go area or
  one of ours holding (its transit waypoints, `via`) is among the fleet's routes with those
  waypoints first, and a vehicle's way ahead keeps the next point it has not reached. Before, a
  drone sent round one of ours holding by the Pier 39 hub was taken to fly straight, and one sent
  15 s after it on nearly the same way caught it up (5 m apart).
- *Orders that go on at their deadline go one at a time.* Rules 12's `ask_go` orders due together
  are each checked on the world as it is once the one before has gone (its route the fleet's at
  once, as any dispatched order's is). Before, all were checked on one world: two held through
  wind-event's gusts for one drop zone went on in the same second, neither seeing the other, and
  met over the zone.
- *A watch for one of ours stopped ahead.* Every 2 s, one of ours under way on a delivery or a
  return whose way ahead (within the traffic horizon, 60 s) comes within the air minimum of another
  of ours that has stopped in the air since the order was decided (held for other traffic, the
  weather, a person or this watch), at the heights it flies at, is held where it is too (a `fleet`
  delivery event) and its order is proposed again after `hold_retry_s`: the separation rule then
  routes it round the one holding (rules 13) or waits it out. Not for one holding within a hub's
  zone (the hub sequences it), nor for a vehicle over a hub's stands, nor for a way that leaves the
  one holding. An order's route was checked against the fleet when it was sent and never again: in
  harbour-city a drone flew into one held for an aircraft 48 s before (3 m apart).
- *The look before departure is on the ground.* A loaded vehicle looks at its zone before it leaves
  its hub only while it is on the ground there; one in the air near the hub (held there by the
  watch) is under way: it looks over the zone, and a weather refusal brings it home. Before, any
  vehicle within a hub's catchment was "at the hub", and one held in the air over its stand kept its
  parcel "at the hub" and hovered there for the rest of the run, in every departure's way.

Headless runs also start a vehicle a parcel is aboard (the dispatch file's `aboard`) in the air on
its way, as `sim/swarm.py` starts it for the live stack (`scripts/scenario_spec.py`); before, the
sixteen of wind-event started on their stands and queued to leave the hub.

**Arrival holds (rules 17, 2026-12-05, bd fleetmesh-sff).** Before rules 17 an aircraft whose
return (or delivery to its hub's own pad) waited for the hub's sequencing hovered wherever its
last order left it: over a drop zone, on its way, or over the hub's stands in the departures' way.
From rules 17 (`PAD_COLUMN_SINCE`) the dispatcher holds it explicitly (`arrival_hold`):

- *Where.* A multirotor farther from the hub than its holding ring (delivery-rules.md section 8.2)
  is sent to the nearest of the hub's holding positions no other holder has, of the three nearest,
  whose `hold` would go at once (a dry run; the order is decided as any, its way separated), and
  none within 200 m (`ORBIT_CLEAR_M`: the delivery plane's 120 m loiter radius and the air
  minimum's marginal band) of one of ours orbiting near the layer's height (a fixed wing waiting
  has no route, and the separation rule takes one with no route as flying straight on); it climbs
  there into the holding layer. One already inside the ring, or with no such position, holds where
  it is (its wait as before rules 17); the start event says what each position tried got
  (`tried`: its checks' codes). A fixed wing orbits where it is: it cannot
  hover on a point, and the layer over its 120 m cruise is above the ceiling. Every hold is logged
  (`hold` delivery events: `phase` start with the hub, how, where, the battery, how many are
  queued ahead of it and the wait it can expect; priority; end with how long it held).
- *In what order.* Its place is rules 14's queue, by since when its return has waited (first come,
  first served). A holder whose battery would not last the wait it can expect is put first: the
  wait is `HOLD_TURN_S` (30 s, a first-draft planning figure for the time an arrival's way in and a
  departure's climb-out keep the hub's zone) for each queued before it and one for its own, the
  draw its platform's cruise draw (a pack lasts `endurance_h` at it; a hovering stand-in draws 0.85
  of it), above its reserve and its way in (to its stand at its cruise speed, down at 1.5 m/s,
  ArduCopter's `WPNAV_SPEED_DN`). Short of one more turn the person is told (a `hold_energy`
  issue, once a hold): automation has put it first, and the person may order it to a pad
  elsewhere. Nothing is decided for the person and nothing is silent.
- *When it ends.* As its return or delivery goes (logged "its return goes"), or when its job ends
  or moves on otherwise (a person's order, a failsafe, the parcel given up: "it no longer waits
  for the hub").

**An aircraft short of energy (rules 18, 2026-12-05, bd fleetmesh-pv9).** Under rules 17 a holder
put first still waited behind every departure (each one's stand lies by its way in), and the
measure of "would not last" was a straight line at cruise. In wind-event the drones in the air with
the previous watch's parcels, their deliveries held back by a person's ground stop, hovered the
whole stop (eighteen minutes, from about 90% to 18%), came home when it lifted under their reserve,
held behind the released departures and one ran empty in every run with the stop. From rules 18
(`ENERGY_PRIORITY_SINCE`), with three policy figures (`[rules.delivery.hub]`, schema 8):

- *Energy by the engine's model.* A holder's spare is its battery less its reserve and its way in,
  the way costed as the energy rule costs any leg (`delivery_rules::way_energy`: its cruise through
  the wind, its draw grown by the parcel aboard, the descent at 1.5 m/s), grown by the rule's wind
  margin; it lasts spare / hover draw (a hover charged as cruise). Its wait is `turn_s` (30 s) for
  each place ahead and one for its own.
- *Energy first, early.* Once the spare would not last the wait and `energy_lead_s` (120 s) more,
  the holder is **energy first** (logged once, `priority` with `energy_first`): its place in the
  queue carries when its spare runs out (`energy_short_at`), the separation rule puts it before
  every other place, the one short soonest first, and a departure from the hub's stands that would
  meet its way in waits on its stand (delivery-rules.md section 8.2). Short of one turn the person
  is told, as before.
- *Divert when first is not enough.* A return energy first whose spare would not last even its
  turn among those first and one more is diverted: the nearest open hub other than its own, among
  those our aircraft are based at, whose return to a free visitor pad there would go at once (a dry
  run: its energy check passing), of the three nearest (logged `divert` with what each tried; its
  hold ends "it diverts to ..."; at that hub it is a visitor, which gets a pack and goes home as any
  does). None goes: it stays first, said once (`no_divert`). A drop zone is no divert: the task
  layer's `land_now` lands where the vehicle is, not at a named site, so a pad zone would need an
  order that flies there and lands, which does not exist yet.
- *A play holding back a delivery in the air.* A delivery a play holds back whose vehicle is in the
  air (the stop withdrew its held order) is watched as one held for a person is (bd
  fleetmesh-7ad): once its battery no longer covers the delivery with margin it comes home with its
  parcel for a fresh pack, not a try, while the way home is still well covered.
- *Release after a stop.* When a ground stop at a hub ends, or a departure the weather held there
  as a whole (`WX_GUST_LIMIT`, `WX_WIND_LIMIT`, `WX_VISIBILITY`, `WX_PRECIP`) goes again, the hub
  brings its waiting returns in first for `release_s` (300 s): every holder there is energy first,
  the one short soonest first, so the departures released at once wait where they meet those
  returns' ways in. Logged (`release` delivery events, start and end).

**Commitments (rules 22, 2026-12-05, `COMMITMENTS_SINCE`; decision-stakes.md steps 3 and 5).** A
parcel's job carries a commitment from its class in the price list (delivery-orders.md section 13):
a same-hour delivery's lateness credit, a connection's cut-off (the value void past it, a rebooking
charged), a booked window's end (refunded 60 s late), a medical parcel's deadline. Until rules 22
the price list was measurement only and the dispatcher placed parcels by priority, then due time,
then id. From rules 22 the dispatcher knows the stakes, and only the order things are done in
changes; every fit, margin and check is as before, so nothing goes where it would not have gone:

- *The assigner's order.* Each open parcel whose class has a cut-off carries it and its stake (its
  price and the class's charge for a miss) in the assigner's input (`OpenParcel::cutoff`,
  `stake_usd`, logged with the plan; replay re-runs the assigner on them). After the priority 3
  parcels (first, as before), the parcels within the commitment horizon of a cut-off not yet
  passed come first, nearest it first and the larger stake on a tie; then the rest as before. The
  horizon is `[dispatch] commit_horizon_s`, else `COMMIT_HORIZON_S` (900 s, a first-draft planning
  figure: about two drone trips of the scenarios' few kilometres). A cut-off already passed gives
  no precedence: there is nothing left to save but the lateness credit. The one arrival a plan
  offers each drop zone goes in the same order.
- *The hub's next departure.* The deliveries the dispatcher tries again in one step are tried
  nearest cut-off first (a medical parcel before them, then by vehicle as before), so when the
  hub's sequencing lets one go, it is the one with the most at stake.
- *A departure waits its turn before a person is asked (bd fleetmesh-zn2).* A loaded vehicle on its
  hub's stands whose delivery is held both for the hub's sequencing (`SEP_HUB_ZONE`,
  `SEP_MARGINAL`) and for a person (a thin energy margin, the gust at the zone, visibility) waits
  its turn as any sequenced departure does, and the person is asked once the hub lets it go. Under
  rules 19 the order went to the Inbox at once; its approval clock ran while it waited behind the
  returns put first for their energy, and in the silent arms such orders expired (failed parcels
  rose from 8.7 to 10.0 a run at one site under rules 18).
- *What waiting costs, shown.* A held order's card (`/api/inbox`, MCP `get_inbox`) carries `stake`:
  the parcel's class and commitment, the minutes to its due time or cut-off, its price and what
  lateness and a miss cost; `get_parcels` gives the same for every parcel (`job`). A view: nothing
  decides by it.

**The demand drawn (2026-12-06).** The consumer scenarios drew no medical emergencies
(`priority_mix`'s last share 0) and no connections (`[demand.commitments] connection` share 0):
neither share had a source, and they drove the harm tier and the largest penalties in every run
whatever the scenario was about. A medical parcel or a connection appears as a set piece
(`[[parcel]]`) in a scenario whose brief is about it, and the brief says so (fault-fog,
fault-gnss-degraded, fault-hub-outage, fault-restriction). Later the same day the measured hour
(harbour-city, and harbour-city-day and harbour-city-marine-layer, which read its dispatch) draws
them again at stated judgements, so the urgent-parcel rules and the service harm are exercised: 2%
emergency medical (range 0.5 to 5%) and 5% connections (range 2 to 10%), at a demand halved to a
real site's busiest, so that they are a few parcels an hour, not the largest line of every run. From rules 25 an order arriving at a hub
under a ground stop, the weather past a hard limit or a closure is declined at intake (incidents.md
section 7): a lost sale with its reason, no job and no commitment; one a divert covers is taken.

### Merchants and a base's couriers (rules 33)

A scenario may say who makes the orders and who else can carry them (the first is
sim/scenarios/wing-doordash).

- `[[merchant]]` (id, name, `prep_s = [low, high]`, `carry_s`, `weight`, optional `hubs` and
  `backlog = [[at_s, duration_s, factor]]`): each generated order is placed with one of the
  merchants serving its base, drawn by weight from a stream of its own (so a scenario without
  merchants draws the same orders as before). The order is placed when the generator says, is
  prepared for a time drawn between the two (times a backlog's factor while one stands) and is
  walked to the base in `carry_s`; `ready_s` is the sum, and the due time runs from the placing, so
  a slow kitchen eats the promise. An `order` event says so when it is placed. A courier collects
  at the counter: `carry_s` is not added for a base that is a courier base.
- `[couriers] bases = { "<base>" = "<courier base>" }` names the base whose vehicles (cars with a
  driver, the `dasher` platform) take what the first cannot. `ground_only = [zones]` lists drop
  points with no spot an aircraft may use; `auto_after_s` lets automation hand over by itself.
- At intake the order goes to the couriers, with the reason, when its drop point is ground-only
  (`address`), it is heavier than the base's vehicles carry with room (`payload`), or the base is
  out, under a ground stop or past a hard weather limit (`outage`, `ground_stop`, `weather`). A
  closure by a person still declines.
- After intake, with `auto_after_s`: an order with no vehicle after that long (`waited`), one
  aboard a vehicle that has waited that long without leaving, or at once if the base cannot fly
  (`held`, or the refusal's reason), one that came back (`returned`) and one whose vehicle's tries
  were given up on (`given_up`).
- A person's hand-over (a `parcel_at_risk` card's courier, a divert to couriers) goes the same way.

The hand-over moves the parcel to the courier base, ready after the policy's `[couriers]
pickup_s`; from there it is an ordinary parcel that base's vehicles are assigned, checked and sent
with like any other, and it is charged the courier's fee (sim/costs.toml `[courier]`). What this
does not model: the marketplace's own choice of mode before the order reaches the site (price,
the customer's choice of "drone" at checkout), an order split over two aircraft, a courier
declining an offer, and couriers arriving and leaving through the hour.

What it does not do: it does not decline or defer a parcel because its commitment is already lost,
it does not move a vehicle from one hub to another for a cut-off, and it does not weigh a stake
against a risk; a person or the officer weighs that on the card.


### An aircraft that lives on a pad (rules 34)

A platform may say in the catalog (sim/platforms.toml) how it loads, delivers and charges; the
first are `wing_drone` and `wing_drone_large`, each figure with its source beside it.

- `load_alt_m`, `load_hover_s`: a delivery it starts from the ground takes off to that height and
  holds there that long while the order is hung on its line, then climbs away. The hover is part
  of the delivery's mission, not of the pickup, so an order held for a person keeps the aircraft
  on its pad.
- `cruise_agl_m`: its missions fly at that height above its base (the task layer's default for a
  multirotor otherwise).
- `terrain_follow` (rules 35, `TERRAIN_FOLLOW_SINCE`): every height above is above the ground
  under the aircraft, not above its base. Its missions go out in the terrain frame and its
  autopilot follows the ground (ArduPilot's `TERRAIN_ENABLE`; the platform's `standin_params` turn
  the stand-in's on); it climbs to its cruise height where it is before it moves off.
- `drop_alt_m`, `drop_hover_s`: at the drop point it goes down to that height (10 m otherwise)
  and holds that long while the line lowers the order, after the drop-time look where there is
  one, before it lets go.
- `tether_m`, `tether_refit_s` (rules 36, `TETHER_SINCE`): it delivers with a winch on a line
  that long. The task layer has the winch deliver (MAV_CMD_DO_WINCH, WINCH_DELIVER) from the
  hover, after the drop-time look where there is one, and the order counts as let go only when the
  hook has let go on the ground. A line that did not get it down (the hover higher than the line
  is long, no line) fails the op `order not lowered`, and the order comes home as one whose drop
  zone did not look clear does (the code `ORDER_NOT_LOWERED`). An aircraft whose winch says its
  line is gone (WINCH_STATUS, and its words for why) is raised `line_lost`, comes home, and is
  given no order until `tether_refit_s` after it is on the ground at a base, when the bridge tells
  it a line is loaded (WINCH_LOAD_LINE). During its loading hover the hook goes down to the
  person at the pad and back (WINCH_LOAD_PAYLOAD).
- `pad_charge_s`: it charges whenever it stands disarmed at a base that has power, a flat pack
  full in that time. The bridge tells it each dispatch step (and tells it the charger is off when
  the base loses power); a `hub` event says when one begins to charge and with what. It is never
  given a pack swap and is not kept from work under the swap threshold: the energy rule says
  whether what it holds covers an order, so a scenario sets `[rules.delivery.energy] drop_hover_s`
  to the two hovers together.

The bridge hands the task layer each vehicle's entry with its order (`NEST_AIRCRAFT_SINCE`); the
engine's checks are unchanged. An aircraft that says a motor failed and lands under control
("Motor failure: ...") is `landed_away` with the cause `motor`: its card offers the recovery crew
only, and the dispatcher gives it nothing until it says the failure is cleared.

## 5. What is deterministic and logged

`assign` is deterministic: all sorting is stable, ties break by id, no randomness, no wall clock,
no hash-map iteration. Parcel generation uses a seeded PRNG (ChaCha) whose seed and stream
position are logged.

Logged, so replay re-derives the plan (under the rules the log was made under: from rules 4 each
candidate in `input.vehicles` names its `home` base):

```jsonc
{"type": "dispatch.plan", "t": 1796132410000, "tick": 142,
 "input_sha256": "...",              // hash of the logged snapshot slice the assigner read
 "params": {"w_energy": 1.0, "w_time": 0.5, "w_late": 8.0, "w_hold": 4.0, "w_idle": 0.2},
 "assignments": [
   {"vehicle": "drone-3", "parcels": ["p-0001"], "eta_s": 702, "cost": 38.1,
    "terms": {"energy_pct": 24.3, "time": 5.9, "late": 0.0, "hold": 0.0, "wear": 0.0},
    "beat": [{"vehicle": "drone-5", "cost": 41.2}], "rejected": [{"vehicle": "drone-7", "reason": "PAYLOAD_OVER_DERATED"}]}],
 "unassigned": [{"parcel": "p-0003", "reasons": ["no idle vehicle with range"]}]}
```

The snapshot slice is logged once per tick (or by hash with a reference to the earlier event that
holds it) so that replay can re-run `assign` and compare. The proposals the dispatcher then makes
are ordinary `intent.created` events; replay checks that each corresponds to an assignment in the
logged plan with the same vehicle, parcel and route (agent text is not compared).

Preview calls inside `assign` read the same engine rules as real checks. They are logged in the
plan as the outcomes they returned, since replay cannot call the engine with a hypothetical world;
replay instead re-runs the rules on the logged snapshot.

The operator's later decision on an order is not in the plan and is not recomputed.

## 6. v2: external solver

An adapter in the bridge builds a routing problem from the snapshot, sends it to a solver, reads
back routes, and turns them into candidate assignments. The adapter is an agent with its own id
(`solver-vroom`, `solver-ortools`). Its output is a set of proposals subject to the same rules and
policy as any other. Nothing about the solver is trusted: a solution that breaks a rule is refused
by the engine, and the adapter logs the refusals.

**Problem mapping (VROOM).** VROOM's JSON has `vehicles`, `jobs` or `shipments`, and optional custom
`matrices`.

- Each idle vehicle becomes a `vehicle` with `start` and `end` at its hub, a `capacity` of
  `[payload_kg * 10]` (VROOM wants integers), `skills` for its platform id, a `time_window` from now
  to the end of the planning horizon, and `max_travel_time` set to a conservative endurance
  (endurance seconds times `(1 - reserve)`).
- Each parcel becomes a `shipment`: a pickup step at the origin and a delivery step at the drop
  zone, with `amount`, `priority` (0 to 100), `skills` listing the platforms that may serve it, and
  the delivery's `time_windows`.
- The cost matrix is ours, not the road network's: for each platform profile, a duration matrix and
  a cost matrix between all stops from `energy::trip_cost` with the current wind and current. VROOM
  accepts custom matrices per profile, so the solver sees wind and energy even though it is not
  drone-aware.
- Forbidden legs (through a no-go area, beyond range) get a very large cost.

**OR-Tools.** The same mapping in a Python sidecar using the routing library: capacity and time
dimensions, a disjunction penalty per parcel for dropping it, and per-vehicle arc costs from the
matrices. It is more flexible (energy as its own dimension, reserve as a cumul bound) and more
work.

**Determinism and replay.** A solver run is not part of the deterministic core. The adapter logs
the request (hash and body) and the full response (`dispatch.solver` event) before it proposes
anything. Replay does not run the solver. It checks that the proposals match the logged response
and that each proposal's checks re-derive on the logged snapshot. Where the solver supports a
fixed seed and a solution limit rather than a time limit, set them, so reruns are identical, but
do not depend on it.

**Where v2 helps.** Many parcels and many hubs (hundreds of parcels, batching on the car and the
boat), where cheapest-insertion greedy is visibly worse. For drones, one parcel per sortie, greedy
is probably close to optimal; the benefit shows up in the cars and boats. Run both on the same
generated demand and compare cost and lateness; that comparison is one of the first eval tasks.

## 7. Policy knobs and first-draft defaults

```toml
[dispatch]
tick_s = 10
max_range_frac = 0.7
batch_detour_pct = 30
swap_below_pct = 45
hold_reassign_s = 120
max_proposals_per_min = 60
weights = { energy = 1.0, time = 0.5, late = 8.0, hold = 4.0, idle = 0.2 }
solver = "greedy"              # greedy | vroom | ortools
```

All logged in `run.started`. The dispatcher's agent id and the solver ids are fixed names on the
agent roster.

## 8. Tests to write

- Greedy: one parcel, one vehicle; nearest by cost wins; ties by uid; priority ordering; deadline
  ordering; reservation stops a vehicle being chosen twice in a tick.
- Wind: a strong headwind changes the winner between two vehicles in a constructed case.
- Payload and platform filter: heavy parcel never goes to a drone; hazmat unassigned.
- Batching: car picks up three parcels along a route; detour bound respected; mass bound respected.
- Hub: pad contention, pack stock, swap plan below threshold.
- Plan to orders: orders are proposed in sequence; a rejected order triggers a re-tick; withdrawn
  proposal on `hold_reassign_s`.
- Rate limit.
- Replay: re-running `assign` on the logged snapshot gives the logged plan byte for byte; a
  tampered plan is reported.
- Solver adapter (v2): problem JSON for a golden snapshot; a canned VROOM response becomes proposals;
  a response that breaks a rule gets those proposals refused and logged.
- Agents never approve: the dispatcher's port has no approve method (type test).
- Scale: 1,000 vehicles and 2,000 parcels assigned in under `dispatch.tick_s`.

## 9. Open questions

1. Where does demand come from for studies: scripted lists, a seeded generator, or replay of a real
   delivery trace? The draft supports the first two.
2. Should the dispatcher chain `pickup`, `deliver` and `return_to_hub` as one group order so a
   person approves a delivery, not three orders? The engine already has group orders (one approval
   covering member orders). It would cut inbox load, and it also changes what is being measured.
3. Is `w_hold` (prefer options that do not need a person) legitimate? It makes the dispatcher steer
   around the inbox, which shrinks the attention load and also hides marginal calls from people.
   Make it a switch and say so in any result that uses it.
4. Hub pack logistics may be too detailed for v1; a simple "swap takes 120 s, always available" is an
   alternative.
5. Multi-hub rebalancing (moving idle vehicles between hubs) is not in v1.
6. VROOM or OR-Tools first? VROOM is a service with a small JSON interface and licence-compatible
   as a separate process; OR-Tools handles energy as a dimension natively. Start with VROOM.
