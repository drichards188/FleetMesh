//! The task layer against a fake autopilot: a tiny ArduPilot-alike that answers commands,
//! takes missions, changes modes and moves, on tokio's paused clock (minutes run in
//! milliseconds).

use std::collections::BTreeMap;
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::{Arc, Mutex};
use std::time::Duration;

use tokio::sync::mpsc;
use tokio::time::{Instant, sleep, sleep_until};

use super::*;
use crate::clock;
use crate::geo;
use crate::link::{LinkStats, Transmit};
use crate::mav::{self, MavMessage, apm};
use crate::vehicle::VehicleCell;

/// Where the bridge's messages to the fake go: straight in, or through a slow link.
type Deliver = Box<dyn Fn(MavMessage) + Send + Sync>;

struct FakeTx {
    tx: Deliver,
}

impl Transmit for FakeTx {
    fn send(&self, msg: &MavMessage) {
        (self.tx)(msg.clone());
    }
    fn send_raw(&self, frame: &[u8]) {
        for f in mav::decode(frame) {
            (self.tx)(f.msg);
        }
    }
}

#[derive(Clone, Copy)]
pub(crate) enum Firmware {
    Copter,
    Rover,
}

impl Firmware {
    fn mav_type(self) -> apm::MavType {
        match self {
            Firmware::Copter => apm::MavType::MAV_TYPE_QUADROTOR,
            Firmware::Rover => apm::MavType::MAV_TYPE_SURFACE_BOAT,
        }
    }
    fn mode(self, name: &str) -> u32 {
        mav::mode_number(self.mav_type(), name).unwrap_or(u32::MAX)
    }
}

/// How the fake misbehaves.
#[derive(Clone, Default)]
pub(crate) struct Quirks {
    /// never answer DO_SET_MODE
    pub ignore_mode: bool,
    /// metres per second (0: stuck)
    pub speed: f64,
    /// after this long in AUTO, drop to `mode` saying `text`
    pub bail_after: Option<(f64, &'static str, &'static str)>,
    /// one-way delay of the link, both directions (in order, as the emulator delivers)
    pub delay: Duration,
    /// every `lose_every`th message in each direction is lost (0: none)
    pub lose_every: u32,
    /// the upload's final MISSION_ACK is lost (once)
    pub lose_final_ack: bool,
    /// report like an AUV under water: HEARTBEAT + HIGH_LATENCY2 every this many seconds,
    /// nothing streamed
    pub high_latency_s: Option<f64>,
    /// while set, nothing gets through in either direction (a link cut)
    pub cut: Option<Arc<AtomicBool>>,
    /// the first ACK of this command is lost on the way back (once)
    pub lose_ack: Option<apm::MavCmd>,
    /// cut the link the moment the vehicle took the last mission item (before its ACK goes)
    pub cut_after_upload: bool,
    /// what the vehicle received and acted on: command names, "MISSION_COUNT" (an upload
    /// started), "mission accepted"
    pub counts: Option<Arc<Mutex<BTreeMap<String, u32>>>>,
    /// set it and the fake reboots (and clears it): time since boot from 0, disarmed, out of
    /// AUTO, mission gone (as a stand-in restarts)
    pub reboot: Option<Arc<AtomicBool>>,
    /// the mode it starts in (its lost-link failsafe sent it home, say)
    pub start_mode: Option<&'static str>,
    /// cut the link once the vehicle has taken `.1` items of its `.0`th upload (1: the first)
    pub cut_mid_upload: Option<(u32, u16)>,
    /// answer this command MAV_RESULT_IN_PROGRESS and never finish it
    pub stuck_in_progress: Option<apm::MavCmd>,
    /// cut the link the moment the vehicle switched to AUTO, before its ACK goes (once)
    pub cut_after_auto: bool,
    /// cut the link right after the arm command's ACK went, before a heartbeat says armed
    pub cut_after_arm: bool,
    /// its clock runs at this rate of ours (0: 1.0): a simulator slower than the wall
    pub boot_rate: f64,
    /// refuse every arm, saying this first (a landed hand-launched Puma's stand-in)
    pub refuse_arm: Option<&'static str>,
}

impl Quirks {
    /// A link cut switch, command counters and a reboot switch, and the quirks with them.
    pub(crate) fn watched(self) -> (Quirks, Watch) {
        let w = Watch::default();
        (
            Quirks {
                cut: Some(w.cut.clone()),
                counts: Some(w.counts.clone()),
                reboot: Some(w.reboot.clone()),
                ..self
            },
            w,
        )
    }
}

/// The handles of a watched fake: cut its link, count what it got, reboot it.
#[derive(Clone, Default)]
pub(crate) struct Watch {
    pub cut: Arc<AtomicBool>,
    pub counts: Arc<Mutex<BTreeMap<String, u32>>>,
    pub reboot: Arc<AtomicBool>,
}

impl Watch {
    pub(crate) fn count(&self, what: &str) -> u32 {
        self.counts
            .lock()
            .map(|c| c.get(what).copied().unwrap_or(0))
            .unwrap_or(0)
    }
    pub(crate) fn set_cut(&self, on: bool) {
        self.cut.store(on, Ordering::SeqCst);
    }
}

/// A one-way slow link: each message arrives `delay` after it was sent, in order; every
/// `lose_every`th is lost.
fn slow_link<T: Send + 'static>(
    delay: Duration,
    lose_every: u32,
    deliver: impl Fn(T) + Send + 'static,
) -> mpsc::UnboundedSender<(Instant, T)> {
    let (tx, mut rx) = mpsc::unbounded_channel::<(Instant, T)>();
    tokio::spawn(async move {
        let mut n = 0u32;
        while let Some((sent, m)) = rx.recv().await {
            sleep_until(sent + delay).await;
            n += 1;
            if lose_every > 0 && n.is_multiple_of(lose_every) {
                continue;
            }
            deliver(m);
        }
    });
    tx
}

struct Fake {
    fw: Firmware,
    sysid: u8,
    cell: Arc<VehicleCell>,
    q: Quirks,
    lat: f64,
    lon: f64,
    alt_rel: f64,
    home: (f64, f64),
    armed: bool,
    mode: u32,
    yaw: f64,
    speed_now: f64,
    mission: Vec<apm::MISSION_ITEM_INT_DATA>,
    upload_count: u16,
    /// the next item of the upload in progress (ArduPilot writes them over the mission it
    /// holds, in place, after truncating it to the new count)
    upload_next: u16,
    /// uploads started (MISSION_COUNT received)
    uploads: u32,
    seq: u16,
    auto_since: Option<f64>,
    target_pos: Option<(f64, f64)>,
    /// set when the fake reports a mode change it made itself
    said: Option<String>,
    /// ArduPilot's upload state: receiving, last request and last item (monotonic s)
    receiving: bool,
    last_request: f64,
    last_receive: f64,
    /// the final ACK was already lost once (`Quirks::lose_final_ack`)
    lost_ack: bool,
    /// HIGH_LATENCY2 mode: when the next report is due
    next_report: f64,
    /// when it booted (monotonic s): time since boot goes in its telemetry
    booted: f64,
    /// `Quirks::lose_ack` was used
    lost_cmd_ack: bool,
    /// to the bridge over the slow link, when there is one
    out: Option<mpsc::UnboundedSender<(Instant, MavMessage)>>,
    /// the parameters it answers PARAM_REQUEST_READ and PARAM_SET for (the GCS failsafe's)
    params: std::collections::BTreeMap<String, f32>,
}

impl Fake {
    fn is_cut(&self) -> bool {
        self.q.cut.as_ref().is_some_and(|c| c.load(Ordering::SeqCst))
    }

    fn counted(&self, what: &str) {
        if let Some(c) = &self.q.counts
            && let Ok(mut c) = c.lock()
        {
            *c.entry(what.to_string()).or_default() += 1;
        }
    }

    fn boot_ms(&self) -> u32 {
        let rate = if self.q.boot_rate > 0.0 { self.q.boot_rate } else { 1.0 };
        ((clock::mono() - self.booted) * 1000.0 * rate).max(1.0) as u32
    }

    fn emit(&self, msg: MavMessage) {
        if self.is_cut() {
            return;
        }
        match &self.out {
            Some(out) => {
                let _ = out.send((Instant::now(), msg));
            }
            None => deliver(
                &self.cell,
                self.sysid,
                &msg,
                self.q.high_latency_s.is_some(),
            ),
        }
    }

    fn mission_ack(&self, mavtype: apm::MavMissionResult) {
        self.emit(MavMessage::MISSION_ACK(apm::MISSION_ACK_DATA {
            target_system: 255,
            target_component: 190,
            mavtype,
            ..Default::default()
        }));
    }

    fn ack(&mut self, command: apm::MavCmd, result: apm::MavResult) {
        if self.q.lose_ack == Some(command) && !self.lost_cmd_ack {
            self.lost_cmd_ack = true;
            return;
        }
        self.emit(MavMessage::COMMAND_ACK(apm::COMMAND_ACK_DATA {
            command,
            result,
            ..Default::default()
        }));
    }

