# Decisions

One short entry each. The reason matters more than the choice. The 2026-11-24 entries were
written while the maintainer was away, from the instructions given for the cut, so the reasons are
the writer's reading of the intent; the maintainer should correct any that misstate it.

## 2026-11-24: History starts clean, no first commit until the cut is done

The tree was copied from another project and is still being cut down. A commit made now would
record half-removed modules, a build that does not pass and names that are about to change. Starting
the history after the cut means every commit is about FleetMesh, can be read as a delivery
project, and builds.

## 2026-11-24: Port by compiler-driven cut from the earlier project at f7b1874, with a name catalog

We took the earlier project at commit f7b1874, removed what has no delivery meaning, and let the
compiler list what broke, repeating until it built. A name catalog (CATALOG.tsv) records, for each
module and name, whether it was kept, renamed or removed. The maintainer was away, so the catalog
decisions were applied from suggestions, not reviewed one by one. They are reviewable in CATALOG.tsv,
and any entry can be reversed by restoring from f7b1874.

## 2026-11-24: GNSS interference is modelled only as effects on the fleet's own receivers

Scenario events say what a receiver experiences (no fix, a position that walks off, degraded
accuracy) inside a circle and a time window. No vehicle is ever a source of jamming or spoofing, and
the model carries no instructions for producing either. This is enough to test how a supervisor and
the rules cope with a degraded or untrustworthy position, which is the delivery question.

## 2026-11-24: Cellular link classes and height falloff

Delivery fleets will mostly use public cellular networks, not private radios. Tower antennas point
down, so a drone's coverage weakens with altitude: full strength to 120 m above the tower's ground,
none at 300 m (draft values). That matters for drones that fly at 80 to 120 m, and it makes
coverage a function of position and height that the lost-link rule can predict.

## 2026-11-24: Automatic vehicle-side link failover, with draft parameters

A vehicle with two radios switches itself: when the main link's loss averaged over 3 s passes 50%
(or it is unavailable), it moves to the backup; it returns only after 10 s of healthy main link; each
switch is a 2 s gap. An operator cannot react in seconds and should not have to, and the switch
depends only on position, events and the clock, so replay and reruns are the same. The numbers are
drafts: fast enough to be useful, slow enough not to flap. They are read from the main link's class
so a platform can change them.

## 2026-11-24: Four delivery platforms mapped to ArduCopter, Rover, Rover boat and ArduPlane

Delivery drone, car, boat and plane run on ArduCopter, Rover (car frame), Rover (boat frame) and
ArduPlane. The SITL builds, stand-in behaviours, parameters and failsafes already exist for these,
and a delivery fleet needs these four kinds. No new autopilot work is needed to start.

## 2026-11-24: The satellite remnant is kept for GNSS and SATCOM availability for now

`crates/fleetmesh-space` keeps the pure parts (orbit propagation, dilution of precision, access
windows, the scenario clock); its catalog, tasking queries and the collection and cover orders are
gone. A delivery model of SATCOM and GNSS availability may reuse the pure parts. Two
`FLEETMESH-REVIEW` placeholders (fixed SATCOM parameters, fixed GNSS sky) mark where. If nothing
uses the crate by the first commit, delete it.

## 2026-11-24: Lost tracks are replaced by lost link

The earlier project tracked contacts and had a ledger of lost ones. A delivery operator does not lose
contacts; they lose links to their own vehicles. The idea that carries over is the ledger of what is
owed back (a vehicle's own failsafe settings, an order that may be running) and a deliberate, logged
way to close it. The concept is kept for links; the track code is not.

## 2026-11-24: Rules reset to version 1

The earlier project's rules version described behaviour (non-delivery task kinds, identification, space
tasking) that FleetMesh does not have, and its logs do not replay here. Starting at 1 says so in
every log. From the first commit, new behaviour is gated on a named `*_SINCE` constant and added to
replay in the same change (docs/design/rules-versioning.md).

## 2026-11-24: The murmur- to fleetmesh- rename is one final pass

Crates, environment variables and paths keep the `murmur-` prefix until the end. Renaming during the
cut would bury real changes in churn and make the catalog hard to review. One mechanical pass before
the first commit, with the build as the check, is cheaper and safer.

## 2026-11-24: The licence is AGPL-3.0-or-later, with reuse notes in RELATED-PROJECTS.md

FleetMesh runs as a networked service for people other than its authors; AGPL keeps modified
versions that are served to others open. It combines with MIT, BSD and Apache code and with GPL-3.0
(GPLv3 section 13). GPL-2.0-only code cannot be combined and may run only as a separate process.
Licences marked "Other" need their text read before code is copied. The notes are in
docs/RELATED-PROJECTS.md, and are not legal advice.

## 2026-11-25: The delivery orders and rules are rules version 1, with no `*_SINCE` gate

The nine order kinds, `Outcome::Hold` and the delivery checks (geofence, energy, payload, weather, separation, drop zone, navigation integrity, lost link) are all version 1: nothing older exists to reproduce before the first commit, so nothing is gated, and replay recomputes every one from the inputs logged by value.

## 2026-11-25: The engagement authority is renamed consequential

The earlier project named the authority to approve the gravest orders for engagement. Delivery has no
engagement; what it has is orders whose effect on people or property is hard to undo (`deliver`,
`abort` over people, `land_now` outside a drop zone). The authority, its roster variable
(`FLEETMESH_CONSEQUENTIAL_OPERATORS`) and the console and log wording say "consequential", which is
also the word the research question uses.

## 2026-11-25: The outside-objects picture and the expended-effects ledger are removed; preload stays as the lost-link reader

Tracks (the picture of objects outside the fleet) and the ledger of expended effects have no delivery
meaning, and keeping them would invite extension. They are gone from the engine, the bridge and the
console. The preload reader stays, as the lost-link reader (`decision/lost_link_read.rs`): it reads the
failsafe settings a vehicle carries and says what the vehicle will do when its link drops, which is
the lost-link idea of the 2026-11-24 entry.

## 2026-11-25: Towers added at Fort Mason and Pier 39; hub-marina moved to the scenarios.md location

The cellular model needs towers to show height falloff and the tower-outage event in docs/design/scenarios.md, so
two were added, at Fort Mason and Pier 39. `hub-marina` moved to the location in
docs/design/scenarios.md (Marina Green side, 37.8057, -122.4370), so the design document and the
hub file agree and the drone and car routes start where the document says.

## 2026-11-25: Weather is served to the console from the scenario's own sampler

The console draws weather from the same sampler the scenario and the rules read (the replayable
archived surface weather), not from a separate feed. What the operator sees is then what the weather
check used, at the scenario clock, and a replay shows the same picture.

## 2026-11-25: The delivery orders and rules shipped as rules v1

See the entry above on the version: the nine order kinds, `Outcome::Hold` and the delivery checks are
rules version 1, shipped with the first working tree, with no `*_SINCE` gate. Later behaviour is gated
on a named constant and added to replay in the same change.

## 2026-11-25: The rename from murmur to fleetmesh is done

One pass, as planned on 2026-11-24: crates (`crates/fleetmesh-*`), package, library and binary names,
`MURMUR_*` environment variables (now `FLEETMESH_*`), the `X-Murmur-Operator`, `X-Murmur-Agent` and
`X-Murmur-Sim-Token` headers (now `X-FleetMesh-*`), the MCP server name, console storage keys and
debug globals, log, pid and stamp file names, Makefile, scripts, Python and docs. There are no
compatibility aliases: nothing is released. Identifiers of the earlier project's bd issues quoted in
comments (for example `murmur-iobd`) are kept as references to that tracker, as is the removed crate
`murmur-contacts` where code cites it. Stored operator credentials are now looked for under
`~/.config/fleetmesh/`, so a credentials file made for the earlier project must be moved there.

## 2026-11-25: Routine deliveries need no person: standing approved delivery points, automation first (rules 2)

The maintainer: "we need to change our procedures to match real life. a human only intervenes for
when an issue comes up." Under rules 1 every delivery to a zone other than a hub pad waited for a
person's confirmation of the zone within the hour, and the dispatcher asked for one per parcel; in
a live harbour-city run every delivery except those to hub pads sat waiting on a person. That
measures a procedure no delivery operator uses.

What real operators do (researched 2026-11-25; the supervision ratios are reported claims, not
FAA primary sources):

- Nobody authorises individual drops; delivery spots are approved ahead of time. Amazon Prime Air
  surveys obstacle-free delivery zones and marks reachable delivery points in them
  (aboutamazon.com/news/operations/mk30-drone-amazon-delivery-packages). Wing delivers to a spot
  the customer chose, about 6 by 6 ft with nothing overhead, changed only when the customer picks
  another (wing.com/news/how-do-you-get-package-from-drone-to;
  techcrunch.com/2023/06/08/how-curbside-pickup-caused-wing-to-rethink-its-approach-to-drone-delivery).
- The aircraft checks the spot itself at drop time. Amazon's MK30 hovers at about 12 to 13 ft,
  detects people, pets, cars and obstacles, and knows when not to deliver
  (aboutamazon.com/news/transportation/amazon-delivery-drones-safety-testing). Zipline's droid
  confirms the zone is clear with downward cameras (spectrum.ieee.org/zipline-drone-delivery).
  Wing's tether releases on its own, and lets go if someone pulls it.
- Remote pilots supervise many flights at once and step in for exceptions (weather, air traffic,
  faults, lost link): Wing up to 50 drones per pilot (aviationweek.com, on its Australia
  expansion), Manna 10 to 50, UPS Flight Forward 3, Matternet 20 with a visual observer.
- The proposed FAA Part 108 creates an operations supervisor (final safety authority) and a flight
  coordinator (tactical oversight); neither approves individual drops
  (pilotinstitute.com/part-108-explained).
- NASA Langley simulations found more than about 4 aircraft per supervisor problematic unless
  automation handles routine tasks (aerospaceamerica.aiaa.org, on NASA's operator limits). That is
  the research question: whether judgement stays meaningful depends on what automation absorbs.

What changed, as rules 2 (`STANDING_APPROVALS_SINCE`, docs/design/rules-versioning.md):

- **Standing approved delivery points.** Each drop zone in the places data carries `approval`:
  `survey` (surveyed and marked in advance), `customer` (the customer's chosen spot) or
  `withdrawn` (approved once, not now); a hub pad is approved with its hub. A delivery to an
  approved point passes the confirmation part of the drop-zone rule with no time limit. Every
  other check of the rule still applies (open or closed, the surface, slope, descent gusts, a
  fresh look at a populated zone). The field is optional, so a zone without it is a new point.
- **`confirm_drop_zone` keeps its lock and changes meaning.** It approves a new delivery point
  (one not on the standing list, or one whose approval was withdrawn), and that approval stands
  from then on; it needs no delivery waiting for it. The dispatcher asks once per zone, before it
  loads any parcel for it, never per parcel or per hour. A deliver held for `DZ_NOT_APPROVED` that
  a person approves approves the point too.
- **The drop-time look is automation's.** Before departure the dispatcher waits while the zone
  does not look clear (as the rule reads the look) and looks again; over the zone the vehicle
  looks again before it lets go (the task layer's drop look: a copter holds its low hover and the
  release is commanded only when the zone is clear; a car or boat looks before it releases; a
  plane cannot hover and keeps the look before departure). Not clear for `depart_wait_s` (120 s)
  at the hub or `hover_wait_s` (120 s) over the zone: the parcel is kept, the vehicle comes home,
  the parcel is tried again after `retry_after_s` (600 s) up to `max_tries` (2), and the person is
  told by an issue alert, not asked.
- **Holds automation waits out** (`WAIT_OUT` in the dispatcher): traffic near the hub or the route
  (`SEP_HUB_ZONE`, `SEP_MARGINAL`, `SEP_TRAFFIC_UNKNOWN`), a stale or unread fact
  (`ENERGY_BATTERY_UNKNOWN`, `WX_UNKNOWN`, `NAV_TRUST_UNKNOWN`, `LINK_PLAN_UNKNOWN`,
  `INPUT_UNKNOWN`) and the look (`DZ_PEOPLE_NEAR`, `DZ_OBSERVATION_STALE`). The dispatcher dry-runs
  each of its orders first (`intent.preview`, so no intent and no inbox item) and waits and tries
  again; after `hold_retry_max_s` (300 s) the order goes as it is and the hold, now persistent, is
  the person's. A hub out of charged packs is waited out the same way. No threshold of any check
  moved and no check was removed: weather beyond limits, navigation integrity, lost link, landing
  away from a hub, abort over people, leaving the approved area, unknown endurance, battery
  reserve, geofences and payload all reach a person as before.
- **Routine noise found in live runs, fixed by automation, not by a person:** a vehicle already on
  a hub's pads loads where it stands (it used to take off and hover over the hub's centre point,
  where loaded drones then held each other's departures with `SEP_HUB_ZONE`); a return to a hub
  that fails on its way out (a mission upload with no answer) is proposed again, up to 3 times,
  before the person is told (`return_failed`); a delivery refused only for a predicted conflict
  with moving traffic is proposed again after a short delay, as the separation rule's own fix
  says, instead of failing the parcel; a parcel within the payload rule's hold band of a drone's
  limit (`PAYLOAD_NEAR_MAX`) is offered to the vehicles that carry it with room to spare (the
  assigner's input is filtered, each group logged as its own plan; a parcel nothing free carries
  so is offered to all, and the person judges the margin); and a multirotor climbing or descending
  in place no longer reads as `NOT MOVING`.
- **Issue alerts.** An issue automation raised (`drop_not_clear`, `zone_not_approved`,
  `return_failed`, and the
  navigation monitor's action) says what happened, what automation already did and the response it
  recommends; the console words the same three parts for the alerts the bridge derives from a
  vehicle's state, and a held order's card says what automation did before it asked.
- **The old procedure is kept as a comparison setting**, because the study's question is the
  attention cost of each design: `[rules.delivery.dropzone] standing_approvals = false`
  (`sim/policy-strict.toml`, run with `POLICY=sim/policy-strict.toml`) restores rules 1's per-hour
  confirmation of every zone but a hub pad, with the dispatcher asking once per zone while one is
  pending. The drop-time look stays automatic in both. `eval/arms.py`'s arms are proposer and
  supervisor pairs with no policy dimension, so the setting is a policy file, not an arm.

The version moves from 1 to 2 and the policy schema from 1 to 2 (the new key). Replay decides a
rules 1 log under rules 1 (it needs `--rules 1` or `--min-rules 1`, as any older log does) and a
rules 2 log under rules 2; `RULES_MARKERS` flags a log that claims rules 1 but carries a field rules
2 added.

## 2026-11-25: Other traffic: automation keeps clear, a person hears of issues (rules 3)

The fleet shares the airspace and the water with traffic it does not control, and knows it only as
a private company could: what its receivers hear and its own sensors see (docs/design/traffic.md).
The maintainer's direction: the fleet should keep track of that traffic "as well as a private
company would be able to", and "a human only intervenes for when an issue comes up".

What changed, as rules 3 (`TRAFFIC_SEPARATION_SINCE`, policy schema 3):

- **The picture is a decision input.** The bridge runs the tracker on the simulator's feeds (or a
  real receiver's) and every delivery decision reads the picture, cut by the engine to the tracks
  and receivers its checks read and logged by value, so replay decides on the same picture with no
  simulator and no tracker. The picture is never the simulator's truth.
- **The separation rule keeps clear of it** (delivery-rules.md section 8.1): well clear of manned
  aircraft (draft 2,000 ft and 250 ft, ASTM F3442; they have the right of way, 14 CFR 107.37),
  clear of other drones and of anything that broadcasts nothing (a bearing-only line as the line it
  is), a boat's 0.25 nm closest approach to a ship under way and out of its way ahead (COLREGs rule
  9), along the tracker's prediction widened by its uncertainty. Every conflict is a hold, never a
  refusal: waiting or another route clears it, and a person may judge their own order.
- **Automation handles it.** The traffic holds are waited out and never sent to the inbox: a
  departure waits on the ground and is offered a route round the conflict after 30 s; a delivery or
  return under way is held where it is (a drone hovers, a boat stands off) or, when the traffic
  comes at it, re-planned round it. Each response is logged.
- **A person only for issues**, each saying what happened, what automation did and what to do: a
  conflict that outlasts automation's five minutes (`traffic_conflict`), an aircraft that broadcasts
  nothing near a drone (`traffic_noncooperative_near`), a broadcast the company's own sensors
  contradict (`traffic_broadcast_disagrees`), the picture degraded (`traffic_picture_degraded`, a
  feed or receiver not heard; automation holds the departures that depended on it).

Why holds and not refusals: a predicted conflict minutes or a minute ahead is uncertain and is
cleared by time or a detour; a refusal would make the dispatcher re-propose (an intent each time)
and would leave a person no way to judge their own order. Why the vertical cap and the 60 s horizon:
the tracker's constant-velocity prediction grows as a random walk (1.5 km horizontally and 0.8 km
vertically after two minutes for ADS-B), which would ground every drone under any aircraft; real
detect-and-avoid looks about a minute ahead. Why under-way vehicles may leave a minimum: holding a
drone next to the thing it should leave is the worst response.

Found and fixed on the way (the tracker's integrity check flagged about 15 ordinary vessels in every
harbour-city frame against a boat's radar: vessels moving alike, ferries on one route, sailboats in
one wind): a broadcast is tied to what a sensor sees by motion only when it moves fast (an
aircraft), else only when the sensor's view split off from it; a marine radar is compared only
within half its range for the vessel's class; offsets under 500 m (1 km for a slow mover) are the
sensors' own errors. The detect-and-avoid's ranges by target size were shorter than its reach, so
aircraft it saw became bearing lines of their own. To make a wrong broadcast near the waterfront
visible for what it is, harbour-city and wind-event switch on the Pier hub's ground radar (a
bearing alone cannot contradict a position); its returns at the surface are vessels.

Scenario data, fixed rather than any threshold: harbour-city's cars load at their own kerb on
Marina Boulevard (routed to the drones' hub point they drove through landed drones and the
separation rule refused them), and both Pier 39 scenarios' boats at a dock in the marina basin (the
hub point is on the pier, and the domain rule refused a boat's pickup on land). A scenario's demand
may give a hub its own zones (`zones_by_hub`).

Rules 1 and 2 logs replay under their own rules; `RULES_MARKERS` flags a log that claims rules 2 but
carries the picture or the traffic figures.

## 2026-11-25: The fleet is organised by home base, and each vehicle goes back to its own (rules 4)

