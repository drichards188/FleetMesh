//! Incidents (docs/design/incidents.md section 2): the items of one cause at one hub over the last
//! ten minutes, so the person answers the pattern instead of each item. A view only: computed from
//! the Inbox, the watch officer's items and what each settled lately, never logged, and deciding
//! nothing.
//!
//! An item's cause is the family of its reason codes (a held order's non-passing checks, a failed
//! delivery's refusing checks, else its alert's kind). Items of one hub whose codes are all of one
//! family, seen within [`WINDOW_MS`], make an incident once there are [`MIN_ITEMS`] of them and one
//! was seen within [`ACTIVE_MS`]: open ones (the person's, or the officer's still) and ones already
//! settled (decided, turned down, expired, withdrawn). An item whose codes span families is never
//! in an incident of one of them: its cause is the whole set ("traffic and weather"), so it stands
//! apart from each, and each incident lists the open items at its hub that are not part of it, so
//! grouping never hides the odd one out. Three items of the same whole set at one hub are a pattern
//! of their own (2026-12-05: harbour-city's boats, held together at their dock for the current and
//! a ship's closest approach every few minutes, reached the person as three single cards each time).

use std::collections::{BTreeMap, BTreeSet};

use serde::Serialize;

/// This many items of one cause at one hub make an incident.
pub const MIN_ITEMS: usize = 3;
/// Rules 24: this many vehicles of one hub that came down make an incident: a second is already
/// the pattern of a common cause (the Pendleton case: two aircraft of one release, minutes apart).
pub const MIN_DOWN: usize = 2;
/// How far back an incident counts its items, ms.
pub const WINDOW_MS: i64 = 600_000;
/// An incident is open while one of its items was seen this recently, ms.
pub const ACTIVE_MS: i64 = 180_000;

/// An item as the grouping reads it.
#[derive(Clone, Debug, PartialEq)]
pub struct Item {
    /// `intent:<id>` or `alert:<id>`, as triage names it
    pub key: String,
    /// `held` or `alert`
    pub class: &'static str,
    /// the order's kind or the alert's
    pub kind: String,
    /// the hub of its vehicle: at it now, else its base
    pub hub: Option<String>,
    /// its reason codes (none for an alert that names no check)
    pub codes: Vec<String>,
    /// in the Inbox now (else settled since)
    pub open: bool,
    /// open and in the person's Inbox (an open one not: the officer's still)
    pub mine: bool,
    /// when it was last seen open (the decision clock, ms)
    pub last_ms: i64,
}

#[derive(Clone, Debug, PartialEq, Serialize)]
pub struct Incident {
    /// `<family>@<hub>`
    pub id: String,
    /// its cause: one family, or the whole set of an item whose codes span several
    /// ("traffic and weather", [`cause`])
    pub family: String,
    pub hub: String,
    /// its items in the person's Inbox now (their cards fold into its card), held orders first
    pub items: Vec<String>,
    /// its open items with the watch officer now, held orders first: what the officer triages of
    /// the pattern (2026-12-05, so a wake can answer the pattern once and name the rest)
    pub waiting: Vec<String>,
    /// its items over the window: held orders and alerts
    pub held: usize,
    pub alerts: usize,
    /// of them: in the person's Inbox now, with the watch officer now, settled since
    pub mine: usize,
    pub with_officer: usize,
    pub settled: usize,
    /// the reason codes among its items
    pub codes: Vec<String>,
    /// the person's open items at its hub of another cause, or of several: never folded into it
    pub others: Vec<String>,
    /// Rules 37: a pattern of the area: the hubs one cause is at together, each with its own
    /// pattern (`hub` is then `area`; empty for a hub's own pattern)
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub hubs: Vec<String>,
}

/// Rules 37: the `hub` of a pattern that spans hubs.
pub const AREA: &str = "area";

