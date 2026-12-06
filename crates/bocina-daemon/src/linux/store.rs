use std::fs::{self, File};
use std::io::{self, BufReader};
use std::os::unix::fs::DirBuilderExt;
use std::path::{Path, PathBuf};

use anyhow::{Context, Result};
use bocina_core::HistoryPoint;
use bocina_core::state::{Alert, Alerts, History};
use tempfile::NamedTempFile;

pub struct Store {
    directory: PathBuf,
    pub history: History,
    alerts: Alerts,
    history_dirty: bool,
}

impl Store {
    pub fn open(directory: PathBuf) -> Result<Self> {
        fs::DirBuilder::new()
            .recursive(true)
            .mode(0o700)
            .create(&directory)?;
        let history = match open_if_exists(&directory.join("history.jsonl"))? {
            Some(file) => History::from_jsonl(BufReader::new(file))?,
            None => History::default(),
        };
        let alerts = match open_if_exists(&directory.join("alerts.json"))? {
            Some(file) => serde_json::from_reader(BufReader::new(file))
                .context("No se pudo leer alerts.json.")?,
            None => Alerts::default(),
        };
        Ok(Self {
            directory,
            history,
            alerts,
            history_dirty: false,
        })
    }

    pub fn record(&mut self, point: HistoryPoint) -> Result<Option<Alert>> {
        let mut alerts = self.alerts.clone();
        let alert = alerts.evaluate(&point);
        self.history_dirty |= self.history.record(point);
        if self.history_dirty {
            self.replace("history.jsonl", |file| self.history.write_jsonl(file))?;
            self.history_dirty = false;
        }
        self.replace("alerts.json", |file| {
            serde_json::to_writer(file, &alerts)?;
            Ok(())
        })?;
        self.alerts = alerts;
        Ok(alert)
    }

    fn replace(&self, name: &str, write: impl FnOnce(&mut File) -> io::Result<()>) -> Result<()> {
        let mut temporary = NamedTempFile::new_in(&self.directory)?;
        write(temporary.as_file_mut())?;
        temporary.as_file().sync_all()?;
        temporary.persist(self.directory.join(name))?;
        Ok(())
    }
}

fn open_if_exists(path: &Path) -> io::Result<Option<File>> {
    match File::open(path) {
        Ok(file) => Ok(Some(file)),
        Err(error) if error.kind() == io::ErrorKind::NotFound => Ok(None),
        Err(error) => Err(error),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn reading(percentage: u8) -> HistoryPoint {
        HistoryPoint {
            timestamp: "2026-01-31T12:00:00".parse().unwrap(),
            percentage,
            address: "02:00:00:00:00:01".into(),
            name: "BOOM 4 (simulada)".into(),
            charging_code: None,
        }
    }

    #[test]
    fn reopens_compatible_state_without_repeating_an_alert() {
        let temporary = tempfile::tempdir().unwrap();
        let path = temporary.path().join("pilot");
        let mut store = Store::open(path.clone()).unwrap();
        assert!(store.record(reading(31)).unwrap().is_none());
        assert_eq!(store.record(reading(29)).unwrap().unwrap().level, 30);
        drop(store);

        let mut store = Store::open(path.clone()).unwrap();
        assert!(store.record(reading(29)).unwrap().is_none());
        assert_eq!(
            fs::read_to_string(path.join("history.jsonl"))
                .unwrap()
                .lines()
                .count(),
            2
        );
    }

    #[test]
    fn a_failed_history_write_can_be_retried_without_losing_the_sample() {
        let temporary = tempfile::tempdir().unwrap();
        let path = temporary.path().join("pilot");
        let mut store = Store::open(path.clone()).unwrap();
        let history = path.join("history.jsonl");
        fs::create_dir(&history).unwrap();
        assert!(store.record(reading(29)).is_err());
        fs::remove_dir(&history).unwrap();
        assert_eq!(store.record(reading(29)).unwrap().unwrap().level, 30);
        assert_eq!(fs::read_to_string(history).unwrap().lines().count(), 1);
    }
}
