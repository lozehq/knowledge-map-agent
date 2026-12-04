const EID_PATTERN = /\bq[0-9a-fA-F]{32}\b/

const COMPANY_SUFFIX_PATTERN = /(?:股份有限公司|有限责任公司|有限公司|公司|集团|企业|中心|事务所|银行|证券|保险|基金|医院|学院|大学)$/

const COMPANY_PATTERN = /[\u4e00-\u9fa5A-Za-z0-9（）()·]{2,70}?(?:股份有限公司|有限责任公司|有限公司|公司|集团|企业|中心|事务所|银行|证券|保险|基金|医院|学院|大学)/g

const DIMENSION_LABELS = {
  basic: '工商基础',
  equity: '股权结构',
  management: '管理团队',
  ip: '知识产权',
  risk: '风险合规',
  business: '业务与动态',
}

const DEFAULT_DIMENSIONS = ['basic', 'equity', 'management', 'ip', 'risk', 'business']

function normalizeSpace(text) {
  return String(text || '').replace(/\s+/g, ' ').trim()
}

function cleanCompanyName(name) {
  return normalizeSpace(name)
    .replace(/^[\s:：,，。；;、-]*(?:请|请对|对|帮我|帮忙|调查|企业调查目标|目标|分析|关于|公司名|做|进行|一下|查询|核查)+/, '')
    .replace(/(?:做企业调查|做背调|企业调查|背景调查|背调|调查|分析|查询|核查|报告).*$/, '')
    .replace(/^[\s:：,，。；;、-]+|[\s:：,，。；;、-]+$/g, '')
}

function uniqueStrings(items) {
  return [...new Set(items.map(item => normalizeSpace(item)).filter(Boolean))]
}

function buildAliases(companyName) {
  if (!companyName) return []
  const aliases = [companyName]
  const shortName = companyName.replace(COMPANY_SUFFIX_PATTERN, '')
  if (shortName && shortName.length >= 2 && shortName !== companyName) aliases.push(shortName)
  return uniqueStrings(aliases)
}

export function extractEnterpriseTarget(input = '') {
  const rawInput = String(input || '')
  const eid = rawInput.match(EID_PATTERN)?.[0] || ''
  const withoutEid = rawInput.replace(EID_PATTERN, ' ')
  const matches = [...withoutEid.matchAll(COMPANY_PATTERN)]
    .map(match => cleanCompanyName(match[0]))
    .filter(name => name.length >= 2)
  const companyName = uniqueStrings(matches).sort((a, b) => b.length - a.length)[0] || ''
  const fallbackName = companyName || cleanCompanyName(withoutEid).slice(0, 40)
  const searchName = fallbackName || '目标企业'

  return {
    rawInput,
    companyName,
    searchName,
    eid,
    aliases: buildAliases(searchName),
    hasCompanyName: !!companyName,
  }
}

