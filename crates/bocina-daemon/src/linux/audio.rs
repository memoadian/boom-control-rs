use std::collections::{BTreeMap, HashMap, HashSet};
use std::process::Stdio;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use anyhow::{Context, Result};
use bocina_core::audio::{IDLE_TIMEOUT, OutputLevel, SilenceTimer, output_activity, pcm_peak};
use bocina_core::{AudioState, MuteAction, PowerAction};
use serde::Deserialize;
use tokio::io::AsyncReadExt;
use tokio::process::Command;
use tokio::task::{JoinHandle, JoinSet};
use tokio::time::{MissedTickBehavior, interval};

use super::{Hardware, command_output};

#[derive(Deserialize)]
pub struct Sink {
    name: String,
    monitor_source: String,
    mute: bool,
    volume: BTreeMap<String, Volume>,
}

#[derive(Deserialize)]
struct Volume {
    value_percent: String,
}

impl Sink {
    fn matches(&self, address: &str) -> bool {
        let prefix = format!(
            "bluez_output.{}",
            address.to_ascii_lowercase().replace(':', "_")
        );
        self.name
            .to_ascii_lowercase()
            .strip_prefix(&prefix)
            .is_some_and(|suffix| suffix.is_empty() || suffix.starts_with('.'))
    }

    fn state(&self) -> AudioState {
        AudioState {
            sink: Some(self.name.clone()),
            volume: self.volume.values().next().and_then(|volume| {
                volume
                    .value_percent
                    .strip_suffix('%')?
                    .parse::<u16>()
                    .ok()
                    .map(|number| number.min(150) as u8)
            }),
            muted: self.mute,
        }
    }

    fn monitor(&self) -> Option<&str> {
        // pactl identifies the monitor explicitly; never follow a default input.
        (self.monitor_source == format!("{}.monitor", self.name)).then_some(&self.monitor_source)
    }
}

async fn pactl(args: &[&str]) -> Result<String> {
    command_output("pactl", args, Duration::from_secs(2)).await
}

async fn list_sinks() -> Result<Vec<Sink>> {
    Ok(serde_json::from_str(
        &pactl(&["--format=json", "list", "sinks"]).await?,
    )?)
}

pub async fn speaker_state(address: &str) -> Result<AudioState> {
    Ok(list_sinks()
        .await?
        .iter()
        .find(|sink| sink.matches(address))
        .map_or_else(AudioState::default, Sink::state))
}

pub async fn set_default(sink: &str) -> Result<()> {
    pactl(&["set-default-sink", sink]).await?;
    Ok(())
}

pub async fn set_volume(address: &str, percent: i64) -> Result<AudioState> {
    let current = speaker_state(address).await?;
    let sink = current
        .sink
        .context("No hay salida Bluetooth para controlar el volumen.")?;
    let value = format!("{}%", percent.clamp(0, 100));
    pactl(&["set-sink-volume", &sink, &value]).await?;
    speaker_state(address).await
}

pub async fn set_muted(address: &str, action: MuteAction) -> Result<AudioState> {
    let current = speaker_state(address).await?;
    let sink = current
        .sink
        .context("No hay salida Bluetooth para silenciar.")?;
    let muted = match action {
        MuteAction::On => "1",
        MuteAction::Off => "0",
        MuteAction::Toggle if current.muted => "0",
        MuteAction::Toggle => "1",
    };
    pactl(&["set-sink-mute", &sink, muted]).await?;
    speaker_state(address).await
}

struct Peak {
    level: f32,
    observed: Instant,
}

struct Capture {
    peak: Arc<Mutex<Option<Peak>>>,
    task: JoinHandle<()>,
}

impl Capture {
    fn start(source: &str) -> Result<Self> {
        let mut child = Command::new("parec")
            .args([
                "--record",
                "--raw",
                "--format=float32le",
                "--rate=8000",
                "--channels=2",
                "--latency-msec=100",
            ])
            .arg(format!("--device={source}"))
            .args([
                "--client-name=BOOM output level",
                "--property=node.dont-reconnect=true",
                "--property=node.dont-fallback=true",
                "--property=node.dont-move=true",
            ])
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true)
            .spawn()?;
        let mut stream = child
            .stdout
            .take()
            .context("No se pudo abrir la salida PCM.")?;
        let peak = Arc::new(Mutex::new(None::<Peak>));
        let shared = peak.clone();
        let task = tokio::spawn(async move {
            let mut buffer = [0; 4096];
            let mut carried = 0;
            while let Ok(read) = stream.read(&mut buffer[carried..]).await {
                if read == 0 {
                    break;
                }
                let received = carried + read;
                let complete = received - received % 4;
                carried = received - complete;
                if complete > 0 {
                    let level = pcm_peak(&buffer[..complete]).unwrap_or_default();
                    let mut peak = shared.lock().unwrap();
                    let previous = peak.as_ref().map_or(0.0, |peak| peak.level);
                    *peak = Some(Peak {
                        level: previous.max(level),
                        observed: Instant::now(),
                    });
                }
                buffer.copy_within(complete..received, 0);
            }
            *shared.lock().unwrap() = None;
            drop(child);
        });
        Ok(Self { peak, task })
    }

    fn read_level(&self, now: Instant) -> Option<f32> {
        let mut peak = self.peak.lock().unwrap();
        let peak = peak.as_mut()?;
        (now.duration_since(peak.observed) < Duration::from_secs(1))
            .then(|| std::mem::take(&mut peak.level))
    }
}

