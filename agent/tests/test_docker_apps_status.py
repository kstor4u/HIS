import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "wrappers"))

from docker_apps_status import ProbeError, parse_compose_ps, parse_guest_exec, probe, STACKS


class DockerAppsStatusTests(unittest.TestCase):
    def qga(self, output="", exitcode=0):
        return json.dumps({
            "exited": True,
            "exitcode": exitcode,
            "out-data": output,
            "out-truncated": False,
        })

    def test_compose_json_array_and_json_lines(self):
        services = ("app", "db")
        array = json.dumps([
            {"Service": "app", "State": "running", "Health": ""},
            {"Service": "db", "State": "running", "Health": "healthy"},
        ])
        lines = (
            json.dumps({"Service": "app", "State": "running", "Health": ""}) + "\n" +
            json.dumps({"Service": "db", "State": "exited", "Health": ""})
        )
        self.assertEqual(parse_compose_ps(array, services)["db"]["state"], "running")
        self.assertEqual(parse_compose_ps(lines, services)["db"]["state"], "stopped")

    def test_missing_and_unhealthy_services_are_explicit(self):
        result = parse_compose_ps(
            json.dumps([{"Service": "app", "State": "running", "Health": "unhealthy"}]),
            ("app", "db"),
        )
        self.assertEqual(result["app"]["state"], "degraded")
        self.assertEqual(result["db"]["state"], "not_found")

    def test_empty_compose_output_marks_all_services_missing(self):
        result = parse_compose_ps("", ("app", "db"))
        self.assertEqual([result[x]["state"] for x in ("app", "db")], ["not_found", "not_found"])

    def test_optional_services_are_returned_only_when_present(self):
        result = parse_compose_ps(
            json.dumps([{"Service": "sonarr", "State": "running", "Health": ""}]),
            ("prowlarr", "sonarr", "radarr"),
            ("qbittorrent", "gluetun"),
        )
        self.assertEqual(result["sonarr"]["state"], "running")
        self.assertEqual(result["prowlarr"]["state"], "not_found")
        self.assertNotIn("qbittorrent", result)
        self.assertNotIn("gluetun", result)

    def test_parser_rejects_unknown_services_duplicate_and_states(self):
        invalid = [
            json.dumps([{"Service": "other", "State": "running", "Health": ""}]),
            json.dumps([
                {"Service": "app", "State": "running", "Health": ""},
                {"Service": "app", "State": "running", "Health": ""},
            ]),
            json.dumps([{"Service": "app", "State": "mystery", "Health": ""}]),
            "not-json",
        ]
        for raw in invalid:
            with self.subTest(raw=raw):
                with self.assertRaises(ProbeError):
                    parse_compose_ps(raw, ("app", "db"))

    def test_guest_exec_requires_completed_untruncated_response(self):
        self.assertEqual(parse_guest_exec(self.qga("ok"))[1], "ok")
        for raw in (
            "not-json",
            json.dumps({"exited": False, "exitcode": 0, "out-data": ""}),
            json.dumps({"exited": True, "exitcode": 0, "out-data": "", "out-truncated": True}),
        ):
            with self.subTest(raw=raw):
                with self.assertRaises(ProbeError):
                    parse_guest_exec(raw)

    @patch("docker_apps_status.run_fixed")
    def test_stopped_vm_never_calls_guest_agent(self, run_fixed_mock):
        run_fixed_mock.return_value = "status: stopped"
        self.assertEqual(probe()["state"], "not_running")
        run_fixed_mock.assert_called_once_with(["/usr/sbin/qm", "status", "103"])

    @patch("docker_apps_status.guest_exec")
    @patch("docker_apps_status.run_fixed")
    def test_only_fixed_stack_paths_and_services_are_queried(self, run_fixed_mock, guest_exec_mock):
        run_fixed_mock.return_value = "status: running"
        guest_exec_mock.side_effect = [(1, "")] * len(STACKS)
        result = probe()
        self.assertEqual(result["state"], "not_found")
        self.assertEqual(guest_exec_mock.call_count, len(STACKS))
        for call in guest_exec_mock.call_args_list:
            self.assertEqual(call.args[0], "/usr/bin/test")
            self.assertEqual(call.args[1], "-f")
            self.assertIn(call.args[2], [item[0] for item in STACKS.values()])

    @patch("docker_apps_status.guest_exec")
    @patch("docker_apps_status.run_fixed")
    def test_present_stack_uses_fixed_docker_compose_read_command(self, run_fixed_mock, guest_exec_mock):
        run_fixed_mock.return_value = "status: running"
        stack = STACKS["homeassistant"]
        guest_exec_mock.side_effect = (
            [(1, "")] * 3
            + [
                (0, ""),
                (0, json.dumps([{"Service": "homeassistant", "State": "running", "Health": ""}])),
            ]
            + [(1, "")] * 4
        )
        result = probe()
        self.assertEqual(result["state"], "running")
        compose_call = guest_exec_mock.call_args_list[4]
        self.assertEqual(compose_call.args, (
            "/usr/bin/docker", "compose", "-f", stack[0], "ps", "--all", "--format", "json"
        ))

    @patch("docker_apps_status.run_fixed")
    def test_vm_status_must_be_known(self, run_fixed_mock):
        run_fixed_mock.return_value = "status: paused"
        with self.assertRaisesRegex(ProbeError, "vm_status_unrecognized"):
            probe()


if __name__ == "__main__":
    unittest.main()
