"""集中配置：生产化新增配置项的统一读取入口

设计原则：
1. 只负责「新增的生产化配置」，不改动 database.py / ai_service.py 中原有的读取逻辑，
   避免破坏已经跑通的功能；
2. 所有配置都带默认值，默认值与改造前行为保持一致（AUTH_MODE 默认 header），
   保证不配置也能照常运行；
3. 提供 validate_required_env()，在启动时校验必需项，缺失直接失败（fail fast），
   避免带着错误配置上线。

注意加载顺序：
本模块在导入时就读取环境变量，而 .env 的加载放在 app/__init__.py 中，
Python 会先执行包的 __init__.py 再执行本模块，因此这里一定能读到 .env 的值。
"""
import os

# ---------- 运行环境 ----------
# development / staging / production
APP_ENV = os.getenv("APP_ENV", "development").strip().lower()
IS_PRODUCTION = APP_ENV == "production"

# ---------- 认证模式 ----------
# jwt    ：走 Authorization: Bearer <token>（生产必须）
# header ：沿用 X-User-Id 请求头（仅开发/演示，保持向后兼容）
AUTH_MODE = os.getenv("AUTH_MODE", "header").strip().lower()

# ---------- JWT ----------
JWT_SECRET = os.getenv("JWT_SECRET", "")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_MINUTES = int(os.getenv("JWT_EXPIRE_MINUTES", "120"))

# ---------- 密码哈希 ----------
# bcrypt 计算强度，12 约 250ms/次，兼顾安全与登录体验
BCRYPT_COST = int(os.getenv("BCRYPT_COST", "12"))

# ---------- CORS 白名单 ----------
# 逗号分隔，例如：https://hr.example.com,https://admin.example.com
# 为空时回退到本地开发地址（保持原有前端 5500 端口可用）
CORS_ALLOW_ORIGINS = [
    origin.strip()
    for origin in os.getenv("CORS_ALLOW_ORIGINS", "").split(",")
    if origin.strip()
]

# ---------- 上传限制 ----------
MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "10"))

# ---------- 接口限流（单位：次/分钟，按用户维度）----------
RATE_LIMIT_ANALYZE = int(os.getenv("RATE_LIMIT_ANALYZE", "10"))   # AI 分析
RATE_LIMIT_EXTRACT = int(os.getenv("RATE_LIMIT_EXTRACT", "10"))   # 结构化抽取
RATE_LIMIT_PARSE = int(os.getenv("RATE_LIMIT_PARSE", "20"))       # 文件解析
RATE_LIMIT_LOGIN = int(os.getenv("RATE_LIMIT_LOGIN", "5"))        # 登录（按 IP，防爆破）

# ---------- 日志（阶段三新增）----------
# DEBUG / INFO / WARNING / ERROR
LOG_LEVEL = os.getenv("LOG_LEVEL", "INFO").strip().upper()

# ---------- 错误上报（阶段三新增，可选）----------
# 未配置 DSN 时不启用，本地开发无需安装 sentry-sdk
SENTRY_DSN = os.getenv("SENTRY_DSN", "").strip()
# 采样率 0.1：只上报 10% 的事务用于追踪，避免性能与配额开销
SENTRY_TRACES_SAMPLE_RATE = float(os.getenv("SENTRY_TRACES_SAMPLE_RATE", "0.1"))


def get_auth_mode() -> str:
    """运行时读取认证模式

    每次调用都从环境变量读取，便于测试用 monkeypatch 动态切换；
    生产环境变量在进程启动后不会变化，行为与常量完全一致。
    """
    return os.getenv("AUTH_MODE", AUTH_MODE).strip().lower()


def validate_required_env() -> None:
    """启动时校验必需配置

    校验项：
    1. AUTH_MODE=jwt 时必须有 JWT_SECRET，否则签发的 token 无法校验；
    2. 生产环境必须使用 jwt 模式，禁止 X-User-Id 直连（该头可被任意伪造）；
    3. 生产环境不允许开启 Mock，避免把模拟结果当成真实 AI 结论；
    4. 生产环境不允许开启故障注入（MOCK_AI_FAILURE），
       否则所有 AI 调用都会直接失败，而且表面只表现为「降级」，很难被及时发现。

    任一条件不满足直接抛 RuntimeError，由进程启动失败暴露问题，
    而不是等到线上被攻击或产生错误结论才发现。
    """
    problems: list[str] = []

    if AUTH_MODE == "jwt" and not JWT_SECRET:
        problems.append(
            "AUTH_MODE=jwt 时必须配置 JWT_SECRET"
            "（生成方式：python -c \"import secrets; print(secrets.token_urlsafe(48))\"）"
        )

    if IS_PRODUCTION and AUTH_MODE != "jwt":
        problems.append(
            f"生产环境禁止使用 AUTH_MODE={AUTH_MODE}，"
            f"X-User-Id 请求头可被任意伪造，必须改为 AUTH_MODE=jwt"
        )

    if IS_PRODUCTION and os.getenv("USE_MOCK_AI", "false").strip().lower() == "true":
        problems.append(
            "生产环境禁止开启 USE_MOCK_AI=true，"
            "否则会把模拟结果当作真实 AI 结论展示给业务方"
        )

    if IS_PRODUCTION and os.getenv("MOCK_AI_FAILURE", "false").strip().lower() == "true":
        problems.append(
            "生产环境禁止开启 MOCK_AI_FAILURE=true，"
            "该开关是演练降级链路用的，会让所有 AI 调用直接失败；"
            "演练结束后必须改回 false"
        )

    if problems:
        message = "配置校验失败：\n" + "\n".join(f"  - {p}" for p in problems)
        raise RuntimeError(message)