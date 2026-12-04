const FIELD_RULES = [
  { field: 'unifiedCode', label: '统一社会信用代码', aliases: ['统一社会信用代码', '社会信用代码'], categories: ['工商'], tools: ['aiqicha_lookup', 'qcc_lookup'] },
  { field: 'legalPerson', label: '法定代表人', aliases: ['法定代表人', '法人'], categories: ['工商', '管理'], tools: ['aiqicha_lookup', 'qcc_lookup'] },
  { field: 'regCapital', label: '注册资本', aliases: ['注册资本'], categories: ['工商'], tools: ['aiqicha_lookup', 'qcc_lookup'] },
  { field: 'address', label: '注册地址', aliases: ['注册地址', '住所'], categories: ['工商'], tools: ['aiqicha_lookup', 'qcc_lookup'] },
  { field: 'businessScope', label: '经营范围', aliases: ['经营范围'], categories: ['工商'], tools: ['aiqicha_lookup', 'qcc_lookup'] },
  { field: 'equity', label: '股权结构', aliases: ['股东', '股权结构', '实际控制人', '持股比例'], categories: ['股权'], tools: ['xiaolanben_lookup'] },
  { field: 'management', label: '管理团队', aliases: ['董事长', '总经理', '监事', '高管', '管理团队'], categories: ['管理'], tools: [] },
  { field: 'ip', label: '知识产权', aliases: ['商标', '专利', '软件著作权', 'ICP备案', '小程序', 'App'], categories: ['IP', '知识产权'], tools: ['enscan_lookup'] },
  { field: 'risk', label: '风险合规', aliases: ['行政处罚', '司法案件', '失信', '经营异常', '风险合规'], categories: ['风险'] },
  { field: 'news', label: '新闻动态', aliases: ['新闻', '最新新闻', '公众号', '业务动态', '动态', '舆情'], categories: ['动态', '新闻'], tools: ['wechat_search', 'wechat_fetch'] },
]

const FIELD_BY_LABEL = new Map()
const FIELD_BY_FIELD = new Map()
for (const rule of FIELD_RULES) {
  FIELD_BY_FIELD.set(rule.field, rule)
  for (const alias of rule.aliases) FIELD_BY_LABEL.set(alias, rule)
}
const SEARCH_ONLY_TOOLS = new Set(['web_search', 'wechat_search'])

function safeArray(value) {
  return Array.isArray(value) ? value : []
}

function isUndisclosed(value) {
  return /未公开披露|未披露|未查询到|无公开信息|暂无/.test(String(value || ''))
}

