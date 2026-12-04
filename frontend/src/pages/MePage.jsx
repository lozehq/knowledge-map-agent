// src/pages/MePage.jsx — current-user self-service page
//
// Three sections:
//   1. Profile card  (read-only: username, role, created_at, last_login)
//   2. Password form (PUT /api/me/password with old→new)
//   3. Usage panel   (GET /api/me/usage — chat tokens, generations, tool calls)
//
// Design choice: a single page (not 3 separate routes) because all data
// belongs to "me" and users typically check usage + change password in one
// sitting. Each section is its own loading/error state so partial failure
// (e.g. usage backend slow) doesn't block password change.
//
// Why no "logout all sessions" button: refresh-token revocation needs a
// separate endpoint (kill-all-sessions). Out of scope for this build —
// admin can disable+re-enable a user to force re-login if needed.

import { useState } from 'react';
import api from '../api/client.js';
import { useApi, ApiLoadingShell, ApiErrorShell } from '../hooks/useApi.jsx';
import Icon from '../components/Icon.jsx';

const ROLE_LABEL = { admin: '管理员', user: '普通用户' };

function fmtTokens(n) {
  if (!n) return '0';
  if (n >= 1e6) return `${(n / 1e6).toFixed(2)}M`;
  if (n >= 1e3) return `${(n / 1e3).toFixed(1)}K`;
  return String(n);
}

function fmtDate(s) {
  if (!s) return '—';
  return s.replace('T', ' ').split('.')[0];
}

function ProfileSection({ profile, onRefresh }) {
  return (
    <div className="card" style={{ padding: 20 }}>
      <div className="ds-h3" style={{ marginBottom: 12 }}>账号信息</div>
      <dl style={{ display: 'grid', gridTemplateColumns: 'max-content 1fr', columnGap: 16, rowGap: 8, margin: 0 }}>
        <dt style={{ color: 'var(--text-tertiary)' }}>用户名</dt>
        <dd style={{ margin: 0 }}>{profile.username}</dd>
        <dt style={{ color: 'var(--text-tertiary)' }}>角色</dt>
        <dd style={{ margin: 0 }}>
          <span className="badge" style={{
            padding: '2px 8px', borderRadius: 4,
            background: profile.role === 'admin' ? 'var(--accent-warning, #fcd34d)' : 'var(--bg-elevated, #eee)',
            color: profile.role === 'admin' ? '#92400e' : 'var(--text-secondary)',
            fontSize: 12,
          }}>{ROLE_LABEL[profile.role] || profile.role}</span>
        </dd>
        <dt style={{ color: 'var(--text-tertiary)' }}>账号状态</dt>
        <dd style={{ margin: 0 }}>{profile.is_active ? '✅ 正常' : '⛔ 已禁用'}</dd>
        <dt style={{ color: 'var(--text-tertiary)' }}>注册时间</dt>
        <dd style={{ margin: 0 }}>{fmtDate(profile.created_at)}</dd>
        <dt style={{ color: 'var(--text-tertiary)' }}>上次登录</dt>
        <dd style={{ margin: 0 }}>{fmtDate(profile.last_login)}</dd>
      </dl>
    </div>
  );
}

