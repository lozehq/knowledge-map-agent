// src/pages/ChatPage.jsx — commit 5b: thin wrapper around proto ChatPage
//
// Decision reversal from earlier 5b commit: instead of writing a simplified
// real-data ChatPage from scratch (losing skill/model/kb selectors, tool
// timeline, file uploads, all the rich UI), we go back to the original
// History/Skills/Kb pattern — proto component owns the UI; wrapper supplies
// real data via props (sessions / messages / onSendMessage / streamingText).
//
// commit 5d additions: wire the composer's three dropdown menus to real
// backends. Skills from /api/skills, models flattened from /api/sources,
// KBs from /api/kb/list. KB selection is lifted into the wrapper because
// send() needs to read activeKbIds at submit time.
//
// Schema adapter (backend → proto):
//   sessions:
//     backend: {id, title, model, sourceIdx, updatedAt, activeKbIds}
//     proto:   {id, title, time:'刚刚', bucket:'today'|'week'|'older', preview, running, pinned}
//   messages:
//     backend: {id, role, content, reasoningContent, toolCalls, toolCallId, files, time}
//     proto:   {id, role, text, files, blocks?, tools?, think?, meta?, streaming?}
//   skills:
//     backend: {id, name, description, ref_count, mtime_iso, cached}
//     proto:   {id, name, desc, refs?, time?, cached?}
//   models (FLATTENED across all sources):
//     backend: {sources:[{name, models:[modelId, ...]}, ...]}
//     proto:   [{id: modelId, name: modelId, sub: sourceName}]
//   kbs:
//     backend: {id:int, name, description, doc_count, created_at}
//     proto:   {id:'kb'+n, name, docs}
//
//   onSendMessage(text, opts) -> POST /api/chat/send + parse stream

import { useEffect, useMemo, useRef, useState, useCallback } from 'react';
import { useLocation, useNavigate, useParams } from 'react-router-dom';
import api, { getAccessToken } from '../api/client.js';  // Phase D 2026-05-08
import { useApi } from '../hooks/useApi.jsx';
import { ChatPage as ProtoChatPage } from '../_proto_jsx/app-chat.jsx';
import { extractFile, LIMITS } from '../lib/fileExtract.js';
import {
  adaptBackendMessage,
  buildMessageMeta,
  createPendingTool,
  initialChatStreamState,
  reduceChatStreamEvent,
  shouldFinalizeChatStream,
  shouldRehydrateChatStream,
  toChatFilePayloads,
} from '../utils/chatAdapters.js';

const LAST_CHAT_SESSION_KEY = 'km_last_chat_session_id';
const CHAT_STREAM_STALL_TIMEOUT_MS = 90_000;

function rememberLastChatSession(id) {
  const n = Number(id);
  if (!Number.isFinite(n) || n <= 0) return;
  try { sessionStorage.setItem(LAST_CHAT_SESSION_KEY, String(n)); } catch { /* ignore */ }
}

function looksLikeSecretChatContent(value) {
  const text = String(value || '').trim();
  if (text.length < 24 || text.length > 4096) return false;
  if (/\s/.test(text) || /[\u4e00-\u9fff]/.test(text)) return false;
  if (/^(bearer|sk|pk|rk|ott|sess|token)[-_.$A-Za-z0-9]{12,}$/i.test(text)) return true;
  if (/^eyJ[-_A-Za-z0-9]+\.[-_A-Za-z0-9]+\.[-_A-Za-z0-9]+$/.test(text)) return true;
  if (/^[-_.$A-Za-z0-9]{32,}$/.test(text) && /[A-Za-z]/.test(text) && /\d/.test(text)) return true;
  return false;
}

function hasExplicitToolIntent(value) {
  return /搜索|搜|查询|查|联网|互联网|新闻|最新|最近|今天|现在|网址|链接|http:|https:|www\./i.test(String(value || ''));
}

// ─────────────────────────────────────────────────────────────────────
// Adapters
// ─────────────────────────────────────────────────────────────────────

