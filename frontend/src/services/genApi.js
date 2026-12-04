// 流式 LLM 调用. 端口自旧 SPA 的 js/api.js, 但走新版 authFetch (统一 401 处理).
//
// 公开:
//   callOpenAI(sysMsg, userContent, cfg, hooks)
//     - sysMsg:      string, 可空 (空时不发 system message)
//     - userContent: string 或 OpenAI multimodal 数组
//     - cfg: { sourceIdx, model, thinkOn?, tools?, maxToolRounds? }
//     - hooks: { onContent(chunk), onThink(chunk), onProgress({contentLen,thinkLen}),
//                onToolCall({name,args}), onToolResult({name,ok,result}) }
//     - returns: Promise<string> (拼接后的完整 content)
//
// R3++ (2026-04-27): 当 cfg.tools 是非空数组时, 走"多轮 tool loop"路径 —
//   ① 第一轮调 LLM, body.tools = cfg.tools
//   ② 流里解 delta.content + delta.tool_calls 增量
//   ③ 若有 tool_calls, 并行调 /api/tools/execute 真实执行后端工具
//   ④ assistant {tool_calls} + tool {result} 回写 msgs[], 进下一轮
//   ⑤ 直至 LLM 不再 emit tool_calls 或 maxToolRounds 上限 (默认 8)
//   无 cfg.tools → 走原 single-shot 路径, 行为完全一致 (backwards-compatible).
//
// 流式解析: SSE `data: {...}\n\n` 行, 含 [DONE] 终止标记.
// 思考字段三种命名都吃: reasoning_content / reasoning / thinking — 不同模型不一样.

import { authFetch } from '../lib/authFetch.js'

// R3++ (2026-04-26 续): Node worker 注入钩子 — Node 环境没 sessionStorage / router,
// authFetch 跑不起来. worker 启动时调 setApiFetch((url, opts) => fetch(url, {...,
// headers:{Authorization:`Bearer ${token}`,...opts.headers}})), 注入一个直接带 token
// 的 fetch 替代. 前端不调用此 setter, 走默认 authFetch, 行为不变.
//
// 注入函数签名: (url, options) => Promise<Response>, 跟 authFetch 一致.
// 也可以注入一个 apiBase prefix(worker 走 http://127.0.0.1:8091, 不是相对路径).
let _customFetch = null
let _apiBase = ''
export function setApiFetch(fn, apiBase = '') {
  _customFetch = typeof fn === 'function' ? fn : null
  _apiBase = apiBase || ''
}

// R3++ (2026-04-27 续 Two-Phase Pipeline): 拉 backend 持久化的 evidence corpus dump.
// 复用 _customFetch / _apiBase / authFetch 的鉴权链路,worker 和浏览器都能用。
// 失败返空串,Phase 2 prompt 里会写"原始资料为空"明确告知 LLM。
export async function fetchEvidenceCorpus(jobId) {
  const url = (_apiBase || '') + `/api/evidence/${jobId}?format=text`
  const fetchFn = _customFetch || authFetch
  try {
    const resp = await fetchFn(url, { method: 'GET' })
    if (!resp.ok) {
      console.warn(`[two-phase] fetch corpus failed HTTP ${resp.status}`)
      return ''
    }
    const j = await resp.json()
    return j?.text || ''
  } catch (e) {
    console.warn('[two-phase] fetch corpus error:', e?.message || e)
    return ''
  }
}


export async function fetchEvidenceRows(jobId) {
  const url = (_apiBase || '') + `/api/evidence/${jobId}?format=json`
  const fetchFn = _customFetch || authFetch
  try {
    const resp = await fetchFn(url, { method: 'GET' })
    if (!resp.ok) {
      console.warn(`[two-phase] fetch evidence rows failed HTTP ${resp.status}`)
      return []
    }
    const j = await resp.json()
    return Array.isArray(j?.evidence) ? j.evidence : []
  } catch (e) {
    console.warn('[two-phase] fetch evidence rows error:', e?.message || e)
    return []
  }
}

