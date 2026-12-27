# AI 招聘智能筛选系统 —— 新人上手手册

> 本文档面向**第一次接触本项目**的同学。不需要你提前懂大模型、RAG、Docker，
> 只要会基本的前端页面操作和 PowerShell 命令，就能完整跑起来并理解每一块在做什么。

---

## 目录

1. [这个项目到底是什么](#一这个项目到底是什么)
2. [它能解决什么问题](#二它能解决什么问题)
3. [5 分钟跑起来](#三5-分钟跑起来)
4. [手把手走一遍完整流程](#四手把手走一遍完整流程)
5. [项目是怎么工作的](#五项目是怎么工作的)
6. [目录结构逐个说明](#六目录结构逐个说明)
7. [小白扫盲：8 个核心概念](#七小白扫盲8-个核心概念)
8. [接口清单](#八接口清单)
9. [权限设计](#九权限设计)
10. [数据库表结构](#十数据库表结构)
11. [测试与效果评估](#十一测试与效果评估)
12. [用 Docker 部署](#十二用-docker-部署)
13. [常见问题 FAQ](#十三常见问题-faq)
14. [这个项目的技术亮点](#十四这个项目的技术亮点)

---

## 一、这个项目到底是什么

一句话：**一个帮 HR 自动看简历的网站。**

HR 平时招人，要一份份读简历，判断"这个人会不会 Python、有没有做过大模型项目"。
一份简历读 3 分钟，100 份就是 5 个小时，而且读到后面容易走神。

这个系统做的事就是：

```
你告诉它「这个岗位要什么能力」
        ↓
你把简历丢进去（文字 / PDF / Word / 手机拍的图片都行）
        ↓
它调用大模型帮你逐条比对，输出「哪些满足、哪些不满足、哪些看不出来」
        ↓
HR 自己看结论，点「通过 / 待定 / 淘汰」
```

关键点：**AI 只给建议，最终决定权永远在 HR 手里**。这是整个项目的设计底线。

---

## 二、它能解决什么问题

| 痛点 | 系统的解决方式 |
|---|---|
| 简历太多，人工读不过来 | AI 自动逐条比对职位要求，输出结构化结论 |
| 简历格式五花八门（PDF/Word/图片） | 内置文件解析：PDF 提取文字、Word 读段落表格、图片走 OCR 文字识别 |
| 通用 AI 给的结论是"黑盒"，不知道凭什么 | 强制 AI 引用简历原文当证据，每条结论都有出处 |
| AI 会瞎编（幻觉），把没做过的说成做过 | 三分类设计：「证据不足」单独列出来，不硬判 |
| AI 接口挂了，整个系统崩 | 异常兜底：失败时返回降级结果，页面不白屏 |
| 出问题查不到原因 | 两张日志表：操作日志 + AI 运行日志，全部可回溯 |

---

## 三、5 分钟跑起来

### 3.1 你需要准备什么

| 项目 | 要求 |
|---|---|
| 操作系统 | Windows（本文命令均为 PowerShell） |
| Python | 3.10 或以上 |
| 浏览器 | Chrome / Edge 均可 |
| 大模型 API Key | 可选。没有也能跑（用 Mock 模拟模式） |

### 3.2 第一步：安装后端依赖

```powershell
cd d:\35174\Desktop\F2-MVP\backend

# 如果还没有虚拟环境，先创建
python -m venv venv

# 安装依赖
.\venv\Scripts\python.exe -m pip install -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple
```

> 依赖里有个 `rapidocr-onnxruntime`（图片文字识别），第一次安装会下载约 100MB 的模型文件，耐心等。

### 3.3 第二步：配置环境变量

在 `backend` 目录下新建（或编辑）`.env` 文件：

```ini
# ---------- 模式开关 ----------
# true  = 不调用真实大模型，用本地模拟结果（省钱、断网也能演示）
# false = 调用真实大模型
USE_MOCK_AI=false

# ---------- 大模型接入（以 DeepSeek 为例）----------
# 只要供应商兼容 OpenAI 协议，改 URL 和模型名即可切换，不用改代码
LLM_API_URL=https://api.deepseek.com/v1/chat/completions
LLM_API_KEY=sk-你的密钥填这里
MODEL_NAME=deepseek-chat

# ---------- 故障注入（测试用，平时保持 false）----------
# 设为 true 时，故意让 AI 调用失败，用来验证"降级兜底"是否生效
MOCK_AI_FAILURE=false

# ---------- 认证（阶段一新增）----------
# development | staging | production
# production 会强制 AUTH_MODE=jwt、关闭 /docs、禁止 USE_MOCK_AI
APP_ENV=development
# header：沿用 X-User-Id（开发/演示，向后兼容）
# jwt   ：账号密码登录 + Bearer 令牌（生产必须）
AUTH_MODE=header
# JWT 签名密钥（AUTH_MODE=jwt 时必填）
# 生成：python -c "import secrets; print(secrets.token_urlsafe(48))"
JWT_SECRET=
JWT_EXPIRE_MINUTES=120
BCRYPT_COST=12

# ---------- 数据库（阶段二新增）----------
# 不填则默认使用 SQLite（backend/recruitment.db）
# 生产建议 MySQL：
# DATABASE_URL=mysql+pymysql://recruit_app:你的密码@127.0.0.1:3306/recruitment?charset=utf8mb4
DATABASE_URL=

# ---------- 上传与限流（阶段一新增）----------
MAX_UPLOAD_MB=10
RATE_LIMIT_ANALYZE=10
RATE_LIMIT_EXTRACT=10
RATE_LIMIT_PARSE=20
RATE_LIMIT_LOGIN=5

# ---------- CORS 白名单（阶段一新增）----------
# 逗号分隔；为空时只允许本地 5500 端口
CORS_ALLOW_ORIGINS=
```

> 完整的脱敏模板见 [.env.example](file:///d:/35174/Desktop/F2-MVP/backend/.env.example)，可直接复制。

### 3.3.1 切换到登录认证（可选，但推荐）

默认 `AUTH_MODE=header` 是为了让你手上已有的调试脚本继续可用。要启用真正的账号密码登录：

```powershell
cd d:\35174\Desktop\F2-MVP\backend

# 1) 创建账号（交互式输入密码，不回显）
.\venv\Scripts\python.exe scripts\init_admin.py --username hr01 --role HR

# 2) 修改 .env：AUTH_MODE=header 改成 AUTH_MODE=jwt
#    并确认 JWT_SECRET 已填（随机 48 字节以上）

# 3) 重启后端，然后在页面右上角点「登录」
```

切换到 jwt 后，**所有带 `X-User-Id` 的旧调试脚本都会返回 401**，需要改成先登录拿 token。

几种常见配置对照：

| 场景 | 配置 |
|---|---|
| 用 DeepSeek 真实跑 | 如上 |
| 用通义千问真实跑 | `LLM_API_URL=https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions`，`MODEL_NAME=qwen-plus`（或你开通的模型） |
| 不想花钱，只想看界面 | `USE_MOCK_AI=true` |
| 验证降级逻辑 | `MOCK_AI_FAILURE=true` |

> 注意：`MODEL_NAME` 必须是**支持 JSON 结构化输出**的模型。
> 例如 DeepSeek 要用 `deepseek-chat`，**不能用 `deepseek-reasoner`**（它不支持 JSON 输出模式）。

### 3.4 第三步：启动后端（窗口 1）

```powershell
cd d:\35174\Desktop\F2-MVP\backend
.\venv\Scripts\python.exe run.py
```

看到这样的输出就成功了：

```
Uvicorn running on http://127.0.0.1:8000 (Press CTRL+C to quit)
```

### 3.5 第四步：启动前端（窗口 2）

**再开一个 PowerShell 窗口**，执行：

```powershell
cd d:\35174\Desktop\F2-MVP\frontend
python serve.py
```

看到 `Serving at http://127.0.0.1:5500` 即可。

> 为什么不用简单的 `python -m http.server`？
> 因为它在 Windows 下不给响应加 `charset=utf-8`，浏览器会按 GBK 解码，页面中文全是乱码。
> `serve.py` 专门修了这个问题，并加了禁用缓存的响应头。

### 3.6 第五步：打开浏览器

访问 **http://127.0.0.1:5500**

看到「AI 招聘智能筛选系统」蓝色标题栏，说明一切正常。

---

## 四、手把手走一遍完整流程

第一次用，按顺序做这 6 步。

### 步骤 1：配置一个职位（页面标签「职位配置」）

1. 职位名称填：`AI 应用开发工程师`
2. 职位要求依次添加 3 条，例如：
   - 关键词 `Python`，类型选「必须」，描述：`具备 Python 工程化开发经验`
   - 关键词 `RAG`，类型选「必须」，描述：`有完整的 RAG 系统落地经验`
   - 关键词 `大模型API`，类型选「加分」，描述：`有处理并发与 token 成本的实践`
3. 点「保存职位」

> 小提示：关键词不是摆设。系统会拿它去企业知识库（`knowledge_base.json`）里找对应的**企业标准**，
> 找到就一并塞给 AI，让 AI 按公司自己的尺子来判，而不是按通用标准。

### 步骤 2：提交候选人（页面标签「候选人筛选」）

方式 A —— **上传文件（推荐）**：

1. 把一份 PDF / Word / 简历截图拖到虚线框里
2. 系统自动识别文字，并**自动填好姓名、当前公司、简历全文**
3. 检查一下，有识别错的就手动改（比如 OCR 把某个词认错了）

方式 B —— 手动粘贴简历文本到「简历全文」框。

填完点「提交候选人」。

### 步骤 3：触发 AI 分析

在下方「候选人列表」找到刚提交的人，点「AI 分析」。

等 2~5 秒（真实模型大约 2~3 秒），状态变成「已完成」。

### 步骤 4：查看 AI 报告

点「查看报告」，弹窗里会看到：

- 顶部徽章：当前用的哪个模型（如 `deepseek-chat`）
- 如果有企业知识库命中，会显示「已结合企业知识库标准进行比对」
- **已满足**：每条都附简历原文引用
- **不满足**：简历里明确写了不具备
- **证据不足**：简历里压根没提，这一项要人来判断
- 系统还会自动生成几个面试追问建议

### 步骤 5：人工复核

报告里选「通过 / 待定 / 淘汰」，可填备注，提交。
这一步会写入操作日志，记录复核前后的状态变化。

### 步骤 6：验证"AI 挂了也不崩"（可选，很有意思）

1. 打开 `backend\.env`，把 `MOCK_AI_FAILURE=true` 改好保存
2. 重启后端（Ctrl+C 停掉，再 `.\venv\Scripts\python.exe run.py`）
3. 再对某个候选人点「AI 分析」
4. 会看到提示「**AI 分析暂时不可用，请人工评估**」，而不是报错崩溃
5. 到数据库 `ai_run_logs` 表里，能看到一条 `run_status = FAIL` 的记录

这就是"降级兜底"—— **失败被记录下来了，业务还能继续走**。

---

## 五、项目是怎么工作的

### 5.1 整体架构

```
┌─────────────────────────────────────────────┐
│  浏览器（frontend/index.html + app.js）      │
│  - 两个标签页：职位配置 / 候选人筛选          │
│  - 所有请求自动带 X-User-Id 身份头            │
└──────────────────┬──────────────────────────┘
                   │ HTTP (JSON / 文件上传)
                   ▼
┌─────────────────────────────────────────────┐
│  FastAPI 后端（backend/app）                 │
│                                             │
│  routers/      ← 对外接口（3 个模块）         │
│    jobs.py          职位增删改查             │
│    candidates.py    候选人 + 文件解析        │
│    screening.py     AI 分析 + 人工复核（核心）│
│                                             │
│  deps.py       ← 身份解析 + 角色鉴权          │
│  privacy.py    ← 隐私脱敏工具                │
│  schemas.py    ← 请求/响应的数据校验规则      │
│  models.py     ← 数据库表的定义               │
│                                             │
│  services/     ← 业务逻辑（不直接对外）       │
│    ai_service.py      调大模型 + Prompt      │
│    extractor.py       从简历抽结构化字段      │
│    resume_parser.py   PDF/Word/图片转文字     │
└──────────┬──────────────────┬───────────────┘
           │                  │
           ▼                  ▼
   ┌──────────────┐   ┌──────────────────┐
   │  SQLite 数据库 │   │  大模型 API       │
   │  recruitment.db│  │  DeepSeek / 通义  │
   └──────────────┘   └──────────────────┘
```

### 5.2 AI 分析这一条的详细流程

以「对候选人 X 分析职位 Y」为例：

```
1. 前端 POST /api/screening/analyze  {job_id: 1, candidate_id: 5}
                 ↓
2. 鉴权：查 X-User-Id 对应的用户，不是 HR 直接 403
                 ↓
3. 幂等检查：这个人对这个岗位是不是已经分析过了？
   已经分析过 → 直接返回 400，避免重复烧钱
                 ↓
4. 把候选人状态改成「分析中」
                 ↓
5. 加载企业知识库，看简历命中了哪些企业标准
   （命中就拼成一段上下文，稍后塞进 Prompt）
                 ↓
6. 组装 Prompt：
     - 职位要求（结构化列表）
     - 简历全文（先做手机号/邮箱脱敏）
     - 企业标准上下文（如果有）
     - 输出格式约束：必须是 JSON，三分类，必须引用原文
                 ↓
7. 调用大模型 → 拿回 JSON → 解析
                 ↓
8. 成功：
     - 结果写入 screening_results 表
     - 写一条 SUCCESS 的 AI 运行日志（记模型名、耗时）
     - 候选人状态改「已完成」
                 ↓
   失败：
     - 数据库回滚，候选人状态退回「待分析」
     - 写一条 FAIL 的 AI 运行日志
     - 返回 {status: "degraded", message: "AI分析暂时不可用，请人工评估"}
     - 注意：HTTP 状态码仍是 200，不是 500
```

**为什么失败也要返回 200？**
因为这里的"失败"是**业务上的可预期结果**，不是服务器故障。
返回 500 会让前端当成系统崩溃，返回 200 + degraded 结构，前端就能优雅提示。

---

## 六、目录结构逐个说明

```
F2-MVP/
├── backend/                         后端
│   ├── app/
│   │   ├── main.py                  FastAPI 入口：建表、配 CORS、注册路由
│   │   ├── database.py              数据库连接（支持环境变量覆盖路径，给 Docker 用）
│   │   ├── models.py                6 张数据库表的定义
│   │   ├── schemas.py               请求/响应格式校验（Pydantic）
│   │   ├── deps.py                  身份解析 get_current_user + 角色拦截 require_role
│   │   ├── privacy.py               脱敏工具：手机号/邮箱掩码、摘要截断
│   │   ├── routers/
│   │   │   ├── jobs.py              职位接口（增删改查）
│   │   │   ├── candidates.py        候选人接口 + 简历文件解析 + 结构化抽取
│   │   │   └── screening.py         AI 分析 + 人工复核（项目核心）
│   │   └── services/
│   │       ├── ai_service.py        大模型调用、Prompt 模板、Mock 降级
│   │       ├── extractor.py         从简历抽姓名/公司/年限/技能
│   │       └── resume_parser.py     PDF / Word / 图片 → 纯文本
│   ├── knowledge_base.json          企业岗位知识库（RAG 用的标准库）
│   ├── migrate.py                   数据库迁移脚本（补字段、建新表）
│   ├── run.py                       启动脚本（uvicorn + 热重载）
│   ├── requirements.txt             Python 依赖清单
│   ├── .env                         环境变量（含密钥，不要提交到 git）
│   ├── Dockerfile                   容器镜像构建文件
│   ├── .dockerignore                构建镜像时忽略的文件
│   ├── tests/
│   │   ├── test_api.py              3 条 Pytest 自动化测试
│   │   ├── eval_resume_parser.py        简历解析评估（干净样本 20 份）
│   │   ├── eval_resume_parser_hard.py   简历解析评估（劣化难样本 27 份）
│   │   ├── eval_ai_consistency.py       AI 结论 vs 人工标注 一致性评估
│   │   └── ai_consistency_report.json   一致性评估结果（可审计）
│   ├── test_permission_matrix.ps1   权限矩阵验收脚本（15 项检查）
│   └── test_privacy_fallback.ps1    隐私 + 兜底验收脚本（23 项检查）
│
├── frontend/                        前端（纯静态，无需构建）
│   ├── index.html                   页面结构：两个标签页 + 报告弹窗
│   ├── app.js                       所有交互逻辑
│   ├── style.css                    样式
│   └── serve.py                     静态服务器（修中文乱码 + 禁缓存）
│
├── docker-compose.yml               一键容器化启动
├── .gitignore                       忽略 .env、数据库文件、虚拟环境
└── README.md                        本文档
```

### 几个容易混淆的点

| 你可能疑惑 | 答案 |
|---|---|
| `routers` 和 `services` 有什么区别？ | `routers` 是对外的门面（管 HTTP、管鉴权），`services` 是干活的（管调模型、管解析），这样业务逻辑能被复用和单测 |
| `models.py` 和 `schemas.py` 都是定义数据结构？ | `models.py` 定义**数据库怎么存**，`schemas.py` 定义**接口怎么传**。两者故意分开，避免数据库字段变化时把接口搞崩 |
| 前端为什么不用 Vue/React？ | 这个体量用原生 JS 最轻，改起来也不绕。少一层构建工具，新人看得懂 |

---

## 七、小白扫盲：8 个核心概念

这一节用最直白的方式解释项目里反复出现的技术词。

### 1. Prompt（提示词）

**就是你对 AI 说的话。**

比如你跟 ChatGPT 说"帮我看看这份简历行不行"，这就是 Prompt。
但这句话太模糊，AI 会给一堆没法用的空话。

所以这个项目里用的是**结构化 Prompt**：明确告诉 AI
"你要按 JSON 格式输出，分成满足/不满足/证据不足三类，每条必须引用简历原文"。

> 类比：让新人做事，不能说"你看着办"，要给模板和验收标准。

### 2. 幻觉（Hallucination）

**AI 一本正经地胡说八道。**

简历里根本没提 RAG，AI 可能因为"大模型岗位一般都要 RAG"就编出"该候选人熟悉 RAG"。

这个项目的三道防线：

| 防线 | 做法 |
|---|---|
| 三分类 | 没提就归"证据不足"，不许硬判"满足" |
| 强制引用 | 每条结论必须贴简历原文，编不出来就露馅 |
| 强制人工复核 | `need_human_review` 永远为 true，AI 不替人做决定 |

### 3. RAG（检索增强生成）

**先查资料，再回答。**

不加 RAG 的 AI，用的是训练时的通用知识——它不知道「你们公司」的标准是什么。
加了 RAG，系统会先去 `knowledge_base.json` 查到公司标准，再拼进 Prompt。

例如知识库里写着：

```
"RAG": "公司要求 RAG 不仅是调用 API，需包含文档分块、Embedding 向量化、
        检索召回及生成全过程。仅会调用 LangChain 接口视为证据不足。"
```

于是 AI 判 RAG 经验时，用的是**公司的尺子**，而不是通用标准。这就是为什么有的简历"写过 LangChain"却被判"证据不足"。

> 类比：老员工跟新员工说"咱们这儿报销必须贴发票"——这就是把内部知识注入进去。

### 4. 降级（Fallback / Degradation）

**主路走不通时，走备用路，保证车还能开。**

这个项目有三层：

```
真实大模型调用
    ↓ 失败（超时 / 额度耗尽 / 网络断）
返回降级结果（degraded 结构）+ 记录 FAIL 日志
    ↓（如果是 USE_MOCK_AI=true 模式）
返回本地 Mock 结果
```

关键是**降级要能被看见**。所以结果里有个 `ai_mode` 字段：

| 值 | 含义 |
|---|---|
| `live` | 真实模型跑出来的，可信 |
| `mock` | 你主动开的模拟模式 |
| `mock_fallback` | 真实调用失败了，兜底产生的 |

前端会用不同颜色徽章显示，绝不让你把 Mock 结果当成真实结果。

### 5. 幂等（Idempotent）

**同样的操作做一次和做十次，结果一样。**

这里的具体表现：同一个人对同一个岗位，如果已经分析过了，再点一次会直接返回 400，不会重复调用 AI。

> 为什么重要？AI 调用是按 token 收费的。没有幂等，误点十次就烧十次钱。

### 6. OCR（光学字符识别）

**把图片里的字认出来变成文字。**

很多简历是截图或者手机拍的，本质是图片，程序读不到里面的文字。
`rapidocr-onnxruntime` 就是干这个的，它在**你本地电脑上跑**，不联网、不花钱。

扫描版 PDF 比较特殊：它看着像 PDF，其实里面全是图片（没有文字层）。
所以 `resume_parser.py` 会先试提取文字，如果提不出来，就把 PDF 页面渲染成图片再走 OCR。

### 7. Pydantic 校验

**给 AI 的输出装一道安检门。**

AI 说"我给你返回 JSON 了"，但实际可能：
- 多写了一句"好的，以下是结果："
- 用 ```json 代码块包起来
- 字段类型错了（该是数字的给了字符串"3 years"）

`Pydantic` 就是安检门：按声明好的结构检查，不合格就报错。

配合**重试机制**：不合格 → 重试（最多 2 次）→ 还不行 → 返回降级结构，绝不把脏数据传给前端。

> 特别设计：如果错误是 4xx（密钥错了、没额度了），**立刻失败不重试**。
> 因为这种错重试一万次也不会成功，只会浪费时间。

### 8. 操作日志 vs AI 运行日志

这两个表经常被搞混，区别是：

| | OperationLog（操作日志） | AIRunLog（AI 运行日志） |
|---|---|---|
| 记什么 | **人**干了什么 | **AI** 干了什么 |
| 典型内容 | 谁把某职位从 A 改成 B | 用哪个模型、耗时多久、输出什么 |
| 用途 | 出了事追责、审计 | 调优模型、回溯 badcase |
| 例子 | `HR #1 复核候选人 #5：pending → passed` | `deepseek-chat，2.75s，判 1 项满足 1 项证据不足` |

---

## 八、接口清单

所有接口都在 `http://127.0.0.1:8000` 下。

### 职位

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/api/jobs/` | 所有人 | 职位列表 |
| GET | `/api/jobs/{id}` | 所有人 | 单个职位 |
| POST | `/api/jobs/` | HR | 创建职位 |
| PUT | `/api/jobs/{id}` | HR | 修改职位 |
| DELETE | `/api/jobs/{id}` | HR | 删除职位 |

### 候选人

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| GET | `/api/candidates/` | 所有人 | 列表（返回的简历只有前 100 字，已脱敏） |
| GET | `/api/candidates/{id}` | 所有人 | 详情 |
| POST | `/api/candidates/` | HR | 提交候选人 |
| POST | `/api/candidates/parse-resume` | HR | 上传简历文件 → 返回文本 + 自动填充字段 |
| POST | `/api/candidates/{id}/extract` | HR | 调大模型抽结构化字段（姓名/年限/技能/公司） |

### 筛选（核心）

| 方法 | 路径 | 权限 | 说明 |
|---|---|---|---|
| POST | `/api/screening/analyze` | HR | 触发 AI 分析 |
| POST | `/api/screening/review` | HR | 提交人工复核结论 |

### 所有接口都需要带身份头

```http
X-User-Id: 1
```

不带这个头，或者 ID 对不上数据库里的用户，会直接返回 403。

### 快速试一下（PowerShell）

```powershell
# 健康检查
Invoke-RestMethod http://127.0.0.1:8000/

# 查职位列表
Invoke-RestMethod http://127.0.0.1:8000/api/jobs/ -Headers @{ "X-User-Id" = "1" }

# 以 HR 身份触发一次 AI 分析
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/screening/analyze" `
  -Headers @{ "X-User-Id" = "1"; "Content-Type" = "application/json" } `
  -Body '{"job_id":1,"candidate_id":1}'

# 以面试官身份试同样的操作（应返回 403）
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/screening/analyze" `
  -Headers @{ "X-User-Id" = "2"; "Content-Type" = "application/json" } `
  -Body '{"job_id":1,"candidate_id":1}'
```

> 中文乱码小坑：PowerShell 5 的 `Invoke-RestMethod` 会用 ISO-8859-1 解码中文响应。
> 如果返回值中文变乱码，改用 `Invoke-WebRequest` 取 `.Content` 再 `[System.Text.Encoding]::UTF8.GetString()`，
> 或者直接在浏览器打开 `http://127.0.0.1:8000/docs` 用 FastAPI 自带的交互文档。

---

## 九、权限设计

### 两个角色

| 角色 | 能做什么 | 不能做什么 |
|---|---|---|
| `HR`（招聘专员） | 全部：增删改职位、提交候选人、触发 AI、复核 | 无 |
| `INTERVIEWER`（面试官） | 只能查看：职位、候选人、分析结果 | 不能改任何数据、不能触发 AI、不能复核 |

### 认证方式（两种模式）

| 模式 | 身份来源 | 适用场景 |
|---|---|---|
| `header` | 请求头 `X-User-Id` | 开发调试、内网演示（向后兼容） |
| `jwt` | `Authorization: Bearer <token>` | 生产环境（`APP_ENV=production` 强制） |

判断流程：

```
请求进来
    ↓
get_current_user（读 AUTH_MODE 决定解析方式）
    ├─ jwt 模式：验签 token → 取用户ID（未登录/过期/篡改 → 401）
    └─ header 模式：读 X-User-Id 请求头（缺失 → 403）
    ↓
查 users 表拿用户对象（不存在 → 401/403；被停用 → 403）
    ↓
require_role(["HR"])：检查角色（不是 HR → 403）
```

用代码看更清楚（`deps.py`）：

```python
def require_role(allowed_roles: list[str]):
    def _checker(current_user: models.User = Depends(get_current_user)):
        if (current_user.role or "").upper() not in normalized:
            raise HTTPException(403, detail="权限不足：...")
        return current_user
    return _checker
```

用起来就是在路由上加一行：

```python
@router.post("/")
def create_job(
    job: schemas.JobCreate,
    _: models.User = Depends(require_role(["HR"])),   # 就这一行
):
    ...
```

### 两种模式的取舍（重要）

`header` 模式仍是轻量级方案：身份靠前端传一个 ID，任何人都能改，**只适合开发和内网演示**。
正因如此，`APP_ENV=production` 时启动会直接拒绝 `header` 模式（见 `config.validate_required_env`），
避免把演示方案带上生产。

`jwt` 模式是生产方案：密码用 bcrypt 哈希存储、令牌 HS256 签名、默认有效期 2 小时。
它也有已知局限，面试被问到时如实说明即可：

| 局限 | 说明 |
|---|---|
| token 存 localStorage | 存在 XSS 窃取风险；P1 可升级为 httpOnly Cookie + CSRF Token |
| 无刷新令牌 | 过期需重新登录（刻意简化） |
| 角色粒度粗 | 只有 HR / INTERVIEWER 两种角色 |
| 无密码找回 | 只能由管理员用 `init_admin.py` 重置 |

---

## 十、数据库表结构

数据库文件：`backend/recruitment.db`（SQLite，就是一个文件，用 DB Browser for SQLite 可以打开看）

### 1. users —— 用户

| 字段 | 类型 | 说明 |
|---|---|---|
| id | 整数主键 | |
| username | 字符串 | 用户名，唯一 |
| display_name | 字符串 | 显示名 |
| role | 字符串 | `HR` 或 `INTERVIEWER` |
| created_at / updated_at | 时间 | |

### 2. jobs —— 职位

| 字段 | 类型 | 说明 |
|---|---|---|
| id | 整数主键 | |
| job_title | 字符串 | 职位名称 |
| requirements | JSON | 结构化要求列表，例如 `[{"keyword":"Python","type":"必须","text":"..."}]` |

### 3. candidates —— 候选人

| 字段 | 类型 | 说明 |
|---|---|---|
| id | 整数主键 | |
| name | 字符串 | 姓名 |
| current_company | 字符串 | 当前公司 |
| resume_text | 长文本 | 简历全文 |
| status | 字符串 | 待分析 / 分析中 / 已完成 |

### 4. screening_results —— 筛选结果（核心表）

| 字段 | 类型 | 说明 |
|---|---|---|
| id | 整数主键 | |
| job_id / candidate_id | 整数 | 哪个人对哪个岗位 |
| matched | JSON | 已满足的要求（含证据） |
| unmatched | JSON | 不满足的要求 |
| insufficient | JSON | 证据不足的要求 |
| advantages / risks | 文本 | 优势 / 风险 |
| suggested_questions | JSON | 建议面试问题 |
| need_human_review | 布尔 | 是否需要人工复核（恒为 true） |
| human_decision | 字符串 | passed / pending / rejected |
| human_comment | 文本 | 复核备注 |
| ai_mode | 字符串 | live / mock / mock_fallback |
| ai_model | 字符串 | 实际用的模型名 |
| ai_error | 文本 | 失败时的错误信息 |
| knowledge_used | 布尔 | 本次是否用到了企业知识库 |

### 5. operation_logs —— 操作日志

| 字段 | 类型 | 说明 |
|---|---|---|
| operator_id / operator_role | 整数/字符串 | 谁操作的 |
| target_type / target_id | 字符串/整数 | 操作对象（job / candidate / screening_result） |
| action | 字符串 | CREATE / UPDATE / DELETE / REVIEW / ANALYZE |
| before_value / after_value | JSON | 变更前后快照 |
| result | 字符串 | SUCCESS / FAIL |

### 6. ai_run_logs —— AI 运行日志

| 字段 | 类型 | 说明 |
|---|---|---|
| candidate_id | 整数 | 分析的哪个候选人 |
| task_name | 字符串 | 任务名，如 resume_screening |
| input_summary | 文本 | 输入摘要（**已脱敏 + 截断**，不是完整简历） |
| output_result | JSON | AI 结构化输出 |
| run_status | 字符串 | SUCCESS / FAIL |
| prompt_version / model_version | 字符串 | 版本号，便于对比不同 Prompt/模型效果 |
| human_decision / human_comment | 字符串/文本 | 后续人工复核结论 |
| execution_time | 浮点 | 耗时（秒） |

### 常用的查库命令

```powershell
cd d:\35174\Desktop\F2-MVP\backend

# 看最近 10 条 AI 运行记录
.\venv\Scripts\python.exe -c "import sqlite3; c=sqlite3.connect('recruitment.db'); [print(r) for r in c.execute('select id,candidate_id,run_status,model_version,execution_time,created_at from ai_run_logs order by id desc limit 10')]"

# 看操作日志
.\venv\Scripts\python.exe -c "import sqlite3; c=sqlite3.connect('recruitment.db'); [print(r) for r in c.execute('select id,operator_id,operator_role,action,target_type,target_id,result from operation_logs order by id desc limit 10')]"
```

---

## 十一、测试与效果评估

项目里有三类"测试"，用途不同，别搞混。

### 1. 单元测试（Pytest）—— 验证代码没坏

```powershell
cd d:\35174\Desktop\F2-MVP\backend
.\venv\Scripts\python.exe -m pytest tests/test_api.py -v
```

3 条用例：

| 用例 | 验证什么 |
|---|---|
| `test_interviewer_cannot_create_job` | 面试官创建职位会 403 |
| `test_ai_analysis_success_with_mock` | Mock 模式下 AI 分析成功返回 |
| `test_ai_failure_returns_degraded_and_logs_fail` | AI 失败时返回降级 + 落 FAIL 日志 |

**重要设计**：测试用临时数据库（`tmp_path`）+ 依赖覆盖，**不会污染你的 `recruitment.db`**。

### 2. 验收脚本（PowerShell）—— 验证业务规则

```powershell
cd d:\35174\Desktop\F2-MVP\backend
.\test_permission_matrix.ps1      # 15 项权限检查
.\test_privacy_fallback.ps1       # 23 项隐私 + 兜底检查
```

这两个脚本会**自己起临时服务**（用不同端口），跑完自动清理。
它们不只断言状态码，还会对比"操作前后数据有没有变"，以此证明越权真的被拦住了。

### 3. 效果评估脚本 —— 量化效果

```powershell
# 简历解析能力（干净样本 20 份）
.\venv\Scripts\python.exe tests\eval_resume_parser.py

# 简历解析能力（劣化难样本 27 份：拍照、印章、水印、扫描件等）
.\venv\Scripts\python.exe tests\eval_resume_parser_hard.py

# AI 结论与人工标注的一致性（消耗真实 API 额度）
.\venv\Scripts\python.exe tests\eval_ai_consistency.py --detail
```

已知的实测结果：

| 指标 | 结果 |
|---|---|
| 简历解析综合成功率（47 份样本） | 99.3% |
| 其中难样本集（27 份） | 98.8%（文本 100%、姓名 100%、公司 96.3%） |
| AI 结论一致性（60 项标注，三分类） | 81.7% |
| AI 结论一致性（60 项标注，二分类） | 93.3% |
| 单份简历 AI 分析耗时 | 约 2.5 ~ 3.4 秒 |

> **诚实提示**：这些样本是程序合成的劣化样本，不是真实投递简历，
> 且标注由单人完成、未做双人交叉校验（Cohen's Kappa）。
> 所以对外表述应写「评估集实测」，不能写成「线上准确率」。

---

## 十二、用 Docker 部署

### 12.1 前提

- 装好 Docker Desktop，并确认它正在运行（托盘图标是绿的）
- 在 `backend` 目录准备好 `.env`

### 12.2 启动

```powershell
cd d:\35174\Desktop\F2-MVP
docker compose up -d --build
```

### 12.3 验证

```powershell
docker compose ps                                    # 状态应为 healthy
Invoke-RestMethod http://127.0.0.1:8000/             # 应返回 status: ok
```

### 12.4 数据存在哪

`docker-compose.yml` 里做了目录挂载：

```yaml
volumes:
  - ./data:/app/data
environment:
  DB_PATH: /app/data/app.db
```

也就是说：**容器里的数据库文件被映射到宿主机 `F2-MVP\data\app.db`**。
容器删了重建，数据还在。

> 为什么挂目录而不是直接挂文件？
> 因为宿主机上如果 `app.db` 文件不存在，Docker 会自动创建一个**同名目录**，然后容器启动就失败。
> 挂目录 + 环境变量指定路径，第一次启动也不会出问题。

### 12.5 一个必须知道的坑

**容器和你本地的数据库是两套数据。**

| 你访问的地址 | 连的是哪个库 |
|---|---|
| 宿主机直接跑 `run.py` → `127.0.0.1:8000` | `backend/recruitment.db` |
| 容器映射出来 → `localhost:8000` | `data/app.db` |

如果宿主机后端和容器同时占 8000 端口，会冲突。Windows 通常优先命中宿主机进程，
所以你会看到"容器在跑，但数据是本地库的"。

解决办法：验证容器时先停掉本地 `run.py`。

### 12.6 容器里初始化用户

新建的容器数据库是空的，`users` 表没有记录，所有请求都会 403。需要先插两个用户：

```powershell
docker compose exec -T api python -c "from app.database import SessionLocal; from app import models; db=SessionLocal(); db.add_all([models.User(username='hr_demo', display_name='HR演示', role='HR'), models.User(username='interviewer_demo', display_name='面试官演示', role='INTERVIEWER')]); db.commit(); print('done')"
```

---

## 十三、常见问题 FAQ

### Q1：页面中文全是乱码

**原因**：用了 `python -m http.server`，响应头没带 `charset=utf-8`，浏览器按 GBK 解码。

**解决**：用项目的 `frontend/serve.py` 启动，不要用 `http.server`。

### Q2：`error code: 403 - insufficient_quota` 或 `Free quota exhausted`

**原因**：大模型账户的免费额度用完了。

**解决**（二选一）：
1. 去控制台充值，或关闭"仅用免费额度"模式
2. 打开 `.env` 把 `USE_MOCK_AI=true`，先用模拟模式跑通演示

### Q3：分析一直失败但是页面没报错？

**看 `ai_error` 字段**。系统设计是"失败不崩"，所以错误被记录在数据库里而不是弹窗给你。

```powershell
.\venv\Scripts\python.exe -c "import sqlite3; c=sqlite3.connect('recruitment.db'); [print(r) for r in c.execute('select id,ai_mode,ai_error from screening_results order by id desc limit 3')]"
```

### Q4：端口 8000 被占用

```powershell
# 查是谁占了
Get-NetTCPConnection -LocalPort 8000 | Select-Object OwningProcess
# 干掉它（把 PID 换成上面查到的）
Stop-Process -Id <PID>
```

### Q5：上传图片识别很慢 / 第一次特别慢

**正常**。第一次要加载 OCR 模型（几十 MB），大约 5 秒；之后单张图约 2 秒。

### Q6：上传 PDF 提示"没有提取到文字"

**原因**：这是扫描版 PDF，里面是图片不是文字层。

**解决**：系统会自动兜底——把 PDF 页面渲染成图片走 OCR。如果还是失败，说明图片质量太差，建议直接上传原始图片或手动粘贴文本。

### Q7：改了 `.env` 但没生效

**原因**：`.env` 只在进程启动时读一次。

**解决**：重启后端。如果用的是 `run.py`（带热重载），改 `.env` 不会触发重载，必须手动重启。

### Q8：前端看不到新加的功能

**原因**：浏览器缓存了旧的 HTML。

**解决**：Ctrl + F5 强制刷新。`serve.py` 已加 `no-store` 头，正常刷新后不会再出现。

### Q9：`MODEL_NAME` 填了但前端徽章显示的还是旧模型

**检查**：`screening.py` 里 `MODEL_VERSION = os.getenv("MODEL_NAME", "qwen-plus")`。
它读的是**环境变量**，不是硬编码。如果显示不对，说明 `.env` 没生效或没重启。

### Q10：可以换成别的大模型吗？

**可以**。只要供应商兼容 OpenAI 协议（绝大多数都兼容），改两个配置就行：

```ini
LLM_API_URL=https://你的供应商/v1/chat/completions
LLM_API_KEY=你的密钥
MODEL_NAME=模型名
```

代码一行都不用改，因为 `ai_service.py` 里已经做了协议抽象。

---

## 十四、这个项目的技术亮点

如果要用这个项目面试或写简历，这几点是真正有含量的（不是堆名词）。

### 1. AI 输出治理（最核心）

不是"调个 API 打印结果"，而是设计了一整套约束机制：

- **三分类**：满足 / 不满足 / 证据不足，避免非黑即白的错误判断
- **强制引用原文**：每条结论必须贴证据，杜绝编造
- **强制人工复核**：`need_human_review` 恒为 true，AI 不越权
- **Pydantic 校验 + 重试**：AI 输出不可靠时自动重试，4xx 快速失败不浪费额度
- **降级兜底**：失败返回结构化降级结果，不是 500

### 2. 可观测性

两张日志表分工明确：

- `OperationLog` 记录**人**的写操作，含变更前后快照
- `AIRunLog` 记录**AI**的运行，含模型版本、Prompt 版本、耗时、输入摘要（脱敏）

这让 badcase 回溯、Prompt 版本对比、成本分析都成为可能。

### 3. 隐私保护

- 送模型前对手机号/邮箱做掩码（`138****1234`）
- 列表接口只返回简历前 100 字
- 日志只存脱敏摘要（50 字），不落简历明文

### 4. 多格式简历解析

- PDF：先提取文字层，无文字层则渲染成图走 OCR
- Word：读段落 + 表格（表格按"字段 | 值"拼接）
- 图片：本地 OCR（不联网、不花钱）

### 5. 模型可切换

基于 OpenAI 兼容协议做抽象，通义千问 ↔ DeepSeek 改配置即可切换，业务代码零改动。

### 6. 测试与量化

- 3 条 Pytest（隔离数据库，不污染业务数据）
- 15 项权限矩阵 + 23 项隐私兜底验收脚本
- 47 份简历解析评估集 + 60 项 AI 一致性标注集

---

## 附：一句提醒

这个项目目前是**单机演示定位**，有几处是刻意简化过的：

| 简化点 | 生产环境应该怎么做 |
|---|---|
| 身份靠 `X-User-Id` 头 | 换成 JWT / OAuth2 + 密码登录 |
| SQLite 单文件数据库 | 换 PostgreSQL / MySQL |
| 知识库检索靠关键词匹配 | 换向量检索（Embedding + 向量库） |
| 单实例、无并发控制 | 加任务队列（Celery / RQ）处理批量分析 |

面试被问到"这个方案有什么问题"时，主动说出这些，比被追问出来更能体现你真的理解系统边界。

---

**文档结束。有任何看不懂的地方，从「五、项目是怎么工作的」和「七、小白扫盲」重新看一遍会顺很多。**