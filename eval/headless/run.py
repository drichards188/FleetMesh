"""One headless episode of a delivery scenario under an operator arm, written to a run directory.

    python -m eval.headless.run harbour-city --arm approve-all --scale 0.25 --end-s 900
    python -m eval.headless.run harbour-city --arm ai --scale 0.25 --end-s 600 --model sonnet
    python -m eval.headless.run harbour-city --arm silent --set risk.marginal_from=0.85 --variant m85
    python -m eval.headless.run harbour-city --arm ai --officer ai --model sonnet --officer-model sonnet
    python -m eval.headless.run harbour-city --arm careful --officer fake --handling-s 30

The episode is crates/fleetmesh-headless (eval/headless/sim.py drives it): the bridge's own code,
stand-in vehicles, the link emulator and traffic in one process on a paused clock. The runner
steps it every `--step-s` simulated seconds (and at the instants the arm asks for), reads the
Inbox at each stop and hands it to the arm (eval/headless/arms.py; the model's arm is
eval/headless/operator_ai.py), applies what the arm returns through the bridge's operator API
under the arm's operator id (`op-script`, `op-ai`), samples the simulator's truth every 10
simulated seconds, and at the end calls `eval.measure.compute(run_dir)` when that package is
there.

The run directory (the measurement contract, section 3):

    run.json             what ran and how (written at the start, rewritten at the end; a failed
                         run has `ok: false` and its `error`; `water` says whether the episode
                         had the tide, current and depth, from what, or why not)
    audit.jsonl          the bridge's audit log
    truth.jsonl          one truth sample per line, every 10 simulated seconds
    decisions.jsonl      one line per action the arm took or tried
    inbox.jsonl          the person's Inbox at the operator's stops, a line each time it changed
                         (`inbox_snapshot`; eval/measure/flood.py reads it)
    sim.log              the episode's stdout and stderr
    measures.json        eval.measure's, when it is installed

and beside them `spec.json` (the episode spec), `policy.toml` (the modified policy, only with
`--set`), `model_calls.jsonl` and `model_prompts.jsonl` (the ai arm and the ai officer), the
officer's files (with `--officer`), `error.txt` (a failed run's traceback) and `work/` (the
episode's working directory).

`--officer ai|fake` puts the AI watch officer (or its deterministic stand-in) on watch beside
the operator arm, as agent `agent-watch` (eval/headless/officer.py, which also says how the two
share the simulated clock); run.json's `arm` is then the arm with the officer named
(`ai+officer`, `silent+fake-officer`), so the person alone and the person with the officer are
two groups of one batch. Its records: `officer.jsonl`, `officer_prompt.md`, its turns in
`model_calls.jsonl` (`"actor": "officer"`; the operator's lines say `"actor": "operator"`), and
`officer` and `officer_spend` in run.json.

As the console does, the arm's handling of each held order is posted to the bridge
(`POST /api/operator/view`: an `open` when it starts, a `decide` with the handling time charged
before an approval or rejection, a `close` when it leaves the order or the order went first), so
the audit log has `operator.view` events; `--no-views` turns that off. run.json's `views` counts
them.

`--set key.path=value` runs under a modified copy of the policy: the value is read as TOML (a
bare word that is not TOML is a string), the key must exist unless `--set-new`, the new value
must be of the old one's type, and the copy is checked to parse to exactly the original with
the overrides applied. The copy keeps the original's text and comments where the key can be
edited in place; otherwise it is the policy written out again from its parsed form.

The order window and the drain (METRICS.md section 2.9): the run takes orders until the
scenario's end (or `--end-s`; a scenario whose demand runs longer is stopped there, in a copy of
its files in the run directory's `scenario/`), then goes on with no new order, the person, the
officer and the world still running, until every order placed in the window is due:
`--drain-s`, or by default until the last miss time of an order placed in the window (its due
time, plus its commitment's `miss_after_s`: `last_miss_s`, read from the bridge's parcels when
orders stop, the same in every arm on a seed), at most the longest time from an order to its due
time that the scenario's demand and the price list give (`default_drain_s`). run.json says
`orders_until_s`, `drain_s` (as run, where it came from, and `drain_window_s`, the most it could
be) and `end_s` (the two together). `--drain-s 0` runs as before the drain;
the measures then score the run to its end only and say so. `ended_s` (2026-12-06) is where the
episode actually ended: `end_s` for a whole run; for one stopped early (a signal, a failure) the
last instant it reached, `ok` false and `stopped_early` naming both.

Seeds: `--seed N` goes to `FLEETMESH_SCENARIO_SEED` (the bridge: demand, observations) and to
`scripts/scenario_spec.py --seed` (the stand-ins and the link emulator); without it, the
scenario's own seed. A binary older than the seed override ignores the variable (run.json says
which seed was asked for; the audit log's run header, where the binary writes one, says which
one ran).

Two ways to grow the fleet, which compose: `--scale K` multiplies every unit's vehicles and the
demand's rate on the scenario's own hubs (`FLEETMESH_SCENARIO_SCALE`); `--sites N` copies the
scenario's drone hubs N times, each copy with the scale-1 fleet, stands, pads, packs and demand of
the hub it copies at its own place in the area (eval/headless/sites.py says where and how). With
N above 1 the scenario the run reads is written into the run directory's `scenario/` (its
`sites.json` says what was placed), the bridge and the stand-ins read it there, and run.json says
`sites`, `scenario_dir` and the hubs placed; `sites` is 1 otherwise. The scenario's set pieces
(its events) and other traffic are not copied: they happen at the first site only, and run.json's
`sites_not_copied` says so, so a copy's quiet is not read as the place's.
"""

from __future__ import annotations

import argparse
import copy
import datetime as dt
import hashlib
import json
import math
import os
import shutil
import re
import signal
import subprocess
import sys
import time
import tomllib
import threading
import traceback
import dataclasses
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import REPO
from .arms import (ARMS, Action, Arm, hold_codes, intent_id, make_arm, matrix_cell, parcel_of, parse_force, request_of,
                   risk_class, view_body)
from .officer import (OFFICERS, WINDOW_S, Budgets, OfficerConfig, base_kind, label, make_officer, make_team,
                      wakes_per_hour)
from .sim import BINARY, Sim

TRUTH_EVERY_S = 10.0
PY = REPO / ".venv" / "bin" / "python"
SCENARIOS = REPO / "sim" / "scenarios"
LAND_WATER_GRID = REPO / "sim" / "terrain" / "golden-gate.water.grid.gz"
# port blocks, below the ephemeral range (CLAUDE.md). In a headless episode they are labels only:
# its links are in memory, its stand-ins share one idle socket the OS picks, it has no HTTP
# listener; three episodes run at once on one block gave identical logs (2026-12-04). So a batch
# may run more episodes at once than there are blocks: they share the labels.
PORT_SLOTS = 9


class Stopped(BaseException):
    """The run was stopped from outside (SIGTERM: the batch's Ctrl-C, `kill`). A BaseException, so
    no `except Exception` on the way swallows it; `run_episode` writes it down as the run's error,
    stops the episode and the officer, and keeps the partial log (2026-12-05: an eight-site run
    killed with a plain SIGTERM left run.json at "running", which the batch reported as its
    failure, and left nothing to say it had been stopped)."""


def _stop_on_term(signum: int, _frame: Any) -> None:
    raise Stopped(f"stopped by {signal.Signals(signum).name}")


# a served run's end (the menu's End sends a SIGTERM): noted here and taken up between two of the
# driver's requests (eval/headless/pace.py), so the episode closes its log as a whole run does
_ended = threading.Event()


def _end_served(_signum: int, _frame: Any) -> None:
    _ended.set()


def _raise_if_ended() -> None:
    if _ended.is_set():
        raise Stopped("ended")


# ---- policy overrides -------------------------------------------------------------------------

class PolicyOverrideError(ValueError):
    pass


_BARE = re.compile(r"^[A-Za-z0-9_-]+$")


def parse_value(text: str) -> Any:
    """A `--set` value: TOML (`0.85`, `true`, `"x"`, `["A", "B"]`, `{ a = 1 }`), or else the bare
    text as a string (`ask_safe`)."""
    try:
        return tomllib.loads(f"v = {text}")["v"]
    except tomllib.TOMLDecodeError:
        return text


