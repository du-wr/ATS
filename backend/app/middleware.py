"""安全响应头与请求上下文中间件

作用：
1. SecurityHeadersMiddleware：给所有响应加基础安全头，降低点击劫持、MIME 嗅探风险；
2. RequestContextMiddleware：为每个请求生成 request_id，并记录一条结构化访问日志。

说明：
- 这里不加 Content-Security-Policy。前端大量使用内联 onclick，
  严格的 CSP 会直接让页面失效；CSP 由 Nginx 层按实际资源来源配置。
- Strict-Transport-Security 只在生产环境加，因为开发环境是 http，
  加了会让浏览器强制跳 https 导致本地访问失败。
"""
import logging
import time

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.config import IS_PRODUCTION
from app.logging_config import new_request_id, request_ctx
from app.metrics import observe_http

# 访问日志专用 logger，便于和业务日志区分
_access_logger = logging.getLogger("app.access")


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """统一注入安全响应头"""

    async def dispatch(self, request: Request, call_next):
        response = await call_next(request)

        # 禁止浏览器猜测 MIME 类型，防止把上传文件当脚本执行
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        # 禁止被 iframe 嵌套，防点击劫持
        response.headers.setdefault("X-Frame-Options", "DENY")
        # 不向外泄露来源地址
        response.headers.setdefault("Referrer-Policy", "no-referrer")

        if IS_PRODUCTION:
            # 生产环境强制 HTTPS（有效期一年，含子域名）
            response.headers.setdefault(
                "Strict-Transport-Security", "max-age=31536000; includeSubDomains"
            )

        return response


class RequestContextMiddleware(BaseHTTPMiddleware):
    """请求上下文与访问日志

    - 生成 request_id 并回传响应头 X-Request-Id，用户报障时可直接提供；
    - 日志字段固定：request_id / user_id / method / path / status / duration_ms；
    - 只记元数据，不记请求体与简历正文，避免隐私落盘。
    """

    async def dispatch(self, request: Request, call_next):
        # 支持上游（如 Nginx 或网关）透传 request_id，实现跨服务串联
        request_id = request.headers.get("X-Request-Id") or new_request_id()

        ctx = {
            "request_id": request_id,
            "method": request.method,
            "path": request.url.path,
        }
        token = request_ctx.set(ctx)
        start = time.perf_counter()
        status_code = 500

        try:
            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-Id"] = request_id
            return response
        except Exception:
            # 未捕获异常原本会冒泡到最外层的 ServerErrorMiddleware，
            # 由它生成的 500 响应不经过任何自定义中间件，结果是：
            # 既没有 X-Request-Id，也没有安全响应头 —— 恰恰是最需要
            # request_id 才能排障的场景。这里就地兜住，返回结构化 500。
            # 注意：堆栈由 app.access 的 ERROR 日志带出（JSON 里的 exception 字段），
            # 响应体不回显细节，避免把内部实现暴露给调用方。
            status_code = 500
            _access_logger.exception("unhandled_exception")
            return JSONResponse(
                status_code=500,
                content={
                    "detail": "服务器内部错误，请把响应头 X-Request-Id 提供给管理员",
                    "request_id": request_id,
                },
                headers={"X-Request-Id": request_id},
            )
        finally:
            # ctx 是可变 dict，ContextVar 存的是引用，直接改内容即可被日志读到
            # user_id 由 deps.get_current_user 在鉴权通过后写入 request.state
            ctx["user_id"] = getattr(request.state, "user_id", None)
            ctx["status"] = status_code
            duration = time.perf_counter() - start
            ctx["duration_ms"] = round(duration * 1000, 1)
            _access_logger.info("access")

            # 指标采集：path 标签用「路由模板」而非原始 URL，避免每个 id 生成一条序列；
            # 未匹配到路由（如 404）统一记为 unmatched，卡住标签取值数量
            route = request.scope.get("route")
            path_label = getattr(route, "path", None) or "unmatched"
            observe_http(request.method, path_label, status_code, duration)

            request_ctx.reset(token)