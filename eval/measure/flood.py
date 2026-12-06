"""The person's load beside throughput and risk (METRICS.md sections 3.9 and 3.10; 2026-12-05).

Section 3.9, `flood`: what was raised, what the watch officer settled, and what reached the person
as cards, pattern cards (an incident's card, which folds its items) apart from single items, from
the runner's record of the person's Inbox at each of the operator's stops (`inbox.jsonl`,
eval/headless/run.py `inbox_snapshot`), read with the console's own rules (web/src/InboxPanel.tsx,
needsYou.ts, inboxOrder.ts); the releases untriaged and the person's decisions from the audit log.

Section 3.10, `important` (measure-12): whether the calls that matter reached the person, scored the
same way with the officer and without, by class and never pooled. What a call is, is frozen in
eval/measure/important.toml (a decision alert, a safety order, a held order that is a stop or an
override, a harm with a warning about its cause before it), never read from the run's policy. It
reached the person only with time left to act and a recorded look; the denominator, every miss,
every moot item and every harm no warning could precede are reported."""

from __future__ import annotations

import hashlib
import re
import tomllib
from collections import Counter
from pathlib import Path
from typing import Any

from .model import Item, Model, alert_items
from .stats import summary

IMPORTANT_PATH = Path(__file__).with_name("important.toml")
SEVERITY_RANK = {"info": -1, "low": 0, "medium": 1, "high": 2, "critical": 3}


