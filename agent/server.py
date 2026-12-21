#!/usr/bin/env python3
"""mTLS-only asynchronous HIS status API. Development implementation; not installed."""
from __future__ import annotations

import json
import os
import re
import signal
import sqlite3
import ssl
import stat
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from protocol import (
    MAX_REQUEST_BYTES,
    ProtocolError,
    parse_remote_request,
    to_dispatch_payload,
)
from job_store import JobStore

DEFAULT_DB = "/var/lib/his-agent/jobs.sqlite3"
DEFAULT_CERT = "/etc/his-agent/tls/server.crt"
DEFAULT_KEY = "/etc/his-agent/tls/server.key"
DEFAULT_CA = "/etc/his-agent/tls/client-ca.crt"
MAX_RESPONSE_BYTES = 20 * 1024
CAPABILITIES = {
    "protocolVersion": 1,
    "operations": ["status"],
    "services": [
        "proxui", "docker", "docker-engine", "docker-apps", "swag", "monitor",
        "dns", "mail", "crowdsec", "node", "xmrig", "ai", "wireguard",
    ],
}


def _json_bytes(value: Any) -> bytes:
    raw = json.dumps(value, separators=(",", ":"), sort_keys=True).encode("utf-8")
    if len(raw) > MAX_RESPONSE_BYTES:
        raise ValueError("response_too_large")
    return raw


