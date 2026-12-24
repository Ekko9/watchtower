#!/usr/bin/env bash
set -euo pipefail
cd -- "$(dirname -- "$0")"
umask 077
if (( $# )); then echo '请直接编辑 .env 后运行 bash install.sh' >&2; exit 2; fi
if [[ ! -f .env ]]; then echo '缺少隐藏文件 .env，请一并上传。' >&2; exit 1; fi
chmod 600 .env
# Let Compose parse quoted values. Do not execute .env as a shell script.
unset DB_TYPE DB_HOST DB_PORT DB_NAME DB_USER DB_PASSWORD DB_SSL_CA_BASE64 WATCH_PORT WATCH_BIND \
      WATCH_JOBS WATCH_INTERVAL WATCH_COOKIE_SECURE PROMETHEUS_URL
compose=(docker compose --env-file .env -f docker-compose.yaml)
docker compose version
docker info >/dev/null
"${compose[@]}" config --quiet

archive='@@ARCHIVE@@'
expected='@@IMAGE_ID@@'
printf '%s  %s\n' '@@SHA256@@' "$archive" | sha256sum -c -
image=$("${compose[@]}" config --images)
if [[ "$(docker image inspect "$image" --format '{{.Id}}' 2>/dev/null || true)" != "$expected" ]]; then
  docker load -i "$archive"
fi
if [[ "$(docker image inspect "$image" --format '{{.Id}}')" != "$expected" ]]; then
  echo '镜像版本和部署文件不匹配。' >&2
  exit 1
fi

# Validate the new settings before replacing any running container.
"${compose[@]}" run --rm -T --no-deps watchtower python - <<'PY'
import math
import os
import sys
from watchtower.db import mysql_config, initial_prometheus_url, transaction
try:
    cfg = mysql_config()
    initial_prometheus_url()
    if os.environ['WATCH_JOBS'] not in ('0', '1'):
        sys.exit('WATCH_JOBS 应为 0 或 1')
    if os.environ['WATCH_COOKIE_SECURE'] not in ('0', '1'):
        sys.exit('WATCH_COOKIE_SECURE 应为 0 或 1')
except ValueError as exc:
    sys.exit(str(exc))
try:
    value = float(os.environ['WATCH_INTERVAL'])
except ValueError:
    sys.exit('WATCH_INTERVAL 应为正数')
if not math.isfinite(value) or value <= 0:
    sys.exit('WATCH_INTERVAL 应为正数')
if cfg is not None:
    try:
        with transaction() as db:
            db.execute("SELECT 1")
            if "ssl" in cfg and not db.execute("SHOW SESSION STATUS LIKE 'Ssl_cipher'")[0]["Value"]:
                sys.exit("MySQL 未建立 TLS 连接，请检查服务端配置。")
    except Exception as exc:
        if "cryptography" in str(exc):
            sys.exit("MySQL 认证需要加密连接，请在 .env 配置 DB_SSL_CA_BASE64 并核对 DB_HOST。")
        code = exc.args[0] if exc.args and isinstance(exc.args[0], int) else type(exc).__name__
        sys.exit(f"MySQL 连接检查失败（{code}），请检查地址、端口、库名、账号权限和证书。")
    print("MySQL 连接检查通过" + ("，已启用 TLS" if "ssl" in cfg else ""))
PY

if ! "${compose[@]}" up -d --pull never --wait --wait-timeout 120; then
  echo '启动失败，请检查 .env 中的端口及数据库连接。查看日志可执行 docker compose logs --tail 60 watchtower。' >&2
  "${compose[@]}" ps -a
  exit 1
fi
echo 'Watchtower 已就绪，宿主机访问地址为'
"${compose[@]}" port watchtower 8080
echo '未设置管理员时，请执行下方命令生成 15 分钟内有效的一次性初始化码，然后在浏览器设置账号和密码。'
echo 'docker compose exec watchtower python -m watchtower.auth setup-code'
