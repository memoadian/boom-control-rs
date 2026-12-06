import unittest
from unittest.mock import Mock, patch

from bocina_bateria import BatteryError
from bocina_cpc import CpcSession, find_rfcomm_channel, power_off_boom4
from bocina_power import power_speaker


ADDRESS = "10:94:97:42:CB:2E"


class PowerBudgetTests(unittest.TestCase):
    def test_cpc_shutdown_works_without_legacy_gatttool(self):
        with patch("bocina_cpc.power_off_boom4") as off:
            with patch("bocina_power.shutil.which", return_value=None):
                self.assertEqual(power_speaker("off", ADDRESS, timeout=3), "cpc-rfcomm")
        self.assertEqual(off.call_args.args, (ADDRESS,))
        self.assertGreater(off.call_args.kwargs["timeout"], 0)
        self.assertLessEqual(off.call_args.kwargs["timeout"], 3)

    def test_cpc_power_off_passes_the_deadline(self):
        with patch("bocina_cpc.CpcSession.connect") as connect:
            power_off_boom4(ADDRESS, timeout=3)
        connect.assert_called_once_with(ADDRESS, timeout=3)
        session = connect.return_value.__enter__.return_value
        session.set_remote_activation.assert_called_once_with(True)
        session.power_off.assert_called_once_with(False)

    def test_sdp_discovery_uses_the_requested_timeout(self):
        with patch("bocina_cpc._run") as run:
            run.return_value.stdout = "Service Name: Serial Port\nChannel: 1\n"
            self.assertEqual(find_rfcomm_channel(ADDRESS, timeout=1), 1)
        run.assert_called_once_with(["sdptool", "browse", ADDRESS], timeout=1)

    def test_request_never_sends_after_overall_deadline(self):
        sock = Mock()
        session = CpcSession(ADDRESS, 1, sock, deadline=10)
        with patch("bocina_cpc.time.monotonic", return_value=11):
            with self.assertRaises(BatteryError):
                session.request(1, 2)
        sock.sendall.assert_not_called()

    def test_connect_budget_includes_discovery(self):
        with patch("bocina_cpc.time.monotonic", side_effect=[10, 14]):
            with patch("bocina_cpc.find_rfcomm_channel", return_value=1):
                with patch("bocina_cpc.socket.socket") as socket:
                    with self.assertRaises(BatteryError):
                        CpcSession.connect(ADDRESS, timeout=3)
        socket.assert_not_called()


if __name__ == "__main__":
    unittest.main()
