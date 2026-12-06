mod linux;
mod simulation;

use std::future::Future;
use std::io;
use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
use std::sync::Arc;
use std::time::Duration;

use anyhow::{Context, Result, bail};
use bocina_core::Command;
use serde_json::Value;
use simulation::{Simulation, error_reply};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::{UnixListener, UnixStream};
use tokio::signal::unix::{SignalKind, signal};
use tokio::sync::Notify;
use tokio::task::JoinSet;
use tokio::time::timeout;

const USAGE: &str =
    "Uso: bocina-daemon --simulate | --hardware DIRECCIÓN | --service DIRECCIÓN DIRECTORIO_ESTADO";
const MAX_REQUEST_BYTES: u64 = 16 * 1024;
const MAX_CONNECTIONS: usize = 16;
const IO_TIMEOUT: Duration = Duration::from_secs(5);

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<()> {
    let arguments: Vec<_> = std::env::args_os().skip(1).collect();
    let address = |address: &std::ffi::OsStr| {
        address
            .to_str()
            .context("Dirección Bluetooth inválida.")?
            .parse()
            .context("Dirección Bluetooth inválida.")
    };
    match arguments.as_slice() {
        [mode] if mode == "--help" || mode == "-h" => {
            println!("{USAGE}");
            Ok(())
        }
        [mode] if mode == "--simulate" => run_simulation().await,
        [mode, device] if mode == "--hardware" => {
            linux::run(address(device)?, linux::Mode::Pilot).await
        }
        [mode, device, state_dir] if mode == "--service" => {
            let state_dir = std::path::PathBuf::from(state_dir);
            if !state_dir.is_absolute() {
                bail!("El directorio de estado debe ser absoluto.");
            }
            linux::run(address(device)?, linux::Mode::Service(state_dir)).await
        }
        _ => bail!("{USAGE}"),
    }
}

async fn run_simulation() -> Result<()> {
    use tokio::sync::Mutex;
    let simulation = Simulation::new()?;
    let simulation = Arc::new(Mutex::new(simulation));
    let mut interrupt = signal(SignalKind::interrupt())?;
    let mut terminate = signal(SignalKind::terminate())?;
    let (runtime, listener) = temporary_listener("boom-sim-")?;
    println!(
        "{}",
        runtime.path().join("bocina-bateria/control.sock").display()
    );

    serve(
        listener,
        move |command| {
            let simulation = simulation.clone();
            async move { simulation.lock().await.dispatch(command) }
        },
        async {
            tokio::select! {
                _ = interrupt.recv() => {},
                _ = terminate.recv() => {},
            }
        },
    )
    .await?;
    Ok(())
}

fn temporary_listener(prefix: &str) -> io::Result<(tempfile::TempDir, UnixListener)> {
    // Never resolve a production socket from XDG_RUNTIME_DIR or a CLI argument.
    let runtime = tempfile::Builder::new()
        .prefix(prefix)
        .permissions(std::fs::Permissions::from_mode(0o700))
        .tempdir()?;
    let directory = runtime.path().join("bocina-bateria");
    std::fs::DirBuilder::new().mode(0o700).create(&directory)?;
    let socket = directory.join("control.sock");
    let listener = UnixListener::bind(&socket)?;
    std::fs::set_permissions(&socket, std::fs::Permissions::from_mode(0o600))?;
    Ok((runtime, listener))
}

async fn serve<F>(
    listener: UnixListener,
    dispatch: impl Fn(Command) -> F + Clone + Send + 'static,
    stop: impl Future<Output = ()>,
) -> io::Result<()>
where
    F: Future<Output = Value> + Send + 'static,
{
    let shutdown = Arc::new(Notify::new());
    let mut connections = JoinSet::new();
    tokio::pin!(stop);

    loop {
        tokio::select! {
            _ = &mut stop => return Ok(()),
            _ = shutdown.notified() => return Ok(()),
            Some(result) = connections.join_next(), if !connections.is_empty() => {
                match result {
                    Ok(Ok(())) => {},
                    Ok(Err(error)) => eprintln!("Error en conexión IPC: {error}"),
                    Err(error) => eprintln!("Se interrumpió una conexión IPC: {error}"),
                }
            }
            accepted = listener.accept(), if connections.len() < MAX_CONNECTIONS => {
                let (stream, _) = accepted?;
                connections.spawn(handle_connection(stream, dispatch.clone(), shutdown.clone()));
            }
        }
    }
}

async fn handle_connection<F>(
    stream: UnixStream,
    dispatch: impl FnOnce(Command) -> F,
    shutdown: Arc<Notify>,
) -> io::Result<()>
where
    F: Future<Output = Value>,
{
    let mut reader = BufReader::new(stream);
    let mut line = Vec::new();
    timeout(
        IO_TIMEOUT,
        (&mut reader)
            .take(MAX_REQUEST_BYTES)
            .read_until(b'\n', &mut line),
    )
    .await??;
    if line.is_empty() {
        return Ok(());
    }

    let mut should_shutdown = false;
    let reply = if line.last() != Some(&b'\n') {
        error_reply("La solicitud debe terminar en un salto de línea y ocupar como máximo 16 KiB.")
    } else {
        match serde_json::from_slice::<Command>(&line) {
            Ok(command) => {
                should_shutdown = matches!(command, Command::Shutdown);
                dispatch(command).await
            }
            Err(error) => error_reply(&format!("Solicitud inválida: {error}")),
        }
    };
    let mut response = reply.to_string().into_bytes();
    response.push(b'\n');
    let write_result = timeout(IO_TIMEOUT, reader.get_mut().write_all(&response)).await;
    if should_shutdown {
        shutdown.notify_one();
    }
    write_result?
}
