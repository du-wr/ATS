# 上线前验收记录

- 验收时间：2026-12-27 20:57 ~ 21:00（Asia/Shanghai）
- 验收环境：本机 Docker Compose 生产模式（`APP_ENV=production`、`AUTH_MODE=jwt`）
- 组件：api（gunicorn 3 worker，healthy）／nginx（HTTPS 443）／prometheus（可选，运行中）
- 数据库：宿主 MySQL 8.0.45，库 `recruitment`，应用账号 `recruit_app`

## 一、验收结果

| # | 检查项 | 期望 | 实测 | 结论 |
|---|---|---|---|---|
| 1 | 无 token 访问 `/api/jobs/` | 401 | 401 | 通过 |
| 2 | 生产环境伪造 `X-User-Id: 1` | 401 | 401 | 通过 |
| 3 | HR token 访问 `/api/jobs/` | 200 | 200 | 通过 |
| 4 | 篡改 token 一个字符 | 401 | 401 | 通过 |
| 5 | INTERVIEWER 建职位 | 403 | 403 | 通过 |
| 6 | HR 建职位 | 200/201 | 200 | 通过（数据已清理） |
| 7 | 生产环境 `/docs`、`/openapi.json`、`/redoc` | 404 | api 直连 404；验收当时经 Nginx 是 SPA 回退，**已修复**（偏差 1），现经 Nginx 同为 404 | 通过（见偏差 1） |
| 8 | 安全响应头 | 4 项齐全 | `X-Content-Type-Options`、`X-Frame-Options`、`Referrer-Policy`、HSTS 均在 | 通过 |
| 9 | 上传 20MB PDF | 413 | 413 | 通过 |
| 10 | 伪装扩展名（`.pdf` 实为 `MZ`） | 400 | 400 | 通过 |
| 11 | 上传正常 PDF | 200 | 200 | 通过 |
| 12 | 连打 `/api/screening/analyze` 触发限流 | 出现 429 且带 `Retry-After` | 40 次中 400=12、429=28 | 通过（见偏差 2） |
| 13 | `/health`、`/ready`、`/metrics` | 200 / 200 / 200 | 200 / 200 / 200，116 条 `f2_*` 序列 | 通过 |
| 14 | 访问日志格式 | 单行 JSON，含 `request_id` | 符合，字段 request_id/method/path/user_id/status/duration_ms | 通过 |
| 15 | 定时备份任务 | `Last Result: 0` | 0（20:04:29） | 通过 |
| 16 | 定时巡检任务 | `Last Result: 0` | 0（20:56:04） | 通过 |
| 17 | 代码规范 `ruff check` | 全绿 | All checks passed | 通过 |
| 18 | 容器以非 root 运行 | UID ≠ 0 | UID 1000 | 通过 |
| 19 | 备份恢复演练 | 行数一致 | 见 P2/O4 记录（6 表一致），本次未重复执行 | 沿用既有结果 |

> 上表是 2026-12-27 首次上线验收的原始记录。之后的加固项（500 响应带 `X-Request-Id`
> 与安全头、生产禁故障注入、CI 运维配置校验、依赖漏洞治理、测试增至 135 条）
> 分别记在第二至七节，不在上表内。

## 二、偏差说明（均为可接受项，但需知晓）

### 偏差 1：外部访问 `/docs` 返回 200

- 实际返回的是前端 `index.html`（`<!DOCTYPE html>`），不是 FastAPI 文档；
- 容器内直连 `http://127.0.0.1:8000/docs` 确认 **404**，说明 `APP_ENV=production` 的关闭策略生效；
- 原因：Nginx 的 SPA 回退 `try_files $uri $uri/ /index.html` 把未命中的路径交给前端；
- 如需连前端回退也排除，可在 Nginx 增加对 `/docs`、`/openapi.json`、`/redoc` 的 404 规则（非必需，接口文档本身未暴露）。
- **2026-12-27 已按此建议修复**：`nginx/nginx.conf` 增加 `location = /docs`、`/redoc`、`/openapi.json` 与 `^~ /docs/` 显式返回 404。
  实测 `/docs`、`/docs/oauth2-redirect`、`/redoc`、`/openapi.json` 均为 404 且安全响应头保留；
  `/`、`/health`、`/api/jobs/` 行为不变（200 / 200 / 401）。

### 偏差 2：限流实际触发点约为配置值 × worker 数

