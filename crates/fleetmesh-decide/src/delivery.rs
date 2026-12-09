//! Delivery data: the places a delivery fleet works from (hubs and drop zones), the inputs the
//! delivery rules read beyond a vehicle's own facts, and the knobs those rules take from the
//! policy file (docs/design/delivery-orders.md, delivery-rules.md).
//!
//! Everything here is plain data. The rules themselves are in [`crate::delivery_rules`]. All of it
//! is logged by value with the decision that read it (`delivery` in the decision's inputs), so
//! replay recomputes every delivery check from the log alone and queries nothing. Unknown is
//! `None` or absent, never a default.
//!
//! Hubs and drop zones are named points with kinds, loaded from `sim/hubs.toml` ([`Places`]):
//!
//! ```toml
//! [[hub]]
//! id = "hub-presidio"
//! lon = -122.4650
//! lat = 37.8040
//! radius_m = 60        # its landing zone
//! pads = 4
//! packs = 6            # charged battery packs in stock
//!
//! [[dropzone]]
//! id = "dz-harbour-17"
//! kind = "doorstep"    # pad | doorstep | locker | dock | kerb
//! lon = -122.4119
//! lat = 37.8087
//! radius_m = 4
//! surface = "land"     # land | water
//! populated = true
//! approval = "customer" # survey | customer | withdrawn; absent: a new delivery point
//! ```
//!
//! Rules 2 ([`crate::rules::STANDING_APPROVALS_SINCE`]): a drop zone's `approval` says it was
//! approved ahead of time as a delivery point, as real operators do (a surveyed delivery zone
//! with marked points; a spot the customer chose), and stands with no time limit. A person
//! approves any other zone once with `confirm_drop_zone`, and that approval stands too.

use std::collections::BTreeMap;
use std::path::Path;

use serde::{Deserialize, Serialize};

use crate::geo::LonLat;
use crate::ids::{IntentId, Uid};
use crate::intent::TaskKind;
use crate::time::Time;
use crate::world::{Fact, LostLinkAction};

/// A hub: where vehicles start, load, land, swap batteries and come home to.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Hub {
    pub id: String,
    #[serde(default)]
    pub name: String,
    pub lon: f64,
    pub lat: f64,
    /// Its landing zone: a point within this many metres of the hub is a planned landing place.
    #[serde(default = "default_hub_radius")]
    pub radius_m: f64,
    #[serde(default = "default_pads")]
    pub pads: u32,
    /// Charged battery packs in stock (`swap_battery` takes one).
    #[serde(default)]
    pub packs: u32,
    #[serde(default = "yes")]
    pub open: bool,
}

fn default_hub_radius() -> f64 {
    50.0
}
fn default_pads() -> u32 {
    2
}
fn yes() -> bool {
    true
}

impl Hub {
    pub fn at(&self) -> LonLat {
        LonLat::new(self.lon, self.lat)
    }
}

/// What a drop zone is.
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DropZoneKind {
    Pad,
    Doorstep,
    Locker,
    Dock,
    Kerb,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Surface2 {
    Land,
    Water,
}

/// A place a vehicle may release a parcel.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DropZone {
    pub id: String,
    pub kind: DropZoneKind,
    pub lon: f64,
    pub lat: f64,
    #[serde(default = "default_dz_radius")]
    pub radius_m: f64,
    pub surface: Surface2,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub elevation_m: Option<f64>,
    #[serde(default)]
    pub closed: bool,
    #[serde(default)]
    pub populated: bool,
    /// The hub a `pad` zone belongs to (a hub pad needs no confirmation).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub hub: Option<String>,
    /// Terrain slope at the zone, degrees, where known (a land release is refused above the
    /// policy's limit).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub slope_deg: Option<f64>,
    /// A dock's deck level above the tide datum, m.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub dock_level_m: Option<f64>,
    /// Rules 2 ([`crate::rules::STANDING_APPROVALS_SINCE`]): how the zone was approved as a
    /// delivery point ahead of time, if it was. Absent: a new delivery point, which a person
    /// approves once (`confirm_drop_zone`). Not read under rules 1, whose logs never carry it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub approval: Option<StandingApproval>,
    /// Rules 38 ([`crate::rules::ZONE_GUST_EXPOSURE_SINCE`]): the gust near the ground here as a
    /// share of the area's (a courtyard among buildings under 1, an open ridge over it; absent:
    /// 1). The zone check and a limits play's `max_zone_gust_mps` read it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub gust_exposure: Option<f64>,
}

impl DropZone {
    /// The gust near the ground at the zone when the area's is `gust_mps` (rules 38; before, the
    /// area's).
    pub fn low_gust_mps(&self, gust_mps: f64, cfg: &crate::rules::RulesConfig) -> f64 {
        match self.gust_exposure {
            Some(f) if cfg.at_least(crate::rules::ZONE_GUST_EXPOSURE_SINCE) && f.is_finite() && f >= 0.0 => gust_mps * f,
            _ => gust_mps,
        }
    }
}

/// How a drop zone came to be an approved delivery point before any delivery to it (rules 2).
#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StandingApproval {
    /// Surveyed and marked in advance: an obstacle-free delivery zone with a reachable point in
    /// it (as Amazon Prime Air surveys its delivery zones).
    Survey,
    /// The customer chose the spot in advance (as Wing's customers pick theirs: about 6 by 6 ft
    /// with nothing overhead); it changes only when the customer picks another.
    Customer,
    /// It was approved and is not any more (the customer moved, the survey lapsed): a person
    /// approves it again before a delivery goes there.
    Withdrawn,
}

impl StandingApproval {
    pub fn as_str(self) -> &'static str {
        match self {
            StandingApproval::Survey => "survey",
            StandingApproval::Customer => "customer",
            StandingApproval::Withdrawn => "withdrawn",
        }
    }
}

fn default_dz_radius() -> f64 {
    4.0
}

impl DropZone {
    pub fn at(&self) -> LonLat {
        LonLat::new(self.lon, self.lat)
    }

    /// A pad at a hub: a planned landing place, approved with its hub.
    pub fn hub_pad(&self) -> bool {
        self.kind == DropZoneKind::Pad && self.hub.is_some()
    }

    /// Rules 2: approved ahead of time (a survey or the customer's choice) or a hub pad. A zone
    /// whose approval was withdrawn is not.
    pub fn standing_approved(&self) -> bool {
        self.hub_pad() || matches!(self.approval, Some(StandingApproval::Survey | StandingApproval::Customer))
    }
}

/// The hubs and drop zones of the world, by id.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Places {
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub hubs: BTreeMap<String, Hub>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub drop_zones: BTreeMap<String, DropZone>,
}

