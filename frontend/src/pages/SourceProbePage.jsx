// src/pages/SourceProbePage.jsx — commit 6 wiring (admin only)
//
// Replaces the proto's mock probe form with real configured-source visibility
// plus admin-only source testing backed by /api/sources/list-models and /test.
//
// What this page shows: the current ACTIVE upstream LLM providers (idx,
// name, url, available models, capability flags). Useful for ops to verify
// that a new .env config landed without leaking keys.
//
import { useState } from 'react';
import { useNavigate } from 'react-router-dom';
import api from '../api/client.js';
import { useApi, ApiLoadingShell, ApiErrorShell } from '../hooks/useApi.jsx';
import Icon from '../components/Icon.jsx';
import AdminNav from '../components/AdminNav.jsx';
import { buildSourceProbePayload, formatRecommendedEnv, summarizeProbeReport } from '../utils/sourceProbeAdapters.js';

export default function SourceProbePage() {
  const navigate = useNavigate();
  // R10c (2026-05-08): xinjianya/BlazeAI/ZAPI 等老 source 已全部撤掉, 生产 4 个 source
  // 全是 SiliconFlow. 默认值同步为当前生产实际在用的配置, 防止管理员开页面看到死配置
  // 直接 click "list models" 立刻 401 失败.
  const [form, setForm] = useState({
    name: 'siliconflow',
    baseUrl: 'https://api.siliconflow.cn/v1',
    apiKey: '',
    models: 'Pro/zai-org/GLM-5.1\ndeepseek-ai/DeepSeek-V4-Flash\nPro/moonshotai/Kimi-K2.6\nBAAI/bge-m3',
    maxModels: 8,
    maxConcurrency: 3,
    chatTimeoutSec: 30,
    toolTimeoutSec: 60,
    skipToolIfChatFails: true,
  });
  const [listing, setListing] = useState(null);
  const [probeReport, setProbeReport] = useState(null);
  const [busy, setBusy] = useState('');
  const [probeError, setProbeError] = useState('');
  const { data, loading, error, refetch } = useApi(
    () => api.get('/sources/configured').then((r) => r.data),
    []
  );

  async function handleListModels() {
    setProbeError('');
    setBusy('list');
    try {
      const payload = buildSourceProbePayload(form);
      const { data: res } = await api.post('/sources/list-models', {
        baseUrl: payload.baseUrl,
        apiKey: payload.apiKey,
      });
      setListing(res);
      if (res?.models?.length) {
        setForm((f) => ({
          ...f,
          models: res.models.slice(0, Number(f.maxModels) || 8).map((m) => m.id).join('\n'),
        }));
      }
    } catch (e) {
      setProbeError(e?.response?.data?.detail || e?.message || '模型列表获取失败');
    } finally {
      setBusy('');
    }
  }

  async function handleTestSource() {
    setProbeError('');
    setBusy('test');
    try {
      const payload = buildSourceProbePayload(form);
      const { data: res } = await api.post('/sources/test', payload, { timeout: 600000 });
      setProbeReport(res);
    } catch (e) {
      setProbeError(e?.response?.data?.detail || e?.message || '源测试失败');
    } finally {
      setBusy('');
    }
  }

  if (loading && !data) return <ApiLoadingShell title="源探测 · 已配置源" subtitle="加载 .env 源配置" />;
  if (error   && !data) return <ApiErrorShell title="源探测" error={error} onRetry={refetch} />;

  const sources = data?.sources || [];
  const probeSummary = summarizeProbeReport(probeReport);

  return (
    <div className="page">
      <div className="page-shell" style={{ maxWidth: 1200 }}>
        <AdminNav />
        <div className="row" style={{ justifyContent: 'space-between', alignItems: 'flex-end', marginBottom: 24 }}>
          <div>
            <div className="ds-label" style={{ marginBottom: 6 }}>ADMIN · 运维</div>
            <h1 className="page-title">源探测 / Source Probe</h1>
            <p className="page-subtitle">已加载的上游 LLM 源（来自 .env，密钥不显示）</p>
          </div>
          <div className="row" style={{ gap: 8 }}>
            <button className="btn btn-subtle btn-sm" onClick={() => refetch()}>
              <Icon name="refresh" size={12} /> 刷新
            </button>
          </div>
        </div>

        {sources.length === 0 ? (
          <div className="card" style={{ padding: 32, textAlign: 'center', color: 'var(--text-tertiary)' }}>
            <Icon name="alert-circle" size={20} />
            <div className="ds-body" style={{ marginTop: 8 }}>
              没有配置任何上游源 — 检查 backend/.env 的 API_SOURCES 字段
            </div>
          </div>
        ) : (
          <div style={{ display: 'grid', gap: 12 }}>
            {sources.map((s) => (
              <div key={s.idx} className="card" style={{ padding: 18 }}>
                <div className="row" style={{ gap: 8, alignItems: 'baseline', marginBottom: 8 }}>
                  <span className="chip">#{s.idx}</span>
                  <span className="ds-h3" style={{ margin: 0 }}>{s.name}</span>
                  <span className="mono" style={{ color: 'var(--text-tertiary)', fontSize: 12 }}>
                    {s.url}
                  </span>
                </div>

                <div className="row" style={{ gap: 6, flexWrap: 'wrap', marginBottom: 8 }}>
                  {s.has_alias_table  && <span className="chip success"><Icon name="check" size={10} /> alias 表</span>}
                  {s.has_extra_body   && <span className="chip"><Icon name="settings" size={10} /> extra_body</span>}
                  {(s.responses_models || []).length > 0 && (
                    <span className="chip"><Icon name="zap" size={10} /> Responses API · {s.responses_models.length}</span>
                  )}
                  {(s.completion_tokens_models || []).length > 0 && (
                    <span className="chip"><Icon name="hash" size={10} /> max_completion_tokens · {s.completion_tokens_models.length}</span>
                  )}
                </div>

                <div className="ds-label" style={{ marginBottom: 4 }}>支持的模型 · {s.models?.length || 0}</div>
                <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                  {(s.models || []).map((m) => (
                    <code key={m} className="ds-code" style={{ fontSize: 11 }}>{m}</code>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}

        <div className="card" style={{ marginTop: 24, padding: 18 }}>
          <div className="row" style={{ justifyContent: 'space-between', gap: 12, marginBottom: 14 }}>
            <div>
              <div className="ds-h3">测试新源</div>
              <div className="ds-meta">密钥只随本次请求发送到后端，不会展示在推荐配置中。</div>
            </div>
            <div className="row" style={{ gap: 8 }}>
              <button className="btn btn-subtle btn-sm" disabled={busy || !form.baseUrl || !form.apiKey} onClick={handleListModels}>
                <Icon name={busy === 'list' ? 'loader' : 'search'} size={12} style={busy === 'list' ? { animation: 'spin 1s linear infinite' } : undefined} /> 列模型
              </button>
              <button className="btn btn-primary btn-sm" disabled={busy || !form.baseUrl || !form.apiKey} onClick={handleTestSource}>
                <Icon name={busy === 'test' ? 'loader' : 'zap'} size={12} style={busy === 'test' ? { animation: 'spin 1s linear infinite' } : undefined} /> 开始测试
              </button>
            </div>
          </div>

          <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr', gap: 12 }}>
            <input className="input" placeholder="源名称" value={form.name} onChange={(e) => setForm((f) => ({ ...f, name: e.target.value }))} />
            <input className="input" placeholder="Base URL，例如 https://example.com/v1" value={form.baseUrl} onChange={(e) => setForm((f) => ({ ...f, baseUrl: e.target.value }))} />
            <input className="input" placeholder="API Key" type="password" value={form.apiKey} onChange={(e) => setForm((f) => ({ ...f, apiKey: e.target.value }))} />
            <input className="input" placeholder="最多测试模型数" type="number" min="1" max="30" value={form.maxModels} onChange={(e) => setForm((f) => ({ ...f, maxModels: e.target.value }))} />
            <textarea className="input" placeholder="指定模型（逗号或换行分隔；留空则自动选取）" value={form.models} onChange={(e) => setForm((f) => ({ ...f, models: e.target.value }))} style={{ minHeight: 94, gridColumn: '1 / -1' }} />
            <input className="input" placeholder="并发数" type="number" min="1" max="8" value={form.maxConcurrency} onChange={(e) => setForm((f) => ({ ...f, maxConcurrency: e.target.value }))} />
            <input className="input" placeholder="Chat 超时秒数" type="number" min="5" max="120" value={form.chatTimeoutSec} onChange={(e) => setForm((f) => ({ ...f, chatTimeoutSec: e.target.value }))} />
            <input className="input" placeholder="工具调用超时秒数" type="number" min="10" max="180" value={form.toolTimeoutSec} onChange={(e) => setForm((f) => ({ ...f, toolTimeoutSec: e.target.value }))} />
            <label className="modal-checkbox" style={{ alignSelf: 'center' }}>
              <input type="checkbox" checked={form.skipToolIfChatFails} onChange={(e) => setForm((f) => ({ ...f, skipToolIfChatFails: e.target.checked }))} />
              <span>聊天探测失败时跳过工具探测</span>
            </label>
          </div>

          {probeError && <div className="login-error" style={{ marginTop: 12 }}>{probeError}</div>}
          {listing && (
            <div style={{ marginTop: 14 }}>
              <div className="ds-label">模型列表 · ok={String(listing.ok)} · {listing.models?.length || 0} 个</div>
              <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: 6 }}>
                {(listing.models || []).slice(0, 60).map((m) => <code key={m.id} className="ds-code" style={{ fontSize: 11 }}>{m.id}</code>)}
              </div>
            </div>
          )}
          {probeReport && (
            <div style={{ marginTop: 18 }}>
              <div className="row" style={{ gap: 8, flexWrap: 'wrap', marginBottom: 10 }}>
                <span className={probeSummary.listModelsOk ? 'chip success' : 'chip warning'}>models ok {String(probeSummary.listModelsOk)}</span>
                <span className="chip">listed {probeSummary.modelsListed}</span>
                <span className="chip">tested {probeSummary.modelsTested}</span>
                <span className="chip success">chat ok {probeSummary.chatOkCount}</span>
                <span className="chip success">tool ok {probeSummary.toolCallsOkCount}</span>
              </div>
              {probeSummary.listModelsError && <div className="login-error" style={{ marginBottom: 10 }}>{probeSummary.listModelsError}</div>}
              {probeSummary.recommendedModels.length > 0 && (
                <div style={{ marginBottom: 10 }}>
                  <div className="ds-label" style={{ marginBottom: 6 }}>推荐模型优先级</div>
                  <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4 }}>
                    {probeSummary.recommendedModels.map((m) => <code key={m} className="ds-code" style={{ fontSize: 11 }}>{m}</code>)}
                  </div>
                </div>
              )}
              <div style={{ overflowX: 'auto' }}>
                <table className="probe-table" style={{ width: '100%' }}>
                  <thead>
                    <tr><th>Model</th><th>Chat</th><th>Chat ms</th><th>Preview</th><th>Tool</th><th>Tool ms</th><th>Calls</th><th>Finish</th><th>Error</th></tr>
                  </thead>
                  <tbody>
                    {probeSummary.rows.map((r) => (
                      <tr key={r.model}>
                        <td className="mono">{r.model}</td>
                        <td>{r.chatOk ? '✓' : '✗'}</td>
                        <td className="mono">{r.chatLatencyMs ?? '-'}</td>
                        <td className="ds-meta">{r.chatContentPreview}</td>
                        <td>{r.toolCallsOk ? '✓' : '✗'}</td>
                        <td className="mono">{r.toolLatencyMs ?? '-'}</td>
                        <td className="mono">{r.toolCallsSeen}</td>
                        <td className="ds-meta">{r.toolFinishReason || '-'}</td>
                        <td className="ds-meta">{r.chatError || r.toolError || ''}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
              <pre className="result-stream" style={{ marginTop: 12 }}>{formatRecommendedEnv({ name: form.name, baseUrl: form.baseUrl, report: probeReport })}</pre>
              {probeSummary.envSuggestion && (
                <pre className="result-stream" style={{ marginTop: 12 }}>{probeSummary.envSuggestion}</pre>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
