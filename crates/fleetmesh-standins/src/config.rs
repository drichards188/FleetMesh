//! `sim/run/standins.json`, written by `sim/swarm.py`.

use std::collections::BTreeMap;

use serde::Deserialize;

#[derive(Debug, Clone, Deserialize)]
pub struct Fleet {
    #[serde(default = "default_host")]
    pub bridge_host: String,
    pub vehicles: Vec<VehicleConfig>,
}

fn default_host() -> String {
    "127.0.0.1".into()
}

#[derive(Debug, Clone, Deserialize)]
pub struct VehicleConfig {
    /// Fleet-unique id. Older manifests lack it; the loader fills it from the position.
    #[serde(default)]
    pub uid: Option<u32>,
    /// MAVLink system id on this vehicle's link (1..250 from swarm.py). Wider than u8 here so
    /// an out-of-range value is reported instead of failing the whole file.
    pub sysid: u32,
    pub callsign: String,
    pub port: u16,
    /// [lat, lon, alt_m (negative = depth), heading_deg]
    pub home: [f64; 4],
    pub spec: Spec,
    /// ArduPilot parameters `sim/swarm.py` sets for this vehicle (`standin_params`): its
    /// platform's `standin_params` from the catalog (a Puma's RTL_AUTOLAND and hand launch),
    /// then what a SITL vehicle gets in its defaults file (the lost-link failsafe timer for its
    /// link profile, from `sim/links.toml`). Applied over the seeded table; names the stand-in
    /// doesn't model are reported and skipped.
    #[serde(default)]
    pub params: BTreeMap<String, f64>,
    /// The surface's height at the spawn point, m above MSL (the ground, or the water over it:
    /// tidewater's elevation or water level, whichever is higher), when the launcher knows it:
    /// a vehicle that starts in the air has its home there, on the surface below it, and lands
    /// on it. None: at 0 m, the sea's. The engine samples tidewater for it at start; the
    /// headless simulator reads its baked surface grid.
    #[serde(default)]
    pub surface_m: Option<f64>,
    /// Tied up at a pier or a mooring at the start (a fleet unit's `moored`, sim/swarm.py): the
    /// current does not carry it off until it first arms (casts off), as it would a hull with
    /// its motors stopped. Off by default: every other vehicle drifts as before.
    #[serde(default)]
    pub moored: bool,
    /// Where it starts when its fleet gave it a starting task (sim/swarm.py `start_at`: the
    /// task's station, [lat, lon, alt_m, heading_deg]; the bridge hands the order over at the
    /// start, decision rules 29): it starts there, holding as the bridge's hold would (an
    /// aircraft in the air at the order's altitude, a boat on the water, a sub at the surface),
    /// armed, until the order reaches it. Its home stays `home`. None: it starts at `home`, as
    /// before.
    #[serde(default)]
    pub start_at: Option<[f64; 4]>,
    /// The riders aboard (a fleet unit's `passengers`, sim/swarm.py, for a platform with seats):
    /// reported once a second beside the heartbeat as NAMED_VALUE_INT "PAX", as a script on the
    /// autopilot would send it. None: it reports no count, as before.
    #[serde(default)]
    pub passengers: Option<u32>,
    /// Its platform's catalog key (sim/platforms.toml, `delivery_drone`), as sim/swarm.py writes
    /// it: which of the scenario's hazards can strike it (hazard.rs).
    #[serde(default)]
    pub platform: Option<String>,
    /// The charge its pack starts with, % (a fleet unit's `battery_pct`, sim/swarm.py: a vehicle
    /// part way through its shift); None: full.
    #[serde(default)]
    pub battery_pct: Option<f64>,
    /// Its software release, airframe batch and pack batch, where its fleet file names them
    /// (sim/swarm.py): a fault or hazard that is a property of one strikes every vehicle carrying it
    /// (hazard.rs [`crate::hazard::Tags`]).
    #[serde(default)]
    pub release: Option<String>,
    #[serde(default)]
    pub batch: Option<String>,
    #[serde(default)]
    pub pack_batch: Option<String>,
    /// A scenario's parcel is aboard it at the start (sim/swarm.py `place_aboard`, the previous
    /// watch's delivery): its gripper starts closed on it, as a loaded vehicle's would.
    #[serde(default)]
    pub parcel_aboard: bool,
}

impl VehicleConfig {
    /// What it carries, for the faults and hazards that are a property of a release or a batch.
    pub fn tags(&self) -> crate::hazard::Tags {
        crate::hazard::Tags { release: self.release.clone(), batch: self.batch.clone(), pack_batch: self.pack_batch.clone() }
    }
}

/// What a stand-in simulates for a platform with no `endurance_h` in `sim/platforms.toml`. The
/// C2 has no figure for it then, so it treats reserves as unverified: the two disagree, which
/// the stand-ins say at start.
pub const DEFAULT_ENDURANCE_H: f64 = 10.0;