async function proxyStreamRaw(sourceIdx, model, body) {
  const url = (_apiBase || '') + '/api/proxy'
  const fetchFn = _customFetch || authFetch
  const resp = await fetchFn(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ sourceIdx, model, body, endpoint: '/chat/completions' }),
  })
  if (!resp.ok) {
    const txt = await resp.text()
    throw new Error(`API ${resp.status}: ${txt.slice(0, 300)}`)
  }
  return resp
}

// R3++ (2026-04-27 续 P3 fix): 把上游 SSE 流里 j.error 的多种形态归一化成可读字符串。
// 之前直接 `throw new Error(j.error)` 当 j.error 是对象时被 toString 成 "[object Object]",
// 导致 errorMsg 一片混沌。OpenAI/OpenRouter/Gatewayz 各家错误 shape:
//   - 字符串: `{error: "API key invalid"}` — 罕见
//   - OpenAI 标准: `{error: {message, code, type, param}}` — 主流
//   - 双层嵌套(router 透传): `{error: {error: {message: ...}}}`
function extractErrMsg(err) {
  if (typeof err === 'string') return err
  if (err && typeof err === 'object') {
    if (typeof err.message === 'string') return err.message
    if (err.error) return extractErrMsg(err.error)
    try { return JSON.stringify(err) } catch { return String(err) }
  }
  return String(err)
}

// R3++ (2026-04-27): 调 backend 的工具执行 endpoint. 走 _customFetch 自动带
// worker 的 JWT (浏览器场景 authFetch 同样自动注入登录 token), 鉴权透明.
//
// R3++ (2026-04-27 续 Two-Phase Pipeline): 接受可选 jobId 参数,后端据此把
// tool result 持久化到 evidence 表作为 Phase 1 corpus (Phase 2 用)。
// jobId=null 时退回老路径不持久化,保持向后兼容。
async function executeToolViaBackend(name, args, jobId = null) {
  const url = (_apiBase || '') + '/api/tools/execute'
  const fetchFn = _customFetch || authFetch
  const body = jobId ? { name, args, jobId } : { name, args }
  try {
    const resp = await fetchFn(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
    if (!resp.ok) {
      const txt = await resp.text()
      // 把 backend 的 error detail 喂回模型, 让它有机会自我修正
      // (例如 "工具 'kb_query' 不在生成场景白名单" 模型会换工具)
      let msg = txt.slice(0, 300)
      try {
        const j = JSON.parse(txt)
        msg = j.detail || j.error || msg
      } catch { /* keep raw txt slice */ }
      return { ok: false, error: `HTTP ${resp.status}: ${msg}` }
    }
    return await resp.json()
  } catch (e) {
    // 网络错误 / 请求被中断 — 同样以 ok:false 回模型, 不抛中断整个生成
    return { ok: false, error: `工具调用失败: ${e?.message || String(e)}` }
  }
}

function _runtimeJobId(jobId) {
  const n = Number(jobId)
  return Number.isFinite(n) && n > 0 ? Math.trunc(n) : null
}

function _simpleHash(text) {
  const s = String(text || '')
  let h = 2166136261
  for (let i = 0; i < s.length; i++) {
    h ^= s.charCodeAt(i)
    h = Math.imul(h, 16777619)
  }
  return (h >>> 0).toString(16).padStart(8, '0')
}

function _trimForRuntime(value, maxChars = 20000) {
  if (typeof value === 'string') {
    return value.length > maxChars ? `${value.slice(0, maxChars)}\n...[truncated]` : value
  }
  if (Array.isArray(value)) return value.map(item => _trimForRuntime(item, maxChars))
  if (value && typeof value === 'object') {
    const out = {}
    for (const [k, v] of Object.entries(value)) out[k] = _trimForRuntime(v, maxChars)
    return out
  }
  return value
}

async function _postGenerationRuntime(jobId, suffix, payload) {
  const id = _runtimeJobId(jobId)
  if (!id) return false
  const url = (_apiBase || '') + `/api/jobs/${id}/${suffix}`
  const fetchFn = _customFetch || authFetch
  try {
    const resp = await fetchFn(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload || {}),
    })
    return !!resp.ok
  } catch (e) {
    console.warn(`[runtime] ${suffix} write failed:`, e?.message || e)
    return false
  }
}

