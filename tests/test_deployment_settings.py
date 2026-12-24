import base64
import json
import os
from pathlib import Path
import ssl
import tempfile
import unittest
from unittest.mock import patch

from watchtower import db


class DeploymentSettingsTests(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, clear=True))

    def test_mysql_preserves_password_and_passes_integer_port(self):
        os.environ.update(WATCH_DB_TYPE="mysql", WATCH_DB_HOST="mysql.example.invalid",
                          WATCH_DB_PORT="3307", WATCH_DB_NAME="test", WATCH_DB_USER="local",
                          WATCH_DB_PASSWORD=" foo# $test & ! ")
        with patch.object(db.pymysql, "connect") as connect:
            db.connect()
        params = connect.call_args.kwargs
        self.assertEqual(params["port"], 3307)
        self.assertEqual(params["password"], os.environ["WATCH_DB_PASSWORD"])
        self.assertEqual(params["database"], "test")

    def test_invalid_mysql_never_falls_back_to_sqlite(self):
        os.environ["WATCH_DB_TYPE"] = "myslq"
        with self.assertRaisesRegex(ValueError, "DB_TYPE"):
            db.connect()
        os.environ["WATCH_DB_TYPE"] = "mysql"
        with self.assertRaisesRegex(ValueError, "DB_HOST"):
            db.connect()
        os.environ.update(WATCH_DB_HOST="mysql.example.invalid", WATCH_DB_NAME="test",
                          WATCH_DB_USER="local", WATCH_DB_PASSWORD="example")
        for port in ("", "0", "65536", "aaa", "-1"):
            os.environ["WATCH_DB_PORT"] = port
            with self.assertRaisesRegex(ValueError, "DB_PORT"):
                db.connect()

    def test_mysql_ca_enforces_hostname_and_certificate_verification(self):
        import certifi
        # A single public CA, not the full trust store (Windows environment limit).
        cert = Path(certifi.where()).read_bytes().split(b"-----END CERTIFICATE-----", 1)[0]
        ca = base64.b64encode(cert + b"-----END CERTIFICATE-----\n").decode("ascii")
        os.environ.update(WATCH_DB_TYPE="mysql", WATCH_DB_HOST="mysql.example.invalid",
                          WATCH_DB_NAME="test", WATCH_DB_USER="tester", WATCH_DB_PASSWORD="example",
                          WATCH_DB_SSL_CA_BASE64=ca)
        context = db.mysql_config()["ssl"]
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)
        for bad in ("not-base64", "dGVzdA=="):
            os.environ["WATCH_DB_SSL_CA_BASE64"] = bad
            with self.assertRaisesRegex(ValueError, "DB_SSL_CA_BASE64"):
                db.mysql_config()

    def test_native_mysql_file_still_works(self):
        with tempfile.TemporaryDirectory() as folder:
            file = Path(folder) / "mysql.json"
            file.write_text(json.dumps({"host": "mysql.example.invalid", "port": 3306}))
            os.environ["WATCH_MYSQL_FILE"] = str(file)
            self.assertEqual(db.mysql_config()["host"], "mysql.example.invalid")
            os.environ["WATCH_DB_TYPE"] = "sqlite"
            self.assertIsNone(db.mysql_config())

    def test_prometheus_seed_does_not_override_saved_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            os.environ.update(WATCH_DB_TYPE="sqlite", WATCH_SQLITE=str(Path(folder) / "database"),
                              WATCH_PROMETHEUS_URL="http://prometheus.example.invalid:9090/")
            db.initialize()
            with db.transaction() as store:
                cfg = store.get("settings", "prometheus")
                self.assertEqual(cfg["url"], "http://prometheus.example.invalid:9090")
                self.assertTrue(cfg["enabled"])
                cfg.update(enabled=False, url="")
                store.put("settings", cfg)
            db.initialize()
            with db.transaction() as store:
                self.assertEqual(store.get("settings", "prometheus"), cfg)
