# FleetMesh

Open-source testbed for supervising large fleets of autonomous delivery vehicles (the last mile
first, then most of logistics: semis, ships and the port, aircraft, passengers; see
docs/design/modes.md). One operator oversees many nodes; the first question is whether human
judgment over consequential decisions stays meaningful as the fleet scales. Every order is
checked by a deterministic engine and routed by policy (sent at once, or held for a person);
agents propose and explain but never approve; every decision is logged in a hash-chained audit
log that replay can re-derive.

Status: forked from an earlier project (Murmur) and still being cut down. The rename to `fleetmesh-`
crates, `FLEETMESH_*` env vars and paths is done (see docs/DECISIONS.md). Treat any module that
has no transport meaning as scheduled for removal, not as design to extend.

@AGENTS.md

## Start of a session

1. Read `docs/PLAN.md` and `docs/DECISIONS.md` when they exist for the delivery plan; until
   then the plan is in bd.
2. `bd ready` for open work (bd usage in AGENTS.md).

## Run and verify

- `make doctor` checks the machine; `make setup` builds everything (about 30 minutes, mostly
  downloading real-world conditions and building ArduPilot's simulator in `~/ardupilot`).
- `make check` runs typecheck, lint, `cargo clippy`, `cargo test` and tidewater's tests.
  Tidewater alone: `.venv/bin/python -m pytest -q tidewater/tests`.
- Console http://localhost:5173, bridge http://127.0.0.1:8765 (`/api/state`, `/api/intents`,
  `/api/inbox`, MCP at `/mcp`). A run is dev by default (header ids, red DEV pill, never
  evidence); `FLEETMESH_AUTH=credentials` signs operators in with their own password or passkey.
- Measure a run headless (no stack, a scenario hour in under a minute):
  `.venv/bin/python -m eval.headless.run harbour-city --arm silent|approve-all|reject-all|ai`
  writes a run directory under `logs/headless/` with its `measures.json`;
  `make headless CONFIG=eval/headless/batches/first-measure.toml` runs a batch and compares it
  (`python -m eval.measure compare <batch> --html out.html`). `--set key.path=value` overrides a
  policy value for a variant; `--arm careful` is a rule-table script operator; the
  script people take their times, misses and advice-following from published figures
  (`eval/headless/person.toml`; `--person ideal` is the fixed-time script as before); `--officer ai|fake`
  adds the watch officer to any arm (`--officer-watches site|hub`: one officer per watch under an
  area officer, rules 37); `--water off` runs in still water. `python -m eval.headless.whatif
  <run dir>` runs a finished run again with each decision changed and says which were right
  (`whatif.json`; `--force <point>=<option>` forces one in any run). The scored hour is generated, not scripted: `harbour-city-drawn` has a
  `draw.toml` and each seed draws its day (gust, fog, which carrier is faulty, a defect notice right
  or wrong, outages, stakes; `eval/headless/draw.py`, truth in run.json `generated`;
  `batches/generated.toml`); a scripted scenario shows a capability and is never quoted as a score. Two ways to grow the fleet,
  which compose: `--scale K` puts K times the vehicles and demand on the same hubs; `--sites N`
  copies the drone hubs N times, each with its scale-1 fleet and demand, fitted to the place by the
  constraints and outcomes in `sim/sites.toml` (a scenario's own `sites.toml` and
  `--set sites.<key>=<value>` change them; the grids come from scenario.toml `[terrain]`); the fit
  report in run.json `sites_fit` says what bound and what fell short (harbour-city holds 8 at
  1,300 m; `batches/site-sweep.toml` sweeps it, `sites = [...]` in any batch). The `ai` arm decides as the
  operator on your own `claude` login; it is for headless runs only and never evidence about
  people. Numbers: `eval/measure/METRICS.md`; costs: `sim/costs.toml`.
- Watch a scenario faster than real time: the menu's Clock: Fast (or
  `.venv/bin/python -m eval.headless.run <scenario> --arm silent --serve 8765` under a running
  `make start` menu) serves the console from the headless simulator; the console's Speed control
  sets 1x to 20x between the items that need the person and skips to the next one
  (`eval/headless/pace.py`). Stand-ins only, a dev run, never evidence; `FLEETMESH_RATE` still moves
  only the conditions' clock on a full stack.
- Live path is Rust: `crates/fleetmesh-bridge` (REST, MCP, tasks), `crates/fleetmesh-standins`
  (stand-in vehicles), `crates/fleetmesh-linkemu` (link emulator), `crates/fleetmesh-decide` (the
  decision engine, audit, replay). `tidewater/` supplies real terrain, tide, current and wind.

## Gotchas

- Disk and memory: a headless run's raw audit log can reach several GB, and the WSL virtual disk
  only grows. `eval/headless/diskguard.py` is the guard: the batch runner checks it before each
  run and gzips a finished run's logs (`--keep-raw` to keep them), and `.claude/settings.json`
  runs it as a hook that holds back builds, test suites, headless runs and new agents when room
  or memory is short. `python eval/headless/diskguard.py` prints the state. Delete run sets a
  newer one supersedes, and remove a worktree (with its `target/`) once its branch is merged.
- Build the release binaries together (`make build`, or one `cargo build --release` naming
  `-p fleetmesh-headless -p fleetmesh-decide -p fleetmesh-bridge --bins`): a `fleetmesh-replay`
  built alone gets other library features and reports every line of a good log as not canonical.
- Never `pkill -f <pattern>` that appears in your own command line (kills your shell). Use
  `make down`.
- Background tasks here stop after 2 hours: start long runs detached
  (`setsid nohup make <target> > logs/x.out 2>&1 &`). Foreground `sleep` is blocked: wait with
  `until <check>; do sleep 2; done`.
- Global git `core.autocrlf=true` (WSL): rely on `.gitattributes` (LF).
- WSL mirrored networking drops UDP and stalls loopback TCP at a few thousand vehicles; keep
  fixed port bases below the ephemeral range (`sysctl net.ipv4.ip_local_port_range`); a stack
  uses two UDP ranges (vehicle and bridge), pick them clear of other stacks.
- A checkout runs one stack at a time (`logs/up.pid`). Worktrees need their own `.venv` and a
  symlink to `tidewater/data/cache`.
- After changing SITL code or params, rebuild all firmwares in `~/ardupilot` with `waf`.
- Stream-rate params are `MAV1_*`; pass SITL one defaults file, not a list.
- Stop SITL vehicles with forces the IMU feels, never by zeroing velocity or clamping position.
- MapLibre is pinned to v5 (deck.gl 9.4 breaks on v6). Do not upgrade.
- The scenario clock is `FLEETMESH_AT` (RFC 3339 only) plus elapsed x `FLEETMESH_RATE`.
- Decisions are replayed under the rules version logged in each run: gate new behaviour on a
  named `*_SINCE` constant (never a literal version) and add it to replay in the same change.

## Conventions

- bd for all task tracking (`bd ready`, `bd create`, `bd close`); no markdown TODO lists.
- No AI attribution in commits; no em dashes in prose (global CLAUDE.md).
- Commit subjects: imperative, 72 characters at most, no trailing period; a body saying what
  was wrong or missing, what changed, and what it was checked against. One coherent change per
  commit; squash branch work onto a linear main.
