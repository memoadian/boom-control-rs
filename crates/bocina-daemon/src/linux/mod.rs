mod audio;
mod bluetooth;
mod gate;
mod login;
mod socket;
mod store;

use std::fs::{self, File, OpenOptions};
use std::os::unix::fs::{DirBuilderExt, OpenOptionsExt};
use std::path::{Path, PathBuf};
use std::process::Stdio;
use std::sync::{Arc, Mutex};
use std::time::{Duration, Instant};

use anyhow::{Context, Result, bail};
use bluer::Address;
use bocina_core::battery::estimate_minutes_to_full;
use bocina_core::power::PowerOffBudget;
use bocina_core::state::Alert;
use bocina_core::{AudioState, Command, HistoryPoint, PowerAction, SERVICE_SOCKET, Status};
use chrono::{Local, Timelike};
use serde_json::{Value, json};
use tokio::process::Command as Process;
use tokio::signal::unix::{SignalKind, signal};
use tokio::sync::Mutex as AsyncMutex;
use tokio::task::JoinSet;
use tokio::time::{MissedTickBehavior, interval, sleep, timeout};
use zbus::{Connection, Proxy};

use crate::{error_reply, serve, temporary_listener};
use bluetooth::Bluetooth;
use gate::OperationGate;
use socket::SocketPath;
use store::Store;

pub enum Mode {
    Pilot,
    Service(PathBuf),
}

pub async fn run(address: Address, mode: Mode) -> Result<()> {
    let runtime = logind_runtime_directory()?;
    // Acquire the same flock as Python before contacting BlueZ or PipeWire.
    let _lock = hardware_lock(&runtime.join("bocina-bateria"))?;
    let mut interrupt = signal(SignalKind::interrupt())?;
    let mut terminate = signal(SignalKind::terminate())?;
    let bus = timeout(Duration::from_secs(3), Connection::system()).await??;
    let session = timeout(Duration::from_secs(3), login::find_session(&bus)).await??;
    let store = Store::open(match &mode {
        Mode::Pilot => pilot_state_directory()?,
        Mode::Service(state_dir) => state_dir.clone(),
    })?;
    let hardware = Arc::new(Hardware {
        address: address.to_string(),
        bluetooth: Bluetooth::new(bus.clone(), address),
        operations: OperationGate::default(),
        store: Arc::new(AsyncMutex::new(store)),
        cached: Mutex::new(None),
    });
    let (_service_socket, _pilot_directory, listener) = match mode {
        Mode::Pilot => {
            let (directory, listener) = temporary_listener("boom-hw-")?;
            println!(
                "{}",
                directory
                    .path()
                    .join("bocina-bateria/control.sock")
                    .display()
            );
            (None, Some(directory), listener)
        }
        Mode::Service(_) => {
            let (socket, listener) = SocketPath::bind(runtime.join(SERVICE_SOCKET)).await?;
            println!("{}", socket.path().display());
            (Some(socket), None, listener)
        }
    };

    let mut tasks = JoinSet::new();
    let session_hardware = hardware.clone();
    tasks.spawn(async move { login::watch(&bus, &session, session_hardware).await });
    let monitor_hardware = hardware.clone();
    tasks.spawn(async move {
        audio::monitor(monitor_hardware).await;
        Ok(())
    });
    let refresh_hardware = hardware.clone();
    tasks.spawn(async move {
        // First give the session handler a chance to request remote activation.
        sleep(Duration::from_secs(3)).await;
        let mut ticks = interval(Duration::from_secs(60));
        ticks.set_missed_tick_behavior(MissedTickBehavior::Skip);
        loop {
            ticks.tick().await;
            let _ = refresh_hardware.status(true).await;
        }
    });

    let socket_hardware = hardware.clone();
    let mut task_error = None;
    let stop = async {
        tokio::select! {
            _ = interrupt.recv() => {},
            _ = terminate.recv() => {},
            result = tasks.join_next() => {
                task_error = match result {
                    Some(Ok(result)) => result.err(),
                    Some(Err(error)) => Some(error.into()),
                    None => None,
                };
            }
        }
    };
    let result = serve(
        listener,
        move |command| {
            let hardware = socket_hardware.clone();
            async move { hardware.dispatch(command).await }
        },
        stop,
    )
    .await;
    tasks.shutdown().await;
    // A normal SIGTERM also covers when the graphical session ends.
    if let Err(error) = hardware.set_power(PowerAction::Off, || true).await {
        eprintln!("No se pudo apagar la bocina al terminar: {error:#}");
    }
    if let Some(error) = task_error {
        return Err(error.context("Se detuvo un adaptador del daemon."));
    }
    Ok(result?)
}

