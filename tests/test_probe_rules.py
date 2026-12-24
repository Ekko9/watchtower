import os
import tempfile
import threading
import time
import unittest
from datetime import datetime, timezone, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch

from watchtower import alerting, monitor, notifications, probe_rules, schedule
from watchtower.db import initialize, transaction


class ProbeRuleTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, WATCH_DB_TYPE="sqlite", WATCH_PROMETHEUS_URL="", WATCH_SQLITE=tmp + "/db"))
        initialize()
        self.epoch = datetime(2026, 1, 1, tzinfo=timezone.utc)
        self.service = dict(id="app", name="测试业务", status="待探测", enabled=True,
                            engine="httprunner", channelIds=["legacy"])
        self.rule = dict(id="failure", name="业务异常", type="probe", enabled=True,
                         serviceId="*", severity="critical", threshold=2, channelIds=["rule"],
                         repeat_interval_minutes=1)
        with transaction() as db:
            db.put("service", self.service)
            db.put("settings", {"id": "prometheus", "enabled": False})
            db.put("rule", self.rule)
            for channel_id in ("rule", "sub", "legacy"):
                db.put("channel", dict(id=channel_id, name=channel_id, enabled=True))
            db.put("subscription", dict(id="sub", ruleId="failure", enabled=True, channelIds=["sub", "rule"]))
        self.sent = self.enterContext(patch.object(notifications, "send", return_value=dict(ok=True, message="ok")))

    def tick(self, second, failed=True, key="app", actor="tester"):
        result = dict(status="异常" if failed else "正常", latency=75,
                      lastProbe=schedule.utcstamp(self.epoch + timedelta(seconds=second)))
        if failed:
            result.update(failedStep="第 2 步 · 数据", error="断言失败", testOutput="第 2 步 · 数据 · 断言失败")
        with patch.object(monitor, "probe", return_value=result):
            monitor.run_service(key, actor)
        with transaction() as db:
            return next((a for a in db.items("alert") if a.get("serviceId") == key), None)

    def test_probe_runs_route_to_rules_and_subscriptions_with_no_prometheus(self):
        self.assertEqual(self.tick(0, actor=None)["status"], "pending")
        self.assertIsNone(self.tick(1, failed=False))
        self.assertEqual(self.tick(2)["value"], 1)
        self.sent.assert_not_called()
        alert = self.tick(3)
        self.assertEqual(alert["status"], "firing")
        self.assertEqual(alert["failedStep"], "第 2 步 · 数据")
        self.assertEqual([c.args[0]["id"] for c in self.sent.call_args_list], ["rule", "sub"])
        data = self.sent.call_args.args[1]
        self.assertEqual((data["step"], data["reason"], data["value"], data["latency"]),
                         ("第 2 步 · 数据", "断言失败", 2, 75))
        self.tick(62)
        self.assertEqual(self.sent.call_count, 2)
        alert = self.tick(63)
        self.assertEqual(self.sent.call_args.args[1]["action"], "重复提醒")
        self.assertEqual(self.sent.call_count, 4)
        with transaction() as db:
            db.put("alert", dict(alert, status="acknowledged", acknowledgedBy="tester"))
            self.assertIn("第 2 步", db.execute("SELECT detail FROM probe_runs ORDER BY id DESC LIMIT 1")[0]["detail"])
        self.assertEqual(self.tick(124)["status"], "acknowledged")
        self.assertEqual(self.sent.call_count, 4)
        self.assertEqual(self.tick(125, False)["status"], "resolved")
        self.tick(126, False)
        self.assertEqual(self.sent.call_count, 6)
        recovery = self.sent.call_args.args[1]
        self.assertEqual(recovery["action"], "恢复")
        self.assertEqual(recovery["reason"], "断言失败")
        with transaction() as db:
            self.assertNotIn("failedStep", db.get("service", "app"))
        self.assertEqual(self.tick(127)["value"], 1)

    def test_wildcard_counters_are_per_case_and_reset_independently(self):
        with transaction() as db:
            db.put("service", dict(self.service, id="other"))
        self.assertEqual(self.tick(0)["value"], 1)
        self.assertEqual(self.tick(1, key="other")["value"], 1)
        self.sent.assert_not_called()
        self.tick(2)
        with transaction() as db:
            probe_rules.reset_service(db, "app")
            self.assertEqual([x["serviceId"] for x in db.items("alert")], ["other"])

    def test_disabled_or_unrelated_rule_keeps_original_route(self):
        with transaction() as db:
            db.put("rule", dict(self.rule, serviceId="other"))
            db.put("rule", dict(self.rule, id="disabled", enabled=False))
        self.assertIsNone(self.tick(0))
        self.tick(1)
        self.tick(2, False)
        self.assertEqual([c.args[0]["id"] for c in self.sent.call_args_list], ["legacy", "legacy"])

    def test_log_only_and_promql_separation(self):
        with transaction() as db:
            db.put("rule", dict(self.rule, channelIds=[], threshold=1, serviceId="app"))
        with patch.object(alerting, "query") as query:
            alerting.evaluate(self.rule, {"enabled": True})
            query.assert_not_called()
        self.assertEqual(self.tick(3)["status"], "firing")
        self.sent.assert_not_called()

    def test_rule_validation(self):
        with transaction() as db:
            item = {"serviceId": "app", "query": "up"}
            probe_rules.validate(db, item)
            self.assertNotIn("query", item)
            self.assertEqual(item["threshold"], 1)
            self.assertEqual(item["templateId"], "probe_failure")
            for extra in [dict(serviceId="absent"), dict(threshold=True), dict(threshold=0),
                          dict(threshold=1.5), dict(severity=[]), dict(repeat_interval_minutes=-1)]:
                with self.assertRaises(ValueError):
                    probe_rules.validate(db, dict(item, **extra))


