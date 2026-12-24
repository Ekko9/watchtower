"""Regression tests for Linux service-only upgrades."""

import importlib.util
import sys
import tempfile
import types
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SETUP_PATH = ROOT / "deploy/linux/setup_linux.py"

# setup_linux is only run on Linux, while the build and unit tests also run on
# Windows. These modules are used only by install-time code, not by these tests.
sys.modules.setdefault("grp", types.ModuleType("grp"))
sys.modules.setdefault("pwd", types.ModuleType("pwd"))
SPEC = importlib.util.spec_from_file_location("watchtower_linux_setup", SETUP_PATH)
SETUP = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(SETUP)


class LinuxUpgradeTests(unittest.TestCase):
    def test_self_check_rejects_non_temporary_database_before_setup(self):
        temp_db = str(SETUP.WORK / "probe.sqlite3")
        invalid_envs = [
            {},
            {"WATCH_SQLITE": "/opt/watch/data/watchtower.sqlite3"},
            {"WATCH_SQLITE": temp_db, "WATCH_MYSQL_FILE": "/opt/watch/mysql.json"},
            {"WATCH_SQLITE": temp_db, "WATCH_DB_TYPE": "mysql"},
        ]
        with patch.object(SETUP, "request") as request, patch.object(SETUP, "call") as call:
            for env in invalid_envs:
                with self.subTest(env=env), self.assertRaisesRegex(RuntimeError, "临时 SQLite"):
                    SETUP.self_check_session(8080, env)
            request.assert_not_called()
            call.assert_not_called()

    def test_service_health_checks_never_set_up_an_account(self):
        replies = [{"status": "UP", "database": "MySQL"}, b"WATCHTOWER", b"x" * 501]
        with patch.object(SETUP, "request", side_effect=replies) as request:
            SETUP.check_health(8080, "MySQL")
        self.assertEqual([c.args for c in request.call_args_list], [
            (8080, "/api/health"), (8080, "/"), (8080, "/static/theme.css"),
        ])

    def _upgrade_fixture(self, root, database="MySQL"):
        live = root / "python"
        stage = root / "stage"
        base = root / "opt-watch"
        live.mkdir()
        stage.mkdir()
        unit = root / "watchalert.service"
        unit.write_text(
            "WorkingDirectory=/opt/watch/python\n"
            "ExecStart=/opt/watch/python/runtime/bin/python3.12\n", encoding="utf-8"
        )
        mysql = root / "mysql.json"
        mysql.write_text("{}", encoding="utf-8")
        cfg = root / "watchtower.env"
        database_setting = (
            f"WATCH_MYSQL_FILE={mysql}" if database == "MySQL"
            else f"WATCH_SQLITE={base / 'data' / 'watchtower.sqlite3'}"
        )
        cfg.write_text(f"WATCH_PORT=18080\n{database_setting}\n", encoding="utf-8")
        return live, stage, base, unit, mysql, cfg

    def test_upgrade_does_not_call_database_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live, stage, base, unit, mysql, cfg = self._upgrade_fixture(root)
            events = []

            def ctl(*args, **kwargs):
                events.append(args[0])
                return SimpleNamespace(returncode=0)

            with patch.object(SETUP, "LIVE", live), patch.object(SETUP, "STAGE", stage), \
                    patch.object(SETUP, "BASE", base), patch.object(SETUP, "UNIT", unit), \
                    patch.object(SETUP, "MYSQL", mysql), patch.object(SETUP, "CFG", cfg), \
                    patch.object(SETUP, "STAMP", "test"), patch.object(SETUP, "ctl", side_effect=ctl), \
                    patch.object(SETUP, "check_health"), \
                    patch.object(SETUP, "backup_database", side_effect=AssertionError("upgrade tried to back up database"), create=True) as backup:
                SETUP.upgrade()

            backup.assert_not_called()
            self.assertEqual(events, ["is-active", "stop", "start", "is-active"])
            self.assertTrue(live.is_dir())
            self.assertFalse(stage.exists())

    def test_sqlite_upgrade_switches_service_without_database_backup(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            live, stage, base, unit, mysql, cfg = self._upgrade_fixture(root, "SQLite")
            events = []

            def ctl(*args, **kwargs):
                events.append(args[0])
                return SimpleNamespace(returncode=0)

            with patch.object(SETUP, "LIVE", live), patch.object(SETUP, "STAGE", stage), \
                    patch.object(SETUP, "BASE", base), patch.object(SETUP, "UNIT", unit), \
                    patch.object(SETUP, "MYSQL", mysql), patch.object(SETUP, "CFG", cfg), \
                    patch.object(SETUP, "STAMP", "test"), patch.object(SETUP, "ctl", side_effect=ctl), \
                    patch.object(SETUP, "check_health"), \
                    patch.object(SETUP, "backup_database", side_effect=AssertionError("upgrade tried to back up database"), create=True) as backup:
                SETUP.upgrade()

            backup.assert_not_called()
            self.assertEqual(events, ["is-active", "stop", "start", "is-active"])
            self.assertTrue(live.is_dir())
            self.assertFalse(stage.exists())


if __name__ == "__main__":
    unittest.main()
