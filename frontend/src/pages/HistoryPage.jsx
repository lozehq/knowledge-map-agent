// src/pages/HistoryPage.jsx — commit 2 wiring (GET /api/generations)
// commit 5e wiring: cancel / delete / retry callbacks
//
// Three responsibilities, each isolated:
//   1. Fetch via useApi  (request lifecycle, cancellation, error)
//   2. Adapt schema      (backend snake-case-ish → proto component fields)
//   3. Render            (ProtoHistoryPage with `records` prop)
//
// The adapter is the interesting part: backend's progress field is a TEXT
// description ("正在构建实施方案…"), but the proto component reads `progress`
// as a numeric % for the bar fill. So we map:
//   backend.progress (text) → frontend.step  (display text)
//   running status           → fake 50% bar  (real % needs SSE — commit 3)
//   queued  status           → fake  8% bar
// Everything else passes through with field renames.
//
// Callback layer notes (commit 5e):
//   - All proto ids are 'job-<N>'. The wrapper strips the prefix before
//     calling backend (DELETE /api/generations/123, not /api/generations/job-123).
//   - Retry calls POST /api/jobs which creates a NEW Generation row + jobId;
//     backend has no "revive" semantics, the failed row stays as audit trail.
//     We navigate to the new job's result page so users see progress live.
//   - All three handlers refetch the list so optimistic-stale data goes away.
//     This means a brief flash before the deleted card disappears, but no
//     risk of lying to the user about state we haven't actually committed.

import { useCallback, useEffect, useMemo } from 'react';
import { useNavigate } from 'react-router-dom';
import api from '../api/client.js';
import { useApi, ApiErrorShell } from '../hooks/useApi.jsx';
import { HistoryPage as ProtoHistoryPage } from '../_proto_jsx/app-pages.jsx';
import {
  adaptGenerationRecord,
  explainHistoryError,
  rawHistoryJobId,
} from '../utils/historyAdapters.js';

/**
 * Map a single GET /api/generations item → proto component shape.
 *   backend item: { id:int, input, type, model, time, status, progress, errorMsg, shareToken }
 *   proto  item: { id:'job-X', input, template, model, time, status, progress:int, step, error, shareToken }
 */
export default function HistoryPage() {
  const navigate = useNavigate();
  const { data, loading, error, refetch } = useApi(
    () => api.get('/generations', { params: { limit: 50 } }).then((r) => r.data),
    []
  );

  // ── Action handlers ─────────────────────────────────────────────
  // All three are stable across renders thanks to useCallback — proto's
  // map(filtered) re-runs every render but the button handlers stay
  // referentially stable, which keeps React's reconciliation cheap.

  const handleDelete = useCallback(async (jobId) => {
    if (!window.confirm('删除这条历史记录？此操作不可撤销。')) return;
    try {
      await api.delete(`/generations/${rawHistoryJobId(jobId)}`);
      refetch();
    } catch (e) {
      alert('删除失败：' + explainHistoryError(e));
    }
  }, [refetch]);

  const handleCancel = useCallback(async (jobId) => {
    try {
      await api.post(`/jobs/${rawHistoryJobId(jobId)}/cancel`);
      refetch();
    } catch (e) {
      alert('取消失败：' + explainHistoryError(e));
    }
  }, [refetch]);

  const handleRetry = useCallback(async (record) => {
    // record.template here is the canonical short id (panorama/report/apidoc/...)
    // because adaptGeneration wires item.type → record.template directly,
    // and backend GET /api/generations returns the canonical type. Pass
    // through verbatim — POST /api/jobs expects tplType in that same format.
    //
    // Preserve source/tools/orchestrator flags so retry uses the same runtime
    // contract as the original job instead of silently falling back to defaults.
    try {
      const r = await api.post('/jobs', {
        input:       record.input,
        tplType:     record.template,
        model:       record.model,
        sourceIdx:    record.sourceIdx,
        enableTools:  record.enableTools,
        orchestrator: record.orchestrator,
      });
      const newId = r.data?.jobId;
      if (newId) {
        navigate('/result/job-' + newId);
      } else {
        refetch();
      }
    } catch (e) {
      alert('重试失败：' + explainHistoryError(e));
    }
  }, [navigate, refetch]);

  // 必须把所有 hooks 放在条件 return 之前 (React rules of hooks).
  const records = useMemo(
    () => (data?.items || []).map(adaptGenerationRecord),
    [data],
  );

  // 用户报告 (2026-05-07 截图): job-155 在 backend 跑, 但 history 页面停留时
  // 列表一直显示旧数据 ("进行中 0"). 根因 useApi 默认只 mount 时 fetch.
  // 这里加个 minimal polling — 只在有 running/queued 时启动 5s refetch, 全部
  // 终态后停止 → 用户停留 history 页面 + 后台 job 进展时能看到状态变化.
  // 不引第三方库 (React Query / SWR), 直接 setInterval.
  const hasActive = useMemo(
    () => records.some((r) => r.status === 'running' || r.status === 'queued'),
    [records],
  );
  useEffect(() => {
    if (!hasActive) return undefined;
    const timer = setInterval(refetch, 5000);
    return () => clearInterval(timer);
  }, [hasActive, refetch]);

  // While first-load, render a simple shell so the FloatingNav stays
  // visible and the user sees we're working.
  if (loading && !data) {
    return (
      <ProtoHistoryPage
        navigate={navigate}
        records={records}
        onCancel={handleCancel}
        onDelete={handleDelete}
        onRetry={handleRetry}
      />
    );
  }

  if (error && !data) {
    return <ApiErrorShell title="历史记录" error={error} onRetry={refetch} />;
  }

  return (
    <ProtoHistoryPage
      navigate={navigate}
      records={records}
      onCancel={handleCancel}
      onDelete={handleDelete}
      onRetry={handleRetry}
    />
  );
}
