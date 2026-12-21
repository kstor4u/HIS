import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wrappers"))

from crowdsec_status import ProbeError, probe, run_fixed


class CrowdsecStatusTests(unittest.TestCase):
    @patch("crowdsec_status.run_fixed")
    def test_stopped_swag_ct_does_not_exec_inside_guest(self, run_mock):
        run_mock.return_value = "status: stopped"
        result = probe()
        self.assertEqual(result["state"], "stopped")
        run_mock.assert_called_once_with(["/usr/sbin/pct", "status", "101"])

    @patch("crowdsec_status.run_fixed")
    def test_running_crowdsec_container(self, run_mock):
        run_mock.side_effect = ["status: running", "running"]
        result = probe()
        self.assertEqual(result["state"], "running")
        self.assertEqual(result["components"], [{"name": "crowdsec", "state": "running"}])
        self.assertEqual(run_mock.call_args_list[1].args[0], [
            "/usr/sbin/pct", "exec", "101", "--",
            "/usr/bin/docker", "ps", "-a",
            "--filter", "name=^/crowdsec$",
            "--format", "{{.State}}",
        ])

    @patch("crowdsec_status.run_fixed")
    def test_missing_optional_crowdsec_container(self, run_mock):
        run_mock.side_effect = ["status: running", ""]
        result = probe()
        self.assertEqual(result["state"], "not_found")
        self.assertEqual(result["components"], [])

    @patch("crowdsec_status.run_fixed")
    def test_non_running_container_is_degraded(self, run_mock):
        run_mock.side_effect = ["status: running", "exited"]
        self.assertEqual(probe()["state"], "degraded")

    @patch("crowdsec_status.run_fixed")
    def test_multiple_or_unrecognized_states_fail_closed(self, run_mock):
        run_mock.side_effect = ["status: running", "running\nexited"]
        with self.assertRaisesRegex(ProbeError, "container_state_unrecognized"):
            probe()

    @patch("crowdsec_status.run_fixed")
    def test_unknown_guest_state_fails_closed(self, run_mock):
        run_mock.return_value = "status: paused"
        with self.assertRaisesRegex(ProbeError, "guest_status_unrecognized"):
            probe()

    def test_run_fixed_bounds_stdout(self):
        with patch("crowdsec_status.MAX_OUTPUT_BYTES", 32):
            with self.assertRaisesRegex(ProbeError, "probe_output_too_large"):
                run_fixed([sys.executable, "-c", "print('x' * 100)"])

    def test_run_fixed_enforces_timeout(self):
        with patch("crowdsec_status.TIMEOUT_SECONDS", 0.1):
            with self.assertRaisesRegex(ProbeError, "probe_timeout"):
                run_fixed([sys.executable, "-c", "import time; time.sleep(2)"])

    def test_run_fixed_rejects_nonzero_exit(self):
        with self.assertRaisesRegex(ProbeError, "probe_command_failed"):
            run_fixed([sys.executable, "-c", "raise SystemExit(7)"])


if __name__ == "__main__":
    unittest.main()
