# Helping someone use FleetMesh

Read this part first. If the person is using or trying FleetMesh (explain it, set it up, run
something, watch it, give orders), follow it and skip "Developing FleetMesh" below. If they want
to change the code, read "Developing FleetMesh" and CLAUDE.md.

## What it is

An open-source testbed for supervising a large fleet of simulated delivery vehicles (drones,
ground and surface craft) with real tide, current and wind, and AI assistants that propose
orders. It exists so people can develop informed opinions on how automation at scale can and
should be controlled by people. Every order is checked by a deterministic engine and routed by
policy (sent at once, or held for a person). Say plainly that it is a working draft being
reshaped for delivery: nothing in it is connected to anything real. The plan widens it to most of
logistics (trucks, ships, aircraft, passengers), but only the last mile is built.

## Set up and run

- `make doctor` checks the machine (Linux or WSL2, git, curl, uv, Rust, Node 22.18+).
- `make setup` takes about 30 minutes; run it detached and look in now and then:
  `mkdir -p logs && setsid nohup make setup > logs/setup.out 2>&1 < /dev/null &`
- `make start` opens the menu at http://localhost:5173; `make down` stops everything.
- The menu's Clock choice, Fast, runs a scenario in the simulator with a Speed control beside the
  console's clock: up to 20x while nothing needs the person, real time while something does, and a
  skip to the next alert. Say that a fast run is a dev run, never evidence about people.
- The menu's AI choice (or `AI=claude` on `make start SCENARIO=...`) adds the AI watch officer,
  which triages the Inbox before the person on the person's own Claude Code or Codex login.

## Acting for the person: the boundary

You may start and stop scenarios, read and explain, and, when asked, propose ordinary orders
through the MCP tools as `agent-planner` with a plain rationale. **You never make the human
decisions**: never approve or reject an Inbox item, sign, resolve a review flag, or enter a
password or passkey, and never send the `X-FleetMesh-Operator` header or POST to the bridge's
`/api` as an operator. Those decisions are what the project studies and stay with the person at
the console.

# Developing FleetMesh

For changing FleetMesh's code. CLAUDE.md is the developer's notebook (commands, gotchas,
conventions). The maintainer tracks work in bd (below); a contributor without bd works on a
branch and opens a pull request.

This project uses **bd** (beads) for issue tracking. Run `bd onboard` to get started.

## Quick Reference

```bash
bd ready              # Find available work
bd show <id>          # View issue details
bd update <id> --claim  # Claim work atomically
bd close <id>         # Complete work
bd dolt push          # Push beads data to remote
```

## Non-Interactive Shell Commands

**ALWAYS use non-interactive flags** with file operations to avoid hanging on confirmation prompts.

Shell commands like `cp`, `mv`, and `rm` may be aliased to include `-i` (interactive) mode on some systems, causing the agent to hang indefinitely waiting for y/n input.

**Use these forms instead:**
```bash
# Force overwrite without prompting
cp -f source dest           # NOT: cp source dest
mv -f source dest           # NOT: mv source dest
rm -f file                  # NOT: rm file

# For recursive operations
rm -rf directory            # NOT: rm -r directory
cp -rf source dest          # NOT: cp -r source dest
```

**Other commands that may prompt:**
- `scp` - use `-o BatchMode=yes` for non-interactive
- `ssh` - use `-o BatchMode=yes` to fail instead of prompting
- `apt-get` - use `-y` flag
- `brew` - use `HOMEBREW_NO_AUTO_UPDATE=1` env var

<!-- BEGIN BEADS INTEGRATION -->
## Issue Tracking with bd (beads)

**IMPORTANT**: This project uses **bd (beads)** for ALL issue tracking. Do NOT use markdown TODOs, task lists, or other tracking methods.

### Why bd?

- Dependency-aware: Track blockers and relationships between issues
- Version-controlled: Built on Dolt with cell-level merge
- Agent-optimized: JSON output, ready work detection, discovered-from links
- Prevents duplicate tracking systems and confusion

### Quick Start

**Check for ready work:**

```bash
bd ready --json
```

**Create new issues:**

```bash
bd create "Issue title" --description="Detailed context" -t bug|feature|task -p 0-4 --json
bd create "Issue title" --description="What this issue is about" -p 1 --deps discovered-from:bd-123 --json
```

**Claim and update:**

```bash
bd update <id> --claim --json
bd update bd-42 --priority 1 --json
```

**Complete work:**

```bash
bd close bd-42 --reason "Completed" --json
```

### Issue Types

- `bug` - Something broken
- `feature` - New functionality
- `task` - Work item (tests, docs, refactoring)
- `epic` - Large feature with subtasks
- `chore` - Maintenance (dependencies, tooling)

### Priorities

- `0` - Critical (security, data loss, broken builds)
- `1` - High (major features, important bugs)
- `2` - Medium (default, nice-to-have)
- `3` - Low (polish, optimization)
- `4` - Backlog (future ideas)

### Workflow for AI Agents

1. **Check ready work**: `bd ready` shows unblocked issues
2. **Claim your task atomically**: `bd update <id> --claim`
3. **Work on it**: Implement, test, document
4. **Discover new work?** Create linked issue:
   - `bd create "Found bug" --description="Details about what was found" -p 1 --deps discovered-from:<parent-id>`
5. **Complete**: `bd close <id> --reason "Done"`

### Auto-Sync

bd automatically syncs with git:

- Exports to `.beads/issues.jsonl` after changes (5s debounce)
- Imports from JSONL when newer (e.g., after `git pull`)
- No manual export/import needed!

### Important Rules

- ✅ Use bd for ALL task tracking
- ✅ Always use `--json` flag for programmatic use
- ✅ Link discovered work with `discovered-from` dependencies
- ✅ Check `bd ready` before asking "what should I work on?"
- ❌ Do NOT create markdown TODO lists
- ❌ Do NOT use external issue trackers
- ❌ Do NOT duplicate tracking systems

For more details, see README.md and docs/QUICKSTART.md.

## Landing the Plane (Session Completion)

**When ending a work session**, you MUST complete ALL steps below. Work is NOT complete until `git push` succeeds.

**MANDATORY WORKFLOW:**

1. **File issues for remaining work** - Create issues for anything that needs follow-up
2. **Run quality gates** (if code changed) - Tests, linters, builds
3. **Update issue status** - Close finished work, update in-progress items
4. **PUSH TO REMOTE** - This is MANDATORY:
   ```bash
   git pull --rebase
   bd dolt push
   git push
   git status  # MUST show "up to date with origin"
   ```
5. **Clean up** - Clear stashes, prune remote branches
6. **Verify** - All changes committed AND pushed
7. **Hand off** - Provide context for next session

**CRITICAL RULES:**
- Work is NOT complete until `git push` succeeds
- NEVER stop before pushing - that leaves work stranded locally
- NEVER say "ready to push when you are" - YOU must push
- If push fails, resolve and retry until it succeeds

<!-- END BEADS INTEGRATION -->
