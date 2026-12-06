use std::time::{Duration, Instant};

use bocina_core::PowerAction;
use bocina_core::audio::{
    AudioActivity, IDLE_TIMEOUT, OutputLevel, SilenceTimer, output_activity, pcm_peak,
};
use bocina_core::battery::{
    BatteryError, decode_battery_percentage, decode_charging_info, estimate_minutes_to_full,
};
use bocina_core::cpc::{EncodeError, Reply, Request, Sequence, extract_frames, feature_index};
use bocina_core::power::{DelayGuard, PowerOffBudget, PowerPriority, SessionEvent, SessionPower};

#[test]
fn matches_cpc_replies_by_category_operation_and_sequence() {
    let request = Request {
        category: 5,
        operation: 2,
        sequence: 3,
    };
    let mut bytes = request.encode(&[7]).unwrap();
    bytes[3] = 0xff;
    bytes[7..].fill(0);
    let parsed = extract_frames(&mut bytes);
    assert_eq!(request.reply(&parsed[0]), Some(Reply::Rejected(7)));
    let mut bytes = request.encode(&[4]).unwrap();
    let parsed = extract_frames(&mut bytes);
    assert_eq!(request.reply(&parsed[0]), Some(Reply::Payload(&[4])));
    for unrelated in [
        Request {
            category: 4,
            ..request
        },
        Request {
            operation: 1,
            ..request
        },
        Request {
            sequence: 2,
            ..request
        },
    ] {
        assert_eq!(unrelated.reply(&parsed[0]), None);
    }
}

#[test]
fn cpc_enforces_frame_limits_and_wraps_sequence() {
    let request = Request {
        category: 1,
        operation: 2,
        sequence: 3,
    };
    let mut max = request.encode(&[3; 4092]).unwrap();
    assert_eq!(extract_frames(&mut max)[0].as_bytes().len(), 4100);
    assert!(max.is_empty());
    assert_eq!(
        request.encode(&[0; 4093]),
        Err(EncodeError::PayloadTooLarge)
    );
    assert_eq!(
        Request {
            operation: 16,
            ..request
        }
        .encode(&[]),
        Err(EncodeError::OperationOrSequenceOutOfRange)
    );
    assert_eq!(feature_index(&[9, 0, 0]), Some(9));
    assert_eq!(feature_index(&[0, 0, 0]), None);
    assert_eq!(feature_index(&[9, 0]), None);
    let mut sequence = Sequence::default();
    assert_eq!(
        (0..16).map(|_| sequence.advance()).collect::<Vec<_>>(),
        (1..=15).chain([1]).collect::<Vec<_>>()
    );
}

#[test]
fn rejects_incomplete_or_impossible_battery_data() {
    assert_eq!(decode_battery_percentage(&[100]), Some(100));
    assert_eq!(decode_battery_percentage(&[101]), None);
    assert_eq!(decode_battery_percentage(&[12, 0]), None);
    assert!(matches!(
        decode_charging_info(&[10, 10]),
        Err(BatteryError::IncompleteReply)
    ));
    assert!(matches!(
        decode_charging_info(&[255, 10, 1]),
        Err(BatteryError::InvalidPercentage(255))
    ));

    let now = "2026-01-01T12:00:00".parse().unwrap();
    let future = serde_json::from_value(serde_json::json!({
        "timestamp": "2026-01-01T13:00:00", "percentage": 50,
        "address": "02:00:00:00:00:01", "name": "BOOM 4", "charging_code": 1
    }))
    .unwrap();
    assert_eq!(estimate_minutes_to_full([&future], 60, 1, now), None);
}

