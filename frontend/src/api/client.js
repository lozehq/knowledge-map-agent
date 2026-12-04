// src/api/client.js — single axios instance for the whole app
//
// 2026-05-08 Phase D (Bug #6): access token 不再存 sessionStorage —
// 改为 module-level 变量 (内存 only), 防 XSS 接管.
// refresh token 走 HttpOnly cookie, 浏览器自动管, JS 读不到.
//
// 401 retry 流程:
//   1. axios interceptor 拦到 401
//   2. 调 /api/auth/refresh (浏览器自动带 km_refresh cookie)
//   3. 成功 → 更新内存 access token, 重试原请求
//   4. 失败 → dispatch AUTH_EXPIRED_EVENT, AuthProvider flip user→null
//
// 单飞 (single-flight) refresh:
//   多个并发请求同时拿 401 时, 只发一次 /refresh, 共享结果. 防止 N 个请求
//   各自调 /refresh 导致 N-1 次旋转浪费 (refresh token rotation 每次都换新).
//
// Retry on 5xx / network error (R5 2026-05-07):
//   Backend pm2 restart 期间 502/503 → silent retry. 与 401 retry 互不干扰.

import axios from 'axios';
import {
  AUTH_EXPIRED_EVENT,
  clearAccessToken,
  getAccessToken,
  setAccessToken,
} from './authToken.js';

export { AUTH_EXPIRED_EVENT, clearAccessToken, getAccessToken, setAccessToken };

// Retry tunables — frontend/test/api-retry.test.mjs 契约.
export const RETRY_MAX_ATTEMPTS = 2;
const RETRY_BASE_DELAY_MS = 1500;

export function getRetryDelayMs(attempt) {
  return RETRY_BASE_DELAY_MS + attempt * 500;
}

const RETRYABLE_STATUSES = new Set([500, 502, 503, 504]);
const NON_RETRYABLE_NETWORK_CODES = new Set(['ERR_CANCELED', 'ECONNABORTED']);

export function shouldRetryOnError(error, attempt) {
  if (!error || error.config?.skipRetry) return false;
  if (attempt >= RETRY_MAX_ATTEMPTS) return false;
  if (error.response) {
    return RETRYABLE_STATUSES.has(error.response.status);
  }
  if (NON_RETRYABLE_NETWORK_CODES.has(error.code)) return false;
  return true;
}

// ─── Refresh single-flight ──────────────────────────────────────────
// 多个并发 401 共享同一次 /refresh — 防止 token rotation 浪费/竞态.
let _refreshInflight = null;

async function tryRefresh() {
  if (_refreshInflight) return _refreshInflight;
  _refreshInflight = (async () => {
    try {
      // 用裸 axios.post 不走 api 实例, 否则会触发 interceptor 死循环.
      // withCredentials 让浏览器带 km_refresh cookie.
      const resp = await axios.post('/api/auth/refresh', null, { withCredentials: true });
      const newToken = resp?.data?.token;
      if (newToken) {
        setAccessToken(newToken);
        return true;
      }
      return false;
    } catch {
      return false;
    } finally {
      _refreshInflight = null;
    }
  })();
  return _refreshInflight;
}

// ─── axios 实例 ──────────────────────────────────────────────────────
const api = axios.create({
  baseURL: '/api',
  timeout: 180000,
  withCredentials: true,  // 让浏览器自动带 refresh cookie
});

api.interceptors.request.use((config) => {
  const token = getAccessToken();
  if (token) {
    config.headers.set('Authorization', `Bearer ${token}`);
  }
  return config;
});

api.interceptors.response.use(
  (response) => response,
  async (error) => {
    const cfg = error.config;

    // 401 → 尝试 refresh 后重试一次 (不对 /auth/refresh /auth/logout 自身做)
    if (
      error.response?.status === 401 &&
      cfg &&
      !cfg.__refreshTried &&
      !cfg.url?.includes('/auth/refresh') &&
      !cfg.url?.includes('/auth/logout')
    ) {
      cfg.__refreshTried = true;
      const ok = await tryRefresh();
      if (ok) {
        return api(cfg);  // retry with new access token
      }
      // refresh 失败 — 清空内存 access token, 通知 AuthProvider 跳登录.
      clearAccessToken();
      window.dispatchEvent(new CustomEvent(AUTH_EXPIRED_EVENT));
      return Promise.reject(error);
    }

    // 5xx / network: silent retry covering pm2 restart window.
    if (cfg) {
      const attempt = cfg.__retryAttempt || 0;
      if (shouldRetryOnError(error, attempt)) {
        cfg.__retryAttempt = attempt + 1;
        await new Promise((resolve) => setTimeout(resolve, getRetryDelayMs(attempt)));
        return api(cfg);
      }
    }
    return Promise.reject(error);
  }
);

export default api;
