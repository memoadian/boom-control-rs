// SPDX-License-Identifier: MPL-2.0

use std::time::Duration;

use bocina_client::Client;
use bocina_core::{Command, MuteAction, PowerAction, Status};
use cosmic::iced::platform_specific::shell::wayland::commands::popup::{destroy_popup, get_popup};
use cosmic::iced::{Length, Limits, Subscription, Task, window::Id};
use cosmic::prelude::*;
use cosmic::widget;

#[derive(Default)]
pub struct AppModel {
    core: cosmic::Core,
    popup: Option<Id>,
    status: Option<Status>,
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
    Tick,
    StatusLoaded(Result<Status, String>),
    VolumeChanged(u8),
    CommitVolume(u8, u64),
    ToggleMute,
    OpenWindow,
    RequestPowerOff,
    CancelPowerOff,
    ConfirmPowerOff,
    PowerOn,
    BackendAction(Result<(), String>),
    WindowOpened(Result<(), String>),
}

fn load_status(force: bool) -> Task<cosmic::Action<Message>> {
    cosmic::task::future(async move {
        let result = tokio::task::spawn_blocking(move || {
            Client::from_env()
                .and_then(|client| client.status(force))
                .map_err(|error| format!("{error:#}"))
        })
        .await
        .map_err(|error| format!("La consulta se interrumpió: {error}"))
        .and_then(|result| result);
        cosmic::Action::App(Message::StatusLoaded(result))
    })
}

fn action_task(command: Command) -> Task<cosmic::Action<Message>> {
    cosmic::task::future(async move {
        let result = tokio::task::spawn_blocking(move || {
            Client::from_env()
                .and_then(|client| client.request(&command))
                .map(|_| ())
                .map_err(|error| format!("{error:#}"))
        })
        .await
        .map_err(|error| format!("La acción se interrumpió: {error}"))
        .and_then(|result| result);
        cosmic::Action::App(Message::BackendAction(result))
    })
}

fn open_window() -> Task<cosmic::Action<Message>> {
    cosmic::task::future(async {
        let result = launch_window().map_err(|error| format!("No se pudo abrir el panel: {error}"));
        cosmic::Action::App(Message::WindowOpened(result))
    })
}

fn launch_window() -> Result<(), Box<dyn std::error::Error>> {
    let client = Client::from_env()?;
    let executable = std::env::var_os("BOOM_CONTROL_GTK").unwrap_or_else(|| "boom-control".into());
    let mut child = tokio::process::Command::new(executable)
        .arg("--socket")
        .arg(client.socket())
        .env_remove("GDK_BACKEND")
        .spawn()?;
    tokio::spawn(async move {
        let _ = child.wait().await;
    });
    Ok(())
}

impl cosmic::Application for AppModel {
    type Executor = cosmic::executor::Default;
    type Flags = ();
    type Message = Message;

    const APP_ID: &'static str = "io.github.memoadian.boom_control.Applet";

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
            load_status(false),
        )
    }

    fn on_close_requested(&self, id: Id) -> Option<Message> {
        Some(Message::PopupClosed(id))
    }

    fn view(&self) -> Element<'_, Message> {
        let percentage = self.status.as_ref().map(|status| status.percentage);
        let label = percentage.map_or_else(
            || {
                if self.loading {
                    "…".to_string()
                } else {
                    "—".to_string()
                }
            },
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
                let first = status
                    .history
                    .first()
                    .map(|point| point.percentage)
                    .unwrap_or(0);
                let last = status
                    .history
                    .last()
                    .map(|point| point.percentage)
                    .unwrap_or(0);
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
                            widget::button::icon(widget::icon::from_name(if status.audio.muted {
                                "audio-volume-muted-symbolic"
                            } else {
                                "audio-volume-high-symbolic"
                            }))
                            .on_press(Message::ToggleMute),
                        )
                        .push(
                            widget::slider(0..=100, volume.min(100), Message::VolumeChanged)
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
                content = content.push(if status.powered_on {
                    widget::row::with_capacity(3)
                        .spacing(8)
                        .push(widget::button::suggested("Actualizar").on_press(Message::Refresh))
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
                        .push(widget::button::suggested("Actualizar").on_press(Message::Refresh))
                        .push(widget::button::standard("Encender").on_press(Message::PowerOn))
                        .push(
                            widget::button::standard("Panel completo")
                                .on_press(Message::OpenWindow),
                        )
                });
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
                        .push(widget::button::suggested("Reintentar").on_press(Message::Refresh))
                        .push(widget::button::standard("Encender").on_press(Message::PowerOn))
                        .push(
                            widget::button::standard("Panel completo")
                                .on_press(Message::OpenWindow),
                        ),
                );
        }

        if self.busy {
            content = content.push(widget::text::caption("Enviando orden…"));
        }
        if let (Some(_), Some(error)) = (&self.status, &self.error) {
            content = content.push(widget::text::caption(error.clone()));
        }

        self.core.applet.popup_container(content).into()
    }

    fn subscription(&self) -> Subscription<Message> {
        cosmic::iced::time::every(Duration::from_secs(60)).map(|_| Message::Tick)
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
            Message::Refresh | Message::Tick if !self.loading && !self.busy => {
                self.loading = true;
                self.error = None;
                load_status(matches!(message, Message::Refresh))
            }
            Message::Refresh | Message::Tick => Task::none(),
            Message::StatusLoaded(Ok(status)) => {
                self.loading = false;
                self.error = None;
                self.status = Some(status);
                Task::none()
            }
            Message::StatusLoaded(Err(error)) => {
                self.loading = false;
                self.status = None;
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
                if self.busy || generation != self.volume_generation {
                    Task::none()
                } else {
                    action_task(Command::Volume {
                        percent: i64::from(volume),
                        address: None,
                    })
                }
            }
            Message::ToggleMute => {
                if self.busy {
                    Task::none()
                } else {
                    action_task(Command::Mute {
                        value: MuteAction::Toggle,
                        address: None,
                    })
                }
            }
            Message::OpenWindow => open_window(),
            Message::RequestPowerOff => {
                self.confirm_power_off = true;
                Task::none()
            }
            Message::CancelPowerOff => {
                self.confirm_power_off = false;
                Task::none()
            }
            Message::ConfirmPowerOff if !self.busy => {
                self.confirm_power_off = false;
                self.busy = true;
                action_task(Command::Power {
                    action: PowerAction::Off,
                    address: None,
                })
            }
            Message::PowerOn if !self.busy => {
                self.busy = true;
                action_task(Command::Power {
                    action: PowerAction::On,
                    address: None,
                })
            }
            Message::ConfirmPowerOff | Message::PowerOn => Task::none(),
            Message::BackendAction(result) => {
                self.busy = false;
                match result {
                    Ok(_) => {
                        self.error = None;
                        self.loading = true;
                        load_status(false)
                    }
                    Err(error) => {
                        self.error = Some(error);
                        Task::none()
                    }
                }
            }
            Message::WindowOpened(result) => {
                if let Err(error) = result {
                    self.error = Some(error);
                }
                Task::none()
            }
        }
    }

    fn style(&self) -> Option<cosmic::iced::theme::Style> {
        Some(cosmic::applet::style())
    }
}
