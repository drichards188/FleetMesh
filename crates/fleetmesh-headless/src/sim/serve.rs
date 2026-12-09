//! A served episode (`Spec::serve`): the console attached to the simulator. The bridge's own
//! router, its console push and its `/mcp` service answer on the bridge's HTTP port, on the
//! same paused clock, so a person at the console watches and decides in an episode the driver
//! moves at a pace of its choosing (eval/headless/pace.py): faster than real time between the
//! items that need the person, real time while one waits.
//!
//! The clock still moves only when the driver steps it. Between its requests the simulator
//! waits for the next one inside the runtime, in a blocking task (`server::run_stdio`): tokio
//! does not advance a paused clock by itself while one runs, so the listener's requests are
//! answered at the instant the clock stands at.
//!
//! [`Pace`] is what the console asks for (`GET` and `POST /api/clock`) and what the driver says
//! is in effect (the `pace` request). It is display and control of the simulator's speed only:
//! never a decision input, and not in the audit log. A served run is a dev run and never
//! evidence about people: its speed changed while a person watched.

use std::sync::{Arc, Mutex};

use axum::extract::State;
use axum::http::StatusCode;
use axum::response::{IntoResponse, Response};
use axum::routing::get;
use axum::{Json, Router};
use serde_json::{Value, json};

/// The rates the console offers, scenario seconds per second.
pub const RATES: [f64; 5] = [1.0, 2.0, 5.0, 10.0, 20.0];

#[derive(Debug, Clone)]
struct State_ {
    /// The rate asked for between the items that need the person.
    rate: f64,
    /// Asked to run as fast as the simulator goes until the next item needs the person.
    skip: bool,
    /// What the driver last said is in effect: the rate the clock is moving at, whether an
    /// item is waiting for the person (the clock is then at real time), and the situation second.
    effective: f64,
    waiting: bool,
    t: f64,
    /// The scenario's own time is up (the episode goes on at real time for inspection).
    ended: bool,
    /// The alerts the console has acknowledged (their ids). An acknowledgement is kept in the
    /// browser and the bridge does not record it, so the console says here which alerts it no
    /// longer counts as needing the person, and the driver leaves them out of its own count.
    acked: Vec<String>,
}

/// The most acknowledged alerts a console may name, and the longest id.
const MAX_ACKED: usize = 500;
const MAX_ACKED_ID: usize = 200;

/// The pace asked for and the pace in effect, shared by the listener and the driver's channel.
#[derive(Debug)]
pub struct Pace(Mutex<State_>);

impl Pace {
    pub fn new() -> Arc<Pace> {
        Arc::new(Pace(Mutex::new(State_ {
            rate: 1.0,
            skip: false,
            effective: 1.0,
            waiting: false,
            t: 0.0,
            ended: false,
            acked: Vec::new(),
        })))
    }

    fn lock(&self) -> std::sync::MutexGuard<'_, State_> {
        self.0.lock().unwrap_or_else(|e| e.into_inner())
    }

    fn json(&self) -> Value {
        let s = self.lock();
        json!({
            "control": true,
            "rate": s.rate,
            "skip": s.skip,
            "effective": s.effective,
            "waiting": s.waiting,
            "ended": s.ended,
            "t": s.t,
            "rates": RATES,
            "acked": s.acked,
        })
    }

    /// The driver's `pace` request: what is in effect now (`effective`, `waiting`, `t`,
    /// `ended`), `skip_done` when the skip it was asked for has arrived, and `rate` when the
    /// run starts at one; answers what is asked for.
    pub fn driver(&self, req: &Value) -> Value {
        {
            let mut s = self.lock();
            if let Some(r) = req["rate"].as_f64().filter(|r| r.is_finite() && *r > 0.0) {
                s.rate = r;
            }
            if let Some(e) = req["effective"].as_f64() {
                s.effective = e;
            }
            if let Some(w) = req["waiting"].as_bool() {
                s.waiting = w;
            }
            if let Some(t) = req["t"].as_f64() {
                s.t = t;
            }
            if let Some(e) = req["ended"].as_bool() {
                s.ended = e;
            }
            if req["skip_done"].as_bool() == Some(true) {
                s.skip = false;
            }
        }
        let s = self.lock();
        json!({ "rate": s.rate, "skip": s.skip, "acked": s.acked })
    }
}

async fn read(State(pace): State<Arc<Pace>>) -> Json<Value> {
    Json(pace.json())
}

async fn set(State(pace): State<Arc<Pace>>, Json(body): Json<Value>) -> Response {
    let refuse = |why: &str| (StatusCode::BAD_REQUEST, Json(json!({ "detail": why }))).into_response();
    let rate = match &body["rate"] {
        Value::Null => None,
        v => match v.as_f64().filter(|r| RATES.contains(r)) {
            Some(r) => Some(r),
            None => return refuse("rate: one of the rates GET /api/clock lists"),
        },
    };
    let skip = match &body["skip"] {
        Value::Null => None,
        Value::Bool(b) => Some(*b),
        _ => return refuse("skip: true or false"),
    };
    let acked = match &body["acked"] {
        Value::Null => None,
        Value::Array(ids) if ids.len() <= MAX_ACKED => {
            let ids: Option<Vec<String>> =
                ids.iter().map(|v| v.as_str().filter(|s| s.len() <= MAX_ACKED_ID).map(str::to_owned)).collect();
            match ids {
                Some(ids) => Some(ids),
                None => return refuse("acked: a list of alert ids"),
            }
        }
        _ => return refuse("acked: a list of alert ids"),
    };
    {
        let mut s = pace.lock();
        if let Some(r) = rate {
            s.rate = r;
        }
        if let Some(k) = skip {
            s.skip = k;
        }
        if let Some(ids) = acked {
            s.acked = ids;
        }
    }
    Json(pace.json()).into_response()
}

/// `GET /api/clock` (the pace asked for and in effect) and `POST /api/clock` (`rate`, `skip`,
/// `acked`: the alerts this console has acknowledged).
/// Only a served episode has it: the bridge of a full stack answers 404, and the console then
/// offers no speed.
pub fn router(pace: Arc<Pace>) -> Router {
    Router::new().route("/api/clock", get(read).post(set)).with_state(pace)
}
