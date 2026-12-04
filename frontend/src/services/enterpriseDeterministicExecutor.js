import { executeGenerationTool, fetchEvidenceRows, pLimit, recordGenerationTraceEvent } from './genApi.js'
import { buildEnterpriseSearchPlan } from './enterpriseSearchPlan.js'

const SEARCH_RESULT_LIMIT = 6
const FETCH_PER_QUERY = 1
const DIMENSION_CONCURRENCY = 3

function stepVisible(hooks, text) {
  hooks?.onStep?.(text)
  hooks?.onContent?.(`\n[step] ${text}\n`, '')
}

function summarizeArgs(args = {}) {
  return args.query || args.url || args.company_name || args.name || args.eid || ''
}

function normalizeUrl(url) {
  const raw = String(url || '').trim()
  if (!raw || !/^https?:\/\//i.test(raw)) return ''
  try {
    const parsed = new URL(raw)
    parsed.hash = ''
    return parsed.toString().replace(/\/$/, '')
  } catch {
    return raw.replace(/#.*$/, '').replace(/\/$/, '')
  }
}

function searchToolForQuery(dimension, query) {
  if (dimension.key === 'business' && /公众号|微信|mp\.weixin|weixin/i.test(query)) {
    return 'wechat_search'
  }
  return 'web_search'
}

function fetchToolForUrl(sourceTool, url) {
  if (sourceTool === 'wechat_search') return 'wechat_fetch'
  if (/\/\/(?:mp\.weixin\.qq\.com|weixin\.sogou\.com)\//i.test(String(url || ''))) return 'wechat_fetch'
  return 'fetch_url'
}

function extractSearchResults(toolResult) {
  const inner = toolResult?.result
  const items = Array.isArray(inner?.results) ? inner.results : []
  return items
    .filter(item => item && typeof item === 'object')
    .map(item => ({
      title: item.title || '',
      url: item.url || item.link || '',
      snippet: item.snippet || item.content || '',
    }))
}

async function recordTrace(jobId, payload) {
  if (!jobId) return
  await recordGenerationTraceEvent(jobId, payload)
}

async function runTool({ cfg, hooks, stats, dimension, toolName, args, role }) {
  const started = Date.now()
  const preview = String(summarizeArgs(args)).slice(0, 80)
  stats.toolCalls += 1
  stepVisible(hooks, `Phase 1/2: [${dimension.label}] ${toolName} ${preview}`)
  hooks?.onToolCall?.({
    name: toolName,
    args,
    deterministic: true,
    dimensionKey: dimension.key,
    dimensionLabel: dimension.label,
  })

  let result
  try {
    result = await executeGenerationTool(toolName, args, cfg.jobId)
  } catch (e) {
    result = { ok: false, error: e?.message || String(e) }
  }

  const ok = !!result?.ok
  if (ok) stats.ok += 1
  else stats.fail += 1
  hooks?.onToolResult?.({
    name: toolName,
    ok,
    result,
    deterministic: true,
    dimensionKey: dimension.key,
    dimensionLabel: dimension.label,
  })
  await recordTrace(cfg.jobId, {
    phase: 'deterministic_enterprise',
    agentId: `det_${dimension.key}`,
    spanType: 'tool',
    name: `${role}_${toolName}`,
    status: ok ? 'ok' : 'error',
    toolName,
    latencyMs: Date.now() - started,
    message: ok ? '' : String(result?.error || '').slice(0, 500),
    meta: {
      dimensionKey: dimension.key,
      dimensionLabel: dimension.label,
      args,
    },
  })
  return result
}

function buildSearchCalls(dimension) {
  return (dimension.queries || []).map(query => ({
    toolName: searchToolForQuery(dimension, query),
    args: { query, max_results: SEARCH_RESULT_LIMIT },
  }))
}

function pickFetchLeads({ searchResult, sourceTool, seenUrls }) {
  const leads = []
  for (const item of extractSearchResults(searchResult)) {
    if (leads.length >= FETCH_PER_QUERY) break
    const url = normalizeUrl(item.url)
    if (!url || seenUrls.has(url)) continue
    seenUrls.add(url)
    leads.push({
      sourceTool,
      toolName: fetchToolForUrl(sourceTool, url),
      args: {
        url,
        max_chars: sourceTool === 'wechat_search' ? 10000 : 8000,
      },
      title: item.title || url,
    })
  }
  return leads
}

async function runDimension({ cfg, hooks, dimension, seenUrls, stats }) {
  const started = Date.now()
  await recordTrace(cfg.jobId, {
    phase: 'deterministic_enterprise',
    agentId: `det_${dimension.key}`,
    spanType: 'dimension_start',
    name: 'dimension_started',
    status: 'ok',
    meta: { dimensionKey: dimension.key, dimensionLabel: dimension.label },
  })

  for (const call of dimension.structuredCalls || []) {
    await runTool({ cfg, hooks, stats, dimension, toolName: call.toolName, args: call.args, role: 'structured' })
  }

  const searchCalls = buildSearchCalls(dimension)
  for (const call of searchCalls) {
    const searchResult = await runTool({ cfg, hooks, stats, dimension, toolName: call.toolName, args: call.args, role: 'search' })
    if (!searchResult?.ok) continue
    const leads = pickFetchLeads({ searchResult, sourceTool: call.toolName, seenUrls })
    for (const lead of leads) {
      stats.fetchLeads += 1
      await runTool({ cfg, hooks, stats, dimension, toolName: lead.toolName, args: lead.args, role: 'fetch' })
    }
  }

  await recordTrace(cfg.jobId, {
    phase: 'deterministic_enterprise',
    agentId: `det_${dimension.key}`,
    spanType: 'dimension_complete',
    name: 'dimension_completed',
    status: 'ok',
    latencyMs: Date.now() - started,
    meta: { dimensionKey: dimension.key, dimensionLabel: dimension.label },
  })
}

export async function runEnterpriseDeterministicPhase1(userInput, cfg, hooks = {}) {
  const plan = buildEnterpriseSearchPlan(userInput)
  const dimensions = Array.isArray(plan.dimensions) ? plan.dimensions : []
  const stats = { toolCalls: 0, ok: 0, fail: 0, fetchLeads: 0 }
  const started = Date.now()

  if (!dimensions.length) return { plan, stats, evidenceCount: 0, skipped: true }

  stepVisible(
    hooks,
    `Phase 1/2: 启动企业固定采集器 (${dimensions.length} 维度, 并发 ${DIMENSION_CONCURRENCY})...`,
  )
  await recordTrace(cfg.jobId, {
    phase: 'deterministic_enterprise',
    agentId: 'deterministic_executor',
    spanType: 'phase_start',
    name: 'deterministic_phase1_start',
    status: 'ok',
    meta: {
      target: plan.target,
      dimensions: dimensions.map(item => item.key),
      concurrency: DIMENSION_CONCURRENCY,
    },
  })

  const seenUrls = new Set()
  const limit = pLimit(DIMENSION_CONCURRENCY)
  const settled = await Promise.allSettled(
    dimensions.map(dimension => limit(() => runDimension({ cfg, hooks, dimension, seenUrls, stats }))),
  )
  const failedDimensions = settled
    .map((item, index) => item.status === 'fulfilled' ? null : {
      key: dimensions[index]?.key,
      label: dimensions[index]?.label,
      error: String(item.reason?.message || item.reason || '').slice(0, 200),
    })
    .filter(Boolean)

  const rows = await fetchEvidenceRows(cfg.jobId)
  const evidenceCount = Array.isArray(rows) ? rows.length : 0
  const latencyMs = Date.now() - started
  stepVisible(
    hooks,
    `Phase 1/2: 企业固定采集完成 (${stats.ok} 成功 / ${stats.fail} 失败, 证据 ${evidenceCount} 条, ${(latencyMs / 1000).toFixed(1)}s)`,
  )
  await recordTrace(cfg.jobId, {
    phase: 'deterministic_enterprise',
    agentId: 'deterministic_executor',
    spanType: 'phase_complete',
    name: 'deterministic_phase1_done',
    status: evidenceCount > 0 ? (failedDimensions.length ? 'degraded' : 'ok') : 'failed',
    latencyMs,
    meta: {
      stats,
      evidenceCount,
      failedDimensions,
    },
  })

  return { plan, stats, evidenceCount, failedDimensions }
}
