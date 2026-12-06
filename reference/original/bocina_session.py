#!/usr/bin/env python3
"""Power automation driven by systemd-logind session and sleep signals."""

from __future__ import annotations

import argparse
import logging
import os
import queue
import signal
import threading
import time
from pathlib import Path
from typing import Callable

import dbus
import dbus.mainloop.glib
from gi.repository import GLib

from bocina_audio import (
    find_bluetooth_sink,
    get_audio_state,
    set_default_sink,
    wait_for_bluetooth_sink,
)
from bocina_bateria import BatteryError, find_device, remembered_speaker_address
from bocina_power import power_speaker


LOGIN1_NAME = "org.freedesktop.login1"
LOGIN1_PATH = "/org/freedesktop/login1"
MANAGER_INTERFACE = "org.freedesktop.login1.Manager"
SESSION_INTERFACE = "org.freedesktop.login1.Session"


def configure_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )


def resolve_speaker() -> str:
    address = remembered_speaker_address()
    if address:
        return address
    return find_device().address


def ensure_speaker_on(reason: str) -> None:
    address = resolve_speaker()
    sink = find_bluetooth_sink(address)
    if sink:
        set_default_sink(sink)
        logging.info("%s: BOOM ya encendida, audio en %s", reason, sink)
        return

    logging.info("%s: BOOM apagada o sin audio; enviando encendido", reason)
    adapter = power_speaker("on", address, timeout=8)
    sink = wait_for_bluetooth_sink(address, timeout=25)
    if sink:
        set_default_sink(sink)
        logging.info("%s: encendida por %s; audio en %s", reason, adapter, sink)
    else:
        logging.warning("%s: orden enviada por %s, pero el audio no reconectó", reason, adapter)


def ensure_speaker_off(reason: str) -> None:
    address = resolve_speaker()
    # PipeWire can disappear before logout/shutdown. Its missing sink does not
    # prove that the speaker is off; send the hardware command regardless.
    adapter = power_speaker("off", address, timeout=3)
    logging.info("%s: orden de apagado enviada por %s", reason, adapter)


