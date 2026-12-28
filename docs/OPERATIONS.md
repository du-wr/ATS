# 运维手册（E4）

> 适用对象：负责部署、巡检、故障处理、密钥轮换的运维/后端同学。
> 所有命令均在项目根目录 `d:\35174\Desktop\F2-MVP` 下执行，除非另行说明。

---

## 一、服务与端口总览

| 组件 | 容器名 | 端口 | 说明 |
|---|---|---|---|
| Nginx | `f2-mvp-nginx` | 80 / 443 | 对外唯一入口；80 跳 443，`/api/*` 反代到 api |
| API | `f2-mvp-api` | 8000（仅容器网络） | gunicorn + 3~4 个 UvicornWorker，**不映射到宿主机** |
| Prometheus | `f2-mvp-prometheus` | 127.0.0.1:9090 | 仅本机可访问，需 SSH 隧道 |
| Alertmanager | `f2-mvp-alertmanager` | 127.0.0.1:9093 | 告警去重/分组/静默，仅本机 |
| 告警中转 | `f2-mvp-alert-relay` | 9099（仅容器网络） | 把告警翻译成企业微信群机器人格式 |
| MySQL | `f2-mvp-mysql` | 3306 | 默认不启动，仅 `--profile with-mysql` 时启用；默认连宿主 MySQL |

健康探针：

| 路径 | 含义 | 处置 |
|---|---|---|
| `/health` | 进程存活 | 失败 → 重启容器 |
| `/ready` | 数据库可连 | 失败 → **不要重启**，先查数据库 |
| `/metrics` | Prometheus 指标 | 404 说明 `METRICS_ENABLED=false` |

---

## 二、首次部署

```powershell
# 1. 准备配置（两处，均已被 .gitignore 忽略）
#    项目根 .env               → MYSQL_APP_PASSWORD（compose 变量插值用）
#    backend\.env              → JWT_SECRET / LLM_API_KEY / DATABASE_URL 等
Copy-Item backend\.env.example backend\.env   # 然后按需填写

# 2. 准备证书
#    nginx\certs\fullchain.pem、nginx\certs\privkey.pem
#    内网自签：openssl req -x509 -nodes -days 365 -newkey rsa:2048 ^
#      -keyout nginx\certs\privkey.pem -out nginx\certs\fullchain.pem -subj "/CN=localhost"

# 3. 建库与账号（宿主 MySQL 模式）
mysql -uroot -p < backend\scripts\init_mysql.sql

# 4. 构建并启动（容器启动时自动执行 alembic upgrade head）
docker compose build api
docker compose up -d

# 5. 建管理员账号（交互式，密码不回显）
cd backend
.\venv\Scripts\python.exe scripts\init_admin.py
cd ..

# 6. 验收
curl.exe -sk https://127.0.0.1/health
curl.exe -sk https://127.0.0.1/ready
curl.exe -sk -o NUL -w "%{http_code}`n" https://127.0.0.1/api/jobs/   # 期望 401，说明鉴权生效
```

完整容器化（MySQL 也进容器，生产推荐，可避免宿主 NAT 的连接抖动）：

```powershell
docker compose --profile with-mysql up -d --build
```

---

## 三、日常运维

### 3.1 启停与查看

```powershell
docker compose ps                          # 状态与健康
docker compose logs -f --tail=100 api      # 跟踪业务日志（JSON）
docker compose restart api                 # 重启后端（Nginx 无需重启）
docker compose down                        # 停止并删除容器（数据卷保留）
```

### 3.2 发布新版本

```powershell
git pull
docker compose build api
docker compose up -d api      # 只重建 api，Nginx 保持连接不受影响
docker compose ps             # 等 STATUS 变为 healthy
```

### 3.3 回滚

单层回滚，先定位是哪一层的问题，不要整体回退。

| 层 | 方式 |
|---|---|
| 应用 | `git checkout <上一个提交>` → `docker compose build api && docker compose up -d api`（建议正式落地时给镜像打 commit sha tag，回滚只切 tag） |
| 数据库结构 | `cd backend && .\venv\Scripts\alembic.exe downgrade -1`（执行前必须先备份） |
| 配置 | 恢复上一版 `backend\.env` / 根 `.env`，然后 `docker compose up -d` |

### 3.4 数据库迁移

```powershell
cd backend
.\venv\Scripts\alembic.exe current      # 当前版本
.\venv\Scripts\alembic.exe upgrade head # 升级（容器启动也会自动执行）
.\venv\Scripts\alembic.exe downgrade -1 # 回退一步
```

---

## 四、备份与恢复

### 4.1 日常备份（已自动化）

| 项 | 值 |
|---|---|
| 脚本 | `backend\scripts\backup_mysql.ps1` |
| 定时任务 | Windows 计划任务 `F2-MVP-MySQL-Backup`，每日 02:00（错过则开机补跑） |
| 输出 | `backend\backups\recruitment_<时间戳>.sql`，UTF-8，`--single-transaction` 不锁表 |
| 保留 | 7 天（`.sql` 超过保留期自动清理） |
| 日志 | `backend\logs\backup.log` |
| 凭证 | `mysql_config_editor` 加密凭证，优先 `f2app`（应用账号），失败自动降级 `f2root` |

手动执行与核查：

```powershell
cd backend
.\scripts\backup_mysql.ps1 -KeepDays 7
schtasks /query /tn "F2-MVP-MySQL-Backup" /v /fo list
Get-Content logs\backup.log -Tail 20
```

日志里 `实际使用凭证：login-path (f2app)` 为正常；若出现 `该凭证不可用，尝试下一个` 说明凭证密码失效，需重建（见 6.5）。

### 4.2 恢复

```powershell
cd backend
# 演练：导到临时库 recruitment_verify，不动生产库
.\scripts\restore_mysql.ps1 -BackupFile backups\recruitment_20261227_200431.sql

