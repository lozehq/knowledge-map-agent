// src/hooks/useApi.js — minimal data-fetching primitive
//
// Intentional design: zero deps, zero magic. Trade-off vs TanStack Query
// (~13kb) or SWR (~5kb): we don't get caching/dedup/auto-revalidate, but
// we don't need them yet — every screen fetches once on mount and the
// user manually re-navigates to refresh. If/when we hit:
//   - the same endpoint hit by 3+ components on one page (dedup)
//   - "stale-while-revalidate" needs (e.g. job list polling)
//   - background refetch on window focus
// then swap this for React Query and the call site barely changes.
//
// Cancellation: the cleanup flag prevents setState after unmount.
// We do NOT abort the underlying axios request on unmount — that's a
// micro-optimization not worth the AbortController boilerplate yet.

import { useCallback, useEffect, useRef, useState } from 'react';
import Icon from '../components/Icon.jsx';

export function useApi(fetcher, deps = []) {
  const [data, setData]       = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError]     = useState(null);
  const fetcherRef = useRef(fetcher);
  fetcherRef.current = fetcher;

  useEffect(() => {
    let cancelled = false;
    setLoading(true);
    setError(null);

    Promise.resolve()
      .then(() => fetcherRef.current())
      .then((d) => { if (!cancelled) setData(d); })
      .catch((e) => { if (!cancelled) setError(e); })
      .finally(() => { if (!cancelled) setLoading(false); });

    return () => { cancelled = true; };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);

  // refetch lets call sites trigger a manual reload without remounting
  const refetch = useCallback(() => {
    setLoading(true);
    setError(null);
    return Promise.resolve()
      .then(() => fetcherRef.current())
      .then((d) => setData(d))
      .catch((e) => setError(e))
      .finally(() => setLoading(false));
  }, []);

  return { data, loading, error, refetch };
}

// ─────────────────────────────────────────────────────────────────────
// Loading + error UI primitives
// ─────────────────────────────────────────────────────────────────────
// Used by HistoryPage / SkillsPage / KbPage / etc. so the empty-state
// look is consistent across the app. We keep them as plain components
// (not wrapped in useApi) so callers can decide WHEN to show them and
// can wrap them in their own page chrome (rail vs. no-rail layouts).

export function ApiLoadingShell({ title, subtitle = '加载中…' }) {
  return (
    <div className="page">
      <div className="page-shell">
        <h1 className="page-title">{title}</h1>
        <p className="page-subtitle">{subtitle}</p>
        <div style={{ display: 'flex', alignItems: 'center', gap: 8, color: 'var(--text-tertiary)', marginTop: 24 }}>
          <Icon name="loader" size={14} style={{ animation: 'spin 1s linear infinite' }} />
          <span className="ds-body-sm">正在加载数据</span>
        </div>
      </div>
    </div>
  );
}

export function ApiErrorShell({ title, error, onRetry }) {
  const detail =
    error?.response?.data?.detail ||
    error?.response?.data?.error  ||
    error?.message ||
    '未知错误';
  return (
    <div className="page">
      <div className="page-shell">
        <h1 className="page-title">{title}</h1>
        <div className="card" style={{ padding: 20, marginTop: 16, borderColor: 'var(--accent-danger, #c44)' }}>
          <div className="row" style={{ gap: 8, alignItems: 'center', marginBottom: 8 }}>
            <Icon name="alert-circle" size={14} />
            <span className="ds-h3" style={{ margin: 0 }}>加载失败</span>
          </div>
          <div className="ds-body-sm" style={{ color: 'var(--text-secondary)' }}>{detail}</div>
          {onRetry && (
            <button className="btn btn-primary btn-sm" style={{ marginTop: 12 }} onClick={onRetry}>
              <Icon name="refresh" size={12} /> 重试
            </button>
          )}
        </div>
      </div>
    </div>
  );
}