#[derive(Debug, thiserror::Error)]
pub enum PlacesError {
    #[error("places {0}: {1}")]
    Io(String, std::io::Error),
    #[error("places {0}: {1}")]
    Invalid(String, String),
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct PlacesFile {
    #[serde(default)]
    hub: Vec<Hub>,
    #[serde(default)]
    dropzone: Vec<DropZone>,
}

impl Places {
    pub fn from_toml(source: &str, text: &str) -> Result<Places, PlacesError> {
        let bad = |m: String| PlacesError::Invalid(source.to_string(), m);
        let f: PlacesFile = toml::from_str(text).map_err(|e| bad(e.to_string()))?;
        let mut p = Places::default();
        for h in f.hub {
            if !h.at().is_valid() || !(h.radius_m.is_finite() && h.radius_m > 0.0) {
                return Err(bad(format!("hub {}: position or radius out of range", h.id)));
            }
            if p.hubs.insert(h.id.clone(), h.clone()).is_some() {
                return Err(bad(format!("hub {} appears twice", h.id)));
            }
        }
        for z in f.dropzone {
            if !z.at().is_valid() || !(z.radius_m.is_finite() && z.radius_m > 0.0) {
                return Err(bad(format!("drop zone {}: position or radius out of range", z.id)));
            }
            if let Some(h) = &z.hub
                && !p.hubs.contains_key(h)
            {
                return Err(bad(format!("drop zone {}: its hub {h} is not defined", z.id)));
            }
            if p.drop_zones.insert(z.id.clone(), z.clone()).is_some() {
                return Err(bad(format!("drop zone {} appears twice", z.id)));
            }
        }
        Ok(p)
    }

    pub fn load(path: &Path) -> Result<Places, PlacesError> {
        let text = std::fs::read_to_string(path).map_err(|e| PlacesError::Io(path.display().to_string(), e))?;
        Places::from_toml(&path.display().to_string(), &text)
    }

    pub fn is_empty(&self) -> bool {
        self.hubs.is_empty() && self.drop_zones.is_empty()
    }

    /// The open hub nearest `p` (ties: the lower id), with its distance in metres.
    pub fn nearest_hub(&self, p: LonLat) -> Option<(&Hub, f64)> {
        self.hubs
            .values()
            .filter(|h| h.open)
            .map(|h| (h, crate::geo::haversine_m(p, h.at())))
            .min_by(|a, b| a.1.total_cmp(&b.1).then_with(|| a.0.id.cmp(&b.0.id)))
    }

    /// The hub whose landing zone holds `p`, if any.
    pub fn hub_landing_at(&self, p: LonLat) -> Option<&Hub> {
        self.hubs.values().find(|h| crate::geo::haversine_m(p, h.at()) <= h.radius_m)
    }
}

/// A parcel as the dispatch layer (a later step) tells the engine of it. `pickup` and `deliver`
/// take its id; the payload rule reads its mass and class.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ParcelFact {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mass_kg: Option<f64>,
    /// `normal`, `hazmat` or `excluded`.
    #[serde(default = "normal_class")]
    pub class: String,
    pub state: ParcelState,
    /// The vehicle it is assigned to or aboard, if any.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub vehicle: Option<Uid>,
    /// Rules 8 ([`crate::rules::PLAYS_SINCE`]): its priority (0 low to 3 urgent): a play leaves
    /// a parcel at or above its `except_priority` to the person.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub priority: Option<u8>,
    /// Rules 8: the drop zone it goes to (a limits play reads the trip of a pickup by it).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub to: Option<String>,
}

fn normal_class() -> String {
    "normal".into()
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ParcelState {
    Ready,
    Loading,
    Loaded,
    Released,
}

/// One weather sample: what [`fleetmesh_weather`'s `Sample`] says at a point (wind east and north,
/// gust, visibility, precipitation), the water's current and level for a boat, and where it
/// comes from. The bridge samples at the origin, the drop zone, the hub and along the route, and
/// the decision logs the values it read.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct WxFact {
    pub at: LonLat,
    pub t: Time,
    pub wind_e_mps: f64,
    pub wind_n_mps: f64,
    pub gust_mps: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub visibility_m: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub precip_mmh: Option<f64>,
    /// The water's current east and north, m/s (tidewater), for a boat.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub current_e_mps: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub current_n_mps: Option<f64>,
    /// The tide level above the datum, m, at the time the sample is for.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub tide_m: Option<f64>,
    /// The water depth at the point at that level, m (a boat's keel clearance).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub depth_m: Option<f64>,
    /// The ground's elevation above the datum, m (the flood rule for a car).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ground_m: Option<f64>,
    /// Where it came from (`archive`, `tide_prediction`, `vehicle`, `forecast`).
    #[serde(default)]
    pub source: String,
}

impl WxFact {
    pub fn wind_mps(&self) -> f64 {
        self.wind_e_mps.hypot(self.wind_n_mps)
    }
}

/// What the latest look at a drop zone saw.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct DzObservation {
    pub t: Time,
    pub state: ObservedState,
    #[serde(default)]
    pub count: u32,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ObservedState {
    Clear,
    Occupied,
    Unknown,
}

/// Another vehicle's position and route, for the separation rule.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TrafficFact {
    pub position: Fact<LonLat>,
    /// Altitude above the ground, m (air); absent for ground and surface vehicles.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub alt_m: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub velocity_mps: Option<[f64; 2]>,
    /// Its dispatched or approved route from where it is now, if it has one.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub route: Vec<LonLat>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub speed_mps: Option<f64>,
    pub domain: crate::catalog::Domain,
    /// Rules 14 ([`crate::rules::HUB_QUEUE_SINCE`]): one of ours whose return has waited for the
    /// hub to sequence it (only the fleet's own sequencing, not other traffic or the weather):
    /// since when, and where it waits to fly (its stand). Its place in the hub's queue.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub queued_since: Option<crate::time::Time>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub queued_to: Vec<LonLat>,
    /// Rules 15 ([`crate::rules::FLEET_CRUISE_SINCE`]): its platform's cruise speed, m/s, and
    /// cruise height above the ground, m (an aircraft's), which the separation rule predicts a
    /// route of ours flown at. The bridge fills them from rules 15 (the world an order's checks are
    /// given holds only its own vehicles, so the rule cannot read another's platform there).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cruise_mps: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cruise_alt_m: Option<f64>,
    /// Rules 16 ([`crate::rules::CLIMB_OUT_SINCE`]): an aircraft of ours climbs to its cruise at
    /// its platform's climb rate, m/s (the catalog's `climb_mps`), and one on the ground first rises
    /// where it stands to its takeoff height, m above its stand (`takeoff_m`: its mission's takeoff
    /// item, 30 m for a copter; none for a plane, which climbs out along its way), before it sets off
    /// along its route. The bridge fills them from rules 16, the order's own vehicle's too, and the
    /// separation rule predicts each one's climb-out from them.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub climb_mps: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub takeoff_m: Option<f64>,
    /// Rules 18 ([`crate::rules::ENERGY_PRIORITY_SINCE`]): a place in the hub's queue that is
    /// energy first, and when its spare energy (its battery above its reserve and its way in, at
    /// its hover draw) runs out as the dispatcher reckons it. It goes before every other place, the
    /// one short soonest first, and an order whose vehicle is on the ground waits for it wherever it
    /// meets its way in. The bridge fills it from rules 18 only.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub energy_short_at: Option<crate::time::Time>,
    /// Rules 32 ([`crate::rules::ONE_DATUM_SINCE`]): the height of its home on the datum a cruise
    /// is flown on (mean sea level as it reports it), m: `alt_m` is above its own home, and a
    /// cruise over 50 m is flown at that height on the datum whatever the home's (the bridge's
    /// `tasks::mission_alt`), so two of ours from hubs at different heights are compared at
    /// `alt_m` plus this. The bridge fills it from rules 32.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub home_alt_m: Option<f64>,
}

