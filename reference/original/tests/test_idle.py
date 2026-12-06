import struct
import subprocess
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from bocina_audio import find_bluetooth_sink
from bocina_idle import AudioIdleMonitor, SilenceTimer, pcm_peak


ADDRESS = "10:94:97:42:CB:2E"
SINK = "bluez_output.10_94_97_42_CB_2E.1"


class SilenceTimerTests(unittest.TestCase):
    def timer(self):
        with patch("bocina_idle.time.monotonic", return_value=0):
            return SilenceTimer()

    def test_silence_triggers_at_15_minutes_not_before(self):
        timer = self.timer()
        self.assertFalse(timer.observe(False, True, 899.99))
        self.assertTrue(timer.observe(False, True, 900))

    def test_sound_restarts_the_full_15_minutes(self):
        timer = self.timer()
        self.assertFalse(timer.observe(True, True, 899))
        self.assertFalse(timer.observe(False, True, 1798))
        self.assertTrue(timer.observe(False, True, 1799))

    def test_unknown_audio_is_not_treated_as_silence(self):
        timer = self.timer()
        self.assertFalse(timer.observe(None, True, 900))
        self.assertFalse(timer.observe(False, True, 1799))
        self.assertTrue(timer.observe(False, True, 1800))

    def test_disconnection_and_reconnection_restart_the_timer(self):
        timer = self.timer()
        self.assertFalse(timer.observe(False, False, 900))
        self.assertFalse(timer.observe(False, True, 1799))
        self.assertTrue(timer.observe(False, True, 1800))

    def test_failed_shutdown_is_retried_once_per_minute(self):
        timer = self.timer()
        self.assertTrue(timer.observe(False, True, 900))
        self.assertFalse(timer.observe(False, True, 900.25))
        self.assertFalse(timer.observe(False, True, 959))
        self.assertTrue(timer.observe(False, True, 960))

    def test_sound_cancels_a_queued_idle_shutdown(self):
        timer = self.timer()
        self.assertTrue(timer.observe(False, True, 900))
        timer.observe(True, True, 900.25)
        self.assertFalse(timer.expired(901))


class OutputLevelTests(unittest.TestCase):
    def monitor(self, peak=0.0, *, muted=False):
        monitor = AudioIdleMonitor(ADDRESS, Mock())
        monitor.snapshot_ok = True
        monitor.sinks = [{"name": SINK, "monitor_source": SINK + ".monitor", "mute": muted}]
        stream = Mock()
        stream.peak.return_value = peak
        monitor.monitors = {SINK + ".monitor": stream}
        monitor.timer.last_sound = 0
        return monitor

    def test_pcm_peak_keeps_opposite_phase_channels(self):
        self.assertAlmostEqual(pcm_peak(struct.pack("<ff", 0.2, -0.2)), 0.2)

    def test_silent_pcm_is_zero(self):
        self.assertEqual(pcm_peak(b"\0" * 128), 0)

    def test_invalid_samples_are_not_sound(self):
        self.assertEqual(pcm_peak(struct.pack("<ff", float("nan"), float("inf"))), 0)

    def test_running_but_silent_output_can_expire(self):
        monitor = self.monitor()
        monitor.sinks[0]["state"] = "RUNNING"
        with patch("bocina_idle.time.monotonic", return_value=900):
            self.assertTrue(monitor._observe())

    def test_quiet_sound_keeps_speaker_on(self):
        monitor = self.monitor(peak=0.002)
        with patch("bocina_idle.time.monotonic", return_value=900):
            self.assertFalse(monitor._observe())

    def test_muted_output_does_not_count_as_sound(self):
        monitor = self.monitor(peak=0.5, muted=True)
        with patch("bocina_idle.time.monotonic", return_value=900):
            self.assertTrue(monitor._observe())

    def test_dead_monitor_is_unknown_not_silence(self):
        monitor = self.monitor(peak=None)
        with patch("bocina_idle.time.monotonic", return_value=900):
            self.assertFalse(monitor._observe())

    def test_sound_from_another_pc_output_also_counts(self):
        monitor = self.monitor()
        monitor.sinks.append({"name": "alsa_output.hdmi", "monitor_source": "hdmi.monitor"})
        monitor.monitors["hdmi.monitor"] = Mock()
        monitor.monitors["hdmi.monitor"].peak.return_value = 0.1
        with patch("bocina_idle.time.monotonic", return_value=900):
            self.assertFalse(monitor._observe())
        # Drain every monitor, even if a previous one contained sound.
        for stream in monitor.monitors.values():
            stream.peak.assert_called_once()

    def test_all_monitors_are_drained_even_after_hearing_sound(self):
        monitor = self.monitor(peak=0.1)
        monitor.sinks.append({"name": "alsa_output.hdmi", "monitor_source": "hdmi.monitor"})
        monitor.monitors["hdmi.monitor"] = Mock()
        monitor.monitors["hdmi.monitor"].peak.return_value = 0.0
        with patch("bocina_idle.time.monotonic", return_value=900):
            self.assertFalse(monitor._observe())
        monitor.monitors["hdmi.monitor"].peak.assert_called_once()

    def test_missing_snapshot_is_unknown_not_silence(self):
        monitor = self.monitor()
        monitor.snapshot_ok = False
        with patch("bocina_idle.time.monotonic", return_value=900):
            self.assertFalse(monitor._observe())

    def test_sink_disappearance_prevents_repeated_shutdown(self):
        monitor = self.monitor()
        monitor.sinks = []
        with patch("bocina_idle.time.monotonic", return_value=900):
            self.assertFalse(monitor._observe())

    def test_stale_observation_cannot_trigger_shutdown(self):
        monitor = self.monitor()
        with patch("bocina_idle.time.monotonic", return_value=900):
            self.assertTrue(monitor._observe())
            self.assertTrue(monitor.is_idle())
        with patch("bocina_idle.time.monotonic", return_value=906):
            self.assertFalse(monitor.is_idle())

    def test_only_explicit_output_monitors_are_opened(self):
        monitor = self.monitor()
        result = subprocess.CompletedProcess([], 0, '[{"name":"test","monitor_source":"microphone"}]')
        with patch("bocina_idle._run", return_value=result):
            with patch("bocina_idle.OutputMonitor") as stream:
                with self.assertRaises(ValueError):
                    monitor._refresh_outputs()
        stream.assert_not_called()


class AudioDeviceTests(unittest.TestCase):
    def test_requesting_one_speaker_never_selects_another(self):
        result = subprocess.CompletedProcess(
            [], 0, "1\tbluez_output.AA_BB_CC_DD_EE_FF.1\tPipeWire\n"
        )
        with patch("bocina_audio._run", return_value=result) as run:
            self.assertIsNone(find_bluetooth_sink(ADDRESS))
        run.assert_called_once()

    def test_speaker_address_matching_is_case_insensitive(self):
        result = subprocess.CompletedProcess([], 0, f"1\t{SINK}\tPipeWire\n")
        with patch("bocina_audio._run", return_value=result):
            self.assertEqual(find_bluetooth_sink(ADDRESS.lower()), SINK)

    def test_service_has_no_cosmic_graphical_ordering_cycle(self):
        import configparser

        config = configparser.ConfigParser(interpolation=None)
        config.read(Path(__file__).resolve().parents[1] / "bocina-bateria.service.in")
        self.assertEqual(config["Install"]["WantedBy"], "graphical-session.target")
        self.assertIn("cosmic-session.target", config["Unit"]["After"].split())
        self.assertNotIn("graphical-session.target", config["Unit"]["After"].split())


if __name__ == "__main__":
    unittest.main()
