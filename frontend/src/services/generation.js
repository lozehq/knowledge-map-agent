// 主协调器: 把 prompt + LLM 调用 + JSON 修复 + 模板注入串起来.
// 旧版分散在 js/generate.js, 这里统一在一个 ESM 模块, 但每个函数职责对照旧版.
//
// 公开 API:
//   generate(userInput, tplType, cfg, hooks) -> Promise<{ html, jsonData, tplType }>
//     - userInput: 用户输入文本
//     - tplType: 'report' | 'panorama' | 'apidoc' | 'disclosure'
//     - cfg: { sourceIdx, model, thinkOn? }
//     - hooks: { onStep(text), onContent(c,full), onThink(c,full), onProgress({contentLen,thinkLen}) }
//
// 'both' 不在这层处理 — 调用方自己 loop 两次 (report + panorama). 这样 generate 的语义更纯.

// R3++ (2026-04-26 续): 加 .js 后缀让 Node ESM 严格解析能 import 这个文件
// (vite 也接受带 .js 后缀的 relative import, 行为不变).
import { callOpenAI, executeGenerationTool, fetchEvidenceCorpus, fetchEvidenceRows, pLimit, recordGenerationTraceEvent } from './genApi.js'
import { tryRepairRaw, parseOrThrow, extractJSON, diagnoseJsonFailure } from './jsonRepair.js'
import { RPT_PROMPT, PAN_PROMPT_SKELETON, PAN_PROMPT_DETAIL, APIDOC_PROMPT, DISCLOSURE_PROMPT, ENTERPRISE_PROMPT, CONTRACT_REVIEW_PROMPT, SEARCHER_PROMPT, buildExtractorPrompt, DIMENSION_LIST, DIMENSION_LABEL, buildDimensionAgentPrompt } from './genPrompts.js'
import { injectReport, injectPanorama, injectApidoc, buildDisclosureHTML, buildContractReviewHTML, buildFallbackHTML, injectEnterprise } from './genInject.js'
import { truncateSkeletonByMaxAgents } from './panoramaTruncate.js'
import { buildPanoramaPlan, formatPanoramaPlanForPrompt } from './panoramaPlan.js'
import { getTemplate } from './genTemplates.js'
import { getSearcherMaxToolRounds, shouldUseEnterpriseTwoPhase } from './generationPolicy.js'
import { analyzeEnterpriseEvidenceCoverage, buildEnterpriseCoverageRetryMessage, buildEnterpriseDimensionFallbackSearches, formatEnterpriseCoverageForPrompt, selectEnterpriseWeakLeadFetches } from './enterpriseCoverage.js'
import { normalizeEnterpriseSourceAudit } from './enterpriseSourceAudit.js'
import { buildEnterpriseFallbackReport } from './enterpriseFallback.js'
import { buildEnterpriseSearchPlan, formatEnterpriseSearchPlanForPrompt } from './enterpriseSearchPlan.js'
import { runEnterpriseDeterministicPhase1 } from './enterpriseDeterministicExecutor.js'

const PHASE2_EXTRACTOR_FALLBACK_MODELS = ['Pro/zai-org/GLM-5.1', 'deepseek-ai/DeepSeek-V4-Flash', 'Pro/moonshotai/Kimi-K2.6']

function phase2ExtractorModels(model) {
  const seen = new Set()
  return [model, ...PHASE2_EXTRACTOR_FALLBACK_MODELS]
    .filter(Boolean)
    .filter(item => {
      const key = String(item).toLowerCase()
      if (seen.has(key)) return false
      seen.add(key)
      return true
    })
}

