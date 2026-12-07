"""The what-if: ground truth for a run's decisions, from the run itself.

A headless episode is deterministic: the same scenario, seed, people and officer give the same
hour. So what a decision led to and what its alternatives would have led to can both be known:
run the same hour again with that one decision changed and everything after it left to the same
people and rules, and price both futures with the same measures. This tool does that for every
decision point of a run and says, for each, which option was best, what the option taken cost
against it, and what the option the officer advised would have cost.

    .venv/bin/python -m eval.headless.whatif <run dir> [--what person,officer|advice] [--max N] [--jobs J]
    .venv/bin/python -m eval.headless.whatif --summary <run dir> [<run dir> ...]

Decision points (eval/headless/arms.py records each in decisions.jsonl under `whatif`):

- **a held order** the person decided: send it, turn it down, or leave it to its deadline;
- **an alert** the person read: leave it, acknowledge it, or take one of the controls it offers;
- **a pattern** the person answered with a play: no play, the officer's recommended one, or the
  person's own table's;
- **a verdict of the officer** that kept an item from the person (`handled`, `turned_down`): the
  alternative is that it passed the item on (`escalated`), and the person decided it.

What is compared is the run's bottom line (eval/measure, `risk.bottom_line.usd`): value earned
less penalties, operating cost, the vehicles lost, and the expected harm and risk the hour bore.
An hour is chaotic: a vehicle freed a minute early takes another parcel, and the rest of the hour
differs. So a difference counts only above a **noise floor** measured on the run itself: a few
decisions are run again as taken but five seconds later (`delay`), and the median change among
those that changed the hour at all is the floor (never less than `--min-usd`; the median, because
where five seconds decide the outcome that change is the decision's stake and not churn). Within the floor of the best option a decision
is `right`; beyond it `wrong`, by that many dollars. The parcels whose fate differs are listed
with each option, so a reader sees whether the difference is the decision's own parcel or the
hour's churn.

The officer in the alternatives. A scripted officer (`fake`) is deterministic and simply runs
again. A model officer is not, and no model is called here: its recorded calls are served again
at their instants up to the decision (eval/headless/officer.py `ReplayOfficer`), and from there
the scripted officer takes the watch, in the alternative and in the option taken alike, so the
two differ by the decision only. The whole recorded run is first served again unchanged, and the
what-if goes on only if that reproduces the run's decisions (`reproduced`).

What this is not. It is the truth of this simulated hour under these prices, not of a real
operation; it judges an option by what followed with these same people deciding everything
after, so a good call can be undone by a later poor one; one seed is one draw of the hour's
harms; and it scores the decisions that were made, not the items nobody got to.
"""

from __future__ import annotations

import argparse
import json
import os
import queue
import shutil
import statistics
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from . import REPO, diskguard
from .arms import CAREFUL_TABLE
from .officer import recorded_calls

PY = sys.executable
OUT_NAME = "whatif.json"
FORK_DIR = "whatif"
# what a fork keeps once it is measured
KEEP = ("run.json", "decisions.jsonl", "measures.json", "model_calls.jsonl", "error.txt", "measure_error.txt")
SETTLED = ("handled", "turned_down")
VERSION = 1


# ---- the run that was ----------------------------------------------------------------------

def load_jsonl(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path) as f:
        return [json.loads(line) for line in f if line.strip()]


def config_of(run: dict) -> dict:
    """The configuration to run this run again: run.json's `config`, or, for a run from before it
    was written (2026-12-07), what run.json says of it."""
    if isinstance(run.get("config"), dict):
        return dict(run["config"])
    op = run.get("operator") or {}
    person = op.get("person") if isinstance(op.get("person"), dict) else {}
    off = run.get("officer") if isinstance(run.get("officer"), dict) else None
    kind = "none"
    if off is not None:
        kind = "ai" if off.get("kind") == "model" else ("fake-instant" if off.get("timing") == "instant" else "fake")
        if off.get("patterns") is False and kind != "fake-instant":
            kind += "-items"
    sets = {**(run.get("policy_overrides") or {}), **(run.get("sites_overrides") or {})}
    cfg: dict[str, Any] = {
        "scenario": run["scenario"], "arm": run["operator_arm"], "seed": run.get("seed"),
        "scale": run.get("scale", 1.0), "sites": run.get("sites_asked") or run.get("sites") or 1,
        "policy": run.get("policy"), "sets": sets, "env": dict(run.get("env_overrides") or {}),
        "step_s": run.get("step_s", 5.0), "clock": run.get("clock", "charged"),
        "variant": run.get("variant", "base"), "officer": kind,
        "person": person.get("person") or "ideal", "person_sets": dict(person.get("sets") or {}),
    }
    if run.get("orders_until_s") is not None and run.get("orders_until_s") != run.get("duration_s"):
        cfg["end_s"] = run["orders_until_s"]
    if str(run.get("drain_from") or "").startswith("given"):
        cfg["drain_s"] = run.get("drain_s")
    table = (op.get("table") or {}).get("path")
    if run["operator_arm"] == "careful" and table and Path(table) != CAREFUL_TABLE:
        cfg["careful_table"] = table
    if (run.get("water") or {}).get("water") in ("off", "none", "still water"):
        cfg["water"] = "off"
    return cfg


def person_points(decisions: list[dict]) -> list[dict]:
    """The person's decision points of a run, each once, in the order they were decided."""
    seen: dict[str, dict] = {}
    for d in decisions:
        w = d.get("whatif")
        if not isinstance(w, dict) or not w.get("point") or w["point"] in seen:
            continue
        seen[w["point"]] = {"who": "person", "point": w["point"], "item": d.get("item"), "kind": d.get("kind"),
                            "t_s": float(w.get("t_s", d.get("t_s"))), "options": list(w.get("options") or []),
                            "taken": w.get("taken"), "advised": w.get("advised"),
                            "advice": advice_line(d.get("card")), "parcel": d.get("parcel")}
    return sorted(seen.values(), key=lambda p: p["t_s"])


def advice_line(card: dict | None) -> str | None:
    tri = (card or {}).get("triage")
    rec = tri.get("recommendation") if isinstance(tri, dict) else None
    return str(rec).strip().splitlines()[0] if isinstance(rec, str) and rec.strip() else None


def officer_points(calls: list[dict]) -> list[dict]:
    """The officer's verdicts that kept an item from the person, from its recorded calls: each
    with its place among the calls (a replay serves the calls before it, and it)."""
    out = []
    n_of: dict[str, int] = {}
    for i, c in enumerate(calls):
        if c.get("name") != "triage_item" or not isinstance(c.get("input"), dict):
            continue
        item = str(c["input"].get("item"))
        n = n_of.get(item, 0)
        n_of[item] = n + 1
        if c.get("is_error") or c["input"].get("verdict") not in SETTLED or c.get("forced"):
            continue
        out.append({"who": "officer", "point": f"officer:{item}#{n}", "item": item, "t_s": float(c["at"]),
                    "options": [c["input"]["verdict"], "escalated"], "taken": c["input"]["verdict"],
                    "advised": None, "note": str(c["input"].get("note") or "")[:200], "call": i,
                    "settled": c.get("settled")})
    return out


def sample(points: list[dict], n: int | None) -> list[dict]:
    """At most `n` of the points, spread evenly over the run."""
    if n is None or len(points) <= n:
        return points
    if n <= 0:
        return []
    step = len(points) / n
    return [points[int(i * step)] for i in range(n)]


def option_ids(p: dict) -> list[str]:
    """The options to run for a point: its own, and what the officer advised where that is another
    (two controls together). `later` (look again) is how it was taken, never an alternative."""
    opts = [o for o in p["options"] if o != "later"]
    adv = p.get("advised")
    if adv and adv not in opts and adv.startswith("control:"):
        opts.append(adv)
    return opts


# ---- one fork ------------------------------------------------------------------------------

def outcome(run_dir: Path) -> dict | None:
    """What a run came to: its bottom line and lines, its jobs by state, each parcel's state."""
    path = run_dir / "measures.json"
    if not path.exists():
        return None
    m = json.loads(path.read_text())
    bl = ((m.get("risk") or {}).get("bottom_line")) or {}
    if not isinstance(bl.get("usd"), (int, float)):
        return None
    return {"usd": float(bl["usd"]), "lines_usd": bl.get("lines_usd"),
            "jobs_by_state": (m.get("value") or {}).get("jobs_by_state"),
            "parcels": {k: v.get("state") for k, v in (m.get("parcels") or {}).items() if isinstance(v, dict)}}


def before(decisions: list[dict], t: float) -> list[tuple]:
    """The decisions recorded before the instant `t` (records carry their time to the millisecond)."""
    t = round(t, 3)
    return [(d.get("t_s"), d.get("item"), d.get("action")) for d in decisions if float(d.get("t_s") or 0.0) < t - 1e-6]


def run_one(spec_path: str) -> int:
    """One fork, in its own process: the run, its measures, and its bulk removed."""
    from .run import RunConfig, run_episode

    spec = json.loads(Path(spec_path).read_text())
    kw = dict(spec["config"])
    kw["out"] = Path(spec["out"])
    kw["quiet"] = True
    cfg = RunConfig(**kw)
    info = run_episode(cfg)
    if not spec.get("keep"):
        for child in Path(spec["out"]).iterdir():
            if child.name in KEEP:
                continue
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
    return 0 if info.get("ok") else 1


class Forks:
    """The forks of one run: each a run of the base's configuration with a decision forced (and,
    for a recorded officer, its calls served again to the decision), in a process of its own."""

    def __init__(self, base_dir: Path, base_cfg: dict, jobs: int, keep: bool, replay: bool):
        self.base_dir = base_dir
        self.cfg = base_cfg
        self.keep = keep
        self.replay = replay
        self.jobs = max(1, int(jobs))
        self.slots: queue.Queue[int] = queue.Queue()
        for s in range(self.jobs):
            self.slots.put(s)
        self.root = base_dir / FORK_DIR
        self.root.mkdir(exist_ok=True)

    def spec(self, name: str, force: dict[str, str] | None = None, calls: int | None = None,
             until_s: float | None = None) -> dict:
        cfg = {**self.cfg, "force": dict(force or {}), "variant": "whatif", "measure": True}
        if self.replay:
            cfg.update({"replay_from": str(self.base_dir), "replay_calls": calls, "replay_until_s": until_s})
        return {"name": name, "out": str(self.root / name), "config": cfg, "keep": self.keep}

    def _run(self, spec: dict) -> dict:
        out = Path(spec["out"])
        done = out / "run.json"
        if done.exists() and (out / "measures.json").exists() and not spec.get("again"):
            try:
                old = json.loads(done.read_text())
                if old.get("ok") and (old.get("whatif") or {}).get("force", {}) == spec["config"]["force"]:
                    return spec  # kept from an earlier pass
            except ValueError:
                pass
        room, why = diskguard.check()
        if not room:
            spec["error"] = f"not run: {why}"
            return spec
        out.mkdir(parents=True, exist_ok=True)
        slot = self.slots.get()
        try:
            cfg = {**spec["config"], "port_slot": slot}
            sp = out.parent / f"{spec['name']}.spec.json"
            sp.write_text(json.dumps({**spec, "config": cfg}))
            p = subprocess.run([PY, "-m", "eval.headless.whatif", "--one", str(sp)], cwd=REPO, capture_output=True,
                               text=True, env={**os.environ, "PYTHONUNBUFFERED": "1"})
            sp.unlink(missing_ok=True)
            if p.returncode != 0:
                spec["error"] = (p.stderr or p.stdout or "failed").strip()[-600:]
        finally:
            self.slots.put(slot)
        return spec

    def run(self, specs: list[dict], say=None) -> None:
        with ThreadPoolExecutor(max_workers=self.jobs) as pool:
            for i, s in enumerate(pool.map(self._run, specs), 1):
                if say:
                    say(f"  {i}/{len(specs)} {s['name']}{' FAILED: ' + s['error'] if s.get('error') else ''}")


