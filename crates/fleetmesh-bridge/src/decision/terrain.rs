//! Land or water for the domain rule, from tidewater's sampling service.
//!
//! The engine asks its [`TerrainOracle`] synchronously, inside the decision lock. So the
//! bridge fetches an intent's waypoints first (async, `POST /v1/sample`), caches the
//! answers, and the oracle answers only from the cache. A waypoint the cache can't answer
//! makes the whole query fail, which the domain rule records as "not evaluated"
//! (`FLEETMESH_TIDEWATER_URL` unset, tidewater down, or a timeout): the documented path for a
//! missing terrain source, blocking only consequential kinds.
//!
//! Scenario time: tidewater only answers inside its scenario window, and the water depth
//! there depends on the tide. With `FLEETMESH_AT` set (as `make goldengate` does), the time asked
//! is `FLEETMESH_AT` plus the time since the bridge started (times `FLEETMESH_RATE`), the same
//! clock the vehicles' conditions run on; without it, the current time. Either way it is
//! clamped into the scenario window from `/v1/info`. The surface and depth each decision
//! read are logged with it, so replay doesn't depend on any of this.
//!
//! point moves with its track every second, so it alone is answered from the nearest
//! was and how far), and not at all when the samples that near disagree (a shoreline).
//! Rules 17: the points along each leg of a route are fetched from where the vehicles are just
//! before the decision (`fleetmesh_decide::route::along_points`); a point the vehicle's moving has
//! shifted since is answered from the nearest cached sample within
//! [`fleetmesh_decide::route::LEG_NEAR_M`] (the log says how far, per leg).
//!
//! Without tidewater, a baked land/water grid (`FLEETMESH_LAND_WATER_GRID`, world v3's H1; the
//! headless simulator gives it from its world) answers instead, at once and from the grid
//! alone: tidewater's water depth (water level minus elevation) sampled once on a regular grid
//! (eval/headless/bake_world.py, [`Grid`]). A waypoint is the depth there, bilinear between the
//! four samples around it (outside coverage next to a sample without data, as tidewater outside
//! samples that near disagree, as with the cache. The tide stays at the time it was baked. With
//! a tidewater URL the grid is not read: live behaves as before.

use std::collections::HashMap;
use std::io::Read;
use std::path::Path;
use std::sync::{Arc, Mutex};
use std::time::Duration;

use fleetmesh_decide::{Clock, LonLat, NearSample, Surface, TerrainOracle, Time};
use serde_json::Value;
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::TcpStream;

use crate::clock;

/// A cached answer is used this long; the tide moves the shoreline.
const CACHE_TTL_S: f64 = 600.0;
const TIMEOUT: Duration = Duration::from_secs(3);

/// The most points one request to tidewater asks (a route planner's grid can be thousands, and
/// each request has [`TIMEOUT`]).
const FETCH_CHUNK: usize = 2_000;
/// After tidewater fails, background fetches wait this long before asking again.
const BACKOFF_S: f64 = 5.0;

type Key = (i64, i64);

struct Cached {
    surface: Surface,
    at: f64,
}

/// The cached samples, and their keys by cell of [`CELL_E7`] (0.0005 degrees: about 55 m by 44 m at
/// the Gate), so the samples near a point are found without reading them all: rules 17 asks for
/// its legs every second.
#[derive(Default)]
struct Cache {
    map: HashMap<Key, Cached>,
    cells: HashMap<Key, Vec<Key>>,
}

/// [`Cache`]'s cell, in 1e-7 degrees.
const CELL_E7: i64 = 5_000;

impl Cache {
    fn cell(k: Key) -> Key {
        (k.0.div_euclid(CELL_E7), k.1.div_euclid(CELL_E7))
    }

    fn insert(&mut self, k: Key, c: Cached) {
        if self.map.insert(k, c).is_none() {
            self.cells.entry(Self::cell(k)).or_default().push(k);
        }
    }

    fn get(&self, k: &Key) -> Option<&Cached> {
        self.map.get(k)
    }

    /// Forget the answers older than [`CACHE_TTL_S`].
    fn retain_fresh(&mut self, now: f64) {
        self.map.retain(|_, c| now - c.at < CACHE_TTL_S);
        let map = &self.map;
        self.cells.retain(|_, ks| {
            ks.retain(|k| map.contains_key(k));
            !ks.is_empty()
        });
    }

    /// Every cached sample within `r_m` of `p`: how far, where, what it says.
    fn within(&self, p: LonLat, r_m: f64) -> Vec<(f64, LonLat, &Surface)> {
        let cell_m = CELL_E7 as f64 / 1e7 * 111_320.0;
        let di = (r_m / cell_m).ceil() as i64;
        let dj = (r_m / (cell_m * p.lat.to_radians().cos().max(0.01))).ceil() as i64;
        let (cj, ci) = Self::cell(p.e7());
        let mut out = Vec::new();
        for j in cj - dj..=cj + dj {
            for i in ci - di..=ci + di {
                for k in self.cells.get(&(j, i)).into_iter().flatten() {
                    let Some(c) = self.map.get(k) else { continue };
                    let q = LonLat::new(k.0 as f64 / 1e7, k.1 as f64 / 1e7);
                    let d = fleetmesh_decide::geo::haversine_m(p, q);
                    if d <= r_m {
                        out.push((d, q, &c.surface));
                    }
                }
            }
        }
        out
    }
}

pub struct Terrain {
    client: Option<Tidewater>,
    /// The baked land/water grid, read only without tidewater (module doc).
    grid: Option<Arc<Grid>>,
    /// The place's streets, when the run has a road file (`FLEETMESH_ROADS`): what a ground
    /// vehicle's delivery is routed along (bd fleetmesh-6y9).
    roads: Option<Arc<fleetmesh_decide::roads::Roads>>,
    cache: Mutex<Cache>,
    last_error: Mutex<Option<String>>,
    /// When tidewater last failed (wall s).
    failed_at: Mutex<Option<f64>>,
    /// Tests: a fixed land/water map instead of tidewater.
    #[cfg(test)]
    fixed: Option<fleetmesh_decide::PolygonTerrain>,
}

