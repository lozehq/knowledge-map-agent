# 新视界Agent - 架构设计文档

> **最后更新**: 2026-05-13 (与实际代码同步;React 重构合并后)

## 技术栈

- **后端**: FastAPI (Python 3.11+) + SQLAlchemy asyncio + aiosqlite/SQLite (WAL 模式)
- **前端**: React 18 + Vite 5 + React Context (auth/settings) + React Router 6 (HashRouter)
- **认证**: JWT access token (15min, in-memory) + Refresh token (HttpOnly cookie, 7day rotation + reuse detection)
- **限流 & 可观测性**: slowapi (端点级 rate-limit) + OpenTelemetry (KM_OTEL_ENABLED=1, OTLP HTTP) + 自建 trace_events / tool_health 表
- **后台任务**: Node 18 subprocess (`workers/generation_worker.mjs`) + 每用户 asyncio.Queue 串行调度 + checkpoint 可恢复
- **部署**: PM2 (km-chat-backend) + Nginx (静态 + 反代) + 反爬侧车 docker-compose (proxy-pool / SearxNG / ymicp)

> **2026-05 重构说明**: 前端从 Vue 3 + Pinia 整体重写为 React 18 + Context (commit 1-7).
> Vue 源码已下线, prod 无 Vue runtime; Vue 整仓快照保存在 `备份/` (gitignored) 仅作回查用。
> `LEGACY.md` 描述的另一代 vanilla JS legacy (根 `index.html` + `js/*.js`) 仍在 nginx fallback 路径上服务,
> 等待按其 checklist 清理。

## 目录结构