def name_of(point: str, option: str) -> str:
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "_" for ch in f"{point}={option}")
    return safe[:120]


# ---- the what-if of a run ------------------------------------------------------------------

def whatif(run_dir: Path, what: tuple[str, ...] = ("person", "officer"), max_points: int | None = None,
           jobs: int = 4, nulls: int = 8, delay_s: float = 5.0, min_usd: float = 1.0, keep: bool = False,
           say=print, only: tuple[str, ...] = ()) -> dict:
    run_dir = run_dir.resolve()
    run = json.loads((run_dir / "run.json").read_text())
    if not run.get("ok"):
        raise ValueError(f"{run_dir} is not a whole run: {run.get('error')}")
    cfg = config_of(run)
    for k in ("force", "replay_from", "replay_calls", "replay_until_s"):
        cfg.pop(k, None)
    if cfg["arm"] not in ("careful", "cautious", "careless", "careful-follows"):
        what = tuple(w for w in what if w not in ("person", "advice"))
    model = (run.get("officer") or {}).get("kind") == "model" and not (run.get("officer") or {}).get("replayed")
    base_dec = load_jsonl(run_dir / "decisions.jsonl")
    calls = recorded_calls(run_dir)
    forks = Forks(run_dir, cfg, jobs, keep, replay=model)
    out: dict[str, Any] = {"version": VERSION, "run": str(run_dir), "scenario": run["scenario"], "seed": run.get("seed"),
                           "arm": run.get("arm"), "officer": (run.get("officer") or {}).get("kind"),
                           # a day drawn from its seed, or a situation written by hand (run.json)
                           "situation": run.get("situation") or "scripted",
                           "day": (run.get("generated") or {}).get("day"),
                           "how": ("the recorded officer's calls served again to each decision, the scripted officer "
                                   "after it, in every option" if model else "the same run again with one decision forced")}
    # the run again as it was: needed where its decisions carry no points (a run from before
    # 2026-12-07) or its officer was a model (does the recording reproduce it?)
    ref_dir, ref_dec = run_dir, base_dec
    if model or not any(isinstance(d.get("whatif"), dict) for d in base_dec):
        say("running the run again as it was")
        again = forks.spec("_again")
        forks.run([again])
        ref_dir = Path(again["out"])
        ref_dec = load_jsonl(ref_dir / "decisions.jsonl")
        same = [(d.get("t_s"), d.get("item"), d.get("action")) for d in base_dec] == \
               [(d.get("t_s"), d.get("item"), d.get("action")) for d in ref_dec]
        out["reproduced"] = same and not again.get("error")
        if not out["reproduced"]:
            out["error"] = again.get("error") or ("the run did not come out the same again (its decisions differ): "
                                                  "no what-if is drawn from it")
            return out
    base_out = outcome(ref_dir) or outcome(run_dir)
    if base_out is None:
        raise ValueError(f"{ref_dir} has no measures: run eval.measure on it first")
    out["base"] = {"usd": base_out["usd"], "lines_usd": base_out["lines_usd"]}

    points: list[dict] = []
    mine = [p for p in person_points(ref_dec) if not only or p["point"].startswith(only)]
    if "person" in what:
        points += sample(mine, max_points)
    elif "advice" in what:
        # only where the officer took a stance on the item the person decided
        points += sample([p for p in mine if p.get("advised")], max_points)
    if "officer" in what:
        points += sample(officer_points(calls), max_points)
    points.sort(key=lambda p: p["t_s"])
    out["points_found"] = {"person": len(person_points(ref_dec)), "officer": len(officer_points(calls))}

    def replay_args(p: dict) -> dict:
        if not model:
            return {}
        if p["who"] == "officer":
            return {"calls": p["call"] + 1, "until_s": p["t_s"]}
        return {"calls": sum(1 for c in calls if c["at"] < p["t_s"] - 1e-9), "until_s": p["t_s"]}

    specs: list[dict] = []
    for p in points:
        p["forks"] = {}
        for o in option_ids(p):
            if o == p["taken"] and not model:
                continue  # the run itself
            s = forks.spec(name_of(p["point"], o), {} if o == p["taken"] else {p["point"]: o}, **replay_args(p))
            p["forks"][o] = s
            specs.append(s)
        if model and p["taken"] not in p["forks"]:
            # taken another way (`later`, two controls together): the run as it went, handed over alike
            s = forks.spec(name_of(p["point"], "taken"), {}, **replay_args(p))
            p["forks"][p["taken"]] = s
            specs.append(s)
    person = [p for p in points if p["who"] == "person"]
    # the nulls: decisions that had an alternative, anywhere in the run, taken as they were but later
    null_of = [dict(p) for p in sample([p for p in person_points(ref_dec) if len(option_ids(p)) > 1], nulls)]
    for p in null_of:
        p["null"] = forks.spec(name_of(p["point"], "delay"), {p["point"]: f"delay:{delay_s:g}"}, **replay_args(p))
        specs.append(p["null"])
        if model:
            # against the run as it went, handed over to the scripted officer at the same instant
            p["null_ref"] = forks.spec(name_of(p["point"], "taken"), {}, **replay_args(p))
            if not any(s["name"] == p["null_ref"]["name"] for s in specs):
                specs.append(p["null_ref"])
    say(f"{len(points)} decision points ({len(person)} the person's, {len(points) - len(person)} the officer's), "
        f"{len(specs)} runs")
    forks.run(specs, say)

    # each option's outcome, the floor, the verdicts
    null_changes: list[float] = []
    for p in points:
        res: dict[str, Any] = {}
        for o, s in p.pop("forks").items():
            oc = None if s.get("error") else outcome(Path(s["out"]))
            if oc is None:
                res[o] = {"error": s.get("error") or "no measures"}
                continue
            same = before(load_jsonl(Path(s["out"]) / "decisions.jsonl"), p["t_s"]) == before(ref_dec, p["t_s"])
            res[o] = {"usd": oc["usd"], "same_before": same, "_parcels": oc["parcels"], "lines_usd": oc["lines_usd"]}
        if p["taken"] not in res:
            res[p["taken"]] = {"usd": base_out["usd"], "same_before": True, "_parcels": base_out["parcels"],
                               "lines_usd": base_out["lines_usd"], "the_run": True}
        p["results"] = res
    for p in null_of:
        oc = None if p["null"].get("error") else outcome(Path(p["null"]["out"]))
        ref = outcome(Path(p["null_ref"]["out"])) if model else base_out
        if oc is not None and ref is not None:
            null_changes.append(abs(oc["usd"] - ref["usd"]))
    # the median of the nulls that changed the hour at all: a delay that changed nothing says
    # nothing of how far the hour moves when it does move, and where five seconds decide the
    # outcome (a pack failing in flight) that one change is the decision's stake, not churn
    moved = [x for x in null_changes if x > 0.005]
    floor = max(float(min_usd), statistics.median(moved) if moved else 0.0)
    out["floor_usd"] = round(floor, 2)
    out["null_changes_usd"] = sorted(round(x, 2) for x in null_changes)
    out["floor_from"] = (f"the median change in the bottom line from taking a decision as it was taken, {delay_s:g} s "
                         f"later, over the {len(moved)} of {len(null_changes)} such runs that changed the hour at "
                         f"all; at least ${min_usd:g}")
    for p in points:
        judge(p, floor)
    out["points"] = points
    out["summary"] = summarise_points(points, out["floor_usd"])
    (run_dir / OUT_NAME).write_text(json.dumps(out, indent=1) + "\n")
    return out


