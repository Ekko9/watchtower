# 部署环境说明

本文件记录当前已部署实例的连接与验收方式。全新 Linux 主机请使用离线安装包，并按[根目录 README](README.md)和随包 `deploy/linux/README.md` 操作；业务页面功能见[平台使用手册](docs/USER_GUIDE.md)。新安装包与现有手工部署环境的目录、解释器和服务配置不同，请按其对应流程升级，勿混用服务文件。

## 当前实例

| 项目 | 配置 |
| --- | --- |
| 浏览器入口 | `http://203.0.113.10:8080/`，由 `watchalert-web.service` 管理 |
| 应用服务 | `watchalert.service`，单进程 Uvicorn，监听 `127.0.0.1:18082` |
| 应用目录与解释器 | `/opt/watch/python`、`/opt/watch/.venv/bin/python` |
| MySQL | `203.0.113.10:3306/watchalert`，凭据在 `/opt/watch/mysql.json` |
| Prometheus | 服务器本机 `http://127.0.0.1:9091`，数据源配置保存在应用数据库 |

应用目录、虚拟环境、运行时、数据库及凭据不应放入源码提交或发布包。`/opt/watch/mysql.json` 由 `root:watchalert` 管理，权限为 `0640`。平台内置登录和角色权限。入口仍应保留来源限制，远程登录请使用受信任的 HTTPS 代理。

## 首次登录与恢复密码

**初始密码已公开。** 启动前只允许本机或指定管理机访问。仅当数据库没有登录凭据且尚未完成账号初始化时，平台才会自动创建内置管理员。用 `admin` 和初始密码 `Watchtower@123` 登录，按提示改密并重新登录后再向其他可信来源开放。已配置账号的实例升级后沿用原账号和密码，不会覆盖账号或重建 `admin`。

管理员可在「用户与权限」核对旧用户资料的身份、角色和状态，补填用户名和临时密码。所有角色的新账号、从旧资料开通的账号，以及经管理员或 `reset-password` 重置密码的账号，登录后必须先改密才能使用平台。新密码须为 12–128 个字符，不能与当前密码相同，也不能使用公开初始密码。会话最长 12 小时，修改或重置密码后该账号的所有会话失效，需重新登录。

忘记管理员密码时，手工部署的 MySQL 实例使用以下命令。把 `USERNAME` 换成启用中的管理员用户名，按提示输入两次临时密码。命令行与应用必须使用同一数据库。单文件或压缩包安装请用 [Linux 部署手册](deploy/linux/README.md)中加载 `watchtower.env` 的命令。

```bash
cd /opt/watch/python
sudo -u watchalert env WATCH_MYSQL_FILE=/opt/watch/mysql.json /opt/watch/.venv/bin/python -B -m watchtower.auth reset-password USERNAME
```

手工部署的 Nginx 应校验浏览器原始 Host、Origin 和可信来源，并通过 `proxy_set_header Host $http_host` 保留主机及端口，使用 `proxy_set_header X-Forwarded-Proto $scheme` 传递真实协议。仅信任来自本机代理的转发头。HTTPS 入口可在 `watchalert.service` 的 `[Service]` 段设置 `Environment=WATCH_COOKIE_SECURE=1`，执行 `systemctl daemon-reload` 和 `systemctl restart watchalert` 后仅通过 HTTPS 发送登录 Cookie。

## 检查服务

```sh
systemctl status watchalert watchalert-web --no-pager
journalctl -u watchalert -n 60 --no-pager
curl -fsS http://127.0.0.1:18082/api/health
curl -sS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:18082/api/overview
curl -fsSG http://127.0.0.1:9091/api/v1/query --data-urlencode 'query=up'
```

匿名健康接口应返回 `status=UP` 与 `database=MySQL`。未登录访问大屏 API 应返回 `401`。登录后确认可访问大屏，退出后应重新出现登录页。Prometheus 是独立服务，另用其查询 API 检查。单个应用数据库仅运行一个启用后台任务的应用进程，以免重复探测和通知。

## 变更提醒

应用升级前由管理员自行备份数据库，并确认备份与恢复方式可用。更新现有手工部署实例时，保留数据库、Prometheus 设置与 `/opt/watch/mysql.json`，逐项核对 `requirements.txt` 和服务环境后再安装依赖及重启。Linux 离线安装包的升级只切换应用程序，不会导出或恢复数据库；服务配置副本及程序回退步骤见[部署手册](deploy/linux/README.md)。应用启动时仍可能执行其内置的幂等初始化和数据兼容迁移。业务通知规则应先预览；渠道测试会真实投递，短信和电话可能产生费用。
