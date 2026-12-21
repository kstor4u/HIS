import json
import sys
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