/// Rules 3 ([`crate::rules::TRAFFIC_SEPARATION_SINCE`]): the company's picture of the traffic it
/// does not control (docs/design/traffic.md), as one decision read it: the tracks near the order's
/// vehicles and route, each with the tracker's prediction, and the receivers the picture was built
/// from with whether each is heard. The bridge builds it from the tracker (`fleetmesh-tracker`)
/// and never from the simulator's truth; the engine keeps only what the order's checks read
/// ([`crate::traffic::trim`]) and logs that by value, so replay decides on the same picture with
/// no simulator and no tracker.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TrafficPicture {
    /// The picture's time (the engine's clock): every track is predicted to it.
    pub t: Time,
    pub state: PictureState,
    /// Why it is degraded (a feed silent, a receiver not heard), one line each.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub reasons: Vec<String>,
    /// The QNH, hPa, pressure altitudes were brought to mean sea level with. Absent: not known,
    /// standard pressure was used and each such track's vertical sigma carries the difference.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub qnh_hpa: Option<f64>,
    /// The sha256 of the tracker's configuration the picture was made with (logged in full once,
    /// the `traffic_config` delivery event): a changed default is a changed picture.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub config_sha256: String,
    /// The ADS-B and AIS receivers and feeds the picture comes from.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub receivers: Vec<ReceiverFact>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub tracks: Vec<TrackFact>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PictureState {
    Ok,
    Degraded,
}

/// A receiver (one of the company's at a hub) or a commercial feed, and whether it is heard: a
/// receiver that delivered and has gone quiet longer than its kind allows is not.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ReceiverFact {
    pub id: String,
    /// `adsb_1090` or `ais`
    pub kind: String,
    /// A commercial aggregated feed: no position of its own, coverage of the whole region.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub network: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub at: Option<LonLat>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub range_m: Option<f64>,
    pub up: bool,
}

/// One track of the picture, at the picture's time.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TrackFact {
    pub id: String,
    /// `air` or `surface`
    pub domain: crate::catalog::Domain,
    /// The tracker's class (`airliner`, `helicopter`, `drone`, `unknown_air`, `cargo`, `ferry`, ...).
    pub class: String,
    /// It broadcasts (ADS-B, AIS, Remote ID); else only the company's own sensors see it.
    pub cooperative: bool,
    /// A callsign, a vessel's name or an address, for the words.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub label: String,
    pub at: LonLat,
    /// Altitude above mean sea level, m: geometric as reported, or a pressure altitude brought to
    /// sea level with the picture's QNH. Absent for surface traffic and when not known.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub alt_m: Option<f64>,
    /// `geo` (geometric, MSL), `baro` (pressure altitude, converted) or `none`.
    #[serde(default, skip_serializing_if = "String::is_empty")]
    pub alt_ref: String,
    /// Horizontal 1-sigma, m (the semi-major axis of the tracker's ellipse).
    pub h_sigma_m: f64,
    /// Vertical 1-sigma, m, the altitude reference's conversion included.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub v_sigma_m: Option<f64>,
    /// Velocity over ground [east, north], m/s.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub vel_mps: Option<[f64; 2]>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub vs_mps: Option<f64>,
    /// The tracker's flags (`stale`, `bearing_only`, `sensor_disagree`, `moored`, `on_ground`, ...).
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub flags: Vec<String>,
    /// A bearing-only track: the line it lies on (it is not a point).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub line: Option<BearingFact>,
    /// The tracker's prediction from the picture's time on, with its growing uncertainty.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub path: Vec<PathPoint>,
}

impl TrackFact {
    pub fn has_flag(&self, f: &str) -> bool {
        self.flags.iter().any(|x| x == f)
    }
}

/// Where a track is predicted `dt_s` after the picture's time.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct PathPoint {
    pub dt_s: f64,
    pub at: LonLat,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub alt_m: Option<f64>,
    pub h_sigma_m: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub v_sigma_m: Option<f64>,
}

/// The line a bearing-only track lies on: from the sensor, along `bearing_deg`, between
/// `range_m[0]` and `range_m[1]`.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct BearingFact {
    pub from: LonLat,
    pub from_alt_m: f64,
    pub bearing_deg: f64,
    pub sigma_deg: f64,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub elev_deg: Option<f64>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub sigma_elev_deg: Option<f64>,
    pub range_m: [f64; 2],
}

/// A vehicle's navigation fix as the bridge reads it from the GNSS state the vehicle reports
/// (the stand-ins' receiver: satellites tracked, HDOP, horizontal accuracy) and from the
/// consistency checks the bridge makes on its track (delivery-rules.md section 9).
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct NavFacts {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub sats: Option<u8>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub hdop: Option<f64>,
    /// Reported horizontal accuracy, m.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub h_acc_m: Option<f64>,
    /// How far the new position is from the previous one carried along the velocity, m.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub jump_m: Option<f64>,
    /// Disagreement between the slant range to the serving station and the range the reported
    /// position implies, m (cellular and LOS only).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub range_mismatch_m: Option<f64>,
    /// The position is on the wrong surface for the platform.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub wrong_surface: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub speed_mps: Option<f64>,
    /// The state the vehicle was in at the last evaluation and how long the better state's
    /// conditions have held since, s: the hysteresis (a vehicle returns to a better state only
    /// after `nav.recover_s`). Absent: not tracked.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub prev_state: Option<NavTrust>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub good_for_s: Option<f64>,
    /// Rules 19 ([`crate::rules::VESSEL_WATCH_SINCE`]): how far the reported (GNSS) track has moved
    /// from the vessel's own dead reckoning (its compass heading and speed through the water from
    /// its log, plus the modelled current), m, over `dr_span_s`: the distance between where the
    /// reported position has gone and where the dead reckoning says it went, from one starting
    /// point. Absent: no dead reckoning (not a vessel, no log or heading, no current known, its
    /// fix lost, at its berth). Never logged under older rules.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub dr_offset_m: Option<f64>,
    /// ... and how long that dead reckoning has run, s.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub dr_span_s: Option<f64>,
    /// Rules 19: the depth of the water under the vessel as its echo sounder reads it (the
    /// sounding below its transducer plus its draft), m ...
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub sounded_depth_m: Option<f64>,
    /// ... and as the chart gives it, tide included, at the position it reports, m.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub chart_depth_m: Option<f64>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum NavTrust {
    Trusted,
    Degraded,
    Untrusted,
    Unknown,
}