export async function recordGenerationCheckpoint(jobId, payload = {}) {
  return await _postGenerationRuntime(jobId, 'checkpoint', {
    ...payload,
    messages: _trimForRuntime(payload.messages || [], 20000),
  })
}

export async function recordGenerationTraceEvent(jobId, payload = {}) {
  return await _postGenerationRuntime(jobId, 'trace', payload)
}

export async function executeGenerationTool(name, args = {}, jobId = null) {
  return await executeToolViaBackend(name, args, jobId)
}

// R3++ (2026-04-27): 极简 promise 并发限制 — 不引入 p-limit 依赖.
// 用法: const limit = pLimit(3); await Promise.all(items.map(x => limit(() => task(x))))
export function pLimit(concurrency) {
  const queue = []
  let active = 0
  const next = () => {
    if (active >= concurrency || queue.length === 0) return
    active++
    const { fn, resolve, reject } = queue.shift()
    Promise.resolve().then(fn).then(
      (v) => { active--; resolve(v); next() },
      (e) => { active--; reject(e); next() },
    )
  }
  return (fn) => new Promise((resolve, reject) => {
    queue.push({ fn, resolve, reject })
    next()
  })
}

// Bug E (2026-04-29 docs/BUG_D_TOOL_CALL_REGRESSION.md 续): 上游 SSE 断流降级阈值.
// readStream / readStreamWithTools 抛错前先看已积累 content 长度: ≥ 100 字符就把
// 中断转成"部分输出 + 让 jsonRepair 接管", 不丢内容. 阈值 100 是为了区分:
//   < 100c: 几乎没产出, 是连接级错误 (401/超时/握手失败) — 抛
//   ≥ 100c: 已经在生成中途, 八成是 BlazeAI/聚合网关的"中段 keepalive 断流",
//           jsonRepair.tryRepairRaw 能修不完整的 JSON 救一手.
// 实测 (Job 82, kimi-k2.5 + BlazeAI Phase 2): stream_text=10065c 时上游断, 抛
// "Request failed: other side closed". 旧路径直接 fail; 新路径返回这 10065c
// 让 jsonRepair 修最后被截的字段.
const _STREAM_PARTIAL_RECOVERY_MIN = 100

// 共用 SSE delta 应用器. 只处理"成功 JSON 行"内的 choices[0].delta — 上游 error /
// SSE 错误标记已由 caller 在 try 外层处理. 副作用: 修改 state 字段 (full / thinkFull /
// finishReason / tcAccum), 调用 hooks 三件套. opts 控制是否累积 tool_calls / finish_reason.
//
// 设计: state mutate 而非 immutable copy — 热路径每行一调, 拷贝开销不可接受.
// 跟项目里 tcAccum[idx].args += 等现有风格一致.
function _applySSEDelta(j, state, hooks, opts) {
  const choice = j.choices && j.choices[0]
  if (!choice) return
  if (opts.collectFinishReason && choice.finish_reason) {
    state.finishReason = choice.finish_reason
  }
  const delta = choice.delta
  if (!delta) return

  const rc = delta.reasoning_content || delta.reasoning || delta.thinking || ''
  if (rc) {
    const promoteReasoning = opts.promoteReasoningToContent
      && !opts.collectToolCalls
      && (
        state.promotingReasoning
        || (!state.full && _looksLikeStructuredOutput(`${state.thinkFull}${rc}`))
      )
    if (promoteReasoning) {
      state.promotingReasoning = true
      if (state.thinkFull) {
        state.full += state.thinkFull
        hooks.onContent?.(state.thinkFull, state.full)
        state.thinkFull = ''
      }
      state.full += rc
      hooks.onContent?.(rc, state.full)
    } else {
      state.thinkFull += rc
      hooks.onThink?.(rc, state.thinkFull)
    }
  }
  const c = delta.content || ''
  if (c) {
    const parts = _splitInlineThink(c, state)
    if (parts.think) {
      state.thinkFull += parts.think
      hooks.onThink?.(parts.think, state.thinkFull)
    }
    if (parts.content) {
      state.full += parts.content
      hooks.onContent?.(parts.content, state.full)
    }
  }
  if (rc || c) hooks.onProgress?.({ contentLen: state.full.length, thinkLen: state.thinkFull.length })

  // tool_calls 增量 — OpenAI function-calling 标准协议:
  //   delta.tool_calls 是 array, 每个 entry 含 index + 可能的 id/function.name/function.arguments
  //   (后两个分多 chunk 拼接). 末尾 finish_reason='tool_calls' 时模型本轮要调工具.
  // 参考: backend/app/routers/chat.py:880-919 的同款 reducer.
  if (opts.collectToolCalls) {
    const tcs = delta.tool_calls
    if (Array.isArray(tcs)) {
      for (const tc of tcs) {
        const idx = tc.index ?? 0
        if (!state.tcAccum[idx]) state.tcAccum[idx] = { id: '', name: '', args: '' }
        if (tc.id) state.tcAccum[idx].id = tc.id
        const fn = tc.function
        if (fn) {
          if (fn.name) state.tcAccum[idx].name = fn.name
          if (typeof fn.arguments === 'string') state.tcAccum[idx].args += fn.arguments
        }
      }
    }
  }
}

