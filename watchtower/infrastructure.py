"""Prometheus-backed infrastructure discovery.

The dashboard uses this router for middleware and network cards.  Middleware is
template driven so a new exporter or job is discovered from its metric labels,
without adding another hard-coded card in the frontend.  Results are cached for
a short period because the dashboard refreshes several resources at once.
"""

from __future__ import annotations

import fnmatch
import hashlib
import math
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from fastapi import APIRouter, HTTPException, Request

from . import monitor
from .db import transaction


router = APIRouter()

TEMPLATE_KIND = "middleware_template"
CACHE_SECONDS = 15.0
QUERY_WORKERS = 8
ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,59}\Z")

# ``up`` is intentionally not rendered as a middleware.  These jobs provide
# host, Prometheus or scraping infrastructure and would otherwise make the
# middleware section noisy.  Any other job is shown as an unknown exporter
# when it has no matching enabled template.
NON_MIDDLEWARE_JOBS = {
    "node", "node-exporter", "prometheus", "alertmanager", "blackbox",
    "blackbox-exporter", "pushgateway", "cadvisor", "kube-state-metrics",
    "grafana",
}
KNOWN_JOB_HINTS = {
    "mysql": ("mysql", "mysqld"), "redis": ("redis",),
    "elasticsearch": ("elastic",), "rabbitmq": ("rabbitmq",),
    "mongodb": ("mongo",), "kafka": ("kafka",),
}

# These are intentionally based on exporter health metrics.  ``up`` is used
# separately to tell scrape reachability from the health reported by an
# exporter.  The job pattern is optional because installations often rename
# Prometheus jobs.
BUILTIN_TEMPLATES: tuple[dict[str, Any], ...] = (
    dict(id="mysql", name="MySQL", detail="数据库连接", query="mysql_up",
         enabled=True, builtin=True),
    dict(id="redis", name="Redis", detail="缓存服务", query="redis_up",
         enabled=True, builtin=True),
    dict(id="elasticsearch", name="Elasticsearch", detail="搜索集群",
         query='elasticsearch_cluster_health_status{color="green"}', enabled=True,
         builtin=True),
    dict(id="rabbitmq", name="RabbitMQ", detail="消息队列", query="rabbitmq_up",
         enabled=True, builtin=True),
    dict(id="mongodb", name="MongoDB", detail="文档数据库", query="mongodb_up",
         enabled=True, builtin=True),
    dict(id="kafka", name="Kafka", detail="消息流平台", query="kafka_brokers",
         enabled=True, builtin=True),
)

_CACHE_LOCK = threading.Lock()
_CACHE: tuple[float, tuple[Any, ...], dict[str, Any]] | None = None


def _actor(request: Request) -> str:
    return request.headers.get("X-Actor", "平台管理员")[:100]


def _copy_template(item: dict[str, Any]) -> dict[str, Any]:
    """Return only safe, documented template fields."""
    result = {
        "id": item["id"], "name": item["name"], "detail": item.get("detail", ""),
        "query": item["query"], "enabled": bool(item.get("enabled", True)),
        "builtin": bool(item.get("builtin", False)),
    }
    if item.get("jobPattern"):
        result["jobPattern"] = item["jobPattern"]
    if item.get("labels"):
        result["labels"] = dict(item["labels"])
    return result


def _invalidate() -> None:
    global _CACHE
    with _CACHE_LOCK:
        _CACHE = None


def _ensure_templates() -> list[dict[str, Any]]:
    defaults = {item["id"]: dict(item) for item in BUILTIN_TEMPLATES}
    with transaction() as db:
        for key, item in defaults.items():
            if not db.get(TEMPLATE_KIND, key):
                db.put(TEMPLATE_KIND, item)
        return [_copy_template(item) for item in db.items(TEMPLATE_KIND)]


