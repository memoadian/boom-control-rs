"""Battery history and threshold-alert state."""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
import time
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable

from bocina_bateria import Reading


ALERT_LEVELS = (5, 15, 30)


@dataclass(frozen=True)
class HistoryPoint:
    timestamp: datetime
    percentage: int
    address: str
    name: str
    charging_code: int | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp.isoformat(timespec="seconds"),
            "percentage": self.percentage,
            "address": self.address,
            "name": self.name,
            "charging_code": self.charging_code,
        }


def state_directory(override: str | Path | None = None) -> Path:
    if override is not None:
        return Path(override)
    configured = os.environ.get("BOCINA_BATERIA_STATE_DIR")
    if configured:
        return Path(configured)
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "bocina-bateria"


def _ensure_directory(directory: Path) -> None:
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)


def _locked(directory: Path):
    _ensure_directory(directory)
    lock = (directory / "state.lock").open("w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    return lock


def _read_history_file(path: Path) -> list[HistoryPoint]:
    points: list[HistoryPoint] = []
    if not path.exists():
        return points
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            payload = json.loads(line)
            points.append(
                HistoryPoint(
                    timestamp=datetime.fromisoformat(payload["timestamp"]),
                    percentage=int(payload["percentage"]),
                    address=str(payload["address"]),
                    name=str(payload["name"]),
                    charging_code=(
                        int(payload["charging_code"])
                        if payload.get("charging_code") is not None
                        else None
                    ),
                )
            )
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            continue
    return points


def load_history(
    days: int = 7,
    *,
    directory: str | Path | None = None,
    address: str | None = None,
) -> list[HistoryPoint]:
    state_dir = state_directory(directory)
    cutoff = datetime.now() - timedelta(days=max(1, days))
    points = [
        point
        for point in _read_history_file(state_dir / "history.jsonl")
        if point.timestamp >= cutoff and (address is None or point.address == address)
    ]
    return sorted(points, key=lambda point: point.timestamp)


def record_reading(
    reading: Reading,
    *,
    directory: str | Path | None = None,
    minimum_interval: timedelta = timedelta(minutes=5),
    retention: timedelta = timedelta(days=30),
    charging_code: int | None = None,
) -> bool:
    state_dir = state_directory(directory)
    lock = _locked(state_dir)
    try:
        history_path = state_dir / "history.jsonl"
        points = _read_history_file(history_path)
        same_device = [point for point in points if point.address == reading.device.address]
        if same_device:
            latest = same_device[-1]
            elapsed = reading.read_at - latest.timestamp
            if (
                0 <= elapsed.total_seconds() < minimum_interval.total_seconds()
                and latest.percentage == reading.percentage
            ):
                return False

        cutoff = reading.read_at - retention
        kept = [point for point in points if point.timestamp >= cutoff]
        kept.append(
            HistoryPoint(
                timestamp=reading.read_at,
                percentage=reading.percentage,
                address=reading.device.address,
                name=reading.device.name,
                charging_code=charging_code,
            )
        )
        temporary = history_path.with_suffix(".tmp")
        temporary.write_text(
            "".join(json.dumps(point.as_dict(), ensure_ascii=False) + "\n" for point in kept),
            encoding="utf-8",
        )
        temporary.replace(history_path)

        speaker_path = state_dir / "speaker.json"
        speaker_temporary = speaker_path.with_suffix(".tmp")
        speaker_temporary.write_text(
            json.dumps(
                {
                    "address": reading.device.address,
                    "name": reading.device.name,
                    "updated_at": reading.read_at.isoformat(timespec="seconds"),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        speaker_temporary.replace(speaker_path)
        return True
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def crossed_alert_level(previous: int | None, current: int) -> int | None:
    if current >= ALERT_LEVELS[-1]:
        return None
    crossed = [level for level in ALERT_LEVELS if current <= level]
    if previous is None:
        return min(crossed) if crossed else None
    crossed = [
        level
        for level in crossed
        if previous > level
    ]
    return min(crossed) if crossed else None


def evaluate_alerts(
    reading: Reading,
    notifier: Callable[[int, str, str], None],
    *,
    directory: str | Path | None = None,
) -> int | None:
    state_dir = state_directory(directory)
    lock = _locked(state_dir)
    try:
        state_path = state_dir / "alerts.json"
        try:
            all_state = json.loads(state_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, TypeError):
            all_state = {}
        device_state = all_state.get(reading.device.address, {})
        previous = device_state.get("last_percentage")
        notified = set(device_state.get("notified_levels", []))
        current = reading.percentage

        if current > ALERT_LEVELS[-1] + 5:
            notified.clear()

        level = crossed_alert_level(previous, current)
        if level is not None and level not in notified:
            icon = "battery-empty-symbolic" if level == 5 else "battery-low-symbolic"
            title = "Batería crítica" if level == 5 else "Batería baja"
            body = (
                f"{reading.device.name} tiene {current}% de batería."
                + (" Conéctala ahora." if level <= 5 else " Conviene cargarla.")
            )
            try:
                notifier(level, title, body)
            except Exception:
                # A missing notification daemon must not turn a valid battery read
                # into a failed hardware query.
                pass
            finally:
                notified.add(level)
        else:
            level = None

        all_state[reading.device.address] = {
            "last_percentage": current,
            "notified_levels": sorted(notified),
            "updated_at": reading.read_at.isoformat(timespec="seconds"),
        }
        temporary = state_path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(all_state, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        temporary.replace(state_path)
        return level
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def history_as_dicts(points: Iterable[HistoryPoint]) -> list[dict[str, Any]]:
    return [point.as_dict() for point in points]


@contextmanager
def status_cache_lock(directory: str | Path | None = None):
    state_dir = state_directory(directory)
    _ensure_directory(state_dir)
    lock = (state_dir / "status-cache.lock").open("w")
    fcntl.flock(lock, fcntl.LOCK_EX)
    try:
        yield state_dir
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def load_cached_status(
    directory: str | Path | None = None,
    *,
    max_age: float = 25,
) -> dict[str, Any] | None:
    path = state_directory(directory) / "status-cache.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if time.time() - float(payload.pop("_cached_at")) <= max_age:
            return payload
    except (FileNotFoundError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None
    return None


def save_cached_status(
    payload: dict[str, Any],
    directory: str | Path | None = None,
) -> None:
    state_dir = state_directory(directory)
    path = state_dir / "status-cache.json"
    temporary = path.with_suffix(".tmp")
    cached = dict(payload)
    cached["_cached_at"] = time.time()
    temporary.write_text(json.dumps(cached, ensure_ascii=False), encoding="utf-8")
    temporary.replace(path)


def remember_speaker(
    address: str,
    name: str = "Bocina Bluetooth",
    *,
    directory: str | Path | None = None,
) -> None:
    state_dir = state_directory(directory)
    lock = _locked(state_dir)
    try:
        path = state_dir / "speaker.json"
        temporary = path.with_suffix(".tmp")
        temporary.write_text(
            json.dumps(
                {
                    "address": address,
                    "name": name,
                    "updated_at": datetime.now().isoformat(timespec="seconds"),
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        temporary.replace(path)
    finally:
        fcntl.flock(lock, fcntl.LOCK_UN)
        lock.close()


def show_desktop_notification(level: int, title: str, body: str) -> None:
    try:
        import gi

        gi.require_version("Notify", "0.7")
        from gi.repository import Notify

        Notify.init("Batería de bocina")
        icon = "battery-empty-symbolic" if level <= 5 else "battery-low-symbolic"
        notification = Notify.Notification.new(title, body, icon)
        notification.set_timeout(10000)
        notification.show()
        return
    except Exception:
        pass

    try:
        subprocess.run(
            [
                "gdbus",
                "call",
                "--session",
                "--dest",
                "org.freedesktop.Notifications",
                "--object-path",
                "/org/freedesktop/Notifications",
                "--method",
                "org.freedesktop.Notifications.Notify",
                "Bocina",
                "0",
                "battery-low-symbolic",
                title,
                body,
                "[]",
                "{}",
                "-1",
            ],
            check=False,
            timeout=4,
        )
    except (OSError, subprocess.SubprocessError):
        pass

