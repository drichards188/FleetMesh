"""The day a seed draws (eval/headless/draw.py)."""
import copy
import tomllib
from pathlib import Path

from eval.headless import draw as D
from eval.headless.run import dumps_toml

SRC = D.SCENARIOS / "harbour-city-drawn"


def _inputs():
    spec = tomllib.loads((SRC / D.DRAW_FILE).read_text())
    fleet = tomllib.loads((SRC / spec["fleet"]).read_text())
    dispatch = tomllib.loads((SRC / spec["dispatch"]).read_text())
    return spec, fleet, dispatch


def test_a_seed_draws_the_same_day_and_seeds_differ():
    spec, fleet, dispatch = _inputs()
    a = D.draw(spec, 7, fleet, dispatch, 3600)
    assert a == D.draw(spec, 7, fleet, dispatch, 3600)
    days = {D.one_line(D.draw(spec, s, fleet, dispatch, 3600)[3]) for s in range(1, 30)}
    assert len(days) > 20
    # what it writes is TOML the bridge's own keys can read back
    ev = tomllib.loads(dumps_toml(a[0]))
    assert {h["id"] for h in ev["hazard"]} >= {"link-loss", "motor-loss"}


def test_each_thing_is_drawn_from_its_own_stream():
    spec, fleet, dispatch = _inputs()
    other = copy.deepcopy(spec)
    other["fog"]["level"] = [{"name": "thick", "p": 1.0, "visibility_m": [500, 600]}]
    for s in range(1, 12):
        a, b = D.draw(spec, s, fleet, dispatch, 3600)[3], D.draw(other, s, fleet, dispatch, 3600)[3]
        assert a["gust"] == b["gust"] and a["shared"] == b["shared"] and a["restriction"] == b["restriction"]
        assert b["fog"]["level"] == "thick"


def test_carriers_and_notices_come_from_the_fleet_and_the_truth():
    spec, fleet, dispatch = _inputs()
    kinds = {k: {u[k] for u in fleet["unit"] if u.get(k)} for k in D.CARRIER_KINDS}
    seen, right, wrong = set(), 0, 0
    for s in range(1, 200):
        ev, fl, _, t = D.draw(spec, s, fleet, dispatch, 3600)
        faulty = {(x["kind"], x["carrier"]) for x in t["shared"] if x["present"]}
        for kind, carrier in faulty:
            assert carrier in kinds[kind]
            seen.add(carrier)
            assert any(h.get(kind) == carrier for h in ev["hazard"])
        n = t["notice"]["names"]
        marked = {(k, u[k]) for u in fl["unit"] for k in u.get("suspect") or []}
        assert marked == ({(n["kind"], n["carrier"])} if n else set())
        if n:
            assert ((n["kind"], n["carrier"]) in faulty) == t["notice"]["is_true"]
            right, wrong = right + t["notice"]["is_true"], wrong + (not t["notice"]["is_true"])
    # no carrier is the faulty one on every day, and a notice is sometimes right and sometimes not
    assert len(seen) >= 6 and right > 10 and wrong > 10
