"""Storage compatible with the existing MySQL schema. SQLite for local runs."""
import base64
import binascii
import json
import os
import sqlite3
import ssl
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

import pymysql

ROOT = Path(__file__).resolve().parent
LOCK = threading.RLock()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def mysql_config():
    """Prefer the explicit Compose backend. Keep file-based native deployments compatible."""
    backend = os.getenv("WATCH_DB_TYPE")
    if backend is None:
        path = os.getenv("WATCH_MYSQL_FILE")
        return json.loads(Path(path).read_text(encoding="utf8")) if path else None
    backend = backend.strip().lower()
    if backend == "sqlite":
        return None
    if backend != "mysql":
        raise ValueError("DB_TYPE 只能是 sqlite 或 mysql")
    cfg = {}
    for field, key in (("host", "DB_HOST"), ("database", "DB_NAME"), ("user", "DB_USER"),
                       ("password", "DB_PASSWORD")):
        value = os.getenv("WATCH_" + key, "")
        if field != "password":
            value = value.strip()
        if not value:
            raise ValueError(f"MySQL 模式需要在 .env 中填写 {key}")
        cfg[field] = value
    port = os.getenv("WATCH_DB_PORT", "3306").strip()
    if not port.isascii() or not port.isdigit() or not 1 <= len(port) <= 5 or not 1 <= int(port) <= 65535:
        raise ValueError("DB_PORT 应为 1 至 65535 的整数")
    cfg["port"] = int(port)
    # A custom CA enables verified TLS without mounting a separate PEM file.
    ca = os.getenv("WATCH_DB_SSL_CA_BASE64", "").strip()
    if ca:
        try:
            pem = base64.b64decode(ca, validate=True).decode("ascii")
            cfg["ssl"] = ssl.create_default_context(cadata=pem)
        except (binascii.Error, ValueError, ssl.SSLError):
            raise ValueError("DB_SSL_CA_BASE64 应填写 MySQL CA 证书 PEM 文件的单行 Base64") from None
    return cfg


def initial_prometheus_url():
    url = os.getenv("WATCH_PROMETHEUS_URL", "").strip().rstrip("/")
    if url:
        try:
            parts = urlsplit(url)
            if (parts.scheme not in ("http", "https") or not parts.hostname or parts.username is not None
                    or parts.query or parts.fragment or parts.port == 0 or any(c.isspace() for c in url)):
                raise ValueError()
        except ValueError:
            raise ValueError("PROMETHEUS_URL 请填写不带凭据和查询参数的 HTTP(S) 根地址") from None
    return url


def connect():
    cfg = mysql_config()
    if cfg is not None:
        return pymysql.connect(**cfg, charset="utf8mb4", connect_timeout=5, read_timeout=10,
                               write_timeout=10, cursorclass=pymysql.cursors.DictCursor)
    path = Path(os.environ.get("WATCH_SQLITE", "data/watchtower.sqlite3"))
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=8)
    db.row_factory = sqlite3.Row
    return db


