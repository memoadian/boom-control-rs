import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

from bocina_bateria import (
    Device,
    address_from_sink,
    adapter_order,
    choose_device,
    normalize_address,
    parse_bluetoothctl_devices,
    parse_gatttool_output,
)
from bocina_tray import _battery_color, _write_battery_icon


class AddressTests(unittest.TestCase):
    def test_parses_pipewire_bluetooth_sink(self):
        sink = "bluez_output.10_94_97_42_CB_2E.1"
        self.assertEqual(address_from_sink(sink), "10:94:97:42:CB:2E")

    def test_ignores_local_audio_sink(self):
        self.assertIsNone(address_from_sink("alsa_output.pci-0000_01_00.1.hdmi-stereo"))

    def test_rejects_non_hex_characters(self):
        with self.assertRaises(ValueError):
            normalize_address("zz001122334455")

    def test_parses_cached_boom_but_not_keyboard(self):
        output = """Device 10:94:97:42:CB:2E BOOM 4
Device D0:7C:45:83:85:9F MX MCHNCL
Device AA:BB:CC:DD:EE:FF MEGABOOM 3
"""
        devices = parse_bluetoothctl_devices(output)
        self.assertEqual([device.name for device in devices], ["BOOM 4", "MEGABOOM 3"])


class DeviceSelectionTests(unittest.TestCase):
    def test_prefers_requested_address(self):
        devices = [
            Device("AA:BB:CC:DD:EE:01", "Uno", "hci0"),
            Device("AA:BB:CC:DD:EE:02", "Dos", "hci1"),
        ]
        self.assertEqual(
            choose_device(devices, "AA:BB:CC:DD:EE:02").name,
            "Dos",
        )

    def test_prefers_connected_audio_device(self):
        devices = [
            Device("AA:BB:CC:DD:EE:01", "Teclado", "hci0", icon="input-keyboard"),
            Device("AA:BB:CC:DD:EE:02", "Bocina", "hci1", icon="audio-card"),
        ]
        self.assertEqual(choose_device(devices).name, "Bocina")

    def test_never_falls_back_to_a_keyboard(self):
        devices = [
            Device("AA:BB:CC:DD:EE:01", "Teclado", "hci0", icon="input-keyboard"),
        ]
        with self.assertRaises(Exception):
            choose_device(devices)

    def test_tries_the_connected_adapter_first(self):
        device = Device("AA:BB:CC:DD:EE:02", "Bocina", "hci1")
        self.assertEqual(adapter_order(device, ["hci0", "hci1"]), ["hci1", "hci0"])


class BatteryParsingTests(unittest.TestCase):
    def test_parses_gatttool_handle_output(self):
        self.assertEqual(
            parse_gatttool_output("handle: 0x0014 \t value: 4f"),
            79,
        )

    def test_parses_legacy_gatttool_output(self):
        self.assertEqual(
            parse_gatttool_output("Characteristic value/descriptor: 64"),
            100,
        )

    def test_rejects_unavailable_battery(self):
        self.assertIsNone(
            parse_gatttool_output("Characteristic value/descriptor read failed")
        )

    def test_rejects_out_of_range_value(self):
        self.assertIsNone(parse_gatttool_output("value: ff"))

    def test_tray_icon_encodes_percentage(self):
        with TemporaryDirectory() as directory:
            name = _write_battery_icon(Path(directory), 78)
            self.assertEqual(name, "bocina-battery-78")
            self.assertIn(">78</text>", (Path(directory) / f"{name}.svg").read_text())

    def test_tray_color_reflects_low_battery(self):
        self.assertEqual(_battery_color(10), "#ef767a")
        self.assertEqual(_battery_color(25), "#f5c96a")
        self.assertEqual(_battery_color(80), "#92cf9c")


if __name__ == "__main__":
    unittest.main()

