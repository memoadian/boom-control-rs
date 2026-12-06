//! Compatible history and alert data; storage and notifications belong to the daemon.

use std::collections::{BTreeMap, BTreeSet};
use std::io::{self, BufRead, Write};

use chrono::{NaiveDateTime, TimeDelta};
use serde::{Deserialize, Serialize};

use crate::HistoryPoint;

#[derive(Default)]
pub struct History {
    points: Vec<HistoryPoint>,
}

impl History {
    pub fn from_jsonl(reader: impl BufRead) -> io::Result<Self> {
        let mut points = Vec::new();
        for line in reader.split(b'\n') {
            if let Ok(point) = serde_json::from_slice(&line?) {
                points.push(point);
            }
        }
        Ok(Self { points })
    }

    pub fn write_jsonl(&self, mut writer: impl Write) -> io::Result<()> {
        for point in &self.points {
            serde_json::to_writer(&mut writer, point)?;
            writer.write_all(b"\n")?;
        }
        Ok(())
    }

    pub fn recent(
        &self,
        now: NaiveDateTime,
        days: i32,
        address: Option<&str>,
    ) -> Vec<&HistoryPoint> {
        let age_limit = TimeDelta::days(i64::from(days.max(1)));
        let mut points: Vec<_> = self
            .points
            .iter()
            .filter(|point| {
                now - point.timestamp <= age_limit
                    && address.is_none_or(|address| point.address == address)
            })
            .collect();
        points.sort_by_key(|point| point.timestamp);
        points
    }

    pub fn record(&mut self, point: HistoryPoint) -> bool {
        let latest = self
            .points
            .iter()
            .rfind(|existing| existing.address == point.address);
        if latest.is_some_and(|latest| {
            let elapsed = point.timestamp - latest.timestamp;
            latest.percentage == point.percentage
                && elapsed >= TimeDelta::zero()
                && elapsed < TimeDelta::minutes(5)
        }) {
            return false;
        }
        self.points
            .retain(|existing| point.timestamp - existing.timestamp <= TimeDelta::days(30));
        self.points.push(point);
        true
    }
}

const ALERT_LEVELS: [u8; 3] = [5, 15, 30];

pub fn crossed_alert_level(previous: Option<u8>, current: u8) -> Option<u8> {
    if current >= 30 {
        return None;
    }
    ALERT_LEVELS
        .into_iter()
        .find(|&level| current <= level && previous.is_none_or(|previous| previous > level))
}

#[derive(Clone, Default, Deserialize, Serialize)]
struct DeviceAlerts {
    last_percentage: Option<u8>,
    #[serde(default)]
    notified_levels: BTreeSet<u8>,
    updated_at: Option<NaiveDateTime>,
}

#[derive(Clone, Default, Deserialize, Serialize)]
#[serde(transparent)]
pub struct Alerts(BTreeMap<String, DeviceAlerts>);

pub struct Alert {
    pub level: u8,
    pub title: &'static str,
    pub body: String,
}

impl Alerts {
    /// Record delivery intent so a failed desktop notification is not retried on each read.
    pub fn evaluate(&mut self, point: &HistoryPoint) -> Option<Alert> {
        let device = self.0.entry(point.address.clone()).or_default();
        let level = crossed_alert_level(device.last_percentage, point.percentage);
        device.last_percentage = Some(point.percentage);
        device.updated_at = Some(point.timestamp);
        if point.percentage > 35 {
            device.notified_levels.clear();
        }
        let level = level.filter(|level| device.notified_levels.insert(*level))?;
        let (title, advice) = if level == 5 {
            ("Batería crítica", "Conéctala ahora.")
        } else {
            ("Batería baja", "Conviene cargarla.")
        };
        Some(Alert {
            level,
            title,
            body: format!(
                "{} tiene {}% de batería. {advice}",
                point.name, point.percentage
            ),
        })
    }
}
