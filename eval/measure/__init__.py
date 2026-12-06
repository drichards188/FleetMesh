"""Measures of one headless run and comparisons between runs (docs/design/evaluation.md,
docs/design/attention-cost.md, docs/design/watch-officer.md): value delivered and what it cost,
oversight load and quality, the AI watch officer's triage, the person's load beside throughput and
risk and whether the important calls reached them, the models' spend, the queueing
baseline, harm and its precursors, and the impact of each decision, computed from a run directory
alone.

    from eval.measure import compute, compare
    compute(run_dir, write=True)            # one run; writes <run_dir>/measures.json
    compare(run_dirs, baseline=None)        # by (variant, arm), paired by (scenario, seed, scale)

    python -m eval.measure run <run_dir> [...] [--html out.html]
    python -m eval.measure compare <batch_dir> [--baseline <variant>/<arm>] [--html out.html]

Every number is defined in eval/measure/METRICS.md. The vehicles, conditions and prices are
simulated, and a run decided by a script or a model is not evidence about people.
"""

VERSION = "measure-16"

from .core import compute  # noqa: E402
from .compare import compare  # noqa: E402

__all__ = ["compute", "compare", "VERSION"]
