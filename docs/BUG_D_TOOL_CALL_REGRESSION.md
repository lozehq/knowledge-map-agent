# Bug D 调查报告: 联网工具调用集体失效（evidence 表为空）

**Status**: 已根因定位
**Severity**: P0（导致所有"已生成"报告都是 LLM 幻觉，没有真实搜索数据）
**Reported**: 2026-04-29
**Triggered by**: 用户要求验证完整数据流"搜集→存储→读取→生成"

---

## 现象

`enable_tools=1` 的最近 4 个 job 全部 evidence 表为 0 行：

| job | model | evidence count | 备注 |
|----|----|----|----|
| 72 | deepseek-v4-flash | 0 | done |
| 73 | deepseek-v4-flash | 0 | done |
| 78 | grok-4.20-fast | 0 | done |
| 79 | qwen3.6-plus | 0 | done |

但报告 HTML 输出"看似完整"——里面的 `companyName / 注册资本 / keyUrlsScraped` 全是 LLM 凭训练数据捏造，例如:
```
"keyUrlsScraped": ["https://aiqicha.baidu.com/company_detail_4310"]
```
（`_4310` 这种凑数后缀 + 真实公司 pid 应是 `54929043896962`）。

## 时间线（Job 创建 vs evidence 是否落库）

```
Job  2-31  (04-27)  — 都是 0 ev,但 Two-Phase Pipeline 当天才上线,旧 jobs 不落 evidence (符合预期)
Job 35-50  (04-27)  — gpt-5.5 全部 enable_tools=1 但 0 ev  ← gpt-5.5 在 BlazeAI 上不真调工具
Job 54     (04-28)  — gemini-3.1-pro-preview, 1 ev / 44b   ← 调了 1 次但内容轻
Job 55     (04-28)  — claude-opus-4-7, 115 ev / 8.7KB  ✅ 完全成功
Job 58     (04-28)  — claude-opus-4-7, 123 ev / 8KB    ✅ 完全成功
Job 68     (04-29)  — claude-opus-4-7 失败 (404 from BlazeAI: "Model 'claude-opus-4-7' is not available")
Job 69-70  (04-29)  — deepseek-v4-pro/flash, 0 ev
Job 71     (04-29)  — deepseek-v4-flash, 10 ev / 439b ⚠️ 偶发半成功 (1 aiqicha + 1 enscan + 8 web_search)
Job 72-79  (04-29)  — 全部 0 ev
```

**关键拐点**: 2026-04-29 凌晨 BlazeAI 上游把 `claude-opus-4-7` 下架（变成幽灵模型，404 拒绝），从那之后**没有任何 model 能在 BlazeAI 上稳定调用工具**。

## 工具调用分布（成功 jobs vs 失败 jobs）

Job 55 (claude-opus-4-7) 详细分布：
```
aiqicha_lookup    : 2 次  (568 bytes)
enscan_lookup     : 1 次  (1330 bytes)
fetch_url         : 8 次  (6808 bytes) ← 真实详情页爬取
qcc_lookup        : 1 次
web_search        : 103 次 ← 大量分维度搜索
```
=> SEARCHER_PROMPT 设计的 6 维度 / 12 轮 tool loop 行为完整还原。

Job 78 (grok-4.20-fast) stream_text：
```
<think>
🔍 web_search: Knowledge Map Open Source
🔍 web_search: ... site:tianyancha.com OR site:qcc.com ...
</think>

**无法按指定流程完成企业资料搜集。**
```
=> grok 把"我打算调什么工具"写在 `<think>` 标签里，**但从不发 OpenAI 协议的 `delta.tool_calls[]` 增量** → 前端 `readStreamWithTools` 累积器 `tcAccum={}` 永远空 → callOpenAI 一轮就 break → backend 从未被请求执行工具。

Job 79 (qwen3.6-plus) stream_text：
```
[step] Phase 1/2: 启动企业资料搜集 (6 维度,最多 12 轮工具调用)...
Tool enscan_lookup does not exists.{
  "companyName": "Knowledge Map Open Source",
  "companyNameEn": "经查询未公开披露",
  ...
}
```
=> qwen 在 content 里**用自然语言抬杠**说"工具不存在"，然后直接出 schema 形式的伪报告。同样不发 tool_calls。

## 根因（Root Cause）

**BlazeAI 聚合网关上当前可用的所有 8 个 model 都不真实支持 OpenAI function-calling 协议**：
- 它们接受 `body.tools` 字段不报错（不会 400）
- 但模型层完全忽略 tools 定义，要么自言自语写 thinking，要么直接靠 prompt 中的 schema 模式记忆生成假报告
- 唯一真正支持的 `claude-opus-4-7`（Anthropic 原生 fc）已被上游下架

这导致：
1. ❌ `frontend/src/services/genApi.js` 的 `readStreamWithTools` 累积器永远空
2. ❌ `executeToolViaBackend` 永远不被调用
3. ❌ 后端 `/api/tools/execute` endpoint 没有命中（PM2 日志可证）
4. ❌ `evidence` 表无写入
5. ❌ Phase 2 Extractor 拉到的 corpus 是空字符串
6. ❌ Extractor 退化成"靠 prompt schema 凭训练数据猜"

## 影响范围

- ✅ 已生成 7 个 jobs (72-79) 的报告 = **全部为 LLM 幻觉**，没有真实数据
- ✅ 用户体感的"系统能跑通"是假象，因为 LLM 把 `"经查询未公开披露"` 这句话写进所有字段绕过空 JSON 报错
- ✅ Two-Phase Pipeline 设计意图（先搜后写）从 04-29 起完全落空

## 候选修复路径

| 方案 | 改动 | 风险 | 评估 |
|---|---|---|---|
| **A. 默认 source 切到 Zeabur (idx=2) + claude-sonnet-4-6** | `.env` + 前端 default | 低 | ⭐ Anthropic 原生 fc，与 claude-opus-4-7 同实现 |
| **B. 启用 AIPing (idx=0) + DeepSeek-V4-Pro/Qwen3-Max** | 测试 + 默认 | 中 | 国产稳，但需验证 fc 实现 |
| **C. backend 加 fail-fast: 1 轮 tool loop 后没 tool_call 直接 fail** | `callOpenAI` | 低 | UX 改善但不解决根因 |
| **D. prompt 改用 `tool_choice='required'`** | `genApi.js` body | 中 | 模型可能直接 400 |
| **E. 把 web_search/fetch_url 改成"模型必须先输出特定 token 才执行"** | 大改 | 高 | 偏 hack |

**推荐**: A → B 验证 → C 兜底。不推荐 D/E。

## 必须的下一步

1. 用 `_test_tool_call.py` 直接探针 Source 2 / Source 0 的几个候选 model 看哪些真的发 tool_calls
2. 如有可用模型 → 修改前端 default source/model
3. 在 backend `_run_one_job` 第 1 轮 tool loop 结束时检查 `evidence` 表，如果 enable_tools=1 但 0 行 → 立即 fail with `error_msg='上游模型不支持工具调用'` （兜底，不让用户被假报告骗）

## 涉及文件

- `frontend/src/services/genApi.js:201-278` (readStreamWithTools)
- `frontend/src/services/generation.js:116-164` (runSearcherPhase)
- `backend/app/services/ai_proxy.py:449-543` (proxy_stream — 上游字节透传)
- `backend/app/routers/tools.py:63-150` (/api/tools/execute + _persist_evidence)
- `backend/app/services/job_runner.py` (worker stdout consumer)
- `backend/.env` lines 39-49 (BlazeAI 当前配置)
