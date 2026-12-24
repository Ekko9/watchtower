"""Local accounts, one-time bootstrap and revocable server-side sessions."""
import argparse
import getpass
import hashlib
import os
import re
import secrets
import threading
import time
from collections import deque

from fastapi import APIRouter, HTTPException, Request, Response

from .db import initialize, now, transaction

router = APIRouter(prefix="/api/auth")
ADMIN, OPERATOR, VIEWER = "管理员", "运维人员", "查看者"
ROLES = (ADMIN, OPERATOR, VIEWER)
COOKIE = "watchtower_session"
LIFETIME = 12 * 3600
ROUNDS = 600_000
USERNAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{2,47}")
PROFILE = ("id", "name", "email", "role", "status", "createdAt", "updatedAt")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def password_hash(password, salt, rounds):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), rounds).hex()


def make_credential(key, username, password):
    if not isinstance(password, str) or not 12 <= len(password) <= 128 or not password.strip():
        raise HTTPException(400, "密码须为 12–128 个字符，不能全为空白")
    salt = secrets.token_hex(16)
    return dict(id=key, username=username, salt=salt, rounds=ROUNDS,
                verifier=password_hash(password, salt, ROUNDS))


def matches(credential, password):
    if not isinstance(password, str) or len(password) > 128:
        return False
    # Run the same KDF for unknown accounts.
    c = credential or dict(salt="00" * 16, rounds=ROUNDS, verifier="00" * 32)
    result = password_hash(password, c["salt"], c["rounds"])
    return secrets.compare_digest(c["verifier"], result) and bool(credential)


def check_username(username):
    if not isinstance(username, str) or not USERNAME.fullmatch(username):
        raise HTTPException(400, "账号须为 3–48 位，以字母或数字开头，可含点、下划线和短横线")
    return username


def find_account(db, username):
    if isinstance(username, str) and USERNAME.fullmatch(username):
        return next((c for c in db.items("credential") if c["username"].lower() == username.lower()), None)


def public_user(item, credential):
    # Never interpret arbitrary fields in user records created before authentication.
    return dict({k: item[k] for k in PROFILE if k in item},
                username=credential["username"] if credential else "", hasPassword=bool(credential))


def principal(db, key):
    user = db.get("user", key)
    credential = db.get("credential", key)
    if user and credential and user.get("status") == "正常" and user.get("role") in ROLES:
        return dict(id=key, username=credential["username"], name=user["name"], role=user["role"])


def lock_accounts(db):
    # Serialize account updates with the out-of-process administrator CLI.
    if db.mysql:
        db.execute("SELECT id FROM managed_item WHERE kind='auth' AND id='bootstrap' FOR UPDATE")
    else:
        db.execute("BEGIN IMMEDIATE")


def check_user_key(db, key):
    # MySQL may match alternate capitalizations. Use a single spelling for
    # profile, credential and session IDs on both database engines.
    rows = db.execute("SELECT id FROM managed_item WHERE kind='user' AND id=?", key)
    if rows and rows[0]["id"] != key:
        raise HTTPException(409, "账号 ID 大小写不匹配，请刷新列表")


def configured(db):
    return bool((db.get("auth", "bootstrap") or {}).get("configured"))


def require_current_session(db, request):
    # Recheck inside the account lock. A second administrator may have just
    # revoked this request's session or demoted it since the middleware ran.
    user = request.state.user
    session = db.get("session", digest(request.cookies[COOKIE]))
    if (not session or session["expires"] <= time.time() or session["userId"] != user["id"]
            or principal(db, user["id"]) != user):
        raise HTTPException(401, "账号已变更，请重新登录")


def setup_code():
    code = secrets.token_urlsafe(24)
    with transaction() as db:
        lock_accounts(db)
        if configured(db) or db.items("credential"):
            raise HTTPException(409, "管理员已初始化。忘记密码请使用 reset-password")
        db.put("auth", dict(id="bootstrap", digest=digest(code), expires=time.time() + 900))
        db.log("生成初始化码", "管理员初始化", actor="服务器控制台")
    return code


def revoke(db, key):
    for session in db.items("session"):
        if session["userId"] == key or session["expires"] <= time.time():
            db.remove("session", session["id"])


