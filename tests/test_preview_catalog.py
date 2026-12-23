"""Offline API tests for the rule-based notification preview."""
from datetime import datetime
import json
import os
import tempfile
import unittest
from unittest.mock import patch

from watchtower import db, main


class PreviewCatalogTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, WATCH_SQLITE=tmp + "/preview.db",
                                     WATCH_MYSQL_FILE="", WATCH_JOBS="0"))
        db.initialize()
        self.channel = next(c for c in main.channel_presets() if c["id"] == "wecom")
        for target in ("watchtower.notifications.send", "watchtower.monitor.probe",
                       "watchtower.monitor.query", "watchtower.alerting.query",
                       "requests.sessions.Session.request", "socket.socket.connect"):
            mock = self.enterContext(patch(target, side_effect=AssertionError(target)))
            self.addCleanup(mock.assert_not_called)

    async def request(self, method, path, body=None, expected=200):
        # Exercise FastAPI routing, validation and error handling without binding a port.
        messages = []

        async def receive():
            return {"type": "http.request", "body": json.dumps(body).encode() if body else b""}

        async def send(message):
            messages.append(message)

        await main.app({"type": "http", "method": method, "path": "/api/" + path,
                        "query_string": b"", "headers": [(b"content-type", b"application/json")]},
                       receive, send)
        raw = b"".join(m.get("body", b"") for m in messages)
        self.assertEqual(messages[0]["status"], expected, raw.decode())
        return json.loads(raw) if raw else None

    async def catalog(self):
        return await self.request("GET", "channels/preview-scenarios")

    async def preview(self, scenario, action="firing", expected=200, channel=None):
        return await self.request("POST", "channels/preview", {
            "channel": channel or self.channel, "scenario": scenario, "action": action
        }, expected)

    async def test_all_templates_and_saved_rules_support_each_event(self):
        catalog = await self.catalog()
        self.assertTrue({"cpu_usage", "memory_usage", "disk_usage", "inode_usage",
                         "host_down", "load15", "latency_p95", "probe_failure"}
                        <= {item["id"] for item in catalog["templates"]})
        for source, path in (("template", "rules/templates"), ("rule", "rules")):
            entries = catalog[source + "s"]
            originals = await self.request("GET", path)
            thresholds = {x["id"]: x["threshold"] for x in originals}
            self.assertCountEqual([(x["id"], x["name"]) for x in entries],
                                  [(x["id"], x["name"]) for x in originals])
            for row in entries:
                self.assertTrue(row["scope"])
                self.assertNotIn("query", row)
                self.assertNotIn("channelIds", row)
                scenario = source + ":" + row["id"]
                for action, label in (("firing", "触发"), ("repeat", "重复提醒"), ("resolved", "恢复")):
                    with self.subTest(scenario=scenario, action=action):
                        result = await self.preview(scenario, action)
                        self.assertIn(row["name"], result["title"])
                        self.assertIn(label, result["title"])
                        self.assertTrue(result["body"])
                        self.assertTrue(result["note"])
                        self.assertEqual(result["scope"], row["scope"])
                        if source == "template" and row["id"] in {
                            "cpu_usage", "memory_usage", "disk_usage", "inode_usage"
                        }:
                            self.assertIn(f"{thresholds[row['id']]}%", result["body"])
        with db.transaction() as store:
            self.assertEqual(store.items("alert"), [])

    async def test_saved_rule_changes_are_visible_without_shadowing_a_template(self):
        rule = {"id": "cpu_usage", "name": "队列积压", "enabled": False,
                "query": "queue_depth", "target_pattern": "worker-*", "threshold": 42,
                "operator": ">", "duration": "20s", "channelIds": []}
        await self.request("POST", "rules", rule, 201)
        entry = next(r for r in (await self.catalog())["rules"] if r["id"] == rule["id"])
        self.assertIs(entry["enabled"], False)
        self.assertIn("worker-*", entry["scope"])
        self.assertIn("42", entry["scope"])
        sample = await self.preview("rule:cpu_usage")
        self.assertIn("队列积压", sample["title"])
        self.assertEqual(sample["scope"], entry["scope"])
        self.assertIn("42", sample["body"])
        self.assertNotIn("42%", sample["body"])
        self.assertIn("CPU 使用率", (await self.preview("template:cpu_usage"))["title"])

        await self.request("PUT", "rules/cpu_usage", {"enabled": True, "threshold": 77})
        entry = next(r for r in (await self.catalog())["rules"] if r["id"] == rule["id"])
        self.assertIs(entry["enabled"], True)
        self.assertIn("77", entry["scope"])
        self.assertIn("77", (await self.preview("rule:cpu_usage"))["body"])
        await self.request("DELETE", "rules/cpu_usage", expected=204)
        self.assertNotIn(rule["id"], [r["id"] for r in (await self.catalog())["rules"]])
        await self.preview("rule:cpu_usage", expected=404)

    async def test_probe_preview_uses_saved_failure_count_and_shows_recovery(self):
        with db.transaction() as store:
            store.put("service", {"id": "payment", "name": "支付回调", "engine": "httprunner",
                                  "testYaml": "fixture-content", "enabled": False})
        await self.request("POST", "rules", {
            "type": "probe", "id": "probe-watch", "name": "接口连续失败",
            "serviceId": "payment", "threshold": 4, "channelIds": []
        }, 201)
        failure = await self.preview("rule:probe-watch")
        self.assertIn("4 次", failure["scope"])
        self.assertIn("支付回调", failure["body"])
        self.assertNotIn("fixture-content", str(failure))
        self.assertIn("4 次", failure["body"])
        self.assertIn("失败步骤", failure["body"])
        recovery = await self.preview("rule:probe-watch", "resolved")
        self.assertIn("探测通过", recovery["body"])

    async def test_each_channel_renders_the_selected_event_in_its_own_format(self):
        for channel in main.channel_presets():
            for action, label in (("firing", "触发"), ("repeat", "重复提醒"), ("resolved", "恢复")):
                with self.subTest(channel=channel["id"], action=action):
                    sample = await self.preview("template:inode_usage", action, channel=channel)
                    text = sample["title"] + sample["body"]  # Voice messages have no subject.
                    self.assertIn("inode", text)
                    self.assertIn(label, text)
                    self.assertIn("/data", text)
                    self.assertNotIn("{{", text)

    async def test_synthetic_samples_match_the_selected_condition_and_state(self):
        channel = dict(self.channel, messageBodyTemplate="{value}")
        for action, value in (("firing", 0), ("repeat", 0), ("resolved", 1)):
            sample = await self.preview("template:host_down", action, channel=channel)
            self.assertEqual(float(sample["body"]), value)
        for i, (op, compare) in enumerate(main.alerting.OPS.items()):
            key = f"operator-{i}"
            await self.request("POST", "rules", {
                "id": key, "name": "自定义指标", "query": "queue_size_delta",
                "operator": op, "threshold": -2, "channelIds": []
            }, 201)
            for action in ("firing", "resolved"):
                with self.subTest(operator=op, action=action):
                    sample = await self.preview("rule:" + key, action, channel=channel)
                    self.assertEqual(compare(float(sample["body"]), -2), action == "firing")

    async def test_boundary_conditions_use_possible_values_or_explain_impossible_state(self):
        channel = dict(self.channel, messageBodyTemplate="{value}")
        await self.request("POST", "rules", {
            "id": "boundary", "name": "磁盘满", "templateId": "disk_usage", "query": "disk_percent",
            "threshold": 100, "operator": ">=", "channelIds": []
        }, 201)
        self.assertEqual(float((await self.preview("rule:boundary", channel=channel))["body"]), 100)
        await self.request("PUT", "rules/boundary", {"operator": ">"})
        result = await self.preview("rule:boundary", expected=400)
        self.assertIn("无法触发", result["message"])
        self.assertTrue(0 <= float((await self.preview("rule:boundary", "resolved", channel=channel))["body"]) <= 100)
        await self.request("PUT", "rules/boundary", {
            "query": "up", "templateId": "host_down", "threshold": 0, "operator": "=="})
        self.assertEqual(float((await self.preview("rule:boundary", "resolved", channel=channel))["body"]), 1)

    async def test_repeat_time_accounts_for_duration_and_interval(self):
        await self.request("POST", "rules", {
            "id": "slow", "name": "队列积压", "query": "queue", "duration": "20m",
            "repeat_interval_minutes": 10, "threshold": 80, "channelIds": [], "severity": "critical"
        }, 201)
        channel = dict(self.channel, messageBodyTemplate="{started_at}|{time}")
        for action, expected_minutes in (("firing", 20), ("repeat", 30)):
            result = await self.preview("rule:slow", action, channel=channel)
            start, end = (datetime.fromisoformat(s) for s in result["body"].split("|"))
            seconds = (end.replace(tzinfo=start.tzinfo) - start).total_seconds()
            self.assertAlmostEqual(seconds, expected_minutes * 60, delta=1.1)
        recovery = await self.preview("rule:slow", "resolved")
        self.assertIn("严重 · 恢复", recovery["title"])

    async def test_unknown_scenario_or_action_cannot_fall_back_to_another_preview(self):
        for scenario in ("invalid", "unknown:cpu_usage", "rule:", "template:", ["cpu_usage"]):
            with self.subTest(scenario=scenario):
                await self.preview(scenario, expected=400)
        await self.preview("template:missing", expected=404)
        await self.preview("template:cpu_usage", "invalid", expected=400)