```
【知识地图】/
├── backend/                      # FastAPI 后端
│   ├── app/
│   │   ├── main.py               # FastAPI 入口 + lifespan + StaticFiles 挂载 + 安全 header
│   │   ├── config.py             # 环境变量 + API_SOURCES 加载 + JWT/RAG/SSRF 配置
│   │   ├── database.py           # SQLAlchemy async + WAL + additive migrations (+ Alembic)
│   │   ├── models/               # SQLAlchemy ORM (10 个表)
│   │   │   ├── user.py
│   │   │   ├── refresh_token.py        # Phase D 2026-05-08 rotation + reuse detection
│   │   │   ├── generation.py           # 含 status/stream_text/share_token/orchestrator 等 11 个新列
│   │   │   ├── generation_runtime.py   # GenerationCheckpoint + GenerationTraceEvent
│   │   │   ├── evidence.py             # R3++ Two-Phase corpus
│   │   │   ├── chat.py                 # ChatSession + ChatMessage (含 summary/usage)
│   │   │   ├── kb.py                   # KnowledgeBase + Document + Chunk
│   │   │   ├── tool_execution.py       # 工具调用日志 + 结果缓存
│   │   │   ├── tool_health.py
│   │   │   └── model_health.py
│   │   ├── routers/              # API 路由 (11 个 router, 见 § API 设计)
│   │   │   ├── auth.py           # /api/auth/login | /me | /refresh | /logout
│   │   │   ├── proxy.py          # /api/proxy (SSE LLM 转发)
│   │   │   ├── sources.py        # /api/sources (+ /test /list-models /configured admin)
│   │   │   ├── generations.py    # /api/generations CRUD + public_router (/api/share/:token)
│   │   │   ├── chat.py           # /api/chat/* 会话+消息+SSE+文件上传 (2000+ 行,含 ReAct 循环)
│   │   │   ├── jobs.py           # /api/jobs/* 创建/快照/SSE/取消/恢复/checkpoint/trace/pdf
│   │   │   ├── skills.py         # /api/skills
│   │   │   ├── kb.py             # /api/kb/* CRUD + upload + query
│   │   │   ├── tools.py          # /api/tools/execute, /schemas
│   │   │   ├── evidence.py       # /api/evidence/:job_id (Two-Phase corpus)
│   │   │   └── ops.py            # /api/ops/* 运维状态
│   │   ├── schemas/              # Pydantic 请求 schema (auth/chat/jobs;其余路由 inline)
│   │   ├── services/             # 业务逻辑层 (19 个)
│   │   │   ├── ai_proxy.py             # OpenAI 兼容转发 + SSE + Responses API 适配
│   │   │   ├── auth_service.py         # JWT + refresh rotation + reuse detection
│   │   │   ├── query_advisor.py        # 2026-05-08 从 chat_planner.py 重命名 (Bug #10)
│   │   │   ├── history_summarizer.py   # 滑动窗口历史摘要
│   │   │   ├── job_runner.py           # 后台任务执行器 (Node subprocess + per-user queue)
│   │   │   ├── job_broadcaster.py      # SSE 广播 (每 jobId 多订阅者)
│   │   │   ├── skill_loader.py         # SKILL.md 文件加载器 + frontmatter parser
│   │   │   ├── mcp_bridge.py           # MCP 协议桥接 (fastmcp)
│   │   │   ├── vector_store.py         # RAG 向量存储 + 检索 (默认 BAAI/bge-m3)
│   │   │   ├── document_parser.py      # PDF/DOCX/XLSX 解析 (PyMuPDF/python-docx/openpyxl)
│   │   │   ├── pdf_export.py           # HTML → PDF (headless Chromium)
│   │   │   ├── model_catalog.py        # 模型清单 + 校验
│   │   │   ├── model_health.py         # 模型健康度跟踪
│   │   │   ├── source_tester.py        # 数据源探测
│   │   │   ├── observability.py        # OpenTelemetry 初始化
│   │   │   ├── rate_limit.py           # slowapi limiter 实例
│   │   │   ├── sse_utils.py            # SSE heartbeat 包装
│   │   │   ├── tool_execution_logger.py
│   │   │   ├── downloads.py            # 文件下载服务
│   │   │   └── tools/                  # 联网工具实现 (16 个 + registry + tool_runtime)
│   │   │       ├── registry.py         # 工具注册表 + schema 导出
│   │   │       ├── tool_runtime.py     # 共享运行时 utilities + policy
│   │   │       ├── web_search.py       # SearxNG + 4 fallback (bing/sogou/360/baidu)
│   │   │       ├── fetch_url.py        # URL 抓取 + SSRF 防护
│   │   │       ├── wechat_search.py    # 微信公众号搜索
│   │   │       ├── wechat_fetch.py     # 公众号原文 (Sogou 跳转解析)
│   │   │       ├── kb_query.py         # 知识库检索
│   │   │       ├── calculate.py        # 表达式安全求值
│   │   │       ├── get_current_time.py # Asia/Shanghai 时间
│   │   │       ├── list_skills.py      # 技能列表
│   │   │       ├── load_reference.py   # 加载 skill references
│   │   │       ├── policy.py           # 政策文件抓取
│   │   │       ├── evidence.py         # Two-Phase 证据查询
│   │   │       ├── generate_pptx.py    # python-pptx PPT 生成
│   │   │       ├── aiqicha_lookup.py   # 爱企查
│   │   │       ├── qcc_lookup.py       # 企查查
│   │   │       ├── xiaolanben_lookup.py # 小蓝本 (eid 32 位)
│   │   │       └── enscan_lookup.py    # 调本地 enscan.exe HTTP API
│   │   └── middleware/
│   │       └── auth.py           # JWT 验证 + 用户缓存 (cachetools LRU+TTL)
│   ├── static/                   # /static 挂载: fonts/woff2 (替代被墙的 Google Fonts CDN)
│   ├── .env.example              # 环境变量模板
│   └── requirements.txt          # Python 依赖 (pin 注释见文件)
│
├── frontend/                     # React 18 前端 (2026-05 重构)
│   ├── src/
│   │   ├── main.jsx              # 入口 + CSS 层次导入 (tokens→app→pages→extras→rich→anim)
│   │   ├── App.jsx               # HashRouter + AuthProvider + SettingsProvider + ProtectedRoute
│   │   ├── api/                  # 底层 API client
│   │   │   ├── client.js         # axios + 内存 access token + refresh single-flight + 5xx retry
│   │   │   └── auth.js           # login/logout/refresh/me 封装
│   │   ├── state/                # React Context 全局状态 (替代 Pinia)
│   │   │   ├── auth.jsx          # user + hydrated + login/logout + BroadcastChannel 多 tab 同步
│   │   │   └── settings.jsx      # theme/accent/density/font + localStorage 持久化
│   │   ├── hooks/
│   │   │   ├── useApi.jsx        # GET + retry + loading/error
│   │   │   └── useSSE.jsx        # Bearer-authed SSE (fetch+ReadableStream, 绕开 EventSource 限制)
│   │   ├── pages/                # 9 个路由页面 (替代 Vue views/)
│   │   │   ├── LoginPage.jsx
│   │   │   ├── HomePage.jsx              # 方案生成入口 (4 模板: map/concept/impl/enterprise)
│   │   │   ├── ResultPage.jsx            # 流式结果 + iframe srcdoc 渲染
│   │   │   ├── HistoryPage.jsx
│   │   │   ├── ChatPage.jsx              # AI 聊天 (含工具循环 UI)
│   │   │   ├── SharePage.jsx             # 公开分享页 (无需登录)
│   │   │   ├── SkillsPage.jsx
│   │   │   ├── KbPage.jsx
│   │   │   └── SourceProbePage.jsx       # admin: 数据源探测
│   │   ├── components/
│   │   │   ├── AuthedLayout.jsx          # 登录后页面外壳 (含 FloatingNav)
│   │   │   ├── MarkdownView.jsx          # marked + dompurify
│   │   │   ├── Icon.jsx
│   │   │   ├── PlaceholderPage.jsx
│   │   │   └── RuntimePanel.jsx
│   │   ├── _proto_jsx/           # 设计包搬来的 React 原型 (pages/ 通过 props 接 backend)
│   │   │   ├── app-main.jsx | app-core.jsx | app-chat.jsx | app-pages.jsx | app-extras.jsx
│   │   │   ├── rich-blocks.jsx | tweaks-panel.jsx | icons.jsx
│   │   ├── _design_drafts/       # 设计草稿 (dev 路由 /__designs/* 才用, prod 不可达)
│   │   │   └── agent-runtime/    # Atelier/Ritual/MissionControl/CopilotRunway/NeuralGraphCanvas
│   │   ├── utils/                # Adapter 层: 桥接 Vue 时代 services/ → React UI
│   │   │   ├── chatAdapters.js           # SSE 事件 → UI state reducer
│   │   │   ├── homeAdapters.js | historyAdapters.js | resultAdapters.js
│   │   │   ├── runtimeAdapters.js | skillsAdapters.js | kbAdapters.js
│   │   │   ├── sourceProbeAdapters.js | authAdapters.js
│   │   │   ├── chatExport.js | clipboard.js
│   │   ├── services/             # 业务服务 (Vue 时代沿用, Node worker 也 import)
│   │   │   ├── api.js | generation.js | genApi.js | genPrompts.js | genTemplates.js
│   │   │   ├── genInject.js | jsonRepair.js | generationPolicy.js
│   │   │   ├── enterpriseCoverage.js | enterpriseFallback.js
│   │   │   ├── enterpriseSearchPlan.js | enterpriseSourceAudit.js
│   │   │   └── panoramaPlan.js | panoramaTruncate.js
│   │   ├── lib/
│   │   │   ├── authFetch.js              # 带 401 处理的 fetch
│   │   │   └── fileExtract.js
│   │   ├── styles/               # 6 层 CSS (tokens-based, [data-theme]/[data-accent] 驱动)
│   │   │   ├── tokens.css | app.css | pages.css | extras.css | rich-blocks.css | animations.css
│   │   └── templates/                    # 结果模板 HTML (Node worker 也 fs.readFileSync 读)
│   ├── dist/                     # Vite 构建产物 (backend 挂载 /dist, 2026-05-04 cutover)
│   ├── test/                     # node:test 契约测试
│   ├── vite.config.js
│   └── package.json              # name="km-chat-frontend" version="2.0.0-redesign"
│
├── workers/                      # Node.js 后台 worker
│   └── generation_worker.mjs     # 主生成 worker (subprocess, NDJSON 协议)
│
├── scripts/                      # 部署 / 测试 / 推送 脚本 (70+ 一次性,逐渐归档)
│   ├── kmctl.py                  # 主 CLI wrapper
│   ├── _deploy*.py | _push*.py | _e2e_test.py | _full_regression_test.py
│   └── check_health.py | _test_*.py
│
├── deploy/                       # 反爬基础设施 (R6, 2026-04-28)
│   ├── docker-compose.scrape-stack.yml  # proxy-pool :5010 + SearxNG :8888 + ymicp :16181
│   ├── nginx.conf.example | M6_NGINX_STATIC.md | README.md
│
├── captcha_service/              # 点选验证码识别 (YOLO + Siamese, 外部 repo 集成预留)
├── skills/                       # 技能定义 (SKILL.md + assets, skill_loader 动态加载)
├── templates/                    # 共享 HTML 模板 (legacy 时代沿用)
├── tools/                        # 外部子项目 (enscan / icp_query / qcc_auth) — gitignored
├── dist/                         # legacy — Vue 时代构建产物, 2026-05-04 后不再服务, 保留作回滚
├── newshijie.db                  # SQLite DB (WAL 模式, .gitignore)
├── ecosystem.config.js           # PM2 配置 (单 app: km-chat-backend, port 8001)
├── start-all.sh                  # 阿里云 ECS 一键部署 (镜像源/依赖/.env/pm2)
├── install.sh / install-deps.sh
├── ARCHITECTURE.md               # 本文档
├── CHAT_ARCHITECTURE.md          # Chat 模块设计 (与本文档重叠;本文档为准)
├── AGENTS.md                     # Trellis / AI 助手协作规则
└── LEGACY.md                     # 旧版 vanilla JS 资产清理说明
```

