// 模板注入 + Disclosure HTML 构建. 端口自旧 SPA 的 js/inject.js, 严格 1:1 复刻.
//
// 4 个公开函数:
//   injectReport(tpl, d)     — 报告模板, 替换 placeholder + 重写 graphData/treeData/cloudWords inline JS 数据
//   injectPanorama(tpl, d)   — 全景图模板, 重写 const DATA=[...] 内联结构
//   injectApidoc(tpl, d)     — API 文档模板, 替换 CONFIG + 重写 DATA / OUTPUT_TEMPLATES + SVG 图文标注
//   buildDisclosureHTML(d)   — 技术交底书, 直接拼整段 HTML (没有外部模板, plan 文件这么定的)
//
// 内部辅助:
//   E(s)     — HTML 实体转义 (& < > ")
//   escJS(s) — JS 字符串字面量转义 (\\, ", \n)
//   escBT(s) — JS 模板字符串字面量转义 (\\, `, ${)
//
// ⚠ 这套 string-replace 注入很脆弱: 任何模板里精确字面量改了, 这里都得改.
// 可以的话不要碰这个文件, 改的时候用 git diff 跟模板原文对一遍.

import { normalizeEnterpriseSourceAudit } from './enterpriseSourceAudit.js'

function E(s) {
  return s ? String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;') : ''
}

// R6 2026-04-28: URL 协议白名单, 只允许 http(s). 防 javascript:/data: 等注入向量被 LLM
// 不慎填入. 调用方仍要再过一次 E() 做 HTML attribute 转义.
function safeUrl(s) {
  if (!s || typeof s !== 'string') return ''
  const u = s.trim()
  return /^https?:\/\//i.test(u) ? u : ''
}

