"""A batch of headless runs: scenarios x seeds x scales x variants x arms, a few at a time.

    python -m eval.headless.batch --scenarios harbour-city --seeds 11-13 --scales 0.5 \\
        --arms silent,approve-all,reject-all --end-s 1800 --parallel 4
    python -m eval.headless.batch --config batch.toml --arms ai --only-variants base --parallel-ai 1

Each run is its own process (`python -m eval.headless.run`, its output in the run directory's
`runner.log`) with its own working directory and port block. A batch is resumable: a run
directory whose run.json says `ok` is skipped unless `--force`. Model arms run with their own,
lower, parallelism (`--parallel-ai`, default 1) inside the overall `--parallel`, so a batch does
not fan out a burst of model calls. At the end `eval.measure.compare` is called on the batch's
runs when that package is there (its answer in `compare.json`), and `batch.json` says what ran.

The batch directory holds `<variant>/<arm>/<scenario>-s<seed>-x<scale>/`, one run directory each.

A config file (TOML); every key is optional and the command line overrides it:

    out = "logs/headless/batches/m85"
    scenarios = ["harbour-city"]
    seeds = "11-13"              # or [11, 12, 13]; default: each scenario's own seed
    scales = [0.5]
    arms = ["silent", "approve-all", "reject-all", "ai"]
    end_s = 1800                 # default: each scenario's duration
    step_s = 5
    handling_s = 10
    clock = "charged"
    parallel = 4
    parallel_ai = 1
    baseline = "base/silent"     # for eval.measure.compare

    [ai]                         # the ai arm (eval/headless/operator_ai.py)
    backend = "claude"
    model = "sonnet"
    effort = "medium"
    max_calls = 300

    [[variant]]
    name = "base"

    [[variant]]
    name = "m85"
    policy = "sim/policy.toml"   # default: the scenario's
    set = { "risk.marginal_from" = 0.85 }
    env = { }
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

from . import REPO
from .arms import ARMS
from .run import (PORT_SLOTS, PY, PolicyOverrideError, add_run_args, dump_value, parse_env, parse_overrides,
                  scenario_info)

RUN_KEYS = ("end_s", "step_s", "handling_s", "clock", "binary")
AI_KEYS = ("backend", "model", "effort", "max_calls", "max_tokens", "max_usd", "batch_max", "call_timeout_s")


@dataclass
class Variant:
    name: str = "base"
    policy: str | None = None
    sets: dict[str, Any] = field(default_factory=dict)
    set_new: bool = False
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class Job:
    scenario: str
    seed: int
    scale: float
    variant: Variant
    arm: str
    out: Path

    @property
    def label(self) -> str:
        return f"{self.variant.name}/{self.arm}/{self.scenario}-s{self.seed}-x{self.scale:g}"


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


def _list(v: Any, cast=str) -> list:
    if v is None:
        return []
    if isinstance(v, (list, tuple)):
        return [cast(x) for x in v]
    return [cast(x.strip()) for x in str(v).split(",") if x.strip()]


def variants_of(raw: list[dict]) -> list[Variant]:
    out = []
    for v in raw:
        unknown = set(v) - {"name", "policy", "set", "set_new", "env"}
        if unknown:
            raise ValueError(f"variant {v.get('name')!r}: unknown key(s) {sorted(unknown)}")
        if not v.get("name"):
            raise ValueError("every [[variant]] has a name")
        sets = v.get("set") or {}
        if not isinstance(sets, dict):
            raise ValueError(f"variant {v['name']}: set is a table of key.path = value")
        out.append(Variant(name=str(v["name"]), policy=v.get("policy"), sets=dict(sets),
                           set_new=bool(v.get("set_new", False)),
                           env={str(k): str(x) for k, x in (v.get("env") or {}).items()}))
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
            seeds = cfg["seeds"] or [sc["seed"]]
            for seed in seeds:
                for scale in cfg["scales"]:
                    for arm in cfg["arms"]:
                        job_out = out / variant.name / arm / f"{scenario}-s{seed}-x{scale:g}"
                        jobs.append(Job(scenario, int(seed), float(scale), variant, arm, job_out))
    return jobs


def done_ok(run_dir: Path) -> bool:
    try:
        return bool(json.loads((run_dir / "run.json").read_text()).get("ok"))
    except (OSError, ValueError):
        return False


def argv_of(job: Job, cfg: dict, slot: int) -> list[str]:
    a = [str(PY), "-m", "eval.headless.run", job.scenario, "--arm", job.arm, "--seed", str(job.seed),
         "--scale", repr(job.scale), "--variant", job.variant.name, "--out", str(job.out),
         "--port-slot", str(slot)]
    if job.variant.policy:
        a += ["--policy", job.variant.policy]
    for k, v in job.variant.sets.items():
        a += ["--set", f"{k}={dump_value(v)}"]
    if job.variant.set_new:
        a.append("--set-new")
    for k, v in job.variant.env.items():
        a += ["--env", f"{k}={v}"]
    run = cfg["run"]
    for k in RUN_KEYS:
        if run.get(k) is not None:
            a += [f"--{k.replace('_', '-')}", str(run[k])]
    if job.arm == "ai":
        for k in AI_KEYS:
            if cfg["ai"].get(k) is not None:
                a += [f"--{k.replace('_', '-')}", str(cfg["ai"][k])]
        if cfg.get("flags", {}).get("allow_other_auth"):
            a.append("--allow-other-auth")
        if cfg.get("flags", {}).get("no_keep_prompts"):
            a.append("--no-keep-prompts")
    if cfg.get("flags", {}).get("no_measure"):
        a.append("--no-measure")
    return a


def load_config(args: argparse.Namespace) -> dict:
    raw: dict[str, Any] = {}
    if args.config:
        raw = tomllib.loads(Path(args.config).read_text())
    unknown = set(raw) - {"out", "scenarios", "seeds", "scales", "arms", "parallel", "parallel_ai", "baseline",
                          "variant", "ai", *RUN_KEYS}
    if unknown:
        raise ValueError(f"{args.config}: unknown key(s) {sorted(unknown)}")
    ai = dict(raw.get("ai") or {})
    bad = set(ai) - set(AI_KEYS)
    if bad:
        raise ValueError(f"{args.config}: [ai] unknown key(s) {sorted(bad)}")
    run = {k: raw.get(k) for k in RUN_KEYS}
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
        if a not in ARMS:
            raise ValueError(f"unknown arm {a!r} (one of {', '.join(ARMS)})")
    scales = _list(args.scales, float) or _list(raw.get("scales"), float) or [1.0]
    seeds = parse_seeds(args.seeds) if args.seeds else parse_seeds(raw.get("seeds"))
    out = args.out or raw.get("out") or str(
        REPO / "logs" / "headless" / "batches" / dt.datetime.now().strftime("%Y%m%d-%H%M%S"))
    parallel = args.parallel or raw.get("parallel") or 2
    parallel_ai = args.parallel_ai if args.parallel_ai is not None else raw.get("parallel_ai", 1)
    if not 1 <= int(parallel) <= PORT_SLOTS:
        raise ValueError(f"--parallel is 1 to {PORT_SLOTS} (one port block each)")
    return {"out": str(Path(out).resolve()), "scenarios": scenarios, "seeds": seeds, "scales": scales, "arms": arms,
            "variants": variants, "run": run, "ai": ai, "parallel": int(parallel),
            "parallel_ai": max(0, min(int(parallel_ai), int(parallel))),
            "baseline": args.baseline or raw.get("baseline"), "force": bool(args.force),
            "flags": {"no_measure": bool(args.no_measure), "allow_other_auth": bool(args.allow_other_auth),
                      "no_keep_prompts": bool(args.no_keep_prompts)}}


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
    if "ai" in cfg["arms"] and cfg["parallel_ai"] == 0 and any(j.arm == "ai" for j in todo):
        raise ValueError("--parallel-ai 0 leaves the ai arm's runs never started")

    def say(msg: str) -> None:
        if not quiet:
            print(f"[batch {time.monotonic() - t0:6.0f} s] {msg}", file=sys.stderr, flush=True)

    say(f"{len(jobs)} runs, {len(jobs) - len(todo)} already done, {len(todo)} to run, "
        f"{cfg['parallel']} at a time ({cfg['parallel_ai']} of them model runs): {out}")
    running: dict[subprocess.Popen, tuple[Job, int, float, Any]] = {}
    free = list(range(cfg["parallel"]))
    try:
        while todo or running:
            while todo and free:
                n_ai = sum(1 for (j, _, _, _) in running.values() if j.arm == "ai")
                idx = next((i for i, j in enumerate(todo) if j.arm != "ai" or n_ai < cfg["parallel_ai"]), None)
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
    }
    summary["compare"] = compare(out, run_dirs, cfg.get("baseline"))
    (out / "batch.json").write_text(json.dumps(summary, indent=1, default=str) + "\n")
    say(f"{summary['ok']} ok, {summary['failed']} failed; batch.json in {out}")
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
    ap.add_argument("--arms", default=None, help=f"comma-separated from {', '.join(ARMS)} "
                                                 "(default silent,approve-all,reject-all)")
    ap.add_argument("--only-variants", default=None,
                    help="run only these of the configured variants (comma-separated names)")
    ap.add_argument("--variant", default=None, help="a variant from the options below (name)")
    ap.add_argument("--policy", default=None, help="that variant's policy file")
    ap.add_argument("--set", dest="sets", action="append", default=[], metavar="KEY.PATH=VALUE")
    ap.add_argument("--set-new", action="store_true")
    ap.add_argument("--env", dest="envs", action="append", default=[], metavar="K=V")
    ap.add_argument("--out", default=None, help="the batch directory (default logs/headless/batches/<time>)")
    ap.add_argument("--parallel", type=int, default=None, help=f"runs at a time, 1 to {PORT_SLOTS} (default 2)")
    ap.add_argument("--parallel-ai", type=int, default=None, help="model runs at a time (default 1)")
    ap.add_argument("--baseline", default=None, help="variant/arm for eval.measure.compare")
    ap.add_argument("--force", action="store_true", help="run again even where an ok run.json is")
    add_run_args(ap)
    # only what was given on the command line overrides the config file
    for action in ap._actions:
        if action.dest in RUN_KEYS + AI_KEYS:
            action.default = None
    a = ap.parse_args(argv)
    try:
        cfg = load_config(a)
    except (ValueError, PolicyOverrideError, OSError, tomllib.TOMLDecodeError) as e:
        ap.error(str(e))
    summary = run_batch(cfg)
    return 0 if summary["failed"] == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