function PasswordSection() {
  const [oldPw, setOldPw] = useState('');
  const [newPw, setNewPw] = useState('');
  const [confirmPw, setConfirmPw] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [msg, setMsg] = useState(null);
  const [err, setErr] = useState(null);

  async function handleSubmit(e) {
    e.preventDefault();
    setErr(null);
    setMsg(null);
    if (newPw.length < 6) return setErr('新密码至少 6 位');
    if (newPw !== confirmPw) return setErr('两次输入的新密码不一致');
    setSubmitting(true);
    try {
      await api.put('/me/password', { old_password: oldPw, new_password: newPw });
      setMsg('密码已更新');
      setOldPw(''); setNewPw(''); setConfirmPw('');
    } catch (e) {
      setErr(e?.response?.data?.detail || e?.message || '更新失败');
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="card" style={{ padding: 20, marginTop: 16 }}>
      <div className="ds-h3" style={{ marginBottom: 12 }}>修改密码</div>
      <form onSubmit={handleSubmit} style={{ display: 'grid', gap: 10, maxWidth: 400 }}>
        <label style={{ display: 'grid', gap: 4 }}>
          <span className="ds-body-sm" style={{ color: 'var(--text-tertiary)' }}>当前密码</span>
          <input type="password" value={oldPw} onChange={(e) => setOldPw(e.target.value)} required autoComplete="current-password"
                 className="input" style={{ padding: '6px 10px' }} />
        </label>
        <label style={{ display: 'grid', gap: 4 }}>
          <span className="ds-body-sm" style={{ color: 'var(--text-tertiary)' }}>新密码 (≥6 位)</span>
          <input type="password" value={newPw} onChange={(e) => setNewPw(e.target.value)} required minLength={6} autoComplete="new-password"
                 className="input" style={{ padding: '6px 10px' }} />
        </label>
        <label style={{ display: 'grid', gap: 4 }}>
          <span className="ds-body-sm" style={{ color: 'var(--text-tertiary)' }}>确认新密码</span>
          <input type="password" value={confirmPw} onChange={(e) => setConfirmPw(e.target.value)} required minLength={6} autoComplete="new-password"
                 className="input" style={{ padding: '6px 10px' }} />
        </label>
        {err && <div style={{ color: 'var(--accent-danger, #c44)', fontSize: 13 }}>{err}</div>}
        {msg && <div style={{ color: 'var(--accent-success, #15803d)', fontSize: 13 }}>{msg}</div>}
        <div>
          <button type="submit" className="btn btn-primary" disabled={submitting}>
            {submitting ? '提交中…' : '更新密码'}
          </button>
        </div>
      </form>
    </div>
  );
}

function UsageSection({ usage }) {
  const u = usage.usage || usage;
  const chat = u.chat || {};
  const gens = u.generations || {};
  const tools = u.tools || {};
  const byTool = Object.entries(tools.by_tool || {}).sort((a, b) => b[1] - a[1]);
  const byStatus = Object.entries(gens.by_status || {});

  return (
    <div className="card" style={{ padding: 20, marginTop: 16 }}>
      <div className="ds-h3" style={{ marginBottom: 12 }}>使用统计</div>

      <div style={{ display: 'grid', gridTemplateColumns: 'repeat(auto-fit, minmax(180px, 1fr))', gap: 12 }}>
        <Metric label="聊天会话" value={chat.sessions ?? 0} />
        <Metric label="聊天消息" value={chat.messages ?? 0} />
        <Metric label="聊天 token" value={fmtTokens(chat.total_tokens ?? 0)} />
        <Metric label="后台任务" value={gens.total ?? 0} />
        <Metric label="任务 token" value={fmtTokens(gens.total_tokens ?? 0)} />
        <Metric label="工具调用" value={tools.total_calls ?? 0} />
      </div>

      {byStatus.length > 0 && (
        <div style={{ marginTop: 20 }}>
          <div className="ds-body-sm" style={{ color: 'var(--text-tertiary)', marginBottom: 6 }}>任务状态分布</div>
          <div style={{ display: 'flex', gap: 8, flexWrap: 'wrap' }}>
            {byStatus.map(([status, count]) => (
              <span key={status} className="chip" style={{
                padding: '3px 10px', borderRadius: 12, fontSize: 12,
                background: 'var(--bg-elevated, #f3f4f6)',
              }}>
                {status}: <b>{count}</b>
              </span>
            ))}
          </div>
        </div>
      )}

      {byTool.length > 0 && (
        <div style={{ marginTop: 20 }}>
          <div className="ds-body-sm" style={{ color: 'var(--text-tertiary)', marginBottom: 6 }}>工具使用排行</div>
          <div style={{ display: 'grid', gap: 4 }}>
            {byTool.map(([name, count]) => {
              const max = byTool[0][1] || 1;
              const pct = Math.round((count / max) * 100);
              return (
                <div key={name} style={{ display: 'grid', gridTemplateColumns: '140px 1fr 60px', alignItems: 'center', gap: 8, fontSize: 13 }}>
                  <span style={{ color: 'var(--text-secondary)' }}>{name}</span>
                  <div style={{ background: 'var(--bg-elevated, #f3f4f6)', borderRadius: 4, height: 8, overflow: 'hidden' }}>
                    <div style={{ width: `${pct}%`, height: '100%', background: 'var(--accent-primary, #4f46e5)' }} />
                  </div>
                  <span style={{ textAlign: 'right', fontVariantNumeric: 'tabular-nums' }}>{count}</span>
                </div>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}

function Metric({ label, value }) {
  return (
    <div style={{ padding: 12, background: 'var(--bg-elevated, #f9fafb)', borderRadius: 6 }}>
      <div className="ds-body-sm" style={{ color: 'var(--text-tertiary)', marginBottom: 4 }}>{label}</div>
      <div style={{ fontSize: 22, fontWeight: 600, fontVariantNumeric: 'tabular-nums' }}>{value}</div>
    </div>
  );
}

export default function MePage() {
  const profileQ = useApi(() => api.get('/me/profile').then((r) => r.data), []);
  const usageQ = useApi(() => api.get('/me/usage').then((r) => r.data), []);

  if (profileQ.loading) return <ApiLoadingShell title="我的账号" />;
  if (profileQ.error) return <ApiErrorShell title="我的账号" error={profileQ.error} onRetry={profileQ.refetch} />;

  return (
    <div className="page">
      <div className="page-shell">
        <h1 className="page-title">我的账号</h1>
        <p className="page-subtitle">个人信息、密码与使用统计</p>

        <ProfileSection profile={profileQ.data} />
        <PasswordSection />

        {usageQ.loading && (
          <div className="card" style={{ padding: 20, marginTop: 16, color: 'var(--text-tertiary)' }}>
            <Icon name="loader" size={14} style={{ animation: 'spin 1s linear infinite', marginRight: 6 }} />
            正在加载使用统计…
          </div>
        )}
        {usageQ.error && (
          <div className="card" style={{ padding: 20, marginTop: 16, color: 'var(--accent-danger, #c44)' }}>
            使用统计加载失败: {usageQ.error?.response?.data?.detail || usageQ.error?.message}
            <button className="btn btn-sm" style={{ marginLeft: 8 }} onClick={usageQ.refetch}>重试</button>
          </div>
        )}
        {usageQ.data && <UsageSection usage={usageQ.data} />}
      </div>
    </div>
  );
}
