const TEXT_FILE_TYPES = new Set([
  'application/json',
  'application/xml',
  'application/yaml',
  'application/x-yaml',
  'text/markdown',
  'text/csv',
]);

export function adaptBackendMessage(m) {
  const rawFiles = Array.isArray(m?.files) ? m.files : [];
  const files = rawFiles
    ? rawFiles.map((f) => typeof f === 'string' ? f : (f?.name || '附件')).filter(Boolean)
    : [];
  const rawContent = String(m?.content || '');
  const parsedContent = splitThinkingFromContent(cleanVisibleAssistantContent(stripLeadingTextualToolCalls(rawContent)));
  const textualTools = looksLikeTextualToolJson(rawContent)
    ? parseTextualToolJson(rawContent)
    : [];
  const thinking = joinThinking(
    m?.reasoningContent || m?.reasoning_content || m?.think || '',
    parsedContent.thinking,
  );
  const meta = buildMessageMeta(m);
  const warnings = normalizeStringList(m?.warnings || m?.warns || m?.warning);
  const errors = normalizeStringList(m?.errors || m?.error);
  const persistedTools = adaptToolCalls(m?.toolCalls || m?.tool_calls || []);
  const tools = [...textualTools, ...persistedTools];
  const visibleContent = parsedContent.content || (textualTools.length ? buildToolResultFallback(persistedTools) : '');
  return {
    id: String(m?.id ?? `msg-${Date.now()}`),
    role: m?.role || 'assistant',
    text: visibleContent,
    content: visibleContent,
    files,
    rawFiles,
    filePayloads: rawFiles.filter((f) => f && typeof f === 'object'),
    skillName: m?.skillName || m?.skill_name || m?.skill?.name || '',
    kbCount: Array.isArray(m?.activeKbIds || m?.active_kb_ids) ? (m?.activeKbIds || m?.active_kb_ids).length : undefined,
    think: thinking,
    tools,
    meta,
    ...(warnings.length ? { warnings } : {}),
    ...(errors.length ? { errors } : {}),
  };
}

export function buildMessageMeta(m) {
  const time = m?.time || m?.createdAt || m?.created_at || '';
  const usage = normalizeUsage(m?.usage || m?.usage_json || m?.usageJson);
  const tokensUsed = usage?.totalTokens || firstFiniteNumber(m?.tokensUsed, m?.tokens_used, m?.tokens);
  const meta = {};
  if (time) meta.time = String(time);
  if (Number(tokensUsed) > 0) meta.tokensUsed = tokensUsed;
  if (usage?.cost != null) meta.cost = usage.cost;
  if (usage) meta.usage = usage;
  return Object.keys(meta).length ? meta : undefined;
}

export function adaptToolCalls(toolCalls) {
  if (!Array.isArray(toolCalls)) return [];
  return toolCalls
    .map((tc, index) => adaptToolCall(tc, index))
    .filter(Boolean);
}

export function adaptToolCall(tc, index = 0) {
  const id = String(tc?.id || tc?.tool_call_id || `tool-${index}`);
  const name = String(tc?.name || tc?.toolName || tc?.tool_name || tc?.function?.name || 'tool');
  const args = normalizeArgs(tc?.args ?? tc?.arguments ?? tc?.function?.arguments);
  const result = tc?.result || (tc?._policy_rejected ? { _policy_rejected: true, _policy_code: tc?._policy_code, error: tc?.error } : tc?.result);
  const error = tc?.error || result?.error || '';
  if (shouldHideToolNoise(name, error, result)) return null;
  const notice = buildToolSoftNotice(name, error, result, args);
  const ok = notice ? true : (tc?.ok !== false && !error);
  const results = extractResultItems(result);
  const failure = notice ? null : (ok ? null : describeToolFailure(error, name, result));
  const status = notice?.status || (ok ? 'done' : 'failed');
  const narration = narrateTool({ name, status, args, result, error });
  return {
    id,
    kind: name,
    label: notice?.label || narration.title || name,
    status,
    detail: notice?.userMessage || narration.detail || summarizeArgs(args),
    total: 1,
    done: notice?.done ?? (ok ? 1 : 0),
    fail: notice?.fail ?? (ok ? 0 : 1),
    ...(results.length ? { results } : {}),
    ...(notice || {}),
    ...(failure || {}),
  };
}

export function initialChatStreamState() {
  return {
    sessionId: null,
    streamingText: '',
    reasoningText: '',
    rawContent: '',
    explicitReasoningText: '',
    tools: [],
    warnings: [],
    errors: [],
    error: '',
    usage: null,
  };
}

