//! Plays through the bridge (rules 8, docs/design/incidents.md section 3): a person adopts one for a
//! hub (`POST /api/plays`), lifts it (`POST /api/plays/{id}/lift`), and the bridge lifts one whose
//! end condition clears (the gust at its hub under the soft limit of the platforms based there
//! for [`PLAY_CLEAR_S`]). The engine holds the plays in force and routes by them; the dispatcher
//! holds back what they hold (`delivery_rt`), and from rules 9 brings home what a recalling ground
//! stop recalls.

use serde::Deserialize;
use serde_json::{Value, json};

use fleetmesh_decide::Clock as _;
use fleetmesh_decide::plays::{PlayArea, PlayKind, PlayLimits, PlayRequest};

use super::delivery_rt::{PLAY_CLEAR_S, PlayLift};
use super::{Actor, Decision, DecisionError, engine_err};

/// What a person asks for at the console: a play, and whether it lifts itself when the wind drops.
#[derive(Clone, Debug, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PlayAsk {
    pub kind: PlayKind,
    pub hub: String,
    #[serde(default)]
    pub codes: Vec<String>,
    #[serde(default)]
    pub limits: PlayLimits,
    /// parcels at or above this priority stay the person's (default: urgent, 3)
    #[serde(default = "urgent")]
    pub except_priority: Option<u8>,
    /// how long at most, s (default: the policy's longest)
    #[serde(default)]
    pub for_s: Option<u32>,
    /// `"wind"`: it lifts itself once the gust at the hub has stayed under the soft limit of the
    /// platforms based there for five minutes; from rules 25 `"conditions"`: once the weather there
    /// is back within their hard limits; from rules 27 `"codes"`: once none of `codes` (the
    /// pattern's marginal-condition codes) would hold a departure from it, as the checks read the
    /// weather, for five minutes (a ground stop's codes are for its lift only: it holds every
    /// departure)
    #[serde(default)]
    pub lift: Option<String>,
    /// Rules 9: a ground stop that brings the hub's drones in the air home as well; rules 25: a
    /// stand-down that brings its vehicles home
    #[serde(default)]
    pub recall: bool,
    /// Rules 25: a closure's area
    #[serde(default)]
    pub area: Option<PlayArea>,
    /// Rules 25: a stand-down's scope (the bridge names its vehicles from the fleet file)
    #[serde(default)]
    pub scope: Option<StandDownScope>,
    /// Rules 25: a divert's destination: another hub, or `courier`
    #[serde(default)]
    pub to: Option<String>,
}

/// Rules 25: what a stand-down is of: a platform, with its software release or its airframe
/// batch; from rules 26 the vehicles carrying one pack batch.
#[derive(Clone, Debug, Default, Deserialize, serde::Serialize)]
#[serde(deny_unknown_fields)]
pub struct StandDownScope {
    #[serde(default)]
    pub platform: Option<String>,
    #[serde(default)]
    pub release: Option<String>,
    #[serde(default)]
    pub batch: Option<String>,
    /// rules 26: the vehicles whose packs come from this batch (`pack_suspect`)
    #[serde(default)]
    pub pack_batch: Option<String>,
    /// or the vehicles themselves, by uid
    #[serde(default)]
    pub uids: Vec<String>,
}

impl StandDownScope {
    /// In words: "delivery drone release 4.2.1", "pack batch B-0611", "DRONE 1".
    fn words(&self) -> String {
        let p = self.platform.as_deref().unwrap_or("vehicles").replace('_', " ");
        let packs = self.pack_batch.as_ref().map_or(String::new(), |b| format!(" on pack batch {b}"));
        match (&self.release, &self.batch) {
            (Some(r), Some(b)) => format!("{p} release {r}, airframe batch {b}{packs}"),
            (Some(r), None) => format!("{p} release {r}{packs}"),
            (None, Some(b)) => format!("{p} airframe batch {b}{packs}"),
            (None, None) if !packs.is_empty() => format!("{p}{packs}"),
            (None, None) => format!("{p} {}", self.uids.join(", ")),
        }
    }
}

fn urgent() -> Option<u8> {
    Some(3)
}

