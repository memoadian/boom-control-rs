//! Protocol and speaker logic shared by the daemon and clients, without hardware I/O.

pub mod audio;
pub mod battery;
pub mod cpc;
pub mod power;
pub mod state;

use chrono::NaiveDateTime;
use serde::{Deserialize, Deserializer, Serialize};

pub const SERVICE_SOCKET: &str = "boom-control-rs/control.sock";

#[derive(Debug, Deserialize, Serialize)]
#[serde(tag = "command", rename_all = "snake_case")]
pub enum Command {
    Ping,
    Status {
        #[serde(default)]
        force: bool,
        address: Option<String>,
    },
    Refresh {
        address: Option<String>,
    },
    Volume {
        #[serde(deserialize_with = "deserialize_percent")]
        percent: i64,
        address: Option<String>,
    },
    Mute {
        value: MuteAction,
        address: Option<String>,
    },
    Power {
        action: PowerAction,
        address: Option<String>,
    },
    EnsureOn {
        reason: Option<String>,
    },
    EnsureOff {
        reason: Option<String>,
    },
    #[serde(rename = "open-window")]
    OpenWindow,
    Shutdown,
}

#[derive(Clone, Copy, Debug, Deserialize, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum MuteAction {
    On,
    Off,
    Toggle,
}

#[derive(Clone, Copy, Debug, Deserialize, Eq, PartialEq, Serialize)]
#[serde(rename_all = "lowercase")]
pub enum PowerAction {
    On,
    Off,
}

fn deserialize_percent<'de, D: Deserializer<'de>>(deserializer: D) -> Result<i64, D::Error> {
    // GTK sends a number; the existing COSMIC applet sends a decimal string.
    #[derive(Deserialize)]
    #[serde(untagged)]
    enum Percent {
        Number(i64),
        Text(String),
    }

    match Percent::deserialize(deserializer)? {
        Percent::Number(number) => Ok(number),
        Percent::Text(text) => text.trim().parse().map_err(serde::de::Error::custom),
    }
}

#[derive(Clone, Debug, Default, Deserialize, Serialize)]
pub struct AudioState {
    pub sink: Option<String>,
    pub volume: Option<u8>,
    pub muted: bool,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct ChargingState {
    pub battery_level: u8,
    pub user_soc: u8,
    pub code: u8,
    pub state: String,
    pub label: String,
    pub is_charging: bool,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct HistoryPoint {
    pub timestamp: NaiveDateTime,
    pub percentage: u8,
    pub address: String,
    pub name: String,
    pub charging_code: Option<u8>,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct Status {
    pub ok: bool,
    pub device: String,
    pub address: String,
    pub percentage: u8,
    pub read_at: String,
    pub source: String,
    pub audio: AudioState,
    pub powered_on: bool,
    pub charging: Option<ChargingState>,
    pub minutes_to_full: Option<u32>,
    pub history: Vec<HistoryPoint>,
}
