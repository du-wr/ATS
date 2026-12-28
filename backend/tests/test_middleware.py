"""安全响应头与请求上下文中间件（app/middleware.py）单元测试

覆盖范围：
1. 无 X-Request-Id 请求头时自动生成 12 位十六进制 request_id 并回传响应头；
2. 上游透传 X-Request-Id 时原样回传（跨服务串联）；
3. 安全响应头齐全（X-Content-Type-Options / X-Frame-Options / Referrer-Policy）；
4. HSTS 只在生产环境加（开发环境是 http，加了会导致本地访问失败）；
5. 404 等非 2xx 响应同样带上 request_id 与安全头；
6. 未捕获异常返回的 500 响应也带 request_id 与安全头（这是修复前缺失的）；
7. 访问日志是单行 JSON，且带 request_id / method / path / status / duration_ms；
8. 指标按「路由模板」打标签，未匹配路由记为 unmatched。

隔离策略：
这里不导入 app.main（避免建库与启动校验），而是用同样的注册顺序
（先 RequestContext、后 SecurityHeaders）单独构造一个 ASGI 应用，
只验证中间件本身的行为。

运行：
    cd backend
    .\\venv\\Scripts\\python.exe -m pytest tests/test_middleware.py -v
"""
import json
import logging
import os
import re
import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import middleware as middleware_module  # noqa: E402
from app.logging_config import JsonFormatter  # noqa: E402
from app.metrics import render_metrics  # noqa: E402
from app.middleware import RequestContextMiddleware, SecurityHeadersMiddleware  # noqa: E402

# 指标是进程内单例，用专用路由模板做标签，避免与其他用例串数据
_METRICS_PATH = "/mw-metrics-probe"


def _build_app() -> FastAPI:
    """按 app/main.py 的注册顺序构造最小应用（最后注册的在最外层）"""
    test_app = FastAPI()

    @test_app.get("/mw-ping")
    def _ping():
        return {"ok": True}

    @test_app.get(_METRICS_PATH)
    def _metrics_probe():
        return {"ok": True}

    @test_app.get("/mw-boom")
    def _boom():
        # 故意抛未捕获异常，验证 500 响应是否带 request_id 与安全头
        raise RuntimeError("中间件测试用的未捕获异常")

    # 与 app/main.py 保持一致：先 RequestContext（内层），后 SecurityHeaders（外层）
    test_app.add_middleware(RequestContextMiddleware)
    test_app.add_middleware(SecurityHeadersMiddleware)
    return test_app


@pytest.fixture()
def client():
    """每个用例独立的 TestClient，避免状态互相影响"""
    return TestClient(_build_app())


def _sample_value(text: str, sample_name: str, **labels: str) -> float:
    """从 Prometheus 文本里取出某个样本的数值；不存在时返回 0.0"""
    prefix = sample_name + "{"
    for line in text.splitlines():
        if not line.startswith(prefix):
            continue
        if all(f'{k}="{v}"' in line for k, v in labels.items()):
            return float(line.rsplit(" ", 1)[1])
    return 0.0


class _CollectHandler(logging.Handler):
    """立即格式化日志的收集器

    访问日志中的 request_ctx 在请求结束后会被 reset，
    因此必须在 emit 时就把 JSON 格式化好，不能延迟读取 record 上下文。
    """

    def __init__(self):
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record):
        self.lines.append(self.format(record))


# ---------------------------------------------------------------------------
# 一、请求上下文
# ---------------------------------------------------------------------------
def test_request_id_generated_when_header_absent(client):
    """没有请求头时自动生成 request_id，并写回响应头"""
    resp = client.get("/mw-ping")

    assert resp.status_code == 200
    request_id = resp.headers.get("X-Request-Id")
    assert request_id is not None
    assert len(request_id) == 12
    assert re.fullmatch(r"[0-9a-f]{12}", request_id), request_id


def test_request_id_forwarded_from_upstream(client):
    """上游透传的 request_id 必须原样保留，实现跨服务串联"""
    upstream_id = "abc123def456"

    resp = client.get("/mw-ping", headers={"X-Request-Id": upstream_id})

    assert resp.status_code == 200
    assert resp.headers["X-Request-Id"] == upstream_id


def test_each_request_gets_distinct_request_id(client):
    """不同请求生成的 request_id 不应重复"""
    first = client.get("/mw-ping").headers["X-Request-Id"]
    second = client.get("/mw-ping").headers["X-Request-Id"]

    assert first != second


def test_404_response_still_has_request_context(client):
    """404 也要回传 request_id 与安全头，便于用户报障定位"""
    resp = client.get("/mw-not-exist")

    assert resp.status_code == 404
    assert re.fullmatch(r"[0-9a-f]{12}", resp.headers["X-Request-Id"])
    assert resp.headers["X-Content-Type-Options"] == "nosniff"


# ---------------------------------------------------------------------------
# 二、安全响应头
# ---------------------------------------------------------------------------
def test_security_headers_present_in_development(client, monkeypatch):
    """开发环境：三个基础安全头齐全，且不加 HSTS"""
    monkeypatch.setattr(middleware_module, "IS_PRODUCTION", False)

    resp = client.get("/mw-ping")

    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["Referrer-Policy"] == "no-referrer"
    assert "Strict-Transport-Security" not in resp.headers


