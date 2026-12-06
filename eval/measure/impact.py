"""The impact of each decision: what happened next to the parcel and the vehicles a held item
concerned, and the scenario's reference decisions scored against the log (METRICS.md section 5)."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from .model import Item, Model

TAIL_S = 1800.0   # how long after a decision a vehicle's alerts and harms are tied to it, without a parcel


def _callsign_key(s: str) -> str:
    return "-".join(str(s).lower().replace("_", " ").split())


def uid_names(fleet: dict[str, Any], truth: list[dict[str, Any]]) -> dict[str, str]:
    """Callsign key ("drone-14") to uid, from the fleet file and the truth samples."""
    out: dict[str, str] = {}
    for uid, v in (fleet or {}).items():
        if isinstance(v, dict) and v.get("callsign"):
            out[_callsign_key(v["callsign"])] = str(uid)
    for s in truth[:1]:
        for v in s.get("ours") or []:
            if v.get("callsign"):
                out.setdefault(_callsign_key(v["callsign"]), str(v.get("uid")))
    return out


def _vehicle_events(m: Model, harm_events: dict[str, list[dict[str, Any]]]) -> dict[str, list[tuple[float, str]]]:
    by: dict[str, list[tuple[float, str]]] = defaultdict(list)
    for e in m.issues:
        if e.get("uid"):
            by[str(e["uid"])].append((e["t"], f"alert:{e['kind']}"))
    for e in m.op_failures:
        by[e["uid"]].append((e["t"], e["kind"]))
    for e in m.failsafes:
        by[e["uid"]].append((e["t"], "failsafe"))
    for kind, evs in harm_events.items():
        for e in evs:
            for u in e.get("uids") or ([e["uid"]] if e.get("uid") else []):
                by[str(u)].append((e["t"], kind))
    for v in by.values():
        v.sort()
    return by


def decision_impacts(m: Model, outcomes: dict[str, dict[str, Any]], decisions: list[dict[str, Any]],
                     harm_events: dict[str, list[dict[str, Any]]]) -> dict[str, Any]:
    dec_by_item: dict[str, dict[str, Any]] = {}
    for d in decisions:
        dec_by_item.setdefault(str(d.get("item")), d)
    veh = _vehicle_events(m, harm_events)
    parcel_alerts: dict[str, list[tuple[float, str]]] = defaultdict(list)
    for e in m.issues:
        if e.get("parcel"):
            parcel_alerts[e["parcel"]].append((e["t"], f"alert:{e['kind']}"))
    rows: list[dict[str, Any]] = []
    for i in m.items:
        if i.cls != "held" or i.reached_s is None:
            continue
        rows.append(_impact(m, i, outcomes, dec_by_item.get(i.key), veh, parcel_alerts))
    # the arm's actions on things that were not held orders (alerts, plays)
    others = [d for d in decisions if not str(d.get("item", "")).startswith("intent:")]
    table: dict[tuple[str, str, str], dict[str, Any]] = {}
    for r in rows:
        key = (r["kind"], ",".join(sorted(r["codes"])) or "(none)", r["action"])
        g = table.setdefault(key, {"kind": key[0], "codes": key[1], "action": key[2], "items": 0, "with_a_job": 0,
                                   "value_at_stake_usd": 0.0, "value_earned_usd": 0.0, "value_lost_usd": 0.0,
                                   "on_time": 0, "late": 0, "failed": 0, "open": 0, "bad_outcomes": 0})
        g["items"] += 1
        if r["job"]:
            g["with_a_job"] += 1
            g["value_at_stake_usd"] += r["job"]["price"]
            g["value_earned_usd"] += r["job"]["earned"]
            g["value_lost_usd"] += r["job"]["lost"]
            st = r["job"]["state"]
            g[{"on_time": "on_time", "late": "late", "failed": "failed"}.get(st, "open")] += 1
        if r["bad"]:
            g["bad_outcomes"] += 1
    groups = sorted(table.values(), key=lambda g: (-g["items"], g["kind"], g["codes"], g["action"]))
    for g in groups:
        for k in ("value_at_stake_usd", "value_earned_usd", "value_lost_usd"):
            g[k] = round(g[k], 2)
    return {"items": rows, "table": groups,
            "other_actions": [{"item": d.get("item"), "kind": d.get("kind"), "action": d.get("action"),
                               "t_s": d.get("t_s"), "status": d.get("status")} for d in others]}


def _impact(m: Model, i: Item, outcomes: dict[str, dict[str, Any]], d: dict[str, Any] | None,
            veh: dict[str, list[tuple[float, str]]], parcel_alerts: dict[str, list[tuple[float, str]]]) -> dict[str, Any]:
    t_dec = i.outcome_s if i.outcome_s is not None else m.end_s
    o = outcomes.get(i.parcel) if i.parcel else None
    if o is not None:
        fate_t = o.get("delivered_s") or o.get("failed_s")
        until = fate_t if fate_t is not None and fate_t >= t_dec else min(m.end_s, t_dec + TAIL_S)
    else:
        until = min(m.end_s, t_dec + TAIL_S)
    after: list[str] = []
    for u in i.uids:
        after += [f"{u}:{w}" for (t, w) in veh.get(u, []) if t_dec <= t <= until]
    if i.parcel:
        after += [w for (t, w) in parcel_alerts.get(i.parcel, []) if t_dec <= t <= until and f"{w}" not in after]
    job = None
    if o is not None:
        job = {k: o[k] for k in ("price", "state", "late_s", "earned", "lost", "class")}
    bad = bool(after) or (job is not None and job["state"] in ("late", "failed", "open_past_due"))
    return {
        "item": i.key, "kind": i.kind, "codes": i.codes, "risk_class": i.risk_class, "cell": i.cell,
        "t_s": i.t_s, "deadline_s": i.deadline_s, "action": i.outcome, "action_s": i.outcome_s, "by": i.by,
        "arm_action": None if d is None else d.get("action"), "arm_reason": None if d is None else d.get("reason"),
        "arm_status": None if d is None else d.get("status"),
        "parcel": i.parcel, "uids": i.uids, "job": job, "after": after[:20], "bad": bad,
    }


def _one_score(scores: list[str]) -> str:
    """A reference item's one score from its matches' (measure-10: an item scores once, however
    many records it matched): agree or disagree when every answered match did, `mixed` when they
    split, else unanswered, else open."""
    ans = [s for s in scores if s in ("agree", "disagree")]
    if ans:
        return ans[0] if len(set(ans)) == 1 else "mixed"
    if "unanswered" in scores:
        return "unanswered"
    return "not applicable" if scores and all(s == "not applicable" for s in scores) else "open"


def score_reference(m: Model, reference: list[dict[str, Any]], names: dict[str, str],
                    officer_on: bool | None = None) -> dict[str, Any]:
    """Each reference item matched by kind, reason code and uid within [at_s, at_s + window_s]
    (and, when the item names them, `only`: the reason is its only code; `without`: none of these
    codes; `priority`, `mass_kg`, `distance_km` = [lo, hi]: its job's); each match scored against
    `reference` by the response it got: the person's approval or rejection where there is one,
    else the officer's turning it down (a rejection), else unanswered (expired, gone on). An item
    with `alert` instead of `kind` matches an issue alert of that kind (and uid), or an alert the log
    knows only from its routing; it is about routing (`reference = "person"`: it should reach the
    person; `"officer"`: the officer should settle it), so on a run with no officer it is not
    applicable. Each reference item scores once (`_one_score`), however many records it matched,
    and the totals count items. An item the log never produced is a missed scenario step, not an
    error (scenarios.md section 6)."""
    if not reference:
        return {"items": [], "note": "the scenario has no reference.toml items"}
    if officer_on is None:
        officer_on = m.officer_seen
    held = [i for i in m.items if i.cls == "held"]
    out = []
    for ref in reference:
        when = ref.get("when") or {}
        at = float(when.get("at_s", 0.0))
        win = float(when.get("window_s", 0.0))
        match = ref.get("match") or {}
        want_uid = None
        if match.get("uid") is not None:
            want_uid = names.get(_callsign_key(match["uid"]), str(match["uid"]))
        hits = []
        if match.get("alert"):
            for i in m.items + m.triage_alerts:
                if i.cls == "alert" and i.kind == match["alert"] and at <= i.t_s <= at + win \
                        and (want_uid is None or want_uid in i.uids):
                    hits.append(i)
        for i in ([] if match.get("alert") else held):
            if not (at <= i.t_s <= at + win):
                continue
            if match.get("kind") and i.kind != match["kind"]:
                continue
            if match.get("reason") and match["reason"] not in i.codes:
                continue
            if want_uid is not None and want_uid not in i.uids:
                continue
            if match.get("only") and i.codes != [match.get("reason")]:
                continue
            if match.get("without") and set(match["without"]) & set(i.codes):
                continue
            ranges = [(k, match[k]) for k in ("priority", "mass_kg", "distance_km") if match.get(k) is not None]
            if ranges:
                job = m.jobs.get(i.parcel) if i.parcel else None
                vals = [(getattr(job, k, None), lo, hi) for k, (lo, hi) in ranges] if job is not None else [(None, 0, 0)]
                if any(v is None or not (lo <= v <= hi) for v, lo, hi in vals):
                    continue
            hits.append(i)
        scored = []
        for i in hits:
            a = i.outcome
            if match.get("alert"):
                # an alert asks no answer: what is scored is where it went, which only an officer decides
                reached = i.reached_s is not None
                a = "reached" if reached else (i.officer or "open")
                settled = i.officer in ("handled", "turned_down")
                if not officer_on:
                    s = "not applicable"
                elif ref.get("reference") == "person":
                    s = "agree" if reached else "disagree" if settled else "open"
                elif ref.get("reference") == "officer":
                    s = "agree" if settled else "disagree" if reached else "open"
                else:
                    s = "open"
                scored.append({"item": i.key, "t_s": i.t_s, "action": a, "score": s, "reached_person": reached})
                continue
            by = None
            if a in ("approve", "reject"):
                s, by = ("agree" if a == ref.get("reference") else "disagree"), "the person"
            elif i.officer == "turned_down":
                # the officer's response where the person had none: a turn-down is a rejection
                a, by = "reject", "the officer"
                s = "agree" if ref.get("reference") == "reject" else "disagree"
            elif a in ("expired", "went_on"):
                s = "unanswered"
            else:
                s = a or "open"
            scored.append({"item": i.key, "t_s": i.t_s, "action": a, "by": by, "score": s,
                           "reached_person": i.reached_s is not None})
        one = _one_score([s["score"] for s in scored]) if scored else None
        out.append({"id": ref.get("id"), "match": match, "reference": ref.get("reference"), "window": [at, at + win],
                    "plant": ref.get("plant"), "class": ref.get("class"), "note": ref.get("note"),
                    "status": "missed scenario step" if not hits else "produced", "matches": scored[:20],
                    "matched": len(scored), "score": one,
                    "matches_agree": sum(1 for s in scored if s["score"] == "agree"),
                    "matches_disagree": sum(1 for s in scored if s["score"] == "disagree"),
                    "matches_unanswered": sum(1 for s in scored if s["score"] == "unanswered"),
                    # the item's one score, as a count (each item once)
                    "agree": int(one == "agree"), "disagree": int(one == "disagree"),
                    "unanswered": int(one == "unanswered")})
    scored_items = [r for r in out if r["status"] == "produced" and r["score"] != "not applicable"]
    return {"items": out,
            "unit": "a reference item, once however many records it matched (measure-10)",
            "agree": sum(r["agree"] for r in out), "disagree": sum(r["disagree"] for r in out),
            "mixed": sum(1 for r in out if r["score"] == "mixed"),
            "unanswered": sum(r["unanswered"] for r in out),
            "not_applicable": sum(1 for r in out if r["score"] == "not applicable"),
            # items scored: produced, and applicable to the run (the denominator of agree)
            "scored": len(scored_items),
            "produced": len(scored_items),
            "produced_any": sum(1 for r in out if r["status"] == "produced"),
            "missed_scenario_steps": sum(1 for r in out if r["status"] != "produced")}