The maintainer: "There also needs to be a way to organize the fleet. It's a mess of individual
nodes right now. Look up how these nodes would actually be organized and implement that." The
console listed 54 vehicles flat (grouped only by domain) and drew 54 icons, piled at each hub. The
dispatcher sent every vehicle back to the hub nearest it: in a live harbour-city run 13 of 22 returns
went to another base than the vehicle's own (drones to the car kerb, a plane to the boat dock, boats
towards a land hub the domain rule refuses).

How real delivery fleets are organised (researched 2026-11-25):

- **Bases.** Every vehicle belongs to a home base, and the base is the unit of organisation. Wing
  runs "nests" at stores: an enclosure where drones park and charge, with an autoloader where staff
  load orders (dronexl.co/2026/10/06/wing-walmart-bentonville-drone-nest-permit;
  wing.com/news/wing-and-walmart-announce-world-s-largest-drone-delivery-expansion-ever). Zipline
  runs hubs serving about a 10-mile radius in hub-and-spoke mode, or a dock-to-dock network in which
  its software sends each aircraft to the dock that suits it, for charging or a pickup
  (freightwaves.com/news/zipline-drone-delivery-just-got-a-massive-upgrade). Robotaxi fleets run
  depots where vehicles are cleaned, inspected and charged to be "deployment-ready"
  (axios.com/2026/04/29/robotaxis-depots-land-infrastructure-charging).
- **Fleet software's hierarchy.** DJI FlightHub 2 organises an organisation, then projects, then
  devices and docks, and its "grid deployment" dispatches the most suitable nearby dock for a task
  (enterprise.dji.com/flighthub-2/faq; enterprise-insights.dji.com/blog/new-update-flighthub2-april).
- **Operational state matters more than identity.** What operators watch is uptime: how many
  vehicles are ready, out on a task, returning, charging or swapping, or out of service, per base.
- **Supervision.** A central operations centre watches many sites; operators hand vehicles off to
  one another, and NASA's m:N work studies dividing vehicles among operators
  (skydio.com/remote-flight-deck; ntrs.nasa.gov/citations/20240001820;
  wing.com/news/wing-unveils-first-of-its-kind-remote).

What changed (docs/design/fleet-organisation.md):

- **Home base.** Each vehicle has one: the hub its fleet file names for its unit (`home_hub`,
  carried by the manifest), else the hub it was launched at. harbour-city names its four (the
  Marina's drone pads and car kerb, the Pier's drone pads and boat dock); a scenario may group bases
  into sites (`[[site]]` in its dispatch file) for the console. Sites are display only.
- **Operational state.** The bridge derives one state per vehicle from what it already knows (the
  dispatcher's jobs, the orders running and waiting, link, navigation, battery, alerts and issues):
  needs attention, offline, out of service, holding, ready, loading, outbound, delivering, returning,
  charging, on another order. `GET /api/fleet` serves them with each base's counts. There is no
  maintenance state, since nothing in a run takes a vehicle in for service. Read-only, never logged.
- **Console.** The Fleet list puts what needs a person first, whatever its base, then each site's
  bases with their counts by state, each opening to its vehicles by state; filters by type and
  state. On the map, the vehicles parked at their own base collapse into one marker per base (per
  site zoomed out) with its counts; a click or zooming in opens it; anything away from its base,
  under way, in trouble, selected or followed stays on its own.
- **Dispatch, rules 4 (`HOME_BASE_SINCE`).** The assigner costs a trip's way back to the vehicle's
  home base (the nearest hub when the battery would not cover the way home), so the vehicle based
  where the parcel waits wins over a visitor; the plan's input logs each candidate's `home`, and
  replay re-runs the assigner under the log's rules. The dispatcher sends a vehicle home after a
  delivery when a dry run says the way home would go at once (else the nearest hub, as before), and
  sends a visitor idle for 60 s at another hub home. No check, threshold or policy key changed; the
  policy schema stays 3. In the headless harbour-city run every return (15 of 15) went home, and the
  log replays.

Rules 1 to 3 logs replay under their own rules (`--min-rules`); `RULES_MARKERS` flags a
`dispatch.plan` that carries a `home` under a header that claims rules 3.

## 2026-11-25: Other traffic is drawn in standard symbology, with civil identities only

The maintainer asked for traffic icons "like murmur had for its contacts" so that a user can
"quickly and easily understand what they are seeing"; the console's outline pictograms were hard to
read at a glance. Each track is now a standard map symbol (MIL-STD-2525D / APP-6D number codes,
drawn by milsymbol, MIT, as the earlier project drew its contacts): a frame whose colour and shape
say how far it is identified, and a glyph for what kind it is, from the civilian function codes
only and not over-specific (every airplane is civilian fixed wing). Why the standard rather than
pictograms of our own: it keeps who-is-it apart from what-is-it, it is learnt once and read on
other traffic displays, and its frames stay legible at the sizes a busy map allows. Our own
vehicles keep their round delivery icons, so the fleet and the traffic never look alike.

Only the neutral, unknown and pending identities are used, never friend or hostile (or assumed
friend or suspect): neutral (green) for traffic that broadcasts (ADS-B, AIS, Remote ID) and says
who it is, unknown (yellow) for what only our sensors see or what broadcasts no identity, pending
(hollow) while a track is tentative; a coasting or stale track's frame is dashed (status
anticipated). The traffic is the public's: a side would claim what a delivery company cannot know
and has no business implying. The console's words avoid the standard's terms: the Key says
"identified, broadcasting" and "unidentified or not broadcasting". Detail: docs/design/traffic.md,
section 9.

## 2026-11-25: Hubs sequence their own traffic, and a normal hour runs with no person (rules 5 and 6)

The maintainer: routine work runs without a person, and "a human only intervenes for when an issue
comes up". Read-only checks of a live harbour-city hour (rules 3) found 19 parcels delivered, 14
failed with no reason recorded, 116 ready and waiting; the 4 boats never moved; routine returns and
pickups in the inbox ("18 and 1 meet within 100 m of a hub at +300 s: a person decides who waits");
pickups held for `PAYLOAD_NEAR_MAX`; and a `traffic_picture_degraded` alert from the start. A
measured hour under rules 4 (this tree before the change, 30 minutes) gave 16 delivered (11 by drone,
5 by plane, none by car or boat), 9 failed with no reason, 55 ready, and 29 orders sent to the inbox:
18 pickups held for `PAYLOAD_NEAR_MAX` (most also `SEP_HUB_ZONE`), 6 car pickups held for
`WX_FLOOD_RISK`, 3 returns held for `SEP_HUB_ZONE`, 2 deliveries for `ENERGY_MARGIN_THIN`; 13 of 54
vehicles needed attention, the 4 boats among them.

The main causes found, and what changed:

- **Every return landed on the hub's own point**, on top of the vehicles there, and a drone more
  than the hub's radius from that point flew to it to load and then hovered there at cruise height
  while its delivery waited; the separation rule then saw every departure and arrival "meet" it.
  From rules 5 (`HUB_SEQUENCING_SINCE`) every vehicle parks on its own stand at its base (where it
  was launched), lands there again, and a visitor gets a free pad; a pickup on the stands loads where
  the vehicle stands; the order rule takes a point within the hub's radius.
- **The prediction of the fleet's own vehicles.** A vehicle with no route was carried along its
  velocity for 300 s (a parked or hovering drone's noise through the hub; a delivering drone 3.6 km
  past its zone, into routes it would never cross), and the uncertainty grew 0.5 m/s for the whole
  horizon even between two vehicles standing still. From rules 5 the bridge gives the rule each
  vehicle's dispatched route; a vehicle flies it at cruise and rests at its end, a still one stays
  where it is, the uncertainty stops growing once both of a pair are at rest, a drone with a route
  to fly counts at its cruise height (one lifting off beside a car is not a vehicle on the ground),
  and a vehicle parked on a hub's stand is the hub's for an order on, leaving or reaching that hub
  (cars 6 m apart in their kerb bays held each other's departures for as long as the neighbour
  stayed parked, and a car coming home was held by the cars parked at its kerb).
- **Sequencing is automation's.** A hub-zone meeting still holds `SEP_HUB_ZONE` (no minimum moved);
  its words say the hub sequences it, and the dispatcher waits it out, with `SEP_MARGINAL` and a
  refusal only for another of our vehicles' route (`SEP_ROUTE_CONFLICT`, whose own fix is a short
  delay), never sending the order to a person and never spending a parcel's try on it. A routine
  return never waits for a person: whatever automation waits out is waited out. A wait over 5
  minutes is an issue alert (`fleet_conflict`, `return_held`) while automation goes on waiting. Why
  not a person: who lands or leaves first at a hub is a vertiport's or a nest's sequencing in real
  operations, never an operator's decision.