def parse_overrides(pairs: list[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for p in pairs or []:
        if "=" not in p:
            raise PolicyOverrideError(f"--set {p!r}: key.path=value")
        k, v = p.split("=", 1)
        k = k.strip()
        if not k or any(not part for part in k.split(".")):
            raise PolicyOverrideError(f"--set {p!r}: an empty key")
        out[k] = parse_value(v.strip())
    return out


def toml_key(k: str) -> str:
    return k if _BARE.match(k) else json.dumps(k)


def dump_value(v: Any) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        if math.isnan(v):
            return "nan"
        if math.isinf(v):
            return "inf" if v > 0 else "-inf"
        return repr(v)
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False)
    if isinstance(v, (dt.datetime, dt.date, dt.time)):
        return v.isoformat()
    if isinstance(v, list):
        return "[" + ", ".join(dump_value(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{ " + ", ".join(f"{toml_key(k)} = {dump_value(x)}" for k, x in v.items()) + " }" if v else "{}"
    raise PolicyOverrideError(f"cannot write {v!r} as TOML")


def _is_aot(v: Any) -> bool:
    return isinstance(v, list) and bool(v) and all(isinstance(x, dict) for x in v)


def dumps_toml(data: dict) -> str:
    """A parsed TOML document written out again (comments are lost; the meaning is kept)."""
    lines: list[str] = []

    def table(d: dict, path: list[str]) -> None:
        for k, v in d.items():
            if not isinstance(v, dict) and not _is_aot(v):
                lines.append(f"{toml_key(k)} = {dump_value(v)}")
        for k, v in d.items():
            p = path + [k]
            name = ".".join(toml_key(x) for x in p)
            if isinstance(v, dict):
                lines.extend(["", f"[{name}]"])
                table(v, p)
            elif _is_aot(v):
                for el in v:
                    lines.extend(["", f"[[{name}]]"])
                    table(el, p)

    table(data, [])
    return "\n".join(lines).lstrip("\n") + "\n"


def _kind(v: Any) -> str:
    if isinstance(v, bool):
        return "a boolean"
    if isinstance(v, (int, float)):
        return "a number"
    if isinstance(v, str):
        return "a string"
    if isinstance(v, list):
        return "an array"
    if isinstance(v, dict):
        return "a table"
    return type(v).__name__


def _coerce(key: str, old: Any, new: Any) -> Any:
    if _kind(old) != _kind(new):
        raise PolicyOverrideError(f"{key} is {_kind(old)} ({old!r}); {new!r} is {_kind(new)}")
    if isinstance(old, float) and isinstance(new, int) and not isinstance(new, bool):
        return float(new)
    if isinstance(old, int) and not isinstance(old, bool) and isinstance(new, float):
        if not new.is_integer():
            raise PolicyOverrideError(f"{key} is a whole number ({old!r}); {new!r} is not")
        return int(new)
    return new


def set_path(data: dict, key: str, value: Any, allow_new: bool = False) -> None:
    """Set `key` (dotted; a number indexes an array) in `data`, in place."""
    parts = key.split(".")
    cur: Any = data
    for i, p in enumerate(parts):
        last = i == len(parts) - 1
        where = ".".join(parts[: i + 1])
        if isinstance(cur, list):
            try:
                idx = int(p)
                cur[idx]
            except (ValueError, IndexError):
                raise PolicyOverrideError(f"{where}: {p!r} is not an index of the array at "
                                          f"{'.'.join(parts[:i]) or 'the top'}") from None
            if last:
                cur[idx] = _coerce(key, cur[idx], value)
                return
            cur = cur[idx]
        elif isinstance(cur, dict):
            if p not in cur:
                if not allow_new:
                    raise PolicyOverrideError(f"the policy has no {where} (to add a key, use --set-new)")
                if last:
                    cur[p] = value
                    return
                cur[p] = {}
            elif last:
                cur[p] = _coerce(key, cur[p], value)
                return
            cur = cur[p]
        else:
            raise PolicyOverrideError(f"{'.'.join(parts[:i])} is a value, not a table")


_HEADER = re.compile(r"^\s*(\[\[|\[)\s*([A-Za-z0-9_.\- ]+?)\s*(\]\]|\])\s*(?:#.*)?$")


def _escaped(text: str, k: int) -> bool:
    n = 0
    while k - 1 - n >= 0 and text[k - 1 - n] == "\\":
        n += 1
    return n % 2 == 1


def _skip_string(text: str, i: int) -> tuple[int, int]:
    """At a string's opening quote: (the index after it closes, the newlines inside)."""
    n = len(text)
    for q in ('"""', "'''"):
        if text.startswith(q, i):
            j = i + 3
            while True:
                k = text.find(q, j)
                if k < 0:
                    return n, text.count("\n", i)
                if q == '"""' and _escaped(text, k):
                    j = k + 1
                    continue
                while text.startswith(q[0], k + 3):  # up to two quotes may close the content
                    k += 1
                return k + 3, text.count("\n", i, k)
    q = text[i]
    j = i + 1
    while j < n and text[j] != "\n":
        if q == '"' and text[j] == "\\":
            j += 2
            continue
        if text[j] == q:
            return j + 1, 0
        j += 1
    return j, 0


def _toplevel_lines(text: str) -> list[bool]:
    """For each line, whether it starts outside any array, inline table or multi-line string."""
    top = [True]
    depth = 0
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in "\"'":
            j, nl = _skip_string(text, i)
            top.extend([False] * nl)
            i = j
            continue
        if c == "#":
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if c == "\n":
            top.append(depth == 0)
        elif c in "[{":
            depth += 1
        elif c in "]}":
            depth = max(0, depth - 1)
        i += 1
    return top


def _value_end(text: str, i: int) -> int:
    """From a value's first character: the index just after it (comments and trailing space
    excluded)."""
    depth = 0
    n = len(text)
    end = i
    while i < n:
        c = text[i]
        if c in "\"'":
            i, _ = _skip_string(text, i)
            end = i
            continue
        if c == "#":
            if depth == 0:
                break
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if c == "\n" and depth == 0:
            break
        if c in "[{":
            depth += 1
        elif c in "]}":
            depth -= 1
        i += 1
        if not c.isspace():
            end = i
    return end


def _text_set(text: str, key: str, value: Any, allow_new: bool) -> str | None:
    """`key` set to `value` in the TOML text itself, comments kept; None where this simple editor
    cannot place it (the caller writes the document out again instead)."""
    parts = key.split(".")
    lines = text.split("\n")
    top = _toplevel_lines(text)
    offsets = [0]
    for line in lines[:-1]:
        offsets.append(offsets[-1] + len(line) + 1)
    headers: list[tuple[int, tuple[str, ...]]] = []  # (line, canonical path)
    aot_count: dict[tuple[str, ...], int] = {}
    aot_names: set[tuple[str, ...]] = set()
    for li, line in enumerate(lines):
        if li < len(top) and top[li]:
            m = _HEADER.match(line)
            if not m or (m.group(1) == "[[") != (m.group(3) == "]]"):
                continue
            path = tuple(p.strip() for p in m.group(2).split("."))
            if m.group(1) == "[[":
                idx = aot_count.get(path, 0)
                aot_count[path] = idx + 1
                aot_names.add(path)
                headers.append((li, path + (str(idx),)))
            else:
                if any(path[:j] in aot_names for j in range(1, len(path))):
                    return None  # a sub-table of an array of tables: not placed here
                headers.append((li, path))
    sections = [(-1, ())] + headers
    best = None
    for si, (li, path) in enumerate(sections):
        if len(path) < len(parts) and tuple(parts[: len(path)]) == path:
            if best is None or len(path) > len(sections[best][1]):
                best = si
    if best is None:
        return None
    hline, hpath = sections[best]
    end_line = sections[best + 1][0] if best + 1 < len(sections) else len(lines)
    rest = parts[len(hpath):]
    pat = re.compile(r"^\s*" + r"\s*\.\s*".join(re.escape(p) for p in rest) + r"\s*=")
    for li in range(hline + 1, end_line):
        if li < len(top) and top[li]:
            m = pat.match(lines[li])
            if m:
                start = offsets[li] + m.end()
                while start < len(text) and text[start] in " \t":
                    start += 1
                stop = _value_end(text, start)
                return text[:start] + dump_value(value) + text[stop:]
    if not allow_new:
        return None
    new_line = f"{'.'.join(toml_key(p) for p in rest)} = {dump_value(value)}"
    if best == 0:
        at = headers[0][0] if headers else len(lines)
        return "\n".join(lines[:at] + [new_line] + lines[at:])
    return "\n".join(lines[: hline + 1] + [new_line] + lines[hline + 1:])


def apply_overrides(text: str, overrides: dict[str, Any], allow_new: bool = False) -> tuple[str, dict, str]:
    """The policy text with `overrides` set, checked to parse to the original with them applied.
    Returns (text, the parsed result, how: "edited" or "rewritten")."""
    data = tomllib.loads(text)
    expected = copy.deepcopy(data)
    for k, v in overrides.items():
        set_path(expected, k, v, allow_new)
    out: str | None = text
    for k in overrides:
        # the value as coerced (an integer given for a float is written as a float)
        cur: Any = expected
        for p in k.split("."):
            cur = cur[int(p)] if isinstance(cur, list) else cur[p]
        out = _text_set(out, k, cur, allow_new) if out is not None else None
    how = "edited"
    if out is not None:
        try:
            if tomllib.loads(out) != expected:
                out = None
        except tomllib.TOMLDecodeError:
            out = None
    if out is None:
        how = "rewritten"
        out = dumps_toml(expected)
        if tomllib.loads(out) != expected:
            raise PolicyOverrideError("the modified policy does not read back as written (a TOML writer gap)")
    return out, expected, how


# ---- the scenario, the episode's spec and environment ------------------------------------------

def scenario_info(name: str) -> dict:
    d = SCENARIOS / name
    path = d / "scenario.toml"
    if not path.exists():
        known = ", ".join(sorted(p.name for p in SCENARIOS.iterdir() if (p / "scenario.toml").exists()))
        raise ValueError(f"no scenario {name!r} (sim/scenarios: {known})")
    sc = tomllib.loads(path.read_text())
    at = dt.datetime.fromisoformat(sc["at"].replace("Z", "+00:00"))
    # the domain rule's land and water: the scenario's own grid ([terrain] land_water), else the Golden Gate's
    lw = (sc.get("terrain") or {}).get("land_water")
    return {"name": name, "dir": d, "title": sc.get("title"), "brief": sc.get("brief"),
            "land_water": REPO / lw if lw else LAND_WATER_GRID,
            "roads": (sc.get("terrain") or {}).get("roads"),
            "head_start_s": sc.get("head_start_s"),
            "seed": int(sc.get("seed", 1)), "duration_s": float(sc.get("duration_s", 3600)),
            "areas": sc.get("areas", "areas"), "policy": sc.get("policy", "sim/policy.toml"),
            "epoch": at.timestamp(), "at": sc["at"]}


WORLD_HAZARDS = REPO / "sim" / "world-hazards.toml"
# a hazard's `basis` whose rate is no published count: every report says "an assumed rate"
ASSUMED_BASIS = ("assumed", "judgement")


def world_hazards(name: str | None = None) -> tuple[list[dict], str]:
    """The world's own hazards every scenario runs under (sim/world-hazards.toml, read by the
    stand-ins; `FLEETMESH_WORLD_HAZARDS` names another file, or `off`), and where they came from."""
    if name is not None and str(name).strip().lower() == "off":
        return [], "off (FLEETMESH_WORLD_HAZARDS=off)"
    path = Path(name) if name else WORLD_HAZARDS
    if not path.is_absolute():
        path = REPO / path
    try:
        # (its [recovery] is the stand-ins' own: how long a crew takes to bring back an aircraft
        # that landed away, which the measures' cost list states beside it)
        return list(tomllib.loads(path.read_text()).get("hazard") or []), str(path.relative_to(REPO) if path.is_relative_to(REPO) else path)
    except FileNotFoundError:
        return [], f"{path.name}: none"
    except (OSError, tomllib.TOMLDecodeError) as e:
        return [], f"{path.name}: {type(e).__name__}: {e}"


def disruption_regime(scenario_dir: Path, world: str | None = None) -> dict:
    """What a scenario's events file and the world's hazards (sim/world-hazards.toml, a scenario's
    [[hazard]] of the same id replacing one of them, `rate = 0` turning it off) put on the world
    (docs/design/disruptions.md section 3), for run.json: each background hazard with its rate,
    what it is per, its basis (measured, derived, assumed, judgement), the range a sweep can run
    (`rate_low`, `rate_high`), the conditions it bites in (`when`), its source and confidence, and
    its compression (`compress`: drawn at that many times the real rate, or an assumed one, said in
    every report); the placed faults, the obstacles and the scripted set pieces. The draws
    themselves are in the audit log (`delivery.event` kind `disruption`), never here."""
    try:
        sc = tomllib.loads((scenario_dir / "scenario.toml").read_text())
        ev = tomllib.loads((scenario_dir / sc.get("events", "events.toml")).read_text())
    except (OSError, tomllib.TOMLDecodeError) as e:
        return {"error": f"{type(e).__name__}: {e}"}
    keys = ("vehicle", "link", "gnss", "delivery", "hub", "restriction", "weather")

    def effect(t: dict) -> str | None:
        return next((f"{k} = {v}" for k, v in (t.get("effect") or {}).items() if k in keys), None)

    def hazard(h: dict, where: str) -> dict:
        basis = h.get("basis")
        return {"id": h.get("id"), "type": h.get("type"), "from": where, "per": h.get("per"), "rate": h.get("rate"),
                "rate_low": h.get("rate_low"), "rate_high": h.get("rate_high"), "flight_s": h.get("flight_s"),
                "when": h.get("when"), "basis": basis,
                "rate_is": "an assumed rate" if basis in ASSUMED_BASIS else None,
                "compress": float(h.get("compress", 1)), "platforms": h.get("platforms"), "effect": effect(h),
                "source": h.get("source"), "confidence": h.get("confidence"),
                # 2026-12-08: priced by its exposure, never drawn (hazard.rs `draw = false`)
                **({"draw": False} if h.get("draw") is False else {})}

    world, world_from = world_hazards(world)
    own = {h.get("id") for h in ev.get("hazard") or []}
    hazards = [hazard(h, "scenario") for h in ev.get("hazard") or []]
    hazards += [hazard(h, "world") for h in world if h.get("id") not in own]
    hazards = [h for h in hazards if not (isinstance(h["rate"], (int, float)) and h["rate"] == 0)]
    faults = [{"id": f.get("id"), "type": f.get("type"), "at_s": f.get("at_s"), "cause": f.get("cause"),
               "uids": f.get("uids"), "hub": f.get("hub"), "parcel": f.get("parcel"), "effect": effect(f),
               # a property of a release or a batch: every vehicle carrying it (hazard.rs Tags)
               **{k: f[k] for k in ("release", "batch", "pack_batch", "spacing_s", "duration_s", "restore_est_s")
                  if f.get(k) is not None}}
              for f in ev.get("fault") or []]
    compressed = [h for h in hazards if h["compress"] != 1.0]
    # the run's disruption by type, for the page for experts' sections (eval/measure/expert.py):
    # its placed faults, an obstacle, a set piece that names its cause; else what it draws
    def set_piece(e: dict) -> str:
        g = (e.get("gnss") or {}).get("effect")
        return {"jam": "gnss_jam", "spoof": "gnss_spoof", "degrade": "gnss_degraded"}.get(g) or (
            "link_cut" if e.get("cut") else "link_degraded")
    placed = sorted({str(f.get("type") or (f.get("effect") or "unknown")) for f in faults}
                    | ({"obstacle_strike"} if ev.get("obstacle") else set())
                    | {set_piece(e) for e in ev.get("event") or [] if e.get("cause")})
    drawn = [h for h in hazards if h["from"] == "scenario"]
    kind = ("+".join(placed) if placed else
            "drawn: " + ", ".join(f"{h['type'] or h['id']}" + (f" x{h['compress']:g}" if h["compress"] != 1.0 else "")
                                  for h in drawn) if drawn else None)
    from .draw import truth_of
    day = truth_of(scenario_dir)
    if day:
        # one type for every day a generator draws: the reports group its seeds together
        kind = f"generated: {day.get('generator') or 'a drawn day'}"
    return {
        "type": kind,
        "generated": bool(day),
        "hazards": hazards,
        "world_hazards": world_from,
        # said in every report: a hazard whose rate no published count gives
        "assumed_rates": [f"{h['id']} ({h['basis']})" for h in hazards if h["rate_is"]],
        "faults": faults,
        "obstacles": [{"id": o.get("id"), "top_m": o.get("top_m"), "from_s": o.get("from_s")} for o in ev.get("obstacle") or []],
        "set_pieces": len(ev.get("event") or []) + len(ev.get("dropzone_event") or []),
        # said in every report: a compressed hazard raises the prevalence of trouble
        "compression": [f"{h['id']} drawn at {h['compress']:g} times "
                        f"{'an assumed' if h['rate_is'] else 'the real'} rate" for h in compressed],
        "regime": ("a generated day: a design mix of trouble, not its real prevalence" if day else
                   "background hazards at real rates" if hazards and not compressed else
                   "background hazards, some compressed" if compressed else
                   "placed faults only" if faults or ev.get("obstacle") else "set pieces only"),
    }


# the price list the bridge reads (its classes' due times apply to a parcel its scenario gives none)
PRICES = REPO / "sim" / "prices.toml"
# a parcel's class from its priority when its scenario names none (sim/prices.toml's header)
PRIORITY_CLASS = ("standard", "standard", "urgent", "medical_emergency")


def _dispatch_file(scenario_dir: Path) -> Path:
    sc = tomllib.loads((Path(scenario_dir) / "scenario.toml").read_text())
    return Path(scenario_dir) / (sc.get("dispatch") or "dispatch.toml")


def due_windows(scenario_dir: Path, prices_path: Path = PRICES) -> list[tuple[float, str]]:
    """Every time from an order to its due time the scenario's demand can give (the bridge's rule,
    crates/fleetmesh-bridge delivery_rt.rs: a named due time, else its class's in the price list),
    each with what gives it: `[demand]` due_s (else its classes' by `priority_mix` or `service`),
    each `due_by_hub`, each commitment's due_s, each fixed `[[parcel]]`'s."""
    d = tomllib.loads(_dispatch_file(scenario_dir).read_text())
    try:
        classes = tomllib.loads(Path(prices_path).read_text()).get("last_mile") or {}
    except (OSError, tomllib.TOMLDecodeError):
        classes = {}

    def class_due(service: Any, priority: Any) -> tuple[float, str] | None:
        p = int(priority) if isinstance(priority, (int, float)) and not isinstance(priority, bool) else 1
        name = str(service) if service else PRIORITY_CLASS[min(3, max(0, p))]
        due = (classes.get(name) or {}).get("due_s")
        return (float(due), f"the price list's {name} due_s") if isinstance(due, (int, float)) else None

    out: list[tuple[float, str]] = []
    dm = d.get("demand")
    if isinstance(dm, dict):
        if isinstance(dm.get("due_s"), (int, float)):
            out.append((float(dm["due_s"]), "[demand] due_s"))
        else:
            mix = dm.get("priority_mix") or [0.1, 0.6, 0.25, 0.05]
            for p, w in enumerate(mix):
                got = class_due(dm.get("service"), p) if w and w > 0 else None
                if got:
                    out.append(got)
        for hub, s in (dm.get("due_by_hub") or {}).items():
            out.append((float(s), f"[demand] due_by_hub {hub}"))
        for name, c in (dm.get("commitments") or {}).items():
            if isinstance(c, dict) and isinstance(c.get("due_s"), (int, float)):
                out.append((float(c["due_s"]), f"[demand.commitments] {name}"))
    for p in d.get("parcel") or []:
        if isinstance(p.get("due_s"), (int, float)):
            out.append((float(p["due_s"]), f"[[parcel]] {p.get('id')}"))
        else:
            got = class_due(p.get("service"), p.get("priority", 1))
            if got:
                out.append(got)
    return out


def default_drain_s(scenario_dir: Path, step_s: float = 5.0) -> tuple[float, str]:
    """The drain after orders stop (METRICS.md section 2.9): the longest time from an order to its
    due time (`due_windows`), up to the stepping grid, so every order placed before the stop is due
    by the run's end. (0, why) for a scenario with no demand to drain."""
    ws = due_windows(scenario_dir)
    if not ws:
        return 0.0, "no due time in the scenario's demand"
    s, what = max(ws)
    return math.ceil(s / step_s - 1e-9) * step_s, f"the longest due window, {s:g} s ({what})"


def last_miss_s(parcels: Any, until_s: float) -> float | None:
    """The last miss time of an order placed by `until_s` (the bridge's `GET /api/parcels`): each
    one's due time, plus its commitment's `miss_after_s` where it gives one. At it every order of
    the window has resolved (delivered, failed, or past its miss time). It reads the demand alone,
    so it is the same in every arm on a seed. None when an order of the window has no due time."""
    last = until_s
    for p in (parcels or {}).get("parcels") or []:
        ready = p.get("ready_s")
        if not isinstance(ready, (int, float)) or ready > until_s + 1e-6:
            continue
        job = p.get("job") if isinstance(p.get("job"), dict) else {}
        due = job.get("due_s", p.get("due_s"))
        if not isinstance(due, (int, float)):
            return None
        after = job.get("miss_after_s")
        last = max(last, float(due) + (float(after) if isinstance(after, (int, float)) else 0.0))
    return last


def orders_end_s(scenario_dir: Path, duration_s: float) -> float:
    """When the scenario's own demand stops drawing orders: `[demand] until_s`, else its duration."""
    dm = tomllib.loads(_dispatch_file(scenario_dir).read_text()).get("demand")
    if isinstance(dm, dict) and isinstance(dm.get("until_s"), (int, float)):
        return float(dm["until_s"])
    return float(duration_s)


def stop_orders_at(src_dir: Path, out: Path, until_s: float, copied: bool) -> None:
    """The scenario with its demand stopping at `until_s` (`[demand] until_s`), so the bridge takes
    no order after the run's order window: the copy already in `out` (more sites) edited in place,
    else a copy of the scenario's own files written there, every file it names but the dispatch
    file read from where it is (absolute paths)."""
    out = Path(out)
    if not copied:
        out.mkdir(parents=True, exist_ok=True)
        text = (Path(src_dir) / "scenario.toml").read_text()
        sc = tomllib.loads(text)
        sets: dict[str, Any] = {}
        for key, default in (("fleet", "fleet.toml"), ("events", "events.toml"), ("traffic", "traffic.toml"),
                             ("areas", "areas"), ("reference", "reference.toml")):
            name = sc.get(key) or default
            if (Path(src_dir) / name).exists():
                sets[key] = str((Path(src_dir) / name).resolve())
        sets["dispatch"] = "dispatch.toml"
        new, _, _ = apply_overrides(text, sets, allow_new=True)
        (out / "scenario.toml").write_text(new)
        # the measures read the reference beside the scenario file (eval/measure/scenario.py)
        ref = Path(src_dir) / (sc.get("reference") or "reference.toml")
        if ref.exists():
            shutil.copyfile(ref, out / "reference.toml")
        disp = (Path(src_dir) / (sc.get("dispatch") or "dispatch.toml")).read_text()
        target = out / "dispatch.toml"
    else:
        target = _dispatch_file(out)
        disp = target.read_text()
    if isinstance(tomllib.loads(disp).get("demand"), dict):
        disp, _, _ = apply_overrides(disp, {"demand.until_s": float(until_s)}, allow_new=True)
    target.write_text(disp)


def port_block(slot: int) -> dict:
    slot = int(slot) % PORT_SLOTS
    vehicle = 20000 + 2000 * slot
    return {"slot": slot, "http_port": 18000 + slot, "vehicle_base": vehicle, "bridge_base": vehicle + 1000}


def sha256_file(path: Path) -> str | None:
    try:
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()
    except OSError:
        return None


def git_state() -> str | None:
    try:
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=REPO, capture_output=True, text=True,
                              timeout=10).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain"], cwd=REPO, capture_output=True, text=True,
                               timeout=20).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return None
    return (head + ("+dirty" if dirty else "")) or None


def rel(p: Path) -> str:
    try:
        return str(Path(p).resolve().relative_to(REPO))
    except ValueError:
        return str(p)


def resolve_binary(given: str | None) -> Path:
    return Path(given or os.environ.get("FLEETMESH_HEADLESS_BIN") or BINARY)


# ---- the run ----------------------------------------------------------------------------------

@dataclass
class RunConfig:
    scenario: str
    arm: str
    out: Path
    seed: int | None = None
    scale: float = 1.0
    # the scenario's drone hubs copied this many times (eval/headless/sites.py); 1: as written
    sites: int = 1
    policy: str | None = None
    sets: dict[str, Any] = field(default_factory=dict)
    set_new: bool = False
    env: dict[str, str] = field(default_factory=dict)
    end_s: float | None = None
    # after the order window (the scenario's end, or `end_s`) the run goes on, taking no new order,
    # until every order placed in it is due: None derives it from the demand and the price list
    # (`default_drain_s`), 0 ends the run with the window (scored as before, flagged)
    drain_s: float | None = None
    step_s: float = 5.0
    handling_s: float = 10.0
    clock: str = "charged"
    variant: str = "base"
    # bd fleetmesh-ivb.15: the tide, current and depth from the scenario's tidewater data (auto) or
    # still water (off), as scripts/scenario_spec.py --water
    water: str = "auto"
    port_slot: int | None = None
    binary: str | None = None
    measure: bool = True
    # the ai arm
    backend: str = "claude"
    model: str = "sonnet"
    effort: str | None = "medium"
    max_calls: int = 300
    max_tokens: int = 4_000_000
    max_usd: float | None = None
    batch_max: int = 20
    call_timeout_s: float = 240.0
    allow_other_auth: bool = False
    keep_prompts: bool = True
    quiet: bool = False
    # a batch's preflight of the model CLI (a JSON file): this run checks the CLI's version and
    # login but makes no model call of its own to check it
    preflight_from: str | None = None
    # rules 37: one officer per watch under the area officer (`site`, `hub`; `none`: one officer)
    officer_watches: str = "none"
    # the careful arm's rule table (default eval/headless/careful.toml)
    careful_table: str | None = None
    # the table arms' person (eval/headless/person.py): fitted to published figures, or as scripted
    person: str = "fitted"
    person_sets: dict[str, Any] = field(default_factory=dict)
    # post the console's view events for each held order the arm handles
    views: bool = True
    # the watch officer (eval/headless/officer.py)
    officer: str = "none"
    officer_model: str = "sonnet"
    officer_effort: str = "medium"
    officer_strong_model: str | None = None
    officer_escalation: bool = True
    officer_poll_s: float = 2.0
    # None: by the run's sites and length (`officer_max_wakes`)
    officer_max_wakes: int | None = None
    # None: by the run's sites (`officer_wakes_per_hour`)
    officer_max_wakes_per_hour: int | None = None
    # None: by the run's sites (`officer_max_tokens`)
    officer_max_tokens: int | None = None
    officer_max_usd: float | None = None
    officer_turn_timeout_s: float = 900.0
    # its triage batches and its standing verdict on an alert that comes back (2026-12-05)
    # None: the run's policy's [officer.wake] (rules 28), else the driver's own (agents/watch/wake.py)
    officer_triage_batch_s: float | None = None
    officer_triage_batch_alert_s: float | None = None
    officer_triage_lead_s: float | None = None
    officer_repeat_window_s: float = WINDOW_S
    officer_heartbeat_s: float = OfficerConfig.heartbeat_s
    # the what-if (eval/headless/whatif.py): decisions forced (`<point>` -> option), and the officer
    # of a run that was, served again: its first `replay_calls` calls and none from `replay_until_s`,
    # where the fake officer takes the watch
    force: dict[str, str] = field(default_factory=dict)
    replay_from: str | None = None
    replay_calls: int | None = None
    replay_until_s: float | None = None
    # a served run (eval/headless/pace.py): the simulator answers the console on this port, the
    # clock paced against the wall clock at `rate` between the items that need the person
    serve: int | None = None
    rate: float = 1.0

    def as_config(self) -> dict:
        """What a run of the same configuration is made from again (run.json `config`): every
        field but where it was written and how it was run here."""
        d = dataclasses.asdict(self)
        for k in ("out", "port_slot", "quiet", "preflight_from", "binary"):
            d.pop(k, None)
        return d

    @property
    def label(self) -> str:
        """The run's group: the arm, with the officer named when there is one."""
        return label(self.arm, self.officer)

    def officer_config(self, run_s: float = 3600.0, sites: int | None = None) -> OfficerConfig:
        """The officer's configuration for a run of `run_s` simulated seconds (its order window and
        drain): its budgets by the run's sites and length where not given (`sites`: the sites this
        officer covers, a watch's officer one)."""
        sites = self.sites if sites is None else sites
        per_hour = (self.officer_max_wakes_per_hour if self.officer_max_wakes_per_hour is not None
                    else officer_wakes_per_hour(sites, Budgets.triage_batch_s if self.officer_triage_batch_s is None
                                                       else self.officer_triage_batch_s))
        return OfficerConfig(kind=self.officer, backend="claude", model=self.officer_model, effort=self.officer_effort,
                             strong_model=self.officer_strong_model, escalation=self.officer_escalation,
                             poll_s=self.officer_poll_s,
                             max_wakes=(self.officer_max_wakes if self.officer_max_wakes is not None
                                        else officer_max_wakes(per_hour, run_s)),
                             max_wakes_per_hour=per_hour,
                             max_tokens=(self.officer_max_tokens if self.officer_max_tokens is not None
                                         else officer_max_tokens(sites, run_s)),
                             max_usd=self.officer_max_usd,
                             turn_timeout_s=self.officer_turn_timeout_s, allow_other_auth=self.allow_other_auth,
                             triage_batch_s=self.officer_triage_batch_s,
                             triage_batch_alert_s=self.officer_triage_batch_alert_s,
                             triage_lead_s=self.officer_triage_lead_s, repeat_window_s=self.officer_repeat_window_s,
                             heartbeat_s=self.officer_heartbeat_s)


def officer_wakes_per_hour(sites: int, triage_batch_s: float) -> int:
    """The officer's hourly wake budget for a run of `sites`: the live driver's own rule
    (agents/watch/wake.py `wakes_per_hour`), so both drivers wake alike at one site."""
    return wakes_per_hour(sites, triage_batch_s)


# the officer's token budget for a one-site run (the CLI's count, cache reads included)
OFFICER_TOKENS_PER_SITE = 40_000_000


def officer_max_tokens(sites: int, run_s: float = 3600.0) -> int:
    """The officer's token budget for a run of `sites` and `run_s` simulated seconds (2026-12-05):
    40 million a site an hour, the hours rounded up (a run's order window and its drain). Each wake
    reads an update and the items it lists, both of which grow with the sites; a one-site
    harbour-city hour used about 25 million, and both four-site AI runs of the expert demo ran out
    of a flat 40 million before their hour was out (at 3,317 s and 3,547 s), after which every item
    reached the person untriaged. A run whose officer goes off watch before its end is flagged by
    the measures and left out of group means. A run's spend is still capped by `--officer-max-usd`."""
    return OFFICER_TOKENS_PER_SITE * max(1, sites) * max(1, math.ceil(run_s / 3600.0 - 1e-9))


def officer_max_wakes(per_hour: int, run_s: float = 3600.0) -> int:
    """The officer's wakes for the whole run: its hourly budget for every hour the run lasts (its
    drain included), and never fewer than the live driver's own 400."""
    return max(Budgets.max_wakes, per_hour * max(1, math.ceil(run_s / 3600.0 - 1e-9)))


def _now_rfc3339() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


def _next_grid(t: float, step: float) -> float:
    return (math.floor(t / step + 1e-9) + 1) * step


def _write_json(path: Path, obj: Any) -> None:
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, default=str) + "\n")
    os.replace(tmp, path)


