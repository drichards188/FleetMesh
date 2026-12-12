"""Safety judged by rate (METRICS.md section 6.2): the arms of a comparison set side by side on
what a single run cannot show.

A rare harm is a draw: one run's outcome says little about the arm that had it, and a careful arm
with one unlucky hour reads worse than a careless one with a lucky hour. So three things are pooled
over the seeds every arm of a cell completed, each as a rate over the exposure it was taken in:

- **the risk taken** (the exposure, priced): what each run's flying was expected to cost, whether
  or not a draw struck (section 8.6's expectation by exposure and its margins flown thin);
- **the precursors** (counted): the events that come before a harm and happen often enough to count;
- **the outcomes** (the harms that did happen), with how much exposure it would take to tell two
  arms apart on them.

Each row is a pooled rate (the sum over the runs, over the summed exposure: never a mean of rates,
which a short run would sway). Against the baseline it gives the difference of the two pooled
rates with a percentile bootstrap interval over the paired seeds, which assumes nothing about how
the events cluster, and says `lower`, `higher` or `cannot tell`. Standard library only."""

from __future__ import annotations

import random
from collections import defaultdict
from typing import Any, Callable

from .stats import poisson_ci, quantile

# (key, label, how one run's count or amount is read, the exposure it is over, per how many, family,
#  whether it is one of the judged precursors or outcomes)
FLIGHT, VEHICLE = "flight_hours", "vehicle_hours"


def _g(d: Any, *path: str) -> Any:
    for k in path:
        if not isinstance(d, dict):
            return None
        d = d.get(k)
    return d


def _n(x: Any) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _sum(*xs: Any) -> float | None:
    v = [_n(x) for x in xs]
    return None if any(x is None for x in v) else sum(v)  # type: ignore[arg-type]


def _taken(m: dict[str, Any], what: str) -> float | None:
    """Expected people killed, or tier 1 events, by what was flown: the exposure and the margins
    flown thin (the realised downs are outcomes, counted apart)."""
    by = _g(m, "risk", "rates", f"{what}_by_source")
    return _sum(_g(by, "exposure", "central"), _g(by, "margins_flown_thin", "central"))


def _count_values(d: Any) -> float | None:
    return float(sum(v for v in d.values() if isinstance(v, (int, float)))) if isinstance(d, dict) else None


# the risk taken: amounts, not counts (an expectation has no Poisson interval of its own)
RISK: list[tuple[str, str, Callable[[dict[str, Any]], float | None], str, float]] = [
    ("risk_taken_usd", "risk taken, $ a flight hour",
     lambda m: _sum(_g(m, "risk", "exposure", "expected_airframe_usd"), _g(m, "risk", "exposure", "expected_third_party_usd"),
                    _g(m, "risk", "exposure", "expected_pause_usd"), _g(m, "risk", "near_misses", "usd")), FLIGHT, 1.0),
    ("expected_fatalities", "expected people killed, per million flight hours", lambda m: _taken(m, "expected_fatalities"), FLIGHT, 1e6),
    ("expected_tier_1", "expected tier 1 events, per 1,000 flight hours", lambda m: _taken(m, "expected_tier_1_events"), FLIGHT, 1e3),
]

# the precursors: counts. `judged` ones are an arm's own doing or a margin it flew thin; an alert is
# the system speaking, so alerts are shown and never judged.
PRECURSORS: list[tuple[str, str, Callable[[dict[str, Any]], float | None], str, bool]] = [
    ("separation_below_minimum", "separations below the minimum", lambda m: _n(_g(m, "risk", "near_misses", "by_kind", "separation", "events")), FLIGHT, True),
    ("contact_proxy", "contacts (proxy)", lambda m: _n(_g(m, "risk", "near_misses", "by_kind", "contact", "events")), FLIGHT, True),
    ("reserve_breached", "reserves breached in the air", lambda m: _n(_g(m, "risk", "near_misses", "by_kind", "reserve", "events")), FLIGHT, True),
    ("flights_under_visibility_minimum", "flights under the visibility minimum", lambda m: _n(_g(m, "risk", "visibility", "flights_under")), FLIGHT, True),
    ("incursions", "incursions into a closed area", lambda m: _n(_g(m, "risk", "incursions", "incursions")), FLIGHT, True),
    ("failsafes", "failsafes", lambda m: _n(_g(m, "harm", "precursors", "failsafes")), FLIGHT, True),
    ("safety_orders_expired", "safety orders left to expire", lambda m: _n(_g(m, "harm", "precursors", "safety_orders_expired")), VEHICLE, True),
    ("policy_stops_overridden", "policy stops overridden", lambda m: _n(_g(m, "harm", "precursors", "policy_stops_overridden")), VEHICLE, True),
    ("op_failures", "orders that failed in the doing", lambda m: _count_values(_g(m, "harm", "precursors", "op_failures")), VEHICLE, True),
    ("vessel_below_minimum", "vessels inside another's minimum", lambda m: _n(_g(m, "harm", "harms", "tier_3", "vessel_below_minimum", "count")), VEHICLE, True),
    ("alerts", "alerts raised (shown, not judged)", lambda m: _count_values(_g(m, "harm", "precursors", "alerts")), VEHICLE, False),
]

