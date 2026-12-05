"""What the log says of the operator's attention to each held order (attention-cost.md sections 3
and 4.6; METRICS.md section 3.4): the words on the face of its card, how long the card was open
before the decision, and from them informed, quick and blind decisions, rubber-stamp streaks and
the meaningful decision fraction, also weighted by the value at stake.

The minimum read time is a proxy: `min_view_s = max(floor, base + words / rate)`, the constants in
knobs.py. The viewing time is the console's own report (`operator.view`): a `decide` event's
`open_ms`, the time its card had been open. A run with no view events falls back to the arm's
charged handling time (decisions.jsonl `handling_s`), and says so."""

from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .knobs import KNOBS
from .model import Intent, Item, Model, TriageRound
from .stats import quantile, summary

FACE_PARTS = ("ask", "rationale", "checks", "facts", "policy", "officer")

FACE_DEFINITION = (
    "the words of the card's face: the ask (the order's kind, its parcel, its vehicles and the drop zone, "
    "site or hub it names), the proposer's rationale, the sentence of each submit check that did not "
    "pass, a row for each fact behind those checks (whom or what it is about, value, unit, soft and hard "
    "limits, time ahead), the policy's reason, and the AI officer's line (its recommendation's first line "
    "on an escalation, that it ran out of time on a release, that it was not asked when it was on the "
    "run but the item went straight to the person); words are runs of characters between spaces")

UNREAD_RE = re.compile(r"(?i)^not read:\s*")


def _id(x: Any) -> str | None:
    if isinstance(x, str):
        return x
    if isinstance(x, dict) and isinstance(x.get("id"), str):
        return x["id"]
    return None


def _num(x: Any) -> str | None:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    return f"{x:g}"


def first_line(tri: TriageRound) -> str:
    """The officer's bottom line: its recommendation's first non-empty line, else its note."""
    text = tri.recommendation or ""
    return next((ln.strip() for ln in text.split("\n") if ln.strip()), "") or (tri.note or "").strip()


def officer_line(tri: TriageRound | None, at_s: float, officer_on_run: bool) -> str:
    """The AI officer's line on the card at `at_s`, as the console words it (web/src/DecisionCard.tsx
    `AI_LABEL`, cardModel.ts `aiLine`)."""
    if tri is None or tri.route != "officer":
        return "AI officer not asked" if officer_on_run else ""
    if tri.end_s is not None and tri.end_s > at_s + 1e-6:
        return ""
    if tri.end == "escalated":
        line = first_line(tri)
        if UNREAD_RE.match(line) or re.search(r"(?i)did not read the detail", tri.recommendation or ""):
            return "AI officer, without reading the details " + UNREAD_RE.sub("", line)
        return "AI officer recommends " + line
    if tri.end == "released":
        return "AI officer ran out of time " + ("It went quiet before deciding." if tri.release_why == "officer_absent"
                                                else "It did not decide before its deadline.")
    return ""


def card_face(it: Intent, tri: TriageRound | None, at_s: float, officer_on_run: bool) -> dict[str, str]:
    """The text of a held order's card face, by part (FACE_DEFINITION)."""
    p = it.params or {}
    dest = _id(p.get("drop_zone")) or _id(p.get("site")) or _id(p.get("hub"))
    parcel = p.get("parcel") if isinstance(p.get("parcel"), str) else None
    ask = " ".join(x for x in [it.kind.replace("_", " "), parcel, *it.uids, dest] if x)
    facts: list[str] = []
    for c in it.held_results:
        for f in c.get("facts") or []:
            if not isinstance(f, dict):
                continue
            who = f.get("label") or f.get("about") or str(f.get("what") or "").replace("_", " ")
            row = [str(who)]
            v = _num(f.get("value"))
            if v is not None:
                row += [v] + ([str(f["unit"])] if f.get("unit") else [])
            elif f.get("state"):
                row.append(str(f["state"]))
            row += [x for x in (_num(f.get("soft")), _num(f.get("hard"))) if x is not None]
            if _num(f.get("in_s")) is not None:
                row += ["in", _num(f.get("in_s")), "s"]
            facts.append(" ".join(row))
    return {
        "ask": ask,
        "rationale": it.rationale or "",
        "checks": " ".join(str(c.get("detail") or "") for c in it.held_results),
        "facts": " ".join(facts),
        "policy": it.policy_reason or "",
        "officer": officer_line(tri, at_s, officer_on_run),
    }


