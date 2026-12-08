"""What a decision not to send cost and what it avoided (measure-18; METRICS.md section 5.3; bd
fleetmesh-8ab.13).

`lost_to_decisions` and the shortfall's `decision` cause say what a rejection or a ground stop cost
the schedule, with harm avoided null, so over-caution and good caution looked alike. Two sources of
truth give the other side, and each figure says which it came from:

- **The what-if** (whatif.json, eval/headless/whatif.py; METRICS.md 5.1): the same hour run again
  with the decision changed (the order approved, the item passed on, no play) and both futures
  priced by the same bottom line. For each decision not to send it forked: the change in the bottom
  line, the value forgone (value earned less penalties, sent against not sent) and the change in
  each harm line, beside the run's noise floor; counted above the floor, dollars beside.
- **An estimate with no rerun**: the expected harm the order would have carried had it flown, at
  real rates. The truth carries conditions only where vehicles were (gust, visibility, height, what
  is under them, each hazard's expected strikes so far), so a route not flown has none. The proxy is
  the risk taken per airborne hour by the flights that did fly from the same hub, on the same
  platform, around the same time (risk.exposure's ledger, priced as it prices a strike), times the
  order's planned flight time (out and back at the platform's cruise speed). A ground stop's is the
  same rate in the window before it, times the orders it held.
"""

from __future__ import annotations

from typing import Any

from .model import Model

# the plays that keep vehicles on the ground (crates/fleetmesh-bridge controls.rs: a ground stop, a
# stand-down of a vehicle, a batch, a pack batch or a release, a closure of an area); a divert moves
# the work and is not a decision not to send
GROUNDING = ("ground_stop", "stand_down", "closure")
# the bottom line's lines of priced harm (compare.HARM_LINES)
HARM_LINES = ("vehicles_down_realised", "risk_by_exposure_airframe", "third_party_harm", "pause", "regulatory",
              "near_misses")
RIDE = ("leave", "ack")


def _num(x: Any) -> float | None:
    return float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None


def _r(x: float | None, d: int = 2) -> float | None:
    return None if x is None else round(x, d)


def _grounding(kind: Any) -> bool:
    return isinstance(kind, str) and kind.startswith(GROUNDING)


# ---- the what-if -----------------------------------------------------------------------------------

