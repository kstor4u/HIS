import http.client
import json
import ssl
import subprocess
import sys
import tempfile
import threading
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from server import AgentHandler, AgentHTTPServer, AllowedClients, RateLimiter, build_tls_context


class FakeStore:
    def __init__(self):
        self.jobs = {}
        self.last_enqueue = None

    def enqueue(self, request, digest, dispatch_payload):
        self.last_enqueue = (request, digest, dispatch_payload)
        job_id = str(uuid.uuid4())
        job = {
            "jobId": job_id,
            "requestId": request["requestId"],
            "serviceId": request["serviceId"],
            "operation": request["operation"],
            "status": "queued",
            "createdAt": datetime.now(timezone.utc).isoformat(),
            "updatedAt": datetime.now(timezone.utc).isoformat(),
        }
        self.jobs[job_id] = job
        return job, True

    def get(self, job_id):
        return self.jobs.get(job_id)


class MTLSAgentIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp_dir = tempfile.TemporaryDirectory()
        cls.directory = Path(cls.temp_dir.name)
        cls._create_certificates()
        cls.server_context = build_tls_context(
            str(cls.directory / "ca.crt"),
            str(cls.directory / "server.crt"),
            str(cls.directory / "server.key"),
        )
        cls.client_context = cls._client_context("client")
        cls.unauthorized_context = cls._client_context("unauthorized")
        cls.nosan_context = cls._client_context("nosan")

    @classmethod
    def tearDownClass(cls):
        cls.temp_dir.cleanup()

    @classmethod
    def _run_openssl(cls, *args):
        subprocess.run(
            ["openssl", *args],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    @classmethod
    def _create_certificates(cls):
        ca_key = cls.directory / "ca.key"
        ca_cert = cls.directory / "ca.crt"
        cls._run_openssl(
            "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(ca_key), "-out", str(ca_cert), "-days", "2",
            "-subj", "/CN=HIS Agent Integration Test CA",
            "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
            "-addext", "keyUsage=critical,keyCertSign,cRLSign",
        )

        server_key = cls.directory / "server.key"
        server_csr = cls.directory / "server.csr"
        server_cert = cls.directory / "server.crt"
        cls._run_openssl(
            "req", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(server_key), "-out", str(server_csr),
            "-subj", "/CN=his-agent-test",
        )
        server_ext = cls.directory / "server.ext"
        server_ext.write_text(
            "basicConstraints=critical,CA:FALSE\n"
            "keyUsage=critical,digitalSignature,keyEncipherment\n"
            "extendedKeyUsage=serverAuth\n"
            "subjectAltName=IP:127.0.0.1\n",
            encoding="utf-8",
        )
        cls._run_openssl(
            "x509", "-req", "-in", str(server_csr), "-CA", str(ca_cert),
            "-CAkey", str(ca_key), "-CAcreateserial", "-out", str(server_cert),
            "-days", "2", "-sha256", "-extfile", str(server_ext),
        )

        for cn, stem, san in (
            ("proxui-test", "client", "subjectAltName=URI:urn:proxui:instance:proxui-test\n"),
            ("not-allowlisted", "unauthorized", "subjectAltName=URI:urn:proxui:instance:not-allowlisted\n"),
            # Same CN as the allowlisted client but no URI SAN: must be refused.
            ("proxui-test", "nosan", ""),
        ):
            key = cls.directory / (stem + ".key")
            csr = cls.directory / (stem + ".csr")
            cert = cls.directory / (stem + ".crt")
            ext = cls.directory / (stem + ".ext")
            cls._run_openssl(
                "req", "-newkey", "rsa:2048", "-nodes",
                "-keyout", str(key), "-out", str(csr),
                "-subj", "/CN=" + cn,
            )
            ext.write_text(
                "basicConstraints=critical,CA:FALSE\n"
                "keyUsage=critical,digitalSignature,keyEncipherment\n"
                "extendedKeyUsage=clientAuth\n" + san,
                encoding="utf-8",
            )
            cls._run_openssl(
                "x509", "-req", "-in", str(csr), "-CA", str(ca_cert),
                "-CAkey", str(ca_key), "-CAcreateserial", "-out", str(cert),
                "-days", "2", "-sha256", "-extfile", str(ext),
            )

    @classmethod
    def _client_context(cls, stem):
        context = ssl.create_default_context(
            ssl.Purpose.SERVER_AUTH,
            cafile=str(cls.directory / "ca.crt"),
        )
        context.load_cert_chain(
            certfile=str(cls.directory / (stem + ".crt")),
            keyfile=str(cls.directory / (stem + ".key")),
        )
        return context

    def setUp(self):
        self.store = FakeStore()
        self.httpd = AgentHTTPServer(("127.0.0.1", 0), AgentHandler)
        self.httpd.allowed_client_cns = {"proxui-test"}
        self.httpd.store = self.store
        self.httpd.socket = self.server_context.wrap_socket(
            self.httpd.socket,
            server_side=True,
            do_handshake_on_connect=False,
        )
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.httpd.server_address[1]

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=2)

    def request(self, method, path, *, context=None, body=None, headers=None):
        connection = http.client.HTTPSConnection(
            "127.0.0.1",
            self.port,
            context=context or self.client_context,
            timeout=3,
        )
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            raw = response.read()
            return response.status, json.loads(raw.decode("utf-8")) if raw else None
        finally:
            connection.close()

    def test_health_and_capabilities_require_allowlisted_mtls_client(self):
        status, health = self.request("GET", "/health")
        self.assertEqual(status, 200)
        self.assertEqual(health, {"status": "ok", "protocolVersion": 1})

        status, capabilities = self.request("GET", "/capabilities")
        self.assertEqual(status, 200)
        self.assertEqual(capabilities["protocolVersion"], 1)
        self.assertEqual(capabilities["operations"], ["status"])
        self.assertEqual(len(capabilities["services"]), 13)

    def test_rejects_valid_ca_client_with_unallowlisted_common_name(self):
        status, payload = self.request(
            "GET",
            "/health",
            context=self.unauthorized_context,
        )
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"], "client_certificate_not_allowed")

    def test_rejects_allowlisted_common_name_without_matching_uri_san(self):
        status, payload = self.request("GET", "/health", context=self.nosan_context)
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"], "client_certificate_not_allowed")

    def test_rate_limit_answers_429_with_retry_after(self):
        self.httpd.rate_limiter = RateLimiter(2, clock=lambda: 0.0)
        self.assertEqual(self.request("GET", "/health")[0], 200)
        self.assertEqual(self.request("GET", "/health")[0], 200)
        status, payload = self.request("GET", "/health")
        self.assertEqual(status, 429)
        self.assertEqual(payload["error"], "rate_limited")

    def test_revoking_a_cn_in_the_allowlist_file_takes_effect_immediately(self):
        import os
        allow_file = self.directory / "allowed-clients"
        allow_file.write_text("proxui-test\n", encoding="utf-8")
        allow_file.chmod(0o600)
        self.httpd.allowed_client_cns = AllowedClients(set(), str(allow_file), required_uid=os.geteuid())
        self.assertEqual(self.request("GET", "/health")[0], 200)
        allow_file.write_text("someone-else\n", encoding="utf-8")
        status, payload = self.request("GET", "/health")
        self.assertEqual(status, 403)
        self.assertEqual(payload["error"], "client_certificate_not_allowed")

    def test_requires_a_client_certificate_during_tls_handshake(self):
        context = ssl.create_default_context(
            ssl.Purpose.SERVER_AUTH,
            cafile=str(self.directory / "ca.crt"),
        )
        connection = http.client.HTTPSConnection(
            "127.0.0.1", self.port, context=context, timeout=3
        )
        try:
            with self.assertRaises((ssl.SSLError, OSError, http.client.HTTPException)):
                connection.request("GET", "/health")
                connection.getresponse()
        finally:
            connection.close()

    def test_submits_and_polls_a_read_only_status_job(self):
        request_id = str(uuid.uuid4())
        payload = json.dumps({
            "protocolVersion": 1,
            "requestId": request_id,
            "issuedAt": datetime.now(timezone.utc).isoformat(),
            "serviceId": "swag",
            "operation": "status",
        }, separators=(",", ":"))
        status, job = self.request(
            "POST",
            "/jobs",
            body=payload,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 202)
        self.assertEqual(job["status"], "queued")
        self.assertEqual(job["requestId"], request_id)
        self.assertEqual(self.store.last_enqueue[0]["serviceId"], "swag")
        self.assertIn(b'"operation":"status"', self.store.last_enqueue[2])

        status, fetched = self.request("GET", "/jobs/" + job["jobId"])
        self.assertEqual(status, 200)
        self.assertEqual(fetched["jobId"], job["jobId"])

    def test_rejects_non_json_and_query_string_requests(self):
        status, payload = self.request(
            "POST",
            "/jobs",
            body="{}",
            headers={"Content-Type": "text/plain"},
        )
        self.assertEqual(status, 415)
        self.assertEqual(payload["error"], "content_type_unsupported")

        status, payload = self.request("GET", "/health?debug=1")
        self.assertEqual(status, 400)
        self.assertEqual(payload["error"], "query_not_allowed")

    def test_rejects_install_operation_even_with_valid_mtls(self):
        payload = json.dumps({
            "protocolVersion": 1,
            "requestId": str(uuid.uuid4()),
            "issuedAt": datetime.now(timezone.utc).isoformat(),
            "serviceId": "swag",
            "operation": "install",
        }, separators=(",", ":"))
        status, response = self.request(
            "POST",
            "/jobs",
            body=payload,
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)
        self.assertEqual(response["error"], "operation_not_allowed")


if __name__ == "__main__":
    unittest.main()
