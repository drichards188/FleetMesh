//! The disruptions of the bridge's own world model (docs/design/disruptions.md sections 3 and 4):
//! what the scenario's events file says goes wrong in the world the bridge simulates for itself
//! (the drop zones' looks, the weather, its own hubs, the notices of the airspace authority), and
//! the record, by value, of every disruption of a run.
//!
//! The events file is read by three processes, each taking what is its own: the link emulator its
//! `[[event]]` link effects, the stand-ins their GNSS effects and the vehicles' `[[hazard]]`,
//! `[[fault]]` and `[[obstacle]]` tables (crates/fleetmesh-standins hazard.rs), and the bridge:
//!
//! - **`[[hazard]]` per `delivery`** (`effect = { delivery = "failed_attempt" }`): each delivery
//!   attempt draws, from the scenario's seed, the parcel and the attempt, whether the drop point is
//!   unusable when the vehicle gets there (an obstruction on it, a gate shut, nobody to take a
//!   hand-over: 3 to 8% of first attempts in vendor data). The vehicle's own look over the zone sees
//!   it ([`World::attempt_fails`]); the zone's observation feed shows it occupied for as long; the
//!   delivery runtime does what it does for any zone that stays not clear (it keeps the parcel,
//!   brings it home, tries again later and tells the person).
//! - **`[[fault]]`** placed at `at_s`: `{ delivery = "failed_attempt" }` with `parcel` (that
//!   parcel's first attempt), `{ hub = "outage" }` with `hub`, `duration_s` and `restore_est_s`
//!   (the hub reports its power out: its chargers stop; from rules 24 the bridge closes the hub to
//!   orders and tells the person), `{ restriction = "no_go" | "restricted" }` with a `circle` or a
//!   `polygon`, `notice_s` and `duration_s` (a pop-up restriction: the authority publishes it at
//!   `at_s`, in force `notice_s` later; the bridge's area set gains it then, never before), and
//!   `{ weather = "fog" }` with a `circle`, `visibility_m` and `duration_s` (one cause with many
//!   symptoms: the visibility the weather rule reads inside the circle). `cause` names the cause
//!   several faults are symptoms of.
//! - The scenario's **set pieces** (`[[event]]` link and GNSS events, `[[dropzone_event]]`) are
//!   recorded too, at their times, so every disruption of a run is in one place.
//!
//! Every disruption is logged as a `delivery.event` of kind `disruption` with the record as its
//! data (`type`, `id`, `source`: drawn, placed or scenario; `phase`: strike, start or end; what
//! and where it touched; a drawn one's hazard with its rate and compression). The vehicles' own
//! are logged the same way by the simulator ([`super::Decision::record_disruption`]). No rule
//! reads these events: the world they describe reaches the decisions only through the facts the
//! bridge reads, each logged by value where a decision reads it.

use fleetmesh_decide::Clock as _;
use serde_json::{Value, json};

/// A per-delivery hazard.
#[derive(Debug, Clone)]
pub struct DeliveryHazard {
    pub id: String,
    pub kind: String,
    pub rate: f64,
    pub compress: f64,
    pub source: String,
    pub confidence: String,
}

/// What a placed world fault does.
#[derive(Debug, Clone)]
pub enum Effect {
    FailedAttempt { parcel: String },
    /// `duration_s` is the truth (a range drawn from the seed: nobody knows it in advance);
    /// `restore_est_s` the hub's first estimate, and `estimates` the revisions the utility posts,
    /// each `[after_s, estimate_s]` from the outage's start: an estimate that slips.
    HubOutage { hub: String, what: String, duration_s: f64, restore_est_s: Option<f64>, estimates: Vec<[f64; 2]>, drawn: Option<[f64; 2]> },
    Restriction { kind: String, name: String, ring: Vec<[f64; 2]>, notice_s: f64, duration_s: Option<f64> },
    Fog { lat: f64, lon: f64, radius_m: f64, visibility_m: f64, duration_s: f64 },
    /// A set piece of the scenario (a link or GNSS event, a crowd at a drop zone), recorded only.
    SetPiece { duration_s: Option<f64>, data: Value },
}

/// A placed fault (or a set piece) and how far it has got.
#[derive(Debug, Clone)]
pub struct Fault {
    pub id: String,
    pub kind: String,
    pub cause: Option<String>,
    pub source: &'static str,
    pub at_s: f64,
    pub effect: Effect,
    pub started: bool,
    pub ended: bool,
    /// The revisions of its estimate posted so far (a hub outage's).
    pub revised: usize,
}

impl Fault {
    fn duration_s(&self) -> Option<f64> {
        match &self.effect {
            Effect::FailedAttempt { .. } => None,
            Effect::HubOutage { duration_s, .. } | Effect::Fog { duration_s, .. } => Some(*duration_s),
            Effect::Restriction { notice_s, duration_s, .. } => duration_s.map(|d| notice_s + d),
            Effect::SetPiece { duration_s, .. } => *duration_s,
        }
    }
}

/// The bridge's disruptions of a scenario, and the drop zones its failed attempts block.
#[derive(Debug, Clone, Default)]
pub struct World {
    seed: u64,
    pub hazards: Vec<DeliveryHazard>,
    pub faults: Vec<Fault>,
    /// Drop zones a failed attempt has made unusable: (zone, from, until), scenario seconds.
    pub blocks: Vec<(String, f64, f64)>,
}

/// SplitMix64 over a string, from `seed`. Each byte is folded into the mixed output, not into the
/// counter (as the delivery runtime's `hash_str` does), where two names can meet.
fn unit(seed: u64, s: &str) -> f64 {
    let mut z = seed ^ 0xA5A5_5A5A_1234_5678;
    let next = |z: &mut u64| {
        *z = z.wrapping_add(0x9E37_79B9_7F4A_7C15);
        let mut x = *z;
        x = (x ^ (x >> 30)).wrapping_mul(0xBF58_476D_1CE4_E5B9);
        x = (x ^ (x >> 27)).wrapping_mul(0x94D0_49BB_1331_11EB);
        x ^ (x >> 31)
    };
    for b in s.bytes() {
        z = next(&mut z) ^ u64::from(b);
    }
    (next(&mut z) >> 11) as f64 / (1u64 << 53) as f64
}

fn num(v: Option<&toml::Value>) -> Option<f64> {
    v.and_then(|v| v.as_float().or_else(|| v.as_integer().map(|i| i as f64)))
}

fn text(t: &toml::Table, k: &str) -> Option<String> {
    t.get(k).and_then(toml::Value::as_str).map(str::to_string)
}

/// A circle's ring of points, (lon, lat), closed.
pub(super) fn ring_of(lat: f64, lon: f64, r_m: f64) -> Vec<[f64; 2]> {
    let n = 24;
    let mut out: Vec<[f64; 2]> = (0..n)
        .map(|i| {
            let a = std::f64::consts::TAU * f64::from(i) / f64::from(n);
            let (dn, de) = (r_m * a.cos(), r_m * a.sin());
            [lon + de / (111_320.0 * lat.to_radians().cos()), lat + dn / 111_320.0]
        })
        .collect();
    out.push(out[0]);
    out
}

