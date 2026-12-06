use std::fmt;

use chrono::{NaiveDateTime, TimeDelta};

use crate::{ChargingState, HistoryPoint};

const FULL: u8 = 100;

pub fn decode_battery_percentage(payload: &[u8]) -> Option<u8> {
    match payload {
        [percentage] if *percentage <= FULL => Some(*percentage),
        _ => None,
    }
}

#[derive(Debug, Eq, PartialEq)]
pub enum BatteryError {
    IncompleteReply,
    InvalidPercentage(u8),
}

impl fmt::Display for BatteryError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::IncompleteReply => f.write_str("La respuesta de batería CPC está incompleta."),
            Self::InvalidPercentage(value) => write!(f, "Porcentaje de batería inválido: {value}"),
        }
    }
}

impl std::error::Error for BatteryError {}

pub fn decode_charging_info(payload: &[u8]) -> Result<ChargingState, BatteryError> {
    let &[battery_level, user_soc, code, ..] = payload else {
        return Err(BatteryError::IncompleteReply);
    };
    if battery_level > FULL {
        return Err(BatteryError::InvalidPercentage(battery_level));
    }
    let (state, label) = match code {
        0 => ("not_charging", "No está cargando"),
        1 => ("slow_charging", "Cargando lentamente"),
        2 => ("fast_charging", "Cargando rápidamente"),
        3 => ("fully_charged", "Carga completa"),
        4 => ("charging_error", "Error de carga"),
        _ => ("unknown", "Estado de carga desconocido"),
    };
    Ok(ChargingState {
        battery_level,
        user_soc,
        code,
        state: state.into(),
        label: label.into(),
        is_charging: is_charging(code),
    })
}

fn is_charging(code: u8) -> bool {
    matches!(code, 1 | 2)
}

/// Estimate from the selected speaker's history and current charging state.
pub fn estimate_minutes_to_full<'a>(
    samples: impl IntoIterator<Item = &'a HistoryPoint>,
    percentage: u8,
    code: u8,
    now: NaiveDateTime,
) -> Option<u32> {
    if percentage > FULL {
        return None;
    }
    if code == 3 {
        return Some(0);
    }
    if !is_charging(code) {
        return None;
    }

    let first = samples
        .into_iter()
        .filter(|point| {
            let age = now - point.timestamp;
            age >= TimeDelta::zero()
                && age <= TimeDelta::hours(6)
                && point.percentage < FULL
                && point.charging_code.is_some_and(is_charging)
        })
        .min_by_key(|point| point.timestamp)?;
    let elapsed = now - first.timestamp;
    let gained = percentage.checked_sub(first.percentage)?;
    if elapsed < TimeDelta::minutes(15) || gained == 0 {
        return None;
    }
    let percent_per_hour = f64::from(gained) / (elapsed.as_seconds_f64() / 3600.0);
    let minutes = f64::from(FULL - percentage) / percent_per_hour * 60.0;
    Some(minutes.round_ties_even().clamp(1.0, 1440.0) as u32)
}