impl Decision {
    /// A person adopts a play (rules 8). The dispatcher then withdraws its own held orders the
    /// play holds back.
    pub fn adopt_play(&self, by: &Actor, ask: PlayAsk) -> Result<Value, DecisionError> {
        let lift = match ask.lift.as_deref() {
            None => None,
            Some("wind") => {
                let soft = self.hub_gust_limit(&ask.hub).ok_or_else(|| DecisionError::new(422, format!("{}: no gust limit to lift by (no wind sample, or no platform based there has one)", ask.hub)))?;
                Some(PlayLift { hub: ask.hub.clone(), below_mps: soft, since_ms: None, conditions: false, codes: Vec::new() })
            }
            // rules 25: once the weather at the hub is back within its platforms' hard limits
            // (visibility, wind, gusts, rain) for a while
            Some("conditions" | "visibility") if self.rules.at_least(fleetmesh_decide::FAULT_DECISIONS_SINCE) => {
                Some(PlayLift { hub: ask.hub.clone(), below_mps: 0.0, since_ms: None, conditions: true, codes: Vec::new() })
            }
            // rules 27: once the pattern's own codes clear at the hub (each condition back inside
            // its soft limit), so a ground stop for fog is not lifted by the wind
            Some("codes") if self.rules.pattern_limits() => {
                if ask.codes.is_empty() {
                    return Err(DecisionError::new(422, "lift \"codes\" needs the codes it lifts on (`codes`)"));
                }
                if let Some(c) = ask.codes.iter().find(|c| !super::controls::LIFT_CODES.contains(&c.as_str())) {
                    return Err(DecisionError::new(422, format!("lift \"codes\": {c} is not a condition read at a hub ({:?})", super::controls::LIFT_CODES)));
                }
                Some(PlayLift { hub: ask.hub.clone(), below_mps: 0.0, since_ms: None, conditions: false, codes: ask.codes.clone() })
            }
            Some(other) => return Err(DecisionError::new(422, format!("lift {other:?}: the end conditions are \"wind\", from rules 25 \"conditions\", from rules 27 \"codes\""))),
        };
        // a ground stop holds every departure: the codes it was asked with are its lift's alone
        let codes = if ask.kind == PlayKind::GroundStop && lift.as_ref().is_some_and(|l| !l.codes.is_empty()) { Vec::new() } else { ask.codes };
        // rules 25: a stand-down's vehicles, named from the fleet file by its scope
        let mut uids: Vec<fleetmesh_decide::Uid> = Vec::new();
        let mut scope_words = None;
        let pack_pull = ask.scope.as_ref().and_then(|s| s.pack_batch.clone()).filter(|_| ask.kind == PlayKind::StandDown && self.rules.pack_swap());
        if let Some(s) = &ask.scope {
            if s.pack_batch.is_some() && !self.rules.at_least(fleetmesh_decide::FAULT_EVIDENCE_SINCE) {
                return Err(DecisionError::new(422, format!("these decision rules take no stand-down by pack batch (rules {})", fleetmesh_decide::FAULT_EVIDENCE_SINCE)));
            }
            uids = if s.uids.is_empty() {
                self.roster_match_packs(s.platform.as_deref(), s.release.as_deref(), s.batch.as_deref(), s.pack_batch.as_deref())
            } else {
                s.uids.iter().map(fleetmesh_decide::Uid::new).collect()
            };
            if uids.is_empty() {
                return Err(DecisionError::new(422, format!("no vehicle of the fleet is {}", s.words())));
            }
            scope_words = Some(s.words());
        }
        if !self.places.hubs.contains_key(&ask.hub) {
            return Err(DecisionError::new(404, format!("no hub {}", ask.hub)));
        }
        let play = {
            let mut guard = self.lock();
            let core = &mut *guard;
            // rules 28: a stand-down lasts up to its own limit (until its vehicles are inspected)
            let stand_down = ask.kind == PlayKind::StandDown && self.rules.alert_controls();
            let max_s = core.engine.policy().plays.as_ref().map_or(3600, |p| if stand_down { p.stand_down_max_s.unwrap_or(p.max_s) } else { p.max_s });
            let req = PlayRequest {
                kind: ask.kind,
                hub: ask.hub.clone(),
                codes,
                limits: ask.limits,
                except_priority: ask.except_priority,
                for_s: ask.for_s.unwrap_or(max_s),
                lifts: lift.as_ref().map(|l| {
                    if !l.codes.is_empty() {
                        format!("{} inside the soft limits, as the checks read the weather, for {} min", l.codes.join(", "), PLAY_CLEAR_S / 60)
                    } else if l.conditions {
                        format!("the weather at the hub back within its limits for {} min", super::controls::VIS_CLEAR_S / 60)
                    } else {
                        format!("gusts at the hub under {:.1} m/s for {} min", l.below_mps, PLAY_CLEAR_S / 60)
                    }
                }),
                recall: ask.recall,
                area: ask.area,
                uids,
                scope: scope_words,
                to: ask.to,
            };
            let session = Self::session(&mut core.engine, &mut core.sessions, &core.logins, by, &self.consequential_operators, self.auth)?;
            core.engine.adopt_play(session.authority(), req).map_err(engine_err)?
        };
        if let Some(l) = lift {
            self.rt().play_lifts.insert(play.id, l);
        }
        // rules 31: a pull of a pack batch ends with packs from outside it (inspection.rs)
        if let Some(pb) = pack_pull {
            self.rt().controls.pack_plays.insert(play.id, pb);
        }
        self.apply_play(&play);
        self.publish();
        Ok(json!(play))
    }

