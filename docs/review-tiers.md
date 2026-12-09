# Review tiers

> **Status: work in progress, parked 2026-12-09. Not merged, not switched on.**
> This branch is set aside until the current run of large feature work is done. Before merging:
> 1. Rebase on `main` and re-check the tier rules against whatever paths the feature work added.
> 2. Fix the three `make check` failures on `main` listed in `docs/specs/review-tiers.md`, or CI is red from day one.
> 3. Read the whole diff by hand. Neither workflow has run on GitHub, the mutation job has never run,
>    and the Claude Code hook has not been exercised in a live session.
> 4. Merge by hand, confirm both checks report on a small pull request, then create the ruleset.
>
> Remove this note in the merge.

Most of FleetMesh's code is written by an AI under one person's direction. This is how a change
is explained before it is written and verified before it reaches `main`, and which parts of
that a machine enforces. The rule of thumb: a rule the AI is only told about is a rule it can
quietly skip, so every rule that can be checked by code is checked by code.

## The tiers

A change is placed by what breaks if it is wrong, not by how fast it should go.

| Tier | What breaks if it is wrong | Paths (the rules are in `.github/review-tiers.toml`) | What it needs |
|---|---|---|---|
| Low | Nothing a user or a result depends on | `docs/`, READMEs, CSS, `web/public/` | One line: what and why, and what was looked at |
| Medium | A feature misbehaves, or a published number is off | the bridge and the other crates, `eval/`, `sim/`, `web/`, `agents/`, `tidewater/`, `docs/results-*.md` | A short spec: why, acceptance lines, out of scope, and a ticked check per acceptance line |
| High | A wrong order is sent, access is granted wrongly, the audit record cannot be trusted, or the checks are weakened | `crates/fleetmesh-decide`, `crates/fleetmesh-auth` and every crate they depend on, the bridge's `decision/` and `auth.rs`, `sim/policy*.toml`, and the checks themselves (`.github/`, `.claude/`, `scripts/review/`, `Makefile`, the root `Cargo.toml`) | A full spec written before the work, a test, an entry in `docs/DECISIONS.md`, at most 400 changed lines, and the maintainer's own read of the diff |

- A path takes the tier of the first rule that matches it. **A path no rule matches is high**, so
  a new directory is treated as dangerous until someone places it.
- A change takes the highest tier of any path it touches. A file moved out of a high path still
  counts as high.
- The description can raise the tier by hand. It can never lower it.

`make tier` says which tier the current branch is and which template to fill.
`make tier BODY=docs/specs/<branch>.md` gives the verdict the gate will give that description.

## The flow

1. **Branch.** Nothing is written on `main`.
2. **Explain.** Medium and high start from a template in `.github/PULL_REQUEST_TEMPLATE/`. For a
   high change the template is saved as `docs/specs/<branch>.md` (a `/` in the branch name is
   written `-`). The maintainer writes Why and the acceptance lines. An unknown is marked
   `[NEEDS CLARIFICATION: question]` and answered before the work starts, not guessed.
3. **Build.** In small changes.
4. **Verify.** `make check`, and for each acceptance line a test or a named manual check.
5. **Open the pull request** with the spec as its description
   (`gh pr create --body-file docs/specs/<branch>.md`). Two checks run: `check` (`make check`) and
   `review-gate`.
6. **Merge** when both are green. A low change can be set to merge by itself
   (`gh pr merge --auto --squash`).

## What enforces what

| Rule | Enforced by | Can the AI skip it |
|---|---|---|
| Nothing reaches `main` except through a pull request with green checks | The ruleset on `main` (`.github/rulesets/main.json`), once the maintainer switches it on | No, while the ruleset is on |
| `make check` passes | The `check` job in `.github/workflows/ci.yml` | No |
| The tier, the description's sections, no open questions, no unticked box | The `review-gate` job, running `scripts/review/tier.py` from `main` | No. It can only fill the sections with words that are not true |
| A high change adds a test, adds a decision entry (or states why not), and stays under the size limit | `review-gate`, from the change's own file list | No |
| A change cannot weaken the check that judges it | `review-gate` runs on `pull_request_target`: the workflow, the checker and the rules come from `main`, and the pull request's code is never checked out or run. The checks' own files are high | No |
| No edit to a high path before its spec exists and its questions are answered; no push to `main`; no `--no-verify` | The Claude Code hook in `.claude/settings.json` (`tier.py hook`) | Partly. It sees the Edit and Write tools and the shell commands it recognises. It is a seat belt; the gate is the wall |
| The tests assert something | `.github/workflows/mutants.yml`, weekly: mutation testing of the decision engine | It reports; it does not block |
| Many small changes do not add up unseen | `make review-week`: the week's changes to high paths, to read as one diff | A habit, not a check |

