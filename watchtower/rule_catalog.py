"""Shared display metadata for rule setup, alert delivery and offline previews."""
import operator


RULE_TEMPLATES = [
    dict(id="probe_failure", name="接口探测失败", type="probe", serviceId="*",
         description="按用例统计连续失败次数，恢复成功后清零。请检查失败步骤、依赖服务及断言。",
         operator=">=", threshold=1, severity="critical", repeat_interval_minutes=0),
    dict(id="cpu_usage", name="CPU 使用率", description="主机 CPU 使用率持续过高。",
         query='100 - (avg by(instance) (rate(node_cpu_seconds_total{mode="idle"}[5m])) * 100)',
         operator=">", threshold=85, duration="5m", severity="warning"),
    dict(id="memory_usage", name="内存使用率", description="主机内存使用率持续过高。",
         query="100 * (1 - node_memory_MemAvailable_bytes / node_memory_MemTotal_bytes)",
         operator=">", threshold=85, duration="5m", severity="warning"),
    dict(id="disk_usage", name="磁盘使用率", description="文件系统磁盘使用率持续过高。",
         query='100 * (1 - node_filesystem_avail_bytes{fstype!~"tmpfs|overlay|squashfs"} / node_filesystem_size_bytes{fstype!~"tmpfs|overlay|squashfs"})',
         operator=">", threshold=85, duration="5m", severity="warning"),
    dict(id="inode_usage", name="磁盘 inode 使用率", description="文件系统 inode 使用率持续过高。",
         query='100 * (1 - node_filesystem_files_free{fstype!~"tmpfs|overlay|squashfs"} / node_filesystem_files{fstype!~"tmpfs|overlay|squashfs"})',
         operator=">", threshold=85, duration="5m", severity="warning"),
    dict(id="host_down", name="主机存活", description="检查采集目标和网络连接。默认检查全部 up 指标，包括中间件采集器。",
         query="up", operator="<", threshold=1, duration="1m", severity="critical"),
    dict(id="latency_p95", name="接口 P95 延迟", description="根据 Prometheus 请求时长直方图判断接口延迟。需要采集 http_request_duration_seconds_bucket 指标。",
         query="histogram_quantile(0.95, sum by(le) (rate(http_request_duration_seconds_bucket[5m])))",
         operator=">", threshold=0.8, duration="2m", severity="critical"),
    dict(id="load15", name="主机 15 分钟负载", description="主机 15 分钟平均负载持续过高。",
         query='node_load15 / on(instance,job) group_left count by(instance,job) (node_cpu_seconds_total{mode="idle"})',
         operator=">", threshold=1.5, duration="5m", severity="warning"),
]

OPS = {">": operator.gt, ">=": operator.ge, "<": operator.lt, "<=": operator.le, "==": operator.eq, "=": operator.eq}
LEVELS = {"critical": "严重", "warning": "警告", "info": "提示"}


def duration(text):
    return int(text[:-1]) * {"s": 1, "m": 60, "h": 3600, "d": 86400}[text[-1]]


UNITS = {"cpu_usage": "%", "memory_usage": "%", "disk_usage": "%", "inode_usage": "%",
         "load15": " 倍", "latency_p95": " 秒", "probe_failure": " 次"}
OPERATORS = {">": "大于", ">=": "大于或等于", "<": "小于", "<=": "小于或等于",
             "=": "等于", "==": "等于"}
DURATIONS = {"s": "秒", "m": "分钟", "h": "小时", "d": "天"}


def template_id(rule):
    """Match legacy rules by exact expression, never guess units from a display name."""
    if rule.get("type") == "probe":
        return "probe_failure"
    if isinstance(rule.get("templateId"), str) and rule["templateId"]:
        return rule["templateId"]
    query = (rule.get("query") or "").strip()
    return next((t["id"] for t in RULE_TEMPLATES if query and t.get("query") == query), "custom")


def display_fields(rule):
    duration = rule.get("duration") or "0s"
    wait = int(duration[:-1])
    return {"unit": UNITS.get(template_id(rule), ""),
            "duration": f"{wait} {DURATIONS[duration[-1]]}" if wait else ""}


def preview_scope(rule):
    if rule.get("type") == "probe":
        scope = "全部用例" if rule.get("serviceId", "*") == "*" else "指定用例"
        return f"{scope} · 连续失败 {rule['threshold']} 次触发"
    scope = rule.get("target_pattern") or "*"
    if scope == "*":
        scope = "全部采集目标"
    fields = display_fields(rule)
    wait = "持续 " + fields["duration"] if fields["duration"] else "立即触发"
    op = OPERATORS[rule.get("operator", ">")]
    return f"{scope} · {op} {rule['threshold']}{fields['unit']}，{wait}"
