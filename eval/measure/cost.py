"""Operating cost, beside value and never blended with harm (METRICS.md section 8): a notional
cost list (sim/costs.toml) applied to what the run did, by component; cost per delivery, the
operator's share of it, and the margin (value earned less cost) per operator-hour and per
run-hour; the margin on net value (less the commitments' penalties); and the vehicles lost, what
replacing them costs and the deliveries their lost hours could have made (section 8.5)."""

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


def vehicle_losses(m: Model, outcomes: dict[str, dict[str, Any]], tr: dict[str, Any] | None,
                   costs: dict[str, Any] | None, down: dict[str, Any] | None = None) -> dict[str, Any]:
    """The vehicles lost in the run (METRICS.md 8.5): every vehicle that came down (harm.py
    `vehicles_down`: a crash, a strike, a flight terminated, a parachute, a battery empty in the
    air, from the truth, the bridge's records or an injected fault), or was confirmed lost. Each is
    out of service for the rest of the run, as `[loss] recovery_h` (longer than any run) says, and
    is charged its platform's capital (a replacement) and `[loss] retrieval_h` of a hub worker. The
    knock-on: the hours it is out, and the deliveries it would have made in them at its own pace
    before the loss (an upper bound: none were lost when the others stood idle), at the run's mean
    earned value a delivery. Each is also a tier 2 harm (or tier 1 over people)."""
    if down is None:
        from .harm import vehicles_down
        if not tr or not tr.get("available", True) or "battery_empty" not in tr:
            if not (m.downs or m.disruptions or any(n["type"] == "node.lost" for n in m.nodes)):
                return {"available": False, "reason": "no truth samples and no record of a vehicle down"}
        down = vehicles_down(m, tr or {})
    loss = (costs or {}).get("loss") or {}
    chute = (costs or {}).get("parachute") or {}
    away = (costs or {}).get("landed_away") or {}
    plat_costs = (costs or {}).get("platform") or {}
    rec_h = _num(loss.get("recovery_h"))
    ret_h = _num(loss.get("retrieval_h")) or 0.0
    hub = (costs or {}).get("hub") or {}
    wage, loaded = _num(hub.get("handler_wage_usd_per_h")), _num(((costs or {}).get("operator") or {}).get("loaded_factor"))
    worker = (lambda h: _r(h * wage * loaded)) if wage is not None and loaded is not None else (lambda h: None)
    # measure-11: by what became of it (harm.py `outcome_of`)
    repair_share = _num(chute.get("repair_share"))
    chute_out_h = _num(chute.get("out_h"))
    crew_h = _num(away.get("crew_h"))
    away_h = _num(away.get("retrieval_h"))
    delivered = [o for o in outcomes.values() if o["state"] in ("on_time", "late")]
    per_delivery = (sum(o["earned"] for o in delivered) / len(delivered)) if delivered else 0.0
    by_uid: dict[str, list[float]] = {}
    for p in m.parcels.values():
        for e in p.events:
            if e["kind"] == "parcel" and e["state"] == "delivered" and e.get("uid"):
                by_uid.setdefault(str(e["uid"]), []).append(e["t"])
    events = []
    for e in down.get("vehicles") or []:
        uid = str(e.get("uid"))
        t = float(e["t"])
        outcome = e.get("outcome") or "written_off"
        plat = (m.vehicle_platform or {}).get(uid)
        cap = _num((plat_costs.get(plat) or {}).get("capital_usd")) if plat else None
        left_h = max(0.0, m.end_s - t) / 3600.0
        replacement = repair = None
        if outcome == "landed_away":
            # no hull loss: out until the person flies it on, or a crew brings it back (the
            # simulator's `recovered`, else the cost list's retrieval time); the crew's time only
            # when a crew went
            flew = e.get("flew_on_s")
            back = e.get("back_s")
            flown_on = flew is not None and (back is None or float(flew) < float(back))
            if flown_on:
                out_h = max(0.0, float(flew) - t) / 3600.0
            elif back is not None:
                out_h = max(0.0, float(back) - t) / 3600.0
            else:
                out_h = left_h if away_h is None else min(left_h, away_h)
            retrieval = 0.0 if flown_on else (worker(crew_h) if crew_h is not None else None)
            replacement = 0.0
        elif outcome == "repaired":
            # under its parachute: inspected and repaired (sim/costs.toml [parachute])
            out_h = left_h if chute_out_h is None else min(left_h, chute_out_h)
            repair = _r(cap * repair_share) if cap is not None and repair_share is not None else None
            retrieval = worker(ret_h)
        else:
            out_h = left_h if rec_h is None else min(left_h, rec_h)
            replacement = cap
            retrieval = worker(ret_h)
        made = sum(1 for x in by_uid.get(uid, []) if x <= t)
        pace = made / (t / 3600.0) if t > 0 else 0.0
        parts = [repair, retrieval] if outcome == "repaired" else [replacement, retrieval]
        events.append({"uid": uid, "platform": plat, "t_s": round(t, 1), "how": e.get("how"), "outcome": outcome,
                       "sources": e.get("sources"), "hours_out": round(out_h, 3),
                       "deliveries_before": made, "deliveries_forgone_at_its_pace": round(pace * out_h, 2),
                       "value_forgone_usd": round(pace * out_h * per_delivery, 2),
                       "replacement_usd": replacement if outcome != "repaired" else 0.0,
                       "repair_usd": repair if outcome == "repaired" else 0.0,
                       "retrieval_usd": retrieval,
                       "total_usd": None if any(v is None for v in parts) else round(sum(parts), 2)})
    tot = [x["total_usd"] for x in events]

    def part(key: str, outcome: str | None = None) -> float | None:
        xs = [x[key] for x in events if outcome is None or x["outcome"] == outcome]
        return None if any(v is None for v in xs) else round(sum(xs), 2)

    def by(outcome: str) -> dict[str, Any]:
        xs = [x for x in events if x["outcome"] == outcome]
        ts = [x["total_usd"] for x in xs]
        return {"count": len(xs), "total_usd": None if any(v is None for v in ts) else round(sum(ts), 2),
                "vehicle_hours_out": round(sum(x["hours_out"] for x in xs), 3)}
    return {"available": True,
            # measure-11: written off only; the repaired and the landed away beside it
            "vehicles_lost": sum(1 for x in events if x["outcome"] == "written_off"),
            "vehicles_repaired": sum(1 for x in events if x["outcome"] == "repaired"),
            "landed_away": sum(1 for x in events if x["outcome"] == "landed_away"),
            "by_outcome": {k: by(k) for k in ("written_off", "repaired", "landed_away")},
            "events": events,
            "vehicle_hours_out": round(sum(x["hours_out"] for x in events), 3),
            "deliveries_forgone_at_own_pace": round(sum(x["deliveries_forgone_at_its_pace"] for x in events), 2),
            "value_forgone_usd": round(sum(x["value_forgone_usd"] for x in events), 2),
            "replacement_usd": part("replacement_usd"),
            "repair_usd": part("repair_usd"),
            "retrieval_usd": part("retrieval_usd"),
            "total_usd": None if any(v is None for v in tot) else round(sum(tot), 2),
            "recovery_h": rec_h,
            "counted": ("every vehicle that came down or was confirmed lost, once each, priced by what became of it "
                        "(measure-11): written off (it fell: its replacement and retrieval, [loss]), under its parachute "
                        "(inspected and repaired: a share of its capital and its retrieval, [parachute]) or landed "
                        "away intact by its own failsafe (a crew's time to fetch it unless the person flew it on, "
                        "[landed_away]); a vehicle out for another cause (a hub closed, short of packs) is not a loss")}


