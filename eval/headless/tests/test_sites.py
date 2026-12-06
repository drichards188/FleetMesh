"""A scenario with more sites (eval/headless/sites.py): its drone hubs copied, each copy with the
scale-1 fleet and demand of the hub it copies, placed the same way every time, on the city's own
land, clear of every other hub, with drop zones where the original's could stand at the original's
distances."""

from __future__ import annotations

import json
import math
import subprocess
import sys
import tomllib
from collections import Counter
from pathlib import Path

import pytest

from eval.headless import batch, sites
from eval.headless.run import size_tag

REPO = Path(__file__).resolve().parents[3]
HC = REPO / "sim" / "scenarios" / "harbour-city"
PLATFORMS = tomllib.loads((REPO / "sim" / "platforms.toml").read_text())


@pytest.fixture(scope="module")
def terrain():
    # the grids harbour-city names (scenario.toml [terrain])
    return sites.terrain_of("harbour-city")


@pytest.fixture(scope="module")
def built(tmp_path_factory, terrain):
    """harbour-city at 2, 4 and 8 sites, each written once for the module."""
    out = {}
    for n in (2, 4, 8):
        d = tmp_path_factory.mktemp(f"hc{n}")
        about = sites.write("harbour-city", n, d / "scenario", terrain=terrain)
        out[n] = (d / "scenario", about)
    return out


def load(d: Path, name: str) -> dict:
    return tomllib.loads((d / name).read_text())


def orig() -> tuple[dict, dict]:
    return load(HC, "dispatch.toml"), load(HC, "fleet.toml")


def test_the_same_scenario_and_site_count_give_the_same_files(built, tmp_path, terrain):
    d4, _ = built[4]
    again = tmp_path / "again"
    sites.write("harbour-city", 4, again, terrain=terrain)
    for name in ("dispatch.toml", "fleet.toml", "sites.json", "sites.geojson", "scenario.toml", "events.toml"):
        assert (again / name).read_bytes() == (d4 / name).read_bytes(), name


def test_fewer_sites_are_the_first_of_more(built):
    """The network grows outward: the hubs of 2 sites are those of 4, and of 4 those of 8."""
    pos = {n: {h["id"]: (h["lat"], h["lon"]) for h in about["hubs"]} for n, (_, about) in built.items()}
    for small, big in ((2, 4), (4, 8)):
        assert all(pos[big][k] == v for k, v in pos[small].items()), (small, big)


def test_drone_hubs_are_copied_and_the_car_kerb_and_boat_dock_kept_once(built):
    d0, f0 = orig()
    for n, (d, about) in built.items():
        assert about["copied"] == ["hub-marina", "hub-pier"]
        assert about["kept_once"] == ["hub-marina-kerb", "hub-pier-dock"]
        hubs = [h["id"] for h in load(d, "dispatch.toml")["hub"]]
        assert hubs[:4] == [h["id"] for h in d0["hub"]]
        assert sorted(hubs[4:]) == sorted(f"{b}-{k}" for b in ("hub-marina", "hub-pier") for k in range(2, n + 1))


def test_hubs_stand_on_the_citys_land_clear_of_each_other(built, terrain):
    d, about = built[8]
    disp = load(d, "dispatch.toml")
    areas = sites.Areas.load(HC / "areas")
    city = terrain.landmass((37.8057, -122.437), 500.0)
    hubs = {h["id"]: h for h in disp["hub"]}
    copies = [h for h in disp["hub"] if h["id"] not in {"hub-marina", "hub-pier", "hub-marina-kerb", "hub-pier-dock"}]
    assert len(copies) == 14
    for h in copies:
        at = (h["lat"], h["lon"])
        # its whole landing zone on land with data, on the city's side of the water
        for b in range(0, 360, 15):
            assert terrain.land(sites.polar(at, h["radius_m"], b)), h["id"]
        assert terrain.landmass(at) == city, h["id"]
        assert areas.in_approved(at, 500.0) and areas.clear(at, areas.no_go + areas.restricted, 300.0), h["id"]
        for other in hubs.values():
            if other["id"] != h["id"]:
                gap = sites.dist_m(at, (other["lat"], other["lon"]))
                assert gap >= about["spacing_m"] == 1300.0, (h["id"], other["id"], gap)
                # far more than either hub's landing zone: the zones never come near each other
                assert gap - h["radius_m"] - other["radius_m"] > 1000.0