function _splitInlineThink(text, state) {
  let rest = String(text || '')
  let content = ''
  let think = ''
  while (rest) {
    if (state.inlineThinkOpen) {
      const end = rest.indexOf('</think>')
      if (end === -1) {
        think += rest
        rest = ''
      } else {
        think += rest.slice(0, end)
        rest = rest.slice(end + '</think>'.length)
        state.inlineThinkOpen = false
      }
    } else {
      const start = rest.indexOf('<think>')
      if (start === -1) {
        content += rest
        rest = ''
      } else {
        content += rest.slice(0, start)
        rest = rest.slice(start + '<think>'.length)
        state.inlineThinkOpen = true
      }
    }
  }
  return { content, think }
}

function _looksLikeStructuredOutput(text) {
  const s = String(text || '').trimStart()
  if (!s) return false
  return s.startsWith('{') || s.startsWith('[') || s.startsWith('```json') || s.startsWith('```')
}

// 共用 SSE 流消费循环. readStream / readStreamWithTools 都用它, 差异完全收敛到 opts.
//
// 返回 state = { full, thinkFull, tcAccum?, finishReason? }, 失败抛错.
// Bug E (2026-04-29) partial-recovery: 中途上游错误 + state.full≥100c 时 swallow 错误
// 返回 partial state, 让 jsonRepair 接管. 阈值 100 区分:
//   < 100c: 几乎没产出, 是连接级错误 (401/超时/握手失败) — 抛
//   ≥ 100c: 已经在生成中途, 八成是聚合网关"中段 keepalive 断流", jsonRepair 能救一手
async function _consumeSSEStream(resp, hooks, opts) {
  const reader = resp.body.getReader()
  const decoder = new TextDecoder()
  const state = {
    full: '',
    thinkFull: '',
    tcAccum: opts.collectToolCalls ? {} : null,
    finishReason: null,
    inlineThinkOpen: false,
    promotingReasoning: false,
  }
  let buffer = ''
  let interrupted = null

  outer: while (true) {
    const r = await reader.read()
    if (r.done) break
    buffer += decoder.decode(r.value, { stream: true })
    const lines = buffer.split('\n')
    buffer = lines.pop()  // 最后一行可能是不完整的, 留到下次拼
    for (const line of lines) {
      const t = line.trim()
      if (!t || !t.startsWith('data:')) continue
      const d = t.slice(5).trim()
      if (d === '[DONE]') continue
      try {
        const j = JSON.parse(d)
        if (j.error) throw new Error(extractErrMsg(j.error))
        if (j.type === 'error' && j.message) throw new Error(extractErrMsg(j.message))
        if (j.type === 'provider_retry') {
          hooks.onProviderRetry?.(j)
          continue
        }
        _applySSEDelta(j, state, hooks, opts)
      } catch (e) {
        if (e instanceof SyntaxError) continue
        // Bug E partial-content recovery: 已生成中途的中断转 swallow + 返回 partial.
        // tool 路径下 partial args 可能不完整, 但 callOpenAI 在 toolCalls 数组上过滤掉
        // name 空的 stub, 半截 args 走 JSON.parse 失败时降级到 {_raw:tc.args} 调工具,
        // 工具回错误结果让模型下轮自我修正, 比直接 fail 更友好.
        if (state.full.length >= _STREAM_PARTIAL_RECOVERY_MIN) {
          interrupted = e
          break outer
        }
        throw e
      }
    }
  }
  if (interrupted) {
    console.warn(`[KM] ${opts.label} interrupted at ${state.full.length}c, recovering via jsonRepair: ${interrupted.message}`)
  }
  // 最后兜底: buffer 里如果还有半行, 试试解析
  if (buffer.trim()) {
    try {
      const last = JSON.parse(buffer.trim().replace(/^data:\s*/, ''))
      const lc = last.choices && last.choices[0] && last.choices[0].delta && last.choices[0].delta.content
      if (lc) state.full += lc
    } catch { /* discard */ }
  }
  return state
}