# 真正覆盖生产库（危险，必须加 -Confirm）
.\scripts\restore_mysql.ps1 -BackupFile backups\xxx.sql -TargetDatabase recruitment -Confirm
```

脚本会建目标库 → 导入 → 逐表对比行数。**恢复演练至少每季度做一次**，否则备份等于没有。

---

## 五、监控与告警

### 5.1 启用

```powershell
# 一次拉起 prometheus + alertmanager + alert-relay 三个容器
docker compose --profile monitoring up -d
# Prometheus 面板 http://127.0.0.1:9090
# Alertmanager 面板 http://127.0.0.1:9093（看告警分组、静默、通知历史）
# 改完抓取/告警规则热加载：
docker kill -s HUP f2-mvp-prometheus
# 改完 Alertmanager 路由/接收人（prometheus\alertmanager.yml）：
# 注意 Alertmanager 不响应 SIGHUP，必须走 reload 接口
curl.exe -s -X POST http://127.0.0.1:9093/-/reload
```

告警通知需要一步额外配置：在项目根 `.env` 填企业微信群机器人地址（见 5.5），
否则告警只写日志、不会外发。

### 5.2 指标口径

| 指标 | 类型 | 说明 |
|---|---|---|
| `f2_http_requests_total{method,path,status}` | Counter | path 是**路由模板**（如 `/api/candidates/{candidate_id}`），不是原始 URL |
| `f2_http_request_duration_seconds{method,path}` | Histogram | 分位数用 `histogram_quantile()` 算 |
| `f2_ai_requests_total{provider,result}` | Counter | `result=success/failed`，失败率分子分母都取它 |
| `f2_ai_request_duration_seconds{provider}` | Histogram | 大模型调用耗时 |

多 worker 计数通过 `PROMETHEUS_MULTIPROC_DIR`（`/tmp/prom-multiproc`）汇总，容器启动时会清空残留文件。

### 5.3 常用查询

```promql
# QPS（按接口）
sum(rate(f2_http_requests_total[1m])) by (path)