def test_hsts_header_added_in_production(client, monkeypatch):
    """生产环境：追加 HSTS（一年 + 含子域名）"""
    monkeypatch.setattr(middleware_module, "IS_PRODUCTION", True)

    resp = client.get("/mw-ping")

    assert resp.headers["Strict-Transport-Security"] == "max-age=31536000; includeSubDomains"
    # 其余安全头不受影响
    assert resp.headers["X-Frame-Options"] == "DENY"


def test_security_headers_do_not_override_existing(client):
    """已存在的同名响应头不被中间件覆盖（setdefault 语义）"""
    test_app = FastAPI()

    @test_app.get("/mw-custom-header")
    def _custom():
        from fastapi import Response

        response = Response(content="{}", media_type="application/json")
        response.headers["X-Frame-Options"] = "SAMEORIGIN"
        return response

    test_app.add_middleware(SecurityHeadersMiddleware)
    test_app.add_middleware(RequestContextMiddleware)

    resp = TestClient(test_app).get("/mw-custom-header")

    assert resp.status_code == 200
    assert resp.headers["X-Frame-Options"] == "SAMEORIGIN"
    # 未显式设置的仍然补上
    assert resp.headers["Referrer-Policy"] == "no-referrer"


# ---------------------------------------------------------------------------
# 三、访问日志与指标
# ---------------------------------------------------------------------------
def test_access_log_is_json_with_request_context(client):
    """访问日志为单行 JSON，字段固定且 request_id 与响应头一致"""
    logger = logging.getLogger("app.access")
    handler = _CollectHandler()
    handler.setFormatter(JsonFormatter())
    old_level = logger.level
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)

    try:
        resp = client.get("/mw-ping")
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)

    assert resp.status_code == 200
    request_id = resp.headers["X-Request-Id"]

    records = [json.loads(line) for line in handler.lines if line.strip()]
    access = [item for item in records if item.get("message") == "access"]
    assert len(access) == 1, handler.lines

    payload = access[0]
    assert payload["request_id"] == request_id
    assert payload["method"] == "GET"
    assert payload["path"] == "/mw-ping"
    assert payload["status"] == 200
    assert payload["duration_ms"] >= 0
    assert payload["level"] == "INFO"
    assert payload["logger"] == "app.access"
    # 只记元数据，不允许出现请求体/简历正文之类的字段
    assert "body" not in payload


def test_http_metrics_recorded_with_route_template(client):
    """指标用路由模板（/mw-metrics-probe）而不是原始 URL 打标签"""
    before_count = _sample_value(
        render_metrics()[0].decode("utf-8"),
        "f2_http_requests_total",
        method="GET",
        path=_METRICS_PATH,
        status="200",
    )
    before_duration = _sample_value(
        render_metrics()[0].decode("utf-8"),
        "f2_http_request_duration_seconds_count",
        method="GET",
        path=_METRICS_PATH,
    )

    assert client.get(_METRICS_PATH).status_code == 200
    assert client.get(_METRICS_PATH).status_code == 200

    text = render_metrics()[0].decode("utf-8")
    assert (
        _sample_value(
            text, "f2_http_requests_total", method="GET", path=_METRICS_PATH, status="200"
        )
        == before_count + 2
    )
    assert (
        _sample_value(
            text, "f2_http_request_duration_seconds_count", method="GET", path=_METRICS_PATH
        )
        == before_duration + 2
    )


def test_unmatched_route_labeled_as_unmatched(client):
    """404 未匹配到路由时统一记为 path="unmatched"，避免标签基数爆炸"""
    assert client.get("/mw-definitely-missing").status_code == 404

    text = render_metrics()[0].decode("utf-8")
    unmatched_lines = [
        line
        for line in text.splitlines()
        if line.startswith("f2_http_requests_total{")
        and 'path="unmatched"' in line
        and 'status="404"' in line
    ]
    assert unmatched_lines, text


# ---------------------------------------------------------------------------
# 四、未捕获异常：500 响应也要带 request_id 与安全头
# ---------------------------------------------------------------------------
def test_unhandled_exception_returns_500_with_request_id_and_headers():
    """路由抛未捕获异常时：500 仍带 X-Request-Id 与三件套安全头

    修复前这个响应由最外层 ServerErrorMiddleware 生成，不经过任何自定义中间件，
    既没有 request_id 也没有安全头，用户报障时拿不到可用于检索日志的 id。
    """
    boom_client = TestClient(_build_app(), raise_server_exceptions=False)

    resp = boom_client.get("/mw-boom")

    assert resp.status_code == 500
    request_id = resp.headers.get("X-Request-Id")
    assert request_id and re.fullmatch(r"[0-9a-f]{12}", request_id)
    # 安全头由外层 SecurityHeadersMiddleware 补上
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["Referrer-Policy"] == "no-referrer"
    # 响应体给调用方的提示包含同一个 request_id，且不泄露内部实现
    body = resp.json()
    assert body["request_id"] == request_id
    assert "RuntimeError" not in resp.text
    assert "中间件测试用的未捕获异常" not in resp.text


def test_unhandled_exception_echoes_upstream_request_id():
    """上游透传的 X-Request-Id 在 500 场景下同样原样回传，便于跨服务串联"""
    boom_client = TestClient(_build_app(), raise_server_exceptions=False)

    resp = boom_client.get("/mw-boom", headers={"X-Request-Id": "abc123def456"})

    assert resp.status_code == 500
    assert resp.headers["X-Request-Id"] == "abc123def456"
    assert resp.json()["request_id"] == "abc123def456"