impl Terrain {
    #[cfg(test)]
    pub fn fixed(map: fleetmesh_decide::PolygonTerrain) -> Terrain {
        Terrain {
            client: None,
            grid: None,
            roads: None,
            cache: Mutex::default(),
            last_error: Mutex::new(None),
            failed_at: Mutex::new(None),
            fixed: Some(map),
        }
    }

    /// `url`: tidewater serve, e.g. `http://127.0.0.1:8774`; None: no terrain source.
    #[cfg(test)]
    pub fn new(url: Option<&str>) -> Terrain {
        Terrain::with_grid(url, None)
    }

    /// [`Terrain::new`], and without a tidewater URL the baked land/water grid at `grid` (its
    /// water depth, [`Grid`]) as the source; a grid that can't be read leaves no source, said
    /// once. With a URL the grid is not read.
    pub fn with_grid(url: Option<&str>, grid: Option<&Path>) -> Terrain {
        let (client, mut err) = match url.map(Tidewater::new) {
            None => (None, None),
            Some(Ok(c)) => (Some(c), None),
            Some(Err(e)) => (None, Some(e)),
        };
        let grid = match (url, grid) {
            (None, Some(p)) => match Grid::load(p) {
                Ok(g) => Some(Arc::new(g)),
                Err(e) => {
                    err = Some(format!("land/water grid: {e}"));
                    None
                }
            },
            _ => None,
        };
        if let Some(e) = &err {
            eprintln!("terrain: {e}; the domain rule will record \"not evaluated\"");
        }
        Terrain {
            client,
            grid,
            roads: None,
            cache: Mutex::default(),
            last_error: Mutex::new(err),
            failed_at: Mutex::new(None),
            #[cfg(test)]
            fixed: None,
        }
    }

    /// With the road file at `path` (gzipped JSON, eval/headless/bake_roads.py). One that does
    /// not load is said and left out: cars drive the straight line, as without one.
    pub fn with_roads(mut self, path: Option<&Path>) -> Terrain {
        let Some(path) = path else { return self };
        let read = || -> Result<fleetmesh_decide::roads::Roads, String> {
            let file = std::fs::File::open(path).map_err(|e| e.to_string())?;
            let mut text = String::new();
            flate2::read::GzDecoder::new(file).read_to_string(&mut text).map_err(|e| e.to_string())?;
            fleetmesh_decide::roads::Roads::from_json(&text)
        };
        match read() {
            Ok(r) => {
                eprintln!("roads: {} ({} segments, sha256 {})", path.display(), r.segments(), &r.sha256[..12]);
                self.roads = Some(Arc::new(r));
            }
            Err(e) => eprintln!("roads: {}: {e}; ground vehicles drive the straight line", path.display()),
        }
        self
    }

    pub fn roads(&self) -> Option<&Arc<fleetmesh_decide::roads::Roads>> {
        self.roads.as_ref()
    }

    pub fn configured(&self) -> bool {
        self.client.is_some() || self.grid.is_some()
    }

    /// Whether a prefetch can fetch anything: tidewater is asked (the baked grid answers under
    /// the lock as it is, with nothing to fetch first).
    pub fn fetches(&self) -> bool {
        self.client.is_some()
    }

    /// The baked grid answers (no tidewater): which, for the startup line.
    pub fn grid_source(&self) -> Option<String> {
        self.grid.as_ref().map(|g| g.source.clone())
    }

    /// Fetch whatever the cache can't answer exactly for these points (waypoints).
    pub async fn prefetch(&self, points: &[LonLat]) {
        self.fetch(points, 0.0).await;
    }

    /// Tidewater failed less than [`BACKOFF_S`] ago: a background fetch should wait.
    pub fn backing_off(&self) -> bool {
        let at = *self.failed_at.lock().unwrap_or_else(|e| e.into_inner());
        at.is_some_and(|t| clock::wall() - t < BACKOFF_S)
    }

    async fn fetch(&self, points: &[LonLat], skip_within_m: f64) {
        let Some(client) = &self.client else { return };
        let now = clock::wall();
        let missing: Vec<LonLat> = {
            let mut cache = self.cache.lock().unwrap_or_else(|e| e.into_inner());
            cache.retain_fresh(now);
            let mut seen = std::collections::HashSet::new();
            let close = |p: &LonLat| skip_within_m > 0.0 && !cache.within(*p, skip_within_m).is_empty();
            points
                .iter()
                .filter(|p| cache.get(&p.e7()).is_none() && !close(p) && seen.insert(p.e7()))
                .copied()
                .collect()
        };
        if missing.is_empty() {
            return;
        }
        // in requests of at most FETCH_CHUNK points (rules 22: a planner's grid is thousands)
        let mut result: Result<Vec<Surface>, String> = Ok(Vec::with_capacity(missing.len()));
        for chunk in missing.chunks(FETCH_CHUNK) {
            match client.sample(chunk).await {
                Ok(s) => {
                    if let Ok(all) = result.as_mut() {
                        all.extend(s);
                    }
                }
                Err(e) => {
                    result = Err(e);
                    break;
                }
            }
        }
        // one of this store's locks at a time, never one under another: the oracle reads the
        // cache and then the last error, under the decision lock
        match result {
            Ok(surfaces) => {
                {
                    let mut cache = self.cache.lock().unwrap_or_else(|e| e.into_inner());
                    for (p, surface) in missing.iter().zip(surfaces) {
                        cache.insert(p.e7(), Cached { surface, at: now });
                    }
                }
                *self.last_error.lock().unwrap_or_else(|e| e.into_inner()) = None;
                *self.failed_at.lock().unwrap_or_else(|e| e.into_inner()) = None;
            }
            Err(e) => {
                eprintln!("terrain: {e}");
                *self.last_error.lock().unwrap_or_else(|e| e.into_inner()) = Some(e);
                *self.failed_at.lock().unwrap_or_else(|e| e.into_inner()) = Some(clock::wall());
            }
        }
    }

    /// The synchronous oracle the engine calls: answers from the cache only.
    pub fn oracle(&self) -> CacheOracle<'_> {
        CacheOracle(self)
    }
}

pub struct CacheOracle<'a>(&'a Terrain);