# P95 延迟
histogram_quantile(0.95, sum(rate(f2_http_request_duration_seconds_bucket[5m])) by (le, path))

# AI 失败率
sum(rate(f2_ai_requests_total{result="failed"}[10m])) / sum(rate(f2_ai_requests_total[10m]))

# AI 平均耗时
sum(rate(f2_ai_request_duration_seconds_sum[10m])) / sum(rate(f2_ai_request_duration_seconds_count[10m]))
```

### 5.4 告警规则（`prometheus/alerts.yml`）

| 规则 | 阈值 | 级别 |
|---|---|---|
| `AiFailureRateHigh` | 10 分钟失败率 > 20%，持续 5 分钟 | critical |
| `ApiHigh5xxRate` | 5 分钟 5xx 占比 > 5%，持续 5 分钟 | critical |
| `ApiLatencyHighP95` | P95 > 3 秒，持续 10 分钟 | warning |
| `ApiTargetDown` | 抓取失败持续 1 分钟 | critical |

> 规则触发后由 Alertmanager 负责去重、分组、静默，再经中转推送到企业微信群，见 5.5。
>
> **告警演练**：临时把 `backend\.env` 的 `MOCK_AI_FAILURE=true` 打开并重启 api，
> 每次 AI 分析都会记一次失败（耗时记 0，不影响延迟指标），10 分钟失败率会涨到 100%，
> 可用来验证 `AiFailureRateHigh` 是否真的能推到群里。演练结束务必改回 `false` 并重启 api
> （生产环境该开关会被启动校验直接拦住，只能在开发/测试环境演练）。

### 5.5 告警通知（Alertmanager → 企业微信群）

**链路**

```
Prometheus（alerts.yml 判定）
  → Alertmanager（分组/去重/静默，面板 127.0.0.1:9093）
  → alert-relay（容器内 9099，把告警 JSON 翻译成企业微信 markdown）
  → 企业微信群机器人
```

为什么要中转：企业微信群机器人只接受 `{"msgtype":"markdown",...}`，
直接收到 Alertmanager 原生 JSON 会返回 `errcode=40008`，
中转服务代码见 `alerting/relay.py`（纯标准库，几十行）。

**一次性配置**

1. 企业微信群 → 右上角 → 群机器人 → 添加 → 复制 Webhook 地址
   （形如 `https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=xxxx`）
2. 写进项目根 `.env`（该文件已被 `.gitignore` 忽略，不要提交）：

```ini
WECOM_WEBHOOK_URL=https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=你的key
```

3. 重建中转容器让它读到新值：

```powershell
docker compose --profile monitoring up -d alert-relay
docker exec f2-mvp-api python -c "import urllib.request;print(urllib.request.urlopen('http://alert-relay:9099/health').read().decode())"
# 期望 {"status": "ok", "wecom_configured": true}
```

**分组与节奏**（`prometheus/alertmanager.yml`）

| 参数 | 值 | 含义 |
|---|---|---|
| `group_by` | `alertname` + `component` | 同类告警合成一条，避免刷屏 |
| `group_wait` | 30s | 聚合窗口，等一小会儿再发 |
| `group_interval` | 5m | 同组告警变化后的发送间隔 |
| `repeat_interval` | 4h（critical）/ 10h（warning） | 未恢复告警的重复提醒 |

**注意恢复通知的延迟**：告警恢复后要等 `group_interval`（最长 5 分钟）才推送
「✅ 告警已恢复」，这是 Alertmanager 的分组机制决定的，不是链路故障。

**验证链路（不影响业务）**

```powershell
# 1) Prometheus 是否连上 Alertmanager，期望 activeAlertmanagers 里有 alertmanager:9093
curl.exe -s http://127.0.0.1:9090/api/v1/alertmanagers

