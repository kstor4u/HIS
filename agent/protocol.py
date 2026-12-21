"""Strict remote-protocol primitives for the future mTLS status API.

This module deliberately opens no socket and executes no command. The only
operation currently accepted is read-only status, delegated to dispatch.py.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

MAX_REQUEST_BYTES = 4096
MAX_CLOCK_SKEW_SECONDS = 60
REPLAY_RETENTION_SECONDS = 24 * 60 * 60
REMOTE_SERVICES = frozenset({
    "proxui", "docker", "docker-engine", "docker-apps", "swag", "monitor",
    "dns", "mail", "crowdsec", "node", "xmrig", "ai", "wireguard",
})
REMOTE_OPERATIONS = frozenset({"status"})


class ProtocolError(ValueError):
    """A remote request failed closed validation."""


def _unique_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    value: dict[str, Any] = {}
    for key, item in pairs:
        if key in value:
            raise ProtocolError("duplicate_json_key")
        value[key] = item
    return value


def parse_remote_request(
    raw: bytes,
    *,
    now: datetime | None = None,
) -> tuple[dict[str, Any], str]:
    """Validate a bounded v1 request and return it with its exact-body digest."""
    if not isinstance(raw, bytes) or not raw or len(raw) > MAX_REQUEST_BYTES:
        raise ProtocolError("request_size_invalid")
    try:
        request = json.loads(
            raw.decode("utf-8", errors="strict"),
            object_pairs_hook=_unique_object,
        )
    except ProtocolError:
        raise
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ProtocolError("request_json_invalid") from exc

    required = {"protocolVersion", "requestId", "issuedAt", "serviceId", "operation"}
    if not isinstance(request, dict) or set(request) != required:
        raise ProtocolError("request_shape_invalid")
    if type(request["protocolVersion"]) is not int or request["protocolVersion"] != 1:
        raise ProtocolError("protocol_version_unsupported")
    if not isinstance(request["requestId"], str):
        raise ProtocolError("request_id_invalid")
    try:
        uuid.UUID(request["requestId"])
    except (ValueError, AttributeError) as exc:
        raise ProtocolError("request_id_invalid") from exc

    if not isinstance(request["issuedAt"], str) or len(request["issuedAt"]) > 40:
        raise ProtocolError("issued_at_invalid")
    try:
        issued_at = datetime.fromisoformat(request["issuedAt"].replace("Z", "+00:00"))
    except ValueError as exc:
        raise ProtocolError("issued_at_invalid") from exc
    if issued_at.tzinfo is None or issued_at.utcoffset() is None:
        raise ProtocolError("issued_at_timezone_required")
    current = now or datetime.now(timezone.utc)
    if current.tzinfo is None or current.utcoffset() is None:
        raise ValueError("now must be timezone-aware")
    skew = abs((current.astimezone(timezone.utc) - issued_at.astimezone(timezone.utc)).total_seconds())
    if skew > MAX_CLOCK_SKEW_SECONDS:
        raise ProtocolError("request_expired")

    if not isinstance(request["serviceId"], str) or request["serviceId"] not in REMOTE_SERVICES:
        raise ProtocolError("service_not_allowed")
    if not isinstance(request["operation"], str) or request["operation"] not in REMOTE_OPERATIONS:
        raise ProtocolError("operation_not_allowed")

    digest = hashlib.sha256(raw).hexdigest()
    return request, digest


def to_dispatch_payload(request: dict[str, Any]) -> bytes:
    """Translate only validated protocol fields into the local dispatch contract."""
    payload = {
        "schemaVersion": 1,
        "requestId": request["requestId"],
        "serviceId": request["serviceId"],
        "operation": request["operation"],
    }
    return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")


class ReplayLedger:
    """SQLite-backed request-id ledger; database path must be root-owned.

    A repeated identical request is classified as duplicate and must never be
    dispatched again. Reusing an ID with a different body is rejected.
    """

    def __init__(self, database_path: str | Path):
        self.database_path = str(database_path)
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS consumed_requests (
                    request_id TEXT PRIMARY KEY,
                    body_sha256 TEXT NOT NULL,
                    first_seen INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL
                )"""
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=5, isolation_level=None)
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    def claim(
        self,
        request_id: str,
        body_sha256: str,
        *,
        now_epoch: int | None = None,
    ) -> str:
        try:
            uuid.UUID(request_id)
        except (ValueError, AttributeError) as exc:
            raise ProtocolError("request_id_invalid") from exc
        if len(body_sha256) != 64 or any(c not in "0123456789abcdef" for c in body_sha256):
            raise ProtocolError("body_digest_invalid")
        now_value = int(datetime.now(timezone.utc).timestamp()) if now_epoch is None else now_epoch
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM consumed_requests WHERE expires_at < ?", (now_value,))
            row = connection.execute(
                "SELECT body_sha256 FROM consumed_requests WHERE request_id = ?",
                (request_id,),
            ).fetchone()
            if row:
                connection.execute("COMMIT")
                if row[0] != body_sha256:
                    raise ProtocolError("request_id_reused")
                return "duplicate"
            connection.execute(
                "INSERT INTO consumed_requests(request_id, body_sha256, first_seen, expires_at) VALUES (?, ?, ?, ?)",
                (request_id, body_sha256, now_value, now_value + REPLAY_RETENTION_SECONDS),
            )
            connection.execute("COMMIT")
        return "new"