impl TerrainOracle for CacheOracle<'_> {
    fn sample(&self, at: Time, points: &[LonLat]) -> Result<Vec<Surface>, String> {
        let t = self.0;
        #[cfg(test)]
        if let Some(map) = &t.fixed {
            return map.sample(at, points);
        }
        let _ = at; // tidewater is asked at scenario time when prefetching
        t.source()?;
        if let Some(g) = t.grid.as_ref().filter(|_| t.client.is_none()) {
            return Ok(points.iter().map(|p| g.surface(*p)).collect());
        }
        // the cache guard is dropped before `not_answered` takes the last error
        let found = {
            let cache = t.cache.lock().unwrap_or_else(|e| e.into_inner());
            points
                .iter()
                .map(|p| cache.get(&p.e7()).map(|c| c.surface.clone()))
                .collect::<Option<Vec<_>>>()
        };
        found.ok_or_else(|| t.not_answered("every waypoint"))
    }

    fn sample_near(&self, at: Time, p: LonLat, within_m: f64) -> Result<NearSample, String> {
        let t = self.0;
        #[cfg(test)]
        if t.fixed.is_some() {
            return self.sample(at, &[p]).map(|s| NearSample {
                surface: s[0].clone(),
                at: p,
                distance_m: 0.0,
            });
        }
        let _ = at;
        t.source()?;
        if let Some(g) = t.grid.as_ref().filter(|_| t.client.is_none()) {
            let near = g.samples_within(p, within_m);
            let near: Vec<(f64, LonLat, &Surface)> = near.iter().map(|(d, q, s)| (*d, *q, s)).collect();
            return nearest_agreeing(&near, within_m)
                .unwrap_or_else(|| Err(format!("no land/water grid sample within {within_m:.0} m of the effect point")));
        }
        // the cache guard is dropped before `not_answered` takes the last error
        let found = {
            let cache = t.cache.lock().unwrap_or_else(|e| e.into_inner());
            let near = cache.within(p, within_m);
            nearest_agreeing(&near, within_m)
        };
        found.ok_or_else(|| t.not_answered("the effect point"))?
    }

    /// Rules 17: the points along a route's legs. The grid answers each itself; the cache each
    /// from its own sample or, when the vehicle moved since they were fetched (the points are
    /// measured from the leg's far end, so each moved little), from the nearest cached sample
    /// within `within_m`, and says how far. A point with neither fails the query (not evaluated).
    fn sample_along(&self, at: Time, points: &[LonLat], within_m: f64) -> Result<Vec<NearSample>, String> {
        let t = self.0;
        #[cfg(test)]
        if t.fixed.is_some() {
            return self.sample(at, points).map(|s| {
                points
                    .iter()
                    .zip(s)
                    .map(|(p, surface)| NearSample { surface, at: *p, distance_m: 0.0 })
                    .collect()
            });
        }
        let _ = at;
        t.source()?;
        if let Some(g) = t.grid.as_ref().filter(|_| t.client.is_none()) {
            return Ok(points
                .iter()
                .map(|p| NearSample { surface: g.surface(*p), at: *p, distance_m: 0.0 })
                .collect());
        }
        // the cache guard is dropped before `not_answered` takes the last error
        let found = {
            let cache = t.cache.lock().unwrap_or_else(|e| e.into_inner());
            points
                .iter()
                .map(|p| match cache.get(&p.e7()) {
                    Some(c) => Some(NearSample { surface: c.surface.clone(), at: *p, distance_m: 0.0 }),
                    None => nearest_cached(&cache, *p, within_m),
                })
                .collect::<Option<Vec<_>>>()
        };
        found.ok_or_else(|| t.not_answered("every point along the route"))
    }
}

impl super::Decision {
    /// Whether each of `pts` is on the surface `uid`'s platform keeps to (water for a boat or a
    /// sub, land for a ground vehicle; true for an aircraft): a detour's waypoints before
    /// automation takes it (bd fleetmesh-3mq: a boat's detour round other traffic put its waypoint
    /// ashore, and the delivery that carried it was refused). Fetched first where tidewater
    /// answers; a point not answered is not on it.
    pub(super) async fn keeps_surface(&self, uid: &fleetmesh_decide::Uid, pts: &[LonLat]) -> bool {
        let Some(b) = super::snapshot::bridge_uid(uid) else { return true };
        let platform = self
            .fleet()
            .get(&b)
            .and_then(|c| c.read(|v| v.identity.as_ref().and_then(|i| i.str("platform")).map(str::to_string)))
            .and_then(|p| self.catalog.get(&p).cloned());
        let Some(need) = platform.and_then(|p| fleetmesh_decide::rules::required_surface(p.domain, p.autopilot)) else {
            return true;
        };
        self.terrain.prefetch(pts).await;
        let Ok(answers) = self.terrain.oracle().sample(self.clock.now(), pts) else { return false };
        answers.iter().all(|s| match s {
            Surface::Water { depth_m } => need == "water" && *depth_m > 0.0,
            Surface::Land => need == "land",
            Surface::OutsideCoverage => false,
        })
    }