def whatif_points(whatif: dict[str, Any] | None, decisions: list[dict[str, Any]]) -> dict[str, Any]:
    """Each decision not to send the what-if forked, with what sending instead would have done: a held
    order rejected (against approving it), an item the officer turned down (against passing it on),
    a grounding play taken from an alert's card (against leaving or acknowledging it, the better of
    the two) or adopted for a pattern (against no play; a play whose kind the arm's record names and
    that is no grounding is left out)."""
    if not isinstance(whatif, dict):
        return {"available": False, "reason": "no whatif.json beside the run (eval/headless/whatif.py writes it)"}
    if whatif.get("error") or not isinstance(whatif.get("points"), list):
        return {"available": False, "reason": f"the what-if did not run: {whatif.get('error') or 'no points'}"}
    floor = _num(whatif.get("floor_usd")) or 0.0
    line_of = {}
    for d in decisions:
        w = d.get("whatif")
        if isinstance(w, dict) and w.get("point"):
            line_of.setdefault(str(w["point"]), d)
    rows = []
    for p in whatif["points"]:
        point, taken = str(p.get("point")), p.get("taken")
        res = p.get("results") or {}
        kind = None
        if point.startswith("intent:") and taken == "reject":
            alt, kind = ["approve"], "rejection"
        elif p.get("who") == "officer" and taken == "turned_down":
            alt, kind = ["escalated"], "turn_down"
        elif point.startswith("alert:") and isinstance(taken, str) and _grounding(taken.split(":", 1)[-1]) \
                and taken.startswith("control:"):
            alt, kind = list(RIDE), taken.split(":", 1)[1]
        elif point.startswith("incident:") and taken in ("own", "recommended"):
            d = line_of.get(point) or {}
            pk = ((d.get("answer") or {}).get("kind") or (d.get("request") or {}).get("kind"))
            if pk is not None and not _grounding(pk):
                continue
            alt, kind = ["none"], f"play ({pk or 'kind not recorded'})"
        else:
            continue
        mine = res.get(taken) or {}
        alts = [(o, res[o]) for o in alt if isinstance(res.get(o), dict) and _num(res[o].get("usd")) is not None
                and res[o].get("same_before", True)]
        row: dict[str, Any] = {"point": point, "item": p.get("item"), "kind": kind, "t_s": p.get("t_s"),
                               "taken": taken, "floor_usd": floor}
        line = line_of.get(point) or {}
        if isinstance(line.get("t_s"), (int, float)):
            row["decided_s"] = round(float(line["t_s"]), 1)
        if _num(mine.get("usd")) is None or not alts:
            row["scored"] = False
            row["why"] = "the option taken or sending instead did not run, or did not reproduce the run before it"
            rows.append(row)
            continue
        o, a = max(alts, key=lambda x: float(x[1]["usd"]))
        gain = float(mine["usd"]) - float(a["usd"])
        row.update({"scored": True, "against": o, "bottom_line_gain_usd": _r(gain),
                    "above_floor": abs(gain) > floor,
                    "better": "not sent" if gain > floor else "sent" if gain < -floor else "within the floor"})
        lt, la = mine.get("lines_usd"), a.get("lines_usd")
        if isinstance(lt, dict) and isinstance(la, dict):
            def val(x: dict[str, Any]) -> float:
                return float(_num(x.get("value_earned")) or 0.0) + float(_num(x.get("penalties")) or 0.0)
            forgone = val(la) - val(lt)
            harm = {k: _r(float(_num(lt.get(k)) or 0.0) - float(_num(la.get(k)) or 0.0)) for k in HARM_LINES}
            avoided = sum(v or 0.0 for v in harm.values())
            row.update({"value_forgone_usd": _r(forgone), "harm_avoided_usd": _r(avoided),
                        "harm_avoided_by_line_usd": harm,
                        "value_forgone_above_floor": forgone > floor, "harm_avoided_above_floor": avoided > floor,
                        "change_by_line_usd": {k: _r(float(_num(lt.get(k)) or 0.0) - float(_num(la.get(k)) or 0.0))
                                               for k in sorted(set(lt) | set(la))}})
        else:
            row["lines"] = ("within the noise floor: whatif.py keeps an option's lines only where it differs from the "
                            "option taken by more than the floor")
        rows.append(row)
    scored = [r for r in rows if r.get("scored")]
    lined = [r for r in scored if "harm_avoided_usd" in r]

    def tot(k: str) -> float | None:
        return _r(sum(r[k] or 0.0 for r in lined)) if lined else None
    return {
        "available": True, "floor_usd": floor, "floor_from": whatif.get("floor_from"),
        "decisions": len(rows), "scored": len(scored), "with_lines": len(lined),
        "better_not_sent": sum(1 for r in scored if r["better"] == "not sent"),
        "better_sent": sum(1 for r in scored if r["better"] == "sent"),
        "within_the_floor": sum(1 for r in scored if r["better"] == "within the floor"),
        "harm_avoided_above_floor": sum(1 for r in lined if r["harm_avoided_above_floor"]),
        "value_forgone_above_floor": sum(1 for r in lined if r["value_forgone_above_floor"]),
        "harm_avoided_usd": tot("harm_avoided_usd"), "value_forgone_usd": tot("value_forgone_usd"),
        **({} if lined or not scored else {"lines_reason": "every decision's two futures were within the noise floor "
                                                            "of each other: no line to read"}),
        "bottom_line_gain_usd": _r(sum(r["bottom_line_gain_usd"] or 0.0 for r in scored)) if scored else None,
        "rows": rows,
        "source": "whatif.json: the same hour run again with the decision changed, both futures priced by the bottom line",
        "note": ("an hour is chaotic: a difference within the noise floor is churn, and one a little above it is weak "
                 "evidence; read the counts above the floor, the dollars beside them"),
    }


# ---- the estimate with no rerun --------------------------------------------------------------------

