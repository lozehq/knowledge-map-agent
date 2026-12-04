import axios from 'axios'
import { authFetch } from '../lib/authFetch'  // P1 fix per 2026-04 audit

const api = axios.create({ baseURL: '/api', timeout: 180000 })

// Lazy-resolved to avoid circular-import with stores/router
let _router = null
let _authStore = null
export function registerRouterAndAuth(router, authStore) {
  _router = router
  _authStore = authStore
}

function readAuth() {
  return null  // Phase D: 已迁移到 client.js 内存 token, 老 services/api.js 走 fallback
}

api.interceptors.request.use(config => {
  const auth = readAuth()
  if (auth?.token) config.headers.Authorization = `Bearer ${auth.token}`
  return config
})

api.interceptors.response.use(r => r, err => {
  if (err.response?.status === 401) {
    try { _authStore?.logout?.() } catch { /* ignore */ }
    // Phase D: km_auth 已不再使用, 此处 no-op
    const current = _router?.currentRoute?.value?.fullPath
    if (_router && _router.currentRoute.value.name !== 'login') {
      _router.push({ name: 'login', query: current ? { redirect: current } : {} })
    } else if (!_router) {
      window.location.hash = '#/login'
    }
  }
  return Promise.reject(err)
})

export default api

export async function login(user, password) {
  const { data } = await api.post('/auth/login', { user, password })
  return data
}

export async function fetchSources() {
  const { data } = await api.get('/sources')
  return data.sources
}

export async function proxyStream(sourceIdx, model, body) {
  // P1 fix per 2026-04 audit: 改走统一 authFetch,删除局部 401 处理(逻辑等价)。
  // authFetch 会在 401 时清 km_auth + 跳 /login,这里直接处理非 401 错误即可。
  const resp = await authFetch('/api/proxy', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ sourceIdx, model, body, endpoint: '/chat/completions' })
  })
  if (!resp.ok) throw new Error(`API ${resp.status}: ${(await resp.text()).slice(0, 300)}`)
  return resp
}

export async function saveGeneration(data) {
  // R3++ (2026-04-26): 后端现在会返回 {ok, id, share_token}, 调用方(HomeView)
  // 解构出 share_token 存进 pinia 给 ResultView "复制分享链接" 用.
  const { data: resp } = await api.post('/generations', data)
  return resp
}

// 公开分享接口 — 不带 token 认证 (Authorization 头不发出) 也能调.
// axios 实例的 request interceptor 会自动加 Authorization, 但后端 share 路由
// 没挂 get_current_user, 多带的 header 会被忽略, 不影响.
export async function fetchSharedGeneration(token) {
  const { data } = await api.get(`/share/${encodeURIComponent(token)}`)
  return data
}

// 给老记录(2026-04-26 之前 share_token=NULL 的)按需生成一个 token.
// ResultView 在 store.shareTokens 没值时调一次, 之后稳定.
export async function ensureShareToken(genId) {
  const { data } = await api.post(`/generations/${genId}/share`)
  return data.share_token
}

export async function fetchGenerations(limit = 20) {
  const { data } = await api.get(`/generations?limit=${limit}`)
  return data.items
}

export async function getGeneration(id) {
  const { data } = await api.get(`/generations/${id}`)
  return data
}

export async function deleteGeneration(id) {
  return api.delete(`/generations/${id}`)
}


// ─── R3++ (2026-04-26 续): 后台异步生成任务 4 个 API ──────────────────────

export async function createJob(payload) {
  // payload: {input, tplType, model, sourceIdx?}
  // 返回: {jobId, status, queuePos, shareToken}
  const { data } = await api.post('/jobs', payload)
  return data
}

export async function getJob(jobId) {
  // 当前快照 (status / progress / streamText / html / shareToken / ...)
  const { data } = await api.get(`/jobs/${jobId}`)
  return data
}

export async function cancelJob(jobId) {
  const { data } = await api.post(`/jobs/${jobId}/cancel`)
  return data
}

export async function getJobTrace(jobId, params = {}) {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(params || {})) {
    if (value !== undefined && value !== null && value !== '') query.set(key, String(value))
  }
  const suffix = query.toString() ? `?${query.toString()}` : ''
  const { data } = await api.get(`/jobs/${jobId}/trace${suffix}`)
  return data
}

export async function getJobCheckpoints(jobId, params = {}) {
  const query = new URLSearchParams()
  for (const [key, value] of Object.entries(params || {})) {
    if (value !== undefined && value !== null && value !== '') query.set(key, String(value))
  }
  const suffix = query.toString() ? `?${query.toString()}` : ''
  const { data } = await api.get(`/jobs/${jobId}/checkpoints${suffix}`)
  return data
}

export async function getJobEvidence(jobId) {
  const { data } = await api.get(`/evidence/${jobId}?format=json`)
  return data
}