fn logind_runtime_directory() -> Result<PathBuf> {
    let uid = rustix::process::getuid().as_raw();
    let standard = PathBuf::from(format!("/run/user/{uid}"));
    let configured =
        std::env::var_os("XDG_RUNTIME_DIR").map_or_else(|| standard.clone(), PathBuf::from);
    if configured.canonicalize()? != standard.canonicalize()? {
        bail!("El modo de hardware requiere el XDG_RUNTIME_DIR de la sesión de logind.");
    }
    Ok(standard)
}

fn hardware_lock(directory: &Path) -> Result<File> {
    fs::DirBuilder::new()
        .recursive(true)
        .mode(0o700)
        .create(directory)?;
    let lock = OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .open(directory.join("daemon.lock"))?;
    lock.try_lock()
        .context("La bocina ya tiene un daemon activo. No se abrió el hardware.")?;
    Ok(lock)
}

fn pilot_state_directory() -> Result<PathBuf> {
    let base = if let Some(directory) =
        std::env::var_os("XDG_STATE_HOME").filter(|path| !path.is_empty())
    {
        PathBuf::from(directory)
    } else {
        PathBuf::from(std::env::var_os("HOME").context("No se encontró HOME.")?)
            .join(".local/state")
    };
    Ok(base.join("boom-control-rs"))
}

pub struct Hardware {
    address: String,
    bluetooth: Bluetooth,
    operations: OperationGate,
    store: Arc<AsyncMutex<Store>>,
    cached: Mutex<Option<(Instant, Status)>>,
}

impl Hardware {
    pub fn address(&self) -> &str {
        &self.address
    }

    async fn dispatch(&self, command: Command) -> Value {
        match self.execute(command).await {
            Ok(reply) => reply,
            Err(error) => error_reply(&format!("{error:#}")),
        }
    }

    async fn execute(&self, command: Command) -> Result<Value> {
        let address = match &command {
            Command::Status { address, .. }
            | Command::Refresh { address }
            | Command::Volume { address, .. }
            | Command::Mute { address, .. }
            | Command::Power { address, .. } => address.as_deref(),
            _ => None,
        };
        if address.is_some_and(|address| !address.eq_ignore_ascii_case(&self.address)) {
            bail!("La dirección no corresponde a la bocina configurada.");
        }
        match command {
            Command::Ping => Ok(json!({"ok": true, "pid": std::process::id()})),
            Command::Status { force, .. } => Ok(json!(self.status(force).await?)),
            Command::Refresh { .. } => Ok(json!(self.status(true).await?)),
            Command::Volume { percent, .. } => {
                let audio = self
                    .operations
                    .read(audio::set_volume(&self.address, percent))
                    .await?;
                Ok(json!({"ok": true, "audio": audio}))
            }
            Command::Mute { value, .. } => {
                let audio = self
                    .operations
                    .read(audio::set_muted(&self.address, value))
                    .await?;
                Ok(json!({"ok": true, "audio": audio}))
            }
            Command::Power { action, .. } => {
                self.set_power(action, || true).await?;
                Ok(json!({"ok": true, "action": action}))
            }
            Command::EnsureOn { .. } => {
                self.set_power(PowerAction::On, || true).await?;
                Ok(json!({"ok": true}))
            }
            Command::EnsureOff { .. } => {
                self.set_power(PowerAction::Off, || true).await?;
                Ok(json!({"ok": true}))
            }
            Command::Shutdown => Ok(json!({"ok": true})),
            Command::OpenWindow => {
                bail!("Abre el panel con el lanzador GTK boom-control.")
            }
        }
    }

