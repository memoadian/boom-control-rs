use std::sync::Arc;
use std::time::{Duration, Instant};

use anyhow::{Context, Result, bail};
use bocina_core::power::{DelayGuard, SessionEvent, SessionPower};
use futures_util::StreamExt;
use tokio::task::JoinSet;
use tokio::time::timeout;
use zbus::{Connection, OwnedFd, OwnedObjectPath};

use super::Hardware;

type SessionInfo = (String, u32, String, String, OwnedObjectPath);

#[zbus::proxy(
    interface = "org.freedesktop.login1.Manager",
    default_service = "org.freedesktop.login1",
    default_path = "/org/freedesktop/login1"
)]
trait Manager {
    fn list_sessions(&self) -> zbus::Result<Vec<SessionInfo>>;
    fn inhibit(&self, what: &str, who: &str, why: &str, mode: &str) -> zbus::Result<OwnedFd>;

    #[zbus(signal)]
    fn prepare_for_sleep(&self, start: bool) -> zbus::Result<()>;

    #[zbus(signal)]
    fn prepare_for_shutdown(&self, start: bool) -> zbus::Result<()>;

    #[zbus(signal)]
    fn session_removed(&self, id: &str, path: OwnedObjectPath) -> zbus::Result<()>;
}

#[zbus::proxy(
    interface = "org.freedesktop.login1.Session",
    default_service = "org.freedesktop.login1"
)]
trait Session {
    #[zbus(property)]
    fn active(&self) -> zbus::Result<bool>;

    #[zbus(property, name = "Type")]
    fn session_type(&self) -> zbus::Result<String>;

    #[zbus(signal)]
    fn unlock(&self) -> zbus::Result<()>;
}

pub async fn find_session(bus: &Connection) -> Result<OwnedObjectPath> {
    let manager = ManagerProxy::new(bus).await?;
    let uid = rustix::process::getuid().as_raw();
    let requested = std::env::var("XDG_SESSION_ID").ok();
    let mut candidates = Vec::new();
    for (id, user, _, seat, path) in manager.list_sessions().await? {
        if user != uid || seat.is_empty() {
            continue;
        }
        let session = SessionProxy::builder(bus)
            .path(path.clone())
            .build()
            .await?;
        if !session.active().await.unwrap_or(false) {
            continue;
        }
        let kind = session.session_type().await.unwrap_or_default();
        if matches!(kind.as_str(), "wayland" | "x11") {
            candidates.push((
                requested.as_deref() == Some(&id),
                kind == "wayland",
                id,
                path,
            ));
        }
    }
    let (_, _, _, path) = candidates
        .into_iter()
        .max_by(|a, b| (&a.0, &a.1, &a.2).cmp(&(&b.0, &b.1, &b.2)))
        .context("No hay sesión gráfica de logind activa.")?;
    Ok(path)
}

async fn inhibit(manager: &ManagerProxy<'_>, guard: DelayGuard) -> Option<OwnedFd> {
    let what = match guard {
        DelayGuard::Sleep => "sleep",
        DelayGuard::Shutdown => "shutdown",
    };
    let result = timeout(
        Duration::from_secs(1),
        manager.inhibit(
            what,
            "Batería de bocina",
            "Apagar la bocina antes de cambiar el estado de la PC",
            "delay",
        ),
    )
    .await;
    match result {
        Ok(Ok(fd)) => Some(fd),
        _ => {
            eprintln!("No se pudo adquirir el inhibidor de {what}: {result:?}");
            None
        }
    }
}

pub async fn watch(
    bus: &Connection,
    path: &OwnedObjectPath,
    hardware: Arc<Hardware>,
) -> Result<()> {
    let manager = ManagerProxy::new(bus).await?;
    let session = SessionProxy::builder(bus)
        .path(path.clone())
        .build()
        .await?;
    let mut unlock = session.receive_unlock().await?;
    let mut sleep = manager.receive_prepare_for_sleep().await?;
    let mut shutdown = manager.receive_prepare_for_shutdown().await?;
    let mut removed = manager.receive_session_removed().await?;
    let mut guards = Guards {
        sleep: inhibit(&manager, DelayGuard::Sleep).await,
        shutdown: inhibit(&manager, DelayGuard::Shutdown).await,
    };
    let mut sleeping = false;
    let mut shutting_down = false;
    let mut actions = JoinSet::new();
    let mut power = SessionPower::default();
    schedule(
        &mut actions,
        &mut power,
        &hardware,
        SessionEvent::Started,
        &mut guards,
    );

    loop {
        let event = tokio::select! {
            signal = unlock.next() => {
                if signal.is_none() { bail!("Se cerró la señal Unlock de logind."); }
                SessionEvent::Unlocked
            }
            signal = removed.next() => {
                let signal = signal.context("Se cerró la señal SessionRemoved.")?;
                if signal.args()?.path().as_str() == path.as_str() {
                    return Ok(());
                }
                continue;
            }
            signal = sleep.next() => {
                let signal = signal.context("Se cerró la señal PrepareForSleep.")?;
                sleeping = *signal.args()?.start();
                if sleeping {
                    SessionEvent::Suspending
                } else {
                    if guards.sleep.is_none() {
                        guards.sleep = inhibit(&manager, DelayGuard::Sleep).await;
                    }
                    SessionEvent::Resumed
                }
            }
            signal = shutdown.next() => {
                let signal = signal.context("Se cerró la señal PrepareForShutdown.")?;
                shutting_down = *signal.args()?.start();
                if shutting_down {
                    SessionEvent::ShuttingDown
                } else {
                    if guards.shutdown.is_none() {
                        guards.shutdown = inhibit(&manager, DelayGuard::Shutdown).await;
                    }
                    SessionEvent::ShutdownCancelled
                }
            }
            _ = actions.join_next(), if !actions.is_empty() => continue,
        };
        if (sleeping || shutting_down)
            && matches!(
                event,
                SessionEvent::Unlocked | SessionEvent::Resumed | SessionEvent::ShutdownCancelled
            )
        {
            continue;
        }
        schedule(&mut actions, &mut power, &hardware, event, &mut guards);
    }
}

