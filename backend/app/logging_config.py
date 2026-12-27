"""结构化日志与请求上下文

目的：
1. 所有日志输出为单行 JSON，便于日志系统（ELK / Loki / 云日志）检索与聚合；
2. 每个请求自动带 request_id，用户报障时凭响应头 X-Request-Id 即可定位全链路；
3. 请求结束记一条访问日志，含状态码与耗时，便于发现慢接口。

设计取舍：
- 不引入 python-json-logger，自研 formatter 约 50 行即可满足需求，
  避免在构建网络不稳定的环境里多加一个依赖；
- 请求上下文用 contextvars 传递，异步并发安全，无需层层传参。

安全约束：
- 只记录路径、方法、状态码、耗时等元数据；
- 严禁把请求体、简历正文、手机号、邮箱写入日志。
"""
import json
import logging
import sys
import uuid
from contextvars import ContextVar
from datetime import datetime, timezone

# 当前请求的上下文；非请求场景（启动、脚本）为 None
# 不用 default={}：可变默认值会被所有协程共享，一旦有人直接改写
# request_ctx.get() 的内容就会污染全局（ruff B039）
request_ctx: ContextVar[dict | None] = ContextVar("request_ctx", default=None)


def new_request_id() -> str:
    """生成短请求ID：12 位十六进制，足够区分且不占日志空间"""
    return uuid.uuid4().hex[:12]


class JsonFormatter(logging.Formatter):
    """把日志记录序列化成单行 JSON"""

    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        # 合并请求上下文（request_id / method / path / user_id / status / duration_ms）
        ctx = request_ctx.get() or {}
        if ctx:
            payload.update(ctx)

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, ensure_ascii=False)


def setup_logging(level: str = "INFO") -> None:
    """初始化日志：根 logger 与 uvicorn logger 统一输出 JSON

    注意：抑制 uvicorn 自带的访问日志——它字段太少（没有 request_id 和耗时），
    访问日志改由 RequestContextMiddleware 统一记录，避免重复两行。
    """
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())

    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(level.upper())

    for name in ("uvicorn", "uvicorn.error"):
        lg = logging.getLogger(name)
        lg.handlers = [handler]
        lg.propagate = False

    # 抑制 uvicorn 自带 access log，由中间件记录更完整的字段
    access_lg = logging.getLogger("uvicorn.access")
    access_lg.handlers = [handler]
    access_lg.propagate = False
    access_lg.setLevel(logging.WARNING)