class Store:
    def __init__(self, connection):
        self.conn = connection
        self.mysql = isinstance(connection, pymysql.connections.Connection)

    def execute(self, sql, *params):
        with_cursor = self.conn.cursor()
        try:
            with_cursor.execute(sql.replace("?", "%s") if self.mysql else sql, params)
            return [dict(row) for row in with_cursor.fetchall()] if with_cursor.description else []
        finally:
            with_cursor.close()

    def items(self, kind):
        return [dict(json.loads(row["payload"]), id=row["id"]) for row in self.execute(
            "SELECT id,payload FROM managed_item WHERE kind=? ORDER BY id", kind)]

    def get(self, kind, key):
        rows = self.execute("SELECT payload FROM managed_item WHERE kind=? AND id=?", kind, key)
        return dict(json.loads(rows[0]["payload"]), id=key) if rows else None

    def put(self, kind, item):
        suffix = ("ON DUPLICATE KEY UPDATE payload=VALUES(payload)" if self.mysql else
                  "ON CONFLICT(kind,id) DO UPDATE SET payload=excluded.payload")
        self.execute("INSERT INTO managed_item(kind,id,payload) VALUES(?,?,?) " + suffix,
                     kind, item["id"], json.dumps(item, separators=(",", ":"), ensure_ascii=False, allow_nan=False))

    def remove(self, kind, key):
        self.execute("DELETE FROM managed_item WHERE kind=? AND id=?", kind, key)

    def log(self, action, subject, detail="", actor="系统"):
        self.execute("INSERT INTO audit_log(at,actor,action,subject,detail) VALUES(?,?,?,?,?)",
                     now(), actor[:100], action[:40], subject[:300], detail[:1000])

    def record_run(self, key, started, manual, result):
        detail = (result.get("testOutput") or result.get("error") or "").strip()[:300]
        self.execute("INSERT INTO probe_runs(service_id,started,finished,source,status,latency,http_status,detail) "
                     "VALUES(?,?,?,?,?,?,?,?)", key, started, result["lastProbe"], "手动" if manual else "定时",
                     result["status"], result["latency"], result.get("httpStatus"), detail)
        oldest = self.execute("SELECT id FROM probe_runs WHERE service_id=? ORDER BY id DESC LIMIT 1 OFFSET 199", key)
        if oldest:
            self.execute("DELETE FROM probe_runs WHERE service_id=? AND id<?", key, oldest[0]["id"])

    def history(self, key, count=48):
        return self.execute("SELECT sample_time AS time,sample_value AS value FROM metric_sample "
                            "WHERE name=? ORDER BY id DESC LIMIT ?", key, count)[::-1]

    def probe_history(self, engine="httprunner", count=48):
        service_ids = [service["id"] for service in self.items("service")
                       if service.get("engine", "http") == engine]
        if not service_ids:
            return []
        placeholders = ",".join("?" for _ in service_ids)
        return self.execute(
            f"SELECT finished AS time,latency AS value FROM probe_runs "
            f"WHERE service_id IN ({placeholders}) AND latency IS NOT NULL "
            "ORDER BY id DESC LIMIT ?", *service_ids, count)[::-1]


@contextmanager
def transaction():
    # One worker per deployment. Network I/O is performed outside transactions.
    with LOCK:
        conn = connect()
        try:
            yield Store(conn)
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        finally:
            conn.close()


def initialize():
    with transaction() as db:
        auto = "BIGINT AUTO_INCREMENT PRIMARY KEY" if db.mysql else "INTEGER PRIMARY KEY AUTOINCREMENT"
        db.execute("CREATE TABLE IF NOT EXISTS managed_item(kind VARCHAR(32) NOT NULL,id VARCHAR(100) NOT NULL,"
                   "payload LONGTEXT NOT NULL,PRIMARY KEY(kind,id))")
        db.execute(f"CREATE TABLE IF NOT EXISTS audit_log(id {auto},at VARCHAR(40),actor VARCHAR(100),"
                   "action VARCHAR(40),subject VARCHAR(300),detail VARCHAR(1000))")
        db.execute(f"CREATE TABLE IF NOT EXISTS metric_sample(id {auto},sample_time VARCHAR(40),"
                   "name VARCHAR(100),sample_value DOUBLE)")
        index = ", INDEX probe_case(service_id,id)" if db.mysql else ""
        db.execute(f"CREATE TABLE IF NOT EXISTS probe_runs(id {auto},service_id VARCHAR(100) NOT NULL,"
                   "started VARCHAR(40),finished VARCHAR(40),source VARCHAR(10),status VARCHAR(10),"
                   f"latency INTEGER,http_status INTEGER,detail VARCHAR(300){index})")
        if not db.mysql:
            db.execute("CREATE INDEX IF NOT EXISTS probe_case ON probe_runs(service_id,id)")
            db.execute("BEGIN IMMEDIATE")
        else:
            # Lock a stable row before the first consistent read, including on an empty database.
            db.execute("INSERT INTO managed_item(kind,id,payload) VALUES('auth','bootstrap','{}') "
                       "ON DUPLICATE KEY UPDATE id=id")
        if not db.get("settings", "prometheus"):
            defaults = json.loads((ROOT / "defaults.json").read_text(encoding="utf8"))
            prom_url = initial_prometheus_url()
            for kind, items in defaults.items():
                for item in items:
                    if not db.get(kind, item["id"]):
                        if kind == "settings" and item["id"] == "prometheus" and prom_url:
                            item.update(enabled=True, url=prom_url)
                        db.put(kind, item)
            db.log("初始化", "Watchtower", "已加载默认模板")
        if not db.get("settings", "python-v1"):
            db.put("template", dict(id="standard", name="告警详情", title="{title}",
                                   body="{message}\n级别：{severity}\n时间：{time}"))
            db.put("template", dict(id="brief", name="简洁通知", title="{title}", body="{target} · {value} · {time}"))
            db.put("settings", {"id": "python-v1"})
        from .notifications import upgrade_templates
        upgrade_templates(db)
        from .auth import ensure_default_admin
        ensure_default_admin(db)
