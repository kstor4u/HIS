import json
import sys
import time
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import dispatch


def request(**overrides):
    value = {
        "schemaVersion": 1,
        "requestId": str(uuid.uuid4()),
        "serviceId": "swag",
        "operation": "status",
    }
    value.update(overrides)
    return json.dumps(value).encode()


def fake_result(service_id="swag", guest_id=101, observed="2026-12-21T10:00:00Z"):
    return {
        "schemaVersion": 1, "serviceId": service_id, "operation": "status",
        "guestId": guest_id, "state": "running", "components": [], "observedAt": observed,
    }


class ResultCacheTests(unittest.TestCase):
    def setUp(self):
        dispatch.clear_result_cache()
        self.addCleanup(dispatch.clear_result_cache)

    def test_second_request_within_ttl_reuses_result_with_its_own_request_id(self):
        with patch.dict("os.environ", {"HIS_AGENT_RESULT_CACHE_SECONDS": "30"}), \
                patch.object(dispatch, "_run_wrapper", return_value=fake_result()) as run:
            first = dispatch.dispatch(request())
            second = dispatch.dispatch(request())
        self.assertEqual(run.call_count, 1)
        self.assertNotEqual(first["requestId"], second["requestId"])
        self.assertEqual(first["result"], second["result"])

    def test_cache_is_per_service_and_can_be_disabled(self):
        with patch.dict("os.environ", {"HIS_AGENT_RESULT_CACHE_SECONDS": "30"}), \
                patch.object(dispatch, "_run_wrapper", side_effect=lambda sid: fake_result(sid, dispatch.EXPECTED_GUEST_IDS[sid])) as run:
            dispatch.dispatch(request(serviceId="swag"))
            dispatch.dispatch(request(serviceId="dns"))
        self.assertEqual(run.call_count, 2)
        with patch.dict("os.environ", {"HIS_AGENT_RESULT_CACHE_SECONDS": "0"}), \
                patch.object(dispatch, "_run_wrapper", return_value=fake_result()) as run:
            dispatch.dispatch(request())
            dispatch.dispatch(request())
        self.assertEqual(run.call_count, 2)

    def test_failures_are_not_cached_and_mutation_cannot_poison_cache(self):
        with patch.dict("os.environ", {"HIS_AGENT_RESULT_CACHE_SECONDS": "30"}):
            with patch.object(dispatch, "_run_wrapper", side_effect=dispatch.DispatchError("wrapper_failed")):
                with self.assertRaises(dispatch.DispatchError):
                    dispatch.dispatch(request())
            with patch.object(dispatch, "_run_wrapper", return_value=fake_result()) as run:
                first = dispatch.dispatch(request())
                first["result"]["state"] = "failed"
                second = dispatch.dispatch(request())
        self.assertEqual(run.call_count, 1)
        self.assertEqual(second["result"]["state"], "running")

    def test_probes_on_one_guest_never_overlap(self):
        import threading
        active, peak = [0], [0]
        lock = threading.Lock()

        def slow(service_id):
            with lock:
                active[0] += 1
                peak[0] = max(peak[0], active[0])
            time.sleep(0.05)
            with lock:
                active[0] -= 1
            return fake_result(service_id, dispatch.EXPECTED_GUEST_IDS[service_id])

        with patch.dict("os.environ", {"HIS_AGENT_RESULT_CACHE_SECONDS": "0"}), \
                patch.object(dispatch, "_run_wrapper", side_effect=slow):
            threads = [threading.Thread(target=dispatch.dispatch, args=(request(serviceId=sid),))
                       for sid in ("docker", "docker-engine", "docker-apps")]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
        self.assertEqual(peak[0], 1)


class GuestIdTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "guest-ids.json"
        import os
        patcher = patch.object(dispatch, "GUEST_IDS_REQUIRED_UID", os.geteuid())
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, text, mode=0o600):
        self.path.write_text(text, encoding="utf-8")
        self.path.chmod(mode)

    def ids(self):
        with patch.dict("os.environ", {"HIS_AGENT_GUEST_IDS_FILE": str(self.path)}):
            return dispatch._guest_ids()

    def test_defaults_without_a_file(self):
        with patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("HIS_AGENT_GUEST_IDS_FILE", None)
            self.assertEqual(dispatch._guest_ids(), dispatch.EXPECTED_GUEST_IDS)

    def test_file_overrides_selected_services(self):
        self.write('{"swag": 201, "crowdsec": 201}')
        ids = self.ids()
        self.assertEqual(ids["swag"], 201)
        self.assertEqual(ids["crowdsec"], 201)
        self.assertEqual(ids["dns"], dispatch.EXPECTED_GUEST_IDS["dns"])

    def test_invalid_files_fail_closed(self):
        for text in ('{"unknown": 200}', '{"swag": "201"}', '{"swag": true}', '{"swag": 5}',
                     '{"swag": 201, "swag": 202}', '[1]', 'not json'):
            self.write(text)
            with self.assertRaisesRegex(dispatch.DispatchError, "guest_ids_invalid"):
                self.ids()
        self.write('{"swag": 201}', mode=0o666)
        with self.assertRaisesRegex(dispatch.DispatchError, "guest_ids_invalid"):
            self.ids()

    def test_wrapper_result_is_checked_against_the_override(self):
        self.write('{"swag": 201}')
        with patch.dict("os.environ", {"HIS_AGENT_GUEST_IDS_FILE": str(self.path)}):
            dispatch._validate_result(fake_result("swag", 201), "swag")
            with self.assertRaisesRegex(dispatch.DispatchError, "wrapper_guest_id_invalid"):
                dispatch._validate_result(fake_result("swag", 101), "swag")