- **Payload room before assignment.** A parcel no free vehicle carried within the hold band was
  offered to all, a drone took it, and its pickup waited for a person. The dispatcher now offers a
  parcel only to vehicles with room in the wind now (the payload rule's own derate), carries it
  across a site to a base that has one (the Marina's near-limit parcels go by car from the kerb), or
  keeps it waiting; one no vehicle of its site can carry within the margin for 10 minutes is one
  issue per parcel (`parcel_no_vehicle`), never a pickup to approve. No payload threshold moved.
- **Cars never worked.** The weather rule's flood check read every sample the world had, and the
  boat dock's seabed (4.3 m under a 1 m tide) held every car's order `WX_FLOOD_RISK` for a person.
  From rules 6 (`FLOOD_ALONG_ROUTE_SINCE`) a car's flood check and a boat's depth read the samples
  where the vehicle goes. And a car or a boat that reached its drop zone waited for ever for a
  gripper release that only comes after its mission: the task layer waited for an aircraft's release
  item on vehicles whose missions carry none.
- **The boats never moved.** They were not moored, so the tide carried them off their dock (100 m
  in five minutes) and out of the hub; their dock zones stood on land (Sausalito's 3 m up, Angel
  Island's 85 m up the hillside) and the straight run from the dock crossed Pier 39. The boats are
  tied up at berths in open water off the pier (moored again when they disarm at their berth), the
  zones are at Sausalito's waterfront and Angel Island's East Garrison pier, and a boat parcel is
  due in 90 minutes; coastal-boat's Sausalito mooring stood on the hillside too.
- **Demand that fits the bases**: the Pier's drone pads took 4 kg parcels nothing there can carry,
  and a tenth of the demand went to four 3 m/s boats that make one trip an hour. A base's parcels are
  now drawn within what its vehicles carry (`mass_by_hub`), the dock takes 1 in 40, the kerb 7 in 40.
- **Failure reasons.** Every attempt that falls short is kept on the parcel (stage, how its order
  ended, the refusing checks' codes and words or the task layer's failed step); a failed parcel
  carries the end that made automation give it up, `GET /api/parcels` serves it and the console's
  Parcels panel shows it.
- **The picture's start.** For its first 60 s of the scenario's clock a picture not yet whole is
  starting, not a fault (departures that need it wait, no one is told); re-reading the simulator's
  `/sensors` each ten minutes no longer resets which receivers were heard (every receiver read "not
  heard since the start" for a second at 1200, 1800 and 3000 s); the issue clears itself when the
  picture is whole again.
- **A vehicle not heard is left to its own failsafe**: the dispatcher proposed a vehicle with a lost
  link three returns in three seconds, each voided, and a delivery on stale facts that spent its
  parcel's last try.

Rules 4 and older logs replay under their own rules; `RULES_MARKERS` flags a log claiming rules 4
that carries the fleet's routes. Rules 5 and rules 6 are separate bumps (one change, one bump,
rules-versioning.md). Detail: docs/design/delivery-rules.md sections 7 and 8.2, dispatch.md,
traffic.md section 10, fleet-organisation.md section 6.

## 2026-11-26: The AI watch officer triages what reaches the person (rules 7)

The maintainer: deterministic code raises the alerts and holds, the AI watch officer triages them,
and only what it cannot confidently handle reaches the person's Inbox, with its recommendation;
the person audits everything else in the order log. The question this serves is the project's own:
whether one person's judgment over consequential decisions stays meaningful at scale. Management by
exception (rules 2 to 6) already keeps routine work from the person; at thousands of vehicles the
exceptions alone are more than one person can read. The officer is the second filter, and phase 8
measures it as an arm against the person alone.

What changed:

- **What the officer may handle** is a structural test, not the model's confidence: the response
  is already decided (by the policy, or the conservative default), it is cheap to undo, it accepts
  no new risk for the fleet or anyone outside it, and its inputs can be trusted. The policy's
  `[officer.handle]` says which alerts it may settle and which of the dispatcher's held orders it
  may turn down; its own doubt only sends more to the person, never less.
- **The officer approves nothing**, as no agent does. Turning down a held order is the dispatcher
  withdrawing its own proposal at the officer's word (bd fleetmesh-ic4.2), never an agent deciding
  another's order, and never a safety order (`land_now`, `abort`, `return_to_hub`, `hold`).
- **Nothing waits on a silent officer.** Each item's deadline is the bridge's, set by the policy's
  `[officer.deadline_s]` when it appears (an order reaches the person at least `before_expiry_s`
  before its approval expires); an item not triaged by then reaches the person marked untriaged,
  and every item it holds does as soon as it makes no MCP call for `absent_after_s`. An emergency
  landing, an abort and the most time-critical alerts never wait for it (`[officer.bypass]`).
- **No sampled review** (the maintainer's choice): what the officer handled is listed in
  `GET /api/triage` and logged, for the person to audit by hand; phase 8 measures its misses
  against the scenarios' reference decisions.
- **Rules 7** (`OFFICER_TRIAGE_SINCE`, policy schema 4): `[officer]` in the policy, and the
  `triage.watch`, `triage.routed`, `triage.verdict`, `triage.released` and `triage.closed` events.
  No decision's checks or routing changed: an order the officer holds stays `pending_approval` and
  expires as before. Replay re-runs each item's routing on its logged inputs, checks that every
  verdict is the policy's officer's and within `[officer.handle]`, and flags an item kept from the
  person past its deadline or past the officer's going off watch. A run under older rules logs no
  `[officer]` (`Policy::as_logged`), and a triage event in such a log is flagged.

Detail: docs/design/watch-officer.md.

## 2026-11-27: The watch officer runs from the menu, and a turn-down is the dispatcher's own

Building on rules 7 (the entry above), with no rules change:

- **Turning an order down** (`triage_item` `turned_down`) works within `[officer.handle.turn_down]`:
  the dispatcher withdraws its own held pickup or deliver with the officer's reason, and its next
  proposal waits the scenario's `retry_after_s` with the turn-down counted as one of the parcel's
  tries, so a parcel that never improves fails after its tries (a `delivery_failed` issue) rather
  than being offered for ever. Reroutes are left out: the dispatcher's jobs hold pickups and
  deliveries only. The gust code the policy names is the soft band's, `WX_GUST_LIMIT_MARGINAL`.
- **The deadlines are 60 s for a held order and 90 s for an alert** (`sim/policy.toml`): the first
  live officer's turn with its tool calls took 4 to 8 s, but a busy wake takes longer, and an
  order still reaches the person at least 15 s before its approval expires.
- **The officer is started by `scripts/up.sh`** with `FLEETMESH_OFFICER=claude|codex`
  (`make start SCENARIO=... AI=claude`, or the menu's AI choice, offered only for a CLI installed
  here): its CLI and login are checked before anything starts, it starts once the bridge answers,
  and it is not among the processes whose exit stops the stack, so an officer that stops (a
  budget, a usage limit) leaves the person with every item. Its CLI never inherits a parent Claude
  Code session's markers. The menu no longer offers a faster clock (it sped tidewater's clock, not
  the deliveries: bd fleetmesh-uef).
- **A deadlock fixed.** Reading the Inbox took the triage lock and then the decision lock while
  the decision loop took them the other way round, and a live bridge hung (it would not stop).
  The decision lock is now always taken first; a test reads the Inbox while the loop ticks.

## 2026-11-27: Scenarios start on their event

- **The wind-event arc runs in its first quarter hour.** Its gusts pass the drones' soft limit at
  about 55 s (was 22 minutes), the hard limit at about 8 minutes and fall back under the soft limit
  at about 15, and the run is 25 minutes (was 70): a person started it and then waited 20 minutes
  for anything to happen. Its other traffic's issues come within the arc too.
- **harbour-city's scripted events moved 9 minutes earlier** (the street fair from a minute in, the
  crowd at a Fort Mason zone at 6 minutes), its hour kept; the medical helicopter moved 4, to 6
  minutes, when drones are out for automation to keep clear of it.
- **coastal-boat is unchanged**: its events follow its boats (bd fleetmesh-2m9).
- A test keeps the first two starting on something within two minutes.

## 2026-11-27: A hub is a mark of its own, with its details

- **A hub is a house on a short stem over its point**, our fleet's navy and blue so it never reads
  as other traffic, a shape nothing else on the map has (as an installation's frame sets a base
  apart from units in military symbology). Its roof is the colour of its state: blue while all is
  well, amber while the wind is in the soft band or vehicles hold, red while grounded or someone
  is needed, grey while closed. The vehicles parked there collapse into it (their number on its
  walls), a red count on its eave says how many of its own need the person, and beside it one
  label: its name and a line, what needs the person first ("2 need you · Marginal: gusts 12.5 m/s
  · 18 holding"). Every hub has its mark at every zoom (before, a hub was a blue disc that read as
  a selection, under a second, same-named label for its parked vehicles). The stem keeps the
  vehicles parked on the point from covering it.
- **A click on a hub opens its details**: a few plain sentences first (whether it can fly, what
  needs you, what its vehicles and parcels do), then who needs you and why (each a link), the
  wind against the limits as a gauge, its vehicles by state, its parcels (a link to the list at
  the hub), pads and packs. Showing its parked vehicles one by one moved there from the mark's
  click. A site's mark, zoomed out, zooms in to its hubs.
- **The bridge says each hub's wind** (`weather` of a base in `GET /api/fleet`): the gust and mean
  wind there and the limits of the strictest platform based there (the weather rule's own
  `weather_limits`, now public). Display only, so no rules version.

## 2026-11-27: One decision for a pattern (rules 8)

A wind-event run showed one cause (gusts over the drones' soft limit) making about six identical
decisions a minute with the same obvious answer, and every order turned down came back a few
minutes later: whoever decided was knocking the same item down again and again, and the watch
officer's own notes said "Same wind incident as #1" on each. Process alarm management (floods,
first-out alarms, state-based suppression), air traffic flow management (a ground stop over every
flight in its scope) and supervisory control of many vehicles (Playbook) all answer the pattern,
not the item.

- **Incidents** (the bridge, a view): three or more Inbox items of one cause (the family of their
  reason codes) at one hub fold into one card; an item of another cause, or of several, stays on
  its own and the card says it is there.
- **Plays** (the engine, rules 8, `PLAYS_SINCE`): a person's standing decision for a hub, adopted
  under their session (`play.adopted`): a ground stop (no agent's departure leaves without a
  person) or limits (an order held only for the codes `[plays] codes` lists, within its trip,
  mass and battery limits, goes as the person decided). An urgent parcel (priority 3) is outside
  every play. The engine fills the plays in force into each decision's inputs; replay checks that
  each decision read exactly those and re-derives its routing. A play ends when the bridge sees
  its condition clear (the gust under the soft limit for five minutes), when a person lifts it, or
  at its `until_t` (`[plays] max_s`, an hour). The dispatcher holds back what a play holds and
  withdraws its own held orders the play covers, never counting that as a try. Policy schema 5.
- **The officer** may recommend a play for an incident (`recommend_play`, logged as its action);
  it adopts none.
- **wind-event** gains an urgent clinic parcel at about 17 minutes (no play decides it) and drone
  3's GNSS degrading at about 5 minutes (not the wind's, and not to be hidden by it).

Not built yet: measuring item-by-item against plays (phase 8's two arms, fleetmesh-ic4.6).
Detail: docs/design/incidents.md.

## 2026-12-02: A ground stop can bring the fleet home, and wind-event opens on ordinary traffic (rules 9)

Asked for: wind-event should open with numerous deliveries in progress, make plain what normal
traffic looks like, then show the wind arriving, the call to keep flying or stop, and on stopping
the drones in the affected area coming home and takeoffs paused until the stop lifts. Under rules 8
a ground stop held departures only and the drones already out carried on, so stopping left the
riskiest vehicles where they were.

- **A ground stop may recall** (rules 9, `GROUND_STOP_RECALL_SINCE`). The person chooses it when
  adopting the stop (`recall`, carried by `play.adopted` and every decision's plays; refused under
  rules 8, and replay flags it in a rules 8 log). The dispatcher then brings each vehicle on a
  delivery from that hub home with its parcel, by a return decided as any return is; the parcel is
  offered again when the play lets it go, never counted as a try; an excepted (urgent) parcel
  carries on. The console's ground stop recalls and says how many drones are out; the play in force
  says how many came home. No check, threshold or policy key changed.
- **A run can start mid-delivery.** A scenario parcel can be `aboard` a drone (by callsign), which
  sim/swarm.py starts in the air `progress` of the way to its zone. No order is handed over: the
  dispatcher proposes its delivery once the drone is heard, decided in this run as any delivery is,
  so the log holds no decision this run did not make. Rules 29's handover of approved orders (an
  orbit, a patrol or a hold) was the other way, and was not taken for that reason.
- **wind-event** opens on sixteen deliveries in the air and about three and a half minutes of
  ordinary traffic; the gust passes the zones' descent limits at about 3:40 and the drones' soft
  limit at about 4:40, and the rest of its arc, its odd one out, its clinic parcel and its other
  traffic's issues moved with it (the run is 30 minutes). This reverses "Scenarios start on their
  event" (2026-11-27) for wind-event only: it starts on traffic instead.
- **Two dispatcher faults the busier start showed**, fixed with it (no decision changes, so no
  rules version): a delivery refused only for spacing behind the fleet's own drones now waits for
  the way to clear even when another check also holds it for a person (it failed its parcel on the
  first such refusal); and a loaded drone at its hub waits there while the weather refuses its
  drop (a zone's gust over its hard limit, a payload over the gust's derate), and one under way
  comes home with it, instead of the parcel failing on a refusal the wind will lift.


## 2026-12-02: Needs you holds only what the person must decide now; the officer reports the rest

Asked for: "in needs you its only stuff specifically I need to make a decision on right then and
there." With the officer on watch, the Inbox's Needs you showed a lost link, a drone not moving and
unidentified traffic near a drone, each with only Acknowledge and the officer's own advice to wait:
notices of what automation or the vehicle was already doing, read one card at a time to learn that
nothing was asked.

- **Needs you is decisions.** Approvals, losses to confirm on the Review, a play the officer
  recommends for an incident none of whose items is the person's, and the alerts where automation
  stopped and left a choice: a return that failed its tries, a vehicle that may be flying an order
  nothing confirmed, one of ours silent five minutes. Every other alert is a notice under For
  information, folded while an officer is on the run. Display only; the count on the tab counts
  the same things. The hub's mark counts vehicles that "need attention", not "need you".
- **The officer settles notices.** The shipped policy's `[officer.handle]` adds lost_link,
  not_moving, left_task, task_failed, ack_timeout and traffic_noncooperative_near, which no longer
  bypasses the officer. Settling records the item and acts on nothing. A policy change: data,
  logged at the start of every run and replayed with it, so no rules version.
- **A long silence asks.** Silence alone still presumes no loss (rules 30, unchanged). One of ours
  silent five minutes raises `silent_long` beside its lost link, sent straight to the person
  (`[officer.bypass]`), whose card asks whether it may be lost: flag it for the Review (where an
  authorised operator confirms a loss) or keep waiting. A bridge alert derived from state, never
  logged, so no rules version.
- **The officer writes a running summary** (`post_summary`, the officer's only, at most 1,200
  characters, logged as its action, deciding nothing): what is happening, what it settled and is
  watching, and what the person must decide now, at the head of the Inbox with its age. It rewrites
  it on change and on a heartbeat once it is five minutes old; the console marks one older than ten
  minutes. The person stays up to speed from one paragraph instead of a card per notice; every
  item it settled is still in the Officer log.
- **wind-event's opening avoids the cellular gaps.** The link model has dz-wind-03 down and
  dz-wind-11 degraded (37% loss) at drop height, so DRONE 25 lost its link descending in the
  ordinary spell. Their opening parcels go to dz-wind-10 and dz-wind-18, up at cruise and drop
  height, with about the distance left that they had and the starts still 200 m apart.
- **A drone in the air at the start waits for its navigation.** The dispatcher proposed DRONE 29's
  delivery once it had sent GPS figures, a moment before its navigation reported a position, and
  the refusal (NAV_NO_FIX) failed the parcel at once. It now waits until navigation says it has a
  position. The dispatcher's timing only: no check or rule changed.


## 2026-12-02: The scope widens to most of logistics, and value per operator-hour heads the evaluation

The maintainer: what the market cares about is "max dollar throughput without incidents"; the
person does not set up orders, they handle disruptions, and "the challenge is throwing in realistic
snafus"; and the goal is "to extend to most forms of logistics transport", from people to container
ships, airliners and freighters, semis, the last mile and drones. Research the same day (sources in
the design documents) checked the method against the literature, industry practice, regulators'
ratios, real incident reports and prices.

- **The research question stands; its scope widens.** Whether one person's judgment over
  consequential decisions stays meaningful as the vehicles they oversee grow, now asked of most
  of logistics and passenger transport. The last mile stays first; each further mode comes through
  one framework, in a fixed order (docs/design/modes.md): semis and drayage, the port and container
  ships, freighters and airliners, then passengers. The Bay holds every mode at real volumes, so the
  region does not change; legs that leave it enter at its edge as arrivals carrying their lateness.
- **Three axes, never blended** (docs/design/evaluation.md). The headline is value delivered per
  operator-hour, per mode, stated at a level of oversight quality and of harm and its precursors.
  Value is the notional price paid for the movement, from a price list set from real prices, never
  the goods' value; harms are counted per exposure by severity tier and never netted into dollars.
  Why not one score: dollars alone reward removing the person (the quickest way to raise them is
  fewer holds), and per-kg pricing lets one ship outweigh hundreds of drones.
- **Real anchors.** No regulator publishes a ratio above about 1:20 and none gives oversight
  quality against the ratio: FAA Part 108 (proposed, not final) defaults to 1:1 and caps the
  ratio at what the coordinator can handle in normal, abnormal and emergency conditions; Wing was
  approved at 1:2; makers' design concepts reach 1:20; Cruise ran 1:15 to 1:20 and Waymo at most
  1:43; an airline dispatcher strains at 40 to 48 flights a shift. Results at those ratios are
  anchored; above 1:43 they are exploratory and labelled so. The control-room alarm standards
  (ISA-18.2, EEMUA 191: about 6 an hour acceptable, 12 at most, a flood at 10 in 10 minutes) bound
  what reaches the person.
- **Disruptions are the experiment** (docs/design/disruptions.md): background rates per exposure
  from real reports, causes with correlated symptoms, gaps between the picture and the truth (the
  only way a false approval can exist), and outside parties only a person can answer, with planted
  items at realistic prevalence (5% or less) and compression a stated variable.
- **The measures were corrected against the literature** (docs/design/attention-cost.md): 0.7
  utilisation is a heuristic from one experiment (on missiles, not UAVs), kept as a line with 0.3
  for underload; signal detection on planted items replaces raw agreement; the rubber-stamp flag
  must be validated against the plants; OpenMATB is copyleft, so none of it is copied.

Consequences: PLAN.md's "not in this plan" no longer excludes other vehicles; the cut rule reads
"no transport meaning" instead of "no delivery meaning"; the README and AGENTS.md describe the
wider aim. Nothing built changes, so no rules version.


## 2026-12-02: A decision card shows the minimum, with the facts as data (rules 10)

The maintainer, on a held order's card: "this is unintelligible. whats the minimum info expressed as
concisely as possible ... we can have more details exposed by the user opting in." Measured on the
27 Nov and 2 Dec runs, a typical held order's card read at about 183 words (some 48 s at the
attention-cost proxy) and the worst at 508. The design was mocked for every kind of item that
reaches the person and pressure-tested (bd fleetmesh-n15, with the canvas linked there); the
maintainer chose to keep the AI officer's verdict above the facts ("sets the stage").

- **One skeleton for every card.** What kind of item, who asks and its id, the clock and what zero
  does where that is not plainly "not sent"; the ask in one line; the AI officer's line (it
  recommends, was not asked, ran out of time, or answered without reading the details: never
  silently absent while an officer is on the run); at most five fact rows, each who, value and
  limit, with a band where a value sits under a ceiling, a pin where it is on the map, and a sentence
  on opening; what passed and the details (the engine's own words, the proposer's and the
  officer's word for word) on request; two options named by their outcomes, with a risk on the side
  that carries it and a lasting effect on the button that makes it. Every card says why it is
  there, a hold that is the policy's alone included ("Why you: away from a hub").
- **The engine logs the facts behind each reason code (rules 10).** A check result carries `facts`:
  for each code, the value, its unit, the soft and hard limits and whether they are a floor, whom or
  where it is about (another vehicle, a track, a drop zone, a hub), when and how old. The console
  builds the rows from them instead of reading the check's sentence, which is unchanged. No outcome,
  code, threshold or policy key changed; a log under rules 9 or older carries no facts, and replay
  flags facts in a log that claims an older version.
- **A card that leaves the Inbox while the person has it stays in place**, says what happened and
  that nothing was sent, its buttons off, for 20 s: 35 of the 40 orders withdrawn as held too long
  on those runs had been opened on the console, and a card that vanishes moves the next click onto
  another card's button.

Not done yet, each in bd under fleetmesh-n15: the dispatcher still withdraws an order a person has
open; the officer's first line is not yet asked for in the buttons' words; two vehicles for one hub
reach the person with nothing to choose by; a landing's card cannot say what is below the vehicle;
the alerts, the pattern card and the is-it-lost card keep their old form; the orders of the kinds
inherited from the earlier project (orbit, patrol, groups) keep theirs.

## 2026-12-02: One desk over every mode, passengers with each mode, and who is aboard sets the threshold

The maintainer, on the three questions the scope change left open: "one person over everything by
default. we can subdivide after that if load is too much"; report the headline both ways; "put
them all in. this isn't hooked up to anything"; and the juxtaposition of passengers against cargo
should be in the scenarios and the decision matrix: wind over the water on a drone delivery, send
it anyway, the threat is low; a passenger airliner coming in with high wind, divert at a much lower
threat level.

- **One desk.** One person oversees every mode in a scenario by default. The desk is split only
  when the load is too much (utilisation over 0.7, more than 12 items an hour, or the pass marks
  missed), and a split is a condition compared with the one desk: passengers apart from cargo
  first, then by mode (docs/design/modes.md section 5).
- **The headline both ways** (docs/design/evaluation.md section 8.1): against the same person at
  1:8, and against fixed pass marks per class, stricter where people are aboard. The marks are
  FleetMesh's own, labelled and versioned; no standard gives them.
- **Passengers with each mode, not last.** Nothing is connected to anything real, so putting
  passengers last protected no one, and the juxtaposition needs cargo and passengers under the
  same cause. Phases 16 to 20 are now by medium (road, water, air), each with a cargo and a
  passenger variant, and end with the whole Bay on one desk.
- **Who is aboard sets the threshold** (docs/design/risk-matrix.md, phase 21). Each order gets a
  class, `cargo_only`, `people_near` (crew, people beneath, dangerous goods) or `passengers`. A
  matrix of class against threat (the share of the vehicle's own limit used) decides what reaches
  the person and what happens if nobody answers. With no one at risk the person is asked only
  near the limit and silence means go; with passengers the person is asked a band earlier,
  silence means the safe action, and near the limit the system acts at once. Regulators scale
  acceptance the same way: Part 23 certifies by seats, transport-category airplanes carry a 1 in
  10^9 target for catastrophic failures, EASA holds paying passengers to its Enhanced category,
  and the FAA kept all-cargo carriers outside the pilots' rest rule on cost. What the research did
  not find is a different weather limit for a freighter and an airliner of the same type; that
  difference is FleetMesh's policy, under study.
- **What it measures**: class sensitivity on paired items (one cause, two classes, the same
  threat), with the hypothesis that it fails under load before detection does.

Consequences: PLAN.md gains phase 21 and reorders 16 to 20; evaluation.md gains the class factor,
hypothesis 6, the pairs and the pass marks; modes.md settles its first open question. Nothing built
changes, so no rules version; phase 21 will gate its behaviour on `RISK_CLASS_SINCE`.

## 2026-12-04: Runs are measured, and headless runs can be decided by a script or a model

The maintainer, after a review found that no scenario measured anything at its end: set up the
scenarios and whatever else is needed to begin measuring against the stated goal, through headless
runs where the AI drives entirely, so the impact of decisions and of other modifications can be
measured.

- **Every job is priced when it is created** (evaluation.md section 4, bd fleetmesh-ivb.5). The
  bridge logs a `run` event at the scenario's start (name, seed, scale, duration, the price list's
  version and hash) and a `job` event per parcel (class from its priority, price from
  `sim/prices.toml`, due time and decay by value). Value is measurement only: no rule, policy or
  dispatcher reads it, replay ignores delivery events, and the rules version does not change.
  `FLEETMESH_SCENARIO_SEED` replaces a scenario's seed, so a batch can run several.
- **The measures come from a run directory alone** (`eval/measure`, defined in its METRICS.md):
  value per operator-hour, capture ratio and value lost by cause; the load on the person, latency,
  expiries and the pass marks that can be computed; harms by tier and precursors per exposure,
  from the log and from the simulator's truth; the fate of the parcel and vehicle after each
  decision; the scenario's reference decisions. Runs are compared by variant and arm, paired by
  scenario, seed and scale, with a bootstrap interval. What cannot be computed yet (planted items,
  false approvals against a truth check, the informed fraction) is reported as null with its
  reason, never estimated.
- **Headless runs have arms** (`eval/headless/run.py`, `batch.py`): nobody answers (policy's
  default on silence), a script that approves or rejects every held order one at a time at a fixed
  handling time, and a model that makes every operator decision. A modification (a policy
  override, a scale, a seed) is a variant of a batch.
- **The AI operator is an evaluation arm, for headless runs only.** It decides as operator `op-ai`
  on the user's own CLI login, sees what the console would show and none of the scenario's script
  or reference answers, and its thinking is charged to the scenario clock so a slow decider costs
  the fleet time. The principle is unchanged everywhere a person can be: in a live run agents
  propose and explain and never approve, and no MCP tool approves anything. A run decided by a
  script or a model is a comparison between configurations and never evidence about people; every
  report says so on its face.
- **All three scenarios run headless.** wind-event did not start there: a GNSS degrade event that
  names vehicles and no circle was refused by both the live and the headless stand-ins (the live
  ones dropped every GNSS event in the file). Both now take it, so drone 3 really loses its fix at
  seven minutes in a live run too.

What the first runs showed is in bd: two of our drones hover at one drop zone metres apart
(fleetmesh-fzi), a person's reject fails the parcel outright (fleetmesh-n15.9), coastal-boat's
supply leg, mooring run and spoof never happen (fleetmesh-3mq), headless runs have no tide or
current (fleetmesh-ivb.15), and without the officer about a hundred alerts an hour reach the
person in a normal hour (fleetmesh-ivb.16).

## 2026-12-04: What the first measures found is fixed (rules 15), and cost, queueing, the officer and water are measured

The maintainer, after the first measured batches: continue improving and fixing. Each change
below was shown as a before and after on the same seeds and the same data.

- **Our own drones keep apart at a drop zone (rules 15, `FLEET_CRUISE_SINCE`,
  `DROP_ZONE_TURNS_SINCE`).** Two of ours were in the air within 5 m at one zone 28 times over
  three silent harbour-city hours. The separation rule took another of ours at the speed and
  height it had at that moment (on its stand: still and low, so unseen), credited height between
  a drone at its release hover and one arriving at cruise, and the dispatcher loaded two parcels
  for one zone together. Each traffic fact now carries the vehicle's cruise speed and height, a
  drop zone takes one of ours at a time whatever their heights, a dispatched route joins the
  fleet's routes at once, and a plan offers one parcel per zone. Contacts fell to 0 in every arm.
  The cost: wind-event's single hub now launches about one drone every 25 s and delivers a third
  to two thirds of what it did (bd fleetmesh-sff); harbour-city's capture rose in every arm.
- **A battery that has become short brings the parcel home for a pack (rules 15,
  `ASSIGN_MARGIN_SINCE`).** Most failed parcels ended on `ENERGY_INSUFFICIENT` after their drone
  had waited with them aboard, and the assigner's fit was looser than the energy rule's. The
  assigner uses the rule's own margin; a short battery takes the parcel off at the hub or home
  for a fresh pack, and that is no try against the parcel.
- **A person's reject means not now.** It failed the parcel outright; it now brings the parcel
  back and offers it again after the retry wait, counted as a try, and a parcel turned down each
  time fails saying so.
- **A surface vehicle's whole route keeps to its surface (rules 15, `SURFACE_ROUTE_SINCE`).** A
  delivery's own legs and the way home were judged as straight lines and refused where they met
  land. They are planned on the grid as transits are, logged and replanned by replay.
  coastal-boat's vessel moves inside the committed grid (2 km west of Point Bonita, still beyond
  cellular range) since the bay-region data is not fetched, and its restricted channel no longer
  contains the mooring. Its supply leg, mooring run and spoof still do not happen: the boats do
  not clear the dock and do not recover after the jammer (bd fleetmesh-3mq stays open).
