import base64
import hashlib
import hmac
import json
import re
import smtplib
import ssl
import time
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from urllib.parse import urlsplit

import requests

from .db import ROOT, transaction
from .rule_catalog import LEVELS, OPS, RULE_TEMPLATES, display_fields, duration, preview_scope, template_id

MASK = "••••••••"
SECRETS = ("secret", "authHeader", "signingSecret", "smtpPassword", "url")
VARIABLE = re.compile(r"\{\{([a-z_]+)}}|(?<!\{)\{([a-z_]+)}(?!})")
BEIJING = timezone(timedelta(hours=8))


def channel_presets():
    """Only return the packaged configuration, never a stored channel or its credentials."""
    fields = ("id", "name", "type", "description", "payloadTemplate", "subjectTemplate", "bodyTemplate",
              "messageStyle", "messageTitleTemplate", "messageBodyTemplate")
    defaults = json.loads((ROOT / "defaults.json").read_text(encoding="utf8"))
    return [{k: c[k] for k in fields if k in c} for c in defaults["channel"]]


def _upgrade_factory_formats(db):
    """Update only unmodified factory formats in pre-v2 installations."""
    version = "notification-templates-v2"
    if db.get("settings", version):
        return
    bodies = {
        "standard": ("{message}\n级别：{severity}\n时间：{time}", "{details}"),
        "brief": ("{target} · {value} · {time}", "{summary}"),
    }
    for key, (previous, body) in bodies.items():
        old = db.get("template", key)
        if old and old.get("title") == "{title}" and old.get("body") == previous:
            db.put("template", dict(old, title="{headline}", body=body))

    text = "{{title}}\n{{message}}\n级别：{{severity}}\n时间：{{time}}"
    robot = {"msgtype": "text", "text": {"content": text}}
    original = {
        "dingtalk": robot, "wecom": robot,
        "feishu": {"msg_type": "text", "content": {"text": text}},
        "email": {"to": "{{recipient}}", "subject": "{{title}}", "text": "{{message}}"},
        "sms": {"phone": "{{phone}}", "templateCode": "SMS_000000",
                "params": {"name": "{{title}}", "content": "{{message}}"}},
        "voice": {"phone": "{{phone}}", "tts": "{{title}}，{{message}}"},
        "webhook": {"title": "{{title}}", "message": "{{message}}",
                    "severity": "{{severity}}", "time": "{{time}}"},
    }
    for preset in channel_presets():
        key = preset["id"]
        old = db.get("channel", key)
        if not old or old.get("type") != preset["type"]:
            continue
        if key == "smtp":
            if (old.get("subjectTemplate") != "[Watchtower] {{title}}" or
                    old.get("bodyTemplate") != "{{message}}\n\n级别：{{severity}}\n时间：{{time}}"):
                continue
            old.update(subjectTemplate=preset["subjectTemplate"], bodyTemplate=preset["bodyTemplate"])
        else:
            try:
                payload = json.loads(old.get("payloadTemplate"))
            except (ValueError, TypeError):
                continue
            if key not in original or payload != original[key]:
                continue
            old["payloadTemplate"] = preset["payloadTemplate"]
        if old.get("description") in ("模板已就绪，填写接收端 API 和鉴权后启用，默认关闭。",
                                      "通过邮箱服务器投递，支持多个收件人。",
                                      "填入群机器人 Webhook，支持文本和 Markdown。"):
            old["description"] = preset["description"]
        db.put("channel", old)
    db.put("settings", {"id": version})


