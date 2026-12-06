"""Synthetic run directories for the tests: an audit log with a valid hash chain, truth samples,
decisions and run.json, built record by record in the shapes the bridge writes."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

T0 = 1_781_456_400_000
GENESIS = "0" * 64


class Log:
    def __init__(self, t0: int = T0, rules_version: int = 14, auth: str = "dev"):
        self.t0 = t0
        self.recs: list[dict[str, Any]] = []
        self.add(0, "run.started", crate_version="0.1.0", rules_version=rules_version, policy_schema=6,
                 roster={"operators": ["op-1"], "consequential": [], "auth": auth},
                 policy={"approval": {"expire_s": 120}, "rules": {"delivery": {
                     "separation": {"air_air_h_m": 50.0, "air_air_v_m": 30.0},
                     "energy": {"reserve_pct": {"copter": 25.0, "plane": 20.0, "car": 15.0, "boat": 20.0}}}}},
                 areas=None)

    def add(self, t_s: float, typ: str, **fields: Any) -> dict[str, Any]:
        rec = {"seq": len(self.recs) + 1, "t": self.t0 + int(round(t_s * 1000)), "prev": "", "type": typ, **fields}
        self.recs.append(rec)
        return rec

    def de(self, t_s: float, kind: str, parcel: str | None = None, uid: str | None = None, detail: str = "",
           **data: Any) -> dict[str, Any]:
        f: dict[str, Any] = {"kind": kind, "detail": detail}
        if uid is not None:
            f["uid"] = uid
        if parcel is not None:
            f["parcel"] = parcel
        if data:
            f["data"] = data
        return self.add(t_s, "delivery.event", **f)

    def run_event(self, scenario: str = "harbour-city", seed: int = 11, scale: float = 1.0, duration_s: float = 3600.0):
        return self.de(0, "run", detail="run", scenario=scenario, seed=seed, scale=scale, duration_s=duration_s,
                       prices={"version": "test", "sha256": "ab" * 32})

    def job(self, t_s: float, pid: str, price: float = 10.0, due_in_s: float = 1800.0, cls: str = "standard",
            decay: list[list[float]] | None = None, late_is_harm: bool = False, frm: str = "hub-marina",
            to: str = "dz-city-02", priority: int = 1, commitment: dict[str, Any] | None = None):
        if decay is None:
            decay = [[0, 1.0], [10800, 0.4]] if cls in ("standard", "medical_resupply") else [[0, 1.0], [900, 0.5], [1800, 0.0]]
        self.de(t_s, "job", parcel=pid, detail=f"job {pid}", mode="last_mile", **{"class": cls}, priority=priority,
                **{"from": frm}, to=to, mass_kg=1.0, distance_km=2.0, price_usd=price, ordered_s=t_s,
                due_s=t_s + due_in_s, decay=decay, late_is_harm=late_is_harm,
                **({"commitment": commitment} if commitment else {}))
        self.de(t_s, "parcel", parcel=pid, detail=f"parcel {pid} ready at {frm}: to {to} (1.0 kg, priority {priority})",
                state="ready")

    def intent(self, t_s: float, iid: int, kind: str, parcel: str | None = None, uids: list[str] | None = None,
               held: list[str] | None = None, failed: list[str] | None = None, risk: str = "cargo_only",
               human: bool = False, expire_in_s: float = 300.0, cell: str | None = None, source: str = "agent",
               rationale: str | None = None, details: dict[str, str] | None = None,
               facts: dict[str, list[dict[str, Any]]] | None = None, reason: str = "held",
               params: dict[str, Any] | None = None):
        """`details` and `facts` give a held code's check sentence and facts (default: the code alone,
        no facts); `reason` the policy's reason; `rationale` the proposer's words."""
        uids = uids or ["1"]
        params = {**({"parcel": parcel} if parcel else {}), **(params or {})}
        spec = {"id": iid, "created_t": self.t0 + int(t_s * 1000),
                "source": {"kind": source, "id": "dispatcher" if source == "agent" else "op-1"},
                "kind": kind, "params": params, "uids": uids, "constraints": {}}
        if rationale is not None:
            spec["rationale"] = rationale
        self.add(t_s, "intent.created", intent=spec)
        results = [{"rule": "capability", "uid": uids[0], "outcome": "pass", "detail": "ok"}]
        for c in held or []:
            r = {"rule": "r", "uid": uids[0], "outcome": "hold", "detail": (details or {}).get(c, c), "codes": [c]}
            if facts and c in facts:
                r["facts"] = facts[c]
            results.append(r)
        for c in failed or []:
            results.append({"rule": "r", "uid": uids[0], "outcome": "fail", "detail": c, "codes": [c]})
        self.add(t_s, "check.result", intent=iid, phase="submit", inputs={"big": "x"}, results=results,
                 passed=not failed, risk={"class": risk})
        self.state(t_s, iid, "check", "checked")
        if failed:
            self.state(t_s, iid, "checks_failed", "rejected", "checks failed")
            return
        if human or held:
            dec: dict[str, Any] = {"tier": "human", "rule": "(hold)", "reason": reason}
            if cell:
                dec["matrix"] = {"class": risk, "band": "marginal", "cell": cell, "codes": held or []}
            self.add(t_s, "policy.decision", intent=iid, inputs={}, decision=dec)
            self.add(t_s, "approval.requested", intent=iid, expires_t=self.t0 + int((t_s + expire_in_s) * 1000))
            self.state(t_s, iid, "require_approval", "pending_approval", "policy (hold)")
        else:
            self.add(t_s, "policy.decision", intent=iid, inputs={}, decision={"tier": "auto", "rule": "routine-delivery"})
            self.state(t_s, iid, "auto_approve", "auto_approved", "auto")
            self.dispatch(t_s, iid, kind, uids)

    def dispatch(self, t_s: float, iid: int, kind: str = "deliver", uids: list[str] | None = None):
        self.add(t_s, "intent.dispatched", intent=iid, task={"kind": kind, "params": {}}, uids=uids or ["1"])
        self.state(t_s, iid, "dispatch", "dispatched", "dispatched to the task layer")

    def state(self, t_s: float, iid: int, transition: str, to: str, reason: str = ""):
        self.add(t_s, "intent.state", intent=iid, transition=transition, **{"from": "x"}, to=to, reason=reason)

    def approve(self, t_s: float, iid: int, by: str = "op-1", dispatch: bool = True, kind: str = "deliver"):
        self.add(t_s, "approval.granted", intent=iid, by=by, session="s1", self_approved=False, note=None)
        self.state(t_s, iid, "approve", "approved", "approved")
        if dispatch:
            self.dispatch(t_s, iid, kind)

    def reject(self, t_s: float, iid: int, by: str = "op-1"):
        self.add(t_s, "approval.rejected", intent=iid, by=by, session="s1", note="no")
        self.state(t_s, iid, "reject", "rejected", "rejected by op-1")

    def expire(self, t_s: float, iid: int):
        self.add(t_s, "approval.expired", intent=iid, expires_t=self.t0 + int(t_s * 1000))
        self.state(t_s, iid, "expire", "expired", "no decision before the deadline")

    def went_on(self, t_s: float, iid: int):
        self.add(t_s, "approval.went_on", intent=iid, expires_t=self.t0 + int(t_s * 1000))
        self.state(t_s, iid, "approve", "approved", "went on")
        self.dispatch(t_s, iid)

    def done(self, t_s: float, iid: int):
        self.state(t_s, iid, "complete", "done", "done")

    def loaded(self, t_s: float, pid: str, uid: str = "1"):
        self.de(t_s, "parcel", parcel=pid, uid=uid, detail=f"parcel {pid} loaded on {uid}", state="loaded", payload="loaded")

    def delivered(self, t_s: float, pid: str, uid: str = "1"):
        self.de(t_s, "parcel", parcel=pid, uid=uid, detail=f"parcel {pid} delivered by {uid}", state="delivered", payload="released")

    def failed(self, t_s: float, pid: str, ended: str, intent: int | None, codes: list[str] | None = None, uid: str = "1"):
        self.de(t_s, "parcel", parcel=pid, uid=uid, detail=f"parcel {pid} failed", state="failed",
                reason={"stage": "deliver", "ended": ended, "codes": codes or [], "detail": "", "vehicle": uid,
                        "intent": intent, "at_s": t_s})

    def wait(self, t_s: float, pid: str, codes: list[str], uid: str = "1"):
        self.de(t_s, "wait", parcel=pid, uid=uid, detail="waits", codes=codes, order="deliver", sequenced=True)

    def issue(self, t_s: float, kind: str, uid: str | None = None, id: str | None = None):
        f: dict[str, Any] = {"kind": "issue", "detail": kind,
                             "data": {"id": id or f"{kind}:{uid}", "kind": kind, "problem": "p", "did": "d", "recommend": "r"}}
        if uid is not None:
            f["uid"] = uid
        self.add(t_s, "delivery.event", **f)

    def alert(self, t_s: float, phase: str, id: str, kind: str, severity: str = "high", uid: str | None = None,
              decision: bool = False, why: str | None = None, from_kind: str | None = None,
              from_severity: str | None = None):
        """An `alert` record (controls.rs `log_alerts`): raised, cleared (rules 28: with its `why`)
        or changed (rules 28: with what it was), in every arm."""
        f: dict[str, Any] = {"kind": "alert", "detail": f"alert {kind} {phase}",
                             "data": {"phase": phase, "id": id, "kind": kind, "severity": severity, "t_s": t_s,
                                      "decision": decision}}
        for k, v in (("why", why), ("from_kind", from_kind), ("from_severity", from_severity)):
            if v is not None:
                f["data"][k] = v
        if uid is not None:
            f["uid"] = uid
        self.add(t_s, "delivery.event", **f)

    # ---- the console's view events and the watch officer's triage (rules 7) ----

    def view(self, t_s: float, iid: int, event: str, open_ms: int | None = None, action: str | None = None,
             operator: str = "op-1"):
        v: dict[str, Any] = {"event": event, "shown": {"checks": ["r:1"], "warnings": [], "rationale": False},
                             "client_t": self.t0 + int(round(t_s * 1000))}
        if open_ms is not None:
            v["open_ms"] = open_ms
        if action is not None:
            v["action"] = action
        return self.add(t_s, "operator.view", operator=operator, session=1, intent=iid, view=v)

    def watch(self, t_s: float, on: bool = True):
        return self.add(t_s, "triage.watch", agent="agent-watch", on=on)

    def routed(self, t_s: float, item: str, cls: str = "held", kind: str = "deliver", route: str = "officer",
               deadline_in_s: float = 60.0, why: str = "straight", uid: str | None = None, advise: bool = False):
        """rules 28: `advise`, the person's at once with the officer's advice to follow."""
        r: dict[str, Any] = ({"route": "officer", "deadline_t": self.t0 + int(round((t_s + deadline_in_s) * 1000))}
                             if route == "officer" else {"route": "person", "why": why})
        if advise and route != "officer":
            r["advise"] = True
        about: dict[str, Any] = {"uid": int(uid)} if uid is not None else {}
        return self.add(t_s, "triage.routed", item=item, input={"class": cls, "kind": kind, "source": "agent"},
                        route=r, about=about)

    def verdict(self, t_s: float, item: str, verdict: str, note: str = "a note", recommendation: str | None = None,
                intents: list[int] | None = None):
        f: dict[str, Any] = {"item": item, "by": "agent-watch", "verdict": verdict, "note": note}
        if recommendation is not None:
            f["recommendation"] = recommendation
        if intents:
            f["intents"] = intents
        return self.add(t_s, "triage.verdict", **f)

    def released(self, t_s: float, item: str, why: str = "deadline"):
        return self.add(t_s, "triage.released", item=item, why=why)

    def closed(self, t_s: float, item: str, why: str = "cleared"):
        return self.add(t_s, "triage.closed", item=item, why=why)

    def lines(self) -> list[bytes]:
        out = []
        prev = GENESIS
        for r in self.recs:
            r = {**r, "prev": prev}
            line = json.dumps(r, separators=(",", ":")).encode()
            out.append(line)
            prev = hashlib.sha256(line).hexdigest()
        return out

    def write(self, d: Path, run: dict[str, Any] | None = None, truth: list[dict[str, Any]] | None = None,
              decisions: list[dict[str, Any]] | None = None, officer: list[dict[str, Any]] | None = None,
              model_calls: list[dict[str, Any]] | None = None, inbox: list[dict[str, Any]] | None = None) -> Path:
        d = Path(d)
        if inbox is not None:
            (d.mkdir(parents=True, exist_ok=True), (d / "inbox.jsonl").write_text("".join(json.dumps(x) + "\n" for x in inbox)))
        d.mkdir(parents=True, exist_ok=True)
        (d / "audit.jsonl").write_bytes(b"\n".join(self.lines()) + b"\n")
        base = {"ok": True, "scenario": "harbour-city", "seed": 11, "scale": 1.0, "arm": "silent", "variant": "base",
                "duration_s": 3600.0, "end_s": 3600.0, "clock": "paused", "operator": {"kind": "none"}, "operators": 1}
        (d / "run.json").write_text(json.dumps({**base, **(run or {})}))
        (d / "truth.jsonl").write_text("".join(json.dumps(s) + "\n" for s in truth or []))
        (d / "decisions.jsonl").write_text("".join(json.dumps(x) + "\n" for x in decisions or []))
        if officer is not None:
            (d / "officer.jsonl").write_text("".join(json.dumps(x) + "\n" for x in officer))
        if model_calls is not None:
            (d / "model_calls.jsonl").write_text("".join(json.dumps(x) + "\n" for x in model_calls))
        return d


def vehicle(uid: int, lat: float, lon: float, alt: float = 3.0, armed: bool = False, speed: float = 0.0,
            used: float = 0.0, cap: float = 10000.0, callsign: str | None = None, **kw: Any) -> dict[str, Any]:
    return {"uid": uid, "callsign": callsign or f"DRONE {uid}", "lat": lat, "lon": lon, "alt_m": alt, "mode": "AUTO",
            "armed": armed, "speed_mps": speed, "battery_consumed_mah": used, "battery_capacity_mah": cap,
            "link_blocked": None, **kw}


def sample(t_s: float, ours: list[dict[str, Any]], t0: int = T0) -> dict[str, Any]:
    return {"t": t_s, "wall": t0 / 1000.0 + t_s, "ours": ours}


# a point on the water well away from every harbour-city hub and drop zone
FAR = (37.8200, -122.4600)
# hub-marina's point
MARINA = (37.8057, -122.437)
