// src/pages/AdminUsersPage.jsx — admin user management
//
// Capabilities:
//   - List all users (active + inactive in one table, with status chip)
//   - Create new user (modal form: username/password/role/is_active)
//   - Edit user (modal form: role/is_active/optional password reset)
//   - Disable user (soft delete via PUT/DELETE — backend enforces last-admin guard)
//
// Why a single page with modals (not /admin/users/new + /admin/users/:id/edit
// child routes): user management is admin-only, low-frequency, and the modal
// flow keeps the table context visible during edits. Saves wiring 3 routes
// for ~10 commits of life expectancy until the admin redesigns this anyway.

import { useCallback, useEffect, useState } from 'react';
import api from '../api/client.js';
import { useApi, ApiLoadingShell, ApiErrorShell } from '../hooks/useApi.jsx';
import Icon from '../components/Icon.jsx';
import AdminNav from '../components/AdminNav.jsx';

const ROLE_LABEL = { admin: '管理员', user: '普通用户' };

function fmtDate(s) {
  if (!s) return '—';
  return s.replace('T', ' ').split('.')[0].slice(0, 16);
}

function detailOf(err) {
  return err?.response?.data?.detail || err?.message || '请求失败';
}

// ─── User row ──────────────────────────────────────────────────────────
function UserRow({ user, onEdit, onDisable }) {
  return (
    <tr style={{ borderBottom: '1px solid var(--border-subtle, #eee)' }}>
      <td style={{ padding: '8px 6px', fontVariantNumeric: 'tabular-nums', color: 'var(--text-tertiary)' }}>#{user.id}</td>
      <td style={{ padding: '8px 6px', fontWeight: 600 }}>{user.username}</td>
      <td style={{ padding: '8px 6px' }}>
        <span style={{
          padding: '2px 8px', borderRadius: 4, fontSize: 12,
          background: user.role === 'admin' ? 'var(--accent-warning, #fef3c7)' : 'var(--bg-elevated, #f3f4f6)',
          color: user.role === 'admin' ? '#92400e' : 'var(--text-secondary)',
        }}>
          {ROLE_LABEL[user.role] || user.role}
        </span>
      </td>
      <td style={{ padding: '8px 6px' }}>
        {user.is_active ? (
          <span style={{ color: 'var(--accent-success, #15803d)', fontSize: 13 }}>● 正常</span>
        ) : (
          <span style={{ color: 'var(--text-tertiary)', fontSize: 13 }}>○ 已禁用</span>
        )}
      </td>
      <td style={{ padding: '8px 6px', fontSize: 12, color: 'var(--text-tertiary)' }}>{fmtDate(user.created_at)}</td>
      <td style={{ padding: '8px 6px', fontSize: 12, color: 'var(--text-tertiary)' }}>{fmtDate(user.last_login)}</td>
      <td style={{ padding: '8px 6px', textAlign: 'right', whiteSpace: 'nowrap' }}>
        <button className="btn btn-sm" onClick={() => onEdit(user)}>编辑</button>
        {user.is_active && (
          <button className="btn btn-sm" style={{ marginLeft: 6, color: 'var(--accent-danger, #c44)' }}
                  onClick={() => onDisable(user)}>
            禁用
          </button>
        )}
      </td>
    </tr>
  );
}