def save_user(db, key, changes, current):
    """Only credential records can enable sign-in. Legacy contacts start without one."""
    old = db.get("user", key)
    credential = db.get("credential", key)
    username = changes.get("username", (credential or {}).get("username", ""))
    password = changes.get("password", "")
    item = dict(role=VIEWER, status="正常", createdAt=now())
    item.update({k: old[k] for k in PROFILE if old and k in old})
    item.update({k: changes[k] for k in ("name", "email", "role", "status") if k in changes})
    item.update(id=key, updatedAt=now())
    if not isinstance(item.get("name"), str) or not 1 <= len(item["name"].strip()) <= 120:
        raise HTTPException(400, "姓名应为 1–120 个字符")
    item["name"] = item["name"].strip()
    if not isinstance(item.get("email", ""), str) or len(item.get("email", "")) > 254:
        raise HTTPException(400, "邮箱格式无效")
    if item["role"] not in ROLES or item["status"] not in ("正常", "停用"):
        raise HTTPException(400, "角色或账号状态无效")
    if old and current and key.lower() == current["id"].lower():
        if item["status"] != "正常" or item["role"] != ADMIN or username != current["username"]:
            raise HTTPException(409, "不能停用、降级或更改自己的登录账号，请保留可用管理员")
        if password:
            raise HTTPException(400, "请从个人菜单修改自己的密码")
    if not old or credential or password or username:
        check_username(username)
        existing = find_account(db, username)
        if existing and existing["id"] != key:
            raise HTTPException(409, "该登录账号已存在")
        if not credential or password != "":
            credential = make_credential(key, username, password)
        if password or username != credential["username"] or any(
                old and item[k] != old.get(k) for k in ("role", "status")):
            revoke(db, key)
        credential["username"] = username
        db.put("credential", credential)
    db.put("user", item)
    return public_user(item, credential)


def delete_user(db, key, current):
    if key.lower() == current["id"].lower():
        raise HTTPException(409, "不能删除自己，请保留可用管理员")
    revoke(db, key)
    db.remove("credential", key)


def get_session(token):
    if not token or not re.fullmatch(r"[A-Za-z0-9_-]{43}", token):
        return None
    with transaction() as db:
        session = db.get("session", digest(token))
        if session:
            if session["expires"] > time.time():
                return principal(db, session["userId"])
            db.remove("session", session["id"])


def secure(request):
    return request.url.scheme == "https" or os.getenv("WATCH_COOKIE_SECURE") == "1"


def start_session(db, key, request, response):
    user = principal(db, key)
    if not user:
        raise HTTPException(401, "账号或密码错误，或账号已停用")
    # Bound session storage even when people repeatedly sign in without signing out.
    active = []
    for session in db.items("session"):
        if session["expires"] <= time.time():
            db.remove("session", session["id"])
        elif session["userId"] == key:
            active.append(session)
    for session in sorted(active, key=lambda s: s["expires"])[:-9]:
        db.remove("session", session["id"])
    token = secrets.token_urlsafe(32)
    db.put("session", dict(id=digest(token), userId=key, expires=time.time() + LIFETIME))
    response.set_cookie(COOKIE, token, max_age=LIFETIME, httponly=True, secure=secure(request), samesite="strict")
    db.log("登录成功", "平台登录", actor=user["username"])
    return dict(configured=True, authenticated=True, user=user)


def clear_cookie(request, response):
    response.delete_cookie(COOKIE, httponly=True, secure=secure(request), samesite="strict")
    return dict(configured=True, authenticated=False, user=None)


# One application worker per installation. Reserve a slot before doing password work
# so simultaneous attempts are limited too. Never use forwarded client headers here.
_attempts = {}
_attempt_lock = threading.Lock()


def throttle(request):
    source = request.client.host if request.client else "local"
    with _attempt_lock:
        t = time.monotonic()
        if len(_attempts) >= 4096:
            for key in list(_attempts):
                if _attempts[key][-1] <= t - 60:
                    del _attempts[key]
        bucket = _attempts.setdefault(source if len(_attempts) < 4096 else "shared", deque())
        while bucket and bucket[0] <= t - 60:
            bucket.popleft()
        if len(bucket) >= 10:
            raise HTTPException(429, "尝试次数过多，请一分钟后重试")
        bucket.append(t)
    return bucket, t


