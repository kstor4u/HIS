import os
import subprocess
import tempfile
import unittest
from pathlib import Path


class CertificateIssuerTests(unittest.TestCase):
    def setUp(self):
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root = Path(self.temp_dir.name)
        self.ca_key = self.root / "ca.key"
        self.ca_cert = self.root / "ca.crt"
        self.output = self.root / "issued"
        self.script = Path(__file__).resolve().parents[1] / "certificates" / "issue.sh"

        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", str(self.ca_key), "-out", str(self.ca_cert),
                "-days", "2", "-subj", "/CN=HIS Certificate Issuer Test CA",
                "-addext", "basicConstraints=critical,CA:TRUE,pathlen:0",
                "-addext", "keyUsage=critical,keyCertSign,cRLSign",
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self.ca_key.chmod(0o600)

    def tearDown(self):
        self.temp_dir.cleanup()

    def issue(self, server_ip="10.20.30.40", client_cn="proxui-ci", output=None):
        target = output or self.output
        return subprocess.run(
            [
                "bash", str(self.script),
                "--ca-cert", str(self.ca_cert),
                "--ca-key", str(self.ca_key),
                "--server-ip", server_ip,
                "--client-cn", client_cn,
                "--out-dir", str(target),
            ],
            check=False,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def test_issues_separate_verified_host_and_client_bundles(self):
        result = self.issue()
        self.assertEqual(result.returncode, 0, result.stderr)

        host = self.output / "proxmox-host"
        client = self.output / "proxui-ct"
        self.assertTrue((host / "server.crt").is_file())
        self.assertTrue((host / "server.key").is_file())
        self.assertTrue((host / "client-ca.crt").is_file())
        self.assertTrue((client / "ca.crt").is_file())
        self.assertTrue((client / "client.crt").is_file())
        self.assertTrue((client / "client.key").is_file())
        self.assertFalse(any(self.output.rglob("ca.key")))

        self.assertEqual((host / "server.key").stat().st_mode & 0o777, 0o600)
        self.assertEqual((client / "client.key").stat().st_mode & 0o777, 0o600)
        self.assertEqual((host / "server.crt").stat().st_mode & 0o777, 0o644)
        self.assertEqual((client / "client.crt").stat().st_mode & 0o777, 0o644)

        subprocess.run(
            [
                "openssl", "verify", "-CAfile", str(self.ca_cert),
                "-purpose", "sslserver", "-verify_ip", "10.20.30.40",
                str(host / "server.crt"),
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        subprocess.run(
            [
                "openssl", "verify", "-CAfile", str(self.ca_cert),
                "-purpose", "sslclient", str(client / "client.crt"),
            ],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        subject = subprocess.run(
            ["openssl", "x509", "-in", str(client / "client.crt"), "-noout", "-subject"],
            check=True, capture_output=True, text=True,
        ).stdout
        san = subprocess.run(
            ["openssl", "x509", "-in", str(host / "server.crt"), "-noout", "-ext", "subjectAltName"],
            check=True, capture_output=True, text=True,
        ).stdout
        self.assertIn("CN=proxui-ci", subject.replace(" ", ""))
        self.assertIn("IPAddress:10.20.30.40", san.replace(" ", ""))

    def test_rejects_public_ip_and_unsafe_client_cn(self):
        public_result = self.issue(server_ip="8.8.8.8", output=self.root / "public")
        self.assertNotEqual(public_result.returncode, 0)
        self.assertFalse((self.root / "public").exists())

        cn_result = self.issue(client_cn="proxui/production", output=self.root / "bad-cn")
        self.assertNotEqual(cn_result.returncode, 0)
        self.assertFalse((self.root / "bad-cn").exists())

    def test_refuses_to_overwrite_an_existing_output_directory(self):
        self.output.mkdir(mode=0o700)
        result = self.issue()
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("already exists", result.stderr)


if __name__ == "__main__":
    unittest.main()
