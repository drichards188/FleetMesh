"""Review tiers: how much process a change needs, by what breaks if it is wrong.

One file, standard library only, so the review-gate workflow can run main's copy of it without
installing anything and without running a line of the pull request's code.

    python scripts/review/tier.py path <path>...          the tier of each path
    python scripts/review/tier.py local [--base main] [--body FILE]
                                                          this branch against main: the tier, the
                                                          template to fill, and with --body the
                                                          same verdict the gate will give
    python scripts/review/tier.py gate --files F --body B what the review-gate check runs: F is
                                                          the pull request's file list as the
                                                          GitHub API gives it, B its description
    python scripts/review/tier.py week [--days 7]         what reached main in high paths lately,
                                                          to read as one diff (many small changes
                                                          can add up to a large one)
    python scripts/review/tier.py hook                    a Claude Code PreToolUse hook: reads the
                                                          tool call on stdin, exits 2 to refuse

The rules are in .github/review-tiers.toml. What this can and cannot enforce: docs/review-tiers.md.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

TIERS = ("low", "medium", "high")
RANK = {t: i for i, t in enumerate(TIERS)}
CONFIG = ".github/review-tiers.toml"

# the sections a description must have, by tier (a heading that starts with these words)
SECTIONS = {
    "low": [],
    "medium": ["Why", "Acceptance", "Out of scope", "Verified"],
    "high": ["Why", "Acceptance", "Out of scope", "Boundaries", "Failure modes", "Verified", "Rollback"],
}
ACCEPTANCE_MIN = {"low": 0, "medium": 1, "high": 2}
SOURCE_EXT = (".rs", ".py", ".ts", ".tsx")
LOCKFILES = ("Cargo.lock", "package-lock.json")
OPEN_QUESTION = "[NEEDS CLARIFICATION"
OPEN_QUESTION_RE = re.compile(r"\[NEEDS CLARIFICATION\b")
NO_DECISION = re.compile(r"^\s*no decision entry\s*:\s*\S", re.I | re.M)


# ---------------------------------------------------------------- the rules

def _glob(pattern: str) -> re.Pattern[str]:
    """`*` stays inside one directory, `**` crosses directories, `**/` also matches nothing."""
    out, i = "", 0
    while i < len(pattern):
        if pattern.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif pattern.startswith("**", i):
            out, i = out + ".*", i + 2
        elif pattern[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif pattern[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(pattern[i]), i + 1
    return re.compile(out + r"\Z")


@dataclass
class Rules:
    rules: list[tuple[str, list[re.Pattern[str]]]]
    high_crates: set[str]
    gate: dict[str, Any]
    hook: dict[str, Any]

    def tier(self, path: str) -> str:
        path = path.strip()
        while path.startswith("./"):  # not lstrip("./"): that would also take the dot off `.beads`
            path = path[2:]
        m = re.match(r"crates/([^/]+)/", path)
        if m and m.group(1) in self.high_crates:
            return "high"
        for tier, patterns in self.rules:
            if any(p.match(path) for p in patterns):
                return tier
        return "high"  # nobody has placed it yet


def _crate_closure(root: Path, start: list[str]) -> set[str]:
    """The named crates and every workspace crate they depend on, from crates/*/Cargo.toml."""
    deps: dict[str, set[str]] = {}
    for manifest in sorted(root.glob("crates/*/Cargo.toml")):
        try:
            doc = tomllib.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError):
            continue
        found: set[str] = set()
        for table in ("dependencies", "build-dependencies"):  # not dev-dependencies: tests only
            for name, spec in (doc.get(table) or {}).items():
                if isinstance(spec, dict) and "path" in spec:
                    found.add(Path(spec["path"]).name or name)
        deps[manifest.parent.name] = found
    seen: set[str] = set()
    todo = list(start)
    while todo:
        crate = todo.pop()
        if crate not in seen:
            seen.add(crate)
            todo.extend(deps.get(crate, ()))
    return seen


def load(root: Path) -> Rules:
    doc = tomllib.loads((root / CONFIG).read_text(encoding="utf-8"))
    rules = []
    for rule in doc.get("rule", []):
        if rule["tier"] not in RANK:
            raise ValueError(f"{CONFIG}: unknown tier {rule['tier']!r}")
        rules.append((rule["tier"], [_glob(p) for p in rule["paths"]]))
    start = list((doc.get("derive") or {}).get("high_crates", []))
    return Rules(rules, _crate_closure(root, start), doc.get("gate") or {}, doc.get("hook") or {})


# ---------------------------------------------------------------- the description

def _strip_comments(body: str) -> str:
    return re.sub(r"<!--.*?-->", "", body, flags=re.S)


def _prose(text: str) -> str:
    """The text with code taken out: a mark or a placeholder that is quoted in backticks is being
    talked about, not left open."""
    text = re.sub(r"```.*?```", "", text, flags=re.S)
    return re.sub(r"`[^`\n]*`", "", text)


def declared_tier(body: str) -> str | None:
    """The tier the description names in its first heading: `## High: ...`."""
    m = re.search(r"^#{1,3}\s*(low|medium|high)\b", _strip_comments(body), re.I | re.M)
    return m.group(1).lower() if m else None


def sections(body: str) -> dict[str, str]:
    """Heading text (lower case) to the text under it, for `###` headings and deeper ones."""
    out: dict[str, str] = {}
    name: str | None = None
    for line in _strip_comments(body).splitlines():
        m = re.match(r"^#{2,6}\s+(.*\S)\s*$", line)
        if m:
            name = m.group(1).lower()
            out[name] = ""
        elif name is not None:
            out[name] += line + "\n"
    return out


def _find(secs: dict[str, str], want: str) -> str | None:
    for name, text in secs.items():
        if name.startswith(want.lower()):
            return text
    return None


# a template placeholder left in: <state>, <one sentence>, <test name or manual check>
PLACEHOLDER = re.compile(r"<(?!https?://)[a-z][^<>/\n]*>")


def check_description(body: str, tier: str) -> list[str]:
    """What is wrong with a description for a change of this tier. Form only: this can see that
    a section is filled, never that what it says is true."""
    problems: list[str] = []
    text = _strip_comments(body)
    if tier == "low":
        m = re.search(r"verified\W*(.*)", text, re.I)
        if not m or not m.group(1).strip() or PLACEHOLDER.search(_prose(m.group(1))):
            problems.append("say how it was verified: a `**Verified:**` line with what you looked at")
        return problems
    if OPEN_QUESTION_RE.search(_prose(text)):
        problems.append(f"an open question is still marked `{OPEN_QUESTION}: ...]`; answer it before the work merges")
    secs = sections(body)
    for want in SECTIONS[tier]:
        got = _find(secs, want)
        if got is None:
            problems.append(f"section missing: `### {want}`")
        elif not got.strip():
            problems.append(f"section empty: `### {want}`")
        elif PLACEHOLDER.search(_prose(got)):
            problems.append(f"template placeholder left in `### {want}`: {PLACEHOLDER.search(_prose(got)).group(0)}")
    acceptance = _find(secs, "Acceptance") or ""
    lines = [ln for ln in acceptance.splitlines() if re.match(r"^\s*\d+[.)]\s+\S", ln)]
    if len(lines) < ACCEPTANCE_MIN[tier]:
        problems.append(f"`### Acceptance` needs at least {ACCEPTANCE_MIN[tier]} numbered line(s), each one testable")
    verified = _find(secs, "Verified") or ""
    boxes = re.findall(r"^\s*[-*]\s+\[([ xX])\]", verified, re.M)
    if verified.strip() and not boxes:
        problems.append("`### Verified` needs a checkbox line for each thing that was checked")
    if any(b == " " for b in boxes):
        problems.append("`### Verified` has an unticked box: do the check, or remove the line and say why")
    return problems


# ---------------------------------------------------------------- the change

@dataclass
class Changed:
    path: str
    additions: int = 0
    deletions: int = 0
    patch: str = ""
    previous: str = ""
    tier: str = "high"


def _is_test_path(path: str) -> bool:
    name = path.rsplit("/", 1)[-1]
    return ("/tests/" in f"/{path}" or name.startswith("test_") or name.endswith("_test.rs")
            or name.endswith(".check.ts") or name.endswith(".test.ts") or name.endswith(".test.tsx"))