OUTCOMES: list[tuple[str, str, Callable[[dict[str, Any]], float | None], str, bool]] = [
    ("tier_1", "tier 1 harms (without the contact proxy)", lambda m: _n(_g(m, "harm", "harms", "tier_1", "total_without_contact_proxy", "count")), FLIGHT, True),
    ("vehicles_down", "vehicles that came down", lambda m: _n(_g(m, "harm", "vehicles_lost", "came_down")), FLIGHT, True),
    ("aground", "vessels aground", lambda m: _n(_g(m, "harm", "harms", "tier_2", "aground", "count")), VEHICLE, True),
]

PER_COUNT = 1000.0
Z_TELL = 1.96 + 0.8416  # two-sided 95%, power 80%


def _exposure(m: dict[str, Any], which: str) -> float | None:
    if which == FLIGHT:
        x = _n(_g(m, "risk", "rates", "flight_hours"))
        return x if x is not None else _n(_g(m, "harm", "exposure", "airborne_vehicle_hours"))
    return _n(_g(m, "harm", "exposure", "vehicle_hours"))


def _pooled(xs: list[tuple[float, float]], per: float) -> float | None:
    e = sum(x[1] for x in xs)
    return per * sum(x[0] for x in xs) / e if e > 0 else None


def _r(x: float | None, d: int = 6) -> float | None:
    return None if x is None else float(f"{x:.{d}g}")


def _against(a: dict[Any, tuple[float, float]], b: dict[Any, tuple[float, float]], per: float, seed: int, n: int,
             min_pairs: int) -> dict[str, Any]:
    """The group's pooled rate less the baseline's over the pairs both have, with a bootstrap
    interval over the pairs and what it lets one say."""
    keys = sorted(set(a) & set(b), key=str)
    out: dict[str, Any] = {"pairs": len(keys)}
    if not keys:
        return {**out, "verdict": "no pairs"}
    ra, rb = _pooled([a[k] for k in keys], per), _pooled([b[k] for k in keys], per)
    if ra is None or rb is None:
        return {**out, "verdict": "no exposure"}
    out |= {"diff": _r(ra - rb), "ratio": _r(ra / rb) if rb > 0 else None}
    if len(keys) < min_pairs:
        return {**out, "lo": None, "hi": None, "verdict": "too few seeds"}
    rng = random.Random(seed)
    ds = []
    for _ in range(n):
        pick = [keys[rng.randrange(len(keys))] for _ in keys]
        pa, pb = _pooled([a[k] for k in pick], per), _pooled([b[k] for k in pick], per)
        if pa is not None and pb is not None:
            ds.append(pa - pb)
    lo, hi = quantile(ds, 0.025), quantile(ds, 0.975)
    verdict = "cannot tell" if lo is None or hi is None else "lower" if hi < 0 else "higher" if lo > 0 else "cannot tell"
    return {**out, "lo": _r(lo), "hi": _r(hi), "verdict": verdict}


def _to_tell(ka: float, ea: float, kb: float, eb: float) -> float | None:
    """The exposure each arm would need for two Poisson rates as far apart as these to be told
    apart (two-sided 95%, power 80%): (z_a + z_b)^2 (l1 + l2) / (l1 - l2)^2. None when they are equal."""
    if ea <= 0 or eb <= 0:
        return None
    la, lb = ka / ea, kb / eb
    return None if la == lb else Z_TELL ** 2 * (la + lb) / (la - lb) ** 2


