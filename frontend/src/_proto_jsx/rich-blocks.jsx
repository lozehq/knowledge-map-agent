// =========================================================================
// RichBlocks — comprehensive AI output renderer
// Supports: h1/h2/h3, p, bullet, table, callout, sources, tldr, toc,
//           kv, compare, dataMatrix, progress, timeline, tabs, quote,
//           collapse, code, suggestions, image
// (ESM port — keeps the rb-prefixed aliases to minimize churn)
// =========================================================================
import React, { useState as rbUseState, useMemo as rbUseMemo } from 'react';
import Icon from '../components/Icon.jsx';

// -------------------------------------------------------------------------
// Inline renderer:
//   {label https://url}   → external link with ↗
//   **bold**              → <strong>
//   ==highlight==         → <mark>
//   [1]                   → citation pill
//   `code`                → inline <code>
// -------------------------------------------------------------------------
export const renderInline = (text, citationMap) => {
  if (!text) return null;
  const parts = [];
  const regex = /\{([^}]+?)\s+(https?:\/\/[^\s}]+)\}|\*\*([^*]+)\*\*|==([^=]+)==|\[(\d+)\]|`([^`]+)`/g;
  let last = 0, m, key = 0;
  while ((m = regex.exec(text)) !== null) {
    if (m.index > last) parts.push(text.slice(last, m.index));
    if (m[1]) {
      parts.push(
        <a key={key++} className="msg-link" href={m[2]} target="_blank" rel="noreferrer">
          {m[1]}<Icon name="external-link" size={10} />
        </a>
      );
    } else if (m[3]) {
      parts.push(<strong key={key++}>{m[3]}</strong>);
    } else if (m[4]) {
      parts.push(<mark key={key++} className="msg-mark">{m[4]}</mark>);
    } else if (m[5]) {
      const cite = citationMap && citationMap[m[5]];
      parts.push(
        <span key={key++} className="msg-cite-wrap">
          <sup className="msg-cite">{m[5]}</sup>
          {cite && (
            <span className="msg-cite-pop">
              <span className="msg-cite-pop-host">{(cite.url || '').replace(/^https?:\/\//, '').split('/')[0]}</span>
              <span className="msg-cite-pop-title">{cite.title}</span>
              {cite.snippet && <span className="msg-cite-pop-snippet">{cite.snippet}</span>}
            </span>
          )}
        </span>
      );
    } else if (m[6]) {
      parts.push(<code key={key++} className="msg-icode">{m[6]}</code>);
    }
    last = m.index + m[0].length;
  }
  if (last < text.length) parts.push(text.slice(last));
  return parts;
};

// -------------------------------------------------------------------------
// Individual block components
// -------------------------------------------------------------------------

const TldrBlock = ({ block }) => (
  <div className="msg-tldr">
    <div className="msg-tldr-head">
      <Icon name="zap" size={13} />
      <span>TL;DR · 一句话总结</span>
    </div>
    <div className="msg-tldr-body">
      {block.points.map((p, i) => (
        <div key={i} className="msg-tldr-item">
          <span className="msg-tldr-num">{i + 1}</span>
          <span>{renderInline(p)}</span>
        </div>
      ))}
    </div>
  </div>
);

const TocBlock = ({ block }) => (
  <div className="msg-toc">
    <div className="msg-toc-head"><Icon name="list" size={12} />本回答目录</div>
    <ol className="msg-toc-list">
      {block.items.map((it, i) => (
        <li key={i} className={`lvl-${it.level || 1}`}>
          <a href={`#h-${it.anchor || i}`}>{it.text}</a>
          {it.note && <span className="msg-toc-note">{it.note}</span>}
        </li>
      ))}
    </ol>
  </div>
);

