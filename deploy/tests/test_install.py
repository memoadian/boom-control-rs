from contextlib import redirect_stdout
from io import StringIO
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from install import LEGACY, SERVICE, Paths, install, rollback
import install as deployment


class InstallationTests(unittest.TestCase):
    def setUp(self):
        sandbox = Path(self.enterContext(TemporaryDirectory(prefix="boom-install-test-")))
        self.enterContext(patch.dict(os.environ, {
            "HOME": str(sandbox),
            "XDG_CONFIG_HOME": str(sandbox / "config"),
            "XDG_DATA_HOME": str(sandbox / "data"),
            "XDG_STATE_HOME": str(sandbox / "state"),
            "XDG_BIN_HOME": str(sandbox / "bin"),
            "XDG_RUNTIME_DIR": str(sandbox / "run"),
            "BOCINA_BATERIA_STATE_DIR": "",
        }))
        self.enterContext(redirect_stdout(StringIO()))
        self.paths = Paths()
        self.paths.migrations.mkdir(parents=True)
        self.paths.legacy_state.mkdir(parents=True)
        (self.paths.legacy_state / "speaker.json").write_text(json.dumps({"address": "02:00:00:00:00:01"}))
        self.history = self.paths.legacy_state / "history.jsonl"
        self.history.write_text("original\n")
        self.paths.compat_launcher.parent.mkdir(parents=True)
        self.paths.compat_launcher.write_text("original launcher\n")
        self.paths.applet.symlink_to("/usr/bin/true")
        self.paths.desktop.parent.mkdir(parents=True)
        self.paths.desktop.write_text("original desktop\n")
        self.units = {LEGACY: [True, True], SERVICE: [False, False]}
        self.enterContext(patch.object(deployment, "systemctl", side_effect=self.systemctl))
        self.enterContext(patch.object(deployment, "verify_old_clients"))
        self.enterContext(patch.object(deployment, "refresh_applet"))
        self.enterContext(patch.object(deployment.subprocess, "run"))
        self.ready = self.enterContext(patch.object(deployment, "ready"))
        self.source = sandbox / "source"
        original_root = deployment.ROOT
        for relative in (
            "deploy/boom-control.service.in",
            "clients/desktop/boom-control",
            "clients/desktop/client.py",
            "clients/desktop/window.py",
            "clients/cosmic/resources/io.github.memoadian.boom_control.Applet.desktop.in",
            "reference/original/bocina-bateria.desktop.in",
        ):
            target = self.source / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((original_root / relative).read_bytes())
        for relative in ("target/release/bocina-daemon", "clients/cosmic/target/release/boom-control-applet"):
            target = self.source / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("dummy\n")
        self.enterContext(patch.object(deployment, "ROOT", self.source))

    def systemctl(self, operation, *arguments, check=True):
        if operation == "daemon-reload":
            return ""
        unit = arguments[-1]
        state = self.units[unit]
        if operation == "is-enabled":
            return "enabled" if state[0] else "disabled"
        if operation in ("is-active", "show"):
            return "active" if state[1] else "inactive"
        if operation == "enable":
            state[0] = True
        if operation == "disable":
            state[0] = False
        if operation == "start" or (operation == "enable" and "--now" in arguments):
            self.assertFalse(self.units[SERVICE if unit == LEGACY else LEGACY][1])
            state[1] = True
        if operation == "stop" or (operation == "disable" and "--now" in arguments):
            state[1] = False
        return ""

    def test_rolls_back_service_and_launchers_without_losing_new_history(self):
        install(self.paths, None)
        record = json.loads(self.paths.active.read_text())
        self.assertEqual((Path(record["backup"]) / "state/history.jsonl").read_text(), "original\n")
        self.assertEqual(self.units, {LEGACY: [False, False], SERVICE: [True, True]})
        self.assertTrue(self.paths.compat_launcher.is_symlink())
        self.history.write_text("original\nnuevo\n")

        rollback(self.paths)
        self.assertEqual(self.units, {LEGACY: [True, True], SERVICE: [False, False]})
        self.assertEqual(self.paths.compat_launcher.read_text(), "original launcher\n")
        self.assertEqual(self.paths.applet.readlink(), Path("/usr/bin/true"))
        self.assertEqual(self.paths.desktop.read_text(), "original desktop\n")
        self.assertFalse(self.paths.panel_entry.exists())
        self.assertFalse(self.paths.active.exists())
        self.assertEqual(self.history.read_text(), "original\nnuevo\n")

    def test_readiness_failure_automatically_restores_previous_installation(self):
        self.ready.side_effect = RuntimeError("socket failed")
        with self.assertRaisesRegex(RuntimeError, "socket failed"):
            install(self.paths, None)
        self.assertEqual(self.units, {LEGACY: [True, True], SERVICE: [False, False]})
        self.assertFalse(self.paths.unit.exists())
        self.assertFalse(self.paths.active.exists())
        self.assertEqual(self.paths.compat_launcher.read_text(), "original launcher\n")
        self.assertEqual(self.history.read_text(), "original\n")


class ReadinessTests(unittest.TestCase):
    def test_waits_for_the_daemon_to_release_the_startup_power_operation(self):
        paths = SimpleNamespace(runtime=Path("/run/user/1000"), launcher=Path("/test/boom-control"))
        replies = [
            subprocess.CompletedProcess([], 0, '{"ok":true,"pid":123}', ""),
            subprocess.CompletedProcess([], 1, '{"ok":false,"error":"orden en curso"}', ""),
            subprocess.CompletedProcess([], 0, '{"ok":true,"powered_on":true}', ""),
        ]
        with (
            patch.object(deployment, "systemctl", return_value="123"),
            patch.object(deployment, "speaker_connected", return_value=True),
            patch.object(deployment.time, "sleep"),
            patch.object(deployment.subprocess, "run", side_effect=replies) as client,
        ):
            deployment.ready(paths, "02:00:00:00:00:01", True)
        self.assertEqual([call.args[0][-1] for call in client.call_args_list], ["ping", "status", "status"])
