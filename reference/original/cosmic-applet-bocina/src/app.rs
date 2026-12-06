// SPDX-License-Identifier: MPL-2.0

use std::io::{BufRead, BufReader, Write};
use std::os::unix::net::UnixStream;
use std::path::PathBuf;
use std::process::Command;
use std::time::Duration;

use cosmic::iced::platform_specific::shell::wayland::commands::popup::{destroy_popup, get_popup};
use cosmic::iced::{window::Id, Length, Limits, Subscription, Task};
use cosmic::prelude::*;
use cosmic::widget;
use serde::Deserialize;

#[derive(Debug, Clone, Default, Deserialize)]
struct AudioState {
    #[serde(default)]
    sink: Option<String>,
    #[serde(default)]
    volume: Option<u8>,
    #[serde(default)]
    muted: bool,
}

#[derive(Debug, Clone, Deserialize)]
struct HistoryPoint {
    percentage: u8,
}

#[derive(Debug, Clone, Default, Deserialize)]
struct ChargingState {
    #[serde(default)]
    label: String,
    #[serde(default)]
    is_charging: bool,
}

#[derive(Debug, Clone, Deserialize)]
pub struct BackendStatus {
    #[serde(default)]
    device: String,
    #[serde(default)]
    address: String,
    percentage: u8,
    #[serde(default)]
    audio: AudioState,
    #[serde(default)]
    powered_on: bool,
    #[serde(default)]
    charging: Option<ChargingState>,
    #[serde(default)]
    minutes_to_full: Option<i64>,
    #[serde(default)]
    history: Vec<HistoryPoint>,
}

#[derive(Default)]
pub struct AppModel {
    core: cosmic::Core,
    popup: Option<Id>,
    status: Option<BackendStatus>,
    error: Option<String>,
    loading: bool,
    busy: bool,
    confirm_power_off: bool,
    volume_generation: u64,
}

#[derive(Debug, Clone)]
pub enum Message {
    TogglePopup,
    PopupClosed(Id),
    Refresh,
    StatusLoaded(Result<BackendStatus, String>),
    VolumeChanged(u8),
    CommitVolume(u8, u64),
    ToggleMute,
    OpenWindow,
    RequestPowerOff,
    CancelPowerOff,
    ConfirmPowerOff,
    PowerOn,
    BackendAction(Result<String, String>),
}

fn backend_path() -> PathBuf {
    std::env::var_os("HOME")
        .map(PathBuf::from)
        .unwrap_or_default()
        .join(".local/bin/bateria-bocina")
}

fn daemon_socket_path() -> PathBuf {
    match std::env::var_os("XDG_RUNTIME_DIR") {
        Some(runtime) => PathBuf::from(runtime)
            .join("bocina-bateria")
            .join("control.sock"),
        None => {
            let uid = std::env::var("UID").unwrap_or_else(|_| "unknown".to_string());
            PathBuf::from(format!("/tmp/bocina-bateria-{uid}"))
                .join("bocina-bateria")
                .join("control.sock")
        }
    }
}

fn daemon_request(arguments: &[&str]) -> Option<Result<String, String>> {
    let request = match arguments {
        ["status"] => serde_json::json!({"command": "status", "force": false}),
        ["volume", percent] => {
            serde_json::json!({"command": "volume", "percent": percent})
        }
        ["mute", value] => serde_json::json!({"command": "mute", "value": value}),
        ["power", action] => serde_json::json!({"command": "power", "action": action}),
        ["open-window"] => serde_json::json!({"command": "open-window"}),
        _ => return None,
    };
    let mut stream = UnixStream::connect(daemon_socket_path()).ok()?;
    _ = stream.set_read_timeout(Some(Duration::from_secs(30)));
    if let Err(error) = writeln!(stream, "{request}") {
        return Some(Err(format!("No se pudo enviar la orden al daemon: {error}")));
    }
    let mut response = String::new();
    if let Err(error) = BufReader::new(stream).read_line(&mut response) {
        return Some(Err(format!("No se pudo leer la respuesta del daemon: {error}")));
    }
    let value: serde_json::Value = match serde_json::from_str(&response) {
        Ok(value) => value,
        Err(error) => return Some(Err(format!("Respuesta inválida del daemon: {error}"))),
    };
    if value.get("ok").and_then(|ok| ok.as_bool()) == Some(false) {
        return Some(Err(
            value
                .get("error")
                .and_then(|error| error.as_str())
                .unwrap_or("El daemon rechazó la orden.")
                .to_string(),
        ));
    }
    Some(Ok(value.to_string()))
}

