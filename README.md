# Watchtower 监控平台部署手册

Watchtower 使用 Python、FastAPI、Uvicorn 和 HttpRunner 4.3.5。一个进程同时提供页面、API、指标采集、业务探测和告警调度。前端静态文件随应用发布，无需安装 JDK、Node.js 或单独的 HttpRunner 服务。

首次使用可先阅读[平台使用手册](docs/USER_GUIDE.md)，了解大屏、Prometheus、中间件发现、告警通知和 HttpRunner 业务探测。Linux 新装、离线安装包和升级流程见下方部署章节；接口与现有服务器说明见[部署环境说明](DEPLOYMENT.md)。

## 首次登录

**初始密码已公开。** 启动前只允许本机或指定管理机访问。部署人员用内置管理员 `admin` 和初始密码 `Watchtower@123` 登录，按提示修改密码，用新密码重新登录后再向其他可信来源开放。

仅当数据库尚未完成账号初始化且没有任何登录凭据时，平台才会自动创建内置管理员。已有账号的实例升级后继续使用原账号和密码，平台不会覆盖账号或重建 `admin`。

所有角色首次使用临时密码登录后，必须先改密才能使用平台。这包括内置管理员、管理员新建的账号、从旧用户资料开通的账号，以及经管理员或 `reset-password` 重置密码的账号。新密码须为 12–128 个字符，不能与当前密码相同，也不能使用公开初始密码。修改或重置密码会让该账号的所有会话失效，需重新登录。

## Docker Compose 部署与登录

在 Linux x86_64 上将 `watchtower-monitor:2026.12.24-6` 的五个发布文件放到同一个目录，包括隐藏文件 `.env`。填写数据库配置后执行安装命令。默认 SQLite 可以直接启动。外部 MySQL 首次建库时按 `init_mysql.sql` 授权，升级已有库无需执行 SQL。

```bash
bash install.sh
```