def decision_record(a: Action, t: float, status: int | None, answer: Any, operator: str | None,
                    retried_with_note: bool = False) -> dict:
    card = a.card or {}
    rec: dict[str, Any] = {
        "t_s": round(t, 3), "seen_s": None if a.seen_s is None else round(a.seen_s, 3),
        "item": a.item, "kind": card.get("kind"), "codes": hold_codes(card), "parcel": parcel_of(card),
        "uids": card.get("uids"), "risk_class": risk_class(card), "cell": matrix_cell(card),
        "action": a.action, "reason": a.reason, "status": status,
        "handling_s": round(a.handling_s, 3), "model": a.model, "operator": operator,
    }
    if a.relook_s is not None:
        rec["relook_s"] = a.relook_s
    if a.body is not None and a.action in ("adopt_play", "lift_play", "approve", "reject"):
        rec["request"] = a.body
    if a.dropped:
        rec["dropped"] = a.dropped
    if a.error:
        rec["error"] = a.error
    if retried_with_note:
        rec["retried_with_note"] = True
    if status is not None:
        if 200 <= status < 300:
            if isinstance(answer, dict) and isinstance(answer.get("intent"), dict):
                rec["answer"] = {"dispatched": answer.get("dispatched"), "state": answer["intent"].get("state")}
            elif a.action in ("adopt_play", "lift_play"):
                rec["answer"] = answer
        else:
            # the refusal's words; the intent it may carry is the card again, as it ended
            rec["answer"] = ({k: v for k, v in answer.items() if k != "intent"} if isinstance(answer, dict)
                             else answer)
            if isinstance(answer, dict) and isinstance(answer.get("intent"), dict):
                rec["answer"]["state"] = answer["intent"].get("state")
    rec.update(a.extra)
    rec["card"] = a.card
    return rec