/// Rules 37 ([`fleetmesh_decide::OFFICER_WATCHES_SINCE`], with the policy's `[officer.watches]`):
/// one cause at `min_hubs` hubs or more at once (each a pattern of its own there) is one pattern
/// of the area, `<family>@area`, in place of a pattern a hub: its items are theirs together, and
/// its hubs are named so that one decision answers them all. Only the causes hubs can share
/// (`families`: a weather cell, a backhaul's outage); a pattern not of a hub (vehicles down of one
/// release, packs of one batch) is of its carrier already and stays as it is.
pub fn fold_areas(incidents: Vec<Incident>, min_hubs: usize, families: &[String], is_hub: impl Fn(&str) -> bool) -> Vec<Incident> {
    if min_hubs < 2 {
        return incidents;
    }
    let mut by: BTreeMap<String, Vec<Incident>> = BTreeMap::new();
    let mut out: Vec<Incident> = Vec::new();
    for i in incidents {
        if families.contains(&i.family) && is_hub(&i.hub) {
            by.entry(i.family.clone()).or_default().push(i);
        } else {
            out.push(i);
        }
    }
    for (family, mut parts) in by {
        if parts.len() < min_hubs {
            out.append(&mut parts);
            continue;
        }
        parts.sort_by(|a, b| a.hub.cmp(&b.hub));
        let sum = |f: fn(&Incident) -> usize| parts.iter().map(f).sum::<usize>();
        let all = |f: fn(&Incident) -> &Vec<String>| {
            let mut v: Vec<String> = parts.iter().flat_map(|p| f(p).iter().cloned()).collect();
            v.sort_by_key(|k| (!k.starts_with("intent:"), k.clone()));
            v.dedup();
            v
        };
        let items = all(|p| &p.items);
        let codes: BTreeSet<String> = parts.iter().flat_map(|p| p.codes.iter().cloned()).collect();
        out.push(Incident {
            id: format!("{family}@{AREA}"),
            hub: AREA.to_string(),
            held: sum(|p| p.held),
            alerts: sum(|p| p.alerts),
            mine: sum(|p| p.mine),
            with_officer: sum(|p| p.with_officer),
            settled: sum(|p| p.settled),
            waiting: all(|p| &p.waiting),
            codes: codes.into_iter().collect(),
            others: all(|p| &p.others).into_iter().filter(|k| !items.contains(k)).collect(),
            hubs: parts.iter().map(|p| p.hub.clone()).collect(),
            items,
            family,
        });
    }
    out.sort_by(|a, b| (b.held + b.alerts).cmp(&(a.held + a.alerts)).then(a.id.cmp(&b.id)));
    out
}

/// The family of a reason code.
pub fn family(code: &str) -> Option<&'static str> {
    let c = code;
    if c.starts_with("WX_") || c == "DZ_GUST_AT_ZONE" || c.starts_with("PAYLOAD_") || c.starts_with("TIDE_") {
        Some("weather")
    } else if c.starts_with("SEP_TRAFFIC") || c.starts_with("SEP_SHIP") || c == "SEP_PICTURE_DEGRADED" {
        Some("traffic")
    } else if c.starts_with("SEP_") {
        Some("separation")
    } else if c.starts_with("NAV_") {
        Some("navigation")
    } else if c.starts_with("LINK_") {
        Some("link")
    } else if c.starts_with("ENERGY_") {
        Some("energy")
    } else if c.starts_with("GEOFENCE_") {
        Some("airspace")
    } else if c.starts_with("DZ_") {
        Some("drop zone")
    } else {
        None
    }
}

/// The family of an alert that names no check, by its kind (under the rules `under`).
fn kind_family(kind: &str, under: Under) -> Option<&'static str> {
    // rules 27 (2026-12-06, the officer-chain audit B7): the alerts that grouped with nothing, so
    // five suspect packs of one batch reached the person as five cards. A suspect pack is of its
    // pack batch (grouped by the batch, wherever based); a spoof is navigation's; an energy hold
    // is energy's; an order nothing confirmed is the link's; aircraft set down away from a hub
    // and boats aground are their own. A hub's weather past its limits is one alert per hub, so
    // it stays its own card.
    // rules 28: parcels at risk of missing their commitment, by the hub they wait at
    if under.signals && kind == "parcel_at_risk" {
        return Some("commitments");
    }
    // rules 31: the two that grouped with nothing and flooded the officer on wind-event
    if under.fleet_kinds {
        match kind {
            "fleet_conflict" => return Some("separation"),
            "parcel_no_vehicle" => return Some("commitments"),
            _ => {}
        }
    }
    if under.more_kinds {
        match kind {
            "pack_suspect" => return Some("pack batch"),
            "spoof_suspected" => return Some("navigation"),
            "hold_energy" => return Some("energy"),
            "may_be_running" => return Some("link"),
            "landed_away" => return Some("landed away"),
            "aground" => return Some("aground"),
            _ => {}
        }
    }
    if kind.starts_with("traffic_") {
        Some("traffic")
    } else if kind == "nav_monitor" {
        Some("navigation")
    } else if kind == "lost_link" || kind == "silent_long" {
        Some("link")
    } else if kind == "drop_not_clear" {
        Some("drop zone")
    } else if kind == "line_lost" {
        Some("line lost")
    } else if kind == "vehicle_down" {
        // rules 24: vehicles that came down (raised only from rules 24)
        Some("vehicle down")
    } else if kind == "restriction_ahead" {
        Some("airspace")
    } else {
        None
    }
}

