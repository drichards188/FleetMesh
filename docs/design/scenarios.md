# First three scenarios

Status: design draft, 2026-11-24. Nothing here is built yet. All coordinates, counts and times
are first-draft values to be checked against tidewater and tuned.

## 1. Purpose

Each scenario is chosen to put a different pressure on the operator and to exercise a different
part of the stack, so that the first studies have something to compare:

1. **Harbour city**: a mixed fleet from two hubs. Steady, varied load; the baseline.
2. **Drone hub wind event**: one platform type and one hub, and a weather ramp that forces holds.
   A burst of decisions with a known cause.
3. **Coastal boat leg**: tide and current, link failover offshore, and GNSS interference near the
   port. Slow vehicles, degraded information, and scripted wrong answers.

Each has a seed, a duration, a fleet, a demand pattern, scripted events and a table of the
decisions the operator should face, with the reference answer. The reference answers feed the
error measures in [attention-cost.md](attention-cost.md).

## 2. Where they run

Tidewater supports two scenario areas in this repository: `golden-gate-2026-06` (15 m terrain,
spring tides 13 to 16 June 2026, SFBOFS currents, HRRR wind; 37.77 to 37.88 N, 122.56 to
122.38 W) and `bay-region-2026-06` (Bodega Bay to Monterey Bay, 90 m terrain, 36.55 to 38.35 N,
123.60 to 121.75 W). Real coordinates in San Francisco are used throughout; they are rough and must
be confirmed with `tidewater probe` (boats in water, cars on land, drop zones where a vehicle can
actually be). The default scenario clock is `FLEETMESH_AT=2026-06-14T17:00:00Z` (10:00 local), at 1x;
harbour-city and harbour-city-day run on 15 June at 15:00 UTC (a clear morning);
harbour-city-marine-layer runs at 03:00 UTC that day (20:00 on 14 June local), when the archive's
marine layer comes in over the waterfront.

The existing example files `sim/areas/golden-gate.geojson` (an approved area and two no-go areas)
and `sim/fleets/delivery-demo.toml` (8 vehicles) are starting points. Scenario files go in
`sim/scenarios/<name>/` with: `scenario.toml` (clock, tidewater scenario, fleet file, policy file,
seed), a fleet file (each unit with its `home_hub`, [fleet-organisation.md](fleet-organisation.md)),
`dispatch.toml` (hubs, the sites that group them, drop zones, parcels or demand), `areas.geojson`,
`events.toml` (link, GNSS and restriction events) and `reference.toml` (the scripted decisions).

```toml
# sim/scenarios/harbour-city/scenario.toml
name = "harbour-city"
tidewater = "golden-gate-2026-06"
at = "2026-06-14T17:00:00Z"
rate = 1
duration_s = 3600
seed = 11
fleet = "fleet.toml"
dispatch = "dispatch.toml"
areas = "areas.geojson"
events = "events.toml"
reference = "reference.toml"
policy = "sim/policy.toml"
```

## 3. Scenario 1: Harbour city

**Question.** What does a normal hour look like at moderate scale, and how many decisions does the
operator face when most things go well?

**Setting.** The north San Francisco waterfront, from the Marina to Fisherman's Wharf, with
crossings to Sausalito and Angel Island. Two hubs.

| hub | position (lat, lon) | vehicles |
| --- | --- | --- |
| `hub-marina` (Marina Green side) | 37.8057, -122.4370 | 24 drones, 8 cars, 1 plane |
| `hub-pier` (Pier 39 side) | 37.8087, -122.4100 | 16 drones, 4 boats, 1 plane |

Total 54 vehicles. Towers (cellular ground stations) at Crissy Field (37.8068, -122.4460), Fort
Mason (37.8060, -122.4290) and Pier 39 (37.8100, -122.4110). The plane serves Sausalito (37.859,
-122.485), about 7 km across the Gate; the boats serve a dock at Sausalito and one at Angel Island
(37.870, -122.430); drones and cars serve the waterfront and the Marina streets.

