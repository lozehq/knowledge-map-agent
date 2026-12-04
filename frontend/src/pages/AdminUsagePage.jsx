// src/pages/AdminUsagePage.jsx — admin aggregate-usage dashboard
//
// Shows one row per user with:
//   sessions / messages / chat tokens / generations / generation tokens / tool calls
// Sortable columns, optional [since, until] date filter, click-through to
// per-user drill (modal: generations list).
//
// Why a flat table (not charts): admin needs to spot "who spent the most"
// in 2 seconds. Sortable table beats colorful charts for that. Charts can
// be a v2 if there's a real need.

import { useMemo, useState } from 'react';
import api from '../api/client.js';
import { useApi, ApiLoadingShell, ApiErrorShell } from '../hooks/useApi.jsx';
import AdminNav from '../components/AdminNav.jsx';

function fmtTokens(n) {
  if (!n) return '0';
  if (n >= 1e6) return `${(n / 1e6).toFixed(2)}M`;
  if (n >= 1e3) return `${(n / 1e3).toFixed(1)}K`;
  return String(n);
}

function fmtDate(s) {
  if (!s) return '—';
  return s.replace('T', ' ').split('.')[0].slice(0, 16);
}

function detailOf(err) {
  return err?.response?.data?.detail || err?.message || '请求失败';
}

