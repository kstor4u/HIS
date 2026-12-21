import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wrappers"))

from docker_vm_status import ProbeError, probe, run_fixed


class DockerVmStatusTests(unittest.TestCase):
    @patch("docker_vm_status.run_fixed")
    def test_running_vm_reports_only_vm_state(self, run_fixed_mock):
        run_fixed_mock.return_value = "status: running"
        result = probe()
        self.assertEqual(result["serviceId"], "docker")
        self.assertEqual(result["guestId"], 103)
        self.assertEqual(result["state"], "running")
        self.assertEqual(result["components"], [])
        run_fixed_mock.assert_called_once_with(["/usr/sbin/qm", "status", "103"])

    @patch("docker_vm_status.run_fixed")
    def test_stopped_vm_reports_stopped(self, run_fixed_mock):
        run_fixed_mock.return_value = "status: stopped"
        self.assertEqual(probe()["state"], "stopped")

    @patch("docker_vm_status.run_fixed")
    def test_unrecognized_status_fails_closed(self, run_fixed_mock):
        run_fixed_mock.return_value = "unexpected output"
        with self.assertRaisesRegex(ProbeError, "vm_status_unrecognized"):
            probe()

    def test_runner_bounds_output_and_timeout(self):
        import subprocess
        from unittest.mock import patch as local_patch
        with self.assertRaisesRegex(ProbeError, "probe_output_too_large"):
            run_fixed([sys.executable, "-c", "print('x' * 2000)"])
        with local_patch("docker_vm_status.TIMEOUT_SECONDS", 0.1):
            with self.assertRaisesRegex(ProbeError, "probe_timeout"):
                run_fixed([sys.executable, "-c", "import time; time.sleep(2)"])

    def test_runner_rejects_nonzero_exit(self):
        with self.assertRaisesRegex(ProbeError, "probe_command_failed"):
            run_fixed([sys.executable, "-c", "raise SystemExit(4)"])


if __name__ == "__main__":
    unittest.main()