export async function generate(userInput, tplType, cfg, hooks = {}) {
  const { onStep } = hooks
  // R3++ (2026-04-26): cfg.fileText 是已经预提取好的所有附件文本 (HomeView 在调
  // generate 之前用 fileExtract.extractFile 把 PDF/docx/xlsx/csv/txt 解析成文本,
  // 拼成单一字符串). 这里直接拼到 prompt 末尾, 保持跟旧版 generate.js 的 getUploadedTextOnly()
  // 同语义. 无附件场景 cfg.fileText 是空字符串, 跟 MVP 阶段一致.
  const fileText = cfg.fileText || ''
  const sysMsg = ''    // 旧版 spEnabled 全局开关, 新版 MVP 用空 system message; 后续可从 cfg 接

  // R3++ (2026-04-27): Two-Phase Pipeline 启动条件 — 任何 enableTools=true 的 job 都走两阶段。
  // - Phase 1 (Searcher): 只调工具不写报告,corpus 自动 persist 到 evidence 表
  // - Phase 2 (Extractor): 无工具,基于 corpus dump 输出严格 JSON
  // - jobId 必须有 (worker 启动时塞进 cfg.jobId,浏览器侧不会跑 enableTools 路径所以无影响)
  // - 从 Phase 1 切到 Phase 2 时 cfg.tools=undefined / captureEvidenceJobId=null,
  //   防止 Extractor 还在 callOpenAI 工具循环
  const useTwoPhase = shouldUseEnterpriseTwoPhase(tplType, cfg)
  let enterpriseCoveragePrompt = ''
  if (useTwoPhase) {
    onStep?.('Phase 1/2: 正在搜集资料...')
    try {
      let existingEvidenceRows = []
      try {
        existingEvidenceRows = await fetchEvidenceRows(cfg.jobId)
      } catch { /* fall through to fresh search */ }
      if (existingEvidenceRows.length > 0) {
        hooks?.onStep?.(`Phase 1/2: 检测到已有证据 ${existingEvidenceRows.length} 条,跳过初始搜集并继续恢复...`)
        await recordGenerationTraceEvent(cfg.jobId, {
          phase: 'resume',
          agentId: 'searcher',
          spanType: 'checkpoint',
          name: 'existing_evidence_resume',
          status: 'ok',
          meta: { evidenceCount: existingEvidenceRows.length },
        })
      } else if (tplType === 'enterprise' && cfg.enterpriseDeterministic !== false) {
        let deterministicResult = null
        try {
          deterministicResult = await runEnterpriseDeterministicPhase1(userInput, cfg, hooks)
        } catch (e) {
          console.warn('[two-phase] deterministic enterprise phase error:', e?.message || e)
          hooks?.onStep?.('Phase 1/2: 固定采集异常,切换原有搜集链路...')
          await recordGenerationTraceEvent(cfg.jobId, {
            phase: 'deterministic_enterprise',
            agentId: 'deterministic_executor',
            spanType: 'phase_error',
            name: 'deterministic_phase1_error',
            status: 'error',
            errorCode: e?.name || 'Error',
            message: String(e?.message || e).slice(0, 500),
          })
        }
        if (!deterministicResult?.evidenceCount) {
          hooks?.onStep?.('Phase 1/2: 固定采集未形成有效证据,切换原有搜集链路...')
          if (cfg.orchestrator) {
            await runOrchestratorPhase1(userInput, cfg, hooks, tplType)
          } else {
            await runSearcherPhase(userInput, cfg, hooks, tplType)
          }
        }
      } else if (cfg.orchestrator) {
        // R4 (2026-05-02): Orchestrator-worker — 6 parallel dimension sub-agents.
        // 默认关闭 (cfg.orchestrator !== true), 用户/调用方显式打开。
        await runOrchestratorPhase1(userInput, cfg, hooks, tplType)
      } else {
        await runSearcherPhase(userInput, cfg, hooks, tplType)
      }
    } catch (e) {
      // Searcher 失败不致命 — corpus 可能仍部分写入 (前几轮工具调用已 persist)。
      // 继续走 Phase 2,基于已有 corpus 尽力出报告。
      console.warn('[two-phase] searcher phase error:', e?.message || e)
      // 用户文案柔化: trace 端的 'searcher_failed' 仍记录原始 e.message 给运维.
      onStep?.('正在切换到现有资料继续生成...')
    }
    if (tplType === 'enterprise') {
      try {
        enterpriseCoveragePrompt = await runEnterpriseCoverageGate(userInput, cfg, hooks)
      } catch (e) {
        console.warn('[two-phase] enterprise coverage gate error:', e?.message || e)
        // 用户文案柔化: trace 端的 coverage_gate 事件保留 e.message.
        onStep?.('正在校验已搜集资料,继续生成...')
      }
    }
    onStep?.('Phase 2/2: 基于资料提炼报告...')
  }

  let jsonData
  try {
    if (tplType === 'panorama') {
      if (!useTwoPhase) onStep?.('正在生成知识地图...')
      jsonData = await genPanorama(userInput, fileText, sysMsg, cfg, hooks)
    } else if (tplType === 'apidoc') {
      if (!useTwoPhase) onStep?.('正在生成实施方案...')
      jsonData = await genApidoc(userInput, fileText, sysMsg, cfg, hooks, useTwoPhase)
    } else if (tplType === 'disclosure') {
      if (!useTwoPhase) onStep?.('正在生成技术交底书...')
      const data = await genDisclosure(userInput, fileText, sysMsg, cfg, hooks, useTwoPhase)
      return { html: buildDisclosureHTML(data), jsonData: data, tplType }
    } else if (tplType === 'contract') {
      if (!useTwoPhase) onStep?.('正在进行合同审查...')
      const markdown = await genContractReview(userInput, fileText, sysMsg, cfg, hooks)
      return { html: buildContractReviewHTML(markdown), jsonData: { markdown }, tplType }
    } else if (tplType === 'enterprise') {
      if (!useTwoPhase) onStep?.('正在进行企业背调分析...')
      let enterpriseEvidenceRows = []
      if (useTwoPhase) {
        try {
          enterpriseEvidenceRows = await fetchEvidenceRows(cfg.jobId)
        } catch (e) {
          console.warn('[enterprise] source audit evidence fetch error:', e?.message || e)
        }
      }
      let enterpriseData
      try {
        enterpriseData = await genEnterprise(userInput, fileText, sysMsg, cfg, hooks, useTwoPhase, enterpriseCoveragePrompt)
      } catch (e) {
        if (!useTwoPhase || !enterpriseEvidenceRows.length) throw e
        enterpriseData = buildEnterpriseFallbackReport(userInput, enterpriseEvidenceRows, e)
        if (!enterpriseData) throw e
        // 用户文案柔化: trace 端 enterprise_fallback 事件 record 原始错误.
        hooks?.onStep?.(`正在基于已搜集的 ${enterpriseEvidenceRows.length} 条资料生成报告...`)
        await recordGenerationTraceEvent(cfg.jobId, {
          phase: 'enterprise_fallback',
          agentId: 'extractor',
          spanType: 'fallback',
          name: 'enterprise_fallback_used',
          status: 'degraded',
          errorCode: e?.name || 'ExtractorFailed',
          message: String(e?.message || e).slice(0, 500),
          meta: { evidenceCount: enterpriseEvidenceRows.length },
        })
      }
      jsonData = normalizeEnterpriseSourceAudit(enterpriseData, enterpriseEvidenceRows)
    } else {
      // 默认 report
      if (!useTwoPhase) onStep?.('正在生成概念方案...')
      jsonData = await genReport(userInput, fileText, sysMsg, cfg, hooks, useTwoPhase)
    }
  } catch (e) {
    if (e?.html) return { html: e.html, jsonData: null, tplType }
    throw e
  }

  // 注入模板
  const tplContent = getTemplate(tplType)
  if (!tplContent) {
    console.warn('[KM] Template missing, using fallback HTML')
    return { html: buildFallbackHTML(jsonData, tplType), jsonData, tplType }
  }
  let html
  if (tplType === 'report') html = injectReport(tplContent, jsonData)
  else if (tplType === 'panorama') html = injectPanorama(tplContent, jsonData)
  else if (tplType === 'enterprise') html = injectEnterprise(tplContent, jsonData)
  else html = injectApidoc(tplContent, jsonData)
  return { html, jsonData, tplType }
}

// ── 各企业场景检测 + 额外 prompt 引导 ─────────────────────────────────
//
// R3++ (2026-04-27): 对照测试发现 GPT-5.5/Claude 4.6 默认都不主动搜知识产权 / 财务详情 /
// 市场份额这 3 个维度。这是 prompt 引导问题,不是模型能力问题 —— 因此对企业类输入
// 加显式 5 项引导。检测规则:input 含企业实体高频词时 append。仅在 cfg.tools 非空时
// 加(enableTools=true),否则模型只能编造,不如不加。
const _ENTERPRISE_KEYWORDS = /(?:企业|公司|股份|有限|集团|科技|网络|银行|证券|保险|基金|事务所|中心|学院|医院|大学)/

function _isEnterpriseInput(input) {
  return _ENTERPRISE_KEYWORDS.test(input || '')
}

