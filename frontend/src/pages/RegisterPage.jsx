// src/pages/RegisterPage.jsx — public self-registration form
//
// Flow:
//   1. Probe GET /api/auth/registration-enabled to know if /register is even
//      allowed in this deployment (env KM_ALLOW_REGISTRATION).
//   2. If disabled → show "请联系管理员" message + link back to /login.
//   3. If enabled  → show form; on success show "pending activation" message.
//
// Design: standalone full-bleed page (like LoginPage), no AuthedLayout —
// register flow happens before auth so the shell+nav don't apply.

import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import api from '../api/client.js';

function detailOf(err) {
  return err?.response?.data?.detail || err?.message || '注册失败';
}

export default function RegisterPage() {
  const [enabled, setEnabled] = useState(null); // null = probing, true/false after probe
  const [form, setForm] = useState({ username: '', password: '', confirm: '' });
  const [submitting, setSubmitting] = useState(false);
  const [err, setErr] = useState(null);
  const [success, setSuccess] = useState(null);

  useEffect(() => {
    api.get('/auth/registration-enabled')
      .then((r) => setEnabled(!!r.data?.enabled))
      .catch(() => setEnabled(false));
  }, []);

  async function handleSubmit(e) {
    e.preventDefault();
    setErr(null);
    if (form.password !== form.confirm) {
      setErr('两次输入的密码不一致');
      return;
    }
    if (form.password.length < 6) {
      setErr('密码至少 6 位');
      return;
    }
    setSubmitting(true);
    try {
      const { data } = await api.post('/auth/register', {
        username: form.username,
        password: form.password,
      });
      setSuccess(data);
    } catch (e) {
      setErr(detailOf(e));
    } finally {
      setSubmitting(false);
    }
  }

  // Probing state
  if (enabled === null) {
    return (
      <FullBleed>
        <div className="card" style={{ padding: 24, minWidth: 320, textAlign: 'center', color: 'var(--text-tertiary)' }}>
          正在检查注册状态…
        </div>
      </FullBleed>
    );
  }

  // Disabled state
  if (!enabled) {
    return (
      <FullBleed>
        <div className="card" style={{ padding: 24, minWidth: 360 }}>
          <h2 className="ds-h2" style={{ marginTop: 0 }}>注册未开放</h2>
          <p style={{ color: 'var(--text-secondary)', lineHeight: 1.6 }}>
            本系统未启用自助注册。如需账号，请联系管理员创建。
          </p>
          <p className="ds-body-sm" style={{ color: 'var(--text-tertiary)' }}>
            (管理员开放方法: 在 <code>backend/.env</code> 添加 <code>KM_ALLOW_REGISTRATION=1</code> 后重启后端)
          </p>
          <div style={{ marginTop: 16 }}>
            <Link to="/login" className="btn btn-primary">返回登录</Link>
          </div>
        </div>
      </FullBleed>
    );
  }

  // Success state — show pending activation message
  if (success) {
    return (
      <FullBleed>
        <div className="card" style={{ padding: 24, minWidth: 380 }}>
          <h2 className="ds-h2" style={{ marginTop: 0 }}>注册成功 🎉</h2>
          <p style={{ color: 'var(--text-secondary)', lineHeight: 1.6 }}>
            账号 <b>{success.username}</b> (ID #{success.user_id}) 已创建。
          </p>
          <p style={{ color: 'var(--text-secondary)', lineHeight: 1.6 }}>
            {success.message || '等待管理员审核激活后即可登录。'}
          </p>
          <div style={{ marginTop: 16 }}>
            <Link to="/login" className="btn btn-primary">返回登录</Link>
          </div>
        </div>
      </FullBleed>
    );
  }

  // Form state
  return (
    <FullBleed>
      <form onSubmit={handleSubmit} className="card" style={{ padding: 24, minWidth: 360, display: 'grid', gap: 12 }}>
        <h2 className="ds-h2" style={{ margin: 0 }}>注册新账号</h2>
        <p className="ds-body-sm" style={{ color: 'var(--text-tertiary)', margin: 0 }}>
          注册后需要管理员激活才能登录
        </p>

        <label style={{ display: 'grid', gap: 4 }}>
          <span className="ds-body-sm" style={{ color: 'var(--text-tertiary)' }}>用户名</span>
          <input type="text" required minLength={3} maxLength={50}
                 pattern="[a-zA-Z0-9._\-]+"
                 value={form.username}
                 onChange={(e) => setForm({ ...form, username: e.target.value })}
                 className="input" style={{ padding: '8px 12px' }} />
          <small style={{ color: 'var(--text-tertiary)' }}>3-50 字符,可含字母数字 . _ -</small>
        </label>

        <label style={{ display: 'grid', gap: 4 }}>
          <span className="ds-body-sm" style={{ color: 'var(--text-tertiary)' }}>密码 (≥6 位)</span>
          <input type="password" required minLength={6} maxLength={128}
                 value={form.password} autoComplete="new-password"
                 onChange={(e) => setForm({ ...form, password: e.target.value })}
                 className="input" style={{ padding: '8px 12px' }} />
        </label>

        <label style={{ display: 'grid', gap: 4 }}>
          <span className="ds-body-sm" style={{ color: 'var(--text-tertiary)' }}>确认密码</span>
          <input type="password" required minLength={6} maxLength={128}
                 value={form.confirm} autoComplete="new-password"
                 onChange={(e) => setForm({ ...form, confirm: e.target.value })}
                 className="input" style={{ padding: '8px 12px' }} />
        </label>

        {err && <div style={{ color: 'var(--accent-danger, #c44)', fontSize: 13 }}>{err}</div>}

        <button type="submit" className="btn btn-primary" disabled={submitting} style={{ marginTop: 4 }}>
          {submitting ? '提交中…' : '注册'}
        </button>

        <div style={{ textAlign: 'center', fontSize: 13, color: 'var(--text-tertiary)' }}>
          已有账号？<Link to="/login">直接登录</Link>
        </div>
      </form>
    </FullBleed>
  );
}

function FullBleed({ children }) {
  return (
    <div style={{
      minHeight: '100vh',
      display: 'grid',
      placeItems: 'center',
      background: 'var(--bg-base)',
      padding: 20,
    }}>
      {children}
    </div>
  );
}