def judge(p: dict, floor: float) -> None:
    """A point's verdicts from its options' outcomes."""
    res = p["results"]
    ok = {o: r for o, r in res.items() if "usd" in r and r.get("same_before", True)}
    taken = ok.get(p["taken"])
    ref = (taken or {}).get("_parcels") or {}
    for o, r in res.items():
        parcels = r.pop("_parcels", None)
        if parcels is not None and o != p["taken"]:
            diff = sorted(k for k in set(parcels) | set(ref) if parcels.get(k) != ref.get(k))
            r["parcels_changed"] = len(diff)
            r["parcels"] = {k: [ref.get(k), parcels.get(k)] for k in diff[:8]}
            own = p.get("parcel")
            if own:
                r["own_parcel"] = [ref.get(own), parcels.get(own)]
        if "usd" in r and taken is not None:
            r["vs_taken_usd"] = round(r["usd"] - taken["usd"], 2)
        if o != p["taken"] and abs(r.get("vs_taken_usd") or 0.0) <= floor:
            r.pop("lines_usd", None)  # the lines are kept where the option differs by more than the floor
    if len(res) < 2:
        p["verdict"] = "no alternative"  # the item offered nothing else to do
        return
    if taken is None or len(ok) < 2:
        p["verdict"] = "not scored"
        p["why"] = "the option taken or every alternative failed to run or did not reproduce the run before it"
        return
    best = max(ok, key=lambda o: ok[o]["usd"])
    p["best"] = best
    if p["who"] == "officer":
        d = ok.get("escalated", {}).get("usd")
        if d is None:
            p["verdict"] = "not scored"
            return
        gain = round(d - taken["usd"], 2)  # what passing it on would have gained
        p["passing_on_usd"] = gain
        p["verdict"] = "missed" if gain > floor else "right" if gain < -floor else "no difference"
        return
    p["regret_usd"] = round(ok[best]["usd"] - taken["usd"], 2)
    p["verdict"] = "wrong" if p["regret_usd"] > floor else "right"
    adv = p.get("advised")
    if adv is None:
        p["advice_verdict"] = "no stance"
        return
    cands = [o for o in ("leave", "ack") if o in ok] if adv == "nocontrol" else [adv] if adv in ok else []
    if p["taken"] == "later" and adv == "nocontrol":
        cands.append("later")
    cands = [o for o in cands if o in ok]
    if not cands:
        p["advice_verdict"] = "not scored"
        return
    adv_usd = max(ok[o]["usd"] for o in cands)
    p["advice_regret_usd"] = round(ok[best]["usd"] - adv_usd, 2)
    p["advice_verdict"] = "wrong" if p["advice_regret_usd"] > floor else "right"
    p["followed"] = p["taken"] in cands


RIDE = ("leave", "ack", "none", "later")


def stakes(points: list[dict], floor: float) -> dict:
    """Whether the person's alerts and plays had anything riding on them, and which way: of each
    point's options, those that act (a control, a play) against those that let it ride (leave it,
    acknowledge it, no play). A point is `staked` when its best and worst options differ by more
    than the noise floor; then acting was right, riding was right, or the best of each was within
    the floor (`either`). An item is counted once, at the decision with the most at stake."""
    best: dict[str, dict] = {}
    for p in points:
        if p["who"] != "person" or not str(p["point"]).startswith(("alert", "incident")):
            continue
        usd = {o: (0.0 if o == p["taken"] else r.get("vs_taken_usd")) for o, r in p["results"].items()}
        usd = {o: v for o, v in usd.items() if v is not None}
        act = [v for o, v in usd.items() if o not in RIDE]
        ride = [v for o, v in usd.items() if o in RIDE]
        if len(usd) < 2:
            continue
        spread = max(usd.values()) - min(usd.values())
        kind = ("none" if spread <= floor else "either" if not act or not ride or abs(max(act) - max(ride)) <= floor
                else "act" if max(act) > max(ride) else "ride")
        took = "ride" if p["taken"] in RIDE else "act"
        row = {"spread_usd": round(spread, 2), "answer": kind, "took": took}
        if spread >= best.get(str(p["item"]), {"spread_usd": -1})["spread_usd"]:
            best[str(p["item"])] = row
    rows = list(best.values())
    staked = [r for r in rows if r["answer"] != "none"]
    sided = [r for r in staked if r["answer"] in ("act", "ride")]
    return {"items": len(rows), "staked": len(staked),
            "act_right": sum(1 for r in sided if r["answer"] == "act"),
            "ride_right": sum(1 for r in sided if r["answer"] == "ride"),
            "either": len(staked) - len(sided),
            "took_act": sum(1 for r in sided if r["took"] == "act"),
            "took_the_right_kind": sum(1 for r in sided if r["took"] == r["answer"]),
            "at_stake_usd": round(sum(r["spread_usd"] for r in staked), 2)}


def summarise_points(points: list[dict], floor: float | None = None) -> dict:
    def tally(xs: list[dict], key: str, usd: str) -> dict:
        c: dict[str, Any] = {"n": len(xs)}
        for x in xs:
            c[x[key]] = c.get(x[key], 0) + 1
        # dollars once per item: an item decided twice the wrong way lost its stake once
        worst: dict[str, float] = {}
        for x in xs:
            if x[key] in ("wrong", "missed"):
                worst[str(x["item"])] = max(worst.get(str(x["item"]), 0.0), float(x.get(usd) or 0.0))
        c["usd"] = round(sum(worst.values()), 2)
        return c
    person = [p for p in points if p["who"] == "person" and p.get("verdict") != "no alternative"]
    # advice once per item and stance: the last time the person decided it with that advice on its card
    last: dict[tuple, dict] = {}
    for p in person:
        if p.get("advice_verdict") not in (None, "no stance"):
            last[(p["item"], p["advised"])] = p
    advice = list(last.values())
    officer = [p for p in points if p["who"] == "officer"]
    return {**({} if floor is None else {"stakes": stakes(points, floor)}),
            "person": tally(person, "verdict", "regret_usd"),
            "advice": {**tally(advice, "advice_verdict", "advice_regret_usd"),
                       "no_stance": sum(1 for p in person if p.get("advice_verdict") == "no stance"),
                       "followed": sum(1 for p in advice if p.get("followed")),
                       "wrong_and_followed": sum(1 for p in advice if p.get("followed") and p["advice_verdict"] == "wrong")},
            "officer_settled": tally(officer, "verdict", "passing_on_usd")}


def summarise(paths: list[Path]) -> dict:
    """The what-ifs of several runs as one table: per run, and summed by (arm, officer)."""
    rows = []
    for d in paths:
        f = d / OUT_NAME if d.is_dir() else d
        if not f.exists():
            continue
        w = json.loads(f.read_text())
        if "situation" not in w:
            try:
                rj = json.loads((Path(w["run"]) / "run.json").read_text())
                w["situation"], w["day"] = rj.get("situation") or "scripted", (rj.get("generated") or {}).get("day")
            except (OSError, ValueError):
                pass
        if w.get("points") is not None and w.get("floor_usd") is not None:
            w["summary"] = summarise_points(w["points"], w["floor_usd"])
        rows.append({"run": w["run"], "scenario": w["scenario"], "seed": w.get("seed"), "arm": w.get("arm"),
                     "officer": w.get("officer"), "reproduced": w.get("reproduced"), "error": w.get("error"),
                     "floor_usd": w.get("floor_usd"), "summary": w.get("summary"),
                     "situation": w.get("situation"), "day": w.get("day")})
    total: dict[str, dict] = {}
    for r in rows:
        if not r["summary"]:
            continue
        # generated days and scripted situations are never summed together
        t = total.setdefault(f"{r.get('situation') or 'scripted'}: {r['arm']}", {})
        for part, c in r["summary"].items():
            tp = t.setdefault(part, {})
            for k, v in c.items():
                tp[k] = round(tp.get(k, 0) + v, 2)
    return {"runs": rows, "by_arm": total}


