"""Integration smoke test. Starts a loopback receiver and a disposable platform."""
import argparse
import base64
import contextlib
import hmac
import http.cookiejar
import http.server
import json
import os
import secrets
import sys
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from mail_fixture import mail_fixture

ROOT = Path(__file__).resolve().parents[1]


def run(port, openssl=None):
    wecom = []
    state = {"series": [8, 11], "webhooks": [], "calls": [], "service_status": 200}

    class Fixture(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def reply(self, status, data):
            content = json.dumps(data).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(content)))
            self.end_headers()
            self.wfile.write(content)

        def do_GET(self):
            if self.path == "/business":
                state["calls"].append(self.path)
                return self.reply(state["service_status"], {"alive": state["service_status"] == 200 and state.get("alive", True)})
            uri = urllib.parse.urlsplit(self.path)
            if uri.path != "/api/v1/query":
                return self.reply(404, {})
            if self.headers.get("Authorization") != "Bearer local-fixture-token":
                return self.reply(401, {})
            expr = urllib.parse.parse_qs(uri.query).get("query", [""])[0]
            samples = state["series"] if expr == "up" else [0.12] if "histogram_quantile" in expr else [48.5]
            rows = [{"metric": {"instance": f"fixture-{i}"}, "value": [int(time.time()), str(v)]} for i, v in enumerate(samples)]
            return self.reply(200, {"status": "success", "data": {"resultType": "vector", "result": rows}})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))))
            if self.path.startswith("/wecom"):
                if self.path.startswith("/wecom-error"):
                    return self.reply(200, {"errcode": 93000, "errmsg": "invalid webhook"})
                assert body["msgtype"] == "text"
                wecom.append(body["text"]["content"])
                return self.reply(200, {"errcode": 0, "errmsg": "ok"})
            secret = "local-robot-test-key"
            if body.get("msg_type"):
                signature = hmac.digest((str(body.get("timestamp")) + "\n" + secret).encode(), b"", "sha256")
                if not hmac.compare_digest(base64.b64encode(signature).decode(), body.get("sign", "")):
                    return self.reply(200, {"code": 1})
            if body.get("msgtype"):
                query = urllib.parse.parse_qs(urllib.parse.urlsplit(self.path).query)
                signature = hmac.digest(secret.encode(), (query.get("timestamp", [""])[0] + "\n" + secret).encode(), "sha256")
                if not hmac.compare_digest(base64.b64encode(signature).decode(), query.get("sign", [""])[0]):
                    return self.reply(200, {"errcode": 1})
            state["webhooks"].append(body)
            return self.reply(200, {"code": 0})

    origin = f"http://127.0.0.1:{port}"
    browser = urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                          urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))

    def request(path, method="GET", payload=None):
        data = json.dumps(payload).encode() if payload is not None else None
        req = urllib.request.Request(origin + path, data=data, method=method)
        req.add_header("Content-Type", "application/json")
        req.add_header("Origin", origin)
        try:
            with browser.open(req, timeout=25) as response:
                body = response.read()
                return json.loads(body) if body and path.startswith("/api") else body
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"{method} {path}: HTTP {exc.code} {exc.read()!r}") from exc

    def wait(label, check, timeout=40):
        end = time.monotonic() + timeout
        last = None
        while time.monotonic() < end:
            try:
                if check():
                    print("PASS", label, flush=True)
                    return
            except (OSError, RuntimeError) as exc:
                last = exc
            time.sleep(0.4)
        raise AssertionError((label, last))

    with tempfile.TemporaryDirectory(prefix="watchtower-smoke-") as location, mail_fixture(openssl, location) as (ports, inbox, options):
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Fixture) as receiver, open(Path(location) / "app.log", "w+", encoding="utf8") as log:
            threading.Thread(target=receiver.serve_forever, daemon=True).start()
            fixture = f"http://127.0.0.1:{receiver.server_port}"
            env = os.environ.copy()
            env.update(WATCH_DB_TYPE="sqlite", WATCH_PROMETHEUS_URL="", WATCH_COOKIE_SECURE="0",
                       WATCH_SQLITE=str(Path(location)/"smoke.sqlite3"), WATCH_JOBS="1",
                       WATCH_INTERVAL="0.75", PYTHONPATH=str(ROOT), PYTHONUTF8="1")
            env.pop("WATCH_MYSQL_FILE", None)
            if options:
                env["SSL_CERT_FILE"]=options
            proc = subprocess.Popen(
                [sys.executable, "-m", "uvicorn", "watchtower.main:app", "--port", str(port)],
                cwd=location, env=env, stdout=log, stderr=subprocess.STDOUT,
            )
            try:
                wait("应用启动", lambda: request("/api/health")["status"] == "UP", 70)
                assert b"WATCHTOWER" in request("/")
                status = request("/api/auth/status")
                assert status["configured"] and not status["authenticated"]
                initial = {"username": "admin", "password": "Watchtower@123"}
                login = request("/api/auth/login", "POST", initial)
                assert login["authenticated"] and login["user"]["role"] == "管理员"
                assert login["user"]["mustChangePassword"] is True
                assert request("/api/auth/status") == login
                try:
                    request("/api/overview")
                except RuntimeError as error:
                    assert "HTTP 403" in str(error), error
                else:
                    raise AssertionError("首次修改密码前不应允许读取概览")
                credentials = dict(initial, password=secrets.token_urlsafe(24))
                request("/api/auth/password", "POST", {
                    "currentPassword": initial["password"], "newPassword": credentials["password"]})
                assert not request("/api/auth/status")["authenticated"]
                login = request("/api/auth/login", "POST", credentials)
                assert login["authenticated"] and login["user"]["mustChangePassword"] is False
                request("/api/auth/logout", "POST")
                assert not request("/api/auth/status")["authenticated"]
                assert request("/api/auth/login", "POST", credentials)["authenticated"]
                assert request("/api/overview")["totalServices"] == 4
                print("PASS 内置管理员首次改密、重新登录、退出与示例数据读取", flush=True)
                assert all(c.get("id") for c in request("/api/channels"))
                catalog = request("/api/channels/preview-scenarios")
                assert len(catalog["templates"]) == 8
                presets = request("/api/channels/presets")
                assert len(presets) == 8
                for template in catalog["templates"]:
                    for action in ("firing", "repeat", "resolved"):
                        preview = request("/api/channels/preview", "POST", {
                            "scenario": "template:" + template["id"], "action": action, "channel": presets[0]})
                        assert preview["body"] and preview["scope"] == template["scope"]
                for preset in presets:
                    for scenario in ("probe", "metric", "recovery"):
                        preview = request("/api/channels/preview", "POST", {"scenario": scenario, "channel": preset})
                        assert preview["body"] and "{" not in preview["body"], (preset["id"], preview)
                draft = dict(type="webhook", presetId="feishu", url=fixture+"/webhook",
                             payloadTemplate=json.dumps({"title": "自定义 {headline}", "message": "{details}"}),
                             messageTitleTemplate="{rule_name}", messageBodyTemplate="磁盘 {value}")
                preview = request("/api/channels/preview", "POST", {"scenario": "metric", "channel": draft})
                assert preview["title"] == "自定义 磁盘使用率" and preview["body"] == "磁盘 92", preview
                assert not state["webhooks"] and not wecom
                print("PASS 通知配置 8 种方式、8 个模板、3 种状态、旧版及自定义格式预览，无实际发送", flush=True)
                # User CRUD also tests audit serialization for the browser.
                user = request("/api/users", "POST", {"name": "测试用户", "role": "查看者",
                               "email": "fixture@example.invalid", "username": "smoke-viewer",
                               "status": "正常", "password": secrets.token_urlsafe(24)})
                assert user["mustChangePassword"] is True
                user_uri = "/api/users/" + user["id"]
                edited = request(user_uri, "PUT", {"name": "测试用户（已编辑）"})
                assert edited["name"].endswith("已编辑）") and edited["mustChangePassword"] is True
                request(user_uri, "DELETE")
                assert any(a["action"] == "删除" and a["actor"] == credentials["username"]
                           for a in request("/api/audit"))
                print("PASS 用户增删改和审计", flush=True)
                hooks = {c["id"]: c for c in request("/api/channels")}
                assert not hooks["wecom"]["enabled"] and not hooks["smtp"]["enabled"]
                request("/api/channels/wecom", "PUT", {"url": fixture + "/wecom-error"})
                assert not request("/api/channels/wecom/test", "POST")["ok"]
                masked = request("/api/channels/wecom", "PUT", {"url":fixture+"/wecom?key=mock-secret", "enabled":True})
                assert masked["url"] == "••••••••"
                request("/api/channels/wecom", "PUT", masked)
                assert request("/api/channels/wecom/test", "POST")["ok"]
                assert "测试通知" in wecom.pop()
                print("PASS 企业微信群机器人发送成功、拒绝响应与 Webhook 脱敏", flush=True)
                if ports:
                    smtp = {"smtpHost":"127.0.0.1", "smtpUser":"fixture","smtpPassword":"mail-fixture-only",
                            "smtpFrom":"sender@example.invalid","recipient":"ops@example.invalid,dev@example.invalid",
                            "enabled":True}
                    for protocol, smtp_port in zip(("ssl","starttls"), ports):
                        masked = request("/api/channels/smtp", "PUT", dict(smtp, smtpPort=smtp_port, smtpSecurity=protocol))
                        assert masked["smtpPassword"] == "••••••••"
                        request("/api/channels/smtp","PUT",masked)
                        result = request("/api/channels/smtp/test","POST")
                        assert result["ok"], result
                        message = inbox.pop()
                        assert "测试通知" in message["Subject"] and "配置测试成功" in message.get_content()
                        assert len(message["To"].addresses) == 2
                    request("/api/channels/smtp","PUT",{"smtpPassword":"invalid-fixture"})
                    assert not request("/api/channels/smtp/test","POST")["ok"]
                    request("/api/channels/smtp","PUT",{"smtpPassword":smtp["smtpPassword"]})
                    print("PASS 邮件 SSL/TLS、STARTTLS、多收件人、中文内容、授权码脱敏与认证失败",flush=True)
                config = {"url": fixture, "token": "local-fixture-token", "enabled": True, "cpu": "up"}
                assert request("/api/settings/prometheus/test", "POST", config)["ok"]
                assert not request("/api/settings/prometheus")["enabled"]
                request("/api/settings/prometheus", "PUT", config)
                assert request("/api/settings/prometheus/test", "POST")["ok"]
                assert request("/api/settings/prometheus")["token"] != "local-fixture-token"
                assert len(request("/api/prometheus/query?query=up")["data"]) == 2
                request("/api/channels/feishu", "PUT", {"url": fixture + "/webhook", "enabled": True, "signingSecret": "local-robot-test-key"})
                request("/api/channels/dingtalk", "PUT", {"url": fixture + "/webhook?access_token=fixture", "signingSecret": "local-robot-test-key"})
                assert request("/api/channels/feishu/test", "POST")["ok"]
                assert request("/api/channels/dingtalk/test", "POST")["ok"]
                assert len(state["webhooks"]) == 2
                print("PASS 数据源草稿测试不保存，飞书和钉钉签名匹配", flush=True)
                state["webhooks"].clear()
                request("/api/rules", "POST", {"id": "smoke-rule", "name": '样例 "规则"', "query": "up", "operator": ">", "threshold": 7, "duration": "2s", "severity": "warning", "enabled": True})
                wait("写入 Prometheus 样本", lambda: request("/api/metrics/history?metric=cpu")["live"])
                assert request("/api/metrics/history?metric=cpu")["points"][-1]["value"] == 9.5
                wait("两条时序进入等待状态", lambda: len([a for a in request("/api/alerts") if a["status"]=="pending"]) == 2)
                wait("持续满足阈值后各发一次告警", lambda: len(state["webhooks"]) == 2 and request("/api/overview")["activeAlerts"] == 2)
                time.sleep(1.2)
                assert len(state["webhooks"]) == 2
                state["series"] = [0, 0]
                wait("恢复通知及活动告警归零", lambda: len(state["webhooks"]) == 4 and request("/api/overview")["activeAlerts"] == 0)
                assert len([a for a in request("/api/alerts") if a["status"] == "resolved"]) == 2
                wait("旧规则仍通知全部已启用渠道", lambda: len(wecom)==4 and (not ports or len(inbox)==4))
                request("/api/rules/smoke-rule", "DELETE")
                route = "/api/rules/route"
                rule = dict(id="route", name="渠道路由测试", query="up", operator=">", threshold=7,
                            duration="0s", enabled=True, channelIds=["feishu", "dingtalk", "feishu"])
                assert request("/api/rules", "POST", rule)["channelIds"] == ["feishu","dingtalk"]
                for path, method, payload, status in [
                    ("/api/channels/feishu","DELETE",None,409),
                    (route,"PUT",{"channelIds":["unknown"]},400),
                    (route,"PUT",{"channelIds":["*", "feishu"]},400),
                    (route,"PUT",{"channelIds":"feishu"},400),
                ]:
                    try:
                        request(path, method, payload)
                    except RuntimeError as error:
                        assert f"HTTP {status}" in str(error), error
                    else:
                        raise AssertionError((path, payload))
                print("PASS 关联渠道删除保护、去重和无效路由校验", flush=True)
                def deliveries():
                    return len(state["webhooks"]), len(wecom), len(inbox) if ports else 0
                def cycle(label, expected, change=None):
                    before = deliveries()
                    state["series"] = [9, 0]
                    wait(label + "触发", lambda: request("/api/overview")["activeAlerts"] == 1)
                    if change is not None:
                        request(route, "PUT", {"channelIds":change})
                        assert request("/api/overview")["activeAlerts"] == 1
                    state["series"] = [0, 0]
                    wait(label + "恢复", lambda: request("/api/overview")["activeAlerts"] == 0)
                    # Allow the current delivery batch to complete before checking exclusions.
                    time.sleep(1)
                    delta = tuple(a-b for a,b in zip(deliveries(),before))
                    assert delta == expected, (label, delta, expected)
                cycle("仅飞书收到消息，跳过已选但停用的钉钉", (2,0,0))
                request(route, "PUT", {"channelIds":["wecom","feishu"]})
                cycle("指定多渠道", (2,2,0))
                cycle("告警期间修改渠道不重置状态，恢复只发给企业微信", (1,2,0), ["wecom"])
                request(route, "PUT", {"channelIds":[]})
                cycle("仅记录", (0,0,0))
                request(route, "PUT", {"channelIds":["*"]})
                cycle("全部已启用", (2,2,2 if ports else 0))
                request(route, "DELETE")
                del state["webhooks"][4:], wecom[4:], inbox[4:]
                s = request("/api/services", "POST", {"id": "smoke-service", "name": "业务端点", "url": fixture + "/business",
                    "method": "GET", "expectedStatus": 200, "timeout": 5000, "enabled": True})
                svc = "/api/services/" + s["id"]
                assert request(svc + "/run", "POST")["status"] == "正常"
                count = len(state["calls"])
                state["service_status"] = 503
                wait("定时业务探测及异常通知", lambda: len(state["calls"])>count and len(state["webhooks"])==5)
                wait("企业微信收到规则触发、恢复和业务异常", lambda:len(wecom)==5)
                if ports:
                    wait("SMTP 收到规则触发、恢复和业务异常", lambda:len(inbox)==5)

                def check_notice(index, headline, *details):
                    title, body = wecom[index].split("\n", 1)
                    assert title == headline, (index, title)
                    assert "{{" not in body and "（北京时间）" in body, body
                    for detail in details:
                        assert detail in body, (index, detail, body)
                    assert state["webhooks"][index]["content"]["text"] == wecom[index]
                    if ports:
                        mail = inbox[index]
                        assert mail["Subject"] == "[Watchtower] " + headline, mail["Subject"]
                        assert mail.get_content().splitlines() == body.splitlines(), mail.get_content()

                for i, value in enumerate((8, 11)):
                    target = f"监控对象　fixture-{i}"
                    check_notice(i, '【警告 · 触发】样例 "规则"', target, f"当前数值　{value}", "告警条件　> 7")
                    check_notice(i + 2, '【警告 · 恢复】样例 "规则"', target, "当前数值　0", "告警条件　> 7")
                check_notice(4, "【严重 · 触发】业务探测异常 · 业务端点", "业务服务　业务端点",
                             "异常原因　实际 HTTP 503，预期 200", "本次耗时　")
                print("PASS 各渠道的告警状态、规则、实例、当前值、阈值与业务异常详情", flush=True)
                redacted = str(request("/api/audit"))+str(request("/api/channels"))
                assert "mock-secret" not in redacted and "mail-fixture-only" not in redacted
                request(svc, "DELETE")
                state["service_status"] = 200
                yaml = f"""config:
  name: API test
  base_url: {fixture}
teststeps:
  - name: preflight
    request:
      method: GET
      url: /business
    validate:
      - eq: [status_code, 200]
  - name: healthy status and body
    request:
      method: GET
      url: /business
    validate:
      - eq: [status_code, 200]
      - eq: [body.alive, true]
"""
                request("/api/services", "POST", {"id":"yaml-case", "name":"HttpRunner 断言", "engine":"httprunner", "timeout":25000, "testYaml":yaml})
                request("/api/rules", "POST", dict(id="yaml-rule", type="probe", serviceId="yaml-case",
                        name="用例探测失败", enabled=True, threshold=1, channelIds=["feishu", "wecom", "smtp"]))
                a = request("/api/services/yaml-case/run", "POST")
                assert a["status"] == "正常" and a["runner"] == "HttpRunner", a
                state["alive"] = False
                b = request("/api/services/yaml-case/run", "POST")
                assert b["status"] == "异常" and b["runner"] == "HttpRunner", b
                step = "第 2 步 · healthy status and body"
                assert b["failedStep"] == step and "body.alive" in b["error"], b
                assert deliveries() == (6, 6, 6 if ports else 0), deliveries()
                check_notice(5, "【严重 · 触发】用例探测失败", "业务服务　HttpRunner 断言", f"失败步骤　{step}",
                             f"异常原因　{b['error']}", f"本次耗时　{b['latency']} ms", "连续失败　1 次")
                state["alive"] = True
                c = request("/api/services/yaml-case/run", "POST")
                assert c["status"] == "正常" and not c.get("failedStep"), c
                assert deliveries() == (7, 7, 7 if ports else 0), deliveries()
                check_notice(6, "【恢复】用例探测失败", "当前状态　探测通过", f"原失败步骤　{step}",
                             f"上次失败原因　{b['error']}", f"本次耗时　{c['latency']} ms")
                print("PASS HttpRunner 多步骤 YAML 断言、规则联动、失败定位和恢复通知", flush=True)
            except Exception:
                log.flush()
                log.seek(0)
                print(log.read()[-6000:])
                raise
            finally:
                proc.terminate()
                with contextlib.suppress(subprocess.TimeoutExpired):
                    proc.wait(timeout=8)
                if proc.poll() is None:
                    proc.kill()
                    proc.wait()
                receiver.shutdown()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", default=18080, type=int)
    parser.add_argument("--openssl")
    args = parser.parse_args()
    run(args.port, args.openssl)
