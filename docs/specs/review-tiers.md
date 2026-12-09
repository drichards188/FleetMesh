## High: changes reach main by pull request, checked by severity tier

<!-- Drafted by the AI at the maintainer's request on 2026-12-09, from the design he chose in
     conversation (tiers named by severity, enforcement outside the AI's instructions, the separate
     agent identity deferred). Why and Acceptance are therefore a draft for him to correct, which
     is the one exception to "the maintainer writes them": this is the change that adds the rule. -->

### Why
Every commit so far went straight to a branch and on to `main`; `make check` ran only when someone
remembered, and nothing outside the AI's instructions made it run. A clean checkout of `main` on
2026-12-09 fails `make check` in three places (see Verified), one of them since 12-05. Most of the
code is written by an AI, and an instruction an AI is only told can be skipped without a trace.

### Acceptance
1. Given a pull request, when it touches a path, then `review-gate` places it in the tier of the first matching rule in `.github/review-tiers.toml`, and a path no rule matches is high.
2. Given a pull request whose description names a lower tier than its paths, when `review-gate` runs, then it is refused.
3. Given a medium or high pull request with a missing section, an open `[NEEDS CLARIFICATION` mark, a template placeholder or an unticked box, when `review-gate` runs, then it is refused and the gap is named.
4. Given a high pull request with no added test, no decision entry and no stated reason, or more than 400 changed lines in high paths, when `review-gate` runs, then it is refused.
5. Given a pull request that edits the workflow, the checker or the rules, when `review-gate` runs, then it is judged by `main`'s copies, and the edit itself is a high change.
6. Given a Claude Code session on a branch with no finished spec, when it edits a high path, pushes to `main` or passes `--no-verify`, then the hook refuses and says what to do.

### Out of scope
- A separate GitHub identity for the AI, and with it a required approval (deferred: docs/review-tiers.md).
- Fixing the three checks that fail on `main` today.
- Switching the ruleset on. The maintainer does that by hand after this merges.
- Mutation testing per pull request (weekly only).

### Boundaries for the AI
- Do not touch: anything outside `.github/`, `.claude/settings.json`, `scripts/review/`, `docs/`, and the Makefile, CLAUDE.md and AGENTS.md lines that point at them.
- Ask first: any change to a tier placement.

### Failure modes
- If a rule is too strict, ordinary work is refused. Noticed at once by a red `review-gate`; loosened in `.github/review-tiers.toml`, or the hook set to `warn`.
- If a rule is too loose, a high change passes as medium. Noticed by `scripts/review/tests/test_tier.py`, which pins the decision paths and the checks' own files to high, and by `make review-week`.
- If the workflow itself is wrong, it cannot be seen until it runs on GitHub: neither workflow has run there yet.

### Open questions
<!-- none -->

### Verified
- [x] Each acceptance line has a test: `scripts/review/tests/test_tier.py`, 28 tests (lines 1 to 4 and 6 directly; line 5 by the workflow's design, see the note below)
- [x] The hook run by hand as Claude Code runs it: a push to `main` and a high edit with no spec both exit 2 with a message
- [x] A clean checkout of `main` with a fresh environment runs every part of `make check` with no downloaded data: typecheck, lint, 51 of 52 web checks, clippy, and all Python and Rust suites except the three failures below
- [ ] The two workflows run green on GitHub (not possible before this is pushed; `ci` will be red until `main`'s three failures are fixed)
- [ ] `mutants.yml` fits in the runner's time limit (never run)
- [ ] I read the full diff myself

Failing on `main` today, found by the clean checkout and not caused by this change:
- `web/src/deliveryReasons.check.ts`: four reason codes have no plain words (ORDER_VEHICLE_DOWN, ORDER_HOLD_AT, NAV_DR_MISMATCH, NAV_DEPTH_MISMATCH). Also fails on `officer-hierarchy`.
- `crates/fleetmesh-linkemu` `config::tests::shipped_profiles_carry_lost_link_timers`: the test expects 5 s for `los`, `sim/links.toml` says 30 since b6aaaf3 (12-05).
- `eval/tests/test_launcher.py::test_the_menu_lists_the_delivery_scenarios_in_their_order`: the menu has `harbour-city-drawn`, the test does not. Passes on `officer-hierarchy`.

Note on line 5: `pull_request_target` runs the base branch's workflow file, and the job checks out `github.event.pull_request.base.sha` and reads the pull request only through the API. That is how GitHub documents the event; it is not something a local test can show.

This change is over its own 400-line limit and is not judged by its own gate (`main` has no copy of the workflow yet). It is the bootstrap, to be read by hand.

### Rollback
Delete the ruleset (Settings, Rules), then revert this commit. With the ruleset off, the workflows only report and the hook can be set to `off` in `.github/review-tiers.toml`.
