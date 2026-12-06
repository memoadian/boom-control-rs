#!/usr/bin/env python3
"""Single owner for Bluetooth reads, history, alerts, audio, power and IPC."""

from __future__ import annotations

import fcntl
import json
import logging
import os
import signal
import socketserver
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable

import dbus
import dbus.mainloop.glib
from gi.repository import GLib

from bocina_audio import (
    find_bluetooth_sink,
    set_muted,
    set_volume,
)
from bocina_bateria import BatteryError
from bocina_client import runtime_directory
from bocina_idle import AudioIdleMonitor
from bocina_session import (
    LOGIN1_NAME,
    LOGIN1_PATH,
    MANAGER_INTERFACE,
    SessionAutomation,
    configure_logging,
    ensure_speaker_off,
    ensure_speaker_on,
    resolve_speaker,
)


def read_hardware_status(address: str | None, cancel: threading.Event) -> dict[str, Any]:
    """Keep slow battery probes cancellable so they cannot delay power off."""
    if cancel.is_set():
        raise BatteryError("Lectura de batería cancelada por una orden de energía.")
    process = subprocess.Popen(
        [
            "/usr/bin/python3", "-c",
            "import json, sys; from bocina_api import status_payload; "
            "print(json.dumps(status_payload(sys.argv[1] or None, force=True)))",
            address or "",
        ],
        cwd=Path(__file__).resolve().parent,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    deadline = time.monotonic() + 35
    try:
        while True:
            if cancel.is_set():
                raise BatteryError("Lectura de batería cancelada por una orden de energía.")
            if time.monotonic() >= deadline:
                raise BatteryError("La lectura de batería tardó demasiado.")
            try:
                stdout, stderr = process.communicate(timeout=0.1)
                break
            except subprocess.TimeoutExpired:
                continue
        if process.returncode != 0:
            detail = stderr.strip().splitlines()
            raise BatteryError(detail[-1][:500] if detail else "Falló la lectura de batería.")
        result = json.loads(stdout)
        if not isinstance(result, dict):
            raise BatteryError("La lectura de batería no devolvió un estado válido.")
        return result
    finally:
        if process.poll() is None:
            try:
                # Include gatttool/sdptool children, not only the Python probe.
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                process.communicate(timeout=0.5)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                process.communicate()


class HardwareOwner:
    def __init__(self, address: str | None = None) -> None:
        self.address = address
        self._lock = threading.Lock()
        self._priority_lock = threading.Lock()
        self._power_requests = 0
        self._cancel_status = threading.Event()
        self._status: dict[str, Any] | None = None
        self._status_time = 0.0

    def status(self, *, force: bool = False, address: str | None = None) -> dict[str, Any]:
        requested_address = address or self.address
        with self._lock:
            if self._cancel_status.is_set():
                raise BatteryError("Hay una orden de energía en curso.")
            fresh = time.monotonic() - self._status_time < 55
            if (
                not force
                and fresh
                and self._status is not None
                and (
                    requested_address is None
                    or self._status.get("address") == requested_address
                )
            ):
                return self._status
            result = read_hardware_status(requested_address, self._cancel_status)
            self._status = result
            self._status_time = time.monotonic()
            return result

    def invalidate(self) -> None:
        self._status_time = 0.0

    @contextmanager
    def _power_operation(self):
        with self._priority_lock:
            self._power_requests += 1
            self._cancel_status.set()
        try:
            with self._lock:
                yield
        finally:
            with self._priority_lock:
                self._power_requests -= 1
                if not self._power_requests:
                    self._cancel_status.clear()

    def volume(self, percent: int, address: str | None = None) -> dict[str, Any]:
        with self._lock:
            audio = set_volume(percent, address or self.address)
            if self._status is not None:
                self._status["audio"] = audio.as_dict()
            return {"ok": True, "audio": audio.as_dict()}

    def mute(self, value: str, address: str | None = None) -> dict[str, Any]:
        with self._lock:
            target = address or self.address
            current = find_bluetooth_sink(target)
            if not current:
                raise BatteryError("No hay una salida Bluetooth activa para silenciar.")
            muted = SET_MUTED[value]
            if value == "toggle":
                from bocina_audio import get_audio_state

                muted = not get_audio_state(target).muted
            audio = set_muted(muted, target)
            if self._status is not None:
                self._status["audio"] = audio.as_dict()
            return {"ok": True, "audio": audio.as_dict()}

    def power(self, action: str, address: str | None = None) -> dict[str, Any]:
        with self._power_operation():
            if action not in {"on", "off"}:
                raise ValueError("La acción debe ser on u off.")
            if action == "on":
                ensure_speaker_on("daemon")
            else:
                ensure_speaker_off("daemon")
            self.invalidate()
            return {"ok": True, "action": action}

    def ensure_on(self, reason: str) -> dict[str, Any]:
        with self._power_operation():
            ensure_speaker_on(reason)
            self.invalidate()
            return {"ok": True}

    def ensure_off(
        self, reason: str, *, condition: Callable[[], bool] | None = None
    ) -> dict[str, Any]:
        with self._power_operation():
            if condition is not None and not condition():
                return {"ok": True, "skipped": True}
            ensure_speaker_off(reason)
            self.invalidate()
            return {"ok": True}


SET_MUTED = {"on": True, "off": False, "toggle": False}


class ControlServer(socketserver.ThreadingMixIn, socketserver.UnixStreamServer):
    daemon_threads = True
    allow_reuse_address = True


class ControlHandler(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        owner: HardwareOwner = self.server.owner  # type: ignore[attr-defined]
        automation = self.server.automation  # type: ignore[attr-defined]
        try:
            raw = self.rfile.readline()
            if not raw:
                return
            request = json.loads(raw.decode("utf-8"))
            if not isinstance(request, dict):
                raise ValueError("El comando debe ser un objeto JSON.")
            response = self._dispatch(owner, automation, request)
        except (BatteryError, OSError, ValueError, json.JSONDecodeError) as exc:
            response = {"ok": False, "error": str(exc)}
        except Exception as exc:
            logging.exception("Error inesperado en el daemon")
            response = {"ok": False, "error": f"Error interno: {exc}"}
        self.wfile.write(
            (json.dumps(response, ensure_ascii=False, separators=(",", ":")) + "\n").encode(
                "utf-8"
            )
        )

    def _dispatch(
        self,
        owner: HardwareOwner,
        automation: SessionAutomation,
        request: dict[str, Any],
    ) -> dict[str, Any]:
        command = request.get("command")
        address = request.get("address")
        if command == "ping":
            return {"ok": True, "pid": os.getpid()}
        if command == "status":
            return owner.status(force=bool(request.get("force")), address=address)
        if command == "refresh":
            return owner.status(force=True, address=address)
        if command == "volume":
            return owner.volume(int(request["percent"]), address)
        if command == "mute":
            return owner.mute(str(request["value"]), address)
        if command == "power":
            return owner.power(str(request["action"]), address)
        if command == "ensure_on":
            owner.invalidate()
            return owner.ensure_on(str(request.get("reason", "ipc")))
        if command == "ensure_off":
            owner.invalidate()
            return owner.ensure_off(str(request.get("reason", "ipc")))
        if command == "open-window":
            environment = os.environ.copy()
            environment.pop("GDK_BACKEND", None)
            subprocess.Popen(
                [sys.executable, str(Path(__file__).with_name("bocina_bateria.py"))],
                env=environment,
                start_new_session=True,
            )
            return {"ok": True}
        if command == "shutdown":
            GLib.idle_add(self.server.stop_callback)  # type: ignore[attr-defined]
            return {"ok": True}
        raise ValueError(f"Comando desconocido: {command}")


def acquire_lock():
    directory = runtime_directory()
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = (directory / "daemon.lock").open("w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return None
    lock.write(str(os.getpid()))
    lock.flush()
    return lock


def run() -> int:
    configure_logging()
    instance_lock = acquire_lock()
    if instance_lock is None:
        logging.info("Ya hay un daemon de batería activo")
        return 0

    socket_file = runtime_directory() / "control.sock"
    if socket_file.exists():
        socket_file.unlink()

    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    manager = dbus.Interface(bus.get_object(LOGIN1_NAME, LOGIN1_PATH), MANAGER_INTERFACE)
    owner = HardwareOwner()

    idle_monitor: AudioIdleMonitor | None = None

    def session_event(action: str, reason: str) -> None:
        if action == "on":
            owner.ensure_on(reason)
        elif action == "off":
            condition = idle_monitor.is_idle if reason == "audio-idle" and idle_monitor else None
            owner.ensure_off(reason, condition=condition)

    automation = SessionAutomation(manager, bus, event_handler=session_event)
    idle_monitor = AudioIdleMonitor(
        resolve_speaker(), lambda: automation.enqueue("off:audio-idle")
    )
    server = ControlServer(str(socket_file), ControlHandler)  # type: ignore[arg-type]
    os.chmod(socket_file, 0o600)
    server.owner = owner  # type: ignore[attr-defined]
    server.automation = automation  # type: ignore[attr-defined]
    server_thread = threading.Thread(
        target=server.serve_forever,
        name="bocina-ipc",
        daemon=True,
    )
    server_thread.start()
    automation.start()
    idle_monitor.start()
    loop = GLib.MainLoop()

    def refresh_now() -> None:
        try:
            owner.status(force=True)
        except Exception:
            if owner._cancel_status.is_set():
                logging.info("Actualización de batería cancelada para dar prioridad a la energía")
            else:
                logging.exception("No se pudo actualizar el estado periódico")

    def periodic_refresh() -> bool:
        threading.Thread(
            target=refresh_now,
            name="bocina-periodic",
            daemon=True,
        ).start()
        return True

    def initial_refresh() -> bool:
        threading.Thread(
            target=refresh_now,
            name="bocina-initial",
            daemon=True,
        ).start()
        return False

    def stop(*_args: object) -> None:
        idle_monitor.stop()
        automation.stop()
        server.shutdown()
        server.server_close()
        try:
            socket_file.unlink()
        except FileNotFoundError:
            pass
        loop.quit()

    server.stop_callback = stop  # type: ignore[attr-defined]
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)

    GLib.timeout_add_seconds(3, initial_refresh)
    GLib.timeout_add_seconds(60, periodic_refresh)
    logging.info("Daemon central escuchando en %s", socket_file)
    try:
        loop.run()
    finally:
        idle_monitor.stop()
        automation.stop()
        server.server_close()
        try:
            socket_file.unlink()
        except FileNotFoundError:
            pass
        fcntl.flock(instance_lock, fcntl.LOCK_UN)
        instance_lock.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(run())