    /// The waypoints of a delivery's detour that are still ahead of vehicle `b` on its way to
    /// `zone`: one it is already past (more than [`VIA_PASSED_M`] farther along from it toward the
    /// zone, or within that of it) is dropped with every one before it. A boat held for other
    /// traffic after its detour was sent back to the detour's waypoint behind it, and that leg was
    /// refused (bd fleetmesh-3mq).
    /// bd fleetmesh-6y9: the way along the streets for ground vehicle `b` from where it is to
    /// `to` (a drop zone, its base), as route points: from the street nearest it to the street
    /// nearest `to`, by [`fleetmesh_decide::roads::Roads::route`]. A street within
    /// [`STREET_CLEAR_M`] of a no-go area in force is not driven, nor one that leaves the approved
    /// areas (the geofence would hold the order for either). None: not a ground vehicle, no road
    /// file in this run, or no way (the order then goes as before, on the straight line, and the
    /// rules judge that).
    pub(super) fn street_way(&self, b: crate::vehicle::Uid, to: LonLat) -> Option<Vec<LonLat>> {
        let roads = self.terrain.roads()?;
        let (kind, pos) = self.world.vehicles().into_iter().find(|c| c.uid == b).map(|c| c.read(|v| (v.kind, v.pos)))?;
        if kind != Some(crate::mav::Kind::Ugv) {
            return None;
        }
        let (lat, lon) = pos?;
        let areas = self.areas();
        let now = self.clock.now();
        let closed: Vec<&fleetmesh_decide::areas::Area> = areas.no_go().filter(|a| a.active_at(now)).collect();
        let approved: Vec<&fleetmesh_decide::areas::Area> = areas.approved().collect();
        let memo = std::cell::RefCell::new(std::collections::BTreeMap::<u32, bool>::new());
        let open = |i: u32| -> bool {
            if let Some(o) = memo.borrow().get(&i) {
                return *o;
            }
            let pts = roads.points(i);
            // its points and points between them, no more than STREET_STEP_M apart
            let mut sampled = Vec::new();
            for w in pts.windows(2) {
                let n = (fleetmesh_decide::geo::haversine_m(w[0], w[1]) / STREET_STEP_M).ceil().max(1.0) as usize;
                sampled.extend((0..n).map(|k| {
                    let t = k as f64 / n as f64;
                    LonLat::new(w[0].lon + t * (w[1].lon - w[0].lon), w[0].lat + t * (w[1].lat - w[0].lat))
                }));
            }
            sampled.extend(pts.last().copied());
            let o = sampled.iter().all(|p| {
                (approved.is_empty() || approved.iter().any(|a| a.contains(*p)))
                    && !closed.iter().any(|a| a.contains(*p) || fleetmesh_decide::geo::boundary_distance(*p, a) <= STREET_CLEAR_M)
            });
            memo.borrow_mut().insert(i, o);
            o
        };
        let from = LonLat::new(lon, lat);
        let way = roads.route(from, to, &fleetmesh_decide::roads::RoadSpeeds::default(), &open, STREET_MAX_POINTS)?;
        // already there, or nearer than the streets are (a stand at its own kerb): straight
        if fleetmesh_decide::geo::haversine_m(from, to) <= way.from_off_m + way.to_off_m {
            return None;
        }
        Some(way.pts)
    }

    /// bd fleetmesh-6y9: `req` as it is proposed: an order that sends one ground vehicle somewhere
    /// and names no way there (a pickup, a deliver, a return to a named hub, a transit to one
    /// point) is given the way along the streets ([`Self::street_way`]), whoever asks: the
    /// dispatcher, a person at the console, an agent. Anything else, and any order where there is
    /// no road file or no way, is `req` itself.
    pub(super) fn by_street<'a>(&self, req: &'a super::IntentRequest) -> std::borrow::Cow<'a, super::IntentRequest> {
        use std::borrow::Cow;
        let p = &req.params;
        let ll = |a: [f64; 2]| LonLat::new(a[0], a[1]);
        let given = p.route.as_deref().unwrap_or(&[]);
        let hub_at = |id: &String| p.at.map(ll).or_else(|| self.places.hubs.get(id).map(|h| h.at()));
        let [uid] = req.uids.as_slice() else { return Cow::Borrowed(req) };
        // a pickup and a return name their way from rules 39
        if matches!(req.task.as_str(), "pickup" | "return_to_hub") && !self.rules.at_least(fleetmesh_decide::STREET_WAY_SINCE) {
            return Cow::Borrowed(req);
        }
        let to = match req.task.as_str() {
            "deliver" if given.is_empty() => p.drop_zone.as_ref().and_then(|z| self.places.drop_zones.get(z)).map(|z| z.at()),
            "pickup" if given.is_empty() => match &p.site {
                Some(super::SiteParam::Id(id)) => hub_at(id),
                Some(super::SiteParam::Point(pt)) => Some(ll(*pt)),
                None => None,
            },
            "return_to_hub" if given.is_empty() => p
                .hub
                .as_ref()
                .or(match &p.site {
                    Some(super::SiteParam::Id(i)) => Some(i),
                    _ => None,
                })
                .and_then(hub_at),
            "transit" if given.len() == 1 => Some(ll(given[0])),
            _ => None,
        };
        let Some(way) = to.and_then(|to| self.street_way(*uid, to)).filter(|w| !w.is_empty()) else { return Cow::Borrowed(req) };
        let mut r = req.clone();
        let mut pts: Vec<[f64; 2]> = way.iter().map(|p| [p.lon, p.lat]).collect();
        pts.extend(given.iter().copied());
        r.params.route = Some(pts);
        Cow::Owned(r)
    }

    pub(super) fn via_ahead(&self, b: crate::vehicle::Uid, zone: &str, via: Vec<LonLat>) -> Vec<LonLat> {
        let pos = self.world.vehicles().into_iter().find(|c| c.uid == b).and_then(|c| c.read(|v| v.pos));
        let (Some((lat, lon)), Some(dest)) = (pos, self.places.drop_zones.get(zone).map(|z| z.at())) else {
            return via;
        };
        let here = LonLat::new(lon, lat);
        let passed = via.iter().rposition(|p| {
            let (de, dn) = fleetmesh_decide::geo::enu(*p, dest);
            let (he, hn) = fleetmesh_decide::geo::enu(*p, here);
            let len = de.hypot(dn).max(1.0);
            (he * de + hn * dn) / len > VIA_PASSED_M || he.hypot(hn) <= VIA_PASSED_M
        });
        match passed {
            Some(i) => via[i + 1..].to_vec(),
            None => via,
        }
    }
}

/// How far past a detour's waypoint toward its zone a vehicle counts as past it, and how near it
/// counts as at it, m (a boat's waypoint radius, sim/params/boat.parm `WP_RADIUS`, with room).
const VIA_PASSED_M: f64 = 30.0;

/// bd fleetmesh-6y9: how far a street a car is routed along keeps from a no-go area in force, m:
/// past the geofence's buffer for a ground vehicle and the margin within which the planner would
/// route the leg again by its grid (`plan::NEAR_MARGIN_M`), so a street way is never replanned
/// off the street.
const STREET_CLEAR_M: f64 = 30.0;

/// How far apart a street's points are judged against the areas, m.
const STREET_STEP_M: f64 = 15.0;

