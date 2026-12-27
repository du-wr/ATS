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
| 7 | 生产环境 `/docs`、`/openapi.json`、`/redoc` | 404 | api 直连均 404；经 Nginx 返回前端 index.html（SPA 回退） | 通过（见偏差 1） |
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

## 二、偏差说明（均为可接受项，但需知晓）

### 偏差 1：外部访问 `/docs` 返回 200

- 实际返回的是前端 `index.html`（`<!DOCTYPE html>`），不是 FastAPI 文档；
- 容器内直连 `http://127.0.0.1:8000/docs` 确认 **404**，说明 `APP_ENV=production` 的关闭策略生效；
- 原因：Nginx 的 SPA 回退 `try_files $uri $uri/ /index.html` 把未命中的路径交给前端；
- 如需连前端回退也排除，可在 Nginx 增加对 `/docs`、`/openapi.json`、`/redoc` 的 404 规则（非必需，接口文档本身未暴露）。

### 偏差 2：限流实际触发点约为配置值 × worker 数

- 配置 `RATE_LIMIT_ANALYZE=10`（次/分钟/用户），实测前 12 次返回业务 400（幂等冲突），第 13 次起开始 429，40 次中 28 次被限；
- 原因：限流是**单进程内存计数**，3 个 worker 各自计数，实际阈值约为 30 次/分钟；
- 影响：限额比配置宽松，但不会失效；如需精确限额，应接 Redis 共享计数（已在 `app/rate_limit.py` 注释中标注升级路径）。

### 偏差 3：定时任务日志中的中文标签乱码

- `backend/logs/db_health_check.log` 里 mysql 输出的中文显示为 `????`；
- 原因：Windows 计划任务无控制台，PowerShell 按系统代码页解码 mysql 客户端输出；
- 影响：数字、表名、指标值均正常，仅中文标签不可读；交互式执行脚本时中文完整；
- 处置：需要夜间日志可读时，可在任务动作中显式设置控制台代码页，或改为把巡检结果写入 JSON/CSV。

## 三、遗留项

| 项 | 说明 |
|---|---|
| E1 CI | 需先推到远端仓库（Gitee/GitHub/自建 GitLab）后才能配置流水线 |
| 告警通知 | 告警规则已在 Prometheus 触发，但未接企业微信/邮件通知渠道 |
| Sentry | 代码就位、隐私掩码已实现，因未提供 DSN 未做实测 |
| 慢查询阈值持久化 | 已运行时调至 1s，重启后回退 10s；持久化需改 `my.ini` 并重启 MySQL（需管理员权限） |