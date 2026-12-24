-- Watchtower MySQL 首次部署。请用有建库权限的账号执行。
-- 要使用其他库名，请同时修改这里的库名和安装向导中的数据库名。
CREATE DATABASE IF NOT EXISTS `watchalert`
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_unicode_ci;

-- 应用账号示例。请替换口令并选择正确的连接来源后，由 DBA 单独执行。
-- 使用已有账号时只需授权。部署在异机时，将 127.0.0.1 改为
-- MySQL 实际看到的应用服务器来源 IP。
-- CREATE USER 'watchalert_app'@'127.0.0.1' IDENTIFIED BY 'REPLACE_WITH_A_NEW_PASSWORD';
-- GRANT CREATE, SELECT, INSERT, UPDATE, DELETE ON `watchalert`.* TO 'watchalert_app'@'127.0.0.1';

-- 四张业务表、索引和默认配置在应用首次启动时创建。
-- 新库启动时自动创建内置管理员 admin，初始密码见部署手册，首次登录必须修改。
-- 已部署环境使用升级流程，无需运行本文件。