    #[allow(deprecated)]
    fn on_msg(&mut self, msg: MavMessage) {
        if self.is_cut() {
            return;
        }
        if let MavMessage::COMMAND_LONG(c) = &msg {
            self.counted(&mav::cmd_name(c.command));
        }
        match msg {
            MavMessage::COMMAND_LONG(c) if self.q.stuck_in_progress == Some(c.command) => {
                self.ack(c.command, apm::MavResult::MAV_RESULT_IN_PROGRESS);
            }
            MavMessage::COMMAND_LONG(c) => match c.command {
                apm::MavCmd::MAV_CMD_COMPONENT_ARM_DISARM => {
                    // ArduPilot arms in no return mode, and ArduCopter not in BRAKE or LAND
                    // either (its modes' allows_arming)
                    let refuses = self.mode == self.fw.mode("RTL")
                        || (matches!(self.fw, Firmware::Copter)
                            && (self.mode == self.fw.mode("BRAKE")
                                || self.mode == self.fw.mode("LAND")));
                    if c.param1 > 0.5 && refuses {
                        return self.ack(c.command, apm::MavResult::MAV_RESULT_FAILED);
                    }
                    if c.param1 > 0.5
                        && let Some(why) = self.q.refuse_arm
                    {
                        self.emit(MavMessage::STATUSTEXT(apm::STATUSTEXT_DATA {
                            severity: apm::MavSeverity::MAV_SEVERITY_CRITICAL,
                            text: mav::char_array(why),
                            ..Default::default()
                        }));
                        return self.ack(c.command, apm::MavResult::MAV_RESULT_FAILED);
                    }
                    self.armed = c.param1 > 0.5;
                    self.ack(c.command, apm::MavResult::MAV_RESULT_ACCEPTED);
                    if self.q.cut_after_arm
                        && self.armed
                        && let Some(cut) = &self.q.cut
                    {
                        cut.store(true, Ordering::SeqCst);
                    }
                }
                apm::MavCmd::MAV_CMD_DO_SET_MODE => {
                    if !self.q.ignore_mode {
                        self.mode = c.param2 as u32;
                        self.auto_since = None;
                        if self.q.cut_after_auto
                            && self.mode == self.fw.mode("AUTO")
                            && let Some(cut) = &self.q.cut
                            && !self.lost_ack
                        {
                            self.lost_ack = true;
                            cut.store(true, Ordering::SeqCst);
                            return;
                        }
                        self.ack(c.command, apm::MavResult::MAV_RESULT_ACCEPTED);
                    }
                }
                apm::MavCmd::MAV_CMD_DO_SET_MISSION_CURRENT => {
                    self.seq = c.param1 as u16;
                    self.ack(c.command, apm::MavResult::MAV_RESULT_ACCEPTED);
                }
                _ => self.ack(c.command, apm::MavResult::MAV_RESULT_ACCEPTED),
            },
            // ArduPilot's MissionItemProtocol: items only in order (anything else is answered
            // INVALID_SEQUENCE and ignored), ERROR when not receiving, re-requests in `step`
            // as ArduPilot: the mission it holds is truncated to the new count and written over
            // in place, item by item; an upload cut short leaves the new items before the old
            MavMessage::MISSION_COUNT(m) => {
                self.counted("MISSION_COUNT");
                self.uploads += 1;
                self.upload_count = m.count;
                self.mission.truncate(usize::from(m.count));
                self.upload_next = 0;
                self.receiving = true;
                self.last_receive = clock::mono();
                self.request(0);
            }
            MavMessage::MISSION_ITEM_INT(it) => {
                if !self.receiving {
                    return self.mission_ack(apm::MavMissionResult::MAV_MISSION_ERROR);
                }
                if it.seq != self.upload_next {
                    return self.mission_ack(apm::MavMissionResult::MAV_MISSION_INVALID_SEQUENCE);
                }
                let at = usize::from(it.seq);
                if at < self.mission.len() {
                    self.mission[at] = it;
                } else {
                    self.mission.push(it);
                }
                self.upload_next += 1;
                self.last_receive = clock::mono();
                if self.q.cut_mid_upload == Some((self.uploads, self.upload_next))
                    && let Some(c) = &self.q.cut
                {
                    c.store(true, Ordering::SeqCst);
                    return;
                }
                if self.upload_next == self.upload_count {
                    self.receiving = false;
                    self.counted("mission accepted");
                    if self.q.cut_after_upload
                        && let Some(c) = &self.q.cut
                        && !self.lost_ack
                    {
                        self.lost_ack = true;
                        c.store(true, Ordering::SeqCst);
                        return;
                    }
                    if self.q.lose_final_ack && !self.lost_ack {
                        self.lost_ack = true;
                    } else {
                        self.mission_ack(apm::MavMissionResult::MAV_MISSION_ACCEPTED);
                    }
                } else {
                    self.request(self.upload_next);
                }
            }
            MavMessage::MISSION_REQUEST_LIST(_) => {
                if self.receiving {
                    return self.mission_ack(apm::MavMissionResult::MAV_MISSION_DENIED);
                }
                self.emit(MavMessage::MISSION_COUNT(apm::MISSION_COUNT_DATA {
                    count: self.mission.len() as u16,
                    target_system: 255,
                    target_component: 190,
                    ..Default::default()
                }));
            }
            MavMessage::MISSION_REQUEST_INT(r) => {
                if self.receiving {
                    return self.mission_ack(apm::MavMissionResult::MAV_MISSION_DENIED);
                }
                match self.mission.get(usize::from(r.seq)) {
                    Some(it) => self.emit(MavMessage::MISSION_ITEM_INT(it.clone())),
                    None => self.mission_ack(apm::MavMissionResult::MAV_MISSION_INVALID_SEQUENCE),
                }
            }
            MavMessage::PARAM_SET(p) => {
                let name = mav::chars_to_string(&p.param_id);
                if let Some(v) = self.params.get_mut(&name) {
                    *v = p.param_value;
                }
                self.emit(MavMessage::PARAM_VALUE(apm::PARAM_VALUE_DATA {
                    param_value: p.param_value,
                    param_count: 1,
                    param_index: 0,
                    param_id: p.param_id,
                    param_type: p.param_type,
                }));
            }
            MavMessage::PARAM_REQUEST_READ(r) => {
                let name = mav::chars_to_string(&r.param_id);
                if let Some(v) = self.params.get(&name) {
                    self.emit(MavMessage::PARAM_VALUE(apm::PARAM_VALUE_DATA {
                        param_value: *v,
                        param_count: 1,
                        param_index: 0,
                        param_id: r.param_id,
                        param_type: apm::MavParamType::MAV_PARAM_TYPE_REAL32,
                    }));
                }
            }
            // a relayed target position (antenna tracker)
            MavMessage::GLOBAL_POSITION_INT(g) => {
                self.target_pos = Some((f64::from(g.lat) / 1e7, f64::from(g.lon) / 1e7));
            }
            _ => {}
        }
    }

    fn request(&mut self, seq: u16) {
        self.last_request = clock::mono();
        self.emit(MavMessage::MISSION_REQUEST_INT(
            apm::MISSION_REQUEST_INT_DATA {
                seq,
                target_system: 255,
                target_component: 190,
                ..Default::default()
            },
        ));
    }

    fn move_toward(&mut self, lat: f64, lon: f64, dt: f64) -> bool {
        let d = geo::haversine_m(self.lat, self.lon, lat, lon);
        let step = self.q.speed * dt;
        self.speed_now = self.q.speed;
        if d <= step.max(2.0) {
            if self.q.speed > 0.0 {
                (self.lat, self.lon) = (lat, lon);
            }
            return self.q.speed > 0.0 || d < 2.0;
        }
        let f = step / d;
        self.lat += (lat - self.lat) * f;
        self.lon += (lon - self.lon) * f;
        false
    }