- 配置 `RATE_LIMIT_ANALYZE=10`（次/分钟/用户），实测前 12 次返回业务 400（幂等冲突），第 13 次起开始 429，40 次中 28 次被限；
- 原因：限流是**单进程内存计数**，3 个 worker 各自计数，实际阈值约为 30 次/分钟；
- 影响：限额比配置宽松，但不会失效；如需精确限额，应接 Redis 共享计数（已在 `app/rate_limit.py` 注释中标注升级路径）。

### 偏差 3：定时任务日志中的中文标签乱码

- `backend/logs/db_health_check.log` 里 mysql 输出的中文显示为 `????`；
- 原因：Windows 计划任务无控制台，PowerShell 按系统代码页解码 mysql 客户端输出；
- 影响：数字、表名、指标值均正常，仅中文标签不可读；交互式执行脚本时中文完整；
- 处置：需要夜间日志可读时，可在任务动作中显式设置控制台代码页，或改为把巡检结果写入 JSON/CSV。
- **2026-12-27 已修复**：根因不只是代码页，计划任务的 `*>>` 还会把日志写成 UTF-16。
  现改为：子进程（mysql / python）输出先落临时文件、再按 UTF-8 读回，
  由脚本自身以 UTF-8（无 BOM）追加写 `backend\logs\db_health_check.log`，
  任务动作去掉 `*>>`，Python 侧加 `PYTHONIOENCODING=utf-8`。
  实测清空日志后由计划任务重跑：日志为 UTF-8、`1) 实例概况` 等中文完整、
  任务结果 0（日志里剩余的 `?` 来自 MySQL 自身的 DIGEST_TEXT 脱敏标记，不是乱码）。

## 三、遗留项

| 项 | 说明 |
|---|---|
| E1 CI | **已在远端真实跑通**（2026-12-28，GitHub Actions 首次运行）：ruff 0.2 分钟、pytest 0.7 分钟、镜像构建 4.1 分钟；后续新增「运维配置校验」job，现为 **4 个 job**（lint / test / ops-config / build）。仓库 https://github.com/du-wr/ATS ，流水线见 `.github/workflows/ci.yml`，未配置任何 Secret |
| 告警通知 | 已接入 Alertmanager + 企业微信中转，用本机模拟企业微信端点实测通过（触发/恢复两种消息都收到）；**真实群机器人 webhook 未提供**，填入根 `.env` 的 `WECOM_WEBHOOK_URL` 并重建 alert-relay 即生效（步骤见 `OPERATIONS.md` 5.5） |
| Sentry | 已加入 `sentry-sdk==2.20.0` 并用模拟 DSN 实测：事件真实送达、手机号/邮箱被掩码；**真实 DSN 未提供**，填入 `backend\.env` 后重建 api 即生效（步骤见 `OPERATIONS.md` 5.6） |
| 慢查询阈值持久化 | 已运行时调至 1s，重启后回退 10s；持久化需改 `my.ini` 并重启 MySQL（需管理员权限） |

---

## 四、告警通知与 Sentry 补充验收

- 验收时间：2026-12-27 21:32 ~ 21:45（Asia/Shanghai）
- 验收方式：企业微信与 Sentry 都用**本机模拟端点**（容器内的 HTTP 接收端）替代，
  真实凭证尚未提供；模拟端点只用于证明代码与配置正确，不代表已对真实服务验证

| # | 验收项 | 期望 | 实际 | 结论 |
|---|---|---|---|---|
| 20 | Prometheus 连上 Alertmanager | `activeAlertmanagers` 含 alertmanager:9093 | `{"url":"http://alertmanager:9093/api/v2/alerts"}`，dropped 为空 | 通过 |
| 21 | 真实规则触发后进入 Alertmanager | 告警出现在 AM 且带 generatorURL | 临时自检规则（`vector(1)`）触发后 AM 收到，`generatorURL` 指向 Prometheus；验证后规则已删除 | 通过 |
| 22 | 企业微信群消息格式 | `msgtype=markdown`，含告警名/级别/摘要/时间 | 收到 `{"msgtype": "markdown", "markdown": {"content": "..."}}`，中文与 emoji 正常 | 通过 |
| 23 | 恢复通知 | 标题「✅ 告警已恢复」并带恢复时间 | 收到；恢复时间格式化为 `2026-12-27 13:38:01 UTC`（纳秒时间戳已兼容） | 通过 |
| 24 | Alertmanager 配置热加载 | `POST /-/reload` 与 SIGHUP 均生效 | 两者均返回 200 / 进程不重启，日志各出现一次 "Loading configuration file" | 通过 |
| 25 | Sentry 上报链路 | 事件送达且脱敏 | 事件送达模拟端点；`13812341234`→`138****1234`，`zhangsan@example.com`→`z***@example.com` | 通过（模拟 DSN） |
| 26 | Sentry 未配置时的行为 | 不启用、日志说明原因、不影响接口 | 日志 `Sentry 未启用：未配置 SENTRY_DSN`，`/health` 200 | 通过 |
| 27 | 改动后回归 | api healthy、`/health` 200、ruff 全绿 | 均符合（`docker compose ps` healthy；`ruff check` All checks passed） | 通过 |