/// The platform entry from `sim/platforms.toml`. Only what the kinematics use.
#[derive(Debug, Clone, Deserialize)]
pub struct Spec {
    pub name: String,
    pub behavior: String,
    pub cruise_mps: f64,
    #[serde(default)]
    pub max_mps: f64,
    pub climb_mps: Option<f64>,
    pub turn_dps: Option<f64>,
    pub loiter_radius_m: Option<f64>,
    pub endurance_h: Option<f64>,
    /// los | mesh | cellular | satcom | acoustic | tether: what carries its telemetry (telemetry.rs)
    #[serde(default)]
    pub link: Option<String>,
    /// How it speeds up, slows, stops, turns and holds (the same catalog entry's keys).
    #[serde(flatten)]
    pub handling: Handling,
}

/// How a platform answers our orders (sim/platforms.toml; docs/design/modes.md section 6): a
/// container ship ordered to stop runs on for most of a mile, a semi brakes hard, a bus no harder
/// than its standing riders can bear, a steered vehicle cannot turn on the spot, and an airliner
/// cannot stop at all: it slows to its holding speed and flies a racetrack. Every figure is
/// optional: a platform without it keeps its behaviour's own (the last-mile platforms, as
/// before).
#[derive(Debug, Clone, Default, Deserialize)]
pub struct Handling {
    /// The line it lowers an order on from a hover (winch.rs): its length, m, and how fast it
    /// pays out and reels in, m/s (the catalog's `tether_m`, `tether_mps`). None: it has no winch.
    pub tether_m: Option<f64>,
    pub tether_mps: Option<f64>,
    /// Speeding up, m/s/s.
    pub accel_mps2: Option<f64>,
    /// Slowing for a planned stop (a waypoint it stops at, coming to rest where it holds), m/s/s.
    pub decel_mps2: Option<f64>,
    /// Stopping now, when a hold or a stop is ordered under way (a ship's crash stop, a truck's
    /// firm braking, a bus's limit for standing riders), m/s/s.
    pub stop_decel_mps2: Option<f64>,
    /// Seconds from a stop ordered under way to the stopping force (a ship's engine going
    /// astern); it runs on at its speed meanwhile.
    pub stop_delay_s: Option<f64>,
    /// A steered vehicle's tightest turn, m: it cannot turn on the spot, and slows for a sharp
    /// turn. None: it turns as its behaviour does (a skid-steer robot pivots).
    pub turn_radius_m: Option<f64>,
    /// The sideways acceleration it turns at, at most, g.
    pub lateral_g: Option<f64>,
    /// An aircraft's holding speed, m/s.
    pub hold_mps: Option<f64>,
    /// An aircraft's holding pattern: the straight legs, s, a racetrack of right turns with the
    /// inbound leg ending at the fix. None: it circles.
    pub hold_leg_s: Option<f64>,
    /// An aircraft's bank in turns, deg: its turn rate at speed (a standard-rate turn or this
    /// bank, whichever is less).
    pub bank_deg: Option<f64>,
    /// An aircraft's lowest flying speed, m/s (its approach speed).
    pub min_mps: Option<f64>,
    /// An aircraft's descent rate, m/s (else it descends at its climb rate).
    pub sink_mps: Option<f64>,
    /// A hull's keel depth below the waterline, m (the catalog's `draft_m`, the tide rule's
    /// figure too): it runs aground in water shallower than this.
    pub draft_m: Option<f64>,
}

/// Standard gravity, m/s/s.
pub const G: f64 = 9.80665;

impl Handling {
    /// The fastest an aircraft at `speed` turns, deg/s: `turn_dps` (a standard-rate turn), or
    /// less where that would take more than its bank.
    pub fn turn_dps_at(&self, turn_dps: f64, speed: f64) -> f64 {
        match self.bank_deg {
            Some(b) if b > 0.0 && speed > 1.0 => turn_dps.min((G * b.to_radians().tan() / speed).to_degrees()),
            _ => turn_dps,
        }
    }

    /// A steered vehicle's turn rate at `speed`, deg/s: no tighter than its turning radius and
    /// no harder than its lateral limit; none standing still. None: not a steered vehicle.
    pub fn steered_dps_at(&self, speed: f64) -> Option<f64> {
        let r = self.turn_radius_m.filter(|r| *r > 0.0)?;
        let v = speed.abs();
        if v < 0.05 {
            return Some(0.0);
        }
        let by_radius = v / r;
        let by_g = self.lateral_g.filter(|g| *g > 0.0).map_or(f64::INFINITY, |g| g * G / v);
        Some(by_radius.min(by_g).to_degrees())
    }

