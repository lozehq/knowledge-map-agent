// src/state/auth.jsx — global auth state (Context)
//
// 2026-05-08 Phase D (Bug #3+#5+#6):
//   - access token 不再持久化 — 只活在 client.js 的 module-level _accessToken.
//   - refresh token 在 HttpOnly cookie 里, JS 读不到.
//   - 启动时调 /api/auth/refresh 试图用 cookie 拿新 access — 成功就视为登录态.
//   - 老 sessionStorage('km_auth') 不再使用; 已登录的 Vue 时代用户首次访问
//     新版会被弹回登录页 (不可避免的迁移代价, 之前在文档里已说明).
//
// Lifecycle:
//   1. Mount → POST /auth/refresh.
//   2. 200 → 拿到新 access token, GET /auth/me 拿 username/role, hydrated=true.
//   3. 401 → 没登录 (cookie 过期或没有), user=null, hydrated=true.
//   4. login(u, p) → POST /auth/login → setAccessToken + setUser.
//   5. logout() → POST /auth/logout → clearAccessToken + setUser(null).
//   6. 任意 401 in API call → axios interceptor 自动尝试 refresh, 失败时
//      dispatch AUTH_EXPIRED_EVENT, 这里 setUser(null).
//   7. (audit fix #N4 2026-05-05) Cross-tab logout sync via BroadcastChannel.

import { createContext, useContext, useEffect, useState, useCallback, useRef } from 'react';
import { AUTH_EXPIRED_EVENT, clearAccessToken } from '../api/client.js';
import { postLogin, postLogout, postRefresh, getMe } from '../api/auth.js';

const AUTH_BROADCAST_CHANNEL = 'km-auth';

const AuthContext = createContext(null);

export function AuthProvider({ children }) {
  const [user, setUser] = useState(null);
  const [hydrated, setHydrated] = useState(false);
  const bcRef = useRef(null);

  // Bootstrap: 试 /refresh 恢复登录态. 没 cookie 或 cookie 过期 → 401 → 静默
  useEffect(() => {
    let cancelled = false;
    (async () => {
      try {
        await postRefresh();   // 用 HttpOnly cookie 自动带, 成功后 setAccessToken
        const data = await getMe();
        if (cancelled) return;
        setUser({ username: data.user, role: data.role });
      } catch {
        // 401 / 其他错误 → 没登录, fallthrough
      } finally {
        if (!cancelled) setHydrated(true);
      }
    })();
    return () => { cancelled = true; };
  }, []);

  // 任意 axios 401 (refresh 失败时 interceptor 触发) → 清登录态.
  useEffect(() => {
    const onExpired = () => setUser(null);
    window.addEventListener(AUTH_EXPIRED_EVENT, onExpired);
    return () => window.removeEventListener(AUTH_EXPIRED_EVENT, onExpired);
  }, []);

  // Cross-tab logout sync via BroadcastChannel (N4 fix retained).
  useEffect(() => {
    if (typeof BroadcastChannel === 'undefined') return undefined;
    let bc;
    try {
      bc = new BroadcastChannel(AUTH_BROADCAST_CHANNEL);
    } catch {
      return undefined;
    }
    bcRef.current = bc;
    const onMessage = (e) => {
      if (e?.data?.type === 'logout') {
        clearAccessToken();
        setUser(null);
      }
    };
    bc.addEventListener('message', onMessage);
    return () => {
      bc.removeEventListener('message', onMessage);
      try { bc.close(); } catch { /* ignore */ }
      if (bcRef.current === bc) bcRef.current = null;
    };
  }, []);

  const login = useCallback(async (username, password) => {
    const data = await postLogin(username, password);
    if (data.ok) {
      // postLogin 已经在 api/auth.js 里调用 setAccessToken
      setUser({ username: data.user, role: data.role });
    }
    return data;
  }, []);

  const logout = useCallback(async () => {
    await postLogout();   // 会自动 clearAccessToken
    setUser(null);
    try { bcRef.current?.postMessage({ type: 'logout' }); } catch { /* ignore */ }
  }, []);

  const value = { user, hydrated, login, logout };
  return <AuthContext.Provider value={value}>{children}</AuthContext.Provider>;
}

export function useAuth() {
  const ctx = useContext(AuthContext);
  if (!ctx) throw new Error('useAuth must be used inside <AuthProvider>');
  return ctx;
}
