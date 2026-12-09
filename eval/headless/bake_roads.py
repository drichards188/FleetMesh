"""Bake a place's drivable streets into a road file the router reads (bd fleetmesh-6y9).

    .venv/bin/python -m eval.headless.bake_roads richmond --box 37.7665 -122.520 37.814 -122.395

One download from OpenStreetMap (the Overpass API), then nothing on the network again: the
baked file is committed beside the terrain grids, `sim/roads/<name>.roads.json.gz`, with a
provenance file that carries its hash, the box, the day and the licence (the data is
OpenStreetMap's, under the Open Database Licence, not this repository's own).

What goes in: every way a car may drive (the `highway` classes below, less those tagged closed
to motor vehicles), cut into segments at the points where ways meet. A segment has its two end
nodes, its length, its class, whether it is one way, the way it came from and its points
between the ends. Turn bans (`type=restriction` relations with a node as `via`, the `no_*`
kinds, and `only_*` as a ban on every other way out) go in as (from way, via node, to way).
Only the largest set of segments a car can drive between in both directions is kept, so the
router never strands one in a dead pocket; what was dropped is counted in the provenance.

The file's form (version 1):

    {"version": 1, "name": ..., "nodes": [[lon, lat], ...],
     "segments": [[a, b, class, oneway, way, [[lon, lat], ...]], ...],
     "bans": [[from_way, via_node, to_way], ...]}

Coordinates are rounded to 1e-7 degrees (the engine's own `e7`), classes are indexes into
CLASSES, and everything is sorted, so the same download bakes the same bytes.
"""

from __future__ import annotations

import argparse
import datetime
import gzip
import hashlib
import json
import math
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
OUT = REPO / "sim" / "roads"
OVERPASS = ["https://overpass-api.de/api/interpreter", "https://overpass.kumi.systems/api/interpreter"]

# The classes a car drives, fastest first (the router's speeds are its own: sim/roads.toml).
CLASSES = [
    "motorway", "trunk", "primary", "secondary", "tertiary",
    "unclassified", "residential", "living_street", "service",
]
LINKS = {"motorway_link": "motorway", "trunk_link": "trunk", "primary_link": "primary",
         "secondary_link": "secondary", "tertiary_link": "tertiary"}
NO = {"no", "private", "agricultural", "forestry", "delivery", "customers", "permit"}


def drivable(tags: dict) -> str | None:
    """The way's class if a car may drive it, else None."""
    h = tags.get("highway", "")
    cls = LINKS.get(h, h)
    if cls not in CLASSES or tags.get("area") == "yes":
        return None
    # the most specific tag that speaks decides (motor_vehicle over vehicle over access)
    for key in ("motorcar", "motor_vehicle", "vehicle", "access"):
        if key in tags:
            return None if tags[key] in NO else cls
    # a car park's aisles and private drives are not through streets
    if cls == "service" and tags.get("service") in {"parking_aisle", "driveway", "drive-through", "emergency_access"}:
        return None
    return cls


def oneway(tags: dict) -> int:
    """1: one way as drawn; -1: one way against it; 0: both ways."""
    o = tags.get("oneway", "")
    if o in {"yes", "true", "1"}:
        return 1
    if o in {"-1", "reverse"}:
        return -1
    if tags.get("junction") in {"roundabout", "circular"} or tags.get("highway") == "motorway":
        return 0 if o == "no" else 1
    return 0


def metres(a, b) -> float:
    (lon1, lat1), (lon2, lat2) = a, b
    p1, p2 = math.radians(lat1), math.radians(lat2)
    h = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 2 * 6_371_008.8 * math.asin(math.sqrt(h))


def fetch(box) -> dict:
    s, w, n, e = box
    kinds = "|".join(CLASSES + sorted(LINKS))
    q = f"""[out:json][timeout:120];
(way["highway"~"^({kinds})$"]({s},{w},{n},{e});
 relation["type"="restriction"]({s},{w},{n},{e}););
out body; >; out skel qt;"""
    last = None
    for url in OVERPASS * 2:
        req = urllib.request.Request(url, data=urllib.parse.urlencode({"data": q}).encode(),
                                     headers={"User-Agent": "road-bake/1"})
        try:
            with urllib.request.urlopen(req, timeout=180) as r:
                return json.load(r)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as err:
            last = err
            print(f"{url}: {err}", file=sys.stderr)
            time.sleep(5)
    raise SystemExit(f"no Overpass server answered: {last}")