function normalizeEvidence(item) {
  return {
    id: item?.id ?? null,
    tool: item?.tool || item?.toolName || '',
    title: item?.title || '',
    url: item?.url || '',
    category: item?.category || '',
    query: item?.query || '',
  }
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

function isVerifiedEvidenceSource(source) {
  const tool = source?.tool || source?.toolName || ''
  if (SEARCH_ONLY_TOOLS.has(tool)) return false
  return String(source?.fullText || '').trim().length > 0
}

function verifiedUrlSet(rows) {
  return new Set(
    safeArray(rows)
      .filter(isVerifiedEvidenceSource)
      .map(item => normalizeUrlKey(item?.url))
      .filter(Boolean),
  )
}

function sanitizeSources(sources, rows) {
  const verifiedUrls = verifiedUrlSet(rows)
  if (!safeArray(rows).length) return safeArray(sources)
  const raw = mergeEvidence(
    safeArray(sources).filter(item => verifiedUrls.has(normalizeUrlKey(item?.url))),
    safeArray(rows).filter(item => verifiedUrls.has(normalizeUrlKey(item?.url))),
  )
  const seen = new Set()
  return raw.filter(item => {
    const key = normalizeUrlKey(item?.url) || evidenceKey(item)
    if (seen.has(key)) return false
    seen.add(key)
    return true
  })
}

function sanitizeNewsList(newsList, rows) {
  const verifiedUrls = verifiedUrlSet(rows)
  if (!safeArray(rows).length) return safeArray(newsList)
  return safeArray(newsList).map(item => {
    const url = normalizeUrlKey(item?.url)
    if (!url || verifiedUrls.has(url)) return item
    return { ...item, url: '' }
  })
}

function evidenceMatchesRule(source, rule, options = {}) {
  if (options.requireVerified && !isVerifiedEvidenceSource(source)) return false
  const text = [
    source?.tool,
    source?.toolName,
    source?.title,
    source?.category,
    source?.url,
    source?.snippet,
    source?.fullText,
    options.includeQuery ? source?.query : '',
  ].filter(Boolean).join('\n')
  if ((rule.tools || []).includes(source?.tool || source?.toolName || '')) return true
  if (rule.categories.some(category => text.includes(category))) return true
  return rule.aliases.some(alias => text.includes(alias))
}

function findEvidenceForRule(sources, rule, options = {}) {
  return sources
    .filter(source => evidenceMatchesRule(source, rule, options))
    .map(normalizeEvidence)
}

function evidenceKey(item) {
  return [
    item?.id ?? '',
    item?.tool || '',
    item?.title || '',
    item?.url || '',
    item?.query || '',
  ].join('|')
}

function mergeEvidence(...groups) {
  const seen = new Set()
  const merged = []
  for (const group of groups) {
    for (const item of safeArray(group)) {
      const normalized = normalizeEvidence(item)
      const key = evidenceKey(normalized)
      if (seen.has(key)) continue
      seen.add(key)
      merged.push(normalized)
    }
  }
  return merged
}

function confidenceFor(value, evidence) {
  if (isUndisclosed(value)) return 'low'
  if (evidence.length >= 2) return 'high'
  if (evidence.length === 1) return 'medium'
  return 'low'
}

function statusFor(value, evidence) {
  if (isUndisclosed(value)) return 'undisclosed'
  if (evidence.length > 0) return 'verified'
  return 'unverified'
}

function normalizeAuditField(item, sources, evidenceRows) {
  const rule = FIELD_BY_FIELD.get(item?.field) || FIELD_BY_LABEL.get(item?.label)
  let evidence = safeArray(item?.evidence).filter(isVerifiedEvidenceSource).map(normalizeEvidence)
  if (rule) {
    evidence = mergeEvidence(
      evidence,
      findEvidenceForRule(sources, rule, { requireVerified: true }),
      findEvidenceForRule(evidenceRows, rule, { requireVerified: true }),
    )
    if (!evidence.length && isUndisclosed(item?.value)) {
      evidence = findEvidenceForRule(evidenceRows, rule, { includeQuery: true })
    }
  }
  const status = item?.status === 'conflict'
    ? 'conflict'
    : statusFor(item?.value, evidence)
  return {
    field: item?.field || '',
    label: item?.label || item?.field || '',
    value: item?.value ?? '',
    confidence: confidenceFor(item?.value, evidence),
    status,
    evidence,
    conflicts: safeArray(item?.conflicts).map(String),
  }
}

function buildAuditFieldsFromCards(data, evidenceRows) {
  const sources = safeArray(data?.sources)
  const fields = []
  for (const card of safeArray(data?.cards)) {
    for (const row of safeArray(card?.rows)) {
      const label = String(row?.label || '')
      const value = row?.value ?? ''
      const rule = FIELD_BY_LABEL.get(label)
      if (!rule) continue
      let evidence = mergeEvidence(
        findEvidenceForRule(sources, rule, { requireVerified: true }),
        findEvidenceForRule(evidenceRows, rule, { requireVerified: true }),
      )
      if (!evidence.length && isUndisclosed(value)) {
        evidence = findEvidenceForRule(evidenceRows, rule, { includeQuery: true })
      }
      fields.push({
        field: rule.field,
        label: rule.label,
        value,
        confidence: confidenceFor(value, evidence),
        status: statusFor(value, evidence),
        evidence,
        conflicts: [],
      })
    }
  }
  return fields
}

function summarize(fields) {
  return {
    totalFields: fields.length,
    verifiedFields: fields.filter(item => item.status === 'verified').length,
    conflictFields: fields.filter(item => item.status === 'conflict' || item.conflicts.length > 0).length,
    lowConfidenceFields: fields.filter(item => item.confidence === 'low').length,
  }
}

export function normalizeEnterpriseSourceAudit(data, evidenceRows = []) {
  const next = { ...(data || {}) }
  const rows = safeArray(evidenceRows)
  next.sources = sanitizeSources(next.sources, rows)
  next.newsList = sanitizeNewsList(next.newsList, rows)
  const sources = safeArray(next.sources)
  const existingFields = safeArray(next.sourceAudit?.fields)
  const fields = existingFields.length
    ? existingFields.map(item => normalizeAuditField(item, sources, rows))
    : buildAuditFieldsFromCards(next, rows)
  next.sourceAudit = {
    summary: summarize(fields),
    fields,
  }
  return next
}
