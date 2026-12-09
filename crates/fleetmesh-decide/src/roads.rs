//! Streets a ground vehicle drives, and the quickest way along them (bd fleetmesh-6y9).
//!
//! A road file (`sim/roads/<place>.roads.json.gz`, baked from OpenStreetMap by
//! `eval/headless/bake_roads.py`) holds a place's drivable streets cut into segments where they
//! meet: each with its two end nodes, its class, whether it is one way, the way it came from and
//! its points; and the turn bans (from a way, at a node, into a way). [`Roads::route`] finds the
//! quickest way from one point to another over them: both points are taken to the nearest
//! street, one-way streets are driven only as drawn, a banned turn is not made, a U-turn is made
//! only where a street ends, and a segment the caller says is closed (a closure in force, ground
//! outside the approved area) is not driven.
//!
//! Nothing here judges an order. The way it finds is a proposer's: the dispatcher puts it in a
//! delivery order as its route points, and the engine judges those as it judges any route. That
//! is why it needs no rules version: a log replays from the points each order carried.
//!
//! Quickest by [`RoadSpeeds`]: a speed for each class and a cost for each turn, which only choose
//! the way (a through street over a back lane, fewer corners). What the trip takes is the rules'
//! own figure, the vehicle's cruise along the points (`delivery_rules::trip_legs`).
//!
//! Deterministic: integer costs (milliseconds), ties broken by segment number, so the same file
//! and the same two points give the same way.

use std::cmp::Reverse;
use std::collections::{BTreeMap, BTreeSet, BinaryHeap};

use serde::Deserialize;

use crate::geo::{LonLat, enu, haversine_m};
use crate::hash::sha256_hex;

/// How far from a point its street may be, m [E]: beyond it the point is not on the map's
/// streets (a drop point in a park, a vehicle outside the file's box) and there is no route.
pub const SNAP_MAX_M: f64 = 400.0;

/// The side of the cells the segments are indexed by, m.
const CELL_M: f64 = 150.0;

/// How far a thinned route may lie from the street's own line, m [E]: under a lane's width, so
/// a thinned bend stays on the carriageway.
pub const THIN_M: f64 = 2.5;

/// A turn sharper than this many degrees costs [`RoadSpeeds::turn_s`].
const TURN_DEG: f64 = 45.0;

/// What chooses between ways: a speed for each class of street (the file's `classes`, fastest
/// first) and what a turn costs. A judgement for choosing only, not what a trip takes.
#[derive(Clone, Debug, PartialEq)]
pub struct RoadSpeeds {
    /// m/s by class: motorway, trunk, primary, secondary, tertiary, unclassified, residential,
    /// living_street, service.
    pub mps: [f64; 9],
    /// What slowing for a corner and pulling away costs, s.
    pub turn_s: f64,
}

impl Default for RoadSpeeds {
    fn default() -> Self {
        // posted limits in a city, a little under: 25 mph residential streets, 30 to 35 mph
        // arterials; a car park's lanes at walking pace doubled
        RoadSpeeds { mps: [24.0, 18.0, 13.0, 12.0, 11.0, 10.0, 9.0, 4.0, 4.0], turn_s: 6.0 }
    }
}

/// A segment as the file writes it: its two end nodes, class, one way or not, way, and the
/// points between its ends.
type FileSeg = (u32, u32, u8, u8, u32, Vec<[f64; 2]>);

#[derive(Deserialize)]
struct File {
    version: u32,
    name: String,
    nodes: Vec<[f64; 2]>,
    segments: Vec<FileSeg>,
    #[serde(default)]
    bans: Vec<(u32, u32, u32)>,
}

#[derive(Clone, Debug)]
struct Seg {
    a: u32,
    b: u32,
    class: u8,
    oneway: bool,
    way: u32,
    /// Its points from `a` to `b`, both ends included.
    pts: Vec<LonLat>,
    /// The same in metres east and north of the file's first node.
    xy: Vec<(f64, f64)>,
    /// The distance along it to each point, m.
    cum: Vec<f64>,
}

impl Seg {
    fn len(&self) -> f64 {
        *self.cum.last().unwrap_or(&0.0)
    }
}