默认从服务器本机打开 [平台首页](http://127.0.0.1:8080/)，按[首次登录](#首次登录)完成改密。忘记管理员密码时，在部署目录运行 `docker compose exec watchtower python -m watchtower.auth reset-password USERNAME`，将 `USERNAME` 换成启用中的管理员用户名，按提示设置临时密码。离线镜像制作、TLS 和升级步骤见仓库的 `deploy/docker/README.md`。

## Linux 一键部署

下载适用于 `Linux x86_64`、glibc 2.17 及以上版本的[单文件离线安装包](dist/watchtower-linux-x86_64.run)，上传至使用 systemd 的服务器后运行。

```bash
sudo bash watchtower-linux-x86_64.run
```

安装包内含 Python 3.12、HttpRunner 和项目依赖，目标机无需联网安装 Python。首次启动默认使用 SQLite，只允许本机访问，且保持 Prometheus 关闭。向导可配置管理机 IP、数据源和访问端口。可用以下命令自检，无需安装服务。

```bash
bash watchtower-linux-x86_64.run --check
```

升级已有平台可执行 `sudo bash watchtower-linux-x86_64.run --upgrade`。完整说明见 [Linux 部署手册](deploy/linux/README.md)。

安装完成后按[首次登录](#首次登录)操作。忘记管理员密码时，单文件和压缩包部署可在服务器执行以下命令，将 `USERNAME` 换成启用中的管理员用户名，按提示设置临时密码。旧版手工部署请按[密码恢复说明](DEPLOYMENT.md#首次登录与恢复密码)使用原虚拟环境。

```bash
sudo -u watchalert sh -c 'cd /opt/watch/python && set -a && . /opt/watch/watchtower.env && exec ./runtime/bin/python3.12 -B -m watchtower.auth reset-password USERNAME'
```

| 文件 | 用途 |
| --- | --- |
| [单文件离线安装包](dist/watchtower-linux-x86_64.run) | 推荐下载项，传入 Linux 后直接运行 |
| [安装包校验值](dist/watchtower-linux-x86_64.run.sha256) | 核对单文件完整性 |
| [MySQL 初始化 SQL](dist/init_mysql.sql) | MySQL 首装前创建空库。SQLite 和已有实例升级均无需执行 |
| [压缩发布包](dist/watchtower-linux-x86_64.tar.gz) | 也可上传后解压，再运行 `install.sh` 或 `upgrade.sh` |
| [部署脚本源码](deploy/linux/) | 查看或重新构建安装器 |

| 要做的事 | 从这里开始 |
| --- | --- |
| 查看已部署的平台 | [打开监控大屏](http://203.0.113.10:8080/) 或 [检查服务](#check) |
| 在 Windows 开发或演示 | [本地启动](#local) |
| 在新机手动部署 | [制作发布包](#package) → [首次安装](#install) → [配置与验收](#check) |
| 手动更新现有服务器 | [制作发布包](#package) → [备份、升级和回退](#upgrade) |
| 设置业务探测、通知和告警 | [业务接入](#operations) |
| 定位故障 | [常见问题](#faq) |

## 现有环境

| 项目 | 位置或用途 |
| --- | --- |
| 本地源码 | `D:\workspace\Prometheus-HttpRunner-WatchAlert` |
| 浏览器入口 | `http://203.0.113.10:8080/`，由 `watchalert-web.service` 运行独立 Nginx |
| 后端 | `watchalert.service`，仅监听 `127.0.0.1:18082`，单个 Uvicorn worker |
| 应用和依赖 | `/opt/watch/python`、`/opt/watch/.venv/bin/python`，当前 Python 3.12.4 |
| 基础解释器 | `/opt/watch/runtime/py312/bin/python`，现有虚拟环境依赖它 |
| MySQL | `203.0.113.10:3306/watchalert`，连接配置在 `/opt/watch/mysql.json` |
| Prometheus | 平台从本机访问 `http://127.0.0.1:9091`，数据源设置保存在数据库 |
| 配置和备份 | `/opt/watch/nginx.conf`、`/etc/systemd/system/watchalert*.service`、`/opt/watch/backups/` |
| 发布包 | `/opt/watch/releases/`，与运行目录分开 |

> **登录与权限**　管理员可在「用户与权限」添加独立账号，或核对旧用户资料后补填用户名和临时密码。服务端校验每个业务 API 的登录状态与角色。当前版本使用本地账号体系，登录会话最长 12 小时。远程访问推荐 SSH 隧道或正确配置的 HTTPS 入口。数据库及备份含密码哈希、通知凭据和用例原文，请按敏感数据保管。

<a id="local"></a>

## Windows 本地启动

安装 Python 3.13 和 Python Launcher，在新的 PowerShell 会话执行。下列命令使用本地 SQLite，关闭后台任务，适合检查界面。

```powershell
Set-Location 'D:\workspace\Prometheus-HttpRunner-WatchAlert'
Remove-Item Env:WATCH_MYSQL_FILE -ErrorAction SilentlyContinue
$env:WATCH_DB_TYPE = 'sqlite'
$env:WATCH_SQLITE = 'data\watchtower.sqlite3'
$env:WATCH_JOBS = '0'
.\start.ps1 -Port 8080
```

打开[本地页面](http://127.0.0.1:8080/)，按[首次登录](#首次登录)操作。仅在忘记管理员密码时另开 PowerShell 窗口，使用相同数据库重置临时密码。把 `USERNAME` 换成启用中的管理员用户名。

```powershell
Set-Location 'D:\workspace\Prometheus-HttpRunner-WatchAlert'
Remove-Item Env:WATCH_MYSQL_FILE -ErrorAction SilentlyContinue
$env:WATCH_DB_TYPE = 'sqlite'
$env:WATCH_SQLITE = 'data\watchtower.sqlite3'
.\.venv\Scripts\python.exe -m watchtower.auth reset-password USERNAME
```

按 `Ctrl+C` 停止服务。脚本首次启动时创建 `.venv`，依赖清单变化后重新安装。需要验证调度时先检查本地渠道和用例，再设置 `$env:WATCH_JOBS = '1'` 并重新启动。关闭调度后，手动执行用例和测试通知仍会发出真实请求。

<a id="package"></a>

## 制作发布包

在 Windows 项目根目录执行。只打包下列项目文件，排除虚拟环境、本地数据库、缓存、临时产物和服务器配置。归档内的 `watchtower/` 应直接位于顶层。自定义用例若含敏感内容，请先移出发布清单。

```powershell
Set-Location 'D:\workspace\Prometheus-HttpRunner-WatchAlert'
$release = "watchtower-$(Get-Date -Format yyyyMMdd-HHmmss).tar.gz"
tar.exe -czf $release --exclude='__pycache__' --exclude='*.pyc' watchtower deploy scripts tests docs testcases/health-check.yaml requirements.txt README.md DEPLOYMENT.md
if ($LASTEXITCODE -ne 0) { throw '打包失败' }
Get-FileHash -Algorithm SHA256 $release
scp $release "root@203.0.113.10:/opt/watch/releases/$release"
```

新机先执行「Linux 首次安装 → 创建运行账号和目录」，再上传到目标主机。将 `203.0.113.10` 换为目标机地址，使用有权写入发布目录的 SSH 账号。下文 Linux 命令用 root 在 Bash 中执行。请在同一会话保留变量，执行失败时先排查原因。

```bash
cd /opt/watch/releases
ls -lt watchtower-*.tar.gz
read -r -p '输入刚上传的完整文件名: ' archive
pkg="/opt/watch/releases/$archive"
sha256sum "$pkg"
tar -tzf "$pkg" | head -n 15
```

确认 SHA256 与 Windows 输出一致。已有服务的主机直接进入[升级步骤](#upgrade)。

<a id="install"></a>

## Linux 首次安装

以下步骤适用于新环境。准备一台使用 systemd 的 Linux 主机、Python 3.12 或 3.13（含 `venv` 与 `pip`）、MySQL、MySQL 客户端、Nginx、curl、tar 和 gzip。主机需能访问依赖源、Prometheus、业务接口及所选的通知服务。下文示例使用 Python 3.12 和本机 MySQL。

### 1. 创建运行账号和目录

```bash
id watchalert >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /sbin/nologin watchalert
install -d -m 0755 /opt/watch /opt/watch/python
install -d -m 0700 /opt/watch/releases /opt/watch/backups
python3.12 --version
```

按[制作发布包](#package)上传并核对文件，确认 `/opt/watch/python` 为空后再解压。

```bash
tar --no-same-owner -xzf "$pkg" -C /opt/watch/python
chmod -R u=rwX,go=rX /opt/watch/python
cd /opt/watch/python
python3.12 -m venv /opt/watch/.venv
/opt/watch/.venv/bin/python -m pip install --no-deps -r requirements.txt
/opt/watch/.venv/bin/python -I -c 'import fastapi, uvicorn, pymysql, yaml; from httprunner import HttpRunner, Config, RunRequest, Step'
```

项目锁定了兼容 HttpRunner 的 Pydantic 1.x 和 Sentry 版本，请保留 `--no-deps`。离线环境可在同平台、同架构和同 Python 版本的联网机执行 `python -m pip download --only-binary=:all: --no-deps -r requirements.txt -d wheels`，将 wheel 目录带到服务器，在安装命令中增加 `--no-index --find-links /实际路径/wheels`。

### 2. 准备数据库

使用 [init_mysql.sql](deploy/linux/init_mysql.sql) 或下方示例创建空库。仅在首次使用 MySQL 时需要这一步，SQLite 会自动创建文件，现有安装升级沿用原库。连接 MySQL 的 DBA 账号要有建库和授权权限。替换示例口令后再执行 `CREATE USER`。数据库在其他主机时，将授权来源 `127.0.0.1` 改为 MySQL 实际看到的应用来源地址，同时调整下一步连接地址。

```sql
CREATE DATABASE watchalert CHARACTER SET utf8mb4 COLLATE utf8mb4_unicode_ci;
CREATE USER 'watchalert_app'@'127.0.0.1' IDENTIFIED BY 'REPLACE_WITH_A_NEW_PASSWORD';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE ON watchalert.* TO 'watchalert_app'@'127.0.0.1';
```

在 Linux 终端运行下列命令，按提示输入刚配置的数据库密码。脚本使用 JSON 编码处理特殊字符，拒绝覆盖已有文件。账号使用 MySQL 8 的 `caching_sha2_password` 时，若驱动提示需要 RSA 支持，按当前 PyMySQL 版本安装其 `rsa` 扩展依赖。

```bash
/opt/watch/.venv/bin/python - <<'PY'
import getpass, json, os, shutil
from pathlib import Path

path = Path("/opt/watch/mysql.json")
cfg = dict(host="127.0.0.1", port=3306, database="watchalert", user="watchalert_app")
cfg["password"] = getpass.getpass("MySQL password: ")
if not cfg["password"]:
    raise SystemExit("Empty password")
os.umask(0o077)
with path.open("x", encoding="utf-8") as stream:
    json.dump(cfg, stream, ensure_ascii=False)
shutil.chown(path, user="root", group="watchalert")
path.chmod(0o640)
PY
```

应用启动时自动创建 `managed_item`、`audit_log`、`metric_sample`、`probe_runs` 四张表并加载默认配置。通常无需手工导入表结构。

### 3. 启动应用

```bash
cd /opt/watch/python
install -m 0644 deploy/watchalert.service /etc/systemd/system/watchalert.service
systemctl daemon-reload
systemctl enable --now watchalert.service
systemctl status watchalert.service --no-pager
curl -fsS http://127.0.0.1:18082/api/health
```

确认返回 `"status":"UP"` 和 `"database":"MySQL"`。若刚启动时连接被拒绝，稍等数秒再查。服务范本位于 `deploy/watchalert.service`。**每个数据库只运行一个调度进程**，保留 `--workers 1`，避免重复探测和通知。

| 环境变量 | 默认行为 |
| --- | --- |
| `WATCH_MYSQL_FILE` | systemd 范本指向 `/opt/watch/mysql.json`。设置后优先使用 MySQL |
| `WATCH_SQLITE` | 未设置 MySQL 配置路径时，默认使用工作目录下的 `data/watchtower.sqlite3` |
| `WATCH_JOBS` | 默认 `1`。设为 `0` 后关闭后台采集、指标规则评估和定时探测 |
| `WATCH_COOKIE_SECURE` | HTTPS 入口可设为 `1`，强制浏览器仅通过 HTTPS 发送会话 Cookie |
| `WATCH_INTERVAL` | 默认 `30` 秒。控制指标采集、规则评估和旧服务默认间隔。独立用例按自身计划执行 |

修改运行参数可用 `systemctl edit watchalert.service`，在 `[Service]` 下写入如 `Environment=WATCH_INTERVAL=30`，保存后执行 `systemctl daemon-reload` 和 `systemctl restart watchalert.service`。

### 4. 配置受限的 Nginx 入口

现网使用独立的 `watchalert-web.service`，其配置保存在服务器上。新机可直接复用系统 Nginx。以下示例放在系统 Nginx 的 `http` 块所包含的 `/etc/nginx/conf.d/watchtower.conf`。两种方式任选一种，避免重复绑定端口。

将示例中的服务 IP、Origin 正则、可信管理机 IP 换成实际值。手工部署须保留原始 Host（含端口）和真实协议，应用只应信任本机代理的转发头。若使用域名或 HTTPS，同步修改访问地址、Host 和 Origin 条件。HTTPS 入口建议设置 `WATCH_COOKIE_SECURE=1`。离线包的 `entry.py` 另有 IPv4 入口限制，请使用随包 [Nginx 示例](deploy/linux/nginx.conf.example)。

```nginx
server {
    listen 203.0.113.10:8080;
    server_name 203.0.113.10;
    allow 198.51.100.20;
    allow 203.0.113.10;
    deny all;

    if ($host != "203.0.113.10") { return 403; }
    if ($http_origin !~ "^(http://203\.0\.113\.10:8080)?$") { return 403; }
    add_header X-Frame-Options DENY always;

    location / {
        proxy_pass http://127.0.0.1:18082;
        proxy_set_header Host $http_host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_read_timeout 90s;
    }
}
```

```bash
nginx -t && systemctl enable --now nginx && systemctl reload nginx
```

仅对可信管理来源放行 TCP 8080。保持 18082 只在回环地址监听。新机采用系统 Nginx 时，下文的 `watchalert-web` 换成 `nginx`，配置检查用 `nginx -t`。

<a id="check"></a>

## 配置与验收

先在服务器上分别检查后端、浏览器入口和 Prometheus。示例地址对应现网。

```bash
systemctl is-active watchalert watchalert-web
curl -fsS http://127.0.0.1:18082/api/health
curl -fsS http://203.0.113.10:8080/api/health
curl -fsSG http://127.0.0.1:9091/api/v1/query --data-urlencode 'query=count(up)'
```

- 两个服务都应显示 `active`，两次健康请求都应返回 `UP` 和 `MySQL`。健康接口只验证应用和数据库，Prometheus 需要单独检查。
- Prometheus 应返回 `status=success`。`count(up)` 统计抓取目标总数，`sum(up)` 统计抓取成功的目标数。结果为空时检查 Prometheus 的 Targets。
- 从允许访问的管理机打开[平台首页](http://203.0.113.10:8080/)。按[首次登录](#首次登录)完成改密并重新登录，确认能查看大屏。已有账号可直接登录。退出后再次访问 `/api/overview` 应返回 `401`。`/api/health` 无需登录。
- 新安装时以管理员身份进入「Prometheus 配置」，填写服务端可访问的根地址 `http://127.0.0.1:9091`。远程 Prometheus 应填写实际主机地址。常见的 `9100` 是 node_exporter 端口。应用会自动拼接 `/api/v1/query`。
- 需要认证时填写 Bearer Token。点击「测试连接」，确认成功后打开「启用 Prometheus 实时查询」并「保存配置」。已有正常数据源可直接在「PromQL 即时查询」输入 `up` 检查。
- 等待至少一个采集周期，核对大屏资源数据和网络页。首次启动后历史曲线会逐步积累。进入「通知配置」打开预览并切换告警场景，确认预览可以渲染。

> **修改数据源前先备份。** 更换 URL 或保存为禁用状态会删除本地指标样本和非业务探测告警。单独修改某项查询会清除该项的历史样本。测试连接可以在保存前完成。

<a id="upgrade"></a>

## 备份、升级和回退

本节命令针对现网独立 Nginx 和 MySQL 地址。若使用系统 Nginx，请将备份清单中的 `/opt/watch/nginx.conf` 换为 `/etc/nginx/conf.d/watchtower.conf`，只复制 `watchalert.service`，并按实际地址调整 MySQL 命令。以下流程针对**依赖和服务配置未变**的 Python 应用更新。先按[制作发布包](#package)准备好 `$pkg`。升级期间会短暂停止采集和探测，请选维护窗口并等待正在执行的用例完成。

### 1. 备份应用和 MySQL

使用有备份权限的数据库账号，按提示输入密码。示例为 MySQL 5.7、InnoDB 和本项目四张表。`--single-transaction` 期间避免并发修改表结构。备份目录仅供管理员访问。

```bash
stamp=$(date +%Y%m%d-%H%M%S)
backup="/opt/watch/backups/$stamp"
(
  set -euo pipefail
  umask 077
  mkdir -m 0700 "$backup"
  tar -C /opt/watch -czf "$backup/app.tar.gz" --exclude=python/target \
    --exclude='__pycache__' python
  cp -p /opt/watch/mysql.json /opt/watch/nginx.conf "$backup/"
  cp -p /etc/systemd/system/watchalert{,-web}.service "$backup/"
  read -r -p 'MySQL 备份用户名: ' dbuser
  mysqldump -h 203.0.113.10 -P 3306 -u "$dbuser" -p \
    --single-transaction --quick --no-tablespaces --set-gtid-purged=OFF \
    --default-character-set=utf8mb4 watchalert | gzip > "$backup/watchalert.sql.gz"
  tar -tzf "$backup/app.tar.gz" > "$backup/files.txt"
  gzip -t "$backup/watchalert.sql.gz"
  zgrep -c '^CREATE TABLE ' "$backup/watchalert.sql.gz"
)
```

以上命令全部成功后，确认归档包含 `python/watchtower/main.py`，转储至少包含上述四张表。压缩文件完整性检查不能代替恢复演练。用独立空库及具备建表权限的恢复账号验证，禁止将演练命令指向现网库。下面示例假定 DBA 已创建空库 `watchalert_restore_check`。

```bash
read -r -p 'MySQL 恢复演练用户名: ' restore_user
gzip -dc "$backup/watchalert.sql.gz" | mysql -h 203.0.113.10 -P 3306 -u "$restore_user" -p watchalert_restore_check
mysql -h 203.0.113.10 -P 3306 -u "$restore_user" -p watchalert_restore_check \
  -e 'SHOW TABLES; SELECT kind, COUNT(*) FROM managed_item GROUP BY kind;'
```

演练库也含通知和业务配置，请限制访问并按备份保留策略处理。验证备份可用后继续。

### 2. 准备新目录并切换

在同一 Bash 会话操作。预先解压，保留整个旧应用目录用于回退。虚拟环境、运行时、MySQL 配置和代理都位于应用目录外。新包包含的服务范本不会自动覆盖已安装的 systemd 配置。

```bash
cd /opt/watch
next="/opt/watch/python.new-$stamp"
old="/opt/watch/python.old-$stamp"
(
  set -eu
  test -s "$backup/watchalert.sql.gz"
  gzip -t "$backup/watchalert.sql.gz"
  test ! -e "$old"
  mkdir -m 0755 "$next"
  tar --no-same-owner -xzf "$pkg" -C "$next"
  chmod -R u=rwX,go=rX "$next"
  test -f "$next/watchtower/static/index.html"
  test -f "$next/watchtower/main.py"
  cmp /opt/watch/python/requirements.txt "$next/requirements.txt"
  cd "$next"
  /opt/watch/.venv/bin/python -B -c 'from watchtower.main import app'
  systemctl stop watchalert
  if ! mv /opt/watch/python "$old"; then
    systemctl start watchalert
    exit 1
  fi
  if ! mv "$next" /opt/watch/python; then
    mv "$old" /opt/watch/python
    systemctl start watchalert
    exit 1
  fi
  systemctl start watchalert
)
```

若 `cmp` 报告依赖变化，流程将在停服前退出。按首次安装的依赖步骤在独立目录创建新版虚拟环境，通过 `systemctl edit watchalert` 修改 `ExecStart`（先用空的 `ExecStart=` 清除旧值），保留原解释器路径以便回退。依赖和应用必须配套切换。上线后按[配置与验收](#check)复查，并核对规则、用例和通知渠道启停状态。

### 3. 回退程序

只在已切换且需要回退时执行。使用本次升级的 `stamp`，换终端后请先按旧目录名重新设置它。以下操作保留失败版本。若更改过解释器或 systemd 配置，先恢复前一版配置并运行 `systemctl daemon-reload`。

```bash
(
  set -eu
  cd /opt/watch
  test -f "python.old-$stamp/watchtower/main.py"
  test ! -e "python.failed-$stamp"
  systemctl stop watchalert
  mv python "python.failed-$stamp"
  if ! mv "python.old-$stamp" python; then
    mv "python.failed-$stamp" python
    systemctl start watchalert
    exit 1
  fi
  systemctl start watchalert
)
```

回退后再次执行健康检查。仅在确认存在不兼容的数据变更时考虑数据库恢复。先停应用并备份当前状态，优先将备份恢复到新库，核对数据和账号权限后切换 `mysql.json` 中的库名，再启动应用。恢复到旧时间点可能丢失之后的配置与记录。

<a id="operations"></a>

## 业务接入

新手可以先用下列用例检查平台自己的健康接口。在「业务探测」新建 HttpRunner 用例，粘贴 YAML，点击校验，保存后手动执行一次。该地址适用于现网部署。Windows 本地启动时将端口改成 `8080`。

```yaml
config:
  name: Watchtower 健康检查
  base_url: http://127.0.0.1:18082
teststeps:
  - name: 验证服务状态
    request:
      method: GET
      url: /api/health
      timeout: 5
    validate:
      - eq: [status_code, 200]
      - eq: [body.status, UP]
```

期望显示「运行正常」，执行记录中可查看耗时。自检只能验证执行链路，整个平台停机时需要外部监控才能告警。实际接入时替换为业务地址和断言，确认结果后开启定时探测。

### 大屏、渠道和告警规则

右上角可在「浅色」和「深色」之间切换。默认使用浅色。同一浏览器会记住选择并同步到同源标签页，切换时保留正在编辑的表单。

1. 打开 Prometheus 配置，测试连接后启用。大屏显示 CPU、内存、最满分区、主机在线率、中间件、网络和业务探测。接口延迟来自最近 48 次 HttpRunner 执行。Prometheus P95 告警模板单独使用 http_request_duration_seconds_bucket。
2. 在「通知配置」选择企业微信、飞书、钉钉、邮箱 SMTP、邮件网关、短信、电话或 Webhook。在同一表单编辑接收地址、标题和正文。打开「消息预览 → 告警场景」，可选 8 个内置模板或已保存的规则（含停用规则），并切换「触发告警」「重复提醒」「告警恢复」。新建规则保存后，重新打开渠道即可选用。预览只使用模拟数据，不会发出消息。点击常用变量可插入告警内容，也能把历史模板复制到渠道。启用渠道后，在告警规则向导中选为接收方式。点击「测试」会真实发送，短信和电话可能产生费用，发送前会二次确认。短信、电话需服务商网关。旧模板会迁移到所属渠道，保留可识别的自定义文案。
3. 在「告警规则」选择 CPU、内存、磁盘、inode、主机存活或 15 分钟负载等模板。模板已预填 PromQL、说明、级别和常用阈值。修改阈值、持续时间和目标后选择一个或多个通知渠道。新规则默认停用，检查预览后可主动启用。P95 模板要求 Prometheus 采集 http_request_duration_seconds_bucket。主机存活模板默认匹配全部 up 序列，可通过实例模式缩小范围。磁盘和 inode 规则会逐分区评估，也会覆盖 Prometheus 发现的新挂载卷。
4. 业务探测支持 HTTP 或声明式 HttpRunner YAML，另一个示例见 `testcases/health-check.yaml`（会访问外部 httpbin.org）。在用例详情点「关联新规则」，或在告警规则选择「接口探测失败」，关联单个或全部用例，设置连续失败次数和通知渠道后启用。手动和定时执行都会计数，每次最终失败记一次，内部重试不另计。成功后清零。业务告警包含失败步骤、原因和本次耗时。旧版告警订阅可从「通知配置」页管理，会向规则追加渠道且自动去重。选择仅记录的规则不会发送消息。请复核旧规则，未指定渠道的历史配置默认使用所有已启用渠道。重复提醒间隔为 0 时仅发送触发和恢复通知。
5. 审计日志、通知记录和执行记录可搜索、分页及勾选删除，每次最多 100 条。通知记录来自审计日志，删除一处会同步影响另一处，操作本身会留痕。清理执行历史会同步影响大屏延迟历史，告警计数与用例最新状态独立保存。

### 中间件和网络

Prometheus 的 up 出现新 job 后，大屏刷新时会发现目标，默认排除主机、Prometheus 等基础采集组件。内置 MySQL、Redis、Elasticsearch、MongoDB、Kafka、RabbitMQ 模板。没有业务健康指标时显示健康未知。点击自动发现的卡片，或进入「中间件模板」创建展示模板。健康 PromQL 应保留 job 和 instance 标签，返回正数表示健康，0 表示异常。可用 job 正则和每行一条的标签通配符过滤实例。内置模板可禁用或恢复默认，自定义模板可删除。

「网络监控」展示 node_exporter 当前 TCP 连接数和近 5 分钟收发速率，按实例汇总并排除 lo、docker、veth 和 br- 接口。网络趋势自升级后开始积累。大屏和网络页默认每 30 秒刷新，服务端发现结果缓存 15 秒。

### HttpRunner 定时探测

进入「业务探测」新建 HttpRunner 用例，替换示例地址、请求步骤与断言。验证只做 YAML 结构检查，手动执行会请求保存的接口。编辑时可以修改业务分组、执行计划、YAML 及通知渠道。模板默认仅记录。可在「通知配置」创建通知方式，然后在告警规则关联业务用例、选择渠道。

新用例默认关闭自动执行，预填北京时间 06:30–22:30，每 30 分钟一次。时间段包含开始时刻，截止前最后一次为 22:00。结束时间早于开始代表跨午夜，起止相同表示全天。间隔支持 1 至 86400 秒。指定时段内按开始时间对齐，全天模式在上一次完成后等待设定间隔。旧服务沿用全局默认间隔。单条用例串行运行，手动执行不改自动计划。禁用会停止后续调度，已发出的请求可能完成，但不会覆盖新配置。执行记录按用例保留最近 200 条，删除用例会一并清理。

**升级前请检查已保存的 YAML。** 本版会执行步骤变量、全局请求头和证书校验设置。`config.headers` 会发送到用例中的每个目标。请将只适用于特定接口的认证头放在该步的 `request.headers` 中。HTTPS 默认校验证书，`request.verify` 优先于 `config.verify`。请检查旧用例中显式设置的 `verify: false`，该配置现会跳过证书校验。示例见[平台使用手册](docs/USER_GUIDE.md)。

支持 1 至 25 个声明式请求步骤，提取和断言使用 HttpRunner 语法。在 config.variables 下写 `session_id: ${get_uuid()}`，同一次执行中的多个步骤用 `$session_id` 引用同一个 UUID。每次执行重新生成 UUID，验证与保存保留原表达式。每处直接调用独立生成一个 UUID。

支持 HttpRunner 内置函数 gen_random_string、get_timestamp、get_current_date、sleep，以及平台提供的 get_uuid()。校验器允许 HttpRunner 的函数表达式和扩展字段。执行器会在隔离子进程中运行，函数是否可用由当前 HttpRunner 环境决定。标准 YAML 锚点和别名可以使用，递归引用仍会被结构校验拒绝。

单步最多重试 10 次，重试间隔最多 300 秒。各步骤独立使用 YAML 的 request.timeout（秒，默认 30，最大 300），每次重试重新计算，整条用例没有总时限。旧版用例的总体超时不再生效。提取字段和断言左侧支持 $.status、$.components.db.status 等响应体路径，也可使用 body.status。平台会保存 YAML 原文，避免在用例中写入真实密钥。

## 回归验证

在隔离的开发环境中，进入项目根目录并激活项目虚拟环境。确保当前终端未设置生产环境的 WATCH_MYSQL_FILE。

```sh
python -m unittest discover -s tests
python scripts/smoke.py --openssl openssl
```

冒烟测试使用临时 SQLite 和回环接收端。省略 --openssl 将跳过 SMTP 加密连接测试。

<a id="faq"></a>

## 常见问题

| 现象 | 优先检查 |
| --- | --- |
| 首页 403，后端健康 | 检查管理机来源 IP、访问的主机名、Origin 与 Nginx 允许列表 |
| 首页 502 或 18082 拒绝连接 | 查看 `watchalert` 日志、虚拟环境、工作目录和数据库连接。新机检查 SELinux 是否允许 Nginx 代理至本机端口 |
| 健康接口显示 SQLite | 核对实际启动方式、`WATCH_MYSQL_FILE` 和服务单元。配置了不可读的 MySQL 文件时会启动失败 |
| 有主机却没有 CPU、内存、磁盘 | 在 Prometheus 分别查询 `node_cpu_seconds_total`、`node_memory_MemAvailable_bytes`、`node_filesystem_size_bytes`，确认 node_exporter 已被抓取 |
| 新挂载卷没有出现 | 查询 `node_filesystem_size_bytes{mountpoint="/data"}`，检查采集器挂载点和文件系统过滤条件。大屏只显示最满分区 |
| 接口延迟无数据 | 检查 HttpRunner 执行历史。手动 HTTP 用例和 Prometheus P95 无法填充该图 |
| 告警触发但没有通知 | 核对规则启停、持续时间、渠道启停及绑定、订阅与「仅记录」设置，再查看「通知记录」中的失败或跳过原因 |
| 定时任务不执行或重复 | 核对 `WATCH_JOBS`、用例时间段、下次执行时间和进程数，确认同一数据库只有一个调度实例 |
| 长用例页面超时 | 检查每一步的 `request.timeout`、重试配置和代理读取超时。现网手动执行约每 20 秒发送一次心跳 |

查看现网服务状态和日志可用以下命令。

```bash
systemctl status watchalert watchalert-web --no-pager
journalctl -u watchalert -n 80 --no-pager
journalctl -u watchalert-web -n 50 --no-pager
systemctl cat watchalert.service
```
