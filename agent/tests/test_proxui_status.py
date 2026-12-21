import json
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wrappers"))

from proxui_status import ProbeError, parse_compose_status, probe, run_fixed


class ProxuiStatusTests(unittest.TestCase):
    def complete_rows(self):
        return json.dumps([
            {"Service": "backend", "State": "running"},
            {"Service": "frontend", "State": "running"},
            {"Service": "mongodb", "State": "running"},
        ])

    def test_only_known_components_are_returned(self):
        raw = json.dumps([
            {"Service": "backend", "State": "running"},
            {"Service": "frontend", "State": "running"},
            {"Service": "mongodb", "State": "exited"},
            {"Service": "untrusted-name", "State": "running"},
        ])
        self.assertEqual(
            parse_compose_status(raw),
            [
                {"name": "backend", "state": "running"},
                {"name": "frontend", "state": "running"},
                {"name": "mongodb", "state": "stopped"},
            ],
        )

    def test_incomplete_or_invalid_compose_output_fails_closed(self):
        for raw in ("", "not-json", '[{"Name":"x","State":"running"}]',
                    '[{"Service":"backend","State":"running"}]'):
            with self.subTest(raw=raw):
                with self.assertRaises(ProbeError):
                    parse_compose_status(raw)

    def test_run_fixed_bounds_stdout(self):
        with self.assertRaisesRegex(ProbeError, "probe_output_too_large"):
            run_fixed([sys.executable, "-c", "print('x' * 17000)"])

    def test_run_fixed_enforces_timeout(self):
        with patch("proxui_status.TIMEOUT_SECONDS", 0.1):
            with self.assertRaisesRegex(ProbeError, "probe_timeout"):
                run_fixed([sys.executable, "-c", "import time; time.sleep(2)"])

    def test_run_fixed_rejects_nonzero_exit(self):
        with self.assertRaisesRegex(ProbeError, "probe_command_failed"):
            run_fixed([sys.executable, "-c", "raise SystemExit(7)"])

    @patch("proxui_status.run_fixed")
    def test_stopped_guest_does_not_execute_inside_guest(self, run_fixed_mock):
        run_fixed_mock.return_value = "status: stopped"
        result = probe()
        self.assertEqual(result["state"], "stopped")
        self.assertEqual(run_fixed_mock.call_count, 1)
        self.assertEqual(
            run_fixed_mock.call_args.args[0],
            ["/usr/sbin/pct", "status", "114"],
        )

    @patch("proxui_status.run_fixed")
    def test_running_guest_uses_only_fixed_compose_command(self, run_fixed_mock):
        run_fixed_mock.side_effect = ["status: running", self.complete_rows()]
        result = probe()
        self.assertEqual(result["state"], "running")
        self.assertEqual(run_fixed_mock.call_count, 2)
        self.assertEqual(
            run_fixed_mock.call_args.args[0],
            [
                "/usr/sbin/pct", "exec", "114", "--",
                "/usr/bin/docker", "compose", "-f",
                "/opt/proxui/source/deployment/docker-compose.yml",
                "ps", "--format", "json",
            ],
        )


if __name__ == "__main__":
    unittest.main()
