"""Tests of scripts/review/tier.py: .venv/bin/python -m pytest -q scripts/review/tests

They run against the repository's own .github/review-tiers.toml, so a rule that moves a
decision path out of the high tier fails here."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts" / "review"))

import tier as T  # noqa: E402

RULES = T.load(ROOT)

LOW = "## Low: tidy the menu\n\n**What and why:** group the scenarios.\n**Verified:** CI green; opened the menu.\n"

MEDIUM = """## Medium: gust shown per drop zone

### Why
The console showed one gust for the whole city.

### Acceptance
1. Given two drop zones, when the console opens, then each shows its own gust.

### Out of scope
- The wind arrows.

### Verified
- [x] Acceptance 1: gust.check.ts
- [x] `make check` passes
"""

HIGH = """## High: hold an order when the gust is over the limit

### Why
An order was sent into a gust above the hard limit.

### Acceptance
1. Given a gust over the hard limit, when an order is proposed, then it is held.
2. Given a gust reading older than the limit allows, when an order is proposed, then it is refused and logged.

### Out of scope
- Sustained wind.

### Boundaries for the AI
- Do not touch: crates/fleetmesh-auth

### Failure modes
- If this is wrong, an order is sent into a gust. Noticed by: replay mismatch.

### Verified
- [x] Each acceptance line has a test: gust_over_limit_holds, stale_gust_refused
- [x] I read the full diff myself