    /// A person lifts a play (rules 8).
    pub fn lift_play(&self, by: &Actor, id: u64) -> Result<Value, DecisionError> {
        {
            let mut guard = self.lock();
            let core = &mut *guard;
            let session = Self::session(&mut core.engine, &mut core.sessions, &core.logins, by, &self.consequential_operators, self.auth)?;
            let why = format!("lifted by {}", by.operator());
            core.engine.end_play(id, &why, Some(session.authority())).map_err(engine_err)?;
        }
        self.rt().play_lifts.remove(&id);
        self.publish();
        Ok(json!({ "lifted": id }))
    }

    /// `GET /api/plays`: the plays in force, each with how its end condition stands.
    pub fn plays_json(&self) -> Value {
        let plays = self.plays_in_force();
        let now = self.clock.now();
        let recalls: Vec<(u64, (u32, u32))> = plays.iter().filter(|p| p.recall).map(|p| (p.id, self.recall_view(p.id))).collect();
        let rt = self.rt();
        let list: Vec<Value> = plays
            .iter()
            .map(|p| {
                let mut v = json!(p);
                // rules 9: what its recall has done (the deliveries brought home, those still on the way)
                if let Some((_, (total, under_way))) = recalls.iter().find(|(id, _)| *id == p.id) {
                    v["recalled"] = json!({ "total": total, "under_way": under_way });
                }
                if let Some(l) = rt.play_lifts.get(&p.id) {
                    let clear_s = l.since_ms.map_or(0, |s| (now.0 - s).max(0) / 1000);
                    v["lift"] = if !l.codes.is_empty() {
                        json!({ "codes": l.codes, "clear_s": clear_s, "needs_s": PLAY_CLEAR_S })
                    } else if l.conditions {
                        json!({ "conditions": true, "clear_s": clear_s, "needs_s": super::controls::VIS_CLEAR_S })
                    } else {
                        json!({ "below_mps": l.below_mps, "clear_s": clear_s, "needs_s": PLAY_CLEAR_S })
                    };
                }
                v["left_s"] = json!(((p.until_t.0 - now.0).max(0)) / 1000);
                v
            })
            .collect();
        json!({ "plays": list })
    }

