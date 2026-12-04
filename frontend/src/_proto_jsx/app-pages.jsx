// =========================================================================
// Result, History, KB, Skills, Share pages
// (ESM port — cross-file imports for components from app-extras.jsx)
// =========================================================================
import { useState, useEffect, useRef, useMemo, useCallback } from 'react';
import Icon from '../components/Icon.jsx';
import { ProviderRetryBanner, TraceView, EnterpriseReport } from './app-extras.jsx';
import { copyTextToClipboard } from '../utils/clipboard.js';

// commit 5h Phase 1: pretty-print byte counts for the KB document list.
// Backend returns size_bytes (sum of chunk content lengths, not source file
// bytes — we don't keep source bytes after parse). 1024 base, 2 sig figs.
function formatBytes(n) {
  if (n == null || isNaN(n)) return '';
  const num = Number(n);
  if (num < 1024) return num + ' B';
  if (num < 1024 * 1024) return (num / 1024).toFixed(1) + ' KB';
  if (num < 1024 * 1024 * 1024) return (num / 1024 / 1024).toFixed(1) + ' MB';
  return (num / 1024 / 1024 / 1024).toFixed(2) + ' GB';
}

function embeddingDisplayName(model) {
  const value = String(model || '').trim();
  if (!value) return '加载中';
  return value.replace(/^.*\//, '');
}

function embeddingDimension(model) {
  const value = String(model || '').toLowerCase();
  if (value.includes('jina-embeddings-v5-text-small')) return 1024;
  if (value.includes('bge-m3')) return 1024;
  return '—';
}

export const ResultPage = ({ navigate, jobId }) => {
  const [tab, setTab] = useState('concept');
  const [shared, setShared] = useState(false);
  const [running, setRunning] = useState(true);
  const [progress, setProgress] = useState(35);
  const [showTrace, setShowTrace] = useState(true);
  // Enterprise jobs use a different report shape
  const isEnterprise = jobId && jobId.startsWith('ent');

  useEffect(() => {
    if (!running) return;
    const t = setInterval(() => {
      setProgress(p => {
        if (p >= 100) { setRunning(false); clearInterval(t); return 100; }
        return p + Math.random() * 8;
      });
    }, 700);
    return () => clearInterval(t);
  }, [running]);

  const tabs = [
    { id: 'map',     name: '知识地图', icon: 'graph' },
    { id: 'concept', name: '概念方案', icon: 'compass' },
    { id: 'impl',    name: '实施方案', icon: 'layers' },
  ];

  const stages = [
    { name: '需求理解',   done: true },
    { name: '联网检索',   done: true },
    { name: '知识检索',   done: true },
    { name: '方案构建',   done: !running, active: running && progress > 70 },
    { name: '可视化生成', done: !running, active: running && progress > 90 },
  ];

  return (
    <div className="result-page">
      <div className="result-topbar">
        <div className="result-topbar-left">
          <button className="btn-icon-ghost" onClick={() => navigate('/')}><Icon name="arrow-left" size={15} /></button>
          <div className="result-topbar-title">
            <div className="result-topbar-name">智能制造质检系统方案设计</div>
            <div className="result-topbar-meta">
              <span className="mono">job-{jobId?.slice(0, 8) || 'a9f23d'}</span>
              <span>·</span>
              <span>{running ? '生成中' : '生成完成于 14:32'}</span>
              <span>·</span>
              <span>Claude Sonnet 4.5</span>
            </div>
          </div>
        </div>
        <div className="result-topbar-actions">
          <button className="btn btn-subtle btn-sm" disabled={running}>
            <Icon name="share" size={13} /> {shared ? '已分享' : '分享'}
          </button>
          <button className="btn btn-subtle btn-sm" disabled={running}>
            <Icon name="link" size={13} /> 复制链接
          </button>
          <button className="btn btn-subtle btn-sm" disabled={running}>
            <Icon name="download" size={13} /> 下载
          </button>
          <button className="btn-icon-ghost"><Icon name="maximize" size={14} /></button>
        </div>
      </div>

      <div className="result-tabs">
        {tabs.map(t => (
          <button key={t.id} className={`result-tab ${tab === t.id ? 'active' : ''}`} onClick={() => setTab(t.id)} disabled={running && t.id !== 'map'}>
            <Icon name={t.icon} size={13} /> {t.name}
            {running && t.id === tab && <span className="dot running" style={{ marginLeft: 6 }} />}
          </button>
        ))}
        <div className="spacer" />
        <button
          className={`btn btn-ghost btn-sm ${showTrace ? 'active' : ''}`}
          onClick={() => setShowTrace(s => !s)}
          style={{ marginRight: 8 }}
        >
          <Icon name="activity" size={13} /> 运行追踪
        </button>
        <span className="chip">{running ? '渲染中…' : '已完成'}</span>
      </div>

      <div className="result-body">
        {/* Provider retry banner — show during running */}
        {running && progress > 50 && progress < 80 && (
          <ProviderRetryBanner from="OpenAI · GPT-5" to="Anthropic · Claude Sonnet 4.5" reason="主供应商响应超时（30s）" />
        )}

        {/* Trace view panel */}
        {showTrace && <div style={{ marginBottom: 14 }}><TraceView jobId={jobId} /></div>}

        {/* Enterprise mode swaps the body */}
        {!running && isEnterprise ? <EnterpriseReport /> : null}

        {running ? (
          <div className="result-running">
            <div className="result-running-stages">
              {stages.map((s, i) => (
                <div key={i} className={`stage ${s.done ? 'done' : s.active ? 'active' : ''}`}>
                  <div className="stage-num">
                    {s.done ? <Icon name="check" size={11} /> : s.active ? <span className="dot running" /> : i + 1}
                  </div>
                  <span className="stage-name">{s.name}</span>
                </div>
              ))}
            </div>
            <div className="result-progress">
              <div className="result-progress-bar" style={{ width: `${progress}%` }} />
            </div>
            <div className="result-running-text">
              <div className="label">实时输出</div>
              <pre className="result-stream">
{`[14:30:12] 解析输入需求 ✓
[14:30:14] 联网搜索 "AI 质检 制造业 2026" ✓
[14:30:21] 抓取 qbsoft.com.cn/report/2026 ✓
[14:30:24] 检索知识库 "客户案例库" → 12 条 ✓
[14:30:28] 生成知识地图 ✓
[14:30:31] 构建概念方案…
[14:30:34] · 数据采集层 → 工业相机阵列、多角度光源
[14:30:38] · 模型训练层 → YOLO-v9 / RT-DETR
[14:30:42] · 部署层 → NVIDIA Jetson Orin + TensorRT
[14:30:45] · 运维层 → 误检回流 + A/B 灰度▍`}
              </pre>
            </div>
          </div>
        ) : (
          !isEnterprise && <div className="result-iframe-wrap card">
            <div className="result-iframe-mock">
              <h2 className="ds-h2" style={{ marginBottom: 8 }}>制造业 AI 质检系统 — 概念方案</h2>
              <p className="ds-body" style={{ color: 'var(--text-secondary)', marginTop: 0 }}>基于行业数据与客户调研生成的端到端架构。</p>
              <div className="result-arch-grid">
                {['数据采集层', '模型训练层', '推理部署层', '运维迭代层'].map((n, i) => (
                  <div key={i} className="arch-block">
                    <div className="arch-block-num">{String(i + 1).padStart(2, '0')}</div>
                    <div className="arch-block-name">{n}</div>
                  </div>
                ))}
              </div>
            </div>
          </div>
        )}
      </div>
    </div>
  );
};

// =========================================================================
// History Page
// =========================================================================
// commit 2 wiring: when `records` prop is undefined we fall back to the
// proto mock; src/pages/HistoryPage.jsx passes adapted /api/generations data.
//
// commit 5e wiring: callbacks for the action buttons on each card.
//   onCancel(id)     — running/queued 任务的"取消"按钮
//   onDelete(id)     — done/failed 任务的垃圾桶
//   onRetry(record)  — failed 任务的"重试"按钮 (传完整 record 让 wrapper 拿到 input/template/model)
// 所有 callback 都是 optional, undefined 时按钮变成静默 no-op,
// 这样 _proto_jsx/ 仍能脱离 wrapper 跑 standalone demo (mock 数据不会被真删).
export const HistoryPage = ({ navigate, records: recordsProp, onCancel, onDelete, onRetry }) => {
  const [filter, setFilter] = useState('all');
  const [search, setSearch] = useState('');

  const records = recordsProp ?? [
    { id: 'job-1', input: '智能制造质检系统方案设计', template: '实施方案', model: 'Sonnet 4.5', time: '刚刚', status: 'running', progress: 64, step: '正在构建实施方案…' },
    { id: 'job-2', input: '客户分群增长策略分析（基于 RFM）', template: '概念方案', model: 'Sonnet 4.5', time: '2 小时前', status: 'done' },
    { id: 'job-3', input: '内部知识库技术选型对比 — Weaviate vs Milvus vs Qdrant', template: '知识地图', model: 'Opus 4', time: '昨天 16:42', status: 'done' },
    { id: 'job-4', input: '工业 IoT 数据采集架构设计', template: '实施方案', model: 'Sonnet 4.5', time: '昨天 09:15', status: 'done' },
    { id: 'job-5', input: 'PPT 自动生成功能调研', template: '概念方案', model: 'GPT-5', time: '3 天前', status: 'done' },
    { id: 'job-6', input: 'AI 客服意图识别准确率提升方案', template: '实施方案', model: 'Sonnet 4.5', time: '3 天前', status: 'failed', error: '联网工具调用超时' },
    { id: 'job-7', input: '面向制造业的边缘 AI 计算平台选型', template: '知识地图', model: 'Sonnet 4.5', time: '4 天前', status: 'done' },
    { id: 'job-8', input: '数据中台建设三年规划', template: '实施方案', model: 'Opus 4', time: '上周', status: 'done' },
    { id: 'job-9', input: '量子计算企业应用前景', template: '概念方案', model: 'Sonnet 4.5', time: '上周', status: 'queued', step: '排队中（前面 2 个任务）' },
  ];

  const counts = {
    all: records.length,
    running: records.filter(r => r.status === 'running' || r.status === 'queued').length,
    done: records.filter(r => r.status === 'done').length,
    failed: records.filter(r => r.status === 'failed').length,
  };

  const filtered = records
    .filter(r => filter === 'all' || (filter === 'running' ? (r.status === 'running' || r.status === 'queued') : r.status === filter))
    .filter(r => !search || r.input.includes(search));

  const statusBadge = (s) => {
    const map = {
      queued:  { cls: 'warning', label: '排队中', icon: 'clock' },
      running: { cls: 'info',    label: '生成中', icon: 'loader' },
      done:    { cls: 'success', label: '已完成', icon: 'check-circle' },
      failed:  { cls: 'danger',  label: '失败',   icon: 'alert-triangle' },
    };
    const cfg = map[s] || { cls: 'warning', label: `未知状态：${s || 'empty'}`, icon: 'alert-circle' };
    return <span className={`chip ${cfg.cls}`}><Icon name={cfg.icon} size={11} style={s === 'running' ? { animation: 'spin 1s linear infinite' } : {}} /> {cfg.label}</span>;
  };

  return (
    <div className="page">
      <div className="page-shell">
        <div className="row" style={{ justifyContent: 'space-between', alignItems: 'flex-end', marginBottom: 24 }}>
          <div>
            <h1 className="page-title">历史记录</h1>
            <p className="page-subtitle">所有方案生成任务，可恢复 · 可追溯</p>
          </div>
          <div className="row" style={{ gap: 8 }}>
            <div className="search-box">
              <Icon name="search" size={13} />
              <input placeholder="搜索任务…" value={search} onChange={e => setSearch(e.target.value)} />
            </div>
          </div>
        </div>

        <div className="filter-tabs">
          {[
            { id: 'all', name: '全部' },
            { id: 'running', name: '进行中' },
            { id: 'done', name: '已完成' },
            { id: 'failed', name: '失败' },
          ].map(f => (
            <button key={f.id} className={`filter-tab ${filter === f.id ? 'active' : ''}`} onClick={() => setFilter(f.id)}>
              {f.name}<span className="filter-tab-count">{counts[f.id]}</span>
            </button>
          ))}
        </div>

        <div className="history-list">
          {filtered.map(r => (
            <div key={r.id} className="history-card card" onClick={() => r.status === 'done' && navigate('/result/' + r.id)}>
              <div className="history-card-main">
                <div className="history-card-row">
                  <div className="history-card-input">{r.input}</div>
                  {statusBadge(r.status)}
                </div>
                <div className="history-card-meta">
                  <span><Icon name="layers" size={11} /> {r.template}</span>
                  <span>·</span>
                  <span><Icon name="cpu" size={11} /> {r.model}</span>
                  <span>·</span>
                  <span><Icon name="clock" size={11} /> {r.time}</span>
                  <span>·</span>
                  <span className="mono muted">{r.id}</span>
                </div>
                {(r.status === 'running' || r.status === 'queued') && (
                  <div className="history-progress">
                    <div className="history-progress-bar">
                      <div className="history-progress-bar-fill" style={{ width: r.status === 'running' ? `${r.progress}%` : '8%' }} />
                    </div>
                    <span className="history-progress-text">{r.step}</span>
                  </div>
                )}
                {r.status === 'failed' && (
                  <div className="history-error"><Icon name="alert-circle" size={12} /> {r.error}</div>
                )}
              </div>
              <div className="history-card-actions" onClick={e => e.stopPropagation()}>
                {(r.status === 'running' || r.status === 'queued') && (
                  <button className="btn btn-subtle btn-sm" onClick={() => onCancel?.(r.id)}>
                    <Icon name="x" size={12} /> 取消
                  </button>
                )}
                {r.status === 'done' && (
                  <>
                    <button className="btn btn-subtle btn-sm" onClick={() => navigate('/result/' + r.id)}>
                      <Icon name="eye" size={12} /> 查看
                    </button>
                    <button className="btn-icon-ghost" title="删除" onClick={() => onDelete?.(r.id)}>
                      <Icon name="trash" size={13} />
                    </button>
                  </>
                )}
                {r.status === 'failed' && (
                  <>
                    <button className="btn btn-subtle btn-sm" onClick={() => onRetry?.(r)}>
                      <Icon name="refresh" size={12} /> 重试
                    </button>
                    <button className="btn-icon-ghost" title="删除" onClick={() => onDelete?.(r.id)}>
                      <Icon name="trash" size={13} />
                    </button>
                  </>
                )}
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
};

// =========================================================================
// Knowledge Base Page
// =========================================================================
// commit 2 wiring: src/pages/KbPage.jsx passes adapted /api/kb/list data.
// commit 5e wiring: callbacks for create/delete (optional, mock falls through).
//   onCreate(form) — 表单"保存"按钮; form: {name, desc}; 应当返回 Promise
//                    (wrapper 在 await 之后 refetch 让新 KB 出现在列表里).
//                    抛错时表单不关闭, 让用户能改名字重试 (例如重名).
//   onDelete(id)   — 详情面板"删除"按钮; id 是 proto 的 'kb<n>' 字符串.
//                    proto 已用 window.confirm 兜底确认, wrapper 不需重复提示.
export const KbPage = ({
  navigate, kbs: kbsProp, onCreate, onDelete, onUpload,
  onEdit,                    // (id, {name, desc}) => Promise — PUT /api/kb/:id
  documents: documentsProp,  // [{filename, chunks, size_bytes, created_at}] real backend list
  embeddingConfig: embeddingConfigProp,
  onDeleteDoc,               // (kbId, filename) => Promise — DELETE /api/kb/:id/documents?filename=
  onViewDoc,
  onRenameDoc,
  onUpdateChunk,
  selectedId: selectedIdProp,
  onSelectedChange,
}) => {
  const [creating, setCreating] = useState(false);
  const [form, setForm] = useState({ name: '', desc: '' });
  const [saving, setSaving] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [internalSelected, setInternalSelected] = useState('kb1');
  // controlled-vs-uncontrolled: prefer the prop when wrapper supplies it.
  const selected = selectedIdProp ?? internalSelected;
  const setSelected = (id) => {
    if (onSelectedChange) onSelectedChange(id);
    else setInternalSelected(id);
  };
  const uploadInputRef = useRef(null);

  // commit 5h Phase 1: edit-in-place state for KB metadata. We use an inline
  // form (replaces the head's title row) rather than a modal because there
  // are only 2 editable fields and the user is already focused on this card.
  const [editing, setEditing] = useState(false);
  const [editForm, setEditForm] = useState({ name: '', desc: '' });
  const [savingEdit, setSavingEdit] = useState(false);
  const [docDetail, setDocDetail] = useState(null);
  const [docLoading, setDocLoading] = useState(false);
  const [docError, setDocError] = useState('');
  const [docRename, setDocRename] = useState('');
  const [savingDocName, setSavingDocName] = useState(false);
  const [renameDocTarget, setRenameDocTarget] = useState(null);
  const [renameDocValue, setRenameDocValue] = useState('');
  const [chunkQuery, setChunkQuery] = useState('');
  const [activeChunkId, setActiveChunkId] = useState(null);
  const [lastSavedChunkId, setLastSavedChunkId] = useState(null);
  const [chunkDrafts, setChunkDrafts] = useState({});
  const [savingChunkId, setSavingChunkId] = useState(null);

  const kbs = kbsProp ?? [
    { id: 'kb1', name: '内部技术规范',   desc: '公司技术标准、开发规范、架构原则',     docs: 248, chunks: 4892, time: '2026-03-15' },
    { id: 'kb2', name: '客户案例库',      desc: '历史项目案例与客户行业实践',           docs: 132, chunks: 2104, time: '2026-03-22' },
    { id: 'kb3', name: '行业报告归档',    desc: '公开行业研究报告与白皮书',             docs: 87,  chunks: 1620, time: '2026-04-02' },
    { id: 'kb4', name: '产品文档',        desc: '产品手册、API 文档、变更日志',         docs: 56,  chunks: 980,  time: '2026-04-18' },
  ];

  const docs = [
    { name: '工业相机选型规范.pdf',    size: '1.2 MB', chunks: 24, time: '2026-04-12' },
    { name: 'YOLO-v9 部署最佳实践.md', size: '320 KB', chunks: 18, time: '2026-04-10' },
    { name: '边缘推理性能基准.xlsx',   size: '480 KB', chunks: 12, time: '2026-04-08' },
    { name: '客户调研_2026Q1.pdf',     size: '2.4 MB', chunks: 36, time: '2026-04-05' },
  ];

  // commit 5g: when wrapped (kbsProp 来自真后端), `docs` 是骗人的——后端没有
  // GET /api/kb/:id/documents 端点, 不存在"列出某 KB 内的文档"接口. 我们把
  // 真实模式下的 docs 强制清空, 让 UI 显示诚实的"上传后才会出现"状态, 而不是
  // 假装有 4 个固定文件. 后端补 endpoint 之后再切回来用真实数据.
  // commit 5h Phase 1: 后端补了 GET /api/kb/:id/documents, 用 documentsProp 替代
  // 假数据. 仍保留 standalone fallback 让 _proto_jsx/ 自给自足.
  const isWrapped = kbsProp !== undefined;
  const visibleDocs = isWrapped ? (documentsProp || []) : docs;
  const embeddingConfig = embeddingConfigProp || { model: '', sourceIdx: null };
  const embeddingModel = embeddingConfig.model || 'jina-embeddings-v5-text-small';
  const embeddingName = embeddingDisplayName(embeddingModel);
  const embeddingDim = embeddingDimension(embeddingModel);

  const cur = kbs.find(k => k.id === selected) || kbs[0];

  // commit 5e: keep `selected` in sync with the live list. When the wrapper's
  // refetch removes the currently-selected KB (after a delete) we slide
  // selection to the new first KB. Without this the right-pane would render
  // stale-selected styling on a card that no longer exists, and `cur` would
  // silently fall through to kbs[0] without the visual sidebar feedback.
  useEffect(() => {
    if (kbs.length > 0 && !kbs.find(k => k.id === selected)) {
      setSelected(kbs[0].id);
    }
  }, [kbs, selected]);

  // commit 5h Phase 1: reset edit-in-place when the active KB changes —
  // otherwise switching from KB-A (mid-edit) to KB-B would carry A's form
  // into B's detail panel, looking like a save against the wrong KB.
  useEffect(() => {
    setEditing(false);
    setEditForm({ name: '', desc: '' });
    setDocDetail(null);
    setDocError('');
    setDocRename('');
    setRenameDocTarget(null);
    setRenameDocValue('');
    setChunkQuery('');
    setActiveChunkId(null);
    setLastSavedChunkId(null);
    setChunkDrafts({});
  }, [selected]);

  const openDocDetail = async (filename) => {
    if (!cur || !onViewDoc) return;
    setDocLoading(true);
    setDocError('');
    try {
      const detail = await onViewDoc(cur.id, filename);
      setDocDetail(detail);
      setDocRename(detail?.filename || filename);
      setActiveChunkId(detail?.chunks?.[0]?.id || null);
      setChunkQuery('');
      setLastSavedChunkId(null);
      setChunkDrafts(Object.fromEntries((detail?.chunks || []).map((chunk) => [chunk.id, chunk.content || ''])));
    } catch (e) {
      setDocError(e?.response?.data?.detail || e?.message || '读取文档失败');
    } finally {
      setDocLoading(false);
    }
  };

  const renameDocument = async (filename, nextName) => {
    if (!cur || !onRenameDoc || !nextName?.trim()) return null;
    const renamed = await onRenameDoc(cur.id, filename, nextName.trim());
    if (docDetail?.filename === filename) {
      const nextDetail = { ...docDetail, filename: renamed?.filename || nextName.trim() };
      setDocDetail(nextDetail);
      setDocRename(nextDetail.filename);
    }
    return renamed;
  };

  const commitDocRename = async () => {
    if (!renameDocTarget || savingDocName) return;
    const nextName = renameDocValue.trim();
    if (!nextName) return;
    if (nextName === renameDocTarget.filename) {
      setRenameDocTarget(null);
      return;
    }
    setSavingDocName(true);
    try {
      await renameDocument(renameDocTarget.filename, nextName);
      setRenameDocTarget(null);
      setRenameDocValue('');
    } catch (e) {
    } finally {
      setSavingDocName(false);
    }
  };

  const saveChunk = async (chunkId) => {
    if (!cur || !onUpdateChunk) return;
    const content = chunkDrafts[chunkId] || '';
    setSavingChunkId(chunkId);
    try {
      const updated = await onUpdateChunk(cur.id, chunkId, content);
      setDocDetail((detail) => {
        if (!detail) return detail;
        return {
          ...detail,
          chunks: detail.chunks.map((chunk) => chunk.id === chunkId ? { ...chunk, content: updated?.content || content } : chunk),
        };
      });
      setLastSavedChunkId(chunkId);
    } finally {
      setSavingChunkId(null);
    }
  };

  const docChunks = docDetail?.chunks || [];
  const activeChunk = docChunks.find((chunk) => chunk.id === activeChunkId) || docChunks[0] || null;
  const activeChunkIndex = activeChunk ? docChunks.findIndex((chunk) => chunk.id === activeChunk.id) : -1;
  const normalizedChunkQuery = chunkQuery.trim().toLowerCase();
  const visibleDocChunks = normalizedChunkQuery
    ? docChunks.filter((chunk) => (`chunk ${chunk.chunk_index} ${chunk.content || ''}`).toLowerCase().includes(normalizedChunkQuery))
    : docChunks;
  const dirtyChunkIds = new Set(docChunks
    .filter((chunk) => (chunkDrafts[chunk.id] ?? chunk.content ?? '') !== (chunk.content ?? ''))
    .map((chunk) => chunk.id));

  // commit 5e: empty-state branch. Pre-5e the wrapper had its own bespoke
  // empty layout, but it duplicated the header + create-form CSS and forgot
  // to wire its 新建 button. Centralizing here means the wrapper just always
  // passes through ProtoKbPage; one place to maintain. The header + create
  // form are the same as the populated view; only the kb-grid swaps for an
  // empty hint card. `creating` state still works — clicking 新建 opens the
  // form even when there are 0 KBs.
  if (kbs.length === 0) {
    return (
      <div className="page">
        <div className="page-shell" style={{ maxWidth: 1400 }}>
          <div className="row" style={{ justifyContent: 'space-between', alignItems: 'flex-end', marginBottom: 24 }}>
            <div>
              <h1 className="page-title">知识库管理 <span style={{ color: 'var(--text-muted)', fontWeight: 500, fontSize: 18 }}>RAG</span></h1>
              <p className="page-subtitle">还没有任何知识库 — 创建第一个开始检索增强生成</p>
            </div>
            <button className="btn btn-primary" onClick={() => setCreating(true)}>
              <Icon name="plus" size={14} /> 新建知识库
            </button>
          </div>

          {creating && (
            <div className="card kb-create-form fade-in">
              <div className="label">新建知识库</div>
              <div className="row" style={{ gap: 12, marginTop: 10 }}>
                <input className="input" placeholder="知识库名称" value={form.name} onChange={e => setForm(f => ({ ...f, name: e.target.value }))} style={{ flex: '0 0 280px' }} disabled={saving} />
                <input className="input" placeholder="描述（可选）" value={form.desc} onChange={e => setForm(f => ({ ...f, desc: e.target.value }))} style={{ flex: 1 }} disabled={saving} />
                <button className="btn btn-ghost" onClick={() => { setCreating(false); setForm({ name: '', desc: '' }); }} disabled={saving}>取消</button>
                <button className="btn btn-primary" disabled={saving || !form.name.trim()} onClick={async () => {
                  if (!form.name.trim()) return;
                  setSaving(true);
                  try {
                    if (onCreate) await onCreate(form);
                    setCreating(false);
                    setForm({ name: '', desc: '' });
                  } catch (e) {
                    /* keep form open so user can fix and retry */
                  } finally {
                    setSaving(false);
                  }
                }}>{saving ? '保存中…' : '保存'}</button>
              </div>
            </div>
          )}

          {!creating && (
            <div className="card" style={{ padding: 48, textAlign: 'center', color: 'var(--text-tertiary)' }}>
              <Icon name="database" size={28} />
              <div className="ds-body" style={{ marginTop: 12 }}>
                点击右上角「新建知识库」开始 — 上传文档后,对话和方案生成时可以引用作为上下文.
              </div>
            </div>
          )}
        </div>
      </div>
    );
  }

  return (
    <div className="page">
      <div className="page-shell" style={{ maxWidth: 1400 }}>
        <div className="row" style={{ justifyContent: 'space-between', alignItems: 'flex-end', marginBottom: 24 }}>
          <div>
            <h1 className="page-title">知识库管理 <span style={{ color: 'var(--text-muted)', fontWeight: 500, fontSize: 18 }}>RAG</span></h1>
            <p className="page-subtitle">构建可检索的知识资产 · 在对话与生成中作为上下文</p>
          </div>
          <button className="btn btn-primary" onClick={() => setCreating(true)}>
            <Icon name="plus" size={14} /> 新建知识库
          </button>
        </div>

        {creating && (
          <div className="card kb-create-form fade-in">
            <div className="label">新建知识库</div>
            <div className="row" style={{ gap: 12, marginTop: 10 }}>
              <input className="input" placeholder="知识库名称" value={form.name} onChange={e => setForm(f => ({ ...f, name: e.target.value }))} style={{ flex: '0 0 280px' }} disabled={saving} />
              <input className="input" placeholder="描述（可选）" value={form.desc} onChange={e => setForm(f => ({ ...f, desc: e.target.value }))} style={{ flex: 1 }} disabled={saving} />
              <button className="btn btn-ghost" onClick={() => { setCreating(false); setForm({ name: '', desc: '' }); }} disabled={saving}>取消</button>
              <button className="btn btn-primary" disabled={saving || !form.name.trim()} onClick={async () => {
                if (!form.name.trim()) return;
                setSaving(true);
                try {
                  if (onCreate) await onCreate(form);
                  setCreating(false);
                  setForm({ name: '', desc: '' });
                } catch (e) {
                  /* keep form open so user can fix and retry */
                } finally {
                  setSaving(false);
                }
              }}>{saving ? '保存中…' : '保存'}</button>
            </div>
          </div>
        )}

        <div className="kb-grid">
          <div className="kb-list">
            {kbs.map(kb => (
              <div key={kb.id} className={`kb-card card ${selected === kb.id ? 'active' : ''}`} onClick={() => setSelected(kb.id)}>
                <div className="kb-card-icon">
                  <Icon name="database" size={18} />
                </div>
                <div className="kb-card-body">
                  <div className="kb-card-name">{kb.name}</div>
                  <div className="kb-card-desc">{kb.desc}</div>
                  <div className="kb-card-meta">
                    <span><Icon name="file" size={10} /> {kb.docs} 文档</span>
                    <span>·</span>
                    <span className="mono">{kb.chunks.toLocaleString()} chunks</span>
                    <span>·</span>
                    <span>{kb.time}</span>
                  </div>
                </div>
              </div>
            ))}
          </div>

          <div className="kb-detail card">
            <div className="kb-detail-head">
              {editing ? (
                /* commit 5h Phase 1: inline edit form replaces the title block.
                   On 保存: PUT /api/kb/:id with new name/desc, refetch list,
                   close form. On error wrapper alerts; we keep form open so
                   user can fix and retry (matches kb-create-form pattern). */
                <div style={{ flex: 1, display: 'flex', flexDirection: 'column', gap: 8 }}>
                  <input
                    className="input"
                    placeholder="知识库名称"
                    value={editForm.name}
                    onChange={(e) => setEditForm((f) => ({ ...f, name: e.target.value }))}
                    disabled={savingEdit}
                    autoFocus
                  />
                  <input
                    className="input"
                    placeholder="描述（可选）"
                    value={editForm.desc}
                    onChange={(e) => setEditForm((f) => ({ ...f, desc: e.target.value }))}
                    disabled={savingEdit}
                  />
                </div>
              ) : (
                <div>
                  <div className="ds-h3">{cur.name}</div>
                  <div className="ds-body-sm" style={{ color: 'var(--text-secondary)' }}>{cur.desc}</div>
                </div>
              )}
              <div className="row" style={{ gap: 6 }}>
                {editing ? (
                  <>
                    <button
                      className="btn btn-ghost btn-sm"
                      onClick={() => { setEditing(false); setEditForm({ name: '', desc: '' }); }}
                      disabled={savingEdit}
                    >取消</button>
                    <button
                      className="btn btn-primary btn-sm"
                      disabled={savingEdit || !editForm.name.trim()}
                      onClick={async () => {
                        if (!cur || !editForm.name.trim()) return;
                        setSavingEdit(true);
                        try {
                          if (onEdit) await onEdit(cur.id, { name: editForm.name.trim(), desc: editForm.desc.trim() });
                          setEditing(false);
                        } catch (e) {
                          /* keep form open on error */
                        } finally {
                          setSavingEdit(false);
                        }
                      }}
                    >
                      <Icon name="check" size={12} /> {savingEdit ? '保存中…' : '保存'}
                    </button>
                  </>
                ) : (
                  <>
                    {/* commit 5h Phase 1: 编辑按钮 wired to PUT /api/kb/:id.
                        无 wrapper (standalone demo) 时降级 disabled, 因为没人收 onEdit. */}
                    <button
                      className="btn btn-subtle btn-sm"
                      disabled={!onEdit}
                      title={onEdit ? '编辑名称与描述' : '编辑功能需要 wrapper'}
                      onClick={() => {
                        if (!cur) return;
                        setEditForm({ name: cur.name || '', desc: cur.desc || '' });
                        setEditing(true);
                      }}
                    >
                      <Icon name="edit" size={12} /> 编辑
                    </button>
                    <button className="btn btn-danger btn-sm" onClick={async () => {
                      if (!cur) return;
                      if (!window.confirm(`确定删除知识库「${cur.name}」？此操作不可撤销，所有文档与向量都会被清除。`)) return;
                      await onDelete?.(cur.id);
                    }}><Icon name="trash" size={12} /> 删除</button>
                  </>
                )}
              </div>
            </div>

            <div className="kb-stats">
              <div className="kb-stat"><div className="kb-stat-num">{cur.docs}</div><div className="kb-stat-label">文档</div></div>
              <div className="kb-stat"><div className="kb-stat-num mono">{cur.chunks.toLocaleString()}</div><div className="kb-stat-label">分块</div></div>
              <div className="kb-stat"><div className="kb-stat-num mono">{embeddingDim}</div><div className="kb-stat-label">向量维度</div></div>
              <div className="kb-stat"><div className="kb-stat-num" title={embeddingModel}>{embeddingName}</div><div className="kb-stat-label">嵌入模型</div></div>
            </div>

            <input
              ref={uploadInputRef}
              type="file"
              multiple
              style={{ display: 'none' }}
              accept=".pdf,.doc,.docx,.xls,.xlsx,.txt,.md,.csv,.json"
              onChange={async (e) => {
                const picked = Array.from(e.target.files || []);
                e.target.value = '';
                if (!picked.length || !cur) return;
                setUploading(true);
                try {
                  await onUpload?.(cur.id, picked);
                } finally {
                  setUploading(false);
                }
              }}
            />
            <div
              className="kb-upload"
              onDragOver={(e) => { e.preventDefault(); }}
              onDrop={async (e) => {
                e.preventDefault();
                const dropped = Array.from(e.dataTransfer.files || []);
                if (!dropped.length || !cur) return;
                setUploading(true);
                try {
                  await onUpload?.(cur.id, dropped);
                } finally {
                  setUploading(false);
                }
              }}
            >
              <Icon name="arrow-up" size={18} />
              <div>
                <div className="ds-ui-sm">{uploading ? '正在上传并向量化…' : '拖拽文件至此或点击上传'}</div>
                <div className="ds-meta">支持 PDF · Word · Excel · TXT · MD · 单文件 ≤ 50MB</div>
              </div>
              <button className="btn btn-primary btn-sm" style={{ marginLeft: 'auto' }} disabled={uploading} onClick={() => uploadInputRef.current?.click()}>
                {uploading ? '处理中…' : '选择文件'}
              </button>
            </div>

            <div className="label" style={{ marginTop: 24, marginBottom: 10 }}>
              文档列表 · {visibleDocs.length}{isWrapped && cur && ` (KB 共 ${cur.docs} 文档)`}
            </div>
            <div className="kb-doc-list">
              {visibleDocs.length === 0 ? (
                <div style={{ padding: '24px 12px', textAlign: 'center', color: 'var(--text-tertiary)', fontSize: 13 }}>
                  {isWrapped
                    ? '上传文档后会自动 chunk + 向量化, 出现在这里'
                    : '此处为 standalone 演示数据,真实数据由 wrapper 注入'}
                </div>
              ) : visibleDocs.map((d, i) => {
                /* commit 5h Phase 1: 兼容 mock 与真后端两种 schema.
                   mock: {name, size:'1.2 MB', chunks, time}
                   real: {filename, size_bytes, chunks, created_at} */
                const filename = d.filename || d.name || '(未命名文档)';
                const chunks = d.chunks ?? 0;
                const sizeLabel = d.size || (d.size_bytes != null ? formatBytes(d.size_bytes) : '');
                const timeLabel = d.time || (d.created_at ? String(d.created_at).slice(0, 10) : '');
                return (
                  <div key={filename + ':' + i} className="kb-doc-row">
                    <Icon name="file-text" size={14} style={{ color: 'var(--text-tertiary)' }} />
                    <span className="kb-doc-name">{filename}</span>
                    <span className="kb-doc-meta mono">{sizeLabel}</span>
                    <span className="kb-doc-meta">{chunks} 块</span>
                    <span className="kb-doc-meta">{timeLabel}</span>
                    <button
                      className="btn-icon-ghost"
                      disabled={!onViewDoc || !isWrapped || docLoading}
                      title={onViewDoc && isWrapped ? '查看/编辑' : '需要 wrapper'}
                      onClick={() => openDocDetail(filename)}
                    >
                      <Icon name="edit" size={13} />
                    </button>
                    <button
                      className="btn-icon-ghost"
                      disabled={!onRenameDoc || !isWrapped}
                      title={onRenameDoc && isWrapped ? '重命名' : '需要 wrapper'}
                      onClick={() => {
                        if (!onRenameDoc || !cur) return;
                        setRenameDocTarget({ filename });
                        setRenameDocValue(filename);
                      }}
                    >
                      <Icon name="file" size={13} />
                    </button>
                    {/* commit 5h Phase 1: per-doc delete via DELETE /api/kb/:id/documents?filename=
                        Standalone demo (no onDeleteDoc) → disabled with hint. */}
                    <button
                      className="btn-icon-ghost"
                      disabled={!onDeleteDoc || !isWrapped}
                      title={onDeleteDoc && isWrapped ? '删除该文档 (清除其所有 chunks)' : '需要 wrapper'}
                      onClick={async () => {
                        if (!onDeleteDoc || !cur) return;
                        if (!window.confirm(`删除文档「${filename}」？该文档的 ${chunks} 个分块全部清除,此操作不可撤销。`)) return;
                        await onDeleteDoc(cur.id, filename);
                      }}
                    >
                      <Icon name="trash" size={13} />
                    </button>
                  </div>
                );
              })}
            </div>
            {docLoading && (
              <div className="kb-doc-editor">
                <div className="ds-ui-sm">正在读取文档内容…</div>
              </div>
            )}
            {docError && (
              <div className="login-error" style={{ marginTop: 12 }}>
                <Icon name="alert-circle" size={13} /> {docError}
              </div>
            )}
            {docDetail && (
              <div className="kb-doc-editor kb-doc-workbench">
                <div className="kb-doc-editor-head">
                  <div className="kb-doc-title-block">
                    <div className="label">文档编辑工作台</div>
                    <div className="ds-meta">{docDetail.filename} · {docChunks.length} 个分块 · 保存分块会重新生成向量</div>
                  </div>
                  <div className="kb-doc-toolbar">
                    <span className={`kb-save-state ${dirtyChunkIds.size ? 'dirty' : lastSavedChunkId ? 'saved' : ''}`}>
                      {dirtyChunkIds.size ? `${dirtyChunkIds.size} 个未保存` : lastSavedChunkId ? '已保存' : '无修改'}
                    </span>
                    <button className="btn btn-ghost btn-sm" onClick={() => setDocDetail(null)}>关闭</button>
                  </div>
                </div>
                <div className="kb-doc-rename">
                  <input
                    className="input"
                    value={docRename}
                    onChange={(e) => setDocRename(e.target.value)}
                    disabled={savingDocName}
                  />
                  <button
                    className="btn btn-subtle btn-sm"
                    disabled={savingDocName || !docRename.trim() || docRename.trim() === docDetail.filename}
                    onClick={async () => {
                      setSavingDocName(true);
                      try {
                        await renameDocument(docDetail.filename, docRename);
                      } finally {
                        setSavingDocName(false);
                      }
                    }}
                  >
                    {savingDocName ? '保存中…' : '保存名称'}
                  </button>
                </div>
                <div className="kb-workbench-grid">
                  <aside className="kb-doc-sidebar">
                    <div className="kb-sidebar-head">
                      <div className="label">分块导航</div>
                      <span className="mono">{visibleDocChunks.length}/{docChunks.length}</span>
                    </div>
                    <div className="kb-chunk-search">
                      <Icon name="search" size={13} />
                      <input
                        value={chunkQuery}
                        onChange={(e) => setChunkQuery(e.target.value)}
                        placeholder="搜索分块"
                      />
                    </div>
                    <div className="kb-chunk-nav">
                      {visibleDocChunks.length === 0 ? (
                        <div className="kb-chunk-empty">没有匹配的分块</div>
                      ) : visibleDocChunks.map((chunk) => {
                        const draft = chunkDrafts[chunk.id] ?? chunk.content ?? '';
                        return (
                          <button
                            key={chunk.id}
                            className={`kb-chunk-nav-item ${activeChunk?.id === chunk.id ? 'active' : ''}`}
                            onClick={() => setActiveChunkId(chunk.id)}
                          >
                            <span className="mono">#{chunk.chunk_index}</span>
                            <span>{draft.slice(0, 42) || '空白分块'}</span>
                            {dirtyChunkIds.has(chunk.id) && <em>未保存</em>}
                          </button>
                        );
                      })}
                    </div>
                  </aside>
                  <main className="kb-doc-main">
                    {activeChunk ? (
                      <div className="kb-chunk-card active">
                        <div className="kb-chunk-head">
                          <div>
                            <div className="label">当前分块</div>
                            <div className="ds-meta">Chunk #{activeChunk.chunk_index} · 第 {activeChunkIndex + 1}/{docChunks.length} 块</div>
                          </div>
                          <button
                            className="btn btn-primary btn-sm"
                            disabled={savingChunkId === activeChunk.id || !(chunkDrafts[activeChunk.id] || '').trim()}
                            onClick={() => saveChunk(activeChunk.id)}
                          >
                            {savingChunkId === activeChunk.id ? '保存中…' : '保存分块'}
                          </button>
                        </div>
                        <div className="kb-chunk-actions">
                          <button
                            className="btn btn-ghost btn-sm"
                            disabled={activeChunkIndex <= 0}
                            onClick={() => setActiveChunkId(docChunks[activeChunkIndex - 1]?.id)}
                          >上一块</button>
                          <button
                            className="btn btn-ghost btn-sm"
                            disabled={activeChunkIndex < 0 || activeChunkIndex >= docChunks.length - 1}
                            onClick={() => setActiveChunkId(docChunks[activeChunkIndex + 1]?.id)}
                          >下一块</button>
                          {dirtyChunkIds.has(activeChunk.id) && <span className="kb-dirty-pill">未保存</span>}
                        </div>
                      <textarea
                        className="textarea kb-chunk-textarea"
                          value={chunkDrafts[activeChunk.id] ?? activeChunk.content ?? ''}
                          onChange={(e) => setChunkDrafts((drafts) => ({ ...drafts, [activeChunk.id]: e.target.value }))}
                      />
                      </div>
                    ) : (
                      <div className="kb-chunk-empty">请选择左侧分块</div>
                    )}
                  </main>
                </div>
              </div>
            )}
          </div>
        </div>
      </div>
      {renameDocTarget && (
        <div className="modal-overlay" onClick={() => { if (!savingDocName) setRenameDocTarget(null); }}>
          <div className="modal" onClick={e => e.stopPropagation()}>
            <div className="modal-head">
              <div className="modal-title"><Icon name="edit" size={14} /> 重命名文档</div>
              <button className="btn-icon-ghost" onClick={() => setRenameDocTarget(null)} disabled={savingDocName}>
                <Icon name="x" size={14} />
              </button>
            </div>
            <div className="modal-body">
              <label className="modal-label">文档名称</label>
              <input
                className="input"
                autoFocus
                disabled={savingDocName}
                value={renameDocValue}
                onChange={e => setRenameDocValue(e.target.value)}
                onKeyDown={e => {
                  if (e.key === 'Enter' && renameDocValue.trim() && !savingDocName) commitDocRename();
                  if (e.key === 'Escape' && !savingDocName) setRenameDocTarget(null);
                }}
              />
              <div className="modal-hint">修改后会同步更新该文档下所有分块的来源名称</div>
            </div>
            <div className="modal-foot">
              <button className="btn btn-ghost" onClick={() => setRenameDocTarget(null)} disabled={savingDocName}>取消</button>
              <button className="btn btn-primary" disabled={savingDocName || !renameDocValue.trim()} onClick={commitDocRename}>
                <Icon name="check" size={13} /> {savingDocName ? '保存中…' : '保存'}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
};

// =========================================================================
// Skills Page
// =========================================================================
// commit 2 wiring: src/pages/SkillsPage.jsx passes adapted /api/skills data.
// commit 5h Phase 1: 编辑 / 试运行 callback props (optional — standalone falls
// back to disabled). Edit modal lives in the WRAPPER, not the proto, because
// it needs to fetch GET /api/skills/:id for the prompt body lazily.
//   onEdit(skill)  — wrapper opens modal, fetches detail, PUT on submit
//   onTest(skill)  — wrapper navigates to /chat/new?skill=:id (chat already
//                    accepts skillId in POST /api/chat/send body)
export const SkillsPage = ({ navigate, skillId, skills: skillsProp, skillDetails = {}, onSelectedChange, onEdit, onTest, onOpenRef, onDelete }) => {
  const [search, setSearch] = useState('');
  const [selected, setSelected] = useState(skillId || 'industry-analyst');
  // 复制反馈: 哪个按钮触发了复制 ('id' | 'md' | ''). 1.5s 后自动清空.
  // 用 copyTextToClipboard 兜底 HTTP (生产) 下 navigator.clipboard 不可用的情况.
  const [copyFlash, setCopyFlash] = useState('');
  const handleCopy = useCallback(async (kind, text) => {
    const ok = await copyTextToClipboard(text);
    setCopyFlash(ok ? kind : 'fail');
    setTimeout(() => setCopyFlash(''), 1500);
  }, []);

  const skills = skillsProp ?? [
    { id: 'industry-analyst', name: '行业分析师',  desc: '深度行业研究、市场规模分析、竞品对比', refs: 12, uses: 248, time: '2026-04-20', cached: true },
    { id: 'tech-architect',   name: '技术架构师',  desc: '架构设计、技术选型、性能与可扩展性',   refs: 18, uses: 192, time: '2026-04-18', cached: true },
    { id: 'pm-strategist',    name: '产品策略',    desc: '产品定位、路线图、需求优先级',          refs: 8,  uses: 156, time: '2026-04-15', cached: false },
    { id: 'data-analyst',     name: '数据分析师',  desc: '统计建模、可视化、A/B 测试',           refs: 15, uses: 134, time: '2026-04-12', cached: true },
    { id: 'ux-researcher',    name: '用户研究',    desc: '用户访谈、问卷设计、行为分析',          refs: 6,  uses: 89,  time: '2026-04-08', cached: false },
    { id: 'ppt-generator',    name: 'PPT 生成',    desc: '基于结构化输入自动生成幻灯片',          refs: 4,  uses: 67,  time: '2026-04-05', cached: true },
    { id: 'risk-assessor',    name: '风险评估',    desc: '项目风险识别、量化、应对策略',          refs: 10, uses: 52,  time: '2026-04-02', cached: false },
  ];
  const filtered = skills.filter(s => !search || s.name.includes(search) || s.id.includes(search) || s.desc.includes(search));
  const cur = skills.find(s => s.id === selected) || skills[0];
  useEffect(() => {
    if (skillId) setSelected(skillId);
    else if (skills.length && !skills.some((s) => s.id === selected)) setSelected(skills[0].id);
  }, [skillId, skills, selected]);
  const cacheHit = skills.filter(s => s.cached).length;
  const curDetail = cur ? skillDetails[cur.id] : null;
  if (!cur) {
    return (
      <div className="skills-app">
        <aside className="skills-sidebar">
          <div className="skills-sidebar-head">
            <button className="btn-icon-ghost" onClick={() => navigate('/')}><Icon name="arrow-left" size={14} /></button>
            <h2 className="skills-sidebar-title">技能管理</h2>
          </div>
        </aside>
        <main className="skills-detail scroll">
          <div className="skills-detail-shell">
            <div className="card" style={{ padding: 32, color: 'var(--text-tertiary)' }}>
              暂无可用技能定义。
            </div>
          </div>
        </main>
      </div>
    );
  }

  const skillMd = curDetail?.prompt || `# ${cur.name}

你是一位资深的${cur.name}，擅长${cur.desc}。

## 核心能力
- 系统化拆解复杂问题
- 基于数据驱动的洞察
- 输出结构化、可执行的建议

## 工作流程
1. 理解上下文 — 充分阅读用户输入与附件
2. 信息检索 — 在必要时调用联网工具与知识库
3. 分析推理 — 结合行业框架（如 SWOT、波特五力）展开
4. 输出方案 — Markdown 结构化呈现，含图表建议

## 输出要求
- 总分总结构
- 数据来源标注
- 关键术语首次使用时给出英文`;
  const refs = curDetail?.references || [];
  const frontmatter = curDetail?.frontmatter || `---
name: ${cur.id}
version: 1.4.2
model_hints: [claude-sonnet-4.5, claude-opus-4]
tools: [web_search, fetch_url, list_skills]
cache_ttl: 86400
---`;

  return (
    <div className="skills-app">
      <aside className="skills-sidebar">
        <div className="skills-sidebar-head">
          <button className="btn-icon-ghost" onClick={() => navigate('/')}><Icon name="arrow-left" size={14} /></button>
          <h2 className="skills-sidebar-title">技能管理</h2>
        </div>
        <div className="skills-stats">
          <div className="skills-stat-pill"><span className="mono">{skills.length}</span> 个技能</div>
          <div className="skills-stat-pill success"><span className="dot success" /><span className="mono">{cacheHit}</span> 缓存命中</div>
        </div>
        <div className="search-box" style={{ margin: '0 16px 12px' }}>
          <Icon name="search" size={13} />
          <input placeholder="搜索技能名 / ID / 描述" value={search} onChange={e => setSearch(e.target.value)} />
        </div>
        <div className="skills-list scroll">
          {filtered.map(s => (
            <div key={s.id} className={`skill-row ${selected === s.id ? 'active' : ''}`} onClick={() => { setSelected(s.id); onSelectedChange?.(s.id); }}>
              <div className="skill-row-icon"><Icon name="zap" size={13} /></div>
              <div className="skill-row-text">
                <div className="skill-row-name">{s.name} {s.cached && <span className="dot success" style={{ display: 'inline-block', marginLeft: 4 }} />}</div>
                <div className="skill-row-id mono">{s.id}</div>
              </div>
              <div className="skill-row-meta">
                <span className="mono">{Number(s.refs) > 0 ? `${s.refs} 资料` : '无资料'}</span>
              </div>
            </div>
          ))}
        </div>
      </aside>

      <main className="skills-detail scroll">
        <div className="skills-detail-shell">
          <div className="skills-detail-head">
            <div className="row" style={{ gap: 14 }}>
              <div className="skills-detail-icon"><Icon name="zap" size={22} /></div>
              <div>
                <div className="row" style={{ gap: 8, alignItems: 'center' }}>
                  <h1 className="ds-h1" style={{ margin: 0 }}>{cur.name}</h1>
                  {cur.cached && <span className="chip success"><span className="dot success" /> 缓存命中</span>}
                </div>
                <div className="row" style={{ gap: 8, marginTop: 6, color: 'var(--text-tertiary)' }}>
                  <span className="mono" style={{ fontSize: 12 }}>{cur.id}</span>
                  <button
                    className="btn-icon-ghost"
                    title={copyFlash === 'id' ? '已复制' : (copyFlash === 'fail' ? '复制失败' : '复制技能 ID')}
                    onClick={() => handleCopy('id', cur.id)}
                  >
                    <Icon name={copyFlash === 'id' ? 'check' : 'copy'} size={11} />
                  </button>
                  {copyFlash === 'id' && <span className="ds-body-sm" style={{ color: 'var(--success, #15803d)' }}>已复制</span>}
                </div>
              </div>
            </div>
            <div className="row" style={{ gap: 6 }}>
              {/* commit 5h Phase 1: 编辑 wired to onEdit (wrapper opens modal,
                  fetches detail, PUT /api/skills/:id on submit). 试运行 wired
                  to onTest (wrapper navigates to /chat/new?skill=:id). Both
                  fall back to disabled when no wrapper is supplying callbacks. */}
              <button
                className="btn btn-subtle btn-sm"
                disabled={!onEdit}
                title={onEdit ? '编辑 SKILL.md' : '编辑功能需要 wrapper'}
                onClick={() => onEdit?.(cur)}
              >
                <Icon name="edit" size={12} /> 编辑
              </button>
              <button
                className="btn btn-subtle btn-sm"
                disabled={!onTest}
                title={onTest ? '在新对话中试用此技能' : '试运行需要 wrapper'}
                onClick={() => onTest?.(cur)}
              >
                <Icon name="play" size={12} /> 试运行
              </button>
              {/* 2026-05-12: 删除按钮. wrapper 负责弹出"输入 skill_id 确认"的模态
                  + DELETE /api/skills/:id + 导航到默认 skill. proto 自己不调 API,
                  也不弹 window.confirm — 那种交互对不可逆操作太弱. */}
              <button
                className="btn btn-danger btn-sm"
                disabled={!onDelete}
                title={onDelete ? '删除技能 (不可逆)' : '删除功能需要 wrapper'}
                onClick={() => onDelete?.(cur)}
              >
                <Icon name="trash" size={12} /> 删除
              </button>
            </div>
          </div>

          <p className="ds-body" style={{ color: 'var(--text-secondary)' }}>{cur.desc}</p>

          <div className="skills-meta-grid">
            <div className="skills-meta-cell"><div className="label">更新时间</div><div className="ds-ui-sm">{cur.time}</div></div>
            <div className="skills-meta-cell"><div className="label">参考文件</div><div className="ds-ui-sm mono">{cur.refs}</div></div>
            <div className="skills-meta-cell"><div className="label">使用次数</div><div className="ds-ui-sm mono">{cur.uses}</div></div>
            <div className="skills-meta-cell"><div className="label">缓存状态</div><div className="ds-ui-sm">{cur.cached ? '✓ 已命中' : '未缓存'}</div></div>
          </div>

          <div className="skills-section">
            <div className="skills-section-head">
              <div className="label">SKILL.md</div>
              <div className="row" style={{ gap: 8, alignItems: 'center' }}>
                {copyFlash === 'md' && <span className="ds-body-sm" style={{ color: 'var(--success, #15803d)' }}>已复制</span>}
                {copyFlash === 'fail' && <span className="ds-body-sm" style={{ color: 'var(--danger, #b42318)' }}>复制失败</span>}
                <button
                  className="btn-ghost-mini"
                  title={copyFlash === 'md' ? '已复制' : '复制 SKILL.md 内容'}
                  onClick={() => handleCopy('md', skillMd)}
                >
                  <Icon name={copyFlash === 'md' ? 'check' : 'copy'} size={11} />
                </button>
              </div>
            </div>
            <pre className="skills-md mono">{skillMd}</pre>
          </div>

          <div className="skills-section">
            <div className="skills-section-head">
              <div className="label">References · {cur.refs}</div>
              {!refs.length && cur.refs > 0 && (
                <span className="ds-body-sm" style={{ color: 'var(--text-tertiary)' }}>加载中…</span>
              )}
            </div>
            <div className="skills-refs">
              {/* 2026-05-12: refs 行原本是纯展示, 用户报告"无法查看 / 编辑". 现在:
                  - 真实 refs (来自 wrapper GET /api/skills/:id) 整行可点击 → onOpenRef('view')
                    旁边 "编辑" 小按钮 → onOpenRef('edit')
                  - 占位 refs (cur.refs > 0 但 detail 还没加载完, 或 standalone 模式)
                    不绑事件, 也不显示"编辑"按钮, 避免点了没反应的体验. */}
              {(refs.length ? refs.slice(0, 12) : Array.from({ length: Math.min(cur.refs, 6) }).map((_, i) => ({
                name: `references/${cur.id}-${['framework', 'examples', 'data-source', 'rubric', 'glossary', 'history'][i]}.md`,
                size: [3, 8, 12, 4, 6, 9][i] * 1024,
                _placeholder: true,
              }))).map((ref, i) => {
                const isReal = !ref._placeholder && onOpenRef;
                return (
                  <div
                    key={`${ref.name}-${i}`}
                    className={`skills-ref-row${isReal ? ' clickable' : ''}`}
                    onClick={isReal ? () => onOpenRef(cur, ref, 'view') : undefined}
                    role={isReal ? 'button' : undefined}
                    tabIndex={isReal ? 0 : undefined}
                    onKeyDown={isReal ? (e) => { if (e.key === 'Enter') onOpenRef(cur, ref, 'view'); } : undefined}
                    title={isReal ? '点击查看内容' : undefined}
                  >
                    <Icon name="file-text" size={12} style={{ color: 'var(--text-tertiary)' }} />
                    <span className="mono">{ref.name}</span>
                    <span className="muted" style={{ marginLeft: 'auto', fontSize: 11 }}>{Math.ceil((ref.size || 0) / 1024)} KB</span>
                    {isReal && (
                      <button
                        className="btn-ghost-mini"
                        title="编辑"
                        onClick={(e) => { e.stopPropagation(); onOpenRef(cur, ref, 'edit'); }}
                      >
                        <Icon name="edit" size={11} />
                      </button>
                    )}
                  </div>
                );
              })}
            </div>
          </div>

          <div className="skills-section">
            <div className="skills-section-head">
              <div className="label">Frontmatter</div>
            </div>
            <pre className="skills-md mono" style={{ maxHeight: 140 }}>{frontmatter}</pre>
          </div>
        </div>
      </main>
    </div>
  );
};

// =========================================================================
// Share Page
// =========================================================================
export const SharePage = ({ navigate, token }) => {
  return (
    <div className="share-page">
      <div className="share-topbar">
        <div className="share-topbar-left">
          <div className="share-brand">
            <div className="share-logo"><Icon name="sparkles" size={13} /></div>
            <span>新视界 Agent</span>
          </div>
          <span className="chip accent"><Icon name="layers" size={11} /> 实施方案</span>
          <span className="share-input-summary">智能制造质检系统方案设计</span>
        </div>
        <div className="row" style={{ gap: 8 }}>
          <span className="chip"><Icon name="clock" size={11} /> 24h 内有效</span>
          <button className="btn btn-primary btn-sm" onClick={() => navigate('/login')}>
            登录 / 注册 <Icon name="arrow-right" size={12} />
          </button>
        </div>
      </div>
      <div className="share-body">
        <div className="share-content card">
          <div className="result-iframe-mock">
            <h2 className="ds-h2" style={{ marginBottom: 8 }}>制造业 AI 质检系统 — 实施方案</h2>
            <p className="ds-body" style={{ color: 'var(--text-secondary)', marginTop: 0 }}>本方案由新视界 Agent 自动生成，分享链接：share/{token?.slice(0,8) || 'k7f2a9c1'}</p>
            <div className="result-arch-grid">
              {['数据采集层', '模型训练层', '推理部署层', '运维迭代层'].map((n, i) => (
                <div key={i} className="arch-block">
                  <div className="arch-block-num">{String(i + 1).padStart(2, '0')}</div>
                  <div className="arch-block-name">{n}</div>
                </div>
              ))}
            </div>
            <div style={{ marginTop: 24 }}>
              <div className="label">第一阶段 · 概念验证 (4 周)</div>
              <ul className="ds-body" style={{ color: 'var(--text-secondary)', paddingLeft: 18 }}>
                <li>选定 1-2 类典型缺陷，采集 ≥ 5000 张样本</li>
                <li>基于 YOLO-v9 完成基线模型训练，达成 mAP ≥ 0.85</li>
                <li>边缘端 Jetson Orin 部署，端到端延迟 ≤ 50ms</li>
              </ul>
              <div className="label" style={{ marginTop: 16 }}>第二阶段 · 试点 (8 周)</div>
              <ul className="ds-body" style={{ color: 'var(--text-secondary)', paddingLeft: 18 }}>
                <li>扩展至 10 条产线，引入主动学习闭环</li>
                <li>建立误检回流通道与人工复核机制</li>
                <li>关键指标：漏检率 ≤ 0.5%，误检率 ≤ 3%</li>
              </ul>
            </div>
          </div>
        </div>
      </div>
    </div>
  );
};