impl World {
    /// The bridge's tables of an events file's text, drawn from `seed`.
    pub fn parse(file: &str, seed: u64) -> Result<World, String> {
        let doc: toml::Table = toml::from_str(file).map_err(|e| e.to_string())?;
        let tables = |k: &str| -> Vec<toml::Table> {
            doc.get(k).and_then(toml::Value::as_array).map(|a| a.iter().filter_map(|v| v.as_table().cloned()).collect()).unwrap_or_default()
        };
        let mut w = World { seed, ..World::default() };
        for (i, t) in tables("hazard").iter().enumerate() {
            let id = text(t, "id").unwrap_or_else(|| format!("hazard-{}", i + 1));
            let Some(e) = t.get("effect").and_then(toml::Value::as_table) else { continue };
            let Some(d) = text(e, "delivery") else { continue };
            if d != "failed_attempt" {
                return Err(format!("hazard {id}: effect delivery = {d:?} (failed_attempt)"));
            }
            if t.get("per").and_then(toml::Value::as_str) != Some("delivery") {
                return Err(format!("hazard {id}: a failed attempt is drawn per delivery (per = \"delivery\")"));
            }
            let rate = num(t.get("rate")).ok_or_else(|| format!("hazard {id}: rate"))?;
            let compress = num(t.get("compress")).unwrap_or(1.0);
            if !(rate.is_finite() && (0.0..=1.0).contains(&rate) && compress.is_finite() && compress > 0.0) {
                return Err(format!("hazard {id}: rate {rate} (0 to 1 per delivery), compress {compress} (above 0)"));
            }
            w.hazards.push(DeliveryHazard {
                kind: text(t, "type").unwrap_or_else(|| "failed_attempt".into()),
                id,
                rate,
                compress,
                source: text(t, "source").unwrap_or_default(),
                confidence: text(t, "confidence").unwrap_or_default(),
            });
        }
        for (i, t) in tables("fault").iter().enumerate() {
            let id = text(t, "id").unwrap_or_else(|| format!("fault-{}", i + 1));
            let bad = |m: &str| format!("fault {id}: {m}");
            let Some(e) = t.get("effect").and_then(toml::Value::as_table) else { return Err(bad("no effect table")) };
            let at_s = num(t.get("at_s")).unwrap_or(0.0);
            let circle = t.get("circle").and_then(toml::Value::as_table).map(|c| (num(c.get("lat")), num(c.get("lon")), num(c.get("radius_m"))));
            let effect = if text(e, "delivery").as_deref() == Some("failed_attempt") {
                Effect::FailedAttempt { parcel: text(t, "parcel").ok_or_else(|| bad("a placed failed attempt names its parcel"))? }
            } else if text(e, "hub").is_some() {
                // how long it truly lasts: a number, or [lo, hi] drawn from the seed (the same in
                // every arm): nobody knows it in advance, the estimates are all anyone has
                let (duration_s, drawn) = match t.get("duration_s") {
                    Some(toml::Value::Array(a)) => match (num(a.first()), num(a.get(1))) {
                        (Some(lo), Some(hi)) if hi >= lo && lo > 0.0 => (lo + unit(seed, &format!("outage:{id}")) * (hi - lo), Some([lo, hi])),
                        _ => return Err(bad("duration_s = [lo, hi], above 0")),
                    },
                    v => (num(v).ok_or_else(|| bad("duration_s"))?, None),
                };
                let estimates: Vec<[f64; 2]> = t
                    .get("estimates")
                    .and_then(toml::Value::as_array)
                    .map(|a| a.iter().filter_map(|x| x.as_array()).filter_map(|x| Some([num(x.first())?, num(x.get(1))?])).collect())
                    .unwrap_or_default();
                Effect::HubOutage {
                    hub: text(t, "hub").ok_or_else(|| bad("a hub outage names its hub (hub = \"...\")"))?,
                    what: text(e, "what").unwrap_or_else(|| "power".into()),
                    duration_s,
                    restore_est_s: num(t.get("restore_est_s")),
                    estimates,
                    drawn,
                }
            } else if let Some(kind) = text(e, "restriction") {
                if kind != "no_go" && kind != "restricted" {
                    return Err(bad("restriction is no_go or restricted"));
                }
                let ring = match (circle, t.get("polygon").and_then(toml::Value::as_array)) {
                    (Some((Some(lat), Some(lon), Some(r))), _) => ring_of(lat, lon, r),
                    (_, Some(p)) => {
                        let mut ring: Vec<[f64; 2]> = p
                            .iter()
                            .filter_map(|q| q.as_array())
                            .filter_map(|q| Some([num(q.first())?, num(q.get(1))?]))
                            .collect();
                        if ring.len() < 3 {
                            return Err(bad("a polygon of [lon, lat] points, three or more"));
                        }
                        if ring.first() != ring.last() {
                            ring.push(ring[0]);
                        }
                        ring
                    }
                    _ => return Err(bad("a restriction has a circle or a polygon")),
                };
                Effect::Restriction {
                    name: text(t, "name").unwrap_or_else(|| id.clone()),
                    kind,
                    ring,
                    notice_s: num(t.get("notice_s")).unwrap_or(0.0).max(0.0),
                    duration_s: num(t.get("duration_s")),
                }
            } else if text(e, "weather").as_deref() == Some("fog") {
                let Some((Some(lat), Some(lon), Some(radius_m))) = circle else { return Err(bad("fog covers a circle")) };
                Effect::Fog {
                    lat,
                    lon,
                    radius_m,
                    visibility_m: num(e.get("visibility_m")).ok_or_else(|| bad("visibility_m"))?,
                    duration_s: num(t.get("duration_s")).ok_or_else(|| bad("duration_s"))?,
                }
            } else {
                // the vehicles' (hazard.rs) or the link emulator's: not the bridge's
                continue;
            };
            w.faults.push(Fault {
                kind: text(t, "type").unwrap_or_else(|| match &effect {
                    Effect::FailedAttempt { .. } => "failed_attempt".into(),
                    Effect::HubOutage { .. } => "hub_outage".into(),
                    Effect::Restriction { .. } => "restriction".into(),
                    Effect::Fog { .. } => "fog".into(),
                    Effect::SetPiece { .. } => "set_piece".into(),
                }),
                cause: text(t, "cause"),
                source: "placed",
                id,
                at_s,
                effect,
                started: false,
                ended: false,
                revised: 0,
            });
        }
        // the scenario's set pieces, recorded at their times
        for (i, t) in tables("event").iter().enumerate() {
            let name = text(t, "name").unwrap_or_else(|| format!("event-{}", i + 1));
            let Some(at_s) = num(t.get("at_s")) else { continue };
            let gnss = t.get("gnss").and_then(toml::Value::as_table).and_then(|g| text(g, "effect"));
            let kind = match gnss.as_deref() {
                Some("jam") => "gnss_jam",
                Some("spoof") => "gnss_spoof",
                Some("degrade") => "gnss_degraded",
                _ if t.get("cut").and_then(toml::Value::as_bool) == Some(true) => "link_cut",
                _ => "link_degraded",
            };
            let data = json!({
                "name": name,
                "class": text(t, "class"),
                "uids": t.get("uids").and_then(toml::Value::as_array).map(|a| a.iter().filter_map(toml::Value::as_integer).collect::<Vec<_>>()),
                "circle": t.get("circle").and_then(toml::Value::as_table).map(|c| json!({ "lat": num(c.get("lat")), "lon": num(c.get("lon")), "radius_m": num(c.get("radius_m")) })),
            });
            w.faults.push(Fault {
                id: name,
                kind: kind.into(),
                cause: text(t, "cause"),
                source: "scenario",
                at_s,
                effect: Effect::SetPiece { duration_s: num(t.get("duration_s")), data },
                started: false,
                ended: false,
                revised: 0,
            });
        }
        for t in tables("dropzone_event") {
            let (Some(zone), Some(at_s)) = (text(&t, "zone"), num(t.get("at_s"))) else { continue };
            w.faults.push(Fault {
                id: format!("dropzone-{zone}-{at_s}"),
                kind: "dropzone_occupied".into(),
                cause: None,
                source: "scenario",
                at_s,
                effect: Effect::SetPiece { duration_s: num(t.get("duration_s")), data: json!({ "zone": zone }) },
                started: false,
                ended: false,
                revised: 0,
            });
        }
        Ok(w)
    }

