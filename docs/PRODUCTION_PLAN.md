# 生产化改造实施方案

> 目标：把当前「单机演示级」系统改造为可对外交付的生产系统。
> 本文档为**方案设计**，不含代码改动。确认后再按阶段执行。

---

## 实施状态（2026-12-28 更新）

本文档描述的四阶段改造**已全部实施并验收**。设计内容保留原样作为背景资料，
实际落地情况、偏差与实测证据以 [ACCEPTANCE.md](file:///d:/35174/Desktop/F2-MVP/docs/ACCEPTANCE.md)
为准，日常操作看 [OPERATIONS.md](file:///d:/35174/Desktop/F2-MVP/docs/OPERATIONS.md)。

| 阶段 | 状态 | 落地要点 | 备注 |
|---|---|---|---|
| P0 安全底线（S1–S6） | ✅ 已完成 | JWT 登录、bcrypt、CORS 白名单、安全响应头、上传加固、按用户限流、生产配置校验 | 限流为进程内计数，多 worker 下实际阈值≈配置×worker（已记录偏差） |
| P1 数据与部署（D1–D5） | ✅ 已完成 | MySQL + 连接池、Alembic 迁移、gunicorn、Nginx + HTTPS、环境分离 | 证书为自签，公网需真实证书 + certbot 续期 |
| P2 可观测（O1–O5） | ✅ 已完成 | JSON 日志 + 请求 ID、健康/就绪探针、Sentry（待真实 DSN）、备份恢复、Prometheus 指标 | 告警已接 Alertmanager + 企业微信中转（待真实 webhook） |
| P3 工程化（E1–E5） | ✅ 已完成 | CI（4 个 job）、ruff、压测基线、运维手册、数据库巡检 | CI 已在 GitHub Actions 真实跑通；镜像只构建+冒烟，未推镜像仓库（无 registry） |
| 追加加固 | ✅ 已完成 | 依赖漏洞治理（17→1）、测试增至 135 条（覆盖 75%）、生产禁故障注入、CI 校验运维配置 | 见 ACCEPTANCE 第六、七节 |

---

## 目录

- [一、范围与边界](#一范围与边界)
- [二、技术选型](#二技术选型)
- [三、目标架构](#三目标架构)
- [四、阶段一 P0：安全底线](#四阶段一-p0安全底线)
- [五、阶段二 P1：数据与部署](#五阶段二-p1数据与部署)
- [六、阶段三 P2：可观测](#六阶段三-p2可观测)
- [七、阶段四 P3：工程化](#七阶段四-p3工程化)
- [八、MySQL 迁移专项说明](#八mysql-迁移专项说明)
- [九、环境变量总表](#九环境变量总表)
- [十、执行顺序与验收清单](#十执行顺序与验收清单)
- [十一、风险与回滚方案](#十一风险与回滚方案)
- [十二、明确不做的事](#十二明确不做的事)

---

## 一、范围与边界

### 本次改造覆盖

| 层 | 内容 |
|---|---|
| 认证 | JWT 登录 + 密码哈希 + 角色鉴权 |
| 数据 | SQLite → MySQL，引入 Alembic 迁移管理 |
| 部署 | Nginx + HTTPS + gunicorn 多 worker + Docker |
| 安全 | CORS 白名单、上传加固、接口限流、安全响应头 |
| 可观测 | 结构化日志、请求追踪、健康检查、错误上报 |
| 工程 | CI、代码规范、压测、运维手册 |

### 明确不覆盖

- 多租户隔离（当前单公司部署）
- 分布式任务队列（批量分析仍为同步）
- 前端框架重构（继续用原生 JS）
- 向量检索升级（关键词检索保持不变）

---

## 二、技术选型

### 2.1 关于 MySQL 的确认

**结论：可以用 MySQL，且对本项目无实质损失。**

| 对比项 | MySQL 8.0 | PostgreSQL 15 | 本项目影响 |
|---|---|---|---|
| JSON 字段 | 原生 JSON 类型（5.7+） | jsonb + GIN 索引 | **无影响**。本项目 JSON 只整存整取，不做 JSON 内部查询 |
| 并发写入 | InnoDB 行级锁 | MVCC | 无影响。写压力来自 HR 单人操作，远低于锁竞争阈值 |
| 字符集 | 需显式 `utf8mb4` | 默认 UTF-8 | **需注意**，见第八章 |
| 时区处理 | DATETIME 不带时区 | timestamptz 带时区 | **需注意**，见第八章 |
| 运维普及度 | 国内更常见 | 更规范 | MySQL 占优 |

选 MySQL 需要额外处理的只有三件事：字符集、时区、连接池断连。都在第八章给了具体配置。

### 2.2 依赖清单

| 用途 | 库 | 说明 |
|---|---|---|
| JWT 签发校验 | `PyJWT` | 比 `python-jose` 维护更活跃 |
| 密码哈希 | `bcrypt` | 直接用，不经 `passlib`（避免 passlib 与 bcrypt 4.x 的兼容告警） |
| MySQL 驱动 | `pymysql` + `cryptography` | 纯 Python，无需编译，Docker 构建友好 |
| 数据库迁移 | `alembic` | SQLAlchemy 官方配套 |
| 限流 | `slowapi` | 单机内存限流；多实例需换 Redis |
| 生产运行 | `gunicorn` | 配 `UvicornWorker` |
| 结构化日志 | `python-json-logger` | 输出 JSON 日志 |
| 错误上报 | `sentry-sdk[fastapi]` | 可选，有 DSN 才启用 |

> 版本号以实际安装为准，安装后 `pip freeze` 固化。

### 2.3 认证方案细节

| 项 | 决策 |
|---|---|
| Token 类型 | JWT，HS256 |
| 有效期 | Access token 2 小时；不做 refresh token（简化，过期重新登录） |
| 传输方式 | `Authorization: Bearer <token>` |
| 前端存储 | `localStorage`（简单，需接受 XSS 风险；文档内标注升级路径为 httpOnly Cookie + CSRF Token） |
| 密码存储 | bcrypt，cost=12 |
| 密码强度 | 最少 8 位，必须含字母和数字 |
| 兼容策略 | 开发环境保留 `X-User-Id` 头，由 `AUTH_MODE` 环境变量控制；生产强制 JWT |

---

## 三、目标架构

```
                    Internet
                       │
                       ▼
        ┌──────────────────────────────┐
        │  Nginx (443 / TLS)           │
        │  - 静态文件：前端 dist        │
        │  - /api/* 反向代理           │
        │  - 限流 / 安全响应头          │
        └──────────────┬───────────────┘
                       │ 内网
                       ▼
        ┌──────────────────────────────┐
        │  gunicorn (4 × UvicornWorker)│
        │  └── FastAPI 应用             │
        │      - routers（接口）        │
        │      - services（业务）       │
        └──────┬───────────────┬───────┘
               │               │
               ▼               ▼
    ┌──────────────┐   ┌──────────────────┐
    │  MySQL 8.0   │   │  大模型 API       │
    │  utf8mb4     │   │  DeepSeek / 通义  │
    └──────────────┘   └──────────────────┘
               │
               ▼
    ┌──────────────┐
    │  定时备份     │
    │  pg_dump 等价 │
    │  mysqldump   │
    └──────────────┘
```

**关键变化**：前端与后端同源（都由 Nginx 提供），所以 CORS 可以完全关闭，这是最安全的配置。

---

## 四、阶段一 P0：安全底线（✅ 已实施）

### S1. 认证体系改造

**现状问题**：`X-User-Id: 1` 直接查库，任何人改这个头就能冒充 HR，等同于没有认证。

**方案**：

1. 新建 `app/security.py`，封装密码哈希与 JWT：

```python
"""安全工具：密码哈希 + JWT 签发校验"""
import os
from datetime import datetime, timedelta, timezone

import bcrypt
import jwt

JWT_SECRET = os.getenv("JWT_SECRET", "")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_MINUTES = int(os.getenv("JWT_EXPIRE_MINUTES", "120"))
BCRYPT_COST = int(os.getenv("BCRYPT_COST", "12"))


def hash_password(plain: str) -> str:
    """生成密码哈希（bcrypt 自带随机盐）"""
    return bcrypt.hashpw(plain.encode("utf-8"), bcrypt.gensalt(BCRYPT_COST)).decode("utf-8")


def verify_password(plain: str, hashed: str) -> bool:
    """校验密码，哈希格式非法时返回 False 而不是抛异常"""
    try:
        return bcrypt.checkpw(plain.encode("utf-8"), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def create_access_token(user_id: int, role: str) -> str:
    """签发访问令牌"""
    now = datetime.now(timezone.utc)
    payload = {
        "sub": str(user_id),
        "role": role,
        "iat": now,
        "exp": now + timedelta(minutes=JWT_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def decode_access_token(token: str) -> dict:
    """解析令牌，失败抛 jwt 异常由上层统一转 401"""
    return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
```

2. 新建 `app/routers/auth.py`：

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/auth/login` | 用户名 + 密码 → 返回 token 与用户信息 |
| GET | `/api/auth/me` | 用 token 换当前用户信息 |
| POST | `/api/auth/change-password` | 改密码（需旧密码） |

3. 改造 `app/deps.py`：`get_current_user` 优先解析 Bearer token，开发模式回退 `X-User-Id`：

```python
def get_current_user(
    authorization: str | None = Header(None, alias="Authorization"),
    x_user_id: int | None = Header(None, alias="X-User-Id"),
    db: Session = Depends(get_db),
) -> models.User:
    """解析当前用户：生产走 JWT，开发可回退 X-User-Id"""
    user_id = None

    if AUTH_MODE == "jwt":
        if not authorization or not authorization.lower().startswith("bearer "):
            raise HTTPException(401, detail="未提供认证令牌，请先登录")
        token = authorization.split(" ", 1)[1].strip()
        try:
            payload = decode_access_token(token)
            user_id = int(payload["sub"])
        except jwt.ExpiredSignatureError:
            raise HTTPException(401, detail="登录已过期，请重新登录")
        except (jwt.InvalidTokenError, KeyError, ValueError):
            raise HTTPException(401, detail="认证令牌无效")
    else:
        # 开发模式：兼容原有 X-User-Id
        if x_user_id is None:
            raise HTTPException(401, detail="开发模式需要 X-User-Id 头")
        user_id = x_user_id

    user = db.query(models.User).filter(models.User.id == user_id).first()
    if not user:
        raise HTTPException(401, detail="用户不存在或已失效")
    if not user.is_active:
        raise HTTPException(403, detail="账号已被禁用")
    return user
```

4. `app/models.py` 的 `User` 增加字段：

| 字段 | 类型 | 说明 |
|---|---|---|
| `password_hash` | String(255) | bcrypt 哈希 |
| `is_active` | Boolean | 默认 True，禁用账号用 |
| `last_login_at` | DateTime | 最后登录时间 |

5. `app/main.py` 注册 auth 路由。

**前端改动**（`frontend/app.js`）：

- 新增登录页（`login.html` 或在现有页面上叠一个遮罩层）
- 登录成功把 token 存 `localStorage`
- `request()` 统一改为带 `Authorization` 头
- 拦截 401：清除 token 并跳登录页

**验收标准**：

| 检查 | 期望 |
|---|---|
| 不带头访问 `/api/jobs/` | 401 |
| 伪造 `X-User-Id: 1`（生产模式） | 401 |
| 错误密码登录 | 401，提示"用户名或密码错误" |
| 正确登录后访问 | 200 |
| 篡改 token 一个字符 | 401 |
| 过期 token | 401，提示"登录已过期" |
| INTERVIEWER 登录后建职位 | 403 |

---

### S2. 密码与用户管理

**方案**：

1. 新建 `scripts/init_admin.py`：交互式创建管理员，不再手工插库。

```python
"""初始化管理员账号（交互式，密码不回显）"""
import getpass
import sys

from app.database import SessionLocal
from app import models
from app.security import hash_password


def main() -> None:
    username = input("管理员用户名: ").strip()
    if not username:
        print("用户名不能为空")
        sys.exit(1)
    password = getpass.getpass("密码（至少 8 位，含字母和数字）: ")
    # 强度校验：长度 + 字母 + 数字
    ...


if __name__ == "__main__":
    main()
```

2. 密码强度校验抽成 `security.validate_password_strength()`，登录与改密都复用。

3. `migrate.py` 补 `password_hash` 等新列（P1 换成 Alembic 后由迁移脚本接管）。

**验收标准**：建号后可正常登录；弱密码被拒绝；数据库里看不到明文密码。

---

### S3. CORS 与安全响应头

**现状问题**：`allow_origins=["*"]` 意味着任何网站都能调你的接口。

**方案**：

1. CORS 改为环境变量驱动：

```python
# CORS_ALLOW_ORIGINS 形如 https://hr.example.com,https://admin.example.com
_origins = [o.strip() for o in os.getenv("CORS_ALLOW_ORIGINS", "").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins if _origins else ["http://127.0.0.1:5500"],  # 默认仅本地开发
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Authorization", "Content-Type"],
)
```

2. 新增安全响应头中间件：

| 响应头 | 值 | 作用 |
|---|---|---|
| `X-Content-Type-Options` | `nosniff` | 禁止浏览器猜 MIME |
| `X-Frame-Options` | `DENY` | 禁止被 iframe 嵌套（防点击劫持） |
| `Referrer-Policy` | `no-referrer` | 不外泄来源地址 |
| `Strict-Transport-Security` | `max-age=31536000` | 强制 HTTPS（仅 HTTPS 环境加） |
| `Content-Security-Policy` | 基础策略 | 限制脚本来源 |

> 注：前端同源部署后，CORS 实际不生效（同源请求不走 CORS），这套白名单是为"前后端分离部署"场景兜底。

**验收标准**：用 `curl -I` 能看到全部安全头；从非白名单域发起的预检请求被拒。

---

### S4. 上传接口加固

**现状问题**：只有前端 `accept` 和 10MB 提示，服务端无强制；`UploadFile` 会把整个文件读进内存。

**方案**：

1. **流式读取 + 累计大小限制**，防止超大文件撑爆内存：

```python
MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_MB", "10")) * 1024 * 1024


async def read_limited(file: UploadFile, limit: int) -> bytes:
    """分块读取，累计超过上限立刻中止"""
    chunks, total = [], 0
    while True:
        chunk = await file.read(1024 * 256)
        if not chunk:
            break
        total += len(chunk)
        if total > limit:
            raise HTTPException(413, detail=f"文件超过 {limit // 1024 // 1024}MB 限制")
        chunks.append(chunk)
    return b"".join(chunks)
```

2. **文件头魔数校验**，防改扩展名绕过：

| 格式 | 魔数（十六进制） |
|---|---|
| PDF | `25 50 44 46`（`%PDF`） |
| PNG | `89 50 4E 47` |
| JPEG | `FF D8 FF` |
| DOCX | `50 4B 03 04`（ZIP） |

3. **扩展名 + 魔数双校验**：扩展名在白名单内 **且** 魔数匹配才处理。

4. **文件名消毒**：仅用于日志记录，去掉路径分隔符与控制字符（当前不落盘，风险低但仍做）。

5. **OCR 超时保护**：图片解析放 `asyncio.to_thread` 并加超时，防止单张图拖死 worker。

**验收标准**：

| 用例 | 期望 |
|---|---|
| 上传 20MB PDF | 413 |
| 把 `.exe` 改名 `.pdf` | 400，提示格式不支持 |
| 上传正常 PDF | 200 |
| 上传空文件 | 400 |
| 上传损坏 PDF | 200 + `status: failed`（不 500） |

---

### S5. AI 接口限流

**为什么必须做**：AI 调用按 token 计费，一个循环脚本能在几分钟内烧掉大量额度。

**方案**：

1. 用 `slowapi` 做单机内存限流：

| 接口 | 限制 |
|---|---|
| `POST /api/screening/analyze` | 每用户 10 次/分钟 |
| `POST /api/candidates/{id}/extract` | 每用户 10 次/分钟 |
| `POST /api/candidates/parse-resume` | 每用户 20 次/分钟 |
| `POST /api/auth/login` | 每 IP 5 次/分钟（防爆破） |
| 其他读接口 | 每用户 120 次/分钟 |

2. 被限流返回 429 + `Retry-After` 头。

3. **多 worker 注意**：`slowapi` 默认内存存储，4 个 worker 各自计数，实际限额是配置值的 4 倍。

   两种处理：
   - 保守做法：配置值按 1/worker 数设定（简单，接受误差）
   - 严谨做法：接 Redis 做共享计数（`storage_uri=redis://...`）

   本方案默认走保守做法，文档中标注升级路径。

**验收标准**：连续快速调用 analyze 超过 10 次，第 11 次返回 429 且带 `Retry-After`；等待 1 分钟后恢复。

---

### S6. 密钥与配置管理

**方案**：

1. 新建 `.env.example`（脱敏模板，纳入版本管理）：

```ini
# ============ 运行环境 ============
APP_ENV=production          # development | production
AUTH_MODE=jwt               # jwt | header

# ============ 安全 ============
# 生成方式：python -c "import secrets; print(secrets.token_urlsafe(48))"
JWT_SECRET=请替换为随机字符串
JWT_EXPIRE_MINUTES=120
BCRYPT_COST=12

# ============ 数据库（MySQL）============
DATABASE_URL=mysql+pymysql://app_user:请替换@mysql:3306/recruitment?charset=utf8mb4

# ============ 大模型 ============
LLM_API_URL=https://api.deepseek.com/v1/chat/completions
LLM_API_KEY=请替换为真实密钥
MODEL_NAME=deepseek-chat
USE_MOCK_AI=false
MOCK_AI_FAILURE=false

# ============ 上传 ============
MAX_UPLOAD_MB=10

# ============ CORS ============
CORS_ALLOW_ORIGINS=https://hr.example.com
```

2. 启动时校验必需变量，缺失直接退出（fail fast，避免带病运行）：

```python
REQUIRED_ENV = ["JWT_SECRET", "DATABASE_URL"]
if os.getenv("APP_ENV") == "production":
    missing = [k for k in REQUIRED_ENV if not os.getenv(k)]
    if missing:
        raise RuntimeError(f"缺少必需环境变量：{', '.join(missing)}")
```

3. 生产环境强制关闭 `/docs`、`/redoc`、`openapi.json`：

```python
if os.getenv("APP_ENV") == "production":
    app = FastAPI(title="招聘智能筛选API", version="1.0", docs_url=None, redoc_url=None, openapi_url=None)
```

4. 复核 `.gitignore`：`.env`、`*.db`、`data/` 已忽略；确认 `git log` 中没有历史密钥泄露（若有，需轮换密钥）。

**验收标准**：删掉 `JWT_SECRET` 启动 → 进程报错退出并提示缺什么；生产模式下访问 `/docs` → 404。

---

## 五、阶段二 P1：数据与部署（✅ 已实施）

### D1. 数据库换 MySQL

**改动**：

1. `app/database.py` 增加 MySQL 连接池参数：

```python
engine = create_engine(
    SQLALCHEMY_DATABASE_URL,
    pool_pre_ping=True,      # 取连接前先探活，避免 MySQL 8 小时断连报错
    pool_recycle=3600,       # 每小时回收连接
    pool_size=10,
    max_overflow=20,
    echo=False,
)
```

> 注意：SQLite 不支持这些参数，需按 URL 前缀分支处理，本地开发继续用 SQLite。

2. `requirements.txt` 加 `pymysql`、`cryptography`。

3. `docker-compose.yml` 增加 MySQL 服务与健康检查、初始化脚本（建库 + 建用户 + 授权）。

**数据搬迁**：当前 `recruitment.db` 里是演示数据，建议**不搬迁**，直接在新库重建 + 跑种子脚本。若要搬迁，写一次性导出脚本（读 SQLite → 写 MySQL），并注意 JSON 字段与时间字段格式。

**验收标准**：应用连 MySQL 启动成功；6 张表结构与 SQLite 版一致；中文与 JSON 字段读写正常。

---

### D2. 引入 Alembic

**方案**：

```powershell
cd backend
.\venv\Scripts\alembic.exe init alembic
```

配置 `alembic/env.py`：

- `sqlalchemy.url` 从 `DATABASE_URL` 环境变量读，不写死在文件里
- `target_metadata = Base.metadata`，让 autogenerate 能感知模型变化
- 连接串里的 `%` 需转义（`config.set_main_option` 用 `url.replace("%", "%%")`）

生成初始迁移：

```powershell
.\venv\Scripts\alembic.exe revision --autogenerate -m "init_schema"
.\venv\Scripts\alembic.exe upgrade head
```

把现有 `migrate.py` 里"给老 users 表补 role 列"这类逻辑，改写成正式迁移脚本（`op.add_column`），保留幂等判断。

**验收标准**：空库执行 `upgrade head` 能建出全部表；重复执行不报错；`downgrade base` 能干净回滚。

---

### D3. 生产运行方式

**现状问题**：`uvicorn` 单进程，一个慢请求（如 OCR）会阻塞其他请求。

**方案**：

1. 新增 `gunicorn_conf.py`：

```python
"""gunicorn 生产配置"""
import multiprocessing
import os

bind = f"0.0.0.0:{os.getenv('PORT', '8000')}"
# 公式：2 × CPU 核数 + 1，容器内需按 limit 调整
workers = int(os.getenv("WEB_CONCURRENCY", "4"))
worker_class = "uvicorn.workers.UvicornWorker"
timeout = 120          # OCR + 大模型调用需要较长超时
graceful_timeout = 30
keepalive = 5
accesslog = "-"
errorlog = "-"
loglevel = "info"
```

2. `Dockerfile` 改造：

- 多阶段构建（builder 装依赖，runtime 只带产物）
- 非 root 用户运行（`useradd app && USER app`）
- 启动命令换 gunicorn
- 保留 `HEALTHCHECK`

3. **worker 数与 OCR 的关系**：OCR 是 CPU 密集操作，4 个 worker 同时跑 OCR 会把 CPU 打满。建议把 OCR 并发数用信号量限制为 `max(1, CPU核数//2)`。

**验收标准**：`docker compose up` 后 `docker stats` 看到 4 个 worker 进程；并发 10 个请求时无明显排队。

---

### D4. Nginx + HTTPS + 前端托管

**方案**：

1. 新增 `nginx/nginx.conf`：

```nginx
server {
    listen 80;
    server_name hr.example.com;
    # 强制跳转 HTTPS
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl http2;
    server_name hr.example.com;

    ssl_certificate     /etc/nginx/certs/fullchain.pem;
    ssl_certificate_key /etc/nginx/certs/privkey.pem;
    ssl_protocols       TLSv1.2 TLSv1.3;

    # 前端静态文件
    root /usr/share/nginx/html;
    index index.html;

    # 上传大小上限（与后端 MAX_UPLOAD_MB 保持一致）
    client_max_body_size 12m;

    location /api/ {
        proxy_pass http://api:8000;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_read_timeout 120s;
    }

    # SPA 路由回退
    location / {
        try_files $uri $uri/ /index.html;
    }
}
```

2. `docker-compose.yml` 增加 `nginx` 服务，挂载 `frontend/` 为静态目录，只暴露 443。

3. **前端与后端同源后**，`app.js` 里的 API 地址改为相对路径 `/api/...`，不再写 `127.0.0.1:8000`。

4. 证书两种方式：
   - 内网/测试：自签证书
   - 公网：Let's Encrypt（certbot 或 acme.sh 自动续期）

**验收标准**：`http://` 自动跳 `https://`；`https://域名/` 打开前端；`https://域名/api/jobs/` 正常返回；浏览器锁标为安全。

---

### D5. 环境分离

**方案**：

| 环境 | `APP_ENV` | 数据库 | Mock | `/docs` | CORS |
|---|---|---|---|---|---|
| 开发 | `development` | SQLite | 可开 | 开 | `*` 或本地 |
| 预发 | `staging` | MySQL（预发库） | 可开 | 开 | 白名单 |
| 生产 | `production` | MySQL（生产库） | **强制关** | **关** | 白名单 |

实现要点：

1. 生产环境**代码层面禁止** `USE_MOCK_AI=true` 生效（读到就报错退出），防止误开 Mock 却当成真实结果。
2. 三套 `.env` 文件：`.env.dev` / `.env.staging` / `.env.prod`，通过 compose 的 `env_file` 切换。
3. 数据库名称与账号隔离，预发环境不允许连生产库。
4. 前端增加环境标识（如页面角落显示 `STAGING` 水印），防止在预发环境误操作。

**验收标准**：生产配置下 `USE_MOCK_AI=true` 启动直接失败；预发环境页面有明显标识。

---

## 六、阶段三 P2：可观测（✅ 已实施）

### O1. 结构化日志 + 请求 ID

- 用 `python-json-logger` 输出 JSON，字段固定：`timestamp / level / request_id / user_id / path / method / status / duration_ms`
- 中间件为每请求生成 `request_id`（`uuid4` 短格式），写入 `contextvars`，日志自动携带
- 响应头回传 `X-Request-Id`，用户报障时可凭此定位
- 敏感字段（手机号/邮箱/简历正文）严禁进日志

### O2. 健康检查分离

| 路径 | 检查内容 | 用途 |
|---|---|---|
| `/health` | 进程存活 | 容器存活探针 |
| `/ready` | 数据库可连 + 必需的配置存在 | 流量接入探针 |

区别在于：数据库挂了，进程还活着，`/health` 应返回 200（不重启容器），`/ready` 应返回 503（摘掉流量）。

### O3. 错误上报

- 接入 `sentry-sdk[fastapi]`，仅在生产环境且配置 `SENTRY_DSN` 时启用
- `traces_sample_rate` 设 0.1，避免性能开销
- 上报前过滤简历正文与手机号，防止把候选人隐私发到第三方

### O4. 备份与恢复

- MySQL 定时 `mysqldump --single-transaction`，每日全量，保留 7 天
- 备份文件加密后存到独立位置（不同磁盘或对象存储）
- **必须演练恢复**：至少完整走一次"删库 → 用备份恢复 → 校验数据量"，否则备份等于没有

### O5. 指标监控（已实施）

- `/metrics` 暴露 Prometheus 指标：请求数、延迟分位、AI 失败率、AI 平均耗时
- AI 失败率是核心业务指标，建议设阈值告警（如 10 分钟内失败率 > 20%）

---

## 七、阶段四 P3：工程化（✅ 已实施）

| 编号 | 内容 |
|---|---|
| E1 | CI：push 触发 ruff 检查 + pytest + 构建镜像并推仓库；镜像按 commit sha 打 tag，便于回滚
**落地情况**：已实现 ruff / pytest / 运维配置校验 / 镜像构建+冒烟 4 个 job 并真实跑通；
镜像仅构建校验，**未推送到镜像仓库**（项目暂无 registry），回滚仍用 git 切提交 |
| E2 | 代码规范：引入 `ruff`（lint + format），统一行宽/导入顺序；提交前 hooks 检查 |
| E3 | 压测：用 `locust` 或 `ab` 测两类接口——列表读接口（高 QPS）与 AI 分析（长耗时），得出单 worker 承载基线，反推扩容策略 |
| E4 | 运维手册：部署步骤、回滚步骤、常见故障处理、日志查询位置、密钥轮换流程 |
| E5 | 数据库定期巡检：慢查询日志、索引使用情况、表大小增长趋势 |

---

## 八、MySQL 迁移专项说明

这一章是 MySQL 特有的坑，必须逐条处理。

### 8.1 字符集：必须 utf8mb4

MySQL 的 `utf8` 是**残废的 3 字节编码**，存不了 emoji，部分生僻中文也会出问题。简历里出现 emoji 是很常见的。

```sql
CREATE DATABASE recruitment
  DEFAULT CHARACTER SET utf8mb4
  DEFAULT COLLATE utf8mb4_unicode_ci;
```

连接串必须带 `charset=utf8mb4`：

```
mysql+pymysql://user:pass@host:3306/recruitment?charset=utf8mb4
```

校验方式：

```sql
SHOW VARIABLES LIKE 'character_set_database';   -- 应为 utf8mb4
SHOW CREATE TABLE candidates;                    -- 每列应为 utf8mb4
```

### 8.2 时区：统一存 UTC

MySQL 的 `DATETIME` **不存时区**，`TIMESTAMP` 会做时区转换（受服务器 `time_zone` 影响），行为容易混乱。

本项目处理原则：

1. 连接串显式指定时区：`?charset=utf8mb4` 之外，初始化会话 `SET time_zone='+00:00'`
2. 应用层统一用 UTC 生成时间（`datetime.now(timezone.utc)`）
3. 展示层（前端）再转北京时间
4. 容器与 MySQL 都设 `TZ=UTC`

> 现状 `models.py` 用的是 `server_default=func.now()`，MySQL 下生成 `CURRENT_TIMESTAMP`，随服务器时区走。改造时建议统一改为应用层写入 UTC 时间，或在 MySQL 配置 `default-time-zone='+00:00'`。

### 8.3 索引长度与表名大小写

| 坑 | 说明 | 处理 |
|---|---|---|
| 索引长度上限 | InnoDB 单列索引 3072 字节，`utf8mb4` 下 `VARCHAR(200)` = 800 字节，安全 | 现有字段无需调整 |
| 表名大小写 | Linux 下 MySQL 默认区分大小写（`lower_case_table_names=0`） | 表名统一小写（现有已全部小写，无需改） |
| TEXT 不能有默认值 | `resume_text` 是 Text 类型 | 现有代码未设默认值，无需改 |

### 8.4 JSON 字段

`matched` / `unmatched` / `insufficient` / `requirements` / `before_value` 等 JSON 列：

- MySQL 5.7+ 原生支持 `JSON` 类型，SQLAlchemy 的 `JSON` 会自动映射
- **注意**：MySQL 的 JSON 列**不能有默认值**。现有代码 `default=list` 是 SQLAlchemy 层默认（Python 侧），不是数据库默认，所以不冲突
- JSON 列存中文时依赖连接字符集，必须 `utf8mb4`
- 如果以后要做"按 JSON 内部字段查询"，MySQL 需要建生成列 + 索引，比 PG 麻烦；当前不做这类查询，无影响

### 8.5 连接池断连

MySQL 默认 `wait_timeout` 是 8 小时，空闲连接会被服务端断开，下次使用时抛 `MySQL server has gone away`。

处理：

```python
engine = create_engine(
    url,
    pool_pre_ping=True,   # 取连接前探活（关键）
    pool_recycle=3600,    # 1 小时强制回收，小于 wait_timeout
)
```

### 8.6 迁移前后校验清单

| 检查项 | 方法 |
|---|---|
| 字符集 | `SHOW VARIABLES LIKE 'character_set_database'` = utf8mb4 |
| 表数量 | 6 张表齐全 |
| 行数 | 各表与源库对比一致（若搬迁数据） |
| 中文 | 插入含中文与 emoji 的记录，读回不乱码 |
| JSON | 写入嵌套 JSON，读回结构完整 |
| 时间 | 写入后与 UTC 当前时间偏差 < 5 秒 |

---

## 九、环境变量总表

| 变量 | 必填 | 默认 | 说明 |
|---|---|---|---|
| `APP_ENV` | 是 | `development` | `development` / `staging` / `production` |
| `AUTH_MODE` | 是 | `jwt` | `jwt` / `header`（header 仅开发用） |
| `JWT_SECRET` | 生产必填 | 无 | 随机 48 字节以上 |
| `JWT_EXPIRE_MINUTES` | 否 | `120` | token 有效期 |
| `BCRYPT_COST` | 否 | `12` | 哈希强度，越高越慢 |
| `DATABASE_URL` | 生产必填 | 本地 SQLite | MySQL 连接串 |
| `CORS_ALLOW_ORIGINS` | 生产必填 | 本地地址 | 逗号分隔白名单 |
| `LLM_API_URL` | 是 | DeepSeek 地址 | 兼容 OpenAI 协议即可 |
| `LLM_API_KEY` | 是 | 无 | 大模型密钥 |
| `MODEL_NAME` | 是 | `deepseek-chat` | 必须是支持 JSON 输出的模型 |
| `USE_MOCK_AI` | 否 | `false` | 生产强制 false |
| `MOCK_AI_FAILURE` | 否 | `false` | 故障注入，仅测试 |
| `MAX_UPLOAD_MB` | 否 | `10` | 上传大小上限 |
| `WEB_CONCURRENCY` | 否 | `4` | gunicorn worker 数 |
| `SENTRY_DSN` | 否 | 空 | 有值才启用错误上报 |
| `LOG_LEVEL` | 否 | `info` | 日志级别 |

---

## 十、执行顺序与验收清单

### 执行顺序

```
阶段一 P0（S1 → S2 → S3 → S4 → S5 → S6）
    ↓ 验收：安全基线达标
阶段二 P1（D1 → D2 → D3 → D4 → D5）
    ↓ 验收：docker compose up 全链路可用
阶段三 P2（O1 → O2 → O3 → O4）
    ↓ 验收：能定位问题、能收告警、能恢复数据
阶段四 P3（E1 → E2 → E3 → E4）
```

每阶段内部按编号顺序做，因为 S2 依赖 S1 的 `security.py`，D2 依赖 D1 的 MySQL 连接，D4 依赖 D3 的容器化。

### 上线前总验收清单

| 类别 | 检查项 | 通过标准 |
|---|---|---|
| 认证 | 无 token 访问 | 401 |
| 认证 | 伪造 X-User-Id（生产） | 401 |
| 认证 | 过期 token | 401 |
| 权限 | INTERVIEWER 写操作 | 403 |
| 安全 | `/docs` 生产环境 | 404 |
| 安全 | 安全响应头 | 5 个头齐全 |
| 安全 | 20MB 上传 | 413 |
| 安全 | 伪装扩展名 | 400 |
| 限流 | 快速连打 analyze | 第 11 次 429 |
| 数据 | 中文与 emoji 存储 | 无乱码 |
| 数据 | 时间戳 | 与 UTC 偏差 < 5 秒 |
| 部署 | HTTP 访问 | 301 跳 HTTPS |
| 部署 | 容器内进程 | 非 root |
| 部署 | worker 数 | 与配置一致 |
| 可观测 | 日志格式 | JSON，含 request_id |
| 可观测 | `/health` | 200 |
| 可观测 | 数据库断开时 `/ready` | 503 |
| 恢复 | 备份恢复演练 | 数据完整 |
| 回归 | Pytest | 全绿 |
| 回归 | 权限矩阵脚本 | 15/15 |
| 回归 | 隐私兜底脚本 | 23/23 |

---

## 十一、风险与回滚方案

### 主要风险

| 风险 | 影响 | 缓解 |
|---|---|---|
| JWT 密钥泄露 | 可伪造任意用户 | 密钥仅存环境变量；泄露即轮换（旧 token 全部失效） |
| 前端 token 存 localStorage | XSS 可窃取 | 严格 CSP；后续升级 httpOnly Cookie + CSRF |
| MySQL 数据搬迁丢数据 | 业务数据丢失 | 建议不搬迁演示数据；正式数据必须先备份 + 校验行数 |
| 限流误伤正常用户 | 体验下降 | 限额按实际使用量设定；429 返回明确提示与重试时间 |
| 多 worker 下限流不准 | 实际限额放大 | 保守设置；后续接 Redis |
| gunicorn timeout 过短 | OCR/大模型被中断 | timeout 设 120s；OCR 单独限并发 |
| 时区错乱 | 时间显示偏差 8 小时 | 全链路 UTC + 展示层转换 |

### 回滚策略

| 层 | 方式 |
|---|---|
| 应用 | 镜像按 commit sha 打 tag，回滚即 `docker compose` 切回上一个 tag |
| 数据库 | Alembic `downgrade -1`；结构变更前必须 `mysqldump` 全量备份 |
| 配置 | 保留上一版 `.env.prod` 副本，回滚时替换 |
| 前端 | 静态文件按版本目录存放，Nginx 软链切换 |

**原则**：每次只回滚一层，先定位是哪一层的问题，不要整体回退。

---

## 十二、明确不做的事

为避免范围蔓延，以下内容本次不做：

| 不做 | 原因 |
|---|---|
| 微服务拆分 | 单体足够，拆了只增加运维成本 |
| Kubernetes | 单机 Docker Compose 够用，K8s 是过度设计 |
| 消息队列 | 当前分析是同步的，引入 MQ 需要改前端交互，收益不匹配 |
| 前端框架重构 | B 端内部系统，原生 JS 维护成本更低 |
| 向量检索升级 | 关键词检索已满足当前知识库规模（3 条标准） |
| 多租户 | 当前是单公司部署 |
| OAuth2 第三方登录 | 无需求 |

---

## 附：与当前代码的改动文件对照

| 阶段 | 新建 | 修改 |
|---|---|---|
| P0-S1 | `app/security.py`、`app/routers/auth.py` | `deps.py`、`models.py`、`schemas.py`、`main.py`、`frontend/app.js`、`frontend/index.html` |
| P0-S2 | `scripts/init_admin.py` | `models.py`、`migrate.py` |
| P0-S3 | `app/middleware.py` | `main.py` |
| P0-S4 | 无 | `routers/candidates.py`、`services/resume_parser.py` |
| P0-S5 | `app/rate_limit.py` | `main.py`、`routers/screening.py`、`requirements.txt` |
| P0-S6 | `.env.example` | `main.py`、`database.py`、`.gitignore` |
| P1-D1 | `docker/mysql/init.sql` | `database.py`、`requirements.txt`、`docker-compose.yml` |
| P1-D2 | `alembic/`、`alembic.ini` | `migrate.py`（废弃或改为调用 alembic） |
| P1-D3 | `gunicorn_conf.py` | `Dockerfile` |
| P1-D4 | `nginx/nginx.conf` | `docker-compose.yml`、`frontend/app.js`（改相对路径） |
| P1-D5 | `.env.dev` / `.env.staging` / `.env.prod` | `main.py` |
| P2 | `app/logging_conf.py`、`app/health.py` | `main.py` |

---

**方案结束。按阶段执行时，每个子任务完成后会单独给出改动说明和验收结果。**