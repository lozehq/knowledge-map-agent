# UX Bug: Job 在 LLM 立刻失败时永久卡"正在初始化..."

**Status**: 已识别，未修复（已入队）
**Severity**: 中（影响所有"模型不可用 / 上游 4xx 立刻拒绝"路径的用户体验）
**Reported**: 2026-04-29
**Triggered by**: 选择 BlazeAI 的 `claude-opus-4-7`（已确认幽灵模型）跑生成

## 现象 (Symptom)

用户在前端选择某个上游 LLM 立刻拒绝的模型（404 / 401 / 402），点生成：

- Job 创建成功（DB 有记录）
- UI 显示 `progress: '正在初始化...'`
- **永远停在这一帧，不显示失败原因**
- 用户多次重试都看到一样的"初始化中"，误以为系统挂了

## 复现 (Repro)

1. .env 里把 BlazeAI 加一个上游不支持的模型（已修复，只能历史复现）
2. 前端选这个模型 + enterprise 模板
3. 输入任意公司名 → 生成
4. 观察 `/api/jobs/:id` 的 status 字段会先变 `running`，然后**前端 progress 字段不再更新**

## 已确认证据

后端 PM2 日志:

```
[ai_proxy] upstream 404 from BlazeAI endpoint=/chat/completions:
  {"error":{"message":"Model 'claude-opus-4-7' is not available on BlazeAPI."}}
```

浏览器 mock log（来自 `Local-Pro-Mock.user.js`）显示前端从 `/api/jobs/:id` 拿到的状态:

```js
{ jobId: 68, status: 'trialing', progress: '正在初始化...', ... }
```

## Root Cause 假设（按可能性排序）

### H1 (最可能): `generation.js` 静默吞 LLM 错误

worker `generationMod.generate(...)` **可能不抛异常**，而是返回空 result 或调用层把错误降级。

- 检查路径: `frontend/src/services/generation.js` 的 LLM 调用 catch 处理
- 检查路径: `frontend/src/services/genApi.js` 的 fetch 错误处理
- 验证: 在 worker 第 178 行手动 `console.error('[debug]', e)`，看 stderr 是否有报错

### H2: `_mark_failed` 写 DB 但不 publish SSE

后端 `job_runner._mark_failed` 可能只 UPDATE DB，不通过 `job_broadcaster.publish` 通知前端。

- 检查路径: `backend/app/services/job_runner.py` 的 `_mark_failed` 实现
- 检查路径: 是否在 `_consume_worker_stdout` 收到 'error' 事件时调用 publish

### H3: 前端 SSE 只监听 `progress` 字段，忽略 status 变化

前端 store 可能只在 `progress` 字段变化时更新 UI，错过 `status: 'failed'` + `error_msg` 字段。

- 检查路径: `frontend/src/stores/generation.js` 的 SSE 处理
- 检查路径: `frontend/src/views/ResultView.vue` 渲染逻辑

## 优先排查步骤

```bash
# 1. 在 worker 启动 backend 看 stderr (应该看到 emit 'error' 后的 LLM 调用栈)
KM_NODE_BIN=node UVICORN_RELOAD=1 PYTHONUTF8=1 .venv/Scripts/python.exe run.py

# 2. 用幽灵模型重新跑一次 (临时把 .env 加回 claude-opus-4-7 验证后再删)
# 在浏览器 DevTools Network 看 /api/jobs/:id 返回的 status 是否真的变成 'failed'

# 3. 如果 status='failed' 但 UI 不更新, 是前端 bug; 如果 status='running' 卡死, 是 worker/runner bug
```

## 候选修复方案


| 方案                                                                                                                           | 改动量 | 风险  | 推荐度            |
| ---------------------------------------------------------------------------------------------------------------------------- | --- | --- | -------------- |
| **A. 后端兜底**: `_consume_worker_stdout` 收到 'error' 事件时强制 publish 一次 `{type:'failed', errorMsg, progress: '生成失败: ' + errorMsg}` | 小   | 低   | ⭐ 推荐先做         |
| **B. 前端兜底**: SSE 处理逻辑增加 status='failed' 的专门处理，强制覆盖 progress 字段                                                               | 中   | 低   | 与 A 互补         |
| **C. Worker 兜底**: 在 try/catch 外加一层 finally，确保任何路径都 emit 一次 status 事件                                                         | 中   | 中   | 复杂度高           |
| **D. 主动 fail-fast**: job 创建前先 ping 一次模型 (GET /models 包含校验)，模型不可用直接拒绝创建 job                                                   | 大   | 中   | 对所有 source 都生效 |


## 兜底建议（即使不修 root cause）

在 `_run_one_job` 启动 worker subprocess 前先 ping 一次模型（轻量 LLM 调用，max_tokens=1，超时 5s）：

- 通: 继续创建 job
- 不通: 立刻 reject，前端立刻看到错误

代价: 每个 job 多 ~1-3 秒延迟。
收益: 用户不会再被"初始化中"骗。

## 临时缓解措施（已实施 2026-04-29）

✅ 清理 .env 里 5 个已知幽灵 / 不可用模型，让用户**根本选不到坏模型**。这是当前最快的体感改善，但不是根治——任何上游模型未来下架，bug 会再次复现。

## 相关文件

- `backend/app/services/job_runner.py` (主调度器)
- `backend/app/services/job_broadcaster.py` (SSE pub/sub)
- `workers/generation_worker.mjs` (Node worker 错误处理)
- `frontend/src/services/generation.js` (前端 LLM 调用核心)
- `frontend/src/stores/generation.js` (Pinia store + SSE 消费)
- `frontend/src/views/ResultView.vue` (job 状态渲染)