class ProbeFailureTests(unittest.TestCase):
    def setUp(self):
        self.attempts = []
        attempts = self.attempts

        class Health(BaseHTTPRequestHandler):
            def do_GET(self):
                attempts.append(self.path)
                if self.path == "/slow":
                    time.sleep(.25)
                self.send_response(503 if self.path == "/retry" and attempts.count("/retry") == 1 else 200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                try:
                    self.wfile.write(b'{"status":"DOWN","token":"private-response","secret":"not-for-output"}')
                except OSError:
                    pass

            def log_message(self, *args):
                pass

        server = self.enterContext(ThreadingHTTPServer(("127.0.0.1", 0), Health))
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)
        self.base = f"http://127.0.0.1:{server.server_port}"

    def execute(self, path, check):
        case = f"""config:
  name: test
  base_url: {self.base}
teststeps:
  - name: 登录
    request: {{method: GET, url: /login}}
    extract: {{token: body.token}}
    validate:
      - eq: [status_code, 200]
  - name: 业务查询
    retry: 1
    retry_interval: 0
    request:
      method: GET
      url: {path}
      timeout: 0.08
      headers: {{Authorization: $token}}
    validate:
      - eq: {check}
"""
        return monitor.probe(dict(engine="httprunner", testYaml=case))

    def test_failure_step_and_secret_redaction(self):
        result = self.execute("/query", "[$token, private-expected]")
        self.assertEqual(result["failedStep"], "第 2 步 · 业务查询")
        self.assertIn("已重试 1 次", result["error"])
        self.assertIn("第 2 步 · 业务查询", result["testOutput"])
        self.assertIn("断言失败", result["testOutput"])
        self.assertNotIn("private-", str(result))
        self.assertEqual(self.attempts, ["/login", "/query", "/query"])

    def test_transport_error_reports_step_after_retries(self):
        result = self.execute("/slow", "[status_code, 200]")
        self.assertEqual(result["failedStep"], "第 2 步 · 业务查询")
        self.assertIn("超时", result["error"])
        self.assertIn("0.08", result["testOutput"])
        self.assertNotIn("127.0.0.1", str(result))
        self.assertEqual(self.attempts, ["/login", "/slow", "/slow"])

    def test_retried_step_success_has_no_error(self):
        result = self.execute("/retry", "[status_code, 200]")
        self.assertEqual(result["status"], "正常", result)
        self.assertNotIn("failedStep", result)
        self.assertEqual(self.attempts, ["/login", "/retry", "/retry"])
