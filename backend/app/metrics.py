"""Prometheus 指标采集（O5）

三个关键设计：

1. 多 worker 必须用 multiprocess 模式
   gunicorn 会起多个 worker 进程，进程间内存不共享。用默认 registry 时，
   /metrics 只会随机反映「某一个 worker」的局部数据，看起来请求量只有实际的 1/N。
   开启 PROMETHEUS_MULTIPROC_DIR 后，各 worker 把计数写到共享内存映射文件，
   抓取时由 MultiProcessCollector 汇总，数字才是全局的。
   注意：该环境变量必须在 import prometheus_client 之前设置好（Dockerfile 里设），
   且目录必须已存在（容器启动脚本会创建并清空）；万一目录缺失或不可读，
   render_metrics 会回退为单进程指标并打一次 WARNING，不让 /metrics 直接 500。

2. 不用 Summary
   multiprocess 模式不支持 Summary。分位数在 PromQL 侧用
   histogram_quantile() 对 Histogram 计算，可跨实例聚合，效果等价。

3. 标签基数控制
   HTTP 指标用「路由模板」（如 /api/candidates/{candidate_id}）而不是原始 URL，
   否则 /api/candidates/1、/2、/3…… 每个 id 都生成一条时间序列，把监控打爆。
   未匹配到路由（404）统一记为 unmatched。
"""
import logging
import os
from urllib.parse import urlparse

# 多进程目录不可用时的告警只打一次：Prometheus 每 15 秒抓取一次，
# 每次都打会把日志刷满，反而盖住真正的问题
_multiproc_warned = False
_logger = logging.getLogger(__name__)


def _prepare_multiproc_dir() -> None:
    """确保多进程指标目录可用（必须在 import prometheus_client 之前调用）

    坑点有两层：
    1. prometheus_client 在 **import 时**就根据 PROMETHEUS_MULTIPROC_DIR
       决定用多进程还是单进程实现（values.ValueClass）。import 之后再删环境变量，
       它仍会按多进程实现去 open 目录，反而报 TypeError: not NoneType —— 接口全挂。
       所以这个函数必须放在 import prometheus_client 之前。
    2. 目录不存在时，报错点不在 /metrics，而在「第一次创建带标签的子指标」，
       也就是中间件里的每一次计数 —— 后果是**所有请求 500**。

    处理策略：
      1. 目录不存在就创建（正常启动由 Dockerfile / gunicorn_conf 负责，这里兜底）；
      2. 创建失败（权限、父路径是文件等）就清掉环境变量再 import，
         退回单进程模式并打 WARNING：宁可指标口径变小，也不能让接口挂掉。
    """
    path = os.environ.get("PROMETHEUS_MULTIPROC_DIR")
    if not path or os.path.isdir(path):
        return
    try:
        os.makedirs(path, exist_ok=True)
    except OSError as exc:
        os.environ.pop("PROMETHEUS_MULTIPROC_DIR", None)
        _logger.warning(
            "PROMETHEUS_MULTIPROC_DIR=%s 无法创建（%s），已回退为单进程指标；"
            "多 worker 下计数将只反映单个进程",
            path,
            exc,
        )


_prepare_multiproc_dir()

# 注意：本 import 必须在上面的目录准备之后（E402），
# 否则 prometheus_client 会按不可用的多进程目录初始化
from prometheus_client import (  # noqa: E402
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

    目录缺失/不可读时的处理（2026-12-28 修复）：
    原先会把 MultiProcessCollector 抛出的 ValueError 直接冒到路由，
    导致 /metrics 返回 500 —— 监控端点自己挂了，反而是最难排查的故障。
    现在改为：打一条 WARNING（每个进程只打一次）并回退到进程内 registry，
    保证 /metrics 至少还能返回本进程的指标，监控不会整块失联。
    """
    global _multiproc_warned

    multiproc_dir = os.environ.get("PROMETHEUS_MULTIPROC_DIR")
    if multiproc_dir:
        if not os.path.isdir(multiproc_dir):
            if not _multiproc_warned:
                _multiproc_warned = True
                _logger.warning(
                    "PROMETHEUS_MULTIPROC_DIR=%s 不存在或不是目录，"
                    "已回退为单进程指标（多 worker 下计数将只反映当前进程）",
                    multiproc_dir,
                )
            return generate_latest(REGISTRY), CONTENT_TYPE_LATEST

        registry = CollectorRegistry()
        try:
            multiprocess.MultiProcessCollector(registry)
        except (ValueError, OSError) as exc:
            # 目录存在但不可读（权限、被清理等）同样回退，避免监控端点 500
            if not _multiproc_warned:
                _multiproc_warned = True
                _logger.warning(
                    "PROMETHEUS_MULTIPROC_DIR=%s 不可用（%s），已回退为单进程指标",
                    multiproc_dir,
                    exc,
                )
            return generate_latest(REGISTRY), CONTENT_TYPE_LATEST
        return generate_latest(registry), CONTENT_TYPE_LATEST

    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST