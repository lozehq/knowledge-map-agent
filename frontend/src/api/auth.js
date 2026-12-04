// src/api/auth.js — auth endpoints
//
// 2026-05-08 Phase D (Bug #3+#5+#6):
//   - login: 服务端写 HttpOnly refresh cookie, 返回 access token (响应体里)
//   - refresh: 浏览器自动带 cookie, 拿新 access token (rotate)
//   - logout: 撤销服务端 refresh + 清 cookie + 清内存 access token
//
// Backend contract (verified in backend/app/routers/auth.py):
//   POST /api/auth/login    body: { user, password }
//                           resp: { ok, user, role, token }   ← token = access (15min)
//                           Set-Cookie: km_refresh=...; HttpOnly; SameSite=Lax
//   GET  /api/auth/me       Bearer-authed
//                           resp: { user, role }
//   POST /api/auth/refresh  Cookie: km_refresh=...
//                           resp: { token }   ← 新 access (旋转后)
//                           Set-Cookie: km_refresh=新...; HttpOnly
//   POST /api/auth/logout   Cookie: km_refresh=... (可选)
//                           resp: { ok: true }
//                           Set-Cookie: km_refresh=; Max-Age=0

import api, { setAccessToken, clearAccessToken } from './client.js';

export async function postLogin(username, password) {
  const { data } = await api.post('/auth/login', { user: username, password });
  if (data?.ok && data?.token) {
    setAccessToken(data.token);
  }
  return data;
}

export async function getMe() {
  const { data } = await api.get('/auth/me');
  return data;
}

// 启动期 / 401 之外的主动 refresh — 一般不直接用, axios interceptor 会自动调.
// 暴露为公开 API 是为了 AuthProvider 启动时"试 refresh 恢复登录态".
export async function postRefresh() {
  const { data } = await api.post('/auth/refresh', null, { skipRetry: true });
  if (data?.token) {
    setAccessToken(data.token);
  }
  return data;  // { token }
}

export async function postLogout() {
  try {
    await api.post('/auth/logout', null, { skipRetry: true });
  } finally {
    // 即便服务端 logout 失败 (网络错), 也要清本地 access token 让 UI 一致
    clearAccessToken();
  }
}