// 单次 SSE 流读取 — 不识别 tool_calls. callOpenAI 在 cfg.tools 为空时走这条路径.
async function readStream(resp, hooks = {}, opts = {}) {
  const state = await _consumeSSEStream(resp, hooks, {
    collectToolCalls: false,
    collectFinishReason: false,
    promoteReasoningToContent: !!opts.promoteReasoningToContent,
    label: 'Stream',
  })
  return state.full
}

// R3++ (2026-04-27): SSE 读取 + tool_calls 增量累积 + finishReason 捕获.
// callOpenAI 在 cfg.tools 非空时走这条路径.
async function readStreamWithTools(resp, hooks = {}) {
  const state = await _consumeSSEStream(resp, hooks, {
    collectToolCalls: true,
    collectFinishReason: true,
    label: 'Tool-stream',
  })
  // 转 array, 过滤掉 name 空的 stub (上游偶尔会发 index 但没 name 的"占位"分片)
  const toolCalls = Object.keys(state.tcAccum)
    .map((k) => Number(k))
    .sort((a, b) => a - b)
    .map((k) => state.tcAccum[k])
    .filter((tc) => tc.name)
  return {
    content: state.full,
    thinkContent: state.thinkFull,
    toolCalls,
    finishReason: state.finishReason,
  }
}

function _requiresReasoningReplay(model) {
  return String(model || '').toLowerCase().includes('deepseek')
}

// 内部 single-shot 路径 — 跟改动前的 callOpenAI 行为完全一致.
// 抽出来让 tools 分支跟原路径都共享同一份 body 构造逻辑, 避免漂移.
async function _buildBody(sysMsg, userContent, cfg) {
  const thinkOn = !!cfg.thinkOn
  const msgs = []
  if (sysMsg) msgs.push({ role: 'system', content: sysMsg })
  msgs.push({ role: 'user', content: userContent })
  // Bug E (2026-04-29): 32000 → 20000. 实测 BlazeAI 网关在 stream 输出 ~10KB+
  // 时易触发 'other side closed' 中段断流. 32000 对企业模板等已超必要 (实际 JSON
  // 输出 ~10K chars ≈ 5K tokens 足够), 高 max_tokens 反而让上游分配更长的请求生命周期
  // 增加触发断流概率. 20000 仍能容纳 panorama / enterprise 模板的最大 JSON 输出
  // (实测 ~12K chars), 配合 readStream 的 partial-content recovery 双层防护.
  const requestedMaxTokens = Number(cfg.maxTokens)
  const tokenCap = Number.isFinite(requestedMaxTokens) && requestedMaxTokens > 0
    ? Math.min(20000, Math.floor(requestedMaxTokens))
    : 20000
  const body = { messages: msgs, max_tokens: Math.max(256, tokenCap), stream: true }
  if (!thinkOn) body.temperature = 0.7
  if (thinkOn) {
    const m = (cfg.model || '').toLowerCase()
    if (m.includes('deepseek-r') || m.includes('reasoner')) body.reasoning_effort = 'high'
    if (m.includes('o3') || m.includes('o4')) body.reasoning_effort = 'high'
    if (m.includes('gemini')) body.thinking = { thinkingBudget: 10000 }
    if (m.includes('qwen')) body.enable_thinking = true
  }
  return { body, msgs }
}

