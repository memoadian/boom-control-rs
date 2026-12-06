import os
import queue
import threading
import unittest
from unittest.mock import Mock, patch

from bocina_session import SessionAutomation, ensure_speaker_off


class FakeManager:
    def GetSession(self, session_id):
        return f"/org/freedesktop/login1/session/{session_id}"


class SessionEventRoutingTests(unittest.TestCase):
    def automation(self):
        with patch.dict(os.environ, {"XDG_SESSION_ID": "test"}, clear=False):
            return SessionAutomation(FakeManager(), object())

    def test_lock_does_not_change_power(self):
        automation = self.automation()
        automation.on_lock()
        with self.assertRaises(queue.Empty):
            automation.events.get_nowait()

    def test_unlock_requests_power_on(self):
        automation = self.automation()
        automation.on_unlock()
        self.assertEqual(automation.events.get_nowait(), "on:unlock")

    def test_suspend_requests_power_off(self):
        automation = self.automation()
        automation.on_prepare_for_sleep(True)
        self.assertEqual(automation.events.get_nowait(), "off:suspend")

    def test_shutdown_requests_power_off(self):
        automation = self.automation()
        automation.on_prepare_for_shutdown(True)
        self.assertEqual(automation.events.get_nowait(), "off:shutdown")

    def test_duplicate_unlock_is_coalesced(self):
        automation = self.automation()
        automation.on_unlock()
        automation.on_unlock()
        self.assertEqual(automation.events.get_nowait(), "on:unlock")
        with self.assertRaises(queue.Empty):
            automation.events.get_nowait()

    def test_shutdown_is_not_dropped_after_another_power_off_event(self):
        automation = self.automation()
        automation.enqueue("off:audio-idle")
        automation.on_prepare_for_shutdown(True)
        self.assertEqual(automation.events.get_nowait(), "off:audio-idle")
        self.assertEqual(automation.events.get_nowait(), "off:shutdown")

    def test_stop_sends_power_off_exactly_once_and_rejects_late_unlock(self):
        automation = self.automation()
        handler = Mock()
        automation.event_handler = handler
        automation.stop()
        automation.stop()
        automation.on_unlock()
        handler.assert_called_once_with("off", "session-stop")
        self.assertTrue(automation.events.empty())

    def test_suspend_releases_sleep_guard_even_if_hardware_fails(self):
        automation = self.automation()
        descriptor = os.open(os.devnull, os.O_RDONLY)
        automation.delay_guards["sleep"] = descriptor
        finished = threading.Event()

        def fail(_action, _reason):
            raise OSError("unavailable")

        automation.event_handler = fail
        original = automation.release_delay_guard

        def release(kind):
            original(kind)
            finished.set()

        with patch.object(automation, "release_delay_guard", side_effect=release):
            with self.assertLogs(level="ERROR"):
                automation.worker.start()
                automation.on_prepare_for_sleep(True)
                self.assertTrue(finished.wait(2))
            automation.event_handler = Mock()
            automation.stop()
        self.assertNotIn("sleep", automation.delay_guards)
        with self.assertRaises(OSError):
            os.fstat(descriptor)

    def test_power_off_does_not_depend_on_pipewire_still_running(self):
        with patch("bocina_session.resolve_speaker", return_value="10:94:97:42:CB:2E"):
            with patch("bocina_session.get_audio_state", side_effect=AssertionError("PipeWire")):
                with patch("bocina_session.power_speaker", return_value="cpc-rfcomm") as power:
                    ensure_speaker_off("session-stop")
        power.assert_called_once_with("off", "10:94:97:42:CB:2E", timeout=3)


if __name__ == "__main__":
    unittest.main()
