"""数据库连接配置模块"""
import os

from sqlalchemy import create_engine
from sqlalchemy.orm import declarative_base
from sqlalchemy.orm import sessionmaker

# 数据库连接串：
# 1. 优先使用 DATABASE_URL（完整 SQLAlchemy URL，便于容器或外部数据库接入）
#    生产示例（MySQL）：mysql+pymysql://user:pass@host:3306/recruitment?charset=utf8mb4
# 2. 其次使用 DB_PATH（SQLite 文件路径，便于 Docker Volume 挂载持久化）
# 3. 都未配置时，锚定到 backend 目录下的 recruitment.db（保持原有本地开发行为）
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

_env_database_url = os.getenv("DATABASE_URL")
_env_db_path = os.getenv("DB_PATH")

if _env_database_url:
    SQLALCHEMY_DATABASE_URL = _env_database_url
elif _env_db_path:
    SQLALCHEMY_DATABASE_URL = f"sqlite:///{_env_db_path}"
else:
    SQLALCHEMY_DATABASE_URL = f"sqlite:///{os.path.join(BASE_DIR, 'recruitment.db')}"

# 是否是 SQLite：连接参数与 MySQL 有差异，需要分支处理
IS_SQLITE = SQLALCHEMY_DATABASE_URL.startswith("sqlite")

if IS_SQLITE:
    # SQLite 需关闭同线程检查以配合 FastAPI 的线程模型
    engine = create_engine(
        SQLALCHEMY_DATABASE_URL, connect_args={"check_same_thread": False}
    )
else:
    # MySQL 等网络数据库需要连接池参数：
    # - pool_pre_ping：取连接前先探活，避免 MySQL 默认 8 小时断连后报 "server has gone away"
    # - pool_recycle：每小时强制回收，小于服务端 wait_timeout
    engine = create_engine(
        SQLALCHEMY_DATABASE_URL,
        pool_pre_ping=True,
        pool_recycle=3600,
        pool_size=int(os.getenv("DB_POOL_SIZE", "10")),
        max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "20")),
        pool_timeout=30,
    )

# 创建会话工厂
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)

# ORM 模型基类
Base = declarative_base()


# 依赖注入：获取数据库会话
def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()