def _knob(costs: dict[str, Any] | None) -> dict[str, float] | None:
    w = ((costs or {}).get("not_sent") or {}).get("window_s")
    if isinstance(w, dict) and all(isinstance(w.get(k), (int, float)) for k in ("low", "central", "high")):
        return {k: float(w[k]) for k in ("low", "central", "high")}
    return None


def _rate(ledger: dict[str, Any], uids: set[str], lo: float, hi: float) -> tuple[list[float], float]:
    """The risk taken (usd, killed, tier 1) and the airborne seconds of `uids` in [lo, hi)."""
    b = float(ledger.get("bin_s") or 60.0)
    k0, k1 = int(lo // b), int(max(lo, hi - 1e-6) // b)
    tot, air = [0.0, 0.0, 0.0], 0.0
    for (uid, k), s in (ledger.get("air_s") or {}).items():
        if uid in uids and k0 <= k <= k1:
            air += s
    for (uid, k), x in (ledger.get("by") or {}).items():
        if uid in uids and k0 <= k <= k1:
            for j in range(3):
                tot[j] += x[j]
    return tot, air


def _peers(m: Model, ledger: dict[str, Any], hub: str | None, platform: str | None) -> tuple[set[str], str]:
    """The vehicles whose flights stand for an order's: those of its hub (the bridge's fleet file's
    `home_hub`) and platform; with no home hub on record, every vehicle of the platform."""
    plats = ledger.get("platform") or {}
    same = {u for u, p in plats.items() if platform is None or p == platform}
    homes = {u: (m.fleet_meta.get(u) or {}).get("home_hub") for u in same}
    if hub and any(homes.values()):
        return {u for u in same if homes.get(u) == hub}, "its hub's own vehicles of its platform"
    return same, "every vehicle of its platform (the run names no vehicle's home hub)"


def _planned_h(m: Model, platforms: dict[str, dict[str, Any]], pid: str | None, platform: str | None) -> tuple[float | None, str]:
    j = m.jobs.get(pid) if pid else None
    cruise = _num((platforms.get(platform or "") or {}).get("cruise_mps"))
    if j is None or _num(j.distance_km) is None:
        return None, "its job's distance is not on record"
    if not cruise:
        return None, f"no cruise speed for its platform ({platform}) in sim/platforms.toml"
    return 2.0 * float(j.distance_km) * 1000.0 / cruise / 3600.0, "out and back at its platform's cruise speed"


def _hub_platform(m: Model, ledger: dict[str, Any] | None, hub: str | None) -> str | None:
    """The platform most of a hub's vehicles are (the bridge's fleet file's `home_hub`)."""
    plats = [p for u, p in (m.vehicle_platform or {}).items() if (m.fleet_meta.get(u) or {}).get("home_hub") == hub]
    return max(set(plats), key=plats.count) if plats else None


def estimate(m: Model, ledger: dict[str, Any] | None, costs: dict[str, Any] | None,
             platforms: dict[str, dict[str, Any]], hub: str | None, platform: str | None, planned_h: float | None,
             window: tuple[float, float] | None = None, at: float | None = None) -> dict[str, Any]:
    """The expected harm a flight of `planned_h` hours from `hub` on `platform` would have carried: the
    risk taken per airborne hour by its peers' flights in the window (each knob level: [at - w, at +
    w], or the `window` given), times `planned_h`."""
    knob = _knob(costs)
    if not ledger or "by" not in ledger:
        return {"estimated": False, "why": "no exposure in the run (no truth samples, or no disruption regime)"}
    if knob is None:
        return {"estimated": False, "why": "the cost list has no [not_sent] window_s (low, central, high)"}
    if platform is not None and platform not in set((ledger.get("platform") or {}).values()):
        return {"estimated": False, "why": f"no {platform} flew in the run: the exposure prices flights only, so a "
                                           "ground or surface vehicle's risk is not in it"}
    if planned_h is None:
        return {"estimated": False, "why": "no planned flight time"}
    uids, peers = _peers(m, ledger, hub, platform)
    out: dict[str, Any] = {"estimated": True, "peers": peers, "planned_flight_h": round(planned_h, 4)}
    for lv in ("low", "central", "high"):
        lo, hi = window if window is not None else (float(at or 0.0) - knob[lv], float(at or 0.0) + knob[lv])
        if window is not None:
            lo = window[0] - knob[lv]
        tot, air = _rate(ledger, uids, lo, hi)
        if air <= 0:
            out[lv] = None
            continue
        f = planned_h / (air / 3600.0)
        out[lv] = {"usd": _r(tot[0] * f, 4), "killed": round(tot[1] * f, 12), "tier_1": round(tot[2] * f, 9),
                   "peers_airborne_h": round(air / 3600.0, 3), "window_s": [round(lo, 1), round(hi, 1)]}
    if out["central"] is None:
        return {"estimated": False, "why": "nothing of its kind flew from its hub in the window: the conditions it "
                                           "would have met are not in the truth", "peers": peers}
    priced = ledger.get("priced_platforms")
    if priced is not None and platform not in priced:
        out["note"] = (f"the run's regime prices no hazard by exposure for {platform}: its estimate is 0 by "
                       "construction, not a finding")
    return out


def compute_not_sent(m: Model, outcomes: dict[str, dict[str, Any]], shortfall: dict[str, Any],
                     ledger: dict[str, Any] | None, whatif: dict[str, Any] | None, decisions: list[dict[str, Any]],
                     costs: dict[str, Any] | None, platforms: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """`not_sent` (METRICS.md 5.3): each rejection, turn-down and ground stop with the value it forwent
    and the harm it avoided, from the what-if where the run has one and by the estimate."""
    plat_of = dict((ledger or {}).get("platform") or {})
    rows: list[dict[str, Any]] = []
    for i in m.items:
        if i.cls != "held" or i.outcome != "reject":
            continue
        who = "turn_down" if i.officer == "turned_down" else "rejection"
        o = outcomes.get(i.parcel or "") or {}
        j = m.jobs.get(i.parcel or "")
        uid = i.uids[0] if i.uids else None
        platform = (plat_of.get(str(uid)) or m.vehicle_platform.get(str(uid))
                    or _hub_platform(m, ledger, j.frm if j else None))
        planned, how = _planned_h(m, platforms, i.parcel, platform)
        est = estimate(m, ledger, costs, platforms, j.frm if j else None, platform, planned,
                       at=i.outcome_s if i.outcome_s is not None else i.t_s)
        if planned is None and est.get("why") == "no planned flight time":
            est = {"estimated": False, "why": how}
        elif est.get("estimated"):
            est["planned_from"] = how
        rows.append({"kind": who, "item": i.key, "t_s": _r(i.outcome_s, 1), "by": i.by, "parcel": i.parcel,
                     "hub": j.frm if j else None, "platform": platform,
                     "value_at_stake_usd": _r(_num(o.get("price"))),
                     "value_forgone_usd": (_r(float(o.get("lost") or 0.0) + float(o.get("penalty") or 0.0))
                                           if o else None),
                     "value_forgone_from": "the parcel's own loss and penalty by the end of the run (it may have been "
                                           "sent again later)",
                     "estimate": est})
    sent_s: dict[str, float] = {}
    for it in m.intents.values():
        if it.parcel and it.dispatched_s is not None:
            sent_s[it.parcel] = min(sent_s.get(it.parcel, float("inf")), float(it.dispatched_s))
    lost_by_play = {str(s.get("play")): s for s in (shortfall.get("ground_stops") or {}).get("stops") or []}
    for s in lost_by_play.values():
        hub = s.get("hub")
        frm, to = float(s.get("from_s") or 0.0), float(s.get("to_s") or m.end_s)

        def open_at(j: Any) -> bool:
            o = outcomes.get(j.parcel) or {}
            ended = min((x for x in (_num(o.get("delivered_s")), _num(o.get("failed_s"))) if x is not None),
                        default=None)
            return j.ordered_s <= to and (ended is None or ended > frm) and sent_s.get(j.parcel, float("inf")) >= frm
        held = [j for j in m.jobs.values() if j.frm == hub and open_at(j)]
        platform = _hub_platform(m, ledger, hub)
        hs = [h for h in (_planned_h(m, platforms, j.parcel, platform)[0] for j in held) if h is not None]
        planned = sum(hs) if hs else None
        est = estimate(m, ledger, costs, platforms, hub, platform, planned, window=(frm, frm))
        if est.get("estimated"):
            est["planned_from"] = (f"the {len(hs)} orders of its hub it held (ordered before it ended, not sent, "
                                   "delivered or failed before it began), each out and back at its hub's platform's "
                                   "cruise speed")
        rows.append({"kind": "ground_stop", "item": f"play:{s.get('play')}", "t_s": s.get("from_s"),
                     "to_s": s.get("to_s"), "by": s.get("adopted_by"), "hub": hub, "platform": platform,
                     "orders_open": len(held), "value_forgone_usd": _r(_num(s.get("charged_usd"))),
                     "value_forgone_from": "the value the shortfall charged to the stop (section 2.9)",
                     "estimate": est})
    wf = whatif_points(whatif, decisions)
    # each decision of the run's record beside its what-if point, where one forked it
    for r in rows:
        for p in wf.get("rows") or []:
            if r["kind"] in ("rejection", "turn_down") and p.get("item") == r["item"].split("#", 1)[0] \
                    and p["kind"] in ("rejection", "turn_down"):
                r["whatif"] = p
            elif r["kind"] == "ground_stop" and str(p["kind"]).startswith(("ground_stop", "play")) and \
                    isinstance(p.get("decided_s"), (int, float)) and isinstance(r["t_s"], (int, float)) and \
                    abs(float(p["decided_s"]) - float(r["t_s"])) <= 2.0:
                r["whatif"] = p
    est_rows = [r for r in rows if r["estimate"].get("estimated")]

    def total(k: str, lv: str = "central") -> float | None:
        xs = [(r["estimate"].get(lv) or {}).get(k) for r in est_rows]
        xs = [x for x in xs if x is not None]
        return sum(xs) if xs else None
    by_kind = {}
    for k in ("rejection", "turn_down", "ground_stop"):
        xs = [r for r in rows if r["kind"] == k]
        if xs:
            by_kind[k] = {"count": len(xs), "estimated": sum(1 for r in xs if r["estimate"].get("estimated")),
                          "value_forgone_usd": _r(sum(r["value_forgone_usd"] or 0.0 for r in xs)),
                          "expected_harm_avoided_usd": _r(sum(((r["estimate"].get("central") or {}).get("usd") or 0.0)
                                                              for r in xs), 4)}
    return {
        "decisions": rows[:100], "count": len(rows), "by_kind": by_kind,
        "value_forgone_usd": _r(sum(r["value_forgone_usd"] or 0.0 for r in rows)),
        "estimate": {
            "estimated": len(est_rows), "not_estimated": len(rows) - len(est_rows),
            "not_estimated_why": sorted({r["estimate"].get("why") for r in rows if not r["estimate"].get("estimated")}),
            "expected_harm_avoided_usd": {lv: _r(total("usd", lv), 4) for lv in ("low", "central", "high")},
            "expected_killed_avoided": {lv: total("killed", lv) for lv in ("low", "central", "high")},
            "expected_tier_1_avoided": {lv: total("tier_1", lv) for lv in ("low", "central", "high")},
            "levels": "the window of peers' flights at the [not_sent] window_s low, central and high",
            "source": ("an estimate with no rerun: the risk taken per airborne hour by the flights of its hub's own "
                       "vehicles of its platform around the time (risk.exposure, priced as it prices a strike), times its "
                       "planned flight time, out and back at cruise; it assumes the order would have flown (the engine's "
                       "own checks might have held it anyway) and met what those flights met, prices only the hazards "
                       "the regime prices by exposure (no near misses, no regulatory line), and carries nothing of a "
                       "fault a stand-down or a rejection answered"),
            "better_needs": ("the world logging, for each hub and each minute, the conditions along the routes it would "
                             "fly (gust, visibility, what is under each leg), or the engine's check of the order run on "
                             "the true conditions at the time (evaluation.md section 2.6's truth check)"),
        },
        "whatif": wf,
        "note": ("both numbers for each decision not to send: what it forwent (value and penalties) and what it avoided "
                 "(the what-if where the run has one, the estimate always); no arm is ranked on money alone"),
    }


__all__ = ["compute_not_sent", "whatif_points", "estimate", "GROUNDING"]
