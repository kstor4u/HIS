import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wrappers"))

from swag_status import ProbeError, probe, run_fixed


class SwagStatusTests(unittest.TestCase):
    @patch("swag_status.run_fixed")
    def test_stopped_ct_does_not_exec_inside_guest(self, run_mock):
        run_mock.return_value = "status: stopped"
        result = probe()
        self.assertEqual(result["state"], "stopped")
        run_mock.assert_called_once_with(["/usr/sbin/pct", "status", "101"])

    @patch("swag_status.run_fixed")
    def test_running_ct_checks_only_fixed_swag_container(self, run_mock):
        run_mock.side_effect = ["status: running", "running"]
        result = probe()
        self.assertEqual(result["state"], "running")
        self.assertEqual(run_mock.call_args_list[1].args[0], [
            "/usr/sbin/pct", "exec", "101", "--",
            "/usr/bin/docker", "inspect", "--format", "{{.State.Status}}", "swag",
        ])

    @patch("swag_status.run_fixed")
    def test_non_running_container_is_degraded(self, run_mock):
        run_mock.side_effect = ["status: running", "exited"]
        self.assertEqual(probe()["state"], "degraded")

    @patch("swag_status.run_fixed")
    def test_unknown_ct_state_fails_closed(self, run_mock):
        run_mock.return_value = "status: paused"
        with self.assertRaisesRegex(ProbeError, "guest_status_unrecognized"):
            probe()

    @patch("swag_status.run_fixed")
    def test_unknown_container_state_fails_closed(self, run_mock):
        run_mock.side_effect = ["status: running", "unexpected"]
        with self.assertRaisesRegex(ProbeError, "container_state_unrecognized"):
            probe()

    def test_run_fixed_bounds_stdout(self):
        with patch("swag_status.MAX_OUTPUT_BYTES", 32):
            with self.assertRaisesRegex(ProbeError, "probe_output_too_large"):
                run_fixed([sys.executable, "-c", "print('x' * 100)"])

    def test_run_fixed_enforces_timeout(self):
        with patch("swag_status.TIMEOUT_SECONDS", 0.1):
            with self.assertRaisesRegex(ProbeError, "probe_timeout"):
                run_fixed([sys.executable, "-c", "import time; time.sleep(2)"])

    def test_run_fixed_rejects_nonzero_exit(self):
        with self.assertRaisesRegex(ProbeError, "probe_command_failed"):
            run_fixed([sys.executable, "-c", "raise SystemExit(7)"])


if __name__ == "__main__":
    unittest.main()