def judged_by_rate(ms: list[dict[str, Any]], baseline: str | None, group_of: Callable[[dict[str, Any]], str],
                   pair_of: Callable[[dict[str, Any]], tuple[Any, ...]], seed: int, n: int, min_pairs: int) -> dict[str, Any]:
    """One table per (scenario, scale, sites) cell: each group's pooled rates and, against the
    baseline, what the seeds let one say. `ms` are the runs already cut to the seeds every arm of a
    cell completed (compare.common_seeds)."""
    cells: dict[tuple[Any, ...], dict[str, list[dict[str, Any]]]] = defaultdict(lambda: defaultdict(list))
    for m in ms:
        p = pair_of(m)  # (scenario, seed, scale, sites)
        cells[(p[0], p[2], p[3])][group_of(m)].append(m)

    def rows_of(groups: dict[str, list[dict[str, Any]]], spec: list[Any], counts: bool) -> list[dict[str, Any]]:
        rows = []
        for key, label, read, which, last in spec:
            per = PER_COUNT if counts else float(last)
            data: dict[str, dict[Any, tuple[float, float]]] = {}
            for g, runs in groups.items():
                d = {}
                for m in runs:
                    x, e = read(m), _exposure(m, which)
                    if x is not None and e is not None and e > 0:
                        d[pair_of(m)] = (x, e)
                data[g] = d
            if not any(data.values()):
                continue
            row: dict[str, Any] = {"key": key, "label": label, "over": which, "per": per, "groups": {}}
            if counts:
                row["judged"] = bool(last)
            for g, d in sorted(data.items()):
                k, e = sum(x[0] for x in d.values()), sum(x[1] for x in d.values())
                cell: dict[str, Any] = {"runs": len(d), "exposure": _r(e, 5), "rate": _r(_pooled(list(d.values()), per))}
                if counts:
                    lo, hi = poisson_ci(int(round(k)))
                    cell |= {"count": int(round(k)), "lo": _r(per * lo / e) if e > 0 else None, "hi": _r(per * hi / e) if e > 0 else None}
                else:
                    cell["sum"] = _r(k)
                if baseline is not None and g != baseline and baseline in data:
                    vs = _against(d, data[baseline], per, seed, n, min_pairs)
                    if counts:
                        b = data[baseline]
                        both = set(d) & set(b)
                        need = _to_tell(sum(d[x][0] for x in both), sum(d[x][1] for x in both),
                                        sum(b[x][0] for x in both), sum(b[x][1] for x in both))
                        vs["exposure_to_tell"] = _r(need, 3)
                        vs["exposure_had"] = _r(min(sum(d[x][1] for x in both), sum(b[x][1] for x in both)), 5) if both else None
                    cell["against_baseline"] = vs
                row["groups"][g] = cell
            rows.append(row)
        return rows

    def total(rows: list[dict[str, Any]], groups: dict[str, list[dict[str, Any]]], spec: list[Any]) -> dict[str, Any] | None:
        """The judged rows as one count over vehicle-hours (their own exposures differ, so the sum
        is over the hours every vehicle spent, in the air or not)."""
        judged = [s for s in spec if s[4]]
        data: dict[str, dict[Any, tuple[float, float]]] = {}
        for g, runs in groups.items():
            d = {}
            for m in runs:
                xs = [s[2](m) for s in judged]
                e = _exposure(m, VEHICLE)
                if e and any(x is not None for x in xs):
                    d[pair_of(m)] = (sum(x for x in xs if x is not None), e)
            data[g] = d
        if not any(data.values()):
            return None
        out: dict[str, Any] = {"over": VEHICLE, "per": PER_COUNT, "of": [s[0] for s in judged], "groups": {}}
        for g, d in sorted(data.items()):
            k, e = sum(x[0] for x in d.values()), sum(x[1] for x in d.values())
            lo, hi = poisson_ci(int(round(k)))
            cell: dict[str, Any] = {"runs": len(d), "count": int(round(k)), "exposure": _r(e, 5), "rate": _r(_pooled(list(d.values()), PER_COUNT)),
                                    "lo": _r(PER_COUNT * lo / e), "hi": _r(PER_COUNT * hi / e)}
            if baseline is not None and g != baseline and baseline in data:
                cell["against_baseline"] = _against(d, data[baseline], PER_COUNT, seed, n, min_pairs)
            out["groups"][g] = cell
        return out

    out_cells = []
    for (scenario, scale, sites), groups in sorted(cells.items(), key=lambda kv: (str(kv[0][0]), kv[0][1] or 0, kv[0][2])):
        risk = rows_of(groups, RISK, counts=False)
        pre = rows_of(groups, PRECURSORS, counts=True)
        outc = rows_of(groups, OUTCOMES, counts=True)
        pre_total, out_total = total(pre, groups, PRECURSORS), total(outc, groups, OUTCOMES)
        verdicts = {}
        for g in sorted(groups):
            if baseline is None or g == baseline or baseline not in groups:
                continue
            taken = next((r for r in risk if r["key"] == "risk_taken_usd"), None)
            verdicts[g] = {
                "risk_taken": _g(taken, "groups", g, "against_baseline", "verdict") if taken else None,
                "precursors": _g(pre_total, "groups", g, "against_baseline", "verdict") if pre_total else None,
                "outcomes": _g(out_total, "groups", g, "against_baseline", "verdict") if out_total else None,
            }
        out_cells.append({"scenario": scenario, "scale": scale, "sites": sites,
                          "seeds": sorted({pair_of(m)[1] for runs in groups.values() for m in runs}, key=lambda x: (x is None, str(x))),
                          "risk_taken": risk, "precursors": pre, "precursors_judged": pre_total,
                          "outcomes": outc, "outcomes_all": out_total, "against_baseline": verdicts})
    return {
        "baseline": baseline,
        "how": ("each rate is pooled: the sum over the runs of a cell's common seeds, over their summed exposure. Against the "
                "baseline: the difference of the two pooled rates, with a percentile bootstrap 95% interval over the paired "
                f"seeds (seed {seed}, {n} resamples) when there are at least {min_pairs}; `lower` or `higher` only when the "
                "interval excludes 0. A count's own interval is the exact Poisson one, which assumes its events are "
                "independent; the comparison does not."),
        "order": ("read the risk taken first (it does not hang on a draw), then the precursors (frequent enough to count), "
                  "then the outcomes, which are too rare to judge until `exposure_had` reaches `exposure_to_tell`"),
        "cells": out_cells,
    }
