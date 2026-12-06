# Incidents and plays: one decision for a pattern

Status: rules 8 (`PLAYS_SINCE`), 2026-11-27; a ground stop that recalls, rules 9
(`GROUND_STOP_RECALL_SINCE`), 2026-12-02. Drafted after a wind-event run where one cause (gusts
over the drones' soft limit) produced about six identical decisions a minute, each with the same
obvious answer, and every order turned down came back a few minutes later: whoever decided, the
person or the watch officer, was knocking the same item down again and again. The officer's own
notes said "Same wind incident as #1" on every one.

## 1. What other fields do

- **Process alarm management** (ISA-18.2): more than about ten alarms in ten minutes is a flood;
  the system shows the alarm that started it (first-out) and suppresses the ones its state makes
  expected (state-based alarming).
- **Air traffic flow management**: weather at an airport becomes one ground stop or ground delay
  programme over every flight in its scope, with an update time when it is looked at again.
- **Supervisory control of many vehicles** (Miller and Parasuraman's Playbook): the operator calls
  a play, a goal with the limits within which automation carries it out, instead of directing
  each vehicle; workload and reaction times fell against item-by-item control.
- **IT incident tools**: alerts that match by content and arrive together become one incident.

## 2. Incidents (the bridge, display)

An incident is the items in the Inbox that share a cause at one place: the held orders and alerts
of one hub whose reasons are all of one family (weather: `WX_*`, `DZ_GUST_AT_ZONE`, the payload
derate; traffic: `SEP_TRAFFIC_*`, `SEP_SHIP_*`; navigation: `NAV_*`; link; energy; drop zone;
airspace). Three or more open items make one. An item whose reasons span families is never in
one: it stands on its own, and an incident lists the items at its hub that are not part of it
("1 held item here is not about the wind"), so grouping never hides the odd one out. Our own
fleet's spacing (`SEP_HUB_ZONE`, `SEP_MARGINAL`, `SEP_ROUTE_CONFLICT`: the hub's sequencing and
our own routes crossing, which the automation waits out) rides along with another family
(2026-12-05): a delivery held for the gust at its zone and the hub's sequencing is the gust's,
since a play for the gust answers it and the spacing is kept either way. On its own it is its own
family; other traffic, navigation and the rest never ride along. In wind-event, half the gust's
holds also carried the hub's sequencing and stood apart as odd ones out, so the person saw a
pattern card with a few items and a dozen single cards of the same cause.

An item whose reasons span families has as its cause the whole set of them (2026-12-05; from rules 23, `TURN_DOWN_SPACING_SINCE`: under older rules it is in no pattern), named in
order: "traffic and weather". It is still never in an incident of one of those families, and an
incident of one of them still lists it among the items of another cause; but three items of the
same whole set at one hub are an incident of their own. In harbour-city the boats of the Pier 39
dock are offered again together every six to twelve minutes and held each time for the current and
a ship's closest approach: three single cards a time, about seven an hour in the officer-demo
batch, which are now one pattern card a time. The id and the console's title carry the set
("traffic and weather@hub-pier-dock", "Traffic and weather at Pier 39 dock"). A ground stop can
answer it as it can any pattern, and the officer may recommend one, but it does not end with the
wind (the wind's lift is the weather family's), so the person lifts it. The careful script adopts
plays for weather patterns only, so in the measured runs its items reach it each with the officer's
one line naming the pattern.

An incident has the hub's measure of its cause where there is one (the gust against the
strictest limits of the platforms based there, and how it moved over the last minute) and offers
the plays that fit it. It is a view: deterministic from the Inbox and the fleet view, never
logged, so replay is unaffected by it.

## 3. Plays (the engine, rules 8)

A play is a person's standing decision for a pattern: a scope (a hub), what it does, an end and the
exceptions it leaves to the person. Only a person adopts one (`play.adopted`, with their session
under credentials); agents and the watch officer may recommend one. The engine holds the plays in
force, fills them into each decision's inputs (`plays`), and routes by them; replay tracks
`play.adopted` and `play.ended`, checks that each decision read exactly the plays in force, and
re-derives each routing from them.