    /// The speed a steered vehicle takes its tightest turn at: where its turning radius meets
    /// its lateral limit. None: not a steered vehicle, or no lateral limit.
    pub fn turning_mps(&self) -> Option<f64> {
        let r = self.turn_radius_m.filter(|r| *r > 0.0)?;
        let g = self.lateral_g.filter(|g| *g > 0.0)?;
        Some((g * G * r).sqrt())
    }
}

impl Spec {
    pub fn turn_dps(&self) -> f64 {
        self.turn_dps.unwrap_or(10.0)
    }

    pub fn climb_mps(&self) -> f64 {
        self.climb_mps.unwrap_or(0.0)
    }

    /// The catalog's endurance, or [`DEFAULT_ENDURANCE_H`] for a platform without one (said at
    /// start: [`Fleet::endurance_warnings`]).
    pub fn endurance_h(&self) -> f64 {
        self.endurance_h.unwrap_or(DEFAULT_ENDURANCE_H)
    }

    /// Cruise speed over turn rate: the tightest circle it can fly at cruise (0 if unknown).
    /// Same formula as the bridge's `min_turn_radius_m`.
    pub fn min_turn_radius_m(&self) -> f64 {
        match self.turn_dps {
            Some(t) if t > 0.0 && self.cruise_mps > 0.0 => self.cruise_mps / t.to_radians(),
            _ => 0.0,
        }
    }

    /// Talks over an acoustic modem while submerged (AUVs).
    pub fn acoustic(&self) -> bool {
        self.link.as_deref() == Some("acoustic")
    }
}

impl Fleet {
    pub fn load(path: &str) -> Result<Fleet, String> {
        let text = std::fs::read_to_string(path).map_err(|e| format!("cannot read {path}: {e}"))?;
        let mut fleet: Fleet = serde_json::from_str(&text).map_err(|e| format!("{path}: {e}"))?;
        for (i, v) in fleet.vehicles.iter_mut().enumerate() {
            let uid = *v.uid.get_or_insert(i as u32 + 1);
            if !(1..=255).contains(&v.sysid) {
                // same wrap as swarm.py, so a manifest from before uid/sysid still runs
                let wrapped = (uid.max(1) - 1) % 250 + 1;
                eprintln!(
                    "{}: sysid {} is not a MAVLink system id, using {wrapped}",
                    v.callsign, v.sysid
                );
                v.sysid = wrapped;
            }
        }
        Ok(fleet)
    }

    /// One warning per platform without an endurance figure in the catalog, naming its
    /// vehicles: the stand-in simulates [`DEFAULT_ENDURANCE_H`] while the C2, with no figure,
    /// treats reserves as unverified (any task on it needs a person's decision).
    pub fn endurance_warnings(&self) -> Vec<String> {
        let mut by: BTreeMap<&str, Vec<&str>> = BTreeMap::new();
        for v in &self.vehicles {
            if v.spec.endurance_h.is_none() {
                by.entry(v.spec.name.as_str()).or_default().push(v.callsign.as_str());
            }
        }
        by.into_iter()
            .map(|(name, callsigns)| {
                format!(
                    "warning: {name} ({}) has no endurance_h in sim/platforms.toml: simulating {DEFAULT_ENDURANCE_H} h; \
                     the C2 will treat reserves as unverified",
                    callsigns.join(", ")
                )
            })
            .collect()
    }
}

impl VehicleConfig {
    pub fn sysid(&self) -> u8 {
        u8::try_from(self.sysid).unwrap_or(1)
    }

    pub fn uid(&self) -> u32 {
        self.uid.unwrap_or(0)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_platform_without_an_endurance_figure_is_said_once() {
        let unit = |callsign: &str, name: &str, endurance: Option<f64>| {
            serde_json::json!({
                "sysid": 1, "callsign": callsign, "port": 1, "home": [0.0, 0.0, 0.0, 0.0],
                "spec": { "name": name, "behavior": "boat", "cruise_mps": 1.0, "endurance_h": endurance }
            })
        };
        let fleet: Fleet = serde_json::from_value(serde_json::json!({ "vehicles": [
            unit("COURIER 1", "Courier-class", None),
            unit("COURIER 2", "Courier-class", None),
            unit("FERRY 1", "Harbour-ferry-class", Some(1000.0)),
        ]}))
        .expect("fleet");
        let w = fleet.endurance_warnings();
        assert_eq!(w.len(), 1, "{w:?}");
        assert!(w[0].contains("Courier-class (COURIER 1, COURIER 2)") && w[0].contains("simulating 10 h"), "{}", w[0]);
        assert!(w[0].contains("reserves as unverified"));
        assert_eq!(fleet.vehicles[0].spec.endurance_h(), DEFAULT_ENDURANCE_H);
        assert_eq!(fleet.vehicles[2].spec.endurance_h(), 1000.0);
    }
}