    async fn status(&self, force: bool) -> Result<Status> {
        timeout(
            Duration::from_secs(14),
            self.operations.read(async {
                let audio = audio::speaker_state(&self.address)
                    .await
                    .unwrap_or_default();
                if !force && let Some(status) = self.cached_status(&audio) {
                    return Ok(status);
                }
                let device = self.bluetooth.device().await?;
                let Some(device) = device.filter(|device| device.connected || audio.sink.is_some())
                else {
                    return self
                        .cached_status(&audio)
                        .context("La bocina está desconectada.");
                };
                let reading = self.bluetooth.battery(&device).await?;
                let now = Local::now().naive_local().with_nanosecond(0).unwrap();
                let charge_code = reading.charging.as_ref().map(|state| state.code);
                let point = HistoryPoint {
                    timestamp: now,
                    percentage: reading.percentage,
                    address: self.address.clone(),
                    name: device.name.clone(),
                    charging_code: charge_code,
                };
                // Storage writes can finish independently of a shutdown; they
                // must never block the logind event loop or hold Bluetooth open.
                let mut store = self.store.clone().lock_owned().await;
                let address = self.address.clone();
                let (history, alert) = tokio::task::spawn_blocking(move || {
                    let alert = store.record(point)?;
                    let history = store
                        .history
                        .recent(now, 7, Some(&address))
                        .into_iter()
                        .cloned()
                        .collect::<Vec<_>>();
                    Ok::<_, anyhow::Error>((history, alert))
                })
                .await??;
                let minutes_to_full = charge_code.and_then(|code| {
                    estimate_minutes_to_full(&history, reading.percentage, code, now)
                });
                let status = Status {
                    ok: true,
                    device: device.name,
                    address: self.address.clone(),
                    percentage: reading.percentage,
                    read_at: now.format("%Y-%m-%dT%H:%M:%S").to_string(),
                    source: reading.source.into(),
                    powered_on: audio.sink.is_some(),
                    audio,
                    charging: reading.charging,
                    minutes_to_full,
                    history,
                };
                *self.cached.lock().unwrap() = Some((Instant::now(), status.clone()));
                if let Some(alert) = alert {
                    match timeout(Duration::from_secs(1), notify(alert)).await {
                        Ok(Ok(())) => {}
                        Ok(Err(error)) => {
                            eprintln!("No se pudo enviar la alerta de batería: {error:#}")
                        }
                        Err(_) => eprintln!("Agotado el tiempo de la notificación de batería."),
                    }
                }
                Ok(status)
            }),
        )
        .await
        .context("La lectura de batería tardó demasiado.")?
    }

    fn cached_status(&self, audio: &AudioState) -> Option<Status> {
        let cache = self.cached.lock().unwrap();
        let (time, cached) = cache.as_ref()?;
        if time.elapsed() >= Duration::from_secs(55) && audio.sink.is_some() {
            return None;
        }
        let mut status = cached.clone();
        status.audio = audio.clone();
        status.powered_on = audio.sink.is_some();
        Some(status)
    }

    pub async fn set_power(
        &self,
        action: PowerAction,
        still_needed: impl Fn() -> bool,
    ) -> Result<()> {
        if !still_needed() {
            return Ok(());
        }
        let budget = PowerOffBudget::new(Instant::now());
        let duration = match action {
            PowerAction::Off => budget
                .remaining(Instant::now())
                .context("Se agotó el tiempo de apagado.")?,
            PowerAction::On => Duration::from_secs(30),
        };
        timeout(
            duration,
            self.operations.power(action, async {
                if !still_needed() {
                    return Ok(());
                }
                match action {
                    PowerAction::Off => {
                        let remaining = budget
                            .remaining(Instant::now())
                            .context("Se agotó el tiempo de apagado.")?;
                        self.bluetooth.power_off(remaining).await
                    }
                    PowerAction::On => self.ensure_on().await,
                }
            }),
        )
        .await
        .context("La orden de energía tardó demasiado.")?
    }

