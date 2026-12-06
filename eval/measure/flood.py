"""The person's load beside throughput and risk (METRICS.md sections 3.9 and 3.10; 2026-12-05).

Section 3.9, `flood`: what was raised, what the watch officer settled, and what reached the person
as cards, pattern cards (an incident's card, which folds its items) apart from single items, from
the runner's record of the person's Inbox at each of the operator's stops (`inbox.jsonl`,
eval/headless/run.py `inbox_snapshot`), read with the console's own rules (web/src/InboxPanel.tsx,
needsYou.ts, inboxOrder.ts); the releases untriaged and the person's decisions from the audit log.

Section 3.10, `important` (measure-10): whether the calls that matter reached the person, scored the
same way with the officer and without. A call is an item the policy reserves for the person (the
officer may not settle it: `[officer.handle]`, `[officer.bypass]`; its re-raises one call), or a
tier 1 or 2 harm event with an item on its vehicle or parcel shortly before it. It reached the
person only with time left to act and a look by the person; the denominator and every miss are
reported."""

from __future__ import annotations

from typing import Any

from .model import Item, Model
from .stats import summary

# web/src/inboxOrder.ts DECISION_ALERTS: the alerts that ask the person to decide now, at this
# severity or above; every other alert is a notice (For information)
DECISION_ALERTS = {"return_failed": "medium", "may_be_running": "high", "silent_long": "high",
                   "spoof_suspected": "high",
                   # decision rules 25 (incidents.md section 7) and 26 (a pack whose voltage
                   # disagrees with its gauge): the bridge's DECISION_KINDS, the console's too
                   "vehicle_down": "high", "hub_outage": "high", "restriction_ahead": "high",
                   "landed_away": "high", "hub_weather": "high", "pack_suspect": "high"}
WINDOW_S = 300.0   # the peak's window
TAIL_S = 1800.0    # how long after an item a vehicle's harm is tied to it, without a parcel (impact.py)
TIER_1_2 = ("contact_proxy", "vehicle_lost", "vehicle_down_repaired", "vehicle_down_over_people", "landed_away_over_people",
            "battery_empty_on_ground", "aground_with_people", "aground",
            "medical_emergency_failed", "medical_emergency_open_past_due")
TIER_3 = ("separation_below_minimum", "reserve_breached", "landed_away_from_hub", "medical_emergency_late",
          "vessel_below_minimum")


def decision_alert(kind: Any, severity: Any) -> bool:
    at = DECISION_ALERTS.get(str(kind))
    return at is not None and (severity == "high" or (severity == "medium" and at == "medium"))


def _per(n: float | None, hours: float, d: int = 3) -> float | None:
    return None if n is None or hours <= 0 else round(n / hours, d)


# ---- the person's Inbox, card by card ------------------------------------------------------------

def cards_of(snap: dict[str, Any]) -> dict[str, tuple[str, str, list[str], int]]:
    """The cards the person's Inbox shows in one snapshot: key -> (pattern | single, needs | info,
    the item keys on it, the incident's items over its window). An incident's card folds the
    person's items of it (InboxPanel.tsx); it needs the person when one of them does, or, with none
    of theirs, when the officer recommends a play for it (inboxOrder.ts `incidentRank`). A held
    order needs the person; an alert only when it is a decision alert."""
    pend = {f"intent:{p[0]}" for p in snap.get("pending") or []}
    alerts = {f"alert:{a[0]}": a for a in snap.get("alerts") or [] if not (len(a) > 3 and a[3])}
    recs = set(snap.get("recs") or [])
    out: dict[str, tuple[str, str, list[str], int]] = {}
    folded: set[str] = set()
    for inc in snap.get("incidents") or []:
        iid, items = inc[0], inc[3] if len(inc) > 3 else []
        members = [k for k in items if k in pend or k in alerts]
        folded.update(members)
        needs = (any(k in pend or decision_alert(alerts[k][1], alerts[k][2]) for k in members if k in pend or k in alerts)
                 or (not members and iid in recs))
        size = (int(inc[4]) + int(inc[5])) if len(inc) > 5 else len(members)
        out[f"inc:{iid}"] = ("pattern", "needs" if needs else "info", members, size)
    for k in pend - folded:
        out[k] = ("single", "needs", [k], 1)
    for k, a in alerts.items():
        if k not in folded:
            out[k] = ("single", "needs" if decision_alert(a[1], a[2]) else "info", [k], 1)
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


def inbox_flood(snaps: list[dict[str, Any]], m: Model) -> dict[str, Any]:
    """Raised items and the person's cards from the Inbox snapshots (each holds until the next)."""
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
        cs = {} if snap is None else cards_of(snap)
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
        f = inbox_flood(snaps, m)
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


