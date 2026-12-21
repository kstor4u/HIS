import json
import sys
import tempfile
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from protocol import ProtocolError, ReplayLedger, parse_remote_request, to_dispatch_payload


NOW = datetime(2026, 12, 21, 12, 0, 0, tzinfo=timezone.utc)


def body(**overrides):
    value = {
        "protocolVersion": 1,
        "requestId": str(uuid.uuid4()),
        "issuedAt": NOW.isoformat(),
        "serviceId": "swag",
        "operation": "status",
    }
    value.update(overrides)
    return json.dumps(value, separators=(",", ":")).encode()


class RemoteProtocolTests(unittest.TestCase):
    def test_accepts_status_request_and_hashes_exact_body(self):
        raw = body()
        parsed, digest = parse_remote_request(raw, now=NOW)
        self.assertEqual(parsed["operation"], "status")
        self.assertEqual(len(digest), 64)

    def test_translates_only_allowlisted_dispatch_fields(self):
        parsed, _ = parse_remote_request(body(), now=NOW)
        payload = json.loads(to_dispatch_payload(parsed))
        self.assertEqual(set(payload), {"schemaVersion", "requestId", "serviceId", "operation"})

    def test_rejects_extra_fields(self):
        with self.assertRaisesRegex(ProtocolError, "request_shape_invalid"):
            parse_remote_request(body(extra="command"), now=NOW)

    def test_rejects_duplicate_json_keys(self):
        request_id = str(uuid.uuid4())
        raw = (
            '{"protocolVersion":1,"requestId":"' + request_id +
            '","issuedAt":"' + NOW.isoformat() +
            '","serviceId":"swag","serviceId":"ai","operation":"status"}'
        ).encode()
        with self.assertRaisesRegex(ProtocolError, "duplicate_json_key"):
            parse_remote_request(raw, now=NOW)

    def test_rejects_unknown_service_and_non_status_operation(self):
        with self.assertRaisesRegex(ProtocolError, "service_not_allowed"):
            parse_remote_request(body(serviceId="arbitrary"), now=NOW)
        with self.assertRaisesRegex(ProtocolError, "operation_not_allowed"):
            parse_remote_request(body(operation="install"), now=NOW)

    def test_rejects_stale_and_timezone_naive_timestamps(self):
        stale = "2026-12-21T11:58:59+00:00"
        with self.assertRaisesRegex(ProtocolError, "request_expired"):
            parse_remote_request(body(issuedAt=stale), now=NOW)
        with self.assertRaisesRegex(ProtocolError, "issued_at_timezone_required"):
            parse_remote_request(body(issuedAt="2026-12-21T12:00:00"), now=NOW)

    def test_rejects_oversized_request(self):
        with self.assertRaisesRegex(ProtocolError, "request_size_invalid"):
            parse_remote_request(b"x" * 4097, now=NOW)

    def test_replay_ledger_allows_once_and_classifies_duplicate(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = ReplayLedger(Path(directory) / "replay.sqlite3")
            request_id = str(uuid.uuid4())
            digest = "a" * 64
            self.assertEqual(ledger.claim(request_id, digest, now_epoch=1000), "new")
            self.assertEqual(ledger.claim(request_id, digest, now_epoch=1001), "duplicate")

    def test_replay_ledger_rejects_same_id_with_different_body(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = ReplayLedger(Path(directory) / "replay.sqlite3")
            request_id = str(uuid.uuid4())
            ledger.claim(request_id, "a" * 64, now_epoch=1000)
            with self.assertRaisesRegex(ProtocolError, "request_id_reused"):
                ledger.claim(request_id, "b" * 64, now_epoch=1001)

    def test_replay_ledger_expires_old_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            ledger = ReplayLedger(Path(directory) / "replay.sqlite3")
            request_id = str(uuid.uuid4())
            ledger.claim(request_id, "a" * 64, now_epoch=1000)
            self.assertEqual(
                ledger.claim(request_id, "b" * 64, now_epoch=1000 + 86401),
                "new",
            )


if __name__ == "__main__":
    unittest.main()
