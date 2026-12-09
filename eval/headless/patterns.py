"""Which play answers a pattern: the scripted stand-ins' reading of a pattern card (eval/headless/
plays.toml documents the table). The fake watch officer (officer.py) recommends what `choose` gives;
the careful person's tables (arms.py, careful.toml and cautious.toml `[play] table`) adopt it when
no officer recommends one. A script's judgement written from what each play is for, never from a
scenario's reference answers.
"""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

PLAYS_TABLE = Path(__file__).resolve().parent / "plays.toml"
LIMIT_KEYS = ("max_trip_m", "max_mass_kg", "min_battery_pct", "max_zone_gust_mps")


class PlaysTableError(ValueError):
    pass


def load_plays(path: Path | str | None = None) -> dict:
    """The play table (TOML), checked."""
    path = Path(path) if path else PLAYS_TABLE
    raw = tomllib.loads(path.read_text())
    unknown = set(raw) - {"name", "inside_frac", "worsening_drop", "worsening_below", "trend_s", "limits", "ground_stop", "family"}
    if unknown:
        raise PlaysTableError(f"{path}: unknown key(s) {sorted(unknown)}")
    for code, lim in (raw.get("limits") or {}).items():
        bad = set(lim) - set(LIMIT_KEYS)
        if bad or not lim:
            raise PlaysTableError(f"{path}: limits.{code}: the keys are {', '.join(LIMIT_KEYS)} ({sorted(bad)})")
    for f in raw.get("family") or []:
        if not f.get("family") or not str(f.get("line") or "").strip():
            raise PlaysTableError(f"{path}: every [[family]] names its family and a line")
    raw.setdefault("name", path.stem)
    raw["path"] = str(path)
    return raw


def default_play_codes() -> list[str]:
    """The `[plays] codes` of sim/policy.toml (for a script begun without the run's policy)."""
    try:
        doc = tomllib.loads((Path(__file__).resolve().parents[2] / "sim" / "policy.toml").read_text())
    except OSError:
        return []
    return list((doc.get("plays") or {}).get("codes") or [])


def family_parts(family: str | None) -> list[str]:
    """An incident's family as its parts: "airspace, traffic and weather" -> the three."""
    out: list[str] = []
    for chunk in str(family or "").split(", "):
        out.extend(x.strip() for x in chunk.split(" and ") if x.strip())
    return out


# the plays whose cause stays until it is dealt with: a stand-down's vehicles until inspected, a
# closure's hazard where it is
PROTECTIVE_PLAYS = ("stand_down", "closure")


def play_cause_stands(play: dict | None, view: dict) -> bool:
    """Whether what a play that ran out of time (`play_expired`, its card's `play`) guarded against
    still stands, as the Inbox shows it: always for a stand-down or a closure (it stays until it is
    dealt with); for a ground stop or a limits play while its hub still shows its cause: a pattern
    there (`incidents`) held for one of the play's codes (a play that names none: a weather pattern
    there), or the weather past a hard limit there (a `hub_weather` alert for its hub). The careful
    person's tables (arms.py `play_cause`) and the fake officer (officer.py) read it alike."""
    p = play or {}
    if p.get("kind") in PROTECTIVE_PLAYS:
        return True
    hub = p.get("hub")
    if not hub:
        return False
    codes = {str(c) for c in p.get("codes") or []}
    for inc in view.get("incidents") or []:
        if not isinstance(inc, dict) or inc.get("hub") != hub:
            continue
        held = {str(c) for c in inc.get("codes") or []}
        if (codes and held & codes) or (not codes and "weather" in family_parts(inc.get("family"))):
            return True
    for a in view.get("alerts") or []:
        if not isinstance(a, dict) or a.get("kind") != "hub_weather":
            continue
        hubs = {str((c.get("body") or {}).get("hub")) for c in a.get("controls") or [] if isinstance(c, dict) and isinstance(c.get("body"), dict)}
        if str(a.get("id")) == f"weather:{hub}" or hub in hubs:
            return True
    return False


def held_cards(incident: dict, cards: list[dict]) -> list[dict]:
    """The held orders' cards of an incident among `cards` (get_inbox `pending`): its items in the
    person's Inbox and those still with the officer."""
    keys = {str(k) for k in (incident.get("items") or []) + (incident.get("waiting") or [])}
    return [c for c in cards if isinstance(c, dict) and f"intent:{c.get('id')}" in keys]


def hold_codes(card: dict) -> list[str]:
    out: list[str] = []
    for ch in card.get("checks") or []:
        if isinstance(ch, dict) and ch.get("outcome") != "pass":
            for c in ch.get("codes") or []:
                if c not in out:
                    out.append(c)
    return out


def reading(cards: list[dict], play_codes: list[str], inside_frac: float) -> dict:
    """What a pattern's held cards say of the codes a play may answer: those codes (`codes`), the
    least margin share to a hard limit over their facts (`least`, None: no fact gave one), and
    whether any is at or near its hard limit (`at_limit`: a margin of 0 or less, or a share under
    `inside_frac`; also when no fact gives a margin, as nothing shows it well inside)."""
    from .arms import fact_margins  # here: arms imports this module

    codes: list[str] = []
    least: float | None = None
    at_limit = False
    seen = False
    for card in cards:
        held = hold_codes(card)
        margins = fact_margins(card)
        for c in held:
            if c not in play_codes:
                continue
            if c not in codes:
                codes.append(c)
            for f in margins.get(c) or []:
                if f.get("margin") is None:
                    continue
                seen = True
                if f["margin"] <= 0:
                    at_limit = True
                frac = f.get("frac")
                if frac is not None:
                    least = frac if least is None else min(least, frac)
    if least is not None and least < inside_frac:
        at_limit = True
    if codes and not seen:
        at_limit = True
    return {"codes": sorted(codes), "least": least, "at_limit": at_limit, "cards": len(cards)}