def render(w: dict) -> str:
    if w.get("error"):
        return f"{w['scenario']} {w.get('arm')}: {w['error']}"
    lines = [f"{w['scenario']} seed {w.get('seed')} {w.get('arm')}: bottom line ${w['base']['usd']:,.2f}, "
             f"noise floor ${w['floor_usd']:,.2f} ({w['how']})"]
    if w.get("day"):
        lines.append(f"  the day drawn: {w['day']}")
    for p in w["points"]:
        opts = ", ".join(f"{o} {r['vs_taken_usd']:+,.2f}" if "vs_taken_usd" in r and o != p["taken"]
                         else f"{o} (failed)" if "error" in r else f"[{o}]" for o, r in p["results"].items())
        if p["who"] == "officer":
            lines.append(f"  {p['t_s']:7.0f} s  officer {p['taken']:<11} {p['item']:<34} {p['verdict']:<13} {opts}")
        else:
            adv = "" if p.get("advice_verdict") in (None, "no stance") else \
                f" | advised {p['advised']}: {p['advice_verdict']}" + (", followed" if p.get("followed") else "")
            lines.append(f"  {p['t_s']:7.0f} s  person  {str(p['taken']):<11} {str(p['item']):<34} {p['verdict']:<13} {opts}{adv}")
    s = w["summary"]
    if s.get("stakes"):
        lines.append(f"  at stake (alerts and plays, once an item): {s['stakes']}")
    lines.append(f"  the person: {s['person']}")
    lines.append(f"  the officer's advice: {s['advice']}")
    lines.append(f"  what the officer settled: {s['officer_settled']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m eval.headless.whatif", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("runs", nargs="*", help="run directories (each with run.json, decisions.jsonl, measures.json)")
    ap.add_argument("--one", default=None, help=argparse.SUPPRESS)
    ap.add_argument("--summary", action="store_true", help="only sum the what-ifs these runs already have")
    ap.add_argument("--what", default="person,officer",
                    help="whose decisions: person (every decision the person made), advice (only those the officer "
                         "took a stance on), officer (what it settled itself); default person,officer")
    ap.add_argument("--max", type=int, default=None, dest="max_points",
                    help="at most this many of the person's points and of the officer's, spread over the run")
    ap.add_argument("--only", default="", help="only the person's points on these kinds of item, by prefix: "
                                               "alert,incident (the protective actions), intent (held orders)")
    ap.add_argument("--jobs", type=int, default=4, help="runs at once (default 4, at most 8)")
    ap.add_argument("--nulls", type=int, default=8, help="decisions run again as taken but later, for the noise floor")
    ap.add_argument("--delay-s", type=float, default=5.0, help="how much later (default 5 s)")
    ap.add_argument("--min-usd", type=float, default=1.0, help="the least noise floor (default $1)")
    ap.add_argument("--keep", action="store_true", help="keep each fork's whole run directory (logs and all)")
    ap.add_argument("--json", action="store_true", help="print the summary as JSON")
    a = ap.parse_args(argv)
    if a.one:
        return run_one(a.one)
    if not a.runs:
        ap.error("name at least one run directory")
    paths = [Path(r) for r in a.runs]
    if not a.summary:
        for d in paths:
            w = whatif(d, what=tuple(x.strip() for x in a.what.split(",") if x.strip()), max_points=a.max_points,
                       jobs=min(8, a.jobs), nulls=a.nulls, delay_s=a.delay_s, min_usd=a.min_usd, keep=a.keep,
                       only=tuple(x.strip() for x in a.only.split(",") if x.strip()),
                       say=lambda m: print(m, file=sys.stderr, flush=True))
            if w.get("error"):
                (d.resolve() / OUT_NAME).write_text(json.dumps(w, indent=1) + "\n")
            print(render(w), flush=True)
    s = summarise(paths)
    if a.json:
        print(json.dumps(s, indent=1))
    elif len(paths) > 1 or a.summary:
        for arm, t in s["by_arm"].items():
            print(f"{arm}: " + "; ".join(f"{k} {v}" for k, v in t.items()))
    return 0


if __name__ == "__main__":
    sys.exit(main())
