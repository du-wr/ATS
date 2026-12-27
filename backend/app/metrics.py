"""Prometheus 指标采集（O5）

三个关键设计：

1. 多 worker 必须用 multiprocess 模式
   gunicorn 会起多个 worker 进程，进程间内存不共享。用默认 registry 时，
   /metrics 只会随机反映「某一个 worker」的局部数据，看起来请求量只有实际的 1/N。
   开启 PROMETHEUS_MULTIPROC_DIR 后，各 worker 把计数写到共享内存映射文件，
   抓取时由 MultiProcessCollector 汇总，数字才是全局的。
   注意：该环境变量必须在 import prometheus_client 之前设置好（Dockerfile 里设），
   且目录必须已存在。

2. 不用 Summary
   multiprocess 模式不支持 Summary。分位数在 PromQL 侧用
   histogram_quantile() 对 Histogram 计算，可跨实例聚合，效果等价。

3. 标签基数控制
   HTTP 指标用「路由模板」（如 /api/candidates/{candidate_id}）而不是原始 URL，
   否则 /api/candidates/1、/2、/3…… 每个 id 都生成一条时间序列，把监控打爆。
   未匹配到路由（404）统一记为 unmatched。
"""
import os
from urllib.parse import urlparse

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    REGISTRY,
    CollectorRegistry,
    Counter,
    Histogram,
    generate_latest,
    multiprocess,
)

# 开关：设为 false 时 /metrics 返回 404，且不采集（便于在极端场景关闭开销）
METRICS_ENABLED = os.getenv("METRICS_ENABLED", "true").strip().lower() != "false"

# ---------- HTTP 指标 ----------
HTTP_REQUESTS = Counter(
    "f2_http_requests_total",
    "HTTP 请求总数",
    ["method", "path", "status"],
)
HTTP_DURATION = Histogram(
    "f2_http_request_duration_seconds",
    "HTTP 请求耗时（秒）",
    ["method", "path"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30),
)

# ---------- AI 调用指标 ----------
# result 只有 success / failed 两种取值，便于直接算失败率：
#   sum(rate(f2_ai_requests_total{result="failed"}[10m]))
#     / sum(rate(f2_ai_requests_total[10m]))
AI_REQUESTS = Counter(
    "f2_ai_requests_total",
    "大模型调用次数（按供应商与结果）",
    ["provider", "result"],
)
AI_DURATION = Histogram(
    "f2_ai_request_duration_seconds",
    "大模型调用耗时（秒）",
    ["provider"],
    buckets=(0.5, 1, 2, 3, 5, 8, 13, 20, 30, 60),
)


def provider_label(api_url: str) -> str:
    """从接口地址推断供应商名，控制标签取值数量

    只保留少量固定取值（deepseek / dashscope / 其他域名），
    避免把完整 URL 当标签导致序列膨胀。
    """
    host = (urlparse(api_url).hostname or "").lower()
    if "deepseek" in host:
        return "deepseek"
    if "dashscope" in host or "aliyuncs" in host:
        return "dashscope"
    return host or "unknown"


def observe_http(method: str, path: str, status: int, duration_seconds: float) -> None:
    """记录一次 HTTP 请求"""
    if not METRICS_ENABLED:
        return
    HTTP_REQUESTS.labels(method, path, str(status)).inc()
    HTTP_DURATION.labels(method, path).observe(duration_seconds)


def observe_ai(provider: str, success: bool, duration_seconds: float) -> None:
    """记录一次大模型调用（成功或失败都要记，否则失败率无法计算）"""
    if not METRICS_ENABLED:
        return
    AI_REQUESTS.labels(provider, "success" if success else "failed").inc()
    AI_DURATION.labels(provider).observe(duration_seconds)


def render_metrics() -> tuple[bytes, str]:
    """生成 /metrics 响应体

    配置了 PROMETHEUS_MULTIPROC_DIR 时汇总所有 worker 的数据，
    否则（本地单进程开发）直接输出默认 registry。
    """
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
    else:
        registry = REGISTRY
    return generate_latest(registry), CONTENT_TYPE_LATEST