fn run_backend(arguments: &[&str]) -> Result<String, String> {
    if let Some(response) = daemon_request(arguments) {
        return response;
    }
    let output = Command::new(backend_path())
        .arg("--api")
        .args(arguments)
        .output()
        .map_err(|error| format!("No se pudo ejecutar el backend: {error}"))?;
    let stdout = String::from_utf8_lossy(&output.stdout).trim().to_string();
    let stderr = String::from_utf8_lossy(&output.stderr).trim().to_string();
    if output.status.success() {
        Ok(stdout)
    } else if !stdout.is_empty() {
        Err(stdout)
    } else {
        Err(stderr)
    }
}

fn load_status() -> Task<cosmic::Action<Message>> {
    cosmic::task::future(async {
        let result = tokio::task::spawn_blocking(|| {
            let raw = run_backend(&["status"])?;
            serde_json::from_str::<BackendStatus>(&raw)
                .map_err(|error| format!("Respuesta inválida del backend: {error}"))
        })
        .await
        .map_err(|error| format!("La consulta se interrumpió: {error}"))
        .and_then(|result| result);
        cosmic::Action::App(Message::StatusLoaded(result))
    })
}

fn action_task(arguments: Vec<String>) -> Task<cosmic::Action<Message>> {
    cosmic::task::future(async move {
        let owned = arguments.clone();
        let result = tokio::task::spawn_blocking(move || {
            let refs: Vec<&str> = owned.iter().map(String::as_str).collect();
            run_backend(&refs)
        })
        .await
        .map_err(|error| format!("La acción se interrumpió: {error}"))
        .and_then(|result| result);
        cosmic::Action::App(Message::BackendAction(result))
    })
}

impl cosmic::Application for AppModel {
    type Executor = cosmic::executor::Default;
    type Flags = ();
    type Message = Message;

    const APP_ID: &'static str = "io.github.bocina_bateria.applet";

    fn core(&self) -> &cosmic::Core {
        &self.core
    }

    fn core_mut(&mut self) -> &mut cosmic::Core {
        &mut self.core
    }

    fn init(core: cosmic::Core, _flags: ()) -> (Self, Task<cosmic::Action<Message>>) {
        (
            Self {
                core,
                loading: true,
                ..Default::default()
            },
            load_status(),
        )
    }

    fn on_close_requested(&self, id: Id) -> Option<Message> {
        Some(Message::PopupClosed(id))
    }