const KvBlock = ({ block }) => (
  <div className="msg-kv">
    {block.items.map((it, i) => (
      <div key={i} className="msg-kv-row">
        <div className="msg-kv-label">
          {it.icon && <Icon name={it.icon} size={11} />}
          <span>{it.label}</span>
        </div>
        <div className="msg-kv-value" style={it.tone ? { color: `var(--state-${it.tone})` } : null}>
          {renderInline(it.value)}
        </div>
      </div>
    ))}
  </div>
);

const CompareBlock = ({ block }) => (
  <div className="msg-compare">
    <div className="msg-compare-head">
      <div className="msg-compare-title-a">
        {block.a.icon && <Icon name={block.a.icon} size={14} />}
        <span>{block.a.title}</span>
        {block.a.tag && <span className="msg-compare-tag">{block.a.tag}</span>}
      </div>
      <div className="msg-compare-vs">VS</div>
      <div className="msg-compare-title-b">
        {block.b.icon && <Icon name={block.b.icon} size={14} />}
        <span>{block.b.title}</span>
        {block.b.tag && <span className="msg-compare-tag">{block.b.tag}</span>}
      </div>
    </div>
    <div className="msg-compare-grid">
      {block.rows.map((r, i) => (
        <React.Fragment key={i}>
          <div className={`msg-compare-cell ${r.winner === 'a' ? 'win' : ''}`}>
            {r.winner === 'a' && <span className="msg-compare-win"><Icon name="check" size={10} /></span>}
            {renderInline(r.a)}
          </div>
          <div className="msg-compare-axis">{r.axis}</div>
          <div className={`msg-compare-cell ${r.winner === 'b' ? 'win' : ''}`}>
            {r.winner === 'b' && <span className="msg-compare-win"><Icon name="check" size={10} /></span>}
            {renderInline(r.b)}
          </div>
        </React.Fragment>
      ))}
    </div>
  </div>
);

const DataMatrixBlock = ({ block }) => (
  <div className="msg-data-matrix">
    {block.items.map((it, i) => (
      <div key={i} className={`msg-data-card tone-${it.tone || 'default'}`}>
        {it.icon && <div className="msg-data-icon"><Icon name={it.icon} size={14} /></div>}
        <div className="msg-data-value">
          <span className="msg-data-num">{it.value}</span>
          {it.unit && <span className="msg-data-unit">{it.unit}</span>}
        </div>
        <div className="msg-data-label">{it.label}</div>
        {it.delta && (
          <div className={`msg-data-delta ${it.delta.startsWith('+') ? 'up' : it.delta.startsWith('-') ? 'down' : ''}`}>
            {it.delta.startsWith('+') && <Icon name="trending-up" size={10} />}
            {it.delta.startsWith('-') && <Icon name="trending-down" size={10} />}
            {it.delta}
          </div>
        )}
      </div>
    ))}
  </div>
);

const ProgressBlock = ({ block }) => (
  <div className="msg-progress-group">
    {block.title && <div className="msg-progress-title">{block.title}</div>}
    {block.items.map((it, i) => (
      <div key={i} className="msg-progress-row">
        <div className="msg-progress-label">{it.label}</div>
        <div className="msg-progress-track">
          <div
            className={`msg-progress-fill tone-${it.tone || 'default'}`}
            style={{ width: `${it.value}%` }}
          />
        </div>
        <div className="msg-progress-value">{it.value}{it.unit || '%'}</div>
      </div>
    ))}
  </div>
);

const TimelineBlock = ({ block }) => (
  <div className="msg-timeline">
    {block.items.map((it, i) => (
      <div key={i} className={`msg-timeline-item ${it.status || ''}`}>
        <div className="msg-timeline-marker">
          {it.status === 'done' && <Icon name="check" size={10} />}
          {it.status === 'active' && <span className="dot pulse" />}
        </div>
        <div className="msg-timeline-body">
          <div className="msg-timeline-head">
            {it.date && <span className="msg-timeline-date">{it.date}</span>}
            <span className="msg-timeline-title">{it.title}</span>
          </div>
          {it.text && <div className="msg-timeline-text">{renderInline(it.text)}</div>}
        </div>
      </div>
    ))}
  </div>
);