const ENTERPRISE_GUIDANCE = '\n\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n【企业调查场景必查 5 项】检测到用户在做企业调查,除上述通用结构外,必须用工具实际搜索补齐以下高价值维度(每项至少 1 条数据,不可凭训练数据猜):\n\n1. 知识产权资产: 商标注册数量(至少 1 个具体商标名),专利授权数量,软著登记数量;\n2. 财务表现(近 3 年): 营收 / 净利润 / 总资产 / 资产负债率 / 经营现金流(如不可获得明确写"未公开披露");\n3. 行业排名 / 市场份额: 在同类企业中的排名 OR 市占率百分比 OR 主要竞争对手名单;\n4. 合规风险: 司法案件(列举裁判文书号或案件名称)/ 行政处罚记录 / 失信被执行人(若确认无也要明确写"经核查未发现");\n5. 管理团队: 总经理 / 董事长 / 党委书记 / 监事 至少 4 个职位的真实姓名(不可写"某某"或留空).\n\n以上 5 项必须用 web_search 实际查询并将结果纳入 cards 字段。如多渠道搜索后仍查不到,必须明确写"经多渠道搜索未公开披露",绝不允许编造数字或名字。'

// ── Phase 1: Searcher Agent ────────────────────────────────────
//
// 输入: 用户需求 + cfg.tools + cfg.jobId
// 行为: 调 callOpenAI 走 tool loop,每条 tool result 自动 persist 到 evidence 表
//       (因 cfg.captureEvidenceJobId 已设),LLM 最终只输出"维度覆盖统计 JSON"
// 输出: void (corpus 已落库,Phase 2 直接读)
//
// 2026-04-29 fix: Bug B (docs/UX_BUG_JOB_INIT_FREEZE.md) — 旧实现里 hooks 只透传到
// callOpenAI,Phase 1 corpus 阶段每轮 LLM 调用 + 工具执行可能 30-60s,前端整个 7 分钟
// 看不到任何 progress 事件 (qwen3.6-plus 实测 431s 完成期间 stream_text 一直是 0 字节)。
// 现在包装 hooks: 每次 onToolCall 前 emit step "🔍 [N] tool: query",每次 onToolResult
// 后 emit step "✅/⚠️ tool (累计 N/M)",让用户在每个工具调用边界都能看到进度。
async function runSearcherPhase(userInput, cfg, hooks, tplType = 'report') {
  let toolCallNo = 0
  let okCount = 0
  let failCount = 0

  // 双发: onStep 更 progress 字段 (H3 标题), onContent 注入 stream_text 让前端流式
  // 看到工具调用历史 (job_runner.py 'step' 事件只更 progress 单字段,会被覆盖)。
  // jsonRepair 后续从 stream_text 提取 JSON 时已能跳过 <think>/markdown 等非 JSON 文字,
  // [step] 前缀行同样不会干扰 (实测见 docs/UX_BUG_JOB_INIT_FREEZE.md)。
  const stepVisible = (text) => {
    hooks?.onStep?.(text)
    hooks?.onContent?.(`\n[step] ${text}\n`, '')
  }

  const wrappedHooks = {
    ...hooks,
    onToolCall: (e) => {
      toolCallNo++
      // 优先显示 query 关键字 (web_search) 或 url (fetch_url),否则降级到 JSON 字符串
      const arg = e?.args?.query
        || e?.args?.url
        || (() => { try { return JSON.stringify(e?.args || {}) } catch { return '' } })()
      stepVisible(`🔍 [${toolCallNo}] ${e?.name || 'tool'}: ${String(arg).slice(0, 50)}`)
      hooks?.onToolCall?.(e)
    },
    onToolResult: (e) => {
      if (e?.ok) okCount++
      else failCount++
      const status = e?.ok ? '✅' : '⚠️'
      const tail = e?.ok ? '' : `: ${String(e?.result?.error || '').slice(0, 60)}`
      stepVisible(`${status} ${e?.name || 'tool'} (累计 ${okCount} 成功 / ${failCount} 失败)${tail}`)
      hooks?.onToolResult?.(e)
    },
  }

  const maxToolRounds = getSearcherMaxToolRounds(tplType)
  stepVisible(`Phase 1/2: 启动企业资料搜集 (6 维度,最多 ${maxToolRounds} 轮工具调用)...`)
  const enterprisePlanText = (tplType === 'enterprise' || _isEnterpriseInput(userInput))
    ? formatEnterpriseSearchPlanForPrompt(buildEnterpriseSearchPlan(userInput))
    : ''
  const userMsg = '请对以下目标做企业资料搜集:\n\n' + (userInput || '')
    + (enterprisePlanText ? `\n\n${enterprisePlanText}` : '')
    + '\n\n开始按 6 个维度搜索,完成后输出维度覆盖统计 JSON。'
  // 关键: tools 保留,但 captureEvidenceJobId 设上让 backend persist;
  //       企业调查给到 24 轮,其它模板给到 12 轮 (比单阶段的 8 多,因为只搜)
  const searcherCfg = {
    ...cfg,
    agentId: 'searcher',
    captureEvidenceJobId: cfg.jobId,
    maxToolRounds,
  }
  await callOpenAI(SEARCHER_PROMPT, userMsg, searcherCfg, wrappedHooks)
  stepVisible(`Phase 1/2: 资料搜集完成 (共 ${toolCallNo} 次工具调用, ${okCount} 成功 / ${failCount} 失败)`)
  // 不解析返回值 — corpus 已经落 evidence 表,Phase 2 自己拉
}


