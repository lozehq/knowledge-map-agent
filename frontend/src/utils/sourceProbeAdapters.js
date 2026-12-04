export function parseModelList(value) {
  return String(value || '')
    .split(/[\n,]/)
    .map((x) => x.trim())
    .filter(Boolean);
}

export function buildSourceProbePayload(form) {
  const models = parseModelList(form?.models);
  return {
    baseUrl: String(form?.baseUrl || '').trim().replace(/\/+$/, ''),
    apiKey: String(form?.apiKey || '').trim(),
    ...(models.length ? { models } : {}),
    maxModels: clampInt(form?.maxModels, 1, 30, 8),
    maxConcurrency: clampInt(form?.maxConcurrency, 1, 8, 3),
    chatTimeoutSec: clampFloat(form?.chatTimeoutSec, 5, 120, 30),
    toolTimeoutSec: clampFloat(form?.toolTimeoutSec, 10, 180, 60),
    skipToolIfChatFails: form?.skipToolIfChatFails !== false,
  };
}

export function formatRecommendedEnv({ name, baseUrl, report }) {
  const models = Array.isArray(report?.summary?.recommended_models)
    ? report.summary.recommended_models
    : [];
  return [
    `API_SOURCE_N_NAME=${String(name || 'new-source').trim() || 'new-source'}`,
    `API_SOURCE_N_URL=${String(baseUrl || '').trim().replace(/\/+$/, '')}`,
    'API_SOURCE_N_KEY=<paste-secret-in-backend-env>',
    `API_SOURCE_N_MODELS=${models.join(',')}`,
  ].join('\n');
}

export function summarizeProbeReport(report) {
  const summary = report?.summary || {};
  const rows = Array.isArray(report?.results) ? report.results : [];
  return {
    listModelsOk: !!report?.list_models_ok,
    listModelsError: String(report?.list_models_error || '').slice(0, 300),
    modelsListed: Number.isFinite(Number(report?.models_listed)) ? Number(report.models_listed) : 0,
    modelsTested: Number.isFinite(Number(report?.models_tested)) ? Number(report.models_tested) : rows.length,
    chatOkCount: Number.isFinite(Number(summary.chat_ok_count)) ? Number(summary.chat_ok_count) : 0,
    toolCallsOkCount: Number.isFinite(Number(summary.tool_calls_ok_count)) ? Number(summary.tool_calls_ok_count) : 0,
    recommendedModels: Array.isArray(summary.recommended_models) ? summary.recommended_models.map(String) : [],
    envSuggestion: String(report?.env_suggestion || ''),
    rows: rows.map((row) => ({
      model: String(row?.model || ''),
      chatOk: !!row?.chat_ok,
      chatLatencyMs: row?.chat_latency_ms ?? null,
      chatError: String(row?.chat_error || '').slice(0, 240),
      chatContentPreview: String(row?.chat_content_preview || '').slice(0, 160),
      toolCallsOk: !!row?.tool_calls_ok,
      toolLatencyMs: row?.tool_latency_ms ?? null,
      toolCallsSeen: Number.isFinite(Number(row?.tool_calls_seen)) ? Number(row.tool_calls_seen) : 0,
      toolFinishReason: String(row?.tool_finish_reason || ''),
      toolError: String(row?.tool_error || '').slice(0, 240),
    })),
  };
}

function clampInt(value, min, max, fallback) {
  const n = Number.parseInt(value, 10);
  if (!Number.isFinite(n)) return fallback;
  return Math.min(max, Math.max(min, n));
}

function clampFloat(value, min, max, fallback) {
  const n = Number.parseFloat(value);
  if (!Number.isFinite(n)) return fallback;
  return Math.min(max, Math.max(min, n));
}
