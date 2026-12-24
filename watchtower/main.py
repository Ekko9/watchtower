import asyncio
import logging
import math
import os
import re
import threading
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from urllib.parse import urlsplit

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse

from . import access, alerting, auth, infrastructure, monitor, notifications as notify, probe_rules, records, schedule
from .probe import check_case
from .rule_catalog import RULE_TEMPLATES, preview_scope
from fastapi.staticfiles import StaticFiles
from .db import ROOT, initialize, now, transaction

KINDS = {"services": "service", "rules": "rule", "users": "user", "channels": "channel",
         "templates": "template", "subscriptions": "subscription"}
LABELS = dict(service="业务服务", rule="告警规则", user="用户", channel="通知渠道",
              template="通知模板", subscription="告警订阅")

@asynccontextmanager
async def lifespan(app):
    initialize()
    stop = threading.Event()
    jobs = []
    if os.getenv("WATCH_JOBS", "1") == "1":
        jobs.append(threading.Thread(target=monitor.scheduler, args=(stop,), daemon=True))
        jobs[0].start()
        for task in (monitor.collect, alerting.evaluate_all):
            worker = threading.Thread(target=monitor.loop, args=(task, stop), daemon=True)
            worker.start()
            jobs.append(worker)
    yield
    stop.set()
    for worker in jobs:
        worker.join(timeout=3)


app = FastAPI(title="Watchtower", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)


app.add_middleware(access.AccessPolicy)
app.mount("/static", StaticFiles(directory=ROOT / "static"), name="static")
app.include_router(auth.router)
app.include_router(infrastructure.router)
app.include_router(records.router)


@app.exception_handler(HTTPException)
async def error(request, exc):
    return JSONResponse({"message": exc.detail}, status_code=exc.status_code)


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    # The default validation response includes the rejected request body.
    return JSONResponse({"message": "请检查请求参数和 JSON 格式"}, status_code=422)


@app.exception_handler(ValueError)
async def invalid(request, exc):
    return JSONResponse({"message": str(exc) or "请检查字段格式"}, status_code=400)


def check(condition, message, status=400):
    if not condition:
        raise HTTPException(status, message)


def actor(request):
    return request.state.user["username"]


@app.get("/")
def index():
    return FileResponse(ROOT / "static" / "index.html", headers={"Cache-Control": "no-cache"})


@app.get("/api/health")
def health():
    with transaction() as db:
        db.execute("SELECT 1")
        return dict(status="UP", platform="Watchtower", runtime="Python / FastAPI", time=now(),
                    database="MySQL" if db.mysql else "SQLite", testRunner="HttpRunner Python")


@app.get("/api/overview")
def overview(request: Request):
    with transaction() as db:
        services = [access.visible_service(request, s) for s in db.items("service")]
        names = {s["id"]: s["name"] for s in services if s.get("status") != "演示中"}
        latest = db.execute("SELECT service_id,finished,status,latency FROM probe_runs ORDER BY id DESC LIMIT 30")
        runs = [dict(row, name=names[row["service_id"]]) for row in reversed(latest) if row["service_id"] in names]
        cfg = db.get("settings", "prometheus")
        state = "DEMO"
        if cfg.get("enabled"):
            state = "WAITING"
            if cfg.get("lastCheck") and (datetime.now(timezone.utc) - alerting.parse_time(cfg["lastCheck"])).total_seconds() < 100:
                state = "LIVE"
        return dict(totalServices=len(services), services=services, overall=state,
                    activeAlerts=sum(a["status"] in ("firing", "acknowledged") for a in db.items("alert")),
                    healthyServices=sum(s.get("status") == "正常" for s in services),
                    source=cfg.get("label", "Prometheus"), demoHistory={},
                    metricHistory={k: db.history(k) for k in monitor.QUERIES},
                    probeHistory=db.probe_history("httprunner", 48), recentRuns=runs)


@app.get("/api/metrics/history")
def history(metric: str = "cpu"):
    check(metric in monitor.QUERIES, "未知指标")
    with transaction() as db:
        points = db.history(metric, 60)
        return dict(metric=metric, points=points, live=bool(points))


