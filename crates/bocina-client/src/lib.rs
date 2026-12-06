//! Unix socket client. All device operations are owned by the daemon.

use std::io::{BufRead, BufReader, Read, Write};
use std::os::unix::net::UnixStream;
use std::path::{Path, PathBuf};
use std::time::Duration;

use anyhow::{Context, Result, bail};
use bocina_core::{Command, PowerAction, SERVICE_SOCKET, Status};
use serde_json::Value;

const MAX_RESPONSE_BYTES: u64 = 4 * 1024 * 1024;

pub struct Client {
    socket: PathBuf,
}

impl Client {
    pub fn from_env() -> Result<Self> {
        let socket = match std::env::var_os("BOOM_CONTROL_SOCKET").filter(|path| !path.is_empty()) {
            Some(socket) => socket.into(),
            None => PathBuf::from(
                std::env::var_os("XDG_RUNTIME_DIR")
                    .filter(|path| !path.is_empty())
                    .context("No hay una ruta de socket. Define BOOM_CONTROL_SOCKET.")?,
            )
            .join(SERVICE_SOCKET),
        };
        Self::at(socket)
    }

    pub fn at(socket: PathBuf) -> Result<Self> {
        if !socket.is_absolute() {
            bail!("La ruta del socket de BOOM debe ser absoluta.");
        }
        Ok(Self { socket })
    }

    pub fn socket(&self) -> &Path {
        &self.socket
    }

    pub fn request(&self, command: &Command) -> Result<Value> {
        let timeout = match command {
            Command::Power {
                action: PowerAction::On,
                ..
            }
            | Command::EnsureOn { .. } => 35,
            Command::Status { .. } | Command::Refresh { .. } => 20,
            _ => 12,
        };
        let mut stream = UnixStream::connect(&self.socket).with_context(|| {
            format!("No se pudo conectar al daemon en {}", self.socket.display())
        })?;
        stream.set_read_timeout(Some(Duration::from_secs(timeout)))?;
        stream.set_write_timeout(Some(Duration::from_secs(5)))?;
        writeln!(stream, "{}", serde_json::to_string(command)?)?;

        let mut response = Vec::new();
        BufReader::new(stream)
            .take(MAX_RESPONSE_BYTES + 1)
            .read_until(b'\n', &mut response)
            .context("No se pudo leer la respuesta del daemon")?;
        if response.len() as u64 > MAX_RESPONSE_BYTES || response.last() != Some(&b'\n') {
            bail!("Respuesta incompleta o demasiado grande.");
        }
        let value: Value =
            serde_json::from_slice(&response).context("Respuesta inválida del daemon")?;
        match value.get("ok").and_then(Value::as_bool) {
            Some(true) => Ok(value),
            Some(false) => bail!(
                "{}",
                value["error"]
                    .as_str()
                    .unwrap_or("El daemon rechazó la orden.")
            ),
            None => bail!("La respuesta del daemon no indica si la orden se completó."),
        }
    }

    pub fn status(&self, force: bool) -> Result<Status> {
        let response = self.request(&Command::Status {
            force,
            address: None,
        })?;
        serde_json::from_value(response).context("El daemon devolvió un estado inválido")
    }
}
