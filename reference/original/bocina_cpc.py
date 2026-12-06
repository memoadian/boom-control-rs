"""Minimal Linux RFCOMM client for BOOM 4 remote activation and power off."""

from __future__ import annotations

import re
import socket
import time
from dataclasses import dataclass

from bocina_bateria import BatteryError, _run


REMOTE_POWER_FEATURE = 0x0106


def crc16(data: bytes) -> int:
    value = 0xFFFF
    for byte in data:
        value ^= byte
        for _ in range(8):
            value = (value >> 1) ^ 0x8408 if value & 1 else value >> 1
    return value


def packet(category: int, operation: int, sequence: int, payload: bytes = b"") -> bytes:
    body = bytes([0, category, (operation << 4) | sequence]) + payload
    prefix = bytes([0x13, 0xA0 | (len(body) >> 8), len(body) & 0xFF]) + body
    return prefix + crc16(prefix).to_bytes(2, "little")


def extract_frames(buffer: bytearray) -> list[bytes]:
    frames: list[bytes] = []
    while len(buffer) >= 3:
        if buffer[0] != 0x13 or buffer[1] & 0xF0 != 0xA0:
            del buffer[0]
            continue
        size = (((buffer[1] & 0x0F) << 8) | buffer[2]) + 5
        if size < 8:
            del buffer[0]
            continue
        if len(buffer) < size:
            break
        trailer = int.from_bytes(buffer[size - 2 : size], "little")
        if trailer and crc16(bytes(buffer[: size - 2])) != trailer:
            del buffer[0]
            continue
        frames.append(bytes(buffer[:size]))
        del buffer[:size]
    return frames


def find_rfcomm_channel(address: str, *, timeout: float = 12) -> int:
    result = _run(["sdptool", "browse", address], timeout=timeout)
    output = result.stdout
    blocks = re.split(r"\n(?=Service Name:)", output)
    for block in blocks:
        if not re.search(r"Serial Port|EVERBOOM|SPP", block, re.IGNORECASE):
            continue
        match = re.search(r"Channel:\s*(\d+)", block)
        if match:
            return int(match.group(1))
    return 1


@dataclass
class CpcSession:
    address: str
    channel: int
    sock: socket.socket
    sequence: int = 0
    buffer: bytearray | None = None
    deadline: float | None = None

    def __post_init__(self) -> None:
        self.buffer = bytearray()

    @classmethod
    def connect(cls, address: str, timeout: float = 12) -> "CpcSession":
        deadline = time.monotonic() + timeout
        channel = find_rfcomm_channel(address, timeout=min(12, timeout))
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise BatteryError("Se agotó el tiempo de conexión de control.")
        sock = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
        sock.settimeout(remaining)
        try:
            sock.connect((address, channel))
        except OSError as exc:
            sock.close()
            raise BatteryError(
                "La bocina no aceptó la conexión de control. Enciéndela y cierra "
                f"la app oficial del teléfono. Detalle: {exc}"
            ) from exc
        return cls(address, channel, sock, deadline=deadline)

    def close(self) -> None:
        self.sock.close()

    def __enter__(self) -> "CpcSession":
        return self

    def __exit__(self, *_args: object) -> None:
        self.close()

    def _next_sequence(self) -> int:
        self.sequence = self.sequence % 15 + 1
        return self.sequence

    def request(
        self,
        category: int,
        operation: int,
        payload: bytes = b"",
        timeout: float = 3,
    ) -> bytes:
        deadline = time.monotonic() + timeout
        if self.deadline is not None:
            deadline = min(deadline, self.deadline)
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise BatteryError("Se agotó el tiempo de la operación de control.")
        sequence = self._next_sequence()
        self.sock.settimeout(remaining)
        self.sock.sendall(packet(category, operation, sequence, payload))
        expected = (operation << 4) | sequence
        while time.monotonic() < deadline:
            self.sock.settimeout(max(0.05, deadline - time.monotonic()))
            try:
                chunk = self.sock.recv(4096)
            except TimeoutError:
                break
            if not chunk:
                raise BatteryError("La bocina cerró la conexión de control.")
            assert self.buffer is not None
            self.buffer.extend(chunk)
            for frame in extract_frames(self.buffer):
                if len(frame) < 8 or frame[4] != category or frame[5] != expected:
                    continue
                if frame[3] == 0xFF and len(frame) >= 9:
                    raise BatteryError(f"La bocina rechazó la orden (error {frame[6]}).")
                return frame[6:-2]
        raise BatteryError("La bocina no respondió a la orden de energía.")

    def feature_index(self, feature: int) -> int:
        reply = self.request(0, 0, feature.to_bytes(2, "big"))
        if len(reply) != 3 or reply[0] == 0:
            raise BatteryError("La bocina no ofrece control remoto de energía.")
        return reply[0]

    def set_remote_activation(self, enabled: bool) -> None:
        index = self.feature_index(REMOTE_POWER_FEATURE)
        self.request(index, 1, bytes([1 if enabled else 0]))

    def power_off(self, silent: bool = False) -> None:
        index = self.feature_index(REMOTE_POWER_FEATURE)
        self.request(index, 2, bytes([1 if silent else 0]))


def power_off_boom4(address: str, *, timeout: float = 12) -> None:
    with CpcSession.connect(address, timeout=timeout) as session:
        session.set_remote_activation(True)
        session.power_off(False)
