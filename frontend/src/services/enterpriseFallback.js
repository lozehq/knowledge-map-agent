import { extractEnterpriseTarget } from './enterpriseSearchPlan.js'

const AUDIT_FIELDS = [
  ['unifiedCode', '统一社会信用代码'],
  ['legalPerson', '法定代表人'],
  ['regCapital', '注册资本'],
  ['equity', '股权结构'],
  ['management', '管理团队'],
  ['ip', '知识产权'],
  ['risk', '风险合规'],
  ['news', '新闻动态'],
]
const SEARCH_ONLY_TOOLS = new Set(['web_search', 'wechat_search'])

function isVerifiedEvidenceRow(row) {
  const tool = row?.tool || row?.toolName || ''
  if (SEARCH_ONLY_TOOLS.has(tool)) return false
  return String(row?.fullText || '').trim().length > 0
}

function evidenceText(row) {
  return [row?.title, row?.query, row?.snippet, row?.fullText].filter(Boolean).join('\n')
}

function normalizeSource(row, index) {
  return {
    id: row?.id ?? index + 1,
    tool: row?.tool || row?.toolName || '',
    title: row?.title || row?.query || `公开资料 ${index + 1}`,
    url: row?.url || '',
    category: row?.sourceType || row?.category || '',
    query: row?.query || '',
  }
}

function findValue(rows, patterns) {
  const text = rows.map(evidenceText).join('\n')
  for (const pattern of patterns) {
    const match = text.match(pattern)
    if (match?.[1]) return match[1].trim().replace(/[，。,；;\s]+$/g, '')
  }
  return '经查询未公开披露'
}

function buildNews(rows) {
  return rows
    .filter(row => /新闻|动态|公告|公众号|媒体|舆情/.test(evidenceText(row)))
    .slice(0, 6)
    .map(row => ({
      title: row?.title || row?.query || '公开动态',
      source: row?.toolName || row?.tool || '公开资料',
      date: '',
      sentiment: 'neutral',
      summary: row?.snippet || row?.query || '',
      url: row?.url || '',
    }))
}

function buildAuditFields() {
  return AUDIT_FIELDS.map(([field, label]) => ({
    field,
    label,
    value: '经查询未公开披露',
    confidence: 'low',
    status: 'undisclosed',
    evidence: [],
    conflicts: [],
  }))
}

export function buildEnterpriseFallbackReport(userInput, evidenceRows = [], error = null) {
  const rows = Array.isArray(evidenceRows)
    ? evidenceRows.filter(Boolean).filter(isVerifiedEvidenceRow)
    : []
  if (!rows.length) return null

  const target = extractEnterpriseTarget(userInput)
  const companyName = target.searchName || '目标企业'
  const sources = rows.slice(0, 80).map(normalizeSource)
  const errorText = String(error?.message || error || '上游请求失败').slice(0, 160)
  const legalPerson = findValue(rows, [/法定代表人[：:\s]*([^，,。；;\n]+)/, /法人[：:\s]*([^，,。；;\n]+)/])
  const regCapital = findValue(rows, [/注册资本[：:\s]*([^，,。；;\n]+)/])
  const unifiedCode = findValue(rows, [/统一社会信用代码[：:\s]*([0-9A-Z]{12,30})/, /社会信用代码[：:\s]*([0-9A-Z]{12,30})/])

  return {
    companyName,
    companyNameEn: '',
    summary: `已收集 ${rows.length} 条已验证资料，但后续模型提炼阶段失败（${errorText}）。以下为基于已读取正文/结构化证据生成的降级报告，建议稍后重试以获得完整分析。`,
    credibilityNote: `降级报告：Phase 1 已保存 ${rows.length} 条已验证 evidence；Phase 2 提炼时遇到 ${errorText}。本报告仅展示已验证来源和待核验清单，不编造缺失字段。`,
    tags: ['企业调查', '降级报告', '公开资料'],
    reportMeta: {
      scope: '公开资料 / 降级生成',
      warnings: ['模型提炼阶段失败，已基于已有证据降级输出', '缺失字段需人工复核或稍后重试'],
    },
    stats: [
      { label: '已验证证据', value: String(rows.length) },
      { label: '参考来源', value: String(sources.length) },
      { label: '生成模式', value: '降级' },
      { label: '置信度', value: '待复核' },
    ],
    cards: [
      {
        id: 'basic',
        name: '工商基础信息',
        rows: [
          { label: '统一社会信用代码', value: unifiedCode },
          { label: '法定代表人', value: legalPerson },
          { label: '注册资本', value: regCapital },
        ],
      },
      {
        id: 'fallback',
        name: '降级说明',
        rows: [
          { label: '已保存证据', value: `${rows.length} 条` },
          { label: '失败原因', value: errorText },
          { label: '处理方式', value: '保留证据并生成待复核报告' },
        ],
      },
    ],
    equityGraph: { nodes: [{ id: 'target', name: companyName, type: 'target', level: 0 }], edges: [] },
    orgTree: { name: companyName, children: [] },
    financialTrends: { unit: '亿元', years: [], revenue: [], netProfit: [], totalAssets: [], totalLiabilities: [], debtRatio: [] },
    workflow: [
      { step: 1, title: '重试完整提炼', desc: `⭐⭐⭐ 切换稳定模型或稍后重试，复用已保存的 ${rows.length} 条 evidence。` },
      { step: 2, title: '人工核验关键字段', desc: '⭐⭐ 对工商、股权、管理团队、风险合规字段逐项核验。' },
      { step: 3, title: '补充缺失来源', desc: '⭐ 对未公开披露字段补充权威来源或标记不可得。' },
    ],
    timeline: [],
    businessCores: [],
    riskMatrix: [
      { level: 'medium', category: '信息透明度', title: '报告为降级输出', detail: `后续提炼失败：${errorText}。已保留证据，但结构化结论需要复核。` },
    ],
    claimedNetwork: { nodes: [], edges: [] },
    cloudWords: [
      { text: companyName, size: 4 },
      { text: '公开资料', size: 3 },
      { text: '待复核', size: 2 },
    ],
    newsList: buildNews(rows),
    sources,
    sourceAudit: { fields: buildAuditFields() },
  }
}