export function createPendingTool() {
  return {
    id: '__pending_tool__',
    kind: 'web_search',
    label: '联网工具',
    status: 'running',
    detail: '等待模型选择并调用工具…',
    total: 1,
    done: 0,
    fail: 0,
    pending: true,
  };
}

export function shouldFinalizeChatStream({ aborted = false, abortReason = '' } = {}) {
  if (!aborted) return true;
  return abortReason === 'user-stop';
}

export function shouldRehydrateChatStream({ aborted = false, abortReason = '' } = {}) {
  return !(aborted && abortReason === 'user-stop');
}

export function reduceChatStreamEvent(state = initialChatStreamState(), ev = {}) {
  ev = normalizeChatStreamEvent(ev);
  const next = {
    ...initialChatStreamState(),
    ...state,
    tools: Array.isArray(state.tools) ? [...state.tools] : [],
    warnings: Array.isArray(state.warnings) ? [...state.warnings] : [],
    errors: Array.isArray(state.errors) ? [...state.errors] : [],
  };

  const delta = Array.isArray(ev?.choices) ? (ev.choices[0]?.delta || {}) : {};
  const contentChunk = ev?.chunk ?? ev?.text ?? delta.content;
  const reasoningChunk = ev?.type === 'reasoning' || ev?.type === 'think'
    ? (ev?.chunk ?? ev?.text ?? ev?.reasoning ?? ev?.reasoningContent ?? ev?.reasoning_content)
    : (ev?.reasoning ?? ev?.reasoningContent ?? ev?.reasoning_content ?? delta.reasoning_content ?? delta.reasoning ?? delta.thinking);
  const nativeToolCalls = Array.isArray(delta.tool_calls) ? delta.tool_calls : [];

  if (ev?.type === 'session') {
    next.sessionId = ev.sessionId ?? ev.session_id ?? next.sessionId;
  } else if (ev?.type === 'content' || ev?.type === 'stream' || ev?.type === 'content.delta') {
    // Audit fix #3 (2026-05-05): 模型如果决定不调工具直接回答, 第一段 content
    // 来的时候就把 createPendingTool() 那个 "等待模型选择并调用工具…" 占位消掉,
    // 不然流式期间用户一直看到这条假提示。
    removePendingTools(next.tools);
    addContentChunk(next, contentChunk);
  } else if (ev?.type === 'reasoning' || ev?.type === 'think' || ev?.type === 'reasoning.delta') {
    addReasoningChunk(next, reasoningChunk);
  } else if (ev?.type === 'tool_call') {
    removePendingTools(next.tools);
    const kind = ev.name || ev.tool || 'tool';
    const args = ev.args || {};
    const narration = narrateTool({ name: kind, status: 'running', args });
    upsertTool(next.tools, {
      id: String(ev.id || `tool-${next.tools.length}`),
      kind,
      label: narration.title || kind,
      status: 'running',
      detail: narration.detail || summarizeArgs(args),
      total: 1,
      done: 0,
      fail: 0,
    });
  } else if (ev?.type === 'tool_result') {
    removePendingTools(next.tools);
    const id = String(ev.id || `tool-${next.tools.length}`);
    // result.error 也要计入 ok 判断 — 与 narrateTool 保持一致, 避免
    // "状态绿色但文案说失败" 的矛盾 (备份 Vue 版也是这样处理)。
    const ok = ev.ok !== false && !ev.error && !ev.result?.error;
    const existing = next.tools.find((t) => t.id === id);
    const kind = ev.name || existing?.kind || 'tool';
    const args = ev.args || {};
    const result = ev.result || (ev._policy_rejected ? { _policy_rejected: true, _policy_code: ev._policy_code, error: ev.error } : ev.result);
    if (shouldHideToolNoise(kind, ev.error || result?.error || '', result)) {
      removeToolById(next.tools, id);
      return next;
    }
    const notice = buildToolSoftNotice(kind, ev.error || result?.error || '', result, args);
    const status = notice?.status || (ok ? 'done' : 'failed');
    const narration = narrateTool({ name: kind, status, args, result, error: ev.error });
    upsertTool(next.tools, {
      id,
      kind,
      label: notice?.label || narration.title || existing?.label || kind,
      status,
      detail: notice?.userMessage || narration.detail || existing?.detail || summarizeArgs(args),
      total: 1,
      done: notice?.done ?? (ok ? 1 : 0),
      fail: notice?.fail ?? (ok ? 0 : 1),
      ...(extractResultItems(result).length ? { results: extractResultItems(result) } : {}),
      ...(notice || {}),
      ...(notice ? {} : (ok ? {} : describeToolFailure(ev.error || result?.error || '', kind, result))),
    });
  } else if (ev?.type === 'usage') {
    const raw = ev.usage || ev;
    next.usage = normalizeUsage(raw);
  } else if (ev?.type === 'warn') {
    if (ev.message && !shouldHideWarning(ev.message)) next.warnings.push(String(ev.message));
  } else if (ev?.type === 'error') {
    next.error = String(ev.message || ev.error || '流式响应错误');
    next.errors.push(next.error);
  }

  if (contentChunk && !ev?.type) {
    // 同 fix #3: 无 type 的 raw delta.content 也要先清掉 pending stub
    removePendingTools(next.tools);
    addContentChunk(next, contentChunk);
  }
  if (reasoningChunk && !ev?.type) addReasoningChunk(next, reasoningChunk);
  if (nativeToolCalls.length) {
    removePendingTools(next.tools);
    for (const tc of nativeToolCalls) {
      const index = Number.isFinite(Number(tc?.index)) ? Number(tc.index) : next.tools.length;
      const fn = tc?.function || {};
      const existingByIndex = next.tools.find((t) => t.toolIndex === index);
      const id = String(tc?.id || existingByIndex?.id || `native-tool-${index}`);
      const existing = next.tools.find((t) => t.id === id);
      const rawArgs = `${existing?.argsRaw || ''}${fn.arguments || ''}`;
      const kind = fn.name || existing?.kind || 'tool';
      const args = normalizeArgs(rawArgs);
      const narration = narrateTool({ name: kind, status: 'running', args });
      upsertTool(next.tools, {
        id,
        kind,
        label: narration.title || fn.name || existing?.label || '工具调用',
        status: 'running',
        detail: narration.detail || summarizeArgs(args) || existing?.detail || '正在生成工具参数…',
        total: 1,
        done: 0,
        fail: 0,
        argsRaw: rawArgs,
        toolIndex: index,
      });
    }
  }

  return next;
}

