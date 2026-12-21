import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wrappers"))

from monitor_status import ProbeError, parse_compose_status, probe, run_fixed


class MonitorStatusTests(unittest.TestCase):
    @patch("monitor_status.run_fixed")
    def test_stopped_ct_skips_compose(self, run_mock):
        run_mock.return_value = "status: stopped"
        self.assertEqual(probe()["state"], "stopped")
        run_mock.assert_called_once_with(["/usr/sbin/pct", "status", "110"])

    @patch("monitor_status.run_fixed")
    def test_running_ct_uses_fixed_compose_query(self, run_mock):
        run_mock.side_effect = [
            "status: running",
            json.dumps([{"Service": "ntfy", "State": "running", "Health": "healthy"}]),
        ]
        result = probe()
        self.assertEqual(result["state"], "running")
        self.assertEqual(result["components"], [{"name": "ntfy", "state": "running"}])
        self.assertEqual(run_mock.call_args_list[1].args[0], [
            "/usr/sbin/pct", "exec", "110", "--",
            "/usr/bin/docker", "compose", "-f", "/opt/monitor/docker-compose.yml",
            "ps", "--all", "--format", "json",
        ])

    def test_empty_output_is_not_found(self):
        self.assertEqual(parse_compose_status(""), [])

    def test_parser_rejects_unknown_duplicate_and_invalid_states(self):
        invalid = [
            json.dumps([{"Service": "other", "State": "running"}]),
            json.dumps([
                {"Service": "ntfy", "State": "running"},
                {"Service": "ntfy", "State": "running"},
            ]),
            json.dumps([{"Service": "ntfy", "State": "mystery"}]),
            "not-json",
        ]
        for raw in invalid:
            with self.subTest(raw=raw):
                with self.assertRaises(ProbeError):
                    parse_compose_status(raw)

    def test_unhealthy_component_is_degraded(self):
        raw = json.dumps([{"Service": "homepage", "State": "running", "Health": "unhealthy"}])
        self.assertEqual(parse_compose_status(raw), [{"name": "homepage", "state": "degraded"}])

    @patch("monitor_status.run_fixed")
    def test_unknown_ct_state_fails_closed(self, run_mock):
        run_mock.return_value = "status: paused"
        with self.assertRaisesRegex(ProbeError, "guest_status_unrecognized"):
            probe()

    def test_run_fixed_bounds_stdout(self):
        with patch("monitor_status.MAX_OUTPUT_BYTES", 32):
            with self.assertRaisesRegex(ProbeError, "probe_output_too_large"):
                run_fixed([sys.executable, "-c", "print('x' * 100)"])

    def test_run_fixed_enforces_timeout(self):
        with patch("monitor_status.TIMEOUT_SECONDS", 0.1):
            with self.assertRaisesRegex(ProbeError, "probe_timeout"):
                run_fixed([sys.executable, "-c", "import time; time.sleep(2)"])


if __name__ == "__main__":
    unittest.main()
