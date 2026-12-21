import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wrappers"))

from proxui_status import ProbeError, parse_compose_status, probe


class ProxuiStatusTests(unittest.TestCase):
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

    def test_invalid_or_empty_compose_output_fails_closed(self):
        for raw in ("", "not-json", '[{"Name":"x","State":"running"}]'):
            with self.subTest(raw=raw):
                with self.assertRaises(ProbeError):
                    parse_compose_status(raw)

    @patch("proxui_status.run_fixed")
    def test_stopped_guest_does_not_execute_inside_guest(self, run_fixed):
        run_fixed.return_value = "status: stopped"
        result = probe()
        self.assertEqual(result["state"], "stopped")
        self.assertEqual(run_fixed.call_count, 1)
        self.assertEqual(run_fixed.call_args.args[0], ["/usr/sbin/pct", "status", "114"])

    @patch("proxui_status.run_fixed")
    def test_running_guest_uses_only_fixed_compose_command(self, run_fixed):
        run_fixed.side_effect = [
            "status: running",
            json.dumps([
                {"Service": "backend", "State": "running"},
                {"Service": "frontend", "State": "running"},
                {"Service": "mongodb", "State": "running"},
            ]),
        ]
        result = probe()
        self.assertEqual(result["state"], "running")
        self.assertEqual(run_fixed.call_count, 2)
        self.assertEqual(run_fixed.call_args.args[0][-2:], ["ps", "--format", "json"][-2:])


if __name__ == "__main__":
    unittest.main()