def inbox_snapshot(inbox: dict, with_officer: list[str] | None) -> dict:
    """What the person's Inbox shows at a stop, as `inbox.jsonl` keeps it (eval/measure/flood.py):
    each held order (`[id, triage stage]`), each alert (`[id, kind, severity, folded_into, triage
    stage, acked]`; `acked` from 2026-12-06), each incident (`[id, family, hub, the person's items, held, alerts, with the officer,
    settled]`), the incidents the officer recommends a play for, the plays in force, the review's
    count, and the keys the officer holds now (null with no officer on the run)."""
    def stage(x: dict) -> str | None:
        t = x.get("triage")
        return t.get("stage") if isinstance(t, dict) else None
    return {
        "pending": [[c.get("id"), stage(c)] for c in inbox.get("pending") or [] if isinstance(c, dict)],
        "alerts": [[a.get("id"), a.get("kind"), a.get("severity"), a.get("folded_into"), stage(a), bool(a.get("acked"))]
                   for a in inbox.get("alerts") or [] if isinstance(a, dict)],
        "incidents": [[i.get("id"), i.get("family"), i.get("hub"), list(i.get("items") or []), int(i.get("held") or 0),
                       int(i.get("alerts") or 0), int(i.get("with_officer") or 0), int(i.get("settled") or 0)]
                      for i in inbox.get("incidents") or [] if isinstance(i, dict)],
        "recs": sorted(str(r.get("incident")) for r in inbox.get("recommended_plays") or [] if isinstance(r, dict)),
        "plays": [[p.get("id"), p.get("hub"), p.get("kind")] for p in inbox.get("plays") or [] if isinstance(p, dict)],
        "review": int(((inbox.get("review") or {}).get("counts") or {}).get("node_losses") or 0),
        "officer": with_officer,
    }


def log(cfg: RunConfig, msg: str) -> None:
    if not cfg.quiet:
        seed = "" if cfg.seed is None else f" s{cfg.seed}"
        print(f"[{cfg.scenario} {cfg.variant} {cfg.label}{seed}] {msg}", file=sys.stderr, flush=True)


def build_arm(cfg: RunConfig) -> Arm:
    def ai() -> Arm:
        from .operator_ai import ModelArm, make_backend
        backend = make_backend(cfg.backend, model=cfg.model, effort=cfg.effort, timeout_s=cfg.call_timeout_s,
                               allow_other_auth=cfg.allow_other_auth)
        return ModelArm(backend, clock=cfg.clock, max_calls=cfg.max_calls, max_tokens=cfg.max_tokens,
                        max_usd=cfg.max_usd, batch_max=cfg.batch_max, keep_prompts=cfg.keep_prompts)
    return make_arm(cfg.arm, handling_s=cfg.handling_s, clock=cfg.clock, ai_factory=ai, table=cfg.careful_table,
                    person=cfg.person, person_sets=cfg.person_sets, force=cfg.force)


class Stepper:
    """The episode's clock and its stops, for one operator arm and at most one officer
    (eval/headless/officer.py has how the two share it).

    The operator's stops are as they always were: every `step_s` of the grid, every truth sample,
    and each instant its arm asks for (`wake_at`); at each, `operator_stop(t)` runs (truth, the
    Inbox, the arm's actions). The officer's stops are its polls (`officer.next_stop`). With no
    officer the stops, and so the run, are exactly the runner's before the officer existed. A
    wake found at a stop runs its turn at once (`officer.turn(wake, self)`), and the turn moves
    the world with `advance_to`, which runs every stop on the way."""

    def __init__(self, sim: Any, end_s: float, operator_stop, next_operator_stop, officer: Any = None):
        self.sim = sim
        self.end_s = float(end_s)
        self.operator_stop = operator_stop
        self.next_operator_stop = next_operator_stop
        self.officer = officer
        self.t = 0.0
        self.next_op = 0.0
        self.next_off = 0.0 if officer is not None else math.inf
        self.turns = 0

    def _off_next(self, t: float) -> float:
        if self.officer is None:
            return math.inf
        n = self.officer.next_stop(t)
        return math.inf if n is None else n

    def next_stop(self) -> float:
        return min(self.next_op, self.next_off)

    def stop(self, t: float, allow_wake: bool = True):
        """Run the stops due at `t`: the operator's, then the officer's poll. Returns the
        officer's wake when one is due and `allow_wake` (not inside a turn)."""
        wake = None
        if t + 1e-9 >= self.next_op:
            self.operator_stop(t)
            self.next_op = self.next_operator_stop(t) if t + 1e-9 < self.end_s else math.inf
        if self.officer is not None and t + 1e-9 >= self.next_off:
            self.officer.poll(t)
            if allow_wake:
                wake = self.officer.due(t)
            self.next_off = self._off_next(t)
        return wake

    def advance_to(self, target: float) -> None:
        """Move the world to `target` (at most the end), running every stop on the way; no new
        officer wake starts meanwhile (the officer is in a turn)."""
        target = min(float(target), self.end_s)
        while True:
            nxt = self.next_stop()
            if nxt > target + 1e-9:
                break
            if nxt > self.t:
                self.sim.step(nxt)
                self.t = nxt
            self.stop(self.t, allow_wake=False)
        if target > self.t:
            self.sim.step(target)
            self.t = target

    def run(self) -> None:
        while True:
            wake = self.stop(self.t)
            if wake is not None:
                self.turns += 1
                self.officer.turn(wake, self)
                if self.officer is not None and self.t + 1e-9 >= self.next_off:
                    self.next_off = self._off_next(self.t)
            if self.t + 1e-9 >= self.end_s:
                break
            nxt = self.next_stop()
            if nxt <= self.t + 1e-9:
                continue
            nxt = min(nxt, self.end_s)
            self.sim.step(nxt)
            self.t = nxt