export function normalizeChatStreamEvent(ev = {}) {
  if (!ev || typeof ev !== 'object') return {};
  const type = String(ev.type || '');
  if (type === 'content.delta') {
    return { ...ev, chunk: ev.delta ?? ev.chunk ?? ev.text ?? '' };
  }
  if (type === 'reasoning.delta') {
    return { ...ev, chunk: ev.delta ?? ev.chunk ?? ev.text ?? '', reasoning: ev.delta ?? ev.reasoning };
  }
  if (type === 'tool.call.started' || type === 'tool.call.done') {
    return {
      ...ev,
      type: 'tool_call',
      id: ev.id || ev.toolCallId || ev.tool_call_id,
      name: ev.name || ev.toolName || ev.tool_name,
      args: ev.args || {},
    };
  }
  if (type === 'tool.result') {
    return {
      ...ev,
      type: 'tool_result',
      id: ev.id || ev.toolCallId || ev.tool_call_id,
      name: ev.name || ev.toolName || ev.tool_name,
      args: ev.args || {},
    };
  }
  if (type === 'provider.retry') {
    return {
      ...ev,
      type: 'warn',
      message: ev.message || ev.reason || '模型服务正在自动重试',
    };
  }
  return ev;
}

export async function toChatFilePayloads(files) {
  const list = Array.from(files || []);
  const payloads = [];
  for (const file of list) {
    const type = String(file?.type || '').toLowerCase();
    const name = String(file?.name || 'attachment');
    if (file?.type === 'error' || file?.type === 'loading') continue;
    if (file?.type === 'text' && typeof file.text === 'string') {
      payloads.push({ type: 'text', name, text: file.text });
    } else if (file?.type === 'image' && file.base64) {
      payloads.push({ type: 'image', name, mime: file.mime || 'image/png', base64: stripDataUrl(file.base64) });
    } else if (type.startsWith('image/')) {
      const base64 = await fileToBase64(file);
      payloads.push({ type: 'image', name, mime: type, base64 });
    } else if (type.startsWith('text/') || TEXT_FILE_TYPES.has(type) || name.match(/\.(txt|md|csv|json|xml|yaml|yml|log|html)$/i)) {
      const text = await file.text();
      payloads.push({ type: 'text', name, text });
    }
  }
  return payloads;
}