/// The rules the grouping runs under (the run's version).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Under {
    /// Rules 23 ([`fleetmesh_decide::TURN_DOWN_SPACING_SINCE`]): an item whose codes span
    /// families is a pattern of the whole set (under older rules, of none).
    pub whole_cause: bool,
    /// Rules 24 ([`fleetmesh_decide::FAULT_RESPONSE_SINCE`]): two vehicles down are a pattern.
    pub down_pair: bool,
    /// Rules 27 ([`fleetmesh_decide::PATTERN_LIMITS_SINCE`]): the alert kinds that grouped with
    /// nothing have a family ([`kind_family`]), and two suspect packs of one batch are a pattern.
    pub more_kinds: bool,
    /// Rules 28 ([`fleetmesh_decide::SILENT_SIGNALS_SINCE`]): parcels at risk are a pattern of their
    /// hub (`commitments`).
    pub signals: bool,
    /// Rules 31 ([`fleetmesh_decide::PATTERN_VERDICTS_SINCE`]): a wait for another of the fleet's
    /// vehicles (`fleet_conflict`) is the fleet's own spacing (`separation`), and a parcel no
    /// vehicle can take (`parcel_no_vehicle`) is of its hub's commitments.
    pub fleet_kinds: bool,
}

impl Under {
    pub fn rules(version: u32) -> Under {
        Under {
            whole_cause: version >= fleetmesh_decide::TURN_DOWN_SPACING_SINCE,
            down_pair: version >= fleetmesh_decide::FAULT_RESPONSE_SINCE,
            more_kinds: version >= fleetmesh_decide::PATTERN_LIMITS_SINCE,
            signals: version >= fleetmesh_decide::SILENT_SIGNALS_SINCE,
            fleet_kinds: version >= fleetmesh_decide::PATTERN_VERDICTS_SINCE,
        }
    }
}

/// How many items of a cause make an incident: [`MIN_DOWN`] vehicles down from rules 24
/// ([`fleetmesh_decide::FAULT_RESPONSE_SINCE`]) and suspect packs of one batch from rules 27,
/// else [`MIN_ITEMS`].
fn min_items(family: &str, under: Under) -> usize {
    if (under.down_pair && family == "vehicle down") || (under.more_kinds && family == "pack batch") { MIN_DOWN } else { MIN_ITEMS }
}

/// An item's cause: the family all its codes share (its kind's when it has none); when they span
/// families, the whole set of them, named in order ("traffic and weather"); none when a code has no
/// family or the item says nothing. Our own fleet's spacing (`separation`: the hub's sequencing, a
/// route crossing another of ours, which automation waits out) rides along with another cause
/// (2026-12-05): a delivery held for the gust at its zone and the hub's sequencing is the gust's.
/// Other traffic, navigation and the rest never ride along: an item held for the gust and other
/// traffic is of "traffic and weather", never of the gust's pattern. Under rules older than 23 an
/// item whose codes span families has no cause: it is in no pattern.
#[cfg(test)]
pub fn cause(item: &Item) -> Option<String> {
    cause_under(item, Under::rules(fleetmesh_decide::RULES_VERSION))
}

/// [`cause`] under the rules `under`.
pub fn cause_under(item: &Item, under: Under) -> Option<String> {
    if item.codes.is_empty() {
        return kind_family(&item.kind, under).map(str::to_string);
    }
    let mut fams: BTreeSet<Option<&'static str>> = item.codes.iter().map(|c| family(c)).collect();
    if fams.len() > 1 {
        fams.remove(&Some("separation"));
    }
    let fams: Option<Vec<&'static str>> = fams.into_iter().collect();
    match fams?.as_slice() {
        [] => None,
        [f] => Some((*f).to_string()),
        [rest @ .., last] if under.whole_cause => Some(format!("{} and {last}", rest.join(", "))),
        _ => None,
    }
}

