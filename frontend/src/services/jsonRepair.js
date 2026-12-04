// LLM JSON 修复工具集. 端口自旧 SPA 的 js/generate.js (vanilla JS, 2024-2026 实战
// 修复过的逻辑), 严格 1:1 复刻, 不要"顺便"重构 — 这套修复路径是无数次线上调优出来的,
// 改一行可能就影响某种特定模型的输出修复成功率.
//
// 五个公开函数:
//   fixJsonNewlines(s)  — 修复字符串值里 LLM 写的真实 \n 换行 (它们应该是 \\n)
//                        + 关闭未闭合的字符串 + 补齐未闭合的括号
//   stripMarkdownBullets(s) — Bug F (2026-04-29): 处理 z-ai/glm-5.1 等"心算式输出"
//                        模型: 把 `*   {"tool":"..."}` 这种 markdown bullet 嵌 JSON
//                        对象转成裸 `{"tool":"..."},` 让 jsonRepair 能扫到. 见
//                        docs/BUG_D_TOOL_CALL_REGRESSION.md Job 84 案例.
//   tryRepairRaw(raw)   — 综合修复: 剥 markdown ``` 围栏 + stripMarkdownBullets +
//                        fixJsonNewlines + 暴力扫括号
//   extractJSON(raw)    — 解析: 直接 try → 截到最后 } → 智能修复 (从尾部回溯找最大可闭合子串)
//   extractHTML(raw)    — 兜底: 提取 ```html 块 / <!DOCTYPE html> 整段

// R3++ (2026-04-27): 修复 LLM 在中文 JSON 字符串值里裸用 ASCII 双引号 (U+0022)
// 而不是中文引号 (U+201C/U+201D) 或转义的 \"。这是 Claude / GPT 混合输出常见 bug:
//   "description":"...完成全省"一省一网"整合..."
//                                ^^      ^^   <- 应该是 \"...\" 或中文引号
// JSON.parse 会把第一个未转义 " 当成字符串结束, 抛 "Expected ',' or '}'..." 报错.
//
// 启发式: 走状态机, 进入 string 后看到 "; 看下一个非空白字符:
//   - 如果是 JSON 合法 terminator (`,` `}` `]` `:` 换行 EOF) → 真的字符串结束
//   - 否则 → 字符串内嵌入的裸 ", 转成 \"
//
// 注意: 此函数必须在 fixJsonNewlines 之前跑, 否则换行修复会先把 inStr 状态搞乱.
export function escapeStrayQuotes(s) {
  let out = ''
  let inStr = false, escaped = false
  for (let i = 0; i < s.length; i++) {
    const c = s[i]
    if (escaped) { out += c; escaped = false; continue }
    if (c === '\\') { out += c; escaped = true; continue }
    if (c === '"') {
      if (!inStr) {
        inStr = true
        out += c
        continue
      }
      // 在 string 内遇到未转义 " — 看下一个非空白字符决定是真结束还是裸嵌入
      let j = i + 1
      while (j < s.length && (s[j] === ' ' || s[j] === '\t')) j++
      const next = j < s.length ? s[j] : ''
      // 真结束的 marker: , ] } : 换行符 / EOF (JSON 字符串值后能跟的合法字符)
      if (next === ',' || next === ']' || next === '}' || next === ':' ||
          next === '\n' || next === '\r' || next === '') {
        inStr = false
        out += c
      } else {
        // 裸嵌入 — 转义保留
        out += '\\"'
      }
      continue
    }
    out += c
  }
  return out
}

