"""python -m eval.measure run <run_dir> [...] [--html out.html] | compare <batch_dir|run_dir> [...] | expert <batch_dir> --html out.html (eval/measure/METRICS.md)."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .compare import compare
from .core import compute
from .report import html_compare, html_run, text_compare, text_run


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m eval.measure", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="one run's measures: print a table, write <run_dir>/measures.json")
    r.add_argument("run_dirs", nargs="+")
    r.add_argument("--no-write", action="store_true", help="do not write measures.json")
    r.add_argument("--json", action="store_true", help="print the JSON instead of the table")
    r.add_argument("--html", help="write one self-contained HTML file here (with several runs: a directory, one file per run)")
    c = sub.add_parser("compare", help="compare runs by (variant, arm), paired by (scenario, seed, scale)")
    c.add_argument("paths", nargs="+", help="a batch directory (its run directories are found by run.json) or run directories")
    c.add_argument("--baseline", help="<variant>/<arm> (default base/silent, else the first silent group, else the first)")
    c.add_argument("--html", help="write one self-contained HTML file here")
    c.add_argument("--json", help="write the comparison's JSON here")
    c.add_argument("--recompute", action="store_true", help="recompute every run's measures.json")
    c.add_argument("--measures-dir", help="keep each run's measures.json here, not in its run directory (to "
                                          "measure runs you may not write to)")
    e = sub.add_parser("expert", help="one page for people who have not seen the project: throughput, risk and the "
                                      "person's load as the fleet grows, the person alone beside each officer")
    e.add_argument("paths", nargs="+", help="a batch directory (its batch.json, when there, says how to run it again) "
                                            "or run directories")
    e.add_argument("--html", help="write the self-contained page here")
    e.add_argument("--json", help="write its data here")
    e.add_argument("--recompute", action="store_true", help="recompute every run's measures.json")
    e.add_argument("--measures-dir", help="keep each run's measures.json here, not in its run directory")
    a = ap.parse_args(argv)
    if a.cmd == "expert":
        from .expert import collect, html_expert, text_expert

        data = collect([Path(p) for p in a.paths], recompute=a.recompute,
                       measures_dir=Path(a.measures_dir) if a.measures_dir else None)
        batch = None
        bj = Path(a.paths[0]) / "batch.json"
        if bj.exists():
            try:
                batch = json.loads(bj.read_text())
            except ValueError:
                batch = None
        print(text_expert(data))
        if a.html:
            Path(a.html).write_text(html_expert(data, batch))
            print(f"\nwrote {a.html}")
        if a.json:
            Path(a.json).write_text(json.dumps(data, indent=1, default=str) + "\n")
            print(f"wrote {a.json}")
        return 0
    if a.cmd == "run":
        for d in a.run_dirs:
            m = compute(Path(d), write=not a.no_write)
            print(json.dumps(m, indent=1) if a.json else text_run(m))
            print()
            if a.html:
                out = Path(a.html)
                if len(a.run_dirs) > 1:
                    out.mkdir(parents=True, exist_ok=True)
                    out = out / f"{Path(d).resolve().name}.html"
                out.write_text(html_run(m))
                print(f"wrote {out}")
        return 0
    out = compare([Path(p) for p in a.paths], baseline=a.baseline, recompute=a.recompute,
                  measures_dir=Path(a.measures_dir) if a.measures_dir else None)
    print(text_compare(out))
    if a.html:
        Path(a.html).write_text(html_compare(out))
        print(f"\nwrote {a.html}")
    if a.json:
        Path(a.json).write_text(json.dumps(out, indent=1) + "\n")
        print(f"wrote {a.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