/// The incidents among `items` at `now_ms`, the largest first (then by id), under the newest rules.
#[cfg(test)]
pub fn group(items: &[Item], now_ms: i64) -> Vec<Incident> {
    group_under(items, now_ms, Under::rules(fleetmesh_decide::RULES_VERSION))
}

/// [`group`], under the rules `under`.
pub fn group_under(items: &[Item], now_ms: i64, under: Under) -> Vec<Incident> {
    let mut by: BTreeMap<(String, String), Vec<&Item>> = BTreeMap::new();
    for i in items.iter().filter(|i| now_ms - i.last_ms <= WINDOW_MS) {
        if let (Some(f), Some(h)) = (cause_under(i, under), i.hub.as_ref()) {
            by.entry((f, h.clone())).or_default().push(i);
        }
    }
    let mut out: Vec<Incident> = by
        .into_iter()
        .filter(|((family, _), v)| v.len() >= min_items(family, under) && v.iter().any(|i| now_ms - i.last_ms <= ACTIVE_MS))
        .map(|((family, hub), mut v)| {
            v.sort_by_key(|i| (i.class != "held", i.key.clone()));
            let keys: BTreeSet<&str> = v.iter().map(|i| i.key.as_str()).collect();
            let others = items
                .iter()
                .filter(|i| i.mine && i.hub.as_deref() == Some(hub.as_str()) && !keys.contains(i.key.as_str()))
                .map(|i| i.key.clone())
                .collect();
            let codes: BTreeSet<String> = v.iter().flat_map(|i| i.codes.iter().cloned()).collect();
            Incident {
                id: format!("{family}@{hub}"),
                family,
                held: v.iter().filter(|i| i.class == "held").count(),
                alerts: v.iter().filter(|i| i.class == "alert").count(),
                mine: v.iter().filter(|i| i.mine).count(),
                with_officer: v.iter().filter(|i| i.open && !i.mine).count(),
                settled: v.iter().filter(|i| !i.open).count(),
                items: v.iter().filter(|i| i.mine).map(|i| i.key.clone()).collect(),
                waiting: v.iter().filter(|i| i.open && !i.mine).map(|i| i.key.clone()).collect(),
                codes: codes.into_iter().collect(),
                others,
                hub,
                hubs: Vec::new(),
            }
        })
        .collect();
    out.sort_by(|a, b| (b.held + b.alerts).cmp(&(a.held + a.alerts)).then(a.id.cmp(&b.id)));
    out
}

impl super::Decision {
    /// The incidents now: every Inbox item open now (the person's and the watch officer's,
    /// `all_held` and `all_alerts`) remembered with the ones seen within the window and settled
    /// since; each marked the person's when their Inbox shows it.
    pub(super) fn incidents_of(&self, all_held: &[serde_json::Value], all_alerts: &[super::alerts::Alert]) -> Vec<Incident> {
        let now = fleetmesh_decide::Clock::now(&self.clock).0;
        let mut open: Vec<Item> = Vec::new();
        for v in all_held {
            let Some(id) = v["id"].as_u64() else { continue };
            let codes: Vec<String> = v["checks"]
                .as_array()
                .into_iter()
                .flatten()
                .filter(|c| c["outcome"] != "pass")
                .flat_map(|c| c["codes"].as_array().cloned().unwrap_or_default())
                .filter_map(|c| c.as_str().map(str::to_string))
                .collect();
            let uid = v["uids"].as_array().and_then(|u| u.first()).and_then(|u| u.as_u64().or_else(|| u.as_str().and_then(|s| s.parse().ok())));
            let key = format!("intent:{id}");
            let mine = self.person_sees(&key);
            open.push(Item { key, class: "held", kind: v["kind"].as_str().unwrap_or("").to_string(), hub: uid.and_then(|u| self.hub_of(u)), codes, open: true, mine, last_ms: now });
        }
        let r25 = self.rules.at_least(fleetmesh_decide::FAULT_DECISIONS_SINCE);
        let r27 = self.rules.pattern_limits();
        for a in all_alerts {
            let key = format!("alert:{}", a.id);
            let mine = self.person_sees(&key);
            // rules 25: vehicles that came down are one cause by what they share (a platform's
            // release, or a pack batch), wherever they are based: the Pendleton aircraft were of one
            // release, not of one hub; rules 27: suspect packs by their pack batch
            let hub = if r25 && a.kind == "vehicle_down" {
                self.down_scope(a.uid).or_else(|| self.hub_of(a.uid))
            } else if a.kind == super::signals::AT_RISK {
                self.alert_hub(a)
            } else if r27 && a.kind == "pack_suspect" {
                self.pack_batch_of(&super::snapshot::duid(a.uid)).map(|b| format!("pack batch {b}")).or_else(|| self.hub_of(a.uid))
            } else {
                self.hub_of(a.uid)
            };
            open.push(Item { key, class: "alert", kind: a.kind.to_string(), hub, codes: self.alert_codes(&a.id), open: true, mine, last_ms: now });
        }
        let items: Vec<Item> = {
            let mut rt = self.rt();
            let seen = &mut rt.incident_seen;
            for i in seen.values_mut() {
                i.open = false;
                i.mine = false;
            }
            for i in open {
                seen.insert(i.key.clone(), i);
            }
            seen.retain(|_, i| now - i.last_ms <= WINDOW_MS);
            seen.values().cloned().collect()
        };
        let incidents = group_under(&items, now, Under::rules(self.rules.rules_version));
        // rules 37: one cause at several hubs is one pattern of the area
        let watches = if self.rules.officer_watches() { self.lock().engine.policy().officer.as_ref().and_then(|o| o.watches.clone()) } else { None };
        match watches {
            Some(w) => fold_areas(incidents, w.area_min_hubs as usize, &w.area_families, |h| self.places.hubs.contains_key(h)),
            None => incidents,
        }
    }

