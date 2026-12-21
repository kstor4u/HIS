import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wrappers"))
from wireguard_status import ProbeError, probe, run_fixed


class WireguardStatusTests(unittest.TestCase):
    @patch("wireguard_status.run_fixed")
    def test_stopped_ct(self, run_mock):
        run_mock.return_value = "status: stopped"
        self.assertEqual(probe()["state"], "stopped")
        run_mock.assert_called_once_with(["/usr/sbin/pct", "status", "106"])

    @patch("wireguard_status.run_fixed")
    def test_active_wireguard_unit(self, run_mock):
        run_mock.side_effect = ["status: running", "active"]
        self.assertEqual(probe()["state"], "running")
        self.assertEqual(run_mock.call_args_list[1].args[0], [
            "/usr/sbin/pct", "exec", "106", "--",
            "/usr/bin/systemctl", "show", "-p", "ActiveState", "--value", "wg-quick@wg0",
        ])

    @patch("wireguard_status.run_fixed")
    def test_inactive_unit_is_degraded(self, run_mock):
        run_mock.side_effect = ["status: running", "inactive"]
        self.assertEqual(probe()["state"], "degraded")

    @patch("wireguard_status.run_fixed")
    def test_unknown_unit_state_fails_closed(self, run_mock):
        run_mock.side_effect = ["status: running", "mystery"]
        with self.assertRaisesRegex(ProbeError, "unit_state_unrecognized"):
            probe()

    def test_run_fixed_bounds_stdout(self):
        with patch("wireguard_status.MAX_OUTPUT_BYTES", 32):
            with self.assertRaisesRegex(ProbeError, "probe_output_too_large"):
                run_fixed([sys.executable, "-c", "print('x' * 100)"])

    def test_run_fixed_enforces_timeout(self):
        with patch("wireguard_status.TIMEOUT_SECONDS", 0.1):
            with self.assertRaisesRegex(ProbeError, "probe_timeout"):
                run_fixed([sys.executable, "-c", "import time; time.sleep(2)"])

    def test_run_fixed_rejects_nonzero_exit(self):
        with self.assertRaisesRegex(ProbeError, "probe_command_failed"):
            run_fixed([sys.executable, "-c", "raise SystemExit(7)"])


if __name__ == "__main__":
    unittest.main()