/**
 * Subscribe to a job's SSE stream using fetch + ReadableStream.
 *
 * Uses authFetch so Authorization injection and 401 redirect semantics stay
 * consistent with other non-axios requests.
 *
 * Returns the EventSource so callers can .close() it. handlers receive the
 * already-parsed event object {type, ...}.
 */
export function subscribeJobStream(jobId, handlers = {}) {
  const ctrl = new AbortController()
  ;(async () => {
    try {
      const resp = await authFetch(`/api/jobs/${jobId}/stream`, {
        method: 'GET',
        signal: ctrl.signal,
      })
      if (!resp.ok) {
        handlers.onError?.(new Error(`stream HTTP ${resp.status}`))
        return
      }
      const reader = resp.body.getReader()
      const decoder = new TextDecoder()
      let buffer = ''
      while (true) {
        const { done, value } = await reader.read()
        if (done) break
        buffer += decoder.decode(value, { stream: true })
        const lines = buffer.split('\n')
        buffer = lines.pop()
        for (const line of lines) {
          const t = line.trim()
          if (!t || !t.startsWith('data:')) continue
          const payload = t.slice(5).trim()
          if (!payload) continue
          try {
            const ev = JSON.parse(payload)
            handlers.onEvent?.(ev)
            if (ev.type === 'done') handlers.onDone?.(ev)
            if (ev.type === 'failed') handlers.onFailed?.(ev)
          } catch {
            // heartbeat / 非 JSON 行, 忽略
          }
        }
      }
      handlers.onClose?.()
    } catch (e) {
      if (e?.name !== 'AbortError') handlers.onError?.(e)
    }
  })()
  // 返回带 close 方法的句柄, 跟 EventSource 用法兼容
  return { close: () => ctrl.abort() }
}

// -- Knowledge Base API --
export async function getKnowledgeBases() {
  const { data } = await api.get('/kb/list')
  return data
}

export async function getEmbeddingConfig() {
  const { data } = await api.get('/sources/configured')
  const embedding = data?.embedding || {}
  return {
    model: embedding.model || '',
    sourceIdx: embedding.sourceIdx ?? embedding.source_idx ?? null,
  }
}

export async function createKnowledgeBase(name, description = '') {
  const { data } = await api.post('/kb', { name, description })
  return data
}

export async function deleteKnowledgeBase(id) {
  const { data } = await api.delete(`/kb/${id}`)
  return data
}

export async function uploadDocumentToKb(kbId, file, onProgress = null) {
  const formData = new FormData()
  formData.append('file', file)

  const { data } = await api.post(`/kb/upload?kb_id=${kbId}`, formData, {
    headers: {
      'Content-Type': 'multipart/form-data'
    },
    onUploadProgress: (progressEvent) => {
      if (onProgress && progressEvent.total) {
        onProgress(Math.round((progressEvent.loaded * 100) / progressEvent.total))
      }
    }
  })
  return data
}

// ─── 2026-05-02: 内置源探测 admin API ──────────────────────────────────────
// 这三个 endpoint 都需要 admin 角色, 后端用 require_admin 守门. 普通 user
// 调用会拿 403, 前端的 floating-nav 入口已根据 auth.user.role 隐藏, 但
// 不要把这当唯一防线 — 后端鉴权才是真守门.

/** GET /api/sources/configured — 返回 .env 当前激活的 N 个 source (不含 key). */
export async function fetchConfiguredSources() {
  const { data } = await api.get('/sources/configured')
  return data.sources
}

/** POST /api/sources/list-models — 仅 GET /v1/models, 不发 chat 探针. 用作"快速看
 * 看这把 key 能列出哪些 model" 的廉价探测. 后端有 60s/10次 rate-limit. */
export async function listUpstreamModels(baseUrl, apiKey) {
  const { data } = await api.post('/sources/list-models', { baseUrl, apiKey })
  return data
}

/** POST /api/sources/test — 完整探测: /v1/models + 每个候选 model 的 chat ping +
 * tool_calls 探针. payload 字段:
 *   baseUrl, apiKey               必填
 *   models?: string[]             不填=自动从 /v1/models 取前 maxModels 个
 *   maxModels: int (默认 8)       硬上限 30
 *   maxConcurrency: int (默认 3)  上游并发, 超过 8 后端会拒
 *   chatTimeoutSec, toolTimeoutSec
 *   skipToolIfChatFails: bool (默认 true) — chat 失败就不再探 tool_calls
 * 返回: {list_models_ok, results: [...], summary: {chat_ok_count,
 *        tool_calls_ok_count, recommended_models: [...]}, env_suggestion}
 */
export async function testSourceModels(payload) {
  // axios 默认 180s timeout (顶部 api 实例配的). 探针走 stream + concurrency,
  // 8 model × 60s tool_timeout / 3 concurrency = 最坏 ~160s, 还能塞进默认值.
  const { data } = await api.post('/sources/test', payload)
  return data
}
