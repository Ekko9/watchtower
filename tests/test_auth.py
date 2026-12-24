"""Exercise authentication and permissions through the real ASGI application, offline."""
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.parse import urlencode

from watchtower import auth, db, main


class ApiCase(unittest.IsolatedAsyncioTestCase):
    """One disposable SQLite database and one cookie jar per test."""

    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.dict(os.environ, WATCH_SQLITE=str(Path(tmp) / "test.db"),
                                     WATCH_DB_TYPE="sqlite", WATCH_PROMETHEUS_URL="", WATCH_JOBS="0"))
        self.enterContext(patch.object(auth, "_attempts", {}))
        db.initialize()
        self.cookie = b""
        self.admin = {"username": "test-admin", "password": secrets.token_urlsafe(24)}
        self.code = auth.setup_code()

    async def request(self, method, path, body=None, expected=200, *, headers=None, query=None):
        messages = []
        data = json.dumps(body).encode() if body is not None else b""
        fields = {b"host": b"watch.example.invalid", b"origin": b"https://watch.example.invalid",
                  b"content-type": b"application/json", b"content-length": str(len(data)).encode()}
        if self.cookie:
            fields[b"cookie"] = self.cookie
        fields.update(headers or {})

        async def receive():
            return {"type": "http.request", "body": data}

        async def send(message):
            messages.append(message)

        await main.app({"type": "http", "method": method, "path": "/api/" + path, "scheme": "https",
                        "query_string": urlencode(query or {}).encode(), "headers": list(fields.items()),
                        "client": ("127.0.0.1", 50000)},
                       receive, send)
        self.assertEqual(messages[0]["status"], expected, f"{method} /api/{path}")
        self.set_cookie = dict(messages[0]["headers"]).get(b"set-cookie", b"")
        if self.set_cookie:
            self.cookie = self.set_cookie.split(b";", 1)[0]
        raw = b"".join(m.get("body", b"") for m in messages)
        return json.loads(raw) if raw else None

    async def initialize_admin(self):
        return await self.request("POST", "auth/setup", dict(self.admin, setupCode=self.code, name="测试管理员"))