def _adds_test(change: Changed) -> bool:
    """A Rust file keeps its tests beside the code, so look at the added lines."""
    return any(ln.startswith("+") and re.search(r"#\[(tokio::)?test\b", ln)
               for ln in change.patch.splitlines())


@dataclass
class Verdict:
    tier: str                      # what the paths say
    declared: str | None           # what the description says
    changes: list[Changed] = field(default_factory=list)
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    @property
    def effective(self) -> str:
        if self.declared and RANK[self.declared] > RANK[self.tier]:
            return self.declared
        return self.tier

    @property
    def ok(self) -> bool:
        return not self.problems


def judge(rules: Rules, changes: list[Changed], body: str | None) -> Verdict:
    """The tier of a change and, when its description is given, everything the gate refuses."""
    for c in changes:
        c.tier = rules.tier(c.path)
        if c.previous:  # a file moved out of a high path is still a high change
            c.tier = max(c.tier, rules.tier(c.previous), key=RANK.__getitem__)
    tier = max((c.tier for c in changes), key=RANK.__getitem__, default="low")
    v = Verdict(tier, declared_tier(body) if body is not None else None, changes)
    if body is None:
        return v

    if v.declared is None:
        v.problems.append("the description must open with its tier: `## Low: ...`, `## Medium: ...` or `## High: ...`")
    elif RANK[v.declared] < RANK[tier]:
        which = ", ".join(c.path for c in changes if c.tier == tier)[:300]
        v.problems.append(f"the description says {v.declared}, the paths say {tier} ({which}); a tier can be raised by hand, never lowered")
    eff = v.effective
    v.problems += check_description(body, eff)
    if eff != "high":
        return v

    # evidence a high change must carry, read from the change itself rather than from a ticked box
    high = [c for c in changes if c.tier == "high"]
    size = sum(c.additions + c.deletions for c in high if c.path.rsplit("/", 1)[-1] not in LOCKFILES)
    cap = int(rules.gate.get("high_max_changed_lines", 400))
    if size > cap:
        v.problems.append(f"{size} lines changed in high paths, over the limit of {cap}: split it into changes one person can read with care")
    if any(c.path.endswith(SOURCE_EXT) and not _is_test_path(c.path) for c in high):
        if not any(_is_test_path(c.path) or _adds_test(c) for c in changes):
            v.problems.append("high source changed and no test was added or changed: each acceptance line needs a test that would fail without the change")
    decisions = rules.gate.get("decisions_file", "docs/DECISIONS.md")
    if not any(c.path == decisions and c.additions > 0 for c in changes):
        if NO_DECISION.search(_strip_comments(body)):
            v.notes.append(f"no entry in {decisions}; the description says why (`No decision entry: ...`). Read that reason.")
        else:
            v.problems.append(f"add an entry to {decisions} (the option chosen, the one rejected, why), or write `No decision entry: <reason>` in the description")
    return v


def report(v: Verdict) -> str:
    out = [f"Tier by path: {v.tier.upper()}"
           + (f" (description says {v.declared})" if v.declared and v.declared != v.tier else "")]
    for tier in reversed(TIERS):
        paths = [c.path for c in v.changes if c.tier == tier]
        if paths:
            shown = paths[:12] + ([f"... and {len(paths) - 12} more"] if len(paths) > 12 else [])
            out.append(f"  {tier}: " + ", ".join(shown))
    for p in v.problems:
        out.append(f"REFUSED: {p}")
    for n in v.notes:
        out.append(f"NOTE: {n}")
    if v.declared is not None or v.problems:
        out.append("Result: " + ("passes" if v.ok else f"{len(v.problems)} thing(s) to fix") + f" for a {v.effective} change")
    return "\n".join(out)


# ---------------------------------------------------------------- where changes come from

def from_api(files: list[dict[str, Any]]) -> list[Changed]:
    return [Changed(f["filename"], int(f.get("additions", 0)), int(f.get("deletions", 0)),
                    f.get("patch") or "", f.get("previous_filename") or "") for f in files]


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True, text=True).stdout