/// The most route points a street way carries: a delivery order names at most 49 before its drop
/// zone (`intent::MAX_TRANSIT_POINTS`).
const STREET_MAX_POINTS: usize = 48;

/// The nearest cached sample within `within_m` of `p` (ties: the smaller key).
fn nearest_cached(cache: &Cache, p: LonLat, within_m: f64) -> Option<NearSample> {
    cache
        .within(p, within_m)
        .into_iter()
        .min_by(|a, b| a.0.total_cmp(&b.0).then(a.1.e7().cmp(&b.1.e7())))
        .map(|(d, q, s)| NearSample { surface: s.clone(), at: q, distance_m: d })
}

impl Terrain {
    /// `Err` when there is no terrain source at all.
    fn source(&self) -> Result<(), String> {
        if self.client.is_some() || self.grid.is_some() {
            return Ok(());
        }
        let why = self
            .last_error
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone();
        Err(why.unwrap_or_else(|| "no terrain source (FLEETMESH_TIDEWATER_URL is not set)".into()))
    }

    fn not_answered(&self, what: &str) -> String {
        let why = self
            .last_error
            .lock()
            .unwrap_or_else(|e| e.into_inner())
            .clone();
        format!(
            "tidewater did not answer for {what} ({})",
            why.unwrap_or_else(|| "not fetched".into())
        )
    }
}

/// The nearest of the samples within `within_m` (`None`: there are none), unless they
/// disagree on land, water or coverage (a shoreline, or a coverage edge): then `Err`.
fn nearest_agreeing(
    near: &[(f64, LonLat, &Surface)],
    within_m: f64,
) -> Option<Result<NearSample, String>> {
    let (d, q, s) = near.iter().min_by(|a, b| a.0.total_cmp(&b.0))?;
    if let Some((d2, _, other)) = near.iter().find(|(_, _, o)| !s.same_kind(o)) {
        return Some(Err(format!(
            "samples within {within_m:.0} m of the effect point disagree ({} at {d:.0} m, {} at {d2:.0} m): a shoreline, not evaluated",
            kind(s),
            kind(other)
        )));
    }
    Some(Ok(NearSample {
        surface: (*s).clone(),
        at: *q,
        distance_m: *d,
    }))
}

fn kind(s: &Surface) -> &'static str {
    match s {
        Surface::Water { .. } => "water",
        Surface::Land => "land",
        Surface::OutsideCoverage => "outside coverage",
    }
}

/// A baked grid's header (eval/headless/bake_world.py): the first sample's `lat0`, `lon0`, the
/// spacing `dlat`, `dlon` (degrees), the size `nlat` x `nlon`, `scale` metres a unit and the
/// `nodata` value (where tidewater had no data).
#[derive(Debug, Clone, serde::Deserialize)]
pub struct GridHeader {
    pub lat0: f64,
    pub lon0: f64,
    pub dlat: f64,
    pub dlon: f64,
    pub nlat: usize,
    pub nlon: usize,
    pub scale: f64,
    pub nodata: i16,
}

/// A baked grid: gzip of one JSON header line ([`GridHeader`]), then `nlat x nlon`
/// little-endian i16 row by row from the south-west. The world's land/water grid holds
/// tidewater's water depth (water level minus elevation: above 0 water, else land), its surface
/// grid the surface height the headless link emulator's terrain line of sight reads
/// (crates/fleetmesh-headless/src/sim/terrain.rs, which reads it with this).
pub struct Grid {
    pub h: GridHeader,
    data: Vec<i16>,
    /// The file it was read from (said at startup).
    pub source: String,
}

impl Grid {
    pub fn load(path: &Path) -> Result<Grid, String> {
        let file = std::fs::File::open(path).map_err(|e| format!("{}: {e}", path.display()))?;
        let mut raw = Vec::new();
        flate2::read::GzDecoder::new(file)
            .read_to_end(&mut raw)
            .map_err(|e| format!("{}: {e}", path.display()))?;
        let nl = raw
            .iter()
            .position(|b| *b == b'\n')
            .ok_or_else(|| format!("{}: no header line", path.display()))?;
        let h: GridHeader =
            serde_json::from_slice(&raw[..nl]).map_err(|e| format!("{}: header: {e}", path.display()))?;
        let body = &raw[nl + 1..];
        if body.len() != h.nlat * h.nlon * 2 {
            return Err(format!(
                "{}: {} bytes of samples for a {}x{} grid",
                path.display(),
                body.len(),
                h.nlat,
                h.nlon
            ));
        }
        let data = body
            .as_chunks::<2>()
            .0
            .iter()
            .map(|c| i16::from_le_bytes(*c))
            .collect();
        Ok(Grid {
            h,
            data,
            source: path.display().to_string(),
        })
    }

    fn at(&self, i: usize, j: usize) -> Option<f64> {
        let v = *self.data.get(i * self.h.nlon + j)?;
        (v != self.h.nodata).then(|| f64::from(v) * self.h.scale)
    }

    /// The value at a point, bilinear between the four samples around it; None outside the
    /// grid or next to a sample without data (as tidewater outside its DEM).
    pub fn height(&self, lat: f64, lon: f64) -> Option<f64> {
        let y = (lat - self.h.lat0) / self.h.dlat;
        let x = (lon - self.h.lon0) / self.h.dlon;
        if !(y >= 0.0 && x >= 0.0) {
            return None;
        }
        let (i, j) = (y.floor() as usize, x.floor() as usize);
        if i + 1 >= self.h.nlat || j + 1 >= self.h.nlon {
            return None;
        }
        let (fy, fx) = (y - i as f64, x - j as f64);
        let a = self.at(i, j)?;
        let b = self.at(i, j + 1)?;
        let c = self.at(i + 1, j)?;
        let d = self.at(i + 1, j + 1)?;
        Some((a * (1.0 - fx) + b * fx) * (1.0 - fy) + (c * (1.0 - fx) + d * fx) * fy)
    }

    /// What a land/water grid says is at a point: water as deep as its depth there, land, or
    /// outside coverage (tidewater's `surface`).
    pub fn surface(&self, p: LonLat) -> Surface {
        depth_surface(self.height(p.lat, p.lon))
    }

