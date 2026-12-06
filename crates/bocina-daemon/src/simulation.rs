use bocina_core::{AudioState, Command, MuteAction, PowerAction, Status};
use serde_json::{Value, json};

pub struct Simulation {
    status: Status,
}

impl Simulation {
    pub fn new() -> Result<Self, serde_json::Error> {
        let status = serde_json::from_str(include_str!("../../../fixtures/ipc/status.json"))?;
        Ok(Self { status })
    }

    pub fn dispatch(&mut self, command: Command) -> Value {
        let address = match &command {
            Command::Status { address, .. }
            | Command::Refresh { address }
            | Command::Volume { address, .. }
            | Command::Mute { address, .. }
            | Command::Power { address, .. } => address.as_deref(),
            _ => None,
        };
        if address.is_some_and(|address| !address.eq_ignore_ascii_case(&self.status.address)) {
            return error_reply("La dirección no corresponde a la bocina simulada.");
        }

        match command {
            Command::Ping => json!({"ok": true, "pid": std::process::id()}),
            Command::Status { .. } | Command::Refresh { .. } => {
                let mut status = self.status.clone();
                if !status.powered_on {
                    status.audio = AudioState::default();
                }
                json!(status)
            }
            Command::Volume { percent, .. } => {
                if !self.status.powered_on {
                    return error_reply(
                        "No hay una salida Bluetooth activa para controlar el volumen.",
                    );
                }
                self.status.audio.volume = Some(percent.clamp(0, 100) as u8);
                json!({"ok": true, "audio": self.status.audio})
            }
            Command::Mute { value, .. } => {
                if !self.status.powered_on {
                    return error_reply("No hay una salida Bluetooth activa para silenciar.");
                }
                self.status.audio.muted = match value {
                    MuteAction::On => true,
                    MuteAction::Off => false,
                    MuteAction::Toggle => !self.status.audio.muted,
                };
                json!({"ok": true, "audio": self.status.audio})
            }
            Command::Power { action, .. } => {
                self.status.powered_on = matches!(action, PowerAction::On);
                json!({"ok": true, "action": action})
            }
            Command::EnsureOn { .. } => {
                self.status.powered_on = true;
                json!({"ok": true})
            }
            Command::EnsureOff { .. } => {
                self.status.powered_on = false;
                json!({"ok": true})
            }
            Command::OpenWindow | Command::Shutdown => json!({"ok": true}),
        }
    }
}

pub fn error_reply(error: &str) -> Value {
    json!({"ok": false, "error": error})
}