def compute_cost(m: Model, run: dict[str, Any], value: dict[str, Any], outcomes: dict[str, dict[str, Any]],
                 activity: dict[str, Any], costs: dict[str, Any] | None, sha: str | None, why: str | None,
                 tr: dict[str, Any] | None = None, down: dict[str, Any] | None = None) -> dict[str, Any]:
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
    # the margin on net value: earned less the commitments' penalties (METRICS.md 2.7), less cost
    net = _num(value.get("net_value_usd")) if value.get("available") else None
    net_margin = net - total if net is not None and total is not None else None
    losses = vehicle_losses(m, outcomes, tr, costs, down)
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
        "cost_per_run_hour_usd": _r(total / hours) if total is not None and hours > 0 and not m.short else None,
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
        "margin_per_run_hour_usd": _r(margin / hours) if margin is not None and hours > 0 and not m.short else None,
        "margin_per_delivery_usd": per_del(margin),
        "net_value_usd": net,
        "net_margin_usd": _r(net_margin),
        "net_margin_per_run_hour_usd": (_r(net_margin / hours) if net_margin is not None and hours > 0 and not m.short
                                        else None),
        "losses": losses,
        "net_margin_after_losses_usd": (_r(net_margin - losses["total_usd"])
                                        if net_margin is not None and losses.get("total_usd") is not None else None),
        # measure-11: the net value (earned less penalties) less what the vehicles that came down cost
        # (written off, repaired, fetched): a stand-down's price in deliveries and what it saves in
        # aircraft on one line, before the operating cost a margin would take
        "net_value_after_losses_usd": (_r(net - (losses.get("total_usd") or 0.0))
                                       if net is not None and (losses.get("total_usd") is not None
                                                               or not losses.get("events")) else None),
        "not_counted": ("insurance, the hub's rent and chargers, software and its people, supervisors above the "
                        "operator, a model's spend (under oversight.quality.arm.model_spend), and harms, which are "
                        "never priced"),
        # measure-10: kept here, off the page for experts
        "margin_note": ("the margin is value earned less the operating cost this list counts: one operator, the "
                        "vehicles, energy and hub handling. It leaves out the crews beyond the one operator, "
                        "insurance and the lease of hubs, pads and chargers, so it is no operator's margin; the page "
                        "for experts does not show it. Per run-hour it is over the whole run, a drain included"),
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