function normalizeUsage(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const promptTokens = firstFiniteNumber(raw.promptTokens, raw.prompt_tokens, raw.input_tokens, raw.inputTokens);
  const completionTokens = firstFiniteNumber(raw.completionTokens, raw.completion_tokens, raw.output_tokens, raw.outputTokens);
  const totalTokens = firstFiniteNumber(raw.totalTokens, raw.total_tokens, raw.tokensUsed, raw.tokens_used, raw.tokens);
  const totalLatencyMs = firstFiniteNumber(raw.totalLatencyMs, raw.total_latency_ms, raw.latency_ms, raw.duration_ms);
  const reasoningTokens = firstFiniteNumber(raw.reasoningTokens, raw.reasoning_tokens);
  const cachedTokens = firstFiniteNumber(raw.cachedTokens, raw.cached_tokens);
  const cost = firstFiniteNumber(raw.cost, raw.totalCost, raw.total_cost, raw.total_cost_usd);
  const usage = {};
  if (promptTokens != null) usage.promptTokens = promptTokens;
  if (completionTokens != null) usage.completionTokens = completionTokens;
  if (totalTokens != null) usage.totalTokens = totalTokens;
  if (reasoningTokens != null) usage.reasoningTokens = reasoningTokens;
  if (cachedTokens != null) usage.cachedTokens = cachedTokens;
  if (totalLatencyMs != null) usage.totalLatencyMs = totalLatencyMs;
  if (cost != null) usage.cost = cost;
  if (raw.model) usage.model = String(raw.model);
  if (raw.provider) usage.provider = String(raw.provider);
  return Object.keys(usage).length ? usage : null;
}

function describeToolFailure(error, toolName = 'tool', result = null) {
  if (isPolicyRejected(result, error)) {
    return {
      errorCode: 'TOOL_POLICY_REJECTED',
      userMessage: '模型尝试读取未验证链接，已被安全策略拦截。',
      nextStep: '请先搜索该链接或让用户直接提供链接，再读取原文。',
    };
  }
  const text = String(error || '').toLowerCase();
  if (text.includes('timeout') || text.includes('timed out') || text.includes('超时')) {
    return {
      errorCode: 'TOOL_TIMEOUT',
      userMessage: `${toolDisplayName(toolName)}失败：搜索服务响应超时。`,
      nextStep: '请稍后重试，或换一个更具体的关键词。',
    };
  }
  if (text.includes('rate') || text.includes('limit') || text.includes('429') || text.includes('限流')) {
    return {
      errorCode: 'TOOL_RATE_LIMIT',
      userMessage: `${toolDisplayName(toolName)}失败：服务请求过快或达到限额。`,
      nextStep: '请稍后重试，或减少连续搜索次数。',
    };
  }
  if (text.includes('api key') || text.includes('unauthorized') || text.includes('401') || text.includes('403') || text.includes('密钥')) {
    return {
      errorCode: 'TOOL_AUTH_MISSING',
      userMessage: `${toolDisplayName(toolName)}失败：工具服务未授权或密钥缺失。`,
      nextStep: '请检查工具服务配置后重试。',
    };
  }
  if (text.includes('network') || text.includes('connection') || text.includes('dns') || text.includes('连接')) {
    return {
      errorCode: 'TOOL_NETWORK_ERROR',
      userMessage: `${toolDisplayName(toolName)}失败：网络连接异常。`,
      nextStep: '请检查网络或稍后重试。',
    };
  }
  return {
    errorCode: 'TOOL_PROVIDER_ERROR',
    userMessage: `${toolDisplayName(toolName)}失败：工具服务返回异常。`,
    nextStep: '可以复制错误信息交给管理员排查，或关闭联网继续对话。',
  };
}

function shouldHideWarning(message) {
  const text = String(message || '');
  return text.includes('已读取足够正文资料') && text.includes('最终答复');
}

function shouldHideToolNoise(name, error, result = null) {
  if (name !== 'wechat_search') return false;
  const text = `${error || ''} ${result?.error || ''}`;
  if (!text) return false;
  return false;
}

function isPolicyRejected(result, error = '') {
  const text = String(error || result?.error || '');
  return !!(
    result?._policy_rejected
    || result?._policy_code
    || text.includes('不在本轮搜索结果或用户提供的链接中')
    || text.includes('尚未通过搜索结果验证')
    || text.includes('先搜索确认来源')
  );
}

function isWechatSearchAntispider(error = '', result = null) {
  const text = String(error || result?.error || '');
  return (
    text.includes('搜狗微信触发反爬')
    || text.includes('验证码/IP')
    || text.includes('搜狗请求超时')
  );
}

