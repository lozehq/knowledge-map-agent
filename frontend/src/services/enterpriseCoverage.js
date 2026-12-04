import {
  buildEnterpriseSearchPlan,
  extractEnterpriseTarget,
  formatEnterpriseSearchPlanForPrompt,
} from './enterpriseSearchPlan.js'

export const ENTERPRISE_COVERAGE_DIMENSIONS = [
  { key: 'basic', label: '工商基础', keywords: ['工商', '统一社会信用代码', '注册资本', '法定代表人', '注册地址', '经营状态', '成立日期', '经营范围'], tools: ['aiqicha_lookup', 'qcc_lookup'] },
  { key: 'equity', label: '股权结构', keywords: ['股东', '股权结构', '股权穿透', '股权变更', '持股', '实际控制人', '控股', '出资', '对外投资', '子公司'], tools: ['xiaolanben_lookup'] },
  { key: 'management', label: '管理团队', keywords: ['董事长', '总经理', '监事', '高管', '主要人员', '核心团队', '管理团队'], tools: [] },
  { key: 'ip', label: '知识产权', keywords: ['知识产权', '商标', '专利', '软著', '软件著作权', 'ICP', 'ICP备案', '备案', 'App', '小程序', '域名'], tools: ['enscan_lookup'] },
  { key: 'risk', label: '风险合规', keywords: ['风险', '司法', '裁判', '处罚', '异常', '冻结', '案件', '合规'], tools: [] },
  { key: 'business', label: '新闻动态', keywords: ['新闻', '最新', '公众号', '动态', '舆情', '主营', '业务', '产品', '行业', '营收', '市场'], tools: ['wechat_search', 'wechat_fetch'] },
]

const DIMENSION_BY_KEY = Object.fromEntries(ENTERPRISE_COVERAGE_DIMENSIONS.map(item => [item.key, item]))
const SEARCH_TOOLS = new Set(['web_search', 'wechat_search'])
const FETCH_TOOLS = new Set(['fetch_url', 'wechat_fetch'])
const TARGET_RELEVANCE_TOOLS = new Set([...SEARCH_TOOLS, ...FETCH_TOOLS])
const STRUCTURED_TOOLS = new Set(['aiqicha_lookup', 'qcc_lookup', 'xiaolanben_lookup', 'enscan_lookup'])
const DEFAULT_WEAK_LEAD_MAX_PER_DIMENSION = 2
const DEFAULT_WEAK_LEAD_MAX_TOTAL = 6

function rowText(row) {
  return [row?.toolName, row?.title, row?.snippet, row?.fullText]
    .filter(Boolean)
    .join('\n')
}

function contentText(row) {
  return [row?.title, row?.snippet, row?.fullText]
    .filter(Boolean)
    .join('\n')
}

function hasUsefulText(row) {
  return [row?.title, row?.snippet, row?.fullText].some(value => String(value || '').trim())
}

function extractTargetAliases(text) {
  const target = extractEnterpriseTarget(text)
  return target.hasCompanyName ? (target.aliases || []) : []
}

function isTargetRelevant(row, targetAliases) {
  if (!targetAliases.length) return true
  const toolName = row?.toolName || ''
  if (!TARGET_RELEVANCE_TOOLS.has(toolName)) return true
  const text = contentText(row).toLowerCase()
  return targetAliases.some(name => text.includes(String(name || '').toLowerCase()))
}

function matchesDimension(row, dimension, targetAliases) {
  if (!hasUsefulText(row)) return false
  if (!isTargetRelevant(row, targetAliases)) return false
  if (dimension.tools.includes(row?.toolName || '')) return true
  const text = rowText(row)
  return dimension.keywords.some(keyword => text.includes(keyword))
}

function evidenceStrength(row, dimension) {
  const toolName = row?.toolName || ''
  const fullTextLen = String(row?.fullText || '').trim().length
  if (dimension.tools.includes(toolName) && STRUCTURED_TOOLS.has(toolName)) return 'strong'
  if (FETCH_TOOLS.has(toolName) && fullTextLen >= 60) return 'strong'
  if (fullTextLen >= 60) return 'strong'
  return 'weak'
}