    /// The hub an alert is of: where its parcel waits (rules 28: a parcel at risk), else its
    /// vehicle's (at it now, else its base).
    pub(super) fn alert_hub(&self, a: &super::alerts::Alert) -> Option<String> {
        if a.kind == super::signals::AT_RISK {
            // rules 28: a parcel at risk is of the hub it waits at
            let at = self.rt().controls.at_risk.get(a.id.strip_prefix("at_risk:").unwrap_or_default()).map(|r| r.hub.clone());
            return at.or_else(|| self.hub_of(a.uid));
        }
        self.hub_of(a.uid)
    }

    /// The hub a vehicle is at (within a hub's catchment), else its base.
    pub(super) fn hub_of(&self, uid: crate::vehicle::Uid) -> Option<String> {
        let cell = self.world.vehicles().into_iter().find(|c| c.uid == uid)?;
        let (pos, ap_home) = cell.read(|v| (v.pos, v.home));
        let at = pos
            .map(|p| fleetmesh_decide::LonLat::new(p.1, p.0))
            .and_then(|p| self.places.nearest_hub(p))
            .filter(|(h, d)| *d <= super::delivery_rt::hub_catchment(h.radius_m))
            .map(|(h, _)| h.id.clone());
        at.or_else(|| self.home_hub(&super::snapshot::duid(uid), ap_home.map(|h| fleetmesh_decide::LonLat::new(h.1, h.0))))
    }

    /// Rules 25: what a vehicle that came down shares with others of the fleet, in words: its
    /// platform's software release, else its pack batch (none: the fleet file names neither).
    fn down_scope(&self, uid: crate::vehicle::Uid) -> Option<String> {
        // rules 28: one its pack brought down is of its pack batch; one the weather brought down,
        // of its hub (the hub's weather is what they share)
        if self.rules.down_evidence() {
            let u = super::snapshot::duid(uid);
            match self.rt().controls.down_causes.get(&u).copied() {
                Some("pack") => return self.pack_batch_of(&u).map(|b| format!("pack batch {b}")),
                Some("weather") => return None,
                _ => {}
            }
        }
        let (platform, release, batch) = self.roster_of(&super::snapshot::duid(uid));
        let p = platform.unwrap_or_else(|| "vehicle".into()).replace('_', " ");
        release.map(|r| format!("{p} release {r}")).or_else(|| batch.map(|b| format!("{p} batch {b}")))
    }