function buildToolSoftNotice(toolName, error = '', result = null, args = {}) {
  const text = String(error || result?.error || '');
  if (isPolicyRejected(result, text)) {
    const isWechat = toolName === 'wechat_fetch' || String(args?.url || '').includes('mp.weixin.qq.com');
    return {
      status: 'notice',
      label: '来源确认中',
      userMessage: isWechat
        ? '该公众号链接还未完成来源确认，系统已自动先搜索公众号来源，再重试正文读取。'
        : '该链接还未完成来源确认，系统已自动先搜索确认来源，再重试正文读取。',
      nextStep: isWechat
        ? '如仍未命中，请补充更完整的文章标题、公众号名称或原始链接。'
        : '如仍未命中，请补充更完整的标题、域名或关键词。',
      done: 1,
      fail: 0,
    };
  }
  if (toolName === 'wechat_search' && isWechatSearchAntispider(text, result)) {
    return {
      status: 'notice',
      label: '公众号搜索受限',
      userMessage: '搜狗微信触发频控，系统会改用站内搜索或网页搜索继续确认来源。',
      nextStep: '可等待 5-10 分钟、切换网络，或补充更完整的标题与公众号名称。',
      done: 1,
      fail: 0,
    };
  }
  return null;
}

function toolDisplayName(name) {
  const n = String(name || 'tool');
  if (n === 'web_search') return '联网搜索';
  if (n === 'fetch_url') return '网页读取';
  if (n === 'wechat_search') return '微信搜索';
  if (n === 'kb_query') return '知识库检索';
  return n;
}

// =========================================================================
// narrateTool — 把 (name, status, args, result, error) 翻成中文 {title, detail}
// 直接移植自备份 Vue 项目的 ChatView.vue#narration(), 让 React 项目里
// 工具卡片在流式期间能实时显示 "联网搜索中 / 阅读网页 / 公众号搜索完成"
// 这类用户能看懂的状态文案,而不是英文工具名 + 原始参数。
//
// 输入 status 取值: 'running' | 'done' | 'failed' | 'error'。
// result.error 也视为失败(避免"状态绿色文案红色"的矛盾)。
// =========================================================================
const _ENGINE_LABELS = {
  bing: 'Bing',
  baidu: '百度',
  sogou: '搜狗',
  so360: '360',
  duckduckgo: 'DuckDuckGo',
  yandex: 'Yandex',
  searxng: 'SearxNG',
};

function _hostOf(url) {
  try { return new URL(String(url || '')).hostname.replace(/^www\./, ''); } catch { return String(url || ''); }
}