function normalizeUrlKey(url) {
  const raw = String(url || '').trim()
  if (!raw) return ''
  try {
    const parsed = new URL(raw)
    parsed.hash = ''
    return parsed.toString().replace(/\/$/, '')
  } catch {
    return raw.replace(/#.*$/, '').replace(/\/$/, '')
  }
}

function fetchToolForLead(row) {
  const url = String(row?.url || '')
  if (row?.toolName === 'wechat_search') return 'wechat_fetch'
  if (/\/\/(?:mp\.weixin\.qq\.com|weixin\.sogou\.com)\//i.test(url)) return 'wechat_fetch'
  return 'fetch_url'
}

function buildFetchArgs(toolName, url) {
  if (toolName === 'wechat_fetch') return { url, max_chars: 10000 }
  return { url, max_chars: 8000 }
}

export function analyzeEnterpriseEvidenceCoverage(rows = [], options = {}) {
  const minStrongEvidencePerDimension = Math.max(1, Number(options.minStrongEvidencePerDimension || options.minEvidencePerDimension || 1))
  const targetAliases = extractTargetAliases(options.targetText || '')
  const safeRows = Array.isArray(rows) ? rows : []
  const dimensions = {}

  for (const dimension of ENTERPRISE_COVERAGE_DIMENSIONS) {
    const matchedRows = safeRows.filter(row => matchesDimension(row, dimension, targetAliases))
    const strongRows = matchedRows.filter(row => evidenceStrength(row, dimension) === 'strong')
    const weakRows = matchedRows.filter(row => evidenceStrength(row, dimension) === 'weak')
    const tools = [...new Set(matchedRows.map(row => row?.toolName).filter(Boolean))]
    dimensions[dimension.key] = {
      key: dimension.key,
      label: dimension.label,
      count: matchedRows.length,
      strongCount: strongRows.length,
      weakCount: weakRows.length,
      strength: strongRows.length ? 'strong' : (weakRows.length ? 'weak' : 'none'),
      covered: strongRows.length >= minStrongEvidencePerDimension,
      evidenceIds: matchedRows.map(row => row?.id ?? null),
      strongEvidenceIds: strongRows.map(row => row?.id ?? null),
      weakEvidenceIds: weakRows.map(row => row?.id ?? null),
      tools,
    }
  }

  const missing = ENTERPRISE_COVERAGE_DIMENSIONS
    .filter(dimension => !dimensions[dimension.key].covered)
    .map(dimension => dimension.key)
  const coveredCount = ENTERPRISE_COVERAGE_DIMENSIONS.length - missing.length

  return {
    pass: missing.length === 0,
    total: ENTERPRISE_COVERAGE_DIMENSIONS.length,
    coveredCount,
    missing,
    dimensions,
  }
}

export function selectEnterpriseWeakLeadFetches(rows = [], coverage = null, options = {}) {
  const safeRows = Array.isArray(rows) ? rows : []
  const missingKeys = Array.isArray(coverage?.missing) ? coverage.missing : []
  if (!missingKeys.length) return []

  const maxPerDimension = Math.max(1, Number(options.maxPerDimension || DEFAULT_WEAK_LEAD_MAX_PER_DIMENSION))
  const maxTotal = Math.max(1, Number(options.maxTotal || DEFAULT_WEAK_LEAD_MAX_TOTAL))
  const targetAliases = extractTargetAliases(options.targetText || '')
  const existingFetchUrls = new Set(
    safeRows
      .filter(row => FETCH_TOOLS.has(row?.toolName || ''))
      .map(row => normalizeUrlKey(row?.url))
      .filter(Boolean),
  )
  const selectedUrls = new Set(existingFetchUrls)
  const selected = []

  for (const key of missingKeys) {
    const dimension = DIMENSION_BY_KEY[key]
    if (!dimension) continue
    let perDimensionCount = 0
    for (const row of safeRows) {
      if (selected.length >= maxTotal || perDimensionCount >= maxPerDimension) break
      const sourceTool = row?.toolName || ''
      if (!SEARCH_TOOLS.has(sourceTool)) continue
      if (!matchesDimension(row, dimension, targetAliases)) continue
      const url = String(row?.url || '').trim()
      const urlKey = normalizeUrlKey(url)
      if (!urlKey || selectedUrls.has(urlKey)) continue
      const toolName = fetchToolForLead(row)
      selectedUrls.add(urlKey)
      perDimensionCount++
      selected.push({
        dimensionKey: dimension.key,
        dimensionLabel: dimension.label,
        sourceEvidenceId: row?.id ?? null,
        sourceTool,
        toolName,
        url,
        title: row?.title || '',
        args: buildFetchArgs(toolName, url),
      })
    }
  }

  return selected
}

export function buildEnterpriseDimensionFallbackSearches(userInput = '', coverage = null) {
  const missingKeys = Array.isArray(coverage?.missing) ? coverage.missing : []
  if (!missingKeys.includes('ip')) return []

  const target = extractEnterpriseTarget(userInput)
  const company = target.searchName || String(userInput || '').trim() || '目标企业'
  return [{
    dimensionKey: 'ip',
    dimensionLabel: DIMENSION_BY_KEY.ip.label,
    toolName: 'web_search',
    args: {
      query: `${company} 商标 专利 软件著作权 ICP备案 App 小程序 域名`,
      max_results: 8,
    },
  }]
}

export function buildEnterpriseCoverageRetryMessage(userInput, coverage) {
  const missingLabels = (coverage?.missing || [])
    .map(key => DIMENSION_BY_KEY[key]?.label)
    .filter(Boolean)
  const planText = formatEnterpriseSearchPlanForPrompt(
    buildEnterpriseSearchPlan(userInput, { dimensions: coverage?.missing || [] }),
  )
  return [
    '请对以下企业调查目标只补缺失维度，不要重复已覆盖维度，不要写报告。',
    '',
    `企业调查目标: ${userInput || ''}`,
    `缺失维度: ${missingLabels.length ? missingLabels.join('、') : '无'}`,
    '',
    '本轮补搜必须按下面的确定性计划执行，普通搜索摘要只算线索；关键字段必须 fetch_url/wechat_fetch 抓全文或使用结构化工具形成强证据。',
    planText,
    '',
    '只补缺失维度，并将每条工具结果自动进入 corpus。',
    '补搜完成后只输出简短维度覆盖统计 JSON。',
  ].join('\n')
}

export function formatEnterpriseCoverageForPrompt(coverage) {
  if (!coverage) return ''
  const lines = [`证据覆盖率: ${coverage.coveredCount}/${coverage.total}`]
  for (const dimension of ENTERPRISE_COVERAGE_DIMENSIONS) {
    const item = coverage.dimensions?.[dimension.key]
    lines.push(`- ${dimension.label}: ${item?.covered ? '已覆盖' : '证据不足'} (强证据 ${item?.strongCount || 0} 条, 弱线索 ${item?.weakCount || 0} 条)`)
  }
  const missingLabels = (coverage.missing || [])
    .map(key => DIMENSION_BY_KEY[key]?.label)
    .filter(Boolean)
  lines.push(`缺失维度: ${missingLabels.length ? missingLabels.join('、') : '无'}`)
  return lines.join('\n')
}