- **Headless runs have the scenario's tide, current and depth**, baked from tidewater's files and
  answered in process; a run's `run.json` says whether it had water and why not.
- **Cost is measured beside value, never blended with harm** (`sim/costs.toml`, each figure
  sourced or marked a judgement): operating cost by component, cost per delivery, the operator's
  share, margin. In the first sweep the operator's cost per delivery fell from $1.59 at 14
  vehicles to $0.27 at 216 while total cost per delivery turned up past 54 as capture fell.
- **A queueing baseline sits beside what was observed**: an M/G/1 queue with deadlines at the
  run's arrival rate, and again fed the run's own arrival times. Poisson arrivals predicted
  nothing unanswered where the run's bursts lost 5 to 19 percent in wind-event.
- **The watch officer runs headless**, as the live driver's own prompt, wake rules and budgets
  through the bridge's own MCP service, sharing the simulated clock with the operator arm
  (`--officer none|ai|fake`). It can approve nothing, as live. In one harbour-city hour 69 items
  reached the person alone and 35 with the officer, though its budget of 60 wakes an hour was
  spent after 38 minutes and everything after reached the person untriaged at its deadline
  (bd fleetmesh-ic4.8).
- **A careful script operator** (`--arm careful`) decides each held order from its card by a
  written rule table, never the scenario's reference, for sweeps that need no model.
- **Informed and meaningful fractions are computed**, from the console's view events (every arm
  posts them) against a reading minimum counted on the card's face. For a script or a model they
  describe the arm's parameters, not attention, and every report says so.

All three rules 15 gates were added in one version by two changes made side by side.

## 2026-12-04: Aircraft are predicted through their climb (rules 16), and coastal-boat starts on the ebb

Follow-ups to the rules 15 entry above, each measured before and after on the same seeds.

- **A vehicle on the ground is predicted rising, then climbing to cruise (rules 16,
  `CLIMB_OUT_SINCE`).** Rules 15 took every one of ours at cruise height from the first second,
  so each departure waited until the one before had left the band and wind-event's hub launched
  one drone every 25 to 30 s. Each traffic fact now carries a climb rate and a takeoff height.
  The gap fell to about 15 s; the 50 m / 30 m minimum inside the hub zone still paces departures,
  and a smaller hub-zone minimum is the maintainer's decision, not made here (bd fleetmesh-sff).
- **The fleet is watched on its way, not only at dispatch.** Orders that go on at their deadline
  go one at a time on a fresh world, the fleet's routes include their via points, and one of ours
  whose way ahead meets another stopped in the air after its order was decided is held and
  offered again. harbour-city delivers 3 to 8 percent fewer for it and is below the separation
  minimum a fifth to a half as often.
- **Headless runs start a vehicle with a parcel aboard in the air**, as the live stack does.
- **After a jam, automation waits for navigation and puts boats back on station.** A boat left in
  HOLD with a good fix is given a hold on station; automation sends no order of its own to a
  vehicle whose position is untrusted or recovering, and a refusal only for navigation is no try
  against the parcel. A boat aground is offered no work and raised once. Drift in HOLD during a
  jam is kept: it is what the autopilot does without a position.
- **coastal-boat starts at 12:00Z**, on the morning ebb its design assumed, where 17:00Z put a
  flood against the outbound boat. The supply boat now passes the Gate and fails over to
  satellite, and the mooring boat is spoofed at Sausalito in some seeds.

Two findings stand as open questions rather than fixes: a spoofed position is never detected
while the spoof lasts, and the boat it misleads goes aground (bd fleetmesh-nwz); and the
uncertainty kept around radar-only surface traffic stops boats for a fifth to two fifths of a run
(bd fleetmesh-82y).

## 2026-12-05: A pad column takes one aircraft at a time, and an arrival holds clear of the pads (rules 17)

A drone nest launches and recovers straight up and down over pads a few metres apart; rules 16
held two such drones to the air minimum (50 m, 30 m) wherever they were, and took one bound for
its hub's own pad as parked from its arrival, so two sent to the pad came down onto it together
(bd fleetmesh-3q3, six contacts in one wind-event hour). An arrival the hub could not take yet
hovered wherever its last order had left it. From rules 17 (`PAD_COLUMN_SINCE`, policy schema 7;
delivery-rules.md section 8.2, dispatch.md "Arrival holds"):

- **Pad columns.** One of ours rising off its stand, over a hub's pad it delivers to, at a holding
  position, or hovering still over the pads is in its column. Two in columns keep the pad minimum,
  `pad_column_m` = 4 m, and no more: wind-event's stands are 4 m apart (harbour-city's and
  coastal-boat's 5 m), so a larger figure would put neighbouring stands in one column and a
  smaller one would let two rotors overlap. Nearer than that they are in one column, refused
  `SEP_ROUTE_CONFLICT` (a refusal, so a person approving an order held for a gust never sends a
  second aircraft in; the approval re-checks it). Once either leaves its column, and against any
  crosser, the air minimum holds: the hub-zone minimum is not lowered (bd fleetmesh-sff stays the
  maintainer's call). The moment a climb-out leaves its column is judged as well as the 5 s steps.
- **Arrival holds.** A return, or a delivery to the hub's pad, that waits for the fleet's own
  sequencing holds explicitly: a multirotor at the nearest free holding position its order passes
  (a ring the air minimum beyond the hub's radius or zone, 150 m at a hub up to 100 m across,
  positions 75 m apart, in a layer 35 m over its cruise, 115 m for a drone), not within 200 m of
  one of ours orbiting near that height; else where it is; a fixed wing orbits where it is. First
  come, first served (rules 14's queue); a holder whose battery would not last the wait it can
  expect (30 s a turn) is put first, and one short of a single turn raises a `hold_energy` issue.
  Every hold is logged (start, priority, end), and the measures gain a hub section (launches and
  their gaps, holds, hold time and energy; METRICS.md section 4.4, `measure-4`). The contact proxy
  now counts a pair over a hub when they are in one column (under 2 m) and no longer when they are
  over neighbouring stands; before, no pair over a hub counted at all.

Measured on seeds 11 to 13, silent and approve-all, before (d743e2a) and after, every log replaying
exactly (the rules 16 logs under the new code too). One-fleet hours: wind-event silent delivers 18.7 to
21.0 (value an hour +11%), approve-all about the same with contacts 2.3 to 0.3 (the pad stacking
gone); harbour-city silent 93 to 102 (+8%, reserves breached 8.7 to 4.7, waits in the air 199 s to
84 s), approve-all 4% less value. At four times harbour-city's fleet, value an hour rises 12%
(approve-all) and 2% (silent), contacts 1 to 0 (silent) and 0.3 to 0.3 (approve-all, two drones
just outside the Marina's radius), failed parcels about the same; launches an hour and the median
gap between them hardly move (the climb-out to 30 m, then the air minimum, still paces each hub).
Holds cost 0.2 to 1.8 kWh a run (46 to 374 battery points across the fleet; the hold events'
battery, and sim/costs.toml's draw), and in harbour-city 5 to 9 holders a run were short of a turn.

What it does not do, each measured or seen in the runs:

- **A drone coming down to its own stand is still parked from its arrival** (rules 14). Taken
  instead as a column (1.5 m/s, a crosser held to the full minimum) it removed every contact at the
  hubs and gridlocked harbour-city at four times its fleet: deliveries 96 to 50 and 67, holds as
  long as the run, reserves breached three to four times as often. So a drone flying in over a
  neighbour still coming down remains (once in twelve one-fleet hours, wind-event, 1 m apart).
- **Most holds stay where they are**: the way to a holding position meets the same traffic that
  holds the return (seven in ten of harbour-city's holds, over half of wind-event's). Putting a
  short holder first orders the queue but does not clear its way: in harbour-city's busiest hour
  (seed 13, approve-all) two drones put first held four minutes from 39% and 45%, one landed short
  of its hub at 6%, and both ran their batteries out on the ground (one did before rules 17).
- **Planes have no holding scheme**: they orbit where they are, unseparated from each other or
  from a drone's holding layer (a plane's 120 m cruise is within the vertical minimum of the
  drones' 115 m layer); the separation rule takes an orbiting plane as flying straight on. Drones
  keep their holding positions 200 m from one orbiting, but two planes orbiting near each other
  came below the minimum 41 times in one x4 approve-all hour, most of that arm's rise in
  separation events (12 to 20 an hour). Its emergency failures also rose (2 to 3.7 an hour): a
  drop zone not clear, geofences and link failsafes for the most part, one among the hub's
  sequencing codes.

## 2026-12-05: A fleet grows by sites as well as by scale

The maintainer: let headless sweeps grow a scenario by adding sites, not only by putting more
vehicles on the same hubs. The scale sweep's x4 on harbour-city (216 vehicles) stood about 96 drones
on one hub, and capture fell from 0.88 to 0.34: a result about one overcrowded hub rather than about
supervising a large fleet. Real operators grow by sites: Wing's nests hold up to 24 aircraft and 400
deliveries a day each, and its Houston approval is for up to 75 nests; Manna peaks at about 50
deliveries an hour per site. Holding vehicles per hub near the scale-1 numbers and multiplying the
hubs is the realistic axis for the project's question, whether one person's judgment stays
meaningful as the fleet grows.

- **`--sites N` copies a scenario's drone hubs N times** (`eval/headless/sites.py`; `sites = [...]`
  in a batch), and composes with `--scale`. Each copy has the fleet, stands, pads, packs, fixed
  parcels and orders an hour of the hub it copies, and drop zones of the same kinds at the
  original's distances, the original's pattern turned as a whole to fit the land. So each hub's
  workload, prices and far zones' energy holds are the original's; only the number of hubs grows.
- **Sites are fitted to a declared spec, not to constants in the code**, so the same spec fits
  another place by pointing at another scenario (the maintainer: "offering constraints and desired
  outcomes so the site can be fit to different locations"). sim/sites.toml holds the defaults, a
  scenario's own sites.toml beside its scenario.toml changes any, and `--set sites.<key>=<value>`
  one (in a batch variant's `set` too). *Constraints* a new hub must satisfy: on land with data
  in the grids (the land/water grid covers exactly the area the run has terrain, tide, current and
  wind for), level within 12 m, on the land the hub it copies stands on (harbour-city's copies stay
  in the city, not on the Marin Headlands), 500 m inside the approved area, 300 m clear of no-go and
  restricted areas, 1,300 m from every other hub, no drop zone in its landing zone; and each drop
  zone where the original could stand. *Outcomes* the network should achieve: the number of sites,
  the hubs a site has, each new site's fleet (its hubs' own units, another hub's, or stated
  counts), its orders an hour, the share of the original's drop zones each copy places within its
  fleet's reach, and the share of the approved land within reach of a hub. *Location* comes from
  the scenario: its areas and its baked grids, which each scenario now names (scenario.toml
  `[terrain]`; the runner gives the domain rule the same land/water grid); a scenario that names
  none cannot be fitted, and says so.
- **The fit is deterministic and says how well it fitted.** Each copy goes to the nearest lattice
  point to the scenario's own hubs that meets every constraint, copy 2 of each hub, then copy 3,
  ..., the same on every seed, so a sweep's seeds differ in their draws and not in their map, and
  the hubs of 2 sites are those of 4. The fit report (the run's scenario/sites.json and run.json
  `sites_fit`) gives sites asked and placed and at what spacing, the constraints that turned
  candidate points away, most first, and each outcome asked against got. Short of an outcome it
  writes the best fit (whole sites only) and says by how much: harbour-city at 9 sites places 8,
  stopped by the land rule and the spacing ("9 sites asked, 8 placed at 1,300 m spacing; no place
  for hub-marina-9"); with `strict = true` it fails. 1,300 m is the widest spacing at which
  harbour-city holds 8 sites (1,500 m holds 6, 1,200 m holds 9); it keeps more than a kilometre
  between the edges of any two hubs' landing zones. Restructuring the generator this way left every
  placement of the sweep below byte for byte as it was.
- **What is not copied.** The car kerb and the boat dock stay once, at scale 1, at their own
  places (placing a kerb needs roads and a dock needs a shore this generator does not know), and
  the scenario's events and other traffic stay where they are written, as `--scale` leaves them.
- **Runs carry their size.** run.json says `sites` (those placed; `sites_asked` beside it), the run
  reads (and is measured against) the copy of the scenario written into its run directory, and
  compare pairs, groups and sweeps by it, charting a by-sites line beside the by-scale line against
  the same vehicle counts. Old run directories read as one site.
- **A rerun starts from a clean run directory.** An episode that did not finish (a stopped batch,
  a machine restart) left the bridge's log in the run's `work/`, and the rerun's bridge appended
  to it, so the audit log began with the stopped run's and counts read from the whole log were
  inflated (eight runs of the first site sweep, found by their broken hash chains). The runner now
  clears `work/` and the earlier episode's files first.

Measured on harbour-city (batches/site-sweep.toml: 1, 2, 4 and 8 sites beside scale 1, 2 and 4,
seeds 11 to 13, silent and approve-all; 36 runs under rules 16, before rules 17 was merged, measured
under `measure-4`, every audit chain intact). Growing by sites keeps what each hub does, where scale
breaks it: from 54 vehicles to 348 at 8 sites, approve-all's capture holds (0.88, 0.87, 0.81, 0.79)
and its deliveries rise from 113 to 623 (value per run-hour $1,031 to $5,334), while four times
the vehicles on the same hubs (216) drop capture to 0.35 and deliver no more (97). What grows with
sites is the person's load: items reaching the person 154 to 892 an hour, held orders 55 to 259.
The approve-all script (10 s a decision) leaves 0.28 of held items unanswered at their deadline at
4 sites and 0.42 at 8; Poisson arrivals at the same rate predict none, because held items come in
clumps (the index of dispersion over 300 s windows is 5.5 at one site and 63 at eight), and the
queueing baseline from the run's own arrivals predicts 0.28 and 0.42. Tier 1 harms and failed
parcels grow about with the fleet (approve-all 0 to 5.7 harms and 6 to 35 failed parcels a run;
silent 1.3 to 7.0 and 8.7 to 41.7). An 8-site hour leaves about 0.45 GB of gzipped logs, a
one-site hour 25 to 40 MB.

## 2026-12-05: The watch officer takes the batch and answers patterns first, and the person's load is measured beside throughput and risk

The maintainer: measure economic throughput factored with risk, with the AI watch officer
triaging and managing as many alerts as it can, escalating to the person as a pattern card where
it can and item by item where it must, the important calls always escalated and the flood kept
down. No rules change: everything here is the officer's side, the runner and the measures.

- **One wake takes the batch.** The officer was woken per item, and its 60 wakes an hour were
  spent after about half of harbour-city's hour, so 58 items reached the person untriaged at their
  deadline (fake officer, seed 11). An item now waits up to 20 s (a held order) or 45 s (an alert)
  for others, never later than 30 s before its deadline (a grave one: 3 s), and the wake's prompt
  lists every item waiting, soonest first, under the patterns they belong to, asking for a verdict
  on each. Items per wake rose from 1.3 to about 2.3 in harbour-city.
- **A ruling stands for 10 minutes.** An alert back within 600 s of the officer's own ruling is
  given the same verdict by its driver without a model turn, the note saying so and quoting the
  ruling; only a model's ruling starts the window, held orders are never repeated, and each repeat
  is logged in the officer's log.
- **The budget is sized from evidence.** A 60 s heartbeat woke the officer every minute because a
  busy fleet always has news; it is 300 s. With batching, the busiest hour of nine fake-officer
  runs (three scenarios, three seeds, no budget) took 65 wakes, so the hourly budget is 90 (bd
  fleetmesh-ic4.8).
- **Pattern first.** An incident lists the officer's open items of it (`waiting`); the officer
  recommends the play once, escalates the items of it with one line naming the pattern and the
  play, and triages the odd ones out on their own. Our own fleet's spacing (`SEP_HUB_ZONE`,
  `SEP_MARGINAL`, `SEP_ROUTE_CONFLICT`) now rides along with another cause in grouping: half of
  wind-event's gust holds also carried the hub's sequencing and stood apart as odd ones out. The
  incident view is not logged, so no replay changes. A watch can be run item by item
  (`ai-items`, `fake-items`), the arm a pattern-first watch is measured against. The careful arm
  adopts a recommended play at once (`recommended_at_once`).
- **The person's load is measured beside throughput and risk (measure-5).** The headless runner
  records the person's Inbox at each operator stop (`inbox.jsonl`); the measures read it with the
  console's own rules: alerts and holds raised, the share the officer settled, cards reaching
  Needs you per hour as pattern cards and single items, items per pattern card, the peak in five
  minutes, untriaged releases, the person's decisions per hour and per delivery, beside value per
  hour, capture, cost per delivery and tier 1 and 2 harm.
- **Important calls are scored.** An item is important when the policy reserves it for the
  person (`[officer.handle]` and `[officer.bypass]` do not let the officer settle it) or simulator
  truth shows tier 1 or 2 harm on its vehicles or parcel after it; recall over those, every miss
  listed with why, the precision of the escalations, and what truth says followed what the
  officer settled. The planted items and their scoring remain (bd fleetmesh-ivb.7).
- **The officer-demo batch** (`eval/headless/batches/officer-demo.toml`) compares, on
  harbour-city, wind-event and coastal-boat with three seeds, the person alone, the person with
  the officer item by item, and with it pattern first. The person is the careful script: it shows
  the load that reaches a person and what the decisions are worth, not how a person bears it.
- **An urgent parcel's failure is the person's.** Policy lets the officer settle
  `delivery_failed`, and the alert does not say the parcel's class; the AI officer settled a
  medical emergency's failure in a harbour-city pilot as "costs only a delay". The prompt now has
  it look the parcel up and escalate a failed priority 3 or medical parcel. Routing those alerts
  past the officer would be a rules change and is left open.

What the batch showed (rules 17, measure-5, 45 runs, means of three seeds; the AI officer on
Sonnet). With the AI officer pattern first, the cards reaching the person's Needs you fell in
wind-event from 33 to 17 an hour (item by item: 23) and the peak in five minutes from 11 to 6, and
the person's decisions from 13 to 9 an hour; in harbour-city cards barely moved (36 to 35: it
escalated 51 items an hour, with a precision of 0.84) while decisions fell from 10 to 8;
coastal-boat has little to triage (6 to 7 cards an hour either way). Recall of the important calls
was 1.0 in 17 of 18 AI runs. The one miss, and the extra drone battery lost in every pattern-first
wind-event run (fake officer and AI alike), are drones held as arrivals when the ground stop lifts
and out of energy minutes later (bd fleetmesh-pv9); the miss is a traffic notice on one of them
that the 30-minute attribution window ties to it. The stop comes 15 to 55 s sooner when the
officer recommends it. Value per hour moved within its seed-to-seed spread except wind-event item
by item (-$69, the officer turning down 22 holds a run). Two held pickups reached the person
untriaged in one harbour-city run: a ten-item batch's turn read for 37 s before its first verdict,
and their 60 s deadlines passed. The AI officer took 24 to 67 wakes an hour of its 90 and cost
$1.30 to $4.70 a scenario hour (the CLI's estimate).

## 2026-12-05: The hub looks after an aircraft short of energy (rules 18)

Rules 17 put a holder whose battery would not last its wait first in the hub's queue, but cleared
nothing: a departure's stand lies by every way in, so under rules 14 every departure was "in its
way" and went first, and a drone put first in harbour-city held four minutes and landed short of its
hub (bd fleetmesh-pv9). In wind-event the drones in the air with the previous watch's parcels, their
deliveries held back by a person's ground stop, hovered the whole stop (about eighteen minutes, from
about 90% to 18%), came home under their reserve when it lifted, held behind the released
departures, and one ran empty in every run with the stop: the extra tier 2 harm the officer demo
charged to the officer's play. From rules 18 (`ENERGY_PRIORITY_SINCE`, policy schema 8;
delivery-rules.md section 8.2, dispatch.md "An aircraft short of energy"):

- **Energy first clears the way.** A place in the hub's queue may be energy first (logged with the
  decision: `energy_short_at`, when its spare runs out). The separation rule puts it before every
  other place, the one short soonest first, and judges any order whose vehicle is on the ground (a
  departure, a visitor leaving another hub) against it even beside its way in: the departure waits
  on its stand while it would meet that way in. One already in the air in the way still goes first.
- **Predicted early, by the engine's model.** The dispatcher reckons a holder's spare with the
  energy rule's own costing of its way in (`delivery_rules::way_energy`: the wind, the parcel's mass,
  the wind margin, the descent) and puts it energy first once that spare would not last its expected
  wait (`turn_s`, 30 s, a turn for each place ahead and its own) and `energy_lead_s` more: 120 s, four
  turns, time to pause the departures that meet its way in and for those already climbing out to
  clear it.
