"""FastAPI 主入口"""
from fastapi import FastAPI, HTTPException, Response
from fastapi.middleware.cors import CORSMiddleware

from app.config import (
    APP_ENV,
    AUTH_MODE,
    CORS_ALLOW_ORIGINS,
    IS_PRODUCTION,
    LOG_LEVEL,
    SENTRY_DSN,
    SENTRY_TRACES_SAMPLE_RATE,
    validate_required_env,
)
from app.database import Base, engine
from app.logging_config import setup_logging
from app.metrics import METRICS_ENABLED, render_metrics
from app.middleware import RequestContextMiddleware, SecurityHeadersMiddleware
from app.routers import auth, candidates, jobs, screening

# 日志必须最先配置：其后所有模块的日志都会走 JSON 格式
setup_logging(LOG_LEVEL)

# 启动前先校验配置：缺少密钥、生产用了 header 模式等问题在此直接失败，
# 避免带着错误配置对外提供服务
validate_required_env()


def _init_sentry() -> None:
    """初始化错误上报（可选）

    仅在「生产环境 + 配置了 SENTRY_DSN + 已安装 sentry-sdk」时启用。
    上报前做两件事防止隐私外泄：
    1. 去掉 request.data（请求体可能含简历正文）；
    2. 对所有字符串做手机号/邮箱掩码。
    """
    if not SENTRY_DSN or not IS_PRODUCTION:
        return

    try:
        import sentry_sdk
        from sentry_sdk.integrations.fastapi import FastApiIntegration
    except ImportError:
        # 未安装依赖时静默跳过，不影响主流程
        return

    from app.privacy import mask_pii

    def _mask(obj):
        """递归脱敏：字符串做 PII 掩码，容器类型逐层深入"""
        if isinstance(obj, str):
            return mask_pii(obj)
        if isinstance(obj, dict):
            return {k: _mask(v) for k, v in obj.items()}
        if isinstance(obj, list):
            return [_mask(v) for v in obj]
        return obj

    def _before_send(event, hint):
        request_info = event.get("request")
        if isinstance(request_info, dict):
            # 请求体可能含简历正文，绝不外发
            request_info.pop("data", None)
            for key in ("cookies", "query_string"):
                if key in request_info:
                    request_info[key] = _mask(request_info[key])
        return _mask(event)

    sentry_sdk.init(
        dsn=SENTRY_DSN,
        traces_sample_rate=SENTRY_TRACES_SAMPLE_RATE,
        integrations=[FastApiIntegration()],
        before_send=_before_send,
        # 不发送本机变量，避免把密钥带出去
        send_default_pii=False,
    )


_init_sentry()

# 创建数据库表（新增的列由 migrate.py 负责补齐）
Base.metadata.create_all(bind=engine)

# 生产环境关闭交互式文档，避免对外暴露完整接口结构
_docs_kwargs = (
    {"docs_url": None, "redoc_url": None, "openapi_url": None}
    if IS_PRODUCTION
    else {}
)

app = FastAPI(title="招聘智能筛选API", version="1.0", **_docs_kwargs)

# CORS：优先使用环境变量白名单；未配置时回退到本地开发地址
# 注意：生产环境前后端同源（都由 Nginx 提供），CORS 实际不生效，
# 这里的白名单是为「前后端分离部署」场景兜底
_allowed_origins = CORS_ALLOW_ORIGINS or [
    "http://127.0.0.1:5500",
    "http://localhost:5500",
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=_allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "X-User-Id"],
)
# 安全响应头（在 CORS 之后注册，位于更外层，保证预检响应也带上头）
app.add_middleware(SecurityHeadersMiddleware)
# 请求上下文与访问日志：最后注册 → 位于最外层，
# 能覆盖包括 CORS 预检在内的全部请求耗时
app.add_middleware(RequestContextMiddleware)

# 注册路由
app.include_router(auth.router)
app.include_router(jobs.router)
app.include_router(candidates.router)
app.include_router(screening.router)


@app.get("/")
def root():
    return {"message": "招聘智能筛选API运行正常", "status": "ok"}


@app.get("/health")
def health():
    """存活探针：只看进程是否活着，不检查外部依赖

    与 /ready 的区别：数据库挂了进程仍然活着，
    此时 /health 应返回 200（不要重启容器），/ready 应返回 503（摘流量）。
    """
    return {"status": "ok"}


@app.get("/ready")
def ready():
    """就绪探针：检查数据库是否可连"""
    from sqlalchemy import text

    try:
        with engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"数据库不可用：{exc}") from exc
    return {"status": "ready", "env": APP_ENV, "auth_mode": AUTH_MODE}


@app.get("/metrics")
def metrics():
    """Prometheus 抓取端点

    暴露范围：docker compose 未把 api 端口映射到宿主机，外部只能经 Nginx
    访问 /api/*，抓不到这个地址，因此默认只在内网（容器网络）可见。
    若确需对公网开放，务必在 Nginx 层加 IP 白名单或 Basic Auth。

    指标口径：
      f2_http_requests_total{method,path,status}     请求数（path 为路由模板）
      f2_http_request_duration_seconds{method,path}  请求耗时直方图
      f2_ai_requests_total{provider,result}          AI 调用数（result=success/failed）
      f2_ai_request_duration_seconds{provider}       AI 调用耗时直方图
    """
    if not METRICS_ENABLED:
        raise HTTPException(status_code=404, detail="指标采集已关闭")
    body, content_type = render_metrics()
    return Response(content=body, media_type=content_type)