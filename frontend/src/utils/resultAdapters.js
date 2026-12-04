export function summarizeEvidence(data, limit = 20) {
  const rows = Array.isArray(data?.evidence) ? data.evidence : [];
  const byTool = {};
  const items = rows.slice(0, limit).map((row) => {
    const toolName = String(row?.toolName || row?.tool_name || 'unknown');
    byTool[toolName] = (byTool[toolName] || 0) + 1;
    return {
      id: row?.id,
      toolName,
      title: String(row?.title || row?.url || `证据 #${row?.id || ''}`).trim(),
      url: String(row?.url || ''),
      snippet: String(row?.snippet || row?.fullText || '').slice(0, 220),
    };
  });
  for (const row of rows.slice(limit)) {
    const toolName = String(row?.toolName || row?.tool_name || 'unknown');
    byTool[toolName] = (byTool[toolName] || 0) + 1;
  }
  return { count: rows.length, byTool, items };
}

export function normalizeJobStatus(status) {
  const raw = String(status || 'queued').toLowerCase();
  if (['queued', 'running', 'done', 'degraded_done', 'failed'].includes(raw)) return raw;
  if (/fail|error|cancel/.test(raw)) return 'failed';
  if (/degrad/.test(raw)) return 'degraded_done';
  if (/done|success|complete/.test(raw)) return 'done';
  return 'running';
}

export function summarizeToolEvents(events, limit = 20) {
  const rows = Array.isArray(events)
    ? events.map(normalizeResultStreamEvent).filter((ev) => ev?.type === 'tool_call' || ev?.type === 'tool_result')
    : [];
  const items = rows.slice(-limit).map((ev, index) => {
    const type = String(ev?.type || '');
    const name = String(ev?.name || ev?.tool || ev?.toolName || type || 'tool');
    const argsPreview = previewValue(ev?.args);
    const detail = String(ev?.summary || ev?.message || ev?.error || argsPreview || '').slice(0, 240);
    return {
      id: String(ev?.id || ev?.toolCallId || `${type}-${index}`),
      type,
      name,
      agentId: String(ev?.agentId || ''),
      ok: ev?.ok !== false && !ev?.error,
      status: type === 'tool_call' ? 'started' : (ev?.ok === false || ev?.error ? 'error' : 'ok'),
      detail,
      argsPreview,
    };
  });
  return {
    count: rows.length,
    calls: rows.filter((ev) => ev?.type === 'tool_call').length,
    results: rows.filter((ev) => ev?.type === 'tool_result').length,
    failed: rows.filter((ev) => ev?.type === 'tool_result' && (ev?.ok === false || ev?.error)).length,
    items,
  };
}

export function normalizeResultStreamEvent(ev = {}) {
  if (!ev || typeof ev !== 'object') return {};
  const type = String(ev.type || '');
  if (type === 'content.delta') return { ...ev, type: 'content', chunk: ev.delta ?? ev.chunk ?? ev.text ?? '' };
  if (type === 'reasoning.delta') return { ...ev, type: 'think', chunk: ev.delta ?? ev.chunk ?? ev.text ?? '' };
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
    };
  }
  if (type === 'provider.retry') return { ...ev, type: 'provider_retry' };
  return ev;
}

export function summarizeTraceEvents(data, limit = 80) {
  const rows = Array.isArray(data?.items) ? data.items : [];
  const items = rows.slice(-limit).map((ev) => ({
    id: ev?.id,
    phase: String(ev?.phase || ''),
    agentId: String(ev?.agentId || ''),
    spanType: String(ev?.spanType || ''),
    name: String(ev?.name || ev?.toolName || ev?.spanType || 'event'),
    status: String(ev?.status || ''),
    roundIndex: ev?.roundIndex,
    toolCallId: String(ev?.toolCallId || ''),
    toolName: String(ev?.toolName || ''),
    latencyMs: Number.isFinite(Number(ev?.latencyMs)) ? Number(ev.latencyMs) : null,
    sourceIdx: Number.isFinite(Number(ev?.sourceIdx)) ? Number(ev.sourceIdx) : null,
    errorCode: String(ev?.errorCode || ''),
    message: String(ev?.message || '').slice(0, 500),
    metaPreview: previewValue(ev?.meta, 600),
    createdAt: String(ev?.createdAt || ''),
  }));
  return {
    count: rows.length,
    total: Number.isFinite(Number(data?.total)) ? Number(data.total) : rows.length,
    filtered: Number.isFinite(Number(data?.filtered)) ? Number(data.filtered) : rows.length,
    hasMore: !!data?.hasMore,
    items,
  };
}