def success(attempt):
    bucket, t = attempt
    with _attempt_lock:
        if t in bucket:
            bucket.remove(t)


@router.get("/status")
def status(request: Request):
    user = request.state.user
    with transaction() as db:
        return dict(configured=configured(db), authenticated=bool(user), user=user)


@router.post("/setup")
def setup(request: Request, response: Response, body: dict):
    attempt = throttle(request)
    code = body.get("setupCode")
    with transaction() as db:
        lock_accounts(db)
        state = db.get("auth", "bootstrap") or {}
        if state.get("configured") or db.items("credential"):
            raise HTTPException(409, "管理员已初始化，请直接登录")
        if (not isinstance(code, str) or len(code) > 128 or state.get("expires", 0) <= time.time()
                or not secrets.compare_digest(state["digest"], digest(code))):
            db.log("初始化失败", "初始化码无效或过期", actor="匿名")
        else:
            admin = db.get("user", "admin") or {}
            data = dict(name=body.get("name") or admin.get("name") or "平台管理员", role=ADMIN,
                        status="正常", username=body.get("username"), password=body.get("password"))
            user = save_user(db, "admin", data, None)
            db.put("auth", dict(id="bootstrap", configured=True))
            db.log("初始化管理员", user["name"], actor=user["username"])
            success(attempt)
            return start_session(db, "admin", request, response)
    raise HTTPException(403, "初始化码无效或已过期，请在服务器重新生成")


@router.post("/login")
def login(request: Request, response: Response, body: dict):
    attempt = throttle(request)
    with transaction() as db:
        credential = find_account(db, body.get("username"))
    valid = matches(credential, body.get("password"))
    with transaction() as db:
        lock_accounts(db)
        if valid and db.get("credential", credential["id"]) == credential and principal(db, credential["id"]):
            success(attempt)
            return start_session(db, credential["id"], request, response)
        subject = "平台登录" + (" · " + credential["username"] if credential else "")
        db.log("登录失败", subject, "账号或密码错误，或账号已停用", "匿名")
    raise HTTPException(401, "账号或密码错误，或账号已停用")


@router.post("/logout")
def logout(request: Request, response: Response):
    with transaction() as db:
        db.remove("session", digest(request.cookies[COOKIE]))
        db.log("退出登录", "平台登录", actor=request.state.user["username"])
    return clear_cookie(request, response)


@router.post("/password")
def change_password(request: Request, response: Response, body: dict):
    attempt = throttle(request)
    user = request.state.user
    with transaction() as db:
        lock_accounts(db)
        require_current_session(db, request)
        credential = db.get("credential", user["id"])
        if matches(credential, body.get("currentPassword")):
            if body.get("newPassword") == body.get("currentPassword"):
                raise HTTPException(400, "新密码不能与当前密码相同")
            db.put("credential", make_credential(user["id"], user["username"], body.get("newPassword")))
            revoke(db, user["id"])
            db.log("修改密码", "个人账号", actor=user["username"])
            success(attempt)
            return clear_cookie(request, response)
        db.log("修改密码失败", "个人账号", actor=user["username"])
    raise HTTPException(400, "当前密码错误")


def reset_password(username):
    password = getpass.getpass("输入新密码：")
    if password != getpass.getpass("再次输入新密码："):
        raise HTTPException(400, "两次密码不一致")
    with transaction() as db:
        lock_accounts(db)
        credential = find_account(db, username)
        user = principal(db, credential["id"]) if credential else None
        if not user or user["role"] != ADMIN:
            raise HTTPException(400, "未找到可用管理员，请检查登录账号")
        db.put("credential", make_credential(user["id"], user["username"], password))
        revoke(db, user["id"])
        db.log("重置管理员密码", user["username"], actor="服务器控制台")
    print("密码已更新，原会话已失效")


def main():
    parser = argparse.ArgumentParser(description="Watchtower 管理员初始化与密码恢复")
    actions = parser.add_subparsers(dest="command", required=True)
    actions.add_parser("setup-code")
    actions.add_parser("reset-password").add_argument("username")
    args = parser.parse_args()
    try:
        initialize()
        if args.command == "setup-code":
            print(setup_code())
        else:
            reset_password(args.username)
    except HTTPException as exc:
        parser.exit(1, exc.detail + "\n")


if __name__ == "__main__":
    main()