/// A place's streets.
#[derive(Clone, Debug)]
pub struct Roads {
    pub name: String,
    /// The hash of the file's text, as its provenance file gives it.
    pub sha256: String,
    origin: LonLat,
    segs: Vec<Seg>,
    /// By node: the segments that end at it.
    at: Vec<Vec<u32>>,
    bans: BTreeSet<(u32, u32, u32)>,
    cells: BTreeMap<(i32, i32), Vec<u32>>,
}

/// A point taken to its street.
#[derive(Clone, Copy, Debug, PartialEq)]
pub struct Snap {
    pub seg: u32,
    /// How far along the segment from its first end, m.
    pub along_m: f64,
    pub at: LonLat,
    /// How far the point was from the street, m.
    pub off_m: f64,
}

/// The way from one point to another along the streets.
#[derive(Clone, Debug, PartialEq)]
pub struct RoadRoute {
    /// From the street point nearest the start to the street point nearest the end, thinned to
    /// its bends ([`THIN_M`]). Neither the start nor the end itself.
    pub pts: Vec<LonLat>,
    /// The distance along the streets, m.
    pub street_m: f64,
    /// How far the start and the end were from their streets, m.
    pub from_off_m: f64,
    pub to_off_m: f64,
}

impl RoadRoute {
    /// The whole trip's length from `from` to `to` by these points, m.
    pub fn trip_m(&self) -> f64 {
        self.street_m + self.from_off_m + self.to_off_m
    }
}

fn cell(x: f64, y: f64) -> (i32, i32) {
    ((x / CELL_M).floor() as i32, (y / CELL_M).floor() as i32)
}

/// The nearest point of the piece `p` to `q` to `(x, y)`: how far along the piece (0 to 1) and
/// how far away, m.
fn nearest_on(p: (f64, f64), q: (f64, f64), x: f64, y: f64) -> (f64, f64) {
    let (dx, dy) = (q.0 - p.0, q.1 - p.1);
    let l2 = dx * dx + dy * dy;
    let t = if l2 > 0.0 { (((x - p.0) * dx + (y - p.1) * dy) / l2).clamp(0.0, 1.0) } else { 0.0 };
    (t, (x - (p.0 + t * dx)).hypot(y - (p.1 + t * dy)))
}

impl Roads {
    /// The streets in a road file's text (the unzipped JSON).
    pub fn from_json(text: &str) -> Result<Roads, String> {
        let f: File = serde_json::from_str(text).map_err(|e| format!("road file: {e}"))?;
        if f.version != 1 {
            return Err(format!("road file: version {} (this build reads 1)", f.version));
        }
        let Some(first) = f.nodes.first() else { return Err("road file: no nodes".into()) };
        let origin = LonLat::new(first[0], first[1]);
        let n = f.nodes.len() as u32;
        let mut segs = Vec::with_capacity(f.segments.len());
        let mut at = vec![Vec::new(); f.nodes.len()];
        let mut cells: BTreeMap<(i32, i32), Vec<u32>> = BTreeMap::new();
        for (i, (a, b, class, oneway, way, mid)) in f.segments.into_iter().enumerate() {
            if a >= n || b >= n || usize::from(class) >= 9 {
                return Err(format!("road file: segment {i} names a node or a class the file does not have"));
            }
            let mut pts = vec![LonLat::from(f.nodes[a as usize])];
            pts.extend(mid.into_iter().map(LonLat::from));
            pts.push(LonLat::from(f.nodes[b as usize]));
            let xy: Vec<(f64, f64)> = pts.iter().map(|p| enu(origin, *p)).collect();
            let mut cum = vec![0.0];
            for w in pts.windows(2) {
                cum.push(cum[cum.len() - 1] + haversine_m(w[0], w[1]));
            }
            // every cell a piece passes through (pieces are short beside a cell: its box does)
            let mut seen = BTreeSet::new();
            for w in xy.windows(2) {
                let (c0, c1) = (cell(w[0].0.min(w[1].0), w[0].1.min(w[1].1)), cell(w[0].0.max(w[1].0), w[0].1.max(w[1].1)));
                for cx in c0.0..=c1.0 {
                    for cy in c0.1..=c1.1 {
                        if seen.insert((cx, cy)) {
                            cells.entry((cx, cy)).or_default().push(i as u32);
                        }
                    }
                }
            }
            at[a as usize].push(i as u32);
            if b != a {
                at[b as usize].push(i as u32);
            }
            segs.push(Seg { a, b, class, oneway: oneway != 0, way, pts, xy, cum });
        }
        Ok(Roads { name: f.name, sha256: sha256_hex(text.as_bytes()), origin, segs, at, bans: f.bans.into_iter().collect(), cells })
    }