def test_each_copy_has_the_fleet_of_the_hub_it_copies(built, terrain):
    _, f0 = orig()
    base = Counter()
    for u in f0["unit"]:
        base[u["home_hub"]] += u["count"]
    # the scenario's own fleet, whatever its split between the two drone hubs
    assert set(base) == {"hub-marina", "hub-marina-kerb", "hub-pier", "hub-pier-dock"}
    copied = base["hub-marina"] + base["hub-pier"]
    for n, (d, about) in built.items():
        f = load(d, "fleet.toml")
        got = Counter()
        for u in f["unit"]:
            got[u["home_hub"]] += u["count"]
        assert sum(got.values()) == about["vehicles"]["total"] == sum(base.values()) + (n - 1) * copied
        for k in range(2, n + 1):
            assert got[f"hub-marina-{k}"] == base["hub-marina"] and got[f"hub-pier-{k}"] == base["hub-pier"]
        assert got["hub-marina-kerb"] == 8 and got["hub-pier-dock"] == 4
        # the scenario's own units first and unchanged, so its vehicles keep their uids
        assert f["unit"][:len(f0["unit"])] == f0["unit"]
        # every stand on land, at the surface's height there as the original stands at its own
        disp = {h["id"]: h for h in load(d, "dispatch.toml")["hub"]}
        for u in f["unit"][len(f0["unit"]):]:
            # its original: the unit of the same platform at the hub it copies, with the same
            # releases and batches where a hub has several
            same = ("count", "release", "batch", "pack_batch")
            src = next(x for x in f0["unit"] if x["platform"] == u["platform"] and u["home_hub"].startswith(x["home_hub"] + "-")
                       and all(x.get(k) == u.get(k) for k in same))
            h1, h0 = disp[u["home_hub"]], disp[src["home_hub"]]
            # moved with its hub
            dn0, de0 = sites.delta_m((h0["lat"], h0["lon"]), tuple(src["spawn"][:2]))
            dn1, de1 = sites.delta_m((h1["lat"], h1["lon"]), tuple(u["spawn"][:2]))
            assert abs(dn1 - dn0) < 1.0 and abs(de1 - de0) < 1.0
            for p in sites.stands(u):
                assert terrain.land(p)
            lift0 = src["spawn"][2] - terrain.height(tuple(src["spawn"][:2]))
            lift1 = u["spawn"][2] - terrain.height(tuple(u["spawn"][:2]))
            assert lift1 == pytest.approx(lift0, abs=0.11)


def _range_m(platform: str, frac: float) -> float:
    p = PLATFORMS[platform]
    return p["cruise_mps"] * p["endurance_h"] * 3600 * frac / 2


def test_zones_keep_the_originals_kind_and_distance_and_are_in_range(built, terrain):
    d0, f0 = orig()
    z0 = {z["id"]: z for z in d0["dropzone"]}
    h0 = {h["id"]: h for h in d0["hub"]}
    frac = d0["dispatch"]["max_range_frac"]
    areas = sites.Areas.load(HC / "areas")
    for n, (d, about) in built.items():
        disp = load(d, "dispatch.toml")
        hubs = {h["id"]: h for h in disp["hub"]}
        zones = {z["id"]: z for z in disp["dropzone"]}
        zbh = disp["demand"]["zones_by_hub"]
        changed = total = 0
        for cid in [h["id"] for h in about["hubs"]]:
            base = cid.rsplit("-", 1)[0]
            listed = zbh[cid]
            own = (d0["demand"].get("zones_by_hub") or {}).get(base) or d0["demand"]["zones"]
            assert [z.rsplit("-", 2)[0] for z in listed] == own
            reach = max(_range_m(u["platform"], frac) for u in f0["unit"] if u["home_hub"] == base)
            for zid in listed:
                z, o = zones[zid], z0[zid.rsplit("-", 2)[0]]
                assert {k: v for k, v in z.items() if k not in ("id", "lat", "lon")} == \
                       {k: v for k, v in o.items() if k not in ("id", "lat", "lon")}
                r1 = sites.dist_m((hubs[cid]["lat"], hubs[cid]["lon"]), (z["lat"], z["lon"]))
                r0 = sites.dist_m((h0[base]["lat"], h0[base]["lon"]), (o["lat"], o["lon"]))
                total += 1
                if abs(r1 - r0) > 1.0:
                    changed += 1
                assert abs(r1 - r0) <= 0.25 * r0 + 1.0, (zid, r0, r1)
                # a zone the original's vehicles reach, its copy's reach too (the far zones beyond
                # a drone's range stay beyond it, as at scale 1)
                if r0 <= reach * 0.95:
                    assert r1 <= reach, (zid, r0, r1, reach)
                p = (z["lat"], z["lon"])
                assert areas.in_approved(p, 100.0) and areas.clear(p, areas.no_go, 200.0)
                if z["surface"] == "land":
                    assert terrain.land(p), zid
                else:
                    assert (terrain.depth(p) or 0.0) >= 2.0, zid
        # nearly every zone at exactly its original's distance
        assert changed <= 0.05 * total, (n, changed, total)
        # a copy of the Marina pads has its own pad, on its hub
        for k in range(2, n + 1):
            pad = zones[f"dz-marina-pad-marina-{k}"]
            assert pad["hub"] == f"hub-marina-{k}" and pad["kind"] == "pad"