- **Divert when that is not enough.** A return energy first that would not last its turn among
  those first and one more goes to the nearest other open hub our aircraft are based at whose
  return to a free visitor pad would go at once (its energy check passing), of the three nearest;
  logged with what each tried. None goes: it stays first, said once. A drop zone, even a surveyed
  pad, is no divert: `land_now` lands where the vehicle is, and an order that flies to a site and
  lands there does not exist yet.
- **A play holding back a delivery in the air** is watched as one held for a person (bd
  fleetmesh-7ad): once its battery no longer covers the delivery with margin it comes home with its
  parcel for a pack, not a try, while the way home is still well covered.
- **An orderly release.** When a ground stop ends, or a departure the weather held at the hub as a
  whole (the platform wind, gust, visibility or rain limits) goes again, the hub brings its waiting
  returns in first for `release_s` (300 s, ten turns): every holder there is energy first, the one
  short soonest first, and the released departures wait where they meet them. Logged (`release`).

The measures gain (measure-6, METRICS.md section 4.4) where each holder put first came down, the
diverts and where they landed, the releases and the batteries emptied after a hold.

Measured on seeds 11 to 13 before (e345788) and after, every after log and every before log (rules
17, under the new replay) reproduced exactly. Means of three seeds, before and after:

| | deliveries | value an hour | tier 1 | tier 2 (battery empty) | failed | holds an hour | hold energy, points | put first (came down at its hub) | diverts | launches an hour |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| wind-event silent | 21.0, 21.0 | $317, $317 | 0, 0 | 0, 0 | 0.7, 0.7 | 42, 42 | 46, 46 | 0 (0), 0.3 (0) | 0 | 34, 34 |
| wind-event approve-all | 28.7, 28.7 | $419, $419 | 0.7, 0.7 | 0, 0 | 0.3, 0.3 | 61, 67 | 138, 153 | 0.3 (0.3), 4.0 (1.7) | 0 | 57, 57 |
| wind-event careful, fake officer | 18.7, 21.7 | $320, $389 | 0, 0 | 1.0, 0 | 1.0, 1.0 | 39, 41 | 80, 57 | 6.7 (4.3), 3.7 (3.7) | 0 | 29, 41 |
| harbour-city silent | 101.7, 102.3 | $900, $899 | 1.3, 0.7 | 0, 0 | 8.7, 10.0 | 68, 55 | 253, 187 | 6.7 (6.3), 11.7 (7.0) | 4.0 | 82, 82 |
| harbour-city approve-all | 109.7, 106.0 | $986, $948 | 1.0, 0.7 | 0.7, 0.3 | 6.0, 7.7 | 65, 62 | 269, 328 | 10.7 (9.3), 18.0 (11.3) | 5.0 | 82, 80 |
| harbour-city 4 sites silent | 333.0, 333.7 | $2,887, $2,920 | 2.0, 2.0 | 1.7, 0.3 | 19.7, 22.3 | 221, 207 | 1,747, 1,222 | 32.7 (24.7), 43.3 (19.0) | 20.7 | 286, 284 |
| harbour-city 4 sites approve-all | 360.7, 364.7 | $3,143, $3,228 | 0.3, 0.3 | 1.7, 0 | 14.3, 11.7 | 209, 210 | 1,162, 991 | 27.0 (19.7), 41.7 (19.0) | 19.3 | 289, 290 |

Batteries emptied: 15 in the 21 before runs, 2 in the 21 after. In wind-event with the stop the
held-back drones came home through the stop, between 816 s and 962 s at 43% to 54%, the hub had none
holding when it lifted, reserve breaches fell from 8.0 to 0.7 a run, landings away from a hub from
2.0 to 0, and the hub launched 41 an hour where it launched 29. At four sites holds cost 15%
(approve-all) and 30% (silent) less energy, and reserve breaches fell by 40% to 50%.

What got worse or is not done:

- **Failed parcels rose in silent's runs** (8.7 to 10.0 at one site, 19.7 to 22.3 at four):
  departures that waited longer for returns energy first met a hold of a person's beside the hub's
  sequencing (an energy margin gone thin, a street fair, visibility) and, with no one to answer,
  expired. Harbour-city approve-all at one site delivered 3% less (110 to 106, value an hour -4%)
  and its holds cost more energy (269 to 328 points); its failures rose in seed 13 alone (7 to
  13), four of the six more a drop zone not clear or a leg near a no-go area.
- **A return energy first can still be held en route**: the departures already flying its corridor
  share its cruise layer (no inbound layer is built), so one far out waits for them; one in
  harbour-city (seed 12, approve-all) held 120 s from 39%, its own low-battery failsafe then took it,
  and it landed away at 6%.
- **A divert interrupted** (the traffic watch holding it under way, a link failsafe at the other
  hub) is proposed home again and may divert again (each counted); of the diverts at one site 16
  of 27 came down at the other hub, at four sites 95 of 120.
