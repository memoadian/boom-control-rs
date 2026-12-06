use std::future::Future;
use std::sync::Mutex;

use anyhow::{Result, bail};
use bocina_core::PowerAction;
use bocina_core::power::PowerPriority;
use tokio::sync::{Mutex as AsyncMutex, watch};

pub struct OperationGate {
    exclusive: AsyncMutex<()>,
    priority: Mutex<PowerPriority>,
    power_events: watch::Sender<()>,
    off_events: watch::Sender<()>,
}

impl Default for OperationGate {
    fn default() -> Self {
        Self {
            exclusive: AsyncMutex::new(()),
            priority: Mutex::default(),
            power_events: watch::Sender::new(()),
            off_events: watch::Sender::new(()),
        }
    }
}

impl OperationGate {
    pub async fn read<T>(&self, operation: impl Future<Output = Result<T>>) -> Result<T> {
        let mut power_events = self.power_events.subscribe();
        let Some(ticket) = self.priority.lock().unwrap().begin_read() else {
            bail!("Hay una orden de energía en curso.");
        };
        tokio::select! {
            biased;
            _ = power_events.changed() => bail!("Operación cancelada por una orden de energía."),
            result = async {
                let _exclusive = self.exclusive.lock().await;
                if !self.priority.lock().unwrap().is_current(ticket) {
                    bail!("Operación cancelada por una orden de energía.");
                }
                operation.await
            } => result,
        }
    }

    pub async fn power<T>(
        &self,
        action: PowerAction,
        operation: impl Future<Output = Result<T>>,
    ) -> Result<T> {
        let mut off_events = self.off_events.subscribe();
        self.priority.lock().unwrap().queue_power();
        let _pending = PendingPower(&self.priority);
        self.power_events.send_replace(());
        if action == PowerAction::Off {
            self.off_events.send_replace(());
            let _exclusive = self.exclusive.lock().await;
            return operation.await;
        }
        tokio::select! {
            biased;
            _ = off_events.changed() => bail!("Encendido cancelado por una orden de apagado."),
            result = async {
                let _exclusive = self.exclusive.lock().await;
                operation.await
            } => result,
        }
    }
}

struct PendingPower<'a>(&'a Mutex<PowerPriority>);

impl Drop for PendingPower<'_> {
    fn drop(&mut self) {
        self.0.lock().unwrap().finish_power();
    }
}

#[cfg(test)]
mod tests {
    use std::future::pending;
    use std::time::Duration;

    use tokio::sync::oneshot;
    use tokio::time::timeout;

    use super::*;

    #[tokio::test]
    async fn power_can_cancel_a_slow_read_before_starting_bluetooth_work() {
        let gate = OperationGate::default();
        let (started, reading) = oneshot::channel();
        let probe = gate.read(async {
            started.send(()).unwrap();
            pending::<Result<()>>().await
        });
        let power = async {
            reading.await.unwrap();
            gate.power(PowerAction::Off, async { Ok(40) }).await
        };
        let (read, power) = timeout(Duration::from_secs(1), async { tokio::join!(probe, power) })
            .await
            .unwrap();
        assert!(read.unwrap_err().to_string().contains("cancelada"));
        assert_eq!(power.unwrap(), 40);
        assert_eq!(gate.read(async { Ok(21) }).await.unwrap(), 21);
    }

    #[tokio::test]
    async fn shutdown_interrupts_an_on_operation_waiting_for_reconnection() {
        let gate = OperationGate::default();
        let (started, reconnecting) = oneshot::channel();
        let wake = gate.power(PowerAction::On, async {
            started.send(()).unwrap();
            pending::<Result<()>>().await
        });
        let off = async {
            reconnecting.await.unwrap();
            gate.power(PowerAction::Off, async { Ok(()) }).await
        };
        let (wake, off) = timeout(Duration::from_secs(1), async { tokio::join!(wake, off) })
            .await
            .unwrap();
        assert!(wake.unwrap_err().to_string().contains("cancelado"));
        assert!(off.is_ok());
    }

    #[tokio::test]
    async fn cancelled_power_does_not_leave_battery_reads_blocked() {
        let gate = OperationGate::default();
        let power = gate.power(PowerAction::Off, pending::<Result<()>>());
        assert!(timeout(Duration::from_millis(20), power).await.is_err());
        assert!(gate.read(async { Ok(()) }).await.is_ok());
    }
}
