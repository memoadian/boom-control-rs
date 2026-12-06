#!/usr/bin/env python3
"""Read a Bluetooth speaker's battery and show it in GTK or the terminal."""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterable, Sequence


APP_ID = "io.github.bateria_bocina"
BATTERY_UUID = "00002a19-0000-1000-8000-00805f9b34fb"
BLUEZ_DEVICE_PATH = re.compile(
    r"(/org/bluez/(?P<adapter>hci\d+)/dev_(?P<address>(?:[0-9A-Fa-f]{2}_){5}[0-9A-Fa-f]{2}))"
)
BLUETOOTH_SINK_ADDRESS = re.compile(
    r"bluez_(?:output|input)[._](?P<address>(?:[0-9A-Fa-f]{2}[._]){5}[0-9A-Fa-f]{2})",
    re.IGNORECASE,
)
GATT_HEX_VALUE = re.compile(
    r"(?:value:|Characteristic value/descriptor:)\s*((?:[0-9A-Fa-f]{2}\s*)+)",
    re.IGNORECASE,
)


class BatteryError(RuntimeError):
    """A user-facing battery read failure."""


@dataclass(frozen=True)
class Device:
    address: str
    name: str
    adapter: str
    object_path: str | None = None
    connected: bool = True
    icon: str = "audio-card"


@dataclass(frozen=True)
class Reading:
    device: Device
    percentage: int
    adapter: str
    source: str
    read_at: datetime


def _state_directory() -> Path:
    configured = os.environ.get("BOCINA_BATERIA_STATE_DIR")
    if configured:
        return Path(configured)
    return Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local/state")) / "bocina-bateria"


def remembered_speaker_address() -> str | None:
    try:
        payload = json.loads((_state_directory() / "speaker.json").read_text(encoding="utf-8"))
        return normalize_address(str(payload["address"]))
    except (FileNotFoundError, KeyError, TypeError, ValueError, json.JSONDecodeError):
        return None


def _run(command: Sequence[str], timeout: float = 5.0) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(
            command,
            capture_output=True,
            check=False,
            text=True,
            timeout=timeout,
        )
    except FileNotFoundError as exc:
        raise BatteryError(f"No está instalado «{command[0]}».") from exc
    except subprocess.TimeoutExpired as exc:
        raise BatteryError(f"«{command[0]}» tardó demasiado en responder.") from exc


def normalize_address(address: str) -> str:
    compact = re.sub(r"[:._-]", "", address.strip()).upper()
    if not re.fullmatch(r"[0-9A-F]{12}", compact):
        raise ValueError("La dirección Bluetooth debe contener 12 dígitos hexadecimales.")
    return ":".join(compact[index : index + 2] for index in range(0, 12, 2))


def address_from_sink(sink_name: str) -> str | None:
    match = BLUETOOTH_SINK_ADDRESS.search(sink_name)
    return normalize_address(match.group("address")) if match else None


def default_bluetooth_address() -> str | None:
    pactl = shutil.which("pactl")
    if not pactl:
        return None
    result = _run([pactl, "get-default-sink"], timeout=3)
    if result.returncode != 0:
        return None
    return address_from_sink(result.stdout.strip())


def _parse_gdbus_properties(output: str, object_path: str, adapter: str) -> Device | None:
    address_match = re.search(r"'Address':\s*<'([^']+)'>", output)
    if not address_match:
        return None
    name_match = re.search(r"'Alias':\s*<'([^']*)'>", output)
    if not name_match:
        name_match = re.search(r"'Name':\s*<'([^']*)'>", output)
    icon_match = re.search(r"'Icon':\s*<'([^']*)'>", output)
    return Device(
        address=normalize_address(address_match.group(1)),
        name=name_match.group(1) if name_match else "Bocina Bluetooth",
        adapter=adapter,
        object_path=object_path,
        connected="'Connected': <true>" in output,
        icon=icon_match.group(1) if icon_match else "audio-card",
    )


def bluez_tree() -> str:
    result = _run(["busctl", "--system", "tree", "org.bluez"], timeout=5)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise BatteryError(
            "No se pudo consultar BlueZ. Comprueba que el servicio Bluetooth esté activo."
            + (f" {detail}" if detail else "")
        )
    return result.stdout


