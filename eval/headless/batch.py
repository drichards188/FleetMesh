"""A batch of headless runs: scenarios x seeds x scales x sites x variants x arms x officers, a few
at a time.

    python -m eval.headless.batch --scenarios harbour-city --seeds 11-13 --scales 0.5 \\
        --arms silent,approve-all,reject-all,careful --end-s 1800 --parallel 4
    python -m eval.headless.batch --config eval/headless/batches/site-sweep.toml --parallel 12
    python -m eval.headless.batch --config batch.toml --arms ai --only-variants base --parallel-ai 1
    python -m eval.headless.batch --config batch.toml --arms ai,silent --officers none,ai --only-variants base

Each run is its own process (`python -m eval.headless.run`, its output in the run directory's
`runner.log`) with its own working directory. A batch is resumable: a run directory whose
run.json says `ok` is skipped unless `--rerun`. Runs that call a model (the ai arm, or the ai
officer) run with their own, lower, parallelism (`--parallel-ai`, default 1) inside the overall
`--parallel`, so a batch does not fan out a burst of model calls. `--parallel` has no cap of its
own: an episode's port block is a label only (eval/headless/run.py PORT_SLOTS), so runs beyond
the nine blocks share labels. At the end `eval.measure.compare` is called on the batch's runs when
that package is there (its answer in `compare.json`), and `batch.json` says what ran.

The officer (eval/headless/officer.py): `--officers none,ai` (or `officers = [...]` in the file)
crosses every arm with each officer kind: `none` is the person alone, `ai` the person with the AI
watch officer, `fake` a deterministic stand-in for it. A run with an officer is filed, and grouped
by eval.measure, under the arm with the officer named (`ai+officer`, `silent+officer`,
`careful+fake-officer`); such a name may also be given in `--arms` directly. The officer's model
and budgets are the `[officer]` table's (or `--officer-model`, `--officer-max-usd`, ...).

One preflight for the batch: before the first run that needs the model CLI as the ai arm, the
batch checks the CLI and its login with one one-line model call and writes `preflight.json`; each
run then checks the CLI's version and login only (`--preflight-from`), so a batch of model runs
spends one check call, not one a run. If that check fails, no model run starts.

`--only-variants a,b` runs only the named variants of the config file (others are left for later
invocations of the same batch directory: the model arms on the base policy only, say).

The batch directory holds `<variant>/<arm>/<scenario>-s<seed>-x<scale>/`, one run directory each
(`<arm>` with the officer named where there is one, and `-sites<N>` after the scale where the run
has more than one site: eval/headless/run.py `--sites`, eval/headless/sites.py).

A config file (TOML); every key is optional and the command line overrides it:

    out = "logs/headless/batches/m85"
    scenarios = ["harbour-city"]
    seeds = "11-13"              # or [11, 12, 13]; default: each scenario's own seed
    scenario_seeds = { "harbour-city-day" = [11, 12, 13] }   # a scenario's own, over `seeds`
    scales = [0.5]
    sites = [1, 2, 4]            # the drone hubs copied (default [1]); crossed with scales
    arms = ["silent", "approve-all", "reject-all", "careful", "ai"]
    officers = ["none", "ai"]    # default ["none"]
    end_s = 1800                 # default: each scenario's duration
    step_s = 5
    handling_s = 10
    clock = "charged"
    parallel = 4
    parallel_ai = 1
    baseline = "base/silent"     # for eval.measure.compare
    careful_table = "eval/headless/careful.toml"

    [ai]                         # the ai arm (eval/headless/operator_ai.py)
    backend = "claude"
    model = "sonnet"
    effort = "medium"
    max_calls = 300

    [officer]                    # the ai officer (eval/headless/officer.py)
    model = "sonnet"
    effort = "medium"
    max_usd = 30
    sites = [1, 4, 8]            # the model officer only at these sizes (default: every size),
    seeds = [11, 12]             # and these seeds (default: every seed): to bound model spend

    parallel_sites = 16          # the most sites running at once, each run counting its sites
                                 # (two 8-site runs, or four of 4 sites; default: no bound)

    [[variant]]
    name = "base"

    [[variant]]
    name = "m85"
    policy = "sim/policy.toml"   # default: the scenario's
    set = { "risk.marginal_from" = 0.85 }
    env = { }
    run = { handling_s = 30 }    # the run's own options (end_s, drain_s, handling_s, ...), over the batch's
    seeds = [21, 22]             # only at these seeds and sites (default: the batch's): a repeat of a
    sites = [4]                  # few cells, or a setting tried at one size

`drain_s` (and `--drain-s`): after the order window each run goes on with no new order until
every order placed in it is due (eval/headless/run.py); by default the longest due window of the
scenario's demand.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
import time
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import REPO, diskguard
from .arms import ARMS
from .officer import OFFICERS, label, parse_label
from .run import (PORT_SLOTS, PY, PolicyOverrideError, add_run_args, dump_value, parse_env, parse_overrides,
                  scenario_info, size_tag)

RUN_KEYS = ("end_s", "drain_s", "step_s", "handling_s", "clock", "binary", "careful_table", "person",
            "officer_watches")
AI_KEYS = ("backend", "model", "effort", "max_calls", "max_tokens", "max_usd", "batch_max", "call_timeout_s")
# the [officer] table's keys, and the run's options they become (`--officer-<key>`)
OFFICER_KEYS = ("model", "effort", "strong_model", "poll_s", "max_wakes", "max_wakes_per_hour", "max_tokens", "max_usd",
                "turn_timeout_s", "triage_batch_s", "triage_batch_alert_s", "triage_lead_s", "repeat_window_s",
                "heartbeat_s")
MAX_PARALLEL = 64


@dataclass
class Variant:
    name: str = "base"
    policy: str | None = None
    sets: dict[str, Any] = field(default_factory=dict)
    set_new: bool = False
    env: dict[str, str] = field(default_factory=dict)
    # the run's own options for this variant (RUN_KEYS: `handling_s = 30`), over the batch's
    run: dict[str, Any] = field(default_factory=dict)
    # only at these seeds and site counts (default: the batch's): a variant that repeats a few
    # cells, or tries a setting at one size
    seeds: list[int] | None = None
    sites: list[int] | None = None
    # only these arms, each named as it is filed (`careful+fake-officer`; default: the batch's)
    arms: list[str] | None = None


@dataclass
class Job:
    scenario: str
    seed: int
    scale: float
    variant: Variant
    arm: str
    out: Path
    officer: str = "none"
    sites: int = 1

    @property
    def group(self) -> str:
        """The arm as the run is filed and grouped: with the officer named when there is one."""
        return label(self.arm, self.officer)

    @property
    def label(self) -> str:
        return f"{self.variant.name}/{self.group}/{self.scenario}-s{self.seed}-{size_tag(self.scale, self.sites)}"

    def uses_model(self, cfg: dict) -> bool:
        """Whether the run calls a model (the ai arm on a real backend, or the ai officer)."""
        return (self.officer in ("ai", "ai-items")
                or (self.arm == "ai" and (cfg.get("ai") or {}).get("backend", "claude") != "fake"))


def parse_seeds(v: Any) -> list[int] | None:
    """`11,12`, `1-10`, `[1, 2]`, a number; None for the scenarios' own."""
    if v is None or v == "":
        return None
    if isinstance(v, int) and not isinstance(v, bool):
        return [v]
    if isinstance(v, list):
        out: list[int] = []
        for x in v:
            out += parse_seeds(x) or []
        return out
    out = []
    for part in str(v).split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, b = part.split("-", 1)
            lo, hi = int(a), int(b)
            if hi < lo:
                raise ValueError(f"seeds {part!r}: the range runs backwards")
            out += list(range(lo, hi + 1))
        else:
            out.append(int(part))
    return out