def turn_down_codes(held: list[str], listed: list[str], rules_version: int | None) -> bool:
    """Whether an order held for `held` may be turned down by its codes, as the bridge and replay
    judge it (crates/fleetmesh-decide officer.rs `TurnDown::allows_codes`) under the log's rules."""
    spacing = isinstance(rules_version, int) and rules_version >= TURN_DOWN_SPACING_SINCE
    return (any(c in listed for c in held)
            and all(c in listed or (spacing and c in SPACING_CODES) for c in held))


def reserved(i: Item, m: Model, off: dict[str, Any]) -> str | None:
    """Why the policy reserves an item for the person (the officer may only pass it on), or None
    when the policy lets the officer settle it (docs/design/watch-officer.md section 6)."""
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


def _harm_index(m: Model, tr: dict[str, Any], outcomes: dict[str, dict[str, Any]],
                down: dict[str, Any] | None = None) -> tuple[dict, dict]:
    """Harms by vehicle (uid -> [(t, kind, tier)]) and by parcel: the physical tiers 1 and 2 (a
    contact proxy, a vessel aground, every vehicle that came down or was lost, METRICS.md 4), the
    service harm of an emergency medical parcel not delivered (failed, or open past its due time at
    the end; tier 1 in this index, as a call before it matters as much), and tier 3 apart."""
    from .harm import vehicles_down

    by_uid: dict[str, list[tuple[float, str, int]]] = {}
    by_parcel: dict[str, list[tuple[float, str, int]]] = {}

    def add(u: Any, t: float, kind: str, tier: int) -> None:
        by_uid.setdefault(str(u), []).append((float(t), kind, tier))
    if tr.get("available"):
        for e in tr.get("contact_proxy") or []:
            for u in e.get("uids") or []:
                add(u, e["t"], "contact_proxy", 1)
        # a pack run flat on the ground (tier 2); one run flat in the air came down (below)
        for e in tr.get("battery_empty") or []:
            if not e.get("airborne"):
                add(e["uid"], e["t"], "battery_empty_on_ground", 2)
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
    for e in (down if down is not None else vehicles_down(m, tr or {})).get("vehicles") or []:
        oc = e.get("outcome", "written_off")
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
    without one (impact.py's window): what came after it, for the officer's settled items."""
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


def harm_events(by_uid: dict, by_parcel: dict) -> list[dict[str, Any]]:
    """The harm events a call can come before: each vehicle's (and each parcel's) tier 1 and 2 harms,
    those within HARM_MERGE_S of the first one of an event folded into it (a vehicle that runs
    empty, comes down and is confirmed lost is one event)."""
    from .knobs import HARM_MERGE_S

    out: list[dict[str, Any]] = []
    for where, idx in (("uid", by_uid), ("parcel", by_parcel)):
        for k, hs in idx.items():
            cur = None
            for t, kind, tier in sorted(h for h in hs if h[2] <= 2):
                if cur is None or t - cur["t"] > HARM_MERGE_S:
                    cur = {"t": t, where: k, "kinds": [kind]}
                    out.append(cur)
                elif kind not in cur["kinds"]:
                    cur["kinds"].append(kind)
    out.sort(key=lambda e: (e["t"], e.get("uid") or "", e.get("parcel") or ""))
    return out


def person_views(snaps: list[dict[str, Any]] | None, end_s: float) -> dict[str, list[tuple[float, float]]] | None:
    """When each item was in the person's view (inbox.jsonl: each line holds until the next): key ->
    [(from, to)]. None with no inbox record."""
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


def compute_important(m: Model, run: dict[str, Any], tr: dict[str, Any], outcomes: dict[str, dict[str, Any]],
                      reference: dict[str, Any] | None, snaps: list[dict[str, Any]] | None = None,
                      decisions: list[dict[str, Any]] | None = None, down: dict[str, Any] | None = None) -> dict[str, Any]:
    """Whether the calls that matter reached the person (METRICS.md 3.10, measure-10), scored the
    same way with an officer and without one. A call is one of two kinds:

    - a **reserved** item (the policy lets no officer settle it), its re-raises one call;
    - a **harm event** (tier 1 or 2, or an emergency medical parcel not delivered) with at least one
      item on its vehicle or parcel in the CALL_LAG_MAX_S before it (its warnings).

    A call **reached** the person only when one of its items reached them with CALL_ACT_MIN_S left
    to act (before its deadline or end, and before the harm) and the person looked at it (a held
    order: the arm's record of a decision or a look; an alert: the person's Inbox showed it). So a
    release at the deadline is not reached, and the person alone misses what they never got to. A
    held order that ended while it waited with the officer is a miss charged to the officer."""
    from .knobs import CALL_ACT_MIN_S, CALL_LAG_MAX_S

    off = ((m.run_started or {}).get("policy") or {}).get("officer")
    officer_on = bool(run.get("officer")) or m.officer_seen
    if not isinstance(off, dict):
        return {"available": False, "reason": "the logged policy has no [officer]: what it reserves for the person is not defined"}
    by_uid, by_parcel = _harm_index(m, tr or {}, outcomes, down)
    items = list(m.items) + (list(m.triage_alerts) if officer_on else [])
    looks: dict[str, list[float]] = {}
    for d in decisions or []:
        if d.get("action") in ("approve", "reject", "leave") and not d.get("dropped") and isinstance(d.get("t_s"), (int, float)):
            looks.setdefault(str(d.get("item")), []).append(float(d["t_s"]))
    views = person_views(snaps, m.end_s)
    looked_how = ("held orders: the arm's records (decisions.jsonl); alerts: the person's Inbox (inbox.jsonl)"
                  if views is not None else
                  "held orders: the arm's records (decisions.jsonl); alerts: when they reached the person (no "
                  "inbox.jsonl: whether the person's view showed them is not known)")

    def end_of(i: Item) -> float:
        if i.cls == "held":
            ends = [x for x in (i.deadline_s, i.outcome_s) if x is not None]
            return min(ends) if ends else m.end_s
        if i.tri is not None and i.tri.end_s is not None and i.officer in ("closed",):
            return i.tri.end_s
        return m.end_s

    def reached_ok(i: Item, by: float) -> bool:
        """It reached the person with time left to act before `by`, and they looked at it; or the
        person decided it (an approval or rejection is theirs: the officer never approves)."""
        if i.reached_s is None:
            return False
        if i.cls == "held" and i.outcome in ("approve", "reject") and (i.outcome_s or 0.0) <= by + 1.0:
            return True
        if i.reached_s > by - CALL_ACT_MIN_S + 1e-6:
            return False
        if i.cls == "held":
            return any(i.reached_s - 1.0 <= t <= by + 1.0 for t in looks.get(i.key, []))
        if views is None:
            return True
        return any(a <= by and b >= i.reached_s for a, b in views.get(i.key, []))

    rows: list[dict[str, Any]] = []
    for i in items:
        why = reserved(i, m, off)
        harms = _followed(i, m, by_uid, by_parcel, outcomes)
        severe = [h for h in harms if h[2] <= 2]
        rows.append({"item": i.key, "class": i.cls, "kind": i.kind, "codes": i.codes, "t_s": round(i.t_s, 1),
                     "important": why is not None or bool(severe), "reserved": why,
                     "harm_followed": [f"{k} at {t:.0f} s" for t, k, _ in severe],
                     "tier_3_followed": [f"{k} at {t:.0f} s" for t, k, tier in harms if tier == 3][:5],
                     "reached": i.reached_s is not None, "officer": i.officer,
                     "note": (i.tri.note if i.tri is not None else None),
                     "closed": (i.tri.closed_why if i.tri is not None and i.tri.end == "closed" else None)})
    # the reserved calls, one per item however often raised
    units: dict[str, list[Item]] = {}
    for i in items:
        if reserved(i, m, off) is not None:
            units.setdefault(_base(i.key), []).append(i)
    calls: list[dict[str, Any]] = []
    for key, its in units.items():
        # an alert that cleared before any verdict was never a call; one still with the officer at
        # the end is not scored; a held order that ended while with the officer is the officer's miss
        live = [i for i in its if not (i.cls != "held" and i.officer == "closed") and i.officer != "held"]
        if not live:
            continue
        ok = any(reached_ok(i, end_of(i)) for i in live)
        with_officer = not ok and any(i.cls == "held" and i.officer == "closed" for i in live)
        first = live[0]
        calls.append({"call": "reserved", "item": key, "kind": first.kind, "codes": first.codes,
                      "t_s": round(first.t_s, 1), "raised": len(its), "reserved": reserved(first, m, off),
                      "reached": ok, "officer": first.officer, "missed_with_officer": with_officer,
                      "harm_followed": [], "note": first.tri.note if first.tri is not None else None})
    # the harm events, each a call when an item came before it
    silent = []
    for h in harm_events(by_uid, by_parcel):
        warn = [i for i in items if h["t"] - CALL_LAG_MAX_S <= i.t_s <= h["t"]
                and ((h.get("uid") and h["uid"] in [str(u) for u in i.uids])
                     or (h.get("parcel") and i.parcel == h["parcel"]))]
        warn = [i for i in warn if i.officer != "held"]
        what = f"{', '.join(h['kinds'])} at {h['t']:.0f} s"
        if not warn:
            silent.append({"t_s": round(h["t"], 1), "uid": h.get("uid"), "parcel": h.get("parcel"), "harm": what})
            continue
        ok = any(reached_ok(i, min(end_of(i), h["t"])) for i in warn)
        with_officer = not ok and any(i.reached_s is None and i.officer in ("handled", "turned_down", "closed")
                                      for i in warn)
        first = warn[0]
        calls.append({"call": "harm", "item": _base(first.key), "kind": first.kind, "codes": first.codes,
                      "t_s": round(first.t_s, 1), "raised": len(warn), "reserved": None, "reached": ok,
                      "officer": first.officer, "missed_with_officer": with_officer, "harm_followed": [what],
                      "warnings": sorted({_base(i.key) for i in warn})[:10],
                      "note": first.tri.note if first.tri is not None else None})
    misses = [c for c in calls if not c["reached"]]
    reserved_calls = [c for c in calls if c["call"] == "reserved"]
    harm_calls = [c for c in calls if c["call"] == "harm"]

    def recall(cs: list[dict[str, Any]]) -> float | None:
        return round(sum(1 for c in cs if c["reached"]) / len(cs), 4) if cs else None
    imp = [r for r in rows if r["important"]]
    esc = [r for r in rows if r["officer"] == "escalated"]
    settled = [r for r in rows if r["officer"] in ("handled", "turned_down")]
    wrong = [r for r in settled if r["harm_followed"]]
    out: dict[str, Any] = {
        "available": True,
        "definition": ("a call is an item the policy reserves for the person (its re-raises one call), or a tier 1 or "
                       "2 harm event (or an emergency medical parcel not delivered) with an item on its vehicle or "
                       f"parcel in the {CALL_LAG_MAX_S:.0f} s before it; it reached the person only when one of its "
                       f"items reached them with {CALL_ACT_MIN_S:.0f} s left to act (before its deadline or end and "
                       "before the harm) and they looked at it. The same rule with an officer and without one"),
        "looked_from": looked_how,
        "officer_on_run": officer_on,
        "items": len(rows),
        "important": len(imp),
        "important_reserved": sum(1 for r in imp if r["reserved"]),
        "important_by_harm": sum(1 for r in imp if r["harm_followed"]),
        # the denominator, in its parts
        "calls": len(calls),
        "calls_reserved": len(reserved_calls),
        "calls_harm": len(harm_calls),
        "harms_with_no_call": len(silent),
        "harms_with_no_call_list": silent[:20],
        "with_officer_at_end": sum(1 for i in items if i.officer == "held" and reserved(i, m, off) is not None),
        "reached": len(calls) - len(misses),
        "recall": recall(calls),
        "recall_reserved": recall(reserved_calls),
        "recall_harm": recall(harm_calls),
        "missed_with_officer": sum(1 for c in misses if c["missed_with_officer"]),
        "misses": [{k: c.get(k) for k in ("call", "item", "kind", "codes", "t_s", "raised", "officer", "reserved",
                                           "harm_followed", "missed_with_officer", "note")} for c in misses][:50],
        "escalated": len(esc),
        "escalated_important": sum(1 for r in esc if r["important"]),
        "precision": round(sum(1 for r in esc if r["important"]) / len(esc), 4) if esc else None,
        "settled_by_officer": {
            "items": len(settled),
            "tier_1_or_2_followed": len(wrong),
            "tier_3_followed": sum(1 for r in settled if r["tier_3_followed"] and not r["harm_followed"]),
            "nothing_followed": sum(1 for r in settled if not r["harm_followed"] and not r["tier_3_followed"]),
            "wrong_by_truth": [{k: r[k] for k in ("item", "kind", "t_s", "officer", "harm_followed", "note")} for r in wrong][:20],
        },
    }
    # the scenario's reference items (planted decisions with a known answer): did each reach the person
    refs = []
    for r in (reference or {}).get("items") or []:
        for x in r.get("matches") or []:
            row = next((y for y in rows if y["item"] == x.get("item")), None)
            refs.append({"id": r.get("id"), "item": x.get("item"), "reference": r.get("reference"),
                         "reached": bool(x.get("reached_person")), "officer": None if row is None else row["officer"],
                         "action": x.get("action"), "score": x.get("score")})
    out["reference_items"] = {"matched": len(refs), "reached": sum(1 for r in refs if r["reached"]),
                              "settled_by_officer": sum(1 for r in refs if r["officer"] in ("handled", "turned_down")),
                              "items": refs[:30]}
    return out