def discover_devices(tree: str | None = None) -> list[Device]:
    tree_output = tree if tree is not None else bluez_tree()
    paths: list[tuple[str, str, str]] = []
    seen_paths: set[str] = set()
    for match in BLUEZ_DEVICE_PATH.finditer(tree_output):
        object_path = match.group(1)
        if object_path in seen_paths:
            continue
        seen_paths.add(object_path)
        paths.append(
            (
                object_path,
                match.group("adapter"),
                normalize_address(match.group("address")),
            )
        )

    devices_by_address: dict[str, Device] = {}
    for object_path, adapter, _address in paths:
        result = _run(
            [
                "gdbus",
                "call",
                "--system",
                "--dest",
                "org.bluez",
                "--object-path",
                object_path,
                "--method",
                "org.freedesktop.DBus.Properties.GetAll",
                "org.bluez.Device1",
            ],
            timeout=3,
        )
        if result.returncode != 0:
            continue
        device = _parse_gdbus_properties(result.stdout, object_path, adapter)
        if not device:
            continue
        current = devices_by_address.get(device.address)
        if current is None or (device.connected and not current.connected):
            devices_by_address[device.address] = device

    return list(devices_by_address.values())


def parse_bluetoothctl_devices(output: str) -> list[Device]:
    devices: list[Device] = []
    for line in output.splitlines():
        match = re.match(
            r"\s*Device\s+([0-9A-Fa-f:]{17})\s+(.+?)\s*$",
            line,
        )
        if not match:
            continue
        name = match.group(2)
        if not re.search(r"\b(?:MEGA)?BOOM\b", name, re.IGNORECASE):
            continue
        devices.append(
            Device(
                address=normalize_address(match.group(1)),
                name=name,
                adapter="hci0",
                connected=False,
                icon="audio-card",
            )
        )
    return devices


def cached_boom_speakers() -> list[Device]:
    result = _run(["bluetoothctl", "devices"], timeout=4)
    return parse_bluetoothctl_devices(result.stdout) if result.returncode == 0 else []


def choose_device(
    devices: Iterable[Device], preferred_address: str | None = None
) -> Device:
    device_list = list(devices)
    if preferred_address:
        preferred = normalize_address(preferred_address)
        for device in device_list:
            if device.address == preferred:
                return device
        return Device(
            address=preferred,
            name="Bocina Bluetooth",
            adapter="hci0",
            connected=False,
            icon="audio-card",
        )

    default_address = default_bluetooth_address()
    if default_address:
        for device in device_list:
            if device.address == default_address:
                return device

    connected_audio = [
        device
        for device in device_list
        if device.connected and device.icon.startswith("audio")
    ]
    if connected_audio:
        return connected_audio[0]

    raise BatteryError(
        "No hay ninguna bocina Bluetooth conectada. Conéctala desde Ajustes y vuelve a intentarlo."
    )


def find_device(preferred_address: str | None = None) -> Device:
    remembered = remembered_speaker_address()
    devices = discover_devices()
    selected_address = preferred_address
    if selected_address is None and remembered:
        selected_address = remembered
    try:
        return choose_device(devices, selected_address)
    except BatteryError:
        cached = cached_boom_speakers()
        if selected_address:
            for device in cached:
                if device.address == selected_address:
                    return device
        elif cached:
            return cached[0]
        raise


def available_adapters(tree: str | None = None) -> list[str]:
    tree_output = tree if tree is not None else bluez_tree()
    return sorted(set(re.findall(r"/org/bluez/(hci\d+)", tree_output)))


def adapter_order(device: Device, adapters: Sequence[str]) -> list[str]:
    others = [adapter for adapter in adapters if adapter != device.adapter]
    return [device.adapter] + others


def parse_gatttool_output(output: str) -> int | None:
    matches = list(GATT_HEX_VALUE.finditer(output))
    if not matches:
        return None
    raw = re.sub(r"\s+", "", matches[-1].group(1))
    if len(raw) != 2:
        return None
    percentage = int(raw, 16)
    return percentage if 0 <= percentage <= 100 else None


def _bluez_battery(device: Device) -> int | None:
    if not device.object_path:
        return None
    result = _run(
        [
            "busctl",
            "--system",
            "get-property",
            "org.bluez",
            device.object_path,
            "org.bluez.Battery1",
            "Percentage",
        ],
        timeout=2,
    )
    if result.returncode != 0:
        return None
    match = re.search(r"\b(\d{1,3})\s*$", result.stdout)
    if not match:
        return None
    percentage = int(match.group(1))
    return percentage if 0 <= percentage <= 100 else None