struct Guards {
    sleep: Option<OwnedFd>,
    shutdown: Option<OwnedFd>,
}

impl Guards {
    fn take(&mut self, kind: Option<DelayGuard>) -> Option<OwnedFd> {
        match kind {
            Some(DelayGuard::Sleep) => self.sleep.take(),
            Some(DelayGuard::Shutdown) => self.shutdown.take(),
            None => None,
        }
    }
}

fn schedule(
    actions: &mut JoinSet<()>,
    policy: &mut SessionPower,
    hardware: &Arc<Hardware>,
    event: SessionEvent,
    guards: &mut Guards,
) {
    let Some(request) = policy.request(event, Instant::now()) else {
        return;
    };
    let guard = guards.take(request.release_guard);
    let hardware = hardware.clone();
    actions.spawn(async move {
        // Keep the descriptor through the operation. Drop it on success, error or abort.
        let _guard = guard;
        if let Err(error) = hardware.set_power(request.action, || true).await {
            eprintln!("No se completó la orden de sesión {event:?}: {error:#}");
        }
    });
}

#[cfg(test)]
mod tests {
    use std::io::{self, Read};
    use std::os::unix::net::UnixStream;

    use zbus::Message;

    use super::*;

    #[test]
    fn accepts_logind_signal_names_and_argument_types() {
        let manager = "/org/freedesktop/login1";
        let interface = "org.freedesktop.login1.Manager";
        let sleep = Message::signal(manager, interface, "PrepareForSleep")
            .build(&(true,))
            .unwrap();
        let cancel = Message::signal(manager, interface, "PrepareForShutdown")
            .build(&(false,))
            .unwrap();
        let session: OwnedObjectPath = "/org/freedesktop/login1/session/_33".try_into().unwrap();
        let removed = Message::signal(manager, interface, "SessionRemoved")
            .build(&("3", &session))
            .unwrap();
        assert!(
            *PrepareForSleep::from_message(sleep)
                .unwrap()
                .args()
                .unwrap()
                .start()
        );
        assert!(
            !*PrepareForShutdown::from_message(cancel)
                .unwrap()
                .args()
                .unwrap()
                .start()
        );
        assert_eq!(
            SessionRemoved::from_message(removed)
                .unwrap()
                .args()
                .unwrap()
                .path()
                .as_str(),
            session.as_str()
        );
    }

    #[test]
    fn completing_sleep_releases_its_fd_without_releasing_the_shutdown_guard() {
        let (sleep, mut sleep_peer) = UnixStream::pair().unwrap();
        let (shutdown, mut shutdown_peer) = UnixStream::pair().unwrap();
        sleep_peer.set_nonblocking(true).unwrap();
        shutdown_peer.set_nonblocking(true).unwrap();
        let mut guards = Guards {
            sleep: Some(std::os::fd::OwnedFd::from(sleep).into()),
            shutdown: Some(std::os::fd::OwnedFd::from(shutdown).into()),
        };
        let operation_guard = guards.take(Some(DelayGuard::Sleep)).unwrap();
        let mut byte = [0; 1];
        assert_eq!(
            sleep_peer.read(&mut byte).unwrap_err().kind(),
            io::ErrorKind::WouldBlock
        );
        // Completing an unsuccessful operation drops the descriptor too.
        drop(operation_guard);
        assert_eq!(sleep_peer.read(&mut byte).unwrap(), 0);
        assert_eq!(
            shutdown_peer.read(&mut byte).unwrap_err().kind(),
            io::ErrorKind::WouldBlock
        );
    }
}