def upgrade_templates(db):
    """Fold linked formats into the channel once, including pre-v2 installations."""
    _upgrade_factory_formats(db)
    # Existing channels can keep their old templateId for API compatibility.
    # The copied channel-owned format wins during delivery, so users no longer
    # need to create or associate a separate template object.
    folded = "notification-channel-message-v1"
    if db.get("settings", folded):
        return
    presets = {item["id"]: item for item in channel_presets()}
    for channel in db.items("channel"):
        linked = db.get("template", channel.get("templateId", "")) if channel.get("templateId") else None
        preset = presets.get(channel.get("presetId") or channel["id"], {})
        if linked:
            title, body = linked.get("title", "{headline}"), linked.get("body", "{details}")
            if channel.get("type") == "smtp":
                # A linked SMTP template used to render first, then the mail wrapper.
                wrappers = dict(title=title, headline=title, message=body, details=body,
                                summary=" ".join(body.split()), speech=" ".join((title + "，" + body).split()))
                title = render(channel.get("subjectTemplate") or "{title}", wrappers)
                body = render(channel.get("bodyTemplate") or "{message}", wrappers)
            channel["messageStyle"] = "自定义通知格式"
        elif channel.get("type") == "smtp":
            # Carry over mail-specific edits instead of replacing them with defaults.
            title = channel.get("subjectTemplate") or "{title}"
            body = channel.get("bodyTemplate") or "{message}"
            channel.setdefault("messageStyle", preset.get("messageStyle", "详细告警"))
        else:
            title = preset.get("messageTitleTemplate", "{headline}")
            body = preset.get("messageBodyTemplate", "{details}")
            channel.setdefault("messageStyle", preset.get("messageStyle", "详细告警"))
        channel.setdefault("messageTitleTemplate", title)
        channel.setdefault("messageBodyTemplate", body)
        db.put("channel", channel)
    db.put("settings", {"id": folded})


def recipients(value):
    return list(dict.fromkeys(x.strip() for x in re.split(r"[,，;；\r\n]+", value or "") if x.strip()))


def render(text, values):
    return VARIABLE.sub(lambda m: str(values.get(m[1] or m[2], m[0])), text)


def expand(data, values):
    if isinstance(data, dict):
        return {k: expand(v, values) for k, v in data.items()}
    if isinstance(data, list):
        return [expand(v, values) for v in data]
    return render(data, values) if isinstance(data, str) else data


def validate_channel(c):
    for field, label in [("messageTitleTemplate", "标题"), ("messageBodyTemplate", "正文")]:
        if field in c and (not isinstance(c[field], str) or not c[field].strip()):
            raise ValueError("请填写通知" + label)
    if c.get("type") == "smtp":
        addresses = recipients(c.get("recipient"))
        if not c.get("smtpHost") or not 1 <= int(c.get("smtpPort", 0)) <= 65535:
            raise ValueError("请检查 SMTP 服务器和端口")
        if c.get("smtpSecurity") not in ("ssl", "starttls"):
            raise ValueError("请选择 SSL/TLS 或 STARTTLS")
        if not 1 <= len(addresses) <= 50 or not all(
            re.fullmatch(r"[^@\s,;]+@[^@\s,;]+", a) for a in [c.get("smtpFrom", ""), *addresses]
        ):
            raise ValueError("请检查发件邮箱和收件人，最多 50 个收件人")
        return
    u = urlsplit(c.get("url", ""))
    if u.scheme not in ("http", "https") or not u.hostname or u.username or u.fragment:
        raise ValueError("请检查通知地址")
    try:
        payload = json.loads(c.get("payloadTemplate", "{}"))
    except ValueError:
        raise ValueError("请检查通知 JSON 模板") from None
    if not isinstance(payload, dict):
        raise ValueError("通知模板必须为 JSON 对象")
    preset = c.get("presetId") or c.get("id")
    if preset in ("sms", "voice") and (not recipients(c.get("phone")) or any(
            not re.search(r"\d", phone) for phone in recipients(c.get("phone")))):
        raise ValueError("请填写接收通知的手机号码")
    if preset == "email" and (not 1 <= len(recipients(c.get("recipient"))) <= 50 or any(
            not re.fullmatch(r"[^@\s,;]+@[^@\s,;]+", a) for a in recipients(c.get("recipient")))):
        raise ValueError("请填写接收通知的邮箱地址")
    if preset == "sms" and "templateCode" in payload and str(payload.get("templateCode") or "").strip() in ("", "SMS_000000"):
        raise ValueError("请把示例短信模板编号替换为服务商审核通过的编号")
    if c.get("type") == "wecom":
        if u.scheme != "https" and u.hostname != "127.0.0.1":
            raise ValueError("企业微信请使用 HTTPS")
        kind = payload.get("msgtype")
        if kind not in ("text", "markdown") or not isinstance(payload.get(kind), dict) or not payload[kind].get("content"):
            raise ValueError("企业微信需要文本或 Markdown 模板")


def _mail_content(c, values):
    subject = values["headline"] if c.get("messageTitleTemplate") else render(c.get("subjectTemplate") or "{title}", values)
    body = values["details"] if c.get("messageBodyTemplate") else render(c.get("bodyTemplate") or "{message}", values)
    return subject.replace("\n", " ").replace("\r", ""), body