    pub fn is_empty(&self) -> bool {
        self.hazards.is_empty() && self.faults.is_empty()
    }

    /// Whether delivery attempt `attempt` (0 the first) of `parcel` finds its drop point unusable,
    /// and the record of it: a placed failed attempt on the parcel's first, else each per-delivery
    /// hazard's draw from the seed, the hazard, the parcel and the attempt (so the same parcel
    /// meets the same fate whatever the run's timing).
    pub fn attempt_fails(&self, parcel: &str, attempt: u32) -> Option<Value> {
        if attempt == 0
            && let Some(f) = self.faults.iter().find(|f| matches!(&f.effect, Effect::FailedAttempt { parcel: p } if p == parcel))
        {
            let mut r = json!({ "id": f.id, "type": f.kind, "source": "placed", "where": "world", "phase": "strike" });
            if let Some(c) = &f.cause {
                r["cause"] = json!(c);
            }
            return Some(r);
        }
        self.hazards.iter().find_map(|h| {
            let u = unit(self.seed, &format!("attempt:{}:{parcel}:{attempt}", h.id));
            (u < (h.rate * h.compress).min(1.0)).then(|| {
                json!({
                    "id": h.id, "type": h.kind, "source": "drawn", "where": "world", "phase": "strike",
                    "hazard": { "per": "delivery", "rate": h.rate, "compress": h.compress, "source": h.source, "confidence": h.confidence },
                })
            })
        })
    }

    /// Whether `zone` is blocked by a failed attempt at scenario second `el`.
    pub fn blocked(&self, zone: &str, el: f64) -> bool {
        self.blocks.iter().any(|(z, from, until)| z == zone && el >= *from && el < *until)
    }

    /// The visibility fog leaves at a point now, m (the least of the fogs over it), if any.
    pub fn visibility_at(&self, lat: f64, lon: f64, el: f64) -> Option<f64> {
        self.faults
            .iter()
            .filter_map(|f| match &f.effect {
                Effect::Fog { lat: c_lat, lon: c_lon, radius_m, visibility_m, duration_s }
                    if el >= f.at_s && el < f.at_s + duration_s
                        && fleetmesh_decide::geo::haversine_m(fleetmesh_decide::LonLat::new(lon, lat), fleetmesh_decide::LonLat::new(*c_lon, *c_lat)) <= *radius_m =>
                {
                    Some(*visibility_m)
                }
                _ => None,
            })
            .min_by(f64::total_cmp)
    }

    /// A hub outage's revised estimates posted by scenario second `el` while it lasts, each once:
    /// (the fault, the revision's number from 1, the new estimate from now, s).
    pub fn revisions_due(&mut self, el: f64) -> Vec<(Fault, usize, f64)> {
        let mut out = Vec::new();
        for f in &mut self.faults {
            let Effect::HubOutage { estimates, .. } = &f.effect else { continue };
            if !f.started || f.ended {
                continue;
            }
            while let Some([after, est]) = estimates.get(f.revised).copied() {
                if el < f.at_s + after {
                    break;
                }
                f.revised += 1;
                out.push((f.clone(), f.revised, est));
            }
        }
        out
    }

    /// The placed faults and set pieces that start or end by scenario second `el`, each once:
    /// (the fault, true for its start).
    pub fn due(&mut self, el: f64) -> Vec<(Fault, bool)> {
        let mut out = Vec::new();
        for f in &mut self.faults {
            if matches!(f.effect, Effect::FailedAttempt { .. }) {
                continue;
            }
            if !f.started && el >= f.at_s {
                f.started = true;
                out.push((f.clone(), true));
            }
            if f.started && !f.ended && f.duration_s().is_some_and(|d| el >= f.at_s + d) {
                f.ended = true;
                out.push((f.clone(), false));
            }
        }
        out
    }
}

/// The stand-ins' disruption records on a live stack (`FLEETMESH_DISRUPTIONS`: one JSON object a
/// line, each with its `wall` time, appended by crates/fleetmesh-standins vehicle.rs
/// `disruption_out`), read from where the last read stopped: each whole line once, a line still
/// being written left for the next read, a line that does not parse skipped with a word.
#[derive(Debug)]
pub struct DisruptionTail {
    path: std::path::PathBuf,
    offset: u64,
    partial: Vec<u8>,
}

impl DisruptionTail {
    /// From the file's start (the stack truncates it as it starts).
    pub fn new(path: impl Into<std::path::PathBuf>) -> DisruptionTail {
        DisruptionTail { path: path.into(), offset: 0, partial: Vec::new() }
    }

    /// The records appended since the last read (none while the file is absent).
    pub fn read_new(&mut self) -> Vec<Value> {
        use std::io::{Read, Seek, SeekFrom};
        let Ok(mut f) = std::fs::File::open(&self.path) else { return Vec::new() };
        let len = f.metadata().map(|m| m.len()).unwrap_or(0);
        if len < self.offset {
            // truncated (a new run): from its start again
            self.offset = 0;
            self.partial.clear();
        }
        if f.seek(SeekFrom::Start(self.offset)).is_err() {
            return Vec::new();
        }
        let mut buf = Vec::new();
        let Ok(n) = f.read_to_end(&mut buf) else { return Vec::new() };
        self.offset += n as u64;
        self.partial.extend_from_slice(&buf);
        let Some(end) = self.partial.iter().rposition(|b| *b == b'\n') else { return Vec::new() };
        let whole: Vec<u8> = self.partial.drain(..=end).collect();
        let mut out = Vec::new();
        for line in whole.split(|b| *b == b'\n') {
            let line = String::from_utf8_lossy(line);
            let line = line.trim();
            if line.is_empty() {
                continue;
            }
            match serde_json::from_str::<Value>(line) {
                Ok(v) if v.is_object() => out.push(v),
                _ => eprintln!("FLEETMESH_DISRUPTIONS: a line that is not a record, skipped: {}", &line[..line.len().min(120)]),
            }
        }
        out
    }
}

