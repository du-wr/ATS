# ============================================================
#  生产镜像（多阶段构建）
#
#  构建：docker compose build
#  说明：
#  - builder 阶段装依赖，runtime 阶段只带运行所需产物，镜像更小
#  - 以非 root 用户运行，降低容器逃逸风险
#  - 启动前自动执行 alembic 迁移，保证表结构与代码一致
# ============================================================

# ---------- 阶段一：构建依赖 ----------
# 用 3.10：与本地已缓存的基础镜像保持一致，避免重复下载
# （Docker Hub 在国内极慢，拉取新基础镜像不现实）
FROM python:3.10-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

# 只复制依赖清单，利用 Docker 层缓存
COPY requirements.txt .
# pip 源：默认用阿里云镜像（容器内实测 0.14s 响应，官方源不稳定）；
# 海外环境可覆盖为官方源：
#   docker compose build --build-arg BUILD_PIP_INDEX=https://pypi.org/simple api
ARG BUILD_PIP_INDEX=https://mirrors.aliyun.com/pypi/simple/
RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --upgrade pip -i ${BUILD_PIP_INDEX} \
    && /opt/venv/bin/pip install --default-timeout=120 -i ${BUILD_PIP_INDEX} -r requirements.txt


# ---------- 阶段二：运行镜像 ----------
FROM python:3.10-slim AS runtime

# PROMETHEUS_MULTIPROC_DIR：Prometheus 多进程计数目录。
# 必须在 import prometheus_client 之前设置（环境变量在进程启动前生效，满足），
# 各 worker 把计数写入这里的 mmap 文件，抓取时由 MultiProcessCollector 汇总
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH="/opt/venv/bin:$PATH" \
    TZ=UTC \
    PROMETHEUS_MULTIPROC_DIR=/tmp/prom-multiproc

# OCR（rapidocr/opencv）运行所需的系统库
# libgl1 + libglib2.0-0 缺失会导致 opencv 导入失败
# apt 源换成阿里云：官方 deb.debian.org 在国内下载 libllvm19 等大包极慢
# 兼容 Debian 12+ 的 debian.sources 与旧版 sources.list 两种写法
RUN if [ -f /etc/apt/sources.list.d/debian.sources ]; then \
        sed -i 's|deb.debian.org|mirrors.aliyun.com|g' /etc/apt/sources.list.d/debian.sources; \
    fi; \
    if [ -f /etc/apt/sources.list ]; then \
        sed -i 's|deb.debian.org|mirrors.aliyun.com|g' /etc/apt/sources.list; \
    fi; \
    apt-get update \
    && apt-get install -y --no-install-recommends libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

# 从 builder 复制虚拟环境
COPY --from=builder /opt/venv /opt/venv

WORKDIR /app

# 复制应用代码与迁移文件
COPY app ./app
COPY alembic ./alembic
COPY alembic.ini ./alembic.ini
COPY scripts ./scripts
COPY knowledge_base.json ./knowledge_base.json
COPY gunicorn_conf.py ./gunicorn_conf.py

# 创建非 root 用户，并让它拥有数据目录与指标目录
RUN useradd --create-home --shell /bin/bash appuser \
    && mkdir -p /app/data /tmp/prom-multiproc \
    && chown -R appuser:appuser /app /tmp/prom-multiproc

USER appuser

EXPOSE 8000

# 健康检查：走 /health（只判断进程存活，不依赖数据库）
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=3)" || exit 1

# 启动顺序：清掉上次残留的指标文件 → 做迁移 → 起 gunicorn
# 清理原因：worker 重启后若不清理，旧文件会被当成仍在运行的进程数据保留
# exec 让 gunicorn 成为 PID 1，能正确接收 SIGTERM 做优雅退出
CMD ["sh", "-c", "rm -rf \"$PROMETHEUS_MULTIPROC_DIR\"/* 2>/dev/null; alembic upgrade head && exec gunicorn -c gunicorn_conf.py app.main:app"]