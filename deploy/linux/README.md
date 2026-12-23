# Watchtower Linux 一键部署

这是全新 Linux 安装包的操作说明。完整告警配置、Prometheus、中间件和 HttpRunner 页面操作见[平台使用手册](../../docs/USER_GUIDE.md)，安装后也可阅读应用目录中的 `docs/USER_GUIDE.md`；现有手工部署实例的配置见[部署环境说明](../../DEPLOYMENT.md)。

**推荐使用单文件版**。把 `watchtower-linux-x86_64.run` 上传到服务器，进入文件所在目录，运行下面一条命令。root 用户可省略 sudo。脚本会自动解压、校验并注册开机自启服务。

```bash
sudo bash watchtower-linux-x86_64.run
```

可选操作如下。校验文件 `watchtower-linux-x86_64.run.sha256` 与安装包放在同一目录后使用第一条命令。自检不会安装服务，升级只适用于已有部署。

```bash
sha256sum -c watchtower-linux-x86_64.run.sha256
bash watchtower-linux-x86_64.run --check
sudo bash watchtower-linux-x86_64.run --upgrade
```

单文件和压缩包内容相同，二选一。下文所有 `sudo bash install.sh` 命令也可以改为 `sudo bash watchtower-linux-x86_64.run`。管理机地址填打开浏览器的电脑地址，服务器地址填平台所在主机地址。

## 环境与压缩包用法

适用于 x86_64、glibc 2.17 或更高版本、使用 systemd 的 Linux 主机。包内提供独立的 CPython 3.12、HttpRunner 和全部 37 个项目依赖。新机无需联网安装 Python，无需 Java 或 Node.js。请准备 bash、tar、gzip、sha256sum、flock、useradd 和约 1 GB 可用空间，备份另计。ARM64 和 Alpine 请使用对应架构的运行时重新打包。

将压缩包和同名 .sha256 文件放入 Linux 上独立的空目录，先校验再解压。使用 root 时可省略 sudo。

~~~bash
sha256sum -c watchtower-linux-x86_64.tar.gz.sha256
tar -xzf watchtower-linux-x86_64.tar.gz
cd watchtower-linux-x86_64
sudo bash install.sh
~~~

按提示选择数据库、端口、管理电脑的 IPv4 地址和 Prometheus 根地址。首次部署默认 SQLite、8080、仅本机访问、暂不启用数据源。要从电脑访问，白名单填电脑的实际来源 IP，例如 198.51.100.20。多个 IP 或 CIDR 用英文逗号分隔。平台暂未提供登录认证，请只授权可信管理机。浏览器通过 http://服务器IPv4:8080/ 打开。防火墙也需允许管理机访问所选端口。

以下命令可替代交互式安装，用 SQLite 启动并启用本机 Prometheus。请先替换管理机 IP。

~~~bash
sudo bash install.sh --yes --db sqlite --allow 198.51.100.20 --port 8080 --prometheus http://127.0.0.1:9091
~~~

## MySQL 首次部署

SQLite 无需提前建库。选用 MySQL 时，先准备已运行的 MySQL 服务、独立空库和专用应用账号。安装器使用应用账号连接已有数据库。首次启动时由平台自动建表并加载默认配置，无需手工导入表结构。

1. 使用随包附带的 [init_mysql.sql](init_mysql.sql) 创建默认库 `watchalert`。单文件版请同时下载这份 SQL，使用压缩包时可在解压目录找到它。将数据库地址、端口和 DBA 用户名换成实际值。

   ```bash
   mysql -h 127.0.0.1 -P 3306 -u root -p < init_mysql.sql
   ```

2. 由 DBA 创建应用账号并授权。以下命令适用于平台与数据库在同一主机且通过 `127.0.0.1` 连接。执行前替换示例口令。若平台部署在另一台服务器，把授权来源换成 MySQL 实际看到的平台来源 IP。使用已有应用账号时可跳过 `CREATE USER`。

   ```sql
   CREATE USER 'watchalert_app'@'127.0.0.1' IDENTIFIED BY 'REPLACE_WITH_A_NEW_PASSWORD';
   GRANT CREATE, SELECT, INSERT, UPDATE, DELETE ON watchalert.* TO 'watchalert_app'@'127.0.0.1';
   ```