**偏差与待办**

- 企业微信 webhook、Sentry DSN 均为模拟端点，**填入真实值后需各复测一次**（步骤见
  `OPERATIONS.md` 5.5 / 5.6），当前不能声称「已在真实企业微信/Sentry 上验证」；
- 未配置真实 webhook 时，告警只写 `f2-mvp-alert-relay` 日志、不外发。
  这是刻意设计：返回 4xx 会让 Alertmanager 反复重试刷屏；
- 恢复消息有固有延迟：实测告警结束到群里收到约 37 秒 ~ 2 分钟，
  理论上限是 `group_interval`（5 分钟），属 Alertmanager 分组机制的正常表现。

---

## 五、单元测试补充（2026-12-28）

上线时只有 10 条用例（仅覆盖 API 权限与 JWT 认证），本次补齐关键模块的单测，
用例数 10 → **116**，`pytest tests -q` 与 `ruff check app tests` 均通过，CI 每次推送都会跑。

| 测试文件 | 用例数 | 覆盖内容 |
|---|---|---|
| `test_privacy.py` | 9 | 手机号/邮箱掩码规则、多 PII 混排全掩码、空值兜底、幂等性 |
| `test_upload_guard.py` | 23 | 扩展名归一、文件名清洗、8 类魔数合法头、伪装文件拦截、超限 413、`read_limited` |
| `test_rate_limit.py` | 8 | 滑动窗口计数、超限 429 与 `Retry-After`、按 key/scope 隔离、`reset_all`、按 IP 限流 |
| `test_security.py` | 10 | bcrypt 哈希与随机盐、密码校验、token 往返、换密钥/篡改/过期 token 被拒 |
| `test_extractor.py` | 18 | fenced JSON 解析、坏 JSON 重试与降级、4xx 不重试/5xx 重试、`ResumeProfile` 字段归一化 |
| `test_ai_service.py` | 16 | Mock 结构、知识库匹配分支、`MOCK_AI_FAILURE` 注入、失败/成功指标、Prompt 脱敏 |
| `test_middleware.py` | 10 | `X-Request-Id` 生成与透传、安全响应头、访问日志字段、指标路由模板标签 |
| `test_metrics.py` | 12 | 指标文本格式与命名、计数/直方图递增、`METRICS_ENABLED=false`、multiproc 分支 |
| `test_api.py` / `test_auth.py` | 10 | （原有）权限拦截、AI 降级兜底、登录/鉴权/限流 |

**补测过程中发现、但本次未修复的问题（按规则不动已上线代码，待排期）**

1. **（2026-12-28 已修复）** 原问题：路由抛未捕获异常时由最外层 `ServerErrorMiddleware`
   生成响应，500 响应没有 `X-Request-Id` 也没有安全响应头。
   修复方式：`RequestContextMiddleware` 就地兜住未捕获异常，返回结构化 500
   （响应体带同一个 request_id，堆栈写入 `app.access` 的 ERROR 日志），
   并把 `SecurityHeadersMiddleware` 移到最外层，使该 500 也带上安全头。
   实测：真实应用与运行中的容器内均为 `500 + X-Request-Id + X-Frame-Options: DENY`；
   用例数 116 → 118（新增 2 条，覆盖自动生成与透传 request_id 两种情况）；
2. **（2026-12-28 已修复）** 原问题：`MOCK_AI_FAILURE=true` 的故障注入在调用前抛错，
   不计入 `f2_ai_requests_total{result="failed"}`，导致失败率指标恒为 0，
   `AiFailureRateHigh` 规则无法演练。修复：注入路径先记一次失败指标（耗时记 0，不污染延迟直方图）再抛错；
   容器内实测：注入后 `/metrics` 出现 `f2_ai_requests_total{provider="deepseek",result="failed"} 1.0`，
   演练后重启 api 清空计数；用例数 118 → 119；
