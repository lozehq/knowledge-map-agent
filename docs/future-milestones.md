# 未做的优化 — Milestone 列表

> 2026-05-08 深度评审 + 2 周冲刺 + Phase E1/E2/E3 完成后, 仍有 5 个优化项
> 因工作量 / 部署依赖 / 决策门 单独 milestone 推进. 本文档给每项的:
>   - 现状代码位置
>   - 估时与阻塞原因
>   - 推荐方案
>   - 增量迁移路径

---

## M1 — 前端 TypeScript 全量迁移 (Bug #13 后半)

### 现状
- 9 个 page (~2505 行 jsx) + components / hooks / lib / utils / api / state / services 全部 .js / .jsx
- ESLint 已装 (Phase E2), baseline 49 warnings, 0 errors
- 缺类型保护: page 组件 props 形状靠运行时探测, adapter 层用 jsdoc 注释意图但不强制

### 估时: 2-3 周 (全量), 1 周 (核心层 only)

### 阻塞
1. 写所有类型声明 — `frontend/src/utils/*Adapters.js` 9 文件已经隐含 schema, 适合先转
2. 第三方依赖类型: react-router-dom / axios / marked / dompurify 都有 @types, 简单
3. `pdfjs-dist` / `mammoth` / `exceljs` 类型质量参差, 需要本地补 .d.ts