    /// The codes behind a delivery's alert: the checks that refused or held its last try.
    fn alert_codes(&self, id: &str) -> Vec<String> {
        let Some(p) = super::alerts::subject(id).strip_prefix("delivery:") else { return Vec::new() };
        let rt = self.rt();
        let Some(r) = rt.parcels.get(p) else { return Vec::new() };
        r.failure.as_ref().or(r.ends.last()).map(|e| e.codes.clone()).unwrap_or_default()
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    const NOW: i64 = 1_000_000;

    fn held(id: u32, hub: &str, codes: &[&str]) -> Item {
        Item { key: format!("intent:{id}"), class: "held", kind: "pickup".into(), hub: Some(hub.into()), codes: codes.iter().map(|c| c.to_string()).collect(), open: true, mine: true, last_ms: NOW }
    }

    fn alert(id: &str, kind: &str, hub: &str, codes: &[&str]) -> Item {
        Item { key: format!("alert:{id}"), class: "alert", kind: kind.into(), hub: Some(hub.into()), codes: codes.iter().map(|c| c.to_string()).collect(), open: true, mine: true, last_ms: NOW }
    }

    /// Rules 24: two vehicles of one hub that came down are one pattern; under older rules two
    /// items were never one.
    #[test]
    fn two_vehicles_down_at_one_hub_are_a_pattern_from_rules_24() {
        let items = vec![alert("down:1", "vehicle_down", "hub-crissy", &[]), alert("down:3", "vehicle_down", "hub-crissy", &[])];
        let now = Under::rules(fleetmesh_decide::FAULT_RESPONSE_SINCE);
        let got = group_under(&items, NOW, now);
        assert_eq!(got.len(), 1, "{got:?}");
        assert_eq!((got[0].id.as_str(), got[0].alerts), ("vehicle down@hub-crissy", 2));
        assert!(group_under(&items, NOW, Under::rules(fleetmesh_decide::FAULT_RESPONSE_SINCE - 1)).is_empty());
        assert!(group_under(&items[..1], NOW, now).is_empty(), "one is one vehicle's");
    }

    /// Rules 27: alerts that grouped with nothing have a family; two suspect packs of one batch
    /// are a pattern (the caller keys them by the batch); a spoof joins navigation, an energy hold
    /// energy; a hub's weather past its limits stays its own card.
    #[test]
    fn suspect_packs_spoofs_and_energy_holds_group_from_rules_27() {
        let r27 = Under::rules(fleetmesh_decide::PATTERN_LIMITS_SINCE);
        let r26 = Under::rules(fleetmesh_decide::PATTERN_LIMITS_SINCE - 1);
        let packs = vec![alert("pack:1", "pack_suspect", "pack batch B-0611", &[]), alert("pack:2", "pack_suspect", "pack batch B-0611", &[])];
        let got = group_under(&packs, NOW, r27);
        assert_eq!(got.iter().map(|i| i.id.as_str()).collect::<Vec<_>>(), vec!["pack batch@pack batch B-0611"]);
        assert!(group_under(&packs, NOW, r26).is_empty(), "rules 26: each its own card");
        let nav = vec![alert("spoof:1", "spoof_suspected", "hub-a", &[]), alert("nav:2", "nav_monitor", "hub-a", &[]), held(3, "hub-a", &["NAV_UNTRUSTED"])];
        assert_eq!(group_under(&nav, NOW, r27).first().map(|i| i.id.as_str()), Some("navigation@hub-a"));
        let energy = vec![alert("e:1", "hold_energy", "hub-a", &[]), held(2, "hub-a", &["ENERGY_MARGIN_THIN"]), held(3, "hub-a", &["ENERGY_MARGIN_THIN"])];
        assert_eq!(group_under(&energy, NOW, r27).first().map(|i| i.held), Some(2));
        assert_eq!(cause_under(&alert("w:1", "hub_weather", "hub-a", &[]), r27), None);
    }

    #[test]
    fn items_of_one_cause_at_one_hub_are_one_incident_and_the_odd_one_out_stays_out() {
        let items = vec![
            held(1, "hub-crissy", &["WX_GUST_LIMIT_MARGINAL"]),
            held(2, "hub-crissy", &["WX_GUST_LIMIT_MARGINAL", "PAYLOAD_NEAR_MAX"]),
            alert("delivery:p-4", "delivery_failed", "hub-crissy", &["DZ_GUST_AT_ZONE"]),
            held(3, "hub-crissy", &["NAV_DEGRADED"]),
            held(5, "hub-crissy", &["WX_GUST_LIMIT_MARGINAL", "ENERGY_MARGIN_THIN"]),
            held(6, "hub-pier", &["WX_GUST_LIMIT_MARGINAL"]),
        ];
        let got = group(&items, NOW);
        assert_eq!(got.len(), 1, "{got:?}");
        let i = &got[0];
        assert_eq!((i.id.as_str(), i.family.as_str()), ("weather@hub-crissy", "weather"));
        assert_eq!(i.items, vec!["intent:1", "intent:2", "alert:delivery:p-4"], "held orders first; the alert joins by its codes");
        assert_eq!((i.held, i.alerts, i.mine, i.with_officer, i.settled), (2, 1, 3, 0, 0));
        assert_eq!(i.others, vec!["intent:3", "intent:5"], "navigation, and wind with energy: not folded in");
    }

    #[test]
    fn an_incident_counts_what_the_officer_holds_and_has_settled_in_its_window() {
        let items = vec![
            Item { mine: false, ..held(1, "hub-crissy", &["WX_GUST_LIMIT_MARGINAL"]) },
            Item { open: false, mine: false, last_ms: NOW - 120_000, ..held(2, "hub-crissy", &["WX_GUST_LIMIT_MARGINAL"]) },
            Item { open: false, mine: false, last_ms: NOW - 300_000, ..held(3, "hub-crissy", &["WX_GUST_LIMIT_MARGINAL"]) },
            Item { open: false, mine: false, last_ms: NOW - 700_000, ..held(4, "hub-crissy", &["WX_GUST_LIMIT_MARGINAL"]) },
        ];
        let got = group(&items, NOW);
        assert_eq!(got.len(), 1, "the officer's and the settled count; one past the window does not");
        assert_eq!((got[0].mine, got[0].with_officer, got[0].settled), (0, 1, 2));
        assert!(got[0].items.is_empty(), "no card of the person's to fold in");
        assert_eq!(got[0].waiting, vec!["intent:1"], "the officer's open item, by its key");
        let quiet: Vec<Item> = items.iter().map(|i| Item { open: false, last_ms: NOW - 200_000, ..i.clone() }).collect();
        assert!(group(&quiet, NOW).is_empty(), "nothing seen for three minutes: the incident has closed");
    }

    #[test]
    fn the_fleets_own_spacing_rides_along_with_another_cause() {
        let items = vec![
            held(1, "hub-crissy", &["DZ_GUST_AT_ZONE", "SEP_MARGINAL"]),
            held(2, "hub-crissy", &["DZ_GUST_AT_ZONE", "SEP_HUB_ZONE", "SEP_MARGINAL"]),
            held(3, "hub-crissy", &["WX_GUST_LIMIT_MARGINAL"]),
            held(4, "hub-crissy", &["DZ_GUST_AT_ZONE", "SEP_TRAFFIC_NONCOOP"]),
            held(5, "hub-crissy", &["SEP_MARGINAL"]),
        ];
        let got = group(&items, NOW);
        assert_eq!(got.len(), 1, "{got:?}");
        assert_eq!(got[0].items, vec!["intent:1", "intent:2", "intent:3"], "the gust's, its sequencing riding along");
        assert_eq!(got[0].others, vec!["intent:4", "intent:5"], "other traffic is another cause; spacing alone is its own");
    }

    #[test]
    fn items_of_several_causes_are_a_pattern_of_that_whole_set_and_never_of_one_of_them() {
        // harbour-city's boats, held together at their dock for the current and a ship's closest
        // approach (one of them also for other traffic, another also for our own spacing)
        let items = vec![
            held(1, "dock", &["WX_CURRENT_MARGINAL", "SEP_SHIP_CPA"]),
            held(2, "dock", &["WX_CURRENT_MARGINAL", "SEP_SHIP_CPA", "SEP_TRAFFIC_CONFLICT"]),
            held(3, "dock", &["WX_CURRENT_MARGINAL", "SEP_SHIP_CPA", "SEP_MARGINAL"]),
            held(4, "dock", &["WX_CURRENT_MARGINAL"]),
            held(5, "dock", &["WX_CURRENT_MARGINAL"]),
            held(6, "dock", &["WX_CURRENT_MARGINAL", "NAV_DEGRADED_ACCURACY"]),
            held(7, "dock", &["WX_CURRENT_MARGINAL", "UNKNOWN_CODE"]),
        ];
        assert_eq!(cause(&items[0]).as_deref(), Some("traffic and weather"));
        assert_eq!(cause(&Item { codes: vec!["GEOFENCE_RESTRICTED".into(), "SEP_TRAFFIC_NONCOOP".into(), "WX_VISIBILITY_MARGINAL".into()], ..items[0].clone() }).as_deref(), Some("airspace, traffic and weather"));
        assert_eq!(cause(&items[6]), None, "a code of no family: in no pattern");
        let got = group(&items, NOW);
        assert_eq!(got.len(), 1, "two of the current alone are no pattern: {got:?}");
        assert_eq!(got[0].id, "traffic and weather@dock");
        assert_eq!(got[0].items, vec!["intent:1", "intent:2", "intent:3"]);
        assert_eq!(got[0].others, vec!["intent:4", "intent:5", "intent:6", "intent:7"], "the current alone, with navigation, with an unknown code: each apart");
        let more = [items.clone(), vec![held(8, "dock", &["WX_CURRENT_MARGINAL"])]].concat();
        let got = group(&more, NOW);
        let weather = got.iter().find(|i| i.family == "weather").expect("the current alone, three times");
        assert!(weather.others.contains(&"intent:1".to_string()), "the boats held for a ship too stay apart from the current's pattern");
        // rules 23 gates it: under rules 22 an item of several causes is in no pattern
        let r22 = Under::rules(fleetmesh_decide::TURN_DOWN_SPACING_SINCE - 1);
        assert_eq!(cause_under(&items[0], r22), None);
        assert!(group_under(&items, NOW, r22).is_empty(), "under rules 22 the boats' cards stood alone");
    }

    #[test]
    fn one_cause_at_several_hubs_is_one_pattern_of_the_area_from_rules_37() {
        let wx = |n: u32, hub: &str| held(n, hub, &["WX_GUST_LIMIT_MARGINAL"]);
        let mut items: Vec<Item> = (1..=3).map(|n| wx(n, "hub-a")).chain((4..=6).map(|n| wx(n, "hub-b"))).collect();
        items.extend((7..=9).map(|n| held(n, "hub-b", &["ENERGY_MARGIN_THIN"])));
        let per_hub = group(&items, 0);
        assert_eq!(per_hub.len(), 3, "{per_hub:?}");
        let fams = vec!["weather".to_string()];
        let folded = fold_areas(per_hub.clone(), 2, &fams, |h| h.starts_with("hub-"));
        assert_eq!(folded.iter().map(|i| i.id.as_str()).collect::<Vec<_>>(), ["weather@area", "energy@hub-b"]);
        let area = &folded[0];
        assert_eq!((area.hub.as_str(), area.hubs.clone(), area.held), (AREA, vec!["hub-a".to_string(), "hub-b".to_string()], 6));
        assert_eq!(area.items.len(), 6, "the items of both hubs fold into the one card");
        // the energy holds at hub-b are another cause: beside the area's card, never in it
        assert!(area.others.iter().all(|k| !area.items.contains(k)) && area.others.len() == 3, "{:?}", area.others);
        // one hub alone, a cause hubs do not share, or no area patterns asked for: a pattern a hub
        assert_eq!(fold_areas(per_hub.clone(), 3, &fams, |_| true), per_hub);
        assert_eq!(fold_areas(per_hub.clone(), 2, &["link".to_string()], |_| true), per_hub);
        assert_eq!(fold_areas(per_hub.clone(), 0, &fams, |_| true), per_hub);
        // a pattern of a carrier (not a hub) is never of the area
        assert_eq!(fold_areas(per_hub.clone(), 2, &fams, |_| false), per_hub);
    }

    #[test]
    fn fewer_than_three_or_no_hub_is_no_incident() {
        assert!(group(&[held(1, "a", &["WX_GUST_LIMIT_MARGINAL"]), held(2, "a", &["WX_GUST_LIMIT_MARGINAL"])], NOW).is_empty());
        let no_hub = Item { hub: None, ..held(1, "a", &["WX_GUST_LIMIT_MARGINAL"]) };
        assert!(group(&[no_hub.clone(), no_hub.clone(), no_hub], NOW).is_empty());
        let traffic = [alert("t1", "traffic_noncooperative_near", "a", &[]), alert("t2", "traffic_noncooperative_near", "a", &[]), alert("t3", "traffic_conflict", "a", &[])];
        assert_eq!(group(&traffic, NOW)[0].family, "traffic", "an alert with no codes by its kind");
    }
}
