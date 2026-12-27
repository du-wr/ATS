"""gunicorn 生产配置

适用环境：Linux / Docker 容器
注意：gunicorn 官方不支持 Windows。Windows 本地验证多进程请改用：
    uvicorn app.main:app --workers 4 --host 127.0.0.1 --port 8000

关键参数说明：
- worker_class 用 UvicornWorker 才能在 gunicorn 下跑 ASGI 应用
- timeout 设 120s：简历 OCR 与真实大模型调用都可能超过默认的 30s
- max_requests 让 worker 定期重启，避免长期运行的内存缓慢增长
"""
import multiprocessing
import os

bind = f"0.0.0.0:{os.getenv('PORT', '8000')}"


def _default_workers() -> int:
    """默认 worker 数：2 × CPU + 1，最多 4

    不盲目开太多：OCR 是 CPU 密集操作，worker 过多反而互相抢 CPU。
    容器里如需按 limit 调整，用 WEB_CONCURRENCY 环境变量覆盖。
    """
    cpu = multiprocessing.cpu_count() or 2
    return min(4, cpu * 2 + 1)


workers = int(os.getenv("WEB_CONCURRENCY", str(_default_workers())))
worker_class = "uvicorn.workers.UvicornWorker"

timeout = int(os.getenv("GUNICORN_TIMEOUT", "120"))
graceful_timeout = 30
keepalive = 5

# 日志输出到标准输出，交给容器日志驱动收集
accesslog = "-"
errorlog = "-"
loglevel = os.getenv("LOG_LEVEL", "info")

# 定期重启 worker，防止内存缓慢增长
max_requests = 2000
max_requests_jitter = 200