3. **（2026-12-28 已修复）** 原问题：`PROMETHEUS_MULTIPROC_DIR` 指向不存在目录时
   `render_metrics()` 抛 `ValueError`，`/metrics` 返回 500。
   深入排查后发现影响更大：prometheus_client 在**第一次创建带标签子指标**时就去开目录里的
   mmap 文件，所以目录不可用时其实是**每一次计数都抛错**（中间件里），所有接口都会 500；
   而且它在 import 时就按环境变量选定多进程实现，import 后再清变量会报 `TypeError`。
   修复：`_prepare_multiproc_dir()` 在 import prometheus_client **之前**执行——
   目录缺失则创建，创建失败则清掉环境变量回退单进程并打一次 WARNING；
   `render_metrics()` 另加运行时兜底（目录被抓走/不可读时也回退，不返回 500）。
   容器内实测：目录缺失 → `200` 且目录被创建；目录无法创建（`/proc/nope/prom`）→ `200`
   且已回退单进程；正常路径仍是多进程模式，`/metrics` 含 `f2_http_requests_total`。
   用例数 119 → 121；
4. **（2026-12-28 已修复）** 原问题：`mask_pii()` 只做 `if not text` 兜底、没有类型判断，
   `mask_pii(123)` 会在 `re.sub` 处抛 `TypeError`，把日志与 Sentry 上报链路打断。
   修复：`isinstance(text, str)` 前置判断，非字符串统一返回空字符串
   （`None`/`0` 等原有行为不变），符合「脱敏是安全兜底，宁可控空也不抛异常」的定位。
   容器内实测：`mask_pii(123)`/`mask_pii(None)` → `''`，正常文本仍正确掩码
   `138****1234` / `z***@example.com`；用例数仍为 121（原断言抛错的用例改为断言返回空串）；
5. **（2026-12-28 已修复）** 原问题：释放上传限额时固定用 `limit // 1024 // 1024` 取 MB，
   限额小于 1MB 会被整除成 0，提示变成「文件超过 0MB 限制」（生产默认 10MB 不受影响）。
   修复：新增 `_format_limit()`，≥1MB 用 MB、≥1KB 用 KB（向上取整）、更小用字节。
   容器内实测：`limit=1024` 超限提示「文件超过 1KB 限制」（413），默认限额仍为「10MB」；
   用例数 121 → 129。

> 以上 5 条补测发现已全部关闭；逐条修复时间、方式与实测数据见本节上文。

---

## 六、补充加固（2026-12-28 第二轮）

### 6.1 生产环境禁止故障注入

`MOCK_AI_FAILURE` 是演练降级链路用的运行时开关，原先只在代码里读取、启动阶段不校验。
风险：生产误开后所有 AI 调用直接失败，界面上只表现为「已降级」，很难被及时发现。

修复：`app/config.py` 的 `validate_required_env()` 增加一条规则——生产环境检测到
`MOCK_AI_FAILURE=true` 直接启动失败，并提示"演练结束后必须改回 false"。

验证：新增 `tests/test_config.py`（6 条：jwt 缺密钥、header 模式、USE_MOCK_AI、
MOCK_AI_FAILURE、生产正常配置、开发环境放行），用例数 129 → 135。
开发环境（`APP_ENV=development`）不受影响，本地演练照常可用。

### 6.2 CI 增加运维配置校验（第 4 个 job）

原先 `promtool`、`amtool`、`nginx -t`、`docker compose config` 只在本地手动跑过，
配置写错要等部署时才发现。新增 `ops-config` job，push / PR 都执行：

| 检查项 | 命令 | 本地实测 |
|---|---|---|
| 告警规则 | `promtool check rules alerts.yml` | `SUCCESS: 4 rules found` |
| Alertmanager | `amtool check-config alertmanager.yml` | 通过（1 receivers） |
| Nginx | `nginx -t`（现场生成自签证书 + `--add-host api:127.0.0.1`） | `test is successful` |
| Compose | `docker compose --profile monitoring config --quiet`（占位环境变量 + 用模板复制 `.env`） | exit 0 |

> Nginx 检查的两个前置条件不能省：`nginx.conf` 在启动期会解析 `api:8000` 域名、
> 并读取证书文件，缺任一都会误报失败，所以用 `--add-host` 与临时自签证书规避。

---

## 七、依赖漏洞扫描与测试覆盖率（2026-12-28）

### 7.1 依赖漏洞扫描（pip-audit 2.10.1）

扫描对象：`backend/requirements.txt`（含全部传递依赖），命令
`python -m pip_audit -r requirements.txt`。

修复前：**17 条漏洞 / 3 个包**