def test_demand_rises_in_proportion_each_hub_its_own_rate(built):
    d0, _ = orig()
    dm0 = d0["demand"]
    per_hub0 = {h: dm0["rate_per_min"] * c / len(dm0["hubs"]) for h, c in Counter(dm0["hubs"]).items()}
    for n, (d, about) in built.items():
        dm = load(d, "dispatch.toml")["demand"]
        n0 = len(dm0["hubs"])
        copied = sum(c for h, c in Counter(dm0["hubs"]).items() if h in ("hub-marina", "hub-pier"))
        assert dm["rate_per_min"] == pytest.approx(dm0["rate_per_min"] * (n0 + copied * (n - 1)) / n0)
        per_hub = {h: dm["rate_per_min"] * c / len(dm["hubs"]) for h, c in Counter(dm["hubs"]).items()}
        for h, r in per_hub.items():
            base = h if h in per_hub0 else h.rsplit("-", 1)[0]
            assert r == pytest.approx(per_hub0[base]), h
        assert dm["priority_mix"] == dm0["priority_mix"] and dm["due_s"] == dm0["due_s"]
        for k in range(2, n + 1):
            assert dm["mass_by_hub"][f"hub-marina-{k}"] == dm0["mass_by_hub"]["hub-marina"]
            assert dm["mass_by_hub"][f"hub-pier-{k}"] == dm0["mass_by_hub"]["hub-pier"]
        # the fixed parcels to the Marina's own pad, at each copy's
        parcels = load(d, "dispatch.toml")["parcel"]
        assert len(parcels) == 2 * n and about["parcels_copied"] == 2 * (n - 1)
        # the events and other traffic stay as written
        assert (d / "events.toml").read_bytes() == (HC / "events.toml").read_bytes()
        assert (d / "traffic.toml").read_bytes() == (HC / "traffic.toml").read_bytes()


def test_more_sites_than_fit_are_the_best_fit_with_the_shortfall_said(built, terrain, tmp_path):
    """Short of an outcome, the fitter writes what fits (whole sites) and says what stopped it;
    strict, it fails."""
    about = sites.write("harbour-city", 9, tmp_path / "x", terrain=terrain)
    fit = about["fit"]
    assert (fit["asked"], fit["placed"], fit["met"], fit["short_of"]) == (9, 8, False, ["sites"])
    assert about["sites"] == 8 and fit["stopped"]["copy"] == "hub-marina-9"
    assert fit["summary"].startswith("9 sites asked, 8 placed at 1,300 m spacing; no place for hub-marina-9")
    # the constraints that turned every point away, most first, each a setting of the spec
    assert fit["bound"][0]["turned_away"] >= fit["bound"][-1]["turned_away"]
    assert {b["constraint"] for b in fit["bound"]} >= {"hub.spacing_m", "hub.same_land"}
    assert sum(b["turned_away"] for b in fit["bound"]) == fit["stopped"]["candidates"]
    # what it wrote is the 8 sites' scenario, and the run's copy carries the report
    assert load(tmp_path / "x", "dispatch.toml") == load(built[8][0], "dispatch.toml")
    assert json.loads((tmp_path / "x" / "sites.json").read_text())["fit"] == fit
    # met: every outcome asked for, got
    assert built[8][1]["fit"]["met"] and built[8][1]["fit"]["outcomes"]["zones_in_range"]["got"] == 1.0
    with pytest.raises(sites.SitesError, match="strict; sites 9 does not fit"):
        sites.write("harbour-city", 9, tmp_path / "y", terrain=terrain, strict=True)
    with pytest.raises(sites.SitesError):
        sites.write("harbour-city", 1, tmp_path / "z", terrain=terrain)