    async fn ensure_on(&self) -> Result<()> {
        if let Ok(audio) = audio::speaker_state(&self.address).await
            && let Some(sink) = audio.sink
        {
            return audio::set_default(&sink).await;
        }
        // A recent shutdown can briefly prevent BLE from responding or delay
        // A2DP after an acknowledgement. Retry both cases under the caller's deadline.
        let mut errors = Vec::new();
        for attempt in 0..2 {
            if attempt > 0 {
                sleep(Duration::from_secs(1)).await;
                if let Ok(audio) = audio::speaker_state(&self.address).await
                    && let Some(sink) = audio.sink
                {
                    return audio::set_default(&sink).await;
                }
            }
            match self.bluetooth.power_on().await {
                Ok(adapter) => {
                    eprintln!(
                        "Encendido BLE confirmado por {adapter}; esperando la salida de audio."
                    );
                    if let Ok(result) = timeout(Duration::from_secs(6), self.wait_for_audio()).await
                    {
                        return result;
                    }
                    errors.push(format!(
                        "{adapter} confirmó BLE, pero el audio no reconectó"
                    ));
                }
                Err(error) => {
                    eprintln!("No se confirmó el encendido BLE: {error:#}");
                    errors.push(format!("{error:#}"));
                }
            }
        }
        bail!("No se pudo encender la bocina: {}", errors.join("; "))
    }

    async fn wait_for_audio(&self) -> Result<()> {
        loop {
            if let Ok(audio) = audio::speaker_state(&self.address).await
                && let Some(sink) = audio.sink
            {
                return audio::set_default(&sink).await;
            }
            sleep(Duration::from_millis(750)).await;
        }
    }
}

async fn notify(alert: Alert) -> Result<()> {
    let bus = Connection::session().await?;
    let proxy = Proxy::new(
        &bus,
        "org.freedesktop.Notifications",
        "/org/freedesktop/Notifications",
        "org.freedesktop.Notifications",
    )
    .await?;
    let icon = if alert.level == 5 {
        "battery-empty-symbolic"
    } else {
        "battery-low-symbolic"
    };
    let _: u32 = proxy
        .call(
            "Notify",
            &(
                "Batería de bocina",
                0_u32,
                icon,
                alert.title,
                alert.body,
                Vec::<&str>::new(),
                std::collections::HashMap::<&str, zbus::Variant<'_>>::new(),
                10_000_i32,
            ),
        )
        .await?;
    Ok(())
}

async fn command_output(program: &str, arguments: &[&str], duration: Duration) -> Result<String> {
    let mut command = Process::new(program);
    command
        .args(arguments)
        .env("LC_ALL", "C")
        .stdin(Stdio::null())
        .kill_on_drop(true);
    let output = timeout(duration, command.output())
        .await
        .with_context(|| format!("{program} tardó demasiado."))?
        .with_context(|| format!("No se pudo ejecutar {program}."))?;
    if !output.status.success() {
        let stderr = String::from_utf8_lossy(&output.stderr);
        bail!("{program} {}: {}", output.status, stderr.trim());
    }
    Ok(String::from_utf8(output.stdout)?)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exclusive_hardware_lock_leaves_the_other_daemons_file_intact() {
        let temporary = tempfile::tempdir().unwrap();
        let directory = temporary.path().join("bocina-bateria");
        fs::create_dir(&directory).unwrap();
        let path = directory.join("daemon.lock");
        fs::write(&path, b"legacy-pid").unwrap();
        let first = hardware_lock(&directory).unwrap();
        assert!(hardware_lock(&directory).is_err());
        assert_eq!(fs::read(&path).unwrap(), b"legacy-pid");
        drop(first);
        assert!(hardware_lock(&directory).is_ok());
    }
}