## 数据库设计 (SQLite)

> 完整字段以 `backend/app/models/*.py` 为准。这里仅列各表的形状 + 关键演进列。
> Schema 演进策略: SQLite 走 `database.py:_MIGRATIONS` 增量加列 (additive-only);
> 破坏性改动用 Alembic (2026-05-08 Phase E1 引入)。

```sql
-- 用户表
CREATE TABLE users (
    id INTEGER PRIMARY KEY,
    username VARCHAR(50) UNIQUE NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    role VARCHAR(20) DEFAULT 'user',      -- admin / user
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Refresh token (Phase D 2026-05-08): rotation + reuse detection
CREATE TABLE refresh_tokens (
    id INTEGER PRIMARY KEY,
    jti VARCHAR(64) UNIQUE NOT NULL,      -- JWT ID, rotate 时换新 jti
    user_id INTEGER REFERENCES users(id),
    rotated_from VARCHAR(64),             -- 旧 jti, reuse detection 用 (同 jti 又被用 → 撤销整条 chain)
    revoked BOOLEAN DEFAULT FALSE,
    expires_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 生成记录 (含后台 job 全生命周期, R3++ → R4 演进)
CREATE TABLE generations (
    id INTEGER PRIMARY KEY,
    user_id INTEGER REFERENCES users(id),
    input_text TEXT,
    template_type VARCHAR(30),                  -- report/panorama/apidoc/disclosure/enterprise/contract
    model_used VARCHAR(100),
    source_idx INTEGER NOT NULL DEFAULT 0,
    result_html TEXT,
    tokens_used INTEGER DEFAULT 0,
    duration_ms INTEGER DEFAULT 0,
    -- R3++ 2026-04-26: 公开分享
    share_token VARCHAR(32) UNIQUE,             -- secrets.token_urlsafe(16) ≈ 22 字符 96 bits
    -- R3++ 2026-04-26: 后台异步 job 字段 (status: queued/running/done/degraded_done/failed)
    status VARCHAR(16) NOT NULL DEFAULT 'done',
    progress VARCHAR(120) NOT NULL DEFAULT '',
    stream_text TEXT NOT NULL DEFAULT '',       -- LLM content 累积
    think_text TEXT NOT NULL DEFAULT '',        -- 推理流单独存
    error_msg VARCHAR(500) NOT NULL DEFAULT '',
    started_at DATETIME,
    completed_at DATETIME,
    -- R3++ 2026-04-27: 联网工具开关
    enable_tools BOOLEAN NOT NULL DEFAULT FALSE,
    -- R4 2026-05-02: 6-dim orchestrator-worker 并行 (vs 单 SEARCHER)
    orchestrator BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Job runtime: checkpoint 让 pm2 重启 / 用户 resume 时能从中间恢复
CREATE TABLE generation_checkpoints (
    id INTEGER PRIMARY KEY,
    job_id INTEGER REFERENCES generations(id),
    phase VARCHAR(32),                          -- generation / orchestrator / tool_loop / ...
    agent_id VARCHAR(80),                       -- main / agent_basic / agent_business / ...
    round_index INTEGER,
    messages_json TEXT,                         -- 上下文消息 + 工具结果 (≤1.5MB)
    partial_output TEXT,
    evidence_ids_json TEXT,
    model VARCHAR(120),
    source_idx INTEGER,
    input_hash VARCHAR(80),
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- Job runtime: 细粒度 trace event (worker 每轮 LLM/工具调用都写一条)
CREATE TABLE generation_trace_events (
    id INTEGER PRIMARY KEY,
    job_id INTEGER REFERENCES generations(id),
    phase VARCHAR(32),
    agent_id VARCHAR(80),
    span_type VARCHAR(40),                      -- tool_call/tool_result/model_round/event/job/fallback
    name VARCHAR(120),
    status VARCHAR(24),                         -- ok/error/degraded/started/cancelled
    round_index INTEGER,
    tool_call_id VARCHAR(120),
    tool_name VARCHAR(80),
    latency_ms INTEGER,
    source_idx INTEGER,
    error_code VARCHAR(80),
    message VARCHAR(500),
    meta_json TEXT,                             -- 截断到 20k
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- R3++ 2026-04-27: Two-Phase Pipeline 的证据语料库 (详见 models/evidence.py)
CREATE TABLE evidence (
    id INTEGER PRIMARY KEY,
    job_id INTEGER REFERENCES generations(id),
    -- source_url / content / 检索元信息 / verified 标记 (字段见 models/evidence.py)
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 聊天会话 (含 P4 滑动窗口摘要 + R3++ active_kb + 软归档)
CREATE TABLE chat_sessions (
    id INTEGER PRIMARY KEY,
    user_id INTEGER REFERENCES users(id),
    title VARCHAR(200),
    model VARCHAR(100),
    source_idx INTEGER DEFAULT 0,
    skill_id VARCHAR(100),
    last_skill_id VARCHAR(80) NOT NULL DEFAULT '',
    summary TEXT NOT NULL DEFAULT '',           -- 历史摘要压缩
    summary_until_msg_id INTEGER NOT NULL DEFAULT 0,
    active_kb_ids JSON,                         -- 关联的知识库 ID
    is_archived BOOLEAN NOT NULL DEFAULT FALSE, -- 软归档 (idx: user_id, is_archived)
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP
);

-- 聊天消息 (含推理流单独列 + token 用量)
CREATE TABLE chat_messages (
    id INTEGER PRIMARY KEY,
    session_id INTEGER REFERENCES chat_sessions(id),
    role VARCHAR(20),                           -- user/assistant/system/tool
    content TEXT,
    reasoning_content TEXT,                     -- P1-2: 推理 thinking 流独立列, 与 content 解耦
    tool_calls TEXT,                            -- JSON
    tool_call_id VARCHAR(100),
    usage JSON,                                 -- prompt/completion/total tokens + cost
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 工具调用日志 (chat + job 共用, 审计 + 限速分析, 详见 models/tool_execution.py)
CREATE TABLE tool_execution_logs (
    id INTEGER PRIMARY KEY,
    user_id INTEGER REFERENCES users(id),
    session_id INTEGER,                         -- chat session 或 generation id
    tool_name VARCHAR(80),
    -- 入参 / 出参 / 状态 / 耗时
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 工具结果缓存 (按 inputs hash 去重重复调用)
CREATE TABLE tool_result_cache (
    id INTEGER PRIMARY KEY,
    cache_key VARCHAR(120) UNIQUE,              -- UniqueConstraint by ORM (sqlite_autoindex)
    tool_name VARCHAR(80),
    result_json TEXT,
    expires_at TIMESTAMP,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 工具健康度 (success_rate / 上次错误 / 是否健康)
CREATE TABLE tool_health (
    id INTEGER PRIMARY KEY,
    tool_name VARCHAR(80) UNIQUE,
    success_rate INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 模型健康度
CREATE TABLE model_health (
    id INTEGER PRIMARY KEY,
    source_idx INTEGER,
    model VARCHAR(120),
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 知识库
CREATE TABLE knowledge_bases (
    id INTEGER PRIMARY KEY,
    user_id INTEGER REFERENCES users(id),
    name VARCHAR(100),
    description TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- 知识库文档 + 向量化分块 (详见 models/kb.py)
CREATE TABLE kb_documents (
    id INTEGER PRIMARY KEY,
    kb_id INTEGER REFERENCES knowledge_bases(id),
    filename VARCHAR(255),
    content_hash VARCHAR(64),
    chunk_count INTEGER,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE kb_chunks (
    id INTEGER PRIMARY KEY,
    kb_id INTEGER REFERENCES knowledge_bases(id),
    document_id INTEGER REFERENCES kb_documents(id),
    content TEXT,
    embedding BLOB,                             -- 默认 BAAI/bge-m3 (SiliconFlow source_idx=0)
    chunk_index INTEGER,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
```

