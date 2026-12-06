"""Charging state and time-to-full estimation for Ultimate Ears speakers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Iterable

from bocina_cpc import CpcSession


FEATURE_BATTERY = 0x0104
CHARGING_STATES = {
    0: "not_charging",
    1: "slow_charging",
    2: "fast_charging",
    3: "fully_charged",
    4: "charging_error",
}
CHARGING_LABELS = {
    0: "No está cargando",
    1: "Cargando lentamente",
    2: "Cargando rápidamente",
    3: "Carga completa",
    4: "Error de carga",
}


@dataclass(frozen=True)
class ChargingInfo:
    battery_level: int
    user_soc: int
    charging_code: int

    @property
    def state(self) -> str:
        return CHARGING_STATES.get(self.charging_code, "unknown")

    @property
    def label(self) -> str:
        return CHARGING_LABELS.get(self.charging_code, "Estado de carga desconocido")

    @property
    def is_charging(self) -> bool:
        return self.charging_code in (1, 2)

    def as_dict(self) -> dict[str, object]:
        return {
            "battery_level": self.battery_level,
            "user_soc": self.user_soc,
            "code": self.charging_code,
            "state": self.state,
            "label": self.label,
            "is_charging": self.is_charging,
        }


def decode_charging_info(payload: bytes) -> ChargingInfo:
    if len(payload) < 3:
        raise ValueError("La respuesta de batería CPC está incompleta.")
    return ChargingInfo(payload[0], payload[1], payload[2])


def read_charging_info(address: str, timeout: float = 8) -> ChargingInfo:
    with CpcSession.connect(address, timeout=timeout) as session:
        index = session.feature_index(FEATURE_BATTERY)
        return decode_charging_info(session.request(index, 0))


def estimate_minutes_to_full(
    samples: Iterable[tuple[datetime, int, int]],
    percentage: int,
    charging_code: int,
    *,
    now: datetime | None = None,
) -> int | None:
    if charging_code == 3:
        return 0
    if charging_code not in (1, 2):
        return None

    current_time = now or datetime.now()
    recent = [
        (timestamp, level, code)
        for timestamp, level, code in samples
        if code in (1, 2)
        and current_time - timestamp <= timedelta(hours=6)
        and level < 100
    ]
    recent.append((current_time, percentage, charging_code))
    if len(recent) < 2:
        return None

    first_time, first_level, _ = recent[0]
    elapsed_hours = (current_time - first_time).total_seconds() / 3600
    gained = percentage - first_level
    if elapsed_hours < 0.25 or gained < 1:
        return None

    percent_per_hour = gained / elapsed_hours
    if percent_per_hour <= 0:
        return None
    minutes = round((100 - percentage) / percent_per_hour * 60)
    return max(1, min(minutes, 24 * 60))