function dimensionPlan(key, target) {
  const company = target.searchName
  const plans = {
    basic: {
      key,
      label: DIMENSION_LABELS.basic,
      structuredCalls: [
        { toolName: 'aiqicha_lookup', args: { company_name: company } },
      ],
      toolCalls: [
        `aiqicha_lookup({company_name:"${company}"})`,
      ],
      queries: [
        `${company} 工商信息 注册资本 法定代表人 统一社会信用代码 site:tianyancha.com OR site:qcc.com OR site:aiqicha.baidu.com OR site:qichacha.com`,
        `${company} 国家企业信用信息公示系统 经营状态 注册地址 经营范围`,
      ],
      fetchPolicy: '对工商详情页、国家企业信用信息公示系统或权威工商页的 top URL 执行 fetch_url。',
    },
    equity: {
      key,
      label: DIMENSION_LABELS.equity,
      structuredCalls: [
        { toolName: 'qcc_lookup', args: { company_name: company } },
        ...(target.eid ? [{
          toolName: 'xiaolanben_lookup',
          args: { eid: target.eid, sections: ['base', 'investments'] },
        }] : []),
      ],
      toolCalls: target.eid ? [
        `qcc_lookup({company_name:"${company}"})`,
        `xiaolanben_lookup({eid:"${target.eid}", sections:["base","investments"]})`,
      ] : [
        `qcc_lookup({company_name:"${company}"})`,
      ],
      queries: [
        `${company} 股东 持股比例 实际控制人 控股股东 site:tianyancha.com OR site:qcc.com OR site:aiqicha.baidu.com OR site:qichacha.com`,
        `${company} 对外投资 子公司 股权穿透`,
      ],
      fetchPolicy: '对股东列表、对外投资或股权穿透详情页执行 fetch_url；只有搜索摘要时视为弱证据。',
    },
    management: {
      key,
      label: DIMENSION_LABELS.management,
      structuredCalls: [],
      toolCalls: [],
      queries: [
        `${company} 董事长 总经理 监事 高管 法定代表人`,
        `${company} 管理团队 创始人 CEO CTO 主要人员`,
      ],
      fetchPolicy: '优先 fetch 官网团队页、工商主要人员页、权威媒体人物报道。',
    },
    ip: {
      key,
      label: DIMENSION_LABELS.ip,
      structuredCalls: [
        { toolName: 'enscan_lookup', args: { name: company, plugins: 'miit,qimai,kuan,aladdin' } },
      ],
      toolCalls: [
        `enscan_lookup({name:"${company}", plugins:"miit,qimai,kuan,aladdin"})`,
      ],
      queries: [
        `${company} 商标 专利 软件著作权 ICP备案 site:tianyancha.com OR site:qcc.com OR site:aiqicha.baidu.com`,
        `${company} App 小程序 域名 备案`,
      ],
      fetchPolicy: '对 ICP、商标、专利、App 或小程序详情页执行 fetch_url；ENScan 结构化结果可直接入 corpus。',
    },
    risk: {
      key,
      label: DIMENSION_LABELS.risk,
      structuredCalls: [],
      toolCalls: [],
      queries: [
        `${company} 裁判文书 行政处罚 失信 被执行人 经营异常 site:wenshu.court.gov.cn OR site:creditchina.gov.cn OR site:qcc.com OR site:tianyancha.com`,
        `${company} 司法案件 股权冻结 开庭公告 行政处罚`,
      ],
      fetchPolicy: '对法院、信用中国、监管处罚或工商风险详情页执行 fetch_url；只看到搜索摘要时不能写确定结论。',
    },
    business: {
      key,
      label: DIMENSION_LABELS.business,
      structuredCalls: [],
      toolCalls: [],
      queries: [
        `${company} 最新新闻 2026 主营业务 产品 行业动态`,
        `${company} 官网 关于我们 主营业务 产品`,
        `${company} 公众号 新闻 动态`,
      ],
      fetchPolicy: '对官网 about、新闻原文、公众号原文执行 fetch_url/wechat_fetch，保留公司自述与第三方报道的区别。',
    },
  }
  return plans[key]
}

export function buildEnterpriseSearchPlan(input = '', options = {}) {
  const target = extractEnterpriseTarget(input)
  const includeDimensions = Array.isArray(options.dimensions) && options.dimensions.length
    ? options.dimensions
    : DEFAULT_DIMENSIONS
  const dimensions = includeDimensions
    .filter(key => DEFAULT_DIMENSIONS.includes(key))
    .map(key => dimensionPlan(key, target))
    .filter(Boolean)

  return {
    target,
    dimensions,
  }
}

export function formatEnterpriseSearchPlanForPrompt(plan) {
  if (!plan || !Array.isArray(plan.dimensions) || plan.dimensions.length === 0) return ''
  const target = plan.target || {}
  const lines = [
    '【确定性企业搜索计划】',
    `目标企业: ${target.searchName || '目标企业'}${target.eid ? `；eid: ${target.eid}` : ''}`,
    '执行要求: 按以下维度逐项调工具；web_search/wechat_search 结果只算线索，关键 URL 必须 fetch_url/wechat_fetch 抓全文后才算强证据。',
  ]

  for (const dimension of plan.dimensions) {
    lines.push('')
    lines.push(`${dimension.label}:`)
    if (dimension.toolCalls.length) {
      lines.push(`- 优先工具: ${dimension.toolCalls.join('；')}`)
    } else {
      lines.push('- 优先工具: 无结构化工具时使用 web_search/wechat_search 定向查询')
    }
    for (const query of dimension.queries) {
      const tool = dimension.key === 'business' && query.includes('公众号') ? 'wechat_search' : 'web_search'
      lines.push(`- ${tool}: "${query}"`)
    }
    lines.push(`- 抓取策略: ${dimension.fetchPolicy}`)
  }

  return lines.join('\n')
}

export { DIMENSION_LABELS }