### 推荐方案 (增量)
1. **Step 1 (1 天)**: 装 typescript + @types/react + @types/react-dom + @types/node, 加 tsconfig.json (allowJs=true 让 jsx 与 tsx 共存)
2. **Step 2 (3 天)**: 转 utils/*Adapters.js → *Adapters.ts (这层是纯函数, 零运行时风险)
3. **Step 3 (3 天)**: 转 api/ + state/ + hooks/ → ts/tsx
4. **Step 4 (1 周)**: 转 pages/ → tsx, 一页一 PR
5. **Step 5 (1 天)**: tsconfig.allowJs=false, 强制全 TS

### 不在本 sprint 做的原因
- 数千行类型声明工作机械, 但需要持续 review 确保不引入运行时差异
- 同时改 .jsx → .tsx 会导致大量 git diff, 不利与其他 sprint 并行

---

## M2 — RAG 性能 (vector_store.py 换专门向量库)

### 现状
- `backend/app/services/vector_store.py` 296 行
- 用 SQLite 存 embedding (BLOB 列) + numpy 全内存余弦相似度
- 流程: kb_query → SELECT 全部 KBChunk → np.dot → top-K
- 当前 KB 规模: 不明 (运维确认), 估计 10-100K chunks 之间

### 估时: 1 周

### 阻塞
1. 数据量评估 — 1K chunks 不需要做, 100K+ chunks 必须做
2. 方案选择: sqlite-vec (单文件, 零部署) vs Qdrant (独立服务, 高性能)

### 性能拐点
| Chunks | 全内存计算 | 必要性 |
|---|---|---|
| 1K | < 50ms | 不需要 |
| 10K | 200-500ms | 用户感知 |
| 100K | 数秒, OOM 风险 | 必须做 |

### 推荐方案

**选项 A: sqlite-vec (低成本)**
- pip install sqlite-vec
- VectorStore 改用 sqlite-vec 的 `vec0` 虚拟表 + `vec_distance_cosine`
- 保留 SQLite 单文件部署
- 改动: `vector_store.py` 重写 ~80 行
- 性能: 1M chunks 仍可接受

**选项 B: Qdrant (生产级)**
- 独立 docker container
- VectorStore 用 qdrant-client 替代 SQL 查询
- 改动: `vector_store.py` 重写 + ecosystem.config 加 Qdrant 启动
- 性能: 10M+ chunks, P99 < 100ms
- 代价: 多一个进程, 备份策略 (Qdrant snapshot)

### 推荐路径
1. **先评估**: ssh 到生产, `sqlite3 newshijie.db "SELECT COUNT(*) FROM kb_chunks"` 看真实规模
2. < 10K → 不做; 10K-100K → 选 sqlite-vec; > 100K → 选 Qdrant

---

## M3 — Worker 横向扩展 (job_runner.py → ARQ/TaskIQ)

### 现状
- `backend/app/services/job_runner.py` 901 行
- 自实现的 per-user asyncio.Queue + Node subprocess 调度
- 单进程 PM2 部署, 重启 = 排队任务全丢 (靠 mark_orphan_running_as_failed 兜底)
- 无横向扩展能力

### 估时: 1-2 周

### 阻塞
1. 必须部署 Redis (当前部署无)
2. job_runner.py 901 行需要重写, 涉及:
   - 队列存储: asyncio.Queue → Redis stream
   - 任务状态: in-memory dict → Redis hash
   - 进程间协调: 锁 / pubsub
3. 现有 `_per_user_runner` / `_running_procs` / `_cancelled` 等状态全部要改

### 推荐方案

**ARQ (Redis-native, async-first)**:
- pip install arq
- 把 `_run_one_job` 改成 ARQ task function
- 把 `enqueue_job` 改成 `arq.create_pool().enqueue_job(...)`
- 把状态广播 (job_broadcaster.py) 也走 Redis pubsub

**TaskIQ** 是更现代的选择, 支持 multi-broker (Redis / RabbitMQ / NATS), 但生态比 ARQ 小.

### 不在本 sprint 做的原因
- 必须先决策 Redis 部署 (单实例还是集群, 持久化策略, 备份)
- 改 job_runner.py 901 行风险大, 必须 staging 充分跑

---

## M4 — Schema Drift 修复 (Phase E1 baseline 时发现的 4 处)

### 现状
- 详见 `docs/alembic-baseline-drift.md`
- ~~4 处 ORM 声明与 db 现状不同步 (索引名 / 索引存在性)~~
- ~~不影响功能, 是 cosmetic drift~~

### 估时: ~~半天~~ → 实际半天

### 状态: ✅ **已完成 (2026-05-08, revision `ad12c7993c45`)**

实际深挖发现 3 处 drift, 其中 1 处 (tool_result_cache) 是真实 bug — `UniqueConstraint`
+ 单独 unique INDEX 同列冗余, 双倍写入成本. M4 清理后 alembic autogenerate 0 diff.
详见 `docs/alembic-baseline-drift.md`.

---

## M5 — 老 _MIGRATIONS 字典清理

### 现状
- `backend/app/database.py:_MIGRATIONS` 累积 17 条 ALTER TABLE
- Alembic 已接入 (Phase E1), 老字典作 fallback 仍跑

### 估时: 1 天

### 推荐方案
1. 等所有部署机器都已经通过 Alembic stamp head 至少一次 (运维确认)
2. 把 `_MIGRATIONS` 和 `_SQLITE_INDEX_MIGRATIONS` 从 `init_db` 调用链摘掉
3. 留代码注释 "archived 2026-XX-XX, see git blame"

### 风险
- 摘早了, 没 stamp 的老机器升级后会缺列 → 启动后 SQL 报 "no such column"

---

## M6 — 静态资源由 nginx 直接 serve

### 状态: ✅ **已完成 (2026-05-09)**

零代码改动. 部署文档 + 完整 nginx server block 见:
- `deploy/nginx.conf.example` — 可直接复制到 `/etc/nginx/sites-available/`
- `deploy/M6_NGINX_STATIC.md` — 部署步骤 / 验证 / 回滚

FastAPI 的 `StaticFiles` 挂载保留作 dev fallback. 生产 nginx `location ^~ /dist/`
优先匹配, ASGI 永远不会被静态请求触发.

### 现状 (M6 前 — 历史记录)
- `main.py` 用 FastAPI StaticFiles 挂 `/dist/` + `/static/`
- 每个 JS/CSS/图片请求都过 ASGI worker
- 部署架构: Nginx 反代 → FastAPI :8001

### 实际改动
| 文件 | 改动 |
|---|---|
| `deploy/nginx.conf.example` | 新增 — server block, 含 /dist/, /static/, /api/ + 安全头 + gzip + SSE buffering off |
| `deploy/M6_NGINX_STATIC.md` | 新增 — 部署/验证/回滚指南 |
| `main.py` | **不改** — StaticFiles 挂载留作 dev fallback |

### 收益
- 单 worker QPS 估计翻倍 (静态请求不抢 worker 协程槽)
- HTTP/2 + gzip + sendfile() 由 nginx 处理
- 静态资源缓存策略与 API 解耦

---

## M7 — CSP (Content-Security-Policy)

### 现状
- Phase A 加了 4 个安全 header (X-Content-Type / X-Frame / Referrer / Permissions)
- HSTS 仅生产开
- CSP 故意没加 — 需要 case-by-case 调试 inline script / image source

### 估时: 1-2 天

### 推荐方案
1. 用 `Content-Security-Policy-Report-Only` 先观察生产 violation 报告
2. 根据真实 inline / 第三方资源 (Google Fonts / pdfjs worker / 等) 写白名单
3. 切换到强制模式 `Content-Security-Policy`

### 收益
- 防 XSS 注入运行 (即便 marked + dompurify 漏过)
- 防数据外传 (限制 connect-src 白名单)

---

## 优先级建议

| Milestone | 收益 | 风险 | 推荐顺序 | 状态 |
|---|---|---|---|---|
| M4 — Schema drift 修复 | 低 | 低 | 1 (热身, 跑 Alembic 一次) | ✅ 2026-05-08 |
| M6 — Nginx 静态文件 | 中 | 低 | 2 | ✅ 2026-05-09 (待 ops apply) |
| M7 — CSP | 高 | 中 (调试) | 3 | pending |
| M2 — RAG 向量库 | 取决于规模 | 低 | 4 (先评估规模) | pending (评估前置) |
| M5 — _MIGRATIONS 清理 | 低 | 中 | 5 (等 Alembic 稳定后) | pending |
| M1 — TypeScript 全量 | 高 | 低 (机械工作) | 6 (大块时间) | pending |
| M3 — Worker 横向扩展 | 取决于规模 | 高 | 7 (需要 Redis 决策) | pending |