    pub fn segments(&self) -> usize {
        self.segs.len()
    }

    /// The points of segment `i`, end to end.
    pub fn points(&self, i: u32) -> &[LonLat] {
        &self.segs[i as usize].pts
    }

    /// `p` taken to the nearest street that `open` allows, within [`SNAP_MAX_M`].
    pub fn snap(&self, p: LonLat, open: &dyn Fn(u32) -> bool) -> Option<Snap> {
        let (x, y) = enu(self.origin, p);
        let (cx, cy) = cell(x, y);
        let rings = (SNAP_MAX_M / CELL_M).ceil() as i32;
        let mut best: Option<(f64, u32, f64)> = None;
        for r in 0..=rings {
            // a nearer street cannot be in a farther ring than the best so far reaches
            if best.is_some_and(|(d, _, _)| d <= (f64::from(r) - 1.0) * CELL_M) {
                break;
            }
            for dx in -r..=r {
                for dy in -r..=r {
                    if dx.abs() != r && dy.abs() != r {
                        continue;
                    }
                    for &i in self.cells.get(&(cx + dx, cy + dy)).map_or(&[][..], Vec::as_slice) {
                        if !open(i) {
                            continue;
                        }
                        let s = &self.segs[i as usize];
                        for (k, w) in s.xy.windows(2).enumerate() {
                            let (t, d) = nearest_on(w[0], w[1], x, y);
                            let along = s.cum[k] + t * (s.cum[k + 1] - s.cum[k]);
                            if best.is_none_or(|(bd, bi, ba)| (d, i, along) < (bd, bi, ba)) {
                                best = Some((d, i, along));
                            }
                        }
                    }
                }
            }
        }
        let (d, i, along) = best.filter(|(d, _, _)| *d <= SNAP_MAX_M)?;
        Some(Snap { seg: i, along_m: along, at: self.point_at(i, along), off_m: d })
    }

    fn point_at(&self, i: u32, along: f64) -> LonLat {
        let s = &self.segs[i as usize];
        let k = s.cum.partition_point(|c| *c <= along).clamp(1, s.cum.len() - 1);
        let span = s.cum[k] - s.cum[k - 1];
        let t = if span > 0.0 { ((along - s.cum[k - 1]) / span).clamp(0.0, 1.0) } else { 0.0 };
        let (p, q) = (s.pts[k - 1], s.pts[k]);
        LonLat::new(p.lon + t * (q.lon - p.lon), p.lat + t * (q.lat - p.lat))
    }

    /// The points of segment `i` between `from` and `to` metres along it, both included, in the
    /// order driven.
    fn stretch(&self, i: u32, from: f64, to: f64) -> Vec<LonLat> {
        let s = &self.segs[i as usize];
        let (lo, hi) = (from.min(to), from.max(to));
        let mut out = vec![self.point_at(i, lo)];
        out.extend(s.cum.iter().zip(&s.pts).filter(|(c, _)| **c > lo && **c < hi).map(|(_, p)| *p));
        out.push(self.point_at(i, hi));
        if from > to {
            out.reverse();
        }
        out
    }

    /// The heading a segment is left on (`out`) or arrived on, degrees from east, driven towards
    /// its `b` end (`fwd`) or its `a` end.
    fn heading(&self, i: u32, fwd: bool, out: bool) -> f64 {
        let xy = &self.segs[i as usize].xy;
        let n = xy.len();
        // leaving a node: the first piece from that node; arriving: the last piece into it
        let (p, q) = match (fwd, out) {
            (true, true) => (xy[0], xy[1]),
            (true, false) => (xy[n - 2], xy[n - 1]),
            (false, true) => (xy[n - 1], xy[n - 2]),
            (false, false) => (xy[1], xy[0]),
        };
        (q.1 - p.1).atan2(q.0 - p.0).to_degrees()
    }

