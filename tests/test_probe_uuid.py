import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from uuid import UUID

from watchtower.monitor import probe
from watchtower.probe import check_case


CASE = """config:
  name: 健康检查
  label:
    project_class: demo
  variables:
    session_id: ${get_uuid()}
    base_url: http://127.0.0.1:PORT
description: 测试会话变量
teststeps:
  - name: first
    request:
      method: GET
      url: $base_url/first
      headers:
        X-Request-ID: $session_id
    validate:
      - eq: [status_code, 200]
  - name: second
    request:
      method: GET
      url: $base_url/second
      headers:
        X-Request-ID: ${session_id}
    validate:
      - eq: [status_code, 200]
"""


class ProbeUuidTests(unittest.TestCase):
    def test_validation_keeps_template_and_blocks_other_calls(self):
        case = check_case(CASE)
        self.assertEqual(case["config"]["variables"]["session_id"], "${get_uuid()}")
        with self.assertRaises(ValueError):
            check_case(CASE.replace("get_uuid()", "get_uuid(1)"))
        check_case(CASE.replace("get_uuid()", "custom_function(1)"))

    def test_retry_and_exists_assertion(self):
        requests = []
        class Endpoint(BaseHTTPRequestHandler):
            def do_GET(self):
                requests.append(1)
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"token":"ok"}')
            def log_message(self, *args):
                pass
        with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yaml = f"""config:
  name: retry
  base_url: http://127.0.0.1:{server.server_port}
teststeps:
  - name: check
    retry: 2
    retry_interval: 0
    request:
      method: GET
      url: /
    validate:
      - exists: [body.token]
      - eq: [body.token, ok]
"""
                result = probe(dict(engine="httprunner", timeout=20000, testYaml=yaml))
                self.assertEqual(result["status"], "正常", result)
                self.assertEqual(len(requests), 1)
            finally:
                server.shutdown()
                thread.join()

    def test_default_request_timeout_ignores_legacy_deadline(self):
        class SlowEndpoint(BaseHTTPRequestHandler):
            def do_GET(self):
                time.sleep(0.45)
                self.send_response(200)
                self.end_headers()
            def log_message(self, *args):
                pass
        with ThreadingHTTPServer(("127.0.0.1", 0), SlowEndpoint) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yaml = f"""config:
  name: default-timeout
  base_url: http://127.0.0.1:{server.server_port}
teststeps:
  - name: slow
    request:
      method: GET
      url: /
    validate:
      - eq: [status_code, 200]
"""
                result = probe(dict(engine="httprunner", timeout=200, testYaml=yaml))
                self.assertEqual(result["status"], "正常", result)
            finally:
                server.shutdown()
                thread.join()

    def test_json_health_paths_and_step_timeouts(self):
        class Health(BaseHTTPRequestHandler):
            def do_GET(self):
                time.sleep(.27)
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                try:
                    self.wfile.write(b'{"status":"UP","components":{"db":{"status":"UP"},"ping":{"status":"DOWN"}}}')
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Health))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        yaml = f"""config:
  name: health
  base_url: http://127.0.0.1:{server.server_port}
teststeps:
  - name: read
    request: {{method: GET, url: /, timeout: 2}}
    extract:
      db_status: $.components.db.status
    validate:
      - eq: [$.status, UP]
      - eq: [$.components.db.status, UP]
      - eq: [$db_status, UP]
      - exists: [$.components.db]
      - not_exists: [$.missing]
      - eq: [body.status, UP]
  - name: second
    request: {{method: GET, url: /, timeout: 1}}
    validate:
      - eq: [status_code, 200]
"""
        def execute(case):
            return probe(dict(engine="httprunner", timeout=200, testYaml=case))
        success = execute(yaml)
        self.assertEqual(success["status"], "正常", success)
        failure = execute(yaml.replace("eq: [$.components.db.status", "eq: [$.components.ping.status"))
        self.assertEqual(failure["status"], "异常", failure)
        self.assertIn("DOWN", failure["testOutput"])
        self.assertIn("ping.status", failure["testOutput"])
        slow = execute(yaml.replace("timeout: 1", "timeout: 0.05"))
        self.assertEqual(slow["status"], "异常", slow)

    def test_text_body_contains_assertion(self):
        class Endpoint(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"test_by_huihao_monitor")
            def log_message(self, *args):
                pass
        with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                yaml = f"""config:
  name: text-body
  base_url: http://127.0.0.1:{server.server_port}
teststeps:
  - name: download
    request:
      method: GET
      url: /
    validate:
      - contains: [body, "test_by_huihao_monitor"]
"""
                result = probe(dict(engine="httprunner", timeout=10000, testYaml=yaml))
                self.assertEqual(result["status"], "正常", result)
            finally:
                server.shutdown()
                thread.join()

    def test_uuid_shared_across_steps_and_fresh_per_run(self):
        ids = []

        class Endpoint(BaseHTTPRequestHandler):
            def do_GET(self):
                ids.append(self.headers.get("X-Request-ID"))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                svc = dict(engine="httprunner", timeout=20000,
                           testYaml=CASE.replace("PORT", str(server.server_port)))
                for _ in range(2):
                    result = probe(svc)
                    self.assertEqual(result["status"], "正常", result)
            finally:
                server.shutdown()
                thread.join()
        self.assertEqual(len(ids), 4)
        self.assertEqual(ids[0], ids[1])
        self.assertEqual(ids[2], ids[3])
        self.assertNotEqual(ids[0], ids[2])
        self.assertTrue(all(UUID(v).version == 4 for v in ids))