const QuoteBlock = ({ block }) => (
  <blockquote className="msg-quote">
    <div className="msg-quote-text">{renderInline(block.text)}</div>
    {block.cite && (
      <div className="msg-quote-cite">
        <Icon name="bookmark" size={11} />
        <span>{block.cite}</span>
        {block.url && (
          <a href={block.url} target="_blank" rel="noreferrer" className="msg-quote-link">
            原文 <Icon name="external-link" size={10} />
          </a>
        )}
      </div>
    )}
  </blockquote>
);

const TabsBlock = ({ block }) => {
  const [active, setActive] = rbUseState(0);
  return (
    <div className="msg-tabs">
      <div className="msg-tabs-bar">
        {block.tabs.map((t, i) => (
          <button
            key={i}
            className={`msg-tab ${active === i ? 'active' : ''}`}
            onClick={() => setActive(i)}
          >
            {t.icon && <Icon name={t.icon} size={12} />}
            {t.label}
            {t.count !== undefined && <span className="msg-tab-count">{t.count}</span>}
          </button>
        ))}
      </div>
      <div className="msg-tabs-body">
        <RichBlocks blocks={block.tabs[active].blocks} />
      </div>
    </div>
  );
};

const CollapseBlock = ({ block }) => {
  const [open, setOpen] = rbUseState(!!block.defaultOpen);
  return (
    <details className="msg-collapse" open={open} onToggle={(e) => setOpen(e.target.open)}>
      <summary className="msg-collapse-head">
        <Icon name={open ? 'chevron-down' : 'chevron-right'} size={12} />
        <span>{block.title}</span>
        {block.note && <span className="msg-collapse-note">{block.note}</span>}
      </summary>
      <div className="msg-collapse-body">
        <RichBlocks blocks={block.blocks} />
      </div>
    </details>
  );
};