## API 设计 (实际实现)

```
# 认证 (Phase D 2026-05-08: access in-memory + refresh rotation)
POST   /api/auth/login            # 登录 → JWT access (15min) + Set-Cookie km_refresh (HttpOnly)
GET    /api/auth/me               # 当前用户信息 (高频, 限流 120/min)
POST   /api/auth/refresh          # 用 cookie 换新 access (rotation + reuse detection, 30/min)
POST   /api/auth/logout           # 撤销 refresh + 清 cookie (30/min)

# AI 代理 + 数据源
GET    /api/sources               # 可用 API 源列表 (脱敏, 不含 key)
POST   /api/proxy                 # AI API 转发 (SSE) — 多 source 切换 + model alias + Responses API 适配
POST   /api/sources/test          # admin: 测试某 source 连通性
POST   /api/sources/list-models   # admin: 列出 source 支持的模型
GET    /api/sources/configured    # admin: 查 .env 配置状态

# 方案生成 (legacy 同步路径)
GET    /api/generations           # 历史记录列表
GET    /api/generations/:id       # 单条记录
POST   /api/generations           # 保存生成结果
DELETE /api/generations/:id       # 删除记录
POST   /api/generations/:id/share # 生成分享 token
GET    /api/share/:token          # 公开访问 (无需登录, public_router)

# 后台任务 (R3++ 异步路径, 主流入口)
POST   /api/jobs                  # 创建后台任务 → {jobId, status:queued, queuePos}  (限流 20/min)
GET    /api/jobs/:id              # 任务状态快照
GET    /api/jobs/:id/stream       # SSE 任务进度流 (15s heartbeat, 防 nginx 60s 超时)
POST   /api/jobs/:id/cancel       # 取消任务 (SIGTERM 子进程或 UPDATE 排队中)
POST   /api/jobs/:id/resume       # 恢复 failed 但有 checkpoint/evidence 的任务
POST   /api/jobs/:id/checkpoint   # worker 写检查点 (内部用, best-effort)
POST   /api/jobs/:id/trace        # worker 写 trace event (内部用)
GET    /api/jobs/:id/trace        # 列 trace events (支持 since_id 增量 tailing + filter)
GET    /api/jobs/:id/checkpoints  # 列 checkpoints (用于 resume UI)
POST   /api/jobs/pdf              # 任意 HTML → PDF (headless Chromium)
GET    /api/jobs/:id/pdf          # 下载完成 job 的 PDF
POST   /api/jobs/parse-document   # 上传合同/PDF 提取文本 (≤20MB, contract 模板用)

# 聊天 (含 SSE 流 + 工具循环 + RAG + 文件上传)
GET    /api/chat/sessions         # 会话列表 (默认过滤 is_archived=0)
POST   /api/chat/sessions         # 创建会话
GET    /api/chat/sessions/:id     # 会话详情
PUT    /api/chat/sessions/:id     # 更新会话 (含 archive 翻转)
DELETE /api/chat/sessions/:id     # 删除会话
GET    /api/chat/sessions/:id/messages  # 消息历史
POST   /api/chat/send             # 发送消息 (SSE: content/think/tool_call/tool_result/usage)
POST   /api/chat/upload           # 文件上传 (PDF/DOCX/XLSX/img → 解析 + 多模态)
# (其余子路径见 backend/app/routers/chat.py)

# 技能 (skills/*/SKILL.md 动态加载)
GET    /api/skills                # 技能列表
GET    /api/skills/:id            # 技能详情

# 知识库
GET    /api/kb/list               # 知识库列表
POST   /api/kb                    # 创建知识库
DELETE /api/kb/:id                # 删除知识库
POST   /api/kb/upload             # 上传文档 (异步分块 + embedding)
POST   /api/kb/query              # 语义检索 (kb_query 工具也走这里)

# 工具
GET    /api/tools/schemas         # 工具 JSON Schema (OpenAI function calling 格式)
POST   /api/tools/execute         # 执行工具 (直接调用, 非聊天链路)

# Two-Phase 证据语料
GET    /api/evidence/:job_id      # 列出某 job 抓到的所有 evidence

# 运维
GET    /api/ops/*                 # 运维状态 endpoint (具体见 routers/ops.py)
```

