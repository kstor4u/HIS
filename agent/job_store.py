"""Durable, bounded SQLite job queue for read-only HIS status requests."""
from __future__ import annotations

import json
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

MAX_QUEUED_JOBS = 128
JOB_RETENTION_SECONDS = 7 * 24 * 60 * 60
# The worker is single-threaded and the slowest probe is bounded to 70 s, so a job
# still 'running' after this long was abandoned (e.g. complete() kept failing).
STALE_RUNNING_SECONDS = 300


class JobStoreError(ValueError):
    pass


class JobStore:
    def __init__(self, database_path: str | Path):
        self.database_path = str(database_path)
        Path(self.database_path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            connection.execute("PRAGMA journal_mode = WAL")
            connection.execute(
                """CREATE TABLE IF NOT EXISTS jobs (
                    job_id TEXT PRIMARY KEY,
                    request_id TEXT NOT NULL UNIQUE,
                    body_sha256 TEXT NOT NULL,
                    service_id TEXT NOT NULL,
                    operation TEXT NOT NULL,
                    dispatch_payload TEXT NOT NULL,
                    status TEXT NOT NULL,
                    result_json TEXT,
                    error_code TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    expires_at INTEGER NOT NULL
                )"""
            )
            # A status operation is read-only and safe to retry after a crash.
            connection.execute(
                "UPDATE jobs SET status='queued', updated_at=? WHERE status='running'",
                (datetime.now(timezone.utc).isoformat(),),
            )

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.database_path, timeout=5, isolation_level=None)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA busy_timeout = 5000")
        return connection

    @staticmethod
    def _public(row: sqlite3.Row) -> dict[str, Any]:
        value: dict[str, Any] = {
            "jobId": row["job_id"],
            "requestId": row["request_id"],
            "serviceId": row["service_id"],
            "operation": row["operation"],
            "status": row["status"],
            "createdAt": row["created_at"],
            "updatedAt": row["updated_at"],
        }
        if row["status"] == "succeeded" and row["result_json"]:
            value["result"] = json.loads(row["result_json"])
        if row["status"] == "failed":
            value["error"] = row["error_code"] or "status_probe_failed"
        return value

    def enqueue(self, request: dict[str, Any], digest: str, dispatch_payload: bytes) -> tuple[dict[str, Any], bool]:
        now = datetime.now(timezone.utc)
        now_text = now.isoformat()
        now_epoch = int(now.timestamp())
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("DELETE FROM jobs WHERE expires_at < ?", (now_epoch,))
            existing = connection.execute(
                "SELECT * FROM jobs WHERE request_id=?", (request["requestId"],)
            ).fetchone()
            if existing is not None:
                connection.execute("COMMIT")
                if existing["body_sha256"] != digest:
                    raise JobStoreError("request_id_reused")
                return self._public(existing), False
            queued = connection.execute(
                "SELECT COUNT(*) FROM jobs WHERE status IN ('queued','running')"
            ).fetchone()[0]
            if queued >= MAX_QUEUED_JOBS:
                connection.execute("ROLLBACK")
                raise JobStoreError("queue_full")
            job_id = str(uuid.uuid4())
            connection.execute(
                """INSERT INTO jobs (
                    job_id, request_id, body_sha256, service_id, operation,
                    dispatch_payload, status, created_at, updated_at, expires_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'queued', ?, ?, ?)""",
                (
                    job_id, request["requestId"], digest, request["serviceId"],
                    request["operation"], dispatch_payload.decode("utf-8"),
                    now_text, now_text, now_epoch + JOB_RETENTION_SECONDS,
                ),
            )
            row = connection.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            connection.execute("COMMIT")
            return self._public(row), True

    def claim_next(self) -> dict[str, str] | None:
        with closing(self._connect()) as connection:
            connection.execute("BEGIN IMMEDIATE")
            current = datetime.now(timezone.utc)
            stale_before = (current - timedelta(seconds=STALE_RUNNING_SECONDS)).isoformat()
            connection.execute(
                "UPDATE jobs SET status='queued', updated_at=? WHERE status='running' AND updated_at < ?",
                (current.isoformat(), stale_before),
            )
            row = connection.execute(
                "SELECT job_id, dispatch_payload FROM jobs WHERE status='queued' ORDER BY created_at LIMIT 1"
            ).fetchone()
            if row is None:
                connection.execute("COMMIT")
                return None
            now = datetime.now(timezone.utc).isoformat()
            connection.execute(
                "UPDATE jobs SET status='running', updated_at=? WHERE job_id=? AND status='queued'",
                (now, row["job_id"]),
            )
            connection.execute("COMMIT")
            return {"job_id": row["job_id"], "dispatch_payload": row["dispatch_payload"]}

    def complete(self, job_id: str, *, result: dict[str, Any] | None = None, error: str | None = None) -> None:
        now = datetime.now(timezone.utc).isoformat()
        if result is not None:
            encoded = json.dumps(result, separators=(",", ":"), sort_keys=True)
            with closing(self._connect()) as connection:
                connection.execute(
                    "UPDATE jobs SET status='succeeded', result_json=?, error_code=NULL, updated_at=? WHERE job_id=? AND status='running'",
                    (encoded, now, job_id),
                )
        else:
            safe_error = error if error in {"status_probe_failed"} else "status_probe_failed"
            with closing(self._connect()) as connection:
                connection.execute(
                    "UPDATE jobs SET status='failed', result_json=NULL, error_code=?, updated_at=? WHERE job_id=? AND status='running'",
                    (safe_error, now, job_id),
                )

    def get(self, job_id: str) -> dict[str, Any] | None:
        with closing(self._connect()) as connection:
            row = connection.execute("SELECT * FROM jobs WHERE job_id=?", (job_id,)).fetchone()
            return self._public(row) if row is not None else None