function _sourceKey(item) {
  const url = safeUrl(item?.url || '')
  if (url) {
    try {
      const parsed = new URL(url)
      parsed.hash = ''
      return parsed.toString().replace(/\/$/, '')
    } catch {
      return url.replace(/#.*$/, '').replace(/\/$/, '')
    }
  }
  return [item?.tool || '', item?.title || '', item?.query || ''].join('|')
}

function _buildSourceIndex(sources) {
  const map = new Map()
  ;(Array.isArray(sources) ? sources : []).forEach((item, idx) => {
    const key = _sourceKey(item)
    if (key && !map.has(key)) map.set(key, idx + 1)
  })
  return map
}

function _sourceBadges(evidence, sourceIndex) {
  const seen = new Set()
  return (Array.isArray(evidence) ? evidence : []).map(ev => {
    const idx = sourceIndex.get(_sourceKey(ev))
    if (!idx || seen.has(idx)) return ''
    seen.add(idx)
    return `<a class="inline-source-badge" href="#source-${idx}">[来源${idx}]</a>`
  }).filter(Boolean).join('')
}

function _sourceLink(idx, sourceItems, label) {
  const n = Number(idx)
  if (!Number.isFinite(n) || n <= 0) return E(label || '')
  const source = Array.isArray(sourceItems) ? sourceItems[n - 1] : null
  const url = safeUrl(source?.url || '')
  const badgeText = label || `[来源${n}]`
  const badge = `<a class="inline-source-badge" href="#source-${n}">${E(badgeText)}</a>`
  const direct = url
    ? `<a class="inline-source-open" href="${E(url)}" target="_blank" rel="noopener noreferrer" title="${E(url)}">打开源链接</a>`
    : ''
  return `${badge}${direct}`
}

function _sourceBadgesWithLinks(evidence, sourceIndex, sourceItems) {
  const seen = new Set()
  return (Array.isArray(evidence) ? evidence : []).map(ev => {
    const idx = sourceIndex.get(_sourceKey(ev))
    if (!idx || seen.has(idx)) return ''
    seen.add(idx)
    return _sourceLink(idx, sourceItems)
  }).filter(Boolean).join('')
}

function _enhanceInlineSourceRefs(html, sourceItems) {
  return String(html || '').replace(/(^|[^"'#>])\[来源(\d+)\]/g, (_, prefix, idx) => {
    return `${prefix}${_sourceLink(idx, sourceItems)}`
  })
}

function _sourceLinksFromRefs(refs, sourceItems) {
  const values = Array.isArray(refs) ? refs : (refs ? [refs] : [])
  const seen = new Set()
  return values.map(ref => {
    let idx = null
    if (typeof ref === 'number') idx = ref
    else if (typeof ref === 'string') {
      const m = ref.match(/来源\s*(\d+)|source[-_\s]*(\d+)|^\s*(\d+)\s*$/i)
      idx = m ? Number(m[1] || m[2] || m[3]) : null
    } else if (ref && typeof ref === 'object') {
      idx = sourceIndexGuess(ref, sourceItems)
    }
    if (!idx || seen.has(idx)) return ''
    seen.add(idx)
    return _sourceLink(idx, sourceItems)
  }).filter(Boolean).join('')
}

function sourceIndexGuess(item, sourceItems) {
  const key = _sourceKey(item)
  const idx = (Array.isArray(sourceItems) ? sourceItems : []).findIndex(src => _sourceKey(src) === key)
  return idx >= 0 ? idx + 1 : null
}

function _extractSourceRefsFromText(text) {
  const refs = []
  String(text || '').replace(/\[来源\s*(\d+)\]/g, (_, idx) => {
    refs.push(Number(idx))
    return ''
  })
  return refs
}

function _verificationLinks(data) {
  const name = String(data?.companyName || '').trim()
  const tags = Array.isArray(data?.tags) ? data.tags.join(' ') : ''
  const isSocialOrg = /协会|学会|商会|基金会|社会团体|民办非企业|社会组织/.test(`${name} ${tags}`)
  const links = []
  if (isSocialOrg) {
    links.push({
      label: '社会组织核验',
      url: 'http://www.chinanpo.gov.cn/',
    })
  }
  links.push({
    label: '工商核验',
    url: 'https://www.gsxt.gov.cn/index.html',
  })
  return links.map(item =>
    `<a class="inline-source-open verify-source-open" href="${E(item.url)}" target="_blank" rel="noopener noreferrer">${E(item.label)}</a>`
  ).join('')
}

function _enterpriseHeaderClass(cardId, idx) {
  const semanticMap = {
    capital: 'header-c1',
    team: 'header-c2',
    business: 'header-c3',
    ip: 'header-c4',
    basic: 'header-c5',
    risk: 'header-c6',
  }
  return semanticMap[String(cardId || '').trim()] || `header-c${(idx % 6) + 1}`
}

function _auditFieldForRow(fields, row) {
  const label = String(row?.label || '')
  const value = String(row?.value ?? '')
  return (Array.isArray(fields) ? fields : []).find(item => {
    if (String(item?.label || '') !== label) return false
    const auditValue = String(item?.value ?? '')
    return !auditValue || !value || auditValue === value
  })
}

function escJS(s) {
  return s ? String(s).replace(/\\/g, '\\\\').replace(/"/g, '\\"').replace(/\n/g, '\\n') : ''
}

function escBT(s) {
  return s ? String(s).replace(/\\/g, '\\\\').replace(/`/g, '\\`').replace(/\$\{/g, '\\${') : ''
}

// E3 (2026-05-01): 档案编号 fallback — LLM 没给 reportNo 时自动生成
// 格式: DD-XXXX-001 (DD = Due Diligence, XXXX = 公司名 hash 后 4 字符 base36)
function _autoReportNo(companyName) {
  const name = String(companyName || '').trim()
  if (!name) return 'DD-UNKNOWN-001'
  // 简单 hash: 累加每字符 codePoint, 转 base36 取后 4 位
  let hash = 0
  for (let i = 0; i < name.length; i++) {
    hash = (hash * 31 + name.charCodeAt(i)) & 0xffffffff
  }
  const code = Math.abs(hash).toString(36).toUpperCase().slice(-4).padStart(4, '0')
  return `DD-${code}-001`
}

// 从 cards / workflow / pageTitle 推导一套最低限度的 graphNodes / graphLinks /
// treeData. 用作 injectReport 的 LLM 漏写 fallback. 设计原则:
//   (1) 永远至少返回 1 个中心节点 (group=1), 让 d3 forceSimulation 不至于空跑.
//   (2) 每张 card 一个 group=2 分类节点 + 一条 中心→分类 的 link.
//   (3) 每张 card 的前 2 行作为 group=3 细分节点 + 分类→细分 的 link, 让节点
//       密度看起来不至于太稀.
//   (4) treeData: 中心标题作 root, 每张 card 作一级分支, card.rows 作二级节点.
//   (5) 严格不引用模板内字面量 — 这个函数对所有 report 模板变体都应该工作.
function _deriveReportFallbacks(d) {
  const center = String(d.pageTitle || d.heroTitle || '核心主题').slice(0, 60) || '核心主题'
  const cards = Array.isArray(d.cards) ? d.cards : []

  const nodes = [{ id: 'fb_core', group: 1, label: center }]
  const links = []
  cards.forEach((c, i) => {
    const cid = `fb_card_${i + 1}`
    const cName = String(c?.name || `分类 ${i + 1}`).slice(0, 40)
    nodes.push({ id: cid, group: 2, label: cName })
    links.push({ source: 'fb_core', target: cid })
    const rows = Array.isArray(c?.rows) ? c.rows.slice(0, 2) : []
    rows.forEach((r, j) => {
      const rid = `${cid}_r${j + 1}`
      const rLabel = String(r?.label || r?.value || `要点 ${j + 1}`).slice(0, 40)
      nodes.push({ id: rid, group: 3, label: rLabel })
      links.push({ source: cid, target: rid })
    })
  })

  const tree = {
    name: center,
    children: cards.map((c) => ({
      name: String(c?.name || '分类').slice(0, 40),
      children: (Array.isArray(c?.rows) ? c.rows : []).map((r) => ({
        name: String(r?.label || r?.value || '').slice(0, 60),
      })),
    })),
  }

  // 词云: 按权重 (size 1-4) 从 tags / cards.name / workflow.title / cards.rows.label
  // 推导. 去重后保证 ≥ 5 个词, 让 initCloud 不画白板. 词长截到 14 字内防止
  // 词云布局把长词撑爆容器.
  const cloud = []
  const seen = new Set()
  const push = (text, size) => {
    const t = String(text || '').trim().slice(0, 14)
    if (!t || seen.has(t)) return
    seen.add(t)
    cloud.push({ text: t, size })
  }
  if (Array.isArray(d.tags)) d.tags.forEach((t) => push(t, 4))
  cards.forEach((c) => push(c?.name, 3))
  if (Array.isArray(d.workflow)) d.workflow.forEach((w) => push(w?.title, 2))
  cards.forEach((c) => {
    if (Array.isArray(c?.rows)) c.rows.slice(0, 2).forEach((r) => push(r?.label, 2))
  })

  return { nodes, links, tree, cloud }
}

export function injectReport(tpl, d) {
  return _injectReportKnowledgeMapLegacy(tpl, d)
}

// Legacy report injection is kept as a rollback reference for historical
// records generated before concept pages were separated from knowledge maps.
// eslint-disable-next-line no-unused-vars
function _injectReportKnowledgeMapLegacy(tpl, d) {
  let h = tpl
  h = h.replace('【请在此填写报告标题】', E(d.pageTitle || ''))
  const ht = d.heroSubtitle ? E(d.heroTitle) + '<br>' + E(d.heroSubtitle) : E(d.heroTitle)
  h = h.replace('【请在此填写报告主标题】<br>【副标题可选】', ht)
  h = h.replace('【请在此填写报告摘要或副标题，说明分析对象和范围】', E(d.description || ''))
  if (d.tags) {
    const tagLabels = ['核心主题', '工具方法', '重点关注']
    for (let i = 0; i < 3; i++) {
      h = h.replace(`【标签 ${i + 1}-${tagLabels[i]}】`, E(d.tags[i] || ''))
    }
  }
  if (d.stats) {
    for (let i = 0; i < 4; i++) {
      h = h.replace(`【数值 ${i + 1}】`, E(String((d.stats[i] || {}).value || '')))
      h = h.replace(`【指标名称 ${i + 1}】`, E((d.stats[i] || {}).label || ''))
    }
  }
  const cardsH = (d.cards || []).map((c, ci) => {
    const ci2 = c.colorIndex || ((ci % 5) + 1)
    const rows = (c.rows || []).map(r => {
      const v = r.highlight
        ? E(r.value).replace(E(r.highlight), `<span class="highlight">${E(r.highlight)}</span>`)
        : E(r.value)
      return `<div class="policy-row"><span class="policy-label">${E(r.label)}</span><span class="policy-value">${v}</span></div>`
    }).join('')
    return `<div class="policy-card"><div class="policy-header file-${ci2}"><span>${E(c.name)}</span><span class="policy-badge">${E(c.badge)}</span></div><div class="policy-body">${rows}</div></div>`
  }).join('\n')
  h = h.replace(/<div class="policy-grid">[\s\S]*?<\/div>\s*<\/section>/, `<div class="policy-grid">${cardsH}</div></section>`)
  if (d.legend) {
    const legLabels = ['核心层', '分类层', '细分层', '指标层']
    for (let i = 0; i < 4; i++) {
      h = h.replace(`【图例 ${i + 1}-${legLabels[i]}】`, E(d.legend[i] || ''))
    }
  }
  // 防御性 fallback (2026-05-07): 当 LLM 没按 RPT_PROMPT 输出 graphNodes /
  // treeData 时 (job-150 实例: GLM-5.1 给了 cards/workflow/cloudWords 但漏了
  // 图和树 → d3 渲染白板), 自动从 d.cards/d.workflow 推导一套最低限度的图和
  // 树, 让模板永远能画出 *某些* 节点而不是空白. LLM 给齐时仍优先用 LLM 的.
  const _fb = _deriveReportFallbacks(d)
  const _hasGraph = Array.isArray(d.graphNodes) && d.graphNodes.length > 0
  const _hasTree = d.treeData && Array.isArray(d.treeData.children) && d.treeData.children.length > 0
  const _finalNodes = _hasGraph ? d.graphNodes : _fb.nodes
  const _finalLinks = _hasGraph ? (d.graphLinks || []) : _fb.links
  const _finalTree = _hasTree ? d.treeData : _fb.tree
  h = h.replace(/const graphData = \{[\s\S]*?\};/,
    `const graphData = {nodes:${JSON.stringify(_finalNodes)},links:${JSON.stringify(_finalLinks)}};`)
  h = h.replace(/const treeData = \{[\s\S]*?\};/,
    `const treeData = ${JSON.stringify(_finalTree)};`)
  const wfH = (d.workflow || []).map((w, i) => {
    const last = i === (d.workflow.length - 1)
    const sty = last ? ' style="border-color:var(--primary);background:var(--primary-light)"' : ''
    const nsty = last ? ' style="background:var(--primary);color:white"' : ''
    const arr = !last ? '<div class="workflow-arrow">➜</div>' : ''
    return `<div class="workflow-step"${sty}><div class="step-number"${nsty}>${E(w.step)}</div><div class="step-content"><h4>${E(w.title)}</h4><p>${E(w.desc)}</p></div></div>${arr}`
  }).join('\n')
  h = h.replace(/<div class="workflow-container">[\s\S]*?<\/div>\s*<\/section>\s*<!-- 6/,
    `<div class="workflow-container">${wfH}</div></section>\n<!-- 6`)
  // 词云 fallback: LLM 给非空数组时优先用; 否则用 _fb.cloud (从 tags / cards /
  // workflow 推导, 见 _deriveReportFallbacks). 都没有 → 空数组 (词云区域留白
  // 但页面不崩).
  const _hasCloud = Array.isArray(d.cloudWords) && d.cloudWords.length > 0
  const _finalCloud = _hasCloud ? d.cloudWords : _fb.cloud
  h = h.replace(/const cloudWords = \[[\s\S]*?\];/,
    `const cloudWords = ${JSON.stringify(_finalCloud)};`)
  return h
}

// R5 (2026-05-07): role.agents=[] 时模板 forEach 不执行, 用户看到 role 标题
// 但下面完全空白 (share Q7ZuCZatnUUSlhKsP0TGPQ 实例). 主路径修复在
// services/panoramaTruncate.js (按 role 整块切, 不留空 agents). 这里是兜底:
// 万一上游传 agents=[] (老 record / 异常路径 / 未来 LLM 给奇怪结构), 注入一个
// placeholder agent 让 forEach 至少跑一次, 渲染 "（详情已截断）" 给用户.
const _PLACEHOLDER_AGENT = {
  id: 'truncated_placeholder',
  label: '（详情已截断）',
  design: '本 Agent 详情未在本次生成中展开。原因: 单次生成的 Agent 总数受输出宽度上限限制 (MAX_PANORAMA_AGENTS), 超出部分会被截掉以保证完成时间在 30 分钟硬超时内。',
  method: '查看其它已展开的 Agent 了解整体方法论, 或对该 role/module 单独发起一次新的全景生成。',
  steps: '— 该 Agent 步骤未生成 —',
}

export function injectPanorama(tpl, d) {
  let h = tpl
  h = h.replace('在这里写主标题', E(d.heroTitle || ''))
  h = h.replace('English Subtitle Here', E(d.heroSubtitleEn || ''))
  h = h.replace(/模块A → 模块B → 模块C → 模块D → 模块E<br>一句话描述这个系统解决什么问题/,
    `${E(d.heroFlow || '')}<br>${E(d.heroDesc || '')}`)
  h = h.replace(/>在这里写Footer标题<br>模块A → 模块B → 模块C → 模块D → 模块E</,
    `>${E(d.footerTitle || '')}<br>${E(d.footerFlow || '')}<`)
  h = h.replace('<title>【标题】 · 【副标题】</title>', `<title>${E(d.heroTitle || '概念方案')}</title>`)
  const mods = d.modules || []
  const dataStr = '[' + mods.map(m => {
    return `{id:"${m.id}",icon:"${m.icon}",title:"${escJS(m.title)}",theme:"${m.theme}"`
      + (m.req ? `,req:\`${escBT(m.req)}\`` : '')
      + ',roles:[' + ((m.roles || []).map(r => {
        const agentsToRender = (Array.isArray(r.agents) && r.agents.length > 0) ? r.agents : [_PLACEHOLDER_AGENT]
        return `{emoji:"${r.emoji}",name:"${escJS(r.name)}",jd:"${escJS(r.jd)}",agents:[`
          + (agentsToRender.map(a => {
            return `{id:"${a.id}",label:"${escJS(a.label)}",design:\`${escBT(a.design)}\`,method:\`${escBT(a.method)}\`,steps:\`${escBT(a.steps)}\`}`
          }).join(','))
          + ']}'
      }).join(','))
      + ']}'
  }).join(',\n') + ']'
  h = h.replace(/\/\/ ██ 从这里开始改 DATA 数组 ██\s*\n\s*const DATA=\[[\s\S]*?\];/,
    `const DATA=${dataStr};`)
  return h
}

export function injectApidoc(tpl, d) {
  let h = tpl
  const cfg = d.config || d.CONFIG || d
  const cleanTitle = (cfg.title || 'API System').replace(/<[^>]*>/g, '')
  // CONFIG字段注入
  h = h.replace('"【系统名称】"', JSON.stringify(cfg.title || 'API System'))
  h = h.replace('"【版本说明 · vX.X】"', JSON.stringify(cfg.version || 'v1.0'))
  h = h.replace('"【数据源 · 更新周期等补充说明，支持 HTML】"', JSON.stringify(cfg.extra || ''))
  h = h.replace('"https://api.your-system.internal"', JSON.stringify(cfg.baseUrl || 'https://api.system.internal'))
  h = h.replace('"🔒 Bearer {{token}}"', JSON.stringify(cfg.auth || '🔒 Bearer {{token}}'))
  const banner = cfg.banner || '系统实施方案'
  h = h.replace(/(banner:\s*`)\s*[\s\S]*?(<strong>产品架构图<\/strong>)/,
    `$1${banner.replace(/`/g, '\\`').replace(/\$/g, '$$$$')}<br><br>$2`)
  // DATA注入
  const data = d.data || d.DATA || d.modules || []
  h = h.replace(/const DATA = \[[\s\S]*?\];/, `const DATA = ${JSON.stringify(data)};`)
  // OUTPUT_TEMPLATES注入
  const tpls = d.outputTemplates || d.OUTPUT_TEMPLATES || d.output_templates || []
  h = h.replace(/const OUTPUT_TEMPLATES = \[[\s\S]*?\];/, `const OUTPUT_TEMPLATES = ${JSON.stringify(tpls)};`)
  // 页面标题
  h = h.replace('【系统名称】· API Documentation', `${cleanTitle} · API Documentation`)
  // SVG 产品架构图
  const diag = d.diagrams || {}
  const arch = diag.arch || {}
  const flow = diag.flow || {}
  h = h.replace(/>【系统名称】</, `>${E(arch.systemName || cleanTitle)}<`)
  const srcs = arch.sources || ['数据源A', '数据源B', '数据源C']
  h = h.replace(/>【外部数据源A】</, `>${E(srcs[0])}<`)
  h = h.replace(/>【外部数据源B】</, `>${E(srcs[1])}<`)
  h = h.replace(/>【外部数据源C】</, `>${E(srcs[2])}<`)
  const procs = arch.processors || []
  if (procs[0]) {
    h = h.replace(/>【脚本模块1】</, `>${E(procs[0].name)}<`)
    h = h.replace(/>数据拉取 \/ 规则过滤</, `>${E(procs[0].desc)}<`)
  }
  if (procs[1]) {
    h = h.replace(/>【AI模块2】</, `>${E(procs[1].name)}<`)
    h = h.replace(/>内容理解 \/ 分析评估</, `>${E(procs[1].desc)}<`)
  }
  if (procs[2]) {
    h = h.replace(/>【脚本模块3】</, `>${E(procs[2].name)}<`)
    h = h.replace(/>量化筛选 \/ 数据聚合</, `>${E(procs[2].desc)}<`)
  }
  const outs = arch.outputs || []
  if (outs[0]) {
    h = h.replace(/>【输出形态A】</, `>${E(outs[0].name)}<`)
    h = h.replace(/>报告 \/ 表格 \/ 看板</, `>${E(outs[0].desc)}<`)
  }
  if (outs[1]) {
    h = h.replace(/>【输出形态B】</, `>${E(outs[1].name)}<`)
    h = h.replace(/>接口返回 \/ JSON</, `>${E(outs[1].desc)}<`)
  }
  // SVG 业务流程图
  if (flow.step1) {
    h = h.replace(/>【步骤1 — 脚本接口】</, `>${E(flow.step1.name)}<`)
    h = h.replace(/>数据拉取 \/ 预处理</, `>${E(flow.step1.desc)}<`)
  }
  if (flow.cond1) {
    h = h.replace(/>【判断条件1】</, `>${E(flow.cond1.name)}<`)
    h = h.replace(/>阈值 \/ 规则描述<\/text>\s*<line/, `>${E(flow.cond1.desc)}</text>\n<line`)
  }
  if (flow.step2) {
    h = h.replace(/>【步骤2 — AI 接口】</, `>${E(flow.step2.name)}<`)
    h = h.replace(/>分析 \/ 标注 \/ 评估</, `>${E(flow.step2.desc)}<`)
  }
  if (flow.cond2) {
    h = h.replace(/>【判断条件2】</, `>${E(flow.cond2.name)}<`)
  }
  if (flow.finalOutput) {
    h = h.replace(/>✓ 【最终输出结果】</, `>✓ ${E(flow.finalOutput.name)}<`)
    h = h.replace(/>进入下一模块 \/ 写入报告</, `>${E(flow.finalOutput.desc)}<`)
  }
  return h
}

export function buildDisclosureHTML(d) {
  const E2 = s => s
    ? String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;').replace(/\n/g, '<br>')
    : ''
  const pa = d.priorArt || {}
  const sol = d.solution || {}
  const ver = d.verification || {}
  const defectsH = (pa.defects || []).map((df, i) =>
    `<div class="dc-defect"><span class="dc-defect-num">缺点${i + 1}</span><strong>【${E2(df.name)}】</strong>：${E2(df.detail)}</div>`
  ).join('')
  const probsH = (d.problems || []).map((p, i) =>
    `<div class="dc-prob"><span class="dc-prob-num">(${i + 1})</span>${E2(p)}</div>`
  ).join('')
  const stepsH = (sol.steps || []).map((s, i) => {
    const procH = (s.process || []).map((p, j) =>
      `<div class="dc-sub"><span class="dc-sub-label">(${String.fromCharCode(97 + j)})</span><strong>${E2(p.sub)}</strong>：${E2(p.detail)}</div>`
    ).join('')
    return `<div class="dc-step"><h4>步骤${i + 1}：${E2(s.name)}</h4><div class="dc-io"><div class="dc-io-label">输入</div><div class="dc-io-content">${E2(s.input)}</div></div><div class="dc-proc"><div class="dc-io-label">处理过程</div>${procH}</div><div class="dc-io"><div class="dc-io-label">输出</div><div class="dc-io-content">${E2(s.output)}</div></div></div>`
  }).join('')
  const innTblH = (sol.innovationTable || []).map(t =>
    `<tr><td>${E2(t.tech)}</td><td><span class="dc-type-${t.type === '本申请独创' ? 'new' : 'exist'}">${E2(t.type)}</span></td><td>${E2(t.innovation)}</td></tr>`
  ).join('')
  const advsH = (d.advantages || []).map((a, i) =>
    `<div class="dc-adv"><h4>优点${i + 1}：${E2(a.name)}</h4><p>${E2(a.detail)}</p></div>`
  ).join('')
  const expH = (ver.experiments || []).map(e => `<li>${E2(e)}</li>`).join('')
  return '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"><title>'
    + E2(d.title || '技术交底书')
    + '</title><style>'
    + '*{margin:0;padding:0;box-sizing:border-box}'
    + 'body{font-family:-apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;background:#f8f9fc;color:#1a1a2e;line-height:1.8;padding:0}'
    + '.dc-wrap{max-width:900px;margin:0 auto;padding:40px 32px}'
    + '.dc-cover{text-align:center;padding:60px 20px;background:linear-gradient(135deg,#667eea 0%,#764ba2 100%);color:#fff;border-radius:16px;margin-bottom:32px}'
    + '.dc-cover h1{font-size:28px;margin-bottom:12px;letter-spacing:1px}'
    + '.dc-cover .dc-subtitle{font-size:14px;opacity:.85;margin-bottom:20px}'
    + '.dc-cover .dc-meta{display:flex;justify-content:center;gap:24px;flex-wrap:wrap;font-size:13px;opacity:.8}'
    + '.dc-sec{background:#fff;border-radius:12px;padding:28px 32px;margin-bottom:20px;box-shadow:0 1px 4px rgba(0,0,0,.06)}'
    + '.dc-sec h2{font-size:18px;color:#4a3aad;border-left:4px solid #764ba2;padding-left:12px;margin-bottom:16px}'
    + '.dc-sec h3{font-size:15px;color:#555;margin:16px 0 8px}'
    + '.dc-sec p,.dc-sec div{font-size:14px;line-height:1.8}'
    + '.dc-defect{background:#fef3f2;border-left:3px solid #e74c3c;padding:10px 14px;margin-bottom:8px;border-radius:0 6px 6px 0;font-size:13px}'
    + '.dc-defect-num{background:#e74c3c;color:#fff;font-size:11px;padding:1px 8px;border-radius:10px;margin-right:8px}'
    + '.dc-prob{padding:8px 14px;margin-bottom:6px;background:#f0f4ff;border-radius:6px;font-size:13px}'
    + '.dc-prob-num{color:#4a3aad;font-weight:700;margin-right:6px}'
    + '.dc-step{border:1px solid #e8e5f0;border-radius:10px;padding:20px;margin-bottom:16px;background:#fafafe}'
    + '.dc-step h4{color:#4a3aad;font-size:15px;margin-bottom:12px;padding-bottom:8px;border-bottom:1px dashed #ddd}'
    + '.dc-io{display:flex;gap:12px;margin-bottom:10px;font-size:13px}'
    + '.dc-io-label{background:#764ba2;color:#fff;font-size:11px;padding:2px 10px;border-radius:4px;flex-shrink:0;height:22px;line-height:18px}'
    + '.dc-io-content{flex:1;color:#555}'
    + '.dc-proc{margin:10px 0}'
    + '.dc-sub{padding:8px 12px;margin:6px 0;background:#f5f3ff;border-radius:6px;font-size:13px}'
    + '.dc-sub-label{color:#764ba2;font-weight:700;margin-right:4px}'
    + '.dc-inn-tbl{width:100%;border-collapse:collapse;font-size:12px;margin-top:12px}'
    + '.dc-inn-tbl th{background:#f0eef8;padding:8px 12px;text-align:left;font-size:11px;color:#666;border-bottom:2px solid #ddd}'
    + '.dc-inn-tbl td{padding:8px 12px;border-bottom:1px solid #eee;vertical-align:top}'
    + '.dc-type-exist{background:#fff3cd;color:#856404;font-size:10px;padding:1px 8px;border-radius:10px}'
    + '.dc-type-new{background:#d4edda;color:#155724;font-size:10px;padding:1px 8px;border-radius:10px}'
    + '.dc-adv{background:#f0fdf4;border-left:3px solid #22c55e;padding:12px 16px;margin-bottom:10px;border-radius:0 8px 8px 0}'
    + '.dc-adv h4{color:#15803d;font-size:14px;margin-bottom:6px}'
    + '.dc-adv p{font-size:13px;color:#444}'
    + '.dc-ver{background:#eff6ff;border-radius:8px;padding:14px 18px;font-size:13px;margin-bottom:10px}'
    + '.dc-ver ul{margin:8px 0 0 20px}'
    + '.dc-ver li{margin-bottom:6px}'
    + '@media print{body{padding:0;background:#fff}.dc-cover{break-after:page}.dc-sec{box-shadow:none;border:1px solid #ddd;break-inside:avoid}}'
    + '</style></head><body><div class="dc-wrap">'
    + '<div class="dc-cover"><h1>技 术 交 底 书</h1><div class="dc-subtitle">'
    + E2(d.title) + '</div><div class="dc-meta"><span>发明人：'
    + E2(d.inventors || '待填写') + '</span><span>申请人：'
    + E2(d.applicant || '待填写') + '</span><span>类型：'
    + E2(d.appType || '发明') + '</span></div></div>'
    + '<div class="dc-sec"><h2>一、发明名称</h2><p style="font-size:16px;font-weight:600;color:#333">' + E2(d.title) + '</p></div>'
    + '<div class="dc-sec"><h2>二、技术领域</h2><p>' + E2(d.techField) + '</p></div>'
    + '<div class="dc-sec"><h2>三、现有技术的技术方案</h2><h3>（一）技术现状</h3><p>'
    + E2(pa.status) + '</p><h3>（二）典型工作流程</h3><p>'
    + E2(pa.workflow) + '</p><h3>（三）现有技术的缺点</h3>' + defectsH + '</div>'
    + '<div class="dc-sec"><h2>四、本申请要解决的技术问题</h2>' + probsH + '</div>'
    + '<div class="dc-sec"><h2>五、技术方案的详细阐述</h2><h3>总体架构</h3><p>'
    + E2(sol.overview) + '</p><h3>详细步骤</h3>' + stepsH
    + (innTblH ? '<h3>现有技术与创新点区分表</h3><table class="dc-inn-tbl"><thead><tr><th>技术点</th><th>类型</th><th>创新说明</th></tr></thead><tbody>' + innTblH + '</tbody></table>' : '')
    + '</div>'
    + '<div class="dc-sec"><h2>六、技术优点</h2>' + advsH + '</div>'
    + '<div class="dc-sec"><h2>七、可行性验证</h2><div class="dc-ver"><h3>原型验证</h3><p>'
    + E2(ver.prototype) + '</p></div><div class="dc-ver"><h3>对比实验</h3><ul>'
    + expH + '</ul></div></div>'
    + '</div></body></html>'
}

function _isMarkdownTableLine(line) {
  return /^\s*\|.*\|\s*$/.test(line || '')
}

function _isMarkdownSeparatorLine(line) {
  return /^\s*\|\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|\s*$/.test(line || '')
}

function _splitMarkdownRow(line) {
  return String(line || '').trim().replace(/^\|/, '').replace(/\|$/, '').split('|').map(cell => cell.trim())
}

function _contractTableKind(head) {
  const text = head.join('|')
  if (/原文条款位置|风险等级|红线修订/.test(text)) return 'risk'
  if (/模糊词汇|所在条款|解释分歧|具体化建议/.test(text)) return 'ambiguity'
  return 'generic'
}

function _contractRiskClass(value) {
  const text = String(value || '')
  if (/高/.test(text)) return 'high'
  if (/中/.test(text)) return 'mid'
  if (/低/.test(text)) return 'low'
  return 'neutral'
}

function _contractRiskLabel(value) {
  const text = String(value || '').trim()
  if (/高/.test(text)) return '高'
  if (/中/.test(text)) return '中'
  if (/低/.test(text)) return '低'
  return text || '—'
}

function _parseContractMarkdown(markdown) {
  const lines = String(markdown || '').split(/\r?\n/)
  const blocks = []
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]
    if (_isMarkdownTableLine(line)) {
      const block = []
      while (i < lines.length && _isMarkdownTableLine(lines[i])) {
        block.push(lines[i])
        i++
      }
      i--
      const rows = block.filter(item => !_isMarkdownSeparatorLine(item)).map(_splitMarkdownRow)
      if (rows.length) {
        const head = rows[0]
        blocks.push({ type: 'table', kind: _contractTableKind(head), head, body: rows.slice(1) })
      }
    } else if (line.trim()) {
      blocks.push({ type: 'p', text: line.trim() })
    }
  }
  return blocks
}

function _contractStats(blocks) {
  const stats = { total: 0, high: 0, mid: 0, low: 0, ambiguity: 0 }
  for (const block of blocks) {
    if (block.type !== 'table') continue
    if (block.kind === 'risk') {
      for (const row of block.body) {
        stats.total++
        const cls = _contractRiskClass(row[1])
        if (cls === 'high') stats.high++
        if (cls === 'mid') stats.mid++
        if (cls === 'low') stats.low++
      }
    }
    if (block.kind === 'ambiguity') stats.ambiguity += block.body.length
  }
  return stats
}

function _renderContractTableHead(head) {
  return '<thead><tr>' + head.map(cell => `<th>${E(cell)}</th>`).join('') + '</tr></thead>'
}

function _renderContractRiskTable(block) {
  const rows = block.body.map((row, i) => {
    const riskClass = _contractRiskClass(row[1])
    const riskLabel = _contractRiskLabel(row[1])
    return '<tr>'
      + `<td class="cr-clause"><span class="cr-row-no">${String(i + 1).padStart(2, '0')}</span><span>${E(row[0])}</span></td>`
      + `<td class="cr-risk-cell"><span class="cr-risk-pill cr-risk-${riskClass}">${E(riskLabel)}</span></td>`
      + `<td class="cr-analysis">${E(row[2])}</td>`
      + `<td class="cr-redline">${E(row[3])}</td>`
      + '</tr>'
  }).join('')
  return '<section class="cr-section"><div class="cr-section-head"><div><span class="cr-section-kicker">RISK MATRIX</span><h2>条款风险矩阵</h2></div><p>按合同原文顺序展开，优先阅读高风险与可直接替换的红线条款。</p></div><div class="cr-table-shell"><table>'
    + _renderContractTableHead(block.head)
    + `<tbody>${rows}</tbody></table></div></section>`
}

function _renderContractAmbiguityTable(block) {
  const rows = block.body.map(row => '<tr>'
    + `<td class="cr-term">${E(row[0])}</td>`
    + `<td class="cr-clause-ref">${E(row[1])}</td>`
    + `<td class="cr-analysis">${E(row[2])}</td>`
    + `<td class="cr-redline">${E(row[3])}</td>`
    + '</tr>').join('')
  return '<section class="cr-section cr-ambiguity-section"><div class="cr-section-head"><div><span class="cr-section-kicker">AMBIGUITY CHECK</span><h2>模糊语言清洗</h2></div><p>将“及时、合理、严重”等不确定表述转化为可执行、可验收、可追责的量化标准。</p></div><div class="cr-table-shell"><table>'
    + _renderContractTableHead(block.head)
    + `<tbody>${rows}</tbody></table></div></section>`
}

function _renderContractGenericTable(block) {
  const body = block.body.map(row => '<tr>' + row.map(cell => `<td>${E(cell)}</td>`).join('') + '</tr>').join('')
  return '<section class="cr-section"><div class="cr-table-shell"><table>'
    + _renderContractTableHead(block.head)
    + `<tbody>${body}</tbody></table></div></section>`
}

function _renderContractBlocks(blocks) {
  const out = []
  for (const block of blocks) {
    if (block.type === 'p') {
      out.push(`<p class="cr-note">${E(block.text)}</p>`)
    } else if (block.kind === 'risk') {
      out.push(_renderContractRiskTable(block))
    } else if (block.kind === 'ambiguity') {
      out.push(_renderContractAmbiguityTable(block))
    } else {
      out.push(_renderContractGenericTable(block))
    }
  }
  return out.join('\n')
}

export function buildContractReviewHTML(markdown) {
  const blocks = _parseContractMarkdown(markdown)
  const stats = _contractStats(blocks)
  return '<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width,initial-scale=1.0"><title>合同审查报告</title><style>'
    + ':root{color-scheme:light;--ink:#172033;--muted:#64748b;--line:#dce3ee;--paper:#fff;--soft:#f6f8fb;--navy:#182033;--violet:#6d5dfc;--red:#b42318;--amber:#b45309;--green:#15803d}*{box-sizing:border-box}body{margin:0;background:radial-gradient(circle at 18% -10%,rgba(109,93,252,.18),transparent 34%),radial-gradient(circle at 88% 6%,rgba(14,165,233,.15),transparent 32%),linear-gradient(180deg,#f7f8fc 0%,#eef2f7 100%);color:var(--ink);font-family:"HarmonyOS Sans","PingFang SC","Microsoft YaHei",system-ui,sans-serif;line-height:1.72}.cr-wrap{max-width:1440px;margin:0 auto;padding:46px 34px 82px}.cr-hero-shell{padding:1px;border-radius:32px;background:linear-gradient(135deg,rgba(255,255,255,.72),rgba(109,93,252,.58),rgba(24,32,51,.92));box-shadow:0 32px 90px rgba(24,32,51,.18);margin-bottom:28px}.cr-cover{border-radius:31px;background:linear-gradient(135deg,#151d30 0%,#27335a 52%,#695ce7 100%);color:#fff;padding:38px 42px;display:grid;grid-template-columns:minmax(0,1.15fr) minmax(320px,.85fr);gap:28px;align-items:end;overflow:hidden;position:relative}.cr-cover:before{content:"";position:absolute;inset:-40% -20% auto auto;width:420px;height:420px;border-radius:50%;background:rgba(255,255,255,.12);filter:blur(4px)}.cr-title-area,.cr-metrics{position:relative}.cr-kicker{display:inline-flex;align-items:center;gap:8px;border:1px solid rgba(255,255,255,.2);border-radius:999px;padding:6px 10px;background:rgba(255,255,255,.08);font-size:11px;letter-spacing:.18em;text-transform:uppercase;color:rgba(255,255,255,.72)}.cr-cover h1{margin:14px 0 12px;font-size:42px;line-height:1.08;letter-spacing:-.04em}.cr-cover p{max-width:620px;margin:0;color:rgba(255,255,255,.78);font-size:15px}.cr-metrics{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}.cr-metric{border:1px solid rgba(255,255,255,.16);border-radius:20px;background:rgba(255,255,255,.09);padding:15px 14px;box-shadow:inset 0 1px 0 rgba(255,255,255,.12)}.cr-metric b{display:block;font-size:24px;line-height:1;color:#fff;letter-spacing:-.03em}.cr-metric span{display:block;margin-top:8px;font-size:12px;color:rgba(255,255,255,.68)}.cr-card{display:grid;gap:24px}.cr-section{background:rgba(255,255,255,.76);border:1px solid rgba(220,227,238,.9);border-radius:28px;padding:18px;box-shadow:0 18px 55px rgba(24,32,51,.08),inset 0 1px 0 rgba(255,255,255,.72)}.cr-section-head{display:flex;justify-content:space-between;gap:24px;align-items:flex-end;padding:6px 6px 18px}.cr-section-kicker{font-size:10px;letter-spacing:.18em;color:#7c86a1;text-transform:uppercase}.cr-section h2{margin:5px 0 0;font-size:24px;letter-spacing:-.03em;color:#111827}.cr-section-head p{max-width:520px;margin:0;color:var(--muted);font-size:13px}.cr-table-shell{border:1px solid var(--line);border-radius:22px;background:var(--paper);overflow:auto}table{width:100%;min-width:1060px;border-collapse:separate;border-spacing:0;table-layout:fixed;font-size:14px}th{background:#f3f6fb;color:#334155;text-align:left;font-weight:800;padding:15px 16px;border-bottom:1px solid var(--line);vertical-align:top}th:first-child{border-top-left-radius:22px}th:last-child{border-top-right-radius:22px}td{padding:16px;border-bottom:1px solid #e9edf4;vertical-align:top;color:#273244}tr:last-child td{border-bottom:0}tbody tr:nth-child(even) td{background:#fafbfd}tbody tr:hover td{background:#f6f8ff}.cr-clause{font-weight:700;color:#172033}.cr-row-no{display:inline-flex;align-items:center;justify-content:center;width:30px;height:24px;margin:0 10px 8px 0;border-radius:999px;background:#edf1f8;color:#667085;font-size:11px;font-weight:800;letter-spacing:.04em}.cr-risk-cell{width:96px}.cr-risk-pill{display:inline-flex;align-items:center;justify-content:center;min-width:48px;border-radius:999px;padding:7px 11px;font-size:13px;font-weight:900;letter-spacing:.06em}.cr-risk-high{background:#fff0ef;color:var(--red);box-shadow:inset 0 0 0 1px rgba(180,35,24,.18)}.cr-risk-mid{background:#fff7ed;color:var(--amber);box-shadow:inset 0 0 0 1px rgba(180,83,9,.18)}.cr-risk-low{background:#ecfdf3;color:var(--green);box-shadow:inset 0 0 0 1px rgba(21,128,61,.16)}.cr-risk-neutral{background:#f1f5f9;color:#475569}.cr-analysis{color:#334155}.cr-redline{color:#7c2d12;background:linear-gradient(180deg,#fff8f3,#fffaf7);font-weight:650}.cr-term{font-weight:900;color:#6d28d9}.cr-clause-ref{font-weight:700;color:#334155}.cr-note{margin:0;background:#fff;border:1px solid var(--line);border-radius:18px;padding:16px 18px;color:var(--muted)}@media(max-width:860px){.cr-wrap{padding:24px 14px 56px}.cr-cover{grid-template-columns:1fr;padding:28px 24px}.cr-cover h1{font-size:34px}.cr-metrics{grid-template-columns:repeat(2,1fr)}.cr-section-head{display:block}.cr-section-head p{margin-top:10px}table{min-width:980px}}@media print{body{background:#fff}.cr-wrap{max-width:none;padding:0}.cr-hero-shell,.cr-section{box-shadow:none}.cr-table-shell{overflow:visible}tr{break-inside:avoid}}'
    + '</style></head><body><div class="cr-wrap"><div class="cr-hero-shell"><section class="cr-cover"><div class="cr-title-area"><div class="cr-kicker">AI CONTRACT RISK ANALYSIS</div><h1>合同审查报告</h1><p>基于我方立场的条款级风险扫描、风险分级与可直接落地的红线修订建议。</p></div><div class="cr-metrics">'
    + `<div class="cr-metric"><b>${stats.total}</b><span>审查条款</span></div><div class="cr-metric"><b>${stats.high}</b><span>高风险</span></div><div class="cr-metric"><b>${stats.mid}</b><span>中风险</span></div><div class="cr-metric"><b>${stats.ambiguity}</b><span>模糊表达</span></div>`
    + '</div></section></div><main class="cr-card">'
    + _renderContractBlocks(blocks)
    + '</main></div></body></html>'
}

// 企业调查模板注入
export function injectEnterprise(tpl, d) {
  d = normalizeEnterpriseSourceAudit(d)
  let h = tpl
  const sourceItems = Array.isArray(d.sources) ? d.sources : []
  const sourceIndex = _buildSourceIndex(sourceItems)
  const auditFields = Array.isArray(d.sourceAudit?.fields) ? d.sourceAudit.fields : []
  const fallbackVerificationLinks = _verificationLinks(d)
  // 基本信息
  h = h.replace(/【企业全称】/g, E(d.companyName || ''))
  h = h.replace(/【英文名称】/g, E(d.companyNameEn || ''))
  h = h.replace(/【企业摘要】/g, E(d.summary || ''))

  // E3 (2026-05-01): 档案风格 — reportMeta (档案编号 / 报告日期 / 口径 / 警告)
  const meta = d.reportMeta || {}
  const today = new Date()
  const dateStr = `${today.getFullYear()}-${String(today.getMonth() + 1).padStart(2, '0')}-${String(today.getDate()).padStart(2, '0')}`
  // 档案编号: LLM 给则用, 否则按公司名首字母自动生成 (DD-CSXSJ-001 风格 fallback)
  const reportNo = E(meta.reportNo || _autoReportNo(d.companyName || ''))
  const scope = E(meta.scope || '公开信息')
  h = h.replace(/【报告日期】/g, dateStr)
  h = h.replace(/【档案编号】/g, reportNo)
  h = h.replace(/【档案口径】/g, scope)
  // 首页警告徽章
  const warnings = Array.isArray(meta.warnings) ? meta.warnings : []
  const warningsH = warnings.slice(0, 3).map(w => {
    const txt = String(w || '')
    const isHigh = /高风险|未公开披露|未披露|未开业|吊销|注销|失信|司法/.test(txt)
    return `<span class="archive-warning${isHigh ? ' high' : ''}">${E(txt)}</span>`
  }).join('')
  h = h.replace('<!-- WARNINGS_PLACEHOLDER -->', warningsH)

  // 标签
  if (d.tags && d.tags.length) {
    const tagsH = d.tags.map(t => `<span class="tag">${E(t)}</span>`).join('')
    h = h.replace('<!-- TAGS_PLACEHOLDER -->', tagsH)
  }

  // E3 可信度声明独立卡片 (没数据时整段不渲染)
  const credText = String(d.credibilityNote || '').trim()
  let credH = ''
  if (credText) {
    credH = `<div class="credibility-note-card">
      <div class="credibility-note-title">关于本报告的可信度声明</div>
      <div class="credibility-note-body">${E(credText)}</div>
    </div>`
  }
  h = h.replace('<!-- CREDIBILITY_NOTE_PLACEHOLDER -->', credH)
  // 统计数据
  if (d.stats) {
    for (let i = 0; i < 4; i++) {
      h = h.replace(new RegExp(`【数值${i + 1}】`, 'g'), E(String((d.stats[i] || {}).value || '-')))
      h = h.replace(new RegExp(`【指标${i + 1}】`, 'g'), E((d.stats[i] || {}).label || ''))
    }
  }
  // 卡片
  const cardsH = (d.cards || []).map((c, idx) => {
    const headerClass = _enterpriseHeaderClass(c.id, idx)
    const rows = (c.rows || []).map(r => {
      const audit = _auditFieldForRow(auditFields, r)
      const evidence = [
        ...(Array.isArray(r.evidence) ? r.evidence : []),
        ...(Array.isArray(r.sources) ? r.sources : []),
        ...(Array.isArray(audit?.evidence) ? audit.evidence : []),
      ]
      const sourceLinks = _sourceBadgesWithLinks(evidence, sourceIndex, sourceItems)
      const links = sourceLinks || fallbackVerificationLinks
      return `<tr><td class="label">${E(r.label)}</td><td class="value highlight-target">${E(r.value)}${links ? `<details class="field-source-popover"><summary>来源</summary><span class="field-source-popover-menu">${links}</span></details>` : ''}</td></tr>`
    }).join('')
    return `<div class="info-card" id="${E(c.id || '')}"><div class="info-card-header ${headerClass}">${E(c.name)}</div><table class="info-table"><tbody>${rows}</tbody></table></div>`
  }).join('\n')
  h = h.replace('<!-- CARDS_PLACEHOLDER -->', cardsH)
  // 股权图数据
  h = h.replace(/const equityGraphData = \{[\s\S]*?\};/,
    `const equityGraphData = ${JSON.stringify(d.equityGraph || { nodes: [], edges: [] })};`)
  // 组织架构树
  h = h.replace(/const orgTreeData = \{[\s\S]*?\};/,
    `const orgTreeData = ${JSON.stringify(d.orgTree || { name: 'Root', children: [] })};`)
  h = h.replace(/const financialTrends = \{[\s\S]*?\};/,
    `const financialTrends = ${JSON.stringify(d.financialTrends || {
      unit: '亿元',
      years: [],
      revenue: [],
      netProfit: [],
      totalAssets: [],
      totalLiabilities: [],
      debtRatio: [],
    })};`)
  // E3 (2026-05-01): workflow 改造为 § 08 verification-item 优先级核验清单
  // 新 prompt S5 让 LLM 在 desc 写 ⭐⭐⭐ + URL, 这里用 regex 提取
  const wfH = (d.workflow || []).map(w => {
    const desc = String(w.desc || '')
    // 提取优先级 (数 ⭐ 个数, 没有就按 step 序号假定: 前 2 步 ⭐⭐⭐, 中间 ⭐⭐, 后部 ⭐)
    const starMatch = desc.match(/⭐+/)
    let pCls = 'p2'
    let descClean = desc
    if (starMatch) {
      const cnt = starMatch[0].length
      pCls = cnt >= 3 ? 'p3' : cnt === 2 ? 'p2' : 'p1'
      descClean = desc.replace(/⭐+/g, '').trim()
    } else {
      const stepNum = parseInt(String(w.step || '0'), 10) || 0
      pCls = stepNum <= 2 ? 'p3' : stepNum <= 4 ? 'p2' : 'p1'
    }
    // 提取 URL (取第一个 http(s):// 链接)
    const urlMatch = descClean.match(/https?:\/\/[^\s)）"'`]+/)
    const url = urlMatch ? safeUrl(urlMatch[0]) : ''
    if (url) descClean = descClean.replace(urlMatch[0], '').trim()
    descClean = descClean.replace(/\s*[·,，]\s*$/g, '')

    const linkH = url ? `<a href="${E(url)}" target="_blank" rel="noopener noreferrer" class="verification-link">${E(url.replace(/^https?:\/\//i, '').replace(/\/$/, ''))}</a>` : ''
    return `<div class="verification-item">
      <div class="verification-priority ${pCls}"></div>
      <div class="verification-title">${E(w.title || '')}</div>
      <div class="verification-desc">${E(descClean)}</div>
      ${linkH}
    </div>`
  }).join('\n')
  h = h.replace('<!-- WORKFLOW_PLACEHOLDER -->', wfH)

  // E3 (2026-05-01): § 04 时间线 (TIMELINE_PLACEHOLDER)
  const timelineItems = Array.isArray(d.timeline) ? d.timeline : []
  let tlH = ''
  if (timelineItems.length) {
    tlH = timelineItems.map(t => {
      const isClaim = !!t.isClaim
      const claimBadge = isClaim ? '<span class="timeline-claim-badge">声称型 / Claimed</span>' : ''
      const refs = [
        ..._extractSourceRefsFromText(t.title),
        ..._extractSourceRefsFromText(t.desc),
        ...(Array.isArray(t.sourceRefs) ? t.sourceRefs : []),
        ...(Array.isArray(t.evidence) ? t.evidence : []),
      ]
      const sourcesH = _sourceLinksFromRefs(refs, sourceItems)
      return `<div class="timeline-item${isClaim ? ' is-claim' : ''}">
        <div class="timeline-date">${E(t.date || '未注明')}</div>
        <div class="timeline-title">${E(t.title || '')}${claimBadge}</div>
        <div class="timeline-desc">${E(t.desc || '')}</div>
        ${sourcesH ? `<div class="evidence-link-row">${sourcesH}</div>` : ''}
      </div>`
    }).join('\n')
  } else {
    // 空时间线时, 隐藏整个 § 04 section
    h = h.replace(
      /<div class="ent-section section-archive" id="timeline-section">[\s\S]*?<!-- TIMELINE_PLACEHOLDER -->/,
      m => m.replace('id="timeline-section"', 'id="timeline-section" style="display:none"')
    )
  }
  h = h.replace('<!-- TIMELINE_PLACEHOLDER -->', tlH)

  // E3 (2026-05-01): § 05 业务画像 (BUSINESS_CORES_PLACEHOLDER)
  const cores = Array.isArray(d.businessCores) ? d.businessCores : []
  let coresH = ''
  if (cores.length) {
    coresH = cores.slice(0, 6).map((c, i) => {
      const num = String(i + 1).padStart(2, '0')
      const refs = [
        ..._extractSourceRefsFromText(c.title),
        ..._extractSourceRefsFromText(c.desc),
        ..._extractSourceRefsFromText(c.sourceRef),
        ...(Array.isArray(c.sourceRefs) ? c.sourceRefs : []),
        ...(Array.isArray(c.evidence) ? c.evidence : []),
      ]
      const sourceLinks = _sourceLinksFromRefs(refs, sourceItems)
      const sourceRef = c.sourceRef || sourceLinks
        ? `<div class="business-core-source">${E(c.sourceRef || '')}${sourceLinks ? `<div class="evidence-link-row">${sourceLinks}</div>` : ''}</div>`
        : ''
      return `<div class="business-core-card">
        <div class="business-core-num">CORE / ${num}</div>
        <div class="business-core-title">${E(c.title || '')}</div>
        <div class="business-core-desc">${E(c.desc || '')}</div>
        ${sourceRef}
      </div>`
    }).join('\n')
  } else {
    h = h.replace(
      /<div class="ent-section section-archive" id="business-cores-section">[\s\S]*?<!-- BUSINESS_CORES_PLACEHOLDER -->/,
      m => m.replace('id="business-cores-section"', 'id="business-cores-section" style="display:none"')
    )
  }
  h = h.replace('<!-- BUSINESS_CORES_PLACEHOLDER -->', coresH)

  // E3 (2026-05-01): § 07 风险矩阵 (RISK_MATRIX_PLACEHOLDER)
  const risks = Array.isArray(d.riskMatrix) ? d.riskMatrix : []
  let riskH = ''
  if (risks.length) {
    riskH = risks.slice(0, 12).map(r => {
      const lvl = String(r.level || 'baseline').toLowerCase()
      const lvlClass = ['high', 'medium', 'baseline', 'low'].includes(lvl) ? lvl : 'baseline'
      const lvlText = lvl === 'high' ? '高风险 · High'
        : lvl === 'medium' ? '中风险 · Medium'
        : lvl === 'low' ? '低风险 · Low'
        : '基线信息 · Baseline'
      const refs = [
        ..._extractSourceRefsFromText(r.title),
        ..._extractSourceRefsFromText(r.detail),
        ...(Array.isArray(r.sourceRefs) ? r.sourceRefs : []),
        ...(Array.isArray(r.evidence) ? r.evidence : []),
      ]
      const sourcesH = _sourceLinksFromRefs(refs, sourceItems)
      return `<div class="risk-matrix-card level-${lvlClass}">
        <span class="risk-matrix-level">${lvlText}</span>
        <div class="risk-matrix-title">${E(r.title || '')}</div>
        <div class="risk-matrix-detail">${E(r.detail || '')}</div>
        ${r.category ? `<div class="risk-matrix-category">${E(r.category)}</div>` : ''}
        ${sourcesH ? `<div class="evidence-link-row">${sourcesH}</div>` : ''}
      </div>`
    }).join('\n')
  } else {
    h = h.replace(
      /<div class="ent-section section-archive" id="risk-matrix-section">[\s\S]*?<!-- RISK_MATRIX_PLACEHOLDER -->/,
      m => m.replace('id="risk-matrix-section"', 'id="risk-matrix-section" style="display:none"')
    )
  }
  h = h.replace('<!-- RISK_MATRIX_PLACEHOLDER -->', riskH)

  // E3 (2026-05-01): § 02 关联方网络 (claimedNetwork) — 注入到 const claimedNetworkData
  h = h.replace(/const claimedNetworkData = \{[\s\S]*?\};/,
    `const claimedNetworkData = ${JSON.stringify(d.claimedNetwork || { nodes: [], edges: [] })};`)

  // 关键词云
  h = h.replace(/const cloudWords = \[[\s\S]*?\];/,
    `const cloudWords = ${JSON.stringify(d.cloudWords || [])};`)

  // R6 2026-04-28: 新闻动态 + 参考资料 (修复 Bug #1 — newsList URL 渲染缺失)
  // 设计: 这两个 section 是可选的, 没数据时整段不输出, 不留空标题. LLM 即使输出
  // 空数组或没有这俩字段也不会崩 (Array.isArray 兜底 + 长度检查).
  // 安全: URL 双层防御 — safeUrl 协议白名单 + E() HTML attribute escape.
  const newsItems = Array.isArray(d.newsList) ? d.newsList : []
  const blocks = []

  if (auditFields.length) {
    const rows = auditFields.slice(0, 12).map(item => {
      const evidence = Array.isArray(item.evidence) ? item.evidence : []
      const evH = evidence.slice(0, 3).map(ev => {
        const url = safeUrl(ev?.url || '')
        const title = E(ev?.title || ev?.tool || '来源')
        const link = url ? `<a href="${E(url)}" target="_blank" rel="noopener noreferrer">${title}</a>` : title
        const direct = url ? `<a class="inline-source-open" href="${E(url)}" target="_blank" rel="noopener noreferrer">打开源链接</a>` : ''
        return `<span class="ent-sources-item">${E(ev?.tool || '')} ${link}${direct}</span>`
      }).join('')
      return `<tr><td>${E(item.label || item.field || '')}</td><td>${E(item.value || '')}</td><td>${E(item.confidence || '')}</td><td>${E(item.status || '')}</td><td>${evH}</td></tr>`
    }).join('')
    blocks.push(`<div class="ent-section">
      <div class="ent-section-title">🧾 字段来源审计</div>
      <table class="info-table"><thead><tr><th>字段</th><th>取值</th><th>置信度</th><th>状态</th><th>来源</th></tr></thead><tbody>${rows}</tbody></table>
    </div>`)
  }

  if (newsItems.length) {
    const items = newsItems.map(n => {
      const n0 = n || {}
      const url = safeUrl(n0.url)
      const title = E(n0.title || '(无标题)')
      const titleH = url
        ? `<a href="${E(url)}" target="_blank" rel="noopener noreferrer">${title}</a>`
        : title
      const senti = String(n0.sentiment || 'neutral').toLowerCase()
      const sentiKey = senti === 'positive' ? 'positive' : senti === 'negative' ? 'negative' : 'neutral'
      const sentiLabel = sentiKey === 'positive' ? '正面' : sentiKey === 'negative' ? '负面' : '中性'
      const summary = E(n0.summary || '')
      const direct = url ? `<a class="inline-source-open" href="${E(url)}" target="_blank" rel="noopener noreferrer">打开源链接</a>` : ''
      return `<div class="ent-news-item">
      <div class="ent-news-title">${titleH}</div>
      <div class="ent-news-meta">
        <span class="ent-news-source">${E(n0.source || '')}</span>
        <span class="ent-news-date">${E(n0.date || '')}</span>
        <span class="ent-news-sentiment-${sentiKey}">${sentiLabel}</span>
        ${direct}
      </div>${summary ? `\n      <div class="ent-news-summary">${summary}</div>` : ''}
    </div>`
    }).join('\n    ')
    blocks.push(`<div class="ent-section">
      <div class="ent-section-title">📰 新闻动态与舆情</div>
      <div class="ent-news-list">
    ${items}
      </div>
    </div>`)
  }

  if (sourceItems.length) {
    const items = sourceItems.map((s, idx) => {
      const s0 = s || {}
      const url = safeUrl(s0.url)
      const title = E(s0.title || '(无标题)')
      const tool = E(s0.tool || '')
      const linkH = url
        ? `<a href="${E(url)}" target="_blank" rel="noopener noreferrer">${title}</a>`
        : title
      const toolH = tool ? `<span class="ent-sources-tool">${tool}</span>` : ''
      const direct = url ? `<a class="ent-source-direct" href="${E(url)}" target="_blank" rel="noopener noreferrer">打开源链接</a>` : ''
      return `<div class="ent-sources-item" id="source-${idx + 1}"><span class="ent-source-index">[来源${idx + 1}]</span>${toolH}${linkH}${direct}</div>`
    }).join('\n    ')
    blocks.push(`<div class="ent-section">
      <div class="ent-section-title">🔗 参考资料 (${sourceItems.length} 条)</div>
      <div class="ent-sources">
    ${items}
      </div>
    </div>`)
  }

  h = h.replace('<!-- NEWS_AND_SOURCES_PLACEHOLDER -->', blocks.join('\n\n    '))

  return _enhanceInlineSourceRefs(h, sourceItems)
}

// fallback HTML — 模板缺失或注入失败时, 把 JSON 直接转 pre 显示, 至少用户能看到生成内容
export function buildFallbackHTML(d, _tplType) {
  const title = d.pageTitle || d.heroTitle || '分析结果'
  const desc = d.description || d.heroDesc || ''
  const safeJson = JSON.stringify(d, null, 2).replace(/</g, '&lt;')
  return `<!DOCTYPE html><html><head><meta charset="UTF-8"><title>${E(title)}</title><style>body{font-family:sans-serif;max-width:900px;margin:40px auto;padding:20px;color:#333}h1{color:#4f46e5}pre{background:#f5f5f5;padding:16px;border-radius:8px;overflow:auto;font-size:13px}</style></head><body><h1>${E(title)}</h1><p>${E(desc)}</p><pre>${safeJson}</pre></body></html>`
}
