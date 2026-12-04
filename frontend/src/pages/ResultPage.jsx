// src/pages/ResultPage.jsx — commit 3 wiring (GET /api/jobs/:id + SSE)
//                            + commit 5f wiring (cancel + copy share link)
//
// This page replaces the prototype entirely instead of injecting props.
// Reason: the proto's internal state machine fakes progress with
// setInterval; real data flows from two sources (snapshot + SSE stream)
// that must accumulate over time. Bolting that onto the proto would
// require rewriting most of its body anyway.
//
// We REUSE the proto's CSS classes (.result-page, .result-topbar, etc.)
// from styles/pages.css so this page looks identical to commit 1's mock
// version. The visual result is the same; the data plumbing is real.
//
// Data flow:
//   1. URL gives 'job-111' → strip prefix → numeric jobId (backend wants int)
//   2. useApi GET /api/jobs/:id → snapshot (status/progress/streamText/...)
//   3. If status is running/queued → useSSE subscribe stream
//   4. SSE events accumulate into local state:
//        - 'stream'/'think' chunks append to text buffers
//        - 'step' replaces progress label
//        - 'tool_call'/'tool_result' append to tool timeline
//        - 'provider_retry' triggers banner
//        - 'done'/'failed' refetch snapshot for final html / error
//   5. Render variants per status: queued/running/done/failed
//
// Topbar actions (commit 5f):
//   - 取消    : POST /api/jobs/:id/cancel — only shown while !isTerminal.
//             Backend kills the running subprocess (SIGTERM) or marks the
//             queued row failed. Refetch + clear local SSE state on success.
//   - 分享    : copyTextToClipboard helper (HTTPS + HTTP fallback) with the public share URL.
//             URL = location.origin + /#/share/<token>  (HashRouter).
//             Token comes from snapshot.shareToken; missing token (legacy
//             pre-2026-04-26 records) lazy-fills via POST /api/generations/
//             :id/share. We allow share for any status — backend assigns
//             share_token at queue time, and the public viewer handles
//             "still running" gracefully (just shows whatever HTML there is).
//   - 下载    : client-side download of the current HTML result.

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate, useParams } from 'react-router-dom';
import api from '../api/client.js';
import { useApi, ApiLoadingShell, ApiErrorShell } from '../hooks/useApi.jsx';
import { useSSE } from '../hooks/useSSE.jsx';
import Icon from '../components/Icon.jsx';
import {
  buildTraceViewModel,
  extractRuntimeControlEvents,
  formatVisibleRuntimeStream,
  getRuntimeStreamEmptyMessage,
  normalizeJobStatus,
  parseGenerationProgress,
  resolveDisplayedThinkText,
  sanitizeResultHtmlForFrame,
  summarizeCheckpoints,
  summarizeEvidence,
  summarizeToolEvents,
  summarizeTraceEvents,
} from '../utils/resultAdapters.js';
import { copyTextToClipboard } from '../utils/clipboard.js';

const RUNTIME_THINK_PREVIEW_CHARS = 600;
const RUNTIME_STREAM_PREVIEW_CHARS = 600;

/** 'job-111' → 111 ; 'a9f23d' → NaN (handled gracefully) */
function parseJobId(slug) {
  if (!slug) return null;
  const m = String(slug).match(/^job-(\d+)$/);
  if (m) return parseInt(m[1], 10);
  const n = parseInt(slug, 10);
  return Number.isFinite(n) ? n : null;
}