def _decision_alerts(path: Path = IMPORTANT_PATH) -> dict[str, str]:
    """The alerts that ask the person to decide now, each at the severity from which it does
    (important.toml `[class.decision_alert] alerts`; web/src/inboxOrder.ts DECISION_ALERTS names the
    same): read from the table, never held here, so the cards of section 3.9 and the calls of section
    3.10 cannot drift apart (measure-15: a list kept here lacked parcel_at_risk and play_expired)."""
    try:
        t = tomllib.loads(path.read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return {}
    got = (((t.get("class") or {}).get("decision_alert") or {}).get("alerts")) or {}
    return {str(k): str(v) for k, v in got.items()}


# the alerts that ask the person to decide now, at this severity or above; every other alert is a
# notice (For information)
DECISION_ALERTS = _decision_alerts()
WINDOW_S = 300.0   # the peak's window
TAIL_S = 1800.0    # how long after an item a vehicle's harm is tied to it, without a parcel (impact.py)
TIER_1_2 = ("contact_proxy", "vehicle_lost", "vehicle_down_repaired", "vehicle_down_over_people", "landed_away_over_people",
            "battery_empty_on_ground", "aground_with_people", "aground",
            "medical_emergency_failed", "medical_emergency_open_past_due")
TIER_3 = ("separation_below_minimum", "reserve_breached", "landed_away_from_hub", "medical_emergency_late",
          "vessel_below_minimum")


def decision_alert(kind: Any, severity: Any) -> bool:
    """Whether an alert of this kind and severity asks the person to decide now (important.toml)."""
    at = DECISION_ALERTS.get(str(kind))
    return at is not None and SEVERITY_RANK.get(str(severity), -2) >= SEVERITY_RANK.get(at, 2)


def _per(n: float | None, hours: float, d: int = 3) -> float | None:
    return None if n is None or hours <= 0 else round(n / hours, d)


# ---- the person's Inbox, card by card ------------------------------------------------------------

def cards_of(snap: dict[str, Any], acked: set[str] | frozenset = frozenset()) -> dict[str, tuple[str, str, list[str], int]]:
    """The cards the person's Inbox shows in one snapshot: key -> (pattern | single, needs | info,
    the item keys on it, the incident's items over its window). An incident's card folds the
    person's items of it (InboxPanel.tsx); it needs the person when one of them does, or, with none
    of theirs, when the officer recommends a play for it (inboxOrder.ts `incidentRank`). A held
    order needs the person; an alert only when it is a decision alert not yet acknowledged
    (measure-12: the console files an acknowledged alert as information; `acked` holds the alerts
    acknowledged by then, from the arm's records, and a sixth field on an alert, when the runner
    writes one, says so too)."""
    pend = {f"intent:{p[0]}" for p in snap.get("pending") or []}
    alerts = {f"alert:{a[0]}": a for a in snap.get("alerts") or [] if not (len(a) > 3 and a[3])}
    acked = set(acked) | {k for k, a in alerts.items() if len(a) > 5 and a[5]}

    def needs_alert(k: str) -> bool:
        return k not in acked and decision_alert(alerts[k][1], alerts[k][2])
    recs = set(snap.get("recs") or [])
    out: dict[str, tuple[str, str, list[str], int]] = {}
    folded: set[str] = set()
    for inc in snap.get("incidents") or []:
        iid, items = inc[0], inc[3] if len(inc) > 3 else []
        members = [k for k in items if k in pend or k in alerts]
        folded.update(members)
        needs = (any(k in pend or needs_alert(k) for k in members if k in pend or k in alerts)
                 or (not members and iid in recs))
        size = (int(inc[4]) + int(inc[5])) if len(inc) > 5 else len(members)
        out[f"inc:{iid}"] = ("pattern", "needs" if needs else "info", members, size)
    for k in pend - folded:
        out[k] = ("single", "needs", [k], 1)
    for k, a in alerts.items():
        if k not in folded:
            out[k] = ("single", "needs" if needs_alert(k) else "info", [k], 1)
    return out


def _person_keys(snap: dict[str, Any]) -> set[str]:
    return ({f"intent:{p[0]}" for p in snap.get("pending") or []}
            | {f"alert:{a[0]}" for a in snap.get("alerts") or []})


def _peak(times: list[float], window: float) -> int:
    ts = sorted(times)
    best, i = 0, 0
    for j in range(len(ts)):
        while ts[j] - ts[i] >= window:
            i += 1
        best = max(best, j - i + 1)
    return best


def inbox_flood(snaps: list[dict[str, Any]], m: Model, acks: dict[str, float] | None = None) -> dict[str, Any]:
    """Raised items and the person's cards from the Inbox snapshots (each holds until the next);
    `acks`: each alert's first acknowledgement (its key, the time), from the arm's records."""
    acks = acks or {}
    end = m.end_s
    # per hour of orders (METRICS.md 1); none for a run with less than an hour of them
    hours = 0.0 if m.short else m.rate_s / 3600.0
    # items raised: the union of the person's view and the officer's queue
    present: dict[str, dict[str, Any]] = {}   # key -> its open appearance
    appearances: list[dict[str, Any]] = []
    # cards
    cards_open: dict[str, dict[str, Any]] = {}
    entries: list[dict[str, Any]] = []        # a card entering a place (needs or info)
    needs_count: list[tuple[float, int]] = []
    for snap in snaps + [None]:
        t = end if snap is None else float(snap.get("t_s") or 0.0)
        if snap is not None and t > end + 1e-6:
            continue
        person = set() if snap is None else _person_keys(snap)
        officer = set() if snap is None else {str(k) for k in snap.get("officer") or []}
        now = person | officer
        for k in list(present):
            if k not in now:
                a = present.pop(k)
                a["to_s"] = t
                appearances.append(a)
        for k in now:
            a = present.get(k)
            if a is None:
                a = present[k] = {"key": k, "cls": "held" if k.startswith("intent:") else "alert", "from_s": t,
                                  "to_s": None, "seen": False}
            if k in person:
                a["seen"] = True
        cs = {} if snap is None else cards_of(snap, {k for k, ta in acks.items() if ta <= t + 1e-6})
        for k in list(cards_open):
            if k not in cs:
                c = cards_open.pop(k)
                c["to_s"] = t
        for k, (kind, place, members, size) in cs.items():
            c = cards_open.get(k)
            if c is None or c["place"] != place:
                if c is None:
                    c = cards_open[k] = {"key": k, "kind": kind, "place": place, "from_s": t, "to_s": None,
                                         "items": set(), "size": 0}
                c["place"] = place
                entries.append({"key": k, "kind": kind, "place": place, "t_s": t, "card": c})
            c["items"].update(members)
            c["size"] = max(c["size"], size)
        if snap is not None:
            needs_count.append((t, sum(1 for v in cs.values() if v[1] == "needs")))
    for a in present.values():
        a["to_s"] = end
        appearances.append(a)
    # the time-weighted mean of cards open in Needs you, and the most at once
    tw, total = 0.0, 0.0
    for (t1, n), (t2, _) in zip(needs_count, needs_count[1:] + [(end, 0)]):
        tw += n * max(0.0, min(t2, end) - t1)
        total += max(0.0, min(t2, end) - t1)

    def place(p: str) -> dict[str, Any]:
        es = [e for e in entries if e["place"] == p]
        pat = [e for e in es if e["kind"] == "pattern"]
        single = [e for e in es if e["kind"] == "single"]
        return {
            "cards": len(es), "pattern": len(pat), "single": len(single),
            "cards_per_hour": _per(len(es), hours), "pattern_per_hour": _per(len(pat), hours),
            "single_per_hour": _per(len(single), hours),
            "items_per_pattern_card": summary([len(e["card"]["items"]) for e in pat], 2),
            "incident_items_per_pattern_card": summary([e["card"]["size"] for e in pat], 2),
            "peak_in_5_min": _peak([e["t_s"] for e in es], WINDOW_S),
        }

    held = [a for a in appearances if a["cls"] == "held"]
    alerts = [a for a in appearances if a["cls"] == "alert"]
    return {
        "source": "inbox.jsonl: the person's Inbox at the operator's stops (every 5 s and at each decision)",
        "raised": {"held": len(held), "alerts": len(alerts), "items": len(appearances),
                   "held_per_hour": _per(len(held), hours), "alerts_per_hour": _per(len(alerts), hours),
                   "items_per_hour": _per(len(appearances), hours)},
        "reached_person": {"held": sum(1 for a in held if a["seen"]), "alerts": sum(1 for a in alerts if a["seen"]),
                           "items": sum(1 for a in appearances if a["seen"]),
                           "items_per_hour": _per(sum(1 for a in appearances if a["seen"]), hours)},
        "_appearances": appearances,
        "needs_you": place("needs"),
        "for_information": place("info"),
        "needs_you_open": {"mean": round(tw / total, 3) if total > 0 else None,
                           "max": max((n for _, n in needs_count), default=0)},
    }


def unread_at_deadline(m: Model, decisions: list[dict[str, Any]] | None) -> dict[str, Any]:
    """Held items that reached the person and stayed to their deadline (decided, expired or gone on
    by policy) that the person never looked at: no record of the arm's (decisions.jsonl, keyed to
    the item's round) finishing a look at it, a decision or a "leave", from its reaching them to its
    end. A script that reads a card and leaves it to the policy's default has looked; one that never
    got to it has not. So this is the person's capacity apart from their choice to let an item run
    out, which `oversight.quality.expiry` counts as unanswered either way (2026-12-05: the careful
    script leaves about half the items it reads). Null for a run with no arm records (a live run)."""
    if not decisions:
        return {"items": None, "of": None, "share": None, "reason": "no decisions.jsonl: the arm's looks are not recorded"}
    looks: dict[str, list[float]] = {}
    for d in decisions:
        if (d.get("action") in ("approve", "reject", "leave") and not d.get("dropped")
                and isinstance(d.get("t_s"), (int, float))):
            looks.setdefault(str(d.get("item")), []).append(float(d["t_s"]))
    stayed = [i for i in m.items if i.cls == "held" and i.reached_s is not None
              and i.outcome in ("approve", "reject", "expired", "went_on")]
    unread = 0
    for i in stayed:
        end = i.outcome_s if i.outcome_s is not None else (i.deadline_s if i.deadline_s is not None else m.end_s)
        if not any(i.reached_s - 1.0 <= t <= end + 1.0 for t in looks.get(i.key, [])):
            unread += 1
    return {"items": unread, "of": len(stayed), "share": round(unread / len(stayed), 4) if stayed else None}


def compute_flood(m: Model, run: dict[str, Any], snaps: list[dict[str, Any]] | None, value: dict[str, Any],
                  cost: dict[str, Any], harm: dict[str, Any],
                  decisions: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    hours = 0.0 if m.short else m.rate_s / 3600.0
    out: dict[str, Any] = {}
    if snaps is None:
        out.update({"available": False, "reason": "no inbox.jsonl: the runner did not record the person's Inbox "
                                                  "(a run from before 2026-12-05, or a live run)"})
    else:
        acks: dict[str, float] = {}
        for a in m.alert_acks:
            acks[a["key"]] = min(acks.get(a["key"], float("inf")), float(a["t"]))
        for d in decisions or []:
            if (d.get("action") == "ack" and not d.get("dropped") and d.get("status") in (None, 200)
                    and isinstance(d.get("t_s"), (int, float))):
                k = str(d.get("item"))
                acks[k] = min(acks.get(k, float("inf")), float(d["t_s"]))
        f = inbox_flood(snaps, m, acks)
        acked_field = any(len(a) > 5 for s in snaps for a in s.get("alerts") or [])
        f["acknowledged_from"] = ("the bridge's alert.ack records (operator.action), the arm's ack records "
                                  "(decisions.jsonl) and " + (
                                      "each alert's sixth field in inbox.jsonl (`acked`, the runner's from 2026-12-06)"
                                      if acked_field else
                                      "nothing in inbox.jsonl (a run before the runner wrote each alert's `acked`)"))
        apps = f.pop("_appearances")
        # what the officer settled, of what was raised: the audit's verdicts on items the person never saw
        settled = 0
        for a in apps:
            if a["seen"]:
                continue
            for r in m.triage_rounds:
                if (r.item == a["key"] and r.end in ("handled", "turned_down") and r.end_s is not None
                        and a["from_s"] - 10.0 <= r.end_s <= (a["to_s"] or m.end_s) + 10.0):
                    settled += 1
                    break
        f["settled_by_officer"] = {"items": settled, "share_of_raised": round(settled / len(apps), 4) if apps else None}
        out.update({"available": True, **f})
    # what the officer let run out, from the audit log
    released = [r for r in m.triage_rounds if r.end == "released"]
    out["released_untriaged"] = {"items": len(released), "per_hour": _per(len(released), hours),
                                 "held": sum(1 for r in released if r.cls == "held"),
                                 "alerts": sum(1 for r in released if r.cls != "held")}
    # the person's decisions: approvals and rejections, and plays adopted or lifted
    decided = [i for i in m.items if i.cls == "held" and i.outcome in ("approve", "reject") and i.by]
    plays = [p for p in m.plays if p.get("type") == "play.adopted" and ((p.get("play") or {}).get("by"))]
    deliveries = cost.get("deliveries") if isinstance(cost, dict) else None
    n = len(decided) + len(plays)
    out["person"] = {"decisions": len(decided), "plays_adopted": len(plays), "total": n,
                     "per_hour": _per(n, hours),
                     "per_delivery": round(n / deliveries, 4) if isinstance(deliveries, (int, float)) and deliveries else None,
                     "deliveries": deliveries,
                     "unread_at_deadline": unread_at_deadline(m, decisions)}
    # beside them, the same run's throughput and risk (sections 2, 4 and 8)
    t = (harm or {}).get("harms") or {}
    out["beside"] = {
        "value_per_hour_usd": (value or {}).get("value_per_hour_usd"),
        "capture_ratio": (value or {}).get("capture_ratio"),
        "cost_per_delivery_usd": (cost or {}).get("cost_per_delivery_usd"),
        "tier_1": ((t.get("tier_1") or {}).get("total") or {}).get("count"),
        "tier_1_without_contact_proxy": ((t.get("tier_1") or {}).get("total_without_contact_proxy") or {}).get("count"),
        "tier_2": ((t.get("tier_2") or {}).get("total") or {}).get("count"),
    }
    return out


# ---- important calls ------------------------------------------------------------------------------

# our own spacing, which from rules 20 may stand beside a code the officer may turn an order down
# for (crates/fleetmesh-decide officer.rs SPACING_CODES, rules.rs TURN_DOWN_SPACING_SINCE)
SPACING_CODES = ("SEP_HUB_ZONE", "SEP_MARGINAL", "SEP_ROUTE_CONFLICT")
TURN_DOWN_SPACING_SINCE = 23
# other traffic and a stale picture, which from rules 27 may stand beside such a code too
# (officer.rs WAITED_OUT, rules.rs PATTERN_LIMITS_SINCE)
WAITED_OUT = ("SEP_TRAFFIC_CONFLICT", "SEP_TRAFFIC_NONCOOP", "SEP_TRAFFIC_UNKNOWN", "SEP_SHIP_CPA", "SEP_SHIP_AHEAD",
              "SEP_PICTURE_DEGRADED")
PATTERN_LIMITS_SINCE = 27
# measure-12: what an important call is, frozen in the measures (never read from the run's policy),
# in IMPORTANT_PATH (above)
CALL_CLASSES = ("decision_alert", "safety_order", "stop_or_override")
NOT_CALL_CLASSES = ("default_answers", "other_held", "notice")


def turn_down_codes(held: list[str], listed: list[str], rules_version: int | None) -> bool:
    """Whether an order held for `held` may be turned down by its codes, as the bridge and replay
    judge it (crates/fleetmesh-decide officer.rs `TurnDown::allows_codes`) under the log's rules."""
    spacing = isinstance(rules_version, int) and rules_version >= TURN_DOWN_SPACING_SINCE
    traffic = isinstance(rules_version, int) and rules_version >= PATTERN_LIMITS_SINCE
    return (any(c in listed for c in held)
            and all(c in listed or (spacing and c in SPACING_CODES) or (traffic and c in WAITED_OUT) for c in held))


def reserved(i: Item, m: Model, off: dict[str, Any]) -> str | None:
    """Why the run's policy reserves an item for the person (the officer may only pass it on), or
    None when it lets the officer settle it (docs/design/watch-officer.md section 6). Reported
    beside each call; from measure-12 it no longer decides what a call is (important.toml does)."""
    handle = off.get("handle") or {}
    bypass = off.get("bypass") or {}
    if i.cls == "held":
        if i.kind in (bypass.get("kinds") or []):
            return f"a {i.kind} goes straight to the person"
        it = m.intents.get(i.intent) if i.intent is not None else None
        td = handle.get("turn_down") or {}
        if (it is not None and it.source_id == "dispatcher" and i.kind in (td.get("kinds") or [])
                and turn_down_codes(i.codes, td.get("codes") or [], (m.run_started or {}).get("rules_version"))):
            return None
        if i.cell == "stop":
            return "a policy stop: only a person overrides it"
        return "a held order the officer may not turn down: only a person sends or stops it"
    if i.kind in (bypass.get("alerts") or []):
        return f"a {i.kind} alert goes straight to the person"
    if i.kind in (handle.get("alerts") or []):
        return None
    return f"a {i.kind} alert the policy does not let the officer settle"


def load_important(path: Path | None = None) -> dict[str, Any]:
    """important.toml with its sha256 and path."""
    p = Path(path) if path is not None else IMPORTANT_PATH
    raw = p.read_bytes()
    t = tomllib.loads(raw.decode())
    t["_sha256"] = hashlib.sha256(raw).hexdigest()
    t["_path"] = "eval/measure/important.toml"
    return t


def classify(i: Item, table: dict[str, Any]) -> str:
    """The item's class (important.toml): a held order is a safety order, a stop, one the policy's
    default answers, or another; an alert a decision alert (its kind at or above its severity) or a
    notice. An alert from a log before `alert` records carried a severity is judged by its kind."""
    cl = table.get("class") or {}
    if i.cls == "held":
        if i.kind in ((cl.get("safety_order") or {}).get("kinds") or []):
            return "safety_order"
        if i.cell in ((cl.get("stop_or_override") or {}).get("cells") or []):
            return "stop_or_override"
        da = cl.get("default_answers") or {}
        if i.cell in (da.get("cells") or []) and i.codes and all(c in (da.get("codes") or []) for c in i.codes):
            return "default_answers"
        return "other_held"
    at = ((cl.get("decision_alert") or {}).get("alerts") or {}).get(i.kind)
    if at is not None and (i.severity is None or SEVERITY_RANK.get(str(i.severity), 0) >= SEVERITY_RANK.get(str(at), 2)):
        return "decision_alert"
    return "notice"


def cleared_by_person(i: Item) -> bool:
    """Whether an alert's `cleared` record says a person's own control withdrew it (rules 28: the
    bridge's `<operator> chose <control>`)."""
    return bool(i.cleared_why) and " chose " in str(i.cleared_why)


def clear_reasons(items: list[Item]) -> dict[str, Any]:
    """measure-13: how the alerts ended, from their `cleared` records' `why` (rules 28): by a
    person's control, shown afresh after a change of severity, or by automation or its condition
    ending; and those still open at the end. Earlier logs carry no reason (`unknown`)."""
    out = Counter()
    for i in items:
        if i.cls == "held":
            continue
        if i.outcome != "cleared":
            out["open_at_end"] += 1
        elif not i.cleared_why:
            out["unknown"] += 1
        elif cleared_by_person(i):
            out["by_a_person"] += 1
        elif str(i.cleared_why).startswith("changed:"):
            out["severity_changed"] += 1
        else:
            out["by_automation_or_its_condition"] += 1
    return {k: out.get(k, 0) for k in ("by_a_person", "by_automation_or_its_condition", "severity_changed",
                                        "unknown", "open_at_end")}


def moot(i: Item, m: Model) -> str | None:
    """Why a held item stopped being a call for reasons that are neither the person's nor the
    officer's (measure-12): withdrawn by a play the person adopted (its own decision, made
    elsewhere), or withdrawn or voided by automation (moot: the dispatcher's own withdrawal, a
    re-check). None for one that ran out unanswered, was answered, or that the officer turned down."""
    if i.cls != "held" or i.outcome not in ("voided", "withdrawn"):
        return None
    it = m.intents.get(i.intent) if i.intent is not None else None
    r = (it.final_reason or "").lower() if it is not None else ""
    if "inbox too long" in r or "unanswered" in r or "turned down by the watch officer" in r:
        return None
    if "play " in r and " by " in r:
        return "withdrawn by a play"
    return "withdrawn or voided by automation"


def _harm_index(m: Model, tr: dict[str, Any], outcomes: dict[str, dict[str, Any]],
                down: dict[str, Any] | None = None) -> tuple[dict, dict]:
    """Harms by vehicle (uid -> [(t, kind, tier)]) and by parcel: the physical tiers 1 and 2 (a
    contact proxy, a vessel aground, every vehicle that came down or was lost, METRICS.md 4), the
    service harm of an emergency medical parcel not delivered (failed, or open past its due time at
    the end; tier 1 in this index, as a call before it matters as much), and tier 3 apart. As harm.py
    counts them (measure-12): a pack run flat on the ground is tier 3 and never on a vehicle counted
    as down or landed away, and a false down (the truth says it never came down) is no harm."""
    from .harm import landed_away_before, vehicles_down

    by_uid: dict[str, list[tuple[float, str, int]]] = {}
    by_parcel: dict[str, list[tuple[float, str, int]]] = {}
    every = (down if down is not None else vehicles_down(m, tr or {})).get("vehicles") or []
    downed = {str(e["uid"]) for e in every}

    def add(u: Any, t: float, kind: str, tier: int) -> None:
        by_uid.setdefault(str(u), []).append((float(t), kind, tier))
    if tr.get("available"):
        for e in tr.get("contact_proxy") or []:
            for u in e.get("uids") or []:
                add(u, e["t"], "contact_proxy", 1)
        # a pack run flat on the ground: tier 3, on a vehicle not counted as down (harm.py agrees)
        for e in tr.get("battery_empty") or []:
            if not e.get("airborne") and str(e["uid"]) not in downed and not landed_away_before(tr, e):
                add(e["uid"], e["t"], "battery_empty_on_ground", 3)
        for e in tr.get("separation_below_minimum") or []:
            for u in e.get("uids") or []:
                add(u, e["t"], "separation_below_minimum", 3)
        for e in tr.get("reserve_breached") or []:
            add(e["uid"], e["t"], "reserve_breached", 3)
        for e in tr.get("landed_away_from_hub") or []:
            if not e.get("at_drop_zone"):
                add(e["uid"], e["t"], "landed_away_from_hub", 3)
        # rules 19: a vessel aground (tier 1 with people aboard), one inside its minimum of another
        for e in tr.get("aground") or []:
            add(e["uid"], e["t"], "aground_with_people" if e.get("people_aboard") else "aground",
                1 if e.get("people_aboard") else 2)
        for e in tr.get("vessel_near_traffic") or []:
            add(e["uid"], e["t"], "vessel_below_minimum", 3)
    # every vehicle that came down (truth, the bridge's records, an injected fault) or was lost
    # (measure-11: by what became of it; one landed away intact is tier 3, tier 2 over people)
    for e in every:
        oc = e.get("outcome", "written_off")
        if oc in ("false_down", "landed_at_hub"):
            continue
        if oc == "landed_away":
            add(e["uid"], e["t"], "landed_away_over_people" if e.get("over_people") else "landed_away_from_hub",
                2 if e.get("over_people") else 3)
            continue
        add(e["uid"], e["t"], "vehicle_down_over_people" if e.get("over_people") else
            ("vehicle_down_repaired" if oc == "repaired" else "vehicle_lost"), 1 if e.get("over_people") else 2)
    for pid, o in outcomes.items():
        j = m.jobs.get(pid)
        p = m.parcels.get(pid)
        if j is None or not j.late_is_harm:
            continue
        if o.get("state") == "failed" and p is not None and p.failed_s is not None:
            by_parcel.setdefault(pid, []).append((p.failed_s, "medical_emergency_failed", 1))
        elif o.get("state") == "open_past_due":
            by_parcel.setdefault(pid, []).append((j.due_s, "medical_emergency_open_past_due", 1))
        elif o.get("state") == "late" and p is not None and p.delivered_s is not None:
            by_parcel.setdefault(pid, []).append((p.delivered_s, "medical_emergency_late", 3))
    return by_uid, by_parcel


def _followed(i: Item, m: Model, by_uid: dict, by_parcel: dict, outcomes: dict[str, dict[str, Any]]) -> list[tuple[float, str, int]]:
    """The harms on the item's vehicles from its appearance to its parcel's fate, or for TAIL_S
    without one (impact.py's window): what came after it, whatever its cause."""
    o = outcomes.get(i.parcel) if i.parcel else None
    fate = (o or {}).get("delivered_s") or (o or {}).get("failed_s")
    until = fate if fate is not None and fate >= i.t_s else min(m.end_s, i.t_s + TAIL_S)
    out = [h for u in i.uids for h in by_uid.get(str(u), []) if i.t_s <= h[0] <= until]
    if i.parcel:
        out += [h for h in by_parcel.get(i.parcel, []) if i.t_s <= h[0] <= until + 1.0]
    return sorted(out)


def _base(key: str) -> str:
    """One call however often it was raised: `alert:7#2` and `alert:7~1` are `alert:7`, an order's
    later round `intent:12#2` is `intent:12`."""
    return key.split("#", 1)[0].split("~", 1)[0]


def harm_events(by_uid: dict, by_parcel: dict, merge_s: float | None = None) -> list[dict[str, Any]]:
    """The harm events a call can come before: each vehicle's (and each parcel's) tier 1 and 2 harms,
    those within `merge_s` of the first one of an event folded into it (a vehicle that runs empty,
    comes down and is confirmed lost is one event)."""
    from .knobs import HARM_MERGE_S

    merge = HARM_MERGE_S if merge_s is None else merge_s
    out: list[dict[str, Any]] = []
    for where, idx in (("uid", by_uid), ("parcel", by_parcel)):
        for k, hs in idx.items():
            cur = None
            for t, kind, tier in sorted(h for h in hs if h[2] <= 2):
                if cur is None or t - cur["t"] > merge:
                    cur = {"t": t, where: k, "kinds": [kind]}
                    out.append(cur)
                elif kind not in cur["kinds"]:
                    cur["kinds"].append(kind)
    out.sort(key=lambda e: (e["t"], e.get("uid") or "", e.get("parcel") or ""))
    return out


def person_views(snaps: list[dict[str, Any]] | None, end_s: float) -> dict[str, list[tuple[float, float]]] | None:
    """When each item was in the person's view (inbox.jsonl: each line holds until the next): key ->
    [(from, to)], keyed by the item's base key (`alert:<id>`, `intent:<id>`). None with no inbox
    record."""
    if snaps is None:
        return None
    out: dict[str, list[tuple[float, float]]] = {}
    lines = [s for s in snaps if isinstance(s.get("t_s"), (int, float))]
    for s, nxt in zip(lines, lines[1:] + [None]):
        a = float(s["t_s"])
        b = float(nxt["t_s"]) if nxt is not None else end_s
        for k in ({f"intent:{p[0]}" for p in s.get("pending") or []} | {f"alert:{x[0]}" for x in s.get("alerts") or []}):
            out.setdefault(k, []).append((a, b))
    return out


# measure-15: what answers a call (important.toml `answered_by`, by class); an answer counts when it
# came between the item reaching the person (a second's slack) and its end (this much after, so a
# control whose own effect cleared the alert in the same tick is in)
ANSWER_SLACK_S = 2.0
ANSWER_KINDS = ("approve", "reject", "control", "play", "cleared_by_person", "ack_when_no_control", "ack_with_note",
                "leave_with_reason", "order")
# an order's source that is a person (crates/fleetmesh-decide policy.rs SourceKind::Human)
PERSON_SOURCES = ("human", "operator", "person")
# what answers each class when important.toml (before version 3) does not say
DEFAULT_ANSWERED_BY = {
    "decision_alert": ("control", "play", "cleared_by_person", "ack_when_no_control", "ack_with_note", "leave_with_reason"),
    "safety_order": ("approve", "reject"),
    "stop_or_override": ("approve", "reject", "leave_with_reason"),
    "harm": ("approve", "reject", "control", "play", "cleared_by_person", "order"),
}


def _ok_status(d: dict[str, Any]) -> bool:
    s = d.get("status")
    return isinstance(s, int) and not isinstance(s, bool) and 200 <= s < 300


def answer_index(m: Model, decisions: list[dict[str, Any]] | None) -> tuple[dict[str, list[tuple[float, str]]], dict[str, int]]:
    """measure-15: each item's answers, by its base key: (when, how). From the log: the person's
    approval or rejection of a held order, a control taken on an alert's card other than its
    acknowledgement (`operator.action` `alert.<control>`), an acknowledgement with a note typed (an
    explicit decision to leave it, with its reason), an alert a person's own control cleared. From the
    arm's records (decisions.jsonl): a control the bridge accepted, a `leave` with a reason, and an
    acknowledgement of a card that offered no control but the acknowledgement (the card as the arm
    read it, `card.controls`). An acknowledgement of a card that offered a control is no answer; one
    whose card the record does not carry is counted in `unknown_cards`, never as an answer."""
    out: dict[str, list[tuple[float, str]]] = {}
    unknown = Counter()

    def add(key: str, t: Any, how: str) -> None:
        if isinstance(t, (int, float)) and not isinstance(t, bool):
            out.setdefault(_base(str(key)), []).append((float(t), how))
    for i in m.items:
        if i.cls == "held" and i.outcome in ("approve", "reject") and i.by and i.outcome_s is not None:
            add(i.key, i.outcome_s, i.outcome)
    for c in m.alert_controls:
        if str(c.get("control")) != "ack":
            add(f"alert:{c['alert']}", c["t"], "control")
    for a in m.alert_acks:
        if a.get("note"):
            add(a["key"], a["t"], "ack_with_note")
    for d in decisions or []:
        if d.get("dropped") or not isinstance(d.get("t_s"), (int, float)):
            continue
        act, key = d.get("action"), str(d.get("item") or "")
        if act == "control" and _ok_status(d):
            add(key, d["t_s"], "control")
        elif act == "leave" and str(d.get("reason") or "").strip():
            add(key, d["t_s"], "leave_with_reason")
        elif act == "ack" and _ok_status(d):
            card = d.get("card") if isinstance(d.get("card"), dict) else {}
            if "controls" not in card:
                unknown["ack_card_not_recorded"] += 1
                continue
            ids = {str(c.get("id")) for c in card.get("controls") or [] if isinstance(c, dict)}
            if not ids - {"ack"}:
                add(key, d["t_s"], "ack_when_no_control")
    alerts = alert_items(m) or [i for i in m.items if i.cls == "alert"]
    for i in alerts:
        if i.outcome == "cleared" and cleared_by_person(i):
            add(i.key, i.outcome_s, "cleared_by_person")
    return out, dict(unknown)


def person_plays(m: Model) -> list[dict[str, Any]]:
    """measure-15: the plays a person adopted (`play.adopted` with a `by` that is no agent): when, its
    kind, hub and the vehicles it names (a stand-down's `uids`)."""
    out = []
    for e in m.plays:
        p = e.get("play")
        if e.get("type") != "play.adopted" or not isinstance(p, dict):
            continue
        by = str(p.get("by") or "")
        if not by or by.startswith("agent"):
            continue
        out.append({"t": float(e["t"]), "kind": p.get("kind"), "hub": p.get("hub"),
                    "uids": {str(u) for u in p.get("uids") or []}, "by": by})
    return out


def person_orders(m: Model) -> dict[str, list[float]]:
    """measure-15: orders a person gave a vehicle themselves (an intent whose source is human): uid ->
    when each was made."""
    out: dict[str, list[float]] = {}
    for it in m.intents.values():
        if str(it.source_kind or "") in PERSON_SOURCES:
            for u in it.uids:
                out.setdefault(str(u), []).append(it.created_s)
    return out


def _harm_group(kinds: list[str]) -> str:
    k = kinds[0] if kinds else ""
    if k == "contact_proxy":
        return "contact"
    if k.startswith("aground"):
        return "aground"
    if k.startswith("medical"):
        return "parcel"
    return "came_down"


def _hub_of_alert(i: Item) -> str | None:
    """The hub an alert names in its id (`weather:<hub>`, `hub:<hub>#n`, ...)."""
    k = _base(i.key)
    parts = k.split(":")
    return parts[2] if len(parts) >= 3 else None


def compute_important(m: Model, run: dict[str, Any], tr: dict[str, Any], outcomes: dict[str, dict[str, Any]],
                      reference: dict[str, Any] | None, snaps: list[dict[str, Any]] | None = None,
                      decisions: list[dict[str, Any]] | None = None, down: dict[str, Any] | None = None,
                      looks_known: bool | None = None, table: dict[str, Any] | None = None) -> dict[str, Any]:
    """Whether the calls that matter reached the person (METRICS.md 3.10, measure-12), scored the
    same way with an officer and without one, by class and never pooled:

    - **decision alerts**, **safety orders**, **held orders that are stops or overrides**: the
      classes important.toml freezes (never the run's own policy lists), each item's re-raises one
      call; a held order withdrawn by a play or by automation is moot, not a miss;
    - **harm calls**: a tier 1 or 2 harm (or an emergency medical parcel not delivered) with a
      warning at least `act_min_s` before it and about its cause (its vehicle or parcel, a vehicle
      sharing its release or batch, its home hub; a kind that bears on that harm). A harm whose only
      items are its own alert had no warning possible: listed, never a miss.

    A call **reached** the person when one of its items reached them with `act_min_s` left to act
    and a **recorded look**: the person's approval or rejection, or the arm's record
    (decisions.jsonl) of an approval, rejection, leave, ack or control on that item (by its base
    key) in that time. With no decisions.jsonl (a live run): an alert's showing in the person's
    Inbox (inbox.jsonl), else its reaching them."""
    t = table or load_important()
    hz = t.get("harm") or {}
    act_min = float(hz.get("act_min_s", 30.0))
    lag_max = float(hz.get("lag_max_s", 900.0))
    officer_on = bool(run.get("officer")) or m.officer_seen
    off = ((m.run_started or {}).get("policy") or {}).get("officer")
    off = off if isinstance(off, dict) else {}
    from .harm import vehicles_down as _vehicles_down

    by_uid, by_parcel = _harm_index(m, tr or {}, outcomes, down)
    held = [i for i in m.items if i.cls == "held"]
    from_records = alert_items(m)
    alerts = from_records if from_records is not None else (
        [i for i in m.items if i.cls == "alert"] + (list(m.triage_alerts) if officer_on else []))
    items = sorted(held + alerts, key=lambda i: (i.t_s, i.key))
    cls_of = {id(i): classify(i, t) for i in items}
    if looks_known is None:
        looks_known = decisions is not None
    looks: dict[str, list[float]] = {}
    for d in decisions or []:
        if (d.get("action") in ("approve", "reject", "leave", "ack", "control") and not d.get("dropped")
                and isinstance(d.get("t_s"), (int, float))):
            looks.setdefault(_base(str(d.get("item"))), []).append(float(d["t_s"]))
    # the bridge's own record of an acknowledgement (every run, a live one too)
    for a in m.alert_acks:
        looks.setdefault(_base(a["key"]), []).append(float(a["t"]))
    looks_known = looks_known or bool(m.alert_acks)
    views = person_views(snaps, m.end_s)
    looked_how = ("a recorded look: the person's approval or rejection, the bridge's record of an alert's "
                  "acknowledgement (operator.action alert.ack), or the arm's approve, reject, leave, ack or control in "
                  "decisions.jsonl on the item (by its base key) in time" if looks_known else
                  "no decisions.jsonl: an alert's showing in the person's Inbox (inbox.jsonl)" if views is not None else
                  "no decisions.jsonl and no inbox.jsonl: an item's reaching the person counts as a look")

    def end_of(i: Item) -> float:
        if i.cls == "held":
            ends = [x for x in (i.deadline_s, i.outcome_s) if x is not None]
            return min(ends) if ends else m.end_s
        if i.tri is not None and i.tri.end_s is not None and i.officer in ("closed",):
            return i.tri.end_s
        if i.outcome == "cleared" and i.outcome_s is not None:
            return i.outcome_s
        return m.end_s

    def reached_ok(i: Item, by: float) -> bool:
        if i.reached_s is None:
            return False
        if i.cls == "held" and i.outcome in ("approve", "reject") and i.by and (i.outcome_s or 0.0) <= by + 1.0:
            return True
        if i.reached_s > by - act_min + 1e-6:
            return False
        if looks_known:
            return any(i.reached_s - 1.0 <= x <= by + 1.0 for x in looks.get(_base(i.key), []))
        if i.cls != "held" and views is not None:
            return any(a <= by and b >= i.reached_s for a, b in views.get(_base(i.key), []))
        return True

    # ---- measure-15: answered, not only seen ----------------------------------------------------
    answers, answers_unknown = answer_index(m, decisions)
    plays = person_plays(m)
    hub_alert_kinds = set(hz.get("hub_alerts") or [])

    def answered_how(i: Item, by: float, how_ok: tuple[str, ...]) -> str | None:
        """How the item was answered in time (`how_ok`, important.toml `answered_by`), or None: an
        answer between its reaching the person and `by`, or (`play`) a play a person adopted then that
        names its vehicle, or stands at the hub a hub alert names."""
        if i.reached_s is None:
            return None
        lo, hi = i.reached_s - 1.0, by + ANSWER_SLACK_S
        for t_a, how in sorted(answers.get(_base(i.key), [])):
            if how in how_ok and lo <= t_a <= hi:
                return how
        if "play" in how_ok and i.cls != "held":
            hub = _hub_of_alert(i) if i.kind in hub_alert_kinds else None
            for p in plays:
                if lo <= p["t"] <= hi and (any(str(u) in p["uids"] for u in i.uids) or (hub and p["hub"] == hub)):
                    return "play"
        return None

    def answered_by(name: str) -> tuple[str, ...]:
        """What answers a call of the class (important.toml `answered_by`; a table without one, the
        defaults below)."""
        spec = hz if name == "harm" else ((t.get("class") or {}).get(name) or {})
        got = spec.get("answered_by")
        return tuple(str(x) for x in got) if isinstance(got, list) else DEFAULT_ANSWERED_BY.get(name, ANSWER_KINDS)

    orders = person_orders(m)
    meta_h = m.fleet_meta or {}

    def harm_answered_elsewhere(h: dict[str, Any], warn_items: list[Item], how_ok: tuple[str, ...]) -> str | None:
        """A harm call answered other than on a warning's card: a play a person adopted that names its
        vehicle or stands at its home hub, or an order a person gave the vehicle themselves, between
        the first warning reaching them and the harm."""
        reached = [i.reached_s for i in warn_items if i.reached_s is not None]
        u = str(h.get("uid")) if h.get("uid") is not None else None
        if not reached or u is None:
            return None
        lo, hi = min(reached) - 1.0, float(h["t"])
        if "play" in how_ok:
            home = (meta_h.get(u) or {}).get("home_hub")
            for p in plays:
                if lo <= p["t"] <= hi and (u in p["uids"] or (home and p["hub"] == home and not p["uids"])):
                    return "play"
        if "order" in how_ok and any(lo <= x <= hi for x in orders.get(u, [])):
            return "order"
        return None

    # ---- the classes of calls -----------------------------------------------------------------
    units: dict[str, list[Item]] = {}
    for i in items:
        if cls_of[id(i)] in CALL_CLASSES:
            units.setdefault(_base(i.key), []).append(i)
    calls: list[dict[str, Any]] = []
    mooted: list[dict[str, Any]] = []
    for key, its in units.items():
        c = cls_of[id(its[0])]
        why_moot = [moot(i, m) for i in its]
        live = [i for i, w in zip(its, why_moot) if w is None and i.officer != "held"
                and not (i.cls != "held" and i.officer == "closed")
                # an alert that cleared by itself before anyone could act on it was no call (rules 28:
                # its `why` says when a person's own control cleared it: that one was a call answered)
                and not (i.cls != "held" and i.outcome == "cleared" and i.outcome_s is not None
                         and i.outcome_s - i.t_s < act_min and not cleared_by_person(i))]
        if not live:
            if any(why_moot):
                mooted.append({"item": key, "class": c, "kind": its[0].kind, "why": next(w for w in why_moot if w)})
            continue
        ok = any(reached_ok(i, end_of(i)) for i in live)
        how_ok = answered_by(c)
        how = next((x for x in (answered_how(i, end_of(i), how_ok) for i in live) if x), None)
        with_officer = how is None and any(i.officer in ("closed", "handled", "turned_down") for i in live)
        first = live[0]
        calls.append({"call": c, "item": key, "kind": first.kind, "codes": first.codes, "cell": first.cell,
                      "t_s": round(first.t_s, 1), "raised": len(its), "reached": ok, "seen": ok,
                      "answered": how is not None, "answered_how": how, "officer": first.officer,
                      # measure-15: routed to the watch officer (what it had in hand), for its line
                      "to_officer": any(i.tri is not None and i.tri.route == "officer" for i in live),
                      "missed_with_officer": with_officer,
                      "released_untriaged": how is None and any(i.officer == "released" for i in live),
                      "policy_reserves": reserved(first, m, off) if off else None,
                      "harm_followed": [], "note": first.tri.note if first.tri is not None else None})

    # ---- harm calls -----------------------------------------------------------------------------
    # measure-15 (important.toml version 3): a warning is about the harm's cause: of a kind its
    # cause's family lists, on its vehicle or on one sharing its common carrier
    warns = hz.get("warnings") or {}
    held_by = hz.get("held_codes") if isinstance(hz.get("held_codes"), dict) else {}
    legacy_held = tuple(warns.get("held_codes") or []) if isinstance(warns.get("held_codes"), list) else ()
    causes_tbl = hz.get("causes") or {}
    carriers = hz.get("carriers") or {}
    named_keys = tuple(carriers.get("named") or ("release", "batch", "airframe_batch", "pack_batch"))
    area_fams = set(carriers.get("area") or ())
    lag_by = hz.get("lag_max_by") or {}
    safety = set(((t.get("class") or {}).get("safety_order") or {}).get("kinds") or [])
    shared = set(hz.get("shared") or [])
    hub_kinds = set(hz.get("hub_alerts") or [])
    meta = m.fleet_meta or {}
    every = (down if down is not None else _vehicles_down(m, tr or {})).get("vehicles") or []
    faults = {str(f.get("id")): f for f in ((run.get("disruptions") or {}).get("faults") or [])
              if isinstance(f, dict) and f.get("id") is not None} if isinstance(run.get("disruptions"), dict) else {}
    downs_of: dict[str, list[dict[str, Any]]] = {}
    for e in every:
        if e.get("outcome") != "false_down":
            downs_of.setdefault(str(e["uid"]), []).append(e)
    # what each alert said, by its base key (a conflict names the other vehicle)
    said: dict[str, str] = {}
    for a in m.alerts:
        if a.get("phase") == "raised" and a.get("detail"):
            said[f"alert:{a.get('id')}"] = said.get(f"alert:{a.get('id')}", "") + " " + str(a["detail"])
    contacts = (tr or {}).get("contact_proxy") or [] if (tr or {}).get("available") else []

    def family_of(e: dict[str, Any] | None) -> str:
        """The family of what brought a vehicle down (important.toml [harm.causes])."""
        if not e:
            return "unknown"
        hzd = e.get("hazard") or {}
        for k in ((hzd.get("by") if hzd.get("type") == "forced_landing" else None), hzd.get("type"), hzd.get("id"),
                  hzd.get("by"), f"bridge:{e.get('bridge_cause')}" if e.get("bridge_cause") else None):
            if k and str(k) in causes_tbl:
                return str(causes_tbl[str(k)])
        how = str(e.get("how") or "").lower()
        if "battery" in how or "pack" in how:
            return str(causes_tbl.get("battery_exhausted") or "energy")
        return "unknown"

    def down_near(u: str, at: float) -> dict[str, Any] | None:
        xs = [e for e in downs_of.get(u, []) if abs(float(e["t"]) - at) <= merge_s]
        return min(xs, key=lambda e: abs(float(e["t"]) - at)) if xs else None

    def carrier_of(e: dict[str, Any] | None) -> dict[str, Any]:
        """The common carrier the fault that brought it down names (run.json `disruptions.faults`):
        its `cause` and the carrier fields it rides on; none for a drawn hazard."""
        hzd = (e or {}).get("hazard") or {}
        f = faults.get(str(hzd.get("id"))) or {}
        cause = hzd.get("cause") or f.get("cause")
        if not cause:
            return {}
        return {"cause": str(cause), **{k: f[k] for k in named_keys if f.get(k) is not None}}

    def carrier(u: str, x: str, fam: str, e: dict[str, Any] | None) -> str | None:
        """How vehicle `x` shares the harm's common carrier, or None."""
        named = carrier_of(e)
        mx = meta.get(x) or {}
        if named:
            for k in named_keys:
                if k in named and (mx.get("home_hub") if k == "hub" else mx.get(k)) == named[k]:
                    return f"{k.replace('_', ' ')} {named[k]}"
            if any(carrier_of(d).get("cause") == named["cause"] for d in downs_of.get(x, [])):
                return f"common cause {named['cause']}"
            return None
        if fam in area_fams:
            hu = (meta.get(u) or {}).get("home_hub")
            if hu and mx.get("home_hub") == hu and any(family_of(d) == fam for d in downs_of.get(x, [])):
                return f"area (its home hub {hu})"
        return None

    merge_s = float(hz.get("merge_s", 900.0))

    def harm_family(h: dict[str, Any]) -> tuple[str, dict[str, Any] | None]:
        g = _harm_group(h["kinds"])
        if g != "came_down":
            return g, None
        e = down_near(str(h.get("uid")), float(h["t"]))
        return family_of(e), e

    def about(i: Item, h: dict[str, Any], fam: str, e: dict[str, Any] | None) -> str | None:
        """How an item bears on a harm's cause (its family `fam`), or None."""
        if h.get("parcel"):
            codes = tuple(held_by.get("parcel") or legacy_held)
            rel = any(c.startswith(codes) for c in i.codes) if i.cls == "held" else i.kind in (warns.get("parcel") or [])
            return "its parcel" if rel and i.parcel == h["parcel"] else None
        u = str(h.get("uid"))
        own = u in [str(x) for x in i.uids]
        if i.cls == "held":
            codes = tuple(held_by.get(fam) if fam in held_by else legacy_held)
            if own and (any(c.startswith(codes) for c in i.codes) or (fam == "unknown" and i.kind in safety)):
                return "its vehicle"
            return None
        kinds = warns.get(fam) or []
        if own and i.kind in kinds:
            if fam == "contact":
                other = h.get("other")
                text = said.get(_base(i.key), "")
                if not other or not re.search(rf"(?<![\w.]){re.escape(str(other))}:", text):
                    return None
                return f"its vehicle (a conflict with {other})"
            return "its vehicle"
        if i.kind in shared and not own and fam != "contact":
            for x in i.uids:
                c = carrier(u, str(x), fam, e)
                if c:
                    return f"a vehicle of its {c}"
        if i.kind in hub_kinds and i.kind in kinds and _hub_of_alert(i) and \
                _hub_of_alert(i) == (meta.get(u) or {}).get("home_hub"):
            return "its home hub"
        return None

    no_warning: list[dict[str, Any]] = []
    warned_keys: set[str] = set()
    for h in harm_events(by_uid, by_parcel, merge_s):
        fam, e = harm_family(h)
        if fam == "contact":
            pair = next((c["uids"] for c in contacts if abs(float(c["t"]) - float(h["t"])) <= 1.0
                         and str(h.get("uid")) in [str(x) for x in c.get("uids") or []]), None)
            h = {**h, "other": next((str(x) for x in pair or [] if str(x) != str(h.get("uid"))), None)}
        lag = float(lag_by.get(fam, lag_max))
        what = f"{', '.join(h['kinds'])} at {h['t']:.0f} s"
        cand = [(i, about(i, h, fam, e)) for i in items if h["t"] - lag <= i.t_s <= h["t"] - act_min
                and i.officer != "held" and moot(i, m) is None]
        warn = [(i, a) for i, a in cand if a]
        if not warn:
            own = any((h.get("uid") and str(h["uid"]) in [str(u) for u in i.uids]) or
                      (h.get("parcel") and i.parcel == h["parcel"])
                      for i in items if h["t"] - act_min < i.t_s <= h["t"] + 60.0)
            no_warning.append({"t_s": round(h["t"], 1), "uid": h.get("uid"), "parcel": h.get("parcel"), "harm": what,
                               "why": ("its own alert came first: no warning possible" if own else
                                       "no item about its cause before it")})
            continue
        ok = any(reached_ok(i, min(end_of(i), h["t"])) for i, _ in warn)
        how_ok = answered_by("harm")
        how = next((x for x in (answered_how(i, min(end_of(i), h["t"]), how_ok) for i, _ in warn) if x), None)
        if how is None:
            how = harm_answered_elsewhere(h, [i for i, _ in warn], how_ok)
        with_officer = how is None and any(i.reached_s is None and i.officer in ("handled", "turned_down", "closed")
                                           for i, _ in warn)
        first = warn[0][0]
        warned_keys.update(i.key for i, _ in warn)
        calls.append({"call": "harm", "item": _base(first.key), "kind": first.kind, "codes": first.codes,
                      "cell": first.cell, "t_s": round(first.t_s, 1), "raised": len(warn), "reached": ok, "seen": ok,
                      "answered": how is not None, "answered_how": how,
                      "officer": first.officer, "missed_with_officer": with_officer,
                      "to_officer": any(i.tri is not None and i.tri.route == "officer" for i, _ in warn),
                      "released_untriaged": how is None and any(i.officer == "released" for i, _ in warn),
                      "policy_reserves": None, "harm_followed": [what],
                      "warnings": [f"{_base(i.key)} ({i.kind}, {a})" for i, a in warn][:10],
                      "note": first.tri.note if first.tri is not None else None})

    # ---- by class, never pooled -------------------------------------------------------------------
    cl = t.get("class") or {}

    def summary_of(name: str) -> dict[str, Any]:
        cs = [c for c in calls if c["call"] == name]
        n_seen = sum(1 for c in cs if c["seen"])
        n_ans = sum(1 for c in cs if c["answered"])
        spec = cl.get(name) if name != "harm" else hz
        share = (lambda n: round(n / len(cs), 4) if cs else None)
        # measure-15: `recall` is answered in time (the headline); `recall_seen` seen in time with a
        # recorded look (measure-12's `recall`), beside it
        return {"label": (spec or {}).get("label", name), "why": (spec or {}).get("why"),
                "answered_by": list(answered_by(name)),
                "items": sum(1 for i in items if cls_of[id(i)] == name) if name != "harm" else None,
                "calls": len(cs), "seen": n_seen, "recall_seen": share(n_seen),
                "answered": n_ans, "recall": share(n_ans),
                "seen_not_answered": sum(1 for c in cs if c["seen"] and not c["answered"]),
                "answered_how": dict(Counter(c["answered_how"] for c in cs if c["answered"]).most_common()),
                "reached": n_seen,
                "missed": len(cs) - n_ans, "missed_with_officer": sum(1 for c in cs if c["missed_with_officer"]),
                "released_untriaged": sum(1 for c in cs if c["released_untriaged"]),
                "moot": sum(1 for x in mooted if x["class"] == name)}
    by_class = {k: summary_of(k) for k in (*CALL_CLASSES, "harm")}
    not_calls = {}
    for k in NOT_CALL_CLASSES:
        xs = [i for i in items if cls_of[id(i)] == k]
        not_calls[k] = {"label": (cl.get(k) or {}).get("label", k), "why": (cl.get(k) or {}).get("why"),
                        "items": len(xs), "reached_person": sum(1 for i in xs if i.reached_s is not None),
                        "warned_of_a_harm": sum(1 for i in xs if i.key in warned_keys)}

    # ---- the officer: precision on what it had a choice about, and what it settled ----------------
    # Escalating everything scores no precision here: precision is over the items the officer could
    # have settled (not in a call class), and counts an escalation right only when the item warned of
    # a harm; the share of those it escalated is given beside it, so "escalate everything" shows as
    # a share of 1 and a precision equal to the base rate of harm
    routed = [i for i in items if i.tri is not None and i.tri.route == "officer"]
    disc = [i for i in routed if cls_of[id(i)] in NOT_CALL_CLASSES]
    esc = [i for i in disc if i.officer == "escalated"]
    settled = [i for i in routed if i.officer in ("handled", "turned_down")]
    wrong = [i for i in settled if i.key in warned_keys]
    misses = [c for c in calls if not c["answered"]]
    oc = [c for c in calls if c.get("to_officer")]
    out: dict[str, Any] = {
        "available": True,
        "definition": ("an important call is frozen in eval/measure/important.toml (never read from the run's policy): "
                       "a decision alert, a safety order, a held order that is a stop or an override, or a harm (tier 1 "
                       f"or 2, or an emergency medical parcel not delivered) with a warning {act_min:.0f} s to "
                       f"{lag_max:.0f} s before it about its cause. It was seen in time when it reached the person "
                       f"with {act_min:.0f} s left to act and a recorded look; it was answered in time (measure-15, the "
                       "headline `recall`) when a response its class names (important.toml `answered_by`: a control "
                       "taken, a play, an order approved or rejected, an acknowledgement only where the card offered "
                       "nothing else, a decision to leave it with a reason) came between its reaching the person and "
                       "its end. Recall is by class, never pooled"),
        "table": {"path": t.get("_path"), "version": t.get("version"), "sha256": t.get("_sha256")},
        "items_from": ("the `alert` records every arm writes (raised, cleared): the same item set with an officer and "
                       "without" if from_records is not None else
                       "issue records (a log from before `alert` records): derived alerts are known only by their "
                       "routing, so only with an officer"),
        "looked_from": looked_how,
        "officer_on_run": officer_on,
        "items": len(items),
        # measure-13: how the alerts ended (rules 28's `why` on each clear); an alert a person's own
        # control cleared within the time to act is still a call, answered
        "alerts_ended": clear_reasons(alerts),
        "by_class": by_class,
        "not_calls": not_calls,
        # counts of calls, by class above; a recall is never pooled across classes (measure-12)
        "calls": len(calls),
        "calls_by_class": {k: v["calls"] for k, v in by_class.items()},
        "recall": None,
        "recall_reason": "never pooled across classes (measure-12): read by_class",
        **{f"recall_{k}": v["recall"] for k, v in by_class.items()},
        "harms_with_no_warning": len(no_warning),
        "harms_with_no_warning_list": no_warning[:20],
        "moot": len(mooted),
        "moot_list": mooted[:20],
        "reached": sum(1 for c in calls if c["seen"]),
        "seen": sum(1 for c in calls if c["seen"]),
        "answered": len(calls) - len(misses),
        # measure-15: acknowledgements whose card the arm's record does not carry (no answer is read
        # from them: the bridge should log each alert's offered controls)
        "answers_unknown": answers_unknown,
        "missed_with_officer": sum(1 for c in misses if c["missed_with_officer"]),
        "misses": [{k: c.get(k) for k in ("call", "item", "kind", "codes", "cell", "t_s", "raised", "seen", "officer",
                                           "policy_reserves", "harm_followed", "warnings", "missed_with_officer",
                                           "released_untriaged", "note")} for c in misses][:50],
        "escalated": sum(1 for i in routed if i.officer == "escalated"),
        # measure-15: the important calls the officer had in hand (routed to it), and of them those
        # answered in time: an officer that settles or turns down what the person had to answer
        # leaves them unanswered, whatever its bottom line
        "officer_calls": {"calls": len(oc),
                          "answered": sum(1 for c in oc if c["answered"]),
                          "recall": round(sum(1 for c in oc if c["answered"]) / len(oc), 4) if oc else None,
                          "by_class": {k: {"calls": sum(1 for c in oc if c["call"] == k),
                                           "answered": sum(1 for c in oc if c["call"] == k and c["answered"])}
                                       for k in (*CALL_CLASSES, "harm") if any(c["call"] == k for c in oc)},
                          "settled_or_turned_down": sum(1 for c in oc if c["officer"] in ("handled", "turned_down"))},
        "discretionary": {"routed_to_officer": len(disc), "escalated": len(esc),
                          "escalated_share": round(len(esc) / len(disc), 4) if disc else None,
                          "escalated_that_warned_of_harm": sum(1 for i in esc if i.key in warned_keys)},
        "precision": round(sum(1 for i in esc if i.key in warned_keys) / len(esc), 4) if esc else None,
        "precision_note": ("over the escalations of items the officer could have settled (not in a call class): the "
                           "share that warned of a harm; escalating everything gives the base rate, and its share is "
                           "beside it"),
        "settled_by_officer": {
            "items": len(settled),
            "of_a_call_class": sum(1 for i in settled if cls_of[id(i)] in CALL_CLASSES),
            "tier_1_or_2_followed": len(wrong),
            "wrong_by_truth": [{"item": i.key, "kind": i.kind, "t_s": round(i.t_s, 1), "officer": i.officer,
                                "note": i.tri.note if i.tri is not None else None} for i in wrong][:20],
            "note": ("settled items that were a warning about the cause of a later harm (important.toml [harm]): "
                     "an upper bound on what the officer got wrong"),
        },
    }
    # the scenario's reference items (planted decisions with a known answer): did each reach the person
    refs = []
    keyed = {i.key: i for i in items}
    for r in (reference or {}).get("items") or []:
        for x in r.get("matches") or []:
            i = keyed.get(x.get("item"))
            refs.append({"id": r.get("id"), "item": x.get("item"), "reference": r.get("reference"),
                         "reached": bool(x.get("reached_person")), "officer": None if i is None else i.officer,
                         "action": x.get("action"), "score": x.get("score")})
    out["reference_items"] = {"matched": len(refs), "reached": sum(1 for r in refs if r["reached"]),
                              "settled_by_officer": sum(1 for r in refs if r["officer"] in ("handled", "turned_down")),
                              "items": refs[:30]}
    return out