// R4 (2026-05-02): Orchestrator-worker Phase 1 — 6 parallel dimension sub-agents.
//
// 把单一 SEARCHER LLM 调用替换成 6 个 dimension agent 并行跑, 每个有自己的
// messages context / tool budget / agentId. checkpoint + trace 表已经按
// (job_id, phase, agent_id, round_index) unique 设计, 多 agent 自然写入不冲突.
//
// Anthropic 数据: ~15× chat tokens for ~90% quality lift on BrowseComp.
// 我们的实现是"轻量版" — 6 个固定维度而非 lead-agent dynamic planning,
// 因为企业调查的 6 个维度是稳定可枚举的, 不需要动态规划开销.
//
// 触发: cfg.orchestrator === true. 默认关闭, 调用方/用户显式打开.
//
// 评估: 6 agent × 5 rounds = 30 总轮次 (vs 单 SEARCHER 24), 略多但并行, wallclock
// 应 ~3-5× 速度. 每 agent 自带短 context, 总 token 反而可能下降. 与 Anthropic
// 15× cost 不同, 因为我们不用 lead/sub-agent compress 来回, 是纯 fan-out.
async function runOrchestratorPhase1(userInput, cfg, hooks, tplType = 'report') {
  let totalToolCalls = 0
  let totalOk = 0
  let totalFail = 0
  const stepVisible = (text) => {
    hooks?.onStep?.(text)
    hooks?.onContent?.(`\n[step] ${text}\n`, '')
  }

  const dims = (Array.isArray(cfg.dimensions) && cfg.dimensions.length)
    ? cfg.dimensions.filter((d) => DIMENSION_LIST.includes(d))
    : DIMENSION_LIST.slice()
  if (!dims.length) {
    stepVisible('Phase 1/2: orchestrator 维度列表为空, 退化为单 agent SEARCHER 路径')
    return await runSearcherPhase(userInput, cfg, hooks, tplType)
  }
  const perAgentRounds = Math.max(3, Math.min(8, Number(cfg.perAgentRounds) || 5))
  const concurrency = Math.max(2, Math.min(dims.length, Number(cfg.orchestratorConcurrency) || 6))

  stepVisible(`Phase 1/2: 启动 ${dims.length} 个维度 agent 并行搜集 (每 agent 最多 ${perAgentRounds} 轮, 并发 ${concurrency})...`)

  const enterprisePlanText = (tplType === 'enterprise' || _isEnterpriseInput(userInput))
    ? formatEnterpriseSearchPlanForPrompt(buildEnterpriseSearchPlan(userInput))
    : ''

  const limit = pLimit(concurrency)

  // orchestrator 启动 trace
  await recordGenerationTraceEvent(cfg.jobId, {
    phase: 'orchestrator',
    agentId: 'orchestrator_lead',
    spanType: 'phase_start',
    name: 'orchestrator_phase1_start',
    status: 'ok',
    meta: { dimensions: dims, perAgentRounds, concurrency, tplType },
  })

  const tStart = Date.now()
  const tasks = dims.map((dim) => limit(async () => {
    const agentId = `agent_${dim}`
    const label = DIMENSION_LABEL[dim] || dim
    const tAgentStart = Date.now()
    let agentToolCalls = 0
    let agentOk = 0
    let agentFail = 0

    const agentHooks = {
      ...hooks,
      onToolCall: (e) => {
        agentToolCalls++
        totalToolCalls++
        const arg = e?.args?.query || e?.args?.url
          || (() => { try { return JSON.stringify(e?.args || {}) } catch { return '' } })()
        stepVisible(`🔍 [${label}#${agentToolCalls}] ${e?.name || 'tool'}: ${String(arg).slice(0, 50)}`)
        hooks?.onToolCall?.(e)
      },
      onToolResult: (e) => {
        if (e?.ok) { agentOk++; totalOk++ } else { agentFail++; totalFail++ }
        const status = e?.ok ? '✅' : '⚠️'
        const tail = e?.ok ? '' : `: ${String(e?.result?.error || '').slice(0, 60)}`
        stepVisible(`${status} [${label}] ${e?.name || 'tool'} (本 agent ${agentOk}成/${agentFail}败, 全局 ${totalOk}/${totalToolCalls})${tail}`)
        hooks?.onToolResult?.(e)
      },
    }

    const sysPrompt = buildDimensionAgentPrompt(dim)
    const userMsg = '请对以下目标做企业资料搜集 (你只负责本维度):\n\n' + (userInput || '')
      + (enterprisePlanText ? `\n\n${enterprisePlanText}` : '')
      + `\n\n你的 agentId: ${agentId}, 维度: ${label} (${dim}). 严格按工具优先级搜索, 完成后输出 1 行 JSON 收尾.`

    const agentCfg = {
      ...cfg,
      // 关键: 每 agent 自己的 agentId, 让 checkpoint/trace 表能按 agent 分桶
      agentId,
      captureEvidenceJobId: cfg.jobId,
      maxToolRounds: perAgentRounds,
      // 子 agent 不再 fan-out (避免无限递归)
      orchestrator: false,
      dimensions: undefined,
    }

    try {
      await callOpenAI(sysPrompt, userMsg, agentCfg, agentHooks)
      const latencyMs = Date.now() - tAgentStart
      return { dim, label, ok: true, calls: agentToolCalls, okCalls: agentOk, failCalls: agentFail, latencyMs }
    } catch (e) {
      const latencyMs = Date.now() - tAgentStart
      console.warn(`[orchestrator] agent ${agentId} failed:`, e?.message || e)
      if (agentOk > 0) {
        stepVisible(`⚠️ [${label}] 已采集 ${agentOk} 条资料,收尾失败: ${String(e?.message || e).slice(0, 60)}`)
        return {
          dim, label, ok: true, partial: true,
          calls: agentToolCalls, okCalls: agentOk, failCalls: agentFail,
          latencyMs,
          error: String(e?.message || e).slice(0, 200),
        }
      }
      stepVisible(`⚠️ [${label}] 子 agent 失败: ${String(e?.message || e).slice(0, 80)}`)
      return {
        dim, label, ok: false,
        calls: agentToolCalls, okCalls: agentOk, failCalls: agentFail,
        latencyMs,
        error: String(e?.message || e).slice(0, 200),
      }
    }
  }))

  const settled = await Promise.allSettled(tasks)
  const results = settled.map((r) => (r.status === 'fulfilled' ? r.value : { ok: false, error: String(r.reason).slice(0, 200) }))
  const okAgents = results.filter((s) => s && s.ok).length
  const totalLatencyMs = Date.now() - tStart

  stepVisible(
    `Phase 1/2: ${dims.length} 维度并行完成 ` +
    `(${okAgents}/${dims.length} agent 成功, 共 ${totalToolCalls} 次工具调用, ` +
    `${totalOk} 成功 / ${totalFail} 失败, 总耗时 ${(totalLatencyMs / 1000).toFixed(1)}s)`
  )

  // orchestrator 收尾 trace
  await recordGenerationTraceEvent(cfg.jobId, {
    phase: 'orchestrator',
    agentId: 'orchestrator_lead',
    spanType: 'phase_complete',
    name: 'orchestrator_phase1_done',
    status: okAgents === dims.length ? 'ok' : (okAgents > 0 ? 'partial' : 'failed'),
    latencyMs: totalLatencyMs,
    meta: {
      dimensions: dims,
      perAgentRounds,
      concurrency,
      totalToolCalls,
      totalOk,
      totalFail,
      okAgents,
      perAgentResults: results,
    },
  })
}