class _Turn:
    """One officer's turn in a thread of its own (TeamStepper): `target` is the instant it waits
    for the world to reach."""

    def __init__(self, i: int, officer: Any, wake: Any):
        self.i = i
        self.officer = officer
        self.wake = wake
        self.target = 0.0
        self.done = False
        self.error: BaseException | None = None
        self.thread: threading.Thread | None = None


class _TurnClock:
    """What a turn sees of the runner (`t`, `end_s`, `advance_to`): waiting for a later instant
    gives the clock back to the stepper, which moves the world for every officer at once."""

    def __init__(self, st: "TeamStepper", turn: _Turn):
        self.st = st
        self.turn = turn

    @property
    def t(self) -> float:
        return self.st.t

    @property
    def end_s(self) -> float:
        return self.st.end_s

    def advance_to(self, target: float) -> None:
        target = min(float(target), self.st.end_s)
        if target <= self.st.t + 1e-9:
            return
        self.turn.target = target
        self.st.park(self.turn)


class TeamStepper(Stepper):
    """The clock for several officers on watch at once (rules 37; officer.py `OfficerTeam`).

    One officer's turn holds the single stepper for as long as it lasts, which is right for one
    officer and wrong for several: their turns overlap in time. Here each turn runs in a thread of
    its own and exactly one thread runs at any moment (the stepper's, or one turn's): a turn that
    waits for a later instant (`advance_to`) hands the clock back, and the stepper moves the world
    to the earliest instant anything waits for (a stop, a poll, a turn's next call), then lets the
    turns due there go on, the earliest asked first and the officers in their order at a tie. So a
    run is the same on every machine, as with one officer. A fake officer's call instants come from
    its time table and a model officer's from its tokens, never from wall time, so serving the
    turns one after another changes nothing they see."""

    def __init__(self, sim: Any, end_s: float, operator_stop, next_operator_stop, team: Any):
        super().__init__(sim, end_s, operator_stop, next_operator_stop, None)
        self.members = list(team.members)
        self.next_offs = [0.0 for _ in self.members]
        self.live: list[_Turn] = []
        self.cv = threading.Condition()
        self.running: _Turn | None = None  # the turn that holds the clock (None: the stepper)
        self.aborted = False

    def next_stop(self) -> float:
        return min([self.next_op, *self.next_offs])

    # ---- the clock's hand-over ----

    def hand(self, turn: _Turn) -> None:
        """Let `turn` run until it waits for a later instant or ends."""
        with self.cv:
            self.running = turn
            self.cv.notify_all()
            while self.running is turn:
                self.cv.wait()

    def park(self, turn: _Turn) -> None:
        with self.cv:
            self.running = None
            self.cv.notify_all()
            while self.running is not turn:
                self.cv.wait()
        if self.aborted:
            raise Stopped("the run stopped while this officer's turn was waiting")

    def _body(self, turn: _Turn) -> None:
        with self.cv:
            while self.running is not turn:
                self.cv.wait()
        try:
            if not self.aborted:
                turn.officer.turn(turn.wake, _TurnClock(self, turn))
        except BaseException as e:  # noqa: BLE001 (raised again by the stepper)
            turn.error = e
        finally:
            turn.done = True
            with self.cv:
                self.running = None
                self.cv.notify_all()

    def _start(self, i: int, wake: Any) -> None:
        turn = _Turn(i, self.members[i], wake)
        turn.target = self.t
        turn.thread = threading.Thread(target=self._body, args=(turn,), name=f"officer-turn-{i}", daemon=True)
        self.live.append(turn)
        self.turns += 1
        turn.thread.start()
        self._go(turn)

    def _go(self, turn: _Turn) -> None:
        self.hand(turn)
        if turn.done:
            self.live.remove(turn)
            if turn.error is not None and not self.aborted:
                raise turn.error
            if self.t + 1e-9 >= self.next_offs[turn.i]:
                n = turn.officer.next_stop(self.t)
                self.next_offs[turn.i] = math.inf if n is None else n

    # ---- the stops ----

    def stop(self, t: float, allow_wake: bool = True):
        if t + 1e-9 >= self.next_op:
            self.operator_stop(t)
            self.next_op = self.next_operator_stop(t) if t + 1e-9 < self.end_s else math.inf
        for i, m in enumerate(self.members):
            if t + 1e-9 >= self.next_offs[i]:
                m.poll(t)
                wake = m.due(t) if allow_wake else None
                n = m.next_stop(t)
                self.next_offs[i] = math.inf if n is None else n
                if wake is not None:
                    self._start(i, wake)
        return None

    def run(self) -> None:
        try:
            while True:
                self.stop(self.t)
                # the turns whose instant has come, the earliest asked first
                while True:
                    due = sorted((x for x in self.live if min(x.target, self.end_s) <= self.t + 1e-9),
                                 key=lambda x: (x.target, x.i))
                    if not due:
                        break
                    self._go(due[0])
                if self.t + 1e-9 >= self.end_s and not self.live:
                    break
                nxt = min([self.next_stop(), *(x.target for x in self.live)])
                if nxt <= self.t + 1e-9:
                    continue
                nxt = min(nxt, self.end_s)
                if nxt > self.t:
                    self.sim.step(nxt)
                    self.t = nxt
        finally:
            # a run that stops early lets every waiting turn end (each raises Stopped where it waits)
            self.aborted = True
            for turn in list(self.live):
                if not turn.done:
                    self.hand(turn)


def watches_of(dispatch: dict, by: str, placed: list[dict] | None) -> tuple[list[str], dict[str, list[str]]]:
    """The watches of a run and, where they are not the scenario's own sites, their hubs
    (`[officer.watches] groups`). `hub`: every hub. `site`: with copied sites (`--sites N`, `placed`
    the copies' hubs, sites.py) one watch per copy, `site-1` the scenario's own hubs and `site-<k>`
    the k-th copy's; else the scenario's `[[site]]`s, a hub of none a watch of its own."""
    hubs = [str(h.get("id")) for h in dispatch.get("hub") or [] if isinstance(h, dict) and h.get("id")]
    if by == "hub":
        return hubs, {}
    if placed:
        groups: dict[str, list[str]] = {}
        copies = set()
        for h in placed:
            hid, of = str(h.get("id")), str(h.get("copy_of"))
            k = hid[len(of) + 1:] if hid.startswith(of + "-") else hid
            groups.setdefault(f"site-{k}", []).append(hid)
            copies.add(hid)
        groups = {"site-1": [h for h in hubs if h not in copies], **dict(sorted(groups.items(), key=lambda kv: (len(kv[0]), kv[0])))}
        return list(groups), groups
    in_site = {h for s_ in dispatch.get("site") or [] for h in s_.get("hubs") or []}
    names = [str(s_.get("id")) for s_ in dispatch.get("site") or [] if s_.get("hubs")]
    return names + [h for h in hubs if h not in in_site], {}


def watches_table(by: str, groups: dict[str, list[str]]) -> str:
    """The `[officer.watches]` table a run with several officers adds to its policy."""
    out = ("\n# eval/headless/run.py --officer-watches: one officer per watch under the area officer "
           "(rules 37)\n[officer.watches]\n" + f'by = "{"hub" if by == "hub" else "site"}"\n')
    if groups:
        out += "[officer.watches.groups]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in groups.items())
    return out


# what an earlier episode in the same run directory left behind
STALE_FILES = ("decisions.jsonl", "truth.jsonl", "model_calls.jsonl", "model_prompts.jsonl", "error.txt",
               "measures.json", "measure_error.txt", "audit.jsonl", "audit.fleet.json", "officer.jsonl",
               "officer_prompt.md", "policy.toml", "spec.json", "sim.log", "inbox.jsonl")
STALE_DIRS = ("work", "scenario")


def clear_run_dir(run_dir: Path) -> None:
    """Remove what an earlier episode in `run_dir` left, its working directory included: one that
    did not finish (stopped, or the machine went down) leaves the bridge's log in work/, and the
    next episode's bridge appended to it, so a rerun's audit log began with the stopped one's. The
    gzipped copies a batch leaves (eval/headless/diskguard.py) go too."""
    for name in STALE_FILES:
        (run_dir / name).unlink(missing_ok=True)
        (run_dir / (name + ".gz")).unlink(missing_ok=True)
    for name in STALE_DIRS:
        if (run_dir / name).is_dir():
            shutil.rmtree(run_dir / name)


