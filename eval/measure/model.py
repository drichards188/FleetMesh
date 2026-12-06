"""The run as the measures see it, built once from the slimmed audit records: jobs, parcels and
their histories, intents, the items that reached a person, issue alerts, and the clock.

Times are seconds into the run: `(t - t0) / 1000`, t0 the `run` event's (else `run.started`'s,
else the first record's)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from .logs import RunDir

PARCEL_KINDS = {"pickup", "deliver"}
# orders that keep a vehicle or the people near it safe rather than move a parcel
SAFETY_KINDS = {"return_to_hub", "land_now", "hold", "abort", "rtl"}
# intent states an order passes on its way out (the parcel is in service)
GOING = {"auto_approved", "approved", "dispatched", "queued"}
TERMINAL = {"done", "failed", "rejected", "expired", "voided", "aborted"}
# a run with less than this of orders reports totals, never figures per hour (METRICS.md 1)
SHORT_RUN_S = 3600.0
SHORT_RUN_NOTE = ("a run with less than an hour of orders: its dollars and counts are totals for the run, never "
                  "extrapolated to an hour")

READY_RE = re.compile(r"parcel (\S+) ready at (\S+): to (\S+) \(([\d.]+) kg, priority (\d)\)")


@dataclass
class Job:
    parcel: str
    cls: str
    priority: int | None
    frm: str | None
    to: str | None
    mass_kg: float | None
    distance_km: float | None
    price: float
    ordered_s: float
    due_s: float
    decay: list[list[float]]
    late_is_harm: bool
    synthetic: bool = False
    mode: str = "last_mile"
    # its commitment, by value from the `job` event (prices 2026-12-05 on; None before)
    commitment: dict[str, Any] | None = None


@dataclass
class Round:
    """One time an order waited for the person: from its `approval.requested` to its answer. An
    order that comes back to the inbox (rules 5: a queued approval that ran out, a link lost to
    every vehicle) has a round each time."""
    requested_s: float
    expires_s: float | None
    decision: str | None = None          # approve | reject | expired | went_on | voided | withdrawn
    decision_s: float | None = None
    decided_by: str | None = None
    note: str | None = None


@dataclass
class Intent:
    id: int
    kind: str
    source_kind: str | None
    source_id: str | None
    uids: list[str]
    parcel: str | None
    created_s: float
    states: list[tuple[float, str, str, str, int]] = field(default_factory=list)   # (t, transition, to, reason, seq)
    submit_held: list[str] = field(default_factory=list)
    submit_failed: list[str] = field(default_factory=list)
    risk_class: str | None = None
    tier: str | None = None
    rule: str | None = None
    cell: str | None = None
    requested_s: float | None = None
    expires_s: float | None = None
    decision: str | None = None          # approve | reject | expired | went_on | voided | withdrawn
    decision_s: float | None = None
    decided_by: str | None = None
    note: str | None = None
    dispatched_s: float | None = None
    final: str | None = None
    final_s: float | None = None
    final_reason: str | None = None
    # the parcel aboard its vehicle when the order was made (a return, a hold)
    aboard: str | None = None
    rounds: list[Round] = field(default_factory=list)
    # what its card says (the reading proxy, METRICS.md 3.4): the proposer's words, the order's
    # parameters, the submit checks that did not pass (sentence and facts), the policy's reason
    rationale: str | None = None
    params: dict[str, Any] = field(default_factory=dict)
    held_results: list[dict[str, Any]] = field(default_factory=list)
    policy_reason: str | None = None
    # the codes that failed its latest re-check (approval, dequeue, dispatch): why a void at a
    # re-check happened (METRICS.md section 2.7)
    recheck_failed: list[str] = field(default_factory=list)


@dataclass
class TriageRound:
    """One time the bridge routed an Inbox item while the watch officer was on watch (rules 7):
    from its `triage.routed` to the officer's verdict, its release untriaged, or its closing. The
    bridge keys items `intent:<id>` and `alert:<id>`; an id that appears again later is a new
    round, as a held order that comes back to the inbox is a new item."""
    item: str
    cls: str                       # held | alert (the routing's input class)
    kind: str | None
    routed_s: float
    route: str                     # officer | person
    why: str | None = None         # a straight-to-the-person route's reason
    deadline_s: float | None = None
    end: str | None = None         # handled | escalated | turned_down | released | closed | None (held at the end)
    end_s: float | None = None
    release_why: str | None = None     # deadline | officer_absent
    closed_why: str | None = None
    by: str | None = None
    note: str | None = None
    recommendation: str | None = None
    intents: list[int] = field(default_factory=list)
    uid: str | None = None
    item_key: str | None = None    # the measures' item it was matched to (None: an alert with no issue record)
    # rules 28 (OFFICER_ADVISES_SINCE): routed to the person at once with `advise`, the officer's
    # advice to follow (an escalation on it): when it came and its line; never a delay to the person
    advise: bool = False
    advice_s: float | None = None
    advice: str | None = None


@dataclass
class Item:
    """One thing that reached (or was meant for) the person: a held order or an issue alert."""
    key: str
    cls: str                       # held | alert
    kind: str
    codes: list[str]
    risk_class: str | None
    t_s: float                     # when it appeared
    reached_s: float | None        # when the person could see it (None: never, the officer settled it)
    deadline_s: float | None = None
    outcome: str | None = None     # held: approve | reject | expired | went_on | voided | withdrawn | open
    outcome_s: float | None = None
    by: str | None = None
    parcel: str | None = None
    uids: list[str] = field(default_factory=list)
    intent: int | None = None
    cell: str | None = None
    source: str | None = None
    # rules 7: bypassed (routed straight to the person) | handled | escalated | turned_down |
    # released | closed | held (with the officer at the end); None: not routed
    officer: str | None = None
    round: int = 1                 # which time this order (or alert) waited for the person
    tri: TriageRound | None = None
    severity: str | None = None    # an alert's (measure-12, from its `alert` record)
    # rules 28: why it cleared (its `cleared` record's `why`; `changed: ...` when its severity
    # changed and it was shown afresh as a new round)
    cleared_why: str | None = None


@dataclass
class ParcelRec:
    id: str
    events: list[dict[str, Any]] = field(default_factory=list)   # {t, kind, state, uid, data, detail}
    ready_s: float | None = None
    final: str | None = None
    delivered_s: float | None = None
    failed_s: float | None = None
    failure: dict[str, Any] | None = None
    # rules 21: when it failed as lost with the vehicle it was aboard (the bridge may fail it again
    # later, retried on a vehicle that is down: the first failure says it was lost)
    lost_with_s: float | None = None
    intents: list[int] = field(default_factory=list)
    vehicles: set[str] = field(default_factory=set)
    ready_detail: dict[str, Any] | None = None


@dataclass
class Model:
    t0_ms: int | None
    end_s: float
    run_event: dict[str, Any] | None
    run_started: dict[str, Any] | None
    jobs: dict[str, Job]
    parcels: dict[str, ParcelRec]
    intents: dict[int, Intent]
    items: list[Item]
    issues: list[dict[str, Any]]
    op_failures: list[dict[str, Any]]
    failsafes: list[dict[str, Any]]
    plays: list[dict[str, Any]]
    triage: list[dict[str, Any]]
    nodes: list[dict[str, Any]]
    vehicle_platform: dict[str, str]
    waits: list[dict[str, Any]]
    officer_seen: bool = False
    triage_rounds: list[TriageRound] = field(default_factory=list)
    # triage records with no round open for their item (none in a well-formed log)
    triage_orphans: list[dict[str, Any]] = field(default_factory=list)
    # alerts the log knows only from their routing (derived from vehicle state, no issue record)
    triage_alerts: list[Item] = field(default_factory=list)
    # the officer coming on and going off watch: (t, on)
    watch: list[tuple[float, bool]] = field(default_factory=list)
    # the console's display events (`operator.view`): t, operator, intent, event, action, open_ms
    views: list[dict[str, Any]] = field(default_factory=list)
    # rules 17's arrival holds (`hold` delivery events): t, uid, parcel, data (phase start | priority | end;
    # rules 18: divert | no_divert)
    holds: list[dict[str, Any]] = field(default_factory=list)
    # rules 18's releases (`release` delivery events): t, data (phase start | end, hub, why)
    releases: list[dict[str, Any]] = field(default_factory=list)
    # the order window and the drain (run.json `orders_until_s`, `drain_s`; eval/headless/run.py):
    # None for a run from before the drain, which is scored to its end only
    orders_until_s: float | None = None
    drain_s: float | None = None
    # rules 21's vehicles that came down (`down` delivery events): t, uid, parcel, how, at
    downs: list[dict[str, Any]] = field(default_factory=list)
    # the injected faults (`disruption` delivery events): t, uid, parcel, data
    disruptions: list[dict[str, Any]] = field(default_factory=list)
    # plays the officer recommended (`agent.action` play.recommended): t, by, incident, hub, kind
    play_recs: list[dict[str, Any]] = field(default_factory=list)
    # measure-12: the `alert` delivery events every arm writes (controls.rs `log_alerts`): t,
    # phase (raised | cleared), id, kind, severity, decision, uid
    alerts: list[dict[str, Any]] = field(default_factory=list)
    # measure-12: orders declined at intake (decision rules 25): t, parcel, reason, would_be
    declined: list[dict[str, Any]] = field(default_factory=list)
    # measure-12: each uid's home hub and what it shares with others (release, airframe batch,
    # pack batch), from the bridge's fleet file in the run's `work/` (absent: none known)
    fleet_meta: dict[str, dict[str, Any]] = field(default_factory=dict)
    # measure-12: each acknowledgement of an alert the bridge logged (`operator.action` of action
    # `alert.ack`, in every run, a live one too): t, alert key (`alert:<id>`), operator, and
    # (measure-15) the note typed with it
    alert_acks: list[dict[str, Any]] = field(default_factory=list)
    # measure-13 (rules 28 STAND_DOWN_SCOPE_SINCE): a stood-down vehicle's inspection by its hub's
    # crew (`inspection` delivery events): t, uid, phase (started | done), play, hub, inspect_s
    inspections: list[dict[str, Any]] = field(default_factory=list)
    # measure-14: each hub's charged packs as the bridge logged them (`hub` delivery events): t, hub, packs
    hub_packs: list[dict[str, Any]] = field(default_factory=list)
    # measure-13: each control a person (or the script) took from an alert's card (`operator.action`
    # of action `alert.<control>`, not `alert.ack`): t, alert id, kind, control, the play it made
    alert_controls: list[dict[str, Any]] = field(default_factory=list)

    @property
    def drained(self) -> bool:
        """Whether the run took orders to `orders_until_s` and then drained (METRICS.md 2.9)."""
        return self.orders_until_s is not None and (self.drain_s or 0.0) > 0.0

    @property
    def rate_s(self) -> float:
        """The seconds a per-hour figure is over: the order window of a drained run (the drain
        finishes the window's orders, so its work is the window's), else the run (METRICS.md 1)."""
        return float(self.orders_until_s) if self.drained else self.end_s

    @property
    def short(self) -> bool:
        """A run with less than an hour of orders: its figures are totals, never per hour
        (METRICS.md section 1)."""
        return self.rate_s < SHORT_RUN_S - 1e-6

    def per_hour(self, x: float | int | None, digits: int | None = 2) -> float | None:
        """`x` an hour of the run's orders (`rate_s`); None for a short run or no `x`."""
        if x is None or self.short or self.rate_s <= 0:
            return None
        v = float(x) / (self.rate_s / 3600.0)
        return v if digits is None else round(v, digits)

    @property
    def order_hours(self) -> float | None:
        """measure-12: the one hour denominator of value, cost and margin "an hour": the hours of
        the order window (`rate_s`; the drain finishes the window's orders), None for a short run."""
        return None if self.short or self.rate_s <= 0 else self.rate_s / 3600.0

    def paid_operator_hours(self, run: dict[str, Any]) -> float:
        """measure-12: the hours the rostered operators are paid for: every hour of the run, the
        drain included, in every arm (a silent arm's person is on the roster and paid whether or
        not they answer): `rostered_operators(run)` x `end_s` / 3600."""
        return rostered_operators(run) * self.end_s / 3600.0