function _pptSize(size) {
  if (!size) return '';
  if (size < 1024) return `${size} B`;
  if (size < 1048576) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / 1048576).toFixed(1)} MB`;
}

export function narrateTool({ name, status, args, result, error } = {}) {
  const a = args || {};
  const r = result;
  const failed = status === 'failed' || status === 'error' || !!error || !!(r && r.error);
  const running = !failed && status === 'running';
  const errMsg = String(error || (r && r.error) || '');

  if (isPolicyRejected(r, errMsg)) {
    const host = name === 'fetch_url' ? _hostOf(a.url) : '';
    return { title: '链接需先搜索验证', detail: host ? `${host} · 请先搜索确认来源` : '请先搜索确认来源' };
  }

  if (name === 'web_search') {
    const q = a.query || '';
    if (failed) return { title: '搜索失败', detail: errMsg.slice(0, 120) || q };
    if (running) return { title: '联网搜索中', detail: q };
    const count = (r && (r.count ?? r.results?.length)) || 0;
    const engineLabel = _ENGINE_LABELS[r?.engine || ''] || '';
    return {
      title: count > 0 ? '搜索完成' : '未找到结果',
      detail: `"${q}" · 找到 ${count} 条结果${engineLabel ? ' · 来源:' + engineLabel : ''}`,
    };
  }
  if (name === 'wechat_search') {
    const q = a.query || '';
    if (failed) return { title: '公众号搜索失败', detail: errMsg.slice(0, 120) || q };
    if (running) return { title: '公众号搜索中', detail: q };
    const count = (r && (r.count ?? r.results?.length)) || 0;
    const src = String(r?.source || '');
    const srcLabel = src ? (src.startsWith('fallback_') ? '回退:' + src.slice('fallback_'.length) : src) : '';
    return {
      title: count > 0 ? '公众号搜索完成' : '未找到公众号文章',
      detail: `"${q}" · 找到 ${count} 条推文${srcLabel ? ' · ' + srcLabel : ''}`,
    };
  }
  if (name === 'fetch_url') {
    const host = _hostOf(a.url);
    if (failed) return { title: '访问失败', detail: errMsg.slice(0, 120) || host };
    if (running) return { title: '阅读网页', detail: host };
    const chars = r?.char_count || 0;
    const title = r?.title || host;
    return { title: '读取完成', detail: `${title} · ${chars.toLocaleString()} 字` };
  }
  if (name === 'wechat_fetch') {
    if (running) return { title: '读取公众号原文', detail: '解析 Sogou 跳转中...' };
    if (failed) return { title: '读取失败', detail: errMsg.slice(0, 120) };
    if (r?.antispider) return { title: '反爬拦截', detail: '微信/搜狗触发验证码' };
    const chars = r?.char_count || 0;
    const title = r?.title || '公众号文章';
    const via = r?.resolved_via_sogou ? ' · 已解析搜狗跳转' : '';
    return { title: '原文读取完成', detail: `${title} · ${chars.toLocaleString()} 字${via}` };
  }
  if (name === 'calculate') {
    const expr = a.expression || '';
    if (failed) return { title: '计算失败', detail: errMsg };
    if (running) return { title: '计算中', detail: expr };
    return { title: '计算完成', detail: `${expr} = ${r?.formatted ?? ''}` };
  }
  if (name === 'get_current_time') {
    if (running) return { title: '查询时间', detail: '' };
    if (failed) return { title: '时间查询失败', detail: '' };
    return { title: '当前时间', detail: r?.human || '' };
  }
  if (name === 'list_skills') {
    if (running) return { title: '查询技能列表', detail: '' };
    if (failed) return { title: '查询失败', detail: '' };
    return { title: '可用技能', detail: `${r?.count || 0} 个` };
  }
  if (name === 'kb_query') {
    const q = a.query || '';
    if (running) return { title: '知识库检索中', detail: q };
    if (failed) return { title: '知识库检索失败', detail: errMsg.slice(0, 120) || q };
    const count = (r && (r.count ?? r.results?.length ?? r.matches?.length)) || 0;
    return { title: count > 0 ? '知识库检索完成' : '未找到相关条目', detail: `"${q}" · 命中 ${count} 条` };
  }
  if (name === 'generate_pptx') {
    const fn = r?.filename || a.filename || 'presentation.pptx';
    if (running) return { title: '生成 PPT', detail: `正在渲染${a.filename ? ' ' + a.filename : ''}...` };
    if (failed) return { title: 'PPT 生成失败', detail: errMsg.slice(0, 200) };
    if (!r?.download_url) return { title: 'PPT 生成失败', detail: '渲染脚本未返回下载链接' };
    const sizeStr = _pptSize(r?.size);
    return { title: 'PPT 已生成', detail: `${fn} · ${r?.pages || 0} 页${sizeStr ? ' · ' + sizeStr : ''}` };
  }
  // ─── External MCP tools ───
  if (name === 'mcp_weixin_search' || name === 'mcp_weixin_search_all') {
    const q = a.query || '';
    if (running) return { title: 'MCP 搜索公众号', detail: q };
    if (failed) return { title: 'MCP 搜索失败', detail: errMsg.slice(0, 120) };
    const count = Array.isArray(r) ? r.length : (r?.results?.length ?? r?.count ?? 0);
    const pages = Array.isArray(r) ? new Set(r.map((x) => x?.page)).size : (a.max_pages || 1);
    return { title: 'MCP 搜索完成', detail: `"${q}" · ${count} 条推文${pages > 1 ? ` · ${pages} 页` : ''}` };
  }
  if (name === 'mcp_get_weixin_article_content') {
    const u = a.real_url || '';
    if (running) return { title: 'MCP 读取原文', detail: u.slice(0, 60) };
    if (failed) return { title: 'MCP 读取失败', detail: errMsg.slice(0, 120) };
    const text = typeof r === 'string' ? r : (r?.content || JSON.stringify(r || {}));
    return { title: 'MCP 原文获取', detail: `${text.length.toLocaleString()} 字` };
  }
  if (name && name.startsWith('mcp_')) {
    if (running) return { title: `MCP·${name.slice(4)}`, detail: '' };
    if (failed) return { title: 'MCP 执行失败', detail: errMsg.slice(0, 120) };
    return { title: `MCP·${name.slice(4)}`, detail: '完成' };
  }
  // 未知工具兜底
  if (running) return { title: '执行中', detail: '' };
  if (failed) return { title: '执行失败', detail: errMsg };
  return { title: '完成', detail: '' };
}

function normalizeArgs(raw) {
  if (!raw) return {};
  if (typeof raw === 'string') {
    try { return JSON.parse(raw); } catch { return { _raw: raw }; }
  }
  if (typeof raw === 'object') return raw;
  return { value: raw };
}

function addContentChunk(state, chunk) {
  if (!chunk) return;
  state.rawContent = `${state.rawContent || ''}${String(chunk)}`;
  if (looksLikeTextualToolJson(state.rawContent)) {
    const parsedTools = parseTextualToolJson(state.rawContent);
    if (parsedTools.length) {
      removePendingTools(state.tools);
      for (const tool of parsedTools) {
        const id = state.tools.some((t) => t.id === tool.id) ? `${tool.id}-${state.tools.length}` : tool.id;
        upsertTool(state.tools, { ...tool, id });
      }
      const cleaned = stripLeadingTextualToolCalls(state.rawContent);
      state.rawContent = cleaned;
      if (!cleaned) {
        state.streamingText = '';
        return;
      }
    } else {
      state.streamingText = '';
      return;
    }
  }
  const parsed = splitThinkingFromContent(state.rawContent);
  state.streamingText = parsed.content;
  state.reasoningText = joinThinking(state.explicitReasoningText, parsed.thinking);
}

function addReasoningChunk(state, chunk) {
  if (!chunk) return;
  state.explicitReasoningText = `${state.explicitReasoningText || ''}${String(chunk)}`;
  const parsed = splitThinkingFromContent(state.rawContent || state.streamingText || '');
  state.reasoningText = joinThinking(state.explicitReasoningText, parsed.thinking);
}

function splitThinkingFromContent(content) {
  const text = String(content || '');
  const thinking = [];
  const body = text.replace(/<think(?:ing)?>([\s\S]*?)(?:<\/think(?:ing)?>|$)/gi, (_, inner) => {
    if (inner && inner.trim()) thinking.push(inner.trim());
    return '';
  });
  return {
    content: body.trimStart(),
    thinking: thinking.join('\n\n---\n\n'),
  };
}

function joinThinking(...parts) {
  return parts
    .map((part) => String(part || '').trim())
    .filter(Boolean)
    .join('\n\n---\n\n');
}

function summarizeArgs(args) {
  if (!args || typeof args !== 'object') return '';
  return String(args.query || args.url || args.name || args._raw || Object.values(args).find(Boolean) || '').slice(0, 120);
}

function extractResultItems(result) {
  if (!result) return [];
  const list = Array.isArray(result)
    ? result
    : Array.isArray(result.results)
      ? result.results
      : Array.isArray(result.items)
        ? result.items
        : Array.isArray(result.matches)
          ? result.matches
          : [];
  return list.slice(0, 8).map((item) => ({
    title: String(item?.title || item?.name || item?.url || '结果'),
    url: String(item?.url || ''),
    snippet: String(item?.snippet || item?.summary || item?.content || '').slice(0, 240),
  }));
}

function buildToolResultFallback(tools) {
  const searchable = (tools || []).filter((tool) => Array.isArray(tool.results) && tool.results.length);
  if (!searchable.length) return '';
  const lines = ['已完成工具调用，但模型没有生成最终总结。以下是工具返回的关键信息：', ''];
  for (const tool of searchable.slice(0, 4)) {
    if (tool.detail) lines.push(`### ${tool.label || tool.kind}：${tool.detail}`);
    else lines.push(`### ${tool.label || tool.kind || 'tool'}`);
    for (const item of tool.results.slice(0, 5)) {
      const title = item.title || item.url || '结果';
      const url = item.url || '';
      lines.push(url ? `- [${title}](${url})` : `- ${title}`);
      if (item.snippet) lines.push(`  ${item.snippet}`);
    }
    lines.push('');
  }
  return lines.join('\n').trim();
}