# 2) 手工注入一条告警，30 秒后群里应收到消息（不改动任何规则）
#    注：整条命令必须写在一行，PowerShell 的续行符是反引号，容易和 JSON 引号混错
curl.exe -s -X POST -H "Content-Type: application/json" --data-binary "[{\"labels\":{\"alertname\":\"ChainTest\",\"severity\":\"warning\",\"component\":\"test\"},\"annotations\":{\"summary\":\"链路自检\"},\"startsAt\":\"2026-01-01T00:00:00Z\"}]" http://127.0.0.1:9093/api/v2/alerts

# 3) 中转是否真的发出去了
docker logs f2-mvp-alert-relay --tail 20
```

第二条命令里 `severity=warning` 的告警 10 小时后会重复提醒一次，
测试完可以在 Alertmanager 面板上把它静默（Silence），或重启容器清空状态。

### 5.6 错误上报（Sentry，可选）

| 项 | 值 |
|---|---|
| 开关 | `backend\.env` 的 `SENTRY_DSN`（为空则不启用） |
| 生效条件 | `SENTRY_DSN` 非空 **且** `APP_ENV=production` **且** 镜像内已装 `sentry-sdk` |
| 采样 | `SENTRY_TRACES_SAMPLE_RATE=0.1`，只对 10% 请求做性能追踪 |
| 隐私 | 上报前去掉 `request.data`（简历正文），并对所有字符串做手机号/邮箱掩码 |

启用步骤：

```powershell
# 1. 在 backend\.env 填入 DSN（Sentry 项目 → Settings → Client Keys (DSN)）
# 2. 重建并重启 api
docker compose build api; docker compose up -d api
# 3. 确认启动日志里是「Sentry 已启用」
docker logs f2-mvp-api 2>&1 | Select-String "Sentry"
```

启动日志会明确写出未启用的原因，便于排查「为什么 Sentry 里没有数据」：

| 日志 | 含义 |
|---|---|
| `Sentry 未启用：未配置 SENTRY_DSN` | 没填 DSN |
| `Sentry 未启用：仅生产环境上报（当前 APP_ENV=development）` | 本地开发不启用，属正常 |
| `Sentry 未启用：已配置 SENTRY_DSN 但未安装 sentry-sdk` | 镜像没重建 |
| `Sentry 已启用：traces_sample_rate=0.1，上报地址=o123.ingest.sentry.io/456` | 正常，只打印主机与项目号，不含密钥 |

---

## 六、日志查询

### 6.1 位置

| 日志 | 位置 |
|---|---|
| 应用日志 | `docker compose logs api`（单行 JSON，stdout） |
| Nginx 访问/错误日志 | `docker compose logs nginx` |
| 备份日志 | `backend\logs\backup.log` |
| 巡检日志 | `backend\logs\db_health_check.log`（UTF-8，脚本自己写入，任务动作**不要**再写 `*>>`） |
| Prometheus 自身 | `docker logs f2-mvp-prometheus` |
| Alertmanager 通知失败 | `docker logs f2-mvp-alertmanager` |
| 企业微信推送 | `docker logs f2-mvp-alert-relay`（含推送失败原因与告警内容） |

### 6.2 字段与检索

```json
{"timestamp":"...","level":"INFO","logger":"app.access","message":"access",
 "request_id":"5461980d8473","method":"GET","path":"/ready","user_id":null,
 "status":200,"duration_ms":7.9}