def _client_common_names(certificate: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for rdn in certificate.get("subject", ()):
        for key, value in rdn:
            if key == "commonName" and isinstance(value, str):
                names.add(value)
    return names


CLIENT_URI_PREFIX = "urn:proxui:instance:"


def _client_uri_names(certificate: dict[str, Any]) -> set[str]:
    names: set[str] = set()
    for kind, value in certificate.get("subjectAltName", ()):
        if kind == "URI" and isinstance(value, str):
            names.add(value)
    return names


def client_identity_allowed(certificate: dict[str, Any], allowed_common_names: set[str]) -> bool:
    """A client is accepted only if its CN is allowlisted AND its certificate
    carries the matching ``urn:proxui:instance:<CN>`` URI SAN issued by
    ``certificates/issue.sh``. A CN alone is not an identity."""
    uris = _client_uri_names(certificate)
    return any(
        CLIENT_URI_PREFIX + common_name in uris
        for common_name in _client_common_names(certificate) & allowed_common_names
    )


CLIENT_CN_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


class AllowedClients:
    """Allowlisted client CNs, optionally re-read from a root-owned file.

    With a file configured the file is the only source: removing a CN there
    revokes that client on its next request, without restarting the agent. Any
    problem with the file (missing, wrong owner, writable by others, not a
    regular file) denies every client until it is fixed.
    """

    def __init__(self, static: set[str], file_path: str | None = None, required_uid: int = 0):
        self._static = frozenset(static)
        self._path = file_path
        self._required_uid = required_uid
        self._stamp: tuple[int, int, int] | None = None
        self._names: frozenset[str] = frozenset()
        self._lock = threading.Lock()

    def __call__(self) -> frozenset[str]:
        if not self._path:
            return self._static
        with self._lock:
            try:
                info = os.lstat(self._path)
                if not stat.S_ISREG(info.st_mode) or info.st_uid != self._required_uid or info.st_mode & 0o022:
                    raise OSError("permissions")
                stamp = (info.st_mtime_ns, info.st_size, info.st_ino)
                if stamp != self._stamp:
                    with open(self._path, "r", encoding="utf-8") as handle:
                        text = handle.read(16384)
                    names = set()
                    for line in text.splitlines():
                        for token in re.split(r"[,\s]+", line.split("#", 1)[0]):
                            if CLIENT_CN_PATTERN.fullmatch(token):
                                names.add(token)
                    self._names = frozenset(names)
                    self._stamp = stamp
                return self._names
            except (OSError, UnicodeDecodeError):
                self._stamp = None
                self._names = frozenset()
                return self._names


class RateLimiter:
    """Per-client token bucket: a burst of ``per_minute`` requests, refilled evenly."""

    def __init__(self, per_minute: int, clock: Any = time.monotonic):
        self._capacity = float(per_minute)
        self._rate = per_minute / 60.0
        self._clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def allow(self, client: str) -> bool:
        now = self._clock()
        with self._lock:
            tokens, stamp = self._buckets.get(client, (self._capacity, now))
            tokens = min(self._capacity, tokens + (now - stamp) * self._rate)
            if tokens < 1.0:
                self._buckets[client] = (tokens, now)
                return False
            self._buckets[client] = (tokens - 1.0, now)
            return True


def build_tls_context(ca_file: str, cert_file: str, key_file: str) -> ssl.SSLContext:
    """Create a server TLS context that requires a client certificate."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_mode = ssl.CERT_REQUIRED
    context.load_verify_locations(cafile=ca_file)
    context.load_cert_chain(certfile=cert_file, keyfile=key_file)
    return context


def validate_runtime_paths(db_path: str, cert_file: str, key_file: str, ca_file: str) -> None:
    """Fail closed unless privileged runtime material is root-owned and private."""
    if os.geteuid() != 0:
        raise RuntimeError("agent_must_run_as_root")
    for value, label in ((cert_file, "server_certificate"), (key_file, "server_private_key"), (ca_file, "client_ca")):
        path = Path(value)
        if path.is_symlink():
            raise RuntimeError(label + "_permissions_invalid")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode) or info.st_uid != 0 or info.st_mode & 0o022:
            raise RuntimeError(label + "_permissions_invalid")
        for parent in path.parents:
            parent_info = parent.stat()
            if parent_info.st_uid != 0 or parent_info.st_mode & 0o022:
                raise RuntimeError(label + "_parent_permissions_invalid")
    key_mode = Path(key_file).stat().st_mode & 0o777
    if key_mode & 0o077:
        raise RuntimeError("server_private_key_permissions_invalid")
    db_parent = Path(db_path).parent
    db_parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    info = db_parent.stat()
    if info.st_uid != 0 or info.st_mode & 0o077:
        raise RuntimeError("database_directory_permissions_invalid")
    db_file = Path(db_path)
    if db_file.is_symlink():
        raise RuntimeError("database_file_permissions_invalid")
    if db_file.exists():
        db_info = db_file.stat()
        if not stat.S_ISREG(db_info.st_mode) or db_info.st_uid != 0 or db_info.st_mode & 0o077:
            raise RuntimeError("database_file_permissions_invalid")


class AgentHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False
    request_queue_size = 16
    max_connections = 16

    def __init__(self, server_address: tuple[str, int], handler_class: type[BaseHTTPRequestHandler]):
        self._connection_slots = threading.BoundedSemaphore(self.max_connections)
        super().__init__(server_address, handler_class)

    def process_request(self, request: Any, client_address: Any) -> None:
        if not self._connection_slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except Exception:
            self._connection_slots.release()
            raise

    def process_request_thread(self, request: Any, client_address: Any) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._connection_slots.release()

    def handle_error(self, request: Any, client_address: Any) -> None:
        # Missing/invalid client certificates are routine unauthenticated
        # connection failures; avoid dumping noisy TLS tracebacks to the journal.
        _, error, _ = sys.exc_info()
        if isinstance(error, ssl.SSLError):
            return
        super().handle_error(request, client_address)


class AgentHandler(BaseHTTPRequestHandler):
    server_version = "HIS-Agent"
    sys_version = ""

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(10)

    def log_message(self, fmt: str, *args: Any) -> None:
        # Never log request bodies, query strings, client addresses, or headers.
        sys.stderr.write("his-agent: " + (fmt % args).split(" ")[0] + "\n")

    def _send(self, status: int, payload: dict[str, Any], retry_after: int | None = None) -> None:
        raw = _json_bytes(payload)
        self.send_response(status)
        if retry_after is not None:
            self.send_header("Retry-After", str(retry_after))
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(raw)

    def _authorized_client(self) -> bool:
        try:
            certificate = self.connection.getpeercert()
        except (AttributeError, ssl.SSLError):
            return False
        allowed = self.server.allowed_client_cns
        if callable(allowed):
            allowed = allowed()
        if not client_identity_allowed(certificate, set(allowed)):
            return False
        # Keyed by CN: only allowlisted clients ever get a bucket.
        self._client_key = ",".join(sorted(_client_common_names(certificate)))
        return True

    def _path(self) -> str:
        parsed = urlsplit(self.path)
        if parsed.query or parsed.fragment:
            raise ValueError("query_not_allowed")
        return parsed.path

    def _read_body(self) -> bytes:
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) != 1 or not lengths[0].isascii() or not lengths[0].isdigit():
            raise ValueError("content_length_invalid")
        if self.headers.get("Transfer-Encoding") is not None:
            raise ValueError("transfer_encoding_not_supported")
        size = int(lengths[0])
        if size < 1 or size > MAX_REQUEST_BYTES:
            raise ValueError("request_size_invalid")
        body = self.rfile.read(size)
        if len(body) != size:
            raise ValueError("request_body_incomplete")
        return body

    def _authorize(self) -> bool:
        if not self._authorized_client():
            self._send(403, {"error": "client_certificate_not_allowed"})
            return False
        limiter = getattr(self.server, "rate_limiter", None)
        if limiter is not None and not limiter.allow(self._client_key):
            self._send(429, {"error": "rate_limited"}, retry_after=5)
            return False
        return True

    def do_GET(self) -> None:
        if not self._authorize():
            return
        try:
            path = self._path()
        except ValueError as exc:
            self._send(400, {"error": str(exc)})
            return
        if path == "/health":
            self._send(200, {"status": "ok", "protocolVersion": 1})
            return
        if path == "/capabilities":
            self._send(200, CAPABILITIES)
            return
        match = re.fullmatch(r"/jobs/([0-9a-fA-F-]{36})", path)
        if match:
            try:
                job_id = str(uuid.UUID(match.group(1)))
            except ValueError:
                self._send(404, {"error": "job_not_found"})
                return
            try:
                job = self.server.store.get(job_id)
            except sqlite3.Error:
                self._send(503, {"error": "storage_unavailable"})
                return
            if job is None:
                self._send(404, {"error": "job_not_found"})
            else:
                self._send(200, job)
            return
        self._send(404, {"error": "not_found"})

    def do_POST(self) -> None:
        if not self._authorize():
            return
        try:
            path = self._path()
        except ValueError as exc:
            self._send(400, {"error": str(exc)})
            return
        if path != "/jobs":
            self._send(404, {"error": "not_found"})
            return
        content_types = self.headers.get_all("Content-Type", [])
        if len(content_types) != 1 or content_types[0].split(";", 1)[0].strip().lower() != "application/json":
            self._send(415, {"error": "content_type_unsupported"})
            return
        try:
            raw = self._read_body()
            request, digest = parse_remote_request(raw)
            job, created = self.server.store.enqueue(request, digest, to_dispatch_payload(request))
        except ProtocolError as exc:
            self._send(400, {"error": str(exc)})
            return
        except sqlite3.Error:
            self._send(503, {"error": "storage_unavailable"})
            return
        except (ValueError, OSError) as exc:
            code = str(exc) if str(exc).isidentifier() else "request_invalid"
            status = 409 if code in {"request_id_reused", "queue_full"} else 400
            self._send(status, {"error": code})
            return
        self._send(202 if created else 200, job)


class JobWorker(threading.Thread):
    def __init__(self, store: JobStore, dispatch_fn: Callable[[bytes], dict[str, Any]], index: int = 0):
        super().__init__(name="his-agent-job-worker-%d" % index, daemon=True)
        self.store = store
        self.dispatch_fn = dispatch_fn
        self.stopping = threading.Event()

    def run(self) -> None:
        while not self.stopping.is_set():
            try:
                job = self.store.claim_next()
            except sqlite3.Error:
                self.stopping.wait(1)
                continue
            if job is None:
                self.stopping.wait(0.25)
                continue
            try:
                result = self.dispatch_fn(job["dispatch_payload"].encode("utf-8"))
            except Exception:
                # Do not persist exception text, paths, command output, or secrets.
                self._complete_with_retry(job["job_id"], error="status_probe_failed")
            else:
                self._complete_with_retry(job["job_id"], result=result)

    def _complete_with_retry(self, job_id: str, **outcome: Any) -> None:
        """Retry a few times; a job that still cannot be completed is requeued
        by JobStore.claim_next once it has been 'running' for too long."""
        for _ in range(3):
            try:
                self.store.complete(job_id, **outcome)
                return
            except sqlite3.Error:
                if self.stopping.wait(1):
                    return

    def stop(self) -> None:
        self.stopping.set()


def serve() -> int:
    bind = os.environ.get("HIS_AGENT_BIND", "127.0.0.1")
    port_text = os.environ.get("HIS_AGENT_PORT", "9443")
    allowed = {
        item.strip()
        for item in os.environ.get("HIS_ALLOWED_CLIENT_CN", "").split(",")
        if item.strip()
    }
    cn_file = os.environ.get("HIS_ALLOWED_CLIENT_CN_FILE", "").strip() or None
    clients = AllowedClients(allowed, cn_file)
    if not clients() or any(len(item) > 128 for item in allowed):
        raise RuntimeError("allowed_client_cn_required")
    try:
        worker_count = int(os.environ.get("HIS_AGENT_WORKERS", "3"))
        rate_limit = int(os.environ.get("HIS_AGENT_RATE_LIMIT_PER_MINUTE", "120"))
    except ValueError as exc:
        raise RuntimeError("configuration_invalid") from exc
    if not 1 <= worker_count <= 8:
        raise RuntimeError("workers_invalid")
    if not 0 <= rate_limit <= 6000:
        raise RuntimeError("rate_limit_invalid")
    try:
        port = int(port_text)
    except ValueError as exc:
        raise RuntimeError("port_invalid") from exc
    if not 1 <= port <= 65535:
        raise RuntimeError("port_invalid")

    db_path = os.environ.get("HIS_AGENT_DB", DEFAULT_DB)
    cert = os.environ.get("HIS_AGENT_CERT", DEFAULT_CERT)
    key = os.environ.get("HIS_AGENT_KEY", DEFAULT_KEY)
    ca = os.environ.get("HIS_AGENT_CLIENT_CA", DEFAULT_CA)
    validate_runtime_paths(db_path, cert, key, ca)
    os.umask(0o077)
    context = build_tls_context(ca, cert, key)

    from dispatch import dispatch
    store = JobStore(db_path)
    os.chmod(db_path, 0o600)
    workers = [JobWorker(store, dispatch, index) for index in range(worker_count)]
    server = AgentHTTPServer((bind, port), AgentHandler)
    server.allowed_client_cns = clients
    server.rate_limiter = RateLimiter(rate_limit) if rate_limit else None
    server.store = store
    server.socket = context.wrap_socket(server.socket, server_side=True, do_handshake_on_connect=False)
    for worker in workers:
        worker.start()
    try:
        server.serve_forever(poll_interval=0.25)
    finally:
        server.shutdown()
        server.server_close()
        for worker in workers:
            worker.stop()
        for worker in workers:
            worker.join(timeout=5)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(serve())
    except (OSError, RuntimeError, ssl.SSLError) as exc:
        sys.stderr.write("his-agent: startup_failed:" + (str(exc) if str(exc).isidentifier() else "configuration_invalid") + "\n")
        raise SystemExit(1)