def read_battery(
    device: Device,
    *,
    adapters: Sequence[str] | None = None,
    timeout: float = 10.0,
) -> Reading:
    percentage = _bluez_battery(device)
    if percentage is not None:
        return Reading(
            device=device,
            percentage=percentage,
            adapter=device.adapter,
            source="BlueZ Battery1",
            read_at=datetime.now(),
        )

    gatttool = shutil.which("gatttool")
    if not gatttool:
        raise BatteryError(
            "Falta «gatttool». Instala el paquete bluez para leer la batería por GATT."
        )

    tree = bluez_tree()
    adapter_names = list(adapters) if adapters is not None else available_adapters(tree)
    errors: list[str] = []
    for adapter in adapter_order(device, adapter_names or [device.adapter]):
        try:
            result = _run(
                [
                    gatttool,
                    "-i",
                    adapter,
                    "-b",
                    device.address,
                    "--char-read",
                    "-u",
                    BATTERY_UUID,
                ],
                timeout=timeout,
            )
        except BatteryError as exc:
            errors.append(f"{adapter}: {exc}")
            continue
        combined = "\n".join(part for part in (result.stdout, result.stderr) if part)
        percentage = parse_gatttool_output(combined)
        if percentage is not None:
            return Reading(
                device=device,
                percentage=percentage,
                adapter=adapter,
                source="GATT 0x2A19",
                read_at=datetime.now(),
            )
        detail = combined.strip().splitlines()
        if detail:
            errors.append(f"{adapter}: {detail[-1][:180]}")

    detail = f" Último detalle: {errors[-1]}." if errors else ""
    raise BatteryError(
        "La bocina no publicó su nivel de batería. Mantenla encendida y cerca; "
        "algunos modelos no ofrecen esta lectura por Bluetooth." + detail
    )


def sample_battery(
    preferred_address: str | None = None, *, timeout: float = 10.0
) -> Reading:
    device = find_device(preferred_address)
    return read_battery(device, timeout=timeout)


def _print_cli(args: argparse.Namespace) -> int:
    interval = max(0.0, args.watch)
    while True:
        try:
            reading = sample_battery(args.address, timeout=args.timeout)
        except (BatteryError, ValueError) as exc:
            if args.json:
                print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
            else:
                print(f"Error: {exc}", file=sys.stderr)
            if not interval:
                return 1
        else:
            if args.json:
                payload = {
                    "ok": True,
                    "device": reading.device.name,
                    "address": reading.device.address,
                    "percentage": reading.percentage,
                    "adapter": reading.adapter,
                    "source": reading.source,
                    "read_at": reading.read_at.isoformat(timespec="seconds"),
                }
                print(json.dumps(payload, ensure_ascii=False), flush=True)
            else:
                stamp = reading.read_at.strftime("%H:%M:%S")
                print(
                    f"{reading.device.name}: {reading.percentage}%"
                    f" · actualizado {stamp}",
                    flush=True,
                )
            if not interval:
                return 0
        time.sleep(interval)


def _battery_icon(percentage: int) -> str:
    if percentage <= 10:
        return "battery-empty-symbolic"
    if percentage <= 30:
        return "battery-low-symbolic"
    if percentage <= 60:
        return "battery-good-symbolic"
    return "battery-full-symbolic"


def _battery_message(percentage: int) -> str:
    if percentage <= 5:
        return "Batería crítica · conecta el cargador ahora"
    if percentage <= 15:
        return "Batería baja · conviene cargarla"
    if percentage <= 30:
        return "Queda poca batería"
    return "Lectura directa de la bocina"