def email(c, values):
    msg = EmailMessage()
    subject, body = _mail_content(c, values)
    msg["Subject"] = subject
    msg["From"] = c["smtpFrom"]
    msg["To"] = ", ".join(recipients(c["recipient"]))
    msg.set_content(body)
    ctx = ssl.create_default_context()
    host, port = c["smtpHost"], int(c["smtpPort"])
    secure = c["smtpSecurity"] == "ssl"
    with (smtplib.SMTP_SSL(host, port, context=ctx, timeout=12) if secure
          else smtplib.SMTP(host, port, timeout=12)) as smtp:
        if not secure:
            smtp.starttls(context=ctx)
        if c.get("smtpUser"):
            smtp.login(c["smtpUser"], c.get("smtpPassword", ""), initial_response_ok=False)
        if smtp.send_message(msg):
            raise ValueError("部分收件人被拒绝")


def signature(key, message):
    return base64.b64encode(hmac.digest(key.encode(), message.encode(), hashlib.sha256)).decode()


def webhook(c, values):
    template = json.loads(c.get("payloadTemplate") or '{"title":"{title}","message":"{message}"}')
    body = expand(template, values)
    headers, params = {}, {}
    if c.get("authHeader") or c.get("secret"):
        headers["Authorization"] = c.get("authHeader") or "Bearer " + c["secret"]
    key = c.get("signingSecret")
    if key and c["type"] != "wecom":
        if "msg_type" in body:
            ts = str(int(time.time()))
            body.update(timestamp=ts, sign=signature(ts + "\n" + key, ""))
        elif "msgtype" in body:
            ts = str(int(time.time() * 1000))
            params.update(timestamp=ts, sign=signature(key, ts + "\n" + key))
        else:
            raise ValueError("仅飞书和钉钉支持机器人签名")
    response = requests.post(c["url"], json=body, headers=headers, params=params, timeout=(3, 8), allow_redirects=False)
    if not 200 <= response.status_code < 300:
        raise ValueError(f"接收端 HTTP {response.status_code}")
    if c["type"] == "wecom" or "msgtype" in body or "msg_type" in body:
        reply = response.json()
        code = reply.get("errcode", reply.get("code", reply.get("StatusCode")))
        if str(code) != "0":
            raise ValueError("机器人拒绝或未确认消息")


def _line(value, limit=160):
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _local_time(stamp):
    try:
        dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if dt.tzinfo:
            dt = dt.astimezone(BEIJING)
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except (ValueError, AttributeError):
        return stamp


