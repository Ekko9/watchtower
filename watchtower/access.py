"""Central HTTP access policy. New API routes are administrator-only by default."""
import re

from fastapi import Request
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse

from . import auth


PUBLIC = {("GET", "/api/health"), ("GET", "/api/auth/status"),
          ("POST", "/api/auth/login")}
SELF_SERVICE = {("POST", "/api/auth/logout"), ("POST", "/api/auth/password")}
DASHBOARD = {
    "/api/overview", "/api/services", "/api/metrics/history", "/api/alerts", "/api/rules",
    "/api/rules/templates", "/api/infrastructure", "/api/middleware-templates",
    "/api/prometheus/query", "/api/settings/prometheus",
}
BUSINESS = {"services", "channels", "templates", "subscriptions", "rules", "middleware-templates"}
SERVICE_FIELDS = {
    "id", "name", "group", "icon", "color", "engine", "enabled", "status", "lastProbe", "latency",
    "failedStep", "httpStatus", "intervalSeconds", "nextRunAt", "windowStart", "windowEnd",
    "createdAt", "updatedAt",
}


def visible_service(request, service):
    if request.state.user["role"] == auth.VIEWER:
        return {k: v for k, v in service.items() if k in SERVICE_FIELDS}
    return service


def allowed(role, method, path):
    if role == auth.ADMIN:
        return True
    if (method, path) in SELF_SERVICE:
        return True
    if method == "GET" and path in DASHBOARD:
        return True
    if role != auth.OPERATOR:
        return False
    parts = path.removeprefix("/api/").split("/")
    if len(parts) == 1 and parts[0] in BUSINESS:
        return method in ("GET", "POST")
    if len(parts) == 2 and parts[0] in BUSINESS and method in ("PUT", "DELETE"):
        return True
    if method == "GET":
        return path in ("/api/notifications", "/api/channels/presets", "/api/channels/preview-scenarios") or (
            re.fullmatch("/api/services/[^/]+/runs", path) is not None)
    if method == "POST":
        return path in ("/api/services/validate", "/api/channels/preview") or (
            re.fullmatch("/api/(services/[^/]+/run|channels/[^/]+/test|alerts/[^/]+/ack)", path) is not None)
    return False


def same_origin(request):
    site = request.headers.get("sec-fetch-site")
    if site and site not in ("same-origin", "none"):
        return False
    origin = request.headers.get("origin")
    scheme = "https" if auth.secure(request) else "http"
    return origin is None or origin.lower() == scheme + "://" + request.headers.get("host", "").lower()


class AccessPolicy:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path, method = scope["path"], scope["method"]

        async def protected_send(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Frame-Options"] = "DENY"
                headers["X-Content-Type-Options"] = "nosniff"
                headers["Referrer-Policy"] = "same-origin"
                if path.startswith("/api/"):
                    headers["Cache-Control"] = "no-store"
            await send(message)

        async def deny(status, detail):
            await JSONResponse({"message": detail}, status_code=status)(scope, receive, protected_send)

        if path != "/" and not path.startswith("/static/"):
            request = Request(scope)
            if method not in ("GET", "HEAD", "OPTIONS") and not same_origin(request):
                return await deny(403, "仅支持同源操作，请从平台页面提交")
            request.state.user = None
            if (method, path) not in PUBLIC or path == "/api/auth/status":
                token = request.cookies.get(auth.COOKIE)
                if token:
                    request.state.user = await run_in_threadpool(auth.get_session, token)
            if (method, path) not in PUBLIC:
                if not request.state.user:
                    return await deny(401, "请先登录或重新登录")
                if request.state.user["mustChangePassword"] and (method, path) not in SELF_SERVICE:
                    return await deny(403, "首次登录请先修改密码")
                if not allowed(request.state.user["role"], method, path):
                    return await deny(403, "当前账号无权执行此操作")
        await self.app(scope, receive, protected_send)