// Per-user drill-down modal (generations list)
function UserDrillModal({ user, onClose }) {
  const generationsQ = useApi(
    () => api.get(`/admin/users/${user.user_id}/generations`, { params: { limit: 100 } }).then((r) => r.data),
    [user.user_id],
  );
  const usageQ = useApi(
    () => api.get(`/admin/users/${user.user_id}/usage`).then((r) => r.data),
    [user.user_id],
  );

  return (
    <div style={{
      position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.4)', zIndex: 1000,
      display: 'grid', placeItems: 'center',
    }} onClick={onClose}>
      <div className="card" style={{
        padding: 20, background: 'var(--bg-surface, white)', maxWidth: 720, width: '90vw',
        maxHeight: '80vh', overflow: 'auto',
      }} onClick={(e) => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 12 }}>
          <div>
            <div className="ds-h3" style={{ margin: 0 }}>{user.username}</div>
            <div className="ds-body-sm" style={{ color: 'var(--text-tertiary)' }}>
              #{user.user_id} · {user.role} · {user.is_active ? '正常' : '已禁用'}
            </div>
          </div>
          <button onClick={onClose} className="btn btn-sm">×</button>
        </div>

        {usageQ.data && (
          <div style={{ display: 'flex', gap: 16, flexWrap: 'wrap', marginBottom: 16, fontSize: 13 }}>
            <Stat label="聊天会话" value={usageQ.data.usage.chat?.sessions ?? 0} />
            <Stat label="聊天 tokens" value={fmtTokens(usageQ.data.usage.chat?.total_tokens ?? 0)} />
            <Stat label="任务" value={usageQ.data.usage.generations?.total ?? 0} />
            <Stat label="工具调用" value={usageQ.data.usage.tools?.total_calls ?? 0} />
          </div>
        )}

        <div className="ds-h3" style={{ fontSize: 14, marginBottom: 8 }}>近期生成结果</div>
        {generationsQ.loading && <div style={{ color: 'var(--text-tertiary)' }}>加载中…</div>}
        {generationsQ.error && <div style={{ color: 'var(--accent-danger, #c44)' }}>{detailOf(generationsQ.error)}</div>}
        {generationsQ.data && generationsQ.data.items.length === 0 && (
          <div style={{ color: 'var(--text-tertiary)' }}>该用户暂无任务记录</div>
        )}
        {generationsQ.data && generationsQ.data.items.length > 0 && (
          <table style={{ width: '100%', fontSize: 13, borderCollapse: 'collapse' }}>
            <thead>
              <tr style={{ background: 'var(--bg-elevated, #f9fafb)', textAlign: 'left' }}>
                <th style={{ padding: 6 }}>ID</th>
                <th style={{ padding: 6 }}>模板</th>
                <th style={{ padding: 6 }}>模型</th>
                <th style={{ padding: 6 }}>状态</th>
                <th style={{ padding: 6 }}>输入摘要</th>
                <th style={{ padding: 6 }}>创建</th>
                <th style={{ padding: 6 }}>结果</th>
              </tr>
            </thead>
            <tbody>
              {generationsQ.data.items.map((g) => (
                <tr key={g.id} style={{ borderBottom: '1px solid var(--border-subtle, #eee)' }}>
                  <td style={{ padding: 6, color: 'var(--text-tertiary)' }}>#{g.id}</td>
                  <td style={{ padding: 6 }}>{g.template_type}</td>
                  <td style={{ padding: 6, fontSize: 12, color: 'var(--text-tertiary)' }}>{g.model_used}</td>
                  <td style={{ padding: 6 }}>
                    <StatusChip status={g.status} />
                  </td>
                  <td style={{ padding: 6, maxWidth: 200, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}
                      title={g.input_preview}>
                    {g.input_preview}
                  </td>
                  <td style={{ padding: 6, fontSize: 11, color: 'var(--text-tertiary)' }}>{fmtDate(g.created_at)}</td>
                  <td style={{ padding: 6 }}>
                    {g.share_token && g.status === 'done' && (
                      <a href={`/api/share/${g.share_token}`} target="_blank" rel="noreferrer"
                         style={{ fontSize: 12 }}>查看</a>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
}

function Stat({ label, value }) {
  return (
    <div>
      <div style={{ color: 'var(--text-tertiary)', fontSize: 11 }}>{label}</div>
      <div style={{ fontWeight: 600 }}>{value}</div>
    </div>
  );
}

function StatusChip({ status }) {
  const color = status === 'done' ? '#15803d' : status === 'failed' ? '#c44' : status === 'degraded_done' ? '#b45309' : '#666';
  return <span style={{ color, fontSize: 12 }}>{status}</span>;
}

// ─── Main page ────────────────────────────────────────────────────────
const SORT_KEYS = [
  { key: 'username', label: '用户名' },
  { key: 'chat_tokens', label: '聊天 tokens', numeric: true },
  { key: 'chat_messages', label: '消息数', numeric: true },
  { key: 'chat_sessions', label: '会话数', numeric: true },
  { key: 'generations', label: '任务数', numeric: true },
  { key: 'tool_calls', label: '工具调用', numeric: true },
];

export default function AdminUsagePage() {
  const [sortBy, setSortBy] = useState('chat_tokens');
  const [sortDir, setSortDir] = useState('desc');
  const [selected, setSelected] = useState(null);

  const { data, loading, error, refetch } = useApi(
    () => api.get('/admin/usage').then((r) => r.data),
    [],
  );

  const sortedItems = useMemo(() => {
    if (!data?.items) return [];
    const copy = [...data.items];
    copy.sort((a, b) => {
      const av = a[sortBy] ?? 0;
      const bv = b[sortBy] ?? 0;
      if (typeof av === 'string') {
        return sortDir === 'asc' ? av.localeCompare(bv) : bv.localeCompare(av);
      }
      return sortDir === 'asc' ? av - bv : bv - av;
    });
    return copy;
  }, [data, sortBy, sortDir]);

  if (loading) return <ApiLoadingShell title="用量看板" />;
  if (error) return <ApiErrorShell title="用量看板" error={error} onRetry={refetch} />;

  function flipSort(key) {
    if (sortBy === key) {
      setSortDir(sortDir === 'asc' ? 'desc' : 'asc');
    } else {
      setSortBy(key);
      setSortDir('desc');
    }
  }

  return (
    <div className="page">
      <div className="page-shell">
        <AdminNav />
        <h1 className="page-title">用量看板</h1>
        <p className="page-subtitle">{data.count} 个用户的聊天 / 任务 / 工具使用统计</p>

        <div className="card" style={{ marginTop: 16, padding: 0, overflow: 'auto' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 14 }}>
            <thead>
              <tr style={{ background: 'var(--bg-elevated, #f9fafb)', textAlign: 'left' }}>
                {SORT_KEYS.map((col) => (
                  <th key={col.key}
                      onClick={() => flipSort(col.key)}
                      style={{
                        padding: '8px 6px', fontWeight: 600, color: 'var(--text-tertiary)',
                        cursor: 'pointer', userSelect: 'none',
                        textAlign: col.numeric ? 'right' : 'left',
                      }}>
                    {col.label} {sortBy === col.key && (sortDir === 'asc' ? '▲' : '▼')}
                  </th>
                ))}
                <th style={{ padding: '8px 6px', fontWeight: 600, color: 'var(--text-tertiary)' }}>状态</th>
              </tr>
            </thead>
            <tbody>
              {sortedItems.map((u) => (
                <tr key={u.user_id}
                    onClick={() => setSelected(u)}
                    style={{ borderBottom: '1px solid var(--border-subtle, #eee)', cursor: 'pointer' }}>
                  <td style={{ padding: '8px 6px', fontWeight: 600 }}>
                    {u.username}
                    {u.role === 'admin' && (
                      <span style={{ marginLeft: 6, fontSize: 11, color: '#92400e' }}>(admin)</span>
                    )}
                  </td>
                  <td style={{ padding: '8px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>
                    {fmtTokens(u.chat_tokens)}
                  </td>
                  <td style={{ padding: '8px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>
                    {u.chat_messages}
                  </td>
                  <td style={{ padding: '8px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>
                    {u.chat_sessions}
                  </td>
                  <td style={{ padding: '8px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>
                    {u.generations}
                  </td>
                  <td style={{ padding: '8px 6px', textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>
                    {u.tool_calls}
                  </td>
                  <td style={{ padding: '8px 6px' }}>
                    {u.is_active ? (
                      <span style={{ color: 'var(--accent-success, #15803d)', fontSize: 13 }}>● 正常</span>
                    ) : (
                      <span style={{ color: 'var(--text-tertiary)', fontSize: 13 }}>○ 已禁用</span>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>

        <p className="ds-body-sm" style={{ marginTop: 12, color: 'var(--text-tertiary)' }}>
          点击任一行查看用户详情和近期生成结果。
        </p>
      </div>

      {selected && <UserDrillModal user={selected} onClose={() => setSelected(null)} />}
    </div>
  );
}