export function summarizeCheckpoints(data, limit = 20) {
  const rows = Array.isArray(data?.items) ? data.items : [];
  return {
    count: Number.isFinite(Number(data?.count)) ? Number(data.count) : rows.length,
    items: rows.slice(0, limit).map((cp) => ({
      id: cp?.id,
      phase: String(cp?.phase || ''),
      agentId: String(cp?.agentId || ''),
      roundIndex: cp?.roundIndex,
      model: String(cp?.model || ''),
      sourceIdx: Number.isFinite(Number(cp?.sourceIdx)) ? Number(cp.sourceIdx) : null,
      inputHash: String(cp?.inputHash || ''),
      messagesLength: Number.isFinite(Number(cp?.messagesLength)) ? Number(cp.messagesLength) : 0,
      partialOutputLength: Number.isFinite(Number(cp?.partialOutputLength)) ? Number(cp.partialOutputLength) : 0,
      evidenceIdsLength: Number.isFinite(Number(cp?.evidenceIdsLength)) ? Number(cp.evidenceIdsLength) : 0,
      updatedAt: String(cp?.updatedAt || ''),
    })),
  };
}

export function formatVisibleRuntimeStream(text) {
  return stripInlineThinkBlocks(String(text || ''))
    .replace(/<\/think>/gi, '')
    .replace(/\s*\{"agent":"[^"]+","dimension":"[^"]+","calls":\d+,"complete":(?:true|false)\}\s*/g, '')
    .split(/\r?\n/)
    .filter((line) => {
      const trimmed = line.trim();
      if (!trimmed) return true;
      if (trimmed.startsWith('[step]')) return false;
      if (/["{[]?\s*tool_calls["\]]?|"\s*function\s*"|"\s*arguments\s*"/i.test(trimmed)) return false;
      if (/arguments|\\?"query\\?"|company_name/i.test(trimmed)) return false;
      if (/^[:\s,{}[\]"\\]*(?:web_search|wechat_search|fetch_url|wechat_fetch|aiqicha_lookup|enscan_lookup|xiaolanben_lookup)\b/i.test(trimmed)) return false;
      if (/^[:\s,{}[\]"\\]*(?:name|query|company_name)\b/i.test(trimmed)) return false;
      return true;
    })
    .join('\n')
    .replace(/^\s+/, '');
}

export function extractInlineThinkText(text) {
  const source = String(text || '');
  const out = [];
  const re = /<think>([\s\S]*?)(?:<\/think>|$)/gi;
  for (const match of source.matchAll(re)) {
    if (match[1]) out.push(match[1]);
  }
  return out.join('');
}

export function resolveDisplayedThinkText({ liveThink = '', snapshotThink = '', liveStream = '', snapshotStream = '' } = {}) {
  return liveThink || snapshotThink || extractInlineThinkText([liveStream, snapshotStream].filter(Boolean).join(''));
}

export function getRuntimeStreamEmptyMessage({ displayedStream = '', displayedThink = '' } = {}) {
  if (!displayedStream && displayedThink) {
    return '模型正在通过思考通道实时输出，正文流尚未开始；请查看左侧“思考过程”。';
  }
  return '';
}

export function parseGenerationProgress(progressText = '', status = '') {
  const text = String(progressText || '').trim();
  const normalizedStatus = normalizeJobStatus(status);
  if (normalizedStatus === 'done' || normalizedStatus === 'degraded_done') {
    return { percent: 100, label: text || (normalizedStatus === 'degraded_done' ? '降级完成' : '已完成'), current: 1, total: 1, known: true };
  }
  const ratio = text.match(/(?:Agent|Phase)\s*(\d+)\s*\/\s*(\d+)/i) || text.match(/(\d+)\s*\/\s*(\d+)/);
  if (ratio) {
    const current = Math.max(0, Number(ratio[1]) || 0);
    const total = Math.max(1, Number(ratio[2]) || 1);
    return {
      percent: Math.max(0, Math.min(100, Math.round((current / total) * 100))),
      label: text,
      current,
      total,
      known: true,
    };
  }
  if (normalizedStatus === 'queued') {
    return { percent: 0, label: text || '排队中', current: 0, total: 1, known: true };
  }
  if (normalizedStatus === 'failed') {
    return { percent: 100, label: text || '已停止', current: 1, total: 1, known: true };
  }
  return { percent: 0, label: text || '正在生成', current: 0, total: 0, known: false };
}

export function sanitizeResultHtmlForFrame(html = '') {
  const origin = typeof window !== 'undefined' && window.location?.origin
    ? window.location.origin
    : '';
  const fontBase = origin ? `${origin}/static/fonts` : '/static/fonts';
  // 自托管 vendor 库 (d3 / html2canvas / jspdf) — 跟字体同样思路, 替换占位符.
  // 之前模板用 d3js.org / cdnjs.cloudflare.com, 国内不稳定 → 三张 d3 图全空白.
  const vendorBase = origin ? `${origin}/static/vendor` : '/static/vendor';
  return String(html || '')
    .replace(/<script\b[^>]*src=["'][^"']*(?:\/@vite\/client|\/@react-refresh|\/src\/main\.jsx)[^"']*["'][^>]*>\s*<\/script>/gi, '')
    // 仍剥离 LLM 可能注入的 CDN 脚本 (安全网); 模板自己已经不用 CDN, 不冲突.
    .replace(/<script\b[^>]*src=["']https?:\/\/(?:unpkg\.com|d3js\.org|cdnjs\.cloudflare\.com)[^"']*["'][^>]*>\s*<\/script>/gi, '')
    .replace(/<link\b[^>]*href=["']https?:\/\/fonts\.(?:googleapis|gstatic)\.com[^"']*["'][^>]*>/gi, '')
    .replace(/<link\b[^>]*href=["']https?:\/\/[^"']+\.(?:woff2?|ttf|otf)(?:\?[^"']*)?["'][^>]*>/gi, '')
    .replace(/@import\s+url\(["']?https?:\/\/fonts\.googleapis\.com[^"')]*["']?\)\s*;?/gi, '')
    .replace(/@font-face\s*\{[^{}]*https?:\/\/fonts\.gstatic\.com[^{}]*\}/gi, '')
    .replace(/__FONT_BASE__/g, fontBase)
    .replace(/__VENDOR_BASE__/g, vendorBase);
}

function stripInlineThinkBlocks(text) {
  return String(text || '').replace(/<think>[\s\S]*?(?:<\/think>|$)/gi, '');
}

export function extractRuntimeControlEvents(text) {
  const events = [];
  const source = String(text || '');
  const agentRe = /\{"agent":"[^"]+","dimension":"[^"]+","calls":\d+,"complete":(?:true|false)\}/g;
  for (const match of source.matchAll(agentRe)) {
    events.push({ type: 'content', chunk: match[0] });
  }
  for (const line of source.split(/\r?\n/)) {
    const trimmed = line.trim();
    if (trimmed.startsWith('[step]')) events.push({ type: 'content', chunk: trimmed });
  }
  return events;
}

export function buildTraceViewModel({
  jobId,
  traceSummary = {},
  checkpointSummary = {},
  evidenceSummary = {},
  toolSummary = {},
  liveEvents = [],
  thinkText = '',
} = {}) {
  const persistedRows = (Array.isArray(traceSummary.items) ? traceSummary.items : []).map((ev) => {
    const agent = normalizeTraceAgent(ev.agentId, ev.toolName || ev.name, ev.spanType);
    return {
      id: ev.id,
      t: formatTraceTime(ev.createdAt),
      agent,
      phase: String(ev.phase || 'phase'),
      span: String(ev.spanType || ev.toolName || 'event'),
      status: normalizeTraceStatus(ev.status || ev.errorCode),
      toolName: String(ev.toolName || ev.name || ''),
      msg: String(ev.errorCode || ev.message || ev.name || '').slice(0, 240),
    };
  });
  const traceRows = mergeTraceRows(persistedRows, buildLiveTraceRows(liveEvents));

  const agentCounts = new Map(DEFAULT_TRACE_AGENTS.map((agent) => [agent.id, { ...agent, ok: 0, retry: 0, error: 0 }]));
  for (const row of traceRows) {
    const current = agentCounts.get(row.agent) || {
      id: row.agent,
      label: row.agent,
      color: 'var(--text-tertiary)',
      ok: 0,
      retry: 0,
      error: 0,
    };
    current[row.status] += 1;
    agentCounts.set(row.agent, current);
  }

  const liveTools = buildLiveTools(toolSummary.items, persistedRows);

  const runtimeStats = { trace: traceRows.length, ok: 0, retry: 0, error: 0, agentCount: 0 };
  const agentSeen = new Set();
  for (const row of traceRows) {
    if (row.status === 'error') runtimeStats.error += 1;
    else if (row.status === 'retry') runtimeStats.retry += 1;
    else runtimeStats.ok += 1;
    if (row.agent) agentSeen.add(row.agent);
  }
  runtimeStats.agentCount = agentSeen.size;

  const agentRowMap = new Map();
  for (const row of traceRows) {
    const key = row.agent || 'main';
    const prev = agentRowMap.get(key) || { id: key, total: 0, ok: 0, retry: 0, error: 0, last: '' };
    prev.total += 1;
    if (row.status === 'error') prev.error += 1;
    else if (row.status === 'retry') prev.retry += 1;
    else prev.ok += 1;
    prev.last = row.toolName || row.span || row.phase || prev.last;
    agentRowMap.set(key, prev);
  }
  const agentRows = Array.from(agentRowMap.values()).sort((a, b) => b.total - a.total).slice(0, 8);

  return {
    jobLabel: `job-${jobId ?? ''}`,
    agents: Array.from(agentCounts.values()),
    agentRows,
    runtimeStats,
    evidenceCount: Number(evidenceSummary.count) || (Array.isArray(evidenceSummary.items) ? evidenceSummary.items.length : 0),
    traceRows,
    checkpoints: (Array.isArray(checkpointSummary.items) ? checkpointSummary.items : []).map((cp, index) => ({
      id: cp.id || `checkpoint-${index}`,
      name: String(cp.phase || cp.agentId || 'checkpoint'),
      time: formatTraceTime(cp.updatedAt),
      tokens: Number(cp.partialOutputLength || 0) + Number(cp.messagesLength || 0),
      files: Number(cp.evidenceIdsLength || 0),
    })),
    evidence: (Array.isArray(evidenceSummary.items) ? evidenceSummary.items : []).map((item, index) => ({
      id: item.id || `evidence-${index}`,
      src: item.toolName === 'kb_query' || String(item.url || '').startsWith('kb://') ? 'kb' : 'web',
      title: item.title,
      url: item.url,
      cited: 1,
    })),
    liveTools,
    thinking: {
      agent: traceRows.find((row) => row.span === 'thinking')?.agent || 'planner',
      time: traceRows.find((row) => row.span === 'thinking')?.t || '—',
      text: String(thinkText || ''),
    },
  };
}

export function buildHtmlDownload({ jobId, title, html }) {
  const safeTitle = escapeHtml(String(title || `job-${jobId || 'result'}`));
  return {
    filename: `job-${jobId || 'result'}-result.html`,
    mime: 'text/html;charset=utf-8',
    content: `<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${safeTitle}</title></head><body>${html || ''}</body></html>`,
  };
}

export function downloadTextFile(payload) {
  const blob = new Blob([payload.content], { type: payload.mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = payload.filename;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

function escapeHtml(value) {
  return value.replace(/[&<>"]/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[ch]));
}

const DEFAULT_TRACE_AGENTS = [
  { id: 'planner', label: '规划', color: 'var(--accent)' },
  { id: 'searcher', label: '检索', color: 'var(--state-info)' },
  { id: 'reader', label: '阅读', color: '#10b981' },
  { id: 'analyst', label: '分析', color: '#f59e0b' },
  { id: 'writer', label: '写作', color: '#ec4899' },
  { id: 'proxy', label: 'Proxy', color: '#8b5cf6' },
];

function normalizeTraceStatus(status) {
  const raw = String(status || '').toLowerCase();
  if (/retry|timeout|rate|overload/.test(raw)) return 'retry';
  if (/fail|error|cancel|invalid/.test(raw)) return 'error';
  return 'ok';
}

function normalizeTraceAgent(agentId, toolName = '', spanType = '') {
  const raw = String(agentId || '').trim();
  if (raw && raw !== 'main') return raw;
  const tool = String(toolName || '').toLowerCase();
  const span = String(spanType || '').toLowerCase();
  if (/search/.test(tool)) return 'searcher';
  if (/fetch|read|url/.test(tool)) return 'reader';
  if (/provider|retry/.test(span)) return 'proxy';
  if (/thinking|plan/.test(span)) return 'planner';
  if (/stream|content|write/.test(span)) return 'writer';
  return raw || 'main';
}

function buildLiveTraceRows(events = []) {
  return (Array.isArray(events) ? events : [])
    .map(normalizeResultStreamEvent)
    .filter((ev) => ['content', 'stream', 'think', 'step', 'progress', 'tool_call', 'tool_result', 'provider_retry'].includes(ev?.type))
    .map((ev, index) => {
      const type = String(ev.type || 'event');
      const name = String(ev.name || ev.tool || ev.toolName || type);
      const controlRow = parseContentControlTraceRow(ev, index);
      if (controlRow) return controlRow;
      if (type === 'provider_retry') {
        return {
          id: `live-provider-${index}`,
          t: formatTraceTime(ev.receivedAt),
          agent: 'proxy',
          phase: 'provider',
          span: 'retry',
          status: 'retry',
          msg: String(ev.reason || ev.message || `source ${ev.fromSourceIdx ?? '-'} → ${ev.toSourceIdx ?? '-'}`).slice(0, 240),
        };
      }
      if (type === 'tool_call' || type === 'tool_result') {
        return {
          id: `live-${ev.id || ev.toolCallId || index}`,
          t: formatTraceTime(ev.receivedAt),
          agent: normalizeTraceAgent(ev.agentId, name, type),
          phase: 'tool_loop',
          span: type,
          status: type === 'tool_call' ? 'ok' : normalizeTraceStatus(ev.ok === false || ev.error ? 'error' : 'ok'),
          toolName: name,
          msg: String(ev.summary || ev.message || ev.error || name).slice(0, 240),
        };
      }
      return {
        id: `live-${type}-${index}`,
        t: formatTraceTime(ev.receivedAt),
        agent: type === 'think' ? 'planner' : type === 'step' || type === 'progress' ? 'analyst' : 'writer',
        phase: type === 'think' ? 'thinking' : type === 'step' || type === 'progress' ? 'progress' : 'draft',
        span: type === 'content' ? 'streaming' : type,
        status: 'ok',
        msg: String(ev.text || ev.chunk || type).slice(0, 240),
      };
    });
}

function parseContentControlTraceRow(ev, index) {
  if (ev?.type !== 'content' && ev?.type !== 'stream') return null;
  const chunk = String(ev.chunk || '');
  const agentMatch = chunk.match(/\{"agent":"([^"]+)","dimension":"([^"]+)","calls":(\d+),"complete":(true|false)\}/);
  if (agentMatch) {
    return {
      id: `live-agent-${index}`,
      t: formatTraceTime(ev.receivedAt),
      agent: agentMatch[1],
      phase: 'orchestrator',
      span: 'agent_complete',
      status: agentMatch[4] === 'true' ? 'ok' : 'error',
      msg: `${agentMatch[2]} · ${agentMatch[3]} calls`,
    };
  }
  const stepLine = chunk.split(/\r?\n/).map((line) => line.trim()).find((line) => line.startsWith('[step]'));
  if (!stepLine) return null;
  const msg = stepLine.replace(/^\[step\]\s*/, '');
  return {
    id: `live-step-${index}`,
    t: formatTraceTime(ev.receivedAt),
    agent: /子 agent 失败|provider_timeout|失败/.test(msg) ? 'orchestrator_lead' : 'analyst',
    phase: 'orchestrator',
    span: 'step',
    status: /⚠️|失败|provider_timeout|error|timeout/i.test(msg) ? 'error' : 'ok',
    msg: msg.slice(0, 240),
  };
}

function mergeTraceRows(persistedRows, liveRows) {
  const seen = new Set();
  const rows = [];
  for (const row of [...(persistedRows || []), ...(liveRows || [])]) {
    const key = `${row.phase}|${row.agent}|${row.span}|${row.status}|${row.msg}`;
    if (seen.has(key)) continue;
    seen.add(key);
    rows.push(row);
  }
  return rows;
}

function formatTraceTime(value) {
  const text = String(value || '');
  const match = text.match(/T(\d{2}:\d{2}:\d{2})/);
  if (match) return match[1];
  const compact = text.match(/\b(\d{2}:\d{2}(?::\d{2})?)\b/);
  return compact ? compact[1] : '—';
}

function buildLiveTools(items = [], traceRows = []) {
  const groups = new Map();
  const seen = new Set();
  for (const item of Array.isArray(items) ? items : []) {
    const kind = String(item.name || 'tool');
    const key = toolEventKey(kind, item.type, item.status, item.detail);
    if (seen.has(key)) continue;
    seen.add(key);
    const group = groups.get(kind) || { kind, count: 0, last: '—', ok: 0, err: 0 };
    if (item.type === 'tool_call') {
      group.count += 1;
    } else if (item.status === 'error' || item.ok === false) {
      group.err += 1;
      if (group.count === 0) group.count += 1;
    } else if (item.type === 'tool_result') {
      group.ok += 1;
      if (group.count === 0) group.count += 1;
    }
    groups.set(kind, group);
  }
  for (const row of Array.isArray(traceRows) ? traceRows : []) {
    if (row.span !== 'tool_call' && row.span !== 'tool_result') continue;
    const kind = row.toolName || row.msg.split(' · ')[0] || row.phase || 'tool';
    const key = toolEventKey(kind, row.span, row.status, row.span === 'tool_call' ? '' : row.msg);
    if (seen.has(key)) continue;
    seen.add(key);
    const group = groups.get(kind) || { kind, count: 0, last: row.t || '—', ok: 0, err: 0 };
    group.last = row.t || group.last;
    if (row.span === 'tool_call') {
      group.count += 1;
    } else if (row.status === 'error') {
      group.err += 1;
      if (group.count === 0) group.count += 1;
    } else {
      group.ok += 1;
      if (group.count === 0) group.count += 1;
    }
    groups.set(kind, group);
  }
  return Array.from(groups.values());
}

function toolEventKey(kind, type, status, detail = '') {
  const action = type === 'tool_call' ? 'call' : status === 'error' ? 'error' : 'result';
  return `${kind}|${action}|${action === 'call' ? '' : String(detail || '').slice(0, 120)}`;
}

function previewValue(value, maxLength = 240) {
  const sanitized = sanitizeValue(value);
  if (sanitized == null || sanitized === '') return '';
  const text = typeof sanitized === 'string' ? sanitized : JSON.stringify(sanitized);
  return text.length > maxLength ? `${text.slice(0, maxLength)}…` : text;
}

function sanitizeValue(value, depth = 0) {
  if (value == null) return '';
  if (typeof value === 'string') return value.slice(0, 500);
  if (typeof value === 'number' || typeof value === 'boolean') return value;
  if (depth >= 3) return '[Object]';
  if (Array.isArray(value)) return value.slice(0, 8).map((item) => sanitizeValue(item, depth + 1));
  if (typeof value === 'object') {
    const out = {};
    for (const [key, nested] of Object.entries(value).slice(0, 20)) {
      out[key] = /key|token|secret|password|authorization|cookie/i.test(key)
        ? '[REDACTED]'
        : sanitizeValue(nested, depth + 1);
    }
    return out;
  }
  return String(value).slice(0, 500);
}