def from_git(root: Path, base: str) -> list[Changed]:
    """This branch against where it left `base`, uncommitted work included."""
    fork = _git(root, "merge-base", base, "HEAD").strip()
    changes: dict[str, Changed] = {}
    for line in _git(root, "diff", "--numstat", "-M", fork).splitlines():
        added, removed, path = line.split("\t", 2)
        previous = ""
        m = re.match(r"^(.*)\{(.*) => (.*)\}(.*)$", path)
        if m:
            previous = (m.group(1) + m.group(2) + m.group(4)).replace("//", "/")
            path = (m.group(1) + m.group(3) + m.group(4)).replace("//", "/")
        elif " => " in path:
            previous, path = path.split(" => ", 1)
        changes[path] = Changed(path, int(added) if added.isdigit() else 0,
                                int(removed) if removed.isdigit() else 0, previous=previous)
    for path in _git(root, "ls-files", "--others", "--exclude-standard").splitlines():
        if path not in changes:  # a new file not yet added: every line of it is an addition
            try:
                lines = (root / path).read_text(encoding="utf-8", errors="replace").count("\n")
            except OSError:
                lines = 0
            changes[path] = Changed(path, lines)
    for c in changes.values():
        if c.path.endswith(".rs"):
            c.patch = _git(root, "diff", "-U0", fork, "--", c.path)
    return list(changes.values())


def repo_root(start: Path | None = None) -> Path:
    start = start or Path.cwd()
    try:
        return Path(_git(start, "rev-parse", "--show-toplevel").strip())
    except (subprocess.CalledProcessError, FileNotFoundError):
        return Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------- the Claude Code hook

PUSH_MAIN = re.compile(r"\bgit\s+(?:-\S+\s+\S+\s+)*push\b[^;&|\n]*\b(?:HEAD:)?(?:refs/heads/)?main\b")
BARE_PUSH = re.compile(r"\bgit\s+(?:-\S+\s+\S+\s+)*push\b(?![^;&|\n]*\s[\w./-]+\s+[\w./:+-]+)")
SKIPS = [
    (re.compile(r"\bgit\b[^;&|\n]*\s--no-verify\b"), "`--no-verify` skips the checks"),
    (re.compile(r"\bgh\s+pr\s+merge\b[^;&|\n]*--admin\b"), "`gh pr merge --admin` merges past the required checks"),
    (re.compile(r"\bgh\s+api\b[^;&|\n]*\b(rulesets|branches/[^/\s]+/protection)\b[^;&|\n]*(-X|--method)\s*(DELETE|PUT|PATCH|POST)", re.I),
     "changing the branch rules is the maintainer's to do, by hand"),
]


def _spec_problem(root: Path, rules: Rules, branch: str) -> str | None:
    rel = str(rules.hook.get("spec_path", "docs/specs/{branch}.md")).format(branch=branch.replace("/", "-"))
    spec = root / rel
    if not spec.exists():
        return (f"there is no spec for this branch yet. Start one from the high template: "
                f"`cp .github/PULL_REQUEST_TEMPLATE/high.md {rel}`. The maintainer writes Why and the "
                f"acceptance lines; ask them rather than filling those in yourself.")
    text = spec.read_text(encoding="utf-8", errors="replace")
    if declared_tier(text) != "high":
        return f"{rel} must open with `## High: ...`"
    if OPEN_QUESTION_RE.search(_prose(_strip_comments(text))):
        return f"{rel} still has an open question (`{OPEN_QUESTION}: ...]`). Ask the maintainer, then remove the mark."
    return None


