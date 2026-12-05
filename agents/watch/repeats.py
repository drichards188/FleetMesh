"""Standing verdicts on an alert that comes back (2026-12-05, bd fleetmesh-921).

An alert whose condition comes and goes (a link at the edge of range, two drones whose routes
keep crossing) is routed to the watch officer again each time it returns: the bridge keys its
triage record by the alert's id while it lasts, and a cleared one leaves (docs/design/
watch-officer.md section 8). Each return cost the model a wake, and a return the wake table held
back as a repeat reached the person untriaged at its deadline.

The driver (agents/watch_officer.py live, eval/headless/officer.py headless) now keeps the
model's own verdict on each alert, and when the same alert (its id and kind) comes back within
`window_s` of that verdict, it gives the same verdict itself, at once, without waking the model:
`handled` again with a note that says it is a repeat of which ruling and when, or `escalated`
again with the same recommendation (the person decided it before; it reaches them again). The
verdict goes through `triage_item` like any, so the bridge checks it against the policy and logs
it (`triage.verdict`, by the officer); a refused one is left to the model. Only an alert, never
a held order (each order is its own decision), and only the model's ruling starts a window: a
repeat never renews it, so a standing verdict is never older than `window_s` from a read.
Nothing is dropped: anything not settled this way waits for the model's wake, and reaches the
person at its deadline as before.
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any

WINDOW_S = 600.0
REPEATABLE = ("handled", "escalated")


def _hms(t: float) -> str:
    try:
        return dt.datetime.fromtimestamp(float(t), dt.timezone.utc).strftime("%H:%M:%SZ")
    except (TypeError, ValueError, OverflowError, OSError):
        return "--:--:--"


def _one_line(text: Any, n: int = 200) -> str:
    s = " ".join(str(text or "").split()).replace('"', "'")
    return s if len(s) <= n else s[:n].rstrip() + "..."


@dataclass
class Ruling:
    item: str
    kind: str | None
    verdict: str
    note: str
    recommendation: str | None
    t: float  # when the model gave it (the driver's clock: epoch seconds)
    repeats: int = 0


class Rulings:
    """The model's verdicts on alerts, and the standing verdict for one that comes back."""

    def __init__(self, window_s: float = WINDOW_S):
        if window_s < 0:
            raise ValueError("window_s is 0 or more")
        self.window_s = float(window_s)
        self.by: dict[str, Ruling] = {}
        self.kinds: dict[str, str] = {}  # item -> its kind, from the triage.item changes seen

    def seen(self, change: dict) -> None:
        """Remember a triage item's kind (its verdict call does not carry it)."""
        if isinstance(change, dict) and change.get("kind") == "triage.item" and change.get("item"):
            if change.get("item_kind") is not None:
                self.kinds[str(change["item"])] = str(change["item_kind"])

    def record(self, args: dict, t: float) -> None:
        """The model's own accepted verdict (`triage_item`'s arguments) at `t`."""
        item = str(args.get("item") or "")
        verdict = str(args.get("verdict") or "")
        if not item.startswith("alert:") or verdict not in REPEATABLE:
            return
        self.by[item] = Ruling(item=item, kind=self.kinds.get(item), verdict=verdict, note=str(args.get("note") or ""),
                               recommendation=args.get("recommendation"), t=float(t))

    def standing(self, change: dict, now: float) -> dict | None:
        """The `triage_item` arguments that settle this `triage.item` change by the model's
        ruling on the same alert within the window, or None (the model decides it)."""
        if not isinstance(change, dict) or change.get("kind") != "triage.item" or change.get("class") != "alert":
            return None
        item = str(change.get("item") or "")
        r = self.by.get(item)
        if r is None or now - r.t > self.window_s or now < r.t:
            return None
        kind = change.get("item_kind")
        if r.kind is not None and kind is not None and str(kind) != r.kind:
            return None
        ago = now - r.t
        note = (f"Repeat of {item}: it came back {ago:.0f} s after this officer ruled on it ({r.verdict} at "
                f"{_hms(r.t)}), within the {self.window_s:.0f} s a ruling stands; the same verdict, given by the "
                f"officer's driver without a new read. The ruling's note: \"{_one_line(r.note)}\"")
        out: dict[str, Any] = {"item": item, "verdict": r.verdict, "note": note}
        if r.verdict == "escalated":
            lines = [ln for ln in str(r.recommendation or "").split("\n") if ln.strip()]
            head = lines[0] if lines else "Decide this alert yourself."
            out["recommendation"] = "\n".join([head, *lines[1:3], f"- it came back {ago:.0f} s after it was "
                                                                     f"escalated to you, unchanged"])
        return out

    def split(self, changes: list, now: float) -> tuple[list[tuple[dict, dict]], list]:
        """Both drivers' one step on new changes: the (change, `triage_item` arguments) pairs the
        driver settles at once by a standing ruling, and the rest, for the wake table. The driver
        sends each verdict over its own transport and calls `applied` on success; a refused one
        goes back to the rest (the model decides it)."""
        settle: list[tuple[dict, dict]] = []
        rest: list = []
        for c in changes:
            self.seen(c)
            args = self.standing(c, now) if self.window_s > 0 else None
            if args is None:
                rest.append(c)
            else:
                settle.append((c, args))
        return settle, rest

    def applied(self, item: str) -> None:
        r = self.by.get(item)
        if r is not None:
            r.repeats += 1

    def counts(self) -> dict[str, int]:
        return {"alerts_ruled": len(self.by), "repeats_settled": sum(r.repeats for r in self.by.values())}


__all__ = ["Rulings", "Ruling", "WINDOW_S"]