impl super::Decision {
    /// Rules 24 ([`fleetmesh_decide::FAULT_RESPONSE_SINCE`]): the hubs closed to orders now,
    /// because they report themselves out. Under older rules none: the bridge took no notice.
    pub(super) fn hubs_closed(&self) -> std::collections::BTreeSet<String> {
        if !self.rules.at_least(fleetmesh_decide::FAULT_RESPONSE_SINCE) {
            return Default::default();
        }
        // rules 25: a hub whose power is out stays open on the packs it has (its chargers stop)
        let rt = self.rt();
        let power = if self.rules.at_least(fleetmesh_decide::FAULT_DECISIONS_SINCE) { rt.controls.power_out.clone() } else { Default::default() };
        rt.hubs_out.keys().filter(|h| !power.contains(*h)).cloned().collect()
    }

    /// The places as the checks and the dispatcher read them now: the world's, with every hub
    /// that is out closed (rules 24: no pickup, swap or return goes to it, and the way back is to
    /// the nearest open hub; `ORDER_HUB_CLOSED` refuses an order that names it).
    pub(super) fn places_now(&self) -> fleetmesh_decide::delivery::Places {
        let mut p = self.places.clone();
        for h in self.hubs_closed() {
            if let Some(x) = p.hubs.get_mut(&h) {
                x.open = false;
            }
        }
        p
    }

    /// A disruption the simulator put on one of the vehicles (the stand-ins' hazard.rs), logged by
    /// value as a world event: a `delivery.event` of kind `disruption`. No rule reads it. The
    /// headless episode hands each over as it happens; on a live stack the stand-ins append theirs
    /// to `FLEETMESH_DISRUPTIONS`, which the decision loop reads ([`DisruptionTail`]).
    pub fn record_disruption(&self, rec: &Value) {
        let uid = rec["uid"].as_u64().and_then(|u| crate::vehicle::Uid::try_from(u).ok()).map(super::snapshot::duid);
        let detail = format!(
            "{} ({}, {}) on {}{}",
            rec["type"].as_str().unwrap_or("?"),
            rec["id"].as_str().unwrap_or("?"),
            rec["source"].as_str().unwrap_or("?"),
            rec["callsign"].as_str().unwrap_or("?"),
            rec["hazard"]["compress"].as_f64().filter(|c| *c != 1.0).map_or(String::new(), |c| {
                // a rate the hazard table only assumes or judges is not a real one
                let assumed = matches!(rec["hazard"]["basis"].as_str(), Some("assumed" | "judgement"));
                format!(", drawn at {c} times {}", if assumed { "an assumed rate" } else { "the real rate" })
            }),
        );
        self.log_delivery("disruption", uid.as_ref(), None, &detail, rec.clone());
    }

    /// Whether this delivery attempt of `parcel` finds the drop point unusable on arrival, and why
    /// (the vehicle's own look over the zone): a failed attempt, placed or drawn. The zone's feed
    /// then shows it occupied while the vehicle waits there, and the record is logged.
    pub(super) fn attempt_fate(&self, parcel: &str, zone: &str) -> Option<String> {
        let now = self.clock.now();
        let el = self.scenario_s(now);
        let wait = self.auto().hover_wait_s.max(0.0);
        let (mut rec, attempt, uid) = {
            let mut rt = self.rt();
            let (attempt, uid) = rt.parcels.get(parcel).map_or((0, None), |r| (r.returns, r.vehicle.clone()));
            let sc = rt.scenario.as_mut()?;
            let rec = sc.disruptions.attempt_fails(parcel, attempt)?;
            sc.disruptions.blocks.push((zone.to_string(), el, el + wait + 60.0));
            (rec, attempt, uid)
        };
        rec["t_s"] = json!((el * 10.0).round() / 10.0);
        rec["parcel"] = json!(parcel);
        rec["zone"] = json!(zone);
        rec["attempt"] = json!(attempt + 1);
        if let Some(u) = &uid {
            rec["uid"] = json!(u.as_str());
        }
        let detail = format!("failed_attempt ({}, {}): {parcel}'s drop point {zone} is not usable on arrival (attempt {})", rec["id"].as_str().unwrap_or("?"), rec["source"].as_str().unwrap_or("?"), attempt + 1);
        self.log_delivery("disruption", uid.as_ref(), Some(parcel), &detail, rec);
        Some("not usable on arrival (something on the drop point; nobody to take it)".into())
    }