    /// Every sample of a land/water grid within `r_m` of `p`: how far, where, what it says.
    pub fn samples_within(&self, p: LonLat, r_m: f64) -> Vec<(f64, LonLat, Surface)> {
        let h = &self.h;
        let reach = |d_deg: f64| (r_m / (d_deg * 111_320.0)).ceil() as i64 + 1;
        let (di, dj) = (reach(h.dlat), reach(h.dlon * p.lat.to_radians().cos().max(0.01)));
        let ci = ((p.lat - h.lat0) / h.dlat).round() as i64;
        let cj = ((p.lon - h.lon0) / h.dlon).round() as i64;
        let mut out = Vec::new();
        for i in (ci - di).max(0)..=(ci + di).min(h.nlat as i64 - 1) {
            for j in (cj - dj).max(0)..=(cj + dj).min(h.nlon as i64 - 1) {
                let q = LonLat::new(h.lon0 + j as f64 * h.dlon, h.lat0 + i as f64 * h.dlat);
                let d = fleetmesh_decide::geo::haversine_m(p, q);
                if d <= r_m {
                    out.push((d, q, depth_surface(self.at(i as usize, j as usize))));
                }
            }
        }
        out
    }
}

/// A water depth as tidewater's surface: none is outside coverage, above 0 water, else land.
fn depth_surface(depth_m: Option<f64>) -> Surface {
    match depth_m {
        None => Surface::OutsideCoverage,
        Some(d) if d > 0.0 => Surface::Water { depth_m: d },
        Some(_) => Surface::Land,
    }
}

/// Water conditions at a point, for the drift of a silent surface vehicle
/// (`crate::estimate`): the current and the wind, [east, north] m/s; None outside the
/// scenario area or when tidewater has no figure.
#[derive(Debug, Clone, Copy, Default, PartialEq)]
pub struct Water {
    pub in_area: bool,
    pub current_en: Option<[f64; 2]>,
    pub wind_en: Option<[f64; 2]>,
}

/// Tidewater's conditions answered in process, from files, by whoever runs the bridge's code
/// without `tidewater serve` (the headless simulator: crates/fleetmesh-headless `sim::water`, bd
/// fleetmesh-ivb.15). Each answer is a `/v1/sample` sample (`elevation_m`, `water_level_m`,
/// `water_depth_m`, `current_east`, `current_north`, `wind_east`, `wind_north`; null where it has
/// none, `elevation_m` null outside its area) at scenario time `t_unix`.
pub trait LocalConditions: Send + Sync {
    fn sample(&self, points: &[LonLat], t_unix: f64) -> Vec<Value>;
}

/// The conditions in process, when installed ([`set_local_conditions`]); none in a live bridge.
static LOCAL: Mutex<Option<Arc<dyn LocalConditions>>> = Mutex::new(None);

/// Install (or with None remove) the in-process conditions [`Tidewater::from_env`] answers from
/// when `FLEETMESH_TIDEWATER_URL` is not set: the delivery feed's tide, current and depth, and the
/// silent-vehicle estimate's water. Only the headless simulator installs any.
#[cfg_attr(not(fleetmesh_headless), allow(dead_code))]
pub fn set_local_conditions(src: Option<Arc<dyn LocalConditions>>) {
    *LOCAL.lock().unwrap_or_else(|e| e.into_inner()) = src;
}

/// `POST /v1/sample` against `tidewater serve`, or the in-process conditions in its place.
pub(crate) struct Tidewater {
    addr: String,
    /// (scenario start, real start, rate) when `FLEETMESH_AT` is set
    at: Option<(f64, f64, f64)>,
    range: tokio::sync::OnceCell<Option<(f64, f64)>>,
    /// Answered in process at the bridge's clock ([`LocalConditions`]), not over HTTP.
    local: Option<Arc<dyn LocalConditions>>,
}

impl Tidewater {
    fn new(url: &str) -> Result<Tidewater, String> {
        let rest = url
            .strip_prefix("http://")
            .ok_or_else(|| format!("FLEETMESH_TIDEWATER_URL {url:?} must start with http://"))?;
        let host = rest.split('/').next().unwrap_or(rest).trim();
        if host.is_empty() {
            return Err(format!("FLEETMESH_TIDEWATER_URL {url:?} has no host"));
        }
        let addr = if host.contains(':') {
            host.to_string()
        } else {
            format!("{host}:80")
        };
        // the scenario clock as every process reads it (fleetmesh_space::scenario_clock; the
        // bridge refused anything else at startup)
        let at = fleetmesh_space::scenario_clock::from_env()
            .ok()
            .and_then(|s| Some((s.at_unix()?, clock::wall(), s.rate)));
        Ok(Tidewater {
            addr,
            at,
            range: tokio::sync::OnceCell::new(),
            local: None,
        })
    }

    async fn scenario_t(&self) -> f64 {
        let now = clock::wall();
        let t = match self.at {
            Some((at, start, rate)) => at + (now - start) * rate,
            None => now,
        };
        let range = self
            .range
            .get_or_init(|| async {
                let (status, body) = request(&self.addr, "GET", "/v1/info", None).await.ok()?;
                let v: Value = serde_json::from_slice(&body)
                    .ok()
                    .filter(|_| status == 200)?;
                let r = &v["time_range"];
                Some((r["start_unix"].as_f64()?, r["end_unix"].as_f64()?))
            })
            .await;
        match range {
            Some((a, b)) => t.clamp(*a, *b),
            None => t,
        }
    }

    /// The client the silent-vehicle estimate's water sampler and the delivery feed use, from
    /// `FLEETMESH_TIDEWATER_URL`; without one the in-process conditions where they are installed
    /// ([`set_local_conditions`]), else None (the estimate then says so).
    pub(crate) fn from_env() -> Option<Tidewater> {
        let Ok(url) = std::env::var("FLEETMESH_TIDEWATER_URL") else {
            let local = LOCAL.lock().unwrap_or_else(|e| e.into_inner()).clone()?;
            return Some(Tidewater { addr: String::new(), at: None, range: tokio::sync::OnceCell::new(), local: Some(local) });
        };
        match Tidewater::new(url.trim()) {
            Ok(c) => Some(c),
            Err(e) => {
                eprintln!("water sampler: {e}");
                None
            }
        }
    }