// ─── Create-user modal ─────────────────────────────────────────────────
function CreateUserModal({ onClose, onSuccess }) {
  const [form, setForm] = useState({ username: '', password: '', role: 'user', is_active: true });
  const [submitting, setSubmitting] = useState(false);
  const [err, setErr] = useState(null);

  async function handleSubmit(e) {
    e.preventDefault();
    setErr(null);
    setSubmitting(true);
    try {
      await api.post('/admin/users', form);
      onSuccess();
    } catch (e) {
      setErr(detailOf(e));
    } finally {
      setSubmitting(false);
    }
  }
  return (
    <ModalShell title="新建用户" onClose={onClose}>
      <form onSubmit={handleSubmit} style={{ display: 'grid', gap: 10, minWidth: 320 }}>
        <Field label="用户名">
          <input type="text" required minLength={3} maxLength={50}
                 pattern="[a-zA-Z0-9._\-]+" value={form.username}
                 onChange={(e) => setForm({ ...form, username: e.target.value })}
                 className="input" style={{ padding: '6px 10px' }} />
          <small style={{ color: 'var(--text-tertiary)' }}>3-50 字符,可含字母数字 . _ -</small>
        </Field>
        <Field label="密码 (≥6 位)">
          <input type="password" required minLength={6} maxLength={128}
                 value={form.password} autoComplete="new-password"
                 onChange={(e) => setForm({ ...form, password: e.target.value })}
                 className="input" style={{ padding: '6px 10px' }} />
        </Field>
        <Field label="角色">
          <select value={form.role} onChange={(e) => setForm({ ...form, role: e.target.value })}
                  className="input" style={{ padding: '6px 10px' }}>
            <option value="user">普通用户</option>
            <option value="admin">管理员</option>
          </select>
        </Field>
        <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13 }}>
          <input type="checkbox" checked={form.is_active}
                 onChange={(e) => setForm({ ...form, is_active: e.target.checked })} />
          立即激活 (取消则创建为待审核状态)
        </label>
        {err && <div style={{ color: 'var(--accent-danger, #c44)', fontSize: 13 }}>{err}</div>}
        <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end', marginTop: 8 }}>
          <button type="button" className="btn" onClick={onClose}>取消</button>
          <button type="submit" className="btn btn-primary" disabled={submitting}>
            {submitting ? '提交中…' : '创建'}
          </button>
        </div>
      </form>
    </ModalShell>
  );
}

// ─── Edit-user modal ───────────────────────────────────────────────────
function EditUserModal({ user, onClose, onSuccess }) {
  const [role, setRole] = useState(user.role);
  const [isActive, setIsActive] = useState(user.is_active);
  const [newPassword, setNewPassword] = useState('');
  const [submitting, setSubmitting] = useState(false);
  const [err, setErr] = useState(null);

  async function handleSubmit(e) {
    e.preventDefault();
    setErr(null);
    const patch = {};
    if (role !== user.role) patch.role = role;
    if (isActive !== user.is_active) patch.is_active = isActive;
    if (newPassword) patch.password = newPassword;
    if (Object.keys(patch).length === 0) {
      onClose();
      return;
    }
    setSubmitting(true);
    try {
      await api.put(`/admin/users/${user.id}`, patch);
      onSuccess();
    } catch (e) {
      setErr(detailOf(e));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <ModalShell title={`编辑用户 #${user.id} · ${user.username}`} onClose={onClose}>
      <form onSubmit={handleSubmit} style={{ display: 'grid', gap: 10, minWidth: 320 }}>
        <Field label="角色">
          <select value={role} onChange={(e) => setRole(e.target.value)}
                  className="input" style={{ padding: '6px 10px' }}>
            <option value="user">普通用户</option>
            <option value="admin">管理员</option>
          </select>
        </Field>
        <label style={{ display: 'flex', alignItems: 'center', gap: 6, fontSize: 13 }}>
          <input type="checkbox" checked={isActive} onChange={(e) => setIsActive(e.target.checked)} />
          账号激活
        </label>
        <Field label="重置密码 (可选,留空则不变)">
          <input type="password" minLength={6} maxLength={128}
                 value={newPassword} autoComplete="new-password"
                 placeholder="不修改请留空"
                 onChange={(e) => setNewPassword(e.target.value)}
                 className="input" style={{ padding: '6px 10px' }} />
        </Field>
        {err && <div style={{ color: 'var(--accent-danger, #c44)', fontSize: 13 }}>{err}</div>}
        <div style={{ display: 'flex', gap: 8, justifyContent: 'flex-end', marginTop: 8 }}>
          <button type="button" className="btn" onClick={onClose}>取消</button>
          <button type="submit" className="btn btn-primary" disabled={submitting}>
            {submitting ? '保存中…' : '保存'}
          </button>
        </div>
      </form>
    </ModalShell>
  );
}

// ─── UI helpers ────────────────────────────────────────────────────────
function ModalShell({ title, onClose, children }) {
  return (
    <div style={{
      position: 'fixed', inset: 0, background: 'rgba(0,0,0,0.4)', zIndex: 1000,
      display: 'grid', placeItems: 'center',
    }} onClick={onClose}>
      <div className="card" style={{ padding: 20, background: 'var(--bg-surface, white)', maxWidth: 480 }}
           onClick={(e) => e.stopPropagation()}>
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 14 }}>
          <div className="ds-h3" style={{ margin: 0 }}>{title}</div>
          <button onClick={onClose} className="btn btn-sm">×</button>
        </div>
        {children}
      </div>
    </div>
  );
}

