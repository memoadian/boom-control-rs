#!/usr/bin/python3
"""Install the Rust service for the current user, or restore the previous setup."""

import argparse
from contextlib import suppress
import fcntl
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory, mkdtemp
import time


ROOT = Path(__file__).resolve().parents[1]
LEGACY = "bocina-bateria.service"
SERVICE = "boom-control.service"
STATE_FILES = ("history.jsonl", "alerts.json", "speaker.json", "status-cache.json")


def env_path(name, default):
    return Path(os.environ.get(name) or default).expanduser().absolute()


def exists(path):
    return path.exists() or path.is_symlink()


class Paths:
    def __init__(self):
        home = Path.home()
        config = env_path("XDG_CONFIG_HOME", home / ".config")
        data = env_path("XDG_DATA_HOME", home / ".local/share")
        state = env_path("XDG_STATE_HOME", home / ".local/state")
        bin_dir = env_path("XDG_BIN_HOME", home / ".local/bin")
        self.runtime = env_path("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}")
        self.legacy_state = env_path("BOCINA_BATERIA_STATE_DIR", state / "bocina-bateria")
        self.migrations = state / "boom-control-rs"
        self.active = self.migrations / "active.json"
        self.releases = data / "boom-control-rs/releases"
        self.unit = config / "systemd/user" / SERVICE
        self.launcher = bin_dir / "boom-control"
        self.compat_launcher = bin_dir / "bateria-bocina"
        self.applet = bin_dir / "cosmic-applet-bocina-bateria"
        self.desktop = data / "applications/bocina-bateria.desktop"
        self.panel_entry = data / "applications/com.github.bocina_bateria.CosmicAppletBocina.desktop"


def systemctl(*arguments, check=True):
    result = subprocess.run(
        ["systemctl", "--user", *arguments], text=True, capture_output=True, timeout=40,
    )
    if check and result.returncode:
        detail = result.stderr.strip() or result.stdout.strip()
        raise RuntimeError(f"systemctl --user {' '.join(arguments)}: {detail}")
    return result.stdout.strip()


def atomic_replace(destination, write):
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".boom-", dir=destination.parent) as temporary:
        staged = Path(temporary) / destination.name
        write(staged)
        os.replace(staged, destination)


def copy_file(source, destination):
    if source.is_symlink():
        destination.symlink_to(source.readlink())
    else:
        shutil.copy2(source, destination)


def write_text(path, contents, mode):
    def write(staged):
        staged.write_text(contents, encoding="utf-8")
        staged.chmod(mode)
    atomic_replace(path, write)


def verify_old_clients():
    programs = {"bocina_bateria.py", "bocina_tray.py", "bocina_session.py", "bocina_api.py"}
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        with suppress(OSError):
            if entry.stat().st_uid != os.getuid():
                continue
            command = (entry / "cmdline").read_bytes().split(b"\0")
            if any(Path(os.fsdecode(arg)).name in programs for arg in command[1:]):
                raise RuntimeError(f"Cierra el cliente Python anterior (PID {entry.name}) antes del cambio.")


def executable_id(path):
    with suppress(FileNotFoundError):
        metadata = path.stat()
        return metadata.st_dev, metadata.st_ino
    return None


def refresh_applet(identity):
    if identity is None:
        return
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        with suppress(OSError):
            if entry.stat().st_uid != os.getuid() or executable_id(entry / "exe") != identity:
                continue
            fd = os.pidfd_open(int(entry.name))
            try:
                if executable_id(entry / "exe") == identity:
                    signal.pidfd_send_signal(fd, signal.SIGTERM)
            finally:
                os.close(fd)


def quote_systemd(argument):
    text = str(argument)
    if any(ord(character) < 32 for character in text):
        raise ValueError("Una ruta de instalación contiene caracteres de control.")
    return json.dumps(text.replace("%", "%%").replace("$", "$$"), ensure_ascii=False)


def quote_desktop(path):
    text = str(path).replace("%", "%%")
    for character in ('\\', '"', '`', '$'):
        text = text.replace(character, '\\' + character)
    return '"' + text.replace("\\", "\\\\") + '"'