    fn step(&mut self, dt: f64) {
        self.speed_now = 0.0;
        let now = clock::mono();
        if let Some(r) = &self.q.reboot
            && r.swap(false, Ordering::SeqCst)
        {
            // a stand-in restarts: everything it was told is gone
            self.booted = now;
            self.armed = false;
            self.mode = 0;
            self.mission.clear();
            self.seq = 0;
            self.receiving = false;
            self.auto_since = None;
        }
        if self.receiving {
            if now - self.last_receive > 8.0 {
                self.receiving = false;
                self.mission_ack(apm::MavMissionResult::MAV_MISSION_OPERATION_CANCELLED);
            } else if now - self.last_request > 1.0 {
                self.request(self.upload_next);
            }
        }
        let auto = self.mode == self.fw.mode("AUTO");
        if auto && self.armed {
            let since = *self.auto_since.get_or_insert(now);
            if let Some((after, mode, text)) = self.q.bail_after
                && now - since > after
            {
                self.mode = self.fw.mode(mode);
                self.said = Some(text.into());
            }
        }
        if auto && self.armed && false {
            if let Some((la, lo)) = self.target_pos {
                self.yaw = geo::bearing_deg(self.lat, self.lon, la, lo);
            }
        } else if auto && self.armed {
            if let Some(it) = self.mission.get(usize::from(self.seq)).cloned() {
                let (lat, lon) = (f64::from(it.x) / 1e7, f64::from(it.y) / 1e7);
                match it.command {
                    apm::MavCmd::MAV_CMD_NAV_TAKEOFF => {
                        self.alt_rel = f64::from(it.z);
                        self.seq += 1;
                    }
                    apm::MavCmd::MAV_CMD_DO_JUMP => self.seq = it.param1 as u16,
                    // a DO_ item (the gripper): done where it is, never flown to
                    apm::MavCmd::MAV_CMD_DO_GRIPPER => {
                        self.counted("mission MAV_CMD_DO_GRIPPER");
                        self.seq += 1;
                    }
                    _ => {
                        if self.move_toward(lat, lon, dt)
                            && usize::from(self.seq) + 1 < self.mission.len()
                        {
                            self.seq += 1;
                        }
                    }
                }
            }
        } else if self.mode == self.fw.mode("RTL") {
            let (la, lo) = self.home;
            self.move_toward(la, lo, dt);
        }
        if let Some(text) = self.said.take() {
            self.emit(MavMessage::STATUSTEXT(apm::STATUSTEXT_DATA {
                severity: apm::MavSeverity::MAV_SEVERITY_WARNING,
                text: mav::char_array(&text),
                ..Default::default()
            }));
        }
        let base = if self.armed {
            apm::MavModeFlag::MAV_MODE_FLAG_SAFETY_ARMED
        } else {
            apm::MavModeFlag::empty()
        };
        let heartbeat = MavMessage::HEARTBEAT(apm::HEARTBEAT_DATA {
            custom_mode: self.mode,
            mavtype: self.fw.mav_type(),
            autopilot: apm::MavAutopilot::MAV_AUTOPILOT_ARDUPILOTMEGA,
            base_mode: base | apm::MavModeFlag::MAV_MODE_FLAG_CUSTOM_MODE_ENABLED,
            system_status: apm::MavState::MAV_STATE_ACTIVE,
            mavlink_version: 3,
        });
        if let Some(every) = self.q.high_latency_s {
            if now >= self.next_report {
                self.next_report = now + every;
                self.emit(heartbeat);
                self.emit(MavMessage::HIGH_LATENCY2(apm::HIGH_LATENCY2_DATA {
                    latitude: (self.lat * 1e7) as i32,
                    longitude: (self.lon * 1e7) as i32,
                    altitude: self.alt_rel as i16,
                    groundspeed: (self.speed_now * 5.0) as u8,
                    wp_num: self.seq,
                    custom_mode: self.mode as u16,
                    mavtype: self.fw.mav_type(),
                    failure_flags: apm::HlFailureFlag::HL_FAILURE_FLAG_GPS,
                    battery: 90,
                    timestamp: self.boot_ms(),
                    ..Default::default()
                }));
            }
            return;
        }
        self.emit(MavMessage::HEARTBEAT(apm::HEARTBEAT_DATA {
            custom_mode: self.mode,
            mavtype: self.fw.mav_type(),
            autopilot: apm::MavAutopilot::MAV_AUTOPILOT_ARDUPILOTMEGA,
            base_mode: base | apm::MavModeFlag::MAV_MODE_FLAG_CUSTOM_MODE_ENABLED,
            system_status: apm::MavState::MAV_STATE_ACTIVE,
            mavlink_version: 3,
        }));
        self.emit(MavMessage::GLOBAL_POSITION_INT(
            apm::GLOBAL_POSITION_INT_DATA {
                lat: (self.lat * 1e7) as i32,
                lon: (self.lon * 1e7) as i32,
                alt: (self.alt_rel * 1000.0) as i32,
                relative_alt: (self.alt_rel * 1000.0) as i32,
                hdg: 0,
                time_boot_ms: self.boot_ms(),
                ..Default::default()
            },
        ));
        self.emit(MavMessage::VFR_HUD(apm::VFR_HUD_DATA {
            groundspeed: self.speed_now as f32,
            ..Default::default()
        }));
        self.emit(MavMessage::MISSION_CURRENT(apm::MISSION_CURRENT_DATA {
            seq: self.seq,
            ..Default::default()
        }));
        self.emit(MavMessage::ATTITUDE(apm::ATTITUDE_DATA {
            yaw: self.yaw.to_radians() as f32,
            ..Default::default()
        }));
        self.emit(MavMessage::GPS_RAW_INT(apm::GPS_RAW_INT_DATA {
            fix_type: apm::GpsFixType::GPS_FIX_TYPE_3D_FIX,
            satellites_visible: 12,
            ..Default::default()
        }));
        self.emit(MavMessage::EKF_STATUS_REPORT(apm::EKF_STATUS_REPORT_DATA {
            flags: apm::EkfStatusFlags::EKF_POS_HORIZ_ABS,
            ..Default::default()
        }));
        self.emit(MavMessage::SYS_STATUS(apm::SYS_STATUS_DATA {
            battery_remaining: 90,
            ..Default::default()
        }));
    }
}

impl TaskManager {
    /// The task layer on its own, without the decision engine in front (these tests are
    /// about the MAVLink side; `crate::decision::tests` covers the whole path).
    fn dispatch_unchecked(&self, order: TaskOrder) -> Arc<Tasking> {
        self.dispatch(AuthorizedOrder::unchecked(order))
    }
}

fn deliver(cell: &VehicleCell, sysid: u8, msg: &MavMessage, link_stats: bool) {
    if link_stats {
        cell.link_on_message(msg); // as the receive loop does
    }
    cell.handle(msg, &mav::encode_as(msg, sysid, 1, 0), clock::mono());
}

/// A fake vehicle at (lat, lon), running until the test ends.
/// A vehicle the bridge knows of (the fleet file names it) that has sent nothing yet: no
/// position, battery or receiver reading.
pub(crate) fn silent_cell(uid: Uid) -> Arc<VehicleCell> {
    let sysid = (uid % 250 + 1) as u8;
    Arc::new(VehicleCell::new(uid, sysid, Arc::new(FakeTx { tx: Box::new(|_| {}) }), Arc::new(Mutex::new(LinkStats::default())), None))
}

/// A vehicle last heard at `wall` (s), silent since.
pub(crate) fn heard_cell(uid: Uid, wall: f64) -> Arc<VehicleCell> {
    let sysid = (uid % 250 + 1) as u8;
    let mut stats = LinkStats::default();
    stats.on_packet(1, clock::mono(), wall);
    Arc::new(VehicleCell::new(uid, sysid, Arc::new(FakeTx { tx: Box::new(|_| {}) }), Arc::new(Mutex::new(stats)), None))
}

pub(crate) fn spawn_fake(
    uid: Uid,
    fw: Firmware,
    lat: f64,
    lon: f64,
    q: Quirks,
) -> Arc<VehicleCell> {
    let (tx, mut rx) = mpsc::unbounded_channel();
    let _port = 20000 + uid as u16;
    let sysid = (uid % 250 + 1) as u8;
    let slow = !q.delay.is_zero() || q.lose_every > 0;
    let to_fake: Deliver = if slow {
        let link = slow_link(q.delay, q.lose_every, move |m| {
            let _ = tx.send(m);
        });
        Box::new(move |m| {
            let _ = link.send((Instant::now(), m));
        })
    } else {
        Box::new(move |m| {
            let _ = tx.send(m);
        })
    };
    let cell = Arc::new(VehicleCell::new(
        uid,
        sysid,
        Arc::new(FakeTx { tx: to_fake }),
        Arc::new(Mutex::new(LinkStats::default())),
        None,
    ));
    let out = slow.then(|| {
        let c = cell.clone();
        slow_link(q.delay, q.lose_every, move |m: MavMessage| {
            deliver(&c, sysid, &m, true)
        })
    });
    let start_mode = q.start_mode.map_or(0, |m| fw.mode(m));
    let mut fake = Fake {
        fw,
        sysid,
        cell: cell.clone(),
        q,
        lat,
        lon,
        alt_rel: 0.0,
        home: (lat, lon),
        armed: false,
        mode: start_mode,
        yaw: 0.0,
        speed_now: 0.0,
        mission: Vec::new(),
        upload_count: 0,
        upload_next: 0,
        uploads: 0,
        seq: 0,
        auto_since: None,
        target_pos: None,
        said: None,
        receiving: false,
        last_request: 0.0,
        last_receive: 0.0,
        lost_ack: false,
        next_report: 0.0,
        booted: clock::mono(),
        lost_cmd_ack: false,
        out,
        params: [
            ("FS_GCS_ENABLE", 1.0),
            ("FS_GCS_TIMEOUT", 5.0),
            ("FS_OPTIONS", 16.0),
            ("FS_ACTION", 1.0),
            ("FS_GCS_ENABL", 1.0),
            ("FS_LONG_ACTN", 1.0),
            ("FS_LONG_TIMEOUT", 5.0),
        ]
        .into_iter()
        .map(|(n, v)| (n.to_string(), v))
        .collect(),
    };
    tokio::spawn(async move {
        let mut tick = tokio::time::interval(Duration::from_millis(200));
        loop {
            tokio::select! {
                Some(m) = rx.recv() => fake.on_msg(m),
                _ = tick.tick() => fake.step(0.2),
            }
        }
    });
    cell
}

pub(crate) fn quick() -> Quirks {
    Quirks {
        speed: 20.0,
        ..Quirks::default()
    }
}

fn fleet(cells: &[&Arc<VehicleCell>]) -> BTreeMap<Uid, Arc<VehicleCell>> {
    cells.iter().map(|c| (c.uid, (*c).clone())).collect()
}

fn request(task: &str, uids: &[Uid], params: TaskParams) -> TaskRequest {
    TaskRequest {
        task: task.into(),
        uids: uids.to_vec(),
        params,
    }
}

pub(crate) async fn settle(op: &OpCell, limit_s: u64) -> OpSnapshot {
    for _ in 0..limit_s * 10 {
        if op.finished() {
            break;
        }
        sleep(Duration::from_millis(100)).await;
    }
    op.snapshot()
}

fn states(s: &OpSnapshot) -> Vec<OpState> {
    s.history.iter().map(|h| h.state).collect()
}

const LAT: f64 = 37.80;
const LON: f64 = -122.45;
use OpState::*;

