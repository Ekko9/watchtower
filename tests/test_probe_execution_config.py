import json
import os
import shutil
import ssl
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

import yaml

from watchtower.monitor import probe
from watchtower.probe import check_case


class TestProbeExecutionConfig(unittest.TestCase):
    def test_step_variables_and_global_headers_reach_requests(self):
        received = []

        class Endpoint(BaseHTTPRequestHandler):
            def do_GET(self):
                query = parse_qs(urlsplit(self.path).query)
                received.append(
                    {
                        "header": self.headers.get("X-Fixture"),
                        "value": query.get("value", [None])[0],
                    }
                )
                body = json.dumps(received[-1]).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *_):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yaml = f"""config:
  name: execution-config
  base_url: http://127.0.0.1:{server.server_port}
  headers:
    X-Fixture: from-config
teststeps:
  - name: config header and step variable
    variables:
      local_value: from-step
    request:
      method: GET
      url: /
      params:
        value: $local_value
    validate:
      - eq: [body.header, from-config]
      - eq: [body.value, from-step]
  - name: request header overrides config case-insensitively
    request:
      method: GET
      url: /
      headers:
        x-fixture: from-request
    validate:
      - eq: [body.header, from-request]
"""
                result = probe({"engine": "httprunner", "testYaml": yaml})
                assert result["status"] == "正常", result
                assert received == [
                    {"header": "from-config", "value": "from-step"},
                    {"header": "from-request", "value": None},
                ]
            finally:
                server.shutdown()
                thread.join()

    def test_verify_must_be_boolean_at_config_and_request_scope(self):
        base = """config:
  name: tls-config
  base_url: https://example.invalid
teststeps:
  - name: request
    request:
      method: GET
      url: /
    validate:
      - eq: [status_code, 200]
"""
        check_case(base)
        with self.assertRaisesRegex(ValueError, "config.verify"):
            check_case(base.replace("  base_url:", "  verify: 'false'\n  base_url:"))
        with self.assertRaisesRegex(ValueError, "request.verify"):
            check_case(base.replace("      url: /", "      url: /\n      verify: 'false'"))

    def test_tls_defaults_and_request_override_with_self_signed_endpoint(self):
        openssl = os.environ.get("TEST_PROBE_OPENSSL") or shutil.which("openssl")
        if not openssl:
            self.skipTest("OpenSSL is needed to create an ephemeral HTTPS fixture")

        class Endpoint(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *_):
                pass

        with tempfile.TemporaryDirectory() as tmp, ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
            cert, key = Path(tmp) / "cert.pem", Path(tmp) / "key.pem"
            subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                            "-days", "1", "-subj", "/CN=localhost", "-keyout", str(key),
                            "-out", str(cert)], check=True, capture_output=True)
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(cert, key)
            server.socket = context.wrap_socket(server.socket, server_side=True)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                for common, local, success in [
                    ({}, {}, False),
                    ({"verify": False}, {}, True),
                    ({"verify": True}, {"verify": False}, True),
                    ({"verify": False}, {"verify": True}, False),
                ]:
                    with self.subTest(config=common, request=local):
                        request = {"url": f"https://127.0.0.1:{server.server_port}/", "method": "GET",
                                   "timeout": 4, **local}
                        case = {"config": {"name": "tls", **common}, "teststeps": [
                            {"name": "check", "request": request, "validate": [{"eq": ["status_code", 200]}]}
                        ]}
                        result = probe({"engine": "httprunner", "testYaml": yaml.safe_dump(case)})
                        self.assertEqual(result["status"], "正常" if success else "异常", result)
                        if not success:
                            self.assertIn("TLS", result["error"])
            finally:
                server.shutdown()
                thread.join()