def _t(rec: dict[str, Any], t0: int) -> float:
    return (int(rec.get("t", t0)) - t0) / 1000.0


def build(rd: RunDir) -> Model:
    recs = rd.audit.records
    run_event = next((r for r in recs if r.get("type") == "delivery.event" and r.get("kind") == "run"), None)
    run_started = next((r for r in recs if r.get("type") == "run.started"), None)
    t0 = None
    for r in (run_event, run_started, recs[0] if recs else None):
        if r is not None and r.get("t") is not None:
            t0 = int(r["t"])
            break
    t0 = t0 if t0 is not None else 0

    jobs: dict[str, Job] = {}
    parcels: dict[str, ParcelRec] = {}
    intents: dict[int, Intent] = {}
    issues: list[dict[str, Any]] = []
    op_failures: list[dict[str, Any]] = []
    failsafes: list[dict[str, Any]] = []
    plays: list[dict[str, Any]] = []
    triage: list[dict[str, Any]] = []
    nodes: list[dict[str, Any]] = []
    waits: list[dict[str, Any]] = []
    views: list[dict[str, Any]] = []
    holds: list[dict[str, Any]] = []
    releases: list[dict[str, Any]] = []
    downs: list[dict[str, Any]] = []
    disruptions: list[dict[str, Any]] = []
    play_recs: list[dict[str, Any]] = []
    alerts: list[dict[str, Any]] = []
    declined: list[dict[str, Any]] = []
    alert_acks: list[dict[str, Any]] = []
    inspections: list[dict[str, Any]] = []
    hub_packs: list[dict[str, Any]] = []
    alert_controls: list[dict[str, Any]] = []
    watch: list[tuple[float, bool]] = []
    platform: dict[str, str] = {}
    aboard: dict[str, str] = {}      # uid -> parcel aboard now
    officer_seen = False
    last_t = 0.0

    def parcel(pid: str) -> ParcelRec:
        if pid not in parcels:
            parcels[pid] = ParcelRec(id=pid)
        return parcels[pid]

    for r in recs:
        typ = r.get("type")
        t = _t(r, t0)
        last_t = max(last_t, t)
        if typ == "delivery.event":
            kind = r.get("kind")
            data = r.get("data") if isinstance(r.get("data"), dict) else {}
            pid = r.get("parcel")
            uid = None if r.get("uid") is None else str(r.get("uid"))
            if kind == "job" and pid:
                jobs[pid] = Job(
                    parcel=pid, cls=str(data.get("class") or "standard"), priority=data.get("priority"),
                    frm=data.get("from"), to=data.get("to"), mass_kg=data.get("mass_kg"),
                    distance_km=data.get("distance_km"), price=float(data.get("price_usd") or 0.0),
                    ordered_s=float(data.get("ordered_s", t)), due_s=float(data.get("due_s", t)),
                    decay=list(data.get("decay") or [[0, 1.0]]), late_is_harm=bool(data.get("late_is_harm")),
                    synthetic=bool(data.get("synthetic")), mode=str(data.get("mode") or "last_mile"),
                    commitment=data.get("commitment") if isinstance(data.get("commitment"), dict) else None)
            elif kind == "alert":
                # measure-12: the raise and clear of every alert, in every arm
                # rules 28: a clear says why, and a change of kind or severity on a subject is its
                # own record (phase `changed`, with what it was)
                alerts.append({"t": t, "phase": data.get("phase"), "id": data.get("id"), "kind": data.get("kind"),
                               "severity": data.get("severity"), "decision": bool(data.get("decision")),
                               "uid": uid, "why": data.get("why"), "from_kind": data.get("from_kind"),
                               "from_severity": data.get("from_severity"),
                               # measure-15: what it said (a conflict names the other vehicle)
                               "detail": str(r.get("detail") or "")[:2000]})
            elif kind == "parcel" and pid and data.get("state") == "declined":
                # measure-12: an order declined at intake, with the job it would have been
                would = data.get("would_be") if isinstance(data.get("would_be"), dict) else {}
                declined.append({"t": t, "parcel": pid, "reason": str(data.get("reason") or "unknown"),
                                 "from": data.get("from"), "would_be": would})
            elif kind == "parcel" and pid:
                p = parcel(pid)
                state = data.get("state")
                p.events.append({"t": t, "seq": int(r.get("seq") or 0), "kind": "parcel", "state": state, "uid": uid,
                                 "data": data, "detail": r.get("detail", "")})
                if uid:
                    p.vehicles.add(uid)
                if state == "ready" and p.ready_s is None:
                    p.ready_s = t
                    m = READY_RE.search(r.get("detail") or "")
                    if m:
                        p.ready_detail = {"from": m.group(2), "to": m.group(3), "mass_kg": float(m.group(4)),
                                          "priority": int(m.group(5))}
                if state == "loaded" and uid:
                    aboard[uid] = pid
                    if p.ready_s is None:      # aboard at the start
                        p.ready_s = t
                elif state in ("delivered", "failed", "ready") and uid and aboard.get(uid) == pid:
                    aboard.pop(uid, None)
                if state == "delivered" and p.delivered_s is None:
                    p.delivered_s = t
                if state == "failed":
                    p.failed_s = t
                    p.failure = data.get("reason") if isinstance(data.get("reason"), dict) else {"detail": r.get("detail")}
                    if p.lost_with_s is None and "lost with" in str(r.get("detail") or ""):
                        p.lost_with_s = t
                if state in ("delivered", "failed", "ready", "loaded"):
                    p.final = state
            elif kind == "issue":
                if data.get("cleared"):
                    continue
                issues.append({"t": t, "kind": data.get("kind"), "id": data.get("id"), "uid": uid,
                               "parcel": _issue_parcel(data), "detail": r.get("detail", "")})
            elif kind == "hold" and uid:
                holds.append({"t": t, "uid": uid, "parcel": pid, "data": data, "detail": r.get("detail", "")})
            elif kind == "release":
                releases.append({"t": t, "data": data, "detail": r.get("detail", "")})
            elif kind == "down" and uid:
                # rules 21: a vehicle that came down (its parcel, if any, fails with it)
                downs.append({"t": t, "uid": uid, "parcel": pid or data.get("parcel"), "how": data.get("how"),
                              "at": data.get("at"), "data": data})
            elif kind == "disruption":
                disruptions.append({"t": t, "uid": uid or (None if data.get("uid") is None else str(data.get("uid"))),
                                    "parcel": pid or data.get("parcel"), "data": data})
            elif kind == "hub" and data.get("hub") and isinstance(data.get("packs"), (int, float)):
                hub_packs.append({"t": t, "hub": str(data["hub"]), "packs": int(data["packs"])})
            elif kind == "inspection":
                inspections.append({"t": t, "uid": uid, "phase": data.get("phase"), "play": data.get("play"),
                                    "hub": data.get("hub"), "inspect_s": data.get("inspect_s")})
            elif kind in ("wait", "look", "withdrawn", "recalled", "retry", "transfer") and pid:
                p = parcel(pid)
                p.events.append({"t": t, "seq": int(r.get("seq") or 0), "kind": kind, "state": None, "uid": uid,
                                 "data": data, "detail": r.get("detail", "")})
                if kind == "wait":
                    waits.append({"t": t, "uid": uid, "parcel": pid, "codes": list(data.get("codes") or []),
                                  "order": data.get("order"), "sequenced": bool(data.get("sequenced"))})
            elif kind == "wait" and uid:
                # a vehicle's wait with no parcel aboard (an empty return)
                waits.append({"t": t, "uid": uid, "parcel": None, "codes": list(data.get("codes") or []),
                              "order": data.get("order"), "sequenced": bool(data.get("sequenced"))})
        elif typ == "intent.created":
            spec = r.get("intent") or {}
            src = spec.get("source") or {}
            params = spec.get("params") or {}
            uids = [str(u) for u in spec.get("uids") or []]
            it = Intent(id=int(spec.get("id")), kind=str(spec.get("kind")), source_kind=src.get("kind"),
                        source_id=src.get("id"), uids=uids, parcel=params.get("parcel"), created_s=t,
                        rationale=spec.get("rationale") if isinstance(spec.get("rationale"), str) else None,
                        params=params if isinstance(params, dict) else {})
            if it.parcel is None and uids and uids[0] in aboard:
                it.aboard = aboard[uids[0]]
            intents[it.id] = it
            if it.parcel:
                parcel(it.parcel).intents.append(it.id)
        elif typ == "check.result":
            it = intents.get(r.get("intent"))
            if it is None:
                continue
            if r.get("phase") == "submit":
                it.submit_held = _codes(r, ("hold", "unverified"))
                it.submit_failed = _codes(r, ("fail",))
                it.held_results = [c for c in r.get("results") or [] if c.get("outcome") != "pass"]
                risk = r.get("risk") or {}
                it.risk_class = risk.get("class") if isinstance(risk, dict) else None
            else:
                failed = _codes(r, ("fail",))
                if failed:
                    it.recheck_failed = failed
        elif typ == "policy.decision":
            it = intents.get(r.get("intent"))
            if it is not None:
                d = r.get("decision") or {}
                it.tier = d.get("tier")
                it.rule = d.get("rule")
                it.policy_reason = d.get("reason") if isinstance(d.get("reason"), str) else None
                m = d.get("matrix")
                if isinstance(m, dict):
                    it.cell = m.get("cell")
        elif typ == "approval.requested":
            it = intents.get(r.get("intent"))
            if it is not None:
                if it.requested_s is None:
                    it.requested_s = t
                it.expires_s = (int(r.get("expires_t")) - t0) / 1000.0 if r.get("expires_t") else None
                it.rounds.append(Round(requested_s=t, expires_s=it.expires_s))
        elif typ == "approval.granted":
            _decide(intents.get(r.get("intent")), "approve", t, r.get("by"), r.get("note"))
        elif typ == "approval.at_submission":
            _decide(intents.get(r.get("intent")), "approve_at_submission", t, r.get("by"), None)
        elif typ == "approval.rejected":
            _decide(intents.get(r.get("intent")), "reject", t, r.get("by"), r.get("note"))
        elif typ == "approval.expired":
            _decide(intents.get(r.get("intent")), "expired", t, None, None)
        elif typ == "approval.went_on":
            _decide(intents.get(r.get("intent")), "went_on", t, None, None)
        elif typ == "intent.state":
            it = intents.get(r.get("intent"))
            if it is None:
                continue
            to = str(r.get("to"))
            it.states.append((t, str(r.get("transition")), to, str(r.get("reason") or ""), int(r.get("seq") or 0)))
            if to == "dispatched" and it.dispatched_s is None:
                it.dispatched_s = t
            if to in TERMINAL:
                it.final, it.final_s, it.final_reason = to, t, str(r.get("reason") or "")
                if it.rounds and it.rounds[-1].decision is None and to == "voided":
                    # withdrawn by its proposer, or voided by a re-check (at approval, at its deadline)
                    why = str(r.get("reason") or "")
                    _decide(it, "withdrawn" if "withdraw" in why else "voided", t, None, None)
        elif typ == "op.state":
            if r.get("state") == "failed":
                det = str(r.get("detail") or "")
                kind = ("ack_timeout" if det.startswith("no ACK") else
                        "left_task" if det.startswith("vehicle left the task") else "task_failed")
                op_failures.append({"t": t, "kind": kind, "uid": str(r.get("uid")), "intent": r.get("intent"),
                                    "detail": det[:200]})
        elif typ == "vehicle.event":
            if r.get("kind") == "failsafe":
                failsafes.append({"t": t, "uid": str(r.get("uid")), "text": str(r.get("text") or "")[:200]})
        elif typ in ("play.adopted", "play.ended", "play.released"):
            # rules 28: `play.released`, a vehicle inspected and let go from a stand-down
            plays.append({"t": t, "type": typ, **{k: v for k, v in r.items() if k not in ("seq", "t", "type")}})
        elif typ == "agent.action" and r.get("action") == "play.recommended":
            try:
                d = json.loads(r.get("detail") or "{}")
            except (TypeError, ValueError):
                d = {}
            d = d if isinstance(d, dict) else {}
            play_recs.append({"t": t, "by": str(r.get("agent") or d.get("by") or ""), "incident": d.get("incident"),
                              "hub": d.get("hub"), "kind": d.get("kind")})
        elif typ and typ.startswith("triage."):
            officer_seen = True
            triage.append({"t": t, "type": typ, **{k: v for k, v in r.items() if k not in ("seq", "t", "type")}})
            if typ == "triage.watch":
                watch.append((t, bool(r.get("on"))))
        elif typ == "operator.view":
            v = r.get("view") if isinstance(r.get("view"), dict) else {}
            if isinstance(r.get("intent"), int):
                views.append({"t": t, "operator": None if r.get("operator") is None else str(r.get("operator")),
                              "intent": int(r["intent"]), "event": v.get("event"), "action": v.get("action"),
                              "open_ms": v.get("open_ms")})
        elif typ == "operator.action" and r.get("action") == "alert.ack":
            try:
                d = json.loads(r.get("detail") or "{}")
            except (TypeError, ValueError):
                d = {}
            if isinstance(d, dict) and d.get("alert") is not None:
                # measure-15: the ack's note, when the person typed one (an explicit decision to leave
                # the alert, with its reason: METRICS.md 3.10)
                note = d.get("note") if isinstance(d.get("note"), str) and d.get("note").strip() else None
                alert_acks.append({"t": t, "key": f"alert:{d['alert']}", "operator": r.get("operator"), "note": note})
        elif typ == "operator.action" and str(r.get("action") or "").startswith("alert."):
            try:
                d = json.loads(r.get("detail") or "{}")
            except (TypeError, ValueError):
                d = {}
            if isinstance(d, dict) and d.get("alert") is not None:
                did = d.get("did") if isinstance(d.get("did"), dict) else {}
                alert_controls.append({"t": t, "alert": str(d["alert"]), "kind": d.get("kind"),
                                       "control": d.get("control"), "operator": r.get("operator"),
                                       "play": None if did.get("play") is None else str(did.get("play"))})
        elif typ in ("node.presumed", "node.lost", "node.loss_revoked", "node.presumption_cleared"):
            nodes.append({"t": t, "type": typ, "uid": str(r.get("uid"))})

    # each vehicle's platform: the fleet file beside the log, else the truth samples
    for uid, v in (rd.fleet or {}).items():
        if isinstance(v, dict) and v.get("platform"):
            platform[str(uid)] = str(v["platform"])
    for s in rd.truth[:1]:
        for v in s.get("ours") or []:
            if v.get("platform") and str(v.get("uid")) not in platform:
                platform[str(v["uid"])] = str(v["platform"])

    # where the run stopped: run.json's end_s, else the last sample or record
    last_truth = 0.0
    if rd.truth:
        s = rd.truth[-1]
        last_truth = float(s["wall"] - t0 / 1000.0) if s.get("wall") is not None else float(s.get("t") or 0.0)
    end_s = float(rd.run.get("end_s") or 0.0) or max(last_t, last_truth)
    # measure-13: a run stopped early says where it ended (run.json `ended_s`, the last instant
    # reached; eval/headless/run.py): its jobs are judged at that instant, not at the stated end,
    # so a job due between the two is carried, never open past due (the run is also flagged invalid)
    ended = rd.run.get("ended_s")
    if isinstance(ended, (int, float)) and not isinstance(ended, bool) and 0.0 < float(ended) < end_s:
        end_s = float(ended)

    rounds, orphans = triage_rounds(triage, t0)
    items, triage_alerts = _items(intents, issues, rounds)
    num = lambda x: float(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else None  # noqa: E731
    meta: dict[str, dict[str, Any]] = {}
    for v in getattr(rd, "bridge_fleet", None) or []:
        if isinstance(v, dict) and v.get("uid") is not None:
            meta[str(v["uid"])] = {k: v.get(k) for k in ("home_hub", "release", "airframe_batch", "batch", "pack_batch",
                                                          "platform") if v.get(k) is not None}
    return Model(t0_ms=t0, end_s=end_s, run_event=run_event, run_started=run_started, jobs=jobs, parcels=parcels,
                 intents=intents, items=items, issues=issues, op_failures=op_failures, failsafes=failsafes,
                 plays=plays, triage=triage, nodes=nodes, vehicle_platform=platform, waits=waits,
                 officer_seen=officer_seen, triage_rounds=rounds, triage_orphans=orphans,
                 triage_alerts=triage_alerts, watch=watch, views=views, holds=holds, releases=releases,
                 orders_until_s=num(rd.run.get("orders_until_s")), drain_s=num(rd.run.get("drain_s")),
                 downs=downs, disruptions=disruptions, play_recs=play_recs, alerts=alerts, declined=declined,
                 fleet_meta=meta, alert_acks=alert_acks, inspections=inspections, alert_controls=alert_controls,
                 hub_packs=hub_packs)


def play_answered(m: Model, play: Any) -> dict[str, Any]:
    """measure-13: what a play answered: the alert whose card made it (`operator.action` alert.<control>
    with `did.play`), that alert's vehicle, and the strike that put the vehicle in it: the latest
    `disruption` strike on that vehicle at or before the alert was raised whose effect was still in
    force (a passing one, such as a link loss with a `duration_s` over by the raise, is skipped).
    Its hazard's `compress` (1 for a placed fault, a strike with no hazard, or a play made other than
    from a card). The play's response is then charged at the hazard's real rate (METRICS.md 8.6)."""
    out: dict[str, Any] = {"alert": None, "uid": None, "hazard": None, "type": None, "source": None, "compress": 1.0}
    ctl = next((c for c in m.alert_controls if c.get("play") is not None and str(c["play"]) == str(play)), None)
    if ctl is None:
        return out
    out["alert"] = ctl["alert"]
    raised = [a for a in m.alerts if a.get("id") == ctl["alert"] and a.get("phase") == "raised" and a["t"] <= ctl["t"] + 1e-6]
    if not raised or raised[-1].get("uid") is None:
        return out
    uid, t_raise = str(raised[-1]["uid"]), raised[-1]["t"]
    out["uid"] = uid
    got = None
    for d in sorted(m.disruptions, key=lambda x: x["t"]):
        data = d.get("data") or {}
        if d.get("uid") != uid or data.get("phase") != "strike" or d["t"] > t_raise + 1.0:
            continue
        dur = data.get("duration_s")
        if isinstance(dur, (int, float)) and d["t"] + float(dur) < t_raise - 1.0:
            continue
        got = data
    if got is None:
        return out
    hz = got.get("hazard") if isinstance(got.get("hazard"), dict) else {}
    comp = hz.get("compress")
    out.update({"hazard": got.get("id"), "type": got.get("type"), "source": got.get("source"),
                "compress": float(comp) if isinstance(comp, (int, float)) and comp >= 1.0 and got.get("source") != "placed"
                else 1.0})
    return out


def rostered_operators(run: dict[str, Any]) -> float:
    """measure-12: the people on the roster, paid whether or not they answer: run.json `operators`
    when it is a positive number, else 1 (a silent arm writes 0: nobody answers, but the
    operation still pays the person on duty; a run.json with none assumes one)."""
    v = run.get("operators")
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0:
        return 1.0
    return float(v)


def operators_of(run: dict[str, Any]) -> tuple[float, str | None]:
    """People-equivalents on duty (run.json `operators`) and a note when it is not a positive
    number: absent, 1 is assumed; 0 (a silent arm with nobody on duty), every per-operator-hour
    measure is null."""
    v = run.get("operators")
    if isinstance(v, bool) or not isinstance(v, (int, float)) or v < 0:
        return 1, "run.json gives no `operators`: 1 assumed"
    if v == 0:
        return 0, "run.json says no operator was on duty (`operators` 0): per-operator-hour measures are null"
    return v, None


def _issue_parcel(data: dict[str, Any]) -> str | None:
    """The parcel an alert is about, from its id: `delivery:<parcel>`, from rules 28 also with its
    kind in front (`<kind>@delivery:<parcel>`), and a parcel at risk (`at_risk:<parcel>`)."""
    i = str(data.get("id") or "")
    if "@" in i:
        i = i.split("@", 1)[1]
    for pre in ("delivery:", "at_risk:"):
        if i.startswith(pre):
            return i[len(pre):] or None
    return None


def _codes(rec: dict[str, Any], outcomes: tuple[str, ...]) -> list[str]:
    out: list[str] = []
    for c in rec.get("results") or []:
        if c.get("outcome") in outcomes:
            for code in c.get("codes") or [f"{c.get('rule')}:{c.get('outcome')}"]:
                if code not in out:
                    out.append(code)
    return out


def _decide(it: Intent | None, action: str, t: float, by: Any, note: Any) -> None:
    """The answer to the order's current round (the first answer of a round counts); the
    intent's own `decision` is its latest round's, the one its final state followed."""
    if it is None:
        return
    by_s = None if by is None else str(by)
    note_s = None if note is None else str(note)
    if it.rounds:
        r = it.rounds[-1]
        if r.decision is not None:
            return
        r.decision, r.decision_s, r.decided_by, r.note = action, t, by_s, note_s
    elif it.decision is not None:
        return
    it.decision, it.decision_s, it.decided_by, it.note = action, t, by_s, note_s


def round_key(intent_id: int, k: int) -> str:
    """An item's key: `intent:<id>` for an order's first round, `intent:<id>#<n>` for its n-th."""
    return f"intent:{intent_id}" if k <= 1 else f"intent:{intent_id}#{k}"


def keyed_decisions(m: "Model", decisions: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """decisions.jsonl with each action on an order's later round keyed to that round's item
    (`intent:<id>#<n>`): the arm names the order, and the round is the one that was waiting when
    the action was taken. The arm's own key is kept as `item_as_logged`."""
    out = []
    for d in decisions:
        key = str(d.get("item") or "")
        it = None
        if key.startswith("intent:"):
            try:
                it = m.intents.get(int(key.split(":", 1)[1].split("#", 1)[0]))
            except ValueError:
                it = None
        if it is None or len(it.rounds) < 2 or not isinstance(d.get("t_s"), (int, float)):
            out.append(d)
            continue
        k = 1
        for n, r in enumerate(it.rounds, start=1):
            if float(d["t_s"]) + 1e-6 >= r.requested_s:
                k = n
        out.append({**d, "item": round_key(it.id, k), "item_as_logged": key})
    return out


def triage_rounds(triage: list[dict[str, Any]], t0: int) -> tuple[list[TriageRound], list[dict[str, Any]]]:
    """The triage records as rounds, in log order: each `triage.routed` opens one for its item,
    and the first verdict, release or closing after it closes it. A record with no round open for
    its item is an orphan (none in a well-formed log)."""
    rounds: list[TriageRound] = []
    open_: dict[str, TriageRound] = {}
    # rules 28: items the person has at once whose advice the officer may still give
    advise_open: dict[str, TriageRound] = {}
    orphans: list[dict[str, Any]] = []
    for e in triage:
        key = e.get("item")
        typ = e["type"]
        if not key or typ == "triage.watch":
            continue
        if typ == "triage.routed":
            inp = e.get("input") if isinstance(e.get("input"), dict) else {}
            route = e.get("route") if isinstance(e.get("route"), dict) else {"route": e.get("route")}
            dl = route.get("deadline_t")
            about = e.get("about") if isinstance(e.get("about"), dict) else {}
            prev = open_.get(key)
            if prev is not None and prev.route == "officer":
                # routed again with the last round still open: that round ends unanswered here
                orphans.append({"t_s": e["t"], "type": "triage.routed (round still open)", "item": key})
            cls = str(inp.get("class") or ("held" if str(key).startswith("intent:") else "alert"))
            r = TriageRound(item=str(key), cls=cls, kind=inp.get("kind"), routed_s=e["t"],
                            route=str(route.get("route") or "officer"), why=route.get("why"),
                            deadline_s=(int(dl) - t0) / 1000.0 if isinstance(dl, (int, float)) else None,
                            uid=None if about.get("uid") is None else str(about.get("uid")),
                            advise=bool(route.get("advise")) and str(route.get("route") or "officer") != "officer")
            rounds.append(r)
            advise_open.pop(key, None)
            if r.route == "officer":
                open_[key] = r
            else:
                open_.pop(key, None)
                if r.advise:
                    advise_open[key] = r
            continue
        r = open_.pop(key, None)
        if r is None:
            a = advise_open.get(key) if typ == "triage.verdict" else None
            if a is not None:
                # rules 28: the officer's advice on an item the person already has (the only verdict
                # it may give there): the first one counts; the round stays the person's
                advise_open.pop(key, None)
                a.advice_s = e["t"]
                a.by = None if e.get("by") is None else str(e.get("by"))
                a.note = e.get("note") if isinstance(e.get("note"), str) else None
                a.advice = e.get("recommendation") if isinstance(e.get("recommendation"), str) else None
                continue
            orphans.append({"t_s": e["t"], "type": typ, "item": key})
            continue
        r.end_s = e["t"]
        if typ == "triage.verdict":
            r.end = str(e.get("verdict"))
            r.by = None if e.get("by") is None else str(e.get("by"))
            r.note = e.get("note") if isinstance(e.get("note"), str) else None
            r.recommendation = e.get("recommendation") if isinstance(e.get("recommendation"), str) else None
            r.intents = [int(x) for x in e.get("intents") or [] if isinstance(x, int)]
        elif typ == "triage.released":
            r.end, r.release_why = "released", str(e.get("why"))
        elif typ == "triage.closed":
            r.end, r.closed_why = "closed", str(e.get("why"))
    return rounds, orphans


def _match(starts: list[float], rounds: list[TriageRound]) -> tuple[dict[int, TriageRound], list[TriageRound]]:
    """Each triage round to the item round it routed: the latest one that started at or before the
    routing and has no triage round yet. The rest are unmatched."""
    got: dict[int, TriageRound] = {}
    left: list[TriageRound] = []
    for r in sorted(rounds, key=lambda x: x.routed_s):
        k = None
        for n, s in enumerate(starts):
            if s <= r.routed_s + 1e-3:
                k = n
        if k is None or k in got:
            left.append(r)
        else:
            got[k] = r
    return got, left


def reach(tri: TriageRound | None, t: float) -> tuple[float | None, str | None]:
    """When an item that appeared at `t` reached the person, and what the officer did with it: an
    item routed to the officer reaches the person at its escalation or its release, never when the
    officer settles it (handled, turned down) or it closes first; one routed straight to the person
    (bypassed), or never routed, reaches at once."""
    if tri is None:
        return t, None
    if tri.route != "officer":
        return t, "bypassed"
    if tri.end in ("escalated", "released"):
        return max(tri.end_s if tri.end_s is not None else t, t), tri.end
    if tri.end in ("handled", "turned_down", "closed"):
        return None, tri.end
    return None, "held"


def alert_items(m: "Model") -> list[Item] | None:
    """measure-12: the alerts as items, from the `alert` records every arm writes (raised and
    cleared, controls.rs `log_alerts`), so the person alone and the person with an officer have the
    same set: one item per raise (`alert:<id>`, its later raises `alert:<id>#<n>`), each matched to
    the triage round that routed it (none without an officer: it reached the person at once), its
    `outcome_s` the clear that ended it (None: open at the end). None for a log with no `alert`
    records (before they were written): the caller keeps the issue-based items."""
    if not m.alerts:
        return None
    by_key: dict[str, list[TriageRound]] = {}
    for r in m.triage_rounds:
        if r.cls == "alert":
            by_key.setdefault(r.item, []).append(r)
    raised: dict[str, list[dict[str, Any]]] = {}
    # the log order (a `changed` record comes before the raise and the clear of the same tick)
    for a in sorted(m.alerts, key=lambda a: a["t"]):
        key = f"alert:{a.get('id')}"
        if a.get("phase") == "raised":
            raised.setdefault(key, []).append({**a, "cleared_s": None, "cleared_why": None})
        elif a.get("phase") == "cleared" and raised.get(key) and raised[key][-1]["cleared_s"] is None:
            raised[key][-1]["cleared_s"] = a["t"]
            raised[key][-1]["cleared_why"] = a.get("why")
        elif (a.get("phase") == "changed" and raised.get(key) and raised[key][-1]["cleared_s"] is None
              and a.get("from_kind") == a.get("kind") and a.get("from_severity") != a.get("severity")):
            # rules 28 (TRIAGE_ROUNDS_SINCE): its severity changed under the same id; the bridge closes
            # its round and shows it afresh, so it is a new round of the item (a change of kind is a
            # new id, raised and cleared on its own: its `changed` record names the new id before
            # that is raised, and is passed over here)
            last = raised[key][-1]
            last["cleared_s"] = a["t"]
            last["cleared_why"] = f"changed: severity {a.get('from_severity')} to {a.get('severity')}"
            raised[key].append({**last, "t": a["t"], "severity": a.get("severity"), "cleared_s": None,
                                "cleared_why": None})
    out: list[Item] = []
    for key, rs in raised.items():
        got, _ = _match([x["t"] for x in rs], by_key.get(key, []))
        for n, a in enumerate(rs, start=1):
            tr = got.get(n - 1)
            reached, officer = reach(tr, a["t"])
            out.append(Item(key=key if n == 1 else f"{key}#{n}", cls="alert", kind=str(a.get("kind")), codes=[],
                            risk_class=None, severity=a.get("severity"), t_s=a["t"], reached_s=reached,
                            outcome="cleared" if a["cleared_s"] is not None else "open", outcome_s=a["cleared_s"],
                            parcel=_issue_parcel({"id": a.get("id")}), uids=[a["uid"]] if a.get("uid") else [],
                            officer=officer, round=n, tri=tr, source="decision" if a.get("decision") else None,
                            cleared_why=a.get("cleared_why")))
    out.sort(key=lambda i: (i.t_s, i.key))
    return out


def _items(intents: dict[int, Intent], issues: list[dict[str, Any]],
           rounds: list[TriageRound]) -> tuple[list[Item], list[Item]]:
    """Held orders and issue alerts, one item per round, with when each reached the person (rules
    7, `reach`); and the alerts the log knows only from their routing."""
    by_key: dict[str, list[TriageRound]] = {}
    for r in rounds:
        by_key.setdefault(r.item, []).append(r)
    items: list[Item] = []
    for it in intents.values():
        last = len(it.rounds)
        tri, _ = _match([r.requested_s for r in it.rounds], by_key.pop(f"intent:{it.id}", []))
        for n, r in enumerate(it.rounds, start=1):
            key = round_key(it.id, n)
            tr = tri.get(n - 1)
            reached, officer = reach(tr, r.requested_s)
            if tr is not None:
                tr.item_key = key
            if r.decision:
                outcome, outcome_s = r.decision, r.decision_s
            elif n < last:
                # it came back to the inbox with no answer logged for this round
                outcome, outcome_s = "open", it.rounds[n].requested_s
            else:
                outcome = "open" if it.final is None else it.final
                outcome_s = it.final_s
            items.append(Item(
                key=key, cls="held", kind=it.kind, codes=list(it.submit_held), risk_class=it.risk_class,
                t_s=r.requested_s, reached_s=reached, deadline_s=r.expires_s, outcome=outcome,
                outcome_s=outcome_s, by=r.decided_by, parcel=it.parcel or it.aboard, uids=list(it.uids),
                intent=it.id, cell=it.cell, source=it.source_kind, officer=officer, round=n, tri=tr))
    # an alert raised again later is a new round of its id
    by_alert: dict[str, list[dict[str, Any]]] = {}
    for k, iss in enumerate(issues):
        by_alert.setdefault(f"alert:{iss.get('id') or k}", []).append(iss)
    for key, raised in by_alert.items():
        tri, _ = _match([x["t"] for x in raised], by_key.pop(key, []))
        for n, iss in enumerate(raised, start=1):
            ikey = key if n == 1 else f"{key}#{n}"
            tr = tri.get(n - 1)
            reached, officer = reach(tr, iss["t"])
            if tr is not None:
                tr.item_key = ikey
            items.append(Item(key=ikey, cls="alert", kind=str(iss.get("kind")), codes=[], risk_class=None,
                              t_s=iss["t"], reached_s=reached, parcel=iss.get("parcel"),
                              uids=[iss["uid"]] if iss.get("uid") else [], officer=officer, round=n, tri=tr))
    items.sort(key=lambda i: (i.t_s, i.key))
    # what is left: alerts routed with no issue record (derived from vehicle state on each read,
    # which a run without the officer never logs), and held routings with no approval round
    triage_only: list[Item] = []
    for key, rs in sorted(by_key.items()):
        for n, tr in enumerate(sorted(rs, key=lambda x: x.routed_s), start=1):
            if tr.cls != "alert":
                continue
            ikey = f"{key}~{n}"
            reached, officer = reach(tr, tr.routed_s)
            tr.item_key = ikey
            triage_only.append(Item(key=ikey, cls="alert", kind=str(tr.kind), codes=[], risk_class=None,
                                    t_s=tr.routed_s, reached_s=reached, uids=[tr.uid] if tr.uid else [],
                                    officer=officer, round=n, tri=tr))
    return items, triage_only