class DispatcherTests(unittest.TestCase):
    def test_accepts_known_status_request(self):
        parsed = dispatch.parse_request(request())
        self.assertEqual(parsed["serviceId"], "swag")

    def test_rejects_unknown_service(self):
        with self.assertRaisesRegex(dispatch.DispatchError, "service_not_allowed"):
            dispatch.parse_request(request(serviceId="arbitrary"))

    def test_rejects_unknown_operation(self):
        with self.assertRaisesRegex(dispatch.DispatchError, "operation_not_allowed"):
            dispatch.parse_request(request(operation="restart"))

    def test_rejects_extra_parameters(self):
        with self.assertRaisesRegex(dispatch.DispatchError, "request_shape_invalid"):
            dispatch.parse_request(request(parameters={"command": "id"}))

    def test_rejects_invalid_uuid(self):
        with self.assertRaisesRegex(dispatch.DispatchError, "request_id_invalid"):
            dispatch.parse_request(request(requestId="not-a-uuid"))

    def test_rejects_duplicate_json_keys(self):
        raw = b'{"schemaVersion":1,"requestId":"00000000-0000-4000-8000-000000000000","serviceId":"swag","serviceId":"ai","operation":"status"}'
        with self.assertRaisesRegex(dispatch.DispatchError, "duplicate_json_key"):
            dispatch.parse_request(raw)

    def test_rejects_oversized_request(self):
        with self.assertRaisesRegex(dispatch.DispatchError, "request_size_invalid"):
            dispatch.parse_request(b"x" * (dispatch.MAX_REQUEST_BYTES + 1))

    def test_dispatch_returns_request_correlation(self):
        expected = {
            "schemaVersion": 1, "serviceId": "swag", "operation": "status",
            "guestId": 101, "state": "running", "components": [],
            "observedAt": "2026-12-21T00:00:00+00:00",
        }
        raw = request()
        with patch.object(dispatch, "_run_wrapper", return_value=expected):
            response = dispatch.dispatch(raw)
        self.assertEqual(response["requestId"], json.loads(raw)["requestId"])
        self.assertEqual(response["result"], expected)

    def test_rejects_wrong_wrapper_identity(self):
        with self.assertRaisesRegex(dispatch.DispatchError, "wrapper_response_identity_invalid"):
            dispatch._validate_result({
                "schemaVersion": 1, "serviceId": "ai", "operation": "status",
                "guestId": 101, "state": "running", "components": [],
                "observedAt": "2026-12-21T00:00:00+00:00",
            }, "swag")

    def test_rejects_non_string_component_state(self):
        with self.assertRaisesRegex(dispatch.DispatchError, "wrapper_component_invalid"):
            dispatch._validate_result({
                "schemaVersion": 1, "serviceId": "swag", "operation": "status",
                "guestId": 101, "state": "running",
                "components": [{"name": "swag", "state": {"unexpected": True}}],
                "observedAt": "2026-12-21T00:00:00+00:00",
            }, "swag")

    def test_rejects_boolean_schema_version(self):
        with self.assertRaisesRegex(dispatch.DispatchError, "wrapper_response_identity_invalid"):
            dispatch._validate_result({
                "schemaVersion": True, "serviceId": "swag", "operation": "status",
                "guestId": 101, "state": "running", "components": [],
                "observedAt": "2026-12-21T00:00:00+00:00",
            }, "swag")

    def test_rejects_unexpected_guest_id(self):
        with self.assertRaisesRegex(dispatch.DispatchError, "wrapper_guest_id_invalid"):
            dispatch._validate_result({
                "schemaVersion": 1, "serviceId": "swag", "operation": "status",
                "guestId": 999, "state": "running", "components": [],
                "observedAt": "2026-12-21T00:00:00+00:00",
            }, "swag")

    def test_rejects_arbitrary_component_state(self):
        with self.assertRaisesRegex(dispatch.DispatchError, "wrapper_component_invalid"):
            dispatch._validate_result({
                "schemaVersion": 1, "serviceId": "swag", "operation": "status",
                "guestId": 101, "state": "running",
                "components": [{"name": "swag", "state": "execute"}],
                "observedAt": "2026-12-21T00:00:00+00:00",
            }, "swag")


if __name__ == "__main__":
    unittest.main()