    fn ms(&self, i: u32, metres: f64, k: &RoadSpeeds) -> u64 {
        let v = k.mps[usize::from(self.segs[i as usize].class)].max(0.1);
        (metres / v * 1000.0).round() as u64
    }

    /// The quickest way from `from` to `to` over the streets `open` allows (a segment it refuses
    /// is not driven and not snapped to), thinned to at most `max_pts` points. None: a point is
    /// not near a street, or no way joins them.
    pub fn route(&self, from: LonLat, to: LonLat, k: &RoadSpeeds, open: &dyn Fn(u32) -> bool, max_pts: usize) -> Option<RoadRoute> {
        let s = self.snap(from, open)?;
        let t = self.snap(to, open)?;
        let (ss, ts) = (&self.segs[s.seg as usize], &self.segs[t.seg as usize]);
        // a state is a segment driven in a direction: 2 * segment, + 1 towards its first end
        let n = self.segs.len() * 2;
        const NONE: u32 = u32::MAX;
        let mut dist = vec![u64::MAX; n];
        let mut pred = vec![NONE; n];
        let mut heap = BinaryHeap::new();
        // the best way found into the end's segment: its cost, the state it arrives by, and the
        // state before it (NONE: the start's own segment)
        let mut best: Option<(u64, u32, u32)> = None;
        // along the start's own segment, when the end is on it the right way round
        if s.seg == t.seg {
            let ahead = t.along_m >= s.along_m;
            if ahead || !ss.oneway {
                let d = 2 * s.seg + u32::from(!ahead);
                best = Some((self.ms(s.seg, (t.along_m - s.along_m).abs(), k), d, NONE));
            }
        }
        let fwd = 2 * s.seg;
        dist[fwd as usize] = self.ms(s.seg, ss.len() - s.along_m, k);
        heap.push(Reverse((dist[fwd as usize], fwd)));
        if !ss.oneway {
            let back = fwd + 1;
            dist[back as usize] = self.ms(s.seg, s.along_m, k);
            heap.push(Reverse((dist[back as usize], back)));
        }
        while let Some(Reverse((c, d))) = heap.pop() {
            if c > dist[d as usize] {
                continue;
            }
            if best.is_some_and(|(b, _, _)| c >= b) {
                break;
            }
            let (i, to_b) = (d / 2, d % 2 == 0);
            let seg = &self.segs[i as usize];
            let node = if to_b { seg.b } else { seg.a };
            let arrive = self.heading(i, to_b, false);
            let ways_out = &self.at[node as usize];
            for &j in ways_out {
                let next = &self.segs[j as usize];
                if !open(j) || self.bans.contains(&(seg.way, node, next.way)) {
                    continue;
                }
                // each direction the next segment can be left this node by (both, for a loop)
                for out_b in [true, false] {
                    let starts = if out_b { next.a } else { next.b };
                    if starts != node || (!out_b && next.oneway) {
                        continue;
                    }
                    // back the way it came only where the street ends
                    if j == i && out_b != to_b && ways_out.len() > 1 {
                        continue;
                    }
                    let turn = (self.heading(j, out_b, true) - arrive).rem_euclid(360.0);
                    let turn = turn.min(360.0 - turn);
                    let c1 = c + if turn > TURN_DEG { (k.turn_s * 1000.0) as u64 } else { 0 };
                    let e = 2 * j + u32::from(!out_b);
                    if j == t.seg {
                        let part = if out_b { t.along_m } else { ts.len() - t.along_m };
                        let total = c1 + self.ms(j, part, k);
                        if best.is_none_or(|(b, bd, bp)| (total, e, d) < (b, bd, bp)) {
                            best = Some((total, e, d));
                        }
                    }
                    let c2 = c1 + self.ms(j, next.len(), k);
                    if c2 < dist[e as usize] {
                        dist[e as usize] = c2;
                        pred[e as usize] = d;
                        heap.push(Reverse((c2, e)));
                    }
                }
            }
        }
        let (_, last, before) = best?;
        // the states driven in full between the start's segment and the end's, first to last
        let mut chain = Vec::new();
        let mut d = before;
        while d != NONE {
            chain.push(d);
            d = pred[d as usize];
        }
        chain.reverse();
        let mut pts: Vec<LonLat> = Vec::new();
        let mut street_m = 0.0;
        let mut add = |piece: Vec<LonLat>, len: f64, pts: &mut Vec<LonLat>| {
            street_m += len;
            for p in piece {
                if pts.last().is_none_or(|q: &LonLat| q.e7() != p.e7()) {
                    pts.push(p);
                }
            }
        };
        if before == NONE {
            add(self.stretch(s.seg, s.along_m, t.along_m), (t.along_m - s.along_m).abs(), &mut pts);
        } else {
            for (n, d) in chain.iter().enumerate() {
                let (i, to_b) = (d / 2, d % 2 == 0);
                let len = self.segs[i as usize].len();
                let (a, b) = if to_b { (0.0, len) } else { (len, 0.0) };
                // the first is the start's own segment, driven from where the start is on it
                let a = if n == 0 { s.along_m } else { a };
                add(self.stretch(i, a, b), (b - a).abs(), &mut pts);
            }
            let (i, to_b) = (last / 2, last % 2 == 0);
            let a = if to_b { 0.0 } else { ts.len() };
            add(self.stretch(i, a, t.along_m), (t.along_m - a).abs(), &mut pts);
        }
        Some(RoadRoute { pts: thin(self.origin, &pts, max_pts.max(2)), street_m, from_off_m: s.off_m, to_off_m: t.off_m })
    }
}

