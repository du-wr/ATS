"""接口限流（app/rate_limit.py）单元测试

覆盖点：
1. 滑动窗口计数：限额内全部放行，超限立即 429 并带 Retry-After
2. 窗口过期后可重新放行（用可控假时钟代替真实 sleep）
3. reset_all 清零：超限后重置即可再次放行
4. 按 key 隔离：不同用户 / 不同 scope 的计数互不影响
5. 按 IP 限流取 X-Real-IP，缺失时回退直连 IP

隔离策略：
- 限流器是进程内单例，每个用例用 reset_all() 前后清零，避免用例互相污染；
- 时间来源通过 monkeypatch 把 rate_limit 模块内的 time 替换为可控时钟，
  完全不使用 sleep，单个用例耗时 < 10ms；
- 不连数据库、不联网、不调用大模型。

运行：
    cd backend
    .\\venv\\Scripts\\python.exe -m pytest tests/test_rate_limit.py -v
"""
import os
import sys
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from starlette.requests import Request

BACKEND_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from app import rate_limit  # noqa: E402
from app.rate_limit import SlidingWindowLimiter, limit_by_ip, limit_by_user, reset_all  # noqa: E402


@pytest.fixture(autouse=True)
def clean_limiter():
    """每个用例前后都清空单例计数，保证用例之间彻底隔离"""
    reset_all()
    yield
    reset_all()


@pytest.fixture()
def fake_clock(monkeypatch):
    """把 rate_limit 模块内的 time 换成可控时钟，返回可推进的时钟对象

    只替换模块级 time 引用，不修改全局 time 模块，避免影响 pytest 自身。
    """
    clock = SimpleNamespace(now=1000.0)

    class _FakeTime:
        @staticmethod
        def monotonic() -> float:
            return clock.now

    monkeypatch.setattr(rate_limit, "time", _FakeTime)
    return clock


def _build_request(real_ip: str | None = None, client_host: str | None = "10.0.0.1") -> Request:
    """构造最小可用的 Starlette Request，用于测试 IP 维度限流"""
    headers = []
    if real_ip is not None:
        headers.append((b"x-real-ip", real_ip.encode()))
    scope = {
        "type": "http",
        "method": "POST",
        "path": "/api/auth/login",
        "query_string": b"",
        "headers": headers,
        "server": ("testserver", 80),
        "scheme": "http",
    }
    if client_host is not None:
        scope["client"] = (client_host, 5000)
    return Request(scope)


# ---------------------------------------------------------------------------
# 滑动窗口计数与超限判定
# ---------------------------------------------------------------------------
def test_allows_within_limit_then_raises_429(fake_clock):
    """限额内全部放行，第 limit+1 次抛 429，并给出 Retry-After 倒计时"""
    limiter = SlidingWindowLimiter()
    limit = 3

    for _ in range(limit):
        limiter.check("analyze:user:1", limit)  # 不抛异常即代表放行

    with pytest.raises(HTTPException) as excinfo:
        limiter.check("analyze:user:1", limit)

    err = excinfo.value
    assert err.status_code == 429
    # 窗口内最早一条记录在 t=1000.0，窗口 60s，故剩 60+1=61 秒
    assert err.detail == "操作过于频繁，请 61 秒后重试（限制 3 次/分钟）"
    assert err.headers == {"Retry-After": "61"}
    # 被拒绝的一次不应写进计数
    assert len(limiter._records["analyze:user:1"]) == limit


def test_window_slides_and_recovers(fake_clock):
    """超过窗口时间后旧记录被丢弃，请求重新被放行"""
    limiter = SlidingWindowLimiter()
    limiter.check("k", 2)
    limiter.check("k", 2)
    with pytest.raises(HTTPException):
        limiter.check("k", 2)

    # 推进 61 秒（> window_seconds=60），两条旧记录全部滑出窗口
    fake_clock.now += 61
    limiter.check("k", 2)

    assert len(limiter._records["k"]) == 1


def test_record_inside_window_still_counts(fake_clock):
    """窗口只滑出"过期"记录：窗口内剩余的记录仍然计入限额"""
    limiter = SlidingWindowLimiter()
    limiter.check("k", 2)

    # 推进 30 秒，第一条仍在 60s 窗口内
    fake_clock.now += 30
    limiter.check("k", 2)

    fake_clock.now += 30  # 累计 60 秒，60-60=0 不大于窗口，仍在窗口内
    with pytest.raises(HTTPException) as excinfo:
        limiter.check("k", 2)

    assert excinfo.value.status_code == 429
    assert len(limiter._records["k"]) == 2


# ---------------------------------------------------------------------------
# 按 key 隔离
# ---------------------------------------------------------------------------
def test_keys_are_isolated(fake_clock):
    """不同 key 的计数互不影响：一个 key 打满，另一个 key 照常放行"""
    limiter = SlidingWindowLimiter()
    limiter.check("a", 1)

    with pytest.raises(HTTPException):
        limiter.check("a", 1)

    # 另一个 key 不受影响
    limiter.check("b", 1)
    assert len(limiter._records["a"]) == 1
    assert len(limiter._records["b"]) == 1


def test_limit_by_user_isolates_user_and_scope(fake_clock):
    """用户维度限流：key 为 scope:user:{id}，用户与 scope 双重隔离"""
    limit_by_user(1, "analyze", 1)

    with pytest.raises(HTTPException) as excinfo:
        limit_by_user(1, "analyze", 1)
    assert excinfo.value.status_code == 429

    # 同一用户的其它 scope 不受影响
    limit_by_user(1, "extract", 1)
    # 其它用户的同一 scope 也不受影响
    limit_by_user(2, "analyze", 1)

    assert set(rate_limit._limiter._records) == {
        "analyze:user:1",
        "extract:user:1",
        "analyze:user:2",
    }


def test_limit_by_ip_prefers_x_real_ip(fake_clock):
    """有 X-Real-IP（反代透传）时按真实 IP 计数，忽略直连 IP"""
    request = _build_request(real_ip="203.0.113.9", client_host="10.0.0.1")

    limit_by_ip(request, "login", 1)
    with pytest.raises(HTTPException) as excinfo:
        limit_by_ip(request, "login", 1)

    assert excinfo.value.status_code == 429
    assert list(rate_limit._limiter._records) == ["login:ip:203.0.113.9"]


def test_limit_by_ip_falls_back_to_client_host(fake_clock):
    """没有 X-Real-IP 时回退到直连 IP；连 client 都没有则用 unknown"""
    no_forward_header = _build_request(real_ip=None, client_host="198.51.100.7")
    limit_by_ip(no_forward_header, "login", 1)

    no_client = _build_request(real_ip=None, client_host=None)
    limit_by_ip(no_client, "login", 1)

    assert set(rate_limit._limiter._records) == {"login:ip:198.51.100.7", "login:ip:unknown"}


# ---------------------------------------------------------------------------
# reset_all
# ---------------------------------------------------------------------------
def test_reset_all_clears_counters(fake_clock):
    """reset_all 后计数清零，原本已超限的 key 可以再次放行"""
    limit_by_user(1, "analyze", 1)
    with pytest.raises(HTTPException):
        limit_by_user(1, "analyze", 1)

    reset_all()

    assert dict(rate_limit._limiter._records) == {}
    limit_by_user(1, "analyze", 1)  # 重新放行，不抛异常
    assert len(rate_limit._limiter._records["analyze:user:1"]) == 1