def _whole(x: Any) -> int:
    """A site count: a whole number (`4`, `"4"`, `4.0`), never a fraction."""
    f = float(x)
    if not f.is_integer():
        raise ValueError(f"sites are whole numbers, not {x!r}")
    return int(f)


def _list(v: Any, cast=str) -> list:
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [cast(x) for x in v]
    return [cast(x.strip()) for x in str(v).split(",") if x.strip()]


def variants_of(raw: list[dict]) -> list[Variant]:
    out = []
    for v in raw:
        unknown = set(v) - {"name", "policy", "set", "set_new", "env", "run", "seeds", "sites", "arms"}
        if unknown:
            raise ValueError(f"variant {v.get('name')!r}: unknown key(s) {sorted(unknown)}")
        if not v.get("name"):
            raise ValueError("every [[variant]] has a name")
        sets = v.get("set") or {}
        if not isinstance(sets, dict):
            raise ValueError(f"variant {v['name']}: set is a table of key.path = value")
        run = v.get("run") or {}
        if not isinstance(run, dict) or set(run) - set(RUN_KEYS) - {"person_set"}:
            raise ValueError(f"variant {v['name']}: run is a table of {', '.join(RUN_KEYS)}")
        for k in ("seeds", "sites"):
            if k in v and not (isinstance(v[k], list) and all(isinstance(x, int) for x in v[k])):
                raise ValueError(f"variant {v['name']}: {k} is a list of whole numbers")
        out.append(Variant(name=str(v["name"]), policy=v.get("policy"), sets=dict(sets),
                           set_new=bool(v.get("set_new", False)),
                           env={str(k): str(x) for k, x in (v.get("env") or {}).items()},
                           run=dict(run), seeds=v.get("seeds"), sites=v.get("sites"),
                           arms=None if v.get("arms") is None else [str(a) for a in v["arms"]]))
    names = [v.name for v in out]
    if len(set(names)) != len(names):
        raise ValueError(f"variant names repeat: {names}")
    return out