async function runEnterpriseCoverageGate(userInput, cfg, hooks) {
  const stepVisible = (text) => {
    hooks?.onStep?.(text)
    hooks?.onContent?.(`\n[step] ${text}\n`, '')
  }

  let rows = await fetchEvidenceRows(cfg.jobId)
  let coverage = analyzeEnterpriseEvidenceCoverage(rows, { targetText: userInput })
  await recordGenerationTraceEvent(cfg.jobId, {
    phase: 'coverage_gate',
    agentId: 'coverage_gate',
    spanType: 'coverage',
    name: 'coverage_analyzed',
    status: coverage.pass ? 'ok' : 'incomplete',
    meta: { coveredCount: coverage.coveredCount, total: coverage.total, missing: coverage.missing || [] },
  })
  stepVisible(`Phase 1/2: 企业证据覆盖率 ${coverage.coveredCount}/${coverage.total}`)

  if (!coverage.pass) {
    const missingText = coverage.missing
      .map(key => coverage.dimensions?.[key]?.label || key)
      .join('、')
    stepVisible(`Phase 1/2: 发现证据不足维度 ${missingText},先检查弱线索...`)
    const fallbackSearches = buildEnterpriseDimensionFallbackSearches(userInput, coverage)
    if (fallbackSearches.length) {
      stepVisible(`Phase 1/2: 对缺失维度执行确定性备用搜索 ${fallbackSearches.length} 次...`)
      let okCount = 0
      let failCount = 0
      for (const item of fallbackSearches) {
        hooks?.onToolCall?.({ name: item.toolName, args: item.args, deterministic: true, fallback: true, dimensionKey: item.dimensionKey })
        const result = await executeGenerationTool(item.toolName, item.args, cfg.jobId)
        if (result?.ok) okCount++
        else failCount++
        hooks?.onToolResult?.({ name: item.toolName, ok: !!result?.ok, result, deterministic: true, fallback: true, dimensionKey: item.dimensionKey })
      }
      await recordGenerationTraceEvent(cfg.jobId, {
        phase: 'coverage_gate',
        agentId: 'coverage_gate',
        spanType: 'fallback',
        name: 'dimension_fallback_search_completed',
        status: failCount ? 'degraded' : 'ok',
        meta: { okCount, failCount, dimensions: fallbackSearches.map(item => item.dimensionKey) },
      })
      rows = await fetchEvidenceRows(cfg.jobId)
      coverage = analyzeEnterpriseEvidenceCoverage(rows, { targetText: userInput })
      stepVisible(`Phase 1/2: 备用搜索后企业证据覆盖率 ${coverage.coveredCount}/${coverage.total}`)
    }
    const weakLeadFetches = selectEnterpriseWeakLeadFetches(rows, coverage, { targetText: userInput })
    if (weakLeadFetches.length) {
      stepVisible(`Phase 1/2: 找到 ${weakLeadFetches.length} 条弱线索,自动抓取全文...`)
      const limit = pLimit(3)
      let okCount = 0
      let failCount = 0
      await Promise.all(weakLeadFetches.map((lead, index) => limit(async () => {
        const label = `${lead.dimensionLabel}: ${lead.title || lead.url}`
        stepVisible(`Phase 1/2: 弱线索抓取 ${index + 1}/${weakLeadFetches.length} ${label.slice(0, 80)}`)
        hooks?.onToolCall?.({ name: lead.toolName, args: lead.args, deterministic: true, dimensionKey: lead.dimensionKey })
        const result = await executeGenerationTool(lead.toolName, lead.args, cfg.jobId)
        if (result?.ok) okCount++
        else failCount++
        hooks?.onToolResult?.({ name: lead.toolName, ok: !!result?.ok, result, deterministic: true, dimensionKey: lead.dimensionKey })
      })))
      stepVisible(`Phase 1/2: 弱线索抓取完成 (${okCount} 成功 / ${failCount} 失败)`)
      rows = await fetchEvidenceRows(cfg.jobId)
      coverage = analyzeEnterpriseEvidenceCoverage(rows, { targetText: userInput })
      await recordGenerationTraceEvent(cfg.jobId, {
        phase: 'coverage_gate',
        agentId: 'coverage_gate',
        spanType: 'coverage',
        name: 'weak_lead_fetch_completed',
        status: coverage.pass ? 'ok' : 'incomplete',
        meta: { coveredCount: coverage.coveredCount, total: coverage.total, okCount, failCount, missing: coverage.missing || [] },
      })
      stepVisible(`Phase 1/2: 弱线索抓取后企业证据覆盖率 ${coverage.coveredCount}/${coverage.total}`)
    } else {
      stepVisible('Phase 1/2: 没有可自动抓取的弱线索,进入补搜...')
    }
  }

  if (!coverage.pass) {
    const missingText = coverage.missing
      .map(key => coverage.dimensions?.[key]?.label || key)
      .join('、')
    stepVisible(`Phase 1/2: 仍缺失 ${missingText},追加一轮补搜...`)
    const retryCfg = {
      ...cfg,
      agentId: 'coverage_retry',
      captureEvidenceJobId: cfg.jobId,
      maxToolRounds: 8,
    }
    await callOpenAI(
      SEARCHER_PROMPT,
      buildEnterpriseCoverageRetryMessage(userInput, coverage),
      retryCfg,
      hooks,
    )
    rows = await fetchEvidenceRows(cfg.jobId)
    coverage = analyzeEnterpriseEvidenceCoverage(rows, { targetText: userInput })
    await recordGenerationTraceEvent(cfg.jobId, {
      phase: 'coverage_gate',
      agentId: 'coverage_gate',
      spanType: 'coverage',
      name: 'coverage_retry_completed',
      status: coverage.pass ? 'ok' : 'incomplete',
      meta: { coveredCount: coverage.coveredCount, total: coverage.total, missing: coverage.missing || [] },
    })
    stepVisible(`Phase 1/2: 补搜后企业证据覆盖率 ${coverage.coveredCount}/${coverage.total}`)
  }

  return formatEnterpriseCoverageForPrompt(coverage)
}

// ── Phase 2: Extractor 路径助手 ─────────────────────────────────
//
// 调用方传 useTwoPhase=true 时,把"原 single-pass user content + RPT_PROMPT"
// 替换成"corpus dump + 原 schema prompt",且**cfg 剥 tools** 防止 Extractor
// 再调工具(它的角色严格只读 corpus)。
async function _callExtractor(originalUserContent, schemaPrompt, cfg, hooks, coverageText = '') {
  // 拉 Phase 1 持久化的 corpus
  const corpus = await fetchEvidenceCorpus(cfg.jobId)
  const sysMsg = buildExtractorPrompt(corpus, coverageText)
  // 用户消息保留原结构 — schema prompt 同样需要,只是 system 多了 corpus
  const userMsg = originalUserContent
    + '\n\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n以下是你必须严格遵守的输出格式要求:\n'
    + schemaPrompt
    + '\n\n现在立即输出纯JSON,以{开头:'
  // cfg 剥 tools — Extractor 不能再调工具
  const extractorCfg = { ...cfg, agentId: 'extractor', tools: undefined, captureEvidenceJobId: null }
  return await callExtractorWithModelFallback(sysMsg, userMsg, extractorCfg, hooks)
}

