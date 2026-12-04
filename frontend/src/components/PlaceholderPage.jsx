// src/components/PlaceholderPage.jsx — minimal shell shown while pages are unwired
//
// This is a foundation-phase artifact. As each page is wired up in commits 2-8,
// the corresponding pages/*.jsx will replace its <PlaceholderPage> usage with
// the real implementation. The placeholder exists so commit 1 builds & boots
// before any real page logic lands.

import { Link } from 'react-router-dom';

export default function PlaceholderPage({ name, route, ready = false }) {
  return (
    <div style={{
      minHeight: '100vh',
      display: 'grid',
      placeItems: 'center',
      padding: 'var(--space-8)',
      background: 'var(--bg-base)',
      color: 'var(--text-primary)',
    }}>
      <div style={{
        maxWidth: 560,
        padding: 'var(--space-9)',
        background: 'var(--bg-surface)',
        border: '1px solid var(--border-subtle)',
        borderRadius: 'var(--radius-xl)',
        boxShadow: 'var(--shadow-md)',
      }}>
        <div className="ds-label" style={{ marginBottom: 'var(--space-3)' }}>
          {ready ? '已就绪' : '占位 · PLACEHOLDER'}
        </div>
        <h1 className="ds-h1" style={{ marginBottom: 'var(--space-4)' }}>
          {name}
        </h1>
        <p className="ds-body-sm" style={{ marginBottom: 'var(--space-6)' }}>
          路由 <code className="ds-code">{route}</code> 已注册。后续 commit 会把
          <code className="ds-code"> _proto_jsx/</code> 中对应原型组件接入真实
          API（参见 PRD commit 计划）。
        </p>
        <div style={{ display: 'flex', gap: 'var(--space-3)', flexWrap: 'wrap' }}>
          <Link to="/" style={navLinkStyle}>← 首页</Link>
          <Link to="/login" style={navLinkStyle}>登录页</Link>
          <Link to="/history" style={navLinkStyle}>历史</Link>
          <Link to="/chat" style={navLinkStyle}>对话</Link>
          <Link to="/skills" style={navLinkStyle}>技能</Link>
          <Link to="/kb" style={navLinkStyle}>知识库</Link>
          <Link to="/admin/sources" style={navLinkStyle}>源探测</Link>
        </div>
      </div>
    </div>
  );
}

const navLinkStyle = {
  padding: '6px 12px',
  fontSize: 13,
  background: 'var(--bg-raised)',
  color: 'var(--text-primary)',
  border: '1px solid var(--border-subtle)',
  borderRadius: 'var(--radius-md)',
  textDecoration: 'none',
  fontFamily: 'inherit',
};