#[tokio::test(start_paused = true)]
async fn copter_orbit_walks_the_whole_lifecycle() {
    let copter = spawn_fake(1, Firmware::Copter, LAT, LON, quick());
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let center = [LON + 0.004, LAT];
    let order = TaskOrder::new(
        request(
            "orbit",
            &[1],
            TaskParams {
                center: Some(center),
                radius: Some(200.0),
                ..TaskParams::default()
            },
        ),
        &fleet(&[&copter]),
    );
    let tasking = tm.dispatch_unchecked(order.unwrap_or_else(|e| panic!("{e}")));
    // not on station yet: no circle to report
    assert_eq!(tm.orbit_of(&copter), None);
    let s = settle(&tasking.ops[0], 300).await;
    assert_eq!(states(&s), [Queued, Sent, Starting, Acked, Active, Done], "{s:?}");
    assert_eq!(s.detail, "on station");
    // on station: the circle it flies, with its on-station tolerance
    let (c, r) = tm.orbit_of(&copter).expect("orbiting");
    assert_eq!(c, center);
    assert!(r > 200.0 && r <= 280.0, "{r}");
    // out of the mission's mode (a failsafe, a pilot): not trusted to circle
    copter.write(|v| v.mode = Some("RTL".into()));
    assert_eq!(tm.orbit_of(&copter), None);
    copter.write(|v| v.mode = Some("AUTO".into()));
    assert_eq!(s.progress.as_deref(), Some("orbiting"));
    // the copter took off and is on the ring
    let d = copter
        .read(|v| v.distance_to(LAT, center[0]))
        .unwrap_or(0.0);
    assert!((d - 200.0).abs() < 60.0, "{d}");
    assert!(copter.read(|v| v.airborne()));
    let snap = &tm.snapshot()[0];
    assert_eq!(
        (snap.task, snap.params.radius),
        (TaskKind::Orbit, Some(200.0))
    );
}

/// The task manager never reads a vehicle under its own lock: a reader that holds a vehicle
/// and then asks the task manager (a silent vehicle's estimate in the console feed and in
/// `get_fleet`, `crate::estimate`) must not deadlock against `orbit_of` (the decision
/// snapshot) or `dispatch`, both of which read that vehicle. Found live: a situation run with a
/// drone in a terrain shadow hung the whole bridge.
#[tokio::test(start_paused = true)]
async fn the_task_manager_never_reads_a_vehicle_under_its_lock() {
    let copter = spawn_fake(1, Firmware::Copter, LAT, LON, quick());
    sleep(Duration::from_millis(500)).await;
    let tm = Arc::new(TaskManager::default());
    let params = TaskParams {
        center: Some([LON + 0.004, LAT]),
        radius: Some(200.0),
        ..TaskParams::default()
    };
    let order = TaskOrder::new(request("orbit", &[1], params), &fleet(&[&copter]));
    let tasking = tm.dispatch_unchecked(order.unwrap_or_else(|e| panic!("{e}")));
    settle(&tasking.ops[0], 300).await;
    assert!(tm.orbit_of(&copter).is_some(), "on station");
    // a reader holds the vehicle, then asks the task manager, while orbit_of and a dispatch
    // read the same vehicle
    let (held_tx, held_rx) = std::sync::mpsc::channel();
    let reader = {
        let (c, tm) = (copter.clone(), tm.clone());
        std::thread::spawn(move || {
            c.read(|_| {
                held_tx.send(()).ok();
                std::thread::sleep(std::time::Duration::from_millis(300));
                tm.snapshot().len()
            })
        })
    };
    held_rx.recv().expect("the reader holds the vehicle");
    let (done_tx, done_rx) = std::sync::mpsc::channel();
    let orbit = {
        let (c, tm, tx) = (copter.clone(), tm.clone(), done_tx.clone());
        std::thread::spawn(move || {
            let on = tm.orbit_of(&c).is_some();
            tx.send("orbit_of").ok();
            on
        })
    };
    let hold = TaskOrder::new(request("hold", &[1], TaskParams::default()), &fleet(&[&copter]))
        .unwrap_or_else(|e| panic!("{e}"));
    let dispatch = {
        let (tm, tx, rt) = (tm.clone(), done_tx, tokio::runtime::Handle::current());
        std::thread::spawn(move || {
            let _rt = rt.enter();
            tm.dispatch_unchecked(hold);
            tx.send("dispatch").ok();
        })
    };
    // the reader gets the task manager's lock and lets the vehicle go within its 300 ms; a
    // deadlock leaves both waiting (and the threads stuck: the test fails, it does not hang)
    for _ in 0..2 {
        done_rx
            .recv_timeout(std::time::Duration::from_secs(10))
            .expect("no deadlock: the task manager read a vehicle under its lock");
    }
    assert!(reader.join().expect("the reader") >= 1);
    orbit.join().expect("orbit_of");
    dispatch.join().expect("dispatch");
}

#[tokio::test(start_paused = true)]
async fn boat_patrol_completes_a_lap() {
    let boat = spawn_fake(2, Firmware::Rover, LAT, LON, quick());
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let route = vec![[LON + 0.002, LAT], [LON + 0.002, LAT + 0.002]];
    let order = TaskOrder::new(
        request(
            "patrol",
            &[2],
            TaskParams {
                route: Some(route),
                ..TaskParams::default()
            },
        ),
        &fleet(&[&boat]),
    );
    let tasking = tm.dispatch_unchecked(order.unwrap_or_else(|e| panic!("{e}")));
    let s = settle(&tasking.ops[0], 300).await;
    assert_eq!(states(&s), [Queued, Sent, Starting, Acked, Active, Done], "{s:?}");
    assert_eq!(s.detail, "first lap complete, patrolling");
    assert_eq!(s.progress.as_deref(), Some("patrolling"));
}

#[tokio::test(start_paused = true)]
async fn hold_and_rtl() {
    let boat = spawn_fake(3, Firmware::Rover, LAT, LON, quick());
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let fl = fleet(&[&boat]);
    let hold = tm.dispatch_unchecked(
        TaskOrder::new(request("hold", &[3], TaskParams::default()), &fl)
            .unwrap_or_else(|e| panic!("{e}")),
    );
    let s = settle(&hold.ops[0], 60).await;
    assert_eq!(states(&s), [Queued, Starting, Acked, Done], "{s:?}");
    assert_eq!(s.detail, "holding");
    assert_eq!(boat.read(|v| v.mode.clone()).as_deref(), Some("LOITER"));
    // RTL from exactly home: counts as home at once
    let rtl = tm.dispatch_unchecked(
        TaskOrder::new(request("rtl", &[3], TaskParams::default()), &fl)
            .unwrap_or_else(|e| panic!("{e}")),
    );
    let s = settle(&rtl.ops[0], 60).await;
    assert_eq!(states(&s), [Queued, Starting, Acked, Active, Done], "{s:?}");
    assert_eq!(s.detail, "home");
}

/// A platform that cannot stop or land where it is (an airliner: the fleet manifest's
/// `land_now = "hold"`) answers a land_now with its hold, not its landing: the branch comes
/// before the kind's own way down, so the fake copter shows it (a fake plane is not here): with
/// the key it holds in BRAKE, without it it lands in LAND.
#[tokio::test(start_paused = true)]
async fn a_land_now_is_a_hold_for_a_platform_that_holds_instead() {
    let identity = |v: serde_json::Value| Some(Arc::new(crate::vehicle::Identity::from_manifest(v.as_object().expect("object"))));
    let tm = TaskManager::default();
    let holds = spawn_fake(5, Firmware::Copter, LAT, LON, quick());
    holds.write(|v| v.identity = identity(serde_json::json!({ "platform": "airliner", "land_now": "hold" })));
    let lands = spawn_fake(6, Firmware::Copter, LAT, LON, quick());
    lands.write(|v| v.identity = identity(serde_json::json!({ "platform": "delivery_drone" })));
    sleep(Duration::from_millis(500)).await;
    let fl = fleet(&[&holds, &lands]);
    let order = tm.dispatch_unchecked(
        TaskOrder::new(request("land", &[5], TaskParams::default()), &fl).unwrap_or_else(|e| panic!("{e}")),
    );
    let s = settle(&order.ops[0], 60).await;
    assert_eq!((states(&s), s.detail.as_str()), (vec![Queued, Starting, Acked, Done], "holding"), "{s:?}");
    assert_eq!(holds.read(|v| v.mode.clone()).as_deref(), Some("BRAKE"));
    let order = tm.dispatch_unchecked(
        TaskOrder::new(request("land", &[6], TaskParams::default()), &fl).unwrap_or_else(|e| panic!("{e}")),
    );
    let s = settle(&order.ops[0], 60).await;
    assert_ne!(s.detail, "holding", "{s:?}");
    assert_eq!(lands.read(|v| v.mode.clone()).as_deref(), Some("LAND"));
}

#[tokio::test(start_paused = true)]
async fn leaving_the_task_fails_the_op_with_the_autopilots_words() {
    let q = Quirks {
        bail_after: Some((2.0, "RTL", "Failsafe: battery")),
        ..quick()
    };
    let copter = spawn_fake(5, Firmware::Copter, LAT, LON, q);
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let params = TaskParams {
        center: Some([LON + 0.05, LAT]),
        radius: Some(300.0),
        ..TaskParams::default()
    };
    let t = tm.dispatch_unchecked(
        TaskOrder::new(request("orbit", &[5], params), &fleet(&[&copter]))
            .unwrap_or_else(|e| panic!("{e}")),
    );
    let s = settle(&t.ops[0], 120).await;
    assert_eq!(states(&s), [Queued, Sent, Starting, Acked, Active, Failed], "{s:?}");
    assert_eq!(
        s.detail,
        "vehicle left the task, now in RTL: Failsafe: battery"
    );
}

