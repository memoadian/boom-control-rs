"""Local IPC for the GTK window and terminal interface."""

from dataclasses import dataclass
from datetime import datetime
import json
import os
from pathlib import Path
import socket


MAX_RESPONSE_BYTES = 4 * 1024 * 1024


class DaemonError(RuntimeError):
    pass


@dataclass(frozen=True)
class AudioState:
    sink: str | None
    volume: int | None
    muted: bool

    @classmethod
    def from_reply(cls, reply):
        try:
            sink, volume, muted = reply["sink"], reply["volume"], reply["muted"]
        except (KeyError, TypeError) as exc:
            raise DaemonError("El daemon devolvió un estado de audio inválido.") from exc
        if (
            (sink is not None and not isinstance(sink, str))
            or (volume is not None and (type(volume) is not int or not 0 <= volume <= 150))
            or type(muted) is not bool
        ):
            raise DaemonError("El daemon devolvió un estado de audio inválido.")
        return cls(sink, volume, muted)


@dataclass(frozen=True)
class HistoryPoint:
    timestamp: datetime
    percentage: int


@dataclass(frozen=True)
class ChargingState:
    label: str
    is_charging: bool


@dataclass(frozen=True)
class Status:
    device: str
    address: str
    percentage: int
    read_at: datetime
    source: str
    audio: AudioState
    powered_on: bool
    charging: ChargingState | None
    minutes_to_full: int | None
    history: list[HistoryPoint]

    @classmethod
    def from_reply(cls, reply):
        try:
            device, address, source = reply["device"], reply["address"], reply["source"]
            powered_on, minutes = reply["powered_on"], reply["minutes_to_full"]
            charging = reply["charging"]
            if (
                not all(isinstance(value, str) for value in (device, address, source))
                or type(powered_on) is not bool
                or (minutes is not None and (type(minutes) is not int or minutes < 0))
                or not isinstance(reply["history"], list)
            ):
                raise ValueError("Estado inválido.")
            if charging is not None:
                label, is_charging = charging["label"], charging["is_charging"]
                if not isinstance(label, str) or type(is_charging) is not bool:
                    raise ValueError("Estado de carga inválido.")
                charging = ChargingState(label, is_charging)
            points = [
                HistoryPoint(datetime.fromisoformat(point["timestamp"]), percentage(point["percentage"]))
                for point in reply["history"]
            ]
            return cls(
                device,
                address,
                percentage(reply["percentage"]),
                datetime.fromisoformat(reply["read_at"]),
                source,
                AudioState.from_reply(reply["audio"]),
                powered_on,
                charging,
                minutes,
                points,
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise DaemonError("El daemon devolvió una lectura de batería inválida.") from exc


def percentage(value):
    if type(value) is not int or not 0 <= value <= 100:
        raise ValueError("Porcentaje inválido.")
    return value


class Client:
    def __init__(self, path=None):
        if path is None:
            path = os.environ.get("BOOM_CONTROL_SOCKET")
            if not path:
                directory = os.environ.get("XDG_RUNTIME_DIR")
                if not directory:
                    raise DaemonError("No hay una ruta de socket. Define BOOM_CONTROL_SOCKET.")
                path = Path(directory) / "boom-control-rs/control.sock"
        self.path = Path(path)
        if not self.path.is_absolute():
            raise DaemonError("La ruta del socket de BOOM debe ser absoluta.")

    def request(self, command, *, timeout=None, **parameters):
        if timeout is None:
            if command == "power" and parameters.get("action") == "on":
                timeout = 35
            elif command in ("status", "refresh"):
                timeout = 20
            else:
                timeout = 12
        data = json.dumps({"command": command, **parameters}).encode("utf-8") + b"\n"
        with socket.socket(socket.AF_UNIX) as connection:
            connection.settimeout(5)
            try:
                connection.connect(str(self.path))
            except OSError as exc:
                raise DaemonError(f"No se pudo conectar al daemon en {self.path}: {exc}") from exc
            try:
                connection.sendall(data)
                connection.settimeout(timeout)
                with connection.makefile("rb") as response:
                    raw = response.readline(MAX_RESPONSE_BYTES + 1)
            except OSError as exc:
                raise DaemonError(f"No se pudo completar la orden: {exc}") from exc
        if len(raw) > MAX_RESPONSE_BYTES or not raw.endswith(b"\n"):
            raise DaemonError("Respuesta incompleta o demasiado grande.")
        try:
            reply = json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise DaemonError("Respuesta inválida del daemon.") from exc
        if not isinstance(reply, dict) or type(reply.get("ok")) is not bool:
            raise DaemonError("La respuesta del daemon no indica si la orden se completó.")
        if not reply["ok"]:
            raise DaemonError(reply.get("error") or "El daemon rechazó la orden.")
        return reply

    def status(self, *, force=False, address=None, timeout=None):
        return Status.from_reply(self.request("status", force=force, address=address, timeout=timeout))