def event(title, message, **fields):
    stamp = datetime.now(BEIJING).strftime("%Y-%m-%d %H:%M:%S")
    data = {"title": title, "message": message, "time": stamp, "severity": "提示",
            "rule_name": title, "target": "平台", "value": "测试", "threshold": "",
            "operator": "", "metric": "", "started_at": stamp, "description": "",
            "step": "", "reason": "", "service": "", "service_name": "", "latency": "",
            "duration": "", "unit": "", **fields}
    action = data.get("action") or ("恢复" if data["severity"] == "恢复" else
                                    "测试" if not fields else "触发")
    data["action"] = action
    severity = data["severity"]
    status = action if action == "测试" or action == severity else f"{severity} · {action}"
    headline = f"【{status}】{_line(data['rule_name'], 80)}"
    target = _line(data["target"], 100)
    resolved = action == "恢复"
    lines = []
    if data["service_name"] or data["step"] or data["reason"] or data["latency"] != "":
        service = _line(data["service_name"] or target, 90)
        lines.append(f"业务服务　{service}")
        brief = [service]
        if resolved:
            lines.append("当前状态　探测通过")
            brief.append("探测通过")
        if data["step"]:
            label = "原失败步骤" if resolved else "失败步骤"
            lines.append(f"{label}　{_line(data['step'], 96)}")
            brief.append(label + _line(data["step"], 38))
        reason = data["reason"] or ("" if resolved else message)
        if reason:
            lines.append(("上次失败原因" if resolved else "异常原因") + "　" + _line(reason, 240))
            if not resolved:
                brief.append(_line(reason, 55))
        if data["threshold"] != "" and not resolved:
            lines.append(f"连续失败　{data['value']} 次（达到 {data['threshold']} 次触发）")
            brief.append(f"连续失败 {data['value']} 次")
        if data["latency"] not in ("", None):
            elapsed = f"{data['latency']} ms"
            lines.append("本次耗时　" + elapsed)
            brief.append(elapsed)
    elif data["operator"] and data["threshold"] != "":
        unit = str(data.get("unit") or "")
        value, condition = f"{data['value']}{unit}", f"{data['operator']} {data['threshold']}{unit}"
        labels = data.get("labels") or {}
        extra = " · ".join(f"{k}={v}" for k, v in labels.items()
                           if k != "__name__" and not (k in ("instance", "job") and v == target))
        lines.extend([f"监控对象　{target}", f"当前数值　{value}", f"告警条件　{condition}"])
        if extra:
            lines.append("指标标签　" + _line(extra, 220))
        brief = [target]
        if labels.get("mountpoint"):
            brief.append(_line(labels["mountpoint"], 40))
        brief.extend([f"当前值 {value}", f"告警条件 {condition}"])
    else:
        lines.append(_line(message, 300))
        brief = [_line(message)]

    if data["description"] and not resolved:
        lines.append("规则说明　" + _line(data["description"]))
    if "started_at" in fields and fields["started_at"]:
        lines.append("开始时间　" + _local_time(data["started_at"]))
    if data.get("duration"):
        lines.append("触发前需持续　" + _line(data["duration"], 80))
    lines.append("通知时间　" + data["time"] + "（北京时间）")
    compact = _line("，".join(brief), 140)
    spoken = compact.replace(" ms", " 毫秒")
    for op, word in ((">=", "大于等于"), ("<=", "小于等于"), (">", "大于"), ("<", "小于"),
                     ("==", "等于"), ("=", "等于")):
        spoken = spoken.replace("告警条件 " + op + " ", "告警条件" + word)
    data.update(headline=headline, details="\n".join(lines),
                summary=compact + " · " + data["time"][5:16],
                speech=f"{status.replace(' · ', '告警')}，{_line(data['rule_name'], 40)}。{spoken}。")
    return data


def _message_values(channel, data, template=None):
    """Render once against event data. The same values drive preview and transport."""
    values = dict(data, phone=channel.get("phone", ""), recipient=channel.get("recipient", ""))
    if channel.get("messageTitleTemplate") or channel.get("messageBodyTemplate"):
        title_template = channel.get("messageTitleTemplate") or "{headline}"
        body_template = channel.get("messageBodyTemplate") or "{details}"
        # Preserve every legacy alias in an unmodified transport payload.
        if (channel.get("messageStyle") != "自定义通知格式" and channel.get("type") != "smtp"
                and title_template in ("{headline}", "{{headline}}")
                and body_template in ("{details}", "{{details}}", "{summary}", "{{summary}}", "{speech}", "{{speech}}")
                and body_template.strip("{}") == {"sms": "summary", "voice": "speech"}.get(
                    channel.get("presetId") or channel.get("id"), "details")):
            return values
        title = render(title_template, values)
        body = render(body_template, values)
        use_speech = body_template.strip() in ("{speech}", "{{speech}}") and title_template in ("{headline}", "{{headline}}")
        spoken = body if use_speech else title + "，" + body
    elif template:
        title, body = render(template["title"], values), render(template["body"], values)
        spoken = title + "，" + body
    else:
        return values
    values.update(title=title, headline=title, message=body, details=body,
                  summary=" ".join(body.split()), speech=" ".join(spoken.split()))
    return values


def _sample_value(rule, recovered):
    """Choose the correct side of the threshold, including for equality and negative values."""
    threshold = rule["threshold"]
    op = rule.get("operator", ">")
    kind = template_id(rule)
    matches = OPS[op]
    percent = display_fields(rule)["unit"] == "%"
    if kind == "host_down":
        candidates = (0, 1)
    else:
        # Keep the standard 85% -> 92% example, allowing for fractional custom metrics.
        delta = max(1, round(abs(threshold) * .08)) if percent else max(.1, round(abs(threshold) * .2, 3))
        higher = op in (">", ">=")
        if recovered:
            higher = not higher
        sample = threshold + (delta if higher else -delta)
        rounded = round(sample, 6)
        sample = rounded if rounded != threshold else sample
        if percent:
            sample = max(0, min(100, sample))
            candidates = (sample, threshold, 0, 100)
        else:
            candidates = (sample, threshold)
    for value in candidates:
        if percent and not 0 <= value <= 100:
            continue
        if matches(value, threshold) != recovered:
            return value
    domain = "0 或 1" if kind == "host_down" else "0% 到 100%" if percent else "可表示的数值"
    state = "恢复" if recovered else "触发"
    raise ValueError(f"当前规则在 {domain} 范围内无法{state}，请检查比较条件和阈值。")


