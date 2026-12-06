#!/usr/bin/env python3
"""JSON command interface used by the GTK window and native COSMIC applet."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Sequence

from bocina_audio import (
    get_audio_state,
    set_default_sink,
    set_muted,
    set_volume,
    wait_for_bluetooth_sink,
)
from bocina_charging import estimate_minutes_to_full, read_charging_info
from bocina_client import request as daemon_request
from bocina_bateria import (
    BatteryError,
    Reading,
    find_device,
    normalize_address,
    remembered_speaker_address,
    sample_battery,
)
from bocina_power import power_speaker
from bocina_state import (
    evaluate_alerts,
    history_as_dicts,
    load_cached_status,
    load_history,
    record_reading,
    remember_speaker,
    save_cached_status,
    show_desktop_notification,
    status_cache_lock,
)


SCRIPT_DIR = Path(__file__).resolve().parent


def _daemon(payload: dict[str, object]) -> dict[str, object] | None:
    try:
        return daemon_request(payload)
    except (OSError, ValueError, ConnectionError):
        return None


def status_payload(
    address: str | None = None,
    *,
    force: bool = False,
) -> dict[str, object]:
    with status_cache_lock() as state_dir:
        cached = load_cached_status(state_dir)
        if (
            not force
            and
            cached is not None
            and "charging" in cached
            and (address is None or cached.get("address") == address)
        ):
            audio = get_audio_state(str(cached.get("address", "")))
            cached["audio"] = audio.as_dict()
            cached["powered_on"] = audio.sink_name is not None
            return cached

        device = find_device(address)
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
            reading = sample_battery(device.address, timeout=8)
        record_reading(
            reading,
            charging_code=charging.charging_code if charging else None,
        )
        evaluate_alerts(reading, show_desktop_notification)
        audio = get_audio_state(reading.device.address)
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
        payload = {
            "ok": True,
            "device": reading.device.name,
            "address": reading.device.address,
            "percentage": reading.percentage,
            "read_at": reading.read_at.isoformat(timespec="seconds"),
            "source": reading.source,
            "audio": audio.as_dict(),
            "powered_on": audio.sink_name is not None,
            "charging": charging.as_dict() if charging else None,
            "minutes_to_full": estimate,
            "history": history_as_dicts(history),
        }
        save_cached_status(payload, state_dir)
        return payload


def _status(address: str | None) -> dict[str, object]:
    return status_payload(address)


def _open_window() -> None:
    environment = os.environ.copy()
    environment.pop("GDK_BACKEND", None)
    subprocess.Popen(
        [sys.executable, str(SCRIPT_DIR / "bocina_bateria.py")],
        env=environment,
        start_new_session=True,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Interfaz JSON de Batería de bocina.")
    parser.add_argument("--address", type=normalize_address)
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("status")

    history = subparsers.add_parser("history")
    history.add_argument("--days", type=int, default=7)

    volume = subparsers.add_parser("volume")
    volume.add_argument("percent", type=int)

    mute = subparsers.add_parser("mute")
    mute.add_argument("value", choices=("on", "off", "toggle"))

    power = subparsers.add_parser("power")
    power.add_argument("action", choices=("on", "off"))
    power.add_argument("--adapter")

    remember = subparsers.add_parser("remember")
    remember.add_argument("address", type=normalize_address)
    remember.add_argument("--name", default="BOOM 4")

    subparsers.add_parser("open-window")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "status":
            payload = _daemon(
                {
                    "command": "status",
                    "force": False,
                    "address": args.address,
                }
            )
            if payload is None:
                payload = _status(args.address)
            elif not payload.get("ok"):
                raise BatteryError(str(payload.get("error", "Error del daemon.")))
        elif args.command == "history":
            address = args.address
            if address is None:
                try:
                    address = find_device().address
                except BatteryError:
                    address = None
            payload = {
                "ok": True,
                "history": history_as_dicts(load_history(args.days, address=address)),
            }
        elif args.command == "volume":
            payload = _daemon(
                {
                    "command": "volume",
                    "percent": args.percent,
                    "address": args.address,
                }
            )
            if payload is None:
                payload = {
                    "ok": True,
                    "audio": set_volume(args.percent, args.address).as_dict(),
                }
            elif not payload.get("ok"):
                raise BatteryError(str(payload.get("error", "Error del daemon.")))
        elif args.command == "mute":
            payload = _daemon(
                {
                    "command": "mute",
                    "value": args.value,
                    "address": args.address,
                }
            )
            if payload is None:
                current = get_audio_state(args.address)
                muted = not current.muted if args.value == "toggle" else args.value == "on"
                payload = {"ok": True, "audio": set_muted(muted, args.address).as_dict()}
            elif not payload.get("ok"):
                raise BatteryError(str(payload.get("error", "Error del daemon.")))
        elif args.command == "power":
            address = (
                args.address
                or remembered_speaker_address()
                or find_device().address
            )
            payload = _daemon(
                {
                    "command": "power",
                    "action": args.action,
                    "address": address,
                }
            )
            if payload is None:
                adapter = power_speaker(args.action, address, args.adapter)
                sink = None
                if args.action == "on":
                    sink = wait_for_bluetooth_sink(address)
                    if sink:
                        set_default_sink(sink)
                payload = {
                    "ok": True,
                    "action": args.action,
                    "adapter": adapter,
                    "audio_sink": sink,
                }
            elif not payload.get("ok"):
                raise BatteryError(str(payload.get("error", "Error del daemon.")))
        elif args.command == "remember":
            remember_speaker(args.address, args.name)
            payload = {"ok": True, "address": args.address, "name": args.name}
        elif args.command == "open-window":
            payload = _daemon({"command": "open-window"})
            if payload is None:
                _open_window()
                payload = {"ok": True}
        else:
            raise BatteryError("Comando desconocido.")
    except (BatteryError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps(payload, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