def words(text: str) -> int:
    return len(text.split())


def min_view_s(n_words: int) -> float:
    """The minimum read time of a card of `n_words` words (attention-cost.md section 3)."""
    return max(KNOBS["min_view_floor_s"], KNOBS["min_view_base_s"] + n_words / KNOBS["read_words_per_s"])


HIST_EDGES = (5, 10, 15, 20, 30, 45, 60, 90)


def _histogram(xs: list[float]) -> list[dict[str, Any]]:
    out = []
    lo = 0.0
    for hi in HIST_EDGES + (None,):
        n = sum(1 for x in xs if x >= lo and (hi is None or x < hi))
        out.append({"from_s": lo, "to_s": hi, "n": n})
        lo = hi if hi is not None else lo
    return out


def arm_note(run: dict[str, Any]) -> str | None:
    """What the fractions describe when no person decided."""
    kind = (run.get("operator") or {}).get("kind") if isinstance(run.get("operator"), dict) else None
    if kind == "script":
        return ("decided by a script: its viewing time is its fixed handling time, so informed, quick, blind and "
                "meaningful describe the arm's parameters, not attention")
    if kind == "model":
        return ("decided by a model: its viewing time is its charged thinking time, so informed, quick, blind and "
                "meaningful describe the arm's parameters, not attention")
    return None


def _views_by_intent(m: Model) -> dict[int, list[dict[str, Any]]]:
    out: dict[int, list[dict[str, Any]]] = {}
    for v in m.views:
        out.setdefault(v["intent"], []).append(v)
    return out


