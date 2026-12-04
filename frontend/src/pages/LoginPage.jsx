// src/pages/LoginPage.jsx — ported from _proto_jsx/app-core.jsx
//
// Wiring (commit 2 preview, ahead of PRD schedule because user wanted to see
// real UI now instead of placeholders):
//   - Replaces prototype's setTimeout fake login with useAuth().login()
//     (POST /api/auth/login → 服务端 Set-Cookie HttpOnly km_refresh + 内存 access token)
//   - Reads ?next= query param so a failed gate (ProtectedRoute redirect
//     with ?next=/whatever) lands the user back at their intended page.
//   - Error display reuses data.error from backend or axios message.

import { useEffect, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import Icon from '../components/Icon.jsx';
import { useAuth } from '../state/auth.jsx';
import { normalizeLoginRedirect } from '../utils/authAdapters.js';

export default function LoginPage() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const { user, login } = useAuth();

  const [username, setUsername] = useState('');
  const [password, setPassword] = useState('');
  const [showPwd, setShowPwd] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    if (user) {
      navigate(normalizeLoginRedirect(searchParams.get('next')), { replace: true });
    }
  }, [navigate, searchParams, user]);

  const submit = async (e) => {
    e?.preventDefault();
    if (!username || !password) {
      setError('请输入账号和密码');
      return;
    }
    setError('');
    setLoading(true);
    try {
      const data = await login(username, password);
      if (data?.ok) {
        // Honor ?next=, default to home. The next param was URL-encoded by
        // ProtectedRoute, so URLSearchParams decodes it correctly here.
        navigate(normalizeLoginRedirect(searchParams.get('next')), { replace: true });
      } else {
        setError(data?.error || '账号或密码错误');
      }
    } catch (err) {
      // Network error, 5xx, etc. — backend 401 is also caught here because
      // axios rejects on non-2xx by default.
      const msg = err?.response?.data?.error
        || err?.response?.data?.detail
        || err?.message
        || '登录失败,请稍后重试';
      setError(msg);
    } finally {
      setLoading(false);
    }
  };

  return (
    <div className="login-page fade-in">
      <div className="login-bg-grid" />
      <div className="login-card">
        <div className="login-brand">
          <div className="login-logo">
            <Icon name="sparkles" size={26} />
          </div>
          <div>
            <div className="login-title">新视界 Agent</div>
            <div className="login-tagline">深度分析 · 方案生成 · 知识沉淀</div>
          </div>
        </div>

        <div className="login-divider"><span>账户登录</span></div>

        <form onSubmit={submit} className="login-form">
          <div className="login-field">
            <label className="login-label">账号</label>
            <div className="login-input-wrap">
              <Icon name="user" size={15} className="login-input-icon" />
              <input
                className="input login-input"
                type="text"
                placeholder="请输入用户名或工号"
                value={username}
                onChange={(e) => setUsername(e.target.value)}
                autoFocus
                autoComplete="username"
              />
            </div>
          </div>
          <div className="login-field">
            <label className="login-label">密码</label>
            <div className="login-input-wrap">
              <Icon name="lock" size={15} className="login-input-icon" />
              <input
                className="input login-input"
                type={showPwd ? 'text' : 'password'}
                placeholder="请输入密码"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete="current-password"
              />
              <button type="button" className="login-input-toggle" onClick={() => setShowPwd((s) => !s)}>
                <Icon name={showPwd ? 'eye-off' : 'eye'} size={15} />
              </button>
            </div>
          </div>
          {error && (
            <div className="login-error">
              <Icon name="alert-circle" size={13} />
              {error}
            </div>
          )}
          <button type="submit" className="btn btn-primary btn-lg" style={{ width: '100%' }} disabled={loading}>
            {loading ? (
              <>
                <Icon name="loader" size={14} style={{ animation: 'spin 1s linear infinite' }} />
                验证中…
              </>
            ) : (
              <>登 录 <Icon name="arrow-right" size={14} /></>
            )}
          </button>
        </form>

        <div className="login-foot">
          <span>遇到问题请联系</span>
          <a href="#">IT 支持</a>
          <span>·</span>
          <span>v2.4.1</span>
        </div>
      </div>
    </div>
  );
}
