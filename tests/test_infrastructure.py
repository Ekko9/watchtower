import sqlite3
import unittest
from contextlib import contextmanager
from unittest.mock import patch

from fastapi import HTTPException
from starlette.requests import Request

from watchtower import infrastructure as infra, monitor
from watchtower.db import Store


def request(actor="测试者"):
    return Request({"type": "http", "headers": [(b"x-actor", actor.encode())]})


class InfrastructureTests(unittest.TestCase):
    def test_middleware_groups_instances_and_separates_reachability(self):
        template = dict(id="mysql", name="MySQL", detail="数据库连接",
                        jobPattern="mysql", labels={})
        result = {
            "ok": True,
            "data": [
                {"metric": {"job": "mysql", "instance": "db-1"}, "value": [1, "1"]},
                {"metric": {"job": "mysql", "instance": "db-2"}, "value": [1, "0"]},
                {"metric": {"job": "node", "instance": "host-1"}, "value": [1, "1"]},
            ],
        }
        card = infra._middleware(template, result,
                                 {("mysql", "db-1"): True, ("mysql", "db-2"): False})
        self.assertEqual(card["healthy"], 1)
        self.assertEqual(card["total"], 2)
        self.assertEqual(card["ratio"], 0.5)
        self.assertEqual(card["instances"], [
            {"instance": "db-1", "healthy": True, "reachable": True},
            {"instance": "db-2", "healthy": False, "reachable": False},
        ])
        self.assertTrue(card["reachable"])

    def test_custom_labels_and_unknown_type_are_supported(self):
        template = dict(id="custom_queue", name="业务队列", detail="自定义 exporter",
                        labels={"middleware": "queue", "environment": "prod"})
        result = {"ok": True, "data": [
            {"metric": {"job": "custom", "instance": "q-1", "middleware": "queue",
                        "environment": "prod"}, "value": [1, "1"]},
            {"metric": {"job": "custom", "instance": "q-2", "middleware": "queue",
                        "environment": "test"}, "value": [1, "1"]},
        ]}
        card = infra._middleware(template, result, {})
        self.assertEqual(card["name"], "业务队列")
        self.assertEqual(card["total"], 1)
        self.assertEqual(card["instances"][0]["instance"], "q-1")
        self.assertIsNone(card["instances"][0]["reachable"])

    def test_network_merges_metrics_and_keeps_missing_values_null(self):
        rows = {
            "rx": {"ok": True, "data": [{"metric": {"job": "node", "instance": "n1"},
                                            "value": [1, "100.5"]}]},
            "tx": {"ok": True, "data": [{"metric": {"job": "node", "instance": "n1"},
                                            "value": [1, "200"]}]},
            "tcp": {"ok": True, "data": [{"metric": {"job": "node", "instance": "n2"},
                                             "value": [1, "7"]}]},
        }
        self.assertEqual(infra._network(rows, {("node", "n1"): True}), [
            {"instance": "n1", "rx": 100.5, "tx": 200.0, "tcp": None, "reachable": True},
            {"instance": "n2", "rx": None, "tx": None, "tcp": 7.0, "reachable": None},
        ])

    def test_unknown_jobs_auto_appear_but_infrastructure_jobs_are_suppressed(self):
        rows = [
            ({"job": "node", "instance": "host-1"}, 1),
            ({"job": "prometheus", "instance": "prom-1"}, 1),
            ({"job": "my-queue-exporter", "instance": "queue-1"}, 1),
        ]
        cards = infra._unknown_cards(rows, list(infra.BUILTIN_TEMPLATES))
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["name"], "my-queue-exporter")
        self.assertFalse(cards[0]["healthAvailable"])
        self.assertEqual(cards[0]["instances"][0]["healthy"], None)
        self.assertTrue(cards[0]["instances"][0]["reachable"])

        down = infra._unknown_cards([({"job": "custom-db", "instance": "db-1"}, 0)], [])
        self.assertFalse(down[0]["reachable"])

    def test_up_backfill_respects_job_pattern_and_label_filters(self):
        template = dict(id="custom", name="Custom", detail="custom", query="custom_up",
                        jobPattern="^custom$", labels={"environment": "prod"})
        result = {"ok": True, "data": [{"metric": {"job": "custom", "instance": "one",
                                                       "environment": "prod"}, "value": [1, "1"]}]}
        # ``up`` does not carry environment=prod, so instance two must not be
        # injected into this filtered template.
        card = infra._middleware(template, result,
                                  {("custom", "one"): True, ("custom", "two"): True,
                                   ("other", "three"): True})
        self.assertEqual([item["instance"] for item in card["instances"]], ["one"])

    def test_snapshot_cache_avoids_query_storm(self):
        templates = [dict(id="mysql", name="MySQL", detail="数据库连接", query="mysql_up",
                          enabled=True, builtin=True, jobPattern="mysql", labels={})]
        values = {
            "up": {"ok": True, "data": [{"metric": {"job": "mysql", "instance": "db"}, "value": [1, "1"]}]},
            "mysql_up": {"ok": True, "data": [{"metric": {"job": "mysql", "instance": "db"}, "value": [1, "1"]}]},
        }
        calls = []

        def query(_cfg, expression):
            calls.append(expression)
            if expression in values:
                return values[expression]
            return {"ok": True, "data": []}

        infra._invalidate()
        with patch.object(infra, "_ensure_templates", return_value=templates), \
                patch.object(infra.monitor, "config", return_value={"enabled": True, "url": "http://prom"}), \
                patch.object(infra.monitor, "query", side_effect=query):
            first = infra._snapshot()
            second = infra._snapshot()
        self.assertEqual(first, second)
        self.assertEqual(len(calls), 5)  # up, one middleware query, and three network queries
        self.assertEqual(first["middleware"][0]["ratio"], 1.0)

    def test_snapshot_keeps_each_host_instance_for_dashboard_selection(self):
        """The dashboard needs one target and one network row per host.

        This guards the infrastructure API against accidentally returning a
        cluster-level aggregate.  The frontend uses these instance labels to
        match the per-host CPU, memory and disk PromQL series.
        """
        values = {
            "up": {"ok": True, "data": [
                {"metric": {"job": "node", "instance": "host-a:9100"}, "value": [1, "1"]},
                {"metric": {"job": "node", "instance": "host-b:9100"}, "value": [1, "0"]},
            ]},
            monitor.NETWORK_QUERIES["rx"]: {"ok": True, "data": [
                {"metric": {"job": "node", "instance": "host-a:9100"}, "value": [1, "12"]},
                {"metric": {"job": "node", "instance": "host-b:9100"}, "value": [1, "34"]},
            ]},
            monitor.NETWORK_QUERIES["tx"]: {"ok": True, "data": [
                {"metric": {"job": "node", "instance": "host-a:9100"}, "value": [1, "56"]},
            ]},
            monitor.NETWORK_QUERIES["tcp"]: {"ok": True, "data": [
                {"metric": {"job": "node", "instance": "host-b:9100"}, "value": [1, "7"]},
            ]},
        }

        def query(_cfg, expression):
            return values.get(expression, {"ok": True, "data": []})

        infra._invalidate()
        with patch.object(infra, "_ensure_templates", return_value=[]), \
                patch.object(infra.monitor, "config", return_value={"enabled": True, "url": "http://prom"}), \
                patch.object(infra.monitor, "query", side_effect=query):
            result = infra._snapshot()

        self.assertEqual(
            [(item["instance"], item["healthy"]) for item in result["targets"]],
            [("host-a:9100", True), ("host-b:9100", False)],
        )
        self.assertEqual(
            [(item["instance"], item["rx"], item["tx"], item["tcp"], item["reachable"])
             for item in result["network"]],
            [("host-a:9100", 12.0, 56.0, None, True),
             ("host-b:9100", 34.0, None, 7.0, False)],
        )

    def test_unreachable_prometheus_stops_after_up_query(self):
        templates = [dict(id="mysql", name="MySQL", detail="数据库连接", query="mysql_up",
                          enabled=True, builtin=True, labels={})]
        infra._invalidate()
        with patch.object(infra, "_ensure_templates", return_value=templates), \
                patch.object(infra.monitor, "config", return_value={"enabled": True, "url": "http://prom"}), \
                patch.object(infra.monitor, "query", return_value={"ok": False}) as query:
            result = infra._snapshot()
        self.assertEqual(query.call_count, 1)
        self.assertEqual(result, {"reachable": False, "middleware": [], "network": [],
                                  "targets": [], "errors": ["prometheus"]})

    def test_templates_persist_override_and_restore_builtin(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        store = Store(conn)
        store.execute("CREATE TABLE managed_item(kind VARCHAR(32),id VARCHAR(100),payload LONGTEXT,PRIMARY KEY(kind,id))")
        store.execute("CREATE TABLE audit_log(id INTEGER PRIMARY KEY AUTOINCREMENT,at VARCHAR(40),actor VARCHAR(100),action VARCHAR(40),subject VARCHAR(300),detail VARCHAR(1000))")

        @contextmanager
        def transaction():
            yield store
            conn.commit()

        with patch.object(infra, "transaction", transaction):
            templates = infra._ensure_templates()
            original = next(item for item in templates if item["id"] == "mysql")
            updated = infra.update_template("mysql", request(), {"name": "MySQL 生产", "enabled": False})
            self.assertEqual(updated["name"], "MySQL 生产")
            self.assertFalse(updated["enabled"])
            restored = infra.delete_template("mysql", request())
            self.assertEqual(restored["name"], original["name"])
            self.assertTrue(restored["enabled"])
            custom = infra.create_template(request(), {"id": "my_queue", "name": "业务队列",
                                                       "detail": "队列", "query": "queue_up",
                                                       "enabled": True})
            self.assertFalse(custom["builtin"])
            self.assertEqual(infra.delete_template("my_queue", request()), None)
            with self.assertRaises(HTTPException):
                infra.create_template(request(), {"id": "my_queue", "name": "", "query": "x"})
        audit = store.execute("SELECT action FROM audit_log")
        self.assertEqual([row["action"] for row in audit], ["编辑", "恢复", "创建", "删除"])
        conn.close()


if __name__ == "__main__":
    unittest.main()