```

- 用户报障：先要 `X-Request-Id` 响应头（**5xx 也带**，未捕获异常会由中间件兜住并写 ERROR 日志），再 `docker compose logs api | Select-String "5461980d8473"`
- 查错误：`docker compose logs api | Select-String '"level": "ERROR"' | Select-Object -Last 20`
- 查慢请求：日志里 `duration_ms` 排序；或直接看 Prometheus 的 P95 面板
- 日志**不含**简历正文、手机号、邮箱（发送给大模型前已脱敏，导出到 Sentry 前二次掩码）

---

## 七、常见故障处理

| 现象 | 先查 | 处置 |
|---|---|---|
| `/ready` 返回 503 | `docker compose logs api \| Select-String ERROR` | 数据库不可用：查宿主 MySQL 服务、`MYSQL_APP_PASSWORD`、`DATABASE_URL` 主机名；**不要重启 api**，重启无用且丢连接池 |
| 访问 502 Bad Gateway | `docker compose ps`，`docker compose logs nginx` | api 容器未就绪或被重建中；等 healthy 后重试 |
| 大量 500 + `Errno 101 Network is unreachable` | 是否为宿主 MySQL 模式 | Docker Desktop → 宿主 MySQL 的连接新建在高并发下易失败。改用 `--profile with-mysql` 同网络部署，或调大 `DB_POOL_SIZE` |
| 接口返回 429 | 是否压测/脚本循环调用 | 限流按用户计算：`RATE_LIMIT_ANALYZE/EXTRACT/PARSE`；响应头 `Retry-After` 给出等待秒数。多 worker 下实际限额约为配置值 × worker 数 |
| AI 接口返回降级结构（`ai_error` 非空） | `f2_ai_requests_total{result="failed"}`、`docker compose logs api \| Select-String AIRun` | 按顺序查：供应商限流/欠费 → `LLM_API_KEY` 是否有效 → 网络可达性 → 超时（`httpx timeout=30s`） |
| 页面打开但接口 401 | 是否登录过期（token 2 小时） | 重新登录；`AUTH_MODE=jwt` 下伪造 `X-User-Id` 无效 |
| `/metrics` 404 | `METRICS_ENABLED` | 被显式关闭，改回 `true` 并重启 |
| Prometheus 目标 down | `docker logs f2-mvp-prometheus`，`docker exec f2-mvp-api python -c "import urllib.request as u;u.urlopen('http://127.0.0.1:8000/metrics')"` | api 容器是否在跑；两者是否同一 compose 网络 |
| 企业微信群里收不到告警 | `docker logs f2-mvp-alert-relay --tail 20` | 日志「未配置 WECOM_WEBHOOK_URL」→ 在根 `.env` 补地址后重建 alert-relay；日志「errcode=93000/45009」→ webhook key 失效或机器人已被移出群；relay 完全没请求 → 先看 Alertmanager 面板有没有告警，再查 `/api/v1/alertmanagers` 是否 active |
| 告警恢复了但没收到通知 | Alertmanager 面板里该告警是否已 resolved | 正常现象：恢复通知受 `group_interval`（5 分钟）约束，最长等 5 分钟，见 5.5 |
| Sentry 里没有数据 | `docker logs f2-mvp-api 2>&1 \| Select-String Sentry` | 按 5.6 的日志对照表定位：没填 DSN / 非生产环境 / 镜像没重建 |
| 备份失败 `Access denied ... using password: YES` | `backend\logs\backup.log` | `f2app` 凭证密码失效：`mysql_config_editor set --login-path=f2app --host=127.0.0.1 --user=recruit_app --password`（需交互输入密码），脚本会自动恢复优先使用该凭证 |
| 备份失败 `unknown variable 'login-path=xxx'` | 检查 mysqldump 参数顺序 | `--login-path` 必须在参数序列**最前面**，脚本已保证；自定义调用时注意 |
| 中文乱码 | 库/表字符集 | 必须 `utf8mb4`：`SHOW VARIABLES LIKE 'character_set_database'`；连接串带 `?charset=utf8mb4`。若只有巡检日志乱码，先看任务动作是否还带 `*>>`（会写成 UTF-16），并确认用 `Get-Content -Encoding UTF8` 查看 |

---

## 八、密钥轮换

轮换后都要重启 api 使新配置生效：`docker compose up -d api`。

| 密钥 | 位置 | 轮换方式 | 影响 |
|---|---|---|---|
| `JWT_SECRET` | `backend\.env` | `python -c "import secrets; print(secrets.token_urlsafe(48))"` 生成后替换 | 所有已签发 token 立即失效，用户需重新登录 |
| 用户密码 | 数据库 | `POST /api/auth/change-password`（需旧密码）；管理员重置用 `scripts\init_admin.py` | 单个用户 |
| `LLM_API_KEY` | `backend\.env` | 供应商后台新建 key → 替换 → 重启 | AI 调用短暂中断 |
| MySQL 应用密码 | 根 `.env` + `backend\.env` 的 `DATABASE_URL` + MySQL 侧 `ALTER USER` | 三处同时改，再重建 api 容器 | 改错会导致 `/ready` 503 |
| 备份凭证 | `mysql_config_editor` | 重新 `set --login-path=f2app ...`，覆盖即可 | 无中断（脚本会降级到 `f2root`） |
| HTTPS 证书 | `nginx\certs\` | 替换 `fullchain.pem`/`privkey.pem` 后 `docker compose restart nginx` | 公网建议接 certbot 自动续期（compose 已挂载 `./data/certbot`） |

**轮换后必须验证**：登录可用、`/ready` 200、备份任务手动触发一次成功。

---

## 九、容量基线（实测数据）

压测环境：3 worker、限流放大、AI 走 mock、隔离实例（脚本见 `loadtest/`）。

| 并发 | RPS | 中位 | P95 | 失败率 |
|---|---|---|---|---|
| 20 | 60.7 | 17ms | 25ms | 0% |
| 50 | 115.4 | 65ms | 330ms | 0.01% |
| 100 | 149.1 | 280ms | 710ms | 0.40%（宿主 MySQL 连接新建失败） |

结论与扩容：

- 单 worker 约 **50 RPS**（100 并发口径）；50 并发是体验拐点，100 并发已达 P95 710ms 的边界；
- 需要更高吞吐时：先把 MySQL 挪进容器网络 → 再增加 `WEB_CONCURRENCY`（受 CPU 限制）→ OCR 并发需同时限流（CPU 密集）；
- AI 分析接口单次真实耗时约 0.5s，瓶颈在供应商侧，不建议做并发压测（会烧额度且受幂等约束）。

---

## 十、上线前检查清单

| 类别 | 检查项 | 期望 |
|---|---|---|
| 认证 | 无 token 访问 `/api/jobs/` | 401 |
| 认证 | 生产环境伪造 `X-User-Id` | 401（`AUTH_MODE=jwt` 强制） |
| 权限 | INTERVIEWER 建职位 | 403 |
| 安全 | `/docs`、`/openapi.json`、`/redoc` | 404（FastAPI 生产关闭 + Nginx 显式 404，不再回退成首页） |
| 安全 | 安全响应头 | `X-Content-Type-Options` / `X-Frame-Options` / `Referrer-Policy` / HSTS 齐全 |
| 安全 | 上传 20MB / 伪装扩展名 | 413 / 400 |
| 限流 | 快速连打 analyze | 第 N+1 次 429 且带 `Retry-After` |
| 部署 | `docker compose ps` | api healthy、nginx 运行、无重启循环 |
| 可观测 | 日志 | 单行 JSON，含 `request_id` |
| 可观测 | `/health` `/ready` | 200 / 200 |
| 可观测 | `/metrics` | 200 且含 `f2_http_requests_total` |
| 可观测 | 告警通知 | 注入测试告警后企业微信群收到 markdown 消息（见 5.5） |
| 可观测 | Sentry | 启动日志「Sentry 已启用」，Sentry 控制台能看到事件 |
| 备份 | 定时任务 + 手动触发 | `Last Result: 0`，日志 7 表校验通过 |
| 备份 | 恢复演练 | 临时库行数一致 |
| 回归 | `ruff check app tests` | All checks passed |
| 回归 | `pytest tests -q` | 135 passed（不连数据库，用临时 SQLite） |
| 回归 | CI 工作流（推送后） | lint / test / ops-config / build 四个 job 全绿 |
| 运维配置 | `promtool check rules` / `amtool check-config` / `nginx -t` / `docker compose config` | 已在 CI 的 ops-config job 自动执行 |
| 依赖安全 | `pip_audit -r backend/requirements.txt` | 仅剩 pillow 1 条已知例外（无修复版本，见 11.1） |
| 覆盖率 | `pytest --cov=app` | 当前 75%，靶子清单见 `ACCEPTANCE.md` 第七节 |

---

## 十一、依赖升级与漏洞扫描

### 11.1 扫描（每次升级依赖后必须做）

```powershell
cd backend
.\venv\Scripts\python.exe -m pip install pip-audit pytest-cov   # 一次性，仅本地
.\venv\Scripts\python.exe -m pip_audit -r requirements.txt      # 有洞时退出码非 0
```

当前已知例外（2026-12-28）：`pillow 13.0.0` 的 `CVE-2026-137940` 无修复版本。
影响面仅为「主动调用 ImageMath 整除/取模」，本项目代码不直接使用 PIL，
该包由 OCR 库引入，判定为可接受风险；上游发版后随 `rapidocr-onnxruntime` 一起升。

### 11.2 升级流程（顺序不能乱）

1. 改 `backend/requirements.txt` 并在注释里写清升级原因与版本下限；
2. 本地 `pip install -r requirements.txt` → `pytest tests -q` → `ruff check app tests`；
3. `docker compose build api; docker compose up -d api`，等 healthy；
4. 冒烟：`/health` 200、`/ready` 200、`/docs` 404、带 token 调 `/api/jobs/` 200；
5. `pip_audit -r requirements.txt` 复核剩余条目；
6. 观察 10 分钟：Prometheus 目标 up、日志无 ERROR、`/metrics` 正常。

### 11.3 覆盖率（补测靶子）

```powershell
cd backend
.\venv\Scripts\python.exe -m pytest tests -q --cov=app --cov-report=term-missing
```

当前总覆盖率 75%，主要盲区是 routers（接口级用例）与 `resume_parser`（需样例文件），
详见 `docs/ACCEPTANCE.md` 第七节。覆盖率用于找盲区，不作为质量评分。

---

## 十二、文件索引

| 用途 | 路径 |
|---|---|
| 编排 | `docker-compose.yml`、`loadtest/docker-compose.loadtest.yml` |
| 后端镜像 | `backend/Dockerfile`、`backend/gunicorn_conf.py`、`backend/requirements.txt` |
| 迁移 | `backend/alembic/`、`backend/alembic.ini` |
| 建库/账号 | `backend/scripts/init_mysql.sql`、`backend/scripts/init_admin.py` |
| 备份/恢复 | `backend/scripts/backup_mysql.ps1`、`backend/scripts/restore_mysql.ps1` |
| 监控 | `prometheus/prometheus.yml`、`prometheus/alerts.yml` |
| 告警通知 | `prometheus/alertmanager.yml`、`alerting/relay.py` |
| 反代 | `nginx/nginx.conf` |
| 压测 | `loadtest/locustfile.py`、`loadtest/run_loadtest.ps1`、`loadtest/mint_token.py` |
| 规范 | `backend/ruff.toml` |
| CI | `.github/workflows/ci.yml`（lint / test / ops-config / build；远端 https://github.com/du-wr/ATS ，push 即触发） |
| 巡检 | `backend/scripts/db_health_check.ps1`、`backend/logs/db_health_snapshots.csv` |
| 方案 | `docs/PRODUCTION_PLAN.md` |
| 验收 | `docs/ACCEPTANCE.md`（含偏差、修复记录与实测证据） |
| 新人上手 | `README.md`（环境搭建、完整流程、FAQ） |