#[tokio::test(start_paused = true)]
async fn a_stuck_vehicle_says_not_moving() {
    let boat = spawn_fake(
        6,
        Firmware::Rover,
        LAT,
        LON,
        Quirks {
            speed: 0.0,
            ..Quirks::default()
        },
    );
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let route = vec![[LON + 0.01, LAT], [LON + 0.01, LAT + 0.01]];
    let t = tm.dispatch_unchecked(
        TaskOrder::new(
            request(
                "patrol",
                &[6],
                TaskParams {
                    route: Some(route),
                    ..TaskParams::default()
                },
            ),
            &fleet(&[&boat]),
        )
        .unwrap_or_else(|e| panic!("{e}")),
    );
    sleep(Duration::from_secs(20)).await;
    let s = t.ops[0].snapshot();
    assert_eq!(s.state, Active, "{s:?}");
    assert!(s.detail.starts_with("NOT MOVING for 1"), "{}", s.detail);
    assert!(
        s.detail.ends_with("(aground or stuck?) · waypoint 1/2"),
        "{}",
        s.detail
    );
}

#[tokio::test(start_paused = true)]
async fn a_new_task_supersedes_the_running_one() {
    let boat = spawn_fake(7, Firmware::Rover, LAT, LON, quick());
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let fl = fleet(&[&boat]);
    let route = vec![[LON + 0.05, LAT], [LON + 0.05, LAT + 0.05]];
    let first = tm.dispatch_unchecked(
        TaskOrder::new(
            request(
                "patrol",
                &[7],
                TaskParams {
                    route: Some(route),
                    ..TaskParams::default()
                },
            ),
            &fl,
        )
        .unwrap_or_else(|e| panic!("{e}")),
    );
    sleep(Duration::from_secs(10)).await;
    assert_eq!(first.ops[0].state(), Active);
    let second = tm.dispatch_unchecked(
        TaskOrder::new(request("hold", &[7], TaskParams::default()), &fl)
            .unwrap_or_else(|e| panic!("{e}")),
    );
    let s2 = settle(&second.ops[0], 60).await;
    let s1 = first.ops[0].snapshot();
    assert_eq!(
        (s1.state, s1.detail.as_str()),
        (Superseded, "replaced by hold #2")
    );
    assert_eq!(s2.state, Done);
    // the superseded op's executor is gone: its record never changes again
    sleep(Duration::from_secs(30)).await;
    assert_eq!(first.ops[0].snapshot().history.len(), s1.history.len());
    let ids: Vec<u64> = tm.snapshot().iter().map(|t| t.id).collect();
    assert_eq!(ids, [2, 1]);
}

#[tokio::test(start_paused = true)]
async fn no_ack_fails_after_retries() {
    let boat = spawn_fake(
        10,
        Firmware::Rover,
        LAT,
        LON,
        Quirks {
            ignore_mode: true,
            ..quick()
        },
    );
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let t = tm.dispatch_unchecked(
        TaskOrder::new(
            request("hold", &[10], TaskParams::default()),
            &fleet(&[&boat]),
        )
        .unwrap_or_else(|e| panic!("{e}")),
    );
    sleep(Duration::from_secs(3)).await;
    assert_eq!(t.ops[0].snapshot().detail, "commanding LOITER"); // still trying
    let s = settle(&t.ops[0], 60).await;
    assert_eq!(
        (s.state, s.detail.as_str()),
        (Failed, "no ACK for MAV_CMD_DO_SET_MODE after 5 tries")
    );
}

#[tokio::test(start_paused = true)]
async fn orders_are_checked_before_dispatch() {
    let boat = spawn_fake(13, Firmware::Rover, LAT, LON, quick());
    let fl = fleet(&[&boat]);
    let err = |r| TaskOrder::new(r, &fl).err().map(|e| e.to_string());
    let p = TaskParams::default;
    assert_eq!(
        err(request("hold", &[13, 99, 98], p())),
        Some("unknown vehicles [99, 98]".into())
    );
    assert!(matches!(
        TaskOrder::new(request("hold", &[99], p()), &fl),
        Err(OrderError::UnknownVehicles(_))
    ));
    assert_eq!(
        err(request("hold", &[], p())),
        Some("select at least one vehicle".into())
    );
    assert_eq!(
        err(request("dance", &[13], p())),
        Some("unknown task dance".into())
    );
    assert_eq!(
        err(request("orbit", &[13], p())),
        Some("orbit needs center [lon, lat]".into())
    );
    let one = TaskParams {
        route: Some(vec![[LON, LAT]]),
        ..p()
    };
    assert_eq!(
        err(request("patrol", &[13], one)),
        Some("patrol needs a route of at least 2 points".into())
    );
    assert!(TaskOrder::new(request("rtl", &[13], p()), &fl).is_ok());
}