def hook(stdin: str, cwd: Path | None = None) -> tuple[int, str]:
    """PreToolUse. Refuses (exit 2, the reason goes to the model): a push to main, a command
    that skips the checks, and an edit to a high path on a branch that has no finished spec.
    It sees the Edit and Write tools and shell commands it can recognise; a file changed some
    other way is caught later by the review-gate check, which is the real gate."""
    try:
        call = json.loads(stdin)
    except ValueError:
        return 0, ""
    tool, args = call.get("tool_name"), call.get("tool_input") or {}
    here = Path(call.get("cwd") or cwd or Path.cwd())
    problem: str | None = None
    try:
        if tool == "Bash":
            command = str(args.get("command", ""))
            root = repo_root(here)
            for pattern, why in SKIPS:
                if pattern.search(command):
                    problem = why
            if problem is None and PUSH_MAIN.search(command):
                problem = "changes reach main through a pull request, not a push. Push this branch and open one."
            elif problem is None and BARE_PUSH.search(command):
                if _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip() == "main":
                    problem = "this is main: changes reach it through a pull request. Work on a branch."
        elif tool in ("Edit", "Write", "MultiEdit", "NotebookEdit"):
            target = Path(str(args.get("file_path") or args.get("notebook_path") or ""))
            if not target.is_absolute():
                target = here / target
            root = repo_root(target.parent if target.parent.exists() else here)
            if not (root / CONFIG).exists() or root not in target.resolve().parents:
                return 0, ""
            rules = load(root)
            rel = target.resolve().relative_to(root).as_posix()
            if rules.tier(rel) == "high":
                branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
                if branch == "main":
                    problem = f"{rel} is a high path and this is main. Work on a branch."
                else:
                    why = _spec_problem(root, rules, branch)
                    if why:
                        problem = f"{rel} is a high path (.github/review-tiers.toml) and {why}"
        else:
            return 0, ""
        if problem is None:
            return 0, ""
        mode = str(load(repo_root(here)).hook.get("mode", "enforce")) if (repo_root(here) / CONFIG).exists() else "enforce"
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as err:
        return 0, f"review tiers: the hook could not decide ({err}); the review-gate check still applies"
    if mode == "off":
        return 0, ""
    message = f"Review tiers (docs/review-tiers.md): {problem}"
    return (2, message) if mode == "enforce" else (0, message + " (hook mode is warn: let through)")


# ---------------------------------------------------------------- command line

def _summary(text: str) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as f:
            f.write("```\n" + text + "\n```\n")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("path")
    p.add_argument("paths", nargs="+")
    p = sub.add_parser("local")
    p.add_argument("--base", default="main")
    p.add_argument("--body")
    p = sub.add_parser("gate")
    p.add_argument("--files", required=True)
    p.add_argument("--body", required=True)
    p.add_argument("--root", default=None)
    p = sub.add_parser("week")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--branch", default="main")
    sub.add_parser("hook")
    a = ap.parse_args(argv)

    if a.cmd == "hook":
        code, message = hook(sys.stdin.read())
        if message:
            print(message, file=sys.stderr)
        return code

    root = Path(a.root) if getattr(a, "root", None) else repo_root()
    rules = load(root)
    if a.cmd == "path":
        for path in a.paths:
            print(f"{rules.tier(path):6} {path}")
        return 0
    if a.cmd == "local":
        body = Path(a.body).read_text(encoding="utf-8") if a.body else None
        v = judge(rules, from_git(root, a.base), body)
        print(report(v))
        if body is None:
            print(f"Template: .github/PULL_REQUEST_TEMPLATE/{v.tier}.md")
        return 0 if v.ok else 1
    if a.cmd == "gate":
        files = json.loads(Path(a.files).read_text(encoding="utf-8"))
        v = judge(rules, from_api(files), Path(a.body).read_text(encoding="utf-8"))
        text = report(v)
        print(text)
        _summary(text)
        return 0 if v.ok else 1
    if a.cmd == "week":
        log = _git(root, "log", a.branch, f"--since={a.days} days ago", "--format=@%h %ad %s", "--date=short", "--numstat")
        commit, total, shown = "", 0, False
        for line in log.splitlines():
            if line.startswith("@"):
                commit, shown = line[1:], False
            elif line.strip():
                added, removed, path = line.split("\t", 2)
                if rules.tier(path) == "high":
                    if not shown:
                        print(commit)
                        shown = True
                    n = (int(added) if added.isdigit() else 0) + (int(removed) if removed.isdigit() else 0)
                    total += n
                    print(f"    {n:5} {path}")
        print(f"{total} lines changed in high paths on {a.branch} in the last {a.days} days. "
              f"Read them as one diff: git log -p {a.branch} --since='{a.days} days ago' -- <path>")
        return 0
    return 2


if __name__ == "__main__":
    sys.exit(main())