def test_the_spec_is_the_defaults_then_the_scenarios_own_then_the_command_line(tmp_path):
    spec = sites.load_spec(HC)
    assert spec["hub"]["spacing_m"] == 1300.0 and spec["outcomes"]["sites"] == 1 and not spec["strict"]
    # a scenario's own sites.toml over the defaults, then overrides (with or without `sites.`)
    own = tmp_path / "own"
    own.mkdir()
    (own / "sites.toml").write_text("strict = true\n[hub]\nspacing_m = 1500\nlevel_m = 8\n")
    spec = sites.load_spec(own, {"sites.hub.level_m": 10, "outcomes.demand_per_site_per_hour": 50}, sites=4)
    assert (spec["hub"]["spacing_m"], spec["hub"]["level_m"], spec["strict"]) == (1500.0, 10.0, True)
    assert spec["outcomes"]["sites"] == 4 and spec["outcomes"]["demand_per_site_per_hour"] == 50
    assert spec["from"][1:] == [str(own / "sites.toml"), "sites.hub.level_m = 10",
                                "sites.outcomes.demand_per_site_per_hour = 50"]
    # a setting the spec does not have, or of another kind, or out of range, is refused
    for bad, match in (({"hub.spaceing_m": 1}, "no setting 'hub.spaceing_m'"), ({"hub.spacing_m": "far"}, "not of its kind"),
                       ({"outcomes.zones_in_range": 1.5}, "a share"), ({"hub.surface": "water"}, "only kind")):
        with pytest.raises(sites.SitesError, match=match):
            sites.load_spec(HC, bad)
    # the place comes from the scenario: one that names no grid cannot be fitted
    sc = tomllib.loads((HC / "scenario.toml").read_text())
    sc.pop("terrain")
    with pytest.raises(sites.SitesError, match="names no land_water and surface grid"):
        sites.grids(HC, sc, sites.load_spec(HC))


def test_the_episode_spec_reads_the_scenario_with_its_sites(built, tmp_path):
    d, about = built[2]
    p = subprocess.run([sys.executable, str(REPO / "scripts" / "scenario_spec.py"), "harbour-city", "--workdir",
                        str(tmp_path), "--water", "off", "--scenario-dir", str(d)],
                       cwd=REPO, capture_output=True, text=True, check=True)
    spec = json.loads(p.stdout)
    _, f0 = orig()
    pier = sum(u["count"] for u in f0["unit"] if u["home_hub"] == "hub-pier")
    assert len(spec["fleet"]) == about["vehicles"]["total"]
    assert Counter(v.get("home_hub") for v in spec["fleet"])["hub-pier-2"] == pier


def test_a_batch_crosses_sites_with_scales(tmp_path):
    from .test_run_batch import args
    cfg = batch.load_config(args(scenarios="harbour-city", seeds="11", arms="silent", sites="1,4", scales="1,2",
                                 out=str(tmp_path)))
    jobs = batch.plan(cfg)
    assert [(j.scale, j.sites) for j in jobs] == [(1.0, 1), (1.0, 4), (2.0, 1), (2.0, 4)]
    assert jobs[1].label == "base/silent/harbour-city-s11-x1-sites4"
    assert jobs[0].out.name == "harbour-city-s11-x1"   # as before sites
    argv = batch.argv_of(jobs[1], cfg, slot=0)
    assert argv[argv.index("--sites") + 1] == "4"
    assert "--sites" not in batch.argv_of(jobs[0], cfg, slot=0)
    assert size_tag(1.0, 8) == "x1-sites8" and size_tag(0.5) == "x0.5"
    with pytest.raises(ValueError):
        batch.load_config(args(sites="1.5", out=str(tmp_path)))
