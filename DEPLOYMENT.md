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

应用目录、虚拟环境、运行时、数据库及凭据不应放入源码提交或发布包。`/opt/watch/mysql.json` 由 `root:watchalert` 管理，权限为 `0640`。平台的用户资料页目前不提供登录认证；实例入口应保留来源限制，外部网络访问须经过受信任的 HTTPS 身份认证代理。

## 检查服务

```sh
systemctl status watchalert watchalert-web --no-pager
journalctl -u watchalert -n 60 --no-pager
curl -fsS http://127.0.0.1:18082/api/health
curl -fsSG http://127.0.0.1:9091/api/v1/query --data-urlencode 'query=up'
```

健康接口应返回 `status=UP` 与 `database=MySQL`。Prometheus 是独立服务，另用其查询 API 检查。单个应用数据库仅运行一个启用后台任务的应用进程，以免重复探测和通知。

## 变更提醒

应用升级前由管理员自行备份数据库，并确认备份与恢复方式可用。更新现有手工部署实例时，保留数据库、Prometheus 设置与 `/opt/watch/mysql.json`，逐项核对 `requirements.txt` 和服务环境后再安装依赖及重启。Linux 离线安装包的升级只切换应用程序，不会导出或恢复数据库；服务配置副本及程序回退步骤见[部署手册](deploy/linux/README.md)。应用启动时仍可能执行其内置的幂等初始化和数据兼容迁移。业务通知规则应先预览；渠道测试会真实投递，短信和电话可能产生费用。