export async function callExtractorWithModelFallback(sysMsg, userMsg, cfg, hooks = {}, callFn = callOpenAI, traceFn = recordGenerationTraceEvent) {
  const models = phase2ExtractorModels(cfg?.model)
  let lastError = null
  for (let i = 0; i < models.length; i++) {
    const model = models[i]
    const attemptCfg = { ...cfg, model }
    const started = Date.now()
    try {
      if (i > 0) {
        // 用户文案柔化: 不暴露具体 model id (是内部信息); trace 写完整模型名.
        hooks?.onStep?.('正在切换备用模型继续生成...')
        if (cfg?.jobId) {
          await traceFn(cfg.jobId, {
            phase: 'model_call',
            agentId: cfg.agentId || 'extractor',
            spanType: 'model_round',
            name: 'phase2_extractor_model_fallback',
            status: 'retrying',
            sourceIdx: cfg.sourceIdx,
            message: String(lastError?.message || lastError || '').slice(0, 500),
            meta: { fromModel: models[i - 1], toModel: model, attempt: i + 1 },
          })
        }
      }
      const raw = await callFn(sysMsg, userMsg, attemptCfg, hooks)
      if (i > 0 && cfg?.jobId) {
        await traceFn(cfg.jobId, {
          phase: 'model_call',
          agentId: cfg.agentId || 'extractor',
          spanType: 'model_round',
          name: 'phase2_extractor_model_ok',
          status: 'ok',
          latencyMs: Date.now() - started,
          sourceIdx: cfg.sourceIdx,
          meta: { model, attempt: i + 1, rawLength: String(raw || '').length },
        })
      }
      return raw
    } catch (e) {
      lastError = e
      if (cfg?.jobId) {
        await traceFn(cfg.jobId, {
          phase: 'model_call',
          agentId: cfg.agentId || 'extractor',
          spanType: 'model_round',
          name: 'phase2_extractor_model_failed',
          status: 'error',
          latencyMs: Date.now() - started,
          sourceIdx: cfg.sourceIdx,
          errorCode: e?.name || 'Error',
          message: String(e?.message || e).slice(0, 500),
          meta: { model, attempt: i + 1 },
        })
      }
    }
  }
  throw lastError || new Error('Phase 2 extractor failed')
}

async function _parseJsonWithSecondPass(raw, schemaPrompt, cfg, hooks, label = 'json') {
  const repaired = tryRepairRaw(raw)
  try {
    return parseOrThrow(repaired)
  } catch (firstError) {
    const diag = diagnoseJsonFailure(repaired)
    const canRetry = !!cfg?.jobId
    if (!canRetry) throw firstError

    // 用户文案柔化: 'JSON 解析失败' 让用户以为崩了; trace 写 json_repair 事件.
    hooks?.onStep?.(`正在调整结构化输出 (${label})...`)
    await recordGenerationTraceEvent(cfg.jobId, {
      phase: 'json_repair',
      agentId: 'extractor_json_repair',
      spanType: 'json_parse',
      name: 'phase2_json_first_parse_failed',
      status: 'retrying',
      errorCode: firstError?.name || 'JSONParseError',
      message: String(firstError?.message || firstError).slice(0, 500),
      meta: {
        label,
        diagnostic: diag,
        rawLength: String(raw || '').length,
        repairedLength: String(repaired || '').length,
      },
    })

    const repairSys = '你是严格的 JSON 修复器。你的任务是把模型输出修复为完整、合法、可 JSON.parse 的对象。不要解释,不要输出 Markdown,不要保留注释,只输出 JSON。'
    const repairUser = [
      '目标 schema / 输出要求:',
      schemaPrompt,
      '',
      '第一次解析错误:',
      String(firstError?.message || firstError).slice(0, 2000),
      '',
      '机器诊断:',
      JSON.stringify(diag, null, 2),
      '',
      '原始输出(可能被截断,请尽量补齐缺失闭合符并修复字段格式):',
      String(raw || '').slice(0, 60000),
      '',
      '现在只输出修复后的完整 JSON,以 { 开头,以 } 结尾:',
    ].join('\n')

    const started = Date.now()
    try {
      const retryRaw = await callOpenAI(
        repairSys,
        repairUser,
        { ...cfg, agentId: 'extractor_json_repair', tools: undefined, captureEvidenceJobId: null },
        hooks,
      )
      const retryRepaired = tryRepairRaw(retryRaw)
      const parsed = parseOrThrow(retryRepaired)
      await recordGenerationTraceEvent(cfg.jobId, {
        phase: 'json_repair',
        agentId: 'extractor_json_repair',
        spanType: 'json_parse',
        name: 'phase2_json_second_pass_ok',
        status: 'ok',
        latencyMs: Date.now() - started,
        meta: { label, retryRawLength: String(retryRaw || '').length },
      })
      return parsed
    } catch (retryError) {
      await recordGenerationTraceEvent(cfg.jobId, {
        phase: 'json_repair',
        agentId: 'extractor_json_repair',
        spanType: 'json_parse',
        name: 'phase2_json_second_pass_failed',
        status: 'error',
        latencyMs: Date.now() - started,
        errorCode: retryError?.name || 'JSONRepairFailed',
        message: String(retryError?.message || retryError).slice(0, 500),
        meta: { label },
      })
      throw new Error(
        `JSON解析失败,二次修复仍失败 (${label}).\n`
        + `第一次错误: ${String(firstError?.message || firstError).slice(0, 500)}\n`
        + `第二次错误: ${String(retryError?.message || retryError).slice(0, 500)}`
      )
    }
  }
}

// ── 各模板的生成函数 ──────────────────────────────────────────

async function genReport(userInput, fileText, sysMsg, cfg, hooks, useTwoPhase = false) {
  const hasTools = Array.isArray(cfg?.tools) && cfg.tools.length > 0
  const enterpriseExtra = (hasTools && _isEnterpriseInput(userInput)) ? ENTERPRISE_GUIDANCE : ''
  // 两阶段: 走 Extractor (no tools),user content 直接传原始需求 + fileText
  if (useTwoPhase) {
    const userContent = '用户需求:\n\n' + (userInput || '请根据上传的文件内容进行分析') + fileText
    const raw = await _callExtractor(userContent, RPT_PROMPT + enterpriseExtra, cfg, hooks)
    return await _parseJsonWithSecondPass(raw, RPT_PROMPT + enterpriseExtra, cfg, hooks, 'report')
  }
  const textMsg = '用户需求：\n\n' + (userInput || '请根据上传的文件内容进行分析')
    + fileText
    + '\n\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n以下是你必须严格遵守的输出格式要求：\n'
    + RPT_PROMPT
    + enterpriseExtra
    + '\n\n现在立即输出纯JSON，以{开头：'
  // 2026-05-02 (R4): 单次 callOpenAI 路径 (非两阶段). agentId 用于 trace 表
  // 区分单 shot report 和别的模板 / orchestrator 子 agent. 不覆盖 cfg.agentId
  // 给上层 (chat 路径) 留出自定义空间.
  // 2026-05-20: 走 _parseJsonWithSecondPass 兜底 — DeepSeek V4 Pro 等思考模型偶发
  // 返回 content=''（reasoning_content 有但 content 空）, parseOrThrow 直接抛
  // "JSON解析失败: No JSON found @-1". 改走二次修复后, 一次空响应能自动让另一个
  // LLM 按 schema 重生成, 跟两阶段路径行为一致.
  const raw = await callOpenAI(sysMsg, textMsg, { ...cfg, agentId: cfg.agentId || 'report_oneshot' }, hooks)
  return await _parseJsonWithSecondPass(raw, RPT_PROMPT + enterpriseExtra, cfg, hooks, 'report')
}

