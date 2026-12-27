"""Alembic 迁移环境配置

关键改造：
1. 连接串不写在 alembic.ini 里，而是直接复用应用配置（app.database），
   这样只需维护 .env 一处，避免两边不一致；
2. target_metadata 指向应用模型，支持 `alembic revision --autogenerate` 自动比对；
3. 必须先导入 app.models，否则模型没有注册到 Base.metadata，autogenerate 会生成空迁移。
"""
import os
import sys
from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

# 保证从 backend 目录执行时能导入 app 包
BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app.database import Base, SQLALCHEMY_DATABASE_URL  # noqa: E402
from app import models  # noqa: E402,F401  # 导入以注册全部 ORM 模型

# Alembic 配置对象
config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

# 用应用的连接串覆盖 ini 中的占位值
# 注意：configparser 会把 % 当插值符号，密码里含 % 时必须转义
config.set_main_option("sqlalchemy.url", SQLALCHEMY_DATABASE_URL.replace("%", "%%"))

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    """离线模式：只生成 SQL，不连数据库"""
    url = config.get_main_option("sqlalchemy.url")
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """在线模式：连接数据库执行迁移"""
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            # 检测字段类型变化，避免改了模型却漏生成迁移
            compare_type=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()