#[test]
fn idle_requires_known_audio_and_revalidates_before_shutdown() {
    assert_eq!(pcm_peak(&[0; 3]), None);
    assert_eq!(
        output_activity(
            true,
            [OutputLevel {
                muted: true,
                peak: Some(0.5)
            }]
        ),
        AudioActivity::Quiet
    );
    assert_eq!(
        output_activity(
            true,
            [OutputLevel {
                muted: false,
                peak: Some(0.0009)
            }]
        ),
        AudioActivity::Quiet
    );
    assert_eq!(
        output_activity(
            false,
            [OutputLevel {
                muted: true,
                peak: Some(0.5)
            }]
        ),
        AudioActivity::Unknown
    );
    assert_eq!(
        output_activity(
            true,
            [
                OutputLevel {
                    muted: false,
                    peak: None
                },
                OutputLevel {
                    muted: false,
                    peak: Some(0.002)
                },
            ]
        ),
        AudioActivity::Audible
    );
    let start = Instant::now();
    let mut timer = SilenceTimer::new(start);
    let idle = start + IDLE_TIMEOUT;
    assert!(timer.observe(AudioActivity::Quiet, true, idle));
    assert!(timer.can_power_off(idle + Duration::from_secs(4)));
    assert!(!timer.can_power_off(idle + Duration::from_secs(5)));
    assert!(!timer.observe(AudioActivity::Audible, true, idle + Duration::from_secs(6)));
    assert!(!timer.can_power_off(idle + Duration::from_secs(6)));
}

#[test]
fn session_power_deduplicates_by_reason_and_stops_once() {
    let start = Instant::now();
    let mut power = SessionPower::default();
    assert_eq!(power.request(SessionEvent::Locked, start), None);
    for event in [
        SessionEvent::Started,
        SessionEvent::Unlocked,
        SessionEvent::Resumed,
        SessionEvent::ShutdownCancelled,
    ] {
        assert_eq!(power.request(event, start).unwrap().action, PowerAction::On);
        assert_eq!(power.request(event, start), None);
    }
    assert_eq!(
        power
            .request(SessionEvent::AudioIdle, start)
            .unwrap()
            .action,
        PowerAction::Off
    );
    let suspend = power.request(SessionEvent::Suspending, start).unwrap();
    assert_eq!(suspend.release_guard, Some(DelayGuard::Sleep));
    let shutdown = power.request(SessionEvent::ShuttingDown, start).unwrap();
    assert_eq!(shutdown.release_guard, Some(DelayGuard::Shutdown));
    assert_eq!(power.request(SessionEvent::ShuttingDown, start), None);
    assert_eq!(
        power.request(SessionEvent::Stopping, start).unwrap().action,
        PowerAction::Off
    );
    assert_eq!(power.request(SessionEvent::Stopping, start), None);
    assert_eq!(
        power.request(SessionEvent::Unlocked, start + Duration::from_secs(10)),
        None
    );
}

#[test]
fn rapid_shutdown_cancellation_does_not_discard_the_next_shutdown() {
    let start = Instant::now();
    let mut power = SessionPower::default();
    assert!(power.request(SessionEvent::ShuttingDown, start).is_some());
    assert!(
        power
            .request(
                SessionEvent::ShutdownCancelled,
                start + Duration::from_secs(1)
            )
            .is_some()
    );
    assert!(
        power
            .request(SessionEvent::ShuttingDown, start + Duration::from_secs(2))
            .is_some()
    );
}

#[test]
fn power_invalidates_reads_and_shares_one_three_second_budget() {
    let mut priority = PowerPriority::default();
    let stale_read = priority.begin_read().unwrap();
    assert!(priority.is_current(stale_read));
    priority.queue_power();
    priority.queue_power();
    assert!(!priority.is_current(stale_read));
    assert!(priority.begin_read().is_none());
    priority.finish_power();
    assert!(priority.begin_read().is_none());
    priority.finish_power();
    assert!(!priority.is_current(stale_read));
    assert!(priority.is_current(priority.begin_read().unwrap()));

    let start = Instant::now();
    let budget = PowerOffBudget::new(start);
    assert_eq!(budget.remaining(start), Some(Duration::from_secs(3)));
    assert_eq!(
        budget.remaining(start + Duration::from_millis(2200)),
        Some(Duration::from_millis(800))
    );
    assert_eq!(budget.remaining(start + Duration::from_secs(3)), None);
}
