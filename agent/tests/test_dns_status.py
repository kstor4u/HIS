import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wrappers"))

from dns_status import ProbeError, probe, run_fixed


class DnsStatusTests(unittest.TestCase):
    @patch("dns_status.run_fixed")
    def test_stopped_ct_skips_guest_command(self, run_mock):
        run_mock.return_value = "status: stopped"
        self.assertEqual(probe()["state"], "stopped")
        run_mock.assert_called_once_with(["/usr/sbin/pct", "status", "109"])

    @patch("dns_status.run_fixed")
    def test_active_adguard_service_is_running(self, run_mock):
        run_mock.side_effect = ["status: running", "active"]
        result = probe()
        self.assertEqual(result["state"], "running")
        self.assertEqual(result["components"], [{"name": "adguardhome", "state": "running"}])
        self.assertEqual(run_mock.call_args_list[1].args[0], [
            "/usr/sbin/pct", "exec", "109", "--",
            "/usr/bin/systemctl", "show", "-p", "ActiveState", "--value", "AdGuardHome",
        ])

    @patch("dns_status.run_fixed")
    def test_inactive_or_failed_service_is_degraded(self, run_mock):
        for service_state in ("inactive", "failed"):
            with self.subTest(service_state=service_state):
                run_mock.side_effect = ["status: running", service_state]
                self.assertEqual(probe()["state"], "degraded")

    @patch("dns_status.run_fixed")
    def test_unknown_service_state_fails_closed(self, run_mock):
        run_mock.side_effect = ["status: running", "activating"]
        with self.assertRaisesRegex(ProbeError, "service_state_unrecognized"):
            probe()

    @patch("dns_status.run_fixed")
    def test_unknown_guest_state_fails_closed(self, run_mock):
        run_mock.return_value = "status: paused"
        with self.assertRaisesRegex(ProbeError, "guest_status_unrecognized"):
            probe()

    def test_run_fixed_bounds_stdout(self):
        with patch("dns_status.MAX_OUTPUT_BYTES", 32):
            with self.assertRaisesRegex(ProbeError, "probe_output_too_large"):
                run_fixed([sys.executable, "-c", "print('x' * 100)"])

    def test_run_fixed_enforces_timeout(self):
        with patch("dns_status.TIMEOUT_SECONDS", 0.1):
            with self.assertRaisesRegex(ProbeError, "probe_timeout"):
                run_fixed([sys.executable, "-c", "import time; time.sleep(2)"])


if __name__ == "__main__":
    unittest.main()
