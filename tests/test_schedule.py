import unittest
import tempfile
import os
from datetime import datetime, timedelta
from unittest.mock import patch

from watchtower import schedule, monitor
from watchtower.db import initialize, transaction, now
from watchtower.probe import check_case


class ScheduleTests(unittest.TestCase):
    def setUp(self):
        self.start = datetime(2026, 1, 1, 6, 30, tzinfo=schedule.BJ)
        self.day = dict(enabled=True, windowStart="06:30", windowEnd="22:30", intervalSeconds=1800)
        schedule.prepare(self.day, None, 30, self.start)

    def test_day_skips_missed_and_excludes_end(self):
        self.assertTrue(schedule.due(self.day, self.start))
        self.assertFalse(schedule.due(self.day, self.start + timedelta(hours=16)))
        self.assertEqual(schedule.deadline(self.day, self.start + timedelta(minutes=85), 1800),
                         self.start + timedelta(minutes=90))
        self.assertEqual(schedule.deadline(self.day, self.start + timedelta(hours=15, minutes=30), 1800),
                         self.start + timedelta(days=1))

    def test_night(self):
        case = dict(enabled=True, windowStart="22:30", windowEnd="06:30")
        self.assertTrue(schedule.due(case, self.start - timedelta(minutes=1)))
        self.assertFalse(schedule.due(case, self.start))
        self.assertEqual(schedule.deadline(case, self.start - timedelta(minutes=1), 1800),
                         self.start + timedelta(hours=16))
        self.assertTrue(schedule.due(case, self.start + timedelta(hours=16)))

    def test_edit_disable_resume(self):
        changed = dict(self.day, intervalSeconds=600)
        t = self.start + timedelta(minutes=7)
        schedule.prepare(changed, self.day, 30, t)
        self.assertEqual(changed["nextRunAt"], schedule.utcstamp(self.start+timedelta(minutes=10)))
        paused = dict(changed, enabled=False)
        schedule.prepare(paused, changed, 30, t)
        self.assertIsNone(paused["nextRunAt"])
        self.assertFalse(schedule.due(paused, self.start + timedelta(hours=1)))
        resumed = dict(paused, enabled=True, windowStart="00:00", windowEnd="00:00")
        schedule.prepare(resumed, paused, 30, t)
        self.assertTrue(schedule.due(resumed, t))
        self.assertEqual(resumed["createdAt"], self.day["createdAt"])

    def test_invalid(self):
        for field, value in (("windowEnd", "24:00"), ("intervalSeconds", 0), ("intervalSeconds", True)):
            with self.assertRaises(ValueError):
                schedule.prepare(dict(self.day, **{field:value}), self.day, 30, self.start)
        for text in ["config: [", "config: {name: demo}\nteststeps: []", "a: &a [*a]"]:
            with self.assertRaises(ValueError):
                check_case(text)

    def test_manual_run_and_disable_during_run(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, WATCH_DB_TYPE="sqlite", WATCH_PROMETHEUS_URL="", WATCH_SQLITE=tmp+"/db"):
            initialize()
            case = dict(id="local", name="local", enabled=True, nextRunAt="2099-01-01T00:00:00Z")
            with transaction() as db:
                db.put("service", case)
            result = dict(status="正常", lastProbe=now(), latency=5)
            with patch.object(monitor, "probe", return_value=result) as probe:
                self.assertIsNone(monitor.run_service("local"))
                probe.assert_not_called()
                monitor.run_service("local", "operator")
            with transaction() as db:
                self.assertEqual(db.get("service", "local")["nextRunAt"], case["nextRunAt"])
                db.put("service", dict(case, nextRunAt=None))

            def pause(s):
                with transaction() as db:
                    db.put("service", dict(s, enabled=False))
                return dict(result, status="异常")
            with patch.object(monitor, "probe", pause), patch.object(monitor, "deliver") as send:
                monitor.run_service("local")
                send.assert_not_called()
            with transaction() as db:
                self.assertFalse(db.get("service", "local")["enabled"])
                self.assertEqual(db.execute("SELECT source FROM probe_runs"), [{"source":"手动"}])