export async function callOpenAI(sysMsg, userContent, cfg, hooks = {}) {
  const tools = Array.isArray(cfg.tools) && cfg.tools.length ? cfg.tools : null
  const runtimeJobId = _runtimeJobId(cfg.jobId || cfg.captureEvidenceJobId)
  const inputHash = _simpleHash(`${sysMsg || ''}\n${typeof userContent === 'string' ? userContent : JSON.stringify(userContent || '')}`)

  if (!tools) {
    // ── 原 single-shot 路径 (无工具, 行为同改动前) ──
    const { onContent, onThink, onProgress } = hooks
    const { body } = await _buildBody(sysMsg, userContent, cfg)
    const started = Date.now()
    if (runtimeJobId) {
      await recordGenerationTraceEvent(runtimeJobId, {
        phase: 'model_call',
        agentId: cfg.agentId || 'main',
        spanType: 'model_round',
        name: 'single_shot',
        status: 'started',
        sourceIdx: cfg.sourceIdx,
        model: cfg.model,
      })
    }
    const resp = await proxyStreamRaw(cfg.sourceIdx, cfg.model, body)
    try {
      const content = await readStream(resp, { onContent, onThink, onProgress }, {
        promoteReasoningToContent: _requiresReasoningReplay(cfg.model),
      })
      if (runtimeJobId) {
        await recordGenerationTraceEvent(runtimeJobId, {
          phase: 'model_call',
          agentId: cfg.agentId || 'main',
          spanType: 'model_round',
          name: 'single_shot',
          status: 'ok',
          latencyMs: Date.now() - started,
          sourceIdx: cfg.sourceIdx,
          meta: { contentLen: content.length },
        })
      }
      return content
    } catch (e) {
      if (runtimeJobId) {
        await recordGenerationTraceEvent(runtimeJobId, {
          phase: 'model_call',
          agentId: cfg.agentId || 'main',
          spanType: 'model_round',
          name: 'single_shot',
          status: 'error',
          latencyMs: Date.now() - started,
          sourceIdx: cfg.sourceIdx,
          errorCode: e?.name || 'Error',
          message: e?.message || String(e),
        })
      }
      throw e
    }
  }

  // ── 多轮 tool loop 路径 ──
  const { onContent, onThink, onProgress, onToolCall, onToolResult } = hooks
  const { msgs } = await _buildBody(sysMsg, userContent, cfg)
  const MAX_ROUNDS = Math.max(1, Math.min(20, cfg.maxToolRounds || 8))
  const TOOL_CONCURRENCY = 3
  const limit = pLimit(TOOL_CONCURRENCY)

  let finalContent = ''
  for (let round = 0; round < MAX_ROUNDS; round++) {
    // 每轮重新构造 body — msgs[] 在循环里会增加 assistant/tool 消息
    const { body } = await _buildBody(sysMsg, userContent, cfg)
    body.messages = msgs  // 用累积的 msgs 替换初始构造
    body.tools = tools
    // R3++ (2026-04-27 续 P2 fix): 最后一轮强制 tool_choice='none' 让模型必须出 content,
    // 不能再调工具。修 #36 这类 case: 8 轮 tool loop 用尽时模型只回 tool_calls 没 content,
    // callOpenAI 返回 '' 让 generation.js 解析空 JSON 报错 "JSON解析失败: No JSON found"。
    // 见 OpenAI API 文档:tool_choice='none' = 模型可见 tools 但被禁止调用。
    const isLastRound = round === MAX_ROUNDS - 1
    body.tool_choice = isLastRound ? 'none' : 'auto'

    const roundStarted = Date.now()
    if (runtimeJobId) {
      await recordGenerationTraceEvent(runtimeJobId, {
        phase: 'tool_loop',
        agentId: cfg.agentId || 'searcher',
        spanType: 'model_round',
        name: 'tool_loop_round',
        status: 'started',
        roundIndex: round,
        sourceIdx: cfg.sourceIdx,
        meta: { maxRounds: MAX_ROUNDS, toolChoice: body.tool_choice },
      })
    }
    let roundState
    try {
      const resp = await proxyStreamRaw(cfg.sourceIdx, cfg.model, body)
      roundState = await readStreamWithTools(resp, { onContent, onThink, onProgress })
    } catch (e) {
      if (runtimeJobId) {
        await recordGenerationTraceEvent(runtimeJobId, {
          phase: 'tool_loop',
          agentId: cfg.agentId || 'searcher',
          spanType: 'model_round',
          name: 'tool_loop_round',
          status: 'error',
          roundIndex: round,
          latencyMs: Date.now() - roundStarted,
          sourceIdx: cfg.sourceIdx,
          errorCode: e?.name || 'Error',
          message: e?.message || String(e),
        })
      }
      throw e
    }
    const { content, thinkContent, toolCalls, finishReason: _finishReason } = roundState
    if (runtimeJobId) {
      await recordGenerationTraceEvent(runtimeJobId, {
        phase: 'tool_loop',
        agentId: cfg.agentId || 'searcher',
        spanType: 'model_round',
        name: 'tool_loop_round',
        status: 'ok',
        roundIndex: round,
        latencyMs: Date.now() - roundStarted,
        sourceIdx: cfg.sourceIdx,
        meta: { contentLen: content.length, toolCallCount: toolCalls.length, finishReason: _finishReason || '' },
      })
    }

    finalContent = content || finalContent

    if (!toolCalls.length) {
      if (runtimeJobId) {
        await recordGenerationCheckpoint(runtimeJobId, {
          phase: 'tool_loop',
          agentId: cfg.agentId || 'searcher',
          roundIndex: round,
          messages: msgs,
          partialOutput: finalContent,
          model: cfg.model,
          sourceIdx: cfg.sourceIdx,
          inputHash,
        })
      }
      // 模型不再调工具, 这轮 content 就是最终输出
      break
    }

    // 把 assistant 这轮(可能含 partial content + tool_calls)入 msgs.
    // 上游网关有的拒 content:null, 用空串保险.
    const assistantMsg = {
      role: 'assistant',
      content: content || '',
      tool_calls: toolCalls.map((tc) => ({
        id: tc.id || `call_${round}_${Math.random().toString(36).slice(2, 8)}`,
        type: 'function',
        function: { name: tc.name, arguments: tc.args || '{}' },
      })),
    }
    if (_requiresReasoningReplay(cfg.model) && thinkContent) {
      assistantMsg.reasoning_content = thinkContent
    }
    msgs.push(assistantMsg)

    // 并行执行工具 (上限 3 — 跟 chat.py:TOOL_CONCURRENCY 对齐)
    const results = await Promise.all(toolCalls.map((tc) => limit(async () => {
      let argsObj = {}
      try {
        argsObj = JSON.parse(tc.args || '{}')
      } catch {
        argsObj = { _raw: tc.args }
      }
      // 2026-05-02 (R4): 把 cfg.agentId 透传到 hook,让 worker → job_runner 链路
      // 能把 tool_call/tool_result trace 事件 bucket 到正确的 dimension agent
      // (orchestrator 路径 cfg.agentId='agent_basic'/'agent_business'/...).
      // 单 SEARCHER 路径 cfg.agentId 通常未设, fallback='searcher' 跟现有
      // model_round trace 的 fallback 对齐, 不与 'main' 冲突 (worker level).
      onToolCall?.({ name: tc.name, args: argsObj, agentId: cfg.agentId || 'searcher' })
      // R3++ (2026-04-27 续 Two-Phase): cfg.captureEvidenceJobId 给定时,
      // backend 会把 tool result 自动 persist 到 evidence 表 (Phase 1 corpus)。
      const r = await executeToolViaBackend(tc.name, argsObj, cfg.captureEvidenceJobId || null)
      onToolResult?.({ name: tc.name, ok: !!(r && r.ok), result: r, agentId: cfg.agentId || 'searcher' })
      return {
        id: tc.id,
        // tool 消息 content 必须是 string — 把 result 序列化即可,
        // 模型能从 JSON 里抽信息.
        content: typeof r === 'string' ? r : JSON.stringify(r),
      }
    })))

    // 按 toolCalls 原顺序回写 (Promise.all 保序)
    for (let i = 0; i < toolCalls.length; i++) {
      msgs.push({
        role: 'tool',
        tool_call_id: toolCalls[i].id || `call_${round}_${i}`,
        content: results[i].content,
      })
    }
    if (runtimeJobId) {
      await recordGenerationCheckpoint(runtimeJobId, {
        phase: 'tool_loop',
        agentId: cfg.agentId || 'searcher',
        roundIndex: round,
        messages: msgs,
        partialOutput: finalContent,
        model: cfg.model,
        sourceIdx: cfg.sourceIdx,
        inputHash,
      })
    }
    // 注意: 这里没有显式判 finishReason — 只要 toolCalls 非空, 就当作模型还要再来一轮.
    // 这是为了兼容某些上游网关 finish_reason 发 'stop' 但同时给了 tool_calls 的情况.
  }

  // R3++ (2026-04-27 续 P2 fix): 双重防护兜底。理论上前面 isLastRound='none' 已能逼出
  // content,但极少数模型(实测 gpt-5.5 在某些非英语企业名上)即使 tool_choice='none'
  // 也回空 content。此时做一次紧急 no-tools 重试,append 一个 user 消息明确要求
  // "基于以上工具结果直接给出最终回答",几乎不会再失败。
  //
  // Bug audit (2026-05-02): emergency retry was previously untraced — when it
  // fired in production we had no way to see how often, on which models, or
  // for how long. Trace it the same way regular tool_loop rounds are traced
  // so ops can grep agent_id='*_emergency' to surface latent model issues.
  if (!finalContent.trim()) {
    const emergencyAgentId = (cfg.agentId || 'searcher') + '_emergency'
    const emergencyStarted = Date.now()
    if (runtimeJobId) {
      await recordGenerationTraceEvent(runtimeJobId, {
        phase: 'tool_loop',
        agentId: emergencyAgentId,
        spanType: 'model_round',
        name: 'emergency_no_tools_retry',
        status: 'started',
        sourceIdx: cfg.sourceIdx,
        meta: { reason: 'tool_choice=none still returned empty content' },
      })
    }
    try {
      const { body: emergencyBody } = await _buildBody(sysMsg, userContent, cfg)
      emergencyBody.messages = [
        ...msgs,
        { role: 'user', content: '请基于上述工具调用获得的所有信息,直接给出最终回答。不要再调用任何工具。' },
      ]
      const resp = await proxyStreamRaw(cfg.sourceIdx, cfg.model, emergencyBody)
      finalContent = await readStream(resp, { onContent, onThink, onProgress }, {
        promoteReasoningToContent: _requiresReasoningReplay(cfg.model),
      })
      if (runtimeJobId) {
        await recordGenerationTraceEvent(runtimeJobId, {
          phase: 'tool_loop',
          agentId: emergencyAgentId,
          spanType: 'model_round',
          name: 'emergency_no_tools_retry',
          status: finalContent.trim() ? 'ok' : 'empty',
          latencyMs: Date.now() - emergencyStarted,
          sourceIdx: cfg.sourceIdx,
          meta: { contentLen: finalContent.length },
        })
      }
    } catch (e) {
      if (runtimeJobId) {
        await recordGenerationTraceEvent(runtimeJobId, {
          phase: 'tool_loop',
          agentId: emergencyAgentId,
          spanType: 'model_round',
          name: 'emergency_no_tools_retry',
          status: 'error',
          latencyMs: Date.now() - emergencyStarted,
          sourceIdx: cfg.sourceIdx,
          errorCode: e?.name || 'Error',
          message: e?.message || String(e),
        })
      }
      throw e
    }
  }
  return finalContent
}
