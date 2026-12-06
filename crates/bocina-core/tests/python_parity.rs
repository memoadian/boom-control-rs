use std::time::{Duration, Instant};

use bocina_core::HistoryPoint;
use bocina_core::audio::{AudioActivity, SilenceTimer, pcm_peak};
use bocina_core::battery::{decode_charging_info, estimate_minutes_to_full};
use bocina_core::cpc::{Request, extract_frames};
use bocina_core::state::{Alerts, History};
use chrono::NaiveDateTime;
use serde::Deserialize;
use serde_json::{Value, json};

fn fixture() -> Value {
    serde_json::from_str(include_str!("../../../fixtures/logic/python-parity.json")).unwrap()
}

fn hex_bytes(hex: &str) -> Vec<u8> {
    let (pairs, remainder) = hex.as_bytes().as_chunks::<2>();
    assert!(remainder.is_empty(), "invalid hex fixture");
    pairs
        .iter()
        .map(|pair| u8::from_str_radix(std::str::from_utf8(pair).unwrap(), 16).unwrap())
        .collect()
}

#[test]
fn cpc_packets_and_incremental_decoder_match_python() {
    #[derive(Deserialize)]
    struct PacketCase {
        category: u8,
        operation: u8,
        sequence: u8,
        payload: String,
        frame: String,
    }
    let data = fixture();
    let packets: Vec<PacketCase> = serde_json::from_value(data["cpc"]["packets"].clone()).unwrap();
    for case in packets {
        let request = Request {
            category: case.category,
            operation: case.operation,
            sequence: case.sequence,
        };
        assert_eq!(
            request.encode(&hex_bytes(&case.payload)).unwrap(),
            hex_bytes(&case.frame)
        );
    }

    let mut buffer = Vec::new();
    for chunk in data["cpc"]["stream"].as_array().unwrap() {
        buffer.extend(hex_bytes(chunk["input"].as_str().unwrap()));
        let expected: Vec<_> = chunk["frames"]
            .as_array()
            .unwrap()
            .iter()
            .map(|frame| hex_bytes(frame.as_str().unwrap()))
            .collect();
        let frames = extract_frames(&mut buffer);
        assert_eq!(
            frames
                .iter()
                .map(|frame| frame.as_bytes())
                .collect::<Vec<_>>(),
            expected
        );
        assert_eq!(buffer, hex_bytes(chunk["pending"].as_str().unwrap()));
    }
}

#[test]
fn charging_states_and_estimates_match_python() {
    #[derive(Deserialize)]
    struct EstimateCase {
        samples: Vec<HistoryPoint>,
        percentage: u8,
        code: u8,
        minutes: Option<u32>,
    }
    let data = fixture();
    let charging = &data["charging"];
    for case in charging["decoded"].as_array().unwrap() {
        let state = decode_charging_info(&hex_bytes(case["payload"].as_str().unwrap())).unwrap();
        assert_eq!(json!(state), case["state"]);
    }
    let now = serde_json::from_value(charging["now"].clone()).unwrap();
    let cases: Vec<EstimateCase> = serde_json::from_value(charging["estimates"].clone()).unwrap();
    for (index, case) in cases.into_iter().enumerate() {
        let estimate = estimate_minutes_to_full(&case.samples, case.percentage, case.code, now);
        assert_eq!(estimate, case.minutes, "estimate case {index}");
    }
}

#[test]
fn history_and_alerts_preserve_python_data_and_decisions() {
    #[derive(Deserialize)]
    struct Change {
        point: HistoryPoint,
        saved: bool,
        notifications: Vec<(u8, String, String)>,
    }
    let mut history =
        History::from_jsonl(&include_bytes!("../../../fixtures/logic/legacy-history.jsonl")[..])
            .unwrap();
    let mut alerts: Alerts =
        serde_json::from_str(include_str!("../../../fixtures/logic/legacy-alerts.json")).unwrap();
    let data = fixture();
    let state = &data["state"];

    let cases: Vec<Change> = serde_json::from_value(state["changes"].clone()).unwrap();
    for case in cases {
        let alert = alerts.evaluate(&case.point);
        assert_eq!(
            alert
                .into_iter()
                .map(|alert| (alert.level, alert.title.to_owned(), alert.body))
                .collect::<Vec<_>>(),
            case.notifications,
            "notification on {}",
            case.point.timestamp
        );
        assert_eq!(history.record(case.point), case.saved);
        // Simulate loading the serialized state before the next battery read.
        alerts = serde_json::from_value(json!(alerts)).unwrap();
    }
    assert_eq!(json!(alerts), state["alerts"]);
    let mut jsonl = Vec::new();
    history.write_jsonl(&mut jsonl).unwrap();
    let points: Vec<Value> = std::str::from_utf8(&jsonl)
        .unwrap()
        .lines()
        .map(|line| serde_json::from_str(line).unwrap())
        .collect();
    assert_eq!(json!(points), state["history"]);
    let now: NaiveDateTime = serde_json::from_value(state["now"].clone()).unwrap();
    let roundtrip = History::from_jsonl(jsonl.as_slice()).unwrap();
    assert_eq!(
        json!(roundtrip.recent(now, 7, state["address"].as_str())),
        state["recent"]
    );
}

#[test]
fn pcm_and_idle_requests_match_python_at_the_time_boundaries() {
    #[derive(Deserialize)]
    struct Observation {
        seconds: f64,
        sound: Option<bool>,
        connected: bool,
        request_shutdown: bool,
    }
    let data = fixture();
    let audio = &data["audio"];
    let peak = pcm_peak(&hex_bytes(audio["pcm"].as_str().unwrap())).unwrap();
    assert_eq!(json!(peak), audio["peak"]);
    let observations: Vec<Observation> =
        serde_json::from_value(audio["observations"].clone()).unwrap();
    let start = Instant::now();
    let mut timer = SilenceTimer::new(start);
    for sample in observations {
        let activity = match sample.sound {
            Some(true) => AudioActivity::Audible,
            Some(false) => AudioActivity::Quiet,
            None => AudioActivity::Unknown,
        };
        let now = start + Duration::from_secs_f64(sample.seconds);
        assert_eq!(
            timer.observe(activity, sample.connected, now),
            sample.request_shutdown,
            "at {} seconds",
            sample.seconds
        );
    }
}
