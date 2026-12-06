//! End to end: a delivery scenario on stand-ins at fast forward, in one process on a paused clock
//! (the bridge's own code, the headless simulator), and what comes out of it.
//!
//! The dispatcher proposes pickups and deliveries as an agent; policy sends what it routes to a
//! person to the inbox; a scripted test operator (this file, and no code of the bridge's or of an
//! agent's) approves what waits there through the operator API; the vehicles fly, load and release.
//! Then: parcels were delivered, the audit chain verifies, and replay re-derives every decision
//! and every dispatch plan.
//!
//! Rules 2 (management by exception): under the shipped policy routine deliveries reach no one (no
//! drop zone is confirmed, every zone being an approved delivery point); under the strict
//! comparison procedure (`sim/policy-strict.toml`) a person confirms the zones, as in rules 1.
//!
//! The episode runs in a child process (`fleetmesh-headless`, as the Python driver runs it) so the
//! environment the bridge reads (`FLEETMESH_*`) is the child's own. It needs the repository's
//! `.venv` (sim/swarm.py plans the fleet); without it the test says so and passes.

use std::io::{BufRead, BufReader, Write};
use std::path::PathBuf;
use std::process::{Child, ChildStdin, ChildStdout, Command, Stdio};

use serde_json::{Value, json};

fn repo() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../..").canonicalize().expect("repo")
}

struct Episode {
    child: Child,
    stdin: ChildStdin,
    out: BufReader<ChildStdout>,
}

impl Episode {
    fn start(name: &str, scale: f64, workdir: &std::path::Path, port: u16, policy: Option<&str>) -> Option<Episode> {
        Episode::start_with(name, scale, workdir, port, policy, false)
    }

    /// [`Episode::start`], with the scenario's weather archive when `weather` (the QNH the traffic
    /// picture brings pressure altitudes to sea level with comes from it).
    fn start_with(name: &str, scale: f64, workdir: &std::path::Path, port: u16, policy: Option<&str>, weather: bool) -> Option<Episode> {
        Episode::start_env(name, scale, workdir, port, policy, weather, &[])
    }

    /// [`Episode::start_with`], with more of the bridge's environment (`FLEETMESH_SCENARIO_SEED`).
    fn start_env(
        name: &str,
        scale: f64,
        workdir: &std::path::Path,
        port: u16,
        policy: Option<&str>,
        weather: bool,
        env: &[(&str, &str)],
    ) -> Option<Episode> {
        let root = repo();
        let py = root.join(".venv/bin/python");
        if !py.exists() {
            eprintln!("skipped: no {} (make setup)", py.display());
            return None;
        }
        let spec = Command::new(&py)
            .args(["scripts/scenario_spec.py", name, "--scale", &scale.to_string(), "--workdir"])
            .arg(workdir)
            .args(["--http-port", &port.to_string(), "--vehicle-base", &(port + 5000).to_string(), "--bridge-base", &(port + 6000).to_string()])
            .current_dir(&root)
            .output()
            .expect("scenario_spec.py");
        assert!(spec.status.success(), "scenario_spec.py: {}", String::from_utf8_lossy(&spec.stderr));
        let spec_line = String::from_utf8(spec.stdout).expect("utf8").trim().to_string();
        let mut cmd = Command::new(env!("CARGO_BIN_EXE_fleetmesh-headless"));
        match policy {
            Some(p) => cmd.env("FLEETMESH_POLICY", root.join(p)),
            None => cmd.env_remove("FLEETMESH_POLICY"),
        };
        let mut child = cmd
            .args(["--reply-fd", "1"])
            .current_dir(&root)
            .env("FLEETMESH_ROOT", &root)
            .env("FLEETMESH_SCENARIO_DIR", format!("sim/scenarios/{name}"))
            .env("FLEETMESH_SCENARIO_SCALE", scale.to_string())
            .env("FLEETMESH_AREAS", format!("sim/scenarios/{name}/areas"))
            .env("FLEETMESH_WEATHER_ARCHIVE", if weather { "on" } else { "off" })
            .env("FLEETMESH_LAND_WATER_GRID", root.join("sim/terrain/golden-gate.water.grid.gz"))
            .env("FLEETMESH_ANCHORS", "0")
            .env("FLEETMESH_RESUME", "0")
            .env("FLEETMESH_RUN_ID", "e2e")
            .env_remove("FLEETMESH_TIDEWATER_URL")
            .env_remove("FLEETMESH_AT")
            .env_remove("FLEETMESH_RATE")
            .env_remove("FLEETMESH_SCENARIO_SEED")
            .env_remove("FLEETMESH_PRICES")
            .envs(env.iter().copied())
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .spawn()
            .expect("fleetmesh-headless");
        let mut stdin = child.stdin.take().expect("stdin");
        let out = BufReader::new(child.stdout.take().expect("stdout"));
        writeln!(stdin, "{spec_line}").expect("spec");
        let mut ep = Episode { child, stdin, out };
        let hello = ep.read_reply();
        assert_eq!(hello["ok"], json!(true), "episode did not start: {hello}");
        Some(ep)
    }

