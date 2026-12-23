from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from . import schedule
import json
import logging
import math
import os
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import requests

from .db import ROOT, now, transaction
from .notifications import deliver

NETWORK_QUERIES = {
    "rx": 'sum by(instance,job) (rate(node_network_receive_bytes_total{device!~"lo|docker.*|veth.*|br-.*"}[5m]))',
    "tx": 'sum by(instance,job) (rate(node_network_transmit_bytes_total{device!~"lo|docker.*|veth.*|br-.*"}[5m]))',
    "tcp": "node_netstat_Tcp_CurrEstab",
}
QUERIES = {
    "cpu": '100 - (avg by(instance) (rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)',
    "memory": "100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)",
    "disk": 'max(100 * (1 - node_filesystem_avail_bytes{fstype!~"tmpfs|overlay|squashfs"} / node_filesystem_size_bytes{fstype!~"tmpfs|overlay|squashfs"}))',
    "latency": "histogram_quantile(0.95, sum by(le) (rate(http_request_duration_seconds_bucket[5m])))",
    **{key: f"sum({expr})" for key, expr in NETWORK_QUERIES.items()},
}
INTERVAL = max(0.3, float(os.getenv("WATCH_INTERVAL", "30")))
PROBE_LOCKS = [threading.Lock() for _ in range(32)]


def config():
    with transaction() as db:
        return db.get("settings", "prometheus")


def query(cfg, expression):
    if not cfg.get("enabled") or not cfg.get("url"):
        return dict(ok=False, message="请配置并启用 Prometheus")
    headers = {"Authorization": "Bearer " + cfg["token"]} if cfg.get("token") else {}
    try:
        response = requests.get(cfg["url"].rstrip("/") + "/api/v1/query", params={"query": expression},
                                headers=headers, timeout=(3, 6), allow_redirects=False)
        response.raise_for_status()
        body = response.json()
        data = body["data"]
        if body["status"] == "success":
            return dict(ok=True, message=f"查询成功 · {len(data['result'])} 条时序",
                        query=expression, resultType=data["resultType"], data=data["result"])
    except (requests.RequestException, ValueError, KeyError, TypeError):
        pass
    return dict(ok=False, message="Prometheus 查询失败，请检查连接和表达式")


def samples(result):
    if not result.get("ok"):
        return
    rows = result.get("data") or []
    if result.get("resultType") == "scalar":
        rows = [{"value": rows}]
    for row in rows:
        try:
            v = float(row["value"][1])
            if math.isfinite(v):
                yield row.get("metric", {}), v
        except (ValueError, TypeError, IndexError, KeyError):
            continue


def collect():
    cfg = config()
    if not query(cfg, "up")["ok"]:
        return
    values = {}
    for name, expression in QUERIES.items():
        numbers = [v for _, v in samples(query(cfg, cfg.get(name) or expression))]
        if numbers:
            values[name] = sum(numbers) / len(numbers) * (1000 if name == "latency" else 1)
    with transaction() as db:
        if db.get("settings", "prometheus") != cfg:
            return
        cfg["lastCheck"] = now()
        db.put("settings", cfg)
        for key, value in values.items():
            db.execute("INSERT INTO metric_sample(sample_time,name,sample_value) VALUES(?,?,?)", now(), key, value)
            bound = db.execute("SELECT id FROM metric_sample WHERE name=? ORDER BY id DESC LIMIT 1 OFFSET 499", key)
            if bound:
                db.execute("DELETE FROM metric_sample WHERE name=? AND id<?", key, bound[0]["id"])


