"""数据库迁移脚本（SQLite 轻量迁移）

作用：
1. 创建所有缺失的表（users / operation_logs / ai_run_logs 等）
2. 为已存在的 users 表补齐 role 列（create_all 不会给旧表加列）
3. 打印迁移后的表结构，便于核对

用法：
    cd backend
    .\\venv\\Scripts\\python.exe migrate.py

脚本可重复执行，幂等。
"""
import os
import sys

# 保证从任意目录执行都能导入 app 包
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from sqlalchemy import inspect, text

from app.database import engine, Base
from app import models  # noqa: F401  # 导入以注册所有 ORM 模型到 Base.metadata


def _existing_tables() -> set:
    return set(inspect(engine).get_table_names())


def _existing_columns(table_name: str) -> set:
    inspector = inspect(engine)
    if table_name not in _existing_tables():
        return set()
    return {col["name"] for col in inspector.get_columns(table_name)}


def _ensure_user_columns() -> None:
    """补齐 users 表的增量列（兼容 SQLite / MySQL）

    逐列判断、逐列添加。SQLite 不支持一次 ALTER 加多列，
    逐条执行在两种数据库上都能工作。

    新增列说明：
    - password_hash：bcrypt 密码哈希，老用户为空表示尚未设置密码
    - is_active    ：账号启用状态，默认 1（启用）
    - last_login_at：最后登录时间，用于审计异常登录
    """
    # (列名, 列定义, 可选索引语句)
    columns = [
        ("role", "VARCHAR(30) NOT NULL DEFAULT 'HR'", "CREATE INDEX ix_users_role ON users (role)"),
        ("password_hash", "VARCHAR(255)", None),
        ("is_active", "BOOLEAN NOT NULL DEFAULT 1", "CREATE INDEX ix_users_is_active ON users (is_active)"),
        ("last_login_at", "DATETIME", None),
    ]

    existing = _existing_columns("users")
    for name, ddl, index_sql in columns:
        if name in existing:
            print(f"    users.{name} 已存在，跳过")
            continue

        with engine.begin() as conn:
            conn.execute(text(f"ALTER TABLE users ADD COLUMN {name} {ddl}"))
            if index_sql:
                try:
                    conn.execute(text(index_sql))
                except Exception:
                    # 索引可能已存在；MySQL 不支持 CREATE INDEX IF NOT EXISTS，
                    # 这里统一忽略建索引失败，不影响主流程
                    pass
        print(f"    已为 users 表新增 {name} 列")


def migrate() -> None:
    print("=" * 60)
    print("  招聘智能筛选系统 - 数据库迁移")
    print("=" * 60)
    print(f"数据库文件: {engine.url.database}")

    before = _existing_tables()
    print(f"\n迁移前表: {sorted(before) if before else '（空库）'}")

    # 1. 创建所有缺失的表
    Base.metadata.create_all(bind=engine)
    after = _existing_tables()
    created = after - before

    print(f"\n[1] 建表")
    if created:
        for name in sorted(created):
            print(f"    新建表: {name}")
    else:
        print("    无新增表（均已存在）")

    # 2. 为已存在的 users 表补齐增量列（create_all 不会给旧表加列）
    print(f"\n[2] 字段检查")
    if "users" in after:
        _ensure_user_columns()
    else:
        print("    users 表不存在，跳过（建表阶段已创建）")

    # 3. 输出最终结构
    print(f"\n[3] 迁移后表结构")
    inspector = inspect(engine)
    for table_name in sorted(inspector.get_table_names()):
        cols = [c["name"] for c in inspector.get_columns(table_name)]
        print(f"    {table_name}: {', '.join(cols)}")

    print("\n迁移完成。")
    print("提示：重启后端服务后即可使用新表。")


if __name__ == "__main__":
    migrate()
