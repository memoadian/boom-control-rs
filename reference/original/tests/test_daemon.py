import unittest
import threading
import json
import subprocess
from unittest.mock import Mock, patch

from bocina_bateria import BatteryError
from bocina_client import decode_status_payload
from bocina_daemon import HardwareOwner, read_hardware_status


STATUS = {
    "ok": True,
    "device": "BOOM 4",
    "address": "10:94:97:42:CB:2E",
    "percentage": 64,
    "read_at": "2026-11-06T00:00:00",
    "source": "CPC battery feature",
    "charging": {
        "battery_level": 64,
        "user_soc": 60,
        "code": 0,
    },
    "minutes_to_full": None,
}


class DaemonTests(unittest.TestCase):
    def test_status_cache_serves_without_hardware_read(self):
        owner = HardwareOwner()
        with patch("bocina_daemon.read_hardware_status", return_value=STATUS) as read:
            self.assertEqual(owner.status(force=True), STATUS)
            self.assertEqual(owner.status(), STATUS)
            read.assert_called_once()
            owner.invalidate()
            owner.status()
            self.assertEqual(read.call_count, 2)

    def test_decodes_ipc_status_into_domain_objects(self):
        reading, charging, estimate = decode_status_payload(STATUS)
        self.assertEqual(reading.percentage, 64)
        self.assertEqual(reading.device.name, "BOOM 4")
        self.assertFalse(charging.is_charging)
        self.assertIsNone(estimate)

    def test_idle_power_off_is_rechecked_after_acquiring_hardware_lock(self):
        owner = HardwareOwner()
        with patch("bocina_daemon.ensure_speaker_off") as power:
            response = owner.ensure_off("audio-idle", condition=lambda: False)
        self.assertTrue(response["skipped"])
        power.assert_not_called()

    def test_session_power_off_does_not_need_idle_condition(self):
        owner = HardwareOwner()
        with patch("bocina_daemon.ensure_speaker_off") as power:
            owner.ensure_off("session-stop")
        power.assert_called_once_with("session-stop")

    def test_power_off_interrupts_a_slow_battery_read(self):
        owner = HardwareOwner()
        started = threading.Event()
        cancelled = threading.Event()

        def read(_address, cancel):
            started.set()
            if cancel.wait(2):
                cancelled.set()
                raise OSError("cancelled")
            self.fail("Power off did not cancel the battery read")

        def refresh():
            try:
                owner.status(force=True)
            except OSError:
                pass

        with patch("bocina_daemon.read_hardware_status", side_effect=read):
            with patch("bocina_daemon.ensure_speaker_off") as power:
                thread = threading.Thread(target=refresh)
                thread.start()
                self.assertTrue(started.wait(2))
                owner.ensure_off("shutdown")
                thread.join(timeout=2)
        self.assertFalse(thread.is_alive())
        self.assertTrue(cancelled.is_set())
        power.assert_called_once_with("shutdown")
        self.assertFalse(owner._cancel_status.is_set())


class BatteryProbeTests(unittest.TestCase):
    def test_cancellation_before_start_does_not_open_hardware(self):
        cancel = threading.Event()
        cancel.set()
        with patch("bocina_daemon.subprocess.Popen") as spawn:
            with self.assertRaises(BatteryError):
                read_hardware_status(None, cancel)
        spawn.assert_not_called()

    def test_probe_decodes_json_using_the_system_python(self):
        process = Mock()
        process.communicate.return_value = (json.dumps(STATUS), "")
        process.returncode = 0
        process.poll.return_value = 0
        with patch("bocina_daemon.subprocess.Popen", return_value=process) as spawn:
            self.assertEqual(read_hardware_status(None, threading.Event()), STATUS)
        self.assertEqual(spawn.call_args.args[0][0], "/usr/bin/python3")
        self.assertTrue(spawn.call_args.kwargs["start_new_session"])

    def test_cancellation_terminates_the_whole_probe_process_group(self):
        cancel = threading.Event()
        process = Mock()
        process.pid = 12345
        process.poll.return_value = None

        def communicate(**_kwargs):
            if not cancel.is_set():
                cancel.set()
                raise subprocess.TimeoutExpired("probe", 0.1)
            return "", ""

        process.communicate.side_effect = communicate
        with patch("bocina_daemon.subprocess.Popen", return_value=process):
            with patch("bocina_daemon.os.killpg") as kill:
                with self.assertRaises(BatteryError):
                    read_hardware_status(None, cancel)
        kill.assert_called_once()
        self.assertEqual(kill.call_args.args[0], 12345)


if __name__ == "__main__":
    unittest.main()