// R4 (2026-05-02): 修复 LLM 在 JSON **结构上下文** (非 string 内) 错放 `\`.
// 实测案例 (MiniMax-M2.7 / 长沙新视界尽调报告):
//   `{\"pageTitle":"长沙..."}`
//      ^^ 这个 \ 不该在 { 和 " 之间 — JSON.parse 直接崩在 byte 1.
// 单 token 错位类故障, 模型以为自己在写 JSON-encoded string (整段都需 \")
// 但只对第一个 quote 应用了 escape, 后续 quote 又是裸的, 怎么 parse 都不通.
//
// 设计:
//   - 走状态机, 跟 escapeStrayQuotes 完全同构 (inStr / escaped 含义一致).
//   - 仅删 string 外裸的 `\`, 不动 string 内的合法 escape (\\n / \\" / \\u2026 等).
//   - "裸的 `\`" 定义: NOT inStr AND NOT 已被前一个 \\ 配对. 即真正的 stray.
//
// 必须在 escapeStrayQuotes / fixJsonNewlines 之前跑 — 否则后两个状态机
// 把 stray `\` 当真 escape 看, 误判后续字符状态.
export function stripStrayBackslashes(s) {
  if (typeof s !== 'string' || !s.includes('\\')) return s
  let out = ''
  let inStr = false, escaped = false
  for (let i = 0; i < s.length; i++) {
    const c = s[i]
    if (escaped) {
      // 上一字符吃了我作为 escape 的开头. 现在我是 escape 的目标字符 (\n / \" / 等).
      // 不论 inStr 与否原样输出, 状态归位.
      out += c
      escaped = false
      continue
    }
    if (c === '"') {
      // 切换 string scope
      inStr = !inStr
      out += c
      continue
    }
    if (c === '\\') {
      if (inStr) {
        // string 内的合法 escape — 保留并标记下一字符为 escape target
        out += c
        escaped = true
        continue
      }
      // string 外的裸 \\ — 这是 LLM 出错的位置. 丢弃.
      // (debug 输出统一在调用方 console.debug, 这里不污染日志)
      continue
    }
    out += c
  }
  return out
}

export function fixJsonNewlines(s) {
  // R3++ (2026-04-27): 先跑 escapeStrayQuotes 把裸 " 干掉,
  // 否则下面的 inStr 状态机会被假"提前结束误导.
  s = escapeStrayQuotes(s)
  // 1. 修复LLM在JSON字符串值里写的真实换行符
  let out = '', inStr = false, esc = false
  for (let i = 0; i < s.length; i++) {
    const c = s[i]
    if (esc) { out += c; esc = false; continue }
    if (c === '\\') { out += c; esc = true; continue }
    if (c === '"') { inStr = !inStr; out += c; continue }
    if (inStr && c === '\n') { out += '\\n'; continue }
    if (inStr && c === '\r') { continue }
    if (inStr && c === '\t') { out += '\\t'; continue }
    out += c
  }
  // 2. 如果字符串没闭合(截断在引号内)，关闭字符串并闭合括号
  if (inStr) {
    console.debug('[KM] fixJsonNewlines: fixing unclosed string')
    // 回退到最后一个完整的 key:value 边界
    const lastQuote = out.lastIndexOf('"')
    const lastComma = out.lastIndexOf('",')
    const lastBrace = out.lastIndexOf('"}')
    let cutAt = Math.max(lastComma + 1, lastBrace + 1)
    if (cutAt <= 1) cutAt = lastQuote + 1
    out = out.substring(0, cutAt)
    // 重新计算未闭合的括号
    const st = []
    let inS2 = false, es2 = false
    for (let j = 0; j < out.length; j++) {
      const ch = out[j]
      if (es2) { es2 = false; continue }
      if (ch === '\\') { es2 = true; continue }
      if (ch === '"') { inS2 = !inS2; continue }
      if (inS2) continue
      if (ch === '{' || ch === '[') st.push(ch)
      if (ch === '}' || ch === ']') st.pop()
    }
    for (let k = st.length - 1; k >= 0; k--) out += st[k] === '{' ? '}' : ']'
  }
  return out
}