function looksLikeTextualToolJson(text) {
  const trimmed = String(text || '').trimStart();
  return trimmed.startsWith('{') && trimmed.includes('"tool_calls"');
}

function stripLeadingTextualToolCalls(text) {
  const raw = String(text || '');
  if (!raw.slice(0, 200).includes('"tool_calls"')) return raw;
  const bodyMarker = '(?:根据|以下|综上|截至|从|基于|据|目前|最新|下面|这里)';
  try {
    const decoder = JSON.parse(raw.trimStart());
    if (Array.isArray(decoder?.tool_calls)) return '';
  } catch {
  }
  const boundary = raw.match(new RegExp('}\\s*]\\s*}\\s*(?=' + bodyMarker + ')'));
  if (!boundary || boundary.index == null) {
    return raw.trimStart().startsWith('{') && raw.includes('"tool_calls"') ? '' : raw;
  }
  const prefix = raw.slice(0, boundary.index + boundary[0].length);
  if (!prefix.includes('"tool_calls"') || !prefix.includes('"function"')) return raw;
  return raw.slice(boundary.index + boundary[0].length).trimStart();
}

function cleanVisibleAssistantContent(text) {
  return String(text || '')
    .replace(/[，,]\s*(?:置信|confidence)\s*=\s*(?:high|medium|low|高|中|低)(?=[）\)\],，,。;\s])/gi, '')
    .replace(/（\s*(?:置信|confidence)\s*=\s*(?:high|medium|low|高|中|低)\s*）/gi, '')
    .replace(/\(\s*(?:置信|confidence)\s*=\s*(?:high|medium|low|高|中|低)\s*\)/gi, '');
}

