import json
import sys
import tempfile
import threading
import time
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from job_store import JobStore, JobStoreError
from protocol import parse_remote_request
from server import AgentHandler, AllowedClients, JobWorker, RateLimiter, _client_common_names, build_tls_context


def request_body(**overrides):
    value = {
        "protocolVersion": 1,
        "requestId": str(uuid.uuid4()),
        "issuedAt": datetime.now(timezone.utc).isoformat(),
        "serviceId": "swag",
        "operation": "status",
    }
    value.update(overrides)
    return json.dumps(value, separators=(",", ":")).encode()


def request_parts(raw):
    request, digest = parse_remote_request(raw)
    payload = json.dumps({
        "schemaVersion": 1,
        "requestId": request["requestId"],
        "serviceId": request["serviceId"],
        "operation": request["operation"],
    }, separators=(",", ":"), sort_keys=True).encode()
    return request, digest, payload


class JobStoreTests(unittest.TestCase):
    def test_enqueue_returns_queued_job_and_duplicate_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory) / "jobs.sqlite3")
            parts = request_parts(request_body())
            first, created = store.enqueue(*parts)
            second, created_again = store.enqueue(*parts)
            self.assertTrue(created)
            self.assertFalse(created_again)
            self.assertEqual(first["jobId"], second["jobId"])
            self.assertEqual(second["status"], "queued")

    def test_rejects_reused_request_id_with_different_body(self):
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory) / "jobs.sqlite3")
            raw = request_body()
            parts = request_parts(raw)
            store.enqueue(*parts)
            changed = json.loads(raw)
            changed["serviceId"] = "ai"
            other = json.dumps(changed, separators=(",", ":")).encode()
            with self.assertRaisesRegex(JobStoreError, "request_id_reused"):
                store.enqueue(*request_parts(other))

    def test_claim_complete_and_get_job(self):
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory) / "jobs.sqlite3")
            parts = request_parts(request_body())
            job, _ = store.enqueue(*parts)
            claimed = store.claim_next()
            self.assertEqual(claimed["job_id"], job["jobId"])
            store.complete(job["jobId"], result={"state": "running"})
            result = store.get(job["jobId"])
            self.assertEqual(result["status"], "succeeded")
            self.assertEqual(result["result"]["state"], "running")

    def test_failure_does_not_expose_exception_details(self):
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory) / "jobs.sqlite3")
            job, _ = store.enqueue(*request_parts(request_body()))
            store.claim_next()
            store.complete(job["jobId"], error="secret /path/token")
            result = store.get(job["jobId"])
            self.assertEqual(result["error"], "status_probe_failed")
            self.assertNotIn("secret", json.dumps(result))

    def test_recovers_running_jobs_after_restart(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "jobs.sqlite3"
            store = JobStore(path)
            job, _ = store.enqueue(*request_parts(request_body()))
            store.claim_next()
            restarted = JobStore(path)
            self.assertEqual(restarted.get(job["jobId"])["status"], "queued")


class WorkerTests(unittest.TestCase):
    def test_worker_processes_queued_status_job(self):
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory) / "jobs.sqlite3")
            job, _ = store.enqueue(*request_parts(request_body()))
            worker = JobWorker(store, lambda raw: {"echo": json.loads(raw)["operation"]})
            worker.start()
            try:
                deadline = time.monotonic() + 2
                while time.monotonic() < deadline:
                    current = store.get(job["jobId"])
                    if current["status"] in {"succeeded", "failed"}:
                        break
                    time.sleep(0.02)
                self.assertEqual(store.get(job["jobId"])["status"], "succeeded")
            finally:
                worker.stop()
                worker.join(timeout=2)


class AllowedClientsTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "allowed-clients"

    def clients(self, **kwargs):
        import os
        return AllowedClients(set(), str(self.path), required_uid=os.geteuid(), **kwargs)

    def write(self, text, mode=0o600):
        self.path.write_text(text, encoding="utf-8")
        self.path.chmod(mode)

    def test_static_set_is_used_without_a_file(self):
        self.assertEqual(AllowedClients({"a", "b"})(), frozenset({"a", "b"}))

    def test_file_changes_apply_without_restart_and_revoke_clients(self):
        clients = self.clients()
        self.write("# production\nproxui-prod, proxui-dev\n")
        self.assertEqual(clients(), frozenset({"proxui-prod", "proxui-dev"}))
        self.write("proxui-prod\n")
        self.assertEqual(clients(), frozenset({"proxui-prod"}))

    def test_bad_tokens_are_ignored(self):
        self.write("ok-name\n../evil\n\"quoted\"\n")
        self.assertEqual(self.clients()(), frozenset({"ok-name"}))

    def test_missing_file_denies_everyone(self):
        self.assertEqual(self.clients()(), frozenset())

    def test_group_or_world_writable_file_denies_everyone(self):
        self.write("proxui-prod\n", mode=0o666)
        self.assertEqual(self.clients()(), frozenset())

    def test_wrong_owner_denies_everyone(self):
        self.write("proxui-prod\n")
        import os
        self.assertEqual(AllowedClients(set(), str(self.path), required_uid=os.geteuid() + 1)(), frozenset())

    def test_symlink_is_refused(self):
        target = Path(self.directory.name) / "real"
        target.write_text("proxui-prod\n", encoding="utf-8")
        target.chmod(0o600)
        self.path.symlink_to(target)
        self.assertEqual(self.clients()(), frozenset())


class RateLimiterTests(unittest.TestCase):
    def test_burst_then_refill(self):
        now = [0.0]
        limiter = RateLimiter(60, clock=lambda: now[0])
        self.assertTrue(all(limiter.allow("c") for _ in range(60)))
        self.assertFalse(limiter.allow("c"))
        now[0] += 2.0
        self.assertTrue(limiter.allow("c"))
        self.assertTrue(limiter.allow("c"))
        self.assertFalse(limiter.allow("c"))

    def test_clients_have_separate_buckets(self):
        limiter = RateLimiter(1, clock=lambda: 0.0)
        self.assertTrue(limiter.allow("a"))
        self.assertFalse(limiter.allow("a"))
        self.assertTrue(limiter.allow("b"))


class TLSHelpersTests(unittest.TestCase):
    def test_client_common_name_extraction(self):
        cert = {"subject": ((("commonName", "proxui-production"),),)}
        self.assertEqual(_client_common_names(cert), {"proxui-production"})

    def test_client_identity_requires_matching_uri_san(self):
        from server import client_identity_allowed
        subject = ((("commonName", "proxui-production"),),)
        good = {"subject": subject, "subjectAltName": (("URI", "urn:proxui:instance:proxui-production"),)}
        other = {"subject": subject, "subjectAltName": (("URI", "urn:proxui:instance:someone-else"),)}
        none = {"subject": subject}
        allowed = {"proxui-production"}
        self.assertTrue(client_identity_allowed(good, allowed))
        self.assertFalse(client_identity_allowed(other, allowed))
        self.assertFalse(client_identity_allowed(none, allowed))
        self.assertFalse(client_identity_allowed(good, {"another-cn"}))

    def test_tls_context_requires_client_cert_and_tls12(self):
        with tempfile.TemporaryDirectory() as directory:
            ca = Path(directory) / "ca.pem"
            cert = Path(directory) / "server.pem"
            key = Path(directory) / "server.key"
            # Valid PEM fixtures are generated with OpenSSL in CI test setup is
            # intentionally avoided here; assert configuration through a patch.
            with patch("server.ssl.SSLContext") as context_factory:
                context = context_factory.return_value
                build_tls_context(str(ca), str(cert), str(key))
                self.assertEqual(context.verify_mode, server_ssl_cert_required())
                self.assertEqual(context.minimum_version, server_tls12())
                context.load_verify_locations.assert_called_once_with(cafile=str(ca))
                context.load_cert_chain.assert_called_once_with(certfile=str(cert), keyfile=str(key))


def server_ssl_cert_required():
    import ssl
    return ssl.CERT_REQUIRED


def server_tls12():
    import ssl
    return ssl.TLSVersion.TLSv1_2


if __name__ == "__main__":
    unittest.main()