- **Ground stop** (`ground_stop`): no agent's pickup or delivery leaves the hub without a person.
  The policy routes such an order to a person (`(ground stop)`); the dispatcher proposes none, and
  withdraws its own that wait for a person. Under rules 8 its vehicles in the air carry on.
- **A ground stop that recalls** (rules 9, `recall`, logged with the play): its vehicles in the air
  come home as well. The dispatcher sends each vehicle on a delivery that left the hub back to its
  base with the parcel aboard, by a return decided as any return is (its newer order supersedes
  the delivery; one still waiting for a person is withdrawn first), and offers each parcel again
  once the play lets it go, not counted as a try. A parcel the play excepts carries on; one already
  let go is counted delivered. The console's ground stop recalls; `GET /api/plays` says how many
  it brought home and how many are still on their way.
- **Within limits** (`limits`): an order held only for the codes the play names (soft-band codes
  the policy lets a play answer, `[plays] codes`), whose trip, parcel and battery are within its
  limits, goes as the person decided (`(play)`); one outside them waits for a person as before.
  The dispatcher proposes only trips within the limits. From rules 27 (`PATTERN_LIMITS_SINCE`,
  2026-12-06) it answers the pattern that led to it: the orders of the pattern already waiting
  for a person when it is adopted are withdrawn for the play (not as a try) and go again under
  it, and an order held for the play's codes and for other traffic or our own spacing waits
  those out as automation does and then goes under the play. `[plays] codes` names every
  marginal condition (the wind, the gust, the gust at a drop zone, visibility, rain, a boat's
  current); visibility only while `[plays] visibility_as_group` is on (disruptions.md 8.7).
  Until then a limits play sent new orders only, so the 300 marginal-visibility holds an hour at
  4 sites reached the person whatever they adopted.
- **Exceptions**: a parcel at or above the play's `except_priority` is outside the play: its
  order is decided as if there were none, so an urgent parcel still asks the person.
- **End**: a play ends when its condition clears (the bridge: the hub's gust under the soft limit
  for five minutes, logged as `play.ended` with why), when the person lifts it, or at its
  `until_t` (at most `[plays] max_s`), which the engine enforces and replay checks. From rules 27
  a play may end by the pattern's own codes (`lift: "codes"` with the codes): once each of those
  conditions has been inside its soft limit for five minutes, as the weather rule reads it (the
  worst fresh sample of the feed, not the hub's own point). A ground stop for fog so
  ends when the fog does; the scripts' ground stop for a visibility or payload pattern used to lift
  with the wind, five minutes after it began.

## 4. The officer (rules 7 unchanged)

The officer sees incidents in its update and may recommend a play for one (`recommend_play`): the
incident's card leads with it, the person adopts it or not. Orders a play sends need no verdict;
what a play leaves (its exceptions, the odd ones out) the officer triages as before. Since
2026-12-05 an incident also lists the officer's own open items of it (`waiting`), and a wake
answers the pattern first: one recommendation, the items of it escalated with a line naming the
pattern and the play, the odd ones out on their own (watch-officer.md section 9).

## 5. Being told the officer is on it

Wherever an item shows, it says who has it: a vehicle whose order or alert is with the officer is
marked so on the map and in its row (never "needs you"), a hub's line counts what the officer
holds, and the Inbox's head shows the officer at work (what it is deciding and how long it has,
what it just did and why, its counts) and says plainly when its decisions are not landing. An
incident whose items are all with the officer is a decision for the person only when the officer
recommends a play for it (then it sits in Needs you); otherwise it is For information
(2026-12-02: Needs you holds only what the person must decide now).

## 6. The scenario (wind-event)