    /// The decision loop's plays (after its locked part): those whose time ran out end (the
    /// engine's, logged at their time), and those whose end condition has held long enough lift.
    pub(super) fn step_plays(&self) {
        if !self.rules.at_least(fleetmesh_decide::PLAYS_SINCE) {
            return;
        }
        let before = if self.rules.alert_controls() { self.lock().engine.plays_not_ended() } else { Vec::new() };
        // (the decision lock let go before an expired play is raised: raising logs under it)
        let expired = self.lock().engine.expire_plays();
        match expired {
            Ok(ended) => {
                // rules 28: a play whose time ran out is raised again: what it held may need it still
                // (rules 28: a stand-down that recalls nothing lapses by design: its vehicles not yet
                // inspected fly again, and a second down offers the wide one)
                let lapses = |p: &fleetmesh_decide::plays::Play| p.kind == PlayKind::StandDown && !p.recall && self.rules.stand_down_scope();
                for p in before.into_iter().filter(|p| ended.contains(&p.id) && !lapses(p)) {
                    self.raise_play_expired(p);
                }
            }
            Err(e) => eprintln!("decision: plays: {e}"),
        }
        if self.rules.alert_controls() {
            self.settle_play_expired();
        }
        let in_force: Vec<u64> = self.plays_in_force().iter().map(|p| p.id).collect();
        let lifts: Vec<(u64, PlayLift)> = {
            let mut rt = self.rt();
            rt.play_lifts.retain(|id, _| in_force.contains(id));
            rt.play_lifts.iter().map(|(id, l)| (*id, l.clone())).collect()
        };
        let now = self.clock.now();
        for (id, l) in lifts {
            let Some(h) = self.places.hubs.get(&l.hub) else { continue };
            // rules 27: a lift by the pattern's own codes, as the checks read them for the hub
            if !l.codes.is_empty() {
                let clear = self.hub_marginal_weather(&l.hub, &l.codes).is_none();
                let since = clear.then(|| l.since_ms.unwrap_or(now.0));
                if since.is_some_and(|s| now.0 - s >= PLAY_CLEAR_S * 1000) {
                    let why = format!("{} cleared for {}: inside the soft limits, as the checks read the weather, for {} min", l.codes.join(", "), self.hub_name(&l.hub), PLAY_CLEAR_S / 60);
                    match self.lock().engine.end_play(id, &why, None) {
                        Ok(()) => {
                            self.rt().play_lifts.remove(&id);
                        }
                        Err(e) => eprintln!("decision: play {id}: {e}"),
                    }
                } else if let Some(x) = self.rt().play_lifts.get_mut(&id) {
                    x.since_ms = since;
                }
                continue;
            }
            // rules 25: a lift by the conditions at the hub (visibility, wind, gusts, rain)
            if l.conditions {
                let clear = self.hub_hard_weather(&l.hub).is_none();
                let since = clear.then(|| l.since_ms.unwrap_or(now.0));
                if since.is_some_and(|s| now.0 - s >= super::controls::VIS_CLEAR_S * 1000) {
                    let why = format!("the weather at {} back within its limits for {} min", self.hub_name(&l.hub), super::controls::VIS_CLEAR_S / 60);
                    match self.lock().engine.end_play(id, &why, None) {
                        Ok(()) => {
                            self.rt().play_lifts.remove(&id);
                        }
                        Err(e) => eprintln!("decision: play {id}: {e}"),
                    }
                } else if let Some(x) = self.rt().play_lifts.get_mut(&id) {
                    x.since_ms = since;
                }
                continue;
            }
            let gust = self.weather_point_json(h.lat, h.lon).and_then(|w| w["gust_mps"].as_f64());
            let since = match gust {
                Some(g) if g < l.below_mps => Some(l.since_ms.unwrap_or(now.0)),
                _ => None,
            };
            if since.is_some_and(|s| now.0 - s >= PLAY_CLEAR_S * 1000) {
                let why = format!("the wind dropped: gusts at {} under {:.1} m/s for {} min", l.hub, l.below_mps, PLAY_CLEAR_S / 60);
                match self.lock().engine.end_play(id, &why, None) {
                    Ok(()) => {
                        self.rt().play_lifts.remove(&id);
                    }
                    Err(e) => eprintln!("decision: play {id}: {e}"),
                }
            } else if let Some(x) = self.rt().play_lifts.get_mut(&id) {
                x.since_ms = since;
            }
        }
    }

    /// The watch officer recommends a play for an incident it sees (rules 8): kept for the
    /// incident's card, where the person adopts it or not, and logged as the officer's action.
    /// Only the run's watch officer, and only for an incident in its view.
    #[cfg(test)]
    pub fn recommend_play(&self, by: &fleetmesh_decide::AgentId, incident: &str, kind: PlayKind, limits: PlayLimits, why: &str) -> Result<Value, DecisionError> {
        self.recommend_control(by, incident, kind, limits, Value::Null, why)
    }

