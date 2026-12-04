// src/hooks/useSSE.jsx — Bearer-authed Server-Sent Events client
//
// Why not native EventSource:
//   The browser EventSource API doesn't allow custom request headers
//   (W3C spec doesn't expose it). Our backend uses HTTPBearer strict —
//   the JWT must travel in the Authorization header. So we re-implement
//   the SSE wire format on top of fetch + ReadableStream. ~50 lines is
//   cheaper than a new dependency, and the wire format is trivial.
//
// Wire format we parse (matches FastAPI StreamingResponse output):
//   data: {"type":"stream","chunk":"hello"}\n\n   ← event with JSON payload
//   : heartbeat\n\n                                ← server keep-alive (skip)
//
// Reconnection policy: on AbortError (component unmount) we don't reconnect.
// On network/parse error we surface via `error` and let the caller decide.
// For ResultPage, the caller refetches the snapshot and re-mounts the hook
// (URL changes act as the dependency) — this is enough for our "single-job"
// page that doesn't need fancy multiplexed reconnection logic.
//
// Stale-closure avoidance:
//   onEvent is held via a ref so the callback can read fresh React state
//   without being a useEffect dep (which would tear down the stream on
//   every render).

import { useEffect, useRef, useState } from 'react';
import { getAccessToken } from '../api/client.js';  // Phase D 2026-05-08
import { parseSseFrames } from '../utils/sseParser.js';

export function useSSE(url, onEvent, { enabled = true } = {}) {
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState(null);

  // Pin onEvent so its identity doesn't trigger reconnects.
  const onEventRef = useRef(onEvent);
  useEffect(() => { onEventRef.current = onEvent; });

  useEffect(() => {
    if (!enabled || !url) return undefined;

    const abort = new AbortController();
    let cancelled = false;
    setError(null);

    (async () => {
      let token = '';
      try {
        token = getAccessToken() || '';  // Phase D: 从内存拿 access token
      } catch { /* ignore */ }

      try {
        const res = await fetch(url, {
          headers: token ? { Authorization: `Bearer ${token}` } : {},
          signal: abort.signal,
        });
        if (!res.ok) throw new Error(`SSE HTTP ${res.status}`);
        if (!cancelled) setConnected(true);

        const reader = res.body.getReader();
        const decoder = new TextDecoder();
        let buf = '';

        while (!cancelled) {
          const { done, value } = await reader.read();
          if (done) break;
          buf += decoder.decode(value, { stream: true });

          buf = parseSseFrames(buf, (ev) => onEventRef.current?.(ev));
        }
      } catch (e) {
        if (e.name !== 'AbortError' && !cancelled) {
          setError(e);
        }
      } finally {
        if (!cancelled) setConnected(false);
      }
    })();

    return () => {
      cancelled = true;
      abort.abort();
    };
     
  }, [url, enabled]);

  return { connected, error };
}
