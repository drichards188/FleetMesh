"""Small statistics, standard library only: quantiles, a summary, a seeded bootstrap, exact
Poisson intervals."""

from __future__ import annotations

import math
import random
from typing import Iterable, Sequence


def quantile(xs: Sequence[float], q: float) -> float | None:
    """Linear interpolation between order statistics (numpy's default, R's type 7)."""
    s = sorted(x for x in xs if x is not None)
    if not s:
        return None
    if len(s) == 1:
        return float(s[0])
    pos = q * (len(s) - 1)
    lo = math.floor(pos)
    hi = min(lo + 1, len(s) - 1)
    return float(s[lo] + (s[hi] - s[lo]) * (pos - lo))


def summary(xs: Iterable[float], digits: int = 1) -> dict[str, float | int | None]:
    v = [float(x) for x in xs if x is not None]
    if not v:
        return {"n": 0, "mean": None, "p50": None, "p90": None, "p99": None, "max": None}
    r = lambda x: None if x is None else round(x, digits)  # noqa: E731
    return {"n": len(v), "mean": r(sum(v) / len(v)), "p50": r(quantile(v, 0.5)), "p90": r(quantile(v, 0.9)),
            "p99": r(quantile(v, 0.99)), "max": r(max(v))}


def mean(xs: Iterable[float]) -> float | None:
    v = [float(x) for x in xs if x is not None]
    return sum(v) / len(v) if v else None


def bootstrap_mean_ci(xs: Sequence[float], seed: int, n: int = 2000, level: float = 0.95) -> tuple[float | None, float | None]:
    """Percentile bootstrap interval of the mean of `xs` (for paired differences, `xs` are the
    per-pair differences)."""
    v = [float(x) for x in xs if x is not None]
    if not v:
        return None, None
    if len(v) == 1:
        return v[0], v[0]
    rng = random.Random(seed)
    k = len(v)
    means = sorted(sum(v[rng.randrange(k)] for _ in range(k)) / k for _ in range(n))
    a = (1 - level) / 2
    return quantile(means, a), quantile(means, 1 - a)


def _poisson_cdf(k: int, mu: float) -> float:
    if mu <= 0:
        return 1.0
    term = math.exp(-mu)
    total = term
    for i in range(1, k + 1):
        term *= mu / i
        total += term
    return min(1.0, total)


def poisson_ci(k: int, level: float = 0.95) -> tuple[float, float]:
    """Exact (Garwood) interval for a Poisson count `k`, by bisection on the Poisson CDF."""
    a = (1 - level) / 2

    def solve(target: float, kk: int) -> float:
        lo, hi = 0.0, max(10.0, 10.0 * (kk + 1))
        for _ in range(200):
            mid = (lo + hi) / 2
            if _poisson_cdf(kk, mid) > target:
                lo = mid
            else:
                hi = mid
        return (lo + hi) / 2

    lower = 0.0 if k == 0 else solve(1 - a, k - 1)
    upper = solve(a, k)
    return lower, upper


def rate(count: int, exposure: float | None, per: float) -> dict[str, float | int | None]:
    """A count per `per` units of exposure, with its exact 95% Poisson interval."""
    if not exposure or exposure <= 0:
        return {"count": count, "rate": None, "lo": None, "hi": None}
    lo, hi = poisson_ci(count)
    f = per / exposure
    return {"count": count, "rate": round(count * f, 4), "lo": round(lo * f, 4), "hi": round(hi * f, 4)}


def decay_factor(decay: Sequence[Sequence[float]] | None, late_s: float) -> float:
    """The fraction of a job's price earned at `late_s` seconds late: 1 on time, then the decay
    points, linear between, the last value held."""
    if late_s <= 0 or not decay:
        return 1.0
    pts = sorted((float(a), float(b)) for a, b in decay)
    if late_s <= pts[0][0]:
        return pts[0][1] if pts[0][0] == 0 else 1.0 + (pts[0][1] - 1.0) * late_s / pts[0][0]
    for (x0, y0), (x1, y1) in zip(pts, pts[1:]):
        if late_s <= x1:
            return y0 + (y1 - y0) * (late_s - x0) / (x1 - x0)
    return pts[-1][1]