| 包 | 原版本 | 漏洞 | 修复版本 |
|---|---|---|---|
| python-dotenv | 1.0.1 | PYSEC-2026-2270 | 1.2.2 |
| starlette | 0.41.3 | PYSEC-2026-1941/1942/161/2280/2281/248/249 | 1.3.1（最高要求） |
| pillow | 13.0.0 | CVE-2026-137940 | 无（13.0.0 已是最新） |

处置（`starlette` 由 fastapi 约束，必须先抬 fastapi）：

| 包 | 变更 | 说明 |
|---|---|---|
| fastapi | 0.115.6 → **0.160.0** | 0.160.0 仍支持 Python 3.10；更高版本要求 3.11+，本次不动基础镜像 |
| starlette | 0.41.3 → **>=1.3.1**（容器内实为 1.7.0） | 显式写下限，避免回落到有洞的 0.4x |
| python-dotenv | 1.0.1 → 1.2.2 | 直接升级 |

修复后复扫：**1 条** —— pillow 13.0.0 `CVE-2026-137940`（GHSA-rr9w-vmjp-9cg9）。

> 判定为可接受风险，理由：该漏洞是 `ImageMath` 整除/取模遇到 `INT32_MIN / -1`
> 触发硬件异常（拒绝服务），要求应用**主动调用 ImageMath** 并处理特制 TIFF；
> 本项目代码 0 处直接 `import PIL`，pillow 只是 OCR 库 `rapidocr-onnxruntime` 的传递依赖，
> OCR 输入来自本地渲染的 PDF 页面或经过扩展名 + 魔数校验的上传文件。
> pillow 13.0.0 已是最新版本，上游发布修复版本后随 rapidocr 一同升级。

升级后回归（全部实测）：

| 项 | 结果 |
|---|---|
| 单元测试（本地 venv，fastapi 0.160.0 / starlette 1.11.2） | **135 passed** |
| ruff | All checks passed |
| 镜像重建 + 容器内版本 | fastapi `0.160.0` / starlette `1.7.0` |
| 容器状态 | api `Up (healthy)` |
| `/health` `/ready` `/docs` | 200 / 200 / 404（生产关闭文档的规则仍生效） |
| 带 token 调 `/api/jobs/` | 200，中文与 emoji 正常（`MySQL验收职位😀`） |
| Prometheus 目标 | `f2-mvp-api=up`、`prometheus=up` |

### 7.2 测试覆盖率（pytest-cov 7.1.0）

命令：`python -m pytest tests -q --cov=app --cov-report=term-missing`

结果：**总覆盖率 75%**（1344 条语句，未覆盖 334 条），135 条用例全通过。

| 模块 | 覆盖率 | 说明 |
|---|---|---|
| `config.py` / `logging_config.py` / `middleware.py` / `models.py` / `rate_limit.py` / `schemas.py` / `upload_guard.py` | 100% | 核心纯逻辑与安全相关模块已全覆盖 |
| `ai_service.py` | 98% | 仅剩 2 行异常兜底分支 |
| `metrics.py` | 91% | 未覆盖为 multiproc 目录异常的极端分支 |
| `privacy.py` | 87% | 未覆盖为长文本截断的两个分支 |
| `deps.py` / `extractor.py` / `security.py` | 85% / 81% / 78% | 权限分支、JSON 修复分支、token 过期分支 |
| `routers/auth.py` / `screening.py` / `candidates.py` / `jobs.py` | 73% / 67% / 54% / 53% | **主要盲区**：接口级（含数据库）用例尚未补齐 |
| `database.py` | 64% | 连接池与 SQLite/MySQL 分支 |
| `main.py` | 47% | Sentry 初始化、生产文档关闭等启动期分支 |
| `resume_parser.py` | **12%** | PDF/DOCX/OCR 解析几乎未覆盖，需要样例文件才能测 |

结论与下一步（按性价比排序）：

1. 补「接口级测试」：用临时 SQLite + `TestClient` 覆盖 routers 的鉴权、权限、分页、
   幂等与筛选主流程，可把 routers 从 50~70% 拉到 85%+；
2. 补 `resume_parser`：仓库已有 51 份样例简历，可对 PDF/DOCX/TXT 三类各测一份，
   注意 OCR 用例慢且依赖模型文件，建议标记为 slow 并在 CI 中单独 job 跑；
3. `main.py` 的 Sentry 分支可用 `monkeypatch` 注入假 DSN 覆盖（不联网也能测到初始化路径）。

> 本次只做「量化」，未改业务代码；覆盖率数据是后续补测的靶子，不代表质量评分。