import sqlite3
import unittest

from watchtower.db import Store


class ProbeHistoryTests(unittest.TestCase):
    def test_history_uses_httprunner_runs_in_time_order(self):
        conn = sqlite3.connect(":memory:")
        conn.row_factory = sqlite3.Row
        db = Store(conn)
        db.execute("CREATE TABLE managed_item(kind VARCHAR(32),id VARCHAR(100),payload LONGTEXT,PRIMARY KEY(kind,id))")
        db.execute("CREATE TABLE probe_runs(id INTEGER PRIMARY KEY AUTOINCREMENT,service_id VARCHAR(100),finished VARCHAR(40),latency INTEGER)")
        db.put("service", dict(id="runner", engine="httprunner", name="runner"))
        db.put("service", dict(id="plain", engine="http", name="plain"))
        for sid, finished, latency in (("runner", "t1", 120), ("plain", "t2", 800), ("runner", "t3", 230)):
            db.execute("INSERT INTO probe_runs(service_id,finished,latency) VALUES(?,?,?)", sid, finished, latency)
        self.assertEqual(db.probe_history(), [dict(time="t1", value=120), dict(time="t3", value=230)])
        self.assertEqual(db.probe_history(count=1), [dict(time="t3", value=230)])
        conn.close()


if __name__ == "__main__":
    unittest.main()
