import unittest
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from bocina_bateria import Device, Reading
from bocina_charging import decode_charging_info, estimate_minutes_to_full
from bocina_cpc import crc16, extract_frames, packet
from bocina_state import (
    crossed_alert_level,
    evaluate_alerts,
    load_history,
    record_reading,
)


def reading(percentage: int, when: datetime | None = None) -> Reading:
    return Reading(
        device=Device("10:94:97:42:CB:2E", "BOOM 4", "hci0"),
        percentage=percentage,
        adapter="hci0",
        source="GATT 0x2A19",
        read_at=when or datetime(2026, 11, 4, 12, 0, 0),
    )


class ThresholdTests(unittest.TestCase):
    def test_crosses_one_threshold_at_a_time(self):
        self.assertEqual(crossed_alert_level(31, 29), 30)
        self.assertEqual(crossed_alert_level(30, 14), 15)
        self.assertEqual(crossed_alert_level(15, 4), 5)

    def test_does_not_repeat_above_threshold(self):
        self.assertIsNone(crossed_alert_level(29, 28))
        self.assertIsNone(crossed_alert_level(80, 31))

    def test_cpc_packet_round_trips(self):
        data = packet(1, 2, 3, b"\x01")
        frames = extract_frames(bytearray(data))
        self.assertEqual(frames, [data])
        self.assertEqual(len(data), 9)
        self.assertNotEqual(crc16(data[:-2]), 0xFFFF)

    def test_decodes_charging_state(self):
        info = decode_charging_info(bytes([66, 60, 2]))
        self.assertEqual(info.state, "fast_charging")
        self.assertTrue(info.is_charging)

    def test_estimates_remaining_time_from_rising_samples(self):
        now = datetime.now()
        estimate = estimate_minutes_to_full(
            [
                (now - timedelta(minutes=60), 40, 2),
                (now - timedelta(minutes=30), 50, 2),
            ],
            60,
            2,
            now=now,
        )
        self.assertIsNotNone(estimate)
        self.assertGreaterEqual(estimate, 100)
        self.assertLessEqual(estimate, 140)

    def test_does_not_estimate_without_charging(self):
        self.assertIsNone(estimate_minutes_to_full([], 60, 0))


class HistoryTests(unittest.TestCase):
    def test_records_history_and_deduplicates_short_samples(self):
        with TemporaryDirectory() as directory:
            start = datetime.now()
            self.assertTrue(record_reading(reading(76, start), directory=directory))
            self.assertFalse(
                record_reading(
                    reading(76, start + timedelta(minutes=1)),
                    directory=directory,
                )
            )
            self.assertTrue(
                record_reading(
                    reading(75, start + timedelta(minutes=6)),
                    directory=directory,
                )
            )
            points = load_history(7, directory=directory)
            self.assertEqual([point.percentage for point in points], [76, 75])

    def test_alert_state_is_persisted(self):
        with TemporaryDirectory() as directory:
            sent: list[tuple[int, str, str]] = []
            evaluate_alerts(
                reading(31),
                lambda *args: sent.append(args),
                directory=directory,
            )
            level = evaluate_alerts(
                reading(29),
                lambda *args: sent.append(args),
                directory=directory,
            )
            self.assertEqual(level, 30)
            self.assertEqual(len(sent), 1)
            self.assertIsNone(
                evaluate_alerts(
                    reading(28),
                    lambda *args: sent.append(args),
                    directory=directory,
                )
            )

    def test_notification_failure_does_not_break_alert_state(self):
        with TemporaryDirectory() as directory:
            evaluate_alerts(reading(31), lambda *_args: None, directory=directory)
            level = evaluate_alerts(
                reading(29),
                lambda *_args: (_ for _ in ()).throw(RuntimeError("sin notificaciones")),
                directory=directory,
            )
            self.assertEqual(level, 30)


if __name__ == "__main__":
    unittest.main()

