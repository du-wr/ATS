-- ============================================================
-- MySQL 初始化脚本
--
-- 作用：
--   1. 创建 utf8mb4 字符集的数据库（MySQL 的 utf8 是 3 字节残废编码，
--      存不了 emoji，简历里出现 emoji 会直接报错）
--   2. 创建应用专用账号并授权（不要用 root 跑业务）
--
-- 用法（需要 root 或有建库权限的账号）：
--   mysql -u root -p < scripts\init_mysql.sql
--
-- 执行后请把真实密码写入 backend\.env 的 DATABASE_URL：
--   DATABASE_URL=mysql+pymysql://recruit_app:你的密码@127.0.0.1:3306/recruitment?charset=utf8mb4
-- ============================================================

-- 1. 建库：必须 utf8mb4，排序规则用 unicode_ci 兼容中文与大小写不敏感比较
CREATE DATABASE IF NOT EXISTS recruitment
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_unicode_ci;

-- 2. 建应用账号：请把 __APP_PASSWORD__ 替换为强密码
--    注意：下面这条语句里的密码需要你手动替换后再执行，
--    或者执行后立即用 ALTER USER 改掉
CREATE USER IF NOT EXISTS 'recruit_app'@'localhost' IDENTIFIED BY '__APP_PASSWORD__';
CREATE USER IF NOT EXISTS 'recruit_app'@'%' IDENTIFIED BY '__APP_PASSWORD__';

-- 3. 只授予该库权限，遵循最小权限原则
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES
  ON recruitment.* TO 'recruit_app'@'localhost';
GRANT SELECT, INSERT, UPDATE, DELETE, CREATE, ALTER, INDEX, REFERENCES
  ON recruitment.* TO 'recruit_app'@'%';

FLUSH PRIVILEGES;

-- 4. 校验字符集（应输出 utf8mb4 / utf8mb4_unicode_ci）
SELECT SCHEMA_NAME AS 数据库,
       DEFAULT_CHARACTER_SET_NAME AS 字符集,
       DEFAULT_COLLATION_NAME AS 排序规则
FROM information_schema.SCHEMATA
WHERE SCHEMA_NAME = 'recruitment';