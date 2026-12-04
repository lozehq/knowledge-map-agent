const COMPLEXITY_KEYWORDS = [
  '复杂', '集团', '多部门', '多系统', '集成', '风控', '权限', '数据治理',
  '实时', '监控', '审计', '闭环', '实施路线', '详细', '全面', '完整',
  '协同', '流程', '数据', '合规', '指标', '自动化', '端到端',
]

const SIMPLE_HINTS = ['简单', '简版', '精简', '快速', '大概', '初版', 'demo', 'MVP']

function _countKeywordHits(text) {
  return COMPLEXITY_KEYWORDS.reduce((count, word) => count + (text.includes(word) ? 1 : 0), 0)
}

function _hasSimpleHint(text) {
  return SIMPLE_HINTS.some((word) => text.includes(word))
}

export function buildPanoramaPlan({ userInput = '', fileText = '' } = {}) {
  const text = `${userInput || ''}\n${fileText || ''}`.trim()
  const len = text.length
  const keywordHits = _countKeywordHits(text)
  let score = 0

  if (len > 80) score += 1
  if (len > 180) score += 1
  if (String(fileText || '').length > 3000) score += 1
  if (String(fileText || '').length > 10000) score += 1
  if (keywordHits >= 3) score += 1
  if (keywordHits >= 6) score += 1
  if (_hasSimpleHint(text)) score -= 1

  if (score >= 3) {
    return {
      level: 'complex',
      moduleRange: '5-7',
      rolesPerModule: '1-3',
      agentsPerRole: '1-2',
      maxAgents: 18,
      skeletonMaxTokens: 5000,
      detailMaxTokens: 4200,
    }
  }
  if (score >= 1) {
    return {
      level: 'standard',
      moduleRange: '4-6',
      rolesPerModule: '1-2',
      agentsPerRole: '1-2',
      maxAgents: 14,
      skeletonMaxTokens: 3800,
      detailMaxTokens: 3600,
    }
  }
  return {
    level: 'simple',
    moduleRange: '3-4',
    rolesPerModule: '1-2',
    agentsPerRole: 1,
    maxAgents: 8,
    skeletonMaxTokens: 2800,
    detailMaxTokens: 3200,
  }
}

export function formatPanoramaPlanForPrompt(plan) {
  const p = plan || buildPanoramaPlan()
  return [
    '【本次生成规模边界】',
    `系统初判复杂度: ${p.level}`,
    `modules 建议范围: ${p.moduleRange} 个，由你根据用户需求选择必要数量`,
    `每个模块 roles 建议范围: ${p.rolesPerModule} 个，由模块复杂度决定`,
    `每个角色 agentNames 建议数量: ${p.agentsPerRole} 个，只有确有必要才增加`,
    `全图 Agent 总数不得超过 ${p.maxAgents} 个`,
    '这是质量和时长边界，不是固定模板。不要机械填满，不要为了凑数量扩写。',
  ].join('\n')
}