def _preview_severity(rule, action):
    if rule.get("type") == "probe" and action == "恢复":
        return "恢复"
    return LEVELS.get(rule.get("severity"), "警告")


def _preview_event(rule, action, start):
    """Create a deterministic event for a rule. It intentionally never queries a data source."""
    rule = dict(rule or {})
    kind = rule.get("type", "prometheus")
    action = {"firing": "触发", "resolved": "恢复", "repeat": "重复提醒"}.get(action, action)
    if action not in ("触发", "恢复", "重复提醒"):
        raise ValueError("请选择触发、重复提醒或恢复状态")
    if kind == "probe":
        service = rule.get("serviceName") or rule.get("serviceId")
        if not service or service == "*":
            service = "订单查询"
        recovered = action == "恢复"
        return event("接口探测恢复" if recovered else "接口探测失败",
                     "探测已通过" if recovered else "查询订单超时", action=action,
                     severity=_preview_severity(rule, action), target=service, service_name=service, service=service,
                     step="第 2 步 · 查询订单", reason="请求超时", latency=215 if recovered else 30001,
                     operator=rule.get("operator", ">="), threshold=rule.get("threshold", 1),
                     value=0 if recovered else rule.get("threshold", 1),
                     rule_name=rule.get("name", "接口探测失败"), metric="连续失败次数",
                     description=rule.get("description", ""), duration=rule.get("duration", ""),
                     started_at=start.isoformat())
    resolved = action == "恢复"
    value = _sample_value(rule, resolved)
    target = rule.get("target_pattern") or "*"
    if target == "*":
        target = "app-01:9100"
    else:
        target = target.replace("*", "01").replace("?", "1")
    labels = {"instance": target}
    if template_id(rule) in ("disk_usage", "inode_usage"):
        mount = re.search(r'mountpoint\s*=\s*"([^"]+)"', rule.get("query", ""))
        labels["mountpoint"] = mount[1] if mount else "/data"
    name = rule["name"]
    message = f"{name}达到告警条件" if not resolved else f"{name}已恢复正常"
    return event(name, message, action=action, severity=_preview_severity(rule, action),
                 target=target, rule_name=name, metric=rule.get("query", name),
                 labels=labels, operator=rule.get("operator", ">"), threshold=rule["threshold"],
                 value=value, description=rule.get("description", ""), started_at=start.isoformat(),
                 **display_fields(rule))