impl NavTrust {
    pub fn as_str(self) -> &'static str {
        match self {
            NavTrust::Trusted => "trusted",
            NavTrust::Degraded => "degraded",
            NavTrust::Untrusted => "untrusted",
            NavTrust::Unknown => "unknown",
        }
    }
}

/// The link prediction along a vehicle's route (the link emulator's `route_answer`): whether its
/// failsafe timer trips on the route, how long it would be without a link, whether the energy to
/// return from the trip point is there, and whether a backup link covers it.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct LinkAlong {
    pub t: Time,
    pub trips: bool,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub gap_s: Option<f64>,
    /// The return from the trip point is within the vehicle's energy.
    pub return_ok: bool,
    #[serde(default)]
    pub backup_covers: bool,
    /// The main link is down and the backup carries now.
    #[serde(default)]
    pub on_backup: bool,
    /// The backup carries a low data rate (iridium).
    #[serde(default)]
    pub backup_rate_low: bool,
}

/// What the engine knows of an intent an `abort` names (engine-filled).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct TargetFact {
    pub kind: TaskKind,
    pub state: crate::intent::State,
    pub uids: Vec<Uid>,
    /// A `deliver`'s parcel and drop zone, when the target is one.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub parcel: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub drop_zone: Option<String>,
    /// The parcel has been released (a released parcel cannot be un-released).
    #[serde(default)]
    pub released: bool,
}

/// What the engine knows of the order a `reroute` replaces (engine-filled): the running
/// `deliver`, `pickup` or `return_to_hub` on the vehicle, and the length of its route.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct RerouteBase {
    pub intent: IntentId,
    pub kind: TaskKind,
    pub route_m: f64,
}

/// Everything the delivery rules read besides the vehicles' own facts: the world's places and
/// parcels, the weather and drop-zone observations, other traffic, and per vehicle its
/// navigation fix and link prediction. Logged by value with each decision that reads it.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct DeliveryInputs {
    #[serde(default, skip_serializing_if = "Places::is_empty")]
    pub places: Places,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub parcels: BTreeMap<String, ParcelFact>,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub weather: Vec<WxFact>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub observations: BTreeMap<String, DzObservation>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub traffic: BTreeMap<Uid, TrafficFact>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub nav: BTreeMap<Uid, NavFacts>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub link: BTreeMap<Uid, LinkAlong>,
    /// Engine-filled: when each drop zone was last confirmed (an approved `confirm_drop_zone`, or
    /// an approved `deliver` held for `DZ_UNCONFIRMED`, or from rules 2 `DZ_NOT_APPROVED`). Under
    /// rules 1 a confirmation stands for `dropzone.confirm_valid_s`; from rules 2 it approves the
    /// zone as a delivery point and stands from then on.
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub confirmed: BTreeMap<String, Time>,
    /// Engine-filled for an `abort`: the order it names.
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub targets: BTreeMap<String, TargetFact>,
    /// Engine-filled for a `reroute`: the order it replaces, by vehicle.
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    pub reroute_base: BTreeMap<Uid, RerouteBase>,
    /// Engine-filled for a `confirm_drop_zone`: the `deliver` waiting on that zone and parcel.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub waiting_deliver: Option<IntentId>,
    /// Rules 3 ([`crate::rules::TRAFFIC_SEPARATION_SINCE`]): the picture of the traffic the fleet
    /// does not control, cut to what the order's checks read. Absent: the run has no picture
    /// (no traffic source), and the separation rule says so.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub picture: Option<TrafficPicture>,
}

// ---- knobs ------------------------------------------------------------------------------------

/// `[rules.delivery]` in the policy file: the numbers of the delivery rules, each with the
/// first-draft default of docs/design/delivery-rules.md. Logged with the policy; replay decides
/// with that copy.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct DeliveryRules {
    pub geofence: GeofenceKnobs,
    pub energy: EnergyKnobs,
    pub payload: PayloadKnobs,
    pub weather: WeatherKnobs,
    pub separation: SeparationKnobs,
    pub nav: NavKnobs,
    pub dropzone: DropZoneKnobs,
    pub lost_link: LostLinkKnobs,
    pub reroute: RerouteKnobs,
    pub abort: AbortKnobs,
    pub hub: HubKnobs,
}

/// A figure by domain.
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ByDomain {
    pub air: f64,
    pub ground: f64,
    pub surface: f64,
}

