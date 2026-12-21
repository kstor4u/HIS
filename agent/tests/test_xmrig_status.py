import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wrappers"))

from xmrig_status import ProbeError, probe, run_fixed


class XmrigStatusTests(unittest.TestCase):
    @patch("xmrig_status.run_fixed")
    def test_stopped_ct_does_not_exec_inside_guest(self, run_mock):
        run_mock.return_value = "status: stopped"
        result = probe()
        self.assertEqual(result["state"], "stopped")
        run_mock.assert_called_once_with(["/usr/sbin/pct", "status", "105"])

    @patch("xmrig_status.run_fixed")
    def test_active_unit_is_running(self, run_mock):
        run_mock.side_effect = ["status: running", "active"]
        result = probe()
        self.assertEqual(result["state"], "running")
        self.assertEqual(run_mock.call_args_list[1].args[0], [
            "/usr/sbin/pct", "exec", "105", "--",
            "/usr/bin/systemctl", "show", "-p", "ActiveState", "--value", "xmrig",
        ])

    @patch("xmrig_status.run_fixed")
    def test_inactive_or_failed_unit_is_degraded(self, run_mock):
        for unit_state in ("inactive", "failed", "activating", "deactivating"):
            run_mock.side_effect = ["status: running", unit_state]
            self.assertEqual(probe()["state"], "degraded")

    @patch("xmrig_status.run_fixed")
    def test_unknown_unit_state_fails_closed(self, run_mock):
        run_mock.side_effect = ["status: running", "unknown"]
        with self.assertRaisesRegex(ProbeError, "unit_state_unrecognized"):
            probe()

    @patch("xmrig_status.run_fixed")
    def test_unknown_guest_state_fails_closed(self, run_mock):
        run_mock.return_value = "status: paused"
        with self.assertRaisesRegex(ProbeError, "guest_status_unrecognized"):
            probe()

    def test_run_fixed_bounds_stdout(self):
        with patch("xmrig_status.MAX_OUTPUT_BYTES", 32):
            with self.assertRaisesRegex(ProbeError, "probe_output_too_large"):
                run_fixed([sys.executable, "-c", "print('x' * 100)"])

    def test_run_fixed_enforces_timeout(self):
        with patch("xmrig_status.TIMEOUT_SECONDS", 0.1):
            with self.assertRaisesRegex(ProbeError, "probe_timeout"):
                run_fixed([sys.executable, "-c", "import time; time.sleep(2)"])

    def test_run_fixed_rejects_nonzero_exit(self):
        with self.assertRaisesRegex(ProbeError, "probe_command_failed"):
            run_fixed([sys.executable, "-c", "raise SystemExit(7)"])


if __name__ == "__main__":
    unittest.main()
