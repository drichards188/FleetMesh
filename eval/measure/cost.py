"""Operating cost, beside value and never blended with harm (METRICS.md section 8): a notional
cost list (sim/costs.toml) applied to what the run did, by component; cost per delivery, the
operator's share of it, and the margin (value earned less cost) per operator-hour and per
run-hour."""

from __future__ import annotations

import hashlib
import tomllib
from pathlib import Path
from typing import Any

from .model import Model, operators_of
from .scenario import REPO

COMPONENTS = ["operator", "vehicle_capital", "vehicle_maintenance", "energy", "hub_handling"]
COMPONENT_LABEL = {
    "operator": "operator on duty (loaded wage)",
    "vehicle_capital": "vehicles: capital, per hour on duty",
    "vehicle_maintenance": "vehicles: maintenance, per active hour",
    "energy": "energy",
    "hub_handling": "hub handling, per parcel loaded",
}
COSTS_PATH = REPO / "sim" / "costs.toml"


def load_costs(path: Path | None = None) -> tuple[dict[str, Any] | None, str | None, str | None]:
    """The cost list, its sha256, and why not when it cannot be read."""
    p = Path(path) if path is not None else COSTS_PATH
    try:
        b = p.read_bytes()
    except OSError:
        return None, None, f"no cost list at {p}"
    try:
        return tomllib.loads(b.decode()), hashlib.sha256(b).hexdigest(), None
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        return None, hashlib.sha256(b).hexdigest(), f"the cost list does not parse: {e}"


def _num(x: Any) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _r(x: float | None, d: int = 2) -> float | None:
    return None if x is None else round(x, d)


def loads_count(m: Model) -> int:
    """Parcels put aboard in the run: `parcel` events of state `loaded` (a parcel aboard at the
    start counts once, a parcel loaded again after coming home counts again)."""
    return sum(1 for p in m.parcels.values() for e in p.events if e["kind"] == "parcel" and e["state"] == "loaded")