    /// The next line the episode answers with: a JSON object with `ok` (the bridge's own prints
    /// share this descriptor and are skipped).
    fn read_reply(&mut self) -> Value {
        loop {
            let mut line = String::new();
            let n = self.out.read_line(&mut line).expect("read");
            assert!(n > 0, "the episode ended");
            if let Ok(v) = serde_json::from_str::<Value>(line.trim())
                && v.get("ok").is_some()
            {
                return v;
            }
        }
    }

    fn rpc(&mut self, req: Value) -> Value {
        writeln!(self.stdin, "{req}").expect("request");
        self.stdin.flush().expect("flush");
        self.read_reply()
    }

    fn api(&mut self, method: &str, path: &str, operator: Option<&str>) -> Value {
        let r = self.rpc(json!({"op": "api", "method": method, "path": path, "operator": operator}));
        assert_eq!(r["ok"], json!(true), "{path}: {r}");
        r
    }
}

impl Drop for Episode {
    fn drop(&mut self) {
        let _ = self.child.kill();
        let _ = self.child.wait();
    }
}

/// What the scripted operator saw and did: each inbox item once, by kind and the reason codes of
/// its checks that did not pass, and the approvals it gave.
#[derive(Default)]
struct Seen {
    items: std::collections::BTreeMap<u64, (String, Vec<String>)>,
    approved: u32,
    alerts: std::collections::BTreeMap<String, String>,
}

impl Seen {
    fn kinds(&self) -> std::collections::BTreeMap<String, u32> {
        let mut out = std::collections::BTreeMap::new();
        for (kind, codes) in self.items.values() {
            *out.entry(format!("{kind} [{}]", codes.join(","))).or_insert(0) += 1;
        }
        out
    }

    /// The alerts seen, counted by kind.
    fn alert_kinds(&self) -> std::collections::BTreeMap<String, u32> {
        let mut out = std::collections::BTreeMap::new();
        for a in self.alerts.values() {
            *out.entry(a.split(':').next().unwrap_or("?").to_string()).or_insert(0) += 1;
        }
        out
    }

    fn any(&self, f: impl Fn(&str, &[String]) -> bool) -> bool {
        self.items.values().any(|(k, c)| f(k, c))
    }
}

/// Run `ep` to `end_s` in steps of 2 s; the scripted operator approves whatever waits in the
/// inbox, as the person at the console would, through the operator API (never an agent, never the
/// bridge itself).
fn operate(ep: &mut Episode, end_s: f64) -> (Seen, Value) {
    let mut seen = Seen::default();
    let mut t = 0.0;
    let mut last_parcels = Value::Null;
    while t < end_s {
        t += 2.0;
        let r = ep.rpc(json!({"op": "step", "t": t}));
        assert_eq!(r["ok"], json!(true), "{r}");
        let inbox = ep.api("GET", "/api/inbox", None);
        for a in inbox["body"]["alerts"].as_array().into_iter().flatten() {
            let kind = a["kind"].as_str().unwrap_or("?").to_string();
            // every issue automation raised says what happened, what it did and what to do
            if matches!(kind.as_str(), "drop_not_clear" | "zone_not_approved") {
                for part in ["problem", "did", "recommend"] {
                    assert!(a["issue"][part].as_str().is_some_and(|s| !s.is_empty()), "{kind} without its {part}: {a}");
                }
            }
            let said: String = a["detail"].as_str().unwrap_or("").chars().take(300).collect();
            seen.alerts.entry(a["id"].as_str().unwrap_or("?").to_string()).or_insert(format!("{kind}: {said}"));
        }
        if let Some(pending) = inbox["body"]["pending"].as_array() {
            for item in pending {
                let id = item["id"].as_u64().expect("an intent id");
                let kind = item["kind"].as_str().unwrap_or("?").to_string();
                let codes: Vec<String> = item["checks"]
                    .as_array()
                    .into_iter()
                    .flatten()
                    .filter(|c| c["outcome"] != json!("pass"))
                    .flat_map(|c| c["codes"].as_array().cloned().unwrap_or_default())
                    .filter_map(|c| c.as_str().map(str::to_string))
                    .collect();
                seen.items.entry(id).or_insert((kind, codes));
                let r = ep.api("POST", &format!("/api/intents/{id}/approve"), Some("op-1"));
                if r["status"] == json!(200) {
                    seen.approved += 1;
                }
            }
        }
        if (t as u64).is_multiple_of(100) {
            last_parcels = ep.api("GET", "/api/parcels", None)["body"].clone();
        }
    }
    (seen, last_parcels)
}