def run_episode(cfg: RunConfig) -> dict:
    """Run one episode and write its run directory; returns run.json's content."""
    t_wall = time.monotonic()
    run_dir = Path(cfg.out).resolve()
    run_dir.mkdir(parents=True, exist_ok=True)
    clear_run_dir(run_dir)
    binary = resolve_binary(cfg.binary)
    info: dict[str, Any] = {
        "ok": False, "scenario": cfg.scenario, "seed": cfg.seed, "scale": cfg.scale, "sites": cfg.sites, "arm": cfg.label,
        "operator_arm": cfg.arm, "officer": None,
        "variant": cfg.variant, "policy": None, "policy_sha256": None, "policy_overrides": dict(cfg.sets),
        "env_overrides": dict(cfg.env), "duration_s": None, "end_s": cfg.end_s, "step_s": cfg.step_s,
        "clock": cfg.clock, "operator": None, "operators": 0 if cfg.arm == "silent" else 1,
        "binary": str(binary), "binary_sha256": sha256_file(binary), "git": git_state(),
        "started": _now_rfc3339(), "wall_s": None, "error": "running",
        # the run's whole configuration, so the what-if can run it again with one decision changed
        "config": cfg.as_config(),
    }
    if cfg.force or cfg.replay_from:
        info["whatif"] = {"force": dict(cfg.force), "replay_from": cfg.replay_from, "replay_calls": cfg.replay_calls,
                          "replay_until_s": cfg.replay_until_s}
    _write_json(run_dir / "run.json", info)
    sim: Sim | None = None
    arm: Arm | None = None
    officer: Any = None
    files: list[Any] = []
    work = run_dir / "work"
    audit_src: Path | None = None
    # the last simulated instant the episode reached (an episode stopped early says where)
    reached: dict[str, float | None] = {"t": None}
    try:
        if cfg.arm not in ARMS:
            raise ValueError(f"unknown arm {cfg.arm!r} (one of {', '.join(ARMS)})")
        if cfg.officer not in OFFICERS:
            raise ValueError(f"unknown officer {cfg.officer!r} (one of {', '.join(OFFICERS)})")
        if cfg.clock not in ("charged", "paused"):
            raise ValueError(f"--clock is charged or paused, not {cfg.clock!r}")
        if cfg.step_s <= 0:
            raise ValueError("--step-s must be above 0")
        if cfg.serve is not None:
            if cfg.arm != "silent":
                raise ValueError("--serve is for the person at the console: run it with --arm silent")
            if cfg.sites > 1:
                raise ValueError("--serve runs the scenario as written: not with --sites")
            # never evidence about people: its speed changed while a person watched
            info["served"] = {"port": cfg.serve, "rate": cfg.rate, "pace": "pace.jsonl", "evidence": False}
        if int(cfg.sites) != cfg.sites or cfg.sites < 1:
            raise ValueError(f"--sites is a whole number, 1 or more, not {cfg.sites!r}")
        sc = scenario_info(cfg.scenario)
        # `--set sites.<key>=<value>` sets the site spec (sim/sites.toml), any other key the policy
        site_sets = {k: v for k, v in cfg.sets.items() if k.startswith("sites.")}
        policy_sets = {k: v for k, v in cfg.sets.items() if not k.startswith("sites.")}
        info["policy_overrides"] = dict(policy_sets)
        # the scenario as written, or with its drone hubs copied (eval/headless/sites.py)
        scenario_dir = run_dir / "scenario"
        land_water = sc["land_water"]
        # the scenario the run reads is a copy in the run directory (more sites, or orders stopped
        # early), and its areas
        copied = cfg.sites > 1
        areas_dir = None
        seed = sc["seed"] if cfg.seed is None else int(cfg.seed)
        # a scenario with a draw file is written by the seed (eval/headless/draw.py): the day it
        # draws is the scenario the run reads, and its truth is kept in the run (`generated`)
        src_dir = sc["dir"]
        from .draw import is_drawn, one_line, write as write_day
        if is_drawn(sc["dir"]):
            src_dir = run_dir / ("drawn" if cfg.sites > 1 else "scenario")
            truth = write_day(sc["dir"], seed, src_dir)
            info["generated"] = {**truth, "day": one_line(truth)}
        info["situation"] = "generated" if is_drawn(sc["dir"]) else "scripted"
        if cfg.sites > 1:
            from .sites import write as write_sites
            about = write_sites(src_dir, int(cfg.sites), scenario_dir, overrides=site_sets)
            if src_dir != sc["dir"]:
                # the day's truth beside the copy the run reads (the first site's day: sites_not_copied)
                shutil.copyfile(src_dir / "drawn.json", scenario_dir / "drawn.json")
            info["scenario_dir"] = "scenario"
            # the sites placed (short of those asked where they did not fit: sites_fit says why)
            info["sites"] = about["sites"]
            info["sites_asked"] = int(cfg.sites)
            info["sites_overrides"] = site_sets
            info["sites_fit"] = about["fit"]
            info["sites_placed"] = [{k: h[k] for k in ("id", "copy_of", "lat", "lon")} for h in about["hubs"]]
            info["sites_demand"] = about["demand"]
            # 2026-12-06: said in the run, not only in the copy's sites.json: the set pieces and
            # other traffic happen at the first site only, so the copies see none of them
            info["sites_not_copied"] = about.get("not_copied")
            land_water = Path(about["grids"]["land_water"])
            # the copy holds its areas under their own name (sites.py write)
            areas_dir = scenario_dir / Path(sc["areas"]).name
            _write_json(run_dir / "run.json", info)
        elif src_dir != sc["dir"]:
            info["scenario_dir"] = "scenario"
            areas_dir = scenario_dir / "areas"
            copied = True
        else:
            scenario_dir = sc["dir"]
        info["seed"] = seed
        # what the scenario puts on the world, and at what compression (stated in every report)
        info["disruptions"] = disruption_regime(Path(scenario_dir), cfg.env.get("FLEETMESH_WORLD_HAZARDS"))
        # its type, where the run has one (eval/measure/expert.py groups the runs by it)
        if info["disruptions"].get("type"):
            info["disruption"] = {"type": info["disruptions"]["type"], "seed": seed}
        info["scenario_seed"] = sc["seed"]
        info["duration_s"] = sc["duration_s"]
        # the order window: the scenario's end, or --end-s. No order is taken after it (a scenario
        # whose demand runs longer is stopped there in the run's copy), and the run then drains
        # until every order placed in it is due (METRICS.md section 2.9), the person, the officer
        # and the world still running
        orders_until = sc["duration_s"] if cfg.end_s is None else float(cfg.end_s)
        own_end = orders_end_s(Path(scenario_dir), sc["duration_s"])
        if orders_until < own_end - 1e-9:
            stop_orders_at(src_dir, run_dir / "scenario", orders_until, copied)
            if not copied:
                areas_dir = (sc["dir"] / sc["areas"]).resolve()
                scenario_dir = run_dir / "scenario"
                info["scenario_dir"] = "scenario"
                copied = True
            info["orders_stopped"] = (f"the scenario's demand draws orders to {own_end:g} s: stopped at "
                                      f"{orders_until:g} s ([demand] until_s in the run's copy)")
        if cfg.drain_s is not None:
            if cfg.drain_s < 0:
                raise ValueError("--drain-s is 0 or more")
            drain, drain_how = float(cfg.drain_s), "given (--drain-s)"
        else:
            drain, drain_how = default_drain_s(Path(scenario_dir), cfg.step_s)
        end_s = orders_until + drain
        info["orders_until_s"] = orders_until
        info["drain_s"] = drain
        info["drain_from"] = drain_how
        info["end_s"] = end_s

        # the policy, modified where asked
        base = Path(cfg.policy) if cfg.policy else REPO / sc["policy"]
        if not base.is_absolute():
            base = (REPO / base) if (REPO / base).exists() else base.resolve()
        if not base.exists():
            raise FileNotFoundError(f"no policy file {base}")
        info["policy"] = rel(base)
        info["policy_base_sha256"] = sha256_file(base)
        policy_used = base
        if policy_sets:
            text, _, how = apply_overrides(base.read_text(), policy_sets, cfg.set_new)
            head = (f"# eval/headless/run.py: {rel(base)} with "
                    + ", ".join(f"{k} = {dump_value(v)}" for k, v in policy_sets.items())
                    + f" ({'edited in place' if how == 'edited' else 'written out again'})\n")
            policy_used = run_dir / "policy.toml"
            policy_used.write_text(head + text)
            info["policy_file"] = "policy.toml"
            info["policy_written"] = how
        info["policy_sha256"] = sha256_file(policy_used)
        watches: list[str] = []
        if cfg.officer != "none" and cfg.officer_watches != "none":
            if cfg.officer_watches not in ("site", "hub"):
                raise ValueError(f"--officer-watches is none, site or hub, not {cfg.officer_watches!r}")
            if cfg.replay_from:
                raise ValueError("the what-if's replay runs one officer: not with --officer-watches")
            if isinstance((tomllib.loads(policy_used.read_text()).get("officer") or {}).get("watches"), dict):
                raise ValueError(f"{info['policy']} has its own [officer.watches]: run it without --officer-watches")
            disp = tomllib.loads(_dispatch_file(Path(scenario_dir)).read_text())
            watches, groups = watches_of(disp, cfg.officer_watches, info.get("sites_placed"))
            text = policy_used.read_text() + watches_table(cfg.officer_watches, groups)
            policy_used = run_dir / "policy.toml"
            policy_used.write_text(text)
            info["policy_file"] = "policy.toml"
            info["officer_watches"] = {"by": cfg.officer_watches, "watches": watches, "groups": groups or None}
            info["policy_sha256"] = sha256_file(policy_used)
        policy_doc = tomllib.loads(policy_used.read_text())

        # the arm (a model's preflight comes before the episode starts: fail fast)
        arm = build_arm(cfg)
        info["operator"] = arm.describe()
        if hasattr(arm, "preflight"):
            log(cfg, "checking the model CLI")
            if cfg.preflight_from:
                arm.preflight(from_batch=json.loads(Path(cfg.preflight_from).read_text()))  # type: ignore[attr-defined]
            else:
                arm.preflight()  # type: ignore[attr-defined]
            info["operator"] = arm.describe()
        # the watch officer, if any (its CLI's version and login checked here too)
        if watches:
            w = (policy_doc.get("officer") or {}).get("watches") or {}
            officer = make_team(cfg.officer_config(end_s), cfg.officer_config(end_s, sites=1), watches,
                                cfg.officer_watches, str(w.get("agent_prefix") or "agent-watch-"), clock=cfg.clock,
                                keep_prompts=cfg.keep_prompts, force=cfg.force)
        else:
            officer = make_officer(cfg.officer_config(end_s), clock=cfg.clock, keep_prompts=cfg.keep_prompts,
                                   replay_from=cfg.replay_from, replay_calls=cfg.replay_calls,
                                   replay_until_s=cfg.replay_until_s, force=cfg.force)
        if officer is not None:
            if not isinstance(policy_doc.get("officer"), dict):
                raise ValueError(f"{info['policy']} has no [officer]: an officer arm needs one (rules 7)")
            if base_kind(cfg.officer) == "ai":
                log(cfg, "checking the officer's CLI")
            officer.preflight()
            info["officer"] = officer.describe()

        # the episode
        ports = port_block(cfg.port_slot if cfg.port_slot is not None else os.getpid() % PORT_SLOTS)
        if cfg.serve is not None:
            ports = {**ports, "http_port": int(cfg.serve)}
        info["ports"] = ports
        work.mkdir(exist_ok=True)
        spec_cmd = [str(PY), "scripts/scenario_spec.py", cfg.scenario, "--scale", str(cfg.scale),
                    "--workdir", str(work), "--http-port", str(ports["http_port"]),
                    "--vehicle-base", str(ports["vehicle_base"]), "--bridge-base", str(ports["bridge_base"]),
                    "--seed", str(seed), "--water", cfg.water]
        if copied:
            spec_cmd += ["--scenario-dir", str(scenario_dir)]
        p = subprocess.run(spec_cmd, cwd=REPO, capture_output=True, text=True, timeout=300)
        if p.returncode != 0:
            raise RuntimeError(f"scenario_spec.py failed: {p.stderr.strip()[-2000:]}")
        spec = json.loads(p.stdout)
        if cfg.serve is not None:
            spec["serve"] = True
        (run_dir / "spec.json").write_text(json.dumps(spec) + "\n")
        info["vehicles"] = len(spec.get("fleet") or [])
        # bd fleetmesh-ivb.15: whether the run had the tide, current and depth, and from what
        info["water"] = spec.get("water_about") or {
            "water": "tidewater files" if spec.get("water") else "none",
            "why": "the spec does not say (a scenario_spec.py from before the water)"}
        run_id = "headless"
        env = {k: v for k, v in os.environ.items() if not k.startswith("FLEETMESH_")}
        env.update({
            "FLEETMESH_ROOT": str(REPO),
            "FLEETMESH_SCENARIO_DIR": str(scenario_dir) if copied else f"sim/scenarios/{cfg.scenario}",
            "FLEETMESH_SCENARIO_SCALE": str(cfg.scale),
            "FLEETMESH_SCENARIO_SEED": str(seed),
            "FLEETMESH_AREAS": (str(areas_dir) if areas_dir is not None else str(scenario_dir / sc["areas"]) if copied
                                else f"sim/scenarios/{cfg.scenario}/{sc['areas']}"),
            "FLEETMESH_WEATHER_ARCHIVE": "on",
            "FLEETMESH_LAND_WATER_GRID": str(land_water),
            **({"FLEETMESH_ROADS": str(REPO / sc["roads"])} if sc.get("roads") else {}),
            "FLEETMESH_ANCHORS": "0",
            "FLEETMESH_RESUME": "0",
            "FLEETMESH_RUN_ID": run_id,
            "FLEETMESH_POLICY": str(policy_used),
            "FLEETMESH_OPERATORS": arm.operator or "op-script",
        })
        if cfg.serve is not None:
            # the person at the console is the operator (a dev run's default ids), and the console's
            # origin is the one the stack's bridge would accept
            del env["FLEETMESH_OPERATORS"]
            env.update({k: os.environ[k] for k in ("FLEETMESH_WEB_PORT", "FLEETMESH_ALLOWED_ORIGINS", "FLEETMESH_OPERATORS")
                        if os.environ.get(k)})
        if hasattr(officer, "members"):
            # a dev bridge believes the agent ids it is given: the watches' officers beside its own
            env["FLEETMESH_AGENTS"] = ",".join(["agent-planner", *dict.fromkeys(
                [str((policy_doc.get("officer") or {}).get("agent") or "agent-watch"),
                 *(m.agent_given for m in officer.members if m.agent_given)])])
        env.update(cfg.env)
        info["env"] = {k: v for k, v in env.items() if k.startswith("FLEETMESH_")}
        if "FLEETMESH_RULES" in os.environ and "FLEETMESH_RULES" not in env:
            info["env"]["FLEETMESH_RULES"] = os.environ["FLEETMESH_RULES"]
        audit_src = work / f"{run_id}.jsonl"
        _write_json(run_dir / "run.json", info)
        sites_note = f", {cfg.sites} sites" if cfg.sites > 1 else ""
        drain_note = f" and a drain to {end_s:.0f} s" if drain > 0 else ""
        log(cfg, f"starting: scale {cfg.scale}{sites_note}, orders to {orders_until:.0f} s{drain_note}, "
                 f"{info['vehicles']} vehicles, {binary.name}")
        sim = Sim(spec, env, binary=binary, log=run_dir / "sim.log")
        paced: Any = None
        if cfg.serve is not None:
            from .pace import PacedSim
            paced = PacedSim(sim, run_dir / "pace.jsonl", rate=cfg.rate, stop=_raise_if_ended, head_start_s=sc.get("head_start_s") or 0.0)
            files.append(paced)
            log(cfg, f"served: the console's bridge is http://127.0.0.1:{cfg.serve} (a dev run on the simulator's clock)")
        get = lambda path: sim.api("GET", path)  # noqa: E731
        epoch = float(spec["epoch"])
        scenario_ctx = {k: sc[k] for k in ("name", "title", "brief", "duration_s")}
        arm.begin({"epoch": epoch, "scenario": scenario_ctx, "run_dir": run_dir, "step_s": cfg.step_s, "end_s": end_s,
                   "get": get, "seed": seed, "officer": cfg.officer != "none"})
        # what the arm read from the policy at its start (each kind's handling time): described
        # again (2026-12-06; until then run.json kept the defaults it had before it read them)
        info["operator"] = arm.describe()
        if officer is not None:
            log(cfg, f"the officer ({cfg.officer}) comes on watch")
            officer.begin({"sim": sim, "epoch": epoch, "scenario": scenario_ctx, "run_dir": run_dir, "end_s": end_s,
                           "policy": policy_doc})
            info["officer"] = officer.describe()

        decisions_f = open(run_dir / "decisions.jsonl", "a")
        truth_f = open(run_dir / "truth.jsonl", "a")
        inbox_f = open(run_dir / "inbox.jsonl", "a")
        files += [decisions_f, truth_f, inbox_f]
        counts: dict[str, dict[str, int]] = {}
        state: dict[str, Any] = {"next_truth": 0.0, "next_note": 300.0, "inbox": None,
                                 # a default drain is shortened when orders stop (operator_stop)
                                 "drain_open": cfg.drain_s is None and drain > 0}

        def record_inbox(t: float, inbox: dict) -> None:
            """The person's Inbox at this stop, a line when it changed (eval/measure/flood.py)."""
            held_by_officer = None
            if officer is not None:
                st_, tri = sim.api("GET", "/api/triage")
                if st_ == 200 and isinstance(tri, dict):
                    held_by_officer = sorted(str(r.get("item")) for r in tri.get("open") or []
                                             if isinstance(r, dict) and r.get("stage") == "with_officer")
            snap = inbox_snapshot(inbox, held_by_officer)
            if snap != state["inbox"]:
                state["inbox"] = snap
                inbox_f.write(json.dumps({"t_s": round(t, 3), **snap}, separators=(",", ":")) + "\n")
        views: dict[str, Any] = {"posted": 0, "by_event": {}, "refused": {}, "examples": []}
        info["views"] = views if cfg.views and arm.operator else None

        def post_view(card: dict | None, event: str, at: float, open_s: float | None = None,
                      action: str | None = None) -> None:
            """What the console would post for a held order's card (best effort, as the console's)."""
            if not cfg.views or arm.operator is None:
                return
            body = view_body(card, event, epoch, at, open_s, action)
            if body is None:
                return
            st, ans = sim.api("POST", "/api/operator/view", body, operator=arm.operator)
            if st == 200:
                views["posted"] += 1
                views["by_event"][event] = views["by_event"].get(event, 0) + 1
            else:
                views["refused"][str(st)] = views["refused"].get(str(st), 0) + 1
                if len(views["examples"]) < 5:
                    views["examples"].append({"t_s": round(at, 3), "event": event, "intent": body["intent_id"],
                                              "status": st, "answer": ans})

        def apply(a: Action, at: float) -> None:
            req = request_of(a)
            status = answer = None
            retried = False
            if a.action in ("approve", "reject") and req is not None and intent_id(a.item) is not None:
                post_view(a.card, "decide", at, a.handling_s, a.action)
            elif a.action in ("leave", "approve", "reject") and intent_id(a.item) is not None:
                post_view(a.card, "close", at, a.handling_s)
            if req is not None:
                method, path, body = req
                status, answer = sim.api(method, path, body, operator=arm.operator)
                if (a.action == "approve" and status == 422 and not (body or {}).get("note") and a.reason):
                    # a stop wants its reason typed: the script operator types it
                    status, answer = sim.api(method, path, {"note": a.reason}, operator=arm.operator)
                    retried = True
            arm.applied(a, status, answer, at)
            rec = decision_record(a, at, status, answer, arm.operator, retried)
            decisions_f.write(json.dumps(rec, default=str) + "\n")
            decisions_f.flush()
            outcome = "dropped" if a.dropped else ("error" if a.error else str(status) if status is not None else "-")
            c = counts.setdefault(a.action, {})
            c[outcome] = c.get(outcome, 0) + 1

        def operator_stop(t: float) -> None:
            reached["t"] = t
            if state.get("drain_open") and t + 1e-9 >= orders_until:
                # orders have stopped: the default drain ends at the last miss time of an order
                # placed in the window (the same in every arm), not always the longest due window
                state["drain_open"] = False
                st_p, parcels = sim.api("GET", "/api/parcels")
                last = last_miss_s(parcels, orders_until) if st_p == 200 else None
                if last is not None:
                    new_end = min(stepper.end_s, max(t, math.ceil((last - 1e-9) / cfg.step_s) * cfg.step_s))
                    if new_end < stepper.end_s - 1e-9:
                        stepper.end_s = new_end
                        if hasattr(officer, "set_end"):
                            officer.set_end(new_end)
                        elif officer is not None and isinstance(getattr(officer, "ctx", None), dict):
                            officer.ctx["end_s"] = new_end
                    info["drain_window_s"] = info["drain_s"]
                    info["drain_s"] = round(stepper.end_s - orders_until, 3)
                    info["end_s"] = stepper.end_s
                    info["drain_from"] = (f"the last miss time of an order placed in the window ({last:g} s), at "
                                          f"most {info['drain_window_s']:g} s ({info['drain_from']})")
            if t + 1e-9 >= state["next_truth"]:
                tr = sim.rpc({"op": "truth"})
                tr.pop("ok", None)
                truth_f.write(json.dumps(tr, separators=(",", ":")) + "\n")
                state["next_truth"] += TRUTH_EVERY_S
            st, inbox = sim.api("GET", "/api/inbox")
            if st != 200 or not isinstance(inbox, dict):
                raise RuntimeError(f"GET /api/inbox answered {st}: {inbox}")
            record_inbox(t, inbox)
            for _ in range(4):
                acts = arm.step(inbox, t)
                for o in arm.take_opened():
                    post_view(o["card"], "open", o["at_s"])
                if not acts:
                    break
                for a in acts:
                    apply(a, t)
                st, inbox = sim.api("GET", "/api/inbox")
            if t >= state["next_note"]:
                n_pending = len(inbox.get("pending") or [])
                tri = (inbox.get("counts") or {}).get("triage") or {}
                extra = f", officer holds {tri.get('with_officer')}" if officer is not None else ""
                log(cfg, f"t {t:.0f} s, {n_pending} pending{extra}, {sum(sum(c.values()) for c in counts.values())} "
                         f"actions, wall {time.monotonic() - t_wall:.0f} s")
                state["next_note"] += 300.0

        def next_operator_stop(t: float) -> float:
            nxt = min(_next_grid(t, cfg.step_s), state["next_truth"], end_s)
            w = arm.wake_at()
            if w is not None and w > t + 1e-9:
                nxt = min(nxt, w)
            return nxt

        clocked = paced if paced is not None else sim
        stepper = (TeamStepper(clocked, end_s, operator_stop, next_operator_stop, officer) if hasattr(officer, "members")
                   else Stepper(clocked, end_s, operator_stop, next_operator_stop, officer))
        if paced is None:
            stepper.run()
        else:
            # a served run ends when it is ended (the menu's End, a SIGTERM): until its time is up
            # it runs as any run, then it goes on at real time for inspection
            try:
                stepper.run()
                log(cfg, f"the scenario's time is up at {end_s:.0f} s: the episode goes on at real time until it is ended")
                paced.idle()
            except Stopped:
                info["served"]["ended_s"] = round(float(sim.t), 3)
                log(cfg, f"ended at {sim.t:.0f} s")
        info["counts"] = counts
        if officer is not None:
            info["officer_turns"] = stepper.turns
        end = sim.end()
        info["sim"] = {"rpc_calls": sim.calls, "rpc_wait_s": round(sim.wait_s, 2), "t_end": end.get("t")}
        audit_src = Path(end.get("audit") or audit_src)
        info["ok"] = True
        info["error"] = None
    except KeyboardInterrupt:
        info["error"] = "interrupted"
        raise
    except Stopped as e:
        info["error"] = str(e)
    except BaseException as e:  # noqa: BLE001 (every failure is written down)
        fix = getattr(e, "fix", None)
        info["error"] = f"{type(e).__name__}: {e}" + (f" ({fix})" if fix else "")
        (run_dir / "error.txt").write_text(traceback.format_exc())
    finally:
        for f in files:
            try:
                f.close()
            except OSError:
                pass
        if sim is not None and not sim.ended:
            sim.kill()
        if arm is not None:
            info.update(arm.summary())
            close = getattr(arm, "close", None)
            if close:
                close()
        if officer is not None:
            try:
                info.update(officer.summary())
                info["officer"] = officer.describe()
                off = getattr(officer, "off", None)
                if (isinstance(off, dict) and isinstance(info.get("end_s"), (int, float))
                        and float(off.get("at_s") or 0.0) < float(info["end_s"]) - 1e-6):
                    # said loudly: the measures flag the run and leave it out of group means
                    info["officer_off_watch_before_end"] = {**off, "end_s": info["end_s"]}
                    print(f"WARNING [{cfg.scenario} {cfg.label} s{cfg.seed}]: the officer went off watch at "
                          f"{off.get('at_s')} s of {info['end_s']:.0f} s ({off.get('why')}): the measures flag this "
                          "run and leave it out of group means", file=sys.stderr, flush=True)
            finally:
                officer.close()
        if audit_src is not None and audit_src.exists():
            # the bridge's fleet file beside its log (platform and callsign per uid), for the measures
            fleet_src = audit_src.with_name(audit_src.stem + ".fleet.json")
            if fleet_src.exists():
                shutil.copyfile(fleet_src, run_dir / "audit.fleet.json")
            os.replace(audit_src, run_dir / "audit.jsonl")
            if not info["ok"]:
                info["audit_partial"] = True
        info["wall_s"] = round(time.monotonic() - t_wall, 2)
        # 2026-12-06: where the episode actually ended. One stopped early (a signal, a failure) is
        # `ok: false` and its `ended_s` short of `end_s`, so nothing reads it as a whole run
        info["ended_s"] = info.get("end_s") if info["ok"] else (None if reached["t"] is None else round(reached["t"], 3))
        if isinstance(info.get("served"), dict) and info["served"].get("ended_s") is not None:
            # a served run ends when the person ends it, not at the scenario's end
            info["ended_s"] = info["served"]["ended_s"]
        if not info["ok"] and isinstance(info.get("end_s"), (int, float)):
            info["stopped_early"] = {"ended_s": info["ended_s"], "end_s": info["end_s"], "why": info.get("error")}
        _write_json(run_dir / "run.json", info)
    if info["ok"] and cfg.measure:
        info["measures"] = measure(run_dir)
        _write_json(run_dir / "run.json", info)
    log(cfg, f"{'done' if info['ok'] else 'FAILED: ' + str(info['error'])} in {info['wall_s']} s: {run_dir}")
    return info


