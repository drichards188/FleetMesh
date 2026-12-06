"""The scenario files a report reads beside the log: the places (hubs and drop zones, for where a
vehicle stopped), the reference decisions, the platforms' domains, and the price list (only the
dev tool that synthesises `job` events reads prices; a run's own value comes from its log)."""

from __future__ import annotations

import math
import tomllib
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[2]
SCENARIOS = REPO / "sim" / "scenarios"


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371008.8
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * r * math.asin(min(1.0, math.sqrt(a)))


# measure-15: the one definition of "at a hub" and "at a drop zone" the measures use for where a
# vehicle came to rest (METRICS.md section 4, "Off a hub"). A hub's landing zone reaches its radius
# plus NEAR_HUB_M (30 m), the bridge's own bound from decision rules 30 (crates/fleetmesh-bridge
# decision/controls.rs `landing_hub`, `AT_HUB_MARGIN_M`, from `LANDED_AWAY_ANY_SINCE`; before rules
# 30 it used 1.5 times the radius and 30 m); a drop zone its radius plus ZONE_MARGIN_M (the same
# file's `at_zone`). Every measure that asks whether a vehicle is at a hub asks here (harm.py, hub.py,
# cost.py); before measure-15 harm.py, hub.py and cost.py each held their own copy of the bound.
# The definition is applied at the world's place for a vehicle; where the world gives none, the
# bridge's own word (a `down` record's `off_hub` or `at_hub`, a `landed_away` alert raised for it) is
# read (harm.py `off_hub_of`).
NEAR_HUB_M = 30.0
ZONE_MARGIN_M = 30.0


def hub_at(lat: float, lon: float, hubs: list[dict[str, Any]]) -> str | None:
    """The hub whose landing zone (its radius plus NEAR_HUB_M) holds the point."""
    for h in hubs or []:
        if haversine_m(lat, lon, h["lat"], h["lon"]) <= float(h["radius_m"]) + NEAR_HUB_M:
            return h["id"]
    return None


def zone_at(lat: float, lon: float, zones: list[dict[str, Any]]) -> str | None:
    """The drop zone within its radius plus ZONE_MARGIN_M of the point."""
    for z in zones or []:
        if haversine_m(lat, lon, z["lat"], z["lon"]) <= float(z["radius_m"]) + ZONE_MARGIN_M:
            return z["id"]
    return None


def _load(path: Path) -> dict[str, Any]:
    try:
        return tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def scenario_dir(name: str | None, root: Path | None = None) -> Path | None:
    if not name:
        return None
    d = (root or SCENARIOS) / name
    return d if d.is_dir() else None


def run_scenario_dir(run_dir: Path | str | None, run: dict[str, Any]) -> Path | None:
    """The scenario files a run ran with: the run directory's own copy where run.json names one
    (`scenario_dir`: a run with more sites, eval/headless/sites.py), else sim/scenarios/<name>."""
    own = run.get("scenario_dir")
    if run_dir is not None and isinstance(own, str) and own:
        d = Path(run_dir) / own
        if d.is_dir():
            return d
    return scenario_dir(run.get("scenario"))


def dispatch_name(d: Path) -> str:
    return _load(d / "scenario.toml").get("dispatch") or "dispatch.toml"


def load_dispatch(name: str | Path | None, root: Path | None = None) -> dict[str, Any]:
    """The dispatch file of a scenario named under sim/scenarios, or of a scenario directory."""
    d = name if isinstance(name, Path) else scenario_dir(name, root)
    if d is None or not d.is_dir():
        return {}
    return _load(d / dispatch_name(d))


def places(dispatch: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Hubs and drop zones as {id, lat, lon, radius_m}."""
    def one(p: dict[str, Any]) -> dict[str, Any]:
        return {"id": p.get("id"), "lat": float(p.get("lat", 0.0)), "lon": float(p.get("lon", 0.0)),
                "radius_m": float(p.get("radius_m", 0.0)), "kind": p.get("kind")}
    return {"hubs": [one(h) for h in dispatch.get("hub") or []],
            "zones": [one(z) for z in dispatch.get("dropzone") or []]}


def load_reference(name: str | Path | None, root: Path | None = None) -> list[dict[str, Any]]:
    d = name if isinstance(name, Path) else scenario_dir(name, root)
    if d is None or not d.is_dir():
        return []
    return list(_load(d / "reference.toml").get("item") or [])


def load_platforms(root: Path | None = None) -> dict[str, dict[str, Any]]:
    return {k: v for k, v in _load((root or REPO) / "sim" / "platforms.toml").items() if isinstance(v, dict)}


# the energy rule's reserve classes (policy [rules.delivery.energy] reserve_pct) by the platform's
# vehicle kind in sim/platforms.toml
ENERGY_CLASS = {"copter": "copter", "plane": "plane", "ugv": "car", "boat": "boat"}

# evaluation.md section 4.2, when sim/prices.toml cannot be read (only the dev tool uses these)
DEFAULT_PRICES: dict[str, Any] = {
    "version": "evaluation.md-4.2",
    "last_mile": {
        "standard": {"base_usd": 5.0, "per_km_usd": 0.30, "per_kg_usd": 0.50, "due_s": 3600,
                     "decay": [[0, 1.0], [10800, 0.4]], "late_is_harm": False},
        "urgent": {"base_usd": 7.0, "per_km_usd": 0.50, "per_kg_usd": 1.00, "due_s": 1800,
                   "decay": [[0, 1.0], [900, 0.5], [1800, 0.0]], "late_is_harm": False},
        "medical_emergency": {"base_usd": 20.0, "per_km_usd": 1.00, "per_kg_usd": 2.00, "due_s": 1800,
                              "decay": [[0, 1.0], [900, 0.5], [1800, 0.0]], "late_is_harm": True},
        "medical_resupply": {"base_usd": 20.0, "per_km_usd": 1.00, "per_kg_usd": 2.00, "due_s": 7200,
                             "decay": [[0, 1.0], [10800, 0.4]], "late_is_harm": False},
    },
}


def load_prices(path: Path | None = None) -> tuple[dict[str, Any], str | None]:
    """The price list (sim/prices.toml) and its sha256; the built-in copy of evaluation.md 4.2
    with no hash when the file is missing."""
    import hashlib
    p = path or REPO / "sim" / "prices.toml"
    try:
        b = p.read_bytes()
        return tomllib.loads(b.decode()), hashlib.sha256(b).hexdigest()
    except (OSError, tomllib.TOMLDecodeError):
        return DEFAULT_PRICES, None


def service_class(priority: int, named: str | None = None) -> str:
    if named:
        return named
    return {0: "standard", 1: "standard", 2: "urgent"}.get(int(priority), "medical_emergency")