def probe(svc):
    started = time.monotonic()
    runner = svc.get("engine") == "httprunner"
    result = dict(runner="HttpRunner" if runner else "Python HTTP", status="异常")
    try:
        if runner:
            # One interpreter and dependency set. Each YAML request owns its timeout, including retries.
            with tempfile.TemporaryDirectory(prefix="watch-case-") as directory:
                Path(directory, "health_check.yaml").write_text(svc["testYaml"], encoding="utf8")
                env = {k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "LANG") if k in os.environ}
                env.update(DISABLE_GA="true", DISABLE_SENTRY="true", HOME=directory)
                proc = subprocess.run([sys.executable, "-I", "-X", "utf8", str(ROOT / "probe.py")],
                                      cwd=directory, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                report = json.loads(proc.stdout)
                if not isinstance(report, dict) or not isinstance(report.get("testOutput"), str):
                    raise ValueError("Invalid probe result")
                result["testOutput"] = report["testOutput"][:1000]
                if not proc.returncode and not report.get("error"):
                    result["status"] = "正常"
                else:
                    result["error"] = str(report.get("error") or "HttpRunner 用例失败")[:600]
                    result["failedStep"] = str(report.get("failedStep") or "")[:120]
        else:
            timeout = min(600, max(.2, int(svc.get("timeout", 5000)) / 1000))
            expected = int(svc.get("expectedStatus", 200))
            with requests.request(svc.get("method", "GET"), svc["url"], timeout=timeout,
                                  stream=True, allow_redirects=False) as response:
                result.update(httpStatus=response.status_code, expectedStatus=expected)
                if response.status_code == expected:
                    result["status"] = "正常"
                else:
                    result["error"] = f"实际 HTTP {response.status_code}，预期 {expected}"
    except requests.Timeout:
        result["error"] = "探测超时"
    except (OSError, requests.RequestException, KeyError, ValueError):
        result["error"] = "探测失败，请检查连接和用例"
    result.update(lastProbe=now(), latency=max(1, round(1000 * (time.monotonic() - started))))
    return result


TRANSIENT = ("lastProbe", "latency", "error", "failedStep", "httpStatus", "runner", "testOutput", "rpm")


def run_service(key, actor=None):
    from . import probe_rules

    with PROBE_LOCKS[hash(key) % len(PROBE_LOCKS)]:
        with transaction() as db:
            old = db.get("service", key)
        started = datetime.now(timezone.utc)
        if not old or (actor is None and not schedule.due(old, started)):
            return None
        result = probe(old)
        with transaction() as db:
            if db.get("service", key) != old:
                return result
            current = {k: v for k, v in old.items() if k not in TRANSIENT}
            current.update(result)
            if actor is None:
                end = datetime.now(timezone.utc)
                seconds = old.get("intervalSeconds", INTERVAL)
                current["nextRunAt"] = schedule.utcstamp(schedule.deadline(old, end, seconds))
            db.record_run(key, schedule.utcstamp(started), actor is not None, result)
            db.put("service", current)
            if actor:
                db.log("探测", old["name"], result["status"], actor)
            pending = probe_rules.evaluate(db, old, result)
        for source, data, rule_id in pending:
            deliver(source, data, rule_id)
        return result


def scheduler(stop):
    pending = {}
    with ThreadPoolExecutor(max_workers=4, thread_name_prefix="probe") as pool:
        while not stop.wait(min(INTERVAL, 1)):
            for key, job in list(pending.items()):
                if job.done():
                    del pending[key]
                    try:
                        job.result()
                    except Exception:
                        logging.exception("Probe failed: %s", key)
            try:
                with transaction() as db:
                    cases = db.items("service")
                instant = datetime.now(timezone.utc)
                for case in sorted(cases, key=lambda c: c.get("nextRunAt") or ""):
                    if len(pending) >= 4 or stop.is_set():
                        break
                    key = case["id"]
                    if key not in pending and schedule.due(case, instant):
                        pending[key] = pool.submit(run_service, key)
            except Exception:
                logging.exception("Could not schedule probes")


def loop(job, stop):
    while not stop.wait(INTERVAL):
        try:
            job()
        except Exception:
            logging.exception("Scheduled task failed: %s", job.__name__)