def worsening(trend: dict[str, list[tuple[float, float]]], hub: str, now_s: float | None, least: float | None,
              table: dict) -> bool:
    """Whether a hub's pattern is worsening: its least margin share fell by the table's
    `worsening_drop` within `trend_s` and is now under `worsening_below` (the lower part of the
    band: a fall high in it is the readings' scatter over places, not the weather closing in).
    Records this reading in `trend` (the caller keeps it)."""
    if now_s is None or least is None:
        return False
    keep = float(table.get("trend_s", 600.0))
    pts = [(t, x) for t, x in trend.get(hub, []) if now_s - t <= keep]
    worse = least < float(table.get("worsening_below", 0.5)) and any(
        x - least >= float(table.get("worsening_drop", 0.15)) for _, x in pts)
    pts.append((now_s, least))
    trend[hub] = pts
    return worse


def tightest(table: dict, codes: list[str]) -> dict[str, float]:
    """The limits for a pattern of `codes`: the tightest of each the table gives them."""
    out: dict[str, float] = {}
    for c in codes:
        for k, v in ((table.get("limits") or {}).get(c) or {}).items():
            if k not in LIMIT_KEYS:
                continue
            if k == "min_battery_pct":
                out[k] = max(out.get(k, v), v)
            else:
                out[k] = min(out.get(k, v), v)
    return out


def ground_stop_body(table: dict, hub: str, codes: list[str], recall: bool | None = None) -> dict:
    gs = table.get("ground_stop") or {}
    body: dict[str, Any] = {"kind": "ground_stop", "hub": hub,
                            "recall": bool(gs.get("recall", False)) if recall is None else bool(recall)}
    liftable = set(gs.get("lift_codes") or [])
    if codes and all(c in liftable for c in codes):
        # rules 27: it ends when the pattern's own codes clear, as the checks read the weather
        body["lift"] = "codes"
        body["codes"] = sorted(codes)
    elif gs.get("for_s"):
        body["for_s"] = int(gs["for_s"])
    return body


def family_rule(table: dict, family: str | None) -> dict | None:
    for f in table.get("family") or []:
        if f.get("family") == family:
            return f
    return None


def choose(table: dict, incident: dict, cards: list[dict], play_codes: list[str],
           trend: dict[str, list[tuple[float, float]]] | None = None, now_s: float | None = None) -> dict:
    """The play for a pattern: `kind` (`limits`, `ground_stop`, `controls` for a fault family's
    controls, or None), `body` (the play's request), `controls` (ids), `why` (line 1 and the facts),
    `line` (what each item's escalation says on line 1)."""
    hub = str(incident.get("hub") or "")
    fam = str(incident.get("family") or "")
    rule = family_rule(table, fam)
    if "weather" in family_parts(fam):
        mine = held_cards(incident, cards)
        r = reading(mine, play_codes, float(table.get("inside_frac", 0.25)))
        codes = r["codes"]
        if not codes:
            held = sorted({c for card in mine for c in hold_codes(card)})
            return {"kind": None, "body": None, "controls": [], "reading": r,
                    "why": None, "line": f"Pattern {fam} at {hub}: held for {', '.join(held) or 'its codes'}, which no play answers"}
        worse = worsening(trend if trend is not None else {}, hub, now_s, r["least"], table)
        least = "unknown" if r["least"] is None else f"{r['least']:.0%}"
        facts = f"- held for {', '.join(codes)} on {r['cards']} orders; least margin {least} of the soft band to the hard limit"
        if r["at_limit"] or worse:
            body = ground_stop_body(table, hub, codes)
            why = (f"{'Worsening' if worse and not r['at_limit'] else 'At its limits'}: {', '.join(codes)} at {hub}; "
                   f"nothing leaves without you\n{facts}")
            return {"kind": "ground_stop", "body": body, "controls": [], "reading": r, "why": why,
                    "line": f"Don't send: {fam} pattern at its limits; the ground stop I recommend covers it"}
        lim = tightest(table, codes)
        if not lim:
            body = ground_stop_body(table, hub, codes)
            return {"kind": "ground_stop", "body": body, "controls": [], "reading": r,
                    "why": f"{', '.join(codes)} at {hub}: no limits in my table for it\n{facts}",
                    "line": f"Don't send: {fam} pattern; the ground stop I recommend covers it"}
        body = {"kind": "limits", "hub": hub, "codes": codes, "limits": lim}
        words = ", ".join(f"{k} {v:g}" for k, v in lim.items())
        why = f"Marginal, well inside the hard limits at {hub}: trips within limits go\n{facts}\n- limits {words}"
        return {"kind": "limits", "body": body, "controls": [], "reading": r, "why": why,
                "line": f"Send under the limits play I recommend: {fam} pattern well inside its hard limits"}
    if rule is not None and rule.get("controls"):
        offered = {str(c.get("id")): c for c in incident.get("controls") or [] if isinstance(c, dict)}
        picks = [offered[c] for c in rule["controls"] if c in offered]
        return {"kind": "controls" if picks else None, "body": None, "controls": picks, "reading": None,
                "why": rule["line"], "line": rule["line"]}
    line = rule["line"] if rule is not None else f"Pattern {fam} at {hub}: no play answers it"
    return {"kind": None, "body": None, "controls": [], "reading": None, "why": None, "line": line}


__all__ = ["PLAYS_TABLE", "load_plays", "family_parts", "held_cards", "reading", "worsening", "tightest",
           "ground_stop_body", "choose", "PlaysTableError"]