def bake(name: str, box, raw: dict) -> tuple[dict, dict]:
    at = {el["id"]: (round(el["lon"], 7), round(el["lat"], 7)) for el in raw["elements"] if el["type"] == "node"}
    ways = {}
    for el in raw["elements"]:
        if el["type"] == "way":
            cls = drivable(el.get("tags", {}))
            if cls and all(n in at for n in el["nodes"]) and len(el["nodes"]) >= 2:
                ways[el["id"]] = (el["nodes"], cls, oneway(el.get("tags", {})))
    # where ways meet: a node used by two ways, or twice by one, or a way's end
    uses = defaultdict(int)
    for nodes, _, _ in ways.values():
        for i, n in enumerate(nodes):
            uses[n] += 2 if i in (0, len(nodes) - 1) else 1
    segs = []  # (a, b, class, oneway, way, [interior osm nodes])
    for wid in sorted(ways):
        nodes, cls, ow = ways[wid]
        if ow == -1:
            nodes, ow = nodes[::-1], 1
        start = 0
        for i in range(1, len(nodes)):
            if uses[nodes[i]] >= 2 or i == len(nodes) - 1:
                if nodes[start] != nodes[i]:
                    segs.append((nodes[start], nodes[i], cls, ow, wid, nodes[start + 1:i]))
                start = i
    # the largest set of segments a car can drive between in both directions (Kosaraju on nodes)
    fwd, back = defaultdict(list), defaultdict(list)
    for a, b, _, ow, _, _ in segs:
        fwd[a].append(b); back[b].append(a)
        if not ow:
            fwd[b].append(a); back[a].append(b)
    order, seen = [], set()
    for root in sorted(fwd):
        if root in seen:
            continue
        stack = [(root, iter(fwd[root]))]
        seen.add(root)
        while stack:
            n, it = stack[-1]
            for m in it:
                if m not in seen:
                    seen.add(m); stack.append((m, iter(fwd[m]))); break
            else:
                order.append(n); stack.pop()
    comp, best = {}, (0, None)
    for root in reversed(order):
        if root in comp:
            continue
        comp[root], todo, size = root, [root], 0
        while todo:
            n = todo.pop(); size += 1
            for m in back[n]:
                if m not in comp:
                    comp[m] = root; todo.append(m)
        if size > best[0]:
            best = (size, root)
    kept = [s for s in segs if comp.get(s[0]) == best[1] and comp.get(s[1]) == best[1]]
    # nodes numbered by position, so the file does not depend on OpenStreetMap's ids
    ends = sorted({n for s in kept for n in (s[0], s[1])}, key=lambda n: (at[n], n))
    idx = {n: i for i, n in enumerate(ends)}
    way_ids = sorted({s[4] for s in kept})
    widx = {w: i for i, w in enumerate(way_ids)}
    segments = sorted([idx[a], idx[b], CLASSES.index(cls), 1 if ow else 0, widx[w], [list(at[n]) for n in mid]]
                      for a, b, cls, ow, w, mid in kept)
    # turn bans with a node in the middle
    out_ways = defaultdict(set)
    for a, b, _, _, w, _ in kept:
        out_ways[a].add(w); out_ways[b].add(w)
    bans = set()
    for el in raw["elements"]:
        if el["type"] != "relation":
            continue
        tags = el.get("tags", {})
        kind = tags.get("restriction") or tags.get("restriction:motorcar") or ""
        if tags.get("except") and "motorcar" in tags["except"]:
            continue
        m = {r["role"]: r for r in el.get("members", []) if r["role"] in ("from", "via", "to")}
        if len(m) != 3 or m["via"]["type"] != "node" or m["from"]["type"] != "way" or m["to"]["type"] != "way":
            continue
        f, v, t = m["from"]["ref"], m["via"]["ref"], m["to"]["ref"]
        if f not in widx or t not in widx or v not in idx:
            continue
        if kind.startswith("no_"):
            bans.add((widx[f], idx[v], widx[t]))
        elif kind.startswith("only_"):
            for other in out_ways[v]:
                if other not in (t, f):
                    bans.add((widx[f], idx[v], widx[other]))
    length = sum(metres(p, q) for a, b, _, _, _, mid in segments
                 for p, q in zip([at[ends[a]], *map(tuple, mid)], [*map(tuple, mid), at[ends[b]]]))
    doc = {"version": 1, "name": name, "classes": CLASSES, "nodes": [list(at[n]) for n in ends],
           "segments": segments, "bans": sorted(map(list, bans))}
    about = {"box": {"lat_min": box[0], "lon_min": box[1], "lat_max": box[2], "lon_max": box[3]},
             "ways": len(way_ids), "nodes": len(ends), "segments": len(segments), "bans": len(bans),
             "dropped_segments": len(segs) - len(kept), "length_km": round(length / 1000, 1),
             "one_way_segments": sum(1 for s in segments if s[3])}
    return doc, about


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("name")
    p.add_argument("--box", nargs=4, type=float, metavar=("S", "W", "N", "E"), required=True)
    p.add_argument("--raw", type=Path, help="an Overpass answer already saved, in place of a download")
    p.add_argument("--save-raw", type=Path, help="keep the download here")
    a = p.parse_args(argv)
    raw = json.loads(a.raw.read_text()) if a.raw else fetch(a.box)
    if a.save_raw:
        a.save_raw.write_text(json.dumps(raw))
    doc, about = bake(a.name, a.box, raw)
    OUT.mkdir(parents=True, exist_ok=True)
    body = json.dumps(doc, separators=(",", ":"), sort_keys=True).encode()
    out = OUT / f"{a.name}.roads.json.gz"
    with open(out, "wb") as f, gzip.GzipFile(fileobj=f, mode="wb", mtime=0) as z:
        z.write(body)
    about |= {"file": out.name, "sha256": hashlib.sha256(body).hexdigest(),
              "baked": datetime.date.today().isoformat(),
              "command": ".venv/bin/python -m eval.headless.bake_roads " + " ".join(sys.argv[1:] if argv is None else argv),
              "source": "OpenStreetMap contributors, by the Overpass API (" + raw.get("osm3s", {}).get("timestamp_osm_base", "?") + ")",
              "licence": "Open Database Licence 1.0 (https://opendatacommons.org/licenses/odbl/1-0/): this file is a database derived from OpenStreetMap, offered under the same licence"}
    (OUT / f"{a.name}.provenance.json").write_text(json.dumps(about, indent=1, sort_keys=True) + "\n")
    print(json.dumps(about, indent=1, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