## What it cannot do

Said plainly, so nobody reads more into a green check than is there.

- **It checks form, not truth.** The gate sees that Acceptance has numbered lines and Verified
  has ticked boxes. It cannot see that the lines are the right ones or that the boxes are honest.
  Wherever a box can become something CI runs itself, make it that and delete the box.
- **"I read the full diff myself" is a person's word.** No tool can check it. It is the one
  promise left in the high template on purpose.
- **The test check is a heuristic.** It looks for a changed test file or an added `#[test]`. A
  test that asserts nothing passes it. Mutation testing is the answer to that, and it runs weekly,
  not per change.
- **Path is a stand-in for severity.** The default-high rule and the dependency rule close the
  obvious holes. A medium file can still change what a high one does.
- **The first pull request, the one that adds this, is not judged by it.** `pull_request_target`
  runs `main`'s copy of the workflow and `main` has none yet.
- **The AI works with the maintainer's own login** (see the next section). The ruleset has no
  bypass list, so the login cannot push past it, but it can edit the ruleset itself. The hook
  refuses the commands that do that; a determined workaround exists.

## Deferred: a separate identity for the AI

Recorded 2026-12-09 so it can be picked up later. Not done, by the maintainer's choice: it is
more than the project needs while it has no users.

Today the AI pushes and opens pull requests with the maintainer's own GitHub login, so GitHub
cannot tell the two apart. Three things follow: GitHub will not let anyone approve their own pull
request, so "a high change needs the maintainer's approval" cannot be a rule; the AI has the
maintainer's admin rights and could change the ruleset; and nothing records which of them did what.

The fix, when it is wanted:

1. Create a second GitHub account for the AI (a machine user; check GitHub's terms on one
   machine account per person first) and add it to the repository with write access, not admin.
   A fine-grained token on the maintainer's own account, limited to this repository without the
   Administration permission, is the lighter version: it stops rule changes but still cannot be
   approved by the maintainer.
2. Give the AI's shell that account's token for git and `gh`; keep the maintainer's own login for
   the browser.
3. Raise `required_approving_review_count` to 1 for high changes. A ruleset cannot vary by path,
   so do it in `tier.py`: for a high change, the gate asks the API for an approving review from
   the maintainer and refuses without one.
4. For the separation to hold against more than accident, run the AI where only its own token
   exists (a container or sandbox). On a shared home directory the maintainer's login and keys are
   still on disk.

Take it up when any of these becomes true: someone else uses FleetMesh, a second person
contributes, or a change gets through that the maintainer did not mean to merge.

## Switching it on

The files do nothing to `main` until the ruleset is on. In order:

1. Make `main` green: `make check` must pass there, because `check` becomes required.
2. Merge the pull request that adds these files, by hand, after reading it.
3. Open any small pull request and confirm both `check` and `review-gate` run and report.
4. Create the ruleset (the maintainer does this, not the AI):
   `gh api repos/{owner}/{repo}/rulesets --method POST --input .github/rulesets/main.json`
   or import the file under Settings, Rules, Rulesets. It has no bypass list on purpose.

To loosen it for a while, change `[hook] mode` to `warn` in `.github/review-tiers.toml`, or move a
path to a lower tier there. Both are themselves high changes, so they are visible.

## Changing the rules

`.github/review-tiers.toml` is the only place a tier is decided. When real users arrive, move a
directory up a tier there. `scripts/review/tests/test_tier.py` holds the placements that must not
move by accident (the decision paths and the checks' own files are high); `make check` runs it.
