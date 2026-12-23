import json
import sqlite3
import unittest
from unittest.mock import patch

from watchtower.db import Store
from watchtower.notifications import (
    channel_presets, event, expand, preview, render, send, upgrade_templates, validate_channel,
)
from watchtower.probe_rules import notification


class NotificationTests(unittest.TestCase):
    def test_probe_event_formats_failure_and_recovery(self):
        failed = event(
            "业务探测触发 · 生产登录检查",
            "第 2 步：HTTP 503",
            action="触发", service_name="生产登录检查", target="生产登录检查",
            step="登录并获取访问令牌", reason="HTTP 503，服务不可用", latency=1534,
            rule_name="接口探测失败", severity="严重",
            started_at="2026-12-21T06:39:21.000Z",
        )
        self.assertIn("【严重 · 触发】接口探测失败", failed["headline"])
        self.assertIn("业务服务　生产登录检查", failed["details"])
        self.assertIn("失败步骤　登录并获取访问令牌", failed["details"])
        self.assertIn("异常原因　HTTP 503", failed["details"])
        self.assertIn("本次耗时　1534 ms", failed["details"])
        self.assertIn("开始时间　2026-12-21 14:39:21", failed["details"])
        self.assertIn("通知时间　", failed["details"])

        recovered = event(
            "业务探测恢复 · 生产登录检查", "接口恢复正常", action="恢复",
            service_name="生产登录检查", step="登录并获取访问令牌",
            reason="HTTP 503", latency=243, severity="恢复",
            started_at="2026-12-21T06:40:21Z",
        )
        self.assertIn("原失败步骤　登录并获取访问令牌", recovered["details"])
        self.assertIn("上次失败原因　HTTP 503", recovered["details"])
        self.assertNotIn("异常原因", recovered["details"])
        self.assertIn("当前状态　探测通过", recovered["details"])

    def test_prometheus_event_includes_target_condition_and_labels(self):
        data = event(
            "告警触发 · 磁盘使用率", "目标 node-1，当前值 92，告警条件 > 85",
            action="触发", severity="警告", target="node-1:9100",
            labels={"instance": "node-1:9100", "mountpoint": "/data"},
            operator=">", threshold=85, value="92", started_at="2026-12-21T06:39:21Z",
        )
        self.assertIn("监控对象　node-1:9100", data["details"])
        self.assertIn("当前数值　92", data["details"])
        self.assertIn("mountpoint=/data", data["details"])
        self.assertIn("告警条件　> 85", data["details"])
        self.assertIn("/data", data["summary"])

    def test_channel_expansion_and_linked_template(self):
        data = event(
            "探测失败 · 登录", "步骤失败", action="触发", service_name="登录",
            step="POST /login", reason="HTTP 500", latency=850, severity="严重",
        )
        body = expand(
            json.loads(next(c for c in channel_presets() if c["id"] == "feishu")["payloadTemplate"]),
            data,
        )
        self.assertIn("失败步骤　POST /login", body["content"]["text"])
        self.assertIn("异常原因　HTTP 500", body["content"]["text"])
        self.assertIn("850 ms", body["content"]["text"])

        captured = []
        with patch("watchtower.notifications.webhook", side_effect=lambda c, values: captured.append(values)):
            result = send(
                {"id": "test", "type": "webhook", "url": "https://example.com/hook",
                 "payloadTemplate": '{"title":"{{headline}}","text":"{{details}}"}'},
                data,
                {"title": "{headline}", "body": "服务 {service_name} 在 {step} 失败：{reason}，耗时 {latency} ms"},
            )
        self.assertTrue(result["ok"])
        self.assertEqual(captured[0]["headline"], "【严重 · 触发】探测失败 · 登录")
        self.assertIn("POST /login", captured[0]["details"])
        self.assertIn("850 ms", captured[0]["details"])

    def test_all_presets_send_probe_details_with_mocked_transports(self):
        data = notification(
            {"name": "订单"},
            {"status": "异常", "lastProbe": "2026-12-21T06:39:21Z", "latency": 957,
             "failedStep": "第 2 步 查询订单", "error": "HTTP 503"},
            "重复提醒", {"name": "探测失败"},
            {"labels": {}, "severity": "critical", "value": 4, "threshold": 2,
             "operator": ">=", "since": "2026-12-21T06:32:21Z"},
        )
        self.assertIn("连续失败　4 次（达到 2 次触发）", data["details"])
        self.assertIn("严重 · 重复提醒", data["headline"])
        presets = channel_presets()
        self.assertEqual({p["id"] for p in presets},
                         {"feishu", "dingtalk", "wecom", "webhook", "email", "smtp", "sms", "voice"})
        with patch("watchtower.notifications.requests.post") as post, \
             patch("watchtower.notifications.smtplib.SMTP_SSL") as smtp:
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"code": 0}
            mail = smtp.return_value.__enter__.return_value.send_message
            mail.return_value = {}
            for channel in presets:
                with self.subTest(channel=channel["id"]):
                    channel.update(url="https://example.invalid/hook", phone="10000",
                                   recipient="oncall@example.invalid", smtpSecurity="ssl", smtpHost="example.invalid",
                                   smtpFrom="watch@example.invalid", smtpPort=465)
                    if channel["id"] == "sms":
                        channel["payloadTemplate"] = channel["payloadTemplate"].replace("SMS_000000", "SMS_FIXTURE")
                    self.assertTrue(send(channel, data)["ok"])
                    if channel["id"] == "smtp":
                        msg = mail.call_args.args[0]
                        body = str(msg["Subject"]) + msg.get_content()
                    else:
                        body = json.dumps(post.call_args.kwargs["json"], ensure_ascii=False)
                    for token in ("重复提醒", "订单", "第 2 步", "HTTP 503", "957"):
                        self.assertIn(token, body)
                    self.assertNotIn("{{", body)
            self.assertEqual(post.call_count, 7)
            mail.assert_called_once()

    def test_unknown_fields_and_non_probe_messages(self):
        data = event("测试通知", "检查接收结果")
        self.assertIn("【测试】", data["headline"])
        self.assertNotIn("失败", data["details"])
        self.assertEqual(render("{service_name}{step}{reason}{latency}", data), "")
        metric = event("告警恢复", "成功", target="test", value=0, operator=">=", threshold=1,
                       action="恢复", description="当前正在发生故障", severity="严重")
        self.assertIn("当前数值　0", metric["details"])
        self.assertNotIn("当前正在发生故障", metric["details"])
        self.assertIn("大于等于1", metric["speech"])

    def test_upgrade_changes_only_stock_templates_and_channels_once(self):
        connection = sqlite3.connect(":memory:")
        connection.row_factory = sqlite3.Row
        db = Store(connection)
        db.execute("CREATE TABLE managed_item(kind VARCHAR(32),id VARCHAR(100),payload LONGTEXT,PRIMARY KEY(kind,id))")
        db.put("template", dict(id="standard", name="告警详情", title="{title}",
                                body="{message}\n级别：{severity}\n时间：{time}"))
        db.put("template", dict(id="custom", name="自定义", title="保留标题", body="保留正文"))
        db.put("template", dict(id="brief", name="简洁通知", title="{title}", body="用户自定义格式"))
        db.put("channel", dict(id="feishu", type="webhook",
                               url="https://example.invalid/preserved", enabled=True, templateId="custom",
                               payloadTemplate='{"msg_type":"text","content":{"text":"{{title}}\\n{{message}}\\n级别：{{severity}}\\n时间：{{time}}"}}'))
        db.put("channel", dict(id="sms", type="http", payloadTemplate='{"templateCode":"SMS_CUSTOM"}'))
        db.put("channel", dict(id="custom", type="webhook",
                               payloadTemplate='{"text":"user custom"}'))
        upgrade_templates(db)
        self.assertEqual(db.get("template", "standard")["title"], "{headline}")
        self.assertEqual(db.get("template", "standard")["body"], "{details}")
        self.assertEqual(db.get("template", "custom")["title"], "保留标题")
        self.assertEqual(db.get("template", "brief")["body"], "用户自定义格式")
        self.assertIn("{{headline}}", db.get("channel", "feishu")["payloadTemplate"])
        self.assertTrue(db.get("channel", "feishu")["enabled"])
        self.assertEqual(db.get("channel", "feishu")["templateId"], "custom")
        self.assertEqual(db.get("channel", "feishu")["url"], "https://example.invalid/preserved")
        self.assertEqual(db.get("channel", "sms")["payloadTemplate"], '{"templateCode":"SMS_CUSTOM"}')
        self.assertIsNone(db.get("channel", "dingtalk"))
        self.assertEqual(db.get("channel", "custom")["payloadTemplate"], '{"text":"user custom"}')
        db.put("channel", dict(id="feishu", type="webhook", name="已编辑",
                               payloadTemplate='{"text":"edited by user"}'))
        upgrade_templates(db)
        self.assertEqual(db.get("channel", "feishu")["payloadTemplate"], '{"text":"edited by user"}')
        self.assertEqual(db.get("channel", "feishu")["name"], "已编辑")
        connection.close()

    def test_v2_migration_folds_linked_format_once_and_retains_mail_wrappers(self):
        connection = sqlite3.connect(":memory:")
        self.addCleanup(connection.close)
        connection.row_factory = sqlite3.Row
        db = Store(connection)
        db.execute("CREATE TABLE managed_item(kind VARCHAR(32),id VARCHAR(100),payload LONGTEXT,PRIMARY KEY(kind,id))")
        db.put("settings", {"id": "notification-templates-v2"})
        db.put("template", dict(id="mine", title="值班 {target}", body="检查 {step}"))
        db.put("channel", dict(id="group", presetId="feishu", type="webhook", enabled=True,
                               url="https://example.invalid/test", templateId="mine",
                               payloadTemplate='{"msg_type":"text","content":{"text":"{headline} · {details}"}}'))
        db.put("channel", dict(id="mail", type="smtp", templateId="mine", enabled=False,
                               subjectTemplate="[Ops] {headline}", bodyTemplate="记录 {message}"))
        db.put("channel", dict(id="other", type="smtp", enabled=False,
                               subjectTemplate="自定义 {title}", bodyTemplate="正文 {message}"))
        upgrade_templates(db)
        row = db.get("channel", "group")
        self.assertEqual(row["messageTitleTemplate"], "值班 {target}")
        self.assertEqual(row["messageBodyTemplate"], "检查 {step}")
        self.assertEqual(row["url"], "https://example.invalid/test")
        self.assertTrue(row["enabled"])
        self.assertEqual(db.get("channel", "mail")["messageTitleTemplate"], "[Ops] 值班 {target}")
        self.assertEqual(db.get("channel", "mail")["messageBodyTemplate"], "记录 检查 {step}")
        self.assertEqual(db.get("channel", "other")["messageBodyTemplate"], "正文 {message}")
        db.put("template", dict(id="mine", title="不再共享", body="不再共享"))
        db.put("channel", dict(row, messageTitleTemplate="单独配置 {target}"))
        upgrade_templates(db)
        row = db.get("channel", "group")
        self.assertEqual(row["messageTitleTemplate"], "单独配置 {target}")
        with patch("watchtower.notifications.webhook") as hook:
            result = send(row, event("业务", "异常", target="订单", step="第 2 步"), db.get("template", "mine"))
        self.assertTrue(result["ok"])
        self.assertEqual(hook.call_args.args[1]["headline"], "单独配置 订单")
        self.assertEqual(hook.call_args.args[1]["details"], "检查 第 2 步")

    def test_preview_all_platforms_and_scenarios_never_delivers(self):
        with patch("watchtower.notifications.requests.post") as post, \
             patch("watchtower.notifications.smtplib.SMTP_SSL") as smtp, \
             patch("watchtower.notifications.smtplib.SMTP") as plain:
            for channel in channel_presets():
                for scenario, detail in (("probe", "第 2 步"), ("metric", "/data"), ("recovery", "探测通过")):
                    with self.subTest(preset=channel["id"], scenario=scenario):
                        row = preview(dict(channel, recipient="private@example.invalid",
                                           url="https://example.invalid/private", phone="13912345678"), scenario)
                        content = row["title"] + " " + row["body"]
                        self.assertIn(detail, content)
                        self.assertNotIn("private", content)
                        self.assertNotIn("13912345678", content)
                        self.assertNotIn("{{", content)
            post.assert_not_called()
            smtp.assert_not_called()
            plain.assert_not_called()

    def test_preview_custom_protocol_and_channel_text(self):
        c = dict(type="webhook", presetId="feishu", messageTitleTemplate="提醒 {rule_name}",
                 messageBodyTemplate="对象 {target}，当前 {value}",
                 payloadTemplate='{"msg_type":"text","content":{"text":"[值班] {headline}\\n{details}"}}')
        sample = preview(c, "metric")
        self.assertEqual(sample["title"], "[值班] 提醒 磁盘使用率")
        self.assertEqual(sample["body"], "对象 app-01:9100，当前 92")
        with self.assertRaises(ValueError):
            preview(dict(c, payloadTemplate="["))
        with self.assertRaises(ValueError):
            preview(c, "invalid")

    def test_invalid_gateway_recipients_and_sample_sms_code_are_blocked(self):
        presets = {p["id"]: p for p in channel_presets()}
        for preset in ("voice", "sms", "email"):
            with self.subTest(preset=preset), self.assertRaisesRegex(ValueError, "请填写"):
                validate_channel(dict(presets[preset], url="https://example.invalid/gateway"))
        c = dict(presets["sms"], url="https://example.invalid/gateway", phone="10000")
        with self.assertRaisesRegex(ValueError, "短信模板编号"):
            validate_channel(c)
        c["payloadTemplate"] = c["payloadTemplate"].replace("SMS_000000", "SMS_FIXTURE")
        validate_channel(c)

    def test_each_phone_sees_only_its_own_message_fields(self):
        c = dict(type="http", presetId="voice", url="https://example.invalid/gateway", phone="10000,10001",
                 messageTitleTemplate="通知", messageBodyTemplate="号码 {phone}",
                 payloadTemplate='{"tts":"{speech}","phone":"{phone}"}')
        with patch("watchtower.notifications.webhook") as hook:
            self.assertTrue(send(c, event("测试", "内容"))["ok"])
        self.assertEqual([r.args[1]["speech"] for r in hook.call_args_list], ["通知，号码 10000", "通知，号码 10001"])

    def test_template_renderer_keeps_legacy_variables_and_unknown_tokens(self):
        self.assertEqual(render("{title} / {{service_name}} / {missing}",
                                {"title": "告警", "service_name": "登录"}),
                         "告警 / 登录 / {missing}")


if __name__ == "__main__":
    unittest.main()
