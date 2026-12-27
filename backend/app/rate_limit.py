"""轻量级接口限流（单机内存滑动窗口）

为什么自己实现而不引入 slowapi：
- 本项目只需要「每分钟 N 次」这一种规则，自研约 40 行，可读性更好；
- 零新增依赖，避免 limits 库与当前 FastAPI 版本产生兼容问题；
- 计数可重置，便于自动化测试。

已知限制（重要）：
多 worker 部署时各进程内存独立，实际限额约为配置值 × worker 数。
P1 阶段若需要精确限流，应改为 Redis 共享计数。
"""
import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request


class SlidingWindowLimiter:
    """滑动窗口计数器

    每个 key 维护一个时间队列，每次请求前清理窗口外的旧记录，
    剩余数量达到上限即拒绝。
    """

    def __init__(self) -> None:
        self._records: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, limit: int, window_seconds: int = 60) -> None:
        """检查并记录一次调用，超限抛 429"""
        now = time.monotonic()
        with self._lock:
            bucket = self._records[key]
            # 丢弃已滑出窗口的记录
            while bucket and now - bucket[0] > window_seconds:
                bucket.popleft()

            if len(bucket) >= limit:
                # 告知客户端最早一条记录何时过期，便于前端展示倒计时
                retry_after = int(window_seconds - (now - bucket[0])) + 1
                raise HTTPException(
                    status_code=429,
                    detail=f"操作过于频繁，请 {retry_after} 秒后重试（限制 {limit} 次/分钟）",
                    headers={"Retry-After": str(retry_after)},
                )

            bucket.append(now)

    def reset(self) -> None:
        """清空全部计数（测试用）"""
        with self._lock:
            self._records.clear()


_limiter = SlidingWindowLimiter()


def limit_by_user(user_id: int, scope: str, limit: int) -> None:
    """按用户维度限流（适合已登录的业务接口）"""
    _limiter.check(f"{scope}:user:{user_id}", limit)


def limit_by_ip(request: Request, scope: str, limit: int) -> None:
    """按客户端 IP 限流（适合登录这类未认证接口）

    优先取反代透传的真实 IP（Nginx 场景），没有则用直连 IP。
    """
    forwarded = request.headers.get("X-Real-IP") or ""
    client_ip = forwarded.strip() or (request.client.host if request.client else "unknown")
    _limiter.check(f"{scope}:ip:{client_ip}", limit)


def reset_all() -> None:
    """重置全部限流计数（测试用）"""
    _limiter.reset()