def plan(cfg: dict) -> list[Job]:
    """Every job of the batch, in the order they are started (cheap arms first within a cell)."""
    out = Path(cfg["out"])
    jobs = []
    for variant in cfg["variants"]:
        for scenario in cfg["scenarios"]:
            sc = scenario_info(scenario)
            # a scenario's own seeds in the batch (`scenario_seeds`: one with draws on several
            # days), else the batch's, else the scenario's own
            seeds = (cfg.get("scenario_seeds") or {}).get(scenario) or cfg["seeds"] or [sc["seed"]]
            for seed in seeds:
                if variant.seeds is not None and int(seed) not in variant.seeds:
                    continue
                for scale in cfg["scales"]:
                    for sites in cfg.get("sites") or [1]:
                        if variant.sites is not None and int(sites) not in variant.sites:
                            continue
                        for arm, officer in arm_officers(cfg):
                            if not model_officer_here(cfg, officer, int(seed), int(sites)):
                                continue
                            if variant.arms is not None and label(arm, officer) not in variant.arms:
                                continue
                            job_out = (out / variant.name / label(arm, officer)
                                       / f"{scenario}-s{seed}-{size_tag(float(scale), int(sites))}")
                            jobs.append(Job(scenario, int(seed), float(scale), variant, arm, job_out, officer,
                                            int(sites)))
    return jobs


def model_officer_here(cfg: dict, officer: str, seed: int, sites: int) -> bool:
    """Whether a run with this officer is in the batch at this seed and size: the model officer
    (`ai`, `ai-items`) only at the `[officer]` table's `sites` and `seeds` where it names them (to
    bound model spend); every other officer everywhere."""
    if officer not in ("ai", "ai-items"):
        return True
    o = cfg.get("officer") or {}
    return ((not o.get("sites") or sites in [int(x) for x in o["sites"]])
            and (not o.get("seeds") or seed in [int(x) for x in o["seeds"]]))


def arm_officers(cfg: dict) -> list[tuple[str, str]]:
    """(arm, officer) pairs: every arm crossed with every officer kind, an arm named with its
    officer (`ai+officer`) taken as it is; each pair once, in order."""
    out: list[tuple[str, str]] = []
    for a in cfg["arms"]:
        arm, officer = parse_label(a)
        pairs = [(arm, officer)] if officer != "none" else [(arm, o) for o in cfg.get("officers") or ["none"]]
        for p in pairs:
            if p not in out:
                out.append(p)
    return out


def sites_room(cfg: dict, running_sites: int, sites: int, any_running: bool) -> bool:
    """Whether a run of `sites` may start beside runs holding `running_sites` sites: within
    `parallel_sites` (an 8-site hour holds about 4 GB of memory and leaves 0.5 GB of logs), and a
    run larger than the bound alone when nothing else runs."""
    bound = cfg.get("parallel_sites")
    return bound is None or running_sites + sites <= bound or not any_running


def done_ok(run_dir: Path) -> bool:
    try:
        return bool(json.loads((run_dir / "run.json").read_text()).get("ok"))
    except (OSError, ValueError):
        return False


def argv_of(job: Job, cfg: dict, slot: int) -> list[str]:
    a = [str(PY), "-m", "eval.headless.run", job.scenario, "--arm", job.arm, "--seed", str(job.seed),
         "--scale", repr(job.scale), "--variant", job.variant.name, "--out", str(job.out),
         "--port-slot", str(slot % PORT_SLOTS)]
    if job.sites != 1:
        a += ["--sites", str(job.sites)]
    if job.officer != "none":
        a += ["--officer", job.officer]
        for k in OFFICER_KEYS:
            v = (cfg.get("officer") or {}).get(k)
            if v is not None:
                a += [f"--officer-{k.replace('_', '-')}", str(v)]
        if (cfg.get("officer") or {}).get("escalation") is False:
            a.append("--officer-no-escalation")
    if job.variant.policy:
        a += ["--policy", job.variant.policy]
    for k, v in job.variant.sets.items():
        a += ["--set", f"{k}={dump_value(v)}"]
    if job.variant.set_new:
        a.append("--set-new")
    for k, v in job.variant.env.items():
        a += ["--env", f"{k}={v}"]
    run = {**cfg["run"], **{k: v for k, v in job.variant.run.items() if v is not None}}
    for k in RUN_KEYS:
        if run.get(k) is not None:
            a += [f"--{k.replace('_', '-')}", str(run[k])]
    # the person file's values for this run (`person_set = { "advice.follow.central" = 0.3 }`)
    for k, v in (run.get("person_set") or {}).items():
        a += ["--person-set", f"{k}={dump_value(v)}"]
    if job.arm == "ai":
        for k in AI_KEYS:
            if cfg["ai"].get(k) is not None:
                a += [f"--{k.replace('_', '-')}", str(cfg["ai"][k])]
        if cfg.get("preflight_file"):
            a += ["--preflight-from", str(cfg["preflight_file"])]
    if job.arm == "ai" or job.officer == "ai":
        if cfg.get("flags", {}).get("allow_other_auth"):
            a.append("--allow-other-auth")
        if cfg.get("flags", {}).get("no_keep_prompts"):
            a.append("--no-keep-prompts")
    if cfg.get("flags", {}).get("no_measure"):
        a.append("--no-measure")
    if cfg.get("flags", {}).get("no_views"):
        a.append("--no-views")
    return a


def batch_preflight(cfg: dict, out: Path) -> Path:
    """One check of the ai arm's CLI for the whole batch (its one-line model call), written to
    `preflight.json`; each run then checks only the CLI's version and login."""
    from .operator_ai import make_backend

    ai = cfg.get("ai") or {}
    backend = make_backend(ai.get("backend", "claude"), model=ai.get("model", "sonnet"),
                           effort=ai.get("effort", "medium"), timeout_s=float(ai.get("call_timeout_s") or 240.0),
                           allow_other_auth=bool(cfg.get("flags", {}).get("allow_other_auth")))
    try:
        info = backend.preflight()
    finally:
        close = getattr(backend, "close", None)
        if close:
            close()
    path = out / "preflight.json"
    path.write_text(json.dumps({"t": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), **info},
                               indent=1, default=str) + "\n")
    return path


def load_config(args: argparse.Namespace) -> dict:
    raw: dict[str, Any] = {}
    if args.config:
        raw = tomllib.loads(Path(args.config).read_text())
    unknown = set(raw) - {"out", "scenarios", "seeds", "scenario_seeds", "scales", "sites", "arms", "officers", "parallel",
                          "parallel_ai", "parallel_sites", "baseline", "variant", "ai", "officer", "person_set", *RUN_KEYS}
    if unknown:
        raise ValueError(f"{args.config}: unknown key(s) {sorted(unknown)}")
    ai = dict(raw.get("ai") or {})
    bad = set(ai) - set(AI_KEYS)
    if bad:
        raise ValueError(f"{args.config}: [ai] unknown key(s) {sorted(bad)}")
    officer = dict(raw.get("officer") or {})
    bad = set(officer) - set(OFFICER_KEYS) - {"escalation", "sites", "seeds"}
    if bad:
        raise ValueError(f"{args.config}: [officer] unknown key(s) {sorted(bad)}")
    for k in ("sites", "seeds"):
        if k in officer and not (isinstance(officer[k], list) and all(isinstance(x, int) for x in officer[k])):
            raise ValueError(f"{args.config}: [officer] {k} is a list of whole numbers")
    # the command line's officer options win where they were given (not their defaults)
    for k in OFFICER_KEYS:
        v = getattr(args, f"officer_{k}", None)
        if v is not None:
            officer[k] = v
    if getattr(args, "officer_no_escalation", False):
        officer["escalation"] = False
    run = {k: raw.get(k) for k in RUN_KEYS}
    run["person_set"] = raw.get("person_set")
    # the command line wins where it was given
    given = {k for k in vars(args) if args.__dict__[k] is not None}
    for k in RUN_KEYS:
        if k in given:
            run[k] = getattr(args, k)
    for k in AI_KEYS:
        if k in given:
            ai[k] = getattr(args, k)
    variants = variants_of(raw.get("variant") or [])
    if args.variant or args.sets or args.policy or args.envs:
        variants.append(Variant(name=args.variant or "cli", policy=args.policy, sets=parse_overrides(args.sets),
                                set_new=args.set_new, env=parse_env(args.envs)))
    if not variants:
        variants = [Variant()]
    if getattr(args, "only_variants", None):
        want = _list(args.only_variants)
        unknown = [w for w in want if w not in {v.name for v in variants}]
        if unknown:
            raise ValueError(f"--only-variants: no variant named {unknown} (have {[v.name for v in variants]})")
        variants = [v for v in variants if v.name in want]
    scenarios = _list(args.scenarios) or _list(raw.get("scenarios")) or ["harbour-city"]
    arms = _list(args.arms) or _list(raw.get("arms")) or ["silent", "approve-all", "reject-all"]
    for a in arms:
        base, _ = parse_label(a)
        if base not in ARMS:
            raise ValueError(f"unknown arm {a!r} (one of {', '.join(ARMS)}, each optionally +officer or +fake-officer)")
    officers = _list(getattr(args, "officers", None)) or _list(raw.get("officers")) or ["none"]
    for o in officers:
        if o not in OFFICERS:
            raise ValueError(f"unknown officer {o!r} (one of {', '.join(OFFICERS)})")
    scales = _list(args.scales, float) or _list(raw.get("scales"), float) or [1.0]
    sites = _list(getattr(args, "sites", None), _whole) or _list(raw.get("sites"), _whole) or [1]
    if any(n < 1 for n in sites):
        raise ValueError(f"sites are whole numbers, 1 or more: {sites}")
    seeds = parse_seeds(args.seeds) if args.seeds else parse_seeds(raw.get("seeds"))
    # seeds by scenario (`scenario_seeds = { "harbour-city-day" = [11, 12, 13] }`); --seeds sets
    # every scenario's
    scenario_seeds = {} if args.seeds else {str(k): parse_seeds(v) for k, v in (raw.get("scenario_seeds") or {}).items()}
    out = args.out or raw.get("out") or str(
        REPO / "logs" / "headless" / "batches" / dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
    parallel = args.parallel or raw.get("parallel") or 2
    parallel_ai = args.parallel_ai if args.parallel_ai is not None else raw.get("parallel_ai", 1)
    if not 1 <= int(parallel) <= MAX_PARALLEL:
        raise ValueError(f"--parallel is 1 to {MAX_PARALLEL}")
    parallel_sites = getattr(args, "parallel_sites", None) or raw.get("parallel_sites")
    if parallel_sites is not None and (not isinstance(parallel_sites, int) or parallel_sites < 1):
        raise ValueError(f"parallel_sites is a whole number, 1 or more, not {parallel_sites!r}")
    return {"out": str(Path(out).resolve()), "scenarios": scenarios, "seeds": seeds, "scenario_seeds": scenario_seeds,
            "scales": scales, "sites": sites,
            "arms": arms,
            "officers": officers, "variants": variants, "run": run, "ai": ai, "officer": officer,
            "parallel": int(parallel), "parallel_ai": max(0, min(int(parallel_ai), int(parallel))),
            "parallel_sites": parallel_sites, "config_file": args.config,
            "baseline": args.baseline or raw.get("baseline"), "force": bool(args.rerun), "keep_raw": bool(getattr(args, "keep_raw", False)),
            "preflight_file": getattr(args, "preflight_from", None),
            "flags": {"no_measure": bool(args.no_measure), "allow_other_auth": bool(args.allow_other_auth),
                      "no_keep_prompts": bool(args.no_keep_prompts),
                      "no_views": bool(getattr(args, "no_views", False))}}


def run_batch(cfg: dict, poll_s: float = 0.5, quiet: bool = False) -> dict:
    out = Path(cfg["out"])
    out.mkdir(parents=True, exist_ok=True)
    t0 = time.monotonic()
    jobs = plan(cfg)
    results: dict[str, dict] = {}
    todo: list[Job] = []
    for j in jobs:
        if done_ok(j.out) and not cfg["force"]:
            results[j.label] = {"status": "skipped (ok run.json)", "out": str(j.out)}
        else:
            todo.append(j)
    if cfg["parallel_ai"] == 0 and any(j.uses_model(cfg) for j in todo):
        raise ValueError("--parallel-ai 0 leaves the model runs never started")
    if any(j.arm == "ai" for j in todo) and not cfg.get("preflight_file"):
        # one check call for the batch; a failed check starts no model run
        cfg["preflight_file"] = str(batch_preflight(cfg, out))

    def say(msg: str) -> None:
        if not quiet:
            print(f"[batch {time.monotonic() - t0:6.0f} s] {msg}", file=sys.stderr, flush=True)

    say(f"{len(jobs)} runs, {len(jobs) - len(todo)} already done, {len(todo)} to run, "
        f"{cfg['parallel']} at a time ({cfg['parallel_ai']} of them model runs): {out}")
    running: dict[subprocess.Popen, tuple[Job, int, float, Any]] = {}
    free = list(range(cfg["parallel"]))
    stopped: str | None = None
    try:
        while todo or running:
            if todo and free and stopped is None:
                # before each start: is there room for another run's logs (eval/headless/diskguard.py)
                room, why = diskguard.check()
                if not room:
                    stopped = why
                    say(f"STOPPING: {why} {len(todo)} runs not started; the running ones finish.")
                    for j in todo:
                        results[j.label] = {"status": "not started (disk guard)", "out": str(j.out)}
                    todo = []
            while todo and free:
                n_ai = sum(1 for (j, _, _, _) in running.values() if j.uses_model(cfg))
                n_sites = sum(j.sites for (j, _, _, _) in running.values())
                idx = next((i for i, j in enumerate(todo)
                            if (not j.uses_model(cfg) or n_ai < cfg["parallel_ai"])
                            and sites_room(cfg, n_sites, j.sites, bool(running))), None)
                if idx is None:
                    break
                job = todo.pop(idx)
                slot = free.pop(0)
                job.out.mkdir(parents=True, exist_ok=True)
                logf = open(job.out / "runner.log", "w")
                p = subprocess.Popen(argv_of(job, cfg, slot), cwd=REPO, stdout=logf, stderr=subprocess.STDOUT,
                                     stdin=subprocess.DEVNULL)
                running[p] = (job, slot, time.monotonic(), logf)
                say(f"start {job.label} (slot {slot})")
            for p in [p for p in running if p.poll() is not None]:
                job, slot, started, logf = running.pop(p)
                logf.close()
                free.append(slot)
                free.sort()
                ok = done_ok(job.out)
                if not cfg.get("keep_raw"):
                    diskguard.compress(job.out)
                try:
                    info = json.loads((job.out / "run.json").read_text())
                except (OSError, ValueError):
                    info = {}
                results[job.label] = {"status": "ok" if ok else "failed", "exit": p.returncode,
                                      "wall_s": round(time.monotonic() - started, 1), "out": str(job.out),
                                      "error": info.get("error")}
                say(f"{'done' if ok else 'FAILED'} {job.label} in {results[job.label]['wall_s']} s"
                    + ("" if ok else f": {info.get('error') or 'see runner.log'}"))
            if running:
                time.sleep(poll_s)
    except KeyboardInterrupt:
        for p in running:
            p.terminate()
        raise
    run_dirs = [j.out for j in jobs if done_ok(j.out)]
    summary = {
        "out": str(out), "wall_s": round(time.monotonic() - t0, 1),
        "config": {**{k: v for k, v in cfg.items() if k != "variants"},
                   "variants": [vars(v) for v in cfg["variants"]]},
        "runs": results,
        "ok": sum(1 for r in results.values() if r["status"] in ("ok", "skipped (ok run.json)")),
        "failed": sum(1 for r in results.values() if r["status"] == "failed"),
        "not_started": sum(1 for r in results.values() if r["status"].startswith("not started")),
        "stopped": stopped,
    }
    summary["compare"] = compare(out, run_dirs, cfg.get("baseline"))
    (out / "batch.json").write_text(json.dumps(summary, indent=1, default=str) + "\n")
    say(f"{summary['ok']} ok, {summary['failed']} failed"
        + (f", {summary['not_started']} not started (disk guard)" if summary["not_started"] else "")
        + f"; batch.json in {out}")
    return summary


def compare(out: Path, run_dirs: list[Path], baseline: str | None) -> str:
    """eval.measure.compare on the batch's runs, if that package is there."""
    if not run_dirs:
        return "not computed: no run finished"
    try:
        from eval.measure import compare as measure_compare  # type: ignore[import-not-found]
    except ImportError as e:
        print(f"warning: eval.measure is not available ({e}): no compare.json", file=sys.stderr)
        return f"not computed: eval.measure is not available ({e})"
    try:
        # every run the batch directory holds, not only this invocation's (a batch is built up
        # over several: the script arms first, the model arm later)
        res = measure_compare([out], baseline=baseline)
    except Exception as e:  # noqa: BLE001 (the runs stand; the comparison failed)
        print(f"warning: eval.measure.compare failed: {e}", file=sys.stderr)
        return f"failed: {type(e).__name__}: {e}"
    (out / "compare.json").write_text(json.dumps(res, indent=1, default=str) + "\n")
    return "compare.json"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m eval.headless.batch", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", default=None, help="a batch file (TOML)")
    ap.add_argument("--scenarios", default=None, help="comma-separated (default harbour-city)")
    ap.add_argument("--seeds", default=None, help="11,12 or 1-10 (default: each scenario's own)")
    ap.add_argument("--scales", default=None, help="comma-separated (default 1)")
    ap.add_argument("--sites", default=None,
                    help="comma-separated site counts (default 1): the scenario's drone hubs copied, each with its "
                         "scale-1 fleet (eval/headless/sites.py); crossed with --scales")
    ap.add_argument("--arms", default=None, help=f"comma-separated from {', '.join(ARMS)}, each optionally with "
                                                 "+officer or +fake-officer (default silent,approve-all,reject-all)")
    ap.add_argument("--officers", default=None,
                    help=f"comma-separated from {', '.join(OFFICERS)}: each arm is run with each (default none)")
    ap.add_argument("--only-variants", default=None,
                    help="run only these of the configured variants (comma-separated names); the others are left "
                         "for another invocation on the same batch directory")
    ap.add_argument("--variant", default=None, help="a variant from the options below (name)")
    ap.add_argument("--policy", default=None, help="that variant's policy file")
    ap.add_argument("--set", dest="sets", action="append", default=[], metavar="KEY.PATH=VALUE")
    ap.add_argument("--set-new", action="store_true")
    ap.add_argument("--env", dest="envs", action="append", default=[], metavar="K=V")
    ap.add_argument("--out", default=None, help="the batch directory (default logs/headless/batches/<time>)")
    ap.add_argument("--parallel", type=int, default=None,
                    help=f"runs at a time, 1 to {MAX_PARALLEL} (default 2; port blocks are labels and may be shared)")
    ap.add_argument("--parallel-ai", type=int, default=None,
                    help="runs that call a model (the ai arm, the ai officer) at a time (default 1)")
    ap.add_argument("--parallel-sites", type=int, default=None,
                    help="the most sites running at once, each run counting its sites (16: two 8-site runs; "
                         "default no bound)")
    ap.add_argument("--baseline", default=None, help="variant/arm for eval.measure.compare")
    # `--rerun`, not `--force`: a run's own `--force <point>=<option>` (the what-if) is add_run_args'
    ap.add_argument("--rerun", action="store_true", help="run again even where an ok run.json is")
    ap.add_argument("--keep-raw", action="store_true",
                    help="leave each run's audit.jsonl and truth.jsonl uncompressed (default: gzip them when "
                         "the run ends; a run's audit log shrinks about tenfold)")
    add_run_args(ap)
    # only what was given on the command line overrides the config file
    officer_dests = {f"officer_{k}" for k in OFFICER_KEYS}
    for action in ap._actions:
        if action.dest in RUN_KEYS + AI_KEYS or action.dest in officer_dests:
            action.default = None
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a)
    except (ValueError, PolicyOverrideError, OSError, tomllib.TOMLDecodeError) as e:
        ap.error(str(e))
    summary = run_batch(cfg)
    return 0 if summary["failed"] == 0 and not summary["not_started"] else 1


if __name__ == "__main__":
    sys.exit(main())