function parseTextualToolJson(text) {
  const trimmed = String(text || '').trim();
  try {
    const payload = JSON.parse(trimmed);
    if (!Array.isArray(payload?.tool_calls)) return [];
    return payload.tool_calls
      .map((call, index) => {
        const fn = call?.function || {};
        const name = fn.name || call?.name || call?.tool || 'tool';
        const args = normalizeArgs(fn.arguments ?? call?.arguments ?? call?.args);
        const narration = narrateTool({ name, status: 'running', args });
        return {
          id: String(call?.id || `textual-tool-${index}`),
          kind: name,
          label: narration.title || name,
          status: 'running',
          detail: narration.detail || summarizeArgs(args),
          total: 1,
          done: 0,
          fail: 0,
        };
      })
      .filter((tool) => tool.kind && tool.kind !== 'tool');
  } catch {
    return parseMalformedTextualToolJson(trimmed);
  }
}

function parseMalformedTextualToolJson(text) {
  if (!looksLikeTextualToolJson(text)) return [];
  const tools = [];
  const callPattern = /"name"\s*:\s*"([^"]+)"[\s\S]*?"(query|url)"\s*:\s*"([^"]+)"/g;
  let match;
  while ((match = callPattern.exec(String(text || ''))) !== null) {
    const name = match[1] || 'tool';
    const argKey = match[2] || 'query';
    const argValue = match[3] || '';
    if (!name || name === 'tool' || !argValue) continue;
    const args = { [argKey]: argValue };
    const narration = narrateTool({ name, status: 'running', args });
    tools.push({
      id: `textual-tool-${tools.length}`,
      kind: name,
      label: narration.title || name,
      status: 'running',
      detail: narration.detail || argValue,
      total: 1,
      done: 0,
      fail: 0,
    });
  }
  return tools;
}

function upsertTool(tools, tool) {
  const idx = tools.findIndex((t) => t.id === tool.id);
  if (idx >= 0) {
    tools[idx] = { ...tools[idx], ...tool };
  } else {
    tools.push(tool);
  }
}

function removeToolById(tools, id) {
  const idx = tools.findIndex((t) => t.id === id);
  if (idx >= 0) tools.splice(idx, 1);
}

function removePendingTools(tools) {
  for (let i = tools.length - 1; i >= 0; i -= 1) {
    if (tools[i]?.pending) tools.splice(i, 1);
  }
}

function normalizeStringList(value) {
  const list = Array.isArray(value) ? value : value ? [value] : [];
  return list.map((item) => String(item || '').trim()).filter(Boolean);
}

function firstFiniteNumber(...values) {
  for (const value of values) {
    const n = Number(value);
    if (Number.isFinite(n)) return n;
  }
  return null;
}

function stripDataUrl(value) {
  const text = String(value || '');
  const idx = text.indexOf(',');
  return idx >= 0 ? text.slice(idx + 1) : text;
}

async function fileToBase64(file) {
  const buffer = await file.arrayBuffer();
  if (typeof Buffer !== 'undefined') {
    return Buffer.from(buffer).toString('base64');
  }
  let binary = '';
  const bytes = new Uint8Array(buffer);
  for (const byte of bytes) binary += String.fromCharCode(byte);
  return btoa(binary);
}
