import unittest
from datetime import datetime, timedelta, timezone
from watchtower.alerting import transition
from watchtower.notifications import selected_channels, recipients, render


class Alerts(unittest.TestCase):
    def test_lifecycle(self):
        rule = dict(id="r", name="磁盘", threshold=80, duration="1m", repeat_interval_minutes=5)
        start = datetime.now(timezone.utc)
        def tick(seconds, value, state):
            return transition(rule, {"instance": "node1"}, value, state, start + timedelta(seconds=seconds))
        item, action = tick(0, 85, None)
        self.assertEqual(item["status"], "pending")
        self.assertIsNone(action)
        item, action = tick(60, 85, item)
        self.assertEqual(action, "触发")
        self.assertIsNone(tick(359, 88, item)[1])
        item, action = tick(360, 89, item)
        self.assertEqual(action, "重复提醒")
        item["status"] = "acknowledged"
        self.assertIsNone(tick(1200, 88, item)[1])
        item, action = tick(1201, 40, item)
        self.assertEqual(action, "恢复")
        self.assertIsNone(tick(1300, 45, item)[1])

    def test_routes(self):
        channels = [dict(id=x, enabled=x!="c") for x in "abcd"]
        subs = [dict(ruleId="*", channelIds=["a","c"], enabled=True),
                dict(ruleId="r",channelIds=["b"],enabled=True),
                dict(ruleId="other",channelIds=["d"],enabled=True)]
        self.assertEqual(selected_channels(dict(channelIds=["a"]),subs,channels,"r"),channels[:2])
        self.assertEqual(selected_channels(dict(channelIds=[]),subs,channels,"r"),[])
        self.assertEqual(recipients("a；b，a\nc"),["a","b","c"])
        self.assertEqual(render("{rule_name} {{target}}",dict(rule_name="磁盘",target="node1")), "磁盘 node1")
