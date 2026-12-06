"""PipeWire/PulseAudio controls for the active Bluetooth speaker."""

from __future__ import annotations

import re
import subprocess
import time
from dataclasses import dataclass

from bocina_bateria import BatteryError, _run


@dataclass(frozen=True)
class AudioState:
    sink_name: str | None
    volume: int | None
    muted: bool

    def as_dict(self) -> dict[str, object]:
        return {
            "sink": self.sink_name,
            "volume": self.volume,
            "muted": self.muted,
        }


def find_bluetooth_sink(address: str | None = None) -> str | None:
    result = _run(["pactl", "list", "short", "sinks"], timeout=3)
    if result.returncode != 0:
        return None
    sinks = [line.split("\t")[1] for line in result.stdout.splitlines() if "\t" in line]
    candidates = [sink for sink in sinks if sink.startswith("bluez_output.")]
    if address:
        encoded = address.replace(":", "_").lower()
        for sink in candidates:
            if f"bluez_output.{encoded}." in sink.lower():
                return sink
        return None
    default = _run(["pactl", "get-default-sink"], timeout=3)
    default_name = default.stdout.strip() if default.returncode == 0 else ""
    if default_name in candidates:
        return default_name
    return candidates[0] if candidates else None


def wait_for_bluetooth_sink(address: str, timeout: float = 25) -> str | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        sink = find_bluetooth_sink(address)
        if sink:
            return sink
        time.sleep(0.75)
    return find_bluetooth_sink(address)


def set_default_sink(sink: str) -> None:
    result = _run(["pactl", "set-default-sink", sink], timeout=3)
    if result.returncode != 0:
        raise BatteryError("PipeWire no pudo seleccionar la bocina como salida.")


def get_audio_state(address: str | None = None) -> AudioState:
    sink = find_bluetooth_sink(address)
    if not sink:
        return AudioState(None, None, False)
    volume_result = _run(["pactl", "get-sink-volume", sink], timeout=3)
    mute_result = _run(["pactl", "get-sink-mute", sink], timeout=3)
    match = re.search(r"(\d{1,3})%", volume_result.stdout)
    volume = min(150, int(match.group(1))) if match else None
    muted = "Mute: yes" in mute_result.stdout
    return AudioState(sink, volume, muted)


def set_volume(volume: int, address: str | None = None) -> AudioState:
    sink = find_bluetooth_sink(address)
    if not sink:
        raise BatteryError("No hay una salida Bluetooth activa para controlar el volumen.")
    bounded = max(0, min(100, int(volume)))
    result = _run(["pactl", "set-sink-volume", sink, f"{bounded}%"], timeout=3)
    if result.returncode != 0:
        raise BatteryError("PipeWire no pudo cambiar el volumen.")
    return get_audio_state(address)


def set_muted(muted: bool, address: str | None = None) -> AudioState:
    sink = find_bluetooth_sink(address)
    if not sink:
        raise BatteryError("No hay una salida Bluetooth activa para silenciar.")
    result = _run(["pactl", "set-sink-mute", sink, "1" if muted else "0"], timeout=3)
    if result.returncode != 0:
        raise BatteryError("PipeWire no pudo cambiar el silencio.")
    return get_audio_state(address)
