# Decisions with real stakes: what the officer and the person are worth

Agreed with the maintainer on 2026-12-05, after the first results (`docs/results-2026-12-05.md`).
This is the plan for the next work. The disruption catalog and injection design it builds on is
`disruptions.md` (phase 15, `fleetmesh-kd2`); tracking is in bd under `fleetmesh-8ab`.

## 1. The framing

Demand is fixed. The dispatcher generates orders at a set rate, as logistics runs to a schedule,
and nothing the person or the watch officer decides creates more. The ceiling is delivering all of
it (the capture ratio). Decisions can only lose throughput or protect it, so "does the officer
raise value an hour" is the wrong question. What the officer and the person can be worth:

- **Throughput protected**: less of the schedule lost to holds that expire unanswered, to wrong
  rejections, to slow recovery after a disruption (a stop lifted late, a reroute not taken).
  Recovery is toward the plan, never above it.
- **Harm avoided**: important calls reaching the person in time, bad orders stopped.
- **The person's load**: fewer cards and a smaller worst five minutes, so the decisions made are
  considered.

What the first results say when read this way:

- The loss to protect is small today. From one site to eight, unanswered held items rose from 0%
  to 42% and capture fell only from 0.88 to 0.79: at most about nine points of throughput are
  lost to an overloaded person.
- Most lost throughput is not decision loss. wind-event captures 0.43 because of the wind and the
  hub's launch rate.
- An unanswered hold is cheap in our scenarios: the parcel is reassigned or goes late with little
  penalty. That understates what a missed decision costs in a real schedule.
- Each scenario has one to three scripted set pieces (wind-event one, harbour-city three,
  coastal-boat two) over archived weather, traffic, occupied drop zones and link drops, at the
  same times on every seed. Seeds vary only the order draws.

## 2. The work, in order

1. **Shortfall from the schedule by cause** (reuses existing runs). Split value not captured
   into: lost to conditions, lost to hub capacity, lost waiting for a person, lost to a wrong
   decision, lost to harm. The officer's value is the decision-attributable part it removes, plus
   harm avoided. Carry it through compare and the expert page. (Built 2026-12-05: METRICS.md
   section 2.9, measure-9, the table eval/measure/causes.toml; a ground stop is a cause of its own.)
2. **A seeded draw of disruptions of several types** (`disruptions.md` sections 3 and 4;
   `fleetmesh-kd2.1`, `kd2.5`). Five or six types from the catalog to start, drawn from the
   scenario seed so each seed is a different day: for example link loss over 10 s (8.5% of
   flights), failed first delivery attempt (3 to 8% of parcels), motor or propeller loss with
   parachute (about 2 per 100,000 flights), a hub outage, an obstacle raised after the survey, a
   pop-up restriction. Routine hazards at their real rates; rare ones compressed, with the
   compression stated in every report. Logged so the measures know what was injected.
3. **Scheduled commitments with penalties, and consequences that persist.** Deadlines that cost
   something when missed (a connection, a medical parcel, a dock slot). A lost vehicle or a
   closed hub reduces capacity for the rest of the shift, not one parcel.
4. **One cause with many symptoms, and gaps between the picture and the truth**
   (`fleetmesh-kd2.2`, `kd2.3`). Fog, a tower outage, a bad software release producing a burst
   across the fleet: the test of a pattern card. A forecast that misses a local effect, a battery
   draining faster than reported, a wrong drop pin: the person decides on the picture, the
   measure scores against the truth.
5. **Trade-offs with no free option, and the cost of caution.** A ground stop protects the fleet
   and misses a medical deadline. Grounding or rejecting must lose schedule visibly, so
   over-caution scores as badly as recklessness.
6. **Requests from outside parties** (`fleetmesh-kd2.4`): a fire service asks for a corridor, a
   regulator asks to ground a type, a customer disputes a drop. Only a person can answer.
7. **Scarcity**: limited packs, pads and spare vehicles, so helping one flight costs another.
8. **Then re-measure the officer.** Important-call recall fell to 0.82 at eight sites with the
   scripted officer, but "important" is defined against a thin set of events today. Rerun the
   officer across sites after step 2, on one tree.

## 3. Constraints carried over

- Everything generic: knobs in policy or scenario files, nothing naming a scenario in code.
- New decision behaviour gated on a named `*_SINCE` constant with replay in the same change
  (rules are at 19).
- Light testing while the design is in flux; the headless batches are the product.
- Disk: batches only through `eval.headless.batch` (the guard and gzip), `--parallel 4` at most,
  run sets deleted once recorded, worktrees removed when merged. Eight-site runs (18 minutes,
  0.5 GB each) only when the maintainer asks for them.
- Unmerged: branch `worktree-agent-ae9ba645630ed79be` (the officer with sites, pattern grouping by
  a whole cause, the expert page). Rebase onto rules 19, squash its fixups and review it before
  step 1 builds on the expert page.