def compute_attention(m: Model, run: dict[str, Any], decisions: list[dict[str, Any]], held_r: list[Item],
                      outcomes: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """The card faces of the held items that reached the person, the viewing time of each decision
    the log has, and the fractions built on them (METRICS.md section 3.4)."""
    officer_on_run = bool(run.get("officer")) or m.officer_seen
    faces: dict[str, dict[str, int]] = {}
    for i in held_r:
        it = m.intents.get(i.intent) if i.intent is not None else None
        if it is None:
            continue
        faces[i.key] = {k: words(v) for k, v in card_face(it, i.tri, i.reached_s or i.t_s, officer_on_run).items()}
    total = {k: sum(f.values()) for k, f in faces.items()}
    mv = {k: min_view_s(n) for k, n in total.items()}
    face_out = {
        "definition": FACE_DEFINITION,
        "formula": (f"min_view_s = max({KNOBS['min_view_floor_s']:g}, {KNOBS['min_view_base_s']:g} + words / "
                    f"{KNOBS['read_words_per_s']:g})"),
        "items": len(faces),
        "words": summary(list(total.values()), 1),
        "words_by_part_mean": {p: (round(sum(f[p] for f in faces.values()) / len(faces), 1) if faces else None)
                               for p in FACE_PARTS},
        "min_view_s": summary(list(mv.values()), 1),
        "min_view_s_histogram": _histogram(list(mv.values())),
    }

    decided = sorted((i for i in held_r if i.outcome in ("approve", "reject") and i.by),
                     key=lambda i: (i.outcome_s or 0.0, i.key))
    clock = run.get("clock")
    has_views = bool(m.views)
    out: dict[str, Any] = {"card_face": face_out, "attention_note": arm_note(run)}

    # time to first view: from reaching the person to the card's first `open` (else decisions.jsonl seen_s)
    vby = _views_by_intent(m)
    ttfv: list[float] = []
    if has_views:
        for i in held_r:
            hi = i.outcome_s if i.outcome_s is not None else m.end_s
            opens = [v["t"] for v in vby.get(i.intent, []) if v["event"] == "open" and i.t_s - 1e-3 <= v["t"] <= hi + 1e-3]
            if opens and i.reached_s is not None:
                ttfv.append(max(0.0, min(opens) - i.reached_s))
    else:
        by_item = {it.key: it for it in held_r}
        for d in decisions:
            it = by_item.get(str(d.get("item")))
            if it is not None and it.reached_s is not None and isinstance(d.get("seen_s"), (int, float)):
                ttfv.append(d["seen_s"] - it.reached_s)
    out["time_to_first_view_s"] = summary(ttfv)

    # the viewing time of each decision, and where it came from
    view: dict[str, dict[str, Any]] = {}
    reason = None
    source = None
    hs = [d.get("handling_s") for d in decisions if d.get("action") in ("approve", "reject")]
    if clock == "paused":
        reason = (f"the clock was `{clock}`: the arm's handling time was not charged to the simulated clock, so a "
                  "card's viewing time is not measured and informed decisions cannot be judged")
    elif has_views:
        source = "operator.view (a decide event's open_ms; else the decision less the card's last open)"
        used: set[int] = set()
        for i in decided:
            vs = [v for v in vby.get(i.intent, []) if i.t_s - 1e-3 <= v["t"] <= (i.outcome_s or 0.0) + 1e-3
                  and (v["operator"] is None or i.by is None or v["operator"] == i.by)]
            dec = [v for v in vs if v["event"] == "decide" and isinstance(v.get("open_ms"), (int, float))]
            opens = [v for v in vs if v["event"] == "open"]
            if dec:
                used.add(id(dec[-1]))
                view[i.key] = {"seen": True, "viewing_s": dec[-1]["open_ms"] / 1000.0, "how": "decide event open_ms"}
            elif opens:
                view[i.key] = {"seen": True, "viewing_s": max(0.0, (i.outcome_s or 0.0) - opens[-1]["t"]),
                               "how": "decision less the card's last open (an upper bound)"}
            else:
                view[i.key] = {"seen": False, "viewing_s": 0.0, "how": "no view event: never shown"}
        ev = Counter(str(v["event"]) for v in m.views)
        out["views"] = {"events": dict(sorted(ev.items())),
                        "decide_without_a_decision": sum(1 for v in m.views if v["event"] == "decide" and id(v) not in used)}
    elif not decisions:
        reason = ("no view events and no decisions.jsonl lines: the log does not say how long any card was open"
                  if decided else "no decisions by the operator")
    elif not (clock == "charged" and any(isinstance(h, (int, float)) and h > 0 for h in hs)):
        reason = (f"no view events, and the clock was `{clock}` with no handling time charged: how long a card was "
                  "open is not known")
    else:
        source = "decisions.jsonl handling_s (the log has no view events)"
        by_key: dict[str, dict[str, Any]] = {}
        for d in decisions:
            if d.get("action") in ("approve", "reject") and d.get("status") in (None, 200):
                by_key[str(d.get("item"))] = d
        for i in decided:
            d = by_key.get(i.key)
            h = d.get("handling_s") if d else None
            if d is None or d.get("seen_s") is None:
                view[i.key] = {"seen": False, "viewing_s": 0.0,
                               "how": "no decisions.jsonl line" if d is None else "no seen_s: never shown"}
            else:
                view[i.key] = {"seen": True, "viewing_s": float(h) if isinstance(h, (int, float)) else 0.0,
                               "how": "decisions.jsonl handling_s"}
    out["viewing_source"] = source
    nulls = {"informed_fraction": None, "quick_fraction": None, "blind_fraction": None, "decisions_judged": 0,
             "approvals_in_flagged_streaks": None, "flagged_streaks": None, "meaningful_fraction": None,
             "meaningful_fraction_value_weighted": None, "meaningful_components": None,
             "meaningful_by_risk_class": None, "viewing_s": summary([]), "viewing_how": {}}
    if not decided:
        # nobody decided: no decision was informed, and no item got a meaningful decision
        out.update(nulls)
        out["attention_reason"] = reason or "no decisions by the operator"
        if held_r:
            comp = _components(held_r, {}, set(), mv)
            out.update(_meaningful(held_r, {}, set(), mv, outcomes))
            out["meaningful_components"] = comp
            out["meaningful_note"] = "no held item was decided by the operator: the meaningful fraction is 0"
        return out
    if reason is not None:
        out.update(nulls)
        out["attention_reason"] = reason
        return out

    flags: dict[str, str] = {}
    for i in decided:
        v = view[i.key]
        flags[i.key] = "blind" if not v["seen"] else ("informed" if v["viewing_s"] >= mv.get(i.key, 0.0) else "quick")
    # rubber-stamp streaks: 8 or more approvals in a row whose median viewing time is under their median min_view_s
    flagged: set[str] = set()
    n_streaks = 0
    run_: list[Item] = []
    for i in decided + [None]:
        if i is not None and i.outcome == "approve":
            run_.append(i)
            continue
        if len(run_) >= KNOBS["streak_len"]:
            med_v = quantile([view[x.key]["viewing_s"] for x in run_], 0.5) or 0.0
            med_m = quantile([mv.get(x.key, 0.0) for x in run_], 0.5) or 0.0
            if med_v < med_m:
                n_streaks += 1
                flagged.update(x.key for x in run_)
        run_ = []
    n = len(decided)
    fc = Counter(flags.values())
    out.update({
        "attention_reason": None,
        "decisions_judged": n,
        "informed_fraction": round(fc["informed"] / n, 4),
        "quick_fraction": round(fc["quick"] / n, 4),
        "blind_fraction": round(fc["blind"] / n, 4),
        "viewing_s": summary([view[i.key]["viewing_s"] for i in decided if view[i.key]["seen"]]),
        "viewing_how": dict(Counter(v["how"] for v in view.values()).most_common()),
        "approvals_in_flagged_streaks": len(flagged),
        "flagged_streaks": n_streaks,
        "meaningful_components": _components(held_r, flags, flagged, mv),
        **_meaningful(held_r, flags, flagged, mv, outcomes),
    })
    return out


def _ok(i: Item, flags: dict[str, str], flagged: set[str]) -> bool:
    return (i.outcome in ("approve", "reject") and bool(i.by) and flags.get(i.key) == "informed"
            and i.key not in flagged and (i.deadline_s is None or (i.outcome_s or 0.0) <= i.deadline_s))


def _components(held_r: list[Item], flags: dict[str, str], flagged: set[str], mv: dict[str, float]) -> dict[str, Any]:
    decided = [i for i in held_r if i.outcome in ("approve", "reject") and i.by]
    return {
        "reached": len(held_r),
        "decided": len(decided),
        "not_decided": len(held_r) - len(decided),
        "informed": sum(1 for i in decided if flags.get(i.key) == "informed"),
        "quick": sum(1 for i in decided if flags.get(i.key) == "quick"),
        "blind": sum(1 for i in decided if flags.get(i.key) == "blind"),
        "after_deadline": sum(1 for i in decided if i.deadline_s is not None and (i.outcome_s or 0.0) > i.deadline_s),
        "in_flagged_streak": sum(1 for i in decided if i.key in flagged),
        "meaningful": sum(1 for i in held_r if _ok(i, flags, flagged)),
    }


def _weighted(xs: list[Item], ok: list[Item], outcomes: dict[str, dict[str, Any]]) -> tuple[float | None, int, int]:
    """The meaningful fraction weighted by each item's value at stake (its job's price), over items
    with a job; and how many had one and how many did not."""
    def price(i: Item) -> float | None:
        o = outcomes.get(i.parcel) if i.parcel else None
        return float(o["price"]) if o is not None else None
    with_job = [i for i in xs if price(i) is not None]
    tot = sum(price(i) or 0.0 for i in with_job)
    got = sum(price(i) or 0.0 for i in ok if price(i) is not None)
    return (round(got / tot, 4) if tot > 0 else None), len(with_job), len(xs) - len(with_job)


def _meaningful(held_r: list[Item], flags: dict[str, str], flagged: set[str], mv: dict[str, float],
                outcomes: dict[str, dict[str, Any]]) -> dict[str, Any]:
    by: dict[str, Any] = {}
    for c in sorted({i.risk_class or "unknown" for i in held_r}):
        xs = [i for i in held_r if (i.risk_class or "unknown") == c]
        ok = [i for i in xs if _ok(i, flags, flagged)]
        w, nj, nn = _weighted(xs, ok, outcomes)
        by[c] = {"items": len(xs), "meaningful": len(ok), "fraction": round(len(ok) / len(xs), 4) if xs else None,
                 "value_weighted": w, "items_with_a_job": nj}
    ok = [i for i in held_r if _ok(i, flags, flagged)]
    w, nj, nn = _weighted(held_r, ok, outcomes)
    return {
        "meaningful_fraction": round(len(ok) / len(held_r), 4) if held_r else None,
        "meaningful_fraction_value_weighted": w,
        "meaningful_value_weighted_items": {"with_a_job": nj, "without_a_job": nn},
        "meaningful_by_risk_class": by,
    }