def run_gui(args: argparse.Namespace) -> int:
    try:
        import gi

        gi.require_version("Adw", "1")
        gi.require_version("Gtk", "4.0")
        from gi.repository import Adw, Gdk, Gio, GLib, Gtk
    except (ImportError, ValueError) as exc:
        print(
            "No se pudo iniciar la interfaz GTK. Ejecuta con --cli para usar la terminal. "
            f"Detalle: {exc}",
            file=sys.stderr,
        )
        return 1

    from bocina_audio import get_audio_state, set_muted, set_volume
    from bocina_charging import estimate_minutes_to_full, read_charging_info
    from bocina_client import decode_status_payload, request as daemon_request
    from bocina_power import power_speaker
    from bocina_state import load_history, record_reading

    css_provider = Gtk.CssProvider()
    css_provider.load_from_data(
        """
        .battery-value {
            font-size: 44pt;
            font-weight: 700;
            letter-spacing: -0.04em;
        }

        progressbar.battery-bar > trough {
            min-height: 8px;
            border-radius: 999px;
        }

        progressbar.battery-bar > trough > progress {
            min-height: 8px;
            border-radius: 999px;
        }
        """,
        -1,
    )
    display = Gdk.Display.get_default()
    if display is not None:
        Gtk.StyleContext.add_provider_for_display(
            display, css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    class BatteryWindow(Adw.ApplicationWindow):
        def __init__(self, app: Adw.Application) -> None:
            super().__init__(application=app)
            self.preferred_address = args.address
            self.interval = max(0, args.interval)
            self._generation = 0
            self._auto_source: int | None = None
            self._has_reading = False
            self._last_reading: Reading | None = None
            self._executor = ThreadPoolExecutor(max_workers=1)
            self._audio = None
            self._history = []
            self._updating_audio = False
            self._volume_debounce: int | None = None

            self.set_title("Batería de bocina")
            self.set_default_size(430, 720)

            header = Gtk.HeaderBar()
            self.refresh_button = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
            self.refresh_button.set_tooltip_text("Volver a leer la batería")
            self.refresh_button.set_accessible_role(Gtk.AccessibleRole.BUTTON)
            self.refresh_button.update_property(
                [Gtk.AccessibleProperty.LABEL], ["Volver a leer la batería"]
            )
            self.refresh_button.connect("clicked", lambda _button: self.refresh(force=True))
            header.pack_start(self.refresh_button)

            self.spinner = Gtk.Spinner()
            header.pack_end(self.spinner)

            toolbar = Adw.ToolbarView()
            toolbar.add_top_bar(header)

            clamp = Adw.Clamp()
            clamp.set_maximum_size(430)
            clamp.set_tightening_threshold(320)

            self.content_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=28)
            self.content_box.set_margin_top(26)
            self.content_box.set_margin_bottom(30)
            self.content_box.set_margin_start(26)
            self.content_box.set_margin_end(26)
            clamp.set_child(self.content_box)

            scroller = Gtk.ScrolledWindow()
            scroller.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
            scroller.set_child(clamp)
            toolbar.set_content(scroller)
            self.toast_overlay = Adw.ToastOverlay()
            self.toast_overlay.set_child(toolbar)
            self.set_content(self.toast_overlay)

            self.stack = Gtk.Stack()
            self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
            self.stack.set_transition_duration(180)
            self.stack.set_vexpand(True)
            self.content_box.append(self.stack)

            self.reading_page = self._build_reading_page()
            self.stack.add_named(self.reading_page, "reading")

            self.loading_page = Adw.StatusPage()
            self.loading_page.set_title("Consultando la bocina")
            self.loading_page.set_description("Buscando el nivel por Bluetooth…")
            loading_spinner = Gtk.Spinner()
            loading_spinner.set_size_request(32, 32)
            loading_spinner.start()
            self.loading_page.set_child(loading_spinner)
            self.stack.add_named(self.loading_page, "loading")

            self.error_page = Adw.StatusPage()
            self.error_page.set_icon_name("network-wireless-offline-symbolic")
            self.error_page.set_title("No pude leer la batería")
            error_actions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            self.retry_button = Gtk.Button(label="Reintentar")
            self.retry_button.add_css_class("suggested-action")
            self.retry_button.connect("clicked", lambda _button: self.refresh(force=True))
            self.power_on_error = Gtk.Button(label="Encender bocina")
            self.power_on_error.connect("clicked", lambda _button: self._power_on())
            error_actions.append(self.retry_button)
            error_actions.append(self.power_on_error)
            self.error_page.set_child(error_actions)
            self.stack.add_named(self.error_page, "error")

            self.connect("close-request", self._on_close)
            self._schedule_auto()
            self.refresh(force=True)

        def _build_reading_page(self) -> Gtk.Widget:
            page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22)
            page.set_valign(Gtk.Align.CENTER)

            device_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            device_card.add_css_class("card")
            device_card.set_margin_start(4)
            device_card.set_margin_end(4)
            device_card.set_margin_top(4)
            device_card.set_margin_bottom(4)
            inner_device = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
            inner_device.set_margin_top(16)
            inner_device.set_margin_bottom(16)
            inner_device.set_margin_start(18)
            inner_device.set_margin_end(18)
            speaker_icon = Gtk.Image.new_from_icon_name("audio-speakers-symbolic")
            speaker_icon.set_pixel_size(30)
            speaker_icon.set_valign(Gtk.Align.CENTER)
            inner_device.append(speaker_icon)

            device_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            device_text.set_hexpand(True)
            self.device_name = Gtk.Label(label="Bocina")
            self.device_name.set_xalign(0)
            self.device_name.add_css_class("title-3")
            self.device_name.set_ellipsize(3)
            self.device_state = Gtk.Label(label="Conectada")
            self.device_state.set_xalign(0)
            self.device_state.add_css_class("dim-label")
            self.device_state.add_css_class("caption")
            device_text.append(self.device_name)
            device_text.append(self.device_state)
            inner_device.append(device_text)
            device_card.append(inner_device)
            page.append(device_card)

            reading_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            reading_box.set_halign(Gtk.Align.CENTER)
            percent_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            percent_row.set_halign(Gtk.Align.CENTER)
            self.battery_icon = Gtk.Image.new_from_icon_name("battery-good-symbolic")
            self.battery_icon.set_pixel_size(42)
            self.battery_icon.set_valign(Gtk.Align.END)
            self.battery_icon.set_margin_bottom(15)
            percent_row.append(self.battery_icon)
            self.percentage_label = Gtk.Label(label="—")
            self.percentage_label.add_css_class("battery-value")
            self.percentage_label.update_property(
                [Gtk.AccessibleProperty.LABEL], ["Batería"]
            )
            percent_row.append(self.percentage_label)
            reading_box.append(percent_row)
            self.battery_message = Gtk.Label(label="")
            self.battery_message.add_css_class("dim-label")
            reading_box.append(self.battery_message)
            page.append(reading_box)

            self.battery_bar = Gtk.ProgressBar()
            self.battery_bar.set_show_text(False)
            self.battery_bar.add_css_class("battery-bar")
            self.battery_bar.set_accessible_role(Gtk.AccessibleRole.PROGRESS_BAR)
            page.append(self.battery_bar)

            details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            details.add_css_class("card")
            details_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            details_inner.set_margin_top(16)
            details_inner.set_margin_bottom(16)
            details_inner.set_margin_start(18)
            details_inner.set_margin_end(18)
            details.append(details_inner)

            updated_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            updated_title = Gtk.Label(label="Última lectura")
            updated_title.set_xalign(0)
            updated_title.set_hexpand(True)
            self.updated_label = Gtk.Label(label="Ahora")
            self.updated_label.set_xalign(1)
            self.updated_label.add_css_class("dim-label")
            updated_row.append(updated_title)
            updated_row.append(self.updated_label)
            details_inner.append(updated_row)

            charge_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            charge_title = Gtk.Label(label="Carga")
            charge_title.set_xalign(0)
            charge_title.set_hexpand(True)
            self.charge_label = Gtk.Label(label="Consultando…")
            self.charge_label.set_xalign(1)
            self.charge_label.add_css_class("dim-label")
            charge_row.append(charge_title)
            charge_row.append(self.charge_label)
            details_inner.append(charge_row)

            volume_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            volume_title = Gtk.Label(label="Volumen")
            volume_title.set_xalign(0)
            volume_title.set_size_request(74, -1)
            self.volume_scale = Gtk.Scale.new_with_range(
                Gtk.Orientation.HORIZONTAL, 0, 100, 1
            )
            self.volume_scale.set_draw_value(False)
            self.volume_scale.set_hexpand(True)
            self.volume_scale.set_sensitive(False)
            self.volume_scale.connect("value-changed", self._on_volume_changed)
            self.mute_button = Gtk.Button.new_from_icon_name(
                "audio-volume-high-symbolic"
            )
            self.mute_button.set_tooltip_text("Silenciar o activar el sonido")
            self.mute_button.set_sensitive(False)
            self.mute_button.connect("clicked", lambda _button: self._toggle_mute())
            volume_row.append(volume_title)
            volume_row.append(self.volume_scale)
            volume_row.append(self.mute_button)
            details_inner.append(volume_row)

            auto_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            auto_text = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            auto_text.set_hexpand(True)
            auto_title = Gtk.Label(label="Actualizar automáticamente")
            auto_title.set_xalign(0)
            self.auto_subtitle = Gtk.Label(
                label=f"Cada {self.interval} segundos"
                if self.interval
                else "Desactivado"
            )
            self.auto_subtitle.set_xalign(0)
            self.auto_subtitle.add_css_class("dim-label")
            self.auto_subtitle.add_css_class("caption")
            auto_text.append(auto_title)
            auto_text.append(self.auto_subtitle)
            self.auto_switch = Gtk.Switch()
            self.auto_switch.set_active(self.interval > 0)
            self.auto_switch.set_valign(Gtk.Align.CENTER)
            self.auto_switch.connect("notify::active", self._on_auto_changed)
            auto_row.append(auto_text)
            auto_row.append(self.auto_switch)
            details_inner.append(auto_row)
            page.append(details)

            history_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            history_card.add_css_class("card")
            history_inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            history_inner.set_margin_top(16)
            history_inner.set_margin_bottom(16)
            history_inner.set_margin_start(18)
            history_inner.set_margin_end(18)
            history_header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            history_title = Gtk.Label(label="Historial · 7 días")
            history_title.set_xalign(0)
            history_title.set_hexpand(True)
            self.history_summary = Gtk.Label(label="Recopilando datos")
            self.history_summary.add_css_class("dim-label")
            self.history_summary.add_css_class("caption")
            history_header.append(history_title)
            history_header.append(self.history_summary)
            history_inner.append(history_header)
            self.history_area = Gtk.DrawingArea()
            self.history_area.set_content_height(128)
            self.history_area.set_draw_func(self._draw_history)
            self.history_area.update_property(
                [Gtk.AccessibleProperty.LABEL], ["Historial de batería de siete días"]
            )
            history_inner.append(self.history_area)
            history_card.append(history_inner)
            page.append(history_card)

            power_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            self.power_off_button = Gtk.Button(label="Apagar bocina")
            self.power_off_button.add_css_class("destructive-action")
            self.power_off_button.connect("clicked", lambda _button: self._confirm_power_off())
            power_row.append(self.power_off_button)
            page.append(power_row)

            self.source_label = Gtk.Label(label="")
            self.source_label.add_css_class("dim-label")
            self.source_label.add_css_class("caption")
            page.append(self.source_label)
            return page

        def _on_volume_changed(self, scale: Gtk.Scale) -> None:
            if self._updating_audio or self._audio is None:
                return
            if self._volume_debounce is not None:
                GLib.source_remove(self._volume_debounce)
            value = int(scale.get_value())
            self._volume_debounce = GLib.timeout_add(
                180, self._apply_volume, value
            )

        def _apply_volume(self, value: int) -> bool:
            self._volume_debounce = None
            address = (
                self._last_reading.device.address
                if hasattr(self, "_last_reading") and self._last_reading
                else self.preferred_address or remembered_speaker_address()
            )

            def worker() -> None:
                try:
                    response = daemon_request(
                        {"command": "volume", "percent": value, "address": address}
                    )
                    if not response.get("ok"):
                        raise ConnectionError(response.get("error", "Error del daemon"))
                except (OSError, ValueError, ConnectionError):
                    try:
                        audio = set_volume(value, address)
                    except BatteryError as exc:
                        GLib.idle_add(self._show_toast, str(exc))
                        return
                GLib.idle_add(self._apply_audio_state, get_audio_state(address))

            self._executor.submit(worker)
            return False

        def _toggle_mute(self) -> None:
            if self._audio is None:
                return
            address = self._last_reading.device.address if hasattr(self, "_last_reading") else None
            desired = not self._audio.muted

            def worker() -> None:
                try:
                    response = daemon_request(
                        {
                            "command": "mute",
                            "value": "on" if desired else "off",
                            "address": address,
                        }
                    )
                    if not response.get("ok"):
                        raise ConnectionError(response.get("error", "Error del daemon"))
                except (OSError, ValueError, ConnectionError):
                    try:
                        set_muted(desired, address)
                    except BatteryError as exc:
                        GLib.idle_add(self._show_toast, str(exc))
                        return
                GLib.idle_add(self._apply_audio_state, get_audio_state(address))

            self._executor.submit(worker)

        def _apply_audio_state(self, audio) -> bool:
            self._audio = audio
            self._updating_audio = True
            if audio.volume is not None:
                self.volume_scale.set_value(audio.volume)
            self.volume_scale.set_sensitive(audio.sink_name is not None)
            self.mute_button.set_sensitive(audio.sink_name is not None)
            self.mute_button.set_icon_name(
                "audio-volume-muted-symbolic"
                if audio.muted
                else "audio-volume-high-symbolic"
            )
            self.mute_button.set_tooltip_text(
                "Activar sonido" if audio.muted else "Silenciar"
            )
            self._updating_audio = False
            return False

        def _draw_history(
            self, _area: Gtk.DrawingArea, cr, width: int, height: int
        ) -> None:
            margin_x = 8.0
            margin_y = 10.0
            cr.set_line_width(1.0)
            for level in (25, 50, 75, 100):
                y = margin_y + (100 - level) / 100 * (height - 2 * margin_y)
                cr.set_source_rgba(0.65, 0.65, 0.65, 0.18)
                cr.move_to(margin_x, y)
                cr.line_to(width - margin_x, y)
                cr.stroke()

            if not self._history:
                cr.set_source_rgba(0.75, 0.75, 0.75, 0.75)
                cr.select_font_face("Sans", 0, 0)
                cr.set_font_size(12)
                cr.move_to(margin_x, height / 2)
                cr.show_text("La gráfica aparecerá después de varias lecturas.")
                return

            start = self._history[0].timestamp
            end = self._history[-1].timestamp
            span = max(1.0, (end - start).total_seconds())
            points = []
            for point in self._history:
                x = margin_x + (
                    (point.timestamp - start).total_seconds() / span
                ) * (width - 2 * margin_x)
                y = margin_y + (
                    (100 - point.percentage) / 100
                ) * (height - 2 * margin_y)
                points.append((x, y))

            if len(points) == 1:
                points = [(margin_x, points[0][1]), (width - margin_x, points[0][1])]

            cr.set_source_rgba(0.57, 0.81, 0.61, 1.0)
            cr.set_line_width(2.5)
            cr.move_to(*points[0])
            for x, y in points[1:]:
                cr.line_to(x, y)
            cr.stroke()

            cr.set_source_rgba(0.57, 0.81, 0.61, 1.0)
            for x, y in points[-14:]:
                cr.arc(x, y, 3.0, 0, 2 * 3.141592653589793)
                cr.fill()

        def _update_history(self, reading: Reading) -> None:
            self._history = load_history(7, address=reading.device.address)
            if self._history:
                values = [point.percentage for point in self._history]
                self.history_summary.set_text(
                    f"{min(values)}–{max(values)}% · {len(values)} muestras"
                )
            else:
                self.history_summary.set_text("Recopilando datos")
            self.history_area.queue_draw()

        def _confirm_power_off(self) -> None:
            if not hasattr(self, "_last_reading") or self._last_reading is None:
                self._show_toast("No hay una lectura activa.")
                return
            dialog = Gtk.AlertDialog(
                message=f"¿Apagar {self._last_reading.device.name}?",
                detail="La reproducción Bluetooth se detendrá.",
                buttons=["Cancelar", "Apagar"],
                cancel_button=0,
                default_button=0,
            )
            dialog.choose(self, None, self._power_off_choice)

        def _power_off_choice(self, dialog: Gtk.AlertDialog, result, _data=None) -> None:
            try:
                if dialog.choose_finish(result) == 1:
                    self._run_power("off", self._last_reading.device.address)
            except GLib.Error:
                pass

        def _power_on(self) -> None:
            address = self.preferred_address or remembered_speaker_address()
            if not address:
                self._show_toast("Primero configura la dirección MAC de la bocina.")
                return
            self._run_power("on", address)

        def _run_power(self, action: str, address: str) -> None:
            self.power_off_button.set_sensitive(False)
            self.power_on_error.set_sensitive(False)

            def worker() -> None:
                try:
                    response = daemon_request(
                        {
                            "command": "power",
                            "action": action,
                            "address": address,
                        },
                        timeout=35,
                    )
                    if not response.get("ok"):
                        raise ConnectionError(response.get("error", "Error del daemon"))
                except (OSError, ValueError, ConnectionError):
                    try:
                        power_speaker(action, address)
                    except (BatteryError, ValueError) as exc:
                        GLib.idle_add(self._power_finished, False, str(exc))
                        return
                GLib.idle_add(
                    self._power_finished,
                    True,
                    "Orden enviada. La conexión puede tardar unos segundos.",
                )

            self._executor.submit(worker)

        def _power_finished(self, success: bool, message: str) -> bool:
            self.power_off_button.set_sensitive(True)
            self.power_on_error.set_sensitive(True)
            self._show_toast(message)
            if success:
                GLib.timeout_add_seconds(4, self.refresh)
            return False

        def _show_toast(self, message: str) -> bool:
            toast = Adw.Toast.new(message)
            toast.set_timeout(4)
            self.toast_overlay.add_toast(toast)
            return False

        def _schedule_auto(self) -> None:
            if self._auto_source is not None:
                GLib.source_remove(self._auto_source)
                self._auto_source = None
            if self.interval:
                self._auto_source = GLib.timeout_add_seconds(
                    self.interval, self._on_auto_timeout
                )

        def _on_auto_timeout(self) -> bool:
            if self.auto_switch.get_active():
                self.refresh(force=False)
                return True
            self._auto_source = None
            return False

        def _on_auto_changed(self, switch: Gtk.Switch, _parameter: object) -> None:
            if switch.get_active():
                if self.interval <= 0:
                    self.interval = 60
                self.auto_subtitle.set_text(f"Cada {self.interval} segundos")
            else:
                self.auto_subtitle.set_text("Desactivado")
            self._schedule_auto()

        def refresh(self, *, force: bool = False) -> None:
            self._generation += 1
            generation = self._generation
            self.refresh_button.set_sensitive(False)
            self.spinner.start()
            if not self._has_reading:
                self.stack.set_visible_child_name("loading")
            self._executor.submit(self._read_worker, generation, force)

        def _read_worker(self, generation: int, force: bool) -> None:
            try:
                response = daemon_request(
                    {
                        "command": "status",
                        "force": force,
                        "address": self.preferred_address,
                    },
                    timeout=20,
                )
                reading, charging, estimate = decode_status_payload(response)
            except (OSError, ValueError, ConnectionError, KeyError):
                try:
                    device = find_device(self.preferred_address)
                    try:
                        charging = read_charging_info(device.address, timeout=4)
                        reading = Reading(
                            device=device,
                            percentage=charging.battery_level,
                            adapter="cpc",
                            source="CPC battery feature",
                            read_at=datetime.now(),
                        )
                    except (BatteryError, OSError, ValueError):
                        charging = None
                        reading = sample_battery(
                            device.address, timeout=max(3.0, args.timeout)
                        )
                    history = load_history(7, address=reading.device.address)
                    estimate = (
                        estimate_minutes_to_full(
                            [
                                (point.timestamp, point.percentage, point.charging_code)
                                for point in history
                                if point.charging_code is not None
                            ],
                            reading.percentage,
                            charging.charging_code,
                        )
                        if charging
                        else None
                    )
                except (BatteryError, OSError, ValueError):
                    exc = sys.exc_info()[1]
                    GLib.idle_add(self._apply_error, generation, str(exc))
                    return
            else:
                pass
            GLib.idle_add(
                self._apply_reading,
                generation,
                reading,
                charging,
                estimate,
            )

        def _apply_error(self, generation: int, message: str) -> bool:
            if generation != self._generation:
                return False
            self._has_reading = False
            self.error_page.set_description(message)
            self.stack.set_visible_child_name("error")
            self.refresh_button.set_sensitive(True)
            self.spinner.stop()
            return False

        def _apply_reading(
            self,
            generation: int,
            reading: Reading,
            charging=None,
            estimate: int | None = None,
        ) -> bool:
            if generation != self._generation:
                return False
            self._has_reading = True
            self._last_reading = reading
            record_reading(
                reading,
                charging_code=charging.charging_code if charging else None,
            )
            self.device_name.set_text(reading.device.name)
            self.device_state.set_text(f"Conectada · {reading.device.address}")
            self.percentage_label.set_text(f"{reading.percentage}%")
            self.percentage_label.update_property(
                [Gtk.AccessibleProperty.LABEL],
                [f"Batería al {reading.percentage} por ciento"],
            )
            self.battery_icon.set_from_icon_name(_battery_icon(reading.percentage))
            self.battery_bar.set_fraction(reading.percentage / 100)
            self.battery_bar.update_property(
                [Gtk.AccessibleProperty.VALUE_TEXT],
                [f"{reading.percentage} por ciento"],
            )
            self.battery_message.set_text(_battery_message(reading.percentage))
            if charging is None:
                self.charge_label.set_text("No disponible")
            elif charging.is_charging and estimate is not None:
                hours, minutes = divmod(estimate, 60)
                duration = (
                    f"{hours} h {minutes} min" if hours else f"{minutes} min"
                )
                self.charge_label.set_text(f"{charging.label} · aprox. {duration}")
            elif charging.is_charging:
                self.charge_label.set_text(
                    f"{charging.label} · midiendo tiempo restante"
                )
            else:
                self.charge_label.set_text(charging.label)
            self.updated_label.set_text(reading.read_at.strftime("%H:%M"))
            self.source_label.set_text(
                f"Lectura directa por {reading.source} · adaptador {reading.adapter}"
            )
            self._apply_audio_state(get_audio_state(reading.device.address))
            self._update_history(reading)
            self.stack.set_visible_child_name("reading")
            self.refresh_button.set_sensitive(True)
            self.spinner.stop()
            return False

        def _on_close(self, _window: Gtk.Window) -> bool:
            self._generation += 1
            if self._auto_source is not None:
                GLib.source_remove(self._auto_source)
                self._auto_source = None
            self._executor.shutdown(wait=False, cancel_futures=True)
            return False

    class BatteryApplication(Adw.Application):
        def __init__(self) -> None:
            super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
            self.window: BatteryWindow | None = None

        def do_activate(self) -> None:
            if self.window is None:
                self.window = BatteryWindow(self)
            self.window.present()

    app = BatteryApplication()
    refresh_action = Gio.SimpleAction.new("refresh", None)
    refresh_action.connect(
        "activate",
        lambda *_args: app.window.refresh(force=True) if app.window else None,
    )
    app.add_action(refresh_action)
    app.set_accels_for_action("app.refresh", ["<Control>r"])
    return app.run([sys.argv[0], *args.gui_args])


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Muestra el porcentaje real de batería de una bocina Bluetooth."
    )
    parser.add_argument(
        "--address",
        type=normalize_address,
        help="Dirección MAC de la bocina (por defecto, la salida Bluetooth activa).",
    )
    parser.add_argument(
        "--cli",
        action="store_true",
        help="Leer una vez en la terminal en lugar de abrir la ventana.",
    )
    parser.add_argument(
        "--tray",
        action="store_true",
        help="Mantener un indicador en la bandeja del panel de COSMIC.",
    )
    parser.add_argument(
        "--monitor",
        action="store_true",
        help="Mantener alertas e historial sin mostrar un icono de bandeja.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Imprimir una lectura JSON y salir.",
    )
    parser.add_argument(
        "--watch",
        type=float,
        default=0,
        metavar="SEGUNDOS",
        help="En modo terminal, repetir la lectura cada N segundos.",
    )
    parser.add_argument(
        "--interval",
        type=int,
        default=60,
        metavar="SEGUNDOS",
        help="Intervalo de la actualización automática de la ventana (0 la desactiva).",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10,
        metavar="SEGUNDOS",
        help="Tiempo máximo para cada intento GATT.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    raw_arguments = list(argv) if argv is not None else sys.argv[1:]
    if raw_arguments[:1] == ["--api"]:
        from bocina_api import main as api_main

        return api_main(raw_arguments[1:])
    parser = build_parser()
    args, gui_args = parser.parse_known_args(raw_arguments)
    args.gui_args = gui_args
    if args.cli or args.json:
        return _print_cli(args)
    if args.tray:
        from bocina_tray import run_tray

        return run_tray(args.address)
    if args.monitor:
        from bocina_tray import run_tray

        return run_tray(args.address, passive=True)
    return run_gui(args)


if __name__ == "__main__":
    raise SystemExit(main())