class SessionAutomation:
    def __init__(
        self,
        manager,
        bus,
        event_handler: Callable[[str, str], None] | None = None,
    ) -> None:
        self.manager = manager
        self.bus = bus
        self.event_handler = event_handler
        self.events: queue.Queue[str] = queue.Queue()
        self.stop_event = threading.Event()
        self.event_lock = threading.Lock()
        self.stop_lock = threading.Lock()
        self.last_action: dict[str, float] = {}
        self.delay_guards: dict[str, int] = {}
        self.session_path = self._resolve_session_path()
        self.worker = threading.Thread(target=self._worker, name="power-automation", daemon=True)

    def _resolve_session_path(self) -> str:
        session_id = os.environ.get("XDG_SESSION_ID")
        if session_id:
            try:
                return str(self.manager.GetSession(session_id))
            except dbus.DBusException:
                logging.warning("XDG_SESSION_ID=%s no existe; buscando sesión activa", session_id)

        candidates = []
        for candidate_id, uid, _username, seat, object_path in self.manager.ListSessions():
            if int(uid) != os.getuid() or not str(seat):
                continue
            session_object = self.bus.get_object(LOGIN1_NAME, object_path)
            properties = dbus.Interface(
                session_object,
                "org.freedesktop.DBus.Properties",
            )
            try:
                active = bool(properties.Get(SESSION_INTERFACE, "Active"))
                session_type = str(properties.Get(SESSION_INTERFACE, "Type"))
            except dbus.DBusException:
                continue
            if active:
                candidates.append((session_type == "wayland", str(candidate_id), str(object_path)))

        if not candidates:
            raise RuntimeError("No se encontró una sesión gráfica activa de logind.")
        candidates.sort(reverse=True)
        logging.info("Sesión activa descubierta: %s", candidates[0][1])
        return candidates[0][2]

    def acquire_delay_guard(self, kind: str) -> None:
        if kind in self.delay_guards:
            return
        try:
            holder = self.manager.Inhibit(
                kind,
                "Batería de bocina",
                f"Completar apagado remoto antes de {kind}",
                "delay",
            )
            self.delay_guards[kind] = holder.take()
            logging.info("Inhibidor de retardo %s activo", kind)
        except dbus.DBusException as exc:
            logging.warning("No se pudo crear inhibidor %s: %s", kind, exc)

    def release_delay_guard(self, kind: str) -> None:
        descriptor = self.delay_guards.pop(kind, None)
        if descriptor is None:
            return
        try:
            os.close(descriptor)
            logging.info("Inhibidor de retardo %s liberado", kind)
        except OSError:
            pass

    def enqueue(self, event: str) -> None:
        action, _, reason = event.partition(":")
        now = time.monotonic()
        with self.event_lock:
            if self.stop_event.is_set():
                return
            previous = self.last_action.get(event)
            if previous is not None and now - previous < 3:
                logging.debug("Evento duplicado ignorado: %s", event)
                return
            self.last_action[event] = now
        logging.info("Evento de sesión: %s", event)
        self.events.put(event)

    def on_lock(self) -> None:
        logging.info("Sesión bloqueada; no se cambia la energía de la bocina")

    def on_unlock(self) -> None:
        self.enqueue("on:unlock")

    def on_prepare_for_sleep(self, start: bool) -> None:
        if start:
            self.enqueue("off:suspend")
        else:
            self.acquire_delay_guard("sleep")
            self.enqueue("on:resume")

    def on_prepare_for_shutdown(self, start: bool) -> None:
        if start:
            self.enqueue("off:shutdown")
        else:
            self.acquire_delay_guard("shutdown")
            self.enqueue("on:shutdown-cancelled")

    def _worker(self) -> None:
        while not self.stop_event.is_set():
            try:
                event = self.events.get(timeout=0.5)
            except queue.Empty:
                continue
            action, _, reason = event.partition(":")
            try:
                if self.event_handler is not None:
                    self.event_handler(action, reason)
                elif action == "on":
                    ensure_speaker_on(reason)
                elif action == "off":
                    ensure_speaker_off(reason)
            except Exception:
                logging.exception("No se pudo completar %s", event)
            finally:
                if reason in {"suspend", "shutdown"}:
                    self.release_delay_guard("sleep" if reason == "suspend" else "shutdown")
                self.events.task_done()

    def start(self) -> None:
        self.acquire_delay_guard("sleep")
        self.acquire_delay_guard("shutdown")
        logging.info("Sesión logind: %s", self.session_path)

        session = self.bus.get_object(LOGIN1_NAME, self.session_path)
        self.bus.add_signal_receiver(
            self.on_lock,
            signal_name="Lock",
            dbus_interface=SESSION_INTERFACE,
            path=self.session_path,
        )
        self.bus.add_signal_receiver(
            self.on_unlock,
            signal_name="Unlock",
            dbus_interface=SESSION_INTERFACE,
            path=self.session_path,
        )
        self.bus.add_signal_receiver(
            self.on_prepare_for_sleep,
            signal_name="PrepareForSleep",
            dbus_interface=MANAGER_INTERFACE,
            path=LOGIN1_PATH,
        )
        self.bus.add_signal_receiver(
            self.on_prepare_for_shutdown,
            signal_name="PrepareForShutdown",
            dbus_interface=MANAGER_INTERFACE,
            path=LOGIN1_PATH,
        )
        self.worker.start()
        # A new graphical session is already unlocked when this unit starts.
        self.enqueue("on:session-start")

    def stop(self) -> None:
        with self.stop_lock:
            if self.stop_event.is_set():
                return
            self.stop_event.set()
            if self.worker.ident is not None:
                self.worker.join(timeout=2)
            try:
                # SIGTERM also covers logout, which has no PrepareForShutdown.
                if self.event_handler is not None:
                    self.event_handler("off", "session-stop")
                else:
                    ensure_speaker_off("session-stop")
            except Exception:
                logging.exception("No se pudo apagar la bocina al terminar la sesión")
            finally:
                for kind in list(self.delay_guards):
                    self.release_delay_guard(kind)


def run_daemon() -> int:
    configure_logging()
    dbus.mainloop.glib.DBusGMainLoop(set_as_default=True)
    bus = dbus.SystemBus()
    manager = dbus.Interface(bus.get_object(LOGIN1_NAME, LOGIN1_PATH), MANAGER_INTERFACE)
    automation = SessionAutomation(manager, bus)
    automation.start()
    loop = GLib.MainLoop()

    def stop(*_args: object) -> None:
        logging.info("Deteniendo automatismo de energía")
        automation.stop()
        loop.quit()

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        loop.run()
    finally:
        automation.stop()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Controla la BOOM 4 al bloquear, desbloquear, suspender o apagar Linux."
    )
    parser.add_argument("--daemon", action="store_true", help="Escuchar eventos de logind.")
    parser.add_argument("--once-on", action="store_true", help="Verificar y encender ahora.")
    parser.add_argument("--once-off", action="store_true", help="Enviar apagado ahora.")
    parser.add_argument("--status", action="store_true", help="Mostrar estado sin cambiar nada.")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    configure_logging()
    if args.once_on:
        ensure_speaker_on("manual")
        return 0
    if args.once_off:
        ensure_speaker_off("manual")
        return 0
    if args.status:
        address = remembered_speaker_address()
        audio = get_audio_state(address)
        print(f"address={address}")
        print(f"audio_sink={audio.sink_name}")
        print(f"audio_volume={audio.volume}")
        return 0
    return run_daemon()


if __name__ == "__main__":
    raise SystemExit(main())
