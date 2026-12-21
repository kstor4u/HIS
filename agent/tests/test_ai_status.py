import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wrappers"))
from ai_status import ProbeError, probe, run_fixed


class AiStatusTests(unittest.TestCase):
    @patch("ai_status.run_fixed")
    def test_stopped_ct(self, run_mock):
        run_mock.return_value = "status: stopped"
        self.assertEqual(probe()["state"], "stopped")
        run_mock.assert_called_once_with(["/usr/sbin/pct", "status", "111"])

    @patch("ai_status.run_fixed")
    def test_both_services_running(self, run_mock):
        run_mock.side_effect = ["status: running", "active", "running"]
        result = probe()
        self.assertEqual(result["state"], "running")
        self.assertEqual({x["name"] for x in result["components"]}, {"ollama", "open-webui"})

    @patch("ai_status.run_fixed")
    def test_open_webui_missing_is_degraded(self, run_mock):
        run_mock.side_effect = ["status: running", "active", ""]
        result = probe()
        self.assertEqual(result["state"], "degraded")
        self.assertIn({"name": "open-webui", "state": "not_found"}, result["components"])

    @patch("ai_status.run_fixed")
    def test_ollama_inactive_is_degraded(self, run_mock):
        run_mock.side_effect = ["status: running", "inactive", "running"]
        self.assertEqual(probe()["state"], "degraded")

    @patch("ai_status.run_fixed")
    def test_unknown_state_fails_closed(self, run_mock):
        run_mock.side_effect = ["status: running", "mystery"]
        with self.assertRaisesRegex(ProbeError, "ollama_state_unrecognized"):
            probe()

    def test_run_fixed_bounds_stdout(self):
        with patch("ai_status.MAX_OUTPUT_BYTES", 32):
            with self.assertRaisesRegex(ProbeError, "probe_output_too_large"):
                run_fixed([sys.executable, "-c", "print('x' * 100)"])

    def test_run_fixed_enforces_timeout(self):
        with patch("ai_status.TIMEOUT_SECONDS", 0.1):
            with self.assertRaisesRegex(ProbeError, "probe_timeout"):
                run_fixed([sys.executable, "-c", "import time; time.sleep(2)"])

    def test_run_fixed_rejects_nonzero_exit(self):
        with self.assertRaisesRegex(ProbeError, "probe_command_failed"):
            run_fixed([sys.executable, "-c", "raise SystemExit(7)"])


if __name__ == "__main__":
    unittest.main()