function ResultRuntimeTracker({ model, toolSummary, progressInfo, onRefresh, loading, error }) {
  const [expanded, setExpanded] = useState(false);
  const stats = model.runtimeStats || { trace: 0, ok: 0, retry: 0, error: 0, agentCount: 0 };
  const checkpoints = model.checkpoints || [];
  const agents = model.agentRows || [];
  const timeline = (model.traceRows || []).slice(-10);
  return (
    <section className={`runtime-tracker ${expanded ? 'is-expanded' : ''}`}>
      <div className="rt-head">
        <div>
          <div className="rt-title">运行追踪</div>
          <div className="rt-sub">
            trace {stats.trace} · checkpoint {checkpoints.length} · evidence {model.evidenceCount || 0} · agent {stats.agentCount}
          </div>
        </div>
        <div className="rt-actions">
          <button className="rt-refresh" onClick={() => setExpanded((value) => !value)}>
            {expanded ? '折叠' : '展开'}
          </button>
          <button className="rt-refresh" onClick={onRefresh} disabled={loading}>
            {loading ? '刷新中' : '刷新'}
          </button>
        </div>
      </div>
      {error && <div className="rt-error">{error}</div>}
      <div className="rt-progress" aria-label="生成进度">
        <div className="rt-progress-meta">
          <span>{progressInfo?.label || '正在生成'}</span>
          <strong>{progressInfo?.known ? `${progressInfo.percent}%` : '进行中'}</strong>
        </div>
        <div className="rt-progress-track">
          <i style={{ width: `${progressInfo?.known ? progressInfo.percent : 18}%` }} />
        </div>
      </div>
      <div className="rt-grid">
        <div className="rt-card">
          <span className="rt-label">Trace</span>
          <strong>{stats.trace}</strong>
          <small>ok {stats.ok} / retry {stats.retry} / error {stats.error}</small>
        </div>
        <div className="rt-card">
          <span className="rt-label">Checkpoint</span>
          <strong>{checkpoints.length}</strong>
          <small>{checkpoints[0] ? `latest ${checkpoints[0].name}` : '暂无检查点'}</small>
        </div>
        <div className="rt-card">
          <span className="rt-label">Evidence</span>
          <strong>{model.evidenceCount || 0}</strong>
          <small>Phase 2 corpus rows</small>
        </div>
        <div className="rt-card">
          <span className="rt-label">Live Tools</span>
          <strong>{toolSummary?.count || 0}</strong>
          <small>ok {toolSummary?.results || 0} / fail {toolSummary?.failed || 0}</small>
        </div>
      </div>
      {expanded && (agents.length > 0 || timeline.length > 0) && (
        <div className="rt-body">
          {agents.length > 0 && (
            <div className="rt-agents">
              {agents.map((a) => {
                const t = Math.max(1, a.total);
                return (
                  <div key={a.id} className="rt-agent">
                    <span className="rt-agent-id">{a.id}</span>
                    <span className="rt-agent-meter">
                      <i className="ok" style={{ width: `${Math.min(100, (a.ok / t) * 100)}%` }} />
                      <i className="retry" style={{ width: `${Math.min(100, (a.retry / t) * 100)}%` }} />
                      <i className="err" style={{ width: `${Math.min(100, (a.error / t) * 100)}%` }} />
                    </span>
                    <span className="rt-agent-last">{a.last || '—'}</span>
                  </div>
                );
              })}
            </div>
          )}
          {timeline.length > 0 && (
            <ol className="rt-timeline">
              {timeline.map((item) => (
                <li key={item.id} className={`rt-event status-${item.status}`}>
                  <span className="rt-dot" />
                  <span className="rt-event-main">
                    <b>{item.agent}</b>
                    <span>{item.phase}/{item.span}</span>
                    <em>{item.toolName || item.msg || item.status}</em>
                  </span>
                  {item.msg && <span className="rt-event-msg">{String(item.msg).slice(0, 120)}</span>}
                </li>
              ))}
            </ol>
          )}
        </div>
      )}
    </section>
  );
}
export default function ResultPage() {
  const navigate = useNavigate();
  const { jobId: jobSlug } = useParams();
  const jobId = parseJobId(jobSlug);

  // Snapshot fetch (initial + post-done refresh)
  const { data: snapshot, loading, error, refetch } = useApi(
    () => jobId == null
      ? Promise.reject(new Error('无效的任务 ID'))
      : api.get(`/jobs/${jobId}`).then((r) => r.data),
    [jobId]
  );
  const [evidenceData, setEvidenceData] = useState(null);
  const [traceData, setTraceData] = useState(null);
  const [checkpointData, setCheckpointData] = useState(null);
  const [runtimeLoading, setRuntimeLoading] = useState(false);
  const runtimeInFlightRef = useRef(false);

  // Live state accumulator — populated by SSE
  const [liveStream, setLiveStream] = useState('');
  const [liveThink, setLiveThink] = useState('');
  const [liveProgress, setLiveProgress] = useState('');
  const [liveStatus, setLiveStatus] = useState(null); // overrides snapshot.status while running
  const [tools, setTools] = useState([]);             // [{type, name, ...}]
  const [liveEvents, setLiveEvents] = useState([]);
  const [retryBanner, setRetryBanner] = useState(null);
  const refreshRuntimeRef = useRef(null);
  // Audit fix #6 (2026-05-05): 5s 运行期轮询 setInterval 的 timer ID, 暴露给
  // SSE 'done'/'failed' handler 让它在终态时直接清掉, 不等 effect cleanup。
  const pollIntervalRef = useRef(null);

  // Reset live state whenever job changes
  useEffect(() => {
    setLiveStream('');
    setLiveThink('');
    setLiveProgress('');
    setLiveStatus(null);
    setTools([]);
    setLiveEvents([]);
    setRetryBanner(null);
    setEvidenceData(null);
    setTraceData(null);
    setCheckpointData(null);
  }, [jobId]);

  // Effective state combines snapshot + live accumulation
  const rawStatus = liveStatus || snapshot?.status || 'queued';
  const status = normalizeJobStatus(rawStatus);
  const isTerminal = status === 'done' || status === 'degraded_done' || status === 'failed';
  const isRunning  = status === 'running';
  const hasCompletedHtml = (status === 'done' || status === 'degraded_done') && Boolean(snapshot?.html);

  const fetchRuntimeMeta = useCallback(async () => {
    if (jobId == null || runtimeInFlightRef.current) return;
    runtimeInFlightRef.current = true;
    setRuntimeLoading(true);
    try {
      const trace = await api.get(`/jobs/${jobId}/trace`, { params: { limit: 80 } }).then((r) => r.data).catch(() => null);
      if (trace) setTraceData(trace);
      const checkpoints = await api.get(`/jobs/${jobId}/checkpoints`, { params: { limit: 20 } }).then((r) => r.data).catch(() => null);
      if (checkpoints) setCheckpointData(checkpoints);
      const evidence = await api.get(`/evidence/${jobId}?format=json`).then((r) => r.data).catch(() => null);
      if (evidence) setEvidenceData(evidence);
    } finally {
      runtimeInFlightRef.current = false;
      setRuntimeLoading(false);
    }
  }, [jobId]);

  useEffect(() => {
    document.body.classList.toggle('result-immersive-active', hasCompletedHtml);
    return () => document.body.classList.remove('result-immersive-active');
  }, [hasCompletedHtml]);

  // Subscribe SSE only when we know the job exists and isn't terminal yet
  const sseUrl = useMemo(() => {
    if (!snapshot || isTerminal) return null;
    return `/api/jobs/${jobId}/stream`;
  }, [snapshot, isTerminal, jobId]);

  useSSE(sseUrl, (ev) => {
    if (!ev || !ev.type) return;
    const liveEvent = { ...ev, receivedAt: new Date().toISOString() };
    if (['content', 'stream', 'think', 'step', 'progress', 'tool_call', 'tool_result', 'provider_retry'].includes(ev.type)) {
      setLiveEvents((prev) => [...prev.slice(-119), liveEvent]);
    }
    switch (ev.type) {
      case 'status':
        if (ev.status) setLiveStatus(ev.status);
        if (ev.progress) setLiveProgress(ev.progress);
        break;
      case 'content':
      case 'stream':
        // Audit fix #N2 (2026-05-05): 长任务下 liveStream 字符串可能涨到几 MB,
        // 渲染层每次截取预览都要分配新串, useMemo 比对全串 hash, 内存峰值
        // 高 + 切页面 GC 慢。这里 cap 在最后 200KB —— 对人眼显示足够 (尾部预览
        // 字才会进 DOM), 同时又能让 String.+= 不会无限累积。
        if (ev.chunk) setLiveStream((s) => {
          const next = s + ev.chunk;
          return next.length > 200000 ? next.slice(-200000) : next;
        });
        break;
      case 'think':
        if (ev.chunk) setLiveThink((s) => {
          const next = s + ev.chunk;
          return next.length > 200000 ? next.slice(-200000) : next;
        });
        break;
      case 'step':
        if (ev.text) setLiveProgress(ev.text);
        break;
      case 'progress':
        if (ev.text) setLiveProgress(ev.text);
        break;
      case 'tool_call':
      case 'tool_result':
        setTools((prev) => [...prev, liveEvent]);
        break;
      case 'provider_retry':
        setRetryBanner({
          from: ev.from || ev.fromSource || `source ${ev.fromSourceIdx}`,
          to:   ev.to   || ev.toSource   || `source ${ev.toSourceIdx}`,
          reason: ev.reason || ev.message || '主供应商失败',
        });
        break;
      case 'done':
      case 'failed':
        setLiveStatus(ev.status || ev.type);
        // Audit fix #6 (2026-05-05): 主动清 5s 轮询, 否则下一个 tick 会多打
        // 一次冗余的 trace/checkpoints/evidence (这里下面 setTimeout 已经各
        // refetch 一次了)。
        if (pollIntervalRef.current) {
          window.clearInterval(pollIntervalRef.current);
          pollIntervalRef.current = null;
        }
        // After terminal, refetch snapshot to get final html / error
        setTimeout(() => refetch(), 100);
        setTimeout(() => fetchRuntimeMeta(), 150);
        break;
      default:
        break;
    }
  }, { enabled: !!sseUrl });

  // Audit fix #N3 (2026-05-05): 之前没 dep array, 每次 render 都重新赋值 ref。
  // SSE 高频更新时一秒可能 60+ 次, 不出 bug 但属浪费。三个 refetch 函数的 identity
  // 在 useApi 内部稳定 (用 setState 闭包), 这里加 dep 数组让 effect 只在它们变化时跑。
  useEffect(() => {
    refreshRuntimeRef.current = fetchRuntimeMeta;
  }, [fetchRuntimeMeta]);

  useEffect(() => {
    if (!snapshot || isTerminal) return undefined;
    pollIntervalRef.current = null;
    return undefined;
  }, [snapshot, isTerminal, jobId]);

  // ──────────── Action handlers (commit 5f) ────────────

  const [cancelling, setCancelling] = useState(false);
  const [shareBusy, setShareBusy] = useState(false);
  const [pdfBusy, setPdfBusy] = useState(false);
  // copyFlash: brief inline confirmation after the URL hits the clipboard.
  // Using state instead of alert() because alert() steals focus and blocks
  // the SSE stream loop in some browsers (single-threaded JS — modal is
  // synchronous).
  const [copyFlash, setCopyFlash] = useState('');

  const handleCancel = useCallback(async () => {
    if (cancelling || !jobId) return;
    if (!window.confirm('取消正在运行的任务？已生成的部分输出会保留,但任务将标记为失败。')) return;
    setCancelling(true);
    try {
      await api.post(`/jobs/${jobId}/cancel`);
      // Optimistic flip — backend will also push a 'failed' SSE event soon.
      setLiveStatus('failed');
      setTimeout(() => refetch(), 200);
    } catch (e) {
      alert('取消失败：' + (e.response?.data?.detail || e.message || '未知错误'));
    } finally {
      setCancelling(false);
    }
  }, [cancelling, jobId, refetch]);

  const handleCopyShareLink = useCallback(async () => {
    if (shareBusy || !jobId) return;
    setShareBusy(true);
    try {
      // Prefer the token already on the snapshot (jobs since 2026-04-26 get
      // one at queue time). Lazy-fill for legacy records via POST .../share.
      let token = snapshot?.shareToken;
      if (!token) {
        const r = await api.post(`/generations/${jobId}/share`);
        token = r.data?.share_token;
      }
      if (!token) throw new Error('无法获取分享 token');
      // HashRouter — public share route is /#/share/<token>
      const url = `${window.location.origin}/#/share/${token}`;
      // 生产是 HTTP, 现代剪贴板 API 不可用 — copyTextToClipboard 下降到 textarea
      // + execCommand fallback, 两路径都失败时才 prompt 让用户手动复制.
      const ok = await copyTextToClipboard(url);
      if (ok) {
        setCopyFlash('已复制到剪贴板');
        setTimeout(() => setCopyFlash(''), 2000);
      } else {
        // 安全网 + fallback 都拒了 — 极罕见, 用 prompt 让用户自己 Ctrl+C.
        if (typeof window !== 'undefined' && typeof window.prompt === 'function') {
          window.prompt('复制失败，请手动复制以下链接：', url);
        }
      }
    } catch (e) {
      alert('获取分享链接失败：' + (e.response?.data?.detail || e.message || '未知错误'));
    } finally {
      setShareBusy(false);
    }
  }, [shareBusy, jobId, snapshot?.shareToken]);

  const handleDownloadPdf = useCallback(async () => {
    if (pdfBusy || !jobId || !snapshot?.html) return;
    setPdfBusy(true);
    try {
      const endpoint = import.meta.env.DEV
        ? 'http://127.0.0.1:8091/api/jobs/pdf'
        : '/jobs/pdf';
      const r = await api.post(endpoint, {
        html: snapshot.html,
        title: snapshot?.input?.slice(0, 80) || `job-${jobId}`,
        filename: `job-${jobId}-result.pdf`,
      }, { responseType: 'blob', timeout: 180000 });
      const blob = new Blob([r.data], { type: 'application/pdf' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `job-${jobId}-result.pdf`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch (e) {
      alert('下载 PDF 失败：' + (e.response?.data?.detail || e.message || '未知错误'));
    } finally {
      setPdfBusy(false);
    }
  }, [jobId, pdfBusy, snapshot?.html, snapshot?.input]);

  // ──────────── Render branches ────────────

  if (loading && !snapshot) {
    return <ApiLoadingShell title="生成结果" subtitle="正在加载任务快照" />;
  }
  if (jobId == null || error) {
    return <ApiErrorShell title="生成结果" error={error || new Error('无效任务 ID')} onRetry={refetch} />;
  }

  // Streaming text (live overrides snapshot when SSE has accumulated content)
  const displayedStream = formatVisibleRuntimeStream(liveStream || snapshot?.streamText || '');
  const displayedThink = resolveDisplayedThinkText({
    liveThink,
    snapshotThink: snapshot?.thinkText,
    liveStream,
    snapshotStream: snapshot?.streamText,
  });
  const streamEmptyMessage = getRuntimeStreamEmptyMessage({ displayedStream, displayedThink });
  const displayedProgress = liveProgress || snapshot?.progress || '';
  const progressInfo = parseGenerationProgress(displayedProgress, status);
  const displayedError    = snapshot?.errorMsg || '';
  const displayedHtml = sanitizeResultHtmlForFrame(snapshot?.html || '');
  const evidenceSummary = summarizeEvidence(evidenceData);
  const toolSummary = summarizeToolEvents(tools);
  const toolCompleted = Math.max(0, Number(toolSummary.results || 0));
  const toolTotal = Math.max(0, Number(toolSummary.count || 0));
  const toolFailed = Math.max(0, Number(toolSummary.failed || 0));
  const toolPending = Math.max(0, toolTotal - toolCompleted);
  const toolProgress = toolTotal > 0 ? Math.min(100, Math.round((toolCompleted / toolTotal) * 100)) : 0;
  const traceSummary = summarizeTraceEvents(traceData);
  const checkpointSummary = summarizeCheckpoints(checkpointData);
  const runtimeControlEvents = extractRuntimeControlEvents(snapshot?.streamText || '');
  const traceViewModel = buildTraceViewModel({
    jobId,
    traceSummary,
    checkpointSummary,
    evidenceSummary,
    toolSummary,
    liveEvents: [...runtimeControlEvents, ...liveEvents],
    thinkText: displayedThink,
  });
  const completedWithHtml = (status === 'done' || status === 'degraded_done') && Boolean(displayedHtml);
  const immersive = completedWithHtml;

  return (
    <div className={`result-page${immersive ? ' result-page--immersive' : ''}`}>
      {(!completedWithHtml) && (
        <div className="result-topbar slim">
        <div className="result-left">
          <button className="tb-btn" onClick={() => navigate('/')} title="返回">
            <Icon name="arrow-left" size={14} /> 返回
          </button>
          <div className="tb-meta">
            <div className="tb-title">{snapshot?.input?.slice(0, 60) || '任务详情'}</div>
            <div className="tb-sub">
              <span className="mono">job-{jobId}</span>
              <span> · </span>
              <span>{
                isRunning ? '生成中' :
                status === 'queued' ? '排队中' :
                status === 'failed' ? '失败' :
                status === 'degraded_done' ? '降级完成' :
                snapshot?.completedAt ? `生成完成于 ${snapshot.completedAt.slice(11, 16)}` : '已完成'
              }</span>
              {snapshot?.model && <> · <span>{snapshot.model}</span></>}
            </div>
          </div>
          {snapshot?.orchestrator && (
            <span className="tb-orch-badge" title="本任务以 6 dimension agent 并行模式生成">
              <Icon name="grid" size={11} /> 6路并行<span className="tb-orch-beta">β</span>
            </span>
          )}
        </div>
        <div className="result-right">
          {!isTerminal && (
            <button className="tb-btn" onClick={handleCancel} disabled={cancelling} title="取消任务">
              <Icon name="x" size={14} /> {cancelling ? '取消中…' : '取消'}
            </button>
          )}
          <button className="tb-btn" onClick={handleCopyShareLink} disabled={shareBusy} title="复制公开分享链接">
            <Icon name={copyFlash ? 'check' : 'share'} size={14} />
            {' '}{copyFlash || '复制分享链接'}
          </button>
          <button className="tb-btn" onClick={handleDownloadPdf} disabled={!snapshot?.html || pdfBusy} title={snapshot?.html ? '下载展开全部内容的 PDF' : '暂无可下载 PDF'}>
            <Icon name="download" size={14} /> {pdfBusy ? '生成 PDF…' : '下载 PDF'}
          </button>
        </div>
      </div>
      )}

      {retryBanner && (
        <div className="provider-retry-banner" role="status">
          <span className="provider-retry-icon"><Icon name="refresh-cw" size={13} /></span>
          <div className="provider-retry-body">
            <div className="ds-ui-sm">系统正在恢复 · provider failover</div>
            <div className="ds-meta">
              <span className="mono">{retryBanner.from}</span> → <span className="mono">{retryBanner.to}</span> · {retryBanner.reason}
            </div>
          </div>
          <span className="provider-retry-meta ds-meta">
            <span className="dot dot-pulse" style={{ background: 'var(--state-warn)' }} /> 重试中
          </span>
        </div>
      )}

      {!isTerminal && (isRunning || status === 'queued' || traceViewModel.traceRows.length > 0) && (
        <ResultRuntimeTracker
          model={traceViewModel}
          toolSummary={toolSummary}
          progressInfo={progressInfo}
          onRefresh={fetchRuntimeMeta}
          loading={runtimeLoading}
        />
      )}

      {status === 'queued' && !snapshot?.html && (
        <div className="result-empty">
          <h3>任务已创建</h3>
          <p>正在排队等待 Agent 接管，启动后会实时展示运行轨迹。</p>
        </div>
      )}

      {isRunning && !snapshot?.html && (
        <div className="job-running">
          <div className="stream-panel">
            <div className="loading-orb" />
            <h3 className="loading-title">{displayedProgress || '正在分析需求…'}</h3>
            <div className="stats">
              <span>🧠 思考 {displayedThink.length} 字</span>
              <span className="stats-sep">·</span>
              <span>💬 输出 {displayedStream.length} 字</span>
            </div>

            {/* 双列布局：思考过程 + 实时输出 始终并排可见，
                空数据时显示占位符，避免出现"只剩孤立 JSON"的视觉困惑 */}
            <div className="stream-panel-grid">
              <section className="dual-box dual-box--think">
                <header className="dual-box-head">
                  <span className="dual-box-icon">🧠</span>
                  <span className="dual-box-title">思考过程</span>
                  <span className="dual-box-count">{displayedThink.length} 字</span>
                </header>
                <div className="dual-box-body">
                  {displayedThink ? (
                    <pre className="dual-box-text dual-box-text--think">
                      {displayedThink.slice(-RUNTIME_THINK_PREVIEW_CHARS)}
                    </pre>
                  ) : (
                    <div className="dual-box-empty">等待模型思考输出…</div>
                  )}
                </div>
              </section>

              <section className="dual-box dual-box--stream">
                <header className="dual-box-head">
                  <span className="dual-box-icon">💬</span>
                  <span className="dual-box-title">实时输出</span>
                  <span className="dual-box-count">{displayedStream.length} 字</span>
                </header>
                <div className="dual-box-body">
                  {displayedStream ? (
                    <pre className="dual-box-text dual-box-text--stream">
                      {displayedStream.slice(-RUNTIME_STREAM_PREVIEW_CHARS)}
                    </pre>
                  ) : (
                    <div className="dual-box-empty">{streamEmptyMessage || '等待模型生成输出…'}</div>
                  )}
                </div>
              </section>
            </div>
          </div>
          {tools.length > 0 && (
            <details className="tool-events" open>
              <summary className="tool-events-summary">
                <span className="tes-orb" aria-hidden="true">
                  <Icon name="globe" size={16} />
                </span>
                <span className="tes-main">
                  <span className="tes-kicker">Live tool console</span>
                  <span className="tes-title">联网工具调用</span>
                </span>
                <span className="tes-progress" aria-hidden="true">
                  <span className="tes-progress-bar" style={{ width: `${toolProgress}%` }} />
                </span>
                <span className="tes-metrics">
                  <span className="tes-pill tes-pill-total">共 {toolTotal}</span>
                  <span className="tes-pill tes-pill-ok">成功 {toolCompleted}</span>
                  {toolPending > 0 && <span className="tes-pill tes-pill-live">等待 {toolPending}</span>}
                  {toolFailed > 0 && <span className="tes-pill tes-pill-fail">失败 {toolFailed}</span>}
                </span>
                <span className="tes-arrow" aria-hidden="true">▶</span>
              </summary>
              <ul className="tool-events-list">
                {toolSummary.items.slice(-12).map((e) => (
                  <li key={e.id} className={`tool-event-item status-${e.ok ? 'ok' : 'fail'}`}>
                    <span className="te-icon">{e.ok ? '✓' : '!'}</span>
                    <span className="te-body">
                      <span className="te-row">
                        <span className="te-name">{e.name}</span>
                        {e.agentId && e.agentId !== 'main' && <span className="te-agent">{e.agentId}</span>}
                        <span className="te-status">{e.status === 'started' ? '调用中' : (e.ok ? '已完成' : '失败')}</span>
                      </span>
                      {(e.argsPreview || e.detail) && (
                        <span className="te-detail">
                          {e.argsPreview && <span className="te-args">{e.argsPreview}</span>}
                          {e.detail && <span className="te-summary">{e.detail}</span>}
                        </span>
                      )}
                    </span>
                  </li>
                ))}
              </ul>
            </details>
          )}
          <div className="job-actions">
            <button className="btn btn-danger" onClick={handleCancel} disabled={cancelling}>
              {cancelling ? '取消中…' : '取消任务'}
            </button>
            <p className="job-hint">任务在后端跑，你可以关闭这个页面 — 完成时回到这里（URL 不变）就能看到结果。</p>
          </div>
        </div>
      )}

      {status === 'failed' && !snapshot?.html && (
        <div className="job-failed">
          <div className="failed-icon">⚠</div>
          <h3>生成失败</h3>
          <p>{displayedError || '未知错误'}</p>
          <div className="job-actions">
            <button className="btn" onClick={() => navigate('/')}>重新发起</button>
            <button className="btn" onClick={() => navigate('/history')}>查看历史</button>
          </div>
        </div>
      )}

      {completedWithHtml && (
        <div className="result-panels result-panels--fullscreen">
          {status === 'degraded_done' && (
            <div className="result-degraded-banner">
              <Icon name="alert-circle" size={14} /> 降级完成：部分工具或备用路径发生降级，已基于已保存证据生成报告。
            </div>
          )}
          <div className="result-panel">
            <iframe
              title={`job-${jobId}-result`}
              srcDoc={displayedHtml}
              sandbox="allow-scripts allow-popups allow-popups-to-escape-sandbox"
              referrerPolicy="no-referrer"
            />
          </div>
        </div>
      )}

      {immersive && (
        <div className="result-floating-actions" aria-label="结果操作">
          <button className="rfa-btn rfa-btn--ghost" onClick={() => navigate('/')} title="返回首页">
            <Icon name="arrow-left" size={16} /> 返回
          </button>
          <button className="rfa-btn rfa-btn--share" onClick={handleCopyShareLink} disabled={shareBusy} title="复制分析链接">
            <Icon name={copyFlash ? 'check' : 'share'} size={18} /> {copyFlash || '分析链接'}
          </button>
          <button className="rfa-btn rfa-btn--pdf" onClick={handleDownloadPdf} disabled={pdfBusy} title="下载完整 PDF">
            <Icon name="download" size={18} /> {pdfBusy ? '生成 PDF…' : '下载 PDF'}
          </button>
        </div>
      )}

      {(status === 'done' || status === 'degraded_done') && !snapshot?.html && (
        <div className="result-empty">
          <h3>{status === 'degraded_done' ? '降级结果整理中' : '结果整理中'}</h3>
          <p>任务已完成，正在同步最终页面，请稍候…</p>
        </div>
      )}
    </div>
  );
}