// Bug F (2026-04-29 docs/BUG_D_TOOL_CALL_REGRESSION.md, Job 84): 处理"心算式输出"
// 模型 (z-ai/glm-5.1 实测) 把 schema 当 markdown 提纲写出来:
//
//   *   `sources`:
//       *   {"tool": "aiqicha_lookup", "url": "..."}
//       *   {"tool": "web_search", "url": "..."}
//
// 上面所有"*   {...}" 行里的 {...} 是合法 JSON 对象, 但被 markdown bullet 包装成
// 列表外壳, jsonRepair 找不到合法 JSON 入口. 这个函数做最小化 unwrap:
//   1. 把行首 "*   " / "- " / "+ " 删掉, 让 {...} 露出来
//   2. 单独的 JSON 对象之间按缩进相连, 加 ',' 分隔提示数组语义
//
// 局限: 仅救"已经是 JSON 对象"的 bullet 列表. 像 "*   注册资本: 21442" 这种
// markdown key-value 不在范围 (那需要 schema-aware parser, 远超 regex 能力).
// 实测对 Job 84 的 sources/newsList/equityGraph.nodes 这类 array-of-objects 字段
// 部分救援; 整个 schema 完整重组仍需用稳定 model 重跑 (推荐 kimi-k2 系列).
//
// 设计原则: 对合法 JSON 输入完全 noop (合法 JSON 不会有行首 "*  {").
// 对无 markdown 标记的输出零开销 (一次 split + 单次扫描).
export function stripMarkdownBullets(raw) {
  if (!raw || typeof raw !== 'string') return raw
  // 快速过滤: 没有典型 markdown bullet 标记直接返回原值
  if (!/^[ \t]*[*\-+][ \t]+\{/m.test(raw)) return raw
  const lines = raw.split('\n')
  const out = []
  for (const line of lines) {
    // 匹配: 行首任意空白 + bullet (*/-/+) + 至少一个空白 + JSON 对象起始 {
    // 替换为: 同样的缩进 + JSON 对象, 末尾若没逗号则补一个.
    // CRLF 兼容: 末尾允许 \r (LLM 输出经网关常带 CRLF), 否则 } 后跟 \r 让 $ 不匹配.
    const m = line.match(/^([ \t]*)[*\-+][ \t]+(\{.*?\})[ \t\r]*,?[ \t\r]*$/)
    if (m) {
      out.push(m[1] + m[2] + ',')
    } else {
      out.push(line)
    }
  }
  return out.join('\n')
}

export function tryRepairRaw(raw) {
  // R4 (2026-05-02) 第 -1 步: 删 string 外的 stray `\\`. 必须最先跑, 否则后续
  // 状态机 (escapeStrayQuotes / fixJsonNewlines) 会把 stray `\\` 当 escape 处理,
  // 误判后续字符的 inStr/escaped 状态, 修了一处错出三处.
  raw = stripStrayBackslashes(raw)
  // 第0步: 修复 JSON 字符串里的未转义换行
  raw = fixJsonNewlines(raw)
  // Bug F: markdown bullet 嵌 JSON 对象的 unwrap (在 ``` 剥离前做, 让后续步骤看到裸对象)
  raw = stripMarkdownBullets(raw)
  let s = raw
  s = s.replace(/^[\s\S]*?```(?:json)?\s*/, '').replace(/\s*```[\s\S]*$/, '')
  if (s.indexOf('{') === -1) s = raw
  const start = s.indexOf('{')
  if (start === -1) return raw
  s = s.substring(start)
  // 尝试直接解析
  try { JSON.parse(s); return s } catch { /* fallthrough */ }
  // 找到最后一个 } 截断
  const lb = s.lastIndexOf('}')
  if (lb > 0) {
    try { JSON.parse(s.substring(0, lb + 1)); return s.substring(0, lb + 1) } catch { /* fallthrough */ }
  }
  // 暴力修复: 扫描括号, 找最近可修复点
  console.debug('[KM] tryRepairRaw: scanning brackets...')
  const positions = []
  for (let i = s.length - 1; i > s.length * 0.3; i--) {
    if (s[i] === '}' || s[i] === ']') positions.push(i)
  }
  for (let pi = 0; pi < positions.length; pi++) {
    const pos = positions[pi]
    const sub = s.substring(0, pos + 1)
    // 重新计算闭合
    const st2 = []
    let inS2 = false, es2 = false
    for (let j = 0; j < sub.length; j++) {
      const ch = sub[j]
      if (es2) { es2 = false; continue }
      if (ch === '\\') { es2 = true; continue }
      if (ch === '"') { inS2 = !inS2; continue }
      if (inS2) continue
      if (ch === '{' || ch === '[') st2.push(ch)
      if (ch === '}' || ch === ']') st2.pop()
    }
    let close = ''
    for (let k = st2.length - 1; k >= 0; k--) close += st2[k] === '{' ? '}' : ']'
    try {
      JSON.parse(sub + close)
      console.debug(`[KM] Repair OK! kept ${sub.length}/${s.length} (lost ${s.length - sub.length} chars)`)
      return sub + close
    } catch { /* try next position */ }
  }
  // R3++ (2026-04-27): 修复失败也返回 s (已剥 prose 前缀的版本) 而非 raw,
  // 让 parseOrThrow 报的 errorMsg 更精准 — 否则 prose 让 caller 误以为是
  // "完全没 JSON" 而不是"JSON 内部某处坏了".
  console.debug('[KM] Repair failed, returning prose-stripped raw')
  return s
}

export function extractJSON(raw) {
  // R4 (2026-05-02): 同 tryRepairRaw — 先删 stray `\\` 再走后续 unwrap/parse.
  raw = stripStrayBackslashes(raw)
  // Bug F: markdown bullet unwrap 优先 (z-ai/glm-5.1 这类把 JSON 嵌进 bullet list 的输出)
  raw = stripMarkdownBullets(raw)
  let str = raw.replace(/^[\s\S]*?```(?:json)?\s*/, '').replace(/\s*```[\s\S]*$/, '')
  if (str.indexOf('{') === -1) str = raw
  const s = str.indexOf('{')
  if (s === -1) throw new Error('No JSON found')
  str = str.substring(s)
  // 1. 直接尝试
  try { return JSON.parse(str) } catch { /* fallthrough */ }
  // 2. 截取到最后一个 }
  const lb = str.lastIndexOf('}')
  if (lb > 0) {
    try { return JSON.parse(str.substring(0, lb + 1)) } catch { /* fallthrough */ }
  }
  // 3. 精准修复: 从尾部逐个 }/] 位置回溯, 找到能闭合的最大子串
  console.debug('[KM] Attempting smart JSON repair, length:', str.length)
  const brackets = []
  let inStr = false, escaped = false
  for (let i = 0; i < str.length; i++) {
    const c = str[i]
    if (escaped) { escaped = false; continue }
    if (c === '\\') { escaped = true; continue }
    if (c === '"') { inStr = !inStr; continue }
    if (inStr) continue
    if (c === '{' || c === '[') brackets.push({ ch: c, pos: i })
    if (c === '}' || c === ']') brackets.push({ ch: c, pos: i })
  }
  // 从最后一个 }/] 向前找, 每次尝试在该位置截断并补齐闭合符
  for (let i = brackets.length - 1; i >= 0; i--) {
    const b = brackets[i]
    if (b.ch !== '}' && b.ch !== ']') continue
    const sub = str.substring(0, b.pos + 1)
    // 计算未闭合的括号
    const stack = []
    let inS = false, esc2 = false
    for (let j = 0; j < sub.length; j++) {
      const ch = sub[j]
      if (esc2) { esc2 = false; continue }
      if (ch === '\\') { esc2 = true; continue }
      if (ch === '"') { inS = !inS; continue }
      if (inS) continue
      if (ch === '{' || ch === '[') stack.push(ch)
      if (ch === '}' || ch === ']') stack.pop()
    }
    let tail = ''
    for (let k = stack.length - 1; k >= 0; k--) tail += stack[k] === '{' ? '}' : ']'
    try {
      const result = JSON.parse(sub + tail)
      const lost = str.length - b.pos - 1
      console.debug(`[KM] Repair OK! Kept ${b.pos + 1}/${str.length} chars (lost ${lost})`)
      return result
    } catch { /* try next bracket */ }
  }
  throw new Error('JSON repair failed')
}

export function extractHTML(c) {
  if (!c) return ''
  const m1 = c.match(/```html\s*([\s\S]*?)```/)
  if (m1) return m1[1].trim()
  const m2 = c.match(/(<!DOCTYPE html[\s\S]*<\/html>)/i)
  if (m2) return m2[1].trim()
  if (c.trim().startsWith('<')) return c.trim()
  return ''
}

// Bug F helper: 检测"心算式 markdown 输出"特征 (z-ai/glm-5.1 类),
// 给用户明确的换模型建议. 失败/残缺两条路径共用.
function _markdownHint(raw) {
  const bulletLines = (raw.match(/^[ \t]*[*\-+][ \t]+(\{|`)/gm) || []).length
  if (bulletLines >= 5) {
    // R10c (2026-05-08): xinjianya/BlazeAI 等老 source 已撤, 推荐换为生产 SiliconFlow 实际可用模型
    return `\n\n⚠️ 检测到模型输出 ${bulletLines} 行 markdown 草稿格式而非纯 JSON. `
      + '当前模型不擅长按 schema 输出 JSON, 建议改用 Pro/moonshotai/Kimi-K2.6 (SiliconFlow) '
      + '或 deepseek-ai/DeepSeek-V4-Flash (SiliconFlow) 重跑. '
      + 'Phase 1 工具调用结果已存于 evidence 表无需重新搜集, 切模型即可直接出报告.'
  }
  return ''
}

export function diagnoseJsonFailure(raw) {
  const text = String(raw || '')
  let candidate = text
  const start = candidate.indexOf('{')
  if (start >= 0) candidate = candidate.slice(start)
  try {
    JSON.parse(candidate)
    return { ok: true, message: 'JSON 可解析', preview: '' }
  } catch (e) {
    const msg = e?.message || String(e)
    let pos = -1
    const m = msg.match(/position\s+(\d+)/i) || msg.match(/at\s+(\d+)/i)
    if (m) pos = Number.parseInt(m[1], 10)
    const near = pos >= 0
      ? candidate.slice(Math.max(0, pos - 80), Math.min(candidate.length, pos + 120))
      : candidate.slice(0, 200)
    return {
      ok: false,
      message: msg,
      position: Number.isFinite(pos) ? pos : null,
      preview: near,
      length: candidate.length,
      hasOpeningBrace: start >= 0,
      markdownHint: _markdownHint(text).trim(),
    }
  }
}

// 包装: 失败时如果有 HTML 片段, throw {html} 让上层兜底用模型直出的 HTML;
// 否则抛带前 200 字预览的 Error 方便调试.
//
// Bug F (2026-04-29): 双层保护:
//   ① extractJSON 抛错 → 加 markdown hint 重抛
//   ② extractJSON 返回但救出片段 < raw 5% → 视为残缺片段 (典型: tool_call args 残留),
//      不能让用户拿这种 12 字节 result 渲染失败, 同样转 throw + hint.
export function parseOrThrow(raw) {
  let result
  try {
    result = extractJSON(raw)
  } catch (e) {
    const html = extractHTML(raw)
    if (html && html.length > 500) throw { html }
    const diag = diagnoseJsonFailure(raw)
    const at = diag.position !== null ? ` @${diag.position}` : ''
    throw new Error(
      `JSON解析失败: ${e.message}${at}\n`
      + `诊断: ${diag.message}; 长度=${diag.length || 0}; hasOpeningBrace=${diag.hasOpeningBrace}\n`
      + `附近片段: ${(diag.preview || '').substring(0, 200)}\n`
      + `前200字: ${raw.substring(0, 200)}${_markdownHint(raw)}`
    )
  }
  // Bug F schema-completeness 后置检查: 救出片段相对 raw 太小, 通常是 tool_call args
  // 残留 / 单字段对象, 不是真 Phase 2 schema. 阈值 5% + raw>1KB 防误伤短输入正常 JSON.
  const resultStr = JSON.stringify(result)
  if (raw.length > 1000 && resultStr.length / raw.length < 0.05) {
    const pct = (resultStr.length / raw.length * 100).toFixed(1)
    throw new Error(
      `JSON解析不完整: 仅救出 ${resultStr.length}/${raw.length} 字节 (${pct}%), `
      + '疑似模型未真实输出完整 schema (可能是 tool_call args 残留或 markdown 草稿).\n'
      + `救出内容: ${resultStr.slice(0, 120)}\n`
      + `前200字: ${raw.substring(0, 200)}${_markdownHint(raw)}`
    )
  }
  return result
}