function bucketOf(updatedAt) {
  if (!updatedAt) return 'older';
  const d = new Date(updatedAt);
  if (isNaN(d.getTime())) return 'older';
  const diff = (Date.now() - d.getTime()) / 1000 / 86400;
  if (diff < 1) return 'today';
  if (diff < 7) return 'week';
  return 'older';
}
function fmtTime(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  const diff = (Date.now() - d.getTime()) / 1000;
  if (diff < 60)        return '刚刚';
  if (diff < 3600)      return `${Math.floor(diff / 60)} 分钟前`;
  if (diff < 86400)     return `${Math.floor(diff / 3600)} 小时前`;
  if (diff < 86400 * 2) return '昨天';
  if (diff < 86400 * 7) return `${Math.floor(diff / 86400)} 天前`;
  return d.toISOString().slice(5, 10);
}
function adaptSession(s) {
  return {
    id:       s.id,
    title:    s.title || '(未命名)',
    time:     fmtTime(s.updatedAt),
    bucket:   bucketOf(s.updatedAt),
    preview:  '',
    running:  false,
    pinned:   false,
  };
}
function adaptMessage(m) {
  return adaptBackendMessage(m);
}
function adaptSkill(s) {
  return {
    id:     s.id,
    name:   s.name,
    desc:   s.description || '',
    refs:   s.ref_count || 0,
    time:   s.mtime_iso || '',
    cached: !!s.cached,
  };
}
/**
 * Flatten {sources:[{name, models:[id,...]}]} into [{id, name, sub, sourceIdx}].
 *
 * R5 (2026-05-07): 同 source name + 同 modelId 才折叠 (多 key 池场景), 不同 name
 * 同 modelId 保留 (用户应该有的选). backend ai_proxy._candidate_source_indices
 * 会自动 fanout 到所有同 model 的 source 做 failover, UI 给第一个 sourceIdx 即可.
 *
 * 注意: 与 utils/homeAdapters.js#flattenSourceModels 保持同样的去重契约;
 * 测试见 frontend/test/home-adapters.test.mjs.
 */
function flattenModels(sourcesData) {
  if (!Array.isArray(sourcesData?.sources)) return [];
  const out = [];
  const seen = new Set();
  sourcesData.sources.forEach((src, sourceIdx) => {
    const sourceName = src?.name || `Source ${sourceIdx}`;
    for (const m of (src.models || [])) {
      const dedupKey = `${sourceName}\u0001${m}`;
      if (seen.has(dedupKey)) continue;
      seen.add(dedupKey);
      out.push({ id: `src${sourceIdx}:${m}`, modelId: m, name: m, sub: sourceName, group: sourceName, sourceIdx });
    }
  });
  return out;
}
function adaptKb(k) {
  return {
    id:   'kb' + k.id,            // proto expects string ids
    rawId: k.id,                  // numeric id needed for backend activeKbIds
    name: k.name,
    docs: k.doc_count || 0,
  };
}

