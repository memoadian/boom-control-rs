"""Small Unix-socket client for the central Batería de bocina daemon."""

from __future__ import annotations

import json
import os
import socket
from datetime import datetime
from pathlib import Path
from typing import Any

from bocina_bateria import Device, Reading
from bocina_charging import ChargingInfo


def runtime_directory() -> Path:
    base = Path(os.environ.get("XDG_RUNTIME_DIR", f"/tmp/bocina-bateria-{os.getuid()}"))
    return base / "bocina-bateria"


def socket_path() -> Path:
    return runtime_directory() / "control.sock"


def request(payload: dict[str, Any], timeout: float = 12) -> dict[str, Any]:
    data = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
    path = socket_path()
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
        connection.settimeout(timeout)
        connection.connect(str(path))
        connection.sendall(data)
        response = bytearray()
        while not response.endswith(b"\n"):
            chunk = connection.recv(65536)
            if not chunk:
                break
            response.extend(chunk)
            if len(response) > 4 * 1024 * 1024:
                raise ValueError("La respuesta del daemon es demasiado grande.")
    if not response:
        raise ConnectionError("El daemon cerró la conexión sin responder.")
    decoded = json.loads(response.decode("utf-8"))
    if not isinstance(decoded, dict):
        raise ValueError("El daemon devolvió una respuesta no válida.")
    return decoded


def status(force: bool = False, address: str | None = None) -> dict[str, Any]:
    payload: dict[str, Any] = {"command": "status", "force": force}
    if address:
        payload["address"] = address
    return request(payload, timeout=20)


def decode_status_payload(
    payload: dict[str, Any],
) -> tuple[Reading, ChargingInfo | None, int | None]:
    if not payload.get("ok"):
        raise ConnectionError(str(payload.get("error", "El daemon no devolvió estado.")))
    address = str(payload["address"])
    device = Device(
        address=address,
        name=str(payload.get("device", "Bocina Bluetooth")),
        adapter="daemon",
        connected=True,
        icon="audio-card",
    )
    reading = Reading(
        device=device,
        percentage=int(payload["percentage"]),
        adapter="daemon",
        source=str(payload.get("source", "daemon")),
        read_at=datetime.fromisoformat(str(payload["read_at"])),
    )
    charging_payload = payload.get("charging")
    charging = (
        ChargingInfo(
            battery_level=int(charging_payload["battery_level"]),
            user_soc=int(charging_payload["user_soc"]),
            charging_code=int(charging_payload["code"]),
        )
        if isinstance(charging_payload, dict)
        else None
    )
    estimate = payload.get("minutes_to_full")
    return reading, charging, int(estimate) if estimate is not None else None


def daemon_available() -> bool:
    try:
        return bool(request({"command": "ping"}, timeout=0.5).get("ok"))
    except (OSError, ValueError, ConnectionError, json.JSONDecodeError, socket.timeout):
        return False

