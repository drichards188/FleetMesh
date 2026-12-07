"""The fitted person (eval/headless/person.toml): published figures for the time a supervisory task
takes, switching, what goes unnoticed and how far advice is followed, resolved for one archetype
and drawn per item.

Every draw is a function of the run's seed, the archetype and the item's own key, never of the
order the draws are made in: two arms on one seed that meet the same item draw the same numbers
for it where their archetypes agree, and a change elsewhere in a run moves no other item's draw.
"""

from __future__ import annotations

import hashlib
import math
import tomllib
from pathlib import Path
from typing import Any

PERSON_TABLE = Path(__file__).resolve().parent / "person.toml"
PERSONS = ("fitted", "ideal")
LEVELS = ("low", "central", "high")
TRAITS = ("time", "switch", "regain", "miss", "vigilance", "advice")
KINDS = ("order", "alert", "pattern", "control", "info")


class PersonError(ValueError):
    pass


def _set(doc: dict, path: str, value: Any) -> None:
    keys = path.split(".")
    d = doc
    for k in keys[:-1]:
        if not isinstance(d.get(k), dict):
            raise PersonError(f"person: no table {path!r}")
        d = d[k]
    if keys[-1] not in d:
        raise PersonError(f"person: no key {path!r}")
    d[keys[-1]] = value


def load_person(archetype: str, sets: dict[str, Any] | None = None, path: Path | str | None = None) -> dict:
    """The person file resolved for one archetype: each quantity at the level the archetype names.
    `sets` changes values of the file first (dotted paths, as `advice.follow.central`)."""
    path = Path(path) if path else PERSON_TABLE
    text = path.read_text()
    doc = tomllib.loads(text)
    for k, v in (sets or {}).items():
        _set(doc, k, v)
    arch = (doc.get("archetype") or {}).get(archetype)
    if not isinstance(arch, dict):
        raise PersonError(f"{path}: no [archetype.{archetype}]")
    for t in TRAITS:
        if arch.get(t) not in LEVELS:
            raise PersonError(f"{path}: [archetype.{archetype}] {t} is one of {', '.join(LEVELS)}")

    def at(table: dict, trait: str) -> float:
        v = table[arch[trait]]
        if not isinstance(v, (int, float)) or isinstance(v, bool) or v < 0:
            raise PersonError(f"{path}: a {trait} value is a number, 0 or more")
        return float(v)

    try:
        out = {
            "name": str(doc.get("name") or path.stem), "archetype": archetype, "levels": dict(arch),
            "time": {k: at(doc["time"][k], "time") for k in KINDS}, "cv": at(doc["time"]["cv"], "time"),
            "switch_s": at(doc["switch"], "switch"),
            "regain_s": at(doc["regain"], "regain"), "idle_s": float(doc["regain"]["idle_s"]),
            "miss_base": at(doc["miss"]["base"], "miss"), "miss_unflagged": at(doc["miss"]["unflagged"], "miss"),
            "relook_s": float(doc["miss"]["relook_s"]),
            "vigilance": at(doc["vigilance"], "vigilance"), "vigilance_over_s": float(doc["vigilance"]["over_s"]),
            "follow": at(doc["advice"]["follow"], "advice"),
        }
    except KeyError as e:
        raise PersonError(f"{path}: missing {e}") from None
    if out["follow"] > 1 or out["miss_base"] > 1 or out["miss_unflagged"] > 1:
        raise PersonError(f"{path}: a probability is at most 1")
    out["path"] = str(path)
    out["sha256"] = hashlib.sha256(text.encode()).hexdigest()
    out["sets"] = dict(sets or {})
    return out


class Person:
    """One archetype's fitted person on one seed."""

    def __init__(self, spec: dict, seed: int = 0):
        self.spec = spec
        self.seed = int(seed)

    def u(self, tag: str, key: str, n: int = 0) -> float:
        """A uniform draw in [0, 1) for this seed, tag and key."""
        h = hashlib.sha256(f"{self.seed}|{tag}|{key}|{n}".encode()).digest()
        return int.from_bytes(h[:8], "big") / 2.0 ** 64

    def duration(self, kind: str, key: str) -> float:
        """The time one task of `kind` takes: lognormal about the kind's mean."""
        mean, cv = self.spec["time"][kind], self.spec["cv"]
        if mean <= 0 or cv <= 0:
            return mean
        s2 = math.log(1.0 + cv * cv)
        u1, u2 = max(self.u("time", f"{kind}|{key}"), 1e-12), self.u("time", f"{kind}|{key}", 1)
        z = math.sqrt(-2.0 * math.log(u1)) * math.cos(2.0 * math.pi * u2)
        return mean * math.exp(z * math.sqrt(s2) - s2 / 2.0)

    def p_miss(self, flagged: bool, officer: bool, t: float) -> float:
        """The chance an alert or a notice goes unnoticed at a look `t` seconds into the watch."""
        base = self.spec["miss_unflagged"] if officer and not flagged else self.spec["miss_base"]
        over = self.spec["vigilance_over_s"]
        grow = self.spec["vigilance"] * (min(1.0, max(0.0, t) / over) if over > 0 else 1.0)
        return min(0.95, base + grow)

    def misses(self, key: str, look: int, flagged: bool, officer: bool, t: float) -> bool:
        return self.u("miss", key, look) < self.p_miss(flagged, officer, t)

    def defers(self, key: str) -> bool:
        """Whether the person takes the officer's stance on this item, where it takes one."""
        return self.u("advice", key) < self.spec["follow"]

    def describe(self) -> dict:
        s = self.spec
        return {"person": "fitted", "name": s["name"], "archetype": s["archetype"], "levels": s["levels"],
                "path": s["path"], "sha256": s["sha256"], "sets": s["sets"], "seed": self.seed,
                "time_s": s["time"], "cv": s["cv"], "switch_s": s["switch_s"], "regain_s": s["regain_s"],
                "idle_s": s["idle_s"], "miss_base": s["miss_base"], "miss_unflagged": s["miss_unflagged"],
                "relook_s": s["relook_s"], "vigilance": s["vigilance"], "vigilance_over_s": s["vigilance_over_s"],
                "follow": s["follow"]}