/// `pts` with the points a straight line already passes within `tol` m of left out
/// (Douglas-Peucker), its ends kept.
fn thin_to(xy: &[(f64, f64)], tol: f64) -> Vec<usize> {
    let n = xy.len();
    if n <= 2 {
        return (0..n).collect();
    }
    let mut keep = vec![false; n];
    keep[0] = true;
    keep[n - 1] = true;
    let mut todo = vec![(0usize, n - 1)];
    while let Some((a, b)) = todo.pop() {
        let (mut worst, mut at) = (tol, None);
        for i in a + 1..b {
            let (_, d) = nearest_on(xy[a], xy[b], xy[i].0, xy[i].1);
            if d > worst {
                worst = d;
                at = Some(i);
            }
        }
        if let Some(i) = at {
            keep[i] = true;
            todo.push((a, i));
            todo.push((i, b));
        }
    }
    (0..n).filter(|i| keep[*i]).collect()
}

/// `pts` thinned to its bends within [`THIN_M`], coarser while it still has more than `max`.
fn thin(origin: LonLat, pts: &[LonLat], max: usize) -> Vec<LonLat> {
    let xy: Vec<(f64, f64)> = pts.iter().map(|p| enu(origin, *p)).collect();
    let mut tol = THIN_M;
    loop {
        let keep = thin_to(&xy, tol);
        if keep.len() <= max || tol > 200.0 {
            return keep.into_iter().map(|i| pts[i]).collect();
        }
        tol *= 1.5;
    }
}

/// The length of the way through `pts`, m.
pub fn polyline_m(pts: &[LonLat]) -> f64 {
    pts.windows(2).map(|w| haversine_m(w[0], w[1])).sum()
}

/// How far `p` is from the way through `pts`, m, and how far along the way its nearest point
/// is, m. None for fewer than two points.
pub fn off_route(pts: &[LonLat], p: LonLat) -> Option<(f64, f64)> {
    let origin = *pts.first()?;
    let (x, y) = enu(origin, p);
    let mut best: Option<(f64, f64)> = None;
    let mut along = 0.0;
    for w in pts.windows(2) {
        let (a, b) = (enu(origin, w[0]), enu(origin, w[1]));
        let len = (b.0 - a.0).hypot(b.1 - a.1);
        let (t, d) = nearest_on(a, b, x, y);
        if best.is_none_or(|(bd, _)| d < bd) {
            best = Some((d, along + t * len));
        }
        along += len;
    }
    best
}