    /// Current and wind at each point.
    pub(crate) async fn water(&self, points: &[LonLat]) -> Result<Vec<Water>, String> {
        Ok(self.sample_raw(points).await?.iter().map(water).collect())
    }

    /// The raw samples at `points`: level, depth, ground, current and wind (tidewater's own
    /// fields), at the scenario's time.
    pub(crate) async fn conditions(&self, points: &[LonLat]) -> Result<Vec<Value>, String> {
        self.sample_raw(points).await
    }

    async fn sample(&self, points: &[LonLat]) -> Result<Vec<Surface>, String> {
        Ok(self.sample_raw(points).await?.iter().map(surface).collect())
    }

    async fn sample_raw(&self, points: &[LonLat]) -> Result<Vec<Value>, String> {
        if let Some(local) = &self.local {
            // the bridge's clock is the scenario's where the conditions are in process
            let s = local.sample(points, clock::wall());
            return if s.len() == points.len() { Ok(s) } else { Err("the in-process conditions answered the wrong number of samples".into()) };
        }
        let t = self.scenario_t().await;
        let pts: Vec<Value> = points
            .iter()
            .map(|p| serde_json::json!([p.lat, p.lon, null]))
            .collect();
        let body = serde_json::json!({ "t": t, "points": pts }).to_string();
        let (status, resp) =
            request(&self.addr, "POST", "/v1/sample", Some(body.as_bytes())).await?;
        let v: Value =
            serde_json::from_slice(&resp).map_err(|e| format!("tidewater reply: {e}"))?;
        if status != 200 {
            return Err(format!(
                "tidewater status {status}: {}",
                v["error"].as_str().unwrap_or("?")
            ));
        }
        let samples = v["samples"]
            .as_array()
            .filter(|s| s.len() == points.len())
            .ok_or("tidewater reply has the wrong number of samples")?;
        Ok(samples.clone())
    }
}

fn water(s: &Value) -> Water {
    let pair = |e: &str, n: &str| Some([s[e].as_f64()?, s[n].as_f64()?]);
    Water {
        in_area: !s["elevation_m"].is_null(),
        current_en: pair("current_east", "current_north"),
        wind_en: pair("wind_east", "wind_north"),
    }
}

/// `elevation_m: null` is outside coverage; `water_depth_m > 0` is water; else land.
fn surface(s: &Value) -> Surface {
    if s["elevation_m"].is_null() {
        return Surface::OutsideCoverage;
    }
    match s["water_depth_m"].as_f64() {
        Some(d) if d > 0.0 => Surface::Water { depth_m: d },
        _ => Surface::Land,
    }
}

/// One HTTP/1.1 request with `Connection: close`, read to the end (tidewater is local).
async fn request(
    addr: &str,
    method: &str,
    path: &str,
    body: Option<&[u8]>,
) -> Result<(u16, Vec<u8>), String> {
    let work = async {
        let mut s = TcpStream::connect(addr)
            .await
            .map_err(|e| format!("tidewater {addr}: {e}"))?;
        let b = body.unwrap_or(&[]);
        let head = format!(
            "{method} {path} HTTP/1.1\r\nHost: {addr}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
            b.len()
        );
        s.write_all(head.as_bytes())
            .await
            .map_err(|e| e.to_string())?;
        s.write_all(b).await.map_err(|e| e.to_string())?;
        let mut raw = Vec::new();
        s.read_to_end(&mut raw).await.map_err(|e| e.to_string())?;
        parse_response(&raw)
    };
    tokio::time::timeout(TIMEOUT, work)
        .await
        .map_err(|_| format!("tidewater {addr}: timeout"))?
}

