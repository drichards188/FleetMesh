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
