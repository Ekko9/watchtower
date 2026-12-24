# Watchtower Docker 部署

将 `dist/docker/` 里的 5 个文件一起上传到 Linux x86_64 服务器，包括隐藏文件 `.env` 和镜像包 `watchtower-monitor-2026.12.24-6-linux-amd64.tar.gz`。**初始密码已公开，首次启动请保留 `WATCH_BIND=127.0.0.1`，先完成改密再向可信来源开放。** 安装 Docker Engine 和 Docker Compose 插件 v2.27 或更新版后，在部署目录执行以下命令。

~~~bash
bash install.sh
~~~

所有配置都写在 `.env`。默认 SQLite，数据保存在 Docker 命名卷。首次使用 MySQL 时先由 DBA 执行 `init_mysql.sql` 并授权。将 `DB_TYPE` 改为 `mysql`，填写 `DB_HOST`、`DB_PORT`、`DB_NAME`、`DB_USER`、`DB_PASSWORD`，再运行相同的命令。已有库不必执行 SQL。切换数据库不会迁移数据。同一数据库只能运行一个调度实例。

MySQL 8 默认认证建议使用 TLS。服务端证书应包含与 `DB_HOST` 匹配的 DNS 名或 IP 地址。把 `base64 -w0 ca.pem` 的单行输出填入 `DB_SSL_CA_BASE64`，应用会验证证书链和主机名。只使用签发服务端证书的 CA 公钥证书，请勿提供私钥。安装脚本会在启动新容器前检查数据库连接和 TLS 状态。

## 首次登录

默认从服务器本机打开 [平台首页](http://127.0.0.1:8080/)，远程管理可用 SSH 隧道。仅当数据库没有登录凭据且尚未完成账号初始化时，平台才会自动创建内置管理员。用 `admin` 和初始密码 `Watchtower@123` 登录，按提示修改密码，再用新密码登录。已配置账号的实例升级后沿用原账号和密码，不会覆盖账号或重建 `admin`。

管理员可在「用户与权限」为旧用户资料补填用户名和临时密码。所有角色的新账号、从旧资料开通的账号，以及经管理员或 `reset-password` 重置密码的账号，登录后必须先改密才能使用平台。新密码须为 12–128 个字符，不能与当前密码相同，也不能使用公开初始密码。

忘记管理员密码时，在部署目录执行以下命令。把 `USERNAME` 换成启用中的管理员用户名，按提示输入两次临时密码。

~~~bash
docker compose exec watchtower python -m watchtower.auth reset-password USERNAME
~~~

会话最长 12 小时。修改或重置密码后该账号的所有会话失效，需重新登录。远程访问建议使用 SSH 隧道或 HTTPS。若在入口代理终止 HTTPS，请保留客户端原始 Host（含非标准端口）和 Origin，在 `.env` 中设 `WATCH_COOKIE_SECURE=1` 并重新运行安装脚本。此时通过普通 HTTP 无法正常登录。只向可信管理员开放服务器及 Docker 权限，妥善保管 `.env`，不要把真实配置放进镜像或 Git。

查看状态可执行 `docker compose ps` 和 `docker compose logs --tail 100 watchtower`。升级时保留服务器的 `.env` 和项目名，将新版部署到新目录后重新运行安装脚本。请勿使用 `docker compose down -v`，该命令会删除 SQLite 数据卷。

## 制作五文件交付目录

在仓库根目录使用 Python 3.12 或 3.13 执行 `python deploy/docker/package.py`。构建时需要 Docker、官方 Python 基础镜像及仓库的原生 Linux 离线包。只将已生成的镜像重新组装时，使用 `--image-archive` 指定经 docker save 导出并 gzip 压缩的镜像。程序校验镜像层并将镜像校验值写入发布版脚本。换版时请先移出旧版文件，以免打包时覆盖本地配置。