def _validate_template(body: dict[str, Any], old: dict[str, Any] | None = None,
                       *, creating: bool = False) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise HTTPException(400, "模板必须是 JSON 对象")
    item = dict(old or {})
    item.update(body)
    if creating:
        item.setdefault("builtin", False)
    if not isinstance(item.get("id"), str) or not ID_RE.fullmatch(item["id"]):
        raise HTTPException(400, "模板 ID 只能包含字母、数字、下划线和短横线")
    for field, limit in (("name", 120), ("detail", 240), ("query", 2048)):
        value = item.get(field)
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise HTTPException(400, f"请填写有效的 {field}")
    if not isinstance(item.get("enabled", True), bool):
        raise HTTPException(400, "enabled 必须是布尔值")
    if not isinstance(item.get("builtin", False), bool):
        raise HTTPException(400, "builtin 必须是布尔值")
    pattern = item.get("jobPattern", "")
    if pattern:
        if not isinstance(pattern, str) or len(pattern) > 240:
            raise HTTPException(400, "jobPattern 格式无效")
        try:
            re.compile(pattern)
        except re.error:
            raise HTTPException(400, "jobPattern 不是有效的正则表达式") from None
    labels = item.get("labels", {})
    if labels is None:
        labels = {}
    if not isinstance(labels, dict) or any(
            not isinstance(k, str) or not isinstance(v, str) or len(k) > 80 or len(v) > 160
            for k, v in labels.items()):
        raise HTTPException(400, "labels 必须是字符串键值对象")
    item["labels"] = dict(labels)
    item["name"] = item["name"].strip()
    item["detail"] = item["detail"].strip()
    item["query"] = item["query"].strip()
    return item


def _label_match(labels: dict[str, str], wanted: dict[str, str]) -> bool:
    return all(fnmatch.fnmatchcase(str(labels.get(key, "")), pattern)
               for key, pattern in wanted.items())


def _number(value: Any) -> float | None:
    try:
        value = float(value)
        return value if math.isfinite(value) else None
    except (TypeError, ValueError):
        return None


def _rows(result: dict[str, Any]) -> list[tuple[dict[str, str], float]]:
    if not result.get("ok") or result.get("resultType", "vector") != "vector":
        return []
    rows: list[tuple[dict[str, str], float]] = []
    for row in result.get("data") or []:
        if not isinstance(row, dict):
            continue
        metric = row.get("metric") or {}
        value = row.get("value")
        if isinstance(value, (list, tuple)) and len(value) > 1:
            value = value[1]
        value = _number(value)
        if value is not None:
            rows.append((metric, value))
    return rows


def _target(labels: dict[str, str]) -> str:
    return str(labels.get("instance") or labels.get("pod") or labels.get("service")
               or labels.get("target") or labels.get("job") or "未知目标")


def _up_map(rows: list[tuple[dict[str, str], float]]) -> dict[tuple[str, str], bool]:
    return {(str(labels.get("job", "")), _target(labels)): value > 0
            for labels, value in rows}


def _targets(rows: list[tuple[dict[str, str], float]]) -> list[dict[str, Any]]:
    grouped: dict[tuple[str, str], bool] = {}
    for labels, value in rows:
        grouped[(str(labels.get("job", "")), _target(labels))] = value > 0
    return [{"job": job, "instance": instance, "healthy": healthy}
            for (job, instance), healthy in sorted(grouped.items())]


def _job_matches(template: dict[str, Any], job: str) -> bool:
    pattern = template.get("jobPattern")
    if pattern:
        return bool(re.search(pattern, job))
    hints = KNOWN_JOB_HINTS.get(template.get("id", ""), ())
    if hints:
        return any(hint in job.lower() for hint in hints)
    name = str(template.get("name", "")).lower()
    return bool(name and (name in job.lower() or job.lower() in name))


def _unknown_cards(rows: list[tuple[dict[str, str], float]], templates: list[dict[str, Any]],
                   covered_jobs: set[str] | None = None) -> list[dict[str, Any]]:
    grouped: dict[str, list[dict[str, Any]]] = {}
    for labels, value in rows:
        job = str(labels.get("job", "")).strip()
        if not job or job.lower() in NON_MIDDLEWARE_JOBS:
            continue
        if job in (covered_jobs or set()) or any(_job_matches(template, job) for template in templates):
            continue
        instance = _target(labels)
        grouped.setdefault(job, []).append({"instance": instance, "healthy": None,
                                            "reachable": value > 0})
    cards = []
    for job, instances in sorted(grouped.items()):
        # ``up`` proves scrape reachability only.  No middleware health metric
        # was found, so the card explicitly keeps health unknown.
        cards.append({"id": "job:" + job, "name": job, "detail": "未知 Prometheus job",
                      "healthy": 0, "total": len(instances), "ratio": 0,
                      "source": "Prometheus up",
                      "reachable": any(item["reachable"] is True for item in instances),
                      "healthAvailable": False, "status": "unknown",
                      "instances": instances})
    return cards