    /// Rules 24: a vehicle that came down (its damage fact from its own words or its motors
    /// stopping aloft, vehicle.rs) is the person's: one `vehicle_down` issue each, for the run,
    /// saying where it is, what it carried and what automation did. Its derived alerts (the damage,
    /// a failed or abandoned task) fold into it ([`super::Decision::current_alerts`]).
    fn watch_down(&self) {
        if !self.rules.at_least(fleetmesh_decide::FAULT_RESPONSE_SINCE) {
            return;
        }
        for cell in self.world.vehicles() {
            let Some((d, callsign)) = cell.read(|v| v.damage.filter(|d| d.mobility && d.how.is_some()).map(|d| (d, v.identity.as_ref().and_then(|i| i.str("callsign")).map(str::to_string)))) else {
                continue;
            };
            let uid = super::snapshot::duid(cell.uid);
            let id = format!("down:{}", cell.uid);
            // rules 28: a down only its heartbeat's emergency says waits a moment for the
            // autopilot's own words (sent with it, often a frame behind), which say more
            if d.how == Some(crate::vehicle::EMERGENCY_HOW) && crate::clock::wall() - d.since < crate::vehicle::EMERGENCY_WORDS_S {
                continue;
            }
            if !self.rt().down_raised.insert(uid.clone()) {
                continue;
            }
            let name = callsign.unwrap_or_else(|| uid.to_string());
            let parcel = self.rt().parcels.values().find(|p| p.vehicle.as_ref() == Some(&uid) && p.state == super::delivery_rt::PState::Loaded).map(|p| p.spec.id.clone());
            let at = d.at.map(|(lat, lon)| (lat, lon, fleetmesh_decide::LonLat::new(lon, lat)));
            let near = at.and_then(|(_, _, p)| self.places.nearest_hub(p)).map(|(h, m)| format!(", {:.1} km from {}", m / 1000.0, self.hub_name(&h.id))).unwrap_or_default();
            let place = at.map_or("where it was last seen".to_string(), |(lat, lon, _)| format!("at {lat:.5},{lon:.5}{near}"));
            // where people are, from what the bridge knows: within 60 m of a hub's landing zone or of
            // a drop point (a road or a crowd it does not know: unknown, never "no")
            let near_people = at.and_then(|(_, _, p)| self.people_near(p));
            // rules 28: why, from the pack and the weather before its words, fixed now; and the
            // flag of people near said either way (false: not near a place the bridge knows people
            // at; a road or a crowd it does not know is not in it)
            let r28 = self.rules.down_evidence();
            let cause = r28.then(|| self.classify_down(&uid, &d));
            if let Some(c) = cause {
                let mut rt = self.rt();
                rt.controls.down_causes.insert(uid.clone(), c);
                rt.controls.down_at.insert(uid.clone(), fleetmesh_decide::Clock::now(&self.clock).0);
            }
            self.log_delivery(
                "down",
                Some(&uid),
                parcel.as_deref(),
                &format!("{name} came down {place}: {}{}", d.how.unwrap_or(""), cause.map_or(String::new(), |c| format!(" (cause: {c})"))),
                if r28 {
                    let mut rec = json!({ "how": d.how, "cause": cause, "at": d.at.map(|(lat, lon)| [lon, lat]), "parcel": parcel, "over_people": near_people.is_some(), "near_people": near_people });
                    // rules 31: whether it came down away from every hub (outside a hub's radius and
                    // the measures' margin), as the bridge places it, for the measure
                    if self.rules.wait_controls()
                        && let Some((h, m)) = at.and_then(|(_, _, p)| self.places.nearest_hub(p))
                    {
                        rec["off_hub"] = json!(m > h.radius_m + super::controls::AT_HUB_MARGIN_M);
                    }
                    rec
                } else {
                    json!({ "how": d.how, "at": d.at.map(|(lat, lon)| [lon, lat]), "parcel": parcel, "over_people": near_people.as_ref().map(|_| true), "near_people": near_people })
                },
            );
            // the parcel aboard is lost with it: failed, never offered again
            if let Some(p) = &parcel {
                let el = self.scenario_s(fleetmesh_decide::Clock::now(&self.clock));
                let end = super::delivery_rt::TryEnd {
                    stage: "deliver",
                    ended: "failed",
                    codes: Vec::new(),
                    detail: format!("lost with {name}, which came down"),
                    vehicle: Some(uid.to_string()),
                    intent: None,
                    at_s: (el * 10.0).round() / 10.0,
                };
                if let Some(r) = self.rt().parcels.get_mut(p) {
                    r.fail(end.clone());
                }
                self.log_delivery("parcel", Some(&uid), Some(p), &format!("parcel {p} failed: lost with {name}, which came down"), json!({ "state": "failed", "reason": end }));
            }
            // the autopilot's own message (in brackets) is for the details line, not the sentence
            let how = d.how.map_or("a loss of propulsion", |h| h.split(" (").next().unwrap_or(h));
            let aboard = parcel.as_ref().map_or(String::new(), |p| {
                let class = self.rt().parcels.get(p).and_then(|r| r.job.as_ref().map(|j| j.class.replace('_', " "))).unwrap_or_else(|| "parcel".into());
                format!("; the {class} parcel aboard is lost with it")
            });
            let (_, release, batch) = self.roster_of(&uid);
            let shared = release.map(|r| format!("release {r}")).or_else(|| batch.map(|b| format!("airframe batch {b}")));
            let others = shared.as_ref().map_or("others of its type".to_string(), |s| format!("the others on {s}"));
            // rules 28: what the evidence says it was, and the remedy that fits it
            let why = match cause {
                Some("pack") => "; its pack was low (its battery failsafe, or its voltage under its gauge's)",
                Some("weather") => "; the gust where it came down was over its platform's soft limit",
                _ => "",
            };
            self.raise(
                id,
                super::delivery_rt::Issue {
                    kind: "vehicle_down",
                    uid: Some(uid.clone()),
                    problem: format!("{name} came down {place}: {how}{why}{aboard}"),
                    did: "it takes no more orders until it is recovered; the dispatcher sends it nothing".into(),
                    recommend: if cause == Some("pack") {
                        let pb = self.pack_batch_of(&uid).map_or("its pack".to_string(), |b| format!("pack batch {b}"));
                        format!("send a crew to recover it and keep people clear of where it lies (close the area round it); pull {pb} from service until its packs are checked")
                    } else if cause == Some("weather") {
                        "send a crew to recover it and keep people clear of where it lies (close the area round it); bring its hub's drones home until the gusts drop (a ground stop that recalls)".into()
                    } else if self.rules.at_least(fleetmesh_decide::FAULT_DECISIONS_SINCE) {
                        format!("send a crew to recover it and keep people clear of where it lies (close the area round it); if what brought it down could be in {others}, stand them down until they are inspected")
                    } else {
                        "send a crew to recover it and keep people clear of where it lies; tell the customer if a parcel was aboard; if another of its type comes down, consider grounding the type".into()
                    },
                    at_wall_s: crate::clock::wall(),
                    until_ms: None,
                    intent: None,
                    track_ids: Vec::new(),
                },
            );
        }
    }

    /// Where people are near a point, from what the bridge knows: the hub or drop point within
    /// 60 m of its landing zone or drop (a road or a crowd it does not know: not in it).
    pub(super) fn people_near(&self, p: fleetmesh_decide::LonLat) -> Option<String> {
        let hub = self.places.hubs.values().find(|h| fleetmesh_decide::geo::haversine_m(p, h.at()) <= h.radius_m + 60.0).map(|h| h.id.clone());
        hub.or_else(|| self.places.drop_zones.values().find(|z| fleetmesh_decide::geo::haversine_m(p, z.at()) <= z.radius_m + 60.0).map(|z| z.id.clone()))
    }

    /// Each second: the placed faults and the scenario's set pieces that start or end now, acted
    /// on and recorded; and (rules 24) the vehicles that came down.
    pub(super) fn disruption_step(&self, now: fleetmesh_decide::Time) {
        self.watch_down();
        let el = self.scenario_s(now);
        let due = {
            let mut rt = self.rt();
            match rt.scenario.as_mut() {
                Some(s) if !s.disruptions.is_empty() => s.disruptions.due(el),
                _ => return,
            }
        };
        for (f, start) in due {
            self.disruption_phase(&f, start, now, el);
        }
        let revised = self.rt().scenario.as_mut().map(|s| s.disruptions.revisions_due(el)).unwrap_or_default();
        for (f, n, est) in revised {
            self.outage_revised(&f, n, est, now, el);
        }
    }

    /// A hub outage's estimate revised (the utility posts a new time): the world's record by value,
    /// the estimate the person reads, and (rules 26) the person asked again with it, as a new alert.
    fn outage_revised(&self, f: &Fault, n: usize, est: f64, now: fleetmesh_decide::Time, el: f64) {
        let Effect::HubOutage { hub, what, .. } = &f.effect else { return };
        let before = self
            .rt()
            .controls
            .outage_est
            .get(hub)
            .copied()
            .and_then(|(since, e)| e.map(|e| (e - now.ms_since(fleetmesh_decide::Time(since)) as f64 / 1000.0).max(0.0)));
        self.rt().controls.outage_est.insert(hub.clone(), (now.0, Some(est)));
        let mut rec = json!({
            "id": f.id, "type": f.kind, "source": f.source, "where": "world", "phase": "revised", "t_s": (el * 10.0).round() / 10.0,
            "hub": hub, "what": what, "estimate_s": est, "revision": n, "was_s": before.map(f64::round),
        });
        if let Some(c) = &f.cause {
            rec["cause"] = json!(c);
        }
        self.log_delivery("disruption", None, None, &format!("{} ({}, {}): {hub}'s estimate revised: back in about {:.0} min", f.kind, f.id, f.source, est / 60.0), rec);
        if self.rules.fault_evidence() {
            let prefix = format!("hub:{hub}#");
            let old: Vec<String> = self.rt().issues.keys().filter(|k| **k == format!("hub:{hub}") || k.starts_with(&prefix)).cloned().collect();
            for k in old {
                self.rt().issues.remove(&k);
            }
            self.raise_hub_outage(&format!("hub:{hub}#{}", n + 1), hub, what, Some(est), before, now);
        }
    }

