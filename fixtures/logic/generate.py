"""Generate the stage 3 fixtures from the immutable Python reference, without I/O to devices."""

from datetime import datetime, timedelta
import json
from pathlib import Path
import struct
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "reference" / "original"))

from bocina_bateria import Device, Reading
from bocina_charging import decode_charging_info, estimate_minutes_to_full
from bocina_cpc import extract_frames, packet
from bocina_idle import SilenceTimer, pcm_peak
from bocina_state import evaluate_alerts, load_history, record_reading


NOW = datetime(2026, 1, 31, 12)
ADDRESS = "02:00:00:00:00:01"
OTHER_ADDRESS = "02:00:00:00:00:02"


def timestamp(moment):
    return moment.isoformat(timespec="seconds")


def cpc_cases():
    commands = [(0, 0, 1, b"\x01\x04"), (5, 2, 15, b"\x00"), (0, 0, 2, b"")]
    packets = [
        {
            "category": category, "operation": operation, "sequence": sequence,
            "payload": payload.hex(), "frame": packet(category, operation, sequence, payload).hex(),
        }
        for category, operation, sequence, payload in commands
    ]
    valid = bytes.fromhex(packets[0]["frame"])
    wrong_crc = valid[:-1] + bytes([valid[-1] ^ 1])
    zero_crc = valid[:-2] + b"\x00\x00"
    buffer = bytearray()
    stream = []
    for chunk in [b"\xff\x01" + valid[:4], valid[4:] + wrong_crc, zero_crc + valid]:
        buffer.extend(chunk)
        stream.append({
            "input": chunk.hex(),
            "frames": [frame.hex() for frame in extract_frames(buffer)],
            "pending": buffer.hex(),
        })
    return {"packets": packets, "stream": stream}


def charging_cases():
    decoded = [
        {"payload": payload.hex(), "state": decode_charging_info(payload).as_dict()}
        for payload in (bytes([64, 60, code]) for code in [0, 1, 2, 3, 4, 7])
    ]
    estimates = []
    for offsets, percentage, code in [
        ([(-60, 40, 2), (-30, 50, 2)], 60, 2),
        ([(-16, 49, 1)], 51, 1),
        ([(-15, 49, 1)], 70, 1),
        ([(-15, 65, 1)], 95, 1),
        ([(-14, 49, 1)], 70, 1),
        ([(-361, 40, 2), (-60, 80, 0)], 61, 1),
        ([(-360, 24, 1)], 25, 1),
        ([(-60, 61, 2)], 60, 2),
        ([], 100, 3),
        ([], 60, 0),
    ]:
        samples = [(NOW + timedelta(minutes=offset), level, state) for offset, level, state in offsets]
        estimates.append({
            "samples": [
                {"timestamp": timestamp(moment), "percentage": level, "address": ADDRESS,
                 "name": "BOOM 4 (simulada)", "charging_code": state}
                for moment, level, state in samples
            ],
            "percentage": percentage, "code": code,
            "minutes": estimate_minutes_to_full(samples, percentage, code, now=NOW),
        })
    return {"decoded": decoded, "now": timestamp(NOW), "estimates": estimates}


def state_cases():
    class FixedDateTime(datetime):
        @classmethod
        def now(cls):
            return NOW

    with TemporaryDirectory(prefix="boom-parity-") as temporary:
        directory = Path(temporary)
        history = directory / "history.jsonl"
        alerts = directory / "alerts.json"
        history.write_bytes((HERE / "legacy-history.jsonl").read_bytes())
        alerts.write_bytes((HERE / "legacy-alerts.json").read_bytes())
        changes = []
        for offset, percentage, address, code in [
            (-12, 29, ADDRESS, None), (-11, 29, ADDRESS, 2),
            (-10, 14, ADDRESS, 2), (-9, 4, ADDRESS, 2),
            (-8, 29, OTHER_ADDRESS, 0), (-7, 14, OTHER_ADDRESS, None),
            (-6, 36, ADDRESS, None), (-5, 29, ADDRESS, None),
            (0, 29, ADDRESS, None),
        ]:
            moment = NOW + timedelta(minutes=offset)
            read = Reading(Device(address, "BOOM 4 (simulada)", "hci0"), percentage, "hci0", "test", moment)
            saved = record_reading(read, directory=directory, charging_code=code)
            notifications = []
            evaluate_alerts(read, lambda *args: notifications.append(args), directory=directory)
            changes.append({
                "point": {"timestamp": timestamp(moment), "percentage": percentage,
                          "address": address, "name": read.device.name, "charging_code": code},
                "saved": saved,
                "notifications": notifications,
            })
        with patch("bocina_state.datetime", FixedDateTime):
            recent = load_history(7, directory=directory, address=ADDRESS)
        return {
            "now": timestamp(NOW), "address": ADDRESS, "changes": changes,
            "history": [json.loads(line) for line in history.read_text(encoding="utf-8").splitlines()],
            "recent": [point.as_dict() for point in recent],
            "alerts": json.loads(alerts.read_text(encoding="utf-8")),
        }


def audio_cases():
    pcm = struct.pack("<ffff", -0.25, 0.25, float("nan"), float("inf"))
    with patch("bocina_idle.time.monotonic", return_value=0):
        timer = SilenceTimer()
    observations = []
    for seconds, sound, connected in [
        (0, False, True), (899.75, False, True), (900, False, True),
        (959.75, False, True), (960, False, True), (961, True, True),
        (1860.75, False, True), (1861, None, True), (1862, False, False),
        (1862, False, True), (2761.75, False, True), (2762, False, True),
    ]:
        observations.append({
            "seconds": seconds, "sound": sound, "connected": connected,
            "request_shutdown": timer.observe(sound, connected, seconds),
        })
    return {"pcm": pcm.hex(), "peak": pcm_peak(pcm), "observations": observations}


if __name__ == "__main__":
    print(json.dumps({
        "cpc": cpc_cases(), "charging": charging_cases(), "state": state_cases(), "audio": audio_cases(),
    }, ensure_ascii=False, indent=2))