#[cfg(test)]
mod tests {
    use super::*;

    /// A square of four blocks, 100 m a side (nodes 0..8, row by row from the south-west), every
    /// street two-way but the middle one going north (node 1 to 4 to 7), which is one way north.
    fn grid(bans: &str) -> Roads {
        let step = 100.0 / 111_320.0;
        let node = |i: usize| format!("[{:.7},{:.7}]", -122.0 + (i % 3) as f64 * step / 0.79, 37.0 + (i / 3) as f64 * step);
        let nodes: Vec<String> = (0..9).map(node).collect();
        // (a, b, class, oneway, way)
        let segs = [(0, 1, 6, 0, 0), (1, 2, 6, 0, 0), (3, 4, 6, 0, 1), (4, 5, 6, 0, 1), (6, 7, 6, 0, 2), (7, 8, 6, 0, 2), (0, 3, 6, 0, 3), (3, 6, 6, 0, 3), (1, 4, 6, 1, 4), (4, 7, 6, 1, 4), (2, 5, 6, 0, 5), (5, 8, 6, 0, 5)];
        let segs: Vec<String> = segs.iter().map(|(a, b, c, o, w)| format!("[{a},{b},{c},{o},{w},[]]")).collect();
        Roads::from_json(&format!(r#"{{"version":1,"name":"t","nodes":[{}],"segments":[{}],"bans":[{bans}]}}"#, nodes.join(","), segs.join(","))).expect("the test grid parses")
    }

    fn near(r: &Roads, node_a: u32, node_b: u32) -> LonLat {
        let s = r.segs.iter().find(|s| (s.a, s.b) == (node_a, node_b)).expect("a segment between the two nodes");
        LonLat::new((s.pts[0].lon + s.pts[1].lon) / 2.0, (s.pts[0].lat + s.pts[1].lat) / 2.0)
    }

    #[test]
    fn the_quickest_way_keeps_to_one_way_streets_bans_and_what_is_open() {
        let r = grid("");
        let k = RoadSpeeds::default();
        let all = |_: u32| true;
        // up the one-way street: straight, 100 m
        let up = r.route(near(&r, 1, 4), near(&r, 4, 7), &k, &all, 49).expect("a way");
        assert!((up.street_m - 100.0).abs() < 2.0, "{up:?}");
        // down it: not against the one way, so round two blocks (500 m)
        let down = r.route(near(&r, 4, 7), near(&r, 1, 4), &k, &all, 49).expect("a way");
        assert!((down.street_m - 500.0).abs() < 6.0, "{down:?}");
        assert_eq!(down, r.route(near(&r, 4, 7), near(&r, 1, 4), &k, &all, 49).expect("a way"), "the same way again");
        // a ban on the turn from the south street (way 0) into the middle street (way 4) at node 1
        let west = near(&r, 0, 1);
        let free = r.route(west, near(&r, 1, 4), &k, &all, 49).expect("a way");
        let banned = grid("[0,1,4]").route(west, near(&r, 1, 4), &k, &all, 49);
        assert!((free.street_m - 100.0).abs() < 2.0, "{free:?}");
        assert!(banned.is_none_or(|b| b.street_m > free.street_m + 100.0), "a banned turn is not made");
        // the middle cross street closed: a way round is longer, and never on it
        let cross: Vec<u32> = r.segs.iter().enumerate().filter(|(_, s)| s.way == 1).map(|(i, _)| i as u32).collect();
        let open = |i: u32| !cross.contains(&i);
        let direct = r.route(near(&r, 0, 3), near(&r, 2, 5), &k, &all, 49).expect("a way");
        let round = r.route(near(&r, 0, 3), near(&r, 2, 5), &k, &open, 49).expect("a way");
        assert!(round.street_m >= direct.street_m, "{direct:?} {round:?}");
        let mid = near(&r, 3, 4);
        assert!(off_route(&round.pts, mid).expect("a route").0 > 40.0, "the closed street is not driven: {round:?}");
    }
}