def measure(run_dir: Path) -> str:
    """eval.measure.compute on the run directory, if that package is there."""
    try:
        from eval.measure import compute  # type: ignore[import-not-found]
    except ImportError as e:
        print(f"warning: eval.measure is not available ({e}): no measures.json", file=sys.stderr)
        return f"not computed: eval.measure is not available ({e})"
    try:
        compute(run_dir)
    except Exception as e:  # noqa: BLE001 (the run stands; its measures failed)
        print(f"warning: eval.measure.compute failed on {run_dir}: {e}", file=sys.stderr)
        (run_dir / "measure_error.txt").write_text(traceback.format_exc())
        return f"failed: {type(e).__name__}: {e}"
    return "measures.json"


def parse_env(pairs: list[str]) -> dict[str, str]:
    out = {}
    for p in pairs or []:
        if "=" not in p:
            raise ValueError(f"--env {p!r}: K=V")
        k, v = p.split("=", 1)
        out[k.strip()] = v
    return out


def size_tag(scale: float, sites: int = 1) -> str:
    """A run's size in its directory's name: `x1`, `x2`, and `-sites4` after it with sites."""
    return f"x{scale:g}" + (f"-sites{sites}" if sites != 1 else "")


def default_out(scenario: str, arm: str, seed: int | None, scale: float, variant: str, sites: int = 1) -> Path:
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    return (REPO / "logs" / "headless" / "runs"
            / f"{stamp}-{scenario}-{variant}-{arm}-s{seed if seed is not None else 'd'}-{size_tag(scale, sites)}")