impl Drop for Capture {
    fn drop(&mut self) {
        self.task.abort();
    }
}

fn sync_captures(captures: &mut HashMap<String, Capture>, sinks: &[Sink]) {
    let sources: HashSet<_> = sinks.iter().filter_map(Sink::monitor).collect();
    captures
        .retain(|source, capture| sources.contains(source.as_str()) && !capture.task.is_finished());
    for source in sources {
        if !captures.contains_key(source)
            && let Ok(capture) = Capture::start(source)
        {
            captures.insert(source.to_owned(), capture);
        }
    }
}

pub async fn monitor(hardware: Arc<Hardware>) {
    let timer = Arc::new(Mutex::new(SilenceTimer::new(Instant::now())));
    let mut observations = interval(Duration::from_millis(250));
    let mut discovery = interval(Duration::from_secs(3));
    observations.set_missed_tick_behavior(MissedTickBehavior::Skip);
    discovery.set_missed_tick_behavior(MissedTickBehavior::Skip);
    let mut captures = HashMap::new();
    let mut sinks = Vec::new();
    let mut last_snapshot = None;
    let mut connected = false;
    let mut actions = JoinSet::new();
    let mut snapshots = JoinSet::new();
    loop {
        tokio::select! {
            _ = discovery.tick(), if snapshots.is_empty() => {
                snapshots.spawn(list_sinks());
            }
            Some(result) = snapshots.join_next(), if !snapshots.is_empty() => {
                match result {
                    Ok(Ok(current)) => {
                        connected = current.iter().any(|sink| sink.matches(hardware.address()));
                        sinks = if connected { current } else { Vec::new() };
                        last_snapshot = Some(Instant::now());
                    }
                    Ok(Err(_)) | Err(_) => {
                        sinks.clear();
                        last_snapshot = None;
                    }
                }
                sync_captures(&mut captures, &sinks);
            }
            _ = observations.tick() => {
                let now = Instant::now();
                let snapshot_ok = last_snapshot.is_some_and(|snapshot| now.duration_since(snapshot) < Duration::from_secs(5));
                let levels = sinks.iter().map(|sink| OutputLevel {
                    muted: sink.mute,
                    peak: sink.monitor().and_then(|name| captures.get(name)).and_then(|capture| capture.read_level(now)),
                }).collect::<Vec<_>>();
                if timer.lock().unwrap().observe(output_activity(snapshot_ok, levels), connected, now) && actions.is_empty() {
                    eprintln!("{} segundos sin sonido en la PC; solicitando apagado.", IDLE_TIMEOUT.as_secs());
                    let timer = timer.clone();
                    let hardware = hardware.clone();
                    actions.spawn(async move {
                        if let Err(error) = hardware.set_power(PowerAction::Off, || timer.lock().unwrap().can_power_off(Instant::now())).await {
                            eprintln!("No se pudo apagar la bocina por inactividad: {error:#}");
                        }
                    });
                }
            }
            _ = actions.join_next(), if !actions.is_empty() => {}
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn audio_target_is_exact_and_captures_only_the_sinks_own_monitor() {
        let mut sinks: Vec<Sink> = serde_json::from_str(r#"[
            {"name":"bluez_output.02_00_00_00_00_02.1","monitor_source":"bluez_output.02_00_00_00_00_02.1.monitor","mute":false,"volume":{}},
            {"name":"bluez_output.02_00_00_00_00_01.1","monitor_source":"alsa_input.microphone","mute":true,"volume":{"front-left":{"value_percent":"48%"}}}
        ]"#).unwrap();
        let address = "02:00:00:00:00:01";
        assert!(!sinks[0].matches(address));
        let sink = sinks.pop().unwrap();
        assert!(sink.matches(address));
        assert_eq!(sink.state().volume, Some(48));
        assert!(sink.state().muted);
        assert_eq!(sink.monitor(), None);
        assert_eq!(
            sinks[0].monitor(),
            Some("bluez_output.02_00_00_00_00_02.1.monitor")
        );
    }
}
