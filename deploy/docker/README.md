# Watchtower Docker 部署

交付目录为 `dist/docker/`，将目录里的 5 个文件一起上传到 Linux x86_64 服务器，包括隐藏文件 `.env`。安装 Docker Engine 和 Docker Compose 插件 v2.27 或更新版后，在部署目录执行以下命令。

~~~bash
bash install.sh
~~~

所有配置都写在 `.env`。默认 SQLite，数据保存在 Docker 命名卷。首次使用 MySQL 时先由 DBA 执行 `init_mysql.sql` 并授权。将 `DB_TYPE` 改为 `mysql`，填写 `DB_HOST`、`DB_PORT`、`DB_NAME`、`DB_USER`、`DB_PASSWORD`，再运行相同的命令。已有库不必执行 SQL。切换数据库不会迁移数据。同一数据库只能运行一个调度实例。

MySQL 8 默认认证建议使用 TLS。服务端证书应包含与 `DB_HOST` 匹配的 DNS 名或 IP 地址。把 `base64 -w0 ca.pem` 的单行输出填入 `DB_SSL_CA_BASE64`，应用会验证证书链和主机名。只使用签发服务端证书的 CA 公钥证书，请勿提供私钥。安装脚本会在启动新容器前检查数据库连接和 TLS 状态。

## 首次登录

默认只映射到服务器的 http://127.0.0.1:8080/ 。远程访问可使用 SSH 隧道。新安装和从无登录版本升级后，请在服务器部署目录运行以下命令。

~~~bash
docker compose exec watchtower python -m watchtower.auth setup-code
~~~

将一次性初始化码填入首页并设置管理员姓名、登录账号和密码。初始化码 15 分钟内有效，重新生成后旧码失效。没有默认密码。密码长度为 12–128 个字符。原有用户资料保留，其他用户需由管理员在「用户与权限」补充登录账号及密码。已初始化的数据库不需要重复创建管理员。忘记管理员密码时用实际账号替换下面的 USERNAME，按提示输入两次新密码。

~~~bash
docker compose exec watchtower python -m watchtower.auth reset-password USERNAME
~~~

登录会话有效期为 12 小时。修改或重置密码后该用户需重新登录。远程访问建议使用 SSH 隧道或 HTTPS。若在入口代理终止 HTTPS，请保留客户端原始 Host（含非标准端口）和 Origin，在 `.env` 中设 `WATCH_COOKIE_SECURE=1` 并重新运行安装脚本。此时通过普通 HTTP 无法正常登录。只向可信管理员开放服务器及 Docker 权限，妥善保管 `.env`，不要把真实配置放进镜像或 Git。

查看状态可执行 `docker compose ps` 和 `docker compose logs --tail 100 watchtower`。升级时保留服务器的 `.env` 和项目名，将新版部署到新目录后重新运行安装脚本。请勿使用 `docker compose down -v`，该命令会删除 SQLite 数据卷。

## 制作五文件交付目录

在仓库根目录使用 Python 3.12 或 3.13 执行 `python deploy/docker/package.py`。构建时需要 Docker、官方 Python 基础镜像及仓库的原生 Linux 离线包。只将已生成的镜像重新组装时，使用 `--image-archive` 指定经 docker save 导出并 gzip 压缩的镜像。程序校验镜像层并将镜像校验值写入发布版脚本。换版时请先移出旧版文件，以免打包时覆盖本地配置。