The arc of docs/design/scenarios.md section 4, with what makes a pattern worth one decision:
ordinary traffic first (sixteen deliveries in the air at the start), so the person knows what
normal looks like; the gust's trend before the limits, from about 3.5 minutes; the call, keep
flying or a ground stop that brings the drones in the air home; one drone held for something else
(its navigation degraded near the hub) at about 7 minutes, which grouping must not hide; the hard
limit at about 11 minutes; an urgent parcel (priority 3) at 20 minutes, which no play decides; and
the end of the play when the gust has stayed under the soft limit for five minutes, the backlog
then going out most urgent first. Run item by item and with plays, it measures decisions, time to
the first, late parcels and whether the odd one out was caught.

## 7. The decisions the faults put to the person (rules 25)

Most single faults (docs/design/disruptions.md) reached the person with nothing to do but read. From
rules 25 (`FAULT_DECISIONS_SINCE`) each alert that asks for a decision carries the controls that fit
it (`controls`: a label and why in plain words, and the request that takes it), and a person's
answer is logged and has an undo or a lift. The person is the remote operations supervisor on
watch: they may stop departures, close an area, stand vehicles down, move a hub's work and decide
for a vehicle that waits; they do not certify a repair or return a vehicle to service.

- **Closure** (play `closure`, an area: a circle of at most 5 km): a keep-out round a place (where a
  vehicle came down, a corridor with an obstacle in it). While it stands it is a no-go area in the
  set the checks read: routes, an aircraft's way home included, are planned round it; a vehicle
  whose way ahead enters it is held short and the person told (`restriction_ahead`); an order whose
  hub or drop point is inside it is declined at intake. Lifted by the person, or at its end.
- **Stand-down** (play `stand_down`, a scope: a platform with its software release or its airframe
  or pack batch, from the fleet file's `release` and `batch`): the engine sends any agent's pickup
  or delivery for its vehicles to a person (`(stand down)`), the dispatcher offers them nothing,
  and with `recall` those out come home with what they carry (not a try). Lifted by the person
  once maintenance has inspected them.
- **Divert** (play `divert`, `to`: another hub or `courier`): the hub's waiting parcels go to the
  other hub by van (ready there after the drive and loading) or to ground couriers (delivered from
  the hub by bike, logged `by: courier`), parcels that arrive or come back there while it stands go
  the same way, and the vehicles based there are based at the other hub. The hub takes orders
  while it stands. Lifted by the person, or (`lift: "conditions"`) once the weather at the hub is
  back within its limits for two minutes.
- **Ground stop** as before (section 3), and from rules 25 with `lift: "conditions"` for the
  weather past a hard limit (not only the wind).
- **A vehicle that waits for the person**: one held short of an area (`restriction_ahead`), or on
  the ground away from a hub after its own failsafe (`landed_away`), is sent nothing by the
  dispatcher until the person chooses (`POST /api/vehicles/{uid}/deliver`: on to its drop, round
  any area; `hold`: it stays, held short until the area is gone or for the recovery crew; `home`:
  back to its base with what it carries, not a try), logged as `operator.action` `vehicle.<act>`.
- **Acknowledge** (`POST /api/alerts/{id}/ack`, `operator.action` `alert.ack`): seen, no action.

Which alert offers what: `vehicle_down` a closure round where it came down, a stand-down of its
release and of its batch, a ground stop of its hub (a pattern of vehicles down groups by release or
batch, not by hub, and offers the same); `hub_outage` a divert to the nearest open hub, a divert to
couriers; `hub_weather` a recalling ground stop that lifts by the conditions, a divert to couriers;
`restriction_ahead` and `landed_away` the vehicle's three choices. A control already in force is not
offered again. The watch officer may recommend any of them (`recommend_play`, `alert:<id>` for one
alert's card) and adopts none.

The bridge's own response beside them: a hub whose power is out stays open on the charged packs it
has (they cannot be recharged); an order at a hub under a ground stop, the weather past a hard limit
or a closure is declined at intake (a lost sale, logged with its reason: `parcel` `declined`, no
job, no commitment); the weather past a hard limit at a hub raises `hub_weather` once; a land-now
card for a vehicle already landing on its own is withdrawn; a vehicle whose battery failsafe has
acted gets nothing more from the dispatcher until a fresh pack; and every alert is logged when it
is raised and cleared (`delivery.event` kind `alert`), with or without an officer on watch.

