"""Shut the speaker down after 15 minutes without actual PC output audio."""

from __future__ import annotations

import array
import json
import logging
import math
import os
import subprocess
import sys
import threading
import time
from typing import Callable

from bocina_bateria import BatteryError, _run, address_from_sink


IDLE_SECONDS = 15 * 60
# -60 dBFS: ignore digital noise, but retain quiet playback.
SILENCE_THRESHOLD = 0.001


def pcm_peak(data: bytes) -> float:
    samples = array.array("f")
    samples.frombytes(data)
    if sys.byteorder != "little":
        samples.byteswap()
    return max((abs(value) for value in samples if math.isfinite(value)), default=0.0)


class SilenceTimer:
    def __init__(self, timeout: float = IDLE_SECONDS) -> None:
        self.timeout = timeout
        self.last_sound = time.monotonic()
        self.last_request: float | None = None
        self.connected = False
        self.healthy = False

    def observe(self, audible: bool | None, connected: bool, now: float) -> bool:
        self.connected = connected
        self.healthy = audible is not None
        if not connected or audible is not False:
            # Unknown audio is not silence. Reconnection gets a fresh 15 minutes.
            self.last_sound = now
            self.last_request = None
        if not self.expired(now):
            return False
        if self.last_request is not None and now - self.last_request < 60:
            return False
        # Retry in a minute if the power command failed and the sink still exists.
        self.last_request = now
        return True

    def expired(self, now: float) -> bool:
        return self.connected and self.healthy and now - self.last_sound >= self.timeout


class OutputMonitor:
    """Read only a sink's monitor, never a microphone; retain only its peak."""

    def __init__(self, source: str) -> None:
        self.process = subprocess.Popen(
            [
                "parec", "--record", "--raw", "--format=float32le",
                "--rate=8000", "--channels=2", "--latency-msec=100",
                f"--device={source}", "--client-name=Bocina audio-idle",
                "--stream-name=Output silence detection",
                "--property=media.role=production",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        )
        assert self.process.stdout is not None
        os.set_blocking(self.process.stdout.fileno(), False)
        self.remainder = b""

    def peak(self) -> float | None:
        if self.process.poll() is not None:
            return None
        assert self.process.stdout is not None
        peak = 0.0
        while True:
            try:
                data = os.read(self.process.stdout.fileno(), 65536)
            except BlockingIOError:
                return peak
            if not data:
                return None
            data = self.remainder + data
            complete = len(data) - len(data) % 4
            self.remainder = data[complete:]
            peak = max(peak, pcm_peak(data[:complete]))

    def close(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=1)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=1)
        if self.process.stdout is not None:
            self.process.stdout.close()


class AudioIdleMonitor:
    def __init__(
        self,
        address: str,
        on_idle: Callable[[], None],
        *,
        timeout: float = IDLE_SECONDS,
    ) -> None:
        self.address = address
        self.on_idle = on_idle
        self.timer = SilenceTimer(timeout)
        self.lock = threading.Lock()
        self.stop_event = threading.Event()
        self.monitors: dict[str, OutputMonitor] = {}
        self.sinks: list[dict] = []
        self.snapshot_ok = False
        self.last_observation = 0.0
        self.thread = threading.Thread(target=self._run, name="bocina-audio-idle", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if self.thread.ident is not None:
            self.thread.join(timeout=5)

    def is_idle(self) -> bool:
        with self.lock:
            now = time.monotonic()
            return now - self.last_observation < 5 and self.timer.expired(now)

    def _refresh_outputs(self) -> None:
        result = _run(["pactl", "--format=json", "list", "sinks"], timeout=3)
        if result.returncode != 0:
            raise BatteryError("PipeWire no respondió al detector de silencio.")
        sinks = json.loads(result.stdout)
        if not isinstance(sinks, list):
            raise ValueError("La lista de salidas de PipeWire no es válida.")
        sources = {
            sink["monitor_source"] for sink in sinks
            if isinstance(sink.get("monitor_source"), str)
            and sink["monitor_source"].endswith(".monitor")
        }
        if len(sources) != len(sinks):
            raise ValueError("Hay una salida sin monitor de audio.")
        for source in list(self.monitors):
            if source not in sources or self.monitors[source].process.poll() is not None:
                self.monitors.pop(source).close()
        for source in sources:
            if source not in self.monitors:
                self.monitors[source] = OutputMonitor(source)
        self.sinks = sinks
        self.snapshot_ok = True

    def _observe(self) -> bool:
        connected = any(
            address_from_sink(str(sink.get("name", ""))) == self.address
            for sink in self.sinks
        )
        audible: bool | None = False if self.snapshot_ok else None
        heard_sound = False
        for sink in self.sinks:
            monitor = self.monitors.get(sink["monitor_source"])
            peak = monitor.peak() if monitor is not None else None
            if peak is None:
                audible = None
            elif not sink.get("mute", False) and peak >= SILENCE_THRESHOLD:
                # One audible output suffices, regardless of other failed monitors.
                heard_sound = True
        if heard_sound:
            audible = True
        with self.lock:
            self.last_observation = time.monotonic()
            return self.timer.observe(audible, connected, self.last_observation)

    def _run(self) -> None:
        logging.info("Apagado automático tras %d segundos sin sonido de la PC", self.timer.timeout)
        next_refresh = 0.0
        try:
            while not self.stop_event.is_set():
                now = time.monotonic()
                if now >= next_refresh:
                    try:
                        self._refresh_outputs()
                    except (BatteryError, OSError, ValueError, KeyError) as exc:
                        self.snapshot_ok = False
                        logging.warning("No se pudo comprobar el audio: %s", exc)
                    next_refresh = time.monotonic() + 3
                if self._observe():
                    logging.info("15 minutos sin sonido: solicitando apagado de la BOOM")
                    self.on_idle()
                self.stop_event.wait(0.25)
        finally:
            for monitor in self.monitors.values():
                monitor.close()
            self.monitors.clear()
