// P1 fix per 2026-04 audit
//
// 原生 fetch() 不走 axios 拦截器,导致流式接口(如 /api/chat/send,/api/proxy)
// 在 token 过期时不会自动登出 + 跳登录页,用户卡在"看似已登录但每次发送都失败"
// 的状态。这个 helper 是统一的 401 处理入口,语义上等同 axios 拦截器:
//
//   1. 自动注入 Authorization: Bearer <token>
//   2. 401 时清内存 token + 通知 AuthProvider + 推到 /login
//   3. 其它响应原样返回 Response,调用方仍可 stream / json / text
//
// 注意:
//   - access token 只存在 frontend/src/api/authToken.js 的内存变量中。
//   - sessionStorage.removeItem('km_auth') 仅清理旧版本残留。
//   - 401 之外的错误不在这里 throw,留给调用方决定(流式接口要自己处理 SSE
//     的 5xx,跟普通 JSON 接口的处理方式不同)。

import { AUTH_EXPIRED_EVENT, clearAccessToken, getAccessToken } from '../api/authToken.js'

let _router = null
let _authStore = null

/**
 * Inject router + auth store (call once from main.js after pinia/router are set up).
 * Avoids circular imports — same pattern as services/api.js.
 */
export function registerAuthFetchDeps(router, authStore) {
  _router = router
  _authStore = authStore
}

function _redirectToLogin() {
  try { _authStore?.logout?.() } catch { /* logout may fail if store not ready */ }
  clearAccessToken()
  if (typeof window !== 'undefined') {
    try { window.dispatchEvent(new CustomEvent(AUTH_EXPIRED_EVENT)) } catch { /* browser event may be unavailable */ }
    try { window.sessionStorage?.removeItem('km_auth') } catch { /* private mode */ }
  }
  if (_router) {
    const route = _router.currentRoute?.value
    if (route?.name !== 'login') {
      const current = route?.fullPath
      _router.push({ name: 'login', query: current ? { redirect: current } : {} })
    }
  } else if (typeof window !== 'undefined') {
    // Fallback for code paths where the router didn't get registered yet
    // (eg. very early app boot). hash-history aware.
    window.location.hash = '#/login'
  }
}

/**
 * Wrapped fetch() that mirrors axios's 401 → redirect-to-login behavior.
 *
 * @param {string} url
 * @param {RequestInit} [options]
 * @returns {Promise<Response>}
 */
export async function authFetch(url, options = {}) {
  const token = getAccessToken()
  const headers = new Headers(options.headers || {})
  if (token && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${token}`)
  }

  const resp = await fetch(url, { ...options, headers })

  if (resp.status === 401) {
    _redirectToLogin()
    // Surface a clear error so the caller's catch block doesn't surface a
    // generic "HTTP 401" — the caller is welcome to ignore it (the redirect
    // already happened) but it shouldn't be silently swallowed.
    throw new Error('登录已过期，请重新登录')
  }

  return resp
}