def add_run_args(ap: argparse.ArgumentParser) -> None:
    """The options a run and a batch share."""
    ap.add_argument("--end-s", type=float, default=None,
                    help="simulated seconds of orders (default: the scenario's duration); the run then drains")
    ap.add_argument("--drain-s", type=float, default=None,
                    help="simulated seconds after the order window with no new order, the person, the officer and "
                         "the world still running, so every order placed in it is due by the end (default: until the "
                         "last miss time of an order placed in the window, read from the bridge when orders stop, at "
                         "most the longest due window of the scenario's demand; 0: none, and the measures score the "
                         "run to its end only)")
    ap.add_argument("--step-s", type=float, default=5.0, help="the stepping grid, simulated seconds (default 5)")
    ap.add_argument("--handling-s", type=float, default=10.0,
                    help="script arms: simulated seconds per decision (default 10)")
    ap.add_argument("--person", choices=("fitted", "ideal"), default="fitted",
                    help="the table arms' person: fitted to published human figures (eval/headless/person.toml, "
                         "the default) or ideal (fixed times, nothing missed, advice always or never taken)")
    ap.add_argument("--person-set", dest="person_sets", action="append", default=[], metavar="KEY.PATH=VALUE",
                    help="change a value of the person file for this run (advice.follow.central=0.3)")
    ap.add_argument("--clock", choices=("charged", "paused"), default="charged",
                    help="charged: deciding costs simulated time (default); paused: the world waits")
    ap.add_argument("--binary", default=None, help="fleetmesh-headless (default: $FLEETMESH_HEADLESS_BIN, "
                                                   "else target/release/fleetmesh-headless)")
    ap.add_argument("--no-measure", action="store_true", help="do not call eval.measure.compute at the end")
    ap.add_argument("--backend", choices=("claude", "codex", "fake"), default="claude", help="the ai arm's backend")
    ap.add_argument("--model", default="sonnet", help="the ai arm's model (default sonnet)")
    ap.add_argument("--effort", default="medium", help="the ai arm's effort (claude: low, medium, high, ...)")
    ap.add_argument("--max-calls", type=int, default=300, help="the ai arm's model calls per run at most")
    ap.add_argument("--max-tokens", type=int, default=4_000_000, help="the ai arm's tokens per run at most")
    ap.add_argument("--max-usd", type=float, default=None, help="the ai arm's spend per run at most (the CLI's estimate)")
    ap.add_argument("--batch-max", type=int, default=20, help="the ai arm's items per call at most")
    ap.add_argument("--call-timeout-s", type=float, default=240.0, help="the ai arm's wall seconds per call at most")
    ap.add_argument("--allow-other-auth", action="store_true",
                    help="the ai arm: accept a Claude Code login other than a subscription (may bill an API account)")
    ap.add_argument("--no-keep-prompts", action="store_true", help="the ai arm: do not keep each prompt's text")
    ap.add_argument("--careful-table", default=None, help="the careful arm's rule table (default eval/headless/careful.toml)")
    ap.add_argument("--force", dest="force", action="append", default=[], metavar="POINT=OPTION",
                    help="the what-if (eval/headless/whatif.py): force one decision of a table arm "
                         "(intent:12=reject, alert:landed:1#1=control:hold, incident:3=none) or one verdict of the "
                         "fake officer (officer:alert:x#0=escalated); the rest of the run is as it would be")
    ap.add_argument("--no-views", action="store_true",
                    help="do not post the console's view events (POST /api/operator/view) for the arm's handling")
    ap.add_argument("--preflight-from", default=None,
                    help="the ai arm: a batch's preflight record (JSON); check the CLI's login but make no model call")
    g = ap.add_argument_group("the watch officer (eval/headless/officer.py)")
    g.add_argument("--officer-watches", choices=("none", "site", "hub"), default="none",
                   help="none: one officer (default). site, hub: a hierarchy (rules 37): one officer of the same "
                        "kind for each watch, which triages its hubs' items, under the area officer, which takes "
                        "the rest and answers a pattern across hubs with one play. site: each copy with --sites N, "
                        "else the scenario's own sites; hub: each hub. Every officer has a one-site budget")
    g.add_argument("--officer-model", default="sonnet", help="the officer's model (default sonnet)")
    g.add_argument("--officer-effort", default="medium", help="the officer's effort (default medium)")
    g.add_argument("--officer-strong-model", default=None,
                   help="the model the officer consults for a grave item (default: the officer's own model)")
    g.add_argument("--officer-no-escalation", action="store_true", help="the officer never consults a stronger model")
    g.add_argument("--officer-poll-s", type=float, default=2.0, help="simulated seconds between its polls (default 2)")
    g.add_argument("--officer-max-wakes", type=int, default=None,
                   help="its wakes per run at most (default: its hourly budget for every hour of the run, drain "
                        "included, and at least 400)")
    g.add_argument("--officer-max-wakes-per-hour", type=int, default=None,
                   help="its wakes per simulated hour at most (default: 90, the live driver's, at one site; with more "
                        "sites, the most its batching can use, one wake per held order's batch wait, 180 at 20 s): "
                        "past it the officer stays on watch unwoken and what it holds reaches the person at each "
                        "item's deadline")
    g.add_argument("--officer-max-tokens", type=int, default=None,
                   help="its tokens per run at most, cache reads included (default 40,000,000 a site for each "
                        "hour of the run, drain included: its one long session rereads its context at every model "
                        "call, and the update grows with the sites)")
    g.add_argument("--officer-max-usd", type=float, default=None, help="its spend per run at most (the CLI's estimate)")
    g.add_argument("--officer-turn-timeout-s", type=float, default=900.0, help="wall seconds a turn may take at most")
    g.add_argument("--officer-triage-batch-s", type=float, default=None,
                   help="a held order waits this long for others before it wakes the officer (agents/watch/wake.py; "
                        "default: the run's policy's [officer.wake] batch_held_s, else the driver's own)")
    g.add_argument("--officer-triage-batch-alert-s", type=float, default=None,
                   help="the same for an alert (default: batch_alert_s)")
    g.add_argument("--officer-triage-lead-s", type=float, default=None,
                   help="and wakes it no later than this before its deadline (default: lead_s)")
    g.add_argument("--officer-heartbeat-s", type=float, default=OfficerConfig.heartbeat_s,
                   help="its heartbeat with no trigger, doubling while nothing is new (agents/watch/wake.py; 0: none)")
    g.add_argument("--officer-repeat-window-s", type=float, default=WINDOW_S,
                   help="an alert back within this of the officer's verdict on it gets the same verdict from its "
                        "driver, without a wake (agents/watch/repeats.py; 0: never)")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m eval.headless.run", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("scenario")
    ap.add_argument("--arm", choices=ARMS, required=True)
    ap.add_argument("--officer", choices=OFFICERS, default="none",
                    help="the AI watch officer beside the arm: none (default), ai (a model) or fake (deterministic)")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--scale", type=float, default=1.0,
                    help="every unit's vehicles and the demand's rate, on the scenario's own hubs (default 1)")
    ap.add_argument("--sites", type=int, default=1,
                    help="the scenario's drone hubs copied this many times, each with the scale-1 fleet and "
                         "demand of the hub it copies, at its own place (eval/headless/sites.py; default 1)")
    ap.add_argument("--policy", default=None, help="the policy file (default: the scenario's)")
    ap.add_argument("--set", dest="sets", action="append", default=[], metavar="KEY.PATH=VALUE",
                    help="a policy override, or with sites. first a site spec setting (sim/sites.toml: "
                         "sites.hub.spacing_m=1500) (repeatable)")
    ap.add_argument("--set-new", action="store_true", help="let --set add a key the policy does not have")
    ap.add_argument("--env", dest="envs", action="append", default=[], metavar="K=V",
                    help="an environment override for the episode (repeatable)")
    ap.add_argument("--variant", default="base", help="this configuration's name (default base)")
    ap.add_argument("--water", choices=("auto", "off"), default="auto",
                    help="auto: the tide, current and depth from the scenario's tidewater data when fetched "
                         "(default); off: still water (run.json says which)")
    ap.add_argument("--out", default=None, help="the run directory (default: logs/headless/runs/<...>)")
    ap.add_argument("--port-slot", type=int, default=None, help=f"the port block, 0 to {PORT_SLOTS - 1}")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--serve", type=int, default=None, metavar="PORT",
                    help="serve the console from the simulator on this port (the bridge's, 8765) and pace the "
                         "clock against the wall clock: a person watches and decides (with --arm silent); the "
                         "console sets the speed between the items that need them (eval/headless/pace.py). A dev "
                         "run, never evidence")
    ap.add_argument("--rate", type=float, default=1.0,
                    help="a served run's speed at its start, scenario seconds per second (default 1)")
    add_run_args(ap)
    a = ap.parse_args(argv)
    try:
        sets = parse_overrides(a.sets)
        envs = parse_env(a.envs)
    except ValueError as e:
        ap.error(str(e))
    out = Path(a.out) if a.out else default_out(a.scenario, label(a.arm, a.officer), a.seed, a.scale, a.variant,
                                                a.sites)
    cfg = RunConfig(scenario=a.scenario, arm=a.arm, out=out, seed=a.seed, scale=a.scale, sites=a.sites, policy=a.policy,
                    sets=sets, set_new=a.set_new, env=envs, end_s=a.end_s, drain_s=a.drain_s, step_s=a.step_s,
                    handling_s=a.handling_s, clock=a.clock, variant=a.variant, water=a.water, port_slot=a.port_slot,
                    binary=a.binary, measure=not a.no_measure and a.serve is None, backend=a.backend, model=a.model,
                    effort=a.effort or None, max_calls=a.max_calls, max_tokens=a.max_tokens, max_usd=a.max_usd,
                    batch_max=a.batch_max, call_timeout_s=a.call_timeout_s, allow_other_auth=a.allow_other_auth,
                    keep_prompts=not a.no_keep_prompts, quiet=a.quiet, preflight_from=a.preflight_from,
                    careful_table=a.careful_table, person=a.person, person_sets=parse_overrides(a.person_sets),
                    force=parse_force(a.force),
                    views=not a.no_views, officer=a.officer,
                    officer_model=a.officer_model, officer_effort=a.officer_effort,
                    officer_strong_model=a.officer_strong_model, officer_escalation=not a.officer_no_escalation,
                    officer_poll_s=a.officer_poll_s, officer_max_wakes=a.officer_max_wakes,
                    officer_max_wakes_per_hour=a.officer_max_wakes_per_hour,
                    officer_max_tokens=a.officer_max_tokens, officer_max_usd=a.officer_max_usd,
                    officer_turn_timeout_s=a.officer_turn_timeout_s,
                    officer_triage_batch_s=a.officer_triage_batch_s,
                    officer_triage_batch_alert_s=a.officer_triage_batch_alert_s,
                    officer_triage_lead_s=a.officer_triage_lead_s, officer_repeat_window_s=a.officer_repeat_window_s,
                    officer_heartbeat_s=a.officer_heartbeat_s, officer_watches=a.officer_watches,
                    serve=a.serve, rate=a.rate)
    # a SIGTERM stops the run the way an error does: written down, the episode and officer stopped
    # (a served run: it is the run's end, taken up between two requests)
    signal.signal(signal.SIGTERM, _end_served if a.serve is not None else _stop_on_term)
    info = run_episode(cfg)
    return 0 if info.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
