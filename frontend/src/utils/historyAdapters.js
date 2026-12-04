import { normalizeRuntimeStatus } from './runtimeAdapters.js';

export function normalizeHistoryStatus(status) {
  const raw = String(status || '').trim().toLowerCase();
  if (!raw) return normalizeRuntimeStatus(raw);
  if (/^(done|completed|success)$/.test(raw) || /已完成|成功|完成/.test(raw)) return 'done';
  if (/^(failed|error|cancelled|canceled)$/.test(raw) || /失败|错误|已取消|取消/.test(raw)) return 'failed';
  return normalizeRuntimeStatus(raw);
}

export function adaptGenerationRecord(item = {}) {
  const rawStatus = String(item.status || 'done');
  const progressText = item.progress || '';
  const rawNormalized = normalizeHistoryStatus(rawStatus);
  const progressNormalized = normalizeHistoryStatus(progressText);
  const status = rawNormalized === 'running' && (progressNormalized === 'done' || progressNormalized === 'failed')
    ? progressNormalized
    : rawNormalized;
  const progressBar = status === 'running' ? 50 : status === 'queued' ? 8 : status === 'done' ? 100 : 0;
  return {
    id: 'job-' + item.id,
    input: item.input || '',
    template: item.type || item.tplType || item.template || 'report',
    model: item.model || item.modelUsed || item.model_used || '',
    time: formatHistoryTime(item.time || item.createdAt || item.created_at || item.updatedAt || item.updated_at),
    status,
    rawStatus,
    progress: progressBar,
    step: progressText,
    error: item.errorMsg || item.error_msg || item.error || '',
    shareToken: item.shareToken || item.share_token || '',
    sourceIdx: Number.isFinite(Number(item.sourceIdx ?? item.source_idx)) ? Number(item.sourceIdx ?? item.source_idx) : 0,
    enableTools: item.enableTools ?? item.enable_tools ?? false,
    orchestrator: !!(item.orchestrator ?? item.useOrchestrator ?? item.use_orchestrator),
  };
}

export function rawHistoryJobId(jobId) {
  return String(jobId).replace(/^job-/, '');
}

export function explainHistoryError(e) {
  return e?.response?.data?.detail || e?.response?.data?.error || e?.message || '未知错误';
}

export function formatHistoryTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return String(iso);
  const diff = (Date.now() - d.getTime()) / 1000;
  if (diff < 60) return '刚刚';
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
  if (diff < 86400 * 2) return `昨天 ${pad(d.getHours())}:${pad(d.getMinutes())}`;
  if (diff < 86400 * 7) return `${Math.floor(diff / 86400)} 天前`;
  return d.toISOString().slice(0, 10);
}

const pad = (n) => String(n).padStart(2, '0');