### Rollback
Revert the commit.
"""


def change(path, add=10, rm=0, patch="", previous=""):
    return T.Changed(path, add, rm, patch, previous)


def test_decision_paths_are_high():
    for path in ("crates/fleetmesh-decide/src/delivery_rules.rs", "crates/fleetmesh-auth/src/keys.rs",
                 "crates/fleetmesh-bridge/src/decision/queue.rs", "crates/fleetmesh-bridge/src/auth.rs",
                 "sim/policy.toml", "sim/policy-strict.toml"):
        assert RULES.tier(path) == "high", path


def test_the_checks_themselves_are_high():
    for path in (".github/workflows/ci.yml", ".github/review-tiers.toml", ".claude/settings.json",
                 "scripts/review/tier.py", "Makefile", "Cargo.toml"):
        assert RULES.tier(path) == "high", path


def test_a_crate_the_decision_engine_depends_on_is_high():
    assert "fleetmesh-space" in RULES.high_crates
    assert RULES.tier("crates/fleetmesh-space/src/lib.rs") == "high"


def test_a_path_nobody_placed_is_high():
    assert RULES.tier("newthing/main.py") == "high"
    assert RULES.tier("setup.cfg") == "high"


def test_medium_and_low():
    assert RULES.tier("crates/fleetmesh-bridge/src/api.rs") == "medium"
    assert RULES.tier("eval/measure/compare.py") == "medium"
    assert RULES.tier("docs/results-2026-12-07.md") == "medium"   # published numbers, not prose
    assert RULES.tier("Cargo.lock") == "medium"
    assert RULES.tier("docs/PLAN.md") == "low"
    assert RULES.tier("web/src/console/menu.css") == "low"
    assert RULES.tier("crates/fleetmesh-bridge/README.md") == "low"


def test_a_path_that_begins_with_a_dot_keeps_it():
    # the tracker's file travels with nearly every change: read as `beads/...` it matched no
    # rule and made each of them high
    assert RULES.tier(".beads/issues.jsonl") == "low"
    assert RULES.tier("./.beads/issues.jsonl") == "low"
    assert RULES.tier(".gitignore") == "medium" and RULES.tier(".gitattributes") == "medium"
    assert RULES.tier(".github/workflows/ci.yml") == "high" and RULES.tier(".claude/settings.json") == "high"
    assert RULES.tier("./web/src/App.tsx") == "medium"


def test_glob_star_stays_in_one_directory():
    assert T._glob("docs/*.md").match("docs/PLAN.md")
    assert not T._glob("docs/*.md").match("docs/design/modes.md")
    assert T._glob("**/README.md").match("README.md")
    assert T._glob("web/src/**/*.css").match("web/src/app.css")


def test_a_change_takes_its_highest_tier():
    v = T.judge(RULES, [change("docs/PLAN.md"), change("web/src/App.tsx")], None)
    assert v.tier == "medium"
    v = T.judge(RULES, [change("docs/PLAN.md"), change("sim/policy.toml")], None)
    assert v.tier == "high"


def test_low_passes_with_one_line():
    assert T.judge(RULES, [change("docs/PLAN.md")], LOW).ok


def test_a_tier_cannot_be_lowered_by_hand():
    v = T.judge(RULES, [change("crates/fleetmesh-decide/src/lib.rs")], LOW)
    assert not v.ok and any("never lowered" in p for p in v.problems)


def test_a_tier_can_be_raised_by_hand():
    v = T.judge(RULES, [change("docs/PLAN.md")], MEDIUM)
    assert v.effective == "medium" and v.ok


def test_no_declared_tier_is_refused():
    v = T.judge(RULES, [change("docs/PLAN.md")], "fixed a typo")
    assert any("open with its tier" in p for p in v.problems)


def test_medium_passes_and_each_gap_is_named():
    files = [change("web/src/App.tsx")]
    assert T.judge(RULES, files, MEDIUM).ok
    assert any("Out of scope" in p for p in T.judge(RULES, files, MEDIUM.replace("### Out of scope\n- The wind arrows.\n", "")).problems)
    assert any("unticked" in p for p in T.judge(RULES, files, MEDIUM.replace("- [x] `make", "- [ ] `make")).problems)
    assert any("NEEDS CLARIFICATION" in p for p in T.judge(RULES, files, MEDIUM + "\n[NEEDS CLARIFICATION: which gust?]\n").problems)
    assert any("placeholder" in p for p in T.judge(RULES, files, MEDIUM.replace("The wind arrows.", "<what this change will not do>")).problems)
    assert any("numbered" in p for p in T.judge(RULES, files, MEDIUM.replace("1. Given", "Given")).problems)


def test_a_comment_in_the_template_is_not_content():
    body = MEDIUM.replace("### Why\n", "### Why\n<!-- [NEEDS CLARIFICATION: example] <placeholder here> -->\n")
    assert T.judge(RULES, [change("web/src/App.tsx")], body).ok


def test_a_mark_or_placeholder_quoted_in_backticks_is_not_open():
    body = MEDIUM.replace("The wind arrows.", "The `[NEEDS CLARIFICATION: ...]` mark and `docs/specs/<branch name>.md`.")
    assert T.judge(RULES, [change("web/src/App.tsx")], body).ok
    body = MEDIUM.replace("The wind arrows.", "The wind arrows. [NEEDS CLARIFICATION: all of them?]")
    assert not T.judge(RULES, [change("web/src/App.tsx")], body).ok


RS_TEST = "@@ -1 +1,4 @@\n+#[test]\n+fn gust_over_limit_holds() {}\n"


def high_files(**kw):
    return [change("crates/fleetmesh-decide/src/delivery_rules.rs", 40, 5, kw.get("patch", RS_TEST)),
            change("docs/DECISIONS.md", 6, 0)]


def test_high_passes_with_its_evidence():
    v = T.judge(RULES, high_files(), HIGH)
    assert v.ok, v.problems


def test_high_needs_a_test():
    v = T.judge(RULES, high_files(patch="@@ -1 +1 @@\n+let limit = 12.0;\n"), HIGH)
    assert any("no test" in p for p in v.problems)
    # a test file elsewhere in the change counts
    files = high_files(patch="") + [change("crates/fleetmesh-decide/tests/gust.rs")]
    assert T.judge(RULES, files, HIGH).ok


def test_high_needs_a_decision_entry_or_a_stated_reason():
    files = high_files()[:1]
    assert any("DECISIONS" in p for p in T.judge(RULES, files, HIGH).problems)
    v = T.judge(RULES, files, HIGH + "\nNo decision entry: a bug fix, no option was weighed.\n")
    assert v.ok and v.notes


def test_high_over_the_size_limit_is_refused():
    files = [change("crates/fleetmesh-decide/src/delivery_rules.rs", 380, 40, RS_TEST), change("docs/DECISIONS.md", 6, 0)]
    assert any("split it" in p for p in T.judge(RULES, files, HIGH).problems)
    # a lockfile and a large low file do not count towards it
    files = high_files() + [change("docs/design/modes.md", 900, 0), change("Cargo.lock", 2000, 0)]
    assert T.judge(RULES, files, HIGH).ok


def test_high_missing_sections():
    v = T.judge(RULES, high_files(), MEDIUM.replace("## Medium", "## High"))
    for want in ("Boundaries", "Failure modes", "Rollback"):
        assert any(want in p for p in v.problems), want


def test_a_file_moved_out_of_a_high_path_is_still_high():
    v = T.judge(RULES, [change("crates/fleetmesh-bridge/src/rules.rs", previous="crates/fleetmesh-decide/src/rules.rs")], None)
    assert v.tier == "high"


def test_changing_the_checker_is_high_and_needs_a_test():
    v = T.judge(RULES, [change("scripts/review/tier.py"), change("docs/DECISIONS.md", 4, 0)], HIGH)
    assert any("no test" in p for p in v.problems)
    v = T.judge(RULES, [change("scripts/review/tier.py"), change("scripts/review/tests/test_tier.py"), change("docs/DECISIONS.md", 4, 0)], HIGH)
    assert v.ok, v.problems


def test_from_api_reads_githubs_file_list():
    files = [{"filename": "a/b.rs", "additions": 3, "deletions": 1, "patch": "+x", "status": "renamed", "previous_filename": "c/b.rs"},
             {"filename": "big.bin", "additions": 0, "deletions": 0}]
    got = T.from_api(files)
    assert (got[0].path, got[0].additions, got[0].previous, got[1].patch) == ("a/b.rs", 3, "c/b.rs", "")


# ---- the hook, in a scratch repository

def repo(tmp_path, branch="work"):
    subprocess.run(["git", "init", "-q", "-b", "main", str(tmp_path)], check=True)
    (tmp_path / ".github").mkdir()
    (tmp_path / ".github" / "review-tiers.toml").write_text((ROOT / ".github" / "review-tiers.toml").read_text())
    (tmp_path / "crates" / "fleetmesh-decide" / "src").mkdir(parents=True)
    (tmp_path / "docs" / "specs").mkdir(parents=True)
    subprocess.run(["git", "-C", str(tmp_path), "add", "."], check=True)
    subprocess.run(["git", "-C", str(tmp_path), "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "start"], check=True)
    if branch != "main":
        subprocess.run(["git", "-C", str(tmp_path), "checkout", "-qb", branch], check=True)
    return tmp_path


def call(tmp_path, tool, **args):
    return T.hook(json.dumps({"tool_name": tool, "tool_input": args, "cwd": str(tmp_path)}))


def test_hook_refuses_a_high_edit_without_a_spec(tmp_path):
    r = repo(tmp_path)
    code, why = call(r, "Edit", file_path=str(r / "crates/fleetmesh-decide/src/lib.rs"))
    assert code == 2 and "no spec" in why
    assert call(r, "Edit", file_path=str(r / "docs/PLAN.md"))[0] == 0
    assert call(r, "Write", file_path=str(r / "web/src/App.tsx"))[0] == 0


def test_hook_lets_a_high_edit_through_once_the_spec_is_finished(tmp_path):
    r = repo(tmp_path, "feat/gust")
    spec = r / "docs/specs/feat-gust.md"
    spec.write_text(HIGH + "\n[NEEDS CLARIFICATION: which limit?]\n")
    assert call(r, "Edit", file_path=str(r / "crates/fleetmesh-decide/src/lib.rs"))[0] == 2
    spec.write_text(HIGH)
    assert call(r, "Edit", file_path=str(r / "crates/fleetmesh-decide/src/lib.rs")) == (0, "")
    assert call(r, "Write", file_path=str(spec)) == (0, "")   # writing the spec itself is never held


def test_hook_refuses_high_edits_on_main(tmp_path):
    r = repo(tmp_path, "main")
    code, why = call(r, "Edit", file_path=str(r / ".github/review-tiers.toml"))
    assert code == 2 and "main" in why


def test_hook_refuses_pushes_to_main_and_skipped_checks(tmp_path):
    r = repo(tmp_path)
    for command in ("git push origin main", "git push origin HEAD:main", "git push -u origin work:main",
                    "git commit --no-verify -m x", "git push --no-verify", "gh pr merge 12 --squash --admin",
                    "gh api repos/o/r/rulesets/5 -X DELETE"):
        assert call(r, "Bash", command=command)[0] == 2, command
    for command in ("git push", "git push -u origin work", "git push origin feat/maintenance", "git status",
                    "gh pr create --body-file docs/specs/work.md", "gh pr merge 12 --auto --squash",
                    "gh api repos/o/r/rulesets", "echo main"):
        assert call(r, "Bash", command=command)[0] == 0, command


def test_hook_refuses_a_bare_push_on_main(tmp_path):
    r = repo(tmp_path, "main")
    assert call(r, "Bash", command="git push")[0] == 2


def test_hook_modes(tmp_path):
    r = repo(tmp_path)
    cfg = r / ".github/review-tiers.toml"
    cfg.write_text(cfg.read_text().replace('mode = "enforce"', 'mode = "warn"'))
    code, why = call(r, "Edit", file_path=str(r / "crates/fleetmesh-decide/src/lib.rs"))
    assert code == 0 and "warn" in why
    cfg.write_text(cfg.read_text().replace('mode = "warn"', 'mode = "off"'))
    assert call(r, "Edit", file_path=str(r / "crates/fleetmesh-decide/src/lib.rs")) == (0, "")


def test_hook_ignores_files_outside_the_repository_and_other_tools(tmp_path):
    r = repo(tmp_path)
    assert call(r, "Edit", file_path="/tmp/notes.md")[0] == 0
    assert call(r, "Read", file_path=str(r / "crates/fleetmesh-decide/src/lib.rs"))[0] == 0
    assert T.hook("not json") == (0, "")