fn parse_response(raw: &[u8]) -> Result<(u16, Vec<u8>), String> {
    let split = raw
        .windows(4)
        .position(|w| w == b"\r\n\r\n")
        .ok_or("incomplete HTTP response")?;
    let head = String::from_utf8_lossy(&raw[..split]).to_ascii_lowercase();
    let status = head
        .lines()
        .next()
        .and_then(|l| l.split_whitespace().nth(1))
        .and_then(|c| c.parse::<u16>().ok())
        .ok_or("bad HTTP status line")?;
    let body = &raw[split + 4..];
    if !head.contains("transfer-encoding: chunked") {
        return Ok((status, body.to_vec()));
    }
    let mut out = Vec::new();
    let mut rest = body;
    loop {
        let nl = rest
            .windows(2)
            .position(|w| w == b"\r\n")
            .ok_or("bad chunk framing")?;
        let size_text = String::from_utf8_lossy(&rest[..nl]).to_string();
        let size = usize::from_str_radix(size_text.split(';').next().unwrap_or("").trim(), 16)
            .map_err(|_| "bad chunk size")?;
        rest = &rest[nl + 2..];
        if size == 0 {
            return Ok((status, out));
        }
        if rest.len() < size {
            return Err("truncated chunk".into());
        }
        out.extend_from_slice(&rest[..size]);
        rest = rest.get(size + 2..).unwrap_or(&[]);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    /// Review B1: the oracle (under the decision lock) never holds the cache while it takes
    /// the last error. A writer that holds the last error and then wants the cache (as
    /// `fetch` once did) deadlocked against a lookup that missed; now the lookup lets the
    /// cache go first, for both kinds of query.
    #[test]
    fn the_oracle_never_holds_the_cache_while_taking_the_last_error() {
        use std::sync::Arc;
        use std::sync::mpsc::channel;
        let t = Arc::new(Terrain::new(Some("http://127.0.0.1:9")));
        assert!(t.configured());
        for near in [false, true] {
            let (held_tx, held_rx) = channel();
            let writer = {
                let t = t.clone();
                std::thread::spawn(move || {
                    let _err = t.last_error.lock().unwrap_or_else(|e| e.into_inner());
                    held_tx.send(()).ok();
                    std::thread::sleep(Duration::from_millis(300));
                    let _cache = t.cache.lock().unwrap_or_else(|e| e.into_inner());
                })
            };
            held_rx.recv().expect("the writer holds the last error");
            let (done_tx, done_rx) = channel();
            let reader = {
                let t = t.clone();
                std::thread::spawn(move || {
                    let p = LonLat::new(-122.49, 37.81);
                    let r = if near {
                        t.oracle().sample_near(Time(0), p, 50.0).map(|_| ())
                    } else {
                        t.oracle().sample(Time(0), &[p]).map(|_| ())
                    };
                    done_tx.send(r.is_err()).ok();
                })
            };
            let missed = done_rx
                .recv_timeout(Duration::from_secs(10))
                .expect("no deadlock: the oracle held the cache while taking the last error");
            assert!(missed, "nothing cached: the lookup says so");
            writer.join().expect("writer");
            reader.join().expect("reader");
        }
    }

    #[test]
    fn water_from_samples() {
        let s = serde_json::json!({"elevation_m": -20.0, "water_depth_m": 21.0,
            "current_east": 1.2, "current_north": -0.4, "wind_east": 5.0, "wind_north": 0.0});
        assert_eq!(
            water(&s),
            Water { in_area: true, current_en: Some([1.2, -0.4]), wind_en: Some([5.0, 0.0]) }
        );
        let out = serde_json::json!({"elevation_m": null, "water_depth_m": null});
        assert_eq!(water(&out), Water::default());
    }

    #[test]
    fn surfaces_from_samples() {
        let s = |v: Value| surface(&v);
        assert_eq!(
            s(serde_json::json!({"elevation_m": null, "water_depth_m": null})),
            Surface::OutsideCoverage
        );
        assert_eq!(
            s(serde_json::json!({"elevation_m": -12.0, "water_depth_m": 13.5})),
            Surface::Water { depth_m: 13.5 }
        );
        assert_eq!(
            s(serde_json::json!({"elevation_m": 20.0, "water_depth_m": 0.0})),
            Surface::Land
        );
    }

    #[test]
    fn no_source_is_an_error_the_rule_records_as_not_evaluated() {
        let t = Terrain::new(None);
        let r = t.oracle().sample(Time(0), &[LonLat::new(-122.47, 37.82)]);
        assert!(r.is_err_and(|e| e.contains("FLEETMESH_TIDEWATER_URL")));
    }

    /// A 3 x 4 land/water grid at 0.001 degrees: water depth in decimetres, the west column
    /// land, the north-east sample without data.
    fn small_grid(dir: &Path) -> std::path::PathBuf {
        use std::io::Write;
        let header = serde_json::json!({"lat0": 37.80, "lon0": -122.50, "dlat": 0.001, "dlon": 0.001,
            "nlat": 3, "nlon": 4, "scale": 0.1, "nodata": -32768});
        let rows: [[i16; 4]; 3] = [[-50, 100, 120, 140], [-40, 110, 130, 150], [-30, 120, 140, -32768]];
        let mut raw = format!("{header}\n").into_bytes();
        for r in rows {
            for v in r {
                raw.extend_from_slice(&v.to_le_bytes());
            }
        }
        let path = dir.join("lw.grid.gz");
        let mut gz = flate2::write::GzEncoder::new(Vec::new(), flate2::Compression::default());
        gz.write_all(&raw).expect("gzip");
        std::fs::write(&path, gz.finish().expect("gzip")).expect("write");
        path
    }

    /// H1: without tidewater the baked grid answers the domain rule: water as deep as the grid
    /// from the nearest sample unless the samples near it disagree (a shoreline). With a URL the
    /// grid is not read (live as before), and no grid is no source.
    #[test]
    fn the_land_water_grid_answers_without_tidewater() {
        let dir = std::env::temp_dir().join(format!("fleetmesh-lw-{}", std::process::id()));
        std::fs::create_dir_all(&dir).expect("dir");
        let path = small_grid(&dir);
        let t = Terrain::with_grid(None, Some(&path));
        assert!(t.configured());
        assert!(t.grid_source().is_some_and(|s| s.ends_with("lw.grid.gz")));
        let o = t.oracle();
        let water = LonLat::new(-122.4985, 37.8005);
        let land = LonLat::new(-122.50, 37.801);
        let out = LonLat::new(-122.40, 37.80);
        let edge = LonLat::new(-122.4975, 37.8015); // next to the sample without data
        let got = o.sample(Time(0), &[water, land, out, edge]).expect("answered");
        match &got[0] {
            Surface::Water { depth_m } => assert!((depth_m - 11.5).abs() < 0.01, "{depth_m}"),
            s => panic!("{s:?}"),
        }
        assert_eq!(got[1], Surface::Land);
        assert_eq!(got[2], Surface::OutsideCoverage);
        assert_eq!(got[3], Surface::OutsideCoverage);
        let n = o.sample_near(Time(0), LonLat::new(-122.498, 37.801), 50.0).expect("near");
        assert!(matches!(n.surface, Surface::Water { .. }));
        assert!(n.distance_m < 1.0, "{}", n.distance_m);
        // on the shoreline: land and water both within reach
        let e = o.sample_near(Time(0), LonLat::new(-122.4995, 37.801), 80.0).expect_err("shoreline");
        assert!(e.contains("shoreline"), "{e}");
        // with tidewater the grid is not read; no grid and no tidewater: no source
        assert!(Terrain::with_grid(Some("http://127.0.0.1:9"), Some(&path)).grid_source().is_none());
        let none = Terrain::with_grid(None, None);
        assert!(!none.configured());
        assert!(none.oracle().sample(Time(0), &[water]).is_err());
        // a grid that can't be read is no source, and says why
        let bad = Terrain::with_grid(None, Some(&dir.join("missing.gz")));
        assert!(!bad.configured());
        let e = bad.oracle().sample(Time(0), &[water]).expect_err("no source");
        assert!(e.contains("land/water grid"), "{e}");
        std::fs::remove_dir_all(&dir).ok();
    }

    #[test]
    fn chunked_and_plain_responses() {
        let plain = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}";
        assert_eq!(parse_response(plain), Ok((200, b"{}".to_vec())));
        let chunked = b"HTTP/1.1 400 Bad\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n";
        assert_eq!(parse_response(chunked), Ok((400, b"{}".to_vec())));
    }
}