## 部署

```bash
# 后端 (PM2) — 单 app, 走 ecosystem.config.js (port 8001)
pm2 start ecosystem.config.js

# 前端构建 — 输出到 frontend/dist/ (2026-05-04 cutover 后)
cd frontend && npm run build

# 后端 main.py 把 frontend/dist/ 挂载到 /dist/ (StaticFiles, html=True)
# 旧 dist/ (项目根) 是 Vue 时代构建产物, 保留作为回滚, 不再服务

# 反爬侧车 (可选, 提升数据源稳定性 — 见 deploy/README.md)
docker-compose -f deploy/docker-compose.scrape-stack.yml up -d
# → proxy-pool :5010 + SearxNG :8888 + ymicp (ICP 备案) :16181

# 阿里云 ECS 一键部署 (含国内镜像源 + venv + chromium + pm2 + .env 交互)
bash start-all.sh
```

### Nginx 路由

- `/api/*` → 反代到 127.0.0.1:8001 (FastAPI)
- `/dist/*` → 静态 (frontend/dist, 含 Vite hashed assets immutable cache 1y)
- `/static/*` → 静态 (backend/static/fonts/*.woff2, 替代 Google Fonts)
- `/` → fallback 到根 `index.html` (legacy vanilla JS SPA, 详见 `LEGACY.md`)

### 关键运维注意

- **pm2 watch=false**: 早期 `watch: ['serve.py']` 触发 30x 重启风暴, 改为显式 `pm2 restart km-chat-backend`
- **UVICORN_RELOAD=0**: PM2 + uvicorn 双层 reload 会冲突, prod 两层都关闭
- **遗孤清理**: lifespan 启动时调 `job_runner.mark_orphan_running_as_failed()` 把上一轮 status='running' 的任务按 checkpoint 决定 requeue 或 fail
- **路径**: 生产部署目录 `/opt/knowledge-map-agent`, venv 在 `backend/.venv`, 新增依赖必须手动 ssh `pip install -r requirements.txt`

