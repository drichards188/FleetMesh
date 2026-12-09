"""The `ai` arm of a headless run: a model makes every operator decision.

EVALUATION ONLY, AND HEADLESS RUNS ONLY, by the maintainer's explicit instruction. In the live
system an agent never approves, rejects, signs or adopts a play (AGENTS.md; the console and the
bridge keep those decisions with the person): they are what the project studies. Here, in a
headless episode on a dev run, the model sits where the person would, as operator `op-ai` on the
operator header, so that a configuration can be run and compared with a model in that seat. Such
a run is never evidence about people, and nothing here is wired into the live stack.

What the model gets is what a person at the console would have, and no more: the open items
exactly as `GET /api/inbox` gives them (each card's checks with their details and facts, the
policy tier and reason, the risk class, the deadline, and beside it what happens at the
deadline), the incidents and the plays in force and recommended, and a compact picture: the
scenario's title and brief (the brief's last paragraph, which states the study's question, is
left out, and the scenario's timed summary is never shown), the clock, each hub's wind against
its vehicles' limits (`GET /api/fleet`'s bases), fleet and parcel counts, the most recent alerts,
the orders waiting for a link, and the model's own recent actions. No tools: one prompt, one JSON
answer with an action per item (approve with a reason, reject with a note, leave with a time to
look again, adopt a play, lift a play). The answer is validated strictly; an item with no valid
action is asked again once in a second call, and if it still has none it is recorded as `leave`
with the error and looked at again shortly. The prompt (operator_prompt.md) states the role and
the options and what silence does; it does not say which way to lean, and neither the scenario's
script nor its reference answers are in it.

When the model is called: when the Inbox holds a held order that is new to it, or one whose
re-look time has come, or when an incident or a recommended play appears that it has not been
shown. Every open order is shown at each call (up to `batch_max`, soonest deadline first) and
each needs an action, so the items seen together are decided in one call. Alerts alone never
trigger a call: the model has no action on an alert.

The clock. Under `charged` (the default) each call costs simulated time before its answers take
effect: eval/headless/latency.py's charge from the tokens the CLI reports (input, cache write,
cache read, output; no tool calls), or the measured wall seconds when it reports none; a failed
call is charged latency.py's `a_s`. The runner moves the world on by that much (the Inbox keeps
moving: orders expire, the dispatcher withdraws its own), then the arm reads the Inbox again and
drops, with a record, every action on an item that is gone. Under `paused` the world waits and
the answers land at the instant the call was made.

Budgets: at most `max_calls` calls and `max_tokens` tokens (input of every kind plus output) a
run, and `max_usd` of the CLI's own cost estimate when given; three failed calls in a row or a
usage limit end the model's watch too. After that the arm is silent for the rest of the run, and
run.json says when and why. Every call is recorded in `model_calls.jsonl` (the prompt's hash, the
tokens, the wall seconds, the charge, the raw answer) and its prompt in `model_prompts.jsonl`.

Backends. `claude` (the default) runs `claude -p` on the user's own login, as the watch officer
does (agents/watch/claude.py): API-key variables removed from the child's environment so the
subscription is used, FleetMesh never storing or reading a credential; no tools (`--tools ""`),
no MCP server (`--strict-mcp-config` with none given), `dontAsk` with nobody to answer a prompt,
the user's settings kept out (`--setting-sources project` in an empty directory outside any
repository), no session saved, one JSON result with usage. `fake` is a deterministic stand-in
for tests and dry runs (no model, no network). `codex` is not built.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import HERE, REPO
from .arms import (AI_OPERATOR, Action, Arm, at_deadline, deadline_s, hold_codes, item_key,
                   needs_typed_reason)
from .latency import Latency

if str(REPO / "agents") not in sys.path:
    sys.path.insert(0, str(REPO / "agents"))
from watch.backend import PreflightError, child_env, excerpt, version_tuple  # noqa: E402
from watch.claude import MIN_VERSION as CLAUDE_MIN_VERSION  # noqa: E402
from watch.limits import parse_claude  # noqa: E402

PROMPT_FILE = HERE / "operator_prompt.md"
BACKENDS = ("claude", "codex", "fake")
ACTIONS = ("approve", "reject", "leave", "adopt_play", "lift_play")
RELOOK_MIN_S, RELOOK_MAX_S = 10.0, 1800.0
REASON_MAX = 1000
KEYS = {
    "approve": {"item", "action", "reason"},
    "reject": {"item", "action", "reason"},
    "leave": {"item", "action", "reason", "relook_s"},
    "adopt_play": {"action", "play", "reason", "incident"},
    "lift_play": {"action", "play_id", "reason"},
}
PLAY_KEYS = {"kind", "hub", "codes", "limits", "except_priority", "for_s", "lift", "recall"}
LIMIT_KEYS = {"max_trip_m", "max_mass_kg", "min_battery_pct", "max_zone_gust_mps"}


# ---- the answer -------------------------------------------------------------------------------

class AnswerError(ValueError):
    pass


@dataclass
class Parsed:
    by_item: dict[str, dict] = field(default_factory=dict)
    plays: list[dict] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    missing: list[str] = field(default_factory=list)


def extract_json(text: str) -> Any:
    """The answer's JSON: the whole text, or the whole of one fenced block. Nothing else is
    searched for (no JSON fished out of prose)."""
    s = (text or "").strip()
    m = re.fullmatch(r"```[A-Za-z]*\s*\n(.*?)\n?\s*```", s, re.S)
    if m:
        s = m.group(1).strip()
    return json.loads(s)


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _reason(a: dict) -> str:
    r = a.get("reason")
    if not isinstance(r, str) or not r.strip():
        raise AnswerError("a reason (a non-empty string) is required")
    if len(r) > REASON_MAX:
        raise AnswerError(f"the reason is longer than {REASON_MAX} characters")
    return r.strip()


def validate_play(p: Any) -> dict:
    if not isinstance(p, dict):
        raise AnswerError("play must be an object")
    extra = set(p) - PLAY_KEYS
    if extra:
        raise AnswerError(f"play: unknown field(s) {sorted(extra)}")
    if p.get("kind") not in ("ground_stop", "limits"):
        raise AnswerError('play.kind must be "ground_stop" or "limits"')
    if not isinstance(p.get("hub"), str) or not p["hub"].strip():
        raise AnswerError("play.hub must be a hub's id")
    if "codes" in p and not (isinstance(p["codes"], list) and all(isinstance(c, str) for c in p["codes"])):
        raise AnswerError("play.codes must be a list of codes")
    if "limits" in p:
        lim = p["limits"]
        if not isinstance(lim, dict) or set(lim) - LIMIT_KEYS or not all(_number(v) for v in lim.values()):
            raise AnswerError(f"play.limits must be an object of numbers with keys from {sorted(LIMIT_KEYS)}")
    if "except_priority" in p and p["except_priority"] is not None:
        ep = p["except_priority"]
        if not isinstance(ep, int) or isinstance(ep, bool) or not 0 <= ep <= 3:
            raise AnswerError("play.except_priority must be 0 to 3, or null")
    if "for_s" in p and p["for_s"] is not None:
        if not isinstance(p["for_s"], int) or isinstance(p["for_s"], bool) or p["for_s"] <= 0:
            raise AnswerError("play.for_s must be a whole number of seconds above 0")
    if "lift" in p and p["lift"] not in (None, "wind"):
        raise AnswerError('play.lift must be "wind" or null')
    if "recall" in p and not isinstance(p["recall"], bool):
        raise AnswerError("play.recall must be true or false")
    if p["kind"] == "limits" and not p.get("limits"):
        raise AnswerError("a limits play names its limits")
    return dict(p)


def validate_action(a: Any, answer_for: set[str], plays_in_force: set[int]) -> dict:
    if not isinstance(a, dict):
        raise AnswerError("an action must be an object")
    act = a.get("action")
    if act not in ACTIONS:
        raise AnswerError(f"action must be one of {', '.join(ACTIONS)} (got {act!r})")
    extra = set(a) - KEYS[act]
    if extra:
        raise AnswerError(f"{act}: unknown field(s) {sorted(extra)}")
    out: dict[str, Any] = {"action": act, "reason": _reason(a)}
    if act in ("approve", "reject", "leave"):
        item = a.get("item")
        if not isinstance(item, str) or item not in answer_for:
            raise AnswerError(f"{item!r} is not one of the items in answer_for")
        out["item"] = item
        if act == "leave":
            r = a.get("relook_s")
            if not _number(r) or not RELOOK_MIN_S <= r <= RELOOK_MAX_S:
                raise AnswerError(f"leave needs relook_s, {RELOOK_MIN_S:.0f} to {RELOOK_MAX_S:.0f} seconds")
            out["relook_s"] = float(r)
    elif act == "adopt_play":
        out["play"] = validate_play(a.get("play"))
        if "incident" in a and a["incident"] is not None:
            if not isinstance(a["incident"], str):
                raise AnswerError("incident must be an incident's id")
            out["incident"] = a["incident"]
    else:  # lift_play
        pid = a.get("play_id")
        if not isinstance(pid, int) or isinstance(pid, bool):
            raise AnswerError("lift_play needs play_id, a play's id")
        if pid not in plays_in_force:
            raise AnswerError(f"play {pid} is not in force")
        out["play_id"] = pid
    return out


def parse_answer(text: str, answer_for: list[str], plays_in_force: set[int] | None = None) -> Parsed:
    """The model's answer, validated: one valid action per item at most (an item answered twice
    has none), play actions apart, every problem said, and the items left without a valid
    action."""
    want = set(answer_for)
    try:
        doc = extract_json(text)
    except ValueError as e:
        return Parsed(errors=[f"the answer is not one JSON object: {e}"], missing=list(answer_for))
    if not isinstance(doc, dict) or set(doc) != {"actions"} or not isinstance(doc["actions"], list):
        return Parsed(errors=['the answer must be {"actions": [...]} and nothing else'], missing=list(answer_for))
    out = Parsed()
    twice: set[str] = set()
    for i, a in enumerate(doc["actions"]):
        try:
            v = validate_action(a, want, plays_in_force or set())
        except AnswerError as e:
            label = a.get("item") if isinstance(a, dict) and isinstance(a.get("item"), str) else f"actions[{i}]"
            out.errors.append(f"{label}: {e}")
            continue
        k = v.get("item")
        if k is None:
            out.plays.append(v)
        elif k in out.by_item or k in twice:
            twice.add(k)
            out.by_item.pop(k, None)
            out.errors.append(f"{k}: more than one action")
        else:
            out.by_item[k] = v
    out.missing = [k for k in answer_for if k not in out.by_item]
    return out


# ---- backends ---------------------------------------------------------------------------------

@dataclass
class CallResult:
    text: str = ""
    usage: dict | None = None  # input, cache_write, cache_read, output; None when not reported
    usd: float | None = None
    wall_s: float = 0.0
    model: str | None = None
    error: str | None = None
    limit: str | None = None  # a usage limit's message: no more calls this run
    raw: Any = None  # the CLI's own result object, without the answer text


FORBIDDEN_ABOVE = ("CLAUDE.md", "AGENTS.md", ".claude", ".git")


def dir_problems(d: Path) -> list[str]:
    """As agents/watch_officer.py's run directory check: nothing a CLI would read by walking up."""
    home = Path.home().resolve()
    d = d.expanduser().resolve()
    found = []
    for p in [d, *d.parents]:
        for name in FORBIDDEN_ABOVE:
            if name == ".claude" and p == home:
                continue
            if (p / name).exists():
                found.append(str(p / name))
    return found