    fn disruption_phase(&self, f: &Fault, start: bool, now: fleetmesh_decide::Time, el: f64) {
        let respond = self.rules.at_least(fleetmesh_decide::FAULT_RESPONSE_SINCE);
        let mut rec = json!({
            "id": f.id, "type": f.kind, "source": f.source, "where": "world",
            "phase": if start { "start" } else { "end" }, "t_s": (el * 10.0).round() / 10.0,
        });
        if let Some(c) = &f.cause {
            rec["cause"] = json!(c);
        }
        let mut detail = format!("{} ({}, {}) {}", f.kind, f.id, f.source, if start { "starts" } else { "ends" });
        match &f.effect {
            Effect::FailedAttempt { .. } => return,
            Effect::SetPiece { data, duration_s } => {
                rec["set_piece"] = data.clone();
                rec["duration_s"] = json!(duration_s);
            }
            Effect::Fog { lat, lon, radius_m, visibility_m, duration_s } => {
                rec["circle"] = json!({ "lat": lat, "lon": lon, "radius_m": radius_m });
                rec["visibility_m"] = json!(visibility_m);
                rec["duration_s"] = json!(duration_s);
                detail.push_str(&format!(": visibility {visibility_m:.0} m within {radius_m:.0} m of {lat:.4},{lon:.4}"));
            }
            Effect::Restriction { kind, name, ring, notice_s, duration_s } => {
                rec["kind"] = json!(kind);
                rec["name"] = json!(name);
                rec["notice_s"] = json!(notice_s);
                rec["duration_s"] = json!(duration_s);
                if start {
                    rec["ring"] = json!(ring);
                    let from = fleetmesh_decide::Time(now.0 + (notice_s * 1000.0) as i64);
                    let until = duration_s.map(|d| fleetmesh_decide::Time(from.0 + (d * 1000.0) as i64));
                    // rules 24: the bridge takes the notice into the area set the checks read (from
                    // when it is published, never before); under older rules it took none at run time
                    if respond {
                        match restriction_area(&f.id, name, kind, ring, from, until) {
                            Ok(a) => {
                                self.rt().restrictions.push((f.id.clone(), name.clone(), a.clone()));
                                let mut set = self.areas.write().unwrap_or_else(|e| e.into_inner());
                                set.areas.retain(|x| x.id != a.id);
                                set.areas.push(a);
                                rec["published"] = json!(true);
                            }
                            Err(e) => eprintln!("disruptions: restriction {}: {e}", f.id),
                        }
                    }
                    detail.push_str(&format!(": {name} ({kind}) published, in force {notice_s:.0} s from now"));
                } else {
                    self.rt().restrictions.retain(|(id, _, _)| id != &f.id);
                }
            }
            Effect::HubOutage { hub, what, duration_s, restore_est_s, estimates, drawn } => {
                rec["hub"] = json!(hub);
                rec["what"] = json!(what);
                rec["duration_s"] = json!((duration_s * 10.0).round() / 10.0);
                rec["restore_est_s"] = json!(restore_est_s);
                if !estimates.is_empty() {
                    rec["estimates"] = json!(estimates);
                }
                if let Some(r) = drawn {
                    rec["duration_drawn_from"] = json!(r);
                }
                let id = format!("hub:{hub}");
                if start {
                    self.rt().hubs_out.insert(hub.clone(), f.id.clone());
                    if what == "power" {
                        self.rt().controls.power_out.insert(hub.clone());
                    }
                    self.rt().controls.outage_est.insert(hub.clone(), (now.0, *restore_est_s));
                    detail.push_str(&format!(": {hub} reports its {what} out"));
                    if respond {
                        self.raise_hub_outage(&id, hub, what, *restore_est_s, None, now);
                    }
                } else {
                    self.rt().hubs_out.remove(hub);
                    self.rt().controls.power_out.remove(hub);
                    self.rt().controls.outage_est.remove(hub);
                    let prefix = format!("{id}#");
                    let old: Vec<String> = self.rt().issues.keys().filter(|k| **k == id || k.starts_with(&prefix)).cloned().collect();
                    for k in old {
                        self.rt().issues.remove(&k);
                    }
                    detail.push_str(&format!(": {hub} reports its {what} back"));
                }
            }
        }
        self.log_delivery("disruption", None, None, &detail, rec);
    }

    /// Rules 24: a restriction published during the run, ahead of the fleet: each vehicle whose way
    /// still ahead (the fleet's routes, its planned waypoints included) enters it while it is in
    /// force is held where it is (a hold, which policy sends at once) and the person is told
    /// (`restriction_ahead`): which way round, or home, is theirs. Once each, for each
    /// restriction.
    pub(super) async fn watch_restrictions(&self, now: fleetmesh_decide::Time) {
        if !self.rules.at_least(fleetmesh_decide::FAULT_RESPONSE_SINCE) {
            return;
        }
        let published = self.rt().restrictions.clone();
        if published.is_empty() {
            return;
        }
        // each vehicle's way ahead, from where it is now (a task's path does not start there)
        let routes: Vec<(fleetmesh_decide::Uid, Vec<fleetmesh_decide::LonLat>)> = {
            let fleet = self.world.vehicles();
            self.feed()
                .routes
                .iter()
                .filter_map(|(u, pts)| {
                    let b = super::snapshot::bridge_uid(u)?;
                    let (lat, lon) = fleet.iter().find(|c| c.uid == b)?.read(|v| v.pos)?;
                    Some((u.clone(), super::delivery_rt::way_ahead(fleetmesh_decide::LonLat::new(lon, lat), pts)))
                })
                .collect()
        };
        for (aid, name, area) in &published {
            if area.valid_until.is_some_and(|u| now >= u) {
                continue;
            }
            for (uid, path) in &routes {
                if self.rt().keepout_held.contains(&(aid.clone(), uid.clone())) || !enters(area, path) {
                    continue;
                }
                self.rt().keepout_held.insert((aid.clone(), uid.clone()));
                let Some(b) = super::snapshot::bridge_uid(uid) else { continue };
                let inside = path.first().is_some_and(|p| area.contains(*p));
                let req = super::IntentRequest {
                    task: "hold".into(),
                    uids: vec![b],
                    params: Default::default(),
                    constraints: Default::default(),
                    rationale: Some(format!("{KEEPOUT_MONITOR}: {uid}'s way ahead enters {name}, published during the run: held where it is")),
                    group: None,
                };
                let intent = if inside { None } else { self.propose(KEEPOUT_MONITOR, req, "hold").await };
                let callsign = self
                    .world
                    .vehicles()
                    .into_iter()
                    .find(|c| c.uid == b)
                    .and_then(|c| c.read(|v| v.identity.as_ref().and_then(|i| i.str("callsign")).map(str::to_string)))
                    .unwrap_or_else(|| uid.to_string());
                // rules 28: the person's own closure, its drop point outside it: held, then sent
                // round it (the closure planned routes round it), with no card of its own
                let own = self.rules.alert_controls() && aid.starts_with("closure-") && !inside && !self.drop_inside_area(uid, &format!("keepout:{aid}:{uid}"));
                self.log_delivery(
                    "keepout",
                    Some(uid),
                    None,
                    &format!("{callsign}'s way ahead enters {name}: {}", if inside { "it is inside already" } else if own { "held, then sent round it (the person's own closure)" } else { "held where it is" }),
                    json!({ "area": aid, "inside": inside, "own_closure": own }),
                );
                if own {
                    continue;
                }
                self.raise(
                    format!("keepout:{aid}:{uid}"),
                    super::delivery_rt::Issue {
                        kind: "restriction_ahead",
                        uid: Some(uid.clone()),
                        problem: format!(
                            "{callsign}'s way ahead enters {name}, a {} {}",
                            area.kind.as_str().replace('_', "-"),
                            if aid.starts_with("closure-") { "area closed by a person" } else { "area published during the run" }
                        ),
                        did: match (inside, self.rules.at_least(fleetmesh_decide::FAULT_DECISIONS_SINCE)) {
                            (true, _) => "nothing: it is inside the area already, and stopping there is no better".into(),
                            (false, false) => "held it where it is (a hold, sent at once); new orders whose routes cross the area are refused".into(),
                            (false, true) => "held it where it is (a hold, sent at once): nothing sends it on through the area; new orders are planned round it".into(),
                        },
                        recommend: if self.rules.at_least(fleetmesh_decide::FAULT_DECISIONS_SINCE) {
                            "send it round the area to its drop, hold it there until the area is gone, or bring it home".into()
                        } else {
                            "send it round the area or home by a way clear of it; check the rest of the fleet's routes".into()
                        },
                        at_wall_s: crate::clock::wall(),
                        until_ms: area.valid_until.map(|t| t.0),
                        intent,
                        track_ids: Vec::new(),
                    },
                );
            }
        }
    }

