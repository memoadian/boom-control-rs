#!/usr/bin/env python3
"""COSMIC/StatusNotifier indicator for the Bluetooth speaker battery."""

from __future__ import annotations

import fcntl
import os
import signal
import subprocess
import sys
import threading
from datetime import datetime
from pathlib import Path

from bocina_audio import get_audio_state, set_muted, set_volume
from bocina_bateria import BatteryError, Reading, sample_battery
from bocina_power import power_speaker
from bocina_state import evaluate_alerts, record_reading


POLL_SECONDS = 60
SCRIPT_DIR = Path(__file__).resolve().parent
WINDOW_SCRIPT = SCRIPT_DIR / "bocina_bateria.py"


def _battery_color(percentage: int) -> str:
    if percentage <= 15:
        return "#ef767a"
    if percentage <= 30:
        return "#f5c96a"
    return "#92cf9c"


def _write_battery_icon(icon_dir: Path, percentage: int) -> str:
    icon_name = f"bocina-battery-{percentage}"
    path = icon_dir / f"{icon_name}.svg"
    color = _battery_color(percentage)
    path.write_text(
        f"""<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 64 64">
  <rect x="2" y="14" width="54" height="36" rx="10" fill="{color}"/>
  <rect x="58" y="25" width="5" height="14" rx="2.5" fill="{color}"/>
  <text x="29" y="41" text-anchor="middle" fill="#171717"
        font-family="Arial, Helvetica, sans-serif" font-size="25"
        font-weight="700" letter-spacing="-1">{percentage}</text>
</svg>
""",
        encoding="utf-8",
    )
    return icon_name


def _acquire_instance_lock():
    runtime_dir = Path(os.environ.get("XDG_RUNTIME_DIR", f"/tmp/bocina-bateria-{os.getuid()}"))
    runtime_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        lock_file = (runtime_dir / "bocina-bateria-tray.lock").open("w")
    except OSError:
        runtime_dir = Path(f"/tmp/bocina-bateria-{os.getuid()}")
        runtime_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_file = (runtime_dir / "bocina-bateria-tray.lock").open("w")
    try:
        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_file.close()
        return None
    lock_file.write(str(os.getpid()))
    lock_file.flush()
    return lock_file


def _indicator_already_registered() -> bool:
    result = subprocess.run(
        [
            "gdbus",
            "call",
            "--session",
            "--dest",
            "com.system76.CosmicStatusNotifierWatcher",
            "--object-path",
            "/StatusNotifierWatcher",
            "--method",
            "org.freedesktop.DBus.Properties.Get",
            "org.kde.StatusNotifierWatcher",
            "RegisteredStatusNotifierItems",
        ],
        capture_output=True,
        check=False,
        text=True,
        timeout=3,
    )
    return result.returncode == 0 and "bocina_bateria" in result.stdout


