const RUNNING_STATUSES = new Set([
  'queued',
  'running',
  'trialing',
  'retrying',
  'processing',
  'generating',
  'provider_timeout',
]);

export function normalizeRuntimeStatus(status) {
  const raw = String(status || '').toLowerCase();
  if (raw === 'done' || raw === 'completed' || raw === 'success') return 'done';
  if (raw === 'failed' || raw === 'error' || raw === 'cancelled' || raw === 'canceled') return 'failed';
  if (raw === 'queued' || raw === 'pending') return 'queued';
  if (RUNNING_STATUSES.has(raw)) return raw === 'queued' ? 'queued' : 'running';
  return raw ? 'running' : 'queued';
}

export function summarizeRuntimeEvents(events = []) {
  const list = Array.isArray(events) ? events : [];
  return list.reduce((acc, ev) => {
    const type = String(ev?.type || '');
    if (type === 'tool_call') acc.toolCalls += 1;
    if (type === 'tool_result') acc.toolResults += 1;
    if (type === 'warn' || type === 'warning') acc.warnings += 1;
    if (type === 'error' || type === 'failed') acc.errors += 1;
    if (type === 'provider_retry') acc.providerRetries += 1;
    return acc;
  }, { toolCalls: 0, toolResults: 0, warnings: 0, errors: 0, providerRetries: 0 });
}

export function toRuntimeStats({ streamText = '', thinkText = '', toolSummary = {}, traceSummary = {} } = {}) {
  const stream = String(streamText || '');
  const think = String(thinkText || '');
  return [
    { label: '输出', value: stream ? `${stream.length} 字` : '等待中', icon: 'terminal' },
    { label: '思考', value: think ? `${think.length} 字` : '未返回', icon: 'brain' },
    { label: '工具', value: toolSummary?.count ? `${toolSummary.calls || 0}/${toolSummary.results || 0}` : '待触发', icon: 'wrench' },
    { label: '追踪', value: traceSummary?.total ? `${traceSummary.count || 0}/${traceSummary.total}` : '同步中', icon: 'activity' },
  ];
}