def _middleware(template: dict[str, Any], result: dict[str, Any], up: dict[tuple[str, str], bool],
                target_labels=None) -> dict[str, Any]:
    grouped: dict[str, dict[str, Any]] = {}
    health_seen: set[str] = set()
    health_jobs: set[str] = set()
    for labels, value in _rows(result):
        if template.get("jobPattern") and not _job_matches(template, str(labels.get("job", ""))):
            continue
        if not _label_match(labels, template.get("labels", {})):
            continue
        instance = _target(labels)
        row = grouped.setdefault(instance, {"instance": instance, "healthy": False, "reachable": None})
        row["healthy"] = bool(row["healthy"] or value > 0)
        health_seen.add(instance)
        job = str(labels.get("job", ""))
        health_jobs.add(job)
        key = (job, instance)
        if key in up:
            row["reachable"] = up[key]
    for (job, instance), reachable in up.items():
        # A custom label filter applies to scrape targets too.  Prometheus can
        # attach the same target labels to ``up``, so never backfill a target
        # that would have been rejected by the template.  For queries without
        # an explicit job regex, jobs observed in the health result establish
        # the association and avoid relying on a naming convention.
        up_labels = (target_labels or {}).get((job, instance), {"job": job, "instance": instance})
        matches_job = job in health_jobs or _job_matches(template, job)
        if matches_job and _label_match(up_labels, template.get("labels", {})) and instance not in grouped:
            grouped[instance] = {"instance": instance, "healthy": None, "reachable": reachable}
    for instance, row in grouped.items():
        if instance not in health_seen:
            row["healthy"] = None
    instances = sorted(grouped.values(), key=lambda item: item["instance"])
    healthy = sum(bool(item["healthy"]) for item in instances)
    jobs = sorted(health_jobs - {""})
    return {
        "id": template["id"], "name": template["name"], "detail": template.get("detail", ""),
        "healthy": healthy, "total": len(instances),
        "ratio": healthy / len(instances) if instances else 0,
        "source": ", ".join(jobs) if jobs else "Prometheus exporter",
        "reachable": any(item["reachable"] is True for item in instances),
        "healthAvailable": bool(health_seen),
        "status": "unhealthy" if any(item["healthy"] is False for item in instances) else
        ("healthy" if instances and all(item["healthy"] is True for item in instances) else "unknown"),
        "instances": instances,
    }


def _network(results: dict[str, dict[str, Any]], up: dict[tuple[str, str], bool]) -> list[dict[str, Any]]:
    values: dict[str, dict[str, Any]] = {}
    for key, result in results.items():
        for labels, value in _rows(result):
            instance = _target(labels)
            values.setdefault(instance, {"instance": instance, "rx": None, "tx": None, "tcp": None,
                                         "reachable": None})[key] = value
            lookup = (str(labels.get("job", "")), instance)
            if lookup in up:
                values[instance]["reachable"] = up[lookup]
    return [values[key] for key in sorted(values)]


