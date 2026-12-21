import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wrappers"))

from docker_engine_status import ProbeError, parse_guest_exec, probe, run_fixed


class DockerEngineStatusTests(unittest.TestCase):
    def guest_result(self, state, exitcode=0):
        return json.dumps({
            "exited": 1,
            "exitcode": exitcode,
            "out-data": state + chr(10),
            "out-truncated": 0,
        })

    @patch("docker_engine_status.run_fixed")
    def test_stopped_vm_does_not_call_guest_agent(self, run_fixed_mock):
        run_fixed_mock.return_value = "status: stopped"
        self.assertEqual(probe()["state"], "not_running")
        run_fixed_mock.assert_called_once_with(["/usr/sbin/qm", "status", "103"])

    @patch("docker_engine_status.run_fixed")
    def test_active_docker_engine(self, run_fixed_mock):
        run_fixed_mock.side_effect = ["status: running", self.guest_result("active")]
        self.assertEqual(probe()["state"], "running")
        self.assertEqual(run_fixed_mock.call_args.args[0], [
            "/usr/sbin/qm", "guest", "exec", "103",
            "--timeout", "5", "--",
            "/usr/bin/systemctl", "is-active", "docker",
        ])

    @patch("docker_engine_status.run_fixed")
    def test_inactive_docker_engine(self, run_fixed_mock):
        run_fixed_mock.side_effect = ["status: running", self.guest_result("inactive", 3)]
        self.assertEqual(probe()["state"], "stopped")

    def test_guest_exec_parser_fails_closed(self):
        invalid = [
            "not-json",
            json.dumps({"exited": 0, "exitcode": 0, "out-data": "active"}),
            json.dumps({"exited": 1, "exitcode": 0, "out-data": "active", "out-truncated": 1}),
            self.guest_result("something-else"),
            self.guest_result("inactive", 1),
            json.dumps({"exited": 1, "exitcode": 0, "out-data": "active"}),
        ]
        for raw in invalid:
            with self.subTest(raw=raw):
                with self.assertRaises(ProbeError):
                    parse_guest_exec(raw)

    def test_runner_bounds_output_and_timeout(self):
        with self.assertRaisesRegex(ProbeError, "probe_output_too_large"):
            run_fixed([sys.executable, "-c", "print('x' * 5000)"])
        with patch("docker_engine_status.TIMEOUT_SECONDS", 0.1):
            with self.assertRaisesRegex(ProbeError, "probe_timeout"):
                run_fixed([sys.executable, "-c", "import time; time.sleep(2)"])

    def test_runner_rejects_nonzero_exit(self):
        with self.assertRaisesRegex(ProbeError, "probe_command_failed"):
            run_fixed([sys.executable, "-c", "raise SystemExit(4)"])


if __name__ == "__main__":
    unittest.main()