const CodeBlock = ({ block }) => {
  const [copied, setCopied] = rbUseState(false);
  const copy = () => {
    try { navigator.clipboard?.writeText(block.code); } catch {}
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };
  // Lightweight syntax highlighter — single-pass earliest-match tokenizer
  const highlight = (code, lang) => {
    const l = (lang || (block.files?.[0]?.name || '').split('.').pop() || '').toLowerCase();
    let patterns;
    if (l === 'json') {
      patterns = [
        // JSON keys: "name": (capture key separately so we can color it)
        { re: /\"(?:[^\"\\]|\\.)*\"(?=\s*:)/g, cls: 'k' },
        { re: /\"(?:[^\"\\]|\\.)*\"/g,         cls: 's' },
        { re: /\b(true|false|null)\b/g,        cls: 'b' },
        { re: /-?\b\d+(?:\.\d+)?\b/g,          cls: 'n' },
        { re: /[{}\[\],:]/g,                    cls: 'p' },
      ];
    } else if (l === 'js' || l === 'jsx' || l === 'ts' || l === 'tsx') {
      patterns = [
        { re: /\/\/[^\n]*/g,                                                                cls: 'c' },
        { re: /\/\*[\s\S]*?\*\//g,                                                          cls: 'c' },
        { re: /(["'`])(?:\\.|(?!\1).)*\1/g,                                                 cls: 's' },
        { re: /\b(const|let|var|function|return|if|else|for|while|import|export|from|class|new|await|async|of|in|=>)\b/g, cls: 'kw' },
        { re: /\b(true|false|null|undefined)\b/g,                                           cls: 'b' },
        { re: /\b\d+(?:\.\d+)?\b/g,                                                         cls: 'n' },
      ];
    } else if (l === 'py') {
      patterns = [
        { re: /#[^\n]*/g, cls: 'c' },
        { re: /(["'])(?:\\.|(?!\1).)*\1/g, cls: 's' },
        { re: /\b(def|class|return|if|elif|else|for|while|import|from|as|lambda|with|try|except|None|True|False|self)\b/g, cls: 'kw' },
        { re: /\b\d+(?:\.\d+)?\b/g, cls: 'n' },
      ];
    } else {
      return code;
    }
    // Find ALL matches across patterns, then walk left-to-right taking earliest non-overlapping
    const matches = [];
    patterns.forEach(p => {
      p.re.lastIndex = 0;
      let m;
      while ((m = p.re.exec(code)) !== null) {
        matches.push({ start: m.index, end: m.index + m[0].length, text: m[0], cls: p.cls });
        if (m[0].length === 0) p.re.lastIndex++;
      }
    });
    // Sort by start, then by length desc (longest first wins for ties)
    matches.sort((a, b) => a.start - b.start || (b.end - b.start) - (a.end - a.start));
    // Take non-overlapping in order; first pattern wins (so we use a flag to prefer earlier patterns at tie)
    const out = [];
    let pos = 0;
    let key = 0;
    for (const m of matches) {
      if (m.start < pos) continue; // overlaps with already-taken
      if (m.start > pos) out.push(<span key={key++}>{code.slice(pos, m.start)}</span>);
      out.push(<span key={key++} className={`tk-${m.cls}`}>{m.text}</span>);
      pos = m.end;
    }
    if (pos < code.length) out.push(<span key={key++}>{code.slice(pos)}</span>);
    return out;
  };
  const lang = (block.files?.[0]?.name || '').split('.').pop() || block.lang || '';
  return (
    <div className="msg-code">
      <div className="msg-code-head">
        <div className="msg-code-tabs">
          {(block.files || [{ name: block.lang || 'code' }]).map((f, i) => (
            <span key={i} className={`msg-code-tab ${i === 0 ? 'active' : ''}`}>
              <Icon name={f.icon || 'code'} size={11} /> {f.name}
            </span>
          ))}
        </div>
        <button className="msg-code-copy" onClick={copy}>
          <Icon name={copied ? 'check' : 'copy'} size={11} />
          {copied ? '已复制' : '复制'}
        </button>
      </div>
      <pre className="msg-code-body"><code>{highlight(block.code, lang)}</code></pre>
    </div>
  );
};

const SuggestionsBlock = ({ block, onAsk }) => (
  <div className="msg-suggestions">
    <div className="msg-suggestions-title">
      <Icon name="message-circle" size={11} />
      <span>你可能还想问</span>
    </div>
    <div className="msg-suggestions-list">
      {block.items.map((q, i) => (
        <button key={i} className="msg-suggestion" onClick={() => onAsk?.(q)}>
          <span>{q}</span>
          <Icon name="arrow-right" size={11} />
        </button>
      ))}
    </div>
  </div>
);

const ImageBlock = ({ block }) => (
  <figure className="msg-figure">
    <div className="msg-figure-frame" style={{ aspectRatio: block.aspectRatio || '16/9' }}>
      {block.placeholder ? (
        <div className="msg-figure-placeholder">
          <Icon name={block.icon || 'image'} size={28} />
          <span>{block.placeholder}</span>
        </div>
      ) : (
        <img src={block.src} alt={block.caption || ''} />
      )}
    </div>
    {block.caption && (
      <figcaption className="msg-figure-cap">
        <Icon name="info" size={10} />
        <span>{block.caption}</span>
      </figcaption>
    )}
  </figure>
);

const TableBlock = ({ block }) => (
  <div className="msg-table-wrap">
    {block.title && <div className="msg-table-title">{block.title}</div>}
    <div className="msg-table-scroll">
      <table className="msg-table">
        <thead>
          <tr>{block.cols.map((c, j) => <th key={j}>{c}</th>)}</tr>
        </thead>
        <tbody>
          {block.rows.map((row, r) => (
            <tr key={r}>{row.map((cell, c) => <td key={c}>{renderInline(cell)}</td>)}</tr>
          ))}
        </tbody>
      </table>
    </div>
  </div>
);

const CalloutBlock = ({ block }) => (
  <div className={`msg-callout msg-callout-${block.tone || 'info'}`}>
    <Icon name={block.icon || ({ info: 'info', warn: 'alert-triangle', success: 'check-circle', danger: 'shield-alert', tip: 'lightbulb' }[block.tone] || 'info')} size={14} />
    <div>
      {block.title && <div className="msg-callout-title">{block.title}</div>}
      <div>{renderInline(block.text)}</div>
    </div>
  </div>
);

const SourcesBlock = ({ block }) => (
  <div className="msg-sources">
    <div className="msg-sources-title">引用来源 · {block.items.length} 条</div>
    <div className="msg-sources-list">
      {block.items.map((s, j) => {
        const host = (s.url || '').replace(/^https?:\/\//, '').split('/')[0];
        return (
          <a key={j} className="msg-source-chip" href={s.url} target="_blank" rel="noreferrer">
            <span className="msg-source-num">{j + 1}</span>
            <span className="msg-source-favicon" style={{ background: `hsl(${(host.charCodeAt(0) * 17) % 360}, 60%, 70%)` }}>
              {host.charAt(0).toUpperCase()}
            </span>
            <span className="msg-source-title">{s.title}</span>
            <span className="msg-source-host">{host}</span>
            {s.trust && <span className={`msg-source-trust trust-${s.trust}`}>{s.trust === 'high' ? '权威' : s.trust === 'mid' ? '可信' : '一般'}</span>}
          </a>
        );
      })}
    </div>
  </div>
);

// -------------------------------------------------------------------------
// Master renderer
// -------------------------------------------------------------------------
export const RichBlocks = ({ blocks, citationMap, onAsk }) => {
  // Build citation map from any sources block found
  const map = rbUseMemo(() => {
    if (citationMap) return citationMap;
    const sources = blocks?.find(b => b.type === 'sources');
    if (!sources) return {};
    const m = {};
    sources.items.forEach((it, i) => { m[i + 1] = it; });
    return m;
  }, [blocks, citationMap]);

  return blocks.map((b, i) => {
    const key = i;
    switch (b.type) {
      case 'h1': return <h2 key={key} id={`h-${b.anchor || i}`} className="msg-h1">{renderInline(b.text, map)}</h2>;
      case 'h2': return <h3 key={key} id={`h-${b.anchor || i}`} className="msg-h2">{renderInline(b.text, map)}</h3>;
      case 'h3': return <h4 key={key} id={`h-${b.anchor || i}`} className="msg-h3">{renderInline(b.text, map)}</h4>;
      case 'p':  return <p  key={key} className="msg-para">{renderInline(b.text, map)}</p>;
      case 'bullet': return <div key={key} className="msg-bullet">{renderInline(b.text, map)}</div>;
      case 'table':       return <TableBlock      key={key} block={b} />;
      case 'callout':     return <CalloutBlock    key={key} block={b} />;
      case 'sources':     return <SourcesBlock    key={key} block={b} />;
      case 'tldr':        return <TldrBlock       key={key} block={b} />;
      case 'toc':         return <TocBlock        key={key} block={b} />;
      case 'kv':          return <KvBlock         key={key} block={b} />;
      case 'compare':     return <CompareBlock    key={key} block={b} />;
      case 'dataMatrix':  return <DataMatrixBlock key={key} block={b} />;
      case 'progress':    return <ProgressBlock   key={key} block={b} />;
      case 'timeline':    return <TimelineBlock   key={key} block={b} />;
      case 'quote':       return <QuoteBlock      key={key} block={b} />;
      case 'tabs':        return <TabsBlock       key={key} block={b} />;
      case 'collapse':    return <CollapseBlock   key={key} block={b} />;
      case 'code':        return <CodeBlock       key={key} block={b} />;
      case 'suggestions': return <SuggestionsBlock key={key} block={b} onAsk={onAsk} />;
      case 'image':       return <ImageBlock      key={key} block={b} />;
      default: return null;
    }
  });
};

Object.assign(window, { RichBlocks, renderInline });