    /// [`Self::recommend_play`] with what a rules 25 play names (`extra`: its `area`, `scope`, `to`,
    /// `recall`), for an incident or, from rules 25, one alert's card (`alert:<id>`).
    pub fn recommend_control(&self, by: &fleetmesh_decide::AgentId, incident: &str, kind: PlayKind, limits: PlayLimits, extra: Value, why: &str) -> Result<Value, DecisionError> {
        if !self.is_officer(by) {
            return Err(DecisionError::new(403, "only the run's watch officer recommends a play".to_string()));
        }
        if why.trim().is_empty() {
            return Err(DecisionError::new(400, "a recommendation says why".to_string()));
        }
        if kind.since_rules_25() && !self.rules.at_least(fleetmesh_decide::FAULT_DECISIONS_SINCE) {
            return Err(DecisionError::new(422, format!("these decision rules take no {} (rules {})", kind.as_str(), fleetmesh_decide::FAULT_DECISIONS_SINCE)));
        }
        let view = self.inbox_json_for_agents();
        let mut area_hubs: Option<Value> = None;
        // rules 25: a control for one alert's card (a single vehicle down, a hub out)
        let hub = if let Some(aid) = incident.strip_prefix("alert:").filter(|_| self.rules.at_least(fleetmesh_decide::FAULT_DECISIONS_SINCE)) {
            let Some(a) = view["alerts"].as_array().and_then(|l| l.iter().find(|a| a["id"] == aid)).cloned() else {
                return Err(DecisionError::new(404, format!("no alert {aid} in your view (get_inbox: alerts)")));
            };
            let offered = a["controls"].as_array().and_then(|c| c.iter().find(|c| c["body"]["kind"] == kind.as_str()).cloned());
            offered.map_or(Value::Null, |c| c["body"]["hub"].clone())
        } else {
            let Some(inc) = view["incidents"].as_array().and_then(|l| l.iter().find(|i| i["id"] == incident)).cloned() else {
                return Err(DecisionError::new(404, format!("no incident {incident} in your view (get_inbox: incidents)")));
            };
            // rules 37: a pattern of the area names its hubs: the one play is adopted at each
            area_hubs = inc.get("hubs").filter(|h| h.as_array().is_some_and(|a| !a.is_empty())).cloned();
            inc["hub"].clone()
        };
        if kind == PlayKind::Limits && limits.is_empty() {
            return Err(DecisionError::new(400, "a limits play names its limits".to_string()));
        }
        let mut rec = json!({ "incident": incident, "hub": hub, "kind": kind, "limits": limits, "why": why, "by": by.as_str(), "t": self.clock.now().0 as f64 / 1000.0 });
        if let Some(h) = area_hubs {
            rec["hubs"] = h;
        }
        if let Value::Object(x) = extra {
            // what the person's adoption would ask for besides (a limits play's codes, a stop's
            // length): advice on the card, deciding nothing
            for k in ["area", "scope", "to", "recall", "lift", "codes", "for_s"] {
                if let Some(v) = x.get(k) {
                    rec[k] = v.clone();
                }
            }
        }
        self.agent_action(by, "play.recommended", &rec.to_string())?;
        // an incident's play: its latest; rules 26: an alert's controls each (a closure and a
        // stand-down for one vehicle down), the latest of each kind and scope
        let key = if incident.starts_with("alert:") && self.rules.fault_evidence() {
            format!("{incident}|{}|{}", kind.as_str(), rec.get("scope").map_or(String::new(), Value::to_string))
        } else {
            incident.to_string()
        };
        self.rt().play_recs.insert(key, rec.clone());
        self.publish();
        Ok(rec)
    }

    /// The officer's recommendations for the incidents now open (one per incident, its latest).
    pub(super) fn play_recs_for(&self, incidents: &[super::incidents::Incident], alerts: &[super::alerts::Alert]) -> Vec<Value> {
        let mut rt = self.rt();
        rt.play_recs.retain(|k, _| {
            let k = k.split('|').next().unwrap_or(k);
            incidents.iter().any(|i| i.id == k) || k.strip_prefix("alert:").is_some_and(|a| alerts.iter().any(|x| x.id == a))
        });
        rt.play_recs.values().cloned().collect()
    }

    /// The gust soft limit of the strictest platform based at `hub`: what a play there lifts by.
    fn hub_gust_limit(&self, hub: &str) -> Option<f64> {
        self.fleet_json()["bases"].as_array()?.iter().find(|b| b["id"] == hub)?["weather"]["gust_soft_mps"].as_f64()
    }
}
