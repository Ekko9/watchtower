import sqlite3
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from fastapi import HTTPException
from starlette.requests import Request

from watchtower import records
from watchtower.db import Store


def make_request(actor="records-test"):
    return Request({"type": "http", "headers": [(b"x-actor", b"ignored")],
                    "state": {"user": {"username": actor, "role": "管理员"}}})


class RecordsTests(unittest.TestCase):
    def setUp(self):
        self.connection = sqlite3.connect(":memory:")
        self.connection.row_factory = sqlite3.Row
        self.store = Store(self.connection)
        self.store.execute(
            "CREATE TABLE managed_item(kind VARCHAR(32),id VARCHAR(100),payload LONGTEXT,"
            "PRIMARY KEY(kind,id))"
        )
        self.store.execute(
            "CREATE TABLE audit_log(id INTEGER PRIMARY KEY AUTOINCREMENT,at VARCHAR(40),"
            "actor VARCHAR(100),action VARCHAR(40),subject VARCHAR(300),detail VARCHAR(1000))"
        )
        self.store.execute(
            "CREATE TABLE probe_runs(id INTEGER PRIMARY KEY AUTOINCREMENT,service_id VARCHAR(100),"
            "started VARCHAR(40),finished VARCHAR(40),source VARCHAR(10),status VARCHAR(10),"
            "latency INTEGER,http_status INTEGER,detail VARCHAR(300))"
        )
        self.store.put("service", {"id": "svc-a", "name": "业务 A", "engine": "httprunner"})
        self.store.put("service", {"id": "svc-b", "name": "业务 B", "engine": "httprunner"})
        self.connection.commit()

        @contextmanager
        def isolated_transaction():
            try:
                yield self.store
                self.connection.commit()
            except BaseException:
                self.connection.rollback()
                raise

        self.transaction_patch = patch.object(records, "transaction", isolated_transaction)
        self.transaction_patch.start()
        self.addCleanup(self.transaction_patch.stop)
        self.addCleanup(self.connection.close)

    def add_audit(self, action, subject, detail="detail", actor="operator"):
        self.store.execute(
            "INSERT INTO audit_log(at,actor,action,subject,detail) VALUES(?,?,?,?,?)",
            "2026-12-21T10:00:00Z", actor, action, subject, detail,
        )
        self.connection.commit()

    def add_run(self, service_id, detail, latency=100):
        self.store.execute(
            "INSERT INTO probe_runs(service_id,started,finished,source,status,latency,http_status,detail) "
            "VALUES(?,?,?,?,?,?,?,?)", service_id, "2026-12-21T10:00:00Z", "2026-12-21T10:00:01Z",
            "手动", "正常", latency, 200, detail,
        )
        self.connection.commit()
        return self.store.execute("SELECT last_insert_rowid() AS id")[0]["id"]

    def test_pagination_search_and_legacy_array_api(self):
        for index in range(5):
            self.add_audit("配置变更", f"对象-{index}", f"needle-{index}")

        page = records.audit(page=2, pageSize=2)
        self.assertEqual(page["total"], 5)
        self.assertEqual(page["page"], 2)
        self.assertEqual(page["pageSize"], 2)
        self.assertEqual(len(page["items"]), 2)
        self.assertEqual(page["items"][0]["subject"], "对象-2")

        searched = records.audit(page=1, pageSize=10, q="NEEDLE-4")
        self.assertEqual(searched["total"], 1)
        self.assertEqual(searched["items"][0]["subject"], "对象-4")

        legacy = records.audit(page=None, limit=3)
        self.assertIsInstance(legacy, list)
        self.assertEqual(len(legacy), 3)
        self.assertEqual(legacy[0]["subject"], "对象-4")

    def test_notifications_search_and_legacy_array_api_are_scoped(self):
        self.add_audit("通知成功", "邮件渠道", "delivered")
        self.add_audit("通知失败", "短信渠道", "timeout")
        self.add_audit("探测", "业务 A", "not a notification")

        page = records.notifications(page=1, pageSize=10, q="timeout")
        self.assertEqual(page["total"], 1)
        self.assertEqual(page["items"][0]["action"], "通知失败")

        legacy = records.notifications(page=None)
        self.assertEqual(len(legacy), 2)
        self.assertTrue(all(row["action"] in {"通知成功", "通知失败"} for row in legacy))

    def test_runs_are_scoped_and_old_array_response_remains_available(self):
        self.add_run("svc-a", "A first")
        self.add_run("svc-a", "A second")
        self.add_run("svc-b", "B only")

        page = records.runs("svc-a", page=1, pageSize=1, q="second")
        self.assertEqual(page["total"], 1)
        self.assertEqual(page["items"][0]["detail"], "A second")

        legacy = records.runs("svc-a", page=None)
        self.assertEqual(len(legacy), 2)
        self.assertTrue(all(row["service_id"] == "svc-a" for row in legacy))

        with self.assertRaises(HTTPException) as missing:
            records.runs("missing", page=1)
        self.assertEqual(missing.exception.status_code, 404)

    def test_batch_delete_leaves_audit_trail(self):
        first = self.add_run("svc-a", "remove first")
        second = self.add_run("svc-a", "remove second")
        keep = self.add_run("svc-a", "keep")

        result = records.delete_runs("svc-a", make_request("alice"), {"ids": [first, second]})
        self.assertEqual(result, {"deleted": 2})
        remaining = records.runs("svc-a", page=None)
        self.assertEqual([row["id"] for row in remaining], [keep])
        log = self.store.execute(
            "SELECT * FROM audit_log WHERE action='删除记录' ORDER BY id DESC LIMIT 1"
        )[0]
        self.assertEqual(log["actor"], "alice")
        self.assertIn("执行记录 · 业务 A", log["subject"])
        self.assertIn(str(first), log["detail"])
        self.assertIn(str(second), log["detail"])

    def test_notification_and_audit_batch_delete_are_scoped(self):
        self.add_audit("通知成功", "mail", "one")
        notification_id = self.store.execute("SELECT last_insert_rowid() AS id")[0]["id"]
        self.add_audit("普通操作", "settings", "two")
        audit_id = self.store.execute("SELECT last_insert_rowid() AS id")[0]["id"]

        with self.assertRaises(HTTPException) as cross_scope:
            records.delete_notifications(make_request(), {"ids": [audit_id]})
        self.assertEqual(cross_scope.exception.status_code, 409)

        result = records.delete_notifications(make_request("bob"), {"ids": [notification_id]})
        self.assertEqual(result, {"deleted": 1})
        self.assertEqual(records.notifications(page=None), [])

        result = records.delete_audit(make_request("carol"), {"ids": [audit_id]})
        self.assertEqual(result, {"deleted": 1})
        logs = self.store.execute("SELECT action,actor FROM audit_log ORDER BY id")
        self.assertEqual(logs[-2]["action"], "删除记录")
        self.assertEqual(logs[-2]["actor"], "bob")
        self.assertEqual(logs[-1]["action"], "删除记录")
        self.assertEqual(logs[-1]["actor"], "carol")

    def test_cross_service_delete_is_rejected_without_partial_delete(self):
        foreign = self.add_run("svc-b", "foreign")
        with self.assertRaises(HTTPException) as cross_scope:
            records.delete_runs("svc-a", make_request(), {"ids": [foreign]})
        self.assertEqual(cross_scope.exception.status_code, 409)
        self.assertEqual(len(records.runs("svc-b", page=None)), 1)
        self.assertEqual(self.store.execute("SELECT COUNT(*) AS n FROM audit_log")[0]["n"], 0)

    def test_invalid_batch_ids_are_rejected(self):
        with self.assertRaises(HTTPException) as invalid:
            records.delete_audit(make_request(), {"ids": [0, "1"]})
        self.assertEqual(invalid.exception.status_code, 400)

        with self.assertRaises(HTTPException) as empty:
            records.delete_audit(make_request(), {"ids": []})
        self.assertEqual(empty.exception.status_code, 400)


if __name__ == "__main__":
    unittest.main()