def run_tray(preferred_address: str | None = None, passive: bool = False) -> int:
    try:
        import gi

        gi.require_version("AyatanaAppIndicator3", "0.1")
        gi.require_version("Gtk", "3.0")
        gi.require_version("Notify", "0.7")
        from gi.repository import AyatanaAppIndicator3, GLib, Gtk, Notify
    except (ImportError, ValueError) as exc:
        print(
            "No se pudo iniciar el indicador del panel. "
            "Instala gir1.2-ayatanaappindicator3-0.1. "
            f"Detalle: {exc}",
            file=sys.stderr,
        )
        return 1

    try:
        already_registered = _indicator_already_registered()
    except (OSError, subprocess.TimeoutExpired):
        already_registered = False
    if already_registered:
        return 0

    instance_lock = _acquire_instance_lock()
    if instance_lock is None:
        # Autostart and a manual launch may overlap; the first indicator owns the panel.
        return 0

    class BatteryIndicator:
        def __init__(self) -> None:
            self._lock = instance_lock
            self._preferred_address = preferred_address
            self._refreshing = False
            self._last_reading: Reading | None = None
            self._poll_source: int | None = None
            self._passive = passive
            self._volume = None
            self._muted = False
            runtime_dir = Path(
                os.environ.get("XDG_RUNTIME_DIR", f"/tmp/bocina-bateria-{os.getuid()}")
            )
            self._icon_dir = runtime_dir / "bocina-bateria-icons"
            self._icon_dir.mkdir(mode=0o700, parents=True, exist_ok=True)

            self.indicator = AyatanaAppIndicator3.Indicator.new(
                "bocina-bateria",
                "battery-missing",
                AyatanaAppIndicator3.IndicatorCategory.HARDWARE,
            )
            self.indicator.set_icon_theme_path(str(self._icon_dir))
            self.indicator.set_title("Batería de bocina")
            self.indicator.set_label("—", "—")
            self.indicator.set_icon_full(
                "battery-missing",
                "Bocina Bluetooth: consultando batería",
            )
            self.indicator.set_ordering_index(0)
            Notify.init("Batería de bocina")

            self.menu = Gtk.Menu()

            self.device_item = Gtk.MenuItem(label="Bocina Bluetooth")
            self.device_item.set_sensitive(False)
            self.menu.append(self.device_item)

            self.status_item = Gtk.MenuItem(label="Consultando batería…")
            self.status_item.set_sensitive(False)
            self.menu.append(self.status_item)

            self.menu.append(Gtk.SeparatorMenuItem())

            open_item = Gtk.MenuItem(label="Abrir panel y controles")
            open_item.connect("activate", self.open_window)
            self.menu.append(open_item)

            self.volume_item = Gtk.MenuItem(label="Volumen: —")
            self.volume_item.set_sensitive(False)
            self.menu.append(self.volume_item)

            volume_down = Gtk.MenuItem(label="Bajar volumen 5%")
            volume_down.connect("activate", self.adjust_volume, -5)
            self.menu.append(volume_down)

            volume_up = Gtk.MenuItem(label="Subir volumen 5%")
            volume_up.connect("activate", self.adjust_volume, 5)
            self.menu.append(volume_up)

            self.mute_item = Gtk.MenuItem(label="Silenciar")
            self.mute_item.connect("activate", self.toggle_mute)
            self.menu.append(self.mute_item)

            self.menu.append(Gtk.SeparatorMenuItem())

            self.refresh_item = Gtk.MenuItem(label="Actualizar ahora")
            self.refresh_item.connect("activate", self.refresh)
            self.menu.append(self.refresh_item)

            power_off_item = Gtk.MenuItem(label="Apagar bocina…")
            power_off_item.connect("activate", self.confirm_power_off)
            self.menu.append(power_off_item)

            power_on_item = Gtk.MenuItem(label="Encender bocina")
            power_on_item.connect("activate", self.power_on)
            self.menu.append(power_on_item)

            self.menu.append(Gtk.SeparatorMenuItem())

            quit_item = Gtk.MenuItem(label="Salir del indicador")
            quit_item.connect("activate", self.quit)
            self.menu.append(quit_item)

            self.menu.show_all()
            self.indicator.set_menu(self.menu)
            self.indicator.set_status(
                AyatanaAppIndicator3.IndicatorStatus.PASSIVE
                if self._passive
                else AyatanaAppIndicator3.IndicatorStatus.ACTIVE
            )

            self.indicator.connect("scroll-event", self._on_scroll)
            GLib.timeout_add(350, self.refresh)
            self._schedule_poll()

        def _schedule_poll(self) -> None:
            if self._poll_source is not None:
                GLib.source_remove(self._poll_source)
            self._poll_source = GLib.timeout_add_seconds(POLL_SECONDS, self._poll)

        def _poll(self) -> bool:
            self.refresh()
            return True

        def _on_scroll(
            self,
            _indicator: AyatanaAppIndicator3.Indicator,
            _delta: int,
            _orientation: Gtk.Orientation,
        ) -> None:
            self.open_window()

        def refresh(self, *_args: object) -> None:
            if self._refreshing:
                return
            self._refreshing = True
            self.refresh_item.set_sensitive(False)
            if self._last_reading is None:
                self.status_item.set_label("Consultando batería…")
                self.indicator.set_label("…", "…")
            thread = threading.Thread(target=self._read_worker, daemon=True)
            thread.start()

        def _read_worker(self) -> None:
            try:
                reading = sample_battery(self._preferred_address, timeout=8)
            except (BatteryError, ValueError) as exc:
                GLib.idle_add(self._apply_error, str(exc))
            except Exception as exc:  # Keep the panel process alive on unexpected failures.
                GLib.idle_add(self._apply_error, f"Error inesperado: {exc}")
            else:
                GLib.idle_add(self._apply_reading, reading)

        def _apply_reading(self, reading: Reading) -> bool:
            self._refreshing = False
            self._last_reading = reading
            record_reading(reading)
            evaluate_alerts(reading, self._notify_threshold)
            percentage = reading.percentage
            label = f"{percentage}%"
            description = f"{reading.device.name}: batería al {percentage} por ciento"
            audio = get_audio_state(reading.device.address)
            self._volume = audio.volume
            self._muted = audio.muted

            self.device_item.set_label(reading.device.name)
            self.status_item.set_label(
                f"{percentage}% · actualizado {reading.read_at.strftime('%H:%M')}"
            )
            volume_text = f"{audio.volume}%" if audio.volume is not None else "sin salida"
            if audio.muted:
                volume_text += " · silenciada"
            self.volume_item.set_label(f"Volumen: {volume_text}")
            self.mute_item.set_label(
                "Activar sonido" if audio.muted else "Silenciar"
            )
            self.indicator.set_label(label, label)
            self.indicator.set_title(description)
            self.indicator.set_icon_full(
                _write_battery_icon(self._icon_dir, percentage),
                description,
            )
            if not self._passive:
                self.indicator.set_status(AyatanaAppIndicator3.IndicatorStatus.ACTIVE)
            self.refresh_item.set_sensitive(True)
            return False

        def _notify_threshold(self, level: int, title: str, body: str) -> None:
            icon = "battery-empty-symbolic" if level <= 5 else "battery-low-symbolic"
            notification = Notify.Notification.new(title, body, icon)
            notification.set_timeout(10000)
            notification.show()

        def _audio_worker(self, operation) -> None:
            try:
                audio = operation()
            except BatteryError as exc:
                GLib.idle_add(self._notify_error, "No se pudo controlar el audio", str(exc))
            else:
                GLib.idle_add(self._apply_audio, audio)

        def _apply_audio(self, audio) -> bool:
            self._volume = audio.volume
            self._muted = audio.muted
            volume_text = f"{audio.volume}%" if audio.volume is not None else "sin salida"
            if audio.muted:
                volume_text += " · silenciada"
            self.volume_item.set_label(f"Volumen: {volume_text}")
            self.mute_item.set_label("Activar sonido" if audio.muted else "Silenciar")
            return False

        def adjust_volume(self, _item: Gtk.MenuItem, delta: int) -> None:
            current = self._volume if self._volume is not None else 35
            address = self._last_reading.device.address if self._last_reading else None
            operation = lambda: set_volume(current + delta, address)
            threading.Thread(target=self._audio_worker, args=(operation,), daemon=True).start()

        def toggle_mute(self, _item: Gtk.MenuItem) -> None:
            address = self._last_reading.device.address if self._last_reading else None
            muted = not self._muted
            threading.Thread(
                target=self._audio_worker,
                args=(lambda: set_muted(muted, address),),
                daemon=True,
            ).start()

        def _notify_error(self, title: str, message: str) -> bool:
            notification = Notify.Notification.new(title, message, "dialog-error-symbolic")
            notification.show()
            return False

        def confirm_power_off(self, _item: Gtk.MenuItem) -> None:
            if self._last_reading is None:
                self._notify_error("Sin dispositivo", "No hay una bocina conectada que apagar.")
                return
            dialog = Gtk.MessageDialog(
                transient_for=None,
                modal=True,
                message_type=Gtk.MessageType.QUESTION,
                buttons=Gtk.ButtonsType.YES_NO,
                text=f"¿Apagar {self._last_reading.device.name}?",
            )
            dialog.format_secondary_text("La reproducción Bluetooth se detendrá.")
            response = dialog.run()
            dialog.destroy()
            if response == Gtk.ResponseType.YES:
                self._run_power("off")

        def power_on(self, _item: Gtk.MenuItem) -> None:
            address = (
                self._last_reading.device.address
                if self._last_reading
                else self._preferred_address
            )
            if not address:
                self._notify_error(
                    "Dirección necesaria",
                    "Configura la dirección MAC de la bocina para encenderla.",
                )
                return
            self._run_power("on", address)

        def _run_power(self, action: str, address: str | None = None) -> None:
            target = address or (
                self._last_reading.device.address if self._last_reading else None
            )
            if not target:
                self._notify_error("Sin dispositivo", "Falta la dirección de la bocina.")
                return

            def worker() -> None:
                try:
                    power_speaker(action, target)
                except (BatteryError, ValueError) as exc:
                    GLib.idle_add(self._notify_error, "No se pudo cambiar la energía", str(exc))
                else:
                    title = "Bocina encendida" if action == "on" else "Bocina apagada"
                    GLib.idle_add(self._notify_error, title, "Orden enviada correctamente.")

            threading.Thread(target=worker, daemon=True).start()

        def _apply_error(self, message: str) -> bool:
            self._refreshing = False
            short_message = message.splitlines()[0][:180]
            self.device_item.set_label("Bocina no disponible")
            self.status_item.set_label(
                f"Sin lectura · {datetime.now().strftime('%H:%M')}"
            )
            self.indicator.set_label("—", "—")
            self.indicator.set_title(f"Bocina Bluetooth: {short_message}")
            self.indicator.set_icon_full(
                "battery-missing",
                f"Bocina Bluetooth: {short_message}",
            )
            if not self._passive:
                self.indicator.set_status(AyatanaAppIndicator3.IndicatorStatus.ACTIVE)
            self.refresh_item.set_sensitive(True)
            return False

        def open_window(self, *_args: object) -> None:
            environment = os.environ.copy()
            environment.pop("GDK_BACKEND", None)
            subprocess.Popen(
                [sys.executable, str(WINDOW_SCRIPT)],
                env=environment,
                start_new_session=True,
            )

        def quit(self, *_args: object) -> None:
            if self._poll_source is not None:
                GLib.source_remove(self._poll_source)
                self._poll_source = None
            self.indicator.set_status(AyatanaAppIndicator3.IndicatorStatus.PASSIVE)
            Gtk.main_quit()

    tray: BatteryIndicator | None = None

    def stop(*_args: object) -> None:
        if tray is not None:
            GLib.idle_add(tray.quit)
        else:
            Gtk.main_quit()

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    tray = BatteryIndicator()
    Gtk.main()
    return 0


if __name__ == "__main__":
    raise SystemExit(run_tray())

