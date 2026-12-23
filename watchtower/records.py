"""Page and delete explicit, scoped log entries on both SQLite and MySQL."""
from fastapi import APIRouter, HTTPException, Request

from .db import transaction

router = APIRouter()
DELIVERY = "action IN ('通知成功','通知失败','跳过通知','测试通知')"
AUDIT = ("actor", "action", "subject", "detail", "at")
RUN = ("source", "status", "detail", "started", "finished")


def _scope(db, kind, key):
    if kind == "runs":
        service = db.get("service", key)
        if not service:
            raise HTTPException(404, "用例不存在")
        return "probe_runs", "service_id=?", [key], "执行记录 · " + service["name"]
    if kind == "notifications":
        return "audit_log", DELIVERY, [], "通知记录"
    return "audit_log", "1=1", [], "审计日志"


def _list(kind, key, page, size, q, limit):
    with transaction() as db:
        table, where, params, _ = _scope(db, kind, key)
        if q.strip():
            columns = RUN if kind == "runs" else AUDIT
            where += " AND (" + " OR ".join(f"INSTR(LOWER({c}), LOWER(?))>0" for c in columns) + ")"
            params.extend([q.strip()[:200]] * len(columns))
        base = f" FROM {table} WHERE {where}"
        select = "SELECT *" + base + " ORDER BY id DESC LIMIT ?"
        if page is None:  # Older clients request an array.
            return db.execute(select, *params, max(1, min(500, limit)))
        total = db.execute("SELECT COUNT(*) AS n" + base, *params)[0]["n"]
        size = min(100, max(1, size))
        page = max(1, min((total + size - 1) // size, page))
        rows = db.execute(select + " OFFSET ?", *params, size, (page - 1) * size)
        return dict(items=rows, total=total, page=page, pageSize=size)


def _delete(request, kind, key, body):
    ids = body.get("ids")
    if not isinstance(ids, list) or not 1 <= len(ids) <= 100 or any(
            type(i) is not int or not 0 < i < 2**63 for i in ids):
        raise HTTPException(400, "请选择 1 至 100 条有效记录")
    ids = sorted(set(ids))
    with transaction() as db:
        table, where, params, subject = _scope(db, kind, key)
        scope = f" FROM {table} WHERE {where} AND id IN ({','.join('?' for _ in ids)})"
        count = db.execute("SELECT COUNT(*) AS n" + scope, *params, *ids)[0]["n"]
        if count != len(ids):
            raise HTTPException(409, "记录已变更或不属于当前列表，请刷新后重试")
        db.execute("DELETE" + scope, *params, *ids)
        db.log("删除记录", subject, f"共 {count} 条，ID " + ",".join(map(str, ids)),
               request.headers.get("X-Actor", "平台管理员")[:100])
        return {"deleted": count}


@router.get("/api/audit")
def audit(limit: int = 100, page: int | None = None, pageSize: int = 10, q: str = ""):
    return _list("audit", None, page, pageSize, q, limit)


@router.get("/api/notifications")
def notifications(page: int | None = None, pageSize: int = 10, q: str = ""):
    return _list("notifications", None, page, pageSize, q, 200)


@router.get("/api/services/{key}/runs")
def runs(key: str, page: int | None = None, pageSize: int = 10, q: str = ""):
    return _list("runs", key, page, pageSize, q, 200)


@router.delete("/api/audit")
def delete_audit(request: Request, body: dict):
    return _delete(request, "audit", None, body)


@router.delete("/api/notifications")
def delete_notifications(request: Request, body: dict):
    return _delete(request, "notifications", None, body)


@router.delete("/api/services/{key}/runs")
def delete_runs(key: str, request: Request, body: dict):
    return _delete(request, "runs", key, body)