def speaker_connected(address):
    result = subprocess.run(
        ["pactl", "list", "short", "sinks"], text=True, capture_output=True, timeout=4,
    )
    prefix = "bluez_output." + address.lower().replace(":", "_")
    for row in result.stdout.splitlines():
        fields = row.split("\t")
        if len(fields) >= 2:
            name = fields[1].lower()
            if name == prefix or name.startswith(prefix + "."):
                return True
    return False


def ready(paths, address, reconnect):
    socket = paths.runtime / "boom-control-rs/control.sock"
    command = [str(paths.launcher), "--socket", str(socket), "--timeout", "1", "--api", "ping"]
    for _ in range(40):
        result = subprocess.run(command, text=True, capture_output=True, timeout=7)
        if result.returncode == 0:
            pid = systemctl("show", "-p", "MainPID", "--value", SERVICE)
            if json.loads(result.stdout).get("pid") == int(pid):
                break
        time.sleep(0.25)
    else:
        raise RuntimeError("El socket Rust no respondió desde la nueva unidad.")
    if reconnect:
        deadline = time.monotonic() + 34
        while time.monotonic() < deadline:
            if speaker_connected(address):
                status = subprocess.run(
                    [str(paths.launcher), "--socket", str(socket), "--timeout", "4", "--api", "status"],
                    text=True, capture_output=True, timeout=8,
                )
                if status.returncode == 0 and json.loads(status.stdout).get("powered_on") is True:
                    return
            time.sleep(0.5)
        raise RuntimeError("La bocina estaba conectada antes del cambio y Rust no recuperó su audio.")


def rollback(paths):
    if not paths.active.is_file():
        print("No hay una instalación Rust que revertir.")
        return
    record = json.loads(paths.active.read_text(encoding="utf-8"))
    backup = Path(record["backup"])
    applet_id = executable_id(Path(record["release"]) / "boom-control-applet")
    systemctl("disable", "--now", SERVICE, check=False)
    active = systemctl("show", "-p", "ActiveState", "--value", SERVICE)
    if active not in ("inactive", "failed"):
        raise RuntimeError("No se pudo detener Rust; no se iniciará un segundo controlador.")
    for index, entry in enumerate(record["files"]):
        destination = Path(entry)
        saved = backup / "files" / str(index)
        if exists(saved):
            atomic_replace(destination, lambda staged: copy_file(saved, staged))
        elif exists(destination):
            destination.unlink()
    systemctl("daemon-reload")
    if record["legacy_enabled"]:
        systemctl("enable", LEGACY)
    if record["legacy_active"]:
        systemctl("start", LEGACY)
    refresh_applet(applet_id)
    paths.active.unlink()
    print(f"Instalación anterior restaurada. Respaldo: {backup}")