async function genApidoc(userInput, fileText, sysMsg, cfg, hooks, useTwoPhase = false) {
  if (useTwoPhase) {
    const userContent = '用户需求:\n\n' + (userInput || '请根据上传的文件内容进行分析') + fileText
    const raw = await _callExtractor(userContent, APIDOC_PROMPT, cfg, hooks)
    return await _parseJsonWithSecondPass(raw, APIDOC_PROMPT, cfg, hooks, 'apidoc')
  }
  const textMsg = '用户需求：\n\n' + (userInput || '请根据上传的文件内容进行分析')
    + fileText
    + '\n\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n'
    + APIDOC_PROMPT
    + '\n\n立即输出纯JSON：'
  const raw = await callOpenAI(sysMsg, textMsg, { ...cfg, agentId: cfg.agentId || 'apidoc_oneshot' }, hooks)
  const repaired = tryRepairRaw(raw)
  return parseOrThrow(repaired)
}

async function genDisclosure(userInput, fileText, sysMsg, cfg, hooks, useTwoPhase = false) {
  if (useTwoPhase) {
    const userContent = '用户需求:\n\n' + (userInput || '请根据上传的文件内容进行分析') + fileText
    const raw = await _callExtractor(userContent, DISCLOSURE_PROMPT, cfg, hooks)
    return await _parseJsonWithSecondPass(raw, DISCLOSURE_PROMPT, cfg, hooks, 'disclosure')
  }
  const textMsg = '用户需求：\n\n' + (userInput || '请根据上传的文件内容进行分析')
    + fileText
    + '\n\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n'
    + DISCLOSURE_PROMPT
    + '\n\n立即输出纯JSON：'
  const raw = await callOpenAI(sysMsg, textMsg, { ...cfg, agentId: cfg.agentId || 'disclosure_oneshot' }, hooks)
  const repaired = tryRepairRaw(raw)
  return parseOrThrow(repaired)
}

async function genContractReview(userInput, fileText, sysMsg, cfg, hooks) {
  const textMsg = '合同审查输入：\n\n' + (userInput || '请根据上传的合同正文进行审查')
    + fileText
    + '\n\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n'
    + CONTRACT_REVIEW_PROMPT
    + '\n\n现在直接输出Markdown表格：'
  return await callOpenAI(sysMsg, textMsg, { ...cfg, tools: undefined, maxToolRounds: undefined, agentId: cfg.agentId || 'contract_review_oneshot' }, hooks)
}

function _compactPanoramaText(value, max = 80) {
  return String(value || '').replace(/\s+/g, ' ').trim().slice(0, max)
}

function _compactPanoramaDetail(detail) {
  if (!detail || typeof detail !== 'object') return detail
  return {
    ...detail,
    design: _compactPanoramaText(detail.design, 1600),
    method: _compactPanoramaText(detail.method, 1400),
    steps: _compactPanoramaText(detail.steps, 1200),
  }
}