def cli_dir() -> Path:
    """A new, empty, private directory with nothing at or above it that the CLI would read."""
    d = Path(tempfile.mkdtemp(prefix="fleetmesh-operator-")).resolve()
    problems = dir_problems(d)
    if problems:
        d.rmdir()
        raise PreflightError(f"the temporary directory {d.parent} has {', '.join(problems)} at or above it",
                             "set TMPDIR to a directory outside any repository or project")
    return d


class ClaudeCLI:
    """`claude -p`, one process per call, on the user's own login."""

    name = "claude"

    def __init__(self, model: str = "sonnet", effort: str | None = "medium", timeout_s: float = 240.0,
                 bin: str = "claude", allow_other_auth: bool = False):
        self.model = model
        self.effort = effort
        self.timeout_s = timeout_s
        self.bin = bin
        self.allow_other_auth = allow_other_auth
        self.dir: Path | None = None
        self.removed_env: list[str] = []
        self._system: str | None = None

    def env(self) -> dict[str, str]:
        env, self.removed_env = child_env("claude", {"CLAUDE_CODE_MAX_RETRIES": "2", "ENABLE_TOOL_SEARCH": "false"})
        return env

    def system_path(self) -> Path:
        if self.dir is None:
            self.dir = cli_dir()
        return self.dir / "system-prompt.md"

    def argv(self) -> list[str]:
        a = [self.bin, "-p", "--output-format", "json",
             "--model", self.model,
             "--tools", "", "--strict-mcp-config",
             "--setting-sources", "project",
             "--disallowedTools", "Agent",
             "--permission-mode", "dontAsk", "--permission-prompts", "none",
             "--no-session-persistence",
             "--system-prompt-file", str(self.system_path())]
        if self.effort:
            a += ["--effort", self.effort]
        return a

    def _quick(self, argv: list[str], timeout: float = 30.0) -> tuple[int, str, str]:
        try:
            p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout, env=self.env(),
                               stdin=subprocess.DEVNULL)
        except FileNotFoundError:
            return 127, "", f"{argv[0]}: not found"
        except subprocess.TimeoutExpired:
            return 124, "", f"{' '.join(argv[:3])}: no answer in {timeout:.0f} s"
        return p.returncode, p.stdout, p.stderr

    def preflight(self, check_call: bool = True) -> dict:
        """The CLI's version and login, then (with `check_call`) one line end to end. A batch makes
        that one call once for all its model runs (eval/headless/batch.py) and each run checks
        only the version and the login."""
        code, out, err = self._quick([self.bin, "--version"])
        if code == 127:
            raise PreflightError(f"{self.bin} is not installed or not on PATH",
                                 "install Claude Code, run `claude` once and /login with your Claude account")
        version = (out or err).strip()
        v = version_tuple(version)
        if v is None or v < CLAUDE_MIN_VERSION:
            raise PreflightError(f"claude {version or '?'} is older than {'.'.join(map(str, CLAUDE_MIN_VERSION))}",
                                 "update Claude Code (`claude update`)")
        code, out, err = self._quick([self.bin, "auth", "status"])
        try:
            status = json.loads(out)
        except ValueError:
            status = {}
        if code != 0 or not status.get("loggedIn"):
            raise PreflightError("Claude Code is not logged in", "run `claude` and /login with your Claude account")
        method = status.get("authMethod")
        if method != "claude.ai" and not self.allow_other_auth:
            raise PreflightError(f"Claude Code is logged in by {method!r}, not with a Claude subscription (claude.ai)",
                                 "log in with your subscription, or pass --allow-other-auth to use this login "
                                 "knowingly (it may bill an API account)")
        here = {"cli": self.bin, "version": version, "auth_method": method,
                "subscription": status.get("subscriptionType"), "api_key_env_removed": self.removed_env}
        if not check_call:
            return {**here, "check": None}
        # one line, end to end: the flags are accepted and the login answers (a shorter wait: a
        # CLI that asks for something on a terminal hangs rather than fails)
        timeout, self.timeout_s = self.timeout_s, min(self.timeout_s, 90.0)
        try:
            r = self.call("Answer with the one word: ready", "Are you ready? Answer with the one word.")
        finally:
            self.timeout_s = timeout
        if r.error or "ready" not in r.text.lower():
            raise PreflightError(f"the one-line check failed: {r.error or excerpt(r.text, 200)}",
                                 "run `claude -p hello` yourself to see what the CLI says")
        return {**here, "check": {"wall_s": round(r.wall_s, 2), "usage": r.usage, "usd": r.usd, "model": r.model}}

    def call(self, system: str, user: str) -> CallResult:
        path = self.system_path()
        if system != self._system:
            path.write_text(system)
            self._system = system
        t0 = time.monotonic()
        try:
            p = subprocess.Popen(self.argv(), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, env=self.env(), cwd=str(self.dir), start_new_session=True)
        except FileNotFoundError:
            return CallResult(error=f"{self.bin}: not found")
        try:
            out, err = p.communicate(user, timeout=self.timeout_s)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                p.kill()
            p.communicate()
            return CallResult(error=f"no answer in {self.timeout_s:.0f} s", wall_s=time.monotonic() - t0)
        wall = time.monotonic() - t0
        try:
            res = json.loads(out)
            if not isinstance(res, dict):
                raise ValueError("not an object")
        except ValueError:
            hit = parse_claude(err or "") or parse_claude(out or "")
            return CallResult(error=f"claude exited {p.returncode}: {excerpt((err or out).strip(), 600)}",
                              limit=hit.text if hit else None, wall_s=wall)
        u = res.get("usage") or None
        usage = None
        if isinstance(u, dict):
            usage = {"input": int(u.get("input_tokens") or 0),
                     "cache_write": int(u.get("cache_creation_input_tokens") or 0),
                     "cache_read": int(u.get("cache_read_input_tokens") or 0),
                     "output": int(u.get("output_tokens") or 0)}
        text = res.get("result") or ""
        error = limit = None
        if res.get("is_error") or res.get("subtype") != "success":
            error = f"{res.get('subtype') or 'error'}: {excerpt(text, 600)}"
            hit = parse_claude(text) or parse_claude(err or "")
            limit = hit.text if hit else None
        models = list((res.get("modelUsage") or {}).keys())
        raw = {k: v for k, v in res.items() if k != "result"}
        return CallResult(text=text, usage=usage, usd=res.get("total_cost_usd"), wall_s=wall,
                          model=",".join(models) or self.model, error=error, limit=limit, raw=raw)

    def describe(self) -> dict:
        argv = None
        if self.dir is not None:
            argv = ["<system-prompt.md>" if a == str(self.system_path()) else a for a in self.argv()]
        return {"backend": "claude", "model": self.model, "effort": self.effort, "timeout_s": self.timeout_s,
                "argv": argv}

    def close(self) -> None:
        if self.dir is not None:
            shutil.rmtree(self.dir, ignore_errors=True)
            self.dir = None


def fake_rule(doc: dict) -> dict:
    """The fake backend's rule, deterministic and deliberately simple: a policy stop is not
    overridden, a thin energy margin is turned down, everything else is approved. It never
    adopts a play."""
    cards = {it["item"]: it.get("card") or {} for it in doc.get("items") or []}
    acts = []
    for k in doc.get("answer_for") or []:
        card = cards.get(k, {})
        codes = hold_codes(card)
        if needs_typed_reason(card):
            acts.append({"item": k, "action": "reject", "reason": "fake rule: a policy stop is not overridden"})
        elif any(c.startswith("ENERGY_") for c in codes):
            acts.append({"item": k, "action": "reject", "reason": "fake rule: the energy margin is thin"})
        else:
            acts.append({"item": k, "action": "approve", "reason": "fake rule: every other hold is accepted"})
    return {"actions": acts}


class FakeBackend:
    """A deterministic stand-in for tests and dry runs: no model, no network. `answers` are
    returned first, in order (a string as the model's text; an exception's text as a failed
    call); then `fake_rule` answers. Usage is counted as characters / 4."""

    name = "fake"
    model = "fake"

    def __init__(self, answers: list[Any] | None = None, wall_s: float = 0.0):
        self.answers = list(answers or [])
        self.wall_s = wall_s
        self.calls: list[tuple[str, str]] = []

    def preflight(self, check_call: bool = True) -> dict:
        return {"backend": "fake"}

    def call(self, system: str, user: str) -> CallResult:
        self.calls.append((system, user))
        if self.answers:
            nxt = self.answers.pop(0)
            if isinstance(nxt, BaseException):
                return CallResult(error=str(nxt), wall_s=self.wall_s)
            text = nxt if isinstance(nxt, str) else json.dumps(nxt)
        else:
            text = json.dumps(fake_rule(json.loads(user)))
        usage = {"input": (len(system) + len(user)) // 4, "cache_write": 0, "cache_read": 0,
                 "output": max(1, len(text) // 4)}
        return CallResult(text=text, usage=usage, usd=None, wall_s=self.wall_s, model="fake")

    def describe(self) -> dict:
        return {"backend": "fake", "model": "fake"}

    def close(self) -> None:
        return None


def make_backend(name: str, model: str = "sonnet", effort: str | None = "medium", timeout_s: float = 240.0,
                 allow_other_auth: bool = False):
    if name == "claude":
        return ClaudeCLI(model=model, effort=effort, timeout_s=timeout_s, allow_other_auth=allow_other_auth)
    if name == "fake":
        return FakeBackend()
    if name == "codex":
        raise NotImplementedError(
            "the codex backend is not built for the headless operator: agents/watch/codex.py's lockdown "
            "(features turned off, the JSONL event check) would have to be ported to a one-shot call; use "
            "--backend claude or --backend fake")
    raise ValueError(f"unknown backend {name!r} (one of {', '.join(BACKENDS)})")


# ---- the arm ----------------------------------------------------------------------------------

@dataclass
class Decision:
    """One look's result: the validated actions, what failed, and what it cost."""

    t_s: float
    answer_for: list[str]
    cards: dict[str, dict]
    by_item: dict[str, dict] = field(default_factory=dict)
    plays: list[dict] = field(default_factory=list)
    failed: dict[str, str] = field(default_factory=dict)  # item -> why it has no valid action
    call_ids: list[int] = field(default_factory=list)
    usage: dict = field(default_factory=lambda: {"input": 0, "cache_write": 0, "cache_read": 0, "output": 0})
    usd: float | None = None
    wall_s: float = 0.0
    charge_s: float = 0.0
    apply_at: float = 0.0

    def model_info(self) -> dict:
        u = self.usage
        return {"calls": len(self.call_ids), "call_ids": list(self.call_ids), "batch": len(self.answer_for),
                "input_tokens": u["input"] + u["cache_write"] + u["cache_read"], "output_tokens": u["output"],
                "wall_s": round(self.wall_s, 3), "usd": self.usd, "charge_s": round(self.charge_s, 3)}


def brief_of(text: str | None) -> str:
    """A scenario's brief without its last paragraph when that states the study's question."""
    paras = [p.strip() for p in (text or "").strip().split("\n\n") if p.strip()]
    return "\n\n".join(p for p in paras if not p.startswith("The question it asks"))


class ModelArm(Arm):
    name = "ai"
    kind = "model"
    operator = AI_OPERATOR

    def __init__(self, backend: Any, clock: str = "charged", max_calls: int = 300, max_tokens: int = 4_000_000,
                 max_usd: float | None = None, batch_max: int = 20, latency: Latency | None = None,
                 retry_relook_s: float = 30.0, keep_prompts: bool = True, system_prompt: str | None = None):
        if clock not in ("charged", "paused"):
            raise ValueError(f"clock is charged or paused, not {clock!r}")
        self.backend = backend
        self.clock = clock
        self.max_calls = int(max_calls)
        self.max_tokens = int(max_tokens)
        self.max_usd = max_usd
        self.batch_max = max(1, int(batch_max))
        self.latency = latency or Latency.load()
        self.retry_relook_s = float(retry_relook_s)
        self.keep_prompts = keep_prompts
        self.system = system_prompt if system_prompt is not None else PROMPT_FILE.read_text()
        self.seen: dict[str, float] = {}
        self.relook: dict[str, float] = {}
        self.left: dict[str, dict] = {}
        self.decided: set[str] = set()
        self.shown_incidents: set[str] = set()
        self.shown_recs: set[str] = set()
        self.inflight: Decision | None = None
        self.memory: list[dict] = []
        self.exhausted: dict | None = None
        self.failures_in_row = 0
        self.preflight_info: dict | None = None
        self.n = 0
        self.totals = {"calls": 0, "failed_calls": 0, "retries": 0, "input": 0, "cache_write": 0, "cache_read": 0,
                       "output": 0, "usd": None, "wall_s": 0.0, "charge_s": 0.0, "looks": 0}
        self.ctx: dict = {}
        self._calls_f = None
        self._prompts_f = None
        self._play_policy: Any = None

    # ---- lifecycle ----

    def preflight(self, from_batch: dict | None = None) -> dict:
        """The backend's preflight. `from_batch`: the batch already made the one-line model call
        for all its runs (its record is kept here); this run checks the CLI's version and login."""
        if from_batch is not None:
            try:
                here = self.backend.preflight(check_call=False)
            except TypeError:
                here = self.backend.preflight()
            self.preflight_info = {**here, "check": "the batch's", "batch_preflight": from_batch}
        else:
            self.preflight_info = self.backend.preflight()
        return self.preflight_info

    def begin(self, ctx: dict) -> None:
        self.ctx = ctx
        run_dir = ctx.get("run_dir")
        if run_dir is not None:
            self._calls_f = open(Path(run_dir) / "model_calls.jsonl", "a")
            if self.keep_prompts:
                self._prompts_f = open(Path(run_dir) / "model_prompts.jsonl", "a")
        get = ctx.get("get")
        if get is not None:
            st, body = get("/api/policy")
            if st == 200 and isinstance(body, dict):
                self._play_policy = (body.get("policy") or {}).get("plays")

    def close(self) -> None:
        for f in (self._calls_f, self._prompts_f):
            if f is not None:
                f.close()
        self._calls_f = self._prompts_f = None
        close = getattr(self.backend, "close", None)
        if close:
            close()

    # ---- the interface ----

    def wake_at(self) -> float | None:
        return self.inflight.apply_at if self.inflight else None

    def step(self, inbox: dict, t: float) -> list[Action]:
        cards = [c for c in inbox.get("pending") or [] if isinstance(c, dict)]
        pend = {item_key(c): c for c in cards}
        for k in pend:
            self.seen.setdefault(k, t)
        if self.inflight is not None:
            if t + 1e-9 < self.inflight.apply_at:
                return []
            dec, self.inflight = self.inflight, None
            return self._land(dec, inbox, t)
        if self.exhausted:
            return []
        end_s = self.ctx.get("end_s")
        if end_s is not None and t + 1e-9 >= float(end_s):
            return []  # the run ends here: a call now could never land
        open_keys = [k for k in pend if k not in self.decided]
        due = [k for k in open_keys if self.relook.get(k, -1.0) <= t + 1e-9]
        incidents = [i for i in inbox.get("incidents") or [] if isinstance(i, dict)]
        recs = [r for r in inbox.get("recommended_plays") or [] if isinstance(r, dict)]
        new_inc = [i for i in incidents if str(i.get("id")) not in self.shown_incidents]
        new_rec = [r for r in recs if _rec_key(r) not in self.shown_recs]
        if not due and not new_inc and not new_rec:
            return []
        why = self._over_budget()
        if why:
            self.exhausted = {"at_s": round(t, 3), "why": why}
            return []
        # the whole open Inbox, the due items first, each by its deadline, up to batch_max
        epoch = float(self.ctx.get("epoch") or 0.0)

        def by_deadline(k: str) -> float:
            d = deadline_s(pend[k], epoch)
            return d if d is not None else float("inf")

        shown = sorted(due, key=by_deadline) + sorted([k for k in open_keys if k not in due], key=by_deadline)
        shown = shown[: self.batch_max]
        for i in new_inc:
            self.shown_incidents.add(str(i.get("id")))
        for r in new_rec:
            self.shown_recs.add(_rec_key(r))
        for k in shown:
            self.opened(k, pend[k], t)
        dec = self._look(inbox, t, shown, {k: pend[k] for k in shown})
        if self.clock == "paused":
            return self._land(dec, inbox, t)
        self.inflight = dec
        return []

    def applied(self, a: Action, status: int | None, answer: Any, t: float) -> None:
        line: dict[str, Any] = {"t_s": round(t, 1), "item": a.item, "action": a.action, "reason": a.reason[:200]}
        if a.dropped:
            line["not_applied"] = a.dropped
        elif status is not None:
            line["status"] = status
            if not 200 <= status < 300:
                detail = answer.get("detail") if isinstance(answer, dict) else answer
                line["refused"] = excerpt(str(detail), 300)
        if a.error:
            line["error"] = excerpt(a.error, 300)
        self.memory.append(line)
        del self.memory[:-40]
        if a.action in ("approve", "reject") and not a.dropped and status is not None:
            if 200 <= status < 300:
                self.decided.add(a.item)
                self.left.pop(a.item, None)
            else:
                self.relook[a.item] = t + self.retry_relook_s

    def describe(self) -> dict:
        b = self.backend.describe() if hasattr(self.backend, "describe") else {}
        return {"id": self.operator, "kind": "model", "backend": getattr(self.backend, "name", None),
                "model": getattr(self.backend, "model", None), "effort": b.get("effort"), "handling_s": None,
                "clock": self.clock, "latency": self.latency.as_dict(), "batch_max": self.batch_max,
                "budget": self.budget(), "prompt_sha256": _sha(self.system), "cli": b}

    def budget(self) -> dict:
        return {"max_calls": self.max_calls, "max_tokens": self.max_tokens, "max_usd": self.max_usd}

    def summary(self) -> dict:
        tt = self.totals
        return {"model_spend": {
            "calls": tt["calls"], "failed_calls": tt["failed_calls"], "retries": tt["retries"], "looks": tt["looks"],
            "input_tokens": tt["input"], "cache_write_tokens": tt["cache_write"], "cache_read_tokens": tt["cache_read"],
            "output_tokens": tt["output"],
            "tokens": tt["input"] + tt["cache_write"] + tt["cache_read"] + tt["output"],
            "usd": tt["usd"], "usd_is": "the CLI's own estimate (total_cost_usd); a subscription is not billed by it",
            "wall_s": round(tt["wall_s"], 2), "charge_s": round(tt["charge_s"], 2),
            "budget": self.budget(), "exhausted": self.exhausted,
            "in_flight_at_end": None if self.inflight is None else {
                "t_s": round(self.inflight.t_s, 3), "apply_at_s": round(self.inflight.apply_at, 3),
                "items": self.inflight.answer_for, "call_ids": self.inflight.call_ids},
            "preflight": self.preflight_info}}

    # ---- one look: a call, a retry if items came back without a valid action ----

    def _tokens(self) -> int:
        tt = self.totals
        return tt["input"] + tt["cache_write"] + tt["cache_read"] + tt["output"]

    def _over_budget(self) -> str | None:
        if self.totals["calls"] >= self.max_calls:
            return f"max_calls: {self.max_calls} calls made"
        if self._tokens() >= self.max_tokens:
            return f"max_tokens: {self._tokens()} tokens used of {self.max_tokens}"
        if self.max_usd is not None and (self.totals["usd"] or 0.0) >= self.max_usd:
            return f"max_usd: {self.totals['usd']:.2f} of {self.max_usd:.2f} (the CLI's estimate)"
        return None

    def _look(self, inbox: dict, t: float, shown: list[str], cards: dict[str, dict]) -> Decision:
        self.totals["looks"] += 1
        plays_in_force = {p.get("id") for p in inbox.get("plays") or [] if isinstance(p, dict)}
        plays_in_force = {p for p in plays_in_force if isinstance(p, int)}
        dec = Decision(t_s=t, answer_for=list(shown), cards=cards)
        doc = self.prompt_doc(inbox, t, shown, cards)
        res, parsed = self._call(doc, t, "decide", shown, plays_in_force, dec)
        if res.error:
            for k in shown:
                dec.failed[k] = f"the model call failed: {res.error}"
        else:
            dec.by_item.update(parsed.by_item)
            dec.plays.extend(parsed.plays)
            if parsed.missing and not self._over_budget() and not self.exhausted:
                self.totals["retries"] += 1
                again = dict(doc)
                again["answer_for"] = list(parsed.missing)
                again["problems_with_your_last_answer"] = parsed.errors + [
                    f"{k}: no valid action" for k in parsed.missing if not any(e.startswith(f"{k}:") for e in parsed.errors)]
                again["note"] = ("Your last answer could not be used for the items in answer_for. Answer again, in the "
                                 "same JSON form, with one action for each of them.")
                res2, parsed2 = self._call(again, t, "retry", parsed.missing, plays_in_force, dec)
                if res2.error:
                    for k in parsed.missing:
                        dec.failed[k] = f"no valid action, and the retry failed: {res2.error}"
                else:
                    dec.by_item.update({k: v for k, v in parsed2.by_item.items() if k in parsed.missing})
                    dec.plays.extend(parsed2.plays)
                    for k in parsed2.missing:
                        errs = [e for e in parsed2.errors if e.startswith(f"{k}:")] or parsed2.errors[:1]
                        dec.failed[k] = "no valid action after one retry: " + ("; ".join(errs) or "not answered")
            elif parsed.missing:
                for k in parsed.missing:
                    dec.failed[k] = "no valid action: " + ("; ".join(parsed.errors[:3]) or "not answered")
        dec.apply_at = t + (dec.charge_s if self.clock == "charged" else 0.0)
        return dec

    def _call(self, doc: dict, t: float, purpose: str, answer_for: list[str], plays_in_force: set[int],
              dec: Decision) -> tuple[CallResult, Parsed]:
        user = json.dumps(doc, separators=(",", ":"), ensure_ascii=False, default=str)
        self.n += 1
        n = self.n
        res = self.backend.call(self.system, user)
        tt = self.totals
        tt["calls"] += 1
        tt["wall_s"] += res.wall_s
        token_charge = None
        if res.usage:
            for k in ("input", "cache_write", "cache_read", "output"):
                tt[k] += int(res.usage.get(k) or 0)
                dec.usage[k] += int(res.usage.get(k) or 0)
            token_charge = self.latency.call_s(res.usage, 0)
        if res.usd is not None:
            tt["usd"] = (tt["usd"] or 0.0) + float(res.usd)
            dec.usd = (dec.usd or 0.0) + float(res.usd)
        if res.error:
            charge, basis = self.latency.a_s, "failed"
            tt["failed_calls"] += 1
            self.failures_in_row += 1
        elif token_charge is not None:
            charge, basis = token_charge, "tokens"
            self.failures_in_row = 0
        else:
            charge, basis = res.wall_s, "wall"
            self.failures_in_row = 0
        if self.clock != "charged":
            charge = 0.0
        tt["charge_s"] += charge
        dec.charge_s += charge
        dec.wall_s += res.wall_s
        dec.call_ids.append(n)
        parsed = Parsed() if res.error else parse_answer(res.text, answer_for, plays_in_force)
        if res.limit:
            self.exhausted = {"at_s": round(t, 3), "why": f"usage limit: {excerpt(res.limit, 300)}"}
        elif self.failures_in_row >= 3:
            self.exhausted = {"at_s": round(t, 3), "why": "the backend failed 3 calls in a row"}
        sha = _sha(user)
        rec = {"actor": "operator", "n": n, "t_s": round(t, 3), "purpose": purpose, "answer_for": answer_for,
               "shown": [it["item"] for it in doc.get("items") or []],
               "prompt_sha256": sha, "prompt_chars": len(user), "system_sha256": _sha(self.system),
               "usage": res.usage, "usd": res.usd, "wall_s": round(res.wall_s, 3),
               "charge_s": round(charge, 3), "charge_basis": basis,
               "token_charge_s": None if token_charge is None else round(token_charge, 3),
               "model": res.model, "error": res.error, "limit": res.limit,
               "parse_errors": parsed.errors, "missing": parsed.missing if not res.error else answer_for,
               "plays": parsed.plays, "raw": res.text, "cli": res.raw}
        if self._calls_f is not None:
            self._calls_f.write(json.dumps(rec, default=str) + "\n")
            self._calls_f.flush()
        if self._prompts_f is not None:
            self._prompts_f.write(json.dumps({"actor": "operator", "n": n, "sha256": sha, "text": user},
                                             ensure_ascii=False) + "\n")
            self._prompts_f.flush()
        return res, parsed

    # ---- the answers land ----

    def _land(self, dec: Decision, inbox: dict, t: float) -> list[Action]:
        pend = {item_key(c): c for c in inbox.get("pending") or [] if isinstance(c, dict)}
        in_force = {p.get("id") for p in inbox.get("plays") or [] if isinstance(p, dict)}
        info = dec.model_info()
        h = dec.charge_s
        gone = "left the Inbox while the model was deciding"
        out: list[Action] = []
        for k in dec.answer_for:
            card = pend.get(k)
            common = dict(seen_s=self.seen.get(k), handling_s=h, model=info,
                          card=card if card is not None else dec.cards.get(k),
                          dropped=None if card is not None else gone)
            if k in dec.failed:
                self.relook[k] = t + self.retry_relook_s
                out.append(Action("leave", k, reason="", relook_s=self.retry_relook_s, error=dec.failed[k], **common))
                continue
            v = dec.by_item.get(k)
            if v is None:
                continue
            if v["action"] == "leave":
                self.relook[k] = t + v["relook_s"]
                self.left[k] = {"at_s": round(t, 1), "relook_s": v["relook_s"], "reason": v["reason"][:200]}
                out.append(Action("leave", k, reason=v["reason"], relook_s=v["relook_s"], **common))
            else:
                out.append(Action(v["action"], k, reason=v["reason"], body={"note": v["reason"]}, **common))
        for p in dec.plays:
            if p["action"] == "adopt_play":
                item = f"incident:{p['incident']}" if p.get("incident") else "play:new"
                out.append(Action("adopt_play", item, reason=p["reason"], body=p["play"], handling_s=h, model=info))
            else:
                pid = p["play_id"]
                out.append(Action("lift_play", f"play:{pid}", reason=p["reason"], body={"play_id": pid},
                                  handling_s=h, model=info,
                                  dropped=None if pid in in_force else "the play was no longer in force"))
        return out

    # ---- what the model is shown ----

    def _get(self, path: str) -> Any:
        get: Callable[[str], tuple[int, Any]] | None = self.ctx.get("get")
        if get is None:
            return None
        try:
            st, body = get(path)
        except Exception as e:  # noqa: BLE001 (the picture is best effort; the items are not)
            return {"error": f"{path}: {e}"}
        return body if st == 200 else {"error": f"{path}: {st}"}

    def picture(self, inbox: dict, t: float) -> dict:
        ctx = self.ctx
        epoch = float(ctx.get("epoch") or 0.0)
        sc = ctx.get("scenario") or {}
        duration = sc.get("duration_s")
        pic: dict[str, Any] = {
            "scenario": {"title": sc.get("title"), "brief": brief_of(sc.get("brief"))},
            "time": {"now_s": round(t, 1),
                     "clock": dt.datetime.fromtimestamp(epoch + t, dt.timezone.utc).isoformat(timespec="seconds"),
                     "run_length_s": duration,
                     "left_s": None if duration is None else round(float(duration) - t, 1)},
        }
        fleet = self._get("/api/fleet")
        if isinstance(fleet, dict) and "bases" in fleet:
            pic["hubs"] = [{k: b.get(k) for k in ("id", "name", "vehicles", "counts", "here", "weather", "plays")}
                           for b in fleet.get("bases") or []]
            pic["fleet_counts"] = fleet.get("counts")
        elif fleet is not None:
            pic["hubs"] = fleet
        parcels = self._get("/api/parcels")
        if isinstance(parcels, dict) and "parcels" in parcels:
            now = parcels.get("elapsed_s", t)
            open_ = [p for p in parcels.get("parcels") or [] if p.get("state") not in ("delivered", "failed")]
            pic["parcels"] = {"counts": parcels.get("counts"),
                              "open_past_due": sum(1 for p in open_ if (p.get("due_s") or 1e18) < now),
                              "open_priority_3": sum(1 for p in open_ if (p.get("priority") or 0) >= 3)}
        pic["incidents"] = inbox.get("incidents") or []
        pic["recommended_plays"] = inbox.get("recommended_plays") or []
        pic["plays_in_force"] = inbox.get("plays") or []
        if self._play_policy is not None:
            pic["play_policy"] = self._play_policy
        alerts = [a for a in inbox.get("alerts") or [] if isinstance(a, dict)]
        kinds: dict[str, int] = {}
        for a in alerts:
            kinds[str(a.get("kind"))] = kinds.get(str(a.get("kind")), 0) + 1
        recent = sorted(alerts, key=lambda a: a.get("since_t") or 0, reverse=True)[:10]
        pic["alerts"] = {"open": len(alerts), "by_kind": kinds, "most_recent": recent}
        queued = inbox.get("queued") or []
        pic["queued"] = {"count": len(queued), "first": queued[:5]}
        if inbox.get("review"):
            pic["review"] = inbox.get("review")
        pic["inbox_counts"] = inbox.get("counts")
        pic["your_recent_actions"] = self.memory[-15:]
        return pic

    def prompt_doc(self, inbox: dict, t: float, shown: list[str], cards: dict[str, dict]) -> dict:
        epoch = float(self.ctx.get("epoch") or 0.0)
        items = []
        for k in shown:
            c = cards[k]
            d = deadline_s(c, epoch)
            it: dict[str, Any] = {"item": k, "first_seen_s": round(self.seen.get(k, t), 1),
                                  "deadline_s": None if d is None else round(d, 1),
                                  "deadline_in_s": None if d is None else round(d - t, 1),
                                  "at_deadline": at_deadline(c),
                                  "typed_reason_required": needs_typed_reason(c)}
            if k in self.left:
                it["you_left_it"] = self.left[k]
            it["card"] = c
            items.append(it)
        return {"now_s": round(t, 1), "answer_for": list(shown), "items": items, "picture": self.picture(inbox, t)}


def _rec_key(r: dict) -> str:
    return f"{r.get('incident')}|{r.get('kind')}|{r.get('t')}"


def _sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()