function Field({ label, children }) {
  return (
    <label style={{ display: 'grid', gap: 4 }}>
      <span className="ds-body-sm" style={{ color: 'var(--text-tertiary)' }}>{label}</span>
      {children}
    </label>
  );
}

// ─── Page ──────────────────────────────────────────────────────────────
export default function AdminUsersPage() {
  const { data, loading, error, refetch } = useApi(() => api.get('/admin/users').then((r) => r.data), []);
  const [showCreate, setShowCreate] = useState(false);
  const [editing, setEditing] = useState(null);

  const handleDisable = useCallback(async (user) => {
    if (!window.confirm(`确认禁用用户 "${user.username}"？被禁用的用户将无法登录,但其历史数据保留。`)) return;
    try {
      await api.delete(`/admin/users/${user.id}`);
      refetch();
    } catch (e) {
      window.alert(`禁用失败: ${detailOf(e)}`);
    }
  }, [refetch]);

  if (loading) return <ApiLoadingShell title="用户管理" />;
  if (error) return <ApiErrorShell title="用户管理" error={error} onRetry={refetch} />;

  return (
    <div className="page">
      <div className="page-shell">
        <AdminNav />
        <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', flexWrap: 'wrap', gap: 12 }}>
          <div>
            <h1 className="page-title">用户管理</h1>
            <p className="page-subtitle">{data.count} 个用户 · 添加 / 编辑 / 禁用</p>
          </div>
          <button className="btn btn-primary" onClick={() => setShowCreate(true)}>
            <Icon name="plus" size={12} /> 新建用户
          </button>
        </div>

        <div className="card" style={{ marginTop: 16, padding: 0, overflow: 'hidden' }}>
          <table style={{ width: '100%', borderCollapse: 'collapse', fontSize: 14 }}>
            <thead>
              <tr style={{ background: 'var(--bg-elevated, #f9fafb)', textAlign: 'left' }}>
                <th style={{ padding: '8px 6px', fontWeight: 600, color: 'var(--text-tertiary)' }}>ID</th>
                <th style={{ padding: '8px 6px', fontWeight: 600, color: 'var(--text-tertiary)' }}>用户名</th>
                <th style={{ padding: '8px 6px', fontWeight: 600, color: 'var(--text-tertiary)' }}>角色</th>
                <th style={{ padding: '8px 6px', fontWeight: 600, color: 'var(--text-tertiary)' }}>状态</th>
                <th style={{ padding: '8px 6px', fontWeight: 600, color: 'var(--text-tertiary)' }}>注册时间</th>
                <th style={{ padding: '8px 6px', fontWeight: 600, color: 'var(--text-tertiary)' }}>上次登录</th>
                <th style={{ padding: '8px 6px', fontWeight: 600, color: 'var(--text-tertiary)', textAlign: 'right' }}>操作</th>
              </tr>
            </thead>
            <tbody>
              {data.items.map((u) => (
                <UserRow key={u.id} user={u} onEdit={setEditing} onDisable={handleDisable} />
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {showCreate && (
        <CreateUserModal onClose={() => setShowCreate(false)}
                         onSuccess={() => { setShowCreate(false); refetch(); }} />
      )}
      {editing && (
        <EditUserModal user={editing} onClose={() => setEditing(null)}
                       onSuccess={() => { setEditing(null); refetch(); }} />
      )}
    </div>
  );
}