// panorama 双步生成: skeleton 一次大调用 + 每个 agent 单独小调用. 这是因为
// 单次输出 ~30K tokens 容易截断 + JSON 修复也救不回来 — 拆成 N+1 次调用更稳.
async function genPanorama(userInput, fileText, sysMsg, cfg, hooks) {
  const { onStep, onContent, onThink, onProgress } = hooks
  const panoramaPlan = buildPanoramaPlan({ userInput, fileText })

  // ── 第 1 步: 生成结构骨架 (小 JSON, 不会截断) ──
  onStep?.('正在设计方案架构...')
  const skelMsg = '用户需求：\n\n' + (userInput || '请根据上传的文件内容进行分析')
    + fileText
    + '\n\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n'
    + formatPanoramaPlanForPrompt(panoramaPlan)
    + '\n\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n'
    + PAN_PROMPT_SKELETON
    + '\n\n立即输出纯JSON：'
  const raw1 = await callOpenAI(sysMsg, skelMsg, { ...cfg, agentId: cfg.agentId || 'panorama_skeleton', maxTokens: panoramaPlan.skeletonMaxTokens }, { onContent, onThink, onProgress })
  const repaired1 = tryRepairRaw(raw1)
  const skeleton = parseOrThrow(repaired1)
  const moduleCount = (skeleton.modules || []).length
  console.debug(`[KM] Skeleton OK, modules: ${moduleCount}`)

  // ── 第 2 步: 逐 Agent 生成详情 ──
  //
  // 2026-05-07 重写: 老版串行 for 循环 + thinkOn 继承 cfg → 短输入被 skeleton 展开
  // 成 42+ 个 agent 时, 30 分钟硬超时跑不完, think_text 累计 12 万字符. 现在做三件事:
  //   (1) MAX_PANORAMA_AGENTS 按需求复杂度动态截断 — 输出宽度 vs 完成率的 trade-off, 详情见
  //       docs/PANORAMA_TIMEOUT.md (job-149 实测). 同时把超出的 agentName 从
  //       skeleton.modules[].roles[].agentNames 同步移除, 第 3 步合并就不会抛
  //       '详情缺失'. 截断会写一条 trace event 让运维知道发生过, 不静默.
  //   (2) pLimit(3) 并发 — 单 agent latency 60-100s, 串行大量 agent 会超时.
  //       并发 3 后 wallclock 降到 6-10 min. 上游 BlazeAI/SiliconFlow rate limit
  //       够用. 想再放宽改 _DETAIL_CONCURRENCY.
  //
  // 不动 thinkOn: detail 字段仍然受益于推理模型的长链思考, 关掉会让设计套话化.
  // 用动态 MAX_AGENTS + pLimit(3) 控制 wallclock, 不需要再砍 thinking.
  // 质量 > 速度, 别为了省 2 分钟把内容做成模板填空.
  const _DETAIL_CONCURRENCY = 3
  const MAX_PANORAMA_AGENTS = panoramaPlan.maxAgents

  // R5 (2026-05-07): 用 truncateSkeletonByMaxAgents 按 role/module 整块切, 不再
  // 留空 agents:[] 给前端渲染. 老版本 (agentJobs.length=N) 切到一半 role 留空数组,
  // 用户看到 role 标题但 agent 区域空白 (share Q7ZuCZatnUUSlhKsP0TGPQ 14 role 8 空).
  // 纯函数 + 单测见 services/panoramaTruncate.js + test/panorama-truncate.test.mjs.
  const _truncResult = truncateSkeletonByMaxAgents(skeleton, MAX_PANORAMA_AGENTS)
  // mutate 原 skeleton 的 modules 引用, 让后面 line 844+ 的 merge 阶段 walk 新结构.
  skeleton.modules = _truncResult.skeleton.modules
  const agentJobs = _truncResult.agentJobs
  const totalRequested = _truncResult.requested
  if (_truncResult.truncated > 0 && cfg.jobId) {
    // 截断不向前端用户暴露 — 走 trace 即可让运维查询. 用户进度文字保持
    // "Agent N/M" 节奏, 不要让容量管理类文案让人困惑或担心 (用户截图反馈).
    try {
      await recordGenerationTraceEvent(cfg.jobId, {
        phase: 'panorama',
        agentId: 'panorama_skeleton',
        spanType: 'limit',
        name: 'panorama_agent_limit_applied',
        status: 'ok',
        meta: {
          requested: totalRequested,
          kept: agentJobs.length,
          truncated: _truncResult.truncated,
          strategy: 'role_block', // R5: 按 role 整块切 (vs 老版本按 agent 切尾)
          planLevel: panoramaPlan.level,
        },
      })
    } catch { /* trace 失败不能影响主流程 */ }
  }
  const visibleAgentTotal = agentJobs.length

  // detail cfg: 仅关 tools (panorama 不调联网); thinkOn 保留, 跟 cfg 一致 — 推理
  // 让 design/method/steps 内容更深, 不能为省时间砍掉.
  const cfgDetail = { ...cfg, tools: undefined, maxToolRounds: undefined }

  let doneAgents = 0
  const allAgents = []
  const limitDetail = pLimit(_DETAIL_CONCURRENCY)
  await Promise.all(agentJobs.map(({ mod, role, agentName }) => limitDetail(async () => {
    const oneMsg = `模块：${mod.title}\n角色：${role.name}（${role.jd}）\n痛点：${mod.req || ''}\n\n`
      + `请为这1个Agent生成详情（只输出1个JSON对象，不是数组）：\nAgent名称：${agentName}\n\n`
      + PAN_PROMPT_DETAIL
      + `\n\n输出格式：{"agentName":"${agentName}","id":"英文id","label":"${agentName}","design":"...","method":"...","steps":"..."}\n\n只输出这1个JSON对象：`
    try {
      // 2026-05-02 (R4): per-agent agentId 用 sanitized agentName, 让 trace
      // 表能按具体 sub-agent 分桶 (而不是全部挤进 'main'). [^A-Za-z0-9_]
      // 替换成 _ 防止中文 agent 名注入 SQL 风险 + 配 80 字段长度上限.
      const safeName = String(agentName || 'unknown').replace(/[^A-Za-z0-9_]/g, '_').slice(0, 60) || 'unknown'
      const raw2 = await callOpenAI('', oneMsg, { ...cfgDetail, agentId: `panorama_${safeName}`, maxTokens: panoramaPlan.detailMaxTokens }, { onContent, onThink, onProgress })
      const repaired2 = tryRepairRaw(raw2)
      const detail = _compactPanoramaDetail(extractJSON(repaired2))
      if (!detail.agentName) detail.agentName = agentName
      if (!detail.label) detail.label = agentName
      allAgents.push(detail)
      doneAgents++
      onStep?.(`Agent ${doneAgents}/${visibleAgentTotal}: ${agentName}`)
      console.debug(`[KM] Agent OK: ${agentName} design: ${(detail.design || '').length}c`)
    } catch (e) {
      // 单个 agent 失败不能让整盘崩 — 占位填上, 用户至少能看到模块结构
      console.warn(`[KM] Agent failed: ${agentName} ${e.message || e}`)
      const errSnippet = (e.message || String(e)).substring(0, 30)
      allAgents.push({
        agentName,
        label: agentName,
        id: agentName.replace(/\s+/g, '_').toLowerCase(),
        design: `ROLE: ${agentName}\nGOAL: 生成失败(${errSnippet})`,
        method: '① 待重试',
        steps: 'Step 1: 待重试',
      })
      doneAgents++
    }
  })))

  // ── 第 3 步: 合并骨架 + 详情 ──
  for (const mod of skeleton.modules) {
    for (const role of mod.roles || []) {
      const names = role.agentNames || []
      role.agents = names.map(name => {
        const found = allAgents.find(a => a.agentName === name || a.label === name)
        if (!found) throw new Error(`全景图 Agent 详情缺失: ${name}`)
        return {
          id: found.id || name.replace(/\s+/g, '_').toLowerCase(),
          label: name,
          design: found.design,
          method: found.method,
          steps: found.steps,
        }
      })
      delete role.agentNames
    }
  }
  return skeleton
}

// 企业调查生成: 单次 LLM 调用 + 联网工具获取真实数据
async function genEnterprise(userInput, fileText, sysMsg, cfg, hooks, useTwoPhase = false, coverageText = '') {
  if (useTwoPhase) {
    const userContent = '企业调查目标:\n\n' + (userInput || '请根据上传的文件内容进行企业分析') + fileText
    const raw = await _callExtractor(userContent, ENTERPRISE_PROMPT, cfg, hooks, coverageText)
    return await _parseJsonWithSecondPass(raw, ENTERPRISE_PROMPT, cfg, hooks, 'enterprise')
  }
  const textMsg = '企业调查目标：\n\n' + (userInput || '请根据上传的文件内容进行企业分析')
    + fileText
    + '\n\n━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━\n以下是你必须严格遵守的输出格式要求：\n'
    + ENTERPRISE_PROMPT
    + '\n\n现在立即输出纯JSON，以{开头：'
  const raw = await callOpenAI(sysMsg, textMsg, { ...cfg, agentId: cfg.agentId || 'enterprise_oneshot' }, hooks)
  const repaired = tryRepairRaw(raw)
  return parseOrThrow(repaired)
}