@app.get("/api/prometheus/query")
def promql(query: str, request: Request):
    check(0 < len(query) <= 2048, "请检查 PromQL 长度")
    cfg = monitor.config()
    if request.state.user["role"] != auth.ADMIN:
        allowed = {cfg.get(key) for key in ("cpu", "memory", "disk")}
        allowed.update(t["query"] for t in RULE_TEMPLATES
                       if t["id"] in ("cpu_usage", "memory_usage", "disk_usage"))
        check(query in allowed, "仅支持查询大屏资源指标", 403)
    return monitor.query(cfg, query)


def public(kind, item):
    fields = {"settings": ["token"], "channel": notify.SECRETS}.get(kind, [])
    return {k: notify.MASK if k in fields and v else v for k, v in item.items()}


def address(url):
    check(isinstance(url, str) and len(url) <= 2048, "地址格式无效")
    u = urlsplit(url)
    check(u.scheme in ("http", "https") and u.hostname and not u.username and not u.fragment, "请输入有效 HTTP 地址")
    return u


def draft(old, changes):
    cfg = old.copy()
    for key in ("enabled", "url", "label", "token", *monitor.QUERIES):
        if key not in changes:
            continue
        value = changes[key]
        check(isinstance(value, bool) if key == "enabled" else isinstance(value, str) and len(value) <= 2048, "配置字段无效")
        if key != "token" or value != notify.MASK:
            cfg[key] = value
    if old.get("token") and cfg["url"] != old["url"] and changes.get("token",notify.MASK) == notify.MASK:
        raise HTTPException(400, "更换数据源时请重新填写或清空 Token")
    if cfg.get("enabled"):
        check(not address(cfg["url"]).query, "请填写 Prometheus 根地址")
    return cfg


@app.get("/api/settings/prometheus")
def settings(request: Request):
    cfg = monitor.config()
    if request.state.user["role"] != auth.ADMIN:
        return {k: cfg.get(k) for k in ("enabled", "cpu", "memory", "disk", "label")}
    return public("settings", cfg)


@app.post("/api/settings/prometheus/test")
def test_settings(request: Request, body: dict | None = None):
    result = monitor.query(draft(monitor.config(), dict(body or {}, enabled=True)), "up")
    with transaction() as db:
        db.log("测试连接", "Prometheus", result["message"], actor(request))
    return result


@app.put("/api/settings/prometheus")
def save_settings(request: Request, body: dict):
    with transaction() as db:
        old = db.get("settings", "prometheus")
        cfg = draft(old, body)
        if old["url"] != cfg["url"] or not cfg["enabled"]:
            db.execute("DELETE FROM metric_sample")
            for alert in db.items("alert"):
                if alert.get("type") != "probe":
                    db.remove("alert", alert["id"])
            cfg.pop("lastCheck", None)
        for k in monitor.QUERIES:
            if cfg.get(k) != old.get(k):
                db.execute("DELETE FROM metric_sample WHERE name=?", k)
        db.put("settings", cfg)
        db.log("更新配置", "Prometheus", cfg["label"], actor(request))
        return public("settings", cfg)


@app.get("/api/channels/presets")
def channel_presets():
    return notify.channel_presets()


@app.get("/api/rules/templates")
def rule_templates():
    return [dict(t) for t in RULE_TEMPLATES]


@app.get("/api/channels/preview-scenarios")
def channel_preview_scenarios():
    """List saved rules and built-ins without sending expressions or credentials to the client."""
    def entry(rule):
        return {"id": rule["id"], "name": rule["name"], "scope": preview_scope(rule)}

    with transaction() as db:
        saved = [dict(entry(r), enabled=bool(r.get("enabled"))) for r in db.items("rule")]
    return {"templates": [entry(t) for t in RULE_TEMPLATES], "rules": saved}


@app.get("/api/alerts")
def alerts(request: Request):
    with transaction() as db:
        items = db.items("alert")
        if request.state.user["role"] == auth.VIEWER:
            for item in items:
                item.pop("reason", None)
        return items