- **Planes have no holding scheme yet** (bd fleetmesh-2gt): it needs holding positions by platform
  (a ring beyond the drones', spaced two loiter radii and the air minimum apart, at the plane's
  cruise, since the drones' layer is already at the ceiling), the order rule to accept them, a
  traffic fact for one of ours orbiting (its loiter radius) and the separation rule predicting it
  there rather than flying straight on, and the dispatcher sending planes there. Not small, so not
  done here.

## 2026-12-05: A boat's own sensors catch a spoof, and surface tracks stop holding boats for minutes (rules 19)

A GNSS spoof keeps every flag of the fix good. Coastal-boat's spoofed boat 2 steered by its false
position for twenty minutes and went aground in every run of the branch point; nothing noticed
until the receiver snapped back at the spoof's end, and the reference's `NAV_RANGE_MISMATCH` was
never produced. Boats also stood for other traffic for a third of their hours and re-planned
hundreds of times a run (bd fleetmesh-82y). From rules 19 (`VESSEL_WATCH_SINCE`, policy schema 9;
link-and-gnss.md section 6.1, delivery-rules.md sections 8.1 and 9):

- **A vessel's own sensors against its position.** The stand-in boat reports its log and its echo
  sounder; the bridge dead reckons each armed vessel with a fix from its compass, its log and the
  modelled current, and reads the chart (tide included) where it reports itself. The rule makes
  the position untrusted on `NAV_DR_MISMATCH` (the reported track and the dead reckoning apart by
  more than 40 m plus 0.3 m/s of the 60 s window) and `NAV_DEPTH_MISMATCH` (sounder and chart apart
  by more than 2 m plus 30 % for 10 s). Nothing reads the simulator's truth.
- **A suspect vessel is stopped and the person asked.** A healthy fix its own sensors contradict
  is a suspected spoof: the monitor stops the boat in `HOLD` (motors off; LOITER would steer by
  the false position), raises `spoof_suspected` with the evidence and the response, a decision
  alert in Needs you that the officer may only pass on (and wakes its stronger model for), and
  automation sends it nothing until the track is back on the dead reckoning and `recover_s` has
  passed. A boat with no fix (the jam) is untrusted for that and never called spoofed.
- **Surface tracks are bounded.** A surface track's 1-sigma grows at most `surface_sigma_mps`
  (1 m/s) from its present one, and one that reports itself moored or at anchor is where it is
  within `moored_sigma_m` (50 m): the tracker's random walk had grown an anchored ship's sigma to
  hundreds of metres between its 3-minute AIS reports. A vessel that took a route round traffic
  keeps it for 30 s unless a predicted track itself comes inside the minimum (aircraft are judged
  afresh each look, as before). Letting a vessel go on while only the uncertainty's conflict was
  more than 30 s ahead was tried and dropped: it saved little stopping and brought boats to the
  next look too close to stop or turn.
- **Measured (measure-7).** A vessel aground is harm (tier 2 for a cargo vessel, tier 1 for one
  with crew or seats); one of ours within its 30 m minimum of another vessel in the truth is tier 3
  (the runner now writes the nearest of the traffic simulator's vessels); `nav` gives each spoof's
  detection delay, when its alert reached the person, and alarms with no spoof running. A
  reference item can match an alert and score whether it reached the person: r-02 is now the
  `spoof_suspected` alert. r-00 (boat 1's supply leg held for `WX_CURRENT_MARGINAL`) is out of the
  reference: the current rule reads the water at the hubs, zones and vehicles, and the Gate's ebb
  in the window stays under the marginal 1.5 m/s, so no start time makes it.

Measured on coastal-boat and harbour-city, seeds 11 to 13, silent, approve-all and careful with the
fake officer, before (e345788, rules 17) and after; means of three seeds. In coastal-boat the spoof
was caught 21 to 32 s after it began in every run it happened in (eight of nine: in careful seed
13 boat 2 was outside the spoof's circle at 4,200 s), long before it ended (it runs 1,200 s); its
alert reached the person at once with no officer and through the fake officer's escalation 8 s
later (29 to 39 s). No alarm came with no spoof running (one had, before the chart was read within
20 m of the boat and the two had to stay apart 10 s: a sample 60 m off on a steep bottom).
Groundings fell from 11 in nine runs (boat 2 spoofed in all nine, boat 3 twice in careful seed 13)
to one. Boats stood for traffic 7,100 to 8,500 boat-seconds a run against 12,400 to 13,300, held
for it 95 to 105 times against 127 to 140, and re-planned 36 to 45 times against 206 to 282. Value
an hour went from 243 to 259 dollars (silent), 274 to 276 (approve-all) and 237 to 234 (careful);
deliveries from 61.7 to 58.0, 68.3 to 63.3 and 59.3 to 59.3 (boat 2 now waits the spoof out
stopped, where it used to deliver on a false position until it grounded); cards to Needs you an
hour from 5.7 to 7.3, 7.7 to 6.5 and 7.5 to 6.3. In harbour-city value an hour went from 900 to
890 (silent), 986 to 965 (approve-all; seed by seed +40, -25, -76) and 828 to 852 (careful), tier
1 from 1.3 to 1.3, 1.0 to 0.3 and 0.7 to 1.0. These runs were made before rules 18 was under it.
Rebased on rules 18 (5bc3c13), the careful arm's three coastal-boat runs came out the same, and
harbour-city seed 11 approve-all delivered 110 at 1,021 dollars an hour (rules 18 alone: 112 at
1,035). A rules 17 log replays exactly under `--rules 17`, two rules 18 logs (wind-event,
harbour-city) under `--rules 18`, and a rules 19 log as it is.

What it does not do, each measured or seen in the runs:

- **The truth's separation was not kept before and is not now.** Under way, our boats came within
  30 m of another vessel 4.0, 4.3 and 4.0 times a run before (the same seeds' traffic, which moves
  on the clock alone) and 4.7, 4.3 and 6.3 after (careful seed 13, whose boats went elsewhere: 8),
  mostly sailing and pleasure craft the tracker follows loosely. The bounds did not make it clearly
  worse; they did not make it better.
- **One boat still goes aground unspoofed.** Boat 1, on its supply leg after waiting for two
  ships (careful seed 13, 3,170 s), in 0.43 m of water on a leg the tide rule passed; before, boat
  3 twice in the same seed. Where a leg's depth is read between its points is not settled.
- **The suspect boat drifts.** HOLD lets it drift with the current until the spoof ends (twenty
  minutes here). None reached shallow water in these runs; nothing stops one that would, short of
  the person having it recovered.
- **Our own spoofed vessel's uncertainty is not widened.** The fleet's separation still reads its
  reported position; it is stopped instead.
- **The simulator flatters the check.** Its current is the model's and its compass and log are
  exact, so the tolerances stand for errors it does not have and false alarms are fewer than a real
  boat's. A walk slower than 0.3 m/s is not seen, and aircraft and ground vehicles have no second
  source.
- **The return against the current and the reroute round the shoal** still do not come in any run.

## 2026-12-05: Commitments with penalties, and decisions that cost the schedule (rules 22)

The first results (docs/results-2026-12-05.md) showed that a missed or late decision cost almost
nothing: held items unanswered rose from 0% to 42% between one and eight sites while capture fell
only from 0.88 to 0.79, because an expired hold's parcel was reassigned or went late at a gentle
decay. Real logistics runs to commitments whose lateness and failure have contractual costs, and
over-caution loses the schedule as surely as recklessness loses vehicles. Steps 3, 5 and 7 of
docs/design/decision-stakes.md, as built:

- **Commitments, as data.** `sim/prices.toml` (version 2026-12-05) gives each class a commitment:
  same-hour delivery a lateness credit to a $5 cap (Uber One's credit for any lateness past its
  latest estimate), urgent food $5 from the first minute, a time-critical medical parcel $1 a
  minute to $20 and $50 for a miss, and two new classes: a connection (value void past the
  cut-off, a $15 rebooking) and a booked window (refunded 61 s late, as FedEx's money-back
  guarantee). Each figure is sourced in the file or marked a judgement; most penalties are
  judgements, since no operator publishes its contract penalties. A scenario's `[demand.commitments]`
  draws a share of its parcels as connections or booked windows from a stream of the seed of their
  own, so the parcels themselves are unchanged (delivery-orders.md section 13).
- **The value measure charges them** (METRICS.md 2.7): earned value as before, penalties (missed,
  late) by cause, net value. A job logged with no commitment is charged nothing, so every earlier
  run measures as it did. **What decisions cost** (2.8): the value and penalties charged to
  rejections and to waiting for a person, and each ground stop's late and missed jobs at its hub,
  beside the run's harms and the approvals a harm followed. What a rejection avoided is not
  claimed: it needs the truth check.
- **The dispatcher knows the stakes (rules 22, `COMMITMENTS_SINCE`).** After the priority 3
  parcels, a parcel within 900 s of a cut-off not yet passed is placed first, nearest first; the
  hub's next departure goes to it; and a departure on its stands held both for the hub's turn and
  for a person waits its turn before the person is asked, so the approval clock no longer runs
  while it waits (bd fleetmesh-zn2). Only the order changes: every fit and check is as before. The
  assigner's input logs the cut-off and stake; replay re-runs it under the log's rules.
- **The cards show what waiting costs.** Each held order about a priced parcel carries `stake` in
  the Inbox and MCP `get_inbox` (its commitment, minutes left, price, lateness and miss charges),
  `get_parcels` gives every parcel's, and the console's card shows the line under the officer's.
- **Consequences that persist.** A vehicle whose battery runs empty in the air comes down and
  never flies again in the simulator; the dispatcher never offers it work. The cost measure now
  charges its replacement (its platform's capital) and retrieval (`sim/costs.toml [loss]`,
  judgements), counts its hours out, and the deliveries it would have made in them at its own pace
  (METRICS.md 8.5). Packs are finite already (a swap takes a charged pack, which recharges in
  `charge_s`; a hub with none makes swaps wait); pads are not a capacity (each vehicle has its own
  stand, and `pads` only places visitor pads); no hub closes during a run, and spare vehicles are
  not modelled.
- **A cautious operator** (`--arm cautious`, eval/headless/cautious.toml): the careful person
  turning down every trip held for a margin and calling a recalling ground stop at the first sign.
- **A set piece** (`wind-event-stakes`): a connection and a medical parcel fall due as the gusts
  ease, after the drop zones may be flown again but before a ground stop lifts by itself.

Measured on harbour-city, one site, seeds 11 to 13, means of three: before is main's binary (rules
19) with the 2026-12 price list, after is rules 22 with the 2026-12-05 list; both measured by this
measure (before has no commitments, so its net is its earned value). Dollars per run (an hour).

| arm | before: earned | capture | failed | tier 1 / 2 | after: earned | penalties | net | capture | net capture | failed | tier 1 / 2 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| silent | 871 | 0.838 | 9.3 | 0.7 / 0.0 | 774 | 142 | 632 | 0.814 | 0.663 | 6.7 | 1.0 / 0.7 |
| approve-all | 969 | 0.889 | 6.0 | 0.0 / 0.3 | 957 | 112 | 845 | 0.883 | 0.782 | 5.7 | 1.0 / 0.0 |
| careful | 843 | 0.832 | 7.0 | 1.0 / 0.0 | 860 | 135 | 725 | 0.850 | 0.719 | 6.7 | 0.7 / 0.3 |
| cautious | 864 | 0.820 | 9.7 | 1.3 / 0.3 | 913 | 159 | 754 | 0.832 | 0.689 | 8.3 | 1.3 / 0.3 |

- **Decisions now move net value.** Before, the four arms' value lay within $126 of each other
  (careful $843 to approve-all $969) and the silent arm was second best. After, net value spreads
  over $213 (silent $632 to approve-all $845): unanswered holds now cost the silent arm $142 of
  penalties beside its lost value, and it is clearly last. Approve-all leads by $91 to $120 over the
  arms that read the cards. Careful and cautious are not separable on three seeds (net $725 and
  $754; seed by seed +10, +98 and -21 for cautious), though cautious pays the most penalties ($159)
  and the most lost to its own decisions ($128 against careful's $43, all to its rejections).
- **The departure fix (zn2).** Before, 66 of approve-all's 145 held delivery cards (careful 47 of
  87, cautious 36 of 70) were also waiting their hub's turn; after, 7 of 139 (boats at their dock
  with ships about, and vehicles under way), 0 of 43 and 1 of 40. The silent arm's failed parcels
  fell from 9.3 to 6.7 a run.
- **The set piece**, one run each: penalties $367 (approve-all, which flew the blood on time and
  missed the ferry when its drone's margin went thin), $368 (careful, whose ground stop kept the
  ferry from reaching it and which left the blood's held delivery to expire), $418 (cautious) and
  $433 (silent); net -$150, -$163, -$268 and -$301. There the cautious arm scores almost as badly as
  nobody answering.
- **Rules 19 logs replay exactly** under this build (`--rules 19`, two of the before runs), and a
  rules 22 log replays as it is.

What it does not do, and what got worse:

- **Recklessness is still free in money.** Harms stay unpriced beside value, and approve-all had
  no more tier 1 or 2 harm than the others in these runs, so it now leads on net value by more than
  it led on value. Whether to weigh a harm against penalties is the maintainer's decision, not the
  measure's.
- **wind-event's net is negative.** Its wind leaves most of the hour's demand open past due; with
  commitments a careful-arm run earned $339 and was charged $550 (six medical parcels missed at
  $50). That is what the schedule says the wind cost, and it dwarfs what any decision moved there.
- **The before and after differ in three things at once**: the dispatcher (rules 22), the classes
  and prices drawn, and the measure. The after's earned value is lower for the silent arm partly
  because connections and booked windows void their value when late, not only because of rules 22.
- **A ground stop's cost is coarse.** It counts every job from the hub due or ordered during the
  stop that ended late or missed, some of which the weather would have made late anyway.
- **The lateness charges barely bite in harbour-city**: few deliveries there are late without
  being missed; the penalties are mostly misses.
- **Not measured here:** more seeds, more sites, the officer arms, coastal-boat and wind-event
  before and after; the commitment horizon (900 s) and every penalty figure are first drafts.

## 2026-12-05: The officer with sites, pattern grouping by a whole cause and turn-downs beside our spacing, merged and reviewed (rules 20)

The branch that ran the AI watch officer on fleets grown by sites (seven commits on e345788, before
rules 18 and 19; its agent was stopped before it reported) is on main, its fixups squashed, as
three changes and a fourth with what review found:

- **A pattern of several causes** (incidents.md section 2): an item whose codes span families has
  the whole set as its cause ("traffic and weather") and three of one set at a hub are a pattern of
  their own, so harbour-city's dock boats, held together for the current and a ship's closest
  approach, are one card a time. A view; nothing logged.
- **The officer may turn down a route into an active restriction** (`GEOFENCE_RESTRICTED` in
  `[officer.handle.turn_down] codes`), and **from rules 20 (`TURN_DOWN_SPACING_SINCE`) an order
  held for such a code with our own spacing beside it** (`SEP_HUB_ZONE`, `SEP_MARGINAL`,
  `SEP_ROUTE_CONFLICT`); spacing alone never, other traffic never. One check,
  `TurnDown::allows_codes`, for the bridge under the run's rules and replay under the log's; the
  important-call measure follows it. Rules 20 logs no new field (rules-versioning.md).
- **The officer with sites** (watch-officer.md section 9): an hourly wake budget of 90 at one site
  and 3600 / `triage_batch_s` (180) from two (agents/watch/wake.py `wakes_per_hour`, shared with
  the live driver), 40 million tokens a site, the model officer at chosen sizes and seeds only
  (`[officer] sites`, `seeds`) and a bound on the sites running at once (`parallel_sites`);
  `expert-demo.toml`; `python -m eval.measure expert`, the one page for experts; measure-8 (held
  items the person never looked at before their deadline; compare's flood and spend tables by
  size). The prompt names the items due within 45 s first and has them given verdicts before any
  reading.

**Why the model officer's eight-site run "failed" after 17 minutes.** It did not fail: it was
stopped by hand, because its flat 40 million token budget would have run out early (both four-site
AI runs had, at 3,317 s and 3,547 s, after which every item reached the person untriaged), and
the branch then gave 40 million a site. A plain SIGTERM ended the runner before its `finally`, so
run.json still said "running" and the batch printed `FAILED ...: running`; nothing closed the
episode or the officer's CLI and the partial log was not kept. The runner now turns SIGTERM into a
recorded stop ("stopped by SIGTERM"), closes both and keeps the partial log; checked by stopping a
short careful+fake-officer harbour-city run. No eight-site AI run has completed yet; at 40 million
tokens a site its cap is 320 million, and the batch's `max_usd = 40` would stop it first past
about 200 million (the four-site runs used 40 million for about 8 dollars).

Review also found and fixed: compare and the expert page wrote measures.json into the batch they
read (`--measures-dir` now keeps them elsewhere); the page averaged an unfinished run into its
group (now left out and listed) and described harm without vessels aground; `make expert-demo`
built no replay binary; a test of compare's spend table still used the key from before sizes. No
code names a scenario (comments cite them as evidence, as elsewhere); the live and headless
officers share the prompt, the update (`render_waiting`, `due_first`) and now the wake budget.
Checked against the decide and bridge crate tests and clippy, the agents, headless and measure
tests and the console's plays check; first on rules 19, then rebased on the commitments (rules
22): rules 20 keeps its constant and `RULES_VERSION` is 22, so a build now decides under 20, 22
and the turn-down together. A log made at rules 22 by the build before this merge claims a version
that includes rules 20 without having had it; it can only have been stricter (the bridge refused
those turn-downs), so it replays clean, but the important-call measure reads its spacing-beside
items as the officer's when that build kept them for the person. The branch took measure-8.

## 2026-12-05: Where the schedule went, by cause, and money never without the harm (measure-9)

decision-stakes.md step 1. Demand is fixed, so the question about the officer is not whether value
an hour rises but how much of a fixed schedule is protected, what harm is avoided and what the
person carries. The measures had value lost by cause in proportion to delay (METRICS.md 2.4), which
cannot say what a parcel was lost to, and compare and the expert page had no view of the
schedule at all.

**What it is** (METRICS.md 2.9, eval/measure/shortfall.py): the schedule is the value of every job
due by the run's end, the same for every arm on a seed (the offered set is not: it grew by up to 8%
with how fast an arm worked), plus the commitments' penalties; the shortfall is what those jobs did
not earn, plus the penalties. Each job's whole loss goes to one cause, so the causes and an
explicit remainder sum to the shortfall to the cent (`check`). Causes in precedence order: harm or
failure in flight; a decision not to send (a rejection, a turn-down); a ground stop (kept apart:
only its overstay is the person's, not split yet); waiting for a person; conditions; capacity; then
the fallback (late in service, or on its way at the end), the penalty (on top, never instead) and
the remainder. A job is charged what failed it, else the first cause its history showed for a
material time (60 s and a fifth of its time not in service) or at a moment (an expiry, a rejection,
a failure), else the fallback. How much the order mattered is reported: the value each cause was
the only one for (a lower bound), the value of every job that showed it (an upper bound), and the
pairs the precedence settled.

**Table-driven.** Which code, order end, failure or log event means which cause is
eval/measure/causes.toml (its sha256 in the cache key and the output). An injected fault of a type
is an [[event]] and a label; a logged penalty is a [[penalty]] with a `type`; a commented example
of each is in the file, and a test adds a disruption cause with no change to the code. Runs that
name a disruption (run.json `disruption_regime` or `disruption`, now in the header) get a section
of their own on the expert page.

**Commitments folded in** (main's rules 22 and prices 2026-12-05): a job's penalty is the cause
"a penalty for a missed or late commitment", kept also under the cause its job was charged to, and
`decision_attributable.penalties_usd` sums those for the person and decisions. Compare gains rows
for net value, net capture, penalties (missed, late, by section 2.4's cause), what rejections,
waiting and ground stops cost the schedule, vehicles lost and net margin; the expert page a table
"money, with the harm beside it" (each row ends with tier 1 and 2 harm and failed parcels, never
sorted by money), net value in the paired lines and net margin in the cost table. Harm is not
priced, so on net value alone approving everything leads; the page says so, and that most
penalties are judgements. The officer's update now shows each held order's stake and the prompt
weighs it (a turn-down near a large miss is escalated with the stake in line 1). Runs from before
commitments measure as before (penalty 0 in all 45 officer-demo runs).

**What the existing runs show** (the officer-demo and expert-demo-partial batches, rules 17 to 19,
the person a script; 45 and 47 finished runs, two unfinished eight-site runs left out). The
schedule is the same for every arm on a seed; every run's causes sum to its shortfall to the cent;
nothing was charged to the remainder (23 wind-event parcels showed a wait with no code, each
charged to another cause). Our own capacity is the largest loss at harbour-city (8 to 17% of the
schedule, growing with sites); at wind-event the ground stop (23 to 27%) and the conditions (13 to
27%) are. The part oversight decides (waiting for a person and decisions not to send) is 2 to 5% of
the harbour-city schedule and 1 to 11% of wind-event's (11% at four sites, where holds expire
unanswered), and the precedence matters: the parcels that showed more than one cause carry a third
of the harbour-city shortfall and two thirds of wind-event's, and the person was almost never a
parcel's only cause (the "at least" bound is near zero), so the decision-attributable part lies
between that and the "at most" column, not at the charged figure. Section 2.8's
`lost_to_decisions`, which shares a parcel over its delays, is smaller still (a hold that expired
on a parcel then held an hour for the water is the person's here and mostly the conditions' there).

**Not done.** Harm avoided by a decision needs the truth check (null with its reason); a ground
stop's overstay is not split from the stop; the eight-site AI officer has not run.
Checked against eval/measure tests (synthetic logs: every cause, a disruption added from the table
alone, a missed connection's penalty), agents and headless tests, and both batches (every run's
causes sum to its shortfall to the cent).

## 2026-12-05: What goes wrong is drawn from rates or placed, logged by value, and answered (rules 21)

decision-stakes.md step 2 and the scenario half of step 4. Nothing went wrong in a run unless a
scenario scripted it, the few set pieces were not logged as what they were, and no run could say
what struck it, at what rate, or whether the rate was raised to show it. The person studied here
handles exceptions; the exceptions have to arrive as they do in service.

**The draw** (docs/design/disruptions.md section 3.1). Events files take `[[hazard]]` (a rate per
flight, flight hour, vehicle hour, km or delivery, with its source and confidence), `[[fault]]`
(an effect placed at a time on named vehicles or the world, with a `cause` several share) and
`[[obstacle]]` (a structure in the truth only). The stand-ins draw the vehicles' (hazard.rs) from
the scenario seed and each vehicle's own stream, so a seed is a day and the same seed the same day;
the bridge draws the failed attempts by parcel and attempt. A rare hazard may be drawn at `compress`
times its real rate; run.json, the measures' header, every run report and every comparison say so
("drawn at 100 times the real rate"); routine ones are never compressed in the shipped scenarios.
Every injection is a `delivery.event` of kind `disruption` (type, id, source, phase, what it
touched, the drawn values, a drawn one's rate and compression); replay never reads it.

**The faults, truth against picture.** Built: a command link dropout (the radio silent; the
vehicle's own failsafe acts), a receiver degraded or spoofed (one vehicle's), a motor or propeller
lost (with a parachute it comes down at 5 m/s, without one it falls; it says "Potential Thrust
Loss", "Parachute: Released", "Crash: Disarming"), a false landing in the air (the Pendleton
case), a pack that holds less than its rating (the gauge counts against the rating, the truth runs
out first; the voltage tells), an obstacle the survey missed, a drop point unusable on arrival, a
hub that reports its power out, a restriction published during the run, and fog over a circle.
The engine, the officer and the person see only the telemetry, the hub's report and the notice.

**What the bridge does (rules 21, `FAULT_RESPONSE_SINCE`).** A vehicle's own words that it came
down, or an aircraft disarming well up, are its damage fact: no order moves it
(`ORDER_VEHICLE_DOWN`), the dispatcher offers it nothing, its route no longer holds a corridor,
the parcel aboard fails with it, and one `vehicle_down` goes straight to the person; two at a hub
are one incident. A hub that reports itself out is closed to orders while it is
(`ORDER_HUB_CLOSED`; its parcels wait, its chargers stop, returns go to the nearest open hub) and
`hub_outage` goes straight to the person. A restriction joins the area set when published; a
vehicle whose way ahead enters it is held short and `restriction_ahead` goes straight to the
person. Older rules drop the damage fact before logging, and replay flags it under a rules 20 or
older header; rules 19 and 22 logs from main replay exactly.

**The scenarios.** Twelve five-minute fault scenarios (sim/scenarios/fault-*), one placed fault
each, with what happens, what the engine does, what reaches whom and the good decision in each
brief, a reference file, and a medical parcel or a connection at stake; and harbour-city-day,
harbour-city's hour with link losses, degraded GNSS and failed attempts drawn at real rates and a
motor loss (x100) and a weak pack (x50) compressed. eval/headless/batches/faults.toml runs them
with the careful arm alone and with the fake officer, harbour-city-day on three seeds.

**What the batch showed** (30 runs, under a second each for the short ones and about 75 s for an
hour). Every fault struck at its time and was logged; every alert the briefs name appeared and
reached whom they say; each short scenario's shortfall was charged to its own fault by the cause
table (a cause per type, eval/measure/causes.toml), the penalties beside it (a missed medical
parcel $50, a connection $15); the drone that came down for a pack weaker than its gauge
delivered first, so its run lost a vehicle but no value. Left alone, the crane brought down a
second drone four minutes after the first. In harbour-city-day the drawn link losses were 4 to 9
an hour, failed attempts 2 to 5 and GNSS 0 to 3; seed 13 drew the compressed faults (a motor loss
and one or two weak packs), seeds 11 and 12 none.

**Not built, and what is wrong.** A voltage check against the gauge (the evidence a weak pack
gives); wires at the drop point, a drop point wrong in the picture, the wind the forecast misses;
outside parties' requests; a demand shift as a symptom; a payload release that fails; a
common-mode fault drawn per release (it is placed, and grouped by hub, not by platform and
release); the live stack's audit record of the vehicles' draws (the stand-ins print them). The
vehicles' draws follow each vehicle's flights, so two arms on one seed diverge once their
decisions do: a seed is the same day for one arm, not across arms. A derived alert (a lost link,
the navigation monitor's) is in the log only through its routing, so the careful arm alone cannot
score it. Fog's pattern ends in a ground stop whose lift waits on the gusts.

## 2026-12-07: the officer re-measured after two audits; full economics deferred

**What was wrong.** The officer measurement of 2026-12-06 (48 runs) was made with an officer
policy that did not cover the disruptions rules 24 to 26 had added, so the officer could not
handle what the scenarios contained; the maintainer judged the results near invalid. Two
adversarial audits of every happening (signal, card, permitted response, dollars) then found the
breaks listed in `logs/audits/` and in the bd issues closed on this date.

**What changed.** Rules 27 to 32 and policy schemas 11 to 13 (the officer's handle list and plays
cover every disruption; cards offer a response that changes the outcome; stand-downs only on
evidence of a shared carrier; one verdict for a pattern; a policy that hands the officer one of
the person's decisions does not load). Measure-12 to 16 (harm priced from exposure at real rates;
recall means answered in time; hub pads are controlled ground; a close pass priced by how close
it came). Scenarios: the ordinary hour, a real marine layer, drawn faults both isolated and
carried, twelve fault scenarios.

**What it showed, and the decision.** On held-out seeds the officer cuts what reaches the person
by 40 to 95 percent on every seed with calls answered preserved, and each fault scenario with a
decision ranks the careful answer first. The dollar bottom line does not rank ways of running an
ordinary hour: rare priced events swing a run more than arms differ and a saturated person costs
little. The maintainer decided on 2026-12-07 to wrap up with these results for expert review
(docs/results-2026-12-07.md) and take up full economics later. The audit and fix loop was stopped
by that decision, not because it ran out of findings; the known remainders are in bd.

**Figures that are judgement** are listed in section 5 of the results and in bd.

## 2026-12-07: lateness priced from sources, and it is small; risk and cost figures sourced

The owner asked for the real cost of a late decision and for sourced prices, and for the model
officer to run once on every result within $20 of model spend.

- **Lateness is priced in the measures only (measure-17), no rule changed.** A customer gives up on
  an order not yet aboard a vehicle (food 20 minutes past due, a parcel an hour), a lost order costs
  a contact, and goodwill is a sourced share of a year's custom. Kept out of the bridge so every
  existing run could be priced again without running it; the vehicle still flies an order its
  customer gave up on, which overstates flying cost a little.
- **The finding is that it is small.** At a drone delivery customer's five orders a year a late
  order costs $0.68 in goodwill and a lost one $2.81; what orders spent waiting for a person cost
  at most $106 a run. The figures were not tuned to make the arms separate. The high end (a food
  platform's order frequency) is reported beside the central.
- **Sourced figures replaced judgements where a source was found** (cost list 2026-12-11); the
  largest change halves the expected harm of a fall (people exposed 0.1, not 0.5). Vehicle prices
  and upkeep, the spread of injuries and the chance of a pause stay judgements, now bracketed.
- **The model officer pass** (sixteen runs, about $21 by the CLI's estimate including the two
  earlier hours) is in docs/results-2026-12-07.md section 8. Four sites and double load were left
  out for cost.
- **Not done:** the same hazard draws in every arm of a seed, and a price on marginal visibility.
  Those, not lateness, are what still keep the hours from ranking in dollars.

## 2026-12-07: the scripted people fitted to published human figures

The owner asked whether the scripts stand for human behaviour (they did not: fixed guessed times,
nothing missed, advice always or never taken) and for the archetypes to be matched to published
figures while keeping their differences from each other.

- **`eval/headless/person.toml` holds the figures, each with its source and a low, central and high
  value:** the time a task takes and its spread, the cost of switching and of coming back from an
  idle spell, the chance an alert or notice goes unnoticed (higher for an item the officer on watch
  said nothing of, and rising over the watch), and the chance the person takes the officer's stance.
  They were read by a research agent and not checked a second time, and every one is borrowed from
  another task (radio calls, remote assistance of road vehicles, laboratory monitoring).
- **An archetype is its rule table and a place in each range.** Careless: quick confirmations,
  little noticed. Cautious: slow and attentive. Careful: the central case, taking advice as an
  experienced reader does (0.545). Careful-follows: the same reader with an inexperienced one's
  reliance (0.80). So careful and careful-follows no longer differ as never and always.
- **`--person fitted` is now the runner's default; `--person ideal` is the script as it was.** Runs
  before this date are ideal. The two are not comparable, and run.json `operator.person` says which.
- **Checked on one seed of the ordinary hour and the wind event** (`batches/person-check.toml`): the
  careful person alone is busy 0.16 of the ordinary hour against 0.06 ideal and 0.59 of the wind
  event against 0.42; busy share keeps the order careless, careful, cautious; the person alone
  fails to notice 11 to 52 notices a run. With the scripted officer only two to five items a run
  carry a stance of its, so advice-following is hardly exercised by these scenarios.
- **Not in it, because no study gives it:** how often a person decides a held order wrongly on
  their own, and the shape of error against load. Vigilance figures come from monitoring with
  little to do and are applied to a busy person too. It is a borrowed person, not a validated one:
  results are to be reported as a sweep over the ranges, and only people at the console settle it.


## 2026-12-07: ground truth for decisions by running them again (the what-if)

The owner asked how often the watch officer's recommendations are the wrong call. Nothing measured
it: the reference scores routing on the few items a scenario marks, and the advice measure counts
agreement, not rightness. The owner then asked for ground truth that compares a decision with what
would have happened and what did.

- **A headless hour is deterministic, so the truth of a decision is the hour run again with that
  decision changed** and everything after it left to the same people and rules, both futures
  priced by the same bottom line. `python -m eval.headless.whatif <run dir>` does it for every
  decision the person made, every stance the officer took on one, and every item the officer
  settled itself (alternative: passed on to the person), and writes `whatif.json` (METRICS.md 5.1).
- **What made it possible:** each table-arm decision now records its point, options, the one
  taken and the one advised; `--force <point>=<option>` forces one; run.json carries the run's
  whole `config`; and a recorded model officer can be served again call for call with no model
  spend (`ReplayOfficer`), the scripted officer taking the watch from the decision on in every
  branch. All 14 recorded model runs tried reproduced their decisions exactly under replay.
- **The noise floor is measured, not chosen:** decisions taken as they were but 5 s later. In the
  wind event one such null in eight flips a vehicle's loss ($12,000 to $18,000) and the typical one
  moves the hour by $30 to $80, so a verdict near the floor in one run is weak.
- **First reading, model officer (Sonnet), seed 41, the ideal person, 12 fault scenarios and two
  hours (wind event, marine layer; the hours sampled at 15 points a kind):** of 19 recommendations
  scored, 11 were within the floor of the best option and 8 were not ($1,272 in all), and the
  person had followed 6 of those 8. One is the GNSS fault (hold a landed drone that could have
  flown on, $116). Four are ground stops and a recommended play for weather that cost more in
  deliveries than they saved in these draws ($18 to $657). Three are send or don't-send lines on
  held orders ($20 to $60). Of 52 items the officer settled itself, 46 made no difference, 1 was
  better settled, and 5 would have gone better passed on ($366 in all, all in the two hours, two of
  them barely above the floor).
- **Read with care.** It is hindsight on one draw under this price list: a ground stop is `wrong`
  in an hour where the gust it guarded against broke nothing. Whether the price list undervalues
  the protection or the officer and the careful table are too quick to ground is the question the
  result raises, and one seed cannot answer it. 11 further recommendations took no stance the
  parser could read, advice on items the person never decided is unscored, and the two other hours
  were not run. Follow-up in bd `fleetmesh-ae6` (seeds, the flood side, undecided items).

## 2026-12-07: the scored situation is generated, never scripted

The owner saw that everyone in the testbed dives for action, asked whether the situations vary
enough that acting is sometimes wrong, and then asked for a generator whose product is what gets
scored. The scored hour had no weather, the same faulty batch, lot and release on every seed, and
no false evidence; every scripted build-up ended in a breach.

- **A scenario with a `draw.toml` is written by its seed** (eval/headless/draw.py; METRICS.md 5.2).
  The first is `harbour-city-drawn`. The day's truth is kept in the run and from the person and
  the officer.
- **Scripted scenarios stay as demonstrations** of a capability and are labelled so on the page for
  experts; their figures are not quoted as scores, and the what-if never sums them with generated
  days.
- **The mix is a design mix, stated beside every figure**, chosen so an hour holds decisions with
  something at stake and about as many where acting is right as where riding is.
- **First reading (seeds 1 to 6, scripts only):** 22 of 63 items staked; acting right on 10, riding
  on 8; the careful script acted on 17 of 18. Ground stops were right at one hub and wrong at
  another on the same day.
- **Not yet:** false alerts other than a defect notice (needs the bridge), a gust that differs by
  place, the live menu, the model officer and the fitted person on generated days.


## 2026-12-08: flying between the visibility limits is priced (cost list 2026-12-12)

The rules hold a drone order between 8,047 m and 4,828 m of visibility and refuse one under it
(14 CFR 107.51(c)'s 3 statute miles), but the only visibility hazard started at 1,500 m, so on
harbour-city-marine-layer an arm could fly hours between the limits at no expected cost
(fleetmesh-p22). The limit exists for seeing other traffic, so that is what is priced:

- **A collision with crewed traffic neither saw in time** (`vis-traffic-strike`,
  sim/world-hazards.toml): 0 at the soft limit, 1e-6 a flight hour at the hard limit and under it,
  the unmitigated mid-air rate for a small unmanned aircraft among general aviation (la Cour-Harbo
  and Schioler, Risk Analysis 2019). Ours falls; the other aircraft's people are priced at 0.5 x 2 x
  VSL (sim/costs.toml [mid_air], both judgements, bounded by the 2017 UK mid-air collision study).
- **It is priced, not drawn** (`draw = false`, a new hazard option): the world has no crewed
  aircraft to strike, and at this rate a strike would not land in a run. So nothing the stand-ins
  draw changes, and no rules version is needed: the decisions and their replay are untouched, and
  run.json's regime lists the hazard (with `draw: false`) in every run made under it.
- **A flight under the minimum is a violation** ([regulatory] `visibility_*`, eval/measure/
  visibility.py): each flight airborne under 4,828 m for more than 6 minutes in all, $24,500 x 1 x
  0.1, the penalty and the legal action sourced (49 U.S.C. 46301(a) counts each flight; the FAA's
  settlement policy of 17 April 2026), the grace and the chance the FAA learns of it judgements.
- **Obstacles are not part of it**: at 1,500 m of visibility one 50 m ahead keeps about 90% of its
  contrast, so the low-strike hazard keeps its thresholds.

**What it did**, seeds 41 and 42, careful against careless: it does not separate them. The
careful table approves soft-band holds, so both fly 4.3 to 4.9 drone-hours under the soft limit,
and see and avoid costs each $66 to $72. The regulatory line, $14,700 to $17,150 a run, is now the
largest on the marine layer, a flight more for careful on both seeds; two of each run's are the
two planes, which circle their hub for the whole hour (a fixed wing's return that never completes,
also seen on harbour-city: a defect to file, not a decision). Careless stays ahead (seed 41:
-$15,053.61 against -$17,788.90; before, -$281.45 against -$570.30). Neither figure was tuned to
move an arm; METRICS.md 8.6 gives the range.

## 2026-12-08: the order goes down on a line, with a winch (rules 36)

The delivery hover was a timer: the aircraft held 30 s and the gripper let go from 7 m, whatever
was under it. Wing lowers the order: it "hovers at about 25 feet, using a winch and tether system
to gently lower the package to the ground", "automatically releases the package, retracts the
tether", and if someone pulls on the line "the tether would release itself with the package and
the drone would return to the site" (wing.com/safety and Wing's pages). The owner asked for the
tether with its limits and what goes wrong with it.

- **The winch is ArduPilot's** (AP_Winch: MAV_CMD_DO_WINCH with MAVLink's WINCH_ACTIONS, state in
  WINCH_STATUS), modelled in the stand-in (winch.rs): the line pays out at its rate until the
  order is on the ground under the aircraft, the hook lets go after 2 s there, and the line
  reels in. The task layer commands the delivery and counts the order let go only then
  (`TETHER_SINCE`; dispatch.md). During the loading hover the hook goes down to the person at the
  pad and back.
- **Its limits.** The line has a length: an aircraft hovering higher above the ground than its
  line is long gets nothing down, lets nothing go, reels the order back in and brings it home
  (`order not lowered`, handled as a drop zone that did not look clear is). This is why terrain
  following came first: before it a hover over a hill stood under the ground and one over a
  valley stood 30 m up. The aircraft cannot leave with its line out: its hover lasts until the
  line is home. A full delivery from 7 m takes 25 s, inside the published "approximately 30
  seconds".
- **What goes wrong** (`[[fault]]` effects `tether_pull`, `winch_jam`). A pull while it lowers an
  order: the line lets go at the aircraft with the order on it, as Wing says. A jam as it reels
  in after a delivery: the line is abandoned after 10 s. Either leaves the aircraft with no line.
  It is raised `line_lost` to the person with nothing to decide, comes home, and is given no
  order until a crew has fitted a line (`tether_refit_s`).
- **Judgements, marked where set:** the line's length (10 m) and speed (0.6 m/s, fitted to the
  published half minute), the 2 s for the hook to let go, the jam and its 10 s (nothing is
  published about a winch that stops), and the 5 minutes to fit a line.
- **The winch's state is telemetry, not words.** The bridge first read the stand-in's status
  texts; about one in ten was lost on the emulated mobile link, which would leave an aircraft
  with no line taking orders. It now reads WINCH_STATUS (streamed at 0.5 Hz on a full link, as
  the gripper's servo is), and the text only says why.
- **Not modelled:** the order swinging in wind, line tension, a line caught on something other
  than by a pull, a hook that does not let go, and what lies at the spot afterwards (the line
  and, after a pull, the order: the card tells the person to have them collected, and nothing
  tracks that they were).

Checked with three headless runs (seed 7), each replayed exactly, and the four crates' tests and
clippy. Every air delivery went by winch; the pull struck at 12 min and the jam at 50 to 55 min
in each run, both aircraft came home, were offered nothing, and had a new line 9 and 7 minutes
later. Nobody deciding: 38 by air, 40 by courier, 68 on time, 10 late, 3 failed, 1 open. Approvals
alone: 42 and 32, 71, 3, 3, 5 open. The careful person: 38 and 43, 60, 21, none failed, 1 open.
Flights average 2.8 to 3.1 minutes (published: under four on average). The figures move between
entries mostly by timing: which aircraft is caught by the police closure or a blocked spot
changes with every second added to a flight (fleetmesh-2b5).

## 2026-12-08: an aircraft's heights are above the ground under it (rules 35)

Every height the task layer sent was above the vehicle's home. Over the hills of the stand-in
place that made the published figures false: the "50 m" cruise passed as low as 7 m under the
real ground (the stand-in has no ground but its home's, so nothing struck), and a "7 m" delivery
hover over a customer on a hill stood up to 43 m under it. The owner asked for the fix in the
vehicle, where ArduPilot has it.

- **ArduPilot follows terrain itself, and that is what is used.** A mission item in the terrain
  frame (MAV_FRAME_GLOBAL_TERRAIN_ALT) is flown at its height above the ground under the aircraft,
  from the autopilot's terrain database (`TERRAIN_ENABLE`); `WP_TER_MARGIN` (10 m) stops its
  advance while the ground outruns its climb, and `RTL_ALT_TYPE = 1` makes its own return home
  follow the ground too. This is height keeping, not obstacle avoidance: ArduPilot's avoidance
  (proximity sensors, BendyRuler) needs sensors a mission does not, and a building or a crane the
  terrain data does not hold is still not seen.
- **The stand-in does the same** (behavior/copter.rs). With `TERRAIN_ENABLE` it reads the ground
  under it (tidewater's elevation live, the baked grid headless), flies a terrain-frame item
  above it, applies the margin, returns home above it, and lands on it, where its ground was its
  home's height everywhere. The stand-in's default is 0 (ArduCopter's is 1), so no other
  platform's flight changes. Without terrain data ArduCopter fails a terrain item; the stand-in
  flies it above home and does not model that failsafe.
- **The platform asks for it** (`TERRAIN_FOLLOW_SINCE`): `terrain_follow = true` and
  `standin_params = { TERRAIN_ENABLE = 1, RTL_ALT_TYPE = 1, RTL_ALT_M = 50 }` on both Wing
  aircraft. The task layer then sends its missions in the terrain frame and plans no heights of
  its own. It also has such an aircraft climb to its cruise height where it is before it moves
  off (over its pad after loading, over the drop point after delivering): a leg from a 7 m hover
  straight toward a 50 m waypoint crossed rising ground within 2 m.
- **In the air is the aircraft's own word.** A hover in a valley below its base reads under zero
  above home, which the bridge took for on the ground. It now takes the land detector's state
  (EXTENDED_SYS_STATE) where it has a fresh one.
- **Its own return was too low.** A battery failsafe's return flew at `RTL_ALT_M` 15 m; over
  ground it follows that left 5 m of margin at 26 m/s. It returns at its cruise height.
- **Not done:** an aircraft that meets the ground in flight slides along it in the stand-in and
  does not crash; a real SITL vehicle needs terrain tiles the bridge does not serve
  (TERRAIN_REQUEST); the climb and descent rates are ArduCopter's defaults (2.5 and 1.5 m/s),
  nothing being published, so the vertical legs make a flight about 25 s longer.

Checked against the truth log's height above the surface grid, three headless runs (seed 7),
each replayed exactly. At cruise speed the aircraft was 7 m under to 98 m over the ground before
(162 of 736 samples under 30 m); now 25 to 94 m, median 50.0, 1 sample of 2,174 under 30 m.
Stopped over a drop point it stands at 7 m. Flights average 3.2 to 3.4 minutes (2.9 to 3.0
before; published: under four on average). Nobody deciding: 40 by air, 38 by courier, 70 on
time, 8 late, 3 failed. Approvals alone: 48 and 30, 73, 5, 3. The careful person: 39 and 43,
67, 15, none failed. The three crates' tests and clippy pass.

## 2026-12-08: the nest's aircraft loads, delivers and charges as published (rules 34)

The first cut loaded an aircraft in a second, let go from 10 m at once, cruised at the task
layer's 30 m, swapped a pack in two minutes (the scenario's `swap_s` never reached the task layer)
and brought an aircraft with a failed motor down under a parachute. None of that is how Wing's
aircraft works, and loading and charging decide how many orders a nest can fly.

- **The platform says how it works, and any platform may** (`NEST_AIRCRAFT_SINCE`; dispatch.md,
  "An aircraft that lives on a pad"). `wing_drone` and `wing_drone_large` carry `load_alt_m` 7 and
  `load_hover_s` 30 (it "takes off from the ground vertically to an altitude of 23 feet AGL and
  hovers for 30 seconds while the package is loaded"), `drop_alt_m` 7 and `drop_hover_s` 30 (it
  "hovers at 23 feet AGL for approximately 30 seconds while lowering its package"), `cruise_agl_m`
  50 (150 to 300 ft, typically 165) and `pad_charge_s` (it is "charged wirelessly from nest
  charging pads where aircraft sit between deliveries"; no pack is swapped), all from the FAA's
  environmental assessments. The task layer flies them; nothing is specific to the scenario.
- **Charging is on the pad, and stops with the power.** The nest keeps no packs. An aircraft
  charges whenever it stands there, and the energy rule alone says whether what it holds covers
  an order, counting both hovers (`drop_hover_s = 60` in the scenario's policy). When the nest
  loses power the chargers go off and each aircraft flies on what it has.
- **The charging time is a judgement.** None is published. `pad_charge_s = 1800` (a flat pack
  full in half an hour) is marked as one where it is set.
- **A failed motor lands the aircraft; it does not fall.** Wing's aircraft has 16 propellers and
  no parachute, and makes "a slow, controlled landing at a safe location" while a ground team is
  sent. The fault's effect takes `controlled = true`: the stand-in says so in its own words (not
  ArduPilot's thrust-loss report, which means a fall), lands where it is, takes no other mode and
  does not arm until a crew has had it (`[recovery] landed_away_s`, 15 minutes here, a
  judgement). The bridge raises it `landed_away` with the cause `motor` and offers the crew only.
  A fault may also wait until its vehicle is `away_m` from home, so it strikes on the way.
- **Its cruise height is above the nest's ground**, not the ground under it: the task layer does
  not follow terrain. (Rules 35, above, changed this.)

Checked with the same three headless runs (seed 7), each replayed exactly, and the three crates'
tests and clippy. Every flight shows the 30 s loading hover and the 30 s over the spot; flights
from the order to fly to the release now average 2.9 to 3.0 minutes (published: under four on
average), 131 of 135 under four, the longest 4.3. No run proposed a pack swap. Of 82 orders, with
approvals alone the nest flew 51 and couriers took 28: 75 on time, 4 late, 3 failed (all three in
a courier's hands at the police closure: fleetmesh-764, fleetmesh-gbo). The careful person: 41
and 41, 70 on time, 12 late, none failed. Nobody deciding: 43 and 36, 73 on time, 6 late, 3
failed and none left out, where 13 were left out before: aircraft no longer stand idle under the
swap threshold waiting for a pack. The aircraft with the failed motor landed 0.5 to 0.6 km out
with its order aboard in each run and the crew had it back 15 minutes later. These figures
replace the last entry's, and are a showcase's, not a score.

## 2026-12-08: a marketplace's site as Wing and DoorDash publish theirs (rules 33)

On 7 December 2026 Wing and DoorDash said they would take drone delivery to 50 communities in 10
US metros in 2027. The owner asked whether the testbed models what they run, then for a scenario
that mocks it as closely as the published record allows, with the courier (a person in a car), the
merchants and the failover to a courier added, and the aircraft's performance as published.

- **The courier is a vehicle, and a base may have couriers** (`COURIER_BASES_SINCE`; dispatch.md).
  The courier was a timer. With `[couriers] bases` a hand-over moves the order to a base of cars
  (`dasher`), which are assigned, checked and sent like any vehicle. Intake gives them what the
  nest cannot carry; with `auto_after_s` automation hands over what waits, what cannot leave, what
  comes back and what is given up on. Nothing published says what DoorDash does with a drone order
  that cannot fly (its help page says only that availability "may be temporarily paused"), so the
  failover and its seven minutes are a judgement, said so where they are set.
- **Orders come from merchants** (`[[merchant]]`): placed, prepared, walked to the nest. The due
  time runs from the placing. Preparation times are judgements (none is published).
- **The aircraft are in the catalog with a source on each figure** (sim/platforms.toml): cruise 59
  mph and no faster, payloads 2.7 lb and 5 lb, 150 to 300 ft, a 30 s hover to lower the order (the
  FAA's environmental assessments for Dallas-Fort Worth, April 2025, and Atlanta and Houston,
  August 2026); a 12-mile round trip and service within about 4 miles (Wing). A nest holds up to 24
  aircraft and 400 deliveries a day, 70 to 80% of them the smaller aircraft (the same
  assessments). Where Wing's pages and the FAA's documents disagree (60 or 65 mph, 2.5 lb) the
  FAA's is used.
- **What is not published is not invented as fact.** No wind, gust, visibility or temperature
  limit, no pad charging time, no climb rate, no pilot-to-aircraft ratio in use in the US (the
  type's criteria allow up to 20 to 1), no per-site volume, no courier time for a 2 to 4 mile
  order. The shipped policy's limits and the scenario's judgements stand in, each marked.
- **Modelled as a multirotor.** The engine treats a `vtol` as fixed wing (loiter holds, a slip
  release), which is wrong for an aircraft that hovers to load and to deliver; a `copter` at the
  published cruise speed with its endurance fitted to the published range is closer. Its wing's
  cruise power is not modelled (its hovers and its charging are, from rules 34: the next entry).
- **The place is a stand-in.** Terrain, wind and weather exist here for the Golden Gate only.
- **It is a showcase.** The hour is scripted; its figures are never quoted as a score.

Checked by running it headless with nobody deciding, with every held order approved, and with the
careful script person (seed 7); replay reproduced every decision of each run. Flights from the
nest to the release averaged 2.0 to 2.1 minutes over a mean 2.7 km (published: under four minutes
on average), all 128 under four and the longest 3.2. Of 82 orders the nest flew 35 to 52 and
couriers took 27 to 41; 16 went by courier for the address, 2 for weight and 4 for the weather at
intake. With approvals alone 77 were on time, 2 late and 3 failed (the order aboard the aircraft
that lost a motor, and two into the police closure, where the car is held short too and waits for
a person). The careful person lost none, 72 on time and 10 late, and stood the six larger
aircraft down for inspection after the motor loss. With nobody deciding 60 were on time, 5 late,
3 failed and 13 were still out when the run ended: each held order waits out its five minutes
unanswered, more aircraft sit loaded past `auto_after_s`, and twelve couriers cannot clear what
is handed to them.

It also runs live (`make start SCENARIO=wing-doordash`) after two corrections found there, not
headless, because only a live stack checks terrain on a radio path: the fleet file's spawn height
is above sea level and was the harbour's 3 m, 51 m under the car park, and the three mobile
towers are on the waterfront behind the heights. Spawns are at the ground's height and
sim/links.toml has a fourth tower on Lone Mountain (harbour-city's headless run is unchanged by
it). Seen live: all 36 heard, orders flown and driven, the console showing the nest, the kerb and
both aircraft types.

Found on the way and left: an area binds every vehicle, so an airspace closure stops a car; a
vehicle held short of an area is then refused for a lost-link plan of "continue", which names the
wrong reason on the failure.

## 2026-12-08: several officers, a watch each, under an area officer (rules 37)

The question was whether the AI watch officer's help holds as the fleet grows. It did not, for a
plain reason: one officer triages one item after another, so at four sites it was busy nearly the
whole hour and most of what it was asked reached the person untriaged at its deadline. Decided:

- **A hierarchy, in the policy** (`[officer.watches]`, schema 14, `OFFICER_WATCHES_SINCE`): an
  officer per watch (a site, a hub, or a named group of hubs), and the policy's `agent` as the
  area officer over them. Without the table nothing changes, and a log under older rules replays
  with one officer as before.
- **It divides the work, not the authority.** Every officer is bound by the same
  `[officer.handle]`; none approves. The area officer covers a watch whose officer is off and may
  rule on any item an officer holds.
- **One cause across hubs is one decision.** An incident family the policy names, at two or more
  hubs at once, is one pattern of the area; the area officer recommends one play and the person
  adopts it once for every hub (each hub's play is still its own record).
- **Replay** re-derives each routing from who was on watch and checks who gave each verdict.

Checked: the decision crate's and the bridge's tests (a replay test of three officers; a triage
test of two); a four-site wind-event hour, careful script person, seed 11, with the scripted
officer alone and as five (area and four sites), both replayed exactly. Alone: 29 turns, busy
3,462 s, 236 verdicts accepted and 367 refused as too late. As five: 204 turns, 491 accepted and
38 refused, the person's routed-at-once orders 105 against 204, and one ground stop adopted for
three hubs. The hour is scripted, so its dollars are not a score; the sweep on generated days
(`batches/officer-scale.toml`) is.

First pass of that sweep (one generated day, seed 101, measure-18): at one site the careful
person alone ended at -63 USD and with the scripted officer at 107; at four sites (180 vehicles)
519 alone, 626 with one officer and 625 with five. One person was enough in all five runs, and
one officer kept up at four sites, because a generated day's set pieces happen at the first site
only: the copies are quiet. On the wind-event hour above, where the wind is over every site,
the same measure asks for 14 people with one officer and 5 with the hierarchy. So the hierarchy
pays when a disturbance is shared across sites, and the sweep cannot show where one officer
stops keeping up until every copy draws its own day (bd fleetmesh: "Draw a day at every copied
site").

Two more generated days at one site and a second windy seed (six runs, each replayed exactly) say
how far these hold. The officer's gain in dollars is the day's, not a constant: +170 USD on seed
101 (a quiet day), +31,077 on 102 (a gust breach: the officer's ground stop kept aircraft out of
it, risk by exposure and third-party harm 29,912 alone and 3,190 with it) and -338 on 103 (a
wrong defect notice and a restriction; a 36,750 regulatory line in both arms). Three days do not
give a mean worth quoting. On wind-event seed 12 at four sites the hierarchy again cut the
refused verdicts (704 to 32) and the people needed (11 to 2), and its bottom line was worse
(-180,846 against -144,817).

Traced the same day (the two runs again, nobody deciding, everything rejected, and the hierarchy
with the play table set to always stop), because the first reading of that gap, "more orders
passed on, so more fly", was wrong: the person approved 5 orders with one officer and 3 with
five. What the runs show:

- **The hour's dollars are one hazard.** `gust-low-strike` (a judgement rate, 0.12 to 3.0 a flight
  hour) is about 96,000 USD an expected strike against about 1,500 of revenue, and the bottom
  lines are its expected strikes: 1.91 nobody deciding, 1.82 everything rejected, 1.57 one
  officer, 1.83 five. At three of the four hubs rejecting everything and the careful person with
  one officer differ by under 0.02: most of the exposure is aircraft already out when the gust
  rises, which no decision in the Inbox reaches.
- **The hierarchy is not what cost it.** Routing, verdicts and replay were right. Two script
  choices did, both exposed by officers that answer in time:
  - 0.16 of the 0.26 extra strikes: the area officer's play table recommends a **limits** play in
    the soft band (short trips, light parcels) and the person adopts a recommended play at once,
    at 423 s for three hubs. The hazard has no term for trip length or mass, so by the pricing a
    limits play in gusts only sends more descents. The lone officer was too late to recommend
    anything, so the person fell back on its own table's ground stop: it looked better by being
    overwhelmed. With the table set to always stop, the three hubs match the lone officer's.
  - 0.10: the stop with recall at the fourth hub came at 438 s where it had come at 399 s,
    because the person took the area's card first. Thirty-nine seconds at one hub is about
    10,000 USD on this pricing.
- **So neither "pricing" nor "behaviour" alone.** The pricing points the right way (stops beat
  rejecting beat nobody), but it is a judgement rate that swamps everything else, mostly on
  flights nobody decides, and it disagrees with the play table about whether limits help. Until
  one of the two is changed to agree with the other, and the bottom line is read net of what no
  decision could move, a windy hour's dollars rank timing accidents, not arrangements.

Left: the model officer has not run in a hierarchy (it costs the maintainer's own login: asked
first); the console does not show which officer holds an item.

## 2026-12-08: the gust near the ground differs by zone, and a play may bound it (rules 38)

The limits play and the gust hazard disagreed (above): the hazard charged every low descent by the
area's gust, the play's limits were trip, mass and battery, so no limit could pick the descents
that were the risk.

- **What changed.** A drop zone carries `gust_exposure` (the places file; absent: 1): the gust near
  the ground there as a share of the area's. The zone check (`DZ_GUST_AT_ZONE`) reads the area's
  gust by it, a limits play may name `max_zone_gust_mps` (the dispatcher holds back what is outside
  it), and the world's `gust-low-strike` reads the same factor when an aircraft is low within 60 m
  of a zone. `ZONE_GUST_EXPOSURE_SINCE` = 38; older rules read the area's gust everywhere and
  refuse the limit; replay finds one under an older header by its marker. The script table
  (`eval/headless/plays.toml`) bounds a gust pattern's play at the descent limit, 8 m/s. wind-event's
  zones take 0.55 (doorstep), 0.75 (locker), 1 (kerb): judgement, not measured.
- **Checked.** One engine test (a sheltered zone goes by the play, a less sheltered one waits,
  rules 37 refuse the limit) and the hazard's; wind-event, four sites, seed 12, four runs, each
  replayed exactly.
- **What it showed: the zone term works and does not make limits pay.** Expected low gust strikes
  and bottom line: nobody answering 1.31, -85,012 USD; reject-all 1.37, -88,194; one officer 1.93,
  -116,162; the hierarchy 2.10, -129,387. The plays sent 53 and 63 orders, all to sheltered zones,
  and descents onto doorsteps cost 0.03 of the hierarchy's 2.10. The rest of what the plays added
  (about 0.7 of 0.8) is the hub: the climb out and the return below 30 m at the area's gust, and a
  trip released in the soft band lands back in the peak. About 1.2% a trip against about 5 USD a
  trip earned: flying in this band loses under any rate above a hundredth of this one.
- **So.** Under this cost list the answer to a gust pattern is a ground stop, and a limits play in
  gusts is for the parcels worth the risk (an urgent one), not for the short and light. The script
  table still picks limits when the gust is inside the band and steady, which is now the script's
  fault alone; the hub's own exposure and the 0.6 an hour are the maintainer's to judge.

## 2026-12-09: a fast clock from the simulator, and a skip to the next alert

A person watching a scenario waited through it in real time: `FLEETMESH_RATE` moves only the
conditions' clock (bd fleetmesh-uef), and the world clock of [FASTFORWARD.md](FASTFORWARD.md) (one
schedule every process of the stack follows, the rate an audit event) is designed and not built.

- **What changed.** The headless simulator can serve the console (`Spec::serve`,
  `crates/fleetmesh-headless/src/sim/serve.rs`): the bridge's own router, console push and `/mcp`
  on the bridge's port, on the simulator's paused clock. The runner paces that clock against the
  wall clock (`python -m eval.headless.run <scenario> --arm silent --serve 8765`,
  `eval/headless/pace.py`). The menu offers it per start as Clock: Fast, and the console then shows
  a Speed control beside its clock (`GET` and `POST /api/clock`; a full stack's bridge answers 404
  and shows none).
- **Its rules, FASTFORWARD.md section 6's.** 1x, 2x, 5x, 10x or 20x while nothing needs the person;
  real time the moment something does (an approval, a review item, an alert that asks for a
  decision, a play the officer recommends: the console's own count, `needs_person`); "Skip to next
  alert" runs flat out (about 100x for 36 stand-ins here) until one arrives or the time is up.
  Stricter than section 6.4: nothing above real time while an item waits, so a decision's time is
  always real. A dev run only: the runner starts no credentials run.
- **What it is not.** Not the full stack: one process, links and vehicles in memory, stand-ins
  only (no SITL, so not the open world), the scenario's scripted weather and no live tidewater
  layers. Rate changes are not audit events: each is a line of the run's `pace.jsonl`, and run.json
  says `served`, `evidence: false`. The audit log's times are the simulator's, as in any headless
  run, and replay reads it as one.
- **Seams in the bridge's files** (`cfg(fleetmesh_headless)` only): the console feed sends at most
  one message a beat of the wall clock, ten a second (`sim_clock::real_tick`), and the pusher builds
  at most ten frames a wall second; a browser fell minutes behind a skip without them.
- **Checked.** wing-doordash from the menu on a second launcher: 36 of 36 vehicles ready, 20.3x
  measured at 20x, a skip from 19:01 to the first held order at 19:17:32 in 10 s with the console's
  clock and Inbox in step when it arrived, real time after, a clean end from the menu (run.json
  `ok`). Three tests of the pace (`eval/headless/tests/test_pace.py`), one holding the alert list to
  the console's. Not checked: a decision made in the console returning the clock to the rate
  (the pace test covers the rule; nobody decided in a browser), and the AI officer on the fast clock.
- **Acknowledgements reach the pace (later the same day).** The console keeps an Acknowledge in
  the browser and the bridge does not record it, so the pace went on counting an acknowledged
  alert and the clock stayed at real time until the alert cleared by itself (found recording
  wing-doordash: ten minutes of a gust alert). The console now names what it has acknowledged
  (`POST /api/clock` `acked`) and the pace leaves those out. Checked by a recorded hour of
  wing-doordash decided in the console: the clock went back to the skip after each decision and
  each acknowledgement, to the hour's end.
- **Open.** Whether the full-stack world clock is still wanted (SITL fleets and a credentials run
  can only get speed that way); whether a rate change belongs in the audit log.

## 2026-12-09: ground vehicles go by the streets (rules 39)

- **What.** A scenario may name a road file (`[terrain] roads`, baked from OpenStreetMap by
  `eval/headless/bake_roads.py` into `sim/roads/`, with its hash and licence beside it). Where a
  run has one, every order that sends one ground vehicle somewhere and names no way there (a
  pickup, a deliver, a return to a named hub, a transit to one point) is given the quickest way
  along the streets as its route points (`Decision::by_street`), whoever proposes it: the
  dispatcher, a person, an agent. The router (`fleetmesh_decide::roads`) keeps to one-way streets
  and turn bans and leaves out streets within 30 m of a no-go area in force or outside the
  approved areas.
- **Why the bridge and not the engine.** The engine already judges an order along the points it
  names (geofence, surface, time, energy) and logs them, so a street way needs no new check and a
  log replays from the points it carries. The road file is an input of the proposer, as a solver's
  answer is.
- **Rules 39, `STREET_WAY_SINCE`.** A pickup and a return to a named hub had no route; both now
  may name one (`route`, before the site). Older rules refuse such an order (`ORDER_WAY_IN`) and
  replay flags the field in an older log.
- **Checked.** One headless hour of wing-doordash (approve-all): of 3,021 samples of a car moving,
  98.6% were within 10 m of a street and 99.7% within 20 m (before: 71.8% and 83.5% with only
  deliveries routed); replay reproduced every decision.
- **Known limits.** A car that loses its link drives straight home (the autopilot's own return);
  the last metres from the street to a door or a stand are straight; the dispatcher's own time
  estimates, the courier hand-off time and the link-coverage prediction are still straight-line;
  cars that share a street are held by the separation rule as if they were converging aircraft
  (on-time deliveries fell from 0.91 to 0.85 in the same hour). bd fleetmesh-6y9 carries these.

## 2026-12-12: arms are judged on safety by rate, not by a run's outcome

The dollar bottom line could not rank the ways of running an hour: one close pass or one grounding
moves a run by more than the arms differ, and it can land on the careful arm. That is true to life
(a crash is rare and can happen to the careful), so the answer is in how arms are compared, not in
the world. Decided, as aviation does it:

- **Judge by rate.** Events are pooled over the seeds every arm completed and given per hour of
  exposure, with the difference between two arms and a bootstrap interval over the paired seeds. An
  arm is `lower` or `higher` only when that interval excludes 0.
- **Count the precursors.** The events that come before a harm (margins flown thin, flights under
  the minimum, incursions, failsafes, safety orders left to expire, stops overridden) happen often
  enough to count, so they are compared before the harms are. Alerts are shown and not judged.
- **Price the exposure.** The risk an arm took, at the real rates, whether or not a draw struck,
  per flight hour: read first, since no draw is in it.

Each run already carried these figures (METRICS.md 8.6, 8.7, 4.3); what was missing was the
comparison (`by_rate`, METRICS.md 6.2, eval/measure/byrate.py). Outcome rows say how many hours it
would take to tell two arms apart. Not done: the dollar bottom line still carries realised draws
(a ranking in dollars needs the same change there, or many more seeds), the expert page does not
show the new tables, and the precursor list is a first judgement.

Checked: two tests of the pooling and the verdicts; the officer-scale batch read again (three
seeds: every verdict is `too few seeds`, as it should be).