3. 运行安装器，按提示输入数据库连接参数和应用账号密码。输入密码时不回显。

   ```bash
   sudo bash watchtower-linux-x86_64.run --db mysql
   ```

   如果使用压缩包，在解压目录执行 `sudo bash install.sh --db mysql`。首次启动会创建 `managed_item`、`audit_log`、`metric_sample`、`probe_runs` 四张表。默认停用通知渠道、规则和业务探测。

MySQL 8 使用 `caching_sha2_password` 时可能需要当前驱动的 RSA 扩展依赖，包内未附带该扩展。已有平台按升级流程操作，无需重新建库或运行 SQL。

## 检查与维护

~~~bash
bash install.sh --check
systemctl status watchalert --no-pager
curl -fsS http://127.0.0.1:8080/api/health
journalctl -u watchalert -n 60 --no-pager
~~~

自检命令使用临时 SQLite、回环地址和临时端口，验证依赖、入口、页面、告警场景和 HttpRunner。正式安装也会执行这项检查。健康接口返回 UP 和所选数据库后，进入「Prometheus 配置」测试连接，再到「通知配置」预览并绑定告警规则。测试发送会真实投递。

- 应用在 /opt/watch/python，运行时在该目录的 runtime 子目录。安装完成后可移走解压目录。
- 新机入口由 watchalert.service 管理。/opt/watch/watchtower.env 保存 WATCH_BIND、WATCH_PORT、WATCH_ALLOWED 和数据库路径。修改后使用 sudo systemctl restart watchalert。仅本机访问时绑定 127.0.0.1，授权外部 IPv4 时设置 WATCH_BIND=0.0.0.0 并将具体授权地址加入 WATCH_ALLOWED，保留 127.0.0.1/32。
- SQLite 持久化在 /opt/watch/data/watchtower.sqlite3，MySQL 配置在 /opt/watch/mysql.json。配置文件和备份仅限管理员及必要的服务账号读取。
- 新机默认直接提供受限 HTTP 入口。需要代理时可用 --port 18082 --allow 127.0.0.1 安装，参考 nginx.conf.example，修改示例地址后验证代理配置。跨网访问请在代理配置 HTTPS 与身份认证。
- 此安装包由 `watchalert.service` 直接提供受限入口。已部署的独立 Nginx 和 18082 端口属于旧手工部署布局，升级前先查看根目录 `DEPLOYMENT.md`。

## 升级与失败恢复

每次将新版包解压在新的空目录，进入新包目录，在维护窗口执行以下命令。

~~~bash
sudo bash upgrade.sh
~~~

升级适用于本包创建的安装和受支持的旧版 /opt/watch/python 布局。旧版保留原虚拟环境，依赖清单变化时需人工迁移。升级要求原服务健康。升级脚本只切换应用程序和启动服务，不会备份、导出、创建或恢复数据库，也不需要安装 mysqldump。执行升级前请按自己的数据库策略完成备份，并确认恢复手段可用。

升级通过离线暂存和检查发布包后，短暂停服、切换 `/opt/watch/python` 并启动新版。升级脚本会保留服务单元与现有配置文件副本到 `/opt/watch/backups/linux-时间戳`，但不会写入数据库快照。备份数据库由管理员在升级前自行完成。

应用启动时仍会连接现有数据库，执行幂等表初始化及需要的一次通知模板兼容迁移。升级脚本不管理这些应用级启动行为，也不会自动回滚数据库。如果新版启动或检查失败，会尝试切回旧程序；数据库仍保持当时状态。确认新旧版本数据兼容后再升级，如需恢复数据请使用管理员自行制作的备份。

若断电导致升级中断，先检查服务状态和日志，保留失败版本，将本次备份目录中的 `python` 目录恢复至 `/opt/watch/python` 后再启动服务。数据库恢复请按你们的数据库运维流程单独处理，不要在运行目录内解压发布包。

运行时取自 Astral python-build-standalone 20261215 的 CPython 3.12.16 Linux GNU x86_64 发行包。依赖来自 PyPI，许可证随相应运行时和 wheel 保留。压缩包不含生产数据库、密码或真实渠道配置。
