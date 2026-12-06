//! Output-level and idle decisions using only supplied samples and monotonic time.

use std::time::{Duration, Instant};

pub const IDLE_TIMEOUT: Duration = Duration::from_secs(900);
const RETRY_DELAY: Duration = Duration::from_secs(60);
const MAX_OBSERVATION_AGE: Duration = Duration::from_secs(5);
const SILENCE_THRESHOLD: f32 = 0.001;

/// Peak amplitude of little-endian float32 PCM, ignoring non-finite samples.
/// A partial sample must be completed by the caller before it can be measured.
pub fn pcm_peak(bytes: &[u8]) -> Option<f32> {
    let (samples, remainder) = bytes.as_chunks::<4>();
    if !remainder.is_empty() {
        return None;
    }
    Some(
        samples
            .iter()
            .copied()
            .map(f32::from_le_bytes)
            .filter(|value| value.is_finite())
            .map(f32::abs)
            .fold(0.0, f32::max),
    )
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum AudioActivity {
    Audible,
    Quiet,
    Unknown,
}

pub struct OutputLevel {
    pub muted: bool,
    pub peak: Option<f32>,
}

pub fn output_activity(
    snapshot_ok: bool,
    outputs: impl IntoIterator<Item = OutputLevel>,
) -> AudioActivity {
    let mut activity = if snapshot_ok {
        AudioActivity::Quiet
    } else {
        AudioActivity::Unknown
    };
    for output in outputs {
        match output.peak {
            Some(peak) if peak.is_finite() => {
                if !output.muted && peak >= SILENCE_THRESHOLD {
                    return AudioActivity::Audible;
                }
            }
            _ => activity = AudioActivity::Unknown,
        }
    }
    activity
}

pub struct SilenceTimer {
    last_sound: Instant,
    last_request: Option<Instant>,
    last_quiet_observation: Option<Instant>,
}

impl SilenceTimer {
    pub fn new(now: Instant) -> Self {
        Self {
            last_sound: now,
            last_request: None,
            last_quiet_observation: None,
        }
    }

    /// Return true when a new shutdown request is due. Report read failures as
    /// `Unknown` and recheck any queued request before executing it.
    pub fn observe(&mut self, activity: AudioActivity, connected: bool, now: Instant) -> bool {
        if !connected || activity != AudioActivity::Quiet {
            self.last_sound = now;
            self.last_request = None;
            self.last_quiet_observation = None;
            return false;
        }
        self.last_quiet_observation = Some(now);
        if !self.can_power_off(now)
            || self
                .last_request
                .is_some_and(|request| now.duration_since(request) < RETRY_DELAY)
        {
            return false;
        }
        self.last_request = Some(now);
        true
    }

    /// A queued idle request is invalid after sound, disconnect or stale audio data.
    pub fn can_power_off(&self, now: Instant) -> bool {
        now.duration_since(self.last_sound) >= IDLE_TIMEOUT
            && self.last_quiet_observation.is_some_and(|observed| {
                now.checked_duration_since(observed)
                    .is_some_and(|age| age < MAX_OBSERVATION_AGE)
            })
    }
}