    /// Rules 24: a hub out of action is the person's to plan around (where its fleet works from):
    /// what is closed, what automation does, what is left to decide.
    fn raise_hub_outage(&self, id: &str, hub: &str, what: &str, restore_est_s: Option<f64>, was_s: Option<f64>, now: fleetmesh_decide::Time) {
        let at = self.places.hubs.get(hub).map(|h| h.at());
        let others: Vec<(String, f64)> = {
            let mut v: Vec<(String, f64)> = self
                .places
                .hubs
                .values()
                .filter(|h| h.id != hub && h.open)
                .filter_map(|h| Some((h.id.clone(), fleetmesh_decide::geo::haversine_m(at?, h.at()))))
                .collect();
            v.sort_by(|a, b| a.1.total_cmp(&b.1));
            v
        };
        let (waiting, based) = {
            let rt = self.rt();
            let waiting = rt.parcels.values().filter(|p| p.spec.from == hub && p.vehicle.is_none() && p.state != super::delivery_rt::PState::Delivered).count();
            (waiting, 0usize)
        };
        let based = based
            + self
                .world
                .vehicles()
                .iter()
                .filter(|c| self.home_hub(&super::snapshot::duid(c.uid), None).as_deref() == Some(hub))
                .count();
        let packs = self.feed().hub_packs.get(hub).copied().unwrap_or_else(|| self.places.hubs.get(hub).map_or(0, |h| h.packs));
        let back = match (restore_est_s, was_s) {
            (Some(s), Some(w)) => format!("its estimate has slipped: back in about {:.0} min, where it said {:.0} min before", s / 60.0, w / 60.0),
            (Some(s), None) => format!("its estimate: back in about {:.0} min", s / 60.0),
            (None, _) => "no estimate of when it is back".to_string(),
        };
        let name = self.hub_name(hub);
        let other = others.first().map_or("no other hub is open".to_string(), |(h, d)| format!("the nearest open hub is {}, {:.1} km away", self.hub_name(h), d / 1000.0));
        let flying = what == "power" && self.rules.at_least(fleetmesh_decide::FAULT_DECISIONS_SINCE);
        let (problem, did, recommend) = if flying {
            (
                format!("{name} has lost its power ({back}): its chargers are off, so the {packs} charged pack(s) on hand are all it has until the power is back; {based} vehicle(s) are based there and {waiting} parcel(s) wait at it"),
                format!("it stays open and keeps launching on the packs it has; when they run out its drones wait on the ground there ({other})"),
                "ration the packs: keep them for the urgent parcels, and move the rest of the work (its parcels by van and its drones, or the parcels to ground couriers) to another hub".to_string(),
            )
        } else {
            (
                format!("{name} has lost its {what} ({back}): its chargers are down and nothing can be loaded or swapped there; {packs} charged pack(s) on hand, {based} vehicle(s) based there, {waiting} parcel(s) waiting at it"),
                format!("closed {name} to orders: no pickup or swap goes there, returns go to the nearest open hub ({other}), its parcels wait at it"),
                "decide where its fleet works from until it is back: wait it out, or move its vehicles and parcels to another hub; tell the customers whose parcels will be late".to_string(),
            )
        };
        self.raise(
            id.to_string(),
            super::delivery_rt::Issue {
                kind: "hub_outage",
                uid: None,
                problem,
                did,
                recommend,
                at_wall_s: crate::clock::wall(),
                until_ms: None,
                intent: None,
                track_ids: Vec::new(),
            },
        );
        let _ = now;
    }
}

/// Who holds a vehicle whose way ahead enters a restriction published during the run.
pub const KEEPOUT_MONITOR: &str = "keepout-monitor";

/// Whether a way (points, lon/lat) enters an area: each leg looked at every 20 m.
fn enters(area: &fleetmesh_decide::areas::Area, path: &[fleetmesh_decide::LonLat]) -> bool {
    path.windows(2).any(|w| {
        let d = fleetmesh_decide::geo::haversine_m(w[0], w[1]);
        let n = (d / 20.0).ceil().max(1.0) as usize;
        (0..=n).any(|i| {
            let k = i as f64 / n as f64;
            area.contains(fleetmesh_decide::LonLat::new(w[0].lon + k * (w[1].lon - w[0].lon), w[0].lat + k * (w[1].lat - w[0].lat)))
        })
    }) || path.len() == 1 && area.contains(path[0])
}

/// A restriction's area as the area set holds it (a GeoJSON feature parsed as any area file's),
/// in force from `from` to `until`.
pub fn restriction_area(
    id: &str,
    name: &str,
    kind: &str,
    ring: &[[f64; 2]],
    from: fleetmesh_decide::Time,
    until: Option<fleetmesh_decide::Time>,
) -> Result<fleetmesh_decide::areas::Area, String> {
    let iso = |t: fleetmesh_decide::Time| chrono::DateTime::from_timestamp_millis(t.0).map(|d| d.to_rfc3339_opts(chrono::SecondsFormat::Secs, true));
    let mut props = json!({ "id": id, "name": name, "kind": kind, "valid_from": iso(from), "source_ref": "a pop-up notice (disruptions.md)" });
    if let Some(u) = until {
        props["valid_until"] = json!(iso(u));
    }
    let doc = json!({
        "type": "FeatureCollection",
        "features": [{ "type": "Feature", "properties": props, "geometry": { "type": "Polygon", "coordinates": [ring] } }],
    });
    let set = fleetmesh_decide::areas::AreaSet::from_geojson(id, &doc.to_string(), from).map_err(|e| e.to_string())?;
    set.areas.into_iter().next().ok_or_else(|| format!("restriction {id}: no area"))
}

