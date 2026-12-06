//! Session power rules and arbitration, separate from logind and Bluetooth.

use std::collections::HashMap;
use std::time::{Duration, Instant};

use crate::PowerAction;

const DUPLICATE_WINDOW: Duration = Duration::from_secs(3);
const POWER_OFF_BUDGET: Duration = Duration::from_secs(3);

#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq)]
pub enum SessionEvent {
    Started,
    Locked,
    Unlocked,
    Suspending,
    Resumed,
    ShuttingDown,
    ShutdownCancelled,
    Stopping,
    AudioIdle,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum DelayGuard {
    Sleep,
    Shutdown,
}

#[derive(Debug, Eq, PartialEq)]
pub struct PowerRequest {
    pub action: PowerAction,
    pub event: SessionEvent,
    /// The adapter releases this guard when the request finishes, including on error.
    pub release_guard: Option<DelayGuard>,
}

#[derive(Default)]
pub struct SessionPower {
    last_request: HashMap<SessionEvent, Instant>,
    stopping: bool,
}

impl SessionPower {
    pub fn request(&mut self, event: SessionEvent, now: Instant) -> Option<PowerRequest> {
        if self.stopping {
            return None;
        }
        let (action, release_guard) = match event {
            SessionEvent::Locked => return None,
            SessionEvent::Started
            | SessionEvent::Unlocked
            | SessionEvent::Resumed
            | SessionEvent::ShutdownCancelled => (PowerAction::On, None),
            SessionEvent::Suspending => (PowerAction::Off, Some(DelayGuard::Sleep)),
            SessionEvent::ShuttingDown => (PowerAction::Off, Some(DelayGuard::Shutdown)),
            SessionEvent::Stopping | SessionEvent::AudioIdle => (PowerAction::Off, None),
        };
        if self
            .last_request
            .get(&event)
            .is_some_and(|last| now.duration_since(*last) < DUPLICATE_WINDOW)
        {
            return None;
        }
        self.last_request.insert(event, now);
        // A reversal ends the previous transition. The next real transition
        // must not be mistaken for a duplicate, even inside the window.
        let previous = match event {
            SessionEvent::Resumed => Some(SessionEvent::Suspending),
            SessionEvent::Suspending => Some(SessionEvent::Resumed),
            SessionEvent::ShutdownCancelled => Some(SessionEvent::ShuttingDown),
            SessionEvent::ShuttingDown => Some(SessionEvent::ShutdownCancelled),
            _ => None,
        };
        if let Some(previous) = previous {
            self.last_request.remove(&previous);
        }
        self.stopping = event == SessionEvent::Stopping;
        Some(PowerRequest {
            action,
            event,
            release_guard,
        })
    }
}

/// One deadline shared between discovery, connection, CPC commands and fallback.
pub struct PowerOffBudget {
    deadline: Instant,
}

impl PowerOffBudget {
    pub fn new(now: Instant) -> Self {
        Self {
            deadline: now + POWER_OFF_BUDGET,
        }
    }

    pub fn remaining(&self, now: Instant) -> Option<Duration> {
        self.deadline
            .checked_duration_since(now)
            .filter(|remaining| !remaining.is_zero())
    }
}

#[derive(Clone, Copy)]
pub struct ReadTicket(u64);

/// Once power is requested, cancel the current read and defer new reads until
/// all power requests have finished. Adapters must also stop the underlying I/O.
#[derive(Default)]
pub struct PowerPriority {
    generation: u64,
    pending_power: usize,
}

impl PowerPriority {
    pub fn begin_read(&self) -> Option<ReadTicket> {
        (self.pending_power == 0).then_some(ReadTicket(self.generation))
    }

    pub fn is_current(&self, ticket: ReadTicket) -> bool {
        self.pending_power == 0 && ticket.0 == self.generation
    }

    pub fn queue_power(&mut self) {
        self.pending_power += 1;
        self.generation = self.generation.wrapping_add(1);
    }

    pub fn finish_power(&mut self) {
        self.pending_power = self
            .pending_power
            .checked_sub(1)
            .expect("no power request to finish");
    }
}