export default function ChatPage() {
  const navigate = useNavigate();
  const location = useLocation();
  const { sessId } = useParams();
  const numSid = sessId && /^\d+$/.test(sessId) ? parseInt(sessId, 10) : null;
  // Audit fix #N5 (2026-05-05): /chat/abc 这种非数字 sessId 之前会静默回落到
  // "新会话"模式 — 用户敲错 URL 或拿到失效的分享链不会有任何反馈。
  // sessId 存在但非数字 + 不是 "new" sentinel → 视为非法路径, 渲染友好态。
  // (传 ?skill=... 给 /chat/new 是合法的, 不在此判定范围内。)
  const isInvalidSessId = sessId != null && sessId !== 'new' && numSid == null;
  const initialSkillId = useMemo(() => new URLSearchParams(location.search).get('skill') || '', [location.search]);

  // ── Sidebar list ──────────────────────────────────────────────
  const { data: listData, refetch: refetchSessions } = useApi(
    () => api.get('/chat/sessions').then((r) => r.data),
    []
  );
  const sessions = useMemo(
    () => (listData?.sessions || []).map(adaptSession),
    [listData]
  );

  useEffect(() => {
    if (numSid == null) return;
    rememberLastChatSession(numSid);
  }, [numSid]);

  useEffect(() => {
    if (sessId != null) return;
    const rawSessions = Array.isArray(listData?.sessions) ? listData.sessions : [];
    if (!rawSessions.length) return;
    const ids = rawSessions
      .map((s) => Number(s.id))
      .filter((id) => Number.isFinite(id) && id > 0);
    if (!ids.length) return;
    let target = ids[0];
    try {
      const remembered = Number(sessionStorage.getItem(LAST_CHAT_SESSION_KEY));
      if (ids.includes(remembered)) target = remembered;
    } catch { /* ignore */ }
    navigate('/chat/' + target, { replace: true });
  }, [sessId, listData, navigate]);

  // ── Active session detail ─────────────────────────────────────
  const { data: detailData, refetch: refetchDetail } = useApi(
    () => numSid == null
      ? Promise.resolve(null)
      : api.get(`/chat/sessions/${numSid}`).then((r) => r.data),
    [numSid]
  );

  // ── Composer dropdown data (parallel — all 3 fire on mount) ───
  const { data: skillsData }  = useApi(() => api.get('/skills').then((r) => r.data),   []);
  const { data: sourcesData, loading: sourcesLoading, error: sourcesError, refetch: refetchSources } = useApi(() => api.get('/sources').then((r) => r.data), []);
  const { data: kbsData }     = useApi(() => api.get('/kb/list').then((r) => r.data),  []);
  const [sourcesRetryCount, setSourcesRetryCount] = useState(0);

  const skills  = useMemo(() => (skillsData?.skills || []).map(adaptSkill),  [skillsData]);
  const models  = useMemo(() => flattenModels(sourcesData),                  [sourcesData]);
  const kbsList = useMemo(() => (kbsData || []).map(adaptKb),                [kbsData]);
  const [kbDocuments, setKbDocuments] = useState({});

  useEffect(() => {
    if (sourcesLoading || models.length > 0 || sourcesRetryCount >= 3) return undefined;
    const timer = window.setTimeout(() => {
      setSourcesRetryCount((count) => count + 1);
      refetchSources();
    }, 600 * (sourcesRetryCount + 1));
    return () => window.clearTimeout(timer);
  }, [sourcesLoading, models.length, sourcesRetryCount, refetchSources]);

  // ── KB selection state (lifted from proto) ────────────────────
  // Default to "all selected" — feels right for power users; they explicitly
  // toggle off any they don't want context from. If user has 0 KBs the
  // composer just shows "知识库 · 0".
  const [selectedKbIds, setSelectedKbIds] = useState([]);
  const [selectedKbDocKeys, setSelectedKbDocKeys] = useState([]);
  // Audit fix #4 (2026-05-05): 旧实现用 [kbsList.length] 触发"长度变了就回填",
  // 导致用户取消全选后再去 KB 页新建一个 → length 增加 → 全部被自动勾上,
  // 覆盖了用户"全不选"的意图。现在改成 useRef 一次性 init guard:
  // 只在第一次拿到非空 kbsList 时填充, 之后任何变化都不再重置。
  const kbInitRef = useRef(false);
  useEffect(() => {
    if (kbInitRef.current) return;
    if (kbsList.length === 0) return;
    kbInitRef.current = true;
    setSelectedKbIds(kbsList.map((k) => k.id));
  }, [kbsList]);

  const handleToggleKb = useCallback((kbStringId) => {
    setSelectedKbIds((ids) => {
      const selected = ids.includes(kbStringId);
      if (!selected) {
        setSelectedKbDocKeys((keys) => keys.filter((key) => !key.startsWith(`${kbStringId}::`)));
      }
      return selected ? ids.filter((x) => x !== kbStringId) : [...ids, kbStringId];
    });
  }, []);

  useEffect(() => {
    if (!kbsList.length) {
      setKbDocuments({});
      return;
    }
    let cancelled = false;
    Promise.all(kbsList.map(async (k) => {
      try {
        const { data } = await api.get(`/kb/${k.rawId}/documents`);
        return [k.id, data?.documents || []];
      } catch {
        return [k.id, []];
      }
    })).then((entries) => {
      if (!cancelled) setKbDocuments(Object.fromEntries(entries));
    });
    return () => {
      cancelled = true;
    };
  }, [kbsList]);

  const handleToggleKbDoc = useCallback((kbStringId, filename) => {
    const cleanName = String(filename || '').trim();
    if (!cleanName) return;
    const key = `${kbStringId}::${cleanName}`;
    setSelectedKbIds((ids) => ids.filter((id) => id !== kbStringId));
    setSelectedKbDocKeys((keys) => keys.includes(key) ? keys.filter((x) => x !== key) : [...keys, key]);
  }, []);

  // ── Session rename / delete (commit 5f) ──────────────────────
  // Both callbacks throw on backend error so the proto's modals keep their
  // open state — wrapper alerts the human-readable reason. On success we
  // refetchSessions() so the sidebar reflects the new title or removed row.
  // For delete: if we're currently viewing the deleted session, navigate to
  // /chat/new before refetch — otherwise the next render hits a 404 on
  // GET /api/chat/sessions/:deleted-id and shows ApiErrorShell instead of
  // a friendly empty state.

  const handleRenameSession = useCallback(async (sid, newTitle) => {
    try {
      await api.put(`/chat/sessions/${sid}`, { title: newTitle });
      refetchSessions();
    } catch (e) {
      alert('重命名失败：' + (e.response?.data?.detail || e.message || '未知错误'));
      throw e;
    }
  }, [refetchSessions]);

  const handleDeleteSession = useCallback(async (sid) => {
    try {
      await api.delete(`/chat/sessions/${sid}`);
      // If we deleted the active session, go to /chat/new before the
      // detail GET fires its 404. Compare as numbers because URL gives string.
      if (numSid != null && Number(sid) === numSid) {
        navigate('/chat/new');
      }
      refetchSessions();
    } catch (e) {
      alert('删除会话失败：' + (e.response?.data?.detail || e.message || '未知错误'));
      throw e;
    }
  }, [refetchSessions, numSid, navigate]);

  // commit 5h Phase 2: 归档 = 软删除. POST /api/chat/sessions/:id/archive 设
  // is_archived=1; 默认 list_sessions 过滤掉归档. 行为模型跟 delete 一样:
  // 如果当前正在看这个会话, 先 navigate('/chat/new') 再 refetch — 否则
  // detail GET 会 404 (因为 ?archived=false 默认排除归档的, 即使会话存在).
  const handleArchiveSession = useCallback(async (sid) => {
    try {
      await api.post(`/chat/sessions/${sid}/archive`);
      if (numSid != null && Number(sid) === numSid) {
        navigate('/chat/new');
      }
      refetchSessions();
    } catch (e) {
      alert('归档会话失败：' + (e.response?.data?.detail || e.message || '未知错误'));
      throw e;
    }
  }, [refetchSessions, numSid, navigate]);

  // ── Thread state ──────────────────────────────────────────────
  const [thread, setThread] = useState([]);
  const [streamState, setStreamState] = useState(() => initialChatStreamState());
  const [pendingFiles, setPendingFiles] = useState([]);
  const [sending, setSending] = useState(false);
  // 政策自动沉淀 toast: 后端 chat 流末尾推 policy.auto_ingested 事件时填充.
  // useEffect 8 秒后自动清空. null = 不显示. 失败条目不入 toast (后端已过滤).
  const [policyToast, setPolicyToast] = useState(null);
  useEffect(() => {
    if (!policyToast) return undefined;
    const timer = window.setTimeout(() => setPolicyToast(null), 8000);
    return () => window.clearTimeout(timer);
  }, [policyToast]);
  // Audit fix #1 + #2 (2026-05-05): replaced cancelledRef-pattern with a real
  // AbortController. 旧实现把 cancelledRef.current=true 放在 useEffect cleanup,
  // 但 cleanup 在每次 dep 变化都会触发, 流式中途被假阳性打断 (用户切会话/refetch
  // 都会让流被中断). 新实现:
  //   - sendAbortRef 保存当前 send 的 AbortController
  //   - useEffect 只在 session 切换时 abort 旧 send (有意取消)
  //   - fetch 接 signal, AbortError 在 catch 里被吞掉不报错
  const sendAbortRef = useRef(null);
  const activeSendSessionRef = useRef(numSid);
  const mountedRef = useRef(false);
  const sendingRef = useRef(false);
  const prevNumSidRef = useRef(numSid);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    sendingRef.current = sending;
  }, [sending]);

  const abortChatStream = useCallback((reason) => {
    const current = sendAbortRef.current;
    if (!current) return;
    try {
      console.warn(`[chat-stream] abort reason=${reason}`, { sessId, numSid, activeSid: activeSendSessionRef.current, sending: sendingRef.current });
    } catch { /* ignore */ }
    try { current.abort(reason); } catch { /* ignore */ }
    sendAbortRef.current = null;
    activeSendSessionRef.current = null;
  }, [numSid, sessId]);

  useEffect(() => {
    if (sendAbortRef.current && activeSendSessionRef.current == null && numSid != null) {
      activeSendSessionRef.current = numSid;
    } else if (sendAbortRef.current && activeSendSessionRef.current !== numSid) {
      abortChatStream('session-switch');
    }
    prevNumSidRef.current = numSid;
  }, [abortChatStream, numSid]);

  useEffect(() => {
    if (sessId === 'new') {
      if (sendAbortRef.current && activeSendSessionRef.current == null) return;
      abortChatStream('new-chat');
      setThread([]);
      setStreamState(initialChatStreamState());
      setPendingFiles([]);
      setSending(false);
    }
  }, [abortChatStream, sessId]);

  useEffect(() => {
    if (sendingRef.current) return;
    if (detailData?.messages) {
      setThread(detailData.messages.map(adaptMessage));
    } else if (numSid == null) {
      setThread([]);
    }
    setStreamState(initialChatStreamState());
  }, [detailData, numSid]);

  useEffect(() => {
    if (!numSid || sending) return undefined;
    const messages = Array.isArray(detailData?.messages) ? detailData.messages : [];
    const last = messages[messages.length - 1];
    if (last?.role !== 'user') return undefined;
    const lastAt = new Date(last.time || '').getTime();
    if (!Number.isFinite(lastAt) || Date.now() - lastAt > 30 * 60 * 1000) return undefined;
    let ticks = 0;
    const timer = window.setInterval(() => {
      ticks += 1;
      refetchDetail();
      refetchSessions();
      if (ticks >= 40) window.clearInterval(timer);
    }, 3000);
    return () => window.clearInterval(timer);
  }, [detailData, numSid, refetchDetail, refetchSessions, sending]);

  const handleAttachFiles = useCallback(async (files) => {
    const incoming = Array.from(files || []);
    if (!incoming.length) return;
    const existingSize = pendingFiles.reduce((sum, f) => sum + Number(f?.size || 0), 0);
    let acceptedSize = existingSize;
    const jobs = [];
    for (const file of incoming) {
      const uid = `file-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      const size = Number(file?.size || 0);
      if (acceptedSize + size > LIMITS.totalAdded) {
        jobs.push({ uid, file, immediate: { type: 'error', _uid: uid, name: file?.name || '附件', size, error: `附件总大小超过 ${Math.round(LIMITS.totalAdded / 1024 / 1024)}MB 上限` } });
        continue;
      }
      acceptedSize += size;
      jobs.push({ uid, file });
    }
    setPendingFiles((prev) => [...prev, ...jobs.map(({ uid, file, immediate }) => immediate || { type: 'loading', _uid: uid, name: file?.name || '附件', size: file?.size || 0 })]);
    await Promise.all(jobs.map(async ({ uid, file, immediate }) => {
      if (immediate) return;
      const extracted = await extractFile(file);
      setPendingFiles((prev) => prev.map((item) => item?._uid === uid ? { ...extracted, _uid: uid } : item));
    }));
  }, [pendingFiles]);

  const handleRemovePendingFile = useCallback((idx) => {
    setPendingFiles((prev) => prev.filter((_, i) => i !== idx));
  }, []);

  const rehydrateSession = useCallback(async (sid) => {
    if (!sid) return false;
    try {
      const { data } = await api.get(`/chat/sessions/${sid}`);
      if (mountedRef.current && Array.isArray(data?.messages)) {
        setThread(data.messages.map(adaptMessage));
        return true;
      }
    } catch {
      return false;
    }
    return false;
  }, []);

  const handleCancelStreaming = useCallback(() => {
    abortChatStream('user-stop');
  }, [abortChatStream]);

  // ── Send ──────────────────────────────────────────────────────
  const handleSend = useCallback(async (text, opts = {}) => {
    const cleanText = String(text || '').trim();
    const sendFiles = Array.isArray(opts.files) ? opts.files : pendingFiles;
    const readyFiles = sendFiles.filter((f) => f?.type !== 'loading' && f?.type !== 'error');
    if ((!cleanText && readyFiles.length === 0) || sending) return;
    const selectedSendModel = opts.model || models[0] || null;
    if (!selectedSendModel) {
      setThread((t) => [...t, {
        id: 'blocked-model-' + Date.now(),
        role: 'system',
        text: '模型列表未加载完成，请刷新页面或重新登录后重试。',
        content: '模型列表未加载完成，请刷新页面或重新登录后重试。',
      }]);
      return;
    }
    if (looksLikeSecretChatContent(cleanText)) {
      setThread((t) => [...t, {
        id: 'blocked-secret-' + Date.now(),
        role: 'system',
        text: '已拦截疑似密钥或登录令牌内容，未发送。',
        content: '已拦截疑似密钥或登录令牌内容，未发送。',
      }]);
      return;
    }
    setSending(true);
    const wantsTools = hasExplicitToolIntent(cleanText);
    const toolsEnabled = opts.webEnabled !== false || wantsTools;
    const startStreamState = initialChatStreamState();
    if (toolsEnabled && wantsTools) startStreamState.tools = [createPendingTool()];
    setStreamState(startStreamState);

    // 每次 send 创建新 AbortController; useEffect cleanup / 用户 cancel 时
    // 调 .abort() 即可干净取消(fetch 抛 AbortError, reader.read() 抛 AbortError,
    // 走 catch 分支静默处理, 不会变成"发送失败"红字)。
    const ctrl = new AbortController();
    sendAbortRef.current = ctrl;
    activeSendSessionRef.current = numSid;
    let streamStallTimer = null;
    const clearStreamStallTimer = () => {
      if (streamStallTimer) {
        window.clearTimeout(streamStallTimer);
        streamStallTimer = null;
      }
    };
    const armStreamStallTimer = () => {
      clearStreamStallTimer();
      streamStallTimer = window.setTimeout(() => {
        if (!ctrl.signal.aborted) ctrl.abort('stream-stall');
      }, CHAT_STREAM_STALL_TIMEOUT_MS);
    };

    const fileNames = readyFiles.map((f) => f?.name || '附件').filter(Boolean);
    const numericKbIds = selectedKbIds
      .map((sid) => kbsList.find((k) => k.id === sid)?.rawId)
      .filter((x) => Number.isFinite(x));
    const activeKbDocs = selectedKbDocKeys
      .map((key) => {
        const splitAt = key.indexOf('::');
        const kbStringId = splitAt >= 0 ? key.slice(0, splitAt) : '';
        const filename = splitAt >= 0 ? key.slice(splitAt + 2) : '';
        const kb = kbsList.find((k) => k.id === kbStringId);
        return kb && filename ? { kb_id: kb.rawId, filename } : null;
      })
      .filter(Boolean);

    const userTurn = {
      id: 'tmp-user-' + Date.now(),
      role: 'user',
      text: cleanText,
      content: cleanText,
      files: fileNames,
      skillName: opts.skill?.name || '',
      kbCount: numericKbIds.length + activeKbDocs.length,
      rawFiles: readyFiles,
      filePayloads: readyFiles,
    };
    setThread((t) => [...t, userTurn]);

    let token = '';
    token = getAccessToken() || '';  // Phase D: 从内存拿 access token

    let assistantText = '';
    let finalStreamState = startStreamState;
    let newSessionId = null;
    let sessionIdForSend = numSid;
    let aborted = false;
    let abortReason = '';
    let navigatedToSession = false;
    try {
      if (sessionIdForSend == null) {
        const { data: created } = await api.post('/chat/sessions', {
          title: cleanText.slice(0, 30) || '新对话',
          model: selectedSendModel.modelId || selectedSendModel.id || '',
          sourceIdx: Number.isFinite(Number(selectedSendModel.sourceIdx)) ? Number(selectedSendModel.sourceIdx) : 0,
          activeKbIds: numericKbIds,
        });
        const createdId = Number(created?.id);
        if (!Number.isFinite(createdId) || createdId <= 0) {
          throw new Error('创建会话失败：后端未返回有效会话 ID');
        }
        sessionIdForSend = createdId;
        newSessionId = createdId;
        activeSendSessionRef.current = createdId;
        rememberLastChatSession(createdId);
        if (mountedRef.current) {
          navigatedToSession = true;
          navigate('/chat/' + createdId, { replace: true });
          refetchSessions();
        }
      }
      const filePayloads = await toChatFilePayloads(readyFiles);
      armStreamStallTimer();
      const res = await fetch('/api/chat/send', {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          ...(token ? { Authorization: `Bearer ${token}` } : {}),
        },
        body: JSON.stringify({
          sessionId:    sessionIdForSend,
          content:      cleanText,
          model:        selectedSendModel.modelId || selectedSendModel.id || '',
          sourceIdx:    Number.isFinite(Number(selectedSendModel.sourceIdx)) ? Number(selectedSendModel.sourceIdx) : 0,
          skillId:      opts.skill?.id || '',
          enableTools:  toolsEnabled,
          activeKbIds:  numericKbIds,
          activeKbDocs: activeKbDocs,
          files:        filePayloads,
        }),
        signal: ctrl.signal,
      });
      if (!res.ok) {
        throw new Error(`HTTP ${res.status}: ${(await res.text()).slice(0, 200)}`);
      }
      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buf = '';
      // AbortError 由 reader.read() 自然抛出 → 落到 catch 分支被 aborted=true 标记;
      // 不再依赖 React effect 顺序设置的标志位。
      while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        armStreamStallTimer();
        buf += decoder.decode(value, { stream: true });
        let idx;
        while ((idx = buf.indexOf('\n\n')) >= 0) {
          const frame = buf.slice(0, idx);
          buf = buf.slice(idx + 2);
          for (const line of frame.split('\n')) {
            const payload = line.startsWith('data: ') ? line.slice(6) : line;
            if (!payload || payload.startsWith(':')) continue;
            if (payload === '[DONE]') continue;
            try {
              const ev = JSON.parse(payload);
              // 政策自动沉淀: 后端 [DONE] 之前推一次 policy.auto_ingested,
              // items = [{url, doc_id, title, regions, topics, ok, reused}]
              if (ev?.type === 'policy.auto_ingested' && Array.isArray(ev.items)) {
                const okItems = ev.items.filter((it) => it && it.ok);
                if (okItems.length > 0 && mountedRef.current) {
                  setPolicyToast({ items: okItems, ts: Date.now() });
                }
              }
              finalStreamState = reduceChatStreamEvent(finalStreamState, ev);
              if (finalStreamState.sessionId) {
                newSessionId = finalStreamState.sessionId;
                rememberLastChatSession(newSessionId);
                if (!navigatedToSession && numSid == null && mountedRef.current) {
                  navigatedToSession = true;
                  navigate('/chat/' + newSessionId, { replace: true });
                }
              }
              assistantText = finalStreamState.streamingText;
              if (mountedRef.current) setStreamState(finalStreamState);
            } catch { /* non-JSON frame */ }
          }
        }
      }
    } catch (err) {
      // AbortError 是有意取消(切会话/卸载),不要弹"发送失败"。
      if (err?.name === 'AbortError' || ctrl.signal.aborted) {
        aborted = true;
        abortReason = typeof ctrl.signal.reason === 'string' ? ctrl.signal.reason : '';
        if (abortReason === 'stream-stall' && mountedRef.current) {
          setThread((t) => [...t, {
            id: 'stream-stall-' + Date.now(),
            role: 'system',
            text: '连接长时间没有返回数据，已自动结束本次生成。可以重新发送，或切换模型后再试。',
            content: '连接长时间没有返回数据，已自动结束本次生成。可以重新发送，或切换模型后再试。',
          }]);
        }
      } else {
        const msg = err?.message || '发送失败';
        if (mountedRef.current) {
          setThread((t) => [...t, {
            id: 'err-' + Date.now(),
            role: 'system',
            text: `发送失败：${msg}`,
            content: `发送失败：${msg}`,
          }]);
        }
      }
    } finally {
      clearStreamStallTimer();
      // 释放 controller 引用(如果还是当前的); 后续 abort 不再误伤新 send
      if (sendAbortRef.current === ctrl) {
        sendAbortRef.current = null;
        activeSendSessionRef.current = null;
      }

      if (shouldFinalizeChatStream({ aborted, abortReason })) {
        const realTools = finalStreamState.tools.filter((t) => !t.pending);
        const sidToRehydrate = finalStreamState.sessionId || newSessionId || numSid;
        const rehydrated = sidToRehydrate && shouldRehydrateChatStream({ aborted, abortReason })
          ? await rehydrateSession(sidToRehydrate)
          : false;
        let finalAssistantText = assistantText;
        if (!finalAssistantText && aborted && abortReason === 'user-stop') {
          finalAssistantText = finalStreamState.reasoningText
            ? '> 已停止生成。已保留上方思考过程，可以继续追问或点击重新生成。'
            : '> 已停止生成。可以继续追问或重新发送。';
        } else if (!finalAssistantText && finalStreamState.reasoningText && !realTools.length) {
          finalAssistantText = `> ⚠️ **模型只输出了思考过程,未生成正式答复**
>
> 建议点击重新生成重试,或切换到非 reasoning 模型。`;
        }
        if (!rehydrated && mountedRef.current && (finalAssistantText || finalStreamState.reasoningText || realTools.length || finalStreamState.warnings.length || finalStreamState.errors.length)) {
          const streamMeta = finalStreamState.usage
            ? buildMessageMeta({ usage: finalStreamState.usage, time: new Date().toISOString() })
            : buildMessageMeta({ time: new Date().toISOString() });
          setThread((t) => [...t, {
            id: 'tmp-asst-' + Date.now(),
            role: 'assistant',
            text: finalAssistantText,
            content: finalAssistantText,
            think: finalStreamState.reasoningText,
            tools: realTools,
            warnings: finalStreamState.warnings,
            errors: finalStreamState.errors,
            meta: streamMeta,
          }]);
        }
        if (!rehydrated && mountedRef.current && finalStreamState.error && !assistantText && finalStreamState.errors.length === 0) {
          setThread((t) => [...t, {
            id: 'stream-err-' + Date.now(),
            role: 'system',
            text: `发送失败：${finalStreamState.error}`,
            content: `发送失败：${finalStreamState.error}`,
          }]);
        }
      }
      // 这些清理无论是否 aborted 都要做 — 否则 sending 会卡死
      if (mountedRef.current) {
        setStreamState(initialChatStreamState());
        setPendingFiles([]);
        setSending(false);
        refetchSessions();
      }
    }
  }, [numSid, sending, refetchSessions, selectedKbIds, selectedKbDocKeys, kbsList, pendingFiles, navigate, models, rehydrateSession]);

  // ── Regenerate / Feedback / EditResend ──────────────────────
  const truncateFromUserMessage = useCallback(async (userMessage) => {
    const fromId = Number(userMessage?.id);
    if (!numSid || !Number.isFinite(fromId) || fromId < 1) return;
    await api.post(`/chat/sessions/${numSid}/truncate`, { fromId });
  }, [numSid]);

  const handleRegenerate = useCallback(async (messageId) => {
    const idx = thread.findIndex((m) => String(m.id) === String(messageId));
    if (idx < 0) return;
    let userIdx = -1;
    let userMessage = null;
    for (let i = idx - 1; i >= 0; i--) {
      if (thread[i]?.role === 'user') {
        userIdx = i;
        userMessage = thread[i];
        break;
      }
    }
    const userText = userMessage?.text || userMessage?.content || '';
    if (!userText) return;
    try { await truncateFromUserMessage(userMessage); } catch { /* ignore */ }
    setThread((t) => t.slice(0, userIdx));
    handleSend(userText, { files: userMessage?.rawFiles || userMessage?.filePayloads || [] });
  }, [thread, handleSend, truncateFromUserMessage]);

  const handleFeedback = useCallback(async (messageId, type, category) => {
    // POST feedback to backend (best-effort; swallow errors)
    try {
      await api.post(`/chat/messages/${messageId}/feedback`, { type, category });
    } catch {
      // Feedback API may not exist yet — that's fine, just store locally
    }
  }, []);

  const handleEditResend = useCallback(async (messageId, newText) => {
    const idx = thread.findIndex((m) => String(m.id) === String(messageId));
    if (idx < 0) return;
    const userMessage = thread[idx];
    try { await truncateFromUserMessage(userMessage); } catch { /* ignore */ }
    setThread((t) => t.slice(0, idx));
    handleSend(newText, { files: userMessage?.rawFiles || userMessage?.filePayloads || [] });
  }, [thread, handleSend, truncateFromUserMessage]);

  // Audit fix #N5 (2026-05-05): 非法 sessId 早返回友好态, 不进 ProtoChatPage 渲染。
  if (isInvalidSessId) {
    return (
      <div className="page">
        <div className="page-shell">
          <h1 className="page-title">会话不存在</h1>
          <div className="card" style={{ padding: 20, marginTop: 16 }}>
            <div className="ds-body-sm" style={{ color: 'var(--text-secondary)', marginBottom: 12 }}>
              路径 <code className="mono">/chat/{sessId}</code> 不是有效的会话 ID
              (会话 ID 应为数字, 例如 <code className="mono">/chat/42</code>)。
              可能原因: 会话已被删除、URL 输错, 或分享链已失效。
            </div>
            <button
              className="btn btn-primary btn-sm"
              onClick={() => navigate('/chat/new', { replace: true })}
            >
              开始新对话
            </button>
          </div>
        </div>
      </div>
    );
  }

  return (
    <>
      <ProtoChatPage
        navigate={navigate}
        sessionId={numSid != null ? String(numSid) : null}
        sessions={sessions}
        messages={thread}
        onSendMessage={handleSend}
        sending={sending}
        streamingText={streamState.streamingText}
        streamingReasoning={streamState.reasoningText}
        streamingTools={streamState.tools}
        streamWarnings={streamState.warnings}
        streamError={streamState.error}
        initialSkillId={initialSkillId}
        skills={skills}
        models={models}
        modelsLoading={sourcesLoading}
        modelsError={sourcesError}
        kbsList={kbsList}
        kbDocuments={kbDocuments}
        selectedKbIds={selectedKbIds}
        selectedKbDocKeys={selectedKbDocKeys}
        onToggleKb={handleToggleKb}
        onToggleKbDoc={handleToggleKbDoc}
        pendingFiles={pendingFiles}
        onAttachFiles={handleAttachFiles}
        onRemovePendingFile={handleRemovePendingFile}
        onRenameSession={handleRenameSession}
        onDeleteSession={handleDeleteSession}
        onArchiveSession={handleArchiveSession}
        onRegenerate={handleRegenerate}
        onFeedback={handleFeedback}
        onEditResend={handleEditResend}
        onCancelStreaming={handleCancelStreaming}
      />
      {policyToast?.items?.length ? (
        <div
          role="status"
          aria-live="polite"
          style={{
            position: 'fixed',
            right: 24,
            bottom: 24,
            zIndex: 9999,
            maxWidth: 360,
            padding: '14px 16px',
            borderRadius: 10,
            background: 'var(--bg-elevated, #1c1c1c)',
            color: 'var(--text-primary, #fff)',
            boxShadow: '0 12px 36px rgba(0,0,0,0.32)',
            border: '1px solid var(--border-default, #333)',
            fontFamily: 'var(--font-sans, system-ui)',
            display: 'flex',
            gap: 10,
            alignItems: 'flex-start',
          }}
        >
          <div style={{ fontSize: 18, lineHeight: 1, paddingTop: 1 }} aria-hidden>📌</div>
          <div style={{ flex: 1, minWidth: 0 }}>
            <div style={{ fontSize: 13, fontWeight: 600, marginBottom: 4 }}>
              已自动沉淀 {policyToast.items.length} 篇政策到{' '}
              <a
                href="#/policy-graph"
                style={{ color: 'var(--text-primary, #fff)', textDecoration: 'underline' }}
              >
                政策网格 →
              </a>
            </div>
            <ul style={{ margin: 0, paddingLeft: 16, fontSize: 12, color: 'var(--text-secondary, #aaa)', lineHeight: 1.5 }}>
              {policyToast.items.slice(0, 3).map((it, idx) => (
                <li key={(it.url || it.doc_id || idx)} title={it.url || ''}>
                  {String(it.title || '(无标题)').slice(0, 40)}
                  {it.reused ? ' · 已收录' : null}
                </li>
              ))}
              {policyToast.items.length > 3 ? (
                <li>…还有 {policyToast.items.length - 3} 条</li>
              ) : null}
            </ul>
          </div>
          <button
            type="button"
            onClick={() => setPolicyToast(null)}
            aria-label="关闭沉淀提示"
            style={{
              background: 'transparent',
              border: 'none',
              cursor: 'pointer',
              color: 'var(--text-tertiary, #888)',
              fontSize: 18,
              lineHeight: 1,
              padding: 0,
              marginLeft: 4,
            }}
          >
            ×
          </button>
        </div>
      ) : null}
    </>
  );
}