def install(paths, address):
    if exists(paths.active):
        raise RuntimeError("Ya hay una instalación o migración anterior; usa rollback antes de reinstalar.")
    if exists(paths.launcher) or exists(paths.unit):
        raise RuntimeError("Ya existe el lanzador boom-control o su unidad; no se sobrescribirá.")
    if address is None:
        address = json.loads((paths.legacy_state / "speaker.json").read_text(encoding="utf-8"))["address"]
    if not isinstance(address, str) or not re.fullmatch(r"(?:[0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}", address):
        raise ValueError("Indica una dirección Bluetooth válida con --address.")
    reconnect = speaker_connected(address)
    verify_old_clients()
    old_applet = executable_id(paths.applet)
    legacy_enabled = systemctl("is-enabled", LEGACY, check=False) == "enabled"
    legacy_active = systemctl("is-active", LEGACY, check=False) == "active"
    daemon = ROOT / "target/release/bocina-daemon"
    applet = ROOT / "clients/cosmic/target/release/boom-control-applet"
    if not daemon.is_file() or not applet.is_file():
        raise RuntimeError("Compila en release el daemon y el applet antes de instalar.")

    backup = Path(mkdtemp(prefix="migration-", dir=paths.migrations))
    files = [paths.unit, paths.launcher, paths.compat_launcher, paths.applet, paths.desktop, paths.panel_entry]
    (backup / "files").mkdir()
    for index, path in enumerate(files):
        if exists(path):
            copy_file(path, backup / "files" / str(index))
    release = paths.releases / backup.name
    (release / "desktop").mkdir(parents=True, mode=0o700)
    for executable in (daemon, applet):
        shutil.copy2(executable, release / executable.name)
    for name in ("boom-control", "client.py", "window.py"):
        shutil.copy2(ROOT / "clients/desktop" / name, release / "desktop" / name)

    unit = (ROOT / "deploy/boom-control.service.in").read_text(encoding="utf-8")
    unit = unit.replace("@DAEMON@", quote_systemd(release / daemon.name))
    unit = unit.replace("@ADDRESS@", address.upper()).replace("@STATE_DIR@", quote_systemd(paths.legacy_state))
    verification = backup / SERVICE
    verification.write_text(unit, encoding="utf-8")
    subprocess.run(["systemd-analyze", "--user", "verify", str(verification)], check=True, timeout=20)

    launcher = release / "desktop/boom-control"
    wrapper = (
        "#!/bin/sh\n"
        f"export BOOM_CONTROL_GTK={shlex.quote(str(launcher))}\n"
        f"exec {shlex.quote(str(release / applet.name))} \"$@\"\n"
    )
    record = {
        "backup": str(backup), "release": str(release), "files": list(map(str, files)),
        "legacy_enabled": legacy_enabled, "legacy_active": legacy_active,
    }
    write_text(paths.active, json.dumps(record, ensure_ascii=False, indent=2), 0o600)
    try:
        atomic_replace(paths.launcher, lambda staged: staged.symlink_to(launcher))
        atomic_replace(paths.compat_launcher, lambda staged: staged.symlink_to(launcher))
        write_text(paths.applet, wrapper, 0o755)
        desktop = (ROOT / "reference/original/bocina-bateria.desktop.in").read_text(encoding="utf-8")
        desktop = re.sub(r"^Exec=.*$", lambda _: f"Exec={quote_desktop(paths.launcher)}", desktop, flags=re.MULTILINE)
        write_text(paths.desktop, desktop, 0o644)
        template = ROOT / "clients/cosmic/resources/io.github.memoadian.boom_control.Applet.desktop.in"
        write_text(paths.panel_entry, template.read_text(encoding="utf-8").replace("@BINARY@", quote_desktop(paths.applet)), 0o644)
        verify_old_clients()
        if legacy_enabled:
            systemctl("disable", "--now", LEGACY)
        elif legacy_active:
            systemctl("stop", LEGACY)
        if systemctl("is-active", LEGACY, check=False) == "active":
            raise RuntimeError("El servicio Python no se detuvo.")
        (backup / "state").mkdir()
        for name in STATE_FILES:
            file = paths.legacy_state / name
            if file.is_file():
                shutil.copy2(file, backup / "state" / name)
        write_text(paths.unit, unit, 0o644)
        systemctl("daemon-reload")
        systemctl("enable", "--now", SERVICE)
        ready(paths, address, reconnect)
        refresh_applet(old_applet)
    except BaseException:
        try:
            rollback(paths)
        except Exception as error:
            print(f"No se completó la reversión automática: {error}", file=sys.stderr)
        raise
    print(f"Instalación Rust activa. Respaldo de la instalación anterior: {backup}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("install", "rollback"))
    parser.add_argument("--address", help="Si se omite, se usa la bocina guardada por Python.")
    args = parser.parse_args()
    if os.getuid() == 0:
        parser.error("Ejecuta la instalación como usuario, sin sudo.")
    paths = Paths()
    paths.migrations.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (paths.migrations / "install.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if args.action == "install":
            install(paths, args.address)
        else:
            rollback(paths)


def interrupted(_signum, _frame):
    raise KeyboardInterrupt


if __name__ == "__main__":
    os.umask(0o077)
    signal.signal(signal.SIGTERM, interrupted)
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, subprocess.SubprocessError, KeyboardInterrupt) as error:
        print(f"No se completó la operación: {error}", file=sys.stderr)
        raise SystemExit(1)
