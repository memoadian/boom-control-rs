"""Remote power control for Ultimate Ears BOOM family speakers."""

from __future__ import annotations

import re
import shutil
import time

from bocina_bateria import (
    BatteryError,
    Device,
    _run,
    adapter_order,
    available_adapters,
    find_device,
)


POWER_HANDLE = "0x0003"
POWER_COMMANDS = {"on": "01", "off": "02"}


def _adapter_address(adapter: str, *, timeout: float = 3) -> str:
    result = _run(
        [
            "busctl",
            "--system",
            "get-property",
            "org.bluez",
            f"/org/bluez/{adapter}",
            "org.bluez.Adapter1",
            "Address",
        ],
        timeout=timeout,
    )
    match = re.search(r'"([0-9A-Fa-f:]{17})"', result.stdout)
    if result.returncode != 0 or not match:
        raise BatteryError(f"No se pudo obtener la dirección de {adapter}.")
    return match.group(1).replace(":", "").upper()


def power_speaker(
    action: str,
    address: str,
    adapter: str | None = None,
    *,
    timeout: float = 15,
) -> str:
    if action not in POWER_COMMANDS:
        raise ValueError("La acción debe ser «on» u «off».")
    deadline = time.monotonic() + timeout

    def remaining() -> float:
        budget = deadline - time.monotonic()
        if budget <= 0:
            raise BatteryError("Se agotó el tiempo para cambiar la energía de la bocina.")
        return budget

    if action == "off":
        try:
            from bocina_cpc import power_off_boom4

            power_off_boom4(address, timeout=remaining())
            return "cpc-rfcomm"
        except (BatteryError, OSError):
            # Older BOOM models use the BLE power characteristic instead.
            pass

    gatttool = shutil.which("gatttool")
    if not gatttool:
        raise BatteryError("Falta «gatttool» para controlar la energía de la bocina.")

    # During shutdown, all fallback work must fit the logind delay budget too.
    if action == "off":
        tree = _run(["busctl", "--system", "tree", "org.bluez"], timeout=remaining())
        adapters = available_adapters(tree.stdout)
    else:
        adapters = available_adapters()
    if adapter:
        candidates = [adapter]
    elif action == "off":
        candidates = adapters
        # Prioritize the adapter actually connected to this speaker.
        for candidate in adapters:
            connected = _run(
                [
                    "busctl", "--system", "get-property", "org.bluez",
                    f"/org/bluez/{candidate}/dev_{address.replace(':', '_')}",
                    "org.bluez.Device1", "Connected",
                ],
                timeout=remaining(),
            )
            if connected.stdout.strip() == "b true":
                candidates = adapter_order(Device(address, "Bocina", candidate), adapters)
                break
    else:
        try:
            device = find_device(address)
            candidates = adapter_order(device, adapters)
        except BatteryError:
            candidates = adapters or ["hci0"]

    errors: list[str] = []
    for candidate in candidates:
        try:
            host = _adapter_address(
                candidate, timeout=min(3, remaining()) if action == "off" else 3
            )
            payload = host + POWER_COMMANDS[action]
            result = _run(
                [
                    gatttool,
                    "-i",
                    candidate,
                    "-b",
                    address,
                    "--char-write-req",
                    "-a",
                    POWER_HANDLE,
                    "-n",
                    payload,
                ],
                timeout=remaining() if action == "off" else timeout,
            )
        except BatteryError as exc:
            errors.append(f"{candidate}: {exc}")
            continue
        output = "\n".join((result.stdout, result.stderr))
        if "successfully" in output.lower():
            return candidate
        detail = output.strip().splitlines()
        if detail:
            errors.append(f"{candidate}: {detail[-1][:180]}")
    detail = errors[-1] if errors else "la bocina no respondió"
    raise BatteryError(
        "No se pudo cambiar la energía de la bocina. Enciéndela una vez manualmente "
        f"y vuelve a intentarlo. Detalle: {detail}"
    )