def compute_cost(m: Model, run: dict[str, Any], value: dict[str, Any], outcomes: dict[str, dict[str, Any]],
                 activity: dict[str, Any], costs: dict[str, Any] | None, sha: str | None, why: str | None) -> dict[str, Any]:
    hours = m.end_s / 3600.0
    operators, op_note = operators_of(run)
    op_hours = operators * hours
    head = {"cost_list": {"version": (costs or {}).get("version"), "sha256": sha}}
    if costs is None:
        return {"available": False, "reason": why or "no cost list", **head}
    nulls: dict[str, str] = {}
    op = costs.get("operator") or {}
    wage, loaded = _num(op.get("wage_usd_per_h")), _num(op.get("loaded_factor"))
    if wage is None or loaded is None:
        nulls["operator"] = "the cost list has no [operator] wage_usd_per_h and loaded_factor"
        operator_usd = None
    else:
        operator_usd = op_hours * wage * loaded
    price = _num((costs.get("energy") or {}).get("electricity_usd_per_kwh"))

    plat_costs = costs.get("platform") or {}
    by_platform: dict[str, Any] = {}
    capital = maint = kwh = 0.0
    veh_ok = True
    for plat, a in (activity.get("by_platform") or {}).items():
        c = plat_costs.get(plat)
        row: dict[str, Any] = {"vehicles": a.get("vehicles"), "on_duty_h": a.get("on_duty_h"),
                               "active_h": a.get("active_h"), "distance_km": a.get("distance_km")}
        if not isinstance(c, dict):
            veh_ok = False
            nulls[f"platform:{plat}"] = f"sim/costs.toml has no [platform.{plat}]: its vehicles' cost is unknown"
            row.update({"capital_usd": None, "maintenance_usd": None, "energy_kwh": None})
            by_platform[plat] = row
            continue
        cap, life = _num(c.get("capital_usd")), _num(c.get("service_life_h"))
        row["capital_usd"] = _r(a["on_duty_h"] * cap / life, 4) if cap is not None and life else None
        mr = _num(c.get("maintenance_usd_per_active_h"))
        e_h, e_km = _num(c.get("energy_kwh_per_active_h")) or 0.0, _num(c.get("energy_kwh_per_km")) or 0.0
        if a.get("active_h") is None:
            row["maintenance_usd"] = None
            row["energy_kwh"] = None
            veh_ok = False
            nulls["activity"] = activity.get("reason") or "no truth samples"
        else:
            row["maintenance_usd"] = _r(a["active_h"] * mr, 4) if mr is not None else None
            row["energy_kwh"] = _r(a["active_h"] * e_h + (a.get("distance_km") or 0.0) * e_km, 4)
        for k in ("capital_usd", "maintenance_usd", "energy_kwh"):
            if row[k] is None:
                veh_ok = False
                nulls.setdefault(f"platform:{plat}", f"[platform.{plat}] lacks a figure, or its activity is unknown")
        if veh_ok:
            capital += row["capital_usd"]
            maint += row["maintenance_usd"]
            kwh += row["energy_kwh"]
        row["energy_usd"] = _r(row["energy_kwh"] * price, 4) if row["energy_kwh"] is not None and price is not None else None
        by_platform[plat] = row
    if not by_platform:
        veh_ok = False
        nulls["vehicles"] = "no vehicle is known (no truth samples and no fleet file)"
    if price is None:
        nulls["energy"] = "the cost list has no [energy] electricity_usd_per_kwh"
    hub = costs.get("hub") or {}
    h_min, h_wage = _num(hub.get("handling_min_per_load")), _num(hub.get("handler_wage_usd_per_h"))
    n_loads = loads_count(m)
    if h_min is None or h_wage is None or loaded is None:
        nulls["hub_handling"] = "the cost list has no [hub] handling_min_per_load and handler_wage_usd_per_h"
        hub_usd = None
    else:
        hub_usd = n_loads * h_min / 60.0 * h_wage * loaded

    comp = {
        "operator": operator_usd,
        "vehicle_capital": capital if veh_ok else None,
        "vehicle_maintenance": maint if veh_ok else None,
        "energy": kwh * price if veh_ok and price is not None else None,
        "hub_handling": hub_usd,
    }
    total = sum(comp.values()) if all(v is not None for v in comp.values()) else None
    if value.get("available"):
        deliveries = sum(1 for o in outcomes.values() if o["state"] in ("on_time", "late"))
        earned = _num(value.get("value_earned_usd"))
        deliveries_from = "jobs delivered (on time or late)"
    else:
        deliveries = sum(1 for p in m.parcels.values() if p.delivered_s is not None)
        earned = None
        deliveries_from = "parcels delivered (no job events: value unknown)"
    per_del = (lambda x: _r(x / deliveries, 4) if x is not None and deliveries else None)
    margin = earned - total if earned is not None and total is not None else None
    out: dict[str, Any] = {
        "available": True,
        **head,
        "operators": operators,
        "operator_hours": round(op_hours, 4),
        "run_hours": round(hours, 4),
        "rates": {"operator_usd_per_h": _r(wage * loaded, 4) if wage is not None and loaded is not None else None,
                  "electricity_usd_per_kwh": price,
                  "hub_usd_per_load": _r(h_min / 60.0 * h_wage * loaded, 4) if hub_usd is not None else None},
        "components_usd": {k: _r(v) for k, v in comp.items()},
        "total_usd": _r(total),
        "cost_per_run_hour_usd": _r(total / hours) if total is not None and hours > 0 else None,
        "by_platform": by_platform,
        "energy_kwh": _r(kwh, 3) if veh_ok else None,
        "loads": n_loads,
        "deliveries": deliveries,
        "deliveries_from": deliveries_from,
        "cost_per_delivery_usd": per_del(total),
        "cost_per_delivery_by_component_usd": {k: per_del(v) for k, v in comp.items()},
        "operator_cost_per_delivery_usd": per_del(operator_usd),
        "operator_share_of_cost": _r(operator_usd / total, 4) if operator_usd is not None and total else None,
        "value_earned_usd": earned,
        "margin_usd": _r(margin),
        "margin_per_operator_hour_usd": _r(margin / op_hours) if margin is not None and op_hours > 0 else None,
        "margin_per_run_hour_usd": _r(margin / hours) if margin is not None and hours > 0 else None,
        "margin_per_delivery_usd": per_del(margin),
        "not_counted": ("insurance, the hub's rent and chargers, software and its people, supervisors above the "
                        "operator, a model's spend (under oversight.quality.arm.model_spend), and harms, which are "
                        "never priced"),
    }
    if operators == 0:
        nulls["margin_per_operator_hour_usd"] = (op_note or "nobody on duty") + (
            "; no operator cost is charged, though a real operation pays for the person on duty whether or not "
            "they answer")
    elif op_note:
        out["operators_note"] = op_note
    if margin is None:
        nulls.setdefault("margin_usd", "value earned or the total cost is unknown")
    if not deliveries:
        nulls["cost_per_delivery_usd"] = "no delivery in the run"
    if nulls:
        out["null_reasons"] = nulls
    return out
