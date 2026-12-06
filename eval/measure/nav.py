"""A vessel's position cross-check against its own sensors (rules 19, METRICS.md section 4.1):
how long a GNSS spoof ran before the navigation monitor raised `spoof_suspected`, the alarms it
raised with no spoof running, and when the alert reached the person.

The spoof's start and end are the simulator's truth (truth.jsonl `spoofed`); the alarms are the
bridge's (`spoof_suspected` issue alerts in the audit log), and what the officer did with each is
its triage (model.py `reach`)."""

from __future__ import annotations

from typing import Any

from .activity import sample_t
from .model import Model

ALERT = "spoof_suspected"
# an alarm within this of a spoof's end still belongs to it: the receiver's glitch as it snaps
# back keeps the two apart for a few seconds more
GRACE_S = 60.0


def spoof_intervals(m: Model, truth: list[dict[str, Any]]) -> dict[str, list[list[float | None]]]:
    """Each vehicle's spells of a spoofed receiver in the truth: [start, end] (end None: still
    spoofed when the run ended)."""
    t0s = (m.t0_ms or 0) / 1000.0
    out: dict[str, list[list[float | None]]] = {}
    open_: dict[str, list[float | None]] = {}
    for s in truth:
        t = sample_t(s, t0s)
        for v in s.get("ours") or []:
            uid = str(v.get("uid"))
            if v.get("spoofed"):
                if uid not in open_:
                    open_[uid] = [t, None]
                    out.setdefault(uid, []).append(open_[uid])
            elif uid in open_:
                open_.pop(uid)[1] = t
    return out


def compute_nav(m: Model, truth: list[dict[str, Any]]) -> dict[str, Any]:
    if not truth:
        return {"available": False, "reason": "no truth.jsonl samples"}
    spoofs = spoof_intervals(m, truth)
    alarms = [i for i in m.items if i.cls == "alert" and i.kind == ALERT]

    def during(uid: str, t: float) -> list[float | None] | None:
        for iv in spoofs.get(uid) or []:
            start, end = iv
            if start is not None and start <= t and (end is None or t <= end + GRACE_S):
                return iv
        return None

    rows: list[dict[str, Any]] = []
    for uid, ivs in sorted(spoofs.items()):
        for start, end in ivs:
            mine = [i for i in alarms if uid in i.uids and during(uid, i.t_s) == [start, end]]
            first = min(mine, key=lambda i: i.t_s) if mine else None
            reached = [i.reached_s for i in mine if i.reached_s is not None]
            rows.append({
                "uid": uid, "start_s": round(start, 1), "end_s": None if end is None else round(end, 1),
                "detected_s": None if first is None else round(first.t_s, 1),
                "detection_delay_s": None if first is None else round(first.t_s - start, 1),
                # while it lasted: before the receiver snapped back
                "detected_while_spoofed": first is not None and (end is None or first.t_s <= end),
                "reached_person_s": round(min(reached), 1) if reached else None,
                "reached_person_delay_s": round(min(reached) - start, 1) if reached else None,
                "officer": None if first is None else first.officer,
            })
    false = [i for i in alarms if not any(during(u, i.t_s) for u in i.uids)]
    hours = 0.0 if m.short else m.rate_s / 3600.0
    delays = [r["detection_delay_s"] for r in rows if r["detection_delay_s"] is not None]
    return {
        "available": True,
        "definition": ("a spoof: a spell of the truth's `spoofed`; detected: the first spoof_suspected alert for "
                       f"that vehicle from its start to {GRACE_S:.0f} s after its end; a false alarm: a "
                       "spoof_suspected alert with no spoof of its vehicle running"),
        "spoofs": len(rows),
        "detected": sum(1 for r in rows if r["detected_s"] is not None),
        "detected_while_spoofed": sum(1 for r in rows if r["detected_while_spoofed"]),
        "detection_delay_s_max": max(delays) if delays else None,
        "reached_person": sum(1 for r in rows if r["reached_person_s"] is not None),
        "false_alarms": len(false),
        "false_alarms_per_hour": None if hours <= 0 else round(len(false) / hours, 3),
        "by_spoof": rows,
        "false_alarm_items": [{"item": i.key, "uid": (i.uids or [None])[0], "t_s": round(i.t_s, 1)} for i in false][:20],
    }