def preview(channel, scenario="probe", rule=None, action=None):
    """Preview a synthetic event, without reading credentials or calling the network.

    ``scenario=probe|metric|recovery`` is retained for older clients. New callers can
    provide a saved rule and ``action=firing|repeat|resolved``.
    """
    if not isinstance(channel, dict):
        raise ValueError("请选择预览场景")
    if scenario not in ("probe", "metric", "recovery") and rule is None:
        raise ValueError("请选择预览场景")
    keys = ("type", "presetId", "id", "messageStyle", "messageTitleTemplate", "messageBodyTemplate", "subjectTemplate",
            "bodyTemplate", "payloadTemplate")
    if any(not isinstance(channel.get(k, ""), str) or len(channel.get(k, "")) > 65536 for k in keys):
        raise ValueError("请检查通知格式及长度")
    c = {k: channel[k] for k in keys if k in channel}
    c.setdefault("presetId", c.get("id", ""))
    if not c.get("payloadTemplate") and c.get("type") != "smtp":
        preset = next((p for p in channel_presets() if p["id"] == c["presetId"]), None)
        c["payloadTemplate"] = (preset or {}).get("payloadTemplate") or '{"title":"{headline}","message":"{details}"}'
    if rule is None:
        key = "disk_usage" if scenario == "metric" else "probe_failure"
        rule = dict(next(t for t in RULE_TEMPLATES if t["id"] == key))
        if key == "probe_failure":
            rule["threshold"] = 3
    if action is None:
        action = "resolved" if scenario == "recovery" else "firing"
    elapsed = duration(rule.get("duration") or "0s")
    if action in ("repeat", "重复提醒"):
        elapsed += 60 * rule.get("repeat_interval_minutes", 0)
    elif action in ("resolved", "恢复"):
        elapsed += 60
    try:
        start = datetime.now(BEIJING) - timedelta(seconds=elapsed)
    except OverflowError:
        raise ValueError("持续时间超出可预览的日期范围") from None
    data = _preview_event(rule, action, start)
    values = _message_values(dict(c, recipient="ops@example.com", phone="138****0000"), data)
    note = "仅使用示例数据，不会发送通知。"
    if c.get("type") == "smtp":
        title, body = _mail_content(c, values)
    else:
        try:
            payload = expand(json.loads(c.get("payloadTemplate") or "{}"), values)
        except (ValueError, RecursionError):
            raise ValueError("高级设置中的消息格式不是有效的 JSON") from None
        if not isinstance(payload, dict):
            raise ValueError("高级设置中的消息格式需要是 JSON 对象")
        kind = c.get("presetId")
        text = None
        if payload.get("msgtype") in ("text", "markdown"):
            block = payload.get(payload["msgtype"])
            text = block.get("content") if isinstance(block, dict) else None
        elif payload.get("msg_type") == "text" and isinstance(payload.get("content"), dict):
            text = payload["content"].get("text")
        if isinstance(text, str):
            title, _, body = text.partition("\n")
        elif kind == "voice" and isinstance(payload.get("tts"), str):
            title, body = "", payload["tts"]
        elif kind == "sms" and isinstance(payload.get("params"), dict) and "content" in payload["params"]:
            title, body = payload["params"].get("name", ""), payload["params"]["content"]
        elif "subject" in payload and "text" in payload:
            title, body = payload["subject"], payload["text"]
        elif "title" in payload and "message" in payload:
            title, body = payload["title"], payload["message"]
        else:
            title, body = "自定义请求内容", json.dumps(payload, ensure_ascii=False, indent=2)
            note = "这是示例请求内容，最终显示效果取决于接收端。"
    if action == "repeat" and not rule.get("repeat_interval_minutes"):
        note += " 当前未开启重复提醒。"
    return {"title": str(title), "body": str(body), "note": note, "scope": preview_scope(rule),
            "ruleId": rule.get("id"), "ruleName": rule.get("name"),
            "action": data.get("action"), "status": data.get("severity")}


def send(channel, data, template=None):
    try:
        validate_channel(channel)
        if channel["type"] == "smtp":
            email(channel, _message_values(channel, data, template))
        else:
            phones = recipients(channel.get("phone")) if channel["type"] == "http" else []
            for phone in phones or [channel.get("phone", "")]:
                webhook(channel, _message_values(dict(channel, phone=phone), data, template))
        return {"ok": True, "message": "接收端已接受消息"}
    except smtplib.SMTPAuthenticationError:
        reason = "SMTP 认证失败"
    except (requests.RequestException, OSError, json.JSONDecodeError):
        reason = "连接失败或接收端响应无效"
    except Exception:
        reason = "渠道配置无效或接收端拒绝消息"
    return {"ok": False, "message": reason}


def selected_channels(source, subscriptions, channels, rule_id=None):
    ids = source.get("channelIds", ["*"])
    if not ids:  # Explicit log-only takes precedence over subscriptions.
        return []
    selected = set(ids)
    if rule_id:
        for sub in subscriptions:
            if sub.get("enabled") and sub.get("ruleId") in ("*", rule_id):
                selected.update(sub["channelIds"])
    return [c for c in channels if c.get("enabled") and ("*" in selected or c["id"] in selected)]


def deliver(source, data, rule_id=None):
    with transaction() as db:
        targets = selected_channels(source, db.items("subscription"), db.items("channel"), rule_id)
        templates = {t["id"]: t for t in db.items("template")}
        if not targets and source.get("channelIds", ["*"]):
            db.log("跳过通知", data["title"], "无可投递渠道", "通知引擎")
    for channel in targets:
        result = send(channel, data, templates.get(channel.get("templateId")))
        with transaction() as db:
            db.log("通知成功" if result["ok"] else "通知失败", channel["name"],
                   data["title"] + " · " + result["message"], "通知引擎")