#[test]
fn request_json_matches_the_console() {
    let r: TaskRequest = serde_json::from_str(
        r#"{"task":"orbit","uids":[3,251],"center":[-122.45,37.8],"radius":250}"#,
    )
    .unwrap_or_else(|e| panic!("{e}"));
    assert_eq!(r.uids, [3, 251]);
    assert_eq!(r.params.radius, Some(250.0));
    // params echo back with only what was given, floats as floats
    assert_eq!(
        serde_json::to_string(&r.params).ok().as_deref(),
        Some(r#"{"center":[-122.45,37.8],"radius":250.0}"#)
    );
}

fn patrol(uid: Uid, cell: &Arc<VehicleCell>, route: Vec<LngLat>) -> TaskOrder {
    TaskOrder::new(
        request(
            "patrol",
            &[uid],
            TaskParams {
                route: Some(route),
                ..TaskParams::default()
            },
        ),
        &fleet(&[cell]),
    )
    .unwrap_or_else(|e| panic!("{e}"))
}

#[tokio::test(start_paused = true)]
async fn a_lost_final_ack_is_settled_by_asking_the_vehicle() {
    let boat = spawn_fake(
        22,
        Firmware::Rover,
        LAT,
        LON,
        Quirks {
            delay: Duration::from_millis(300),
            lose_final_ack: true,
            ..quick()
        },
    );
    boat.set_link_rtt(0.6, 0.05);
    sleep(Duration::from_secs(1)).await;
    let tm = TaskManager::default();
    let t = tm.dispatch_unchecked(patrol(
        22,
        &boat,
        vec![[LON + 0.002, LAT], [LON + 0.002, LAT + 0.002]],
    ));
    let s = settle(&t.ops[0], 300).await;
    // the resent last item met MAV_MISSION_ERROR (no longer receiving), which used to fail
    // the op; asking for the count and the last item showed the mission had arrived
    assert_eq!(states(&s), [Queued, Sent, Starting, Acked, Active, Done], "{s:?}");
}

#[tokio::test(start_paused = true)]
async fn commands_wait_for_a_slow_ack() {
    // GEO plus queueing: 1.2 s each way. A 1 s wait would resend every command and give up
    // after five tries in 5 s; the link's timeout waits for the answer.
    let boat = spawn_fake(
        23,
        Firmware::Rover,
        LAT,
        LON,
        Quirks {
            delay: Duration::from_millis(1200),
            ..quick()
        },
    );
    boat.set_link_rtt(2.4, 0.2);
    sleep(Duration::from_secs(3)).await;
    let tm = TaskManager::default();
    let t = tm.dispatch_unchecked(
        TaskOrder::new(
            request("hold", &[23], TaskParams::default()),
            &fleet(&[&boat]),
        )
        .unwrap_or_else(|e| panic!("{e}")),
    );
    let s = settle(&t.ops[0], 60).await;
    assert_eq!(states(&s), [Queued, Starting, Acked, Done], "{s:?}");
    assert_eq!(
        boat.link_timing().ack_timeout(0),
        Duration::from_millis(3450)
    );
}

// ---- exactly once (rules 5, murmur-5p4) ------------------------------------------------------

fn watched(uid: Uid, fw: Firmware, q: Quirks) -> (Arc<VehicleCell>, Watch) {
    let (q, w) = q.watched();
    (spawn_fake(uid, fw, LAT, LON, q), w)
}

fn short_patrol() -> Vec<LngLat> {
    vec![[LON + 0.002, LAT], [LON + 0.002, LAT + 0.002]]
}

#[tokio::test(start_paused = true)]
async fn a_lost_mission_ack_and_lost_command_acks_execute_once() {
    // the final MISSION_ACK lost, and the first ACK of the mode change: the mission is
    // confirmed by asking the vehicle, the mode by its heartbeat; nothing is sent twice
    let (boat, w) = watched(
        30,
        Firmware::Rover,
        Quirks {
            lose_final_ack: true,
            lose_ack: Some(apm::MavCmd::MAV_CMD_DO_SET_MODE),
            ..quick()
        },
    );
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let t = tm.dispatch_unchecked(patrol(30, &boat, short_patrol()));
    let s = settle(&t.ops[0], 300).await;
    assert_eq!(states(&s), [Queued, Sent, Starting, Acked, Active, Done], "{s:?}");
    assert_eq!(w.count("MISSION_COUNT"), 1, "uploaded once");
    assert_eq!(w.count("mission accepted"), 1);
    assert_eq!(w.count("MAV_CMD_DO_SET_MODE"), 1, "the mode change sent once");
    assert_eq!(w.count("MAV_CMD_DO_SET_MISSION_CURRENT"), 1);
    // the lost ACK of the start: confirmed by the vehicle's MISSION_CURRENT, not resent
    let (boat, w) = watched(
        31,
        Firmware::Rover,
        Quirks {
            lose_ack: Some(apm::MavCmd::MAV_CMD_DO_SET_MISSION_CURRENT),
            ..quick()
        },
    );
    sleep(Duration::from_millis(500)).await;
    let t = tm.dispatch_unchecked(patrol(31, &boat, short_patrol()));
    let s = settle(&t.ops[0], 300).await;
    assert_eq!(s.state, Done, "{s:?}");
    assert_eq!(w.count("MAV_CMD_DO_SET_MISSION_CURRENT"), 1, "started once");
    assert_eq!(w.count("MISSION_COUNT"), 1);
}

/// An order that goes back to the queue after a lost link, delivered again (the decision
/// layer re-checked it): asking the vehicle what it holds first.
fn redelivered(uid: Uid, cell: &Arc<VehicleCell>, route: Vec<LngLat>) -> TaskOrder {
    let mut o = patrol(uid, cell, route);
    o.requeue = true;
    o.resume.insert(uid, Resume::Verify);
    o
}

#[tokio::test(start_paused = true)]
async fn a_link_lost_after_the_upload_requeues_and_the_next_delivery_only_starts_it() {
    // the link drops the moment the vehicle has the whole mission, before its ACK: the op
    // ends `requeued` (never started); delivered again once the link is back, it asks the
    // vehicle what it holds and only starts it
    let (boat, w) = watched(
        32,
        Firmware::Rover,
        Quirks {
            cut_after_upload: true,
            ..quick()
        },
    );
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let mut order = patrol(32, &boat, short_patrol());
    order.requeue = true;
    let t = tm.dispatch_unchecked(order);
    let s = settle(&t.ops[0], 120).await;
    assert_eq!(s.state, Requeued, "{s:?}");
    assert!(s.detail.starts_with("link lost") && s.detail.contains("back to the queue"), "{}", s.detail);
    assert_eq!(w.count("MAV_CMD_DO_SET_MISSION_CURRENT"), 0, "never started");
    w.set_cut(false);
    sleep(Duration::from_secs(2)).await;
    let t2 = tm.dispatch_unchecked(redelivered(32, &boat, short_patrol()));
    let s = settle(&t2.ops[0], 300).await;
    assert_eq!(s.state, Done, "{s:?}");
    assert_eq!(w.count("MISSION_COUNT"), 1, "not uploaded again: it held the mission");
    assert_eq!(w.count("mission accepted"), 1);
    assert_eq!(w.count("MAV_CMD_DO_SET_MISSION_CURRENT"), 1, "started once");
}

#[tokio::test(start_paused = true)]
async fn a_link_lost_before_anything_got_through_requeues_and_the_next_delivery_uploads() {
    let (boat, w) = watched(33, Firmware::Rover, quick());
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let mut order = patrol(33, &boat, short_patrol());
    order.requeue = true;
    w.set_cut(true);
    let t = tm.dispatch_unchecked(order);
    let s = settle(&t.ops[0], 120).await;
    assert_eq!(s.state, Requeued, "{s:?}");
    assert_eq!(w.count("MISSION_COUNT"), 0);
    w.set_cut(false);
    sleep(Duration::from_secs(2)).await;
    let t2 = tm.dispatch_unchecked(redelivered(33, &boat, short_patrol()));
    let s = settle(&t2.ops[0], 300).await;
    assert_eq!(s.state, Done, "{s:?}");
    assert_eq!(w.count("mission accepted"), 1);
    assert_eq!(w.count("MAV_CMD_DO_SET_MISSION_CURRENT"), 1);
}

#[tokio::test(start_paused = true)]
async fn a_partial_upload_over_another_mission_is_not_taken_for_ours() {
    // the vehicle runs patrol A; patrol B (as many items) is cut after two of its items: as
    // ArduPilot does, it now holds B's first items over A's last ones, and flies them (it
    // was in AUTO: the upload was B's start). B may be running, so the op ends unconfirmed;
    // delivered again only to confirm it, the op finds the mixed mission is not B and sends
    // nothing (a human decides); approved again (asking first), B is uploaded whole.
    let (boat, w) = watched(
        34,
        Firmware::Rover,
        Quirks {
            cut_mid_upload: Some((2, 2)),
            ..quick()
        },
    );
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let route_a = vec![[LON + 0.01, LAT], [LON + 0.01, LAT + 0.01]];
    let route_b = vec![[LON - 0.01, LAT], [LON - 0.01, LAT - 0.01]];
    let t = tm.dispatch_unchecked(patrol(34, &boat, route_a));
    for _ in 0..300 {
        if t.ops[0].state() == Active {
            break;
        }
        sleep(Duration::from_millis(100)).await;
    }
    assert_eq!(t.ops[0].state(), Active);
    let mut b = patrol(34, &boat, route_b.clone());
    b.requeue = true;
    let t2 = tm.dispatch_unchecked(b);
    let s = settle(&t2.ops[0], 120).await;
    assert_eq!(s.state, Unconfirmed, "{s:?}");
    assert!(s.detail.contains("after its start went out"), "{}", s.detail);
    assert_eq!(w.count("MISSION_COUNT"), 2);
    w.set_cut(false);
    sleep(Duration::from_secs(10)).await;
    let mut confirm = patrol(34, &boat, route_b.clone());
    confirm.requeue = true;
    confirm.resume.insert(34, Resume::Confirm);
    let tc = tm.dispatch_unchecked(confirm);
    let s = settle(&tc.ops[0], 120).await;
    assert_eq!(s.state, Unconfirmed, "{s:?}");
    assert!(s.detail.contains("does not run it now"), "{}", s.detail);
    assert_eq!(w.count("MISSION_COUNT"), 2, "nothing sent: a human decides");
    let t3 = tm.dispatch_unchecked(redelivered(34, &boat, route_b));
    for _ in 0..600 {
        if matches!(t3.ops[0].state(), Active | Done | Failed) {
            break;
        }
        sleep(Duration::from_millis(100)).await;
    }
    let s = t3.ops[0].snapshot();
    assert!(matches!(s.state, Active | Done), "{s:?}");
    assert_eq!(w.count("MISSION_COUNT"), 3, "B uploaded whole: the mixed mission is not B");
}

#[tokio::test(start_paused = true)]
async fn without_a_queue_a_lost_link_fails_the_op_and_an_adopted_order_waits_its_patience() {
    // no queue (before rules 5, a kind the policy never queues): failed at once, as before
    let (boat, w) = watched(35, Firmware::Rover, quick());
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    w.set_cut(true);
    let t = tm.dispatch_unchecked(patrol(35, &boat, short_patrol()));
    let s = settle(&t.ops[0], 120).await;
    assert_eq!(s.state, Failed, "{s:?}");
    assert!(s.detail.starts_with("link lost"), "{}", s.detail);
    // an order the vehicle had started (after a bridge restart): its link is waited for, at
    // most the op's patience, and then the op fails; nothing is sent
    let (boat, w) = watched(36, Firmware::Rover, quick());
    sleep(Duration::from_millis(500)).await;
    w.set_cut(true);
    let mut adopt = patrol(36, &boat, short_patrol());
    adopt.requeue = true;
    adopt.patience = Duration::from_secs(40);
    adopt.resume.insert(36, Resume::Adopt);
    let t = tm.dispatch_unchecked(adopt);
    let s = settle(&t.ops[0], 300).await;
    assert_eq!(s.state, Failed, "{s:?}");
    assert!(s.detail.starts_with("link lost") && s.detail.ends_with("not back within 40 s"), "{}", s.detail);
    assert_eq!(w.count("MISSION_COUNT"), 0);
}

#[tokio::test(start_paused = true)]
async fn a_mission_at_another_altitude_is_not_ours() {
    // review T4: b flies patrol R in slot 1 of a two-vehicle order (5 m above slot 0); R for
    // b alone (slot 0) is delivered asking first (as after a lost link): the mission b runs
    // differs in altitude, so it is not ours, and the new one is uploaded
    let (a, _wa) = watched(80, Firmware::Copter, quick());
    let (b, wb) = watched(81, Firmware::Copter, quick());
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let route = vec![[LON + 0.01, LAT], [LON + 0.01, LAT + 0.01], [LON, LAT + 0.01]];
    let both = TaskOrder::new(
        request("patrol", &[80, 81], TaskParams { route: Some(route.clone()), ..TaskParams::default() }),
        &fleet(&[&a, &b]),
    )
    .unwrap_or_else(|e| panic!("{e}"));
    let t = tm.dispatch_unchecked(both);
    for _ in 0..600 {
        if t.ops[1].state() == Active {
            break;
        }
        sleep(Duration::from_millis(100)).await;
    }
    assert_eq!(t.ops[1].state(), Active, "{:?}", t.ops[1].snapshot());
    assert_eq!(wb.count("MISSION_COUNT"), 1);
    let t2 = tm.dispatch_unchecked(redelivered(81, &b, route));
    for _ in 0..600 {
        if matches!(t2.ops[0].state(), Active | Done | Failed) {
            break;
        }
        sleep(Duration::from_millis(100)).await;
    }
    let s = t2.ops[0].snapshot();
    assert!(matches!(s.state, Active | Done), "{s:?}");
    assert_eq!(wb.count("MISSION_COUNT"), 2, "the other altitude is not ours: uploaded");
}

#[tokio::test(start_paused = true)]
async fn a_copter_its_hold_left_in_brake_arms_in_guided() {
    // ArduCopter does not arm in BRAKE (its hold) or LAND: the op switches to GUIDED to arm
    let (copter, w) = watched(
        39,
        Firmware::Copter,
        Quirks {
            start_mode: Some("BRAKE"),
            ..quick()
        },
    );
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let t = tm.dispatch_unchecked(patrol(39, &copter, short_patrol()));
    let s = settle(&t.ops[0], 300).await;
    assert_eq!(s.state, Done, "{s:?}");
    assert_eq!(w.count("MAV_CMD_COMPONENT_ARM_DISARM"), 2, "refused in BRAKE, then armed");
    assert_eq!(w.count("MAV_CMD_DO_SET_MODE"), 2, "GUIDED to arm, then AUTO");
}

#[tokio::test(start_paused = true)]
async fn a_command_in_progress_is_never_sent_twice() {
    // the vehicle answers MAV_RESULT_IN_PROGRESS and never finishes: the command is not sent
    // again, and the op fails saying so (the mode change does not retry it either)
    let (boat, w) = watched(
        40,
        Firmware::Rover,
        Quirks {
            stuck_in_progress: Some(apm::MavCmd::MAV_CMD_DO_SET_MODE),
            ..quick()
        },
    );
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let t = tm.dispatch_unchecked(
        TaskOrder::new(request("hold", &[40], TaskParams::default()), &fleet(&[&boat]))
            .unwrap_or_else(|e| panic!("{e}")),
    );
    let s = settle(&t.ops[0], 300).await;
    assert_eq!(s.state, Failed, "{s:?}");
    assert!(s.detail.contains("in progress, never finished"), "{}", s.detail);
    assert_eq!(w.count("MAV_CMD_DO_SET_MODE"), 1, "sent once");
}

#[tokio::test(start_paused = true)]
async fn a_reboot_mid_task_ends_the_op_and_the_order_is_not_resent() {
    let (copter, w) = watched(36, Firmware::Copter, quick());
    sleep(Duration::from_secs(2)).await;
    let tm = TaskManager::default();
    let center = [LON + 0.02, LAT];
    let order = TaskOrder::new(
        request(
            "orbit",
            &[36],
            TaskParams {
                center: Some(center),
                radius: Some(200.0),
                ..TaskParams::default()
            },
        ),
        &fleet(&[&copter]),
    )
    .unwrap_or_else(|e| panic!("{e}"));
    let t = tm.dispatch_unchecked(order);
    for _ in 0..200 {
        if t.ops[0].state() == Active {
            break;
        }
        sleep(Duration::from_millis(100)).await;
    }
    assert_eq!(t.ops[0].state(), Active);
    w.reboot.store(true, std::sync::atomic::Ordering::SeqCst);
    let s = settle(&t.ops[0], 60).await;
    assert_eq!(s.state, Failed, "{s:?}");
    assert!(s.detail.contains("rebooted"), "{}", s.detail);
    assert_eq!(copter.read(|v| v.boot_epoch), 1);
    assert_eq!(copter.read(|v| v.reboots.len()), 1);
    sleep(Duration::from_secs(10)).await;
    assert_eq!(w.count("MISSION_COUNT"), 1, "not sent again");
    assert_eq!(w.count("MAV_CMD_DO_SET_MISSION_CURRENT"), 1);
}

#[tokio::test(start_paused = true)]
async fn after_a_restart_an_order_the_vehicle_runs_is_followed_not_resent() {
    let (boat, w) = watched(37, Firmware::Rover, quick());
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let route = vec![[LON + 0.01, LAT], [LON + 0.01, LAT + 0.01]];
    let t = tm.dispatch_unchecked(patrol(37, &boat, route.clone()));
    for _ in 0..200 {
        if t.ops[0].state() == Active {
            break;
        }
        sleep(Duration::from_millis(100)).await;
    }
    assert_eq!(t.ops[0].state(), Active);
    // the bridge restarted: a new op for the same order, knowing the vehicle had started it
    let mut again = patrol(37, &boat, route.clone());
    again.resume.insert(37, Resume::Adopt);
    let t2 = tm.dispatch_unchecked(again);
    for _ in 0..300 {
        if t2.ops[0].state() == Active {
            break;
        }
        sleep(Duration::from_millis(100)).await;
    }
    let s = t2.ops[0].snapshot();
    assert_eq!(s.state, Active, "{s:?}");
    assert_eq!(
        s.history.iter().map(|h| h.state).collect::<Vec<_>>(),
        [Queued, Acked, Active],
        "{s:?}"
    );
    assert_eq!(w.count("MISSION_COUNT"), 1, "followed, not uploaded again");
    assert_eq!(w.count("MAV_CMD_DO_SET_MISSION_CURRENT"), 1, "not restarted");
    // the vehicle left it (a hold took it out of AUTO): an adopted order ends, not resent
    let mut third = patrol(37, &boat, route.clone());
    third.resume.insert(37, Resume::Adopt);
    let hold = tm.dispatch_unchecked(
        TaskOrder::new(request("hold", &[37], TaskParams::default()), &fleet(&[&boat]))
            .unwrap_or_else(|e| panic!("{e}")),
    );
    settle(&hold.ops[0], 60).await;
    let t3 = tm.dispatch_unchecked(third);
    let s = settle(&t3.ops[0], 120).await;
    assert_eq!(s.state, Failed, "{s:?}");
    assert!(s.detail.starts_with("after the bridge restart the vehicle no longer runs it"), "{}", s.detail);
    assert_eq!(w.count("MISSION_COUNT"), 1);
    // held but not started (delivered before the restart, the start never sent): only the
    // start goes
    let mut fourth = patrol(37, &boat, route);
    fourth.resume.insert(37, Resume::Verify);
    let t4 = tm.dispatch_unchecked(fourth);
    let s = settle(&t4.ops[0], 1200).await;
    assert_eq!(s.state, Done, "{s:?}");
    assert_eq!(w.count("MISSION_COUNT"), 1, "it held the mission: not uploaded again");
    assert_eq!(w.count("MAV_CMD_DO_SET_MISSION_CURRENT"), 2, "started (once more, it was not running)");
}

#[tokio::test(start_paused = true)]
async fn a_vehicle_its_failsafe_sent_home_is_held_then_armed() {
    // an outage: the boat's lost-link failsafe put it in RTL, where ArduRover won't arm; the
    // order delivered after the outage switches it to its hold mode, arms, and goes
    let (boat, w) = watched(
        38,
        Firmware::Rover,
        Quirks {
            start_mode: Some("RTL"),
            ..quick()
        },
    );
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let t = tm.dispatch_unchecked(patrol(38, &boat, short_patrol()));
    let s = settle(&t.ops[0], 300).await;
    assert_eq!(s.state, Done, "{s:?}");
    assert_eq!(w.count("MAV_CMD_COMPONENT_ARM_DISARM"), 2, "refused in RTL, then armed");
    assert_eq!(w.count("MISSION_COUNT"), 1);
}

#[tokio::test(start_paused = true)]
async fn an_arm_refused_for_good_fails_the_op_saying_why() {
    // a landed Puma, hand-launched, refuses every arm (its stand-in's words): the order tries
    // for its patience, then fails with them, and the inbox's alert carries them
    let why = "Arm: landed, no crew for a hand launch";
    let (boat, w) = watched(
        39,
        Firmware::Rover,
        Quirks {
            refuse_arm: Some(why),
            ..quick()
        },
    );
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let t = tm.dispatch_unchecked(patrol(39, &boat, short_patrol()));
    let s = settle(&t.ops[0], 120).await;
    assert_eq!(s.state, Failed, "{s:?}");
    assert_eq!(
        s.detail,
        format!("MAV_CMD_COMPONENT_ARM_DISARM rejected: MAV_RESULT_FAILED ({why})")
    );
    let tries = w.count("MAV_CMD_COMPONENT_ARM_DISARM");
    assert!(
        (10..=20).contains(&tries),
        "retried for its patience: {tries}"
    );
    let a = crate::decision::alerts::alerts(
        std::slice::from_ref(&boat),
        std::slice::from_ref(&s),
        clock::wall(),
    );
    assert_eq!(a.len(), 1, "{a:?}");
    assert_eq!(
        (a[0].kind, a[0].detail.as_str()),
        ("task_failed", s.detail.as_str())
    );
}

#[tokio::test(start_paused = true)]
async fn an_arm_acked_but_never_seen_armed_on_a_lost_link_goes_back_to_the_queue() {
    // found live: the link went the moment the arm command was acknowledged, before a
    // heartbeat said armed: a lost link (the order goes back to the queue), not a refusal
    let (copter, w) = watched(
        41,
        Firmware::Copter,
        Quirks {
            cut_after_arm: true,
            ..quick()
        },
    );
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let mut order = patrol(41, &copter, short_patrol());
    order.requeue = true;
    let t = tm.dispatch_unchecked(order);
    let s = settle(&t.ops[0], 120).await;
    assert_eq!(s.state, Requeued, "{s:?}");
    assert!(s.detail.contains("armed heartbeat"), "{}", s.detail);
    assert_eq!(w.count("MAV_CMD_DO_SET_MODE"), 0, "the start never went out");
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn a_start_waiting_for_its_write_ahead_does_not_stall_other_vehicles() {
    // review of 1a3cadb, finding 2: a start's write-ahead waits for the decision lock. With
    // that lock held for seconds and as many starts waiting as the runtime has workers, an
    // idle vehicle's receive loop must keep running (its heard time fresh past a 1 Hz link's
    // 3 s lost-link threshold, or it would be judged lost)
    let a = spawn_fake(91, Firmware::Rover, LAT, LON, quick());
    let b = spawn_fake(92, Firmware::Rover, LAT, LON + 0.001, quick());
    let idle = spawn_fake(93, Firmware::Rover, LAT, LON + 0.002, quick());
    sleep(Duration::from_millis(800)).await;
    // the decision lock, held 4 s by another thread
    let gate = Arc::new(Mutex::new(()));
    let (held_tx, held_rx) = std::sync::mpsc::channel();
    let g = gate.clone();
    let holder = std::thread::spawn(move || {
        let _held = g.lock();
        let _ = held_tx.send(());
        std::thread::sleep(Duration::from_secs(4));
    });
    let _ = held_rx.recv();
    let hook: WriteAhead = {
        let g = gate.clone();
        Arc::new(move |_op: &OpCell, _detail: &str| {
            let _logged = g.lock().map_err(|e| e.to_string())?;
            Ok(())
        })
    };
    let tm = TaskManager::default();
    let fl = fleet(&[&a, &b, &idle]);
    for uid in [91, 92] {
        let mut order = TaskOrder::new(request("hold", &[uid], TaskParams::default()), &fl)
            .unwrap_or_else(|e| panic!("{e}"));
        order.ahead = Some(hook.clone());
        tm.dispatch_unchecked(order);
    }
    // the idle vehicle's receive loop, watched from a plain thread (the runtime's workers are
    // what may stall)
    let watched = idle.clone();
    let watcher = std::thread::spawn(move || {
        let mut worst = 0.0f64;
        let until = std::time::Instant::now() + Duration::from_millis(3800);
        while std::time::Instant::now() < until {
            if let Some(h) = watched.read(|v| v.heard_mono) {
                worst = worst.max(clock::mono() - h);
            }
            std::thread::sleep(Duration::from_millis(50));
        }
        worst
    });
    let worst = tokio::task::spawn_blocking(move || watcher.join().unwrap_or(f64::MAX))
        .await
        .unwrap_or(f64::MAX);
    let _ = holder.join();
    assert!(worst < 1.5, "the idle vehicle went unheard for {worst:.1} s while the starts waited");
}

/// The shipped catalog (`sim/platforms.toml`, the four delivery platforms) plus two test-local
/// platforms: `delivery_drone_long` (a drone with the endurance for a long route, so routing
/// tests do not trip the reserve) and `delivery_unrated`: a delivery drone with no endurance figure, so the reserves
/// check cannot be verified and policy routes its orders to a person. Written once per
/// process to the temp directory.
pub(crate) fn test_platforms() -> std::path::PathBuf {
    static FILE: std::sync::OnceLock<std::path::PathBuf> = std::sync::OnceLock::new();
    FILE.get_or_init(|| {
        let shipped = std::fs::read_to_string(std::path::PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../../sim/platforms.toml")).expect("platforms");
        let unrated = "\n[delivery_drone_long]\nname = \"Delivery drone, long endurance\"\ndomain = \"air\"\nsim = \"sitl\"\nvehicle = \"copter\"\nbehavior = \"copter\"\ncruise_mps = 12\nmax_mps = 18\nclimb_mps = 3\nturn_dps = 60\nendurance_h = 2.0\nlink = \"cellular\"\nbackup_link = \"los\"\n\n[delivery_unrated]\nname = \"Delivery drone, endurance not rated\"\ndomain = \"air\"\nsim = \"sitl\"\nvehicle = \"copter\"\nbehavior = \"copter\"\ncruise_mps = 12\nmax_mps = 18\nclimb_mps = 3\nturn_dps = 60\nlink = \"cellular\"\nbackup_link = \"los\"\n";
        let dir = std::env::temp_dir().join(format!("fleetmesh-bridge-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).expect("temp dir");
        let path = dir.join("platforms.toml");
        std::fs::write(&path, format!("{shipped}{unrated}")).expect("write platforms");
        path
    })
    .clone()
}

// ---- the drop-time look (docs/design/delivery-orders.md section 5.2) ------------------------

/// A delivery flown as the decision layer sends it: a transit to the zone that releases there,
/// with the drop-time look the decision layer gives (`clear` says what the look sees).
fn looked_delivery(uid: Uid, cell: &Arc<VehicleCell>, clear: Arc<AtomicBool>, wait: Duration) -> TaskOrder {
    let mut order = TaskOrder::new(
        request(
            "transit",
            &[uid],
            TaskParams {
                route: Some(vec![[LON + 0.003, LAT]]),
                action: Some("deliver".into()),
                release: Some("winch".into()),
                ..TaskParams::default()
            },
        ),
        &fleet(&[cell]),
    )
    .unwrap_or_else(|e| panic!("{e}"));
    order.look = Some(DropLook {
        look: Arc::new(move || if clear.load(Ordering::SeqCst) { Ok("clear".into()) } else { Err("occupied, 2 seen".into()) }),
        wait,
    });
    order
}

async fn until_detail(op: &OpCell, has: &str, limit_s: u64) -> OpSnapshot {
    for _ in 0..limit_s * 10 {
        if op.snapshot().detail.contains(has) || op.finished() {
            break;
        }
        sleep(Duration::from_millis(100)).await;
    }
    op.snapshot()
}

#[tokio::test(start_paused = true)]
async fn a_delivery_waits_over_a_drop_zone_that_is_not_clear_and_lets_go_once_it_is() {
    let (copter, w) = watched(41, Firmware::Copter, Quirks { speed: 20.0, ..Quirks::default() });
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let clear = Arc::new(AtomicBool::new(false));
    let t = tm.dispatch_unchecked(looked_delivery(41, &copter, clear.clone(), Duration::from_secs(120)));
    // over the zone, not clear: it waits there and says so; nothing is let go
    let s = until_detail(&t.ops[0], "not clear", 300).await;
    assert!(s.detail.contains("not clear (occupied, 2 seen)"), "{s:?}");
    assert!(!t.ops[0].finished(), "{s:?}");
    assert_eq!(w.count("MAV_CMD_DO_GRIPPER"), 0, "no release while the zone is not clear");
    sleep(Duration::from_secs(30)).await;
    assert!(!t.ops[0].finished(), "still waiting");
    assert!(copter.read(|v| v.airborne()), "hovering over the zone");
    // clear now: it lets go, once, by command
    clear.store(true, Ordering::SeqCst);
    let s = settle(&t.ops[0], 60).await;
    assert_eq!(s.state, Done, "{s:?}");
    assert_eq!(s.detail, "the parcel released");
    assert_eq!(w.count("MAV_CMD_DO_GRIPPER"), 1, "released by command after the look");
    assert_eq!(w.count("mission MAV_CMD_DO_GRIPPER"), 0, "no release item in the mission");
}

#[tokio::test(start_paused = true)]
async fn a_drop_zone_that_stays_not_clear_keeps_the_parcel_aboard_and_fails_the_delivery() {
    let (copter, w) = watched(42, Firmware::Copter, Quirks { speed: 20.0, ..Quirks::default() });
    sleep(Duration::from_millis(500)).await;
    let tm = TaskManager::default();
    let t = tm.dispatch_unchecked(looked_delivery(42, &copter, Arc::new(AtomicBool::new(false)), Duration::from_secs(20)));
    let s = settle(&t.ops[0], 400).await;
    assert_eq!(s.state, Failed, "{s:?}");
    assert!(s.detail.starts_with("drop zone not clear: occupied, 2 seen after waiting 20 s"), "{}", s.detail);
    assert_eq!(w.count("MAV_CMD_DO_GRIPPER"), 0, "the parcel was never let go");
}

#[tokio::test(start_paused = true)]
async fn a_car_stops_at_the_drop_zone_looks_and_lets_go_after_its_mission() {
    // a car's mission carries no release item: it drives to the zone, holds there, looks, and is
    // told to let go then (it used to wait at the zone for a release that only comes after)
    let (car, w) = watched(43, Firmware::Rover, Quirks { speed: 20.0, ..Quirks::default() });
    sleep(Duration::from_millis(500)).await;
    // the parcel aboard, its gripper closed, and the servo reported open once it is told to let go
    car.write(|v| v.payload_pwm = Some(1900));
    let (servo, seen) = (car.clone(), w.clone());
    tokio::spawn(async move {
        while seen.count("MAV_CMD_DO_GRIPPER") == 0 {
            sleep(Duration::from_millis(100)).await;
        }
        servo.write(|v| v.payload_pwm = Some(1000));
    });
    let tm = TaskManager::default();
    let mut order = looked_delivery(43, &car, Arc::new(AtomicBool::new(true)), Duration::from_secs(60));
    order.params.release = Some("slip".into());
    let t = tm.dispatch_unchecked(order);
    let s = settle(&t.ops[0], 400).await;
    assert_eq!(s.state, Done, "{s:?}");
    assert_eq!(s.detail, "the parcel released");
    assert_eq!(w.count("MAV_CMD_DO_GRIPPER"), 1, "released by command at the zone");
    assert_eq!(w.count("mission MAV_CMD_DO_GRIPPER"), 0, "no release item in the mission");
}
