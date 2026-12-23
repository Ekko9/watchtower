"""Evaluate business probe rules in the same transaction as each completed run."""
from .alerting import LEVELS, fingerprint, notification_due, parse_time
from .notifications import event


def validate(db, item):
    service_id = item.get("serviceId")
    if not isinstance(service_id, str) or (service_id != "*" and not db.get("service", service_id)):
        raise ValueError("请选择有效的业务用例或全部用例")
    threshold = item.setdefault("threshold", 1)
    if type(threshold) is not int or threshold < 1:
        raise ValueError("连续失败次数应为正整数")
    if item.setdefault("severity", "critical") not in ("critical", "warning", "info"):
        raise ValueError("告警级别无效")
    minutes = item.setdefault("repeat_interval_minutes", 0)
    if type(minutes) is not int or not 0 <= minutes <= 525600:
        raise ValueError("提醒间隔必须是非负整数分钟")
    item.update(templateId="probe_failure", operator=">=")
    for key in ("query", "duration", "target_pattern"):
        item.pop(key, None)


def reset_service(db, service_id):
    for alert in db.items("alert"):
        if alert.get("type") == "probe" and alert.get("serviceId") == service_id:
            db.remove("alert", alert["id"])


def transition(rule, service, result, old):
    """Keep one consecutive-failure counter per rule and service, even if the step changes."""
    stamp = result["lastProbe"]
    prior = old if old and old["status"] != "resolved" else {}
    active = prior.get("status") in ("firing", "acknowledged")
    if result["status"] == "正常" and not active:
        # A successful run clears pending failures. Retain any previous resolved incident.
        return (old if not prior else None), None
    service_id = service["id"]
    labels = {"service_id": service_id, "instance": service["name"]}
    threshold = rule.get("threshold", 1)
    item = dict(prior, id=fingerprint(rule["id"], {"service_id": service_id}),
                type="probe", ruleId=rule["id"], name=rule["name"],
                serviceId=service_id, serviceName=service["name"], labels=labels,
                severity=rule.get("severity", "critical"), threshold=threshold,
                operator=">=", latency=result["latency"], since=prior.get("since", stamp),
                at=prior.get("at", stamp))
    if result["status"] == "正常":
        return dict(item, status="resolved", value=0, at=stamp), "恢复"

    count = prior.get("value", 0) + 1
    item.update(value=count, failedStep=result.get("failedStep", ""),
                reason=result.get("error") or "业务探测失败")
    if count < threshold:
        return dict(item, status="pending"), None
    if not active:
        return dict(item, status="firing", at=stamp, notifiedAt=stamp), "触发"
    if item["status"] == "firing" and notification_due(item.get("notifiedAt", item["at"]),
                                                       rule.get("repeat_interval_minutes", 0),
                                                       parse_time(stamp)):
        return dict(item, notifiedAt=stamp), "重复提醒"
    return item, None


def notification(service, result, action, rule=None, alert=None):
    """Use the same safe failure context for rule-based and legacy notifications."""
    name = service["name"]
    recovered = action == "恢复"
    step = (alert or service).get("failedStep", "") if recovered else result.get("failedStep", "")
    if recovered:
        reason = alert.get("reason", "") if alert else service.get("error", "")
    else:
        reason = result.get("error", "业务探测失败")
    lines = [f"业务用例 {name}"]
    if recovered:
        lines.append("接口恢复正常")
    if step:
        lines.append(("上次失败步骤 " if recovered else "失败步骤 ") + step)
    if reason:
        lines.append(("上次失败原因 " if recovered else "") + reason)
    lines.append(f"探测耗时 {result['latency']} ms")
    fields = dict(action=action, target=name, service=name, service_name=name, step=step,
                  reason=reason, latency=result["latency"], value=result["status"],
                  severity="恢复" if recovered else "严重",
                  started_at=service.get("lastProbe", result["lastProbe"]) if recovered else result["lastProbe"])
    title = ("业务探测恢复" if recovered else "业务探测异常") + " · " + name
    if rule:
        title = f"业务探测{action} · {rule['name']} · {name}"
        fields.update(labels=alert["labels"], rule_name=rule["name"], metric="连续失败次数",
                      operator=alert["operator"], threshold=alert["threshold"], value=alert["value"],
                      description=rule.get("description", ""), started_at=alert["since"],
                      severity="恢复" if recovered else LEVELS.get(alert["severity"], "严重"))
        lines.append(f"连续失败 {alert['value']} 次，阈值 {alert['threshold']} 次")
        if rule.get("description"):
            lines.append(str(rule["description"]))
    return event(title, "\n".join(lines), **fields)


def evaluate(db, service, result):
    """Return work to deliver after commit. Any matching rule overrides direct routing."""
    rules = [r for r in db.items("rule") if r.get("type") == "probe" and r.get("enabled")
             and r.get("serviceId") in ("*", service["id"])]
    pending = []
    for rule in rules:
        key = fingerprint(rule["id"], {"service_id": service["id"]})
        old = db.get("alert", key)
        item, action = transition(rule, service, result, old)
        if item != old:
            if item is None:
                db.remove("alert", key)
            else:
                db.put("alert", item)
        if action:
            data = notification(service, result, action, rule, item)
            db.log(action, rule["name"], data["message"], "告警引擎")
            pending.append((rule, data, rule["id"]))
    if not rules and (service.get("status") == "异常") != (result["status"] == "异常"):
        action = "触发" if result["status"] == "异常" else "恢复"
        data = notification(service, result, action)
        db.log("告警" if action == "触发" else action, service["name"], data["message"], "业务探测")
        pending.append((service, data, None))
    return pending
