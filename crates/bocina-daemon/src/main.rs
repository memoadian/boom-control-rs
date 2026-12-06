mod simulation;

use std::future::Future;
use std::io;
use std::os::unix::fs::{DirBuilderExt, PermissionsExt};
use std::sync::Arc;
use std::time::Duration;

use bocina_core::Command;
use simulation::{Simulation, error_reply};
use tokio::io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader};
use tokio::net::{UnixListener, UnixStream};
use tokio::signal::unix::{SignalKind, signal};
use tokio::sync::{Mutex, Notify};
use tokio::task::JoinSet;
use tokio::time::timeout;

const USAGE: &str = "Uso: bocina-daemon --simulate";
const MAX_REQUEST_BYTES: u64 = 16 * 1024;
const MAX_CONNECTIONS: usize = 16;
const IO_TIMEOUT: Duration = Duration::from_secs(5);

#[tokio::main(flavor = "current_thread")]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let arguments: Vec<_> = std::env::args_os().skip(1).collect();
    if arguments.len() != 1 || arguments[0] != "--simulate" {
        if arguments.len() == 1 && (arguments[0] == "--help" || arguments[0] == "-h") {
            println!("{USAGE}");
            return Ok(());
        }
        return Err(io::Error::new(io::ErrorKind::InvalidInput, USAGE).into());
    }

    let simulation = Simulation::new()?;
    let mut interrupt = signal(SignalKind::interrupt())?;
    let mut terminate = signal(SignalKind::terminate())?;
    // Never resolve a production socket from XDG_RUNTIME_DIR or a CLI argument.
    let runtime = tempfile::Builder::new()
        .prefix("boom-sim-")
        .permissions(std::fs::Permissions::from_mode(0o700))
        .tempdir()?;
    let directory = runtime.path().join("bocina-bateria");
    std::fs::DirBuilder::new().mode(0o700).create(&directory)?;
    let socket = directory.join("control.sock");
    let listener = UnixListener::bind(&socket)?;
    std::fs::set_permissions(&socket, std::fs::Permissions::from_mode(0o600))?;
    println!("{}", socket.display());

    serve(listener, simulation, async {
        tokio::select! {
            _ = interrupt.recv() => {},
            _ = terminate.recv() => {},
        }
    })
    .await?;
    Ok(())
}

async fn serve(
    listener: UnixListener,
    simulation: Simulation,
    stop: impl Future<Output = ()>,
) -> io::Result<()> {
    let simulation = Arc::new(Mutex::new(simulation));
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
                connections.spawn(handle_connection(stream, simulation.clone(), shutdown.clone()));
            }
        }
    }
}

async fn handle_connection(
    stream: UnixStream,
    simulation: Arc<Mutex<Simulation>>,
    shutdown: Arc<Notify>,
) -> io::Result<()> {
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
                simulation.lock().await.dispatch(command)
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