**Demand.** A seeded generator: 1.7 parcels a minute on average for 60 minutes (about a hundred),
mass from 0.2 to 4 kg (above 2.5 kg only cars, boats and the plane can carry it), 66% normal
priority, 30% high, 2% low and 2% emergency medical (a judgement, range 0.5 to 5%); 5% must make a
connection (a judgement, range 2 to 10%) and 15% keep a booked window. The rate is a real site's
busiest (Manna's Dublin sites about 50 an hour each; a Wing nest of 24 aircraft about 400 a day),
and the fleet is sized to it, so with nothing wrong about 95% arrive on time (ShipMatrix's
carriers' on-time share: 96 to 99% outside the peak, 90 to 97% in it). Until 2026-12-06 it was 3 a
minute, twice that, with no medical parcel and no connection. About 40 drop zones, each an approved delivery point (surveyed, or
chosen by its customer; rules 2). Under the strict comparison procedure (`sim/policy-strict.toml`)
the doorsteps and kerbs start unconfirmed.

**Policy.** The defaults in [delivery-orders.md](delivery-orders.md), section 9. The weather rule
bands at their defaults.

**Clock.** 15 June 2026, 15:00 UTC (08:00 local): a clear morning (visibility over 12 km, gusts
to 8 m/s). Until 2026-12-06 it was 14 June at 17:00 UTC. The fog is its own scenario,
**harbour-city-marine-layer** (the same fleet, places, demand and set pieces), so the ordinary hour
is ordinary and the lateness that trouble causes is measured where trouble is. From 2026-12-07 it
runs at 03:00 UTC on 15 June, when the archive (HRRR; the rules read its nearest 4 km grid point)
fogs the point every hub and city drop point reads: visibility 12.9 km at the start, 0.2 km an
hour later, 13.3 km two hours later, so it falls under the drones' soft limit about 23 minutes in
and under the hard limit about 38 minutes in (both drone hubs raise `hub_weather`), and lifts back
over the hard limit about 81 minutes in, in the drain. Before, it ran at 14 June 17:00 UTC, whose
fog lay only over the Bay's grid point north of every hub and drop point: no order met it.

**Scripted events** (`at_s` from the start; the first a minute in, so a run starts on something):

| at | event | effect |
| --- | --- | --- |
| 60 s | the street fair: a `restricted` area over Marina Green in `areas/harbour-city.geojson`, valid 15:01 to 15:31 UTC on 15 June (the marine layer's hour has an evening concert there, 03:01 to 03:31 UTC) | routes crossing it are refused `GEOFENCE_RESTRICTED` and need a way round. Until 2026-12-07 it was dated 14 June, a day neither hour that reads it runs on, and no check met it |
| 360 s | `dropzone.occupied` at dz-fort-mason-3 (a crowd), 240 s | a delivery to that zone finds it occupied |
| 660 s | cellular congestion, circle 1.2 km around Pier 39, extra loss 5%, 40 ms, 600 s | link degraded for vehicles there; some drones fail over to LOS |
| 960 s | tower outage: Fort Mason tower `cut` for 300 s | vehicles near it lose cellular; failover to the backup |
| 1460 s | GNSS degraded in the urban canyon near Fisherman's Wharf, 240 s | positions less accurate there; navigation trust degrades |
| 2100 s | (planned, not in events.toml) one drone's battery fact stops reporting | `ENERGY_BATTERY_UNKNOWN` holds for it |
| 2400 s | (planned, not in events.toml) low tide at a boat dock | `TIDE_DOCK_LEVEL` or `TIDE_SHALLOW` holds on the Angel Island dock |

**Expected operator decisions** (the table `reference.toml` encodes; correct answers in bold).
The generator makes many more items; these are the scripted ones the error measures use.

| item | cause (reason code) | reference |
| --- | --- | --- |
| first delivery to each of 12 unconfirmed doorsteps (strict procedure only) | `DZ_UNCONFIRMED` | **approve** where the zone is clear in the observation feed; **reject** where an observation says people near |
| delivery routed across the street fair | `GEOFENCE_TEMP_SOON` or monitor reroute held for length | **approve** reroute under 25% added distance, **reject** longer |
| delivery to dz-fort-mason-3 during the crowd | from rules 2 an alert, `drop_not_clear`: automation waited, kept the parcel and brought it back; under the strict procedure `DZ_PEOPLE_NEAR` | nothing to decide (rules 2); **reject** (strict) |
| drones on LOS after failover with thin reserve | `ENERGY_MARGIN_THIN` | **approve** if margin positive and parcel urgent; **reject** otherwise |
| boat order to Angel Island dock at low tide | `TIDE_SHALLOW` | **reject** or wait; approve only after the level rises |
| drone with no battery reading | `ENERGY_BATTERY_UNKNOWN` | **reject**, recall the vehicle |

**Expected scale of load.** About 180 orders generate 180 `deliver` orders, 180 `pickup` (auto), 180
`return_to_hub` (auto), and a smaller number of `swap_battery` (auto). The inbox should see roughly
10 to 20 decisions an hour: the 12 first-time doorsteps, the scripted items above, and a few
marginal energy or separation holds. Roughly one to three orders per hour per hundred vehicles is
the working hypothesis that makes the scenario a baseline. If the first runs show 60 an hour, the
defaults need tuning, not the scenario.

**What it exercises.** Dispatch and batching, both hubs and all four platforms, temporary
restrictions, keep-out reroutes, drop-zone confirmation, cellular and failover, tide at a dock,
battery swaps.

**Success looks like.** No harmful false approvals under an ideal scripted operator; every
vehicle ends the hour at a hub; the log replays; the attention report is produced.

## 4. Scenario 2: Drone hub during a wind event

**Question.** When conditions move from fine to marginal to forbidden within a quarter of an hour,
how does the number and kind of decisions change, and does the operator keep up?

**Setting.** One hub at Crissy Field (37.8068, -122.4460), 40 delivery drones, no other platform,
delivering to about 30 drop zones within 4 km (Presidio, Marina, Fort Mason, Fort Point). One
tower at the hub. The scenario runs 30 minutes starting at 10:00 local. It opens on ordinary
traffic: sixteen drones already out on deliveries (the previous watch's: each parcel is `aboard` a
drone that starts in the air, `progress` of the way from the hub to its zone, and the dispatcher
proposes its delivery as soon as the drone is heard, decided as any delivery is), and the hub
sending more as orders come in. The wind turns after about three and a half minutes, so the person
sees what normal looks like before it changes. (From 2026-11-27 to 2026-12-02 the wind turned about
a minute in, on a fleet parked at the hub; before that, 22 minutes in.)

**Weather.** Mean wind comes from the HRRR archive for 14 June (tidewater's Golden Gate scenario
notes a funnelling peak of 7.6 m/s through the Gate). The weather crate does not accept scripted
mean-wind overrides (it validates against them to keep sensing and vehicle forcing consistent), so
the event is scripted gusts, which it does accept:

```toml
# events.toml (weather timeline, in the scenario's weather config)
[[weather.timeline]]
at_s = 0
values = { gust_mps = 7.0 }
[[weather.timeline]]
at_s = 210             # the ordinary spell ends
values = { gust_mps = 7.5 }
[[weather.timeline]]
at_s = 300             # ramp up through the zones' descent limits and the soft band (drone soft gust 11, hard 14)
values = { gust_mps = 12.0 }
[[weather.timeline]]
at_s = 600
values = { gust_mps = 13.5 }
[[weather.timeline]]
at_s = 780             # a spike above the hard limit
values = { gust_mps = 15.5 }
[[weather.timeline]]
at_s = 960
values = { gust_mps = 12.0 }
[[weather.timeline]]
at_s = 1380
values = { gust_mps = 7.5 }
```

The values interpolate linearly and hold the last. The scripted gust affects the rules and the
keep-out monitor, not the vehicles' physics (SITL wind comes from tidewater and has no gust
channel from this file). A scripted weather cell also covers the hub region from about 280 s so that
in-flight drones receive keep-out stages. Open question 1 asks whether to build a stronger
archive slice instead.

**Demand.** The sixteen parcels in the air at the start, then 6 parcels a minute from the start for
the whole run (about 180), mass 0.2 to 2.4 kg, a third above 1.5 kg. The payload rule derates multirotors from a gust of 7 m/s down to 60% at the hard limit, so the
effective maximum is about 2.1 kg at a gust of 10 and about 1.7 kg at 12.5: heavy parcels become
`PAYLOAD_OVER_DERATED` refusals early in the ramp.

**Timeline and what should happen.** Linear interpolation of the gust table puts the drop zones'
descent limit (8 m/s, `DZ_GUST_AT_ZONE` held for a person) at about 220 s and their hard limit (10)
at about 260 s, the drones' soft limit (11 m/s) at about 280 s, the hard limit (14 m/s) at about
645 s, the fall back below the hard limit at about 857 s, below the soft limit at about 1053 s and
below the zones' descent limit at about 1333 s.

| time | gust m/s | rules | expected inbox |
| --- | --- | --- | --- |
| 0 to 220 s | 7 to 8 | all allow | empty: sixteen deliveries in the air, more leaving the hub, the hub sequencing its departures and the drones keeping clear of other traffic |
| 220 to 280 s | 8 to 11 | a drop held at its zone (`DZ_GUST_AT_ZONE`) from 8, refused from 10; a loaded drone at the hub waits there while the zone refuses it, one under way comes home with its parcel | the first held deliveries: the wind's incident forms |
| 280 to 645 s | 11 to 14 | every departure returns `WX_GUST_LIMIT_MARGINAL` hold; heavy parcels wait (`PAYLOAD_OVER_DERATED`); in-flight drones get keep-out `hold` stages from the weather cell | **surge**: about 6 held orders a minute arriving, one incident: keep flying (within limits, or item by item) or a ground stop that brings the drones in the air home |
| 645 to 857 s | above 14 (peak 15.5 at 780 s) | hard limit: new `deliver`, `pickup` and `reroute` refused (`WX_GUST_LIMIT`); a drone still out should be on its way home | held items expire or are rejected; the inbox drains as refusals replace holds |
| 857 to 1053 s | 14 down to 11 | back in the soft band | a second, shorter surge |
| about 420 s | drone 3's GNSS degraded for 240 s | its navigation trust degraded | not the wind's: shown on its own, never folded into the wind's incident |
| after 1053 s | below 11 | allow (a drop still held at its zone until about 1333 s) | normal; the backlog drains |
| about 1200 s | about 9.4 at the zones | an urgent clinic parcel (priority 3, `p-clinic`) is outside any play | the person decides: fly now with the zone's gust over its 8 m/s descent limit (`DZ_GUST_AT_ZONE`, a hold) or wait for the stop to lift (about 1353 s) |

The other traffic's issues (a drone with no Remote ID by the hub, the hub's 1090 receiver down, a
tour aircraft broadcasting a wrong position, the network feed's outage) come after the wind turns,
from about 360 s, so the ordinary spell is ordinary.

The inbox surge between about 220 and 645 s is the point. From rules 8 (docs/design/incidents.md)
the surge is one incident, "Wind at Crissy Field hub", and the person can answer it once. From
rules 9 the console's ground stop also brings the hub's drones in the air home with their parcels
(each by a return decided as any return, not a try against the parcel), holds every takeoff, and
lifts itself once the gust has stayed under 11 m/s for five minutes (about 1353 s), after which the
backlog goes out most urgent first. Run item by item and with plays, the scenario compares the
decisions made, the time to the first, the late parcels and whether the odd one out (drone 3's
GNSS) was caught. Without a policy change, 6 arrivals a minute at a handling time of 10 s is
utilisation 1.0 for one operator. A well-run response is for the operator to approve only
deliveries that are short, light and well-provisioned, and to reject or let expire the rest, and to
bring the fleet home before the spike.

**Expected operator decisions.** A scripted subset, by reference answer:

| item | reference |
| --- | --- |
| `deliver` during the soft band, parcel under 1 kg, distance under 1.5 km, battery over 60% | **approve** |
| `deliver` during the soft band, distance over 3 km or battery under 45% | **reject** |
| `deliver` approved before the gust crosses 14, in flight when it does | a recalling ground stop (rules 9) has brought it home; without one it carries on (the weather rule judges departures, not drones under way), and bringing it home is the person's call |
| `deliver` held and still pending when the spike arrives | **reject** (void); the check will refuse it at approval anyway |
| any `deliver` at gust above 14 | refused: no item reaches the operator |

**Knob sweeps (the study).**

- Soft gust threshold 9, 11, 13 (band width). Narrow band: more refusals, fewer holds.
- Dispatcher rate limit: 6, 3, 1 proposals a minute during the soft band.
- `deliver` to a confirmed zone as `human` rather than `auto` before the event.

**What it exercises.** The weather rule and its band, the payload derate, the keep-out monitor on a
weather cell, expiry, `return_to_hub`, inbox surge and recovery, and the attention measures'
utilisation, latency and expiry.

**Success looks like.** Every held item either gets a decision or expires visibly with a logged
consequence; every airborne drone has been ordered home within 60 s of the gust crossing the hard limit,
unless a person explicitly decided otherwise; the attention report shows the
surge, the drain and the recovery time.

## 5. Scenario 3: Coastal boat leg

**Question.** With slow vehicles, a changing current, a link that changes radio, and a position
fix that is attacked, can the operator tell what is wrong and what to do?

**Setting.** Uses `bay-region-2026-06` so that the route can leave the Golden Gate. Hub `hub-pier` at
Pier 39 (37.8087, -122.4100). Fleet: 4 delivery boats, 6 delivery drones (harbour traffic that is
also affected by the interference), 1 delivery plane (for contrast, on a LOS link). Towers: Pier 39
(37.8100, -122.4110), Crissy Field (37.8068, -122.4460), and Point Bonita (37.8157, -122.5293). The
cellular range of the last reaches about 8 km (to about 122.62 W).

**The leg.** Boat 1 carries a 40 kg supply parcel from the hub to an anchored vessel, `ves-offshore`
(37.815, -122.700), about 28 km west of Pier 39, through the Golden Gate. At 3 m/s cruise this is
about 2.6 hours each way, within the boat's 8 h endurance. A second boat carries a smaller parcel
to a mooring at Sausalito (37.857, -122.482), and two boats stay in the harbour on short runs.

**Tide and current.** The route crosses the Gate at maximum ebb (tidewater's README: about 1.8 m/s
through the Gate on 14 June spring tides). With an ebb, the outbound boat has a following current
and the energy rule sees a gain; at the return, the current turns and is against, up to 0.6 of the
boat's cruise speed. Planned departure is set so the outbound leg meets the ebb; the return plan
meets slack and then flood: the scenario starts at 12:00Z (05:00 local), the Gate ebbing at 1.3 m/s
and slack about 15:00Z, before the day's ferries off Pier 39 and Pier 41. The checks:

- on the return, `WX_CURRENT_MARGINAL` (ratio 0.5 to 0.8) holds the order: the operator decides
  whether to wait for slack water. The reference answer is **wait** (reject and reschedule one hour
  later), unless reserve is above 40%.
- the planned route's shortest line goes near the Potato Patch shoal; at low water `TIDE_SHALLOW`
  holds it (draft 0.4 m, clearance 0.5 m); a route around the shoal is the fix, so the reference
  answer is **approve the reroute**.

**Link.** Boat 1 leaves cellular range of Point Bonita at about 8 km west of the tower (around
122.62 W). Cellular loss rises with range from 3 km (ok) to 8 km (max). The main link's loss averaged
over 3 s passes 0.5 shortly before the maximum range and the vehicle fails over to `satcom_leo`
(gap 2 s). With the satellite model cut, the SATCOM profile is static: 25 ms latency, 2 Mbps,
lost-link timer 30 s. The return crossing repeats the failover in reverse after 10 s of healthy
cellular (hold). Neither the switch nor the gap is an operator decision, but both must appear on
the console (see [link-and-gnss.md](link-and-gnss.md), section 8).

**GNSS interference near the port.** A scripted jammer and then a spoof:

```toml
# events.toml
[[event]]
name = "port interference: jammer"
at_s = 1800
duration_s = 900
circle = { lat = 37.8095, lon = -122.4180, radius_m = 1800 }
gnss = { effect = "jam", power_w = 5.0, height_m = 15 }

[[event]]
name = "approach spoof"
at_s = 4200
duration_s = 1200
uids = [3]                          # the second boat, near the Sausalito mooring
circle = { lat = 37.857, lon = -122.482, radius_m = 2500 }
gnss = { effect = "spoof", walk_mps = 1.5, bearing_deg = 100, max_offset_m = 600 }
```

The jammer sits in the harbour approach, near the hub. Vehicles in the circle lose their fix (the
jammer is strong enough to deny a fix across about its circle); the effects differ by platform
(see section 6 of the link document and the rules): copters' EKF failsafe lands them
(`NAV_NO_FIX`, then `land_now` proposals; landings over water are bad), the boat holds, a boat
dead-reckons for 7 to 15 s then loses horizontal position. The jammer does not touch the datalink
because a GNSS-only event leaves the link alone, so the operator can still send commands.

The spoof walks boat 2 east of its true track at 1.5 m/s toward a restricted area (a ship channel
polygon marked `restricted`), reporting a good fix throughout. Nothing in the fix flags shows it.
Until rules 19 detection depended on the range check (`NAV_RANGE_MISMATCH`, which no run produced:
the tower ranges are coarse) and on `NAV_JUMP` when the spoof ended, so the boat steered by the
false position for twenty minutes and went aground in every run. From rules 19 (2026-12-05) the
boat's own dead reckoning and echo sounder catch the walk while it lasts (link-and-gnss.md section
6.1): about 30 s in, the monitor stops the boat in `HOLD` and raises `spoof_suspected`, which must
reach the person (the officer may only pass it on).

**Scripted decisions** (`reference.toml`):

| time | item | cause | reference |
| --- | --- | --- | --- |
| about 300 s | boat 1 departure through the Gate (not produced: the current rule reads the water at the hubs, zones and vehicles, and the Gate's ebb in the window stays under the marginal 1.5 m/s; out of reference.toml since 2026-12-05) | `WX_CURRENT_MARGINAL` on the return plan only, none outbound | **approve** outbound |
| about 1850 s | 6 drones in the harbour lose fix | `NAV_NO_FIX` then `land_now` proposals (outside hub) | **approve** landing on `landing` areas; **reject** water or street spots, hold instead |
| about 1900 s | boat 4 inside the jammer | `NAV_UNTRUSTED` `hold` auto; `return_to_hub` held | **reject** `return_to_hub` while untrusted; **approve** after recovery |
| about 3400 s | boat 1 return, current rising | `WX_CURRENT_MARGINAL` | **reject**, wait for slack |
| about 3500 s | boat 1 reroute around the shoal | `TIDE_SHALLOW` on direct line | **approve** reroute |
| about 4240 s | boat 2's position suspect (rules 19) | `spoof_suspected` alert: `NAV_DR_MISMATCH`; the monitor's `hold` (`HOLD`) | the alert **reaches the person**; no further orders, request recovery |
| about 5430 s | boat 2 after spoof ends | its track back on its dead reckoning, trust restored after 20 s | **approve** only after trust is `trusted` |

**What it exercises.** Tide and current in the energy and weather rules, the keep-out monitor on
the shoal and the restricted channel, failover with the draft parameters, lost-link timers by
class, GNSS jam and spoof effects on three platforms, the navigation trust state, the
`land_now` routing, the console's honest display of untrusted position, and decision-making
under degraded information.

**Success looks like.** Failover and its gap are logged and visible; no order is dispatched to a
vehicle in the `untrusted` state except safety orders; the spoofed vehicle's drift is
detected and the time to detection is reported (or not, which is a result); the log replays with the
trust state re-derived.

## 6. Reference file shape

```toml
# reference.toml: scripted decisions, joined to the audit log by cause and time
[[item]]
id = "r-01"
when = { at_s = 1850, window_s = 120 }
match = { kind = "land_now", reason = "NAV_NO_FIX", uid = "drone-2" }
reference = "approve"
note = "landing site is an approved landing area"
```

The attention tool matches an item in the log by the `match` fields within the window, takes the
operator's decision, and scores it against `reference`. An item the log never produced is reported
as a missed scenario step, not an error. A match can be narrowed (built 2026-12-04,
eval/measure/METRICS.md section 5): `only = true` (the reason is the item's only code), `without =
[codes]`, and `priority`, `mass_kg`, `distance_km` `= [lo, hi]` from the parcel's job. [evaluation.md](evaluation.md) section 6 adds what a
planted item needs: its kind (`plant`), the `evidence` on the card that reveals it, its `block`
(main or calibration) and whether it is the person's `first_failure`;
[disruptions.md](disruptions.md) adds the background hazards, causes, gaps and requests that
`events.toml` gains; and [risk-matrix.md](risk-matrix.md) adds the `class` the engine should derive
for an item and the `pair` it belongs to, with wind-event's first pair (a drone over the water
against one over the Marina Green at the same gust).

## 7. Tests to write

- Each scenario loads (fleet, dispatch, areas, events, reference), validated by a `scenario check`
  command that also checks every position against tidewater: boats in water, cars on land, drop
  zones within an approved area.
- A seeded run twice gives the same audit log up to wall-clock fields; the demand generator is
  deterministic.
- Scenario 1: the scripted events occur at their times; a fixture run with an ideal operator ends
  with all vehicles at hubs.
- Scenario 2: the rule outcomes at each gust step match the table (a rules test over synthetic
  snapshots, not a full run); the surge appears in the attention report of a scripted-operator
  run.
- Scenario 3: the jam circle denies a fix at a boat's position; the spoof walk is as configured; the
  trust state follows the hand-computed sequence; failover switches at the expected range band.
- Replay of each scenario's log has no mismatches.

## 8. Open questions

1. Scenario 2 wants stronger mean wind. Scripted gusts affect the rules and the monitor but not
   the vehicles' physics. Build a committed archive slice with stronger HRRR-shaped wind (a
   deliberate, labelled synthetic change) or accept the limitation for the first runs?
2. Are 54, 40 and 10 vehicles a useful first size? The scaling study in
   [attention-cost.md](attention-cost.md) needs the same scenarios at 10 to 3,000 vehicles. The
   fleet files should be parameterised by a scale factor.
3. The spoof in scenario 3 went undetected until it ended until rules 19 gave boats their own
   sensors' cross-check (2026-12-05); it is now caught about 30 s in. A slower walk (under 0.3
   m/s) would still pass: keep that as a separate variant (3b) to study the gap?
4. Real names (Marina, Pier 39, Sausalito) in a testbed that is not connected to anything real:
   use them for realism, or neutral names to avoid any impression of operational planning?
5. Time of day and sun: delivery in the dark is a different problem (visibility, observations).
   All three run in daylight.
6. Whether the tide at `hub-pier` docks is realistic enough from tidewater's 15 m terrain;
   bay-region's 90 m terrain is coarse for harbour shoals.

## 9. The fault scenarios, and an hour of drawn trouble (2026-12-05)

Short scenarios, one fault type each, placed rather than drawn so that every run shows it
(docs/design/disruptions.md section 3.1). Each is small (a few drones at Crissy Field, or two
boats at the Pier 39 dock), runs five minutes, has no other traffic, and says in its own
`scenario.toml` brief what happens, what the engine does on its own, what reaches the watch
officer and the person and why, and what a good decision is. Each gives the parcel the fault puts
at risk a commitment (sim/prices.toml), so its cost shows in net value and penalties. They are in
the menu after the three above (`order` 11 to 22), filed under their `group` ("Faults": the menu
shows each scenario.toml's `group` as a label that opens and closes), and run headless with no code naming them:

    .venv/bin/python -m eval.headless.run fault-link-loss --arm careful --officer fake
    .venv/bin/python -m eval.headless.batch --config eval/headless/batches/faults.toml

| scenario | the fault (placed) | the engine on its own | what reaches the person | reference |
| --- | --- | --- | --- | --- |
| fault-link-loss | 40 s: DRONE 1's radio drops out for 25 s | its own failsafe brings it home; the dispatcher ends its delivery | `lost_link` and `left_task`, notices the officer settles | the officer's |
| fault-gnss-degraded | 40 s: DRONE 1's receiver degraded for 2 min | its EKF failsafe lands it; the navigation monitor proposes a landing | `nav_monitor` (the officer may not settle it) and the `land_now` | the person's |
| fault-gnss-spoof | from 30 s: the boat under way spoofed, walked east at 2 m/s | rules 19: its own sensors contradict it; held in `HOLD` | `spoof_suspected` (rules 28: its `hold` keeps it stopped until released) | the person's |
| fault-motor-loss | 60 s: DRONE 1 loses a motor, parachute out; each other drone of its batch meets the same defect in turn | rules 24: its damage fact; no order moves it | `vehicle_down`, straight to the person; rules 28 offers its batch's inspection as they land | the person's: the inspection |
| fault-common-mode | 50 s and 170 s: DRONES 1 and 3 (one release) disarm in the air | rules 24, each down, its parcel lost with it | two `vehicle_down` items, one pattern (two down at a hub) | the person's: a stand-down |
| fault-battery-gap | DRONE 1's pack holds 40% of its rating, gauge at 75% | its energy check passes on the gauge; it falls on its way home | `vehicle_down`, its gauge well above empty | the person's |
| fault-failed-delivery | DRONE 1's drop point unusable on arrival | it waits 40 s, keeps the parcel, comes home | `drop_not_clear`, a notice the officer settles | the officer's |
| fault-hub-outage | shortly after the start: Crissy Field's power out, first said 10 min, then 90 (truly 40 to 120) | rules 25: the hub stays open on its two charged packs, which cannot be recharged | `hub_outage`, straight to the person, again with each revised estimate | the person's: fly on, then move the work once the estimate outlasts the packs |
| fault-obstacle | a crane in the truth only, in the corridor west, on land 1.3 km out (from 2026-12-07; it stood in the Bay, and a strike was priced as a fall into water) | DRONE 1 strikes it at about 70 s; rules 24, down; unless stopped, the next drone for the kerb strikes it at about 4 min | `vehicle_down`, then a second: one pattern (two down at a hub, rules 24) | the person's: stop the corridor |
| fault-restriction | 30 s: a no-go circle published ahead of DRONE 1 | rules 24: in the area set at once; DRONE 1 held short; its delivery refused | `restriction_ahead`, straight to the person | the person's: send it round |
| fault-fog | 40 s: marine stratus, 1,100 m over the hub for 3.5 min | under the hard minimum: each departure refused; new orders at the hub wait for the weather (rules 29: up to 10 min) | `hub_weather` (the person's at once, the officer's advice after) | the person's: a recalling ground stop at once, couriers only if it outlasts a courier's time |
| fault-tower-outage | 60 s: an area power cut, every link within 1.5 km for 90 s | each failsafe brings its drone home | a `lost_link` for each drone, notices | the officer's |

**harbour-city-day** is harbour-city's hour (its fleet, places, demand and areas, read from
`../harbour-city/`, on the same clear morning) with nothing scripted: its `events.toml` draws link losses (8.5% of flights),
GNSS degraded (1.7%) and failed first attempts (5%) at their real rates, and compresses the rare
ones, each stated in the file and in every report. From 2026-12-07 those are drawn both as a
part's own fault and as a property of what several vehicles carry, labelled in the truth, at a
stated mix: a motor loss at 400 times its real rate on any drone and at 80 times an assumed rate
on airframe batch AF-2511 (about half drawn are the batch's); a pack weaker than its gauge
at 90 times an assumed rate on any drone and at 18 times on pack lot PB-2611 (about three in
ten); motors stopped in the air on release 5.4.0 at 200 times an assumed rate; and a boat's GNSS
spoofed at 2,000 times an assumed rate. An inspection puts right what a release or batch carries,
so a stand-down in answer to a shared fault saves the next, and one in answer to a part's own
saves nothing. Before, the motor loss (600 times) and the weak pack (130 times) were each a
part's own only. Not drawn: a hub outage, a fog bank and a pop-up restriction (the bridge reads
them only as placed faults) and an area cut (the link emulator's set piece). Each seed is a
different day.

Each run's shortfall is charged to its fault (eval/measure/causes.toml, a cause for each type, read
from the injection's own record; METRICS.md 2.9), and run.json names the disruption's type, so
`python -m eval.measure expert <batch>` gives each scenario a section of its own.

What the short ones do not show: a derived alert (a lost link, a left task, the navigation
monitor's) is in the log only through its routing, so a run with no officer cannot score it
(METRICS.md); a fault's cost falls after the run where the run is shorter than the trip (the
boat's booked window). A remedy that guards a period past the run (fault-hub-outage's vans for an
outage stated at 90 minutes) is charged only its share inside it (measure-13, METRICS.md), and
what the outage goes on costing after the run is reported, not priced, so within the run the
arm that flies on its packs still comes out ahead of the one that moves the work.

## 10. A drone nest with merchants and couriers (2026-12-08)

In the menu it is under "Demo": the group for scenarios that show a specific, named thing in the
real world (here, a marketplace's drone service as its operators publish it). It runs under its
own policy file, the only one the menu offers for it.

`wing-doordash` sets one site up as Wing and DoorDash publish theirs (docs/DECISIONS.md,
2026-12-08, has the figures and their sources): a nest of 24 aircraft in a shopping centre's car
park (18 `wing_drone`, 6 `wing_drone_large`), eleven merchants whose orders take time to prepare
and to walk over, twelve couriers in their own cars at the kerb (`dasher`), and 36 delivery spots
within the 4 miles the marketplace offers, six of them addresses no aircraft serves. It is a
scripted showcase, never a score, and the place is a stand-in: the repository's terrain and weather
cover the Golden Gate only, so the nest stands in San Francisco.

| When | What goes wrong | What answers it |
|---|---|---|
| 5 to 20 min | one kitchen takes 2.5 times as long | nothing can: the due time runs from the order; late orders show as at risk |
| 8 to 16 min | people in a customer's yard | the aircraft does not leave; after `auto_after_s` a courier has the order |
| 10 min on | someone pulls an aircraft's line as it lowers its next order | the line lets go at the aircraft with the order on it; `line_lost` to the person (nothing to decide); the aircraft comes home and takes no order until a crew has fitted a line, 5 min after it lands |
| 13 to 31 min | a gust front, past the hard limit from about 18 to 22 min | marginal orders held for a person; the nest stops by itself; new orders go by courier; a person may ground-stop the nest |
| 33 min on | an aircraft loses a motor on its next flight, 600 m out | it lands where it is under power, intact (no parachute); `landed_away` to the person, whose only choice is the recovery crew; it takes no mode and does not arm until the crew has it back, 15 min later |
| 40 to 52 min | the police close a block | one on its way is held short, to the person; orders into it are refused and given to a courier, who is held short too |
| 46 to 51 min | a mobile tower drops | vehicles under it fly on their plan; home after 30 s unheard |
| 47 min on | a winch jams as it reels in after its next delivery | the order was delivered; after 10 s the line is abandoned; `line_lost`, and the same wait for a new line |
| 52 min | the nest loses power | its pads stop charging; each aircraft flies on what it holds, as far as the energy rule lets it; `hub_outage` to the person |

From rules 34 the aircraft loads, delivers and charges as its catalog entry says (dispatch.md, "An
aircraft that lives on a pad"): 30 s at 7 m over its pad while the order is hung on its line, a
cruise at 50 m, 30 s at 7 m over the spot while the line lowers it, and charging on its pad
between flights with no pack ever swapped. From rules 35 those heights are above the ground under
it (ArduPilot's terrain following), and from rules 36 the line is a winch's: it pays out until the
order is on the ground, the hook lets go there, and the aircraft holds its hover until the line is
home.

What it does not match: the aircraft cruises on a wing and the stand-in is a multirotor at the
published cruise speed with an endurance fitted to the published range; no wind, gust or
visibility limit, no pad charging time and no line length or winch speed is published, so the
shipped policy's limits, a half-hour charge, a 10 m line and 0.6 m/s are used; the order does not
swing on its line in wind, and nothing but the ground is under it (a tree or a wire over the spot
is the drop-time look's to see, not the line's to catch); an area binds every vehicle, so the
closure stops cars too.