@app.post("/api/alerts/{key}/ack")
def acknowledge(key: str, request: Request):
    with transaction() as db:
        item = db.get("alert", key)
        check(item and item["status"] == "firing", "告警状态已改变", 409)
        item.update(status="acknowledged", acknowledgedBy=actor(request), at=now())
        db.put("alert", item)
        db.log("确认告警", item["name"], key, actor(request))
        return item


@app.post("/api/services/validate")
def validate_case(body: dict):
    try:
        case = check_case(body.get("testYaml"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    return {"steps": len(case["teststeps"]), "assertions": sum(len(x["validate"]) for x in case["teststeps"])}


@app.post("/api/services/{key}/run")
async def run(key: str, request: Request):
    job = asyncio.create_task(asyncio.to_thread(monitor.run_service, key, actor(request)))
    done, _ = await asyncio.wait({job}, timeout=20)
    if done:
        result = job.result()
        check(result, "服务不存在", 404)
        return result
    return StreamingResponse(run_progress(job), media_type="application/json",
                             headers={"X-Accel-Buffering": "no", "Cache-Control": "no-store"})


async def run_progress(job, interval=20):
    # JSON permits leading whitespace. Keep the proxy active without repeating the probe.
    while not job.done():
        yield b" "
        await asyncio.wait({job}, timeout=interval)
    try:
        result = job.result()
    except Exception:
        logging.exception("Manual probe failed")
        result = {"status": "异常", "error": "探测执行失败，请检查平台日志"}
    yield JSONResponse(result or {"status": "异常", "error": "用例已删除"}).body


@app.post("/api/channels/preview")
def preview_channel(body: dict):
    """Render a sample message without reading credentials or contacting a receiver."""
    channel = body.get("channel")
    if not isinstance(channel, dict):
        raise HTTPException(400, "请选择通知方式并填写消息内容")
    scenario = body.get("scenario", "probe")
    check(isinstance(scenario, str), "预览场景无效")
    rule = None
    if scenario not in ("probe", "metric", "recovery"):
        match = re.fullmatch(r"(template|rule):([a-zA-Z0-9_-]{1,60})", scenario)
        check(match, "预览场景无效")
        source, rule_id = match.groups()
        if source == "template":
            rule = next((t for t in RULE_TEMPLATES if t["id"] == rule_id), None)
        else:
            with transaction() as db:
                rule = db.get("rule", rule_id)
                if rule and rule.get("type") == "probe" and rule.get("serviceId") != "*":
                    service = db.get("service", rule.get("serviceId"))
                    if service:
                        rule["serviceName"] = service["name"]
        check(rule, "告警规则不存在，请重新打开通知渠道", 404)
    if "action" in body:
        check(body["action"] in ("firing", "repeat", "resolved"), "预览状态无效")
    try:
        return notify.preview(channel, scenario, rule=rule, action=body.get("action"))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from None
    except (TypeError, AttributeError):
        raise HTTPException(400, "请检查消息模板内容和变量") from None


@app.post("/api/channels/{key}/test")
def test_notification(key: str, request: Request):
    with transaction() as db:
        c = db.get("channel", key)
        check(c, "渠道不存在", 404)
        template = db.get("template", c.get("templateId", ""))
    result = notify.send(c, notify.event("Watchtower 测试通知", "通知配置测试成功"), template)
    with transaction() as db:
        db.log("测试通知", c["name"], result["message"], actor(request))
    return result


def validate(db, kind, item, old, changes):
    check(isinstance(item.get("name"), str) and 0 < len(item["name"].strip()) <= 120, "名称应为 1–120 个字符")
    check(isinstance(item.get("enabled", False), bool), "启用状态无效")
    if kind in ("rule", "subscription", "service"):
        ids = item.get("channelIds", ["*"])
        known = {c["id"] for c in db.items("channel")}
        check(isinstance(ids, list) and (ids == ["*"] or all(isinstance(i, str) and i in known for i in ids)), "通知渠道无效")
        item["channelIds"] = list(dict.fromkeys(ids))
        if kind == "subscription":
            check(ids and item.get("ruleId") in {"*", *(r["id"] for r in db.items("rule"))}, "请指定规则和通知渠道")
    if kind == "rule":
        n = item.get("repeat_interval_minutes", 0)
        check(type(n) is int and 0 <= n <= 525600, "提醒间隔必须是非负整数分钟")
        check(item.get("type", "prometheus") in ("probe", "prometheus"), "告警规则类型无效")
        if item.get("type") == "probe":
            probe_rules.validate(db, item)
            return
        item.pop("serviceId", None)
        check(item.get("templateId") != "probe_failure", "请选择接口探测类型")
        check(isinstance(item.get("query"), str) and 0 < len(item["query"].strip()) <= 2048, "请检查 PromQL")
        v = item.get("threshold")
        check(type(v) in (int, float) and math.isfinite(v), "阈值应为有效数值")
        check(item.get("operator", ">") in alerting.OPS, "运算符无效")
        check(re.fullmatch(r"\d{1,6}[smhd]", str(item.get("duration", "0s"))), "持续时间示例 30s、5m、1h")
        check(isinstance(item.get("target_pattern", "*"), str), "实例匹配格式无效")
    elif kind == "service":
        check(item.setdefault("engine", "http") in ("http", "httprunner"), "探测方式无效")
        item.setdefault("enabled", False)
        try:
            schedule.prepare(item, old, monitor.INTERVAL, datetime.now(timezone.utc))
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        if item["engine"] == "httprunner":
            item.pop("timeout", None)
        # Always allow pausing a legacy case, even if it no longer passes the current validator.
        if old and changes == {"enabled": False}:
            return
        if item["engine"] == "httprunner":
            validate_case(item)
        else:
            address(item.get("url", ""))
            check(item.get("method", "GET") in ("GET","POST","PUT","DELETE","PATCH","HEAD","OPTIONS"), "请求方法无效")
            check(str(item.get("expectedStatus", 200)).isdigit() and 100 <= int(item.get("expectedStatus", 200)) <= 599, "预期状态码无效")
            check(str(item.get("timeout", 5000)).isdigit() and 200 <= int(item.get("timeout", 5000)) <= 600000, "超时需在 200 到 600000 毫秒内")
        if not old or any(old.get(k) != item.get(k) for k in ("engine", "url", "method", "expectedStatus", "testYaml")):
            if old:
                probe_rules.reset_service(db, old["id"])
            for k in monitor.TRANSIENT:
                item.pop(k, None)
            item["status"] = "待探测"
    elif kind == "template":
        check(all(isinstance(item.get(k), str) and item[k].strip() for k in ("title", "body")), "请填写标题和正文")
    elif kind == "channel":
        if item.get("templateId"):
            check(db.get("template", item["templateId"]), "模板不存在")
        check(item.get("type") in ("webhook", "smtp", "http", "wecom"), "渠道类型无效")
        if old:
            check(old["type"] == item["type"] or {old["type"], item["type"]} <= {"http", "webhook"}, "请新建其他类型的渠道")
            for field, keys in (("smtpPassword", ("smtpHost", "smtpUser", "smtpPort")),
                                ("secret", ("url",)), ("authHeader", ("url",)), ("signingSecret", ("url",))):
                if old.get(field) and field not in changes and any(str(item.get(k)) != str(old.get(k)) for k in keys):
                    raise HTTPException(400, "更换接收端请清空或更新原凭据")
        if item.get("enabled") or (item["type"] == "wecom" and item.get("url")):
            try:
                notify.validate_channel(item)
            except ValueError as exc:
                detail = str(exc)
                if detail.startswith(("请", "通知", "企业微信")):
                    raise HTTPException(400, detail) from None
                raise HTTPException(400, "请检查通知地址和端口") from None
            except (TypeError, AttributeError):
                raise HTTPException(400, "请检查渠道地址、收件人和消息格式") from None


def kind_of(collection):
    check(collection in KINDS, "资源不存在", 404)
    return KINDS[collection]


@app.get("/api/{collection}")
def listing(collection: str, request: Request):
    kind = kind_of(collection)
    with transaction() as db:
        if kind == "user":
            accounts = {c["id"]: c for c in db.items("credential")}
            return [auth.public_user(u, accounts.get(u["id"])) for u in db.items(kind)]
        if kind == "service":
            return [access.visible_service(request, d) for d in db.items(kind)]
        return [public(kind, d) for d in db.items(kind)]


def save(collection, request, changes, key=None):
    kind = kind_of(collection)
    creating = key is None
    if creating:
        key = changes.get("id", uuid.uuid4().hex[:12])
    check(isinstance(key, str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,60}", key), "ID 无效")
    with transaction() as db:
        if kind == "user":
            auth.lock_accounts(db)
            auth.require_current_session(db, request)
            auth.check_user_key(db, key)
        old = db.get(kind, key)
        if creating:
            check(not old, "ID 已存在", 409)
        else:
            check(old, "记录不存在", 404)
        if kind == "user":
            user = auth.save_user(db, key, changes, request.state.user)
            action = "创建" if creating else "重置密码" if changes.get("password") else "编辑"
            db.log(action, "用户 · " + user["name"], user["username"], actor(request))
            return user
        if kind == "channel":
            for k in notify.SECRETS:
                if changes.get(k) == notify.MASK:
                    changes.pop(k)
        if kind == "service":
            for k in (*monitor.TRANSIENT, "status", "nextRunAt", "createdAt", "updatedAt"):
                changes.pop(k, None)
        item = dict(old or {}, **changes)
        item["id"] = key
        validate(db, kind, item, old, changes)
        if old and kind == "rule" and (old.get("type", "prometheus") != item.get("type", "prometheus")
                or any(old.get(k) != item.get(k) for k in
                       ("enabled", "serviceId", "operator", "duration", "threshold", "query", "target_pattern"))):
            reset(db, key)
        db.put(kind, item)
        db.log("创建" if creating else "编辑", LABELS[kind] + " · " + item["name"], "", actor(request))
        return public(kind, item)


def reset(db, key):
    for alert in db.items("alert"):
        if alert["id"].startswith(key + ":"):
            db.remove("alert", alert["id"])


@app.post("/api/{collection}", status_code=201)
def create(collection: str, request: Request, body: dict):
    return save(collection, request, body)


@app.put("/api/{collection}/{key}")
def update(collection: str, key: str, request: Request, body: dict):
    return save(collection, request, body, key)


@app.delete("/api/{collection}/{key}")
def delete(collection: str, key: str, request: Request):
    kind = kind_of(collection)
    with transaction() as db:
        if kind == "user":
            auth.lock_accounts(db)
            auth.require_current_session(db, request)
            auth.check_user_key(db, key)
        old = db.get(kind, key)
        check(old, "记录不存在", 404)
        if kind == "user":
            auth.delete_user(db, key, request.state.user)
        if kind == "channel":
            for parent in ("rule", "service", "subscription"):
                for row in db.items(parent):
                    check(key not in row.get("channelIds", []), f"请先在「{row['name']}」取消关联", 409)
        if kind == "template":
            check(not any(c.get("templateId") == key for c in db.items("channel")), "模板已关联通知渠道", 409)
        if kind == "rule":
            check(not any(s.get("ruleId") == key for s in db.items("subscription")), "请先解除规则订阅", 409)
            reset(db, key)
        if kind == "service":
            for rule in db.items("rule"):
                if rule.get("type") == "probe" and rule.get("serviceId") == key:
                    raise HTTPException(409, f"请先在告警规则「{rule['name']}」解除关联")
            probe_rules.reset_service(db, key)
            db.execute("DELETE FROM probe_runs WHERE service_id=?", key)
        db.remove(kind, key)
        db.log("删除", LABELS[kind] + " · " + old["name"], "", actor(request))
        return Response(status_code=204)
