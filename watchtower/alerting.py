"""Persistent per-series alerts. Missing samples are not recoveries."""
import fnmatch
import json
import uuid
from datetime import datetime, timezone, timedelta

from .db import transaction
from .monitor import config, query, samples
from .notifications import event, deliver
from .rule_catalog import LEVELS, OPS, display_fields, duration

def parse_time(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


def notification_due(last, minutes, instant):
    return minutes > 0 and last is not None and instant - parse_time(last) >= timedelta(minutes=minutes)


def fingerprint(rule_id, labels):
    # Preserve existing per-series UUIDs across upgrades.
    import hashlib
    raw = json.dumps(labels, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    return rule_id + ":" + str(uuid.UUID(bytes=hashlib.md5(raw, usedforsecurity=False).digest(), version=3))


def transition(rule, labels, value, old, instant):
    stamp = instant.isoformat(timespec="milliseconds").replace("+00:00", "Z")
    op = rule.get("operator", ">")
    firing = old and old["status"] in ("firing", "acknowledged")
    if not OPS[op](value, rule["threshold"]):
        if firing:
            return dict(old, value=value, at=stamp, status="resolved"), "恢复"
        return (old if old and old["status"] == "resolved" else None), None
    prior = old if old and old["status"] != "resolved" else {}
    since = prior.get("since", stamp)
    due = (instant - parse_time(since)).total_seconds() >= duration(rule.get("duration", "0s"))
    status = prior["status"] if firing else "firing" if due else "pending"
    item = dict(prior, id=fingerprint(rule["id"], labels), labels=labels, name=rule["name"],
                severity=rule.get("severity", "warning"), threshold=rule["threshold"], operator=op,
                value=value, status=status, since=since, at=prior.get("at", stamp))
    action = None
    if status == "firing" and not firing:
        action = "触发"
    elif status == "firing" and notification_due(prior.get("notifiedAt", prior.get("at")),
                                                rule.get("repeat_interval_minutes", 0), instant):
        action = "重复提醒"
    if action:
        item["notifiedAt"] = stamp
        if not firing:
            item["at"] = stamp
    return item, action


def evaluate(rule, cfg):
    if rule.get("type") == "probe":
        # Probe alerts are evaluated once per completed run, independently of Prometheus.
        return
    result = query(cfg, rule["query"])
    instant = datetime.now(timezone.utc)
    pending = []
    with transaction() as db:
        if db.get("rule", rule["id"]) != rule:
            return
        current = db.get("settings", "prometheus")
        if any(cfg.get(k) != current.get(k) for k in ("url", "token", "enabled")):
            return
        prior = {a["id"]: a for a in db.items("alert") if a["id"].startswith(rule["id"] + ":")}
        seen = set()
        for labels, value in samples(result):
            target = labels.get("instance") or labels.get("job") or "标量"
            if not fnmatch.fnmatchcase(target, rule.get("target_pattern") or "*"):
                continue
            key = fingerprint(rule["id"], labels)
            if key in seen:
                continue
            seen.add(key)
            item, action = transition(rule, labels, value, prior.get(key), instant)
            if item:
                if item != prior.get(key):
                    db.put("alert", item)
            elif key in prior:
                db.remove("alert", key)
            if action:
                condition = f"{item['operator']} {rule['threshold']}"
                message = f"目标 {target}，当前值 {value:g}，告警条件 {condition}\n" + ", ".join(
                    f"{k}={v}" for k, v in labels.items() if k != "instance")
                if rule.get("description"):
                    message += "\n" + rule["description"]
                db.log(action, rule["name"], message, "告警引擎")
                pending.append(event("告警" + action + " · " + rule["name"], message,
                                     action=action, labels=labels, description=rule.get("description", ""),
                                     severity=LEVELS.get(item["severity"], "警告"), target=target,
                                     rule_name=rule["name"], metric=rule["query"], value=f"{value:g}",
                                     threshold=rule["threshold"], operator=item["operator"], started_at=item["since"],
                                     **display_fields(rule)))
        for key, item in prior.items():
            if key not in seen and item["status"] == "pending":
                db.remove("alert", key)
    for data in pending:
        deliver(rule, data, rule["id"])


def evaluate_all():
    cfg = config()
    if not cfg.get("enabled"):
        return
    with transaction() as db:
        rules = db.items("rule")
    for rule in rules:
        if rule.get("enabled") and rule.get("type") != "probe":
            evaluate(rule, cfg)
