import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wrappers"))

from mail_status import ProbeError, parse_status, probe, run_fixed


class MailStatusTests(unittest.TestCase):
    @patch("mail_status.run_fixed")
    def test_stopped_ct_skips_compose(self, run_mock):
        run_mock.return_value = "status: stopped"
        self.assertEqual(probe()["state"], "stopped")
        run_mock.assert_called_once_with(["/usr/sbin/pct", "status", "108"])

    @patch("mail_status.run_fixed")
    def test_running_mail_stack_uses_fixed_compose_query(self, run_mock):
        run_mock.side_effect = [
            "status: running",
            json.dumps([{"Service": "mailserver", "State": "running", "Health": "healthy"}]),
        ]
        result = probe()
        self.assertEqual(result["state"], "running")
        self.assertEqual(run_mock.call_args_list[1].args[0], [
            "/usr/sbin/pct", "exec", "108", "--",
            "/usr/bin/docker", "compose", "-f", "/opt/mail/docker-compose.yml",
            "ps", "--all", "--format", "json",
        ])

    def test_parser_normalizes_health_and_state(self):
        self.assertEqual(parse_status('{"Service":"mailserver","State":"running","Health":"unhealthy"}'), "degraded")
        self.assertEqual(parse_status('{"Service":"mailserver","State":"exited"}'), "stopped")

    def test_parser_rejects_unknown_service_and_state(self):
        for raw in (
            '{"Service":"other","State":"running"}',
            '{"Service":"mailserver","State":"mystery"}',
            'not-json',
            '[]',
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(ProbeError):
                    parse_status(raw)

    @patch("mail_status.run_fixed")
    def test_unknown_guest_state_fails_closed(self, run_mock):
        run_mock.return_value = "status: paused"
        with self.assertRaisesRegex(ProbeError, "guest_status_unrecognized"):
            probe()

    def test_run_fixed_bounds_stdout(self):
        with patch("mail_status.MAX_OUTPUT_BYTES", 32):
            with self.assertRaisesRegex(ProbeError, "probe_output_too_large"):
                run_fixed([sys.executable, "-c", "print('x' * 100)"])

    def test_run_fixed_enforces_timeout(self):
        with patch("mail_status.TIMEOUT_SECONDS", 0.1):
            with self.assertRaisesRegex(ProbeError, "probe_timeout"):
                run_fixed([sys.executable, "-c", "import time; time.sleep(2)"])


if __name__ == "__main__":
    unittest.main()
