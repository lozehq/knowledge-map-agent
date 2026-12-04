import Icon from './Icon.jsx';

export function RuntimeShell({ status = 'running', title, subtitle, stats = [], progress = 0, children }) {
  const queued = status === 'queued';
  return (
    <div className="result-running runtime-shell card">
      <div className="runtime-hero">
        <div className="runtime-hero-main">
          <span className={`runtime-pulse ${queued ? 'queued' : 'running'}`}>
            <Icon name={queued ? 'clock' : 'sparkles'} size={16} />
          </span>
          <div>
            <div className="runtime-title">{title || (queued ? '等待任务调度' : '正在运行')}</div>
            <div className="runtime-subtitle">{subtitle || (queued ? '排队中…' : '处理中…')}</div>
          </div>
        </div>
        <div className="runtime-hero-meta">
          {stats.map((item) => (
            <span className="runtime-stat" key={item.label}>
              <Icon name={item.icon} size={12} />
              <span>{item.label}</span>
              <strong>{item.value}</strong>
            </span>
          ))}
        </div>
      </div>
      <div className="result-progress">
        <div className="result-progress-bar" style={{ width: `${Math.max(0, Math.min(100, progress))}%` }} />
      </div>
      <div className="runtime-grid">{children}</div>
    </div>
  );
}

export function RuntimeSection({ icon = 'activity', title, meta, children, primary = false }) {
  return (
    <section className={`runtime-panel ${primary ? 'runtime-panel-primary' : ''}`}>
      <div className="runtime-panel-head">
        <div className="runtime-panel-title">
          <span className="runtime-panel-icon"><Icon name={icon} size={13} /></span>
          <span>{title}</span>
        </div>
        {meta && <span className="ds-meta">{meta}</span>}
      </div>
      {children}
    </section>
  );
}

export function RuntimeDetails({ icon = 'activity', title, meta, children, defaultOpen = false }) {
  return (
    <details className="runtime-panel runtime-details" open={defaultOpen}>
      <summary>
        <span className="runtime-panel-title">
          <span className="runtime-panel-icon"><Icon name={icon} size={13} /></span>
          <span>{title}</span>
        </span>
        {meta && <span className="ds-meta">{meta}</span>}
        <Icon name="chevron-down" size={12} className="runtime-caret" />
      </summary>
      {children}
    </details>
  );
}

export function RuntimeFoldout({ icon = 'activity', title, meta, onRefresh, children, defaultOpen = false }) {
  return (
    <details className="runtime-foldout card" open={defaultOpen}>
      <summary className="runtime-foldout-summary">
        <span className="runtime-panel-title">
          <span className="runtime-panel-icon"><Icon name={icon} size={13} /></span>
          <span>{title}</span>
        </span>
        {meta && <span className="ds-meta">{meta}</span>}
        {onRefresh && (
          <button className="btn btn-subtle btn-sm" onClick={(e) => { e.preventDefault(); onRefresh(); }}>
            <Icon name="refresh" size={12} /> 刷新
          </button>
        )}
        <Icon name="chevron-down" size={12} className="runtime-caret" />
      </summary>
      {children}
    </details>
  );
}

export function RuntimeStaticPanel({ icon = 'activity', title, meta, action, children }) {
  return (
    <div className="runtime-foldout card">
      <div className="runtime-foldout-summary static">
        <span className="runtime-panel-title">
          <span className="runtime-panel-icon"><Icon name={icon} size={13} /></span>
          <span>{title}</span>
        </span>
        {meta && <span className="ds-meta">{meta}</span>}
        {action}
      </div>
      {children}
    </div>
  );
}

export function RuntimeRow({ icon = 'circle-dot', title, chip, meta, detail, preview, danger = false }) {
  return (
    <div className="runtime-row">
      <Icon name={icon} size={14} className="runtime-row-icon" />
      <div className="runtime-row-body">
        <div className="runtime-row-title">
          <span>{title}</span>
          {chip && <span className={`chip ${chip.className || ''}`}>{chip.label}</span>}
        </div>
        {meta && <div className="ds-meta">{meta}</div>}
        {detail && <div className={`ds-body-sm ${danger ? 'runtime-row-error' : 'runtime-row-detail'}`}>{detail}</div>}
        {preview && <div className="ds-meta mono runtime-row-preview">{preview}</div>}
      </div>
    </div>
  );
}

export function RuntimeList({ children }) {
  return <div className="runtime-list">{children}</div>;
}

export function RuntimeStream({ children, muted = false }) {
  return <pre className={`result-stream runtime-stream ${muted ? 'muted' : ''}`}>{children}</pre>;
}