    fn view(&self) -> Element<'_, Message> {
        let percentage = self.status.as_ref().map(|status| status.percentage);
        let label = percentage.map_or_else(
            || if self.loading { "…".to_string() } else { "—".to_string() },
            |percentage| format!("{percentage}%"),
        );
        widget::button::text(label)
            .class(cosmic::theme::Button::AppletIcon)
            .padding([0, self.core.applet.suggested_padding(true).1])
            .on_press(Message::TogglePopup)
            .into()
    }

    fn view_window(&self, _id: Id) -> Element<'_, Message> {
        let mut content = widget::column::with_capacity(8).spacing(12).padding(16);

        if let Some(status) = &self.status {
            content = content
                .push(widget::text::title3(status.device.clone()))
                .push(
                    widget::row::with_capacity(2)
                        .spacing(10)
                        .push(widget::text::title2(format!("{}%", status.percentage)))
                        .push(widget::text::body(format!(
                            "Volumen {}%",
                            status.audio.volume.unwrap_or(0)
                        ))),
                );

            if status.history.len() > 1 {
                let first = status.history.first().map(|point| point.percentage).unwrap_or(0);
                let last = status.history.last().map(|point| point.percentage).unwrap_or(0);
                let trend = last as i16 - first as i16;
                content = content.push(widget::text::caption(format!(
                    "Últimas 7 días · {first}% → {last}% · {trend:+}%",
                )));
            } else {
                content = content.push(widget::text::caption(
                    "El historial aparecerá después de varias lecturas",
                ));
            }

            if let Some(charging) = &status.charging {
                let duration = status.minutes_to_full.map(|minutes| {
                    if minutes >= 60 {
                        format!(" · aprox. {} h {} min", minutes / 60, minutes % 60)
                    } else {
                        format!(" · aprox. {minutes} min")
                    }
                });
                content = content.push(widget::text::body(format!(
                    "{}{}",
                    charging.label,
                    if charging.is_charging {
                        duration.unwrap_or_else(|| " · midiendo tiempo restante".to_string())
                    } else {
                        String::new()
                    }
                )));
            }

            if status.powered_on && status.audio.sink.is_some() {
                let volume = status.audio.volume.unwrap_or(35);
                content = content.push(
                    widget::row::with_capacity(3)
                        .spacing(8)
                        .align_y(cosmic::iced::Alignment::Center)
                        .push(
                            widget::button::icon(widget::icon::from_name(
                                if status.audio.muted {
                                    "audio-volume-muted-symbolic"
                                } else {
                                    "audio-volume-high-symbolic"
                                },
                            ))
                            .on_press(Message::ToggleMute),
                        )
                        .push(
                            widget::slider(0..=100, volume, Message::VolumeChanged)
                                .width(Length::Fill),
                        )
                        .push(widget::text::body(format!("{volume}%"))),
                );
            }

            content = content.push(widget::divider::horizontal::light());

            if self.confirm_power_off {
                content = content
                    .push(widget::text::body(
                        "La reproducción se detendrá. ¿Apagar la bocina?",
                    ))
                    .push(
                        widget::row::with_capacity(2)
                            .spacing(8)
                            .push(
                                widget::button::standard("Cancelar")
                                    .on_press(Message::CancelPowerOff),
                            )
                            .push(
                                widget::button::destructive("Sí, apagar")
                                    .on_press(Message::ConfirmPowerOff),
                            ),
                    );
            } else {
                content = content.push(
                    if status.powered_on {
                        widget::row::with_capacity(3)
                            .spacing(8)
                            .push(
                                widget::button::suggested("Actualizar")
                                    .on_press(Message::Refresh),
                            )
                            .push(
                                widget::button::standard("Panel completo")
                                    .on_press(Message::OpenWindow),
                            )
                            .push(
                                widget::button::destructive("Apagar")
                                    .on_press(Message::RequestPowerOff),
                            )
                    } else {
                        widget::row::with_capacity(3)
                            .spacing(8)
                            .push(
                                widget::button::suggested("Actualizar")
                                    .on_press(Message::Refresh),
                            )
                            .push(
                                widget::button::standard("Encender")
                                    .on_press(Message::PowerOn),
                            )
                            .push(
                                widget::button::standard("Panel completo")
                                    .on_press(Message::OpenWindow),
                            )
                    },
                );
            }
        } else {
            content = content
                .push(widget::text::title3("Bocina no disponible"))
                .push(widget::text::body(
                    self.error
                        .clone()
                        .unwrap_or_else(|| "Consultando la batería…".to_string()),
                ))
                .push(
                    widget::row::with_capacity(2)
                        .spacing(8)
                        .push(
                            widget::button::suggested("Reintentar").on_press(Message::Refresh),
                        )
                        .push(
                            widget::button::standard("Encender").on_press(Message::PowerOn),
                        )
                        .push(
                            widget::button::standard("Panel completo")
                                .on_press(Message::OpenWindow),
                        ),
                );
        }

        if self.busy {
            content = content.push(widget::text::caption("Enviando orden…"));
        }

        self.core.applet.popup_container(content).into()
    }

    fn subscription(&self) -> Subscription<Message> {
        cosmic::iced::time::every(Duration::from_secs(60)).map(|_| Message::Refresh)
    }

    fn update(&mut self, message: Message) -> Task<cosmic::Action<Message>> {
        match message {
            Message::TogglePopup => {
                if let Some(popup) = self.popup.take() {
                    return destroy_popup(popup);
                }
                let new_id = Id::unique();
                self.popup = Some(new_id);
                let mut settings = self.core.applet.get_popup_settings(
                    self.core.main_window_id().unwrap(),
                    new_id,
                    None,
                    None,
                    None,
                );
                settings.positioner.size_limits = Limits::NONE
                    .min_width(330.0)
                    .max_width(410.0)
                    .min_height(220.0)
                    .max_height(650.0);
                get_popup(settings)
            }
            Message::PopupClosed(id) => {
                if self.popup == Some(id) {
                    self.popup = None;
                }
                Task::none()
            }
            Message::Refresh => {
                self.loading = true;
                self.error = None;
                load_status()
            }
            Message::StatusLoaded(Ok(status)) => {
                self.loading = false;
                self.error = None;
                self.status = Some(status);
                Task::none()
            }
            Message::StatusLoaded(Err(error)) => {
                self.loading = false;
                self.error = Some(error);
                Task::none()
            }
            Message::VolumeChanged(volume) => {
                if let Some(status) = &mut self.status {
                    status.audio.volume = Some(volume);
                }
                self.volume_generation = self.volume_generation.wrapping_add(1);
                let generation = self.volume_generation;
                cosmic::task::future(async move {
                    tokio::time::sleep(Duration::from_millis(180)).await;
                    cosmic::Action::App(Message::CommitVolume(volume, generation))
                })
            }
            Message::CommitVolume(volume, generation) => {
                if generation != self.volume_generation {
                    Task::none()
                } else {
                    action_task(vec!["volume".to_string(), volume.to_string()])
                }
            }
            Message::ToggleMute => {
                let muted = self
                    .status
                    .as_ref()
                    .map(|status| status.audio.muted)
                    .unwrap_or(false);
                action_task(vec![
                    "mute".to_string(),
                    if muted { "off" } else { "on" }.to_string(),
                ])
            }
            Message::OpenWindow => action_task(vec!["open-window".to_string()]),
            Message::RequestPowerOff => {
                self.confirm_power_off = true;
                Task::none()
            }
            Message::CancelPowerOff => {
                self.confirm_power_off = false;
                Task::none()
            }
            Message::ConfirmPowerOff => {
                self.confirm_power_off = false;
                self.busy = true;
                let address = self
                    .status
                    .as_ref()
                    .map(|status| status.address.clone())
                    .unwrap_or_default();
                action_task(vec![
                    "--address".to_string(),
                    address,
                    "power".to_string(),
                    "off".to_string(),
                ])
            }
            Message::PowerOn => {
                self.busy = true;
                action_task(vec!["power".to_string(), "on".to_string()])
            }
            Message::BackendAction(result) => {
                self.busy = false;
                match result {
                    Ok(_) => {
                        self.error = None;
                        load_status()
                    }
                    Err(error) => {
                        self.error = Some(error);
                        Task::none()
                    }
                }
            }
        }
    }

    fn style(&self) -> Option<cosmic::iced::theme::Style> {
        Some(cosmic::applet::style())
    }
}