class AuthenticationTests(ApiCase):
    async def add_user(self, username, role):
        account = {"username": username, "password": secrets.token_urlsafe(24)}
        result = await self.request("POST", "users", dict(account, name="测试用户", role=role, status="正常"), 201)
        self.assertTrue(result["hasPassword"])
        self.assertFalse({"password", "passwordHash", "salt", "verifier"} & result.keys())
        return "users/" + result["id"], account

    async def test_anonymous_endpoints_and_one_time_setup(self):
        self.assertEqual((await self.request("GET", "health"))["status"], "UP")
        self.assertEqual(await self.request("GET", "auth/status"),
                         {"configured": False, "authenticated": False, "user": None})
        for path in ("overview", "users", "channels", "alerts", "services", "settings/prometheus",
                     "infrastructure", "rules/templates", "audit", "notifications", "metrics/history"):
            error = await self.request("GET", path, expected=401)
            self.assertTrue(error["message"])
        await self.request("POST", "users", {}, 401)
        await self.request("POST", "services/missing/run", expected=401)
        await self.request("POST", "auth/password", {}, 401)
        old_code = self.code
        self.code = subprocess.check_output(
            [sys.executable, "-m", "watchtower.auth", "setup-code"],
            cwd=Path(__file__).resolve().parents[1], text=True, encoding="utf8", timeout=20,
        ).strip()
        self.assertTrue(self.code and self.code != old_code)
        await self.request("POST", "auth/setup", dict(self.admin, name="测试管理员", setupCode=old_code), 403)
        status = await self.initialize_admin()
        self.assertTrue(status["configured"] and status["authenticated"])
        self.assertEqual(status["user"]["role"], "管理员")
        self.assertEqual(status["user"]["username"], self.admin["username"])
        flags = self.set_cookie.lower()
        self.assertTrue(all(x in flags for x in (b"httponly", b"secure", b"path=/", b"max-age=")))
        self.assertTrue(b"samesite=strict" in flags or b"samesite=lax" in flags)
        self.assertEqual(status, await self.request("GET", "auth/status"))
        await self.request("POST", "auth/setup", dict(self.admin, name="重复初始化", setupCode=self.code), 409)
        with db.transaction() as store:
            saved = str(store.execute("SELECT * FROM managed_item")) + str(store.execute("SELECT * FROM audit_log"))
        token = self.cookie.partition(b"=")[2].decode()
        self.assertTrue(token and all(s not in saved for s in (self.admin["password"], token, self.code, old_code)))

    async def test_attempt_limit_and_recovery(self):
        with patch.object(auth, "time", wraps=time) as clock:
            clock.monotonic.return_value = 100
            for _ in range(10):
                await self.request("POST", "auth/setup", {"setupCode": "expired"}, 403)
            await self.request("POST", "auth/login", self.admin, 429)
            clock.monotonic.return_value = 161
            await self.initialize_admin()
            self.assertTrue((await self.request("GET", "auth/status"))["authenticated"])

    async def test_expired_codes_and_sessions_are_rejected(self):
        with patch.object(auth, "time", wraps=time) as clock:
            clock.time.return_value = time.time() + 901
            await self.request("POST", "auth/setup", dict(self.admin, setupCode=self.code), 403)
        self.code = auth.setup_code()
        await self.initialize_admin()
        with patch.object(auth, "time", wraps=time) as clock:
            clock.time.return_value = time.time() + auth.LIFETIME + 1
            await self.request("GET", "overview", expected=401)
        await self.request("GET", "overview", expected=401)

    async def test_server_password_reset_revokes_admin_session(self):
        await self.initialize_admin()
        new_secret = secrets.token_urlsafe(24)
        with patch.object(auth.getpass, "getpass", return_value=new_secret), patch.object(
                sys, "argv", ["watchtower.auth", "reset-password", self.admin["username"]]):
            auth.main()
        await self.request("GET", "overview", expected=401)
        await self.request("POST", "auth/login", dict(self.admin, password=new_secret))

    async def test_same_origin_writes_and_session_logout(self):
        foreign = {b"origin": b"https://elsewhere.example.invalid"}
        await self.request("POST", "auth/setup", dict(self.admin, name="管理员", setupCode=self.code),
                           403, headers=foreign)
        await self.initialize_admin()
        await self.request("PUT", "settings/prometheus", {"enabled": False}, 403, headers=foreign)
        await self.request("POST", "auth/logout", expected=403, headers={b"sec-fetch-site": b"cross-site"})
        cookie = self.cookie
        await self.request("POST", "auth/logout")
        self.cookie = cookie
        await self.request("GET", "overview", expected=401)
        self.assertFalse((await self.request("GET", "auth/status"))["authenticated"])
        await self.request("POST", "auth/login", self.admin, 403, headers=foreign)
        login = await self.request("POST", "auth/login", self.admin)
        self.assertTrue(login["authenticated"] and self.cookie != cookie)

    async def test_password_change_revokes_all_sessions_and_writes_no_secrets(self):
        await self.initialize_admin()
        first = self.cookie
        await self.request("POST", "auth/login", self.admin)
        second = self.cookie
        self.assertTrue(first != second)
        new_secret = secrets.token_urlsafe(24)
        await self.request("POST", "auth/password", {"currentPassword": new_secret, "newPassword": new_secret}, 400)
        await self.request("POST", "auth/password",
                           {"currentPassword": self.admin["password"], "newPassword": new_secret})
        for cookie in (first, second):
            self.cookie = cookie
            await self.request("GET", "overview", expected=401)
        await self.request("POST", "auth/login", self.admin, 401)
        await self.request("POST", "auth/login", dict(self.admin, password=new_secret))
        public_data = str(await self.request("GET", "audit")) + str(await self.request("GET", "users"))
        self.assertTrue(all(x not in public_data for x in (
            new_secret, self.admin["password"], "passwordHash", "verifier", "salt")))

    async def test_users_validation_and_protected_administrator(self):
        admin = (await self.initialize_admin())["user"]
        for invalid in ({"password": "short"}, {"password": "x" * 129}, {"username": "with space"},
                        {"username": "ab"}, {"role": "invalid"}):
            body = dict(username="another-user", password=secrets.token_urlsafe(24), name="用户", role="查看者")
            await self.request("POST", "users", {**body, **invalid}, 400)
        await self.request("POST", "users", dict(self.admin, username=self.admin["username"].upper(),
                                                  name="重复用户", role="查看者"), 409)
        await self.add_user("member", "查看者")
        path = "users/" + admin["id"]
        await self.request("DELETE", path, expected=409)
        await self.request("PUT", path, {"status": "停用"}, 409)
        await self.request("PUT", path, {"role": "运维人员"}, 409)
        await self.request("PUT", path, {"password": secrets.token_urlsafe(24)}, 400)
        self.assertTrue((await self.request("GET", "auth/status"))["authenticated"])

    async def test_operator_and_viewer_permissions_and_audit_actor(self):
        await self.initialize_admin()
        admin = self.cookie
        path, account = await self.add_user("on-call", "运维人员")
        await self.request("POST", "auth/login", account)
        operator = self.cookie
        for allowed in ("channels", "notifications", "templates", "subscriptions", "middleware-templates"):
            await self.request("GET", allowed)
        await self.request("POST", "rules", {"name": "权限回归", "query": "up", "threshold": 1}, 201,
                           headers={b"x-actor": b"ignored"})
        await self.request("DELETE", "notifications", {"ids": [1]}, 403)
        await self.request("DELETE", "services/missing/runs", {"ids": [1]}, 403)
        await self.request("PUT", "settings/prometheus", {"enabled": False}, 403)
        for forbidden in ("users", "audit"):
            await self.request("GET", forbidden, expected=403)
        self.cookie = admin
        rows = await self.request("GET", "audit")
        self.assertTrue(any("权限回归" in row["subject"] and row["actor"] == account["username"] for row in rows))
        await self.request("PUT", path, {"role": "查看者"})
        self.cookie = operator
        await self.request("GET", "channels", expected=401)
        await self.request("POST", "auth/login", account)
        with db.transaction() as store:
            store.put("service", dict(id="private", name="业务名称", url="https://fixture.example.invalid",
                                      testYaml="case contents", enabled=False))
        for allowed in ("rules", "alerts", "metrics/history"):
            await self.request("GET", allowed)
        settings = await self.request("GET", "settings/prometheus")
        self.assertEqual(set(settings), {"enabled", "cpu", "memory", "disk", "label"})
        templates = await self.request("GET", "rules/templates")
        cpu = settings["cpu"] or next(t["query"] for t in templates if t["id"] == "cpu_usage")
        with patch.object(main.monitor, "query", return_value={"ok": True}) as query:
            await self.request("GET", "prometheus/query", expected=403, query={"query": "custom_metric"})
            query.assert_not_called()
            await self.request("GET", "prometheus/query", query={"query": cpu})
            query.assert_called_once()
        for items in (await self.request("GET", "services"), (await self.request("GET", "overview"))["services"]):
            service = next(row for row in items if row["id"] == "private")
            self.assertEqual(service["name"], "业务名称")
            self.assertFalse({"testYaml", "url"} & service.keys())
        for forbidden in ("users", "audit", "channels", "templates", "channels/presets", "subscriptions",
                          "notifications", "services/private/runs"):
            await self.request("GET", forbidden, expected=403)
        await self.request("POST", "rules", {}, 403)
        await self.request("POST", "services/private/run", expected=403)
        await self.request("POST", "alerts/missing/ack", expected=403)

    async def test_disabled_reset_and_deleted_accounts_lose_access(self):
        await self.initialize_admin()
        admin = self.cookie
        path, account = await self.add_user("reader", "查看者")
        new_secret = secrets.token_urlsafe(24)
        for update in ({"password": new_secret}, {"status": "停用"}, None):
            await self.request("POST", "auth/login", account)
            reader = self.cookie
            self.cookie = admin
            if update:
                await self.request("PUT", path, update)
            else:
                await self.request("DELETE", path, expected=204)
            self.cookie = reader
            await self.request("GET", "overview", expected=401)
            await self.request("POST", "auth/login", account, 401)
            self.cookie = admin
            if update and "status" in update:
                await self.request("PUT", path, {"status": "正常"})
            account["password"] = new_secret

    async def test_legacy_profile_is_preserved_without_implicit_login(self):
        legacy = dict(id="legacy", username="legacy", name="原有用户", email="legacy@example.invalid",
                      status="正常", role="管理员", password=secrets.token_urlsafe(24), hasPassword=True)
        with db.transaction() as store:
            store.put("user", legacy)
        db.initialize()
        self.assertFalse((await self.request("GET", "auth/status"))["configured"])
        await self.initialize_admin()
        users = await self.request("GET", "users")
        profile = next(u for u in users if u["id"] == "legacy")
        self.assertEqual(profile["email"], legacy["email"])
        self.assertFalse(profile["hasPassword"])
        self.assertFalse("password" in profile)
        self.cookie = b""
        await self.request("POST", "auth/login", {"username": "legacy", "password": legacy["password"]}, 401)