def _snapshot() -> dict[str, Any]:
    global _CACHE
    templates = _ensure_templates()
    enabled = [template for template in templates if template.get("enabled", True)]
    cfg = monitor.config() or {}
    source_signature = (str(cfg.get("url", "")),
                        hashlib.sha256(str(cfg.get("token", "")).encode()).hexdigest()[:12],
                        bool(cfg.get("enabled")))
    signature = (source_signature, tuple((item["id"], item.get("query"), item.get("jobPattern", ""),
                       tuple(sorted(item.get("labels", {}).items()))) for item in enabled)
    )
    now_value = time.monotonic()
    with _CACHE_LOCK:
        if _CACHE and now_value - _CACHE[0] < CACHE_SECONDS and _CACHE[1] == signature:
            return _CACHE[2]
        up_result = monitor.query(cfg, "up")
        if not up_result.get("ok"):
            result = {"reachable": False, "middleware": [], "network": [], "targets": [],
                      "errors": ["prometheus"]}
            _CACHE = (now_value, signature, result)
            return result
        up = _up_map(_rows(up_result))
        expressions = {"middleware:" + item["id"]: item["query"] for item in enabled}
        expressions.update({"network:" + key: expr for key, expr in monitor.NETWORK_QUERIES.items()})
        with ThreadPoolExecutor(max_workers=min(QUERY_WORKERS, max(1, len(expressions)))) as pool:
            futures = {key: pool.submit(monitor.query, cfg, expression)
                       for key, expression in expressions.items()}
            queried = {key: future.result() for key, future in futures.items()}
        middleware_results = {item["id"]: queried["middleware:" + item["id"]] for item in enabled}
        for key, output in middleware_results.items():
            if output.get("resultType", "vector") != "vector":
                middleware_results[key] = {"ok": False}
        network_results = {key.split(":", 1)[1]: queried[key] for key in queried if key.startswith("network:")}
        labels_by_target = {(str(labels.get("job", "")), _target(labels)): labels
                            for labels, _ in _rows(up_result)}
        cards = [_middleware(item, middleware_results[item["id"]], up, labels_by_target) for item in enabled]
        cards = [card for card in cards if card["total"] > 0]
        covered_jobs = {str(labels.get("job")) for item in enabled
                        for labels, _ in _rows(middleware_results[item["id"]])
                        if labels.get("job")
                        and (not item.get("jobPattern") or _job_matches(item, str(labels.get("job"))))
                        and _label_match(labels, item.get("labels", {}))}
        unknown = _unknown_cards(_rows(up_result), templates, covered_jobs)
        result = {
            "reachable": bool(up_result.get("ok")),
            "middleware": cards + unknown,
            "network": _network(network_results, up),
            "targets": _targets(_rows(up_result)),
            "errors": [item["id"] for item in enabled if not middleware_results[item["id"]].get("ok")]
                      + ["network:" + key for key, value in network_results.items() if not value.get("ok")],
        }
        _CACHE = (now_value, signature, result)
        return result


@router.get("/api/infrastructure")
def infrastructure():
    return _snapshot()


@router.get("/api/middleware-templates")
def list_templates():
    return _ensure_templates()


@router.post("/api/middleware-templates", status_code=201)
def create_template(request: Request, body: dict):
    item = _validate_template(body, creating=True)
    if item.get("builtin"):
        item["builtin"] = False
    with transaction() as db:
        if db.get(TEMPLATE_KIND, item["id"]):
            raise HTTPException(409, "模板 ID 已存在")
        db.put(TEMPLATE_KIND, item)
        db.log("创建", "中间件模板 · " + item["name"], item["id"], _actor(request))
    _invalidate()
    return _copy_template(item)


@router.put("/api/middleware-templates/{key}")
def update_template(key: str, request: Request, body: dict):
    with transaction() as db:
        old = db.get(TEMPLATE_KIND, key)
        if not old:
            raise HTTPException(404, "模板不存在")
        body = dict(body)
        body.pop("id", None)
        if "builtin" in body:
            body.pop("builtin")
        item = _validate_template({"id": key, **body}, old)
        item["builtin"] = bool(old.get("builtin", False))
        db.put(TEMPLATE_KIND, item)
        db.log("编辑", "中间件模板 · " + item["name"], key, _actor(request))
    _invalidate()
    return _copy_template(item)


@router.delete("/api/middleware-templates/{key}")
def delete_template(key: str, request: Request):
    with transaction() as db:
        old = db.get(TEMPLATE_KIND, key)
        if not old:
            raise HTTPException(404, "模板不存在")
        if old.get("builtin"):
            restored = next((dict(item) for item in BUILTIN_TEMPLATES if item["id"] == key), None)
            if restored is None:
                raise HTTPException(409, "内置模板无法删除")
            db.put(TEMPLATE_KIND, restored)
            db.log("恢复", "中间件模板 · " + restored["name"], key, _actor(request))
            result = _copy_template(restored)
        else:
            db.remove(TEMPLATE_KIND, key)
            db.log("删除", "中间件模板 · " + old["name"], key, _actor(request))
            result = None
    _invalidate()
    return result