/// The run's audit log: the chain verifies, there are plans and delivery events, and every
/// decision and plan re-derives.
fn audit_replays(ep: Episode) -> String {
    let mut ep = ep;
    let end = ep.rpc(json!({"op": "end"}));
    assert_eq!(end["ok"], json!(true), "{end}");
    let audit = end["audit"].as_str().expect("audit path").to_string();
    drop(ep);
    let text = std::fs::read_to_string(&audit).expect("audit log");
    if let Some(p) = fleetmesh_decide::replay::chain_problem(&text) {
        panic!("the audit chain does not verify: {p}");
    }
    assert!(text.contains("\"dispatch.plan\""), "no dispatch plan was logged");
    assert!(text.contains("\"delivery.event\""), "no delivery event was logged");
    let report = fleetmesh_decide::replay::replay_str(&text).expect("replay");
    assert!(report.mismatches.is_empty(), "replay found {} mismatches, first: {:?}", report.mismatches.len(), report.mismatches.first());
    assert_eq!(report.rules_version, fleetmesh_decide::rules::RULES_VERSION);
    text
}

#[test]
fn harbour_city_delivers_parcels_and_its_log_replays() {
    let dir = std::env::temp_dir().join(format!("fleetmesh-e2e-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("workdir");
    let Some(mut ep) = Episode::start("harbour-city", 0.25, &dir, 19100 + (std::process::id() % 400) as u16, None) else {
        return;
    };
    let (seen, last_parcels) = operate(&mut ep, 1500.0);
    let parcels = ep.api("GET", "/api/parcels", None)["body"].clone();
    eprintln!("inbox items {:?}; approved {}; alerts {:?}; parcels {}", seen.kinds(), seen.approved, seen.alert_kinds(), parcels["counts"]);
    if std::env::var("E2E_DEBUG").is_ok() {
        for a in seen.alerts.values() {
            eprintln!("ALERT {}", a.chars().take(400).collect::<String>());
        }
    }
    if std::env::var("E2E_DEBUG").is_ok() {
        let intents = ep.api("GET", "/api/intents", None);
        for i in intents["body"]["intents"].as_array().into_iter().flatten().take(40) {
            eprintln!("intent {} {} {} {:?} uids {} :: {}", i["id"], i["task"]["kind"], i["state"], i["history"].as_array().and_then(|h| h.last()).map(|h| h["reason"].clone()), i["uids"], i["tasking"]["ops"]);
            if i["state"] == json!("rejected") || i["state"] == json!("failed") {
                eprintln!("   BAD {:?}", i["checks"].as_array().into_iter().flatten().filter(|c| c["outcome"] != json!("pass")).map(|c| c["rule"].to_string() + " " + &c["outcome"].to_string() + " " + &c["detail"].to_string()).collect::<Vec<_>>());
            }
        }
    }
    let delivered = parcels["counts"]["delivered"].as_u64().unwrap_or(0);
    assert!(delivered >= 3, "parcels delivered: {delivered}; {parcels}; earlier {last_parcels}");
    // rules 2: routine deliveries reached no one: no zone confirmation, no delivery held for its
    // zone's approval, no delivery held for its look (automation waits that out)
    assert!(!seen.any(|k, _| k == "confirm_drop_zone"), "a zone confirmation reached the person: {:?}", seen.kinds());
    assert!(
        !seen.any(|_, c| c.iter().any(|c| matches!(c.as_str(), "DZ_UNCONFIRMED" | "DZ_NOT_APPROVED" | "DZ_PEOPLE_NEAR" | "DZ_OBSERVATION_STALE"))),
        "a routine drop-zone hold reached the person: {:?}",
        seen.kinds()
    );
    // the payload is on the vehicles' reports
    let state = ep.api("GET", "/api/state", None);
    assert!(state["body"].to_string().contains("\"payload\""), "no vehicle reports its payload");
    let hubs = ep.api("GET", "/api/hubs", None);
    assert!(hubs["body"]["hubs"].as_array().is_some_and(|h| !h.is_empty()));
    // the console's map reads the places and each vehicle's navigation trust
    let places = ep.api("GET", "/api/places", None);
    assert!(places["body"]["hubs"][0]["packs"].is_number(), "places: {places}");
    assert!(places["body"]["drop_zones"].as_array().is_some_and(|z| !z.is_empty() && z[0]["at"].is_array()), "places: {places}");
    let nav = ep.api("GET", "/api/nav", None);
    assert!(nav["body"]["vehicles"].as_object().is_some_and(|v| !v.is_empty()), "nav: {nav}");
    // the fleet by home base (docs/design/fleet-organisation.md): every vehicle has the base its
    // fleet file names and one state, and the counts add up
    let fleet = ep.api("GET", "/api/fleet", None)["body"].clone();
    let vs = fleet["vehicles"].as_array().cloned().unwrap_or_default();
    assert!(!vs.is_empty() && vs.iter().all(|v| v["base"].is_string() && v["state"].is_string() && v["why"].is_string()), "fleet: {fleet}");
    let counted: u64 = fleet["counts"].as_object().map_or(0, |m| m.values().filter_map(Value::as_u64).sum());
    assert_eq!(counted as usize, vs.len(), "fleet: {fleet}");
    // the Marina's drone pads, its car kerb (a site of its own from 2026-12-06) and Pier 39
    assert!(fleet["sites"].as_array().is_some_and(|s| s.len() == 3), "harbour-city's three sites: {fleet}");
    // rules 4: the dispatcher sends a vehicle home to its own base, never a car or a drone to a
    // base of another kind (the nearest hub was a boat dock or a car kerb as often as not)
    let base: std::collections::BTreeMap<String, String> =
        vs.iter().map(|v| (v["uid"].to_string(), v["base"].as_str().unwrap_or("").to_string())).collect();
    let intents = ep.api("GET", "/api/intents", None);
    let (mut home, mut away) = (0, Vec::new());
    for i in intents["body"]["intents"].as_array().into_iter().flatten() {
        if i["kind"] != json!("return_to_hub") || i["source"]["id"] != json!("dispatcher") {
            continue;
        }
        let uid = i["uids"][0].as_str().unwrap_or("").to_string();
        let hub = i["params"]["hub"]["id"].as_str().unwrap_or("").to_string();
        if base.get(&uid) == Some(&hub) {
            home += 1;
        } else {
            away.push((uid, hub));
        }
    }
    eprintln!("returns home {home}, elsewhere {away:?}");
    assert!(home >= 1 && away.len() * 4 <= home, "returns home {home}, elsewhere {away:?}");
    // the weather panel reads the weather the rules read: the grid says so, with a wind in every region
    let wx = ep.api("GET", "/api/weather/grid?bbox=-122.6,37.7,-122.3,37.9", None);
    assert_eq!(wx["body"]["available"], json!(true), "weather grid: {wx}");
    assert!(wx["body"]["regions"]["outside"]["wind_east_mps"].is_number(), "weather grid: {wx}");
    let pt = ep.api("GET", "/api/weather?lat=37.8&lon=-122.44", None);
    assert_eq!(pt["body"]["available"], json!(true), "weather point: {pt}");
    audit_replays(ep);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn under_the_strict_procedure_a_person_confirms_the_zones() {
    // the comparison setting (sim/policy-strict.toml): rules 1's per-hour confirmation of each zone
    let dir = std::env::temp_dir().join(format!("fleetmesh-e2e-strict-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("workdir");
    let Some(mut ep) = Episode::start("harbour-city", 0.25, &dir, 19600 + (std::process::id() % 300) as u16, Some("sim/policy-strict.toml")) else {
        return;
    };
    let (seen, _) = operate(&mut ep, 900.0);
    let parcels = ep.api("GET", "/api/parcels", None)["body"].clone();
    eprintln!("strict: inbox items {:?}; approved {}; parcels {}", seen.kinds(), seen.approved, parcels["counts"]);
    assert!(
        seen.any(|k, c| k == "confirm_drop_zone" || c.iter().any(|c| c == "DZ_UNCONFIRMED")),
        "the strict procedure asks a person about the zones: {:?}",
        seen.kinds()
    );
    assert!(seen.approved >= 1);
    let text = audit_replays(ep);
    assert!(text.contains("\"standing_approvals\":false"), "the run logged the setting it decided under");
    let _ = std::fs::remove_dir_all(&dir);
}

/// Rules 3 (other traffic): harbour-city's scripted traffic, with the traffic simulator in process
/// and the bridge's tracker making the picture. A medical helicopter crossing the drones' routes low
/// at 360 s is kept clear of by automation alone (no inbox item for traffic, ever); the Pier hub's AIS
/// receiver down from 1860 s for ten minutes is exactly one issue alert (the picture degraded); the
/// tour helicopter broadcasting a position 700 m off from 960 s is an issue alert naming both
/// tracks once the Pier hub's radar sees it; every traffic alert says what happened, what
/// automation did and what to do; and the log, the picture in each decision included, replays.
#[test]
fn harbour_city_keeps_clear_of_other_traffic_and_asks_a_person_only_about_issues() {
    let dir = std::env::temp_dir().join(format!("fleetmesh-e2e-traffic-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("workdir");
    let Some(mut ep) = Episode::start_with("harbour-city", 0.25, &dir, 18400 + (std::process::id() % 300) as u16, None, true) else {
        return;
    };
    let mut seen = Seen::default();
    // the crossing helicopter's address, from the simulator's truth (a dev run's overlay: only the
    // test reads it, to know which track is the scripted one)
    let mut crossing: Option<String> = None;
    let mut crossing_tracks: std::collections::BTreeSet<String> = Default::default();
    let mut alerts: std::collections::BTreeMap<String, Value> = std::collections::BTreeMap::new();
    let mut kept_clear_of_the_crossing = false;
    let mut t = 0.0;
    let mut sampled = 0;
    while t < 3080.0 {
        t += 2.0;
        let r = ep.rpc(json!({"op": "step", "t": t}));
        assert_eq!(r["ok"], json!(true), "{r}");
        let inbox = ep.api("GET", "/api/inbox", None);
        for a in inbox["body"]["alerts"].as_array().into_iter().flatten() {
            let kind = a["kind"].as_str().unwrap_or("?").to_string();
            if kind.starts_with("traffic_") {
                for part in ["problem", "did", "recommend"] {
                    assert!(a["issue"][part].as_str().is_some_and(|s| !s.is_empty()), "{kind} without its {part}: {a}");
                }
                if kind != "traffic_picture_degraded" {
                    assert!(a["track_id"].is_string(), "{kind} names no track: {a}");
                }
                alerts.entry(a["id"].as_str().unwrap_or("?").to_string()).or_insert(a.clone());
            }
        }
        // the scripted operator approves what waits (none of it for traffic: that is asserted below)
        for item in inbox["body"]["pending"].as_array().into_iter().flatten() {
            let id = item["id"].as_u64().expect("an intent id");
            let codes: Vec<String> = item["checks"].as_array().into_iter().flatten().filter(|c| c["outcome"] != json!("pass")).flat_map(|c| c["codes"].as_array().cloned().unwrap_or_default()).filter_map(|c| c.as_str().map(str::to_string)).collect();
            seen.items.entry(id).or_insert((item["kind"].as_str().unwrap_or("?").to_string(), codes));
            if ep.api("POST", &format!("/api/intents/{id}/approve"), Some("op-1"))["status"] == json!(200) {
                seen.approved += 1;
            }
        }
        // the picture, and what automation does for the crossing helicopter, while it crosses
        if (360.0..=560.0).contains(&t) {
            if crossing.is_none() {
                let truth = ep.api("GET", "/api/traffic/truth", None)["body"].clone();
                assert_eq!(truth["simulator_truth"], json!(true), "a dev run's truth says what it is: {truth}");
                crossing = truth["truth"].as_array().into_iter().flatten().find(|o| o["stream"] == json!("issue-flight")).and_then(|o| o["ids"]["icao24"].as_str()).map(str::to_lowercase);
            }
            let tr = ep.api("GET", "/api/traffic", None)["body"].clone();
            sampled += 1;
            assert!(tr["picture"]["state"].is_string() && tr["picture"]["feeds"]["sbs"]["lines_per_s"].is_number(), "{tr}");
            let track = tr["tracks"].as_array().into_iter().flatten().find(|k| crossing.is_some() && k["ids"]["icao24"].as_str() == crossing.as_deref()).and_then(|k| k["id"].as_str().map(str::to_string));
            if let Some(t) = &track {
                crossing_tracks.insert(t.clone());
            }
            if let Some(track) = track
                && tr["automation"].as_array().into_iter().flatten().any(|w| w["why"].as_str().is_some_and(|y| y.contains(&track)))
            {
                kept_clear_of_the_crossing = true;
            }
        }
    }
    let kinds: std::collections::BTreeMap<String, u32> = alerts.values().fold(Default::default(), |mut m, a| {
        *m.entry(a["kind"].as_str().unwrap_or("?").to_string()).or_insert(0) += 1;
        m
    });
    let parcels = ep.api("GET", "/api/parcels", None)["body"].clone();
    eprintln!("traffic: inbox items {:?}; alerts {kinds:?}; parcels {}", seen.kinds(), parcels["counts"]);
    for a in alerts.values() {
        eprintln!("  {} {}: {}", a["kind"], a["id"], a["detail"].as_str().unwrap_or("").chars().take(240).collect::<String>());
    }
    eprintln!("crossing {crossing:?} tracks {crossing_tracks:?}");
    assert!(sampled > 50, "the picture was read while the helicopter crossed");
    assert!(kept_clear_of_the_crossing, "automation kept a drone clear of the crossing helicopter");
    // other traffic never reached the person as an order to decide: an order that waits for a
    // person waits for something else (a restriction, its energy), whatever traffic it also met
    let traffic = |c: &str| matches!(c, "SEP_TRAFFIC_CONFLICT" | "SEP_TRAFFIC_NONCOOP" | "SEP_SHIP_CPA" | "SEP_SHIP_AHEAD" | "SEP_PICTURE_DEGRADED");
    let waited_out = |c: &str| traffic(c) || matches!(c, "SEP_HUB_ZONE" | "SEP_MARGINAL" | "SEP_TRAFFIC_UNKNOWN" | "WX_UNKNOWN" | "INPUT_UNKNOWN" | "DZ_PEOPLE_NEAR" | "DZ_OBSERVATION_STALE");
    assert!(
        !seen.any(|_, c| c.iter().any(|c| traffic(c)) && c.iter().all(|c| waited_out(c))),
        "an order held for traffic reached the inbox: {:?}",
        seen.kinds()
    );
    assert!(crossing.is_some() && !crossing_tracks.is_empty(), "the scripted crossing was in the truth and in the picture");
    assert!(
        !alerts.values().any(|a| a["kind"] == json!("traffic_conflict") && crossing_tracks.iter().any(|t| a["detail"].as_str().is_some_and(|d| d.contains(t.as_str())))),
        "the crossing was automation's: {kinds:?}"
    );
    // the receiver down: one issue, the picture's
    assert_eq!(kinds.get("traffic_picture_degraded"), Some(&1), "{kinds:?}");
    let degraded = alerts.get("traffic_picture").expect("the picture's issue");
    assert!(degraded["detail"].as_str().is_some_and(|d| d.contains("hub-pier ais")), "{degraded}");
    // the broadcast our own radar contradicts
    let bad = alerts.values().find(|a| a["kind"] == json!("traffic_broadcast_disagrees")).unwrap_or_else(|| panic!("no broadcast-fault issue: {kinds:?}"));
    assert_eq!(bad["track_ids"].as_array().map(Vec::len), Some(2), "{bad}");
    assert!(parcels["counts"]["delivered"].as_u64().unwrap_or(0) >= 3, "deliveries still flow: {}", parcels["counts"]);
    let text = audit_replays(ep);
    assert!(text.contains("\"picture\"") && text.contains("\"traffic_config\""), "the picture each decision read, and the tracker's configuration, are logged");
    let _ = std::fs::remove_dir_all(&dir);
}

/// The audit log's `delivery.event`s of `kind`, in order.
fn delivery_events(text: &str, kind: &str) -> Vec<Value> {
    text.lines()
        .filter_map(|l| serde_json::from_str::<Value>(l).ok())
        .filter(|e| e["type"] == json!("delivery.event") && e["kind"] == json!(kind))
        .collect()
}

/// The run's measurement facts (docs/design/evaluation.md section 4): one `run` event before any
/// `job`, and exactly one `job` per parcel that was created (every parcel `parcels` lists that is
/// not still waiting for its time), each priced by its class. Returns (the run event, the jobs).
fn run_and_jobs(text: &str, parcels: &Value) -> (Value, Vec<Value>) {
    let runs = delivery_events(text, "run");
    assert_eq!(runs.len(), 1, "one run event: {runs:?}");
    let run = runs[0].clone();
    let jobs = delivery_events(text, "job");
    assert!(!jobs.is_empty(), "no job was logged");
    assert!(jobs.iter().all(|j| j["seq"].as_u64() > run["seq"].as_u64() && j["t"].as_i64() >= run["t"].as_i64()), "a job before the run");
    let mut ids = std::collections::BTreeSet::new();
    for j in &jobs {
        let p = j["parcel"].as_str().expect("a job names its parcel");
        assert!(ids.insert(p.to_string()), "{p} has two jobs");
        let d = &j["data"];
        let by_priority = match d["priority"].as_u64() {
            Some(0 | 1) => "standard",
            Some(2) => "urgent",
            _ => "medical_emergency",
        };
        // a commitment the demand drew for it (sim/prices.toml's connection or booked window) is
        // its class in place of its priority's
        let class = d["class"].as_str().filter(|c| matches!(*c, "connection" | "booked_window")).unwrap_or(by_priority);
        assert_eq!(d["class"], json!(class), "{j}");
        assert_eq!(d["mode"], json!("last_mile"));
        assert!(d["price_usd"].as_f64().is_some_and(|v| v >= 5.0) && d["distance_km"].as_f64().is_some_and(|k| k >= 0.0), "{j}");
        assert!(d["due_s"].as_f64() > d["ordered_s"].as_f64() && d["decay"][0] == json!([0.0, 1.0]), "{j}");
        assert_eq!(d["late_is_harm"], json!(class == "medical_emergency"), "{j}");
    }
    let created: std::collections::BTreeSet<String> = parcels["parcels"]
        .as_array()
        .into_iter()
        .flatten()
        .filter(|p| p["state"] != json!("waiting"))
        // rules 25: an order declined at intake (its hub under a ground stop, the weather past a
        // hard limit, a closure) was never a job
        .filter(|p| p["failure"]["stage"] != json!("intake"))
        .filter_map(|p| p["id"].as_str().map(str::to_string))
        .collect();
    assert_eq!(created, ids, "one job per parcel created, and none for a parcel not yet ready");
    (run, jobs)
}

/// wind-event headless (docs/design/scenarios.md): its sixteen drones out on deliveries at the
/// start carry their parcels (each a job at the start), its scripted gust ramp reaches the rules
/// (pickups held for the drones' soft gust limit from about 280 s, when the gust passes 11 m/s,
/// and not before), the weather's holds form an incident at the hub, a person adopts a ground stop
/// through the operator API, and the log replays. Drone 3's GNSS degrade (an event with no circle,
/// naming its vehicle) is taken by the stand-ins as the live engine takes it.
#[test]
fn wind_event_runs_headless_its_gusts_reach_the_rules_and_a_play_is_adopted() {
    let dir = std::env::temp_dir().join(format!("fleetmesh-e2e-wind-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("workdir");
    let Some(mut ep) = Episode::start("wind-event", 1.0, &dir, 17200 + (std::process::id() % 300) as u16, None) else {
        return;
    };
    let mut first: std::collections::BTreeMap<String, f64> = Default::default();
    let mut incident: Option<(f64, String)> = None;
    let mut play: Option<Value> = None;
    let mut aboard = 0;
    let mut t = 0.0;
    while t < 330.0 {
        t += 2.0;
        let r = ep.rpc(json!({"op": "step", "t": t}));
        assert_eq!(r["ok"], json!(true), "{r}");
        if t == 2.0 {
            let parcels = ep.api("GET", "/api/parcels", None)["body"].clone();
            aboard = parcels["parcels"].as_array().into_iter().flatten().filter(|p| p["state"] == json!("loaded") && p["id"].as_str().is_some_and(|i| i.starts_with("p-air-"))).count();
        }
        let inbox = ep.api("GET", "/api/inbox", None)["body"].clone();
        for item in inbox["pending"].as_array().into_iter().flatten() {
            for c in item["checks"].as_array().into_iter().flatten().filter(|c| c["outcome"] != json!("pass")) {
                for code in c["codes"].as_array().into_iter().flatten().filter_map(Value::as_str) {
                    first.entry(code.to_string()).or_insert(t);
                }
            }
            let id = item["id"].as_u64().expect("an intent id");
            ep.api("POST", &format!("/api/intents/{id}/approve"), Some("op-1"));
        }
        if incident.is_none()
            && let Some(i) = inbox["incidents"].as_array().into_iter().flatten().find(|i| i["family"] == json!("weather"))
        {
            incident = Some((t, i["hub"].as_str().unwrap_or("").to_string()));
        }
        // once the gust holds the pickups, the person grounds the hub until the wind settles
        if play.is_none()
            && first.contains_key("WX_GUST_LIMIT_MARGINAL")
            && let Some((_, hub)) = &incident
        {
            let body = json!({"kind": "ground_stop", "hub": hub, "lift": "wind", "recall": true});
            let r = ep.rpc(json!({"op": "api", "method": "POST", "path": "/api/plays", "body": body, "operator": "op-1"}));
            assert_eq!(r["status"], json!(200), "adopting a ground stop: {r}");
            play = Some(r["body"].clone());
        }
    }
    eprintln!("wind-event: first seen {first:?}; incident {incident:?}; play {play:?}");
    assert_eq!(aboard, 16, "the sixteen drones out on deliveries carry their parcels from the start");
    let marginal = first.get("WX_GUST_LIMIT_MARGINAL").copied();
    assert!(marginal.is_some_and(|s| (270.0..=330.0).contains(&s)), "pickups held for the soft gust limit from about 280 s: {first:?}");
    assert!(incident.as_ref().is_some_and(|(s, h)| *s <= 300.0 && h == "hub-crissy"), "the weather's holds form an incident at the hub: {incident:?}");
    let plays = ep.api("GET", "/api/plays", None)["body"].to_string();
    assert!(play.is_some() && plays.contains("ground_stop"), "the ground stop is in force: {plays}");
    let parcels = ep.api("GET", "/api/parcels", None)["body"].clone();
    let text = audit_replays(ep);
    let (run, jobs) = run_and_jobs(&text, &parcels);
    assert_eq!(run["data"]["scenario"], json!("wind-event"));
    assert_eq!((run["data"]["seed"].as_u64(), run["data"]["scale"].as_f64(), run["data"]["duration_s"].as_f64()), (Some(22), Some(1.0), Some(1800.0)));
    assert!(run["data"]["prices"]["sha256"].as_str().is_some_and(|h| h.len() == 64), "{run}");
    // the parcels aboard at the start are jobs at the start, ordered then
    let at_start: Vec<&Value> = jobs.iter().filter(|j| j["parcel"].as_str().is_some_and(|p| p.starts_with("p-air-"))).collect();
    assert_eq!(at_start.len(), 16);
    assert!(at_start.iter().all(|j| j["t"] == run["t"] && j["data"]["ordered_s"] == json!(0.0)), "{at_start:?}");
    let _ = std::fs::remove_dir_all(&dir);
}

/// coastal-boat headless with a seed of the study's (`FLEETMESH_SCENARIO_SEED`): it starts (its
/// jammer and spoof are GNSS events the stand-ins take at the start, from 1800 s and 4200 s: past
/// this short run), its truth has what a harm count reads, the run event logs the seed it ran
/// under, every parcel created is a job, and the log replays. Tide and current are not in a
/// headless run (no tidewater).
#[test]
fn coastal_boat_runs_headless_under_a_seed_given() {
    let dir = std::env::temp_dir().join(format!("fleetmesh-e2e-coastal-{}", std::process::id()));
    std::fs::create_dir_all(&dir).expect("workdir");
    let Some(mut ep) = Episode::start_env("coastal-boat", 1.0, &dir, 17600 + (std::process::id() % 300) as u16, None, false, &[("FLEETMESH_SCENARIO_SEED", "5")]) else {
        return;
    };
    let mut t = 0.0;
    while t < 400.0 {
        t += 5.0;
        let r = ep.rpc(json!({"op": "step", "t": t}));
        assert_eq!(r["ok"], json!(true), "{r}");
        let inbox = ep.api("GET", "/api/inbox", None)["body"].clone();
        for item in inbox["pending"].as_array().into_iter().flatten() {
            let id = item["id"].as_u64().expect("an intent id");
            ep.api("POST", &format!("/api/intents/{id}/approve"), Some("op-1"));
        }
    }
    let truth = ep.rpc(json!({"op": "truth"}));
    assert_eq!(truth["ok"], json!(true), "{truth}");
    let ours = truth["ours"].as_array().cloned().unwrap_or_default();
    assert_eq!(ours.len(), 11, "four boats, six drones and a plane");
    for v in &ours {
        assert!(v["platform"].is_string() && v["in_air"].is_boolean() && v["at_rest"].is_boolean() && v["battery_pct"].is_number(), "{v}");
        assert!(v["gnss_fix"] == json!(true) && v["crashed"] == json!(false) && v["gust_mps"].is_number(), "{v}");
    }
    assert!(truth["wind"]["hub-pier-dock"]["gust_mps"].is_number() && truth["gust_mps"].is_number(), "the weather the rules read at the hubs: {truth}");
    let parcels = ep.api("GET", "/api/parcels", None)["body"].clone();
    assert_eq!(parcels["scenario"]["seed"], json!(5), "{}", parcels["scenario"]);
    let text = audit_replays(ep);
    let (run, _) = run_and_jobs(&text, &parcels);
    assert_eq!(run["data"]["scenario"], json!("coastal-boat"));
    assert_eq!(run["data"]["seed"], json!(5), "the run logs the seed it ran under: {run}");
    let _ = std::fs::remove_dir_all(&dir);
}