#[cfg(test)]
mod tests {

    #[test]
    fn the_stand_ins_disruption_file_is_read_line_by_line_once() {
        let dir = std::env::temp_dir().join(format!("fleetmesh-disr-{}", std::process::id()));
        std::fs::create_dir_all(&dir).expect("dir");
        let path = dir.join("disruptions.jsonl");
        let mut tail = DisruptionTail::new(&path);
        assert!(tail.read_new().is_empty(), "no file yet: nothing");
        std::fs::write(&path, "{\"id\":\"motor-1\",\"uid\":1,\"wall\":1.5}\nnot json\n{\"id\":\"part").expect("write");
        let first = tail.read_new();
        assert_eq!(first.len(), 1, "{first:?}");
        assert_eq!(first[0]["id"], "motor-1");
        assert!(tail.read_new().is_empty(), "nothing new, and the half line waits");
        use std::io::Write;
        let mut f = std::fs::OpenOptions::new().append(true).open(&path).expect("open");
        writeln!(f, "ial\",\"uid\":2}}").expect("append");
        let second = tail.read_new();
        assert_eq!(second.len(), 1, "{second:?}");
        assert_eq!((second[0]["id"].as_str(), second[0]["uid"].as_u64()), (Some("partial"), Some(2)));
        // a new run truncates it: read from its start again
        std::fs::write(&path, "{\"id\":\"again\"}\n").expect("truncate");
        assert_eq!(tail.read_new()[0]["id"], "again");
        let _ = std::fs::remove_dir_all(&dir);
    }

    use super::*;

    const EVENTS: &str = r#"
[[event]]
name = "Fort Mason tower out"
at_s = 960
duration_s = 300
class = "cellular"
circle = { lat = 37.8060, lon = -122.4290, radius_m = 700 }
cut = true

[[hazard]]
id = "failed-attempt"
per = "delivery"
rate = 0.05
source = "vendor data (S, low)"
effect = { delivery = "failed_attempt" }

[[hazard]]
id = "motor"
per = "flight_hour"
rate = 3e-4
effect = { vehicle = "motor_loss" }

[[fault]]
id = "power"
hub = "hub-crissy"
at_s = 60
duration_s = 600
effect = { hub = "outage" }

[[fault]]
id = "stratus"
cause = "marine-stratus"
at_s = 30
duration_s = 120
circle = { lat = 37.80, lon = -122.44, radius_m = 3000 }
effect = { weather = "fog", visibility_m = 300 }

[[fault]]
id = "fire"
at_s = 90
notice_s = 0
duration_s = 900
circle = { lat = 37.80, lon = -122.44, radius_m = 400 }
effect = { restriction = "no_go" }

[[fault]]
id = "first-try"
parcel = "p-0002"
effect = { delivery = "failed_attempt" }

[[fault]]
id = "vehicle-side"
uids = [3]
effect = { vehicle = "motor_loss" }
"#;

    #[test]
    fn the_bridges_tables_and_the_set_pieces_are_read() {
        let w = World::parse(EVENTS, 11).expect("parses");
        assert_eq!(w.hazards.len(), 1, "the per-delivery one; the vehicle's is hazard.rs's");
        let kinds: Vec<&str> = w.faults.iter().map(|f| f.kind.as_str()).collect();
        assert_eq!(kinds, ["hub_outage", "fog", "restriction", "failed_attempt", "link_cut"]);
        assert_eq!(w.visibility_at(37.80, -122.44, 60.0), Some(300.0));
        assert_eq!(w.visibility_at(37.80, -122.44, 151.0), None, "the fog has lifted");
        assert_eq!(w.visibility_at(37.90, -122.44, 60.0), None, "outside it");
    }

    #[test]
    fn a_failed_attempt_is_drawn_by_parcel_and_attempt_and_repeats_by_seed() {
        let w = World::parse(EVENTS, 11).expect("parses");
        assert_eq!(w.attempt_fails("p-0002", 0).expect("placed")["source"], "placed");
        let fails = |w: &World| (0..2000).filter(|i| w.attempt_fails(&format!("p-{i:04}x"), 0).is_some()).count();
        let n = fails(&w);
        assert!((60..140).contains(&n), "{n} of 2000 at 5%");
        assert_eq!(n, fails(&World::parse(EVENTS, 11).expect("parses")), "the same seed, the same parcels");
        let other = World::parse(EVENTS, 12).expect("parses");
        let differ = (0..2000).any(|i| w.attempt_fails(&format!("p-{i:04}x"), 0).is_some() != other.attempt_fails(&format!("p-{i:04}x"), 0).is_some());
        assert!(differ, "another seed, another day");
    }

    #[test]
    fn faults_start_and_end_once() {
        let mut w = World::parse(EVENTS, 1).expect("parses");
        let ids = |v: Vec<(Fault, bool)>| v.into_iter().map(|(f, s)| (f.id, s)).collect::<Vec<_>>();
        assert_eq!(ids(w.due(65.0)), [("power".to_string(), true), ("stratus".to_string(), true)]);
        assert!(w.due(65.0).is_empty());
        assert_eq!(ids(w.due(160.0)), [("stratus".to_string(), false), ("fire".to_string(), true)]);
        let a = restriction_area("fire", "fire", "no_go", &ring_of(37.80, -122.44, 400.0), fleetmesh_decide::Time(1_000), None).expect("an area");
        assert!(a.contains(fleetmesh_decide::LonLat::new(-122.44, 37.80)));
        assert!(!a.contains(fleetmesh_decide::LonLat::new(-122.43, 37.80)), "about 880 m east");
    }

    #[test]
    fn a_hub_outage_lasts_a_drawn_time_and_its_estimate_slips_once() {
        let text = "[[fault]]\nid = \"cut\"\nhub = \"hub-a\"\nat_s = 45\nduration_s = [2400, 7200]\nrestore_est_s = 600\nestimates = [[120, 5400]]\neffect = { hub = \"outage\", what = \"power\" }\n";
        let lasts = |seed: u64| match &World::parse(text, seed).expect("parses").faults[0].effect {
            Effect::HubOutage { duration_s, restore_est_s, estimates, drawn, .. } => {
                assert_eq!((*restore_est_s, estimates.clone(), *drawn), (Some(600.0), vec![[120.0, 5400.0]], Some([2400.0, 7200.0])));
                *duration_s
            }
            _ => panic!("a hub outage"),
        };
        let d = lasts(41);
        assert!((2400.0..=7200.0).contains(&d), "{d}");
        assert_eq!(d, lasts(41), "the same seed, the same outage");
        let mut w = World::parse(text, 41).expect("parses");
        assert!(w.revisions_due(100.0).is_empty(), "not started");
        assert_eq!(w.due(50.0).len(), 1, "it starts");
        assert!(w.revisions_due(150.0).is_empty(), "45 + 120 s not reached");
        let r = w.revisions_due(170.0);
        assert_eq!(r.iter().map(|(_, n, est)| (*n, *est)).collect::<Vec<_>>(), [(1, 5400.0)]);
        assert!(w.revisions_due(400.0).is_empty(), "once");
        assert!(World::parse(&text.replace("[2400, 7200]", "[7200, 2400]"), 41).is_err(), "a range runs low to high");
    }
}