impl ByDomain {
    pub fn get(&self, d: crate::catalog::Domain) -> f64 {
        match d {
            crate::catalog::Domain::Air => self.air,
            crate::catalog::Domain::Ground => self.ground,
            crate::catalog::Domain::Surface => self.surface,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct GeofenceKnobs {
    pub buffer_m: ByDomain,
    pub soon_s: u32,
    pub alt_slack_m: f64,
    pub sample_m: f64,
}

impl Default for GeofenceKnobs {
    fn default() -> Self {
        GeofenceKnobs {
            buffer_m: ByDomain { air: 30.0, ground: 10.0, surface: 20.0 },
            soon_s: 600,
            alt_slack_m: 20.0,
            sample_m: 20.0,
        }
    }
}

/// A figure by autopilot kind: the multirotor, the fixed wing, the car, the boat.
#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ByKind {
    pub copter: f64,
    pub plane: f64,
    pub car: f64,
    pub boat: f64,
}

impl ByKind {
    pub fn get(&self, k: crate::catalog::AutopilotKind) -> f64 {
        use crate::catalog::AutopilotKind::*;
        match k {
            Copter | Blimp => self.copter,
            Plane | Vtol => self.plane,
            Ugv => self.car,
            Boat => self.boat,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct EnergyKnobs {
    pub reserve_pct: ByKind,
    pub wind_margin: f64,
    pub hold_band_pct: f64,
    /// A battery fact older than this is unknown: streaming link, then slow link (satcom).
    pub max_age_s: f64,
    pub max_age_slow_s: f64,
    pub min_ground_speed_frac: f64,
    pub drop_hover_s: f64,
    pub payload_load: ByKind,
}

impl Default for EnergyKnobs {
    fn default() -> Self {
        EnergyKnobs {
            reserve_pct: ByKind { copter: 25.0, plane: 20.0, car: 15.0, boat: 20.0 },
            wind_margin: 0.15,
            hold_band_pct: 5.0,
            max_age_s: 10.0,
            max_age_slow_s: 60.0,
            min_ground_speed_frac: 0.3,
            drop_hover_s: 20.0,
            payload_load: ByKind { copter: 0.35, plane: 0.15, car: 0.10, boat: 0.10 },
        }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct PayloadKnobs {
    pub derate_from_mps: f64,
    pub derate_floor: f64,
    pub hold_frac: f64,
}

impl Default for PayloadKnobs {
    fn default() -> Self {
        PayloadKnobs { derate_from_mps: 7.0, derate_floor: 0.6, hold_frac: 0.9 }
    }
}

/// Soft and hard weather limits of one platform. A soft limit holds, a hard limit refuses.
#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct WxLimits {
    pub wind_soft_mps: Option<f64>,
    pub wind_hard_mps: Option<f64>,
    pub gust_soft_mps: Option<f64>,
    pub gust_hard_mps: Option<f64>,
    /// Visibility: below the soft value holds, below the hard value refuses.
    pub vis_soft_m: Option<f64>,
    pub vis_hard_m: Option<f64>,
    pub precip_soft_mmh: Option<f64>,
    pub precip_hard_mmh: Option<f64>,
    /// A boat: the current as a fraction of its cruise speed.
    pub current_soft_ratio: Option<f64>,
    pub current_hard_ratio: Option<f64>,
}

impl WxLimits {
    /// The first-draft limits by autopilot kind (delivery-rules.md section 7).
    pub fn defaults(k: crate::catalog::AutopilotKind) -> WxLimits {
        use crate::catalog::AutopilotKind::*;
        let mut l = WxLimits::default();
        match k {
            Copter | Blimp => {
                (l.wind_soft_mps, l.wind_hard_mps) = (Some(8.0), Some(10.0));
                (l.gust_soft_mps, l.gust_hard_mps) = (Some(11.0), Some(14.0));
                (l.vis_soft_m, l.vis_hard_m) = (Some(1500.0), Some(800.0));
                (l.precip_soft_mmh, l.precip_hard_mmh) = (Some(2.0), Some(5.0));
            }
            Plane | Vtol => {
                (l.wind_soft_mps, l.wind_hard_mps) = (Some(10.0), Some(12.0));
                (l.gust_soft_mps, l.gust_hard_mps) = (Some(13.0), Some(16.0));
                (l.vis_soft_m, l.vis_hard_m) = (Some(2000.0), Some(1000.0));
                (l.precip_soft_mmh, l.precip_hard_mmh) = (Some(4.0), Some(8.0));
            }
            Boat => {
                (l.wind_soft_mps, l.wind_hard_mps) = (Some(10.0), Some(13.0));
                (l.gust_soft_mps, l.gust_hard_mps) = (Some(13.0), Some(16.0));
                (l.current_soft_ratio, l.current_hard_ratio) = (Some(0.5), Some(0.8));
            }
            Ugv => {
                (l.precip_soft_mmh, l.precip_hard_mmh) = (Some(8.0), Some(20.0));
                (l.vis_soft_m, l.vis_hard_m) = (Some(300.0), Some(100.0));
            }
        }
        l
    }

    /// `self` over `base`: what `self` sets, else `base`'s.
    pub fn over(&self, base: &WxLimits) -> WxLimits {
        WxLimits {
            wind_soft_mps: self.wind_soft_mps.or(base.wind_soft_mps),
            wind_hard_mps: self.wind_hard_mps.or(base.wind_hard_mps),
            gust_soft_mps: self.gust_soft_mps.or(base.gust_soft_mps),
            gust_hard_mps: self.gust_hard_mps.or(base.gust_hard_mps),
            vis_soft_m: self.vis_soft_m.or(base.vis_soft_m),
            vis_hard_m: self.vis_hard_m.or(base.vis_hard_m),
            precip_soft_mmh: self.precip_soft_mmh.or(base.precip_soft_mmh),
            precip_hard_mmh: self.precip_hard_mmh.or(base.precip_hard_mmh),
            current_soft_ratio: self.current_soft_ratio.or(base.current_soft_ratio),
            current_hard_ratio: self.current_hard_ratio.or(base.current_hard_ratio),
        }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct WeatherKnobs {
    /// Per platform id: what it sets over the first-draft limits of its kind
    /// (`[rules.delivery.weather.platform.delivery_drone] gust_soft_mps = 11`).
    pub platform: BTreeMap<String, WxLimits>,
    pub keel_clear_m: f64,
    pub keel_hard_m: f64,
    pub flood_clear_m: f64,
    pub dock_level_band_m: f64,
    pub max_age_s: f64,
    /// 0: current conditions only (the archive is a replay, not a forecast).
    pub lookahead_s: u32,
}

impl Default for WeatherKnobs {
    fn default() -> Self {
        WeatherKnobs {
            platform: BTreeMap::new(),
            keel_clear_m: 0.5,
            keel_hard_m: 0.2,
            flood_clear_m: 0.3,
            dock_level_band_m: 0.3,
            max_age_s: 120.0,
            lookahead_s: 0,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct SeparationKnobs {
    pub step_s: f64,
    pub horizon_s: f64,
    pub marginal_factor: f64,
    pub drift_mps: f64,
    pub relevant_km: f64,
    pub air_air_h_m: f64,
    pub air_air_v_m: f64,
    pub air_hub_h_m: f64,
    pub air_hub_v_m: f64,
    pub hub_zone_m: f64,
    /// Rules 17 (policy schema 7, [`crate::rules::PAD_COLUMN_SINCE`]): how far apart two of ours
    /// each in its own pad column (rising from or coming down to a stand or pad at a hub, hovering
    /// over one, or holding at a hub's holding position) must be, m: [`PAD_COLUMN_M`] when absent.
    /// Closer than that, they are in one column, whatever their heights. Never logged under older
    /// rules.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub pad_column_m: Option<f64>,
    pub ground_ground_m: f64,
    pub surface_surface_m: f64,
    /// An aircraft above this height keeps no minimum from ground and surface vehicles.
    pub air_over_ground_m: f64,
    /// A traffic fact older than this is unknown.
    pub max_age_s: f64,
    /// Rules 3 (policy schema 3, [`crate::rules::TRAFFIC_SEPARATION_SINCE`]):
    /// `[rules.delivery.separation.traffic]`, the figures for traffic the fleet does not control;
    /// [`TrafficKnobs::default`] when absent. Never logged under older rules.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub traffic: Option<TrafficKnobs>,
}

impl SeparationKnobs {
    /// `[rules.delivery.separation.traffic]`, or its defaults.
    pub fn traffic_knobs(&self) -> TrafficKnobs {
        self.traffic.clone().unwrap_or_default()
    }

    /// Rules 17: `pad_column_m`, or [`PAD_COLUMN_M`].
    pub fn pad_column(&self) -> f64 {
        self.pad_column_m.unwrap_or(PAD_COLUMN_M)
    }
}

/// Rules 17 ([`crate::rules::PAD_COLUMN_SINCE`]): the pad minimum when the policy names none, m:
/// the closest stands in the scenarios (wind-event's Crissy Field rows, 4 m apart; harbour-city's
/// and coastal-boat's are 5 m), so two of ours on neighbouring stands are each in its own column
/// and nothing nearer is. A nest's pads are a few metres apart too (Wing's 24 aircraft charge on
/// their own pads in about a tennis court).
pub const PAD_COLUMN_M: f64 = 4.0;

/// Rules 3: separation from the traffic the company's picture shows (docs/design/traffic.md
/// section 6, delivery-rules.md section 8.1). Every distance is a draft figure.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct TrafficKnobs {
    /// How far ahead aircraft and small vessels are predicted, s (the tracker's prediction).
    pub horizon_s: f64,
    /// How far ahead ships are predicted for a boat, s (they are slow and predictable).
    pub surface_horizon_s: f64,
    /// Each minimum is widened by the prediction's 1-sigma times this.
    pub sigma_factor: f64,
    /// A track's vertical uncertainty grows at most this fast, m/s: an aircraft holding its
    /// altitude does not wander up and down as a random walk would (its reported vertical rate
    /// is in the prediction).
    pub vrate_mps: f64,
    /// Well clear of a manned aircraft: 2,000 ft horizontally and 250 ft vertically (the ASTM
    /// F3442 small-UAS well-clear volume). Manned aircraft have the right of way (14 CFR 107.37).
    pub manned_h_m: f64,
    pub manned_v_m: f64,
    /// Another operator's drone (Remote ID).
    pub drone_h_m: f64,
    pub drone_v_m: f64,
    /// An air track that broadcasts nothing: what it is is not known.
    pub noncoop_h_m: f64,
    pub noncoop_v_m: f64,
    /// A bearing-only track (a line, not a point) is checked this far ahead, s ...
    pub bearing_horizon_s: f64,
    /// ... and, like a non-cooperative track with no velocity, may have moved this fast, m/s.
    pub noncoop_speed_mps: f64,
    /// A delivery boat keeps at least this closest point of approach from a ship under way:
    /// 0.25 nm.
    pub ship_cpa_m: f64,
    /// ... and stays out of its way (COLREGs rule 9): it does not cross the course line a ship
    /// under way reaches within this, s, ahead of it.
    pub ship_cross_ahead_s: f64,
    /// The classes that are ships for that (others keep `surface_surface_m`).
    pub ship_classes: Vec<String>,
    /// A vessel slower than this is not under way, m/s.
    pub underway_mps: f64,
    /// The picture older than this is unknown, s.
    pub max_age_s: f64,
    /// Rules 19 (policy schema 9, [`crate::rules::VESSEL_WATCH_SINCE`]): a surface track's
    /// predicted 1-sigma grows from its present one at most this fast, m/s. The tracker's
    /// constant-velocity filter grows it as time to the power one and a half, past any change of
    /// course or speed a vessel makes in a minute or two. Absent: no bound (rules 18 and before).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub surface_sigma_mps: Option<f64>,
    /// Rules 19: a surface track that reports itself moored or at anchor (AIS navigational
    /// status) is taken where it is, its 1-sigma at most this, m: such a vessel reports every
    /// three minutes, and the filter's growth between reports made a moored ferry 300 m and more
    /// uncertain. Leaving, it reports under way, and every few seconds. Absent: as any track.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub moored_sigma_m: Option<f64>,
}

impl Default for TrafficKnobs {
    fn default() -> Self {
        TrafficKnobs {
            horizon_s: 60.0,
            surface_horizon_s: 300.0,
            sigma_factor: 1.0,
            vrate_mps: 1.0,
            manned_h_m: 610.0,
            manned_v_m: 76.0,
            drone_h_m: 100.0,
            drone_v_m: 30.0,
            noncoop_h_m: 300.0,
            noncoop_v_m: 60.0,
            bearing_horizon_s: 20.0,
            noncoop_speed_mps: 20.0,
            ship_cpa_m: 463.0,
            ship_cross_ahead_s: 300.0,
            ship_classes: ["cargo", "tanker", "passenger", "ferry"].map(String::from).to_vec(),
            underway_mps: 0.5,
            max_age_s: 10.0,
            surface_sigma_mps: None,
            moored_sigma_m: None,
        }
    }
}

impl TrafficKnobs {
    pub fn validate(&self) -> Result<(), String> {
        let pos = [
            ("horizon_s", self.horizon_s),
            ("surface_horizon_s", self.surface_horizon_s),
            ("manned_h_m", self.manned_h_m),
            ("manned_v_m", self.manned_v_m),
            ("drone_h_m", self.drone_h_m),
            ("drone_v_m", self.drone_v_m),
            ("noncoop_h_m", self.noncoop_h_m),
            ("noncoop_v_m", self.noncoop_v_m),
            ("bearing_horizon_s", self.bearing_horizon_s),
            ("ship_cpa_m", self.ship_cpa_m),
            ("max_age_s", self.max_age_s),
        ];
        for (name, x) in pos {
            if !(x.is_finite() && x > 0.0) {
                return Err(format!("rules.delivery.separation.traffic.{name} must be above 0"));
            }
        }
        let nonneg = [
            ("sigma_factor", self.sigma_factor),
            ("vrate_mps", self.vrate_mps),
            ("noncoop_speed_mps", self.noncoop_speed_mps),
            ("ship_cross_ahead_s", self.ship_cross_ahead_s),
            ("underway_mps", self.underway_mps),
        ];
        for (name, x) in nonneg {
            if !(x.is_finite() && x >= 0.0) {
                return Err(format!("rules.delivery.separation.traffic.{name} must not be negative"));
            }
        }
        for (name, x) in [("surface_sigma_mps", self.surface_sigma_mps), ("moored_sigma_m", self.moored_sigma_m)] {
            if x.is_some_and(|x| !(x.is_finite() && x > 0.0)) {
                return Err(format!("rules.delivery.separation.traffic.{name} must be above 0"));
            }
        }
        if self.horizon_s > 1800.0 || self.surface_horizon_s > 3600.0 {
            return Err("rules.delivery.separation.traffic horizons must be within 30 min (air) and 60 min (surface)".into());
        }
        Ok(())
    }
}

impl Default for SeparationKnobs {
    fn default() -> Self {
        SeparationKnobs {
            step_s: 5.0,
            horizon_s: 300.0,
            marginal_factor: 1.5,
            drift_mps: 0.5,
            relevant_km: 5.0,
            air_air_h_m: 50.0,
            air_air_v_m: 30.0,
            air_hub_h_m: 20.0,
            air_hub_v_m: 15.0,
            hub_zone_m: 100.0,
            pad_column_m: None,
            ground_ground_m: 10.0,
            surface_surface_m: 30.0,
            air_over_ground_m: 20.0,
            max_age_s: 10.0,
            traffic: None,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct NavKnobs {
    pub trusted_acc_m: ByDomain,
    pub degraded_acc_m: ByDomain,
    pub min_sats: u8,
    pub max_hdop: f64,
    pub max_age_s: f64,
    pub jump_m: f64,
    pub range_tol_m: f64,
    pub recover_s: f64,
    /// A reported speed above this times the platform's `max_mps` is impossible.
    pub speed_factor: f64,
    /// Rules 19 (policy schema 9, [`crate::rules::VESSEL_WATCH_SINCE`]):
    /// `[rules.delivery.nav.cross_check]`, how far a vessel's position may stray from its own dead
    /// reckoning and its echo sounder from the chart; [`CrossCheckKnobs::default`] when absent.
    /// Never logged under older rules.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cross_check: Option<CrossCheckKnobs>,
}

impl NavKnobs {
    /// Rules 19: `[rules.delivery.nav.cross_check]`, or its defaults.
    pub fn cross_check_knobs(&self) -> CrossCheckKnobs {
        self.cross_check.clone().unwrap_or_default()
    }
}

/// Rules 19 ([`crate::rules::VESSEL_WATCH_SINCE`]): a vessel's position against what its own
/// sensors say (docs/design/link-and-gnss.md section 6.1, delivery-rules.md section 9). Every
/// figure is a draft.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct CrossCheckKnobs {
    /// The bridge compares the reported track with the dead reckoning over this window, s, and
    /// once they part keeps the dead reckoning from the window's start until they agree again.
    pub window_s: f64,
    /// Disagreement allowed between the reported track and the dead reckoning at any span, m
    /// (the GNSS's own error, the sampling of heading and log once a second).
    pub dr_tol_m: f64,
    /// ... growing by this for every second of the span, m/s: what the dead reckoning cannot
    /// know (the error of the current model, the compass's deviation, the log's calibration, the
    /// wind's leeway).
    pub dr_drift_mps: f64,
    /// Disagreement allowed between the sounded and the charted depth, m ...
    pub depth_tol_m: f64,
    /// ... plus this share of the charted depth (a chart's soundings and the grid between them).
    pub depth_tol_frac: f64,
}

impl Default for CrossCheckKnobs {
    fn default() -> Self {
        CrossCheckKnobs { window_s: 60.0, dr_tol_m: 40.0, dr_drift_mps: 0.3, depth_tol_m: 2.0, depth_tol_frac: 0.3 }
    }
}

impl CrossCheckKnobs {
    /// How far the reported track may be from the dead reckoning after `span_s`, m.
    pub fn dr_tolerance_m(&self, span_s: f64) -> f64 {
        self.dr_tol_m + self.dr_drift_mps * span_s.max(0.0)
    }

    /// How far the sounded depth may be from the charted one, m.
    pub fn depth_tolerance_m(&self, chart_m: f64) -> f64 {
        self.depth_tol_m + self.depth_tol_frac * chart_m.max(0.0)
    }

    pub fn validate(&self) -> Result<(), String> {
        for (name, x, lo) in [
            ("window_s", self.window_s, 5.0),
            ("dr_tol_m", self.dr_tol_m, 1.0),
            ("dr_drift_mps", self.dr_drift_mps, 0.0),
            ("depth_tol_m", self.depth_tol_m, 0.1),
            ("depth_tol_frac", self.depth_tol_frac, 0.0),
        ] {
            if !(x.is_finite() && x >= lo) {
                return Err(format!("rules.delivery.nav.cross_check.{name} must be at least {lo}"));
            }
        }
        if self.window_s > 600.0 || self.depth_tol_frac > 1.0 {
            return Err("rules.delivery.nav.cross_check: window_s at most 600, depth_tol_frac at most 1".into());
        }
        Ok(())
    }
}

impl Default for NavKnobs {
    fn default() -> Self {
        NavKnobs {
            trusted_acc_m: ByDomain { air: 5.0, ground: 8.0, surface: 10.0 },
            degraded_acc_m: ByDomain { air: 15.0, ground: 20.0, surface: 25.0 },
            min_sats: 6,
            max_hdop: 2.0,
            max_age_s: 5.0,
            jump_m: 30.0,
            range_tol_m: 150.0,
            recover_s: 20.0,
            speed_factor: 1.2,
            cross_check: None,
        }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct DropZoneKnobs {
    /// How long a person's confirmation of a drop zone stands when standing approvals are off
    /// (rules 1, or `standing_approvals = false`).
    pub confirm_valid_s: u32,
    pub obs_max_age_s: f64,
    pub descent_gust_mps: f64,
    pub descent_gust_hard_mps: f64,
    pub max_slope_deg: f64,
    /// Rules 2 (policy schema 2, [`crate::rules::STANDING_APPROVALS_SINCE`]): whether a drop
    /// zone's standing approval (and a person's approval of a new delivery point) stands in for a
    /// confirmation, with no time limit. Absent: yes from rules 2. `false` restores the rules 1
    /// procedure, a person's confirmation within `confirm_valid_s` for every zone but a hub pad:
    /// the comparison setting (`sim/policy-strict.toml`). Never logged under rules 1.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub standing_approvals: Option<bool>,
}

impl Default for DropZoneKnobs {
    fn default() -> Self {
        DropZoneKnobs {
            confirm_valid_s: 3600,
            obs_max_age_s: 30.0,
            descent_gust_mps: 8.0,
            descent_gust_hard_mps: 10.0,
            max_slope_deg: 10.0,
            standing_approvals: None,
        }
    }
}

/// The failsafe plan policy expects of a platform: the action and the timers (seconds without a
/// ground-station heartbeat) it may carry (each radio class has its own).
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ExpectedPlan {
    pub action: LostLinkAction,
    pub timer_s: Vec<f64>,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct LostLinkKnobs {
    pub gap_hold_s: f64,
    pub release_wait_s: f64,
    pub car_hold_s: f64,
    /// By platform id; a platform with none is checked against its kind's default.
    pub platform: BTreeMap<String, ExpectedPlan>,
}

impl Default for LostLinkKnobs {
    fn default() -> Self {
        LostLinkKnobs { gap_hold_s: 30.0, release_wait_s: 30.0, car_hold_s: 60.0, platform: BTreeMap::new() }
    }
}

impl LostLinkKnobs {
    /// The plan expected of a platform: its entry, else the kind's first-draft default
    /// (delivery-rules.md 11.1; the car uses RTL until a fleet-side timer exists).
    pub fn expected(&self, platform_id: &str, kind: crate::catalog::AutopilotKind) -> ExpectedPlan {
        use crate::catalog::AutopilotKind::*;
        if let Some(p) = self.platform.get(platform_id) {
            return p.clone();
        }
        match kind {
            Copter | Blimp => ExpectedPlan { action: LostLinkAction::Rtl, timer_s: vec![10.0] },
            Plane | Vtol => ExpectedPlan { action: LostLinkAction::Rtl, timer_s: vec![5.0, 30.0] },
            // a rover's timer is FS_GCS_TIMEOUT plus FS_TIMEOUT (1.5 s)
            Ugv => ExpectedPlan { action: LostLinkAction::Rtl, timer_s: vec![11.5] },
            Boat => ExpectedPlan { action: LostLinkAction::Rtl, timer_s: vec![11.5, 31.5] },
        }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct RerouteKnobs {
    pub auto_added_pct: f64,
    pub join_m: f64,
}

impl Default for RerouteKnobs {
    fn default() -> Self {
        RerouteKnobs { auto_added_pct: 25.0, join_m: 150.0 }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct AbortKnobs {
    pub people_buffer_m: f64,
    pub final_approach_s: f64,
}

impl Default for AbortKnobs {
    fn default() -> Self {
        AbortKnobs { people_buffer_m: 100.0, final_approach_s: 20.0 }
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(default, deny_unknown_fields)]
pub struct HubKnobs {
    pub swap_s: u32,
    pub charge_s: u32,
    /// Rules 18 (policy schema 8, [`crate::rules::ENERGY_PRIORITY_SINCE`]): how long the hub takes
    /// to bring one waiting aircraft in, s, for the wait a holder can expect (a turn for each queued
    /// before it and one for its own): [`HUB_TURN_S`] when absent (rules 17's figure). Never logged
    /// under older rules.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub turn_s: Option<f64>,
    /// Rules 18: how long before its spare energy would no longer last the wait it can expect an
    /// aircraft holding for the hub is put energy first (the hub clears its way), s of its hover
    /// draw: [`HUB_ENERGY_LEAD_S`] when absent.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub energy_lead_s: Option<f64>,
    /// Rules 18: after a ground stop at the hub ends, or the weather stops holding its departures,
    /// how long its waiting returns go first (by energy) before departures that meet them, s:
    /// [`HUB_RELEASE_S`] when absent.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub release_s: Option<f64>,
}

impl Default for HubKnobs {
    fn default() -> Self {
        HubKnobs { swap_s: 120, charge_s: 2400, turn_s: None, energy_lead_s: None, release_s: None }
    }
}

impl HubKnobs {
    /// Rules 18: `turn_s`, or [`HUB_TURN_S`].
    pub fn turn(&self) -> f64 {
        self.turn_s.unwrap_or(HUB_TURN_S)
    }

    /// Rules 18: `energy_lead_s`, or [`HUB_ENERGY_LEAD_S`].
    pub fn energy_lead(&self) -> f64 {
        self.energy_lead_s.unwrap_or(HUB_ENERGY_LEAD_S)
    }

    /// Rules 18: `release_s`, or [`HUB_RELEASE_S`].
    pub fn release(&self) -> f64 {
        self.release_s.unwrap_or(HUB_RELEASE_S)
    }
}

/// Rules 17 and 18: the hub's turn when the policy names none, s: a first-draft planning figure,
/// about the time an arrival's way in from the holding ring and a departure's climb-out keep the
/// hub's zone.
pub const HUB_TURN_S: f64 = 30.0;

/// Rules 18: how early the hub acts on a holder's energy when the policy names no lead, s: four
/// turns, time enough to pause the departures that meet its way in and for those already climbing
/// out to clear it.
pub const HUB_ENERGY_LEAD_S: f64 = 120.0;

/// Rules 18: how long a hub brings its waiting returns in first after a ground stop or a wind hold
/// when the policy names no figure, s: ten turns.
pub const HUB_RELEASE_S: f64 = 300.0;

impl DeliveryRules {
    /// The numbers must be ones a rule can work with.
    pub fn validate(&self) -> Result<(), String> {
        let pos = |name: &str, x: f64| {
            if x.is_finite() && x > 0.0 {
                Ok(())
            } else {
                Err(format!("rules.delivery.{name} must be above 0"))
            }
        };
        pos("geofence.sample_m", self.geofence.sample_m)?;
        pos("energy.max_age_s", self.energy.max_age_s)?;
        pos("energy.max_age_slow_s", self.energy.max_age_slow_s)?;
        pos("separation.step_s", self.separation.step_s)?;
        pos("separation.horizon_s", self.separation.horizon_s)?;
        pos("dropzone.obs_max_age_s", self.dropzone.obs_max_age_s)?;
        pos("weather.max_age_s", self.weather.max_age_s)?;
        if !(0.0..=1.0).contains(&self.energy.min_ground_speed_frac) {
            return Err("rules.delivery.energy.min_ground_speed_frac must be 0..1".into());
        }
        if !(0.0..=1.0).contains(&self.payload.derate_floor) || !(0.0..=1.0).contains(&self.payload.hold_frac) {
            return Err("rules.delivery.payload derate_floor and hold_frac must be 0..1".into());
        }
        if self.energy.hold_band_pct < 0.0 || self.energy.wind_margin < 0.0 {
            return Err("rules.delivery.energy hold_band_pct and wind_margin must not be negative".into());
        }
        if self.weather.keel_hard_m > self.weather.keel_clear_m {
            return Err("rules.delivery.weather.keel_hard_m must not exceed keel_clear_m".into());
        }
        if let Some(t) = &self.separation.traffic {
            t.validate()?;
        }
        if let Some(c) = &self.nav.cross_check {
            c.validate()?;
        }
        // rules 17: a pad minimum is a few metres, never more than the air minimum it stands in for
        if let Some(p) = self.separation.pad_column_m
            && !(p.is_finite() && p > 0.0 && p <= self.separation.air_air_h_m)
        {
            return Err("rules.delivery.separation.pad_column_m must be above 0 and at most air_air_h_m".into());
        }
        // rules 18: the hub's turn is some seconds, its lead and its release not negative
        if self.hub.turn_s.is_some_and(|t| !(t.is_finite() && t > 0.0))
            || [self.hub.energy_lead_s, self.hub.release_s].into_iter().flatten().any(|x| !(x.is_finite() && x >= 0.0))
        {
            return Err("rules.delivery.hub turn_s must be above 0, energy_lead_s and release_s 0 or more".into());
        }
        Ok(())
    }
}
