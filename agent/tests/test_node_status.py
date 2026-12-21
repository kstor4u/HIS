import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wrappers"))

from node_status import ProbeError, parse_compose_status, probe, run_fixed


class NodeStatusTests(unittest.TestCase):
    @patch("node_status.run_fixed")
    def test_stopped_ct_does_not_exec_inside_guest(self, run_mock):
        run_mock.return_value = "status: stopped"
        result = probe()
        self.assertEqual(result["state"], "stopped")
        run_mock.assert_called_once_with(["/usr/sbin/pct", "status", "107"])

    @patch("node_status.run_fixed")
    def test_running_stack_uses_fixed_compose_file(self, run_mock):
        run_mock.side_effect = [
            "status: running",
            '[{"Service":"mongo","State":"running"},{"Service":"node","State":"running"}]',
        ]
        result = probe()
        self.assertEqual(result["state"], "running")
        self.assertEqual({x["name"] for x in result["components"]}, {"mongo", "node"})
        self.assertEqual(run_mock.call_args_list[1].args[0], [
            "/usr/sbin/pct", "exec", "107", "--",
            "/usr/bin/docker", "compose", "-f", "/opt/node/docker-compose.yml",
            "ps", "--all", "--format", "json",
        ])

    @patch("node_status.run_fixed")
    def test_missing_required_service_is_degraded(self, run_mock):
        run_mock.side_effect = ["status: running", '[{"Service":"node","State":"running"}]']
        result = probe()
        self.assertEqual(result["state"], "degraded")
        self.assertIn({"name": "mongo", "state": "not_found"}, result["components"])

    @patch("node_status.run_fixed")
    def test_empty_stack_is_not_found(self, run_mock):
        run_mock.side_effect = ["status: running", ""]
        self.assertEqual(probe()["state"], "not_found")

    def test_unknown_service_fails_closed(self):
        with self.assertRaisesRegex(ProbeError, "compose_service_unrecognized"):
            parse_compose_status('[{"Service":"unexpected","State":"running"}]')

    def test_unknown_state_fails_closed(self):
        with self.assertRaisesRegex(ProbeError, "compose_state_unrecognized"):
            parse_compose_status('[{"Service":"node","State":"mysterious"}]')

    def test_duplicate_service_fails_closed(self):
        with self.assertRaisesRegex(ProbeError, "compose_service_unrecognized"):
            parse_compose_status('[{"Service":"node","State":"running"},{"Service":"node","State":"running"}]')

    def test_run_fixed_bounds_stdout(self):
        with patch("node_status.MAX_OUTPUT_BYTES", 32):
            with self.assertRaisesRegex(ProbeError, "probe_output_too_large"):
                run_fixed([sys.executable, "-c", "print('x' * 100)"])

    def test_run_fixed_enforces_timeout(self):
        with patch("node_status.TIMEOUT_SECONDS", 0.1):
            with self.assertRaisesRegex(ProbeError, "probe_timeout"):
                run_fixed([sys.executable, "-c", "import time; time.sleep(2)"])

    def test_run_fixed_rejects_nonzero_exit(self):
        with self.assertRaisesRegex(ProbeError, "probe_command_failed"):
            run_fixed([sys.executable, "-c", "raise SystemExit(7)"])


if __name__ == "__main__":
    unittest.main()
