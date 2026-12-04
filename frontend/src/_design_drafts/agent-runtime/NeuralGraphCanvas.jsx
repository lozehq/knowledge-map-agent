import { useEffect, useMemo, useRef, useState } from 'react';
import { mockRuntime, formatElapsed, statusLabel } from './mock-data.js';
import './neural-graph-canvas.css';

const NODE_LAYOUT = [
  { x: 11, y: 24 },
  { x: 22, y: 10 },
  { x: 38, y: 32 },
  { x: 54, y: 12 },
  { x: 70, y: 28 },
  { x: 44, y: 58 },
  { x: 66, y: 74 },
  { x: 83, y: 52 },
];

const LINKS = [
  [0, 1], [1, 2], [2, 3], [3, 4],
  [2, 5], [5, 6], [4, 7], [6, 7],
];

const STATUS_GLYPH = { done: '✓', running: '◐', pending: '○' };

const STEP_TOOL_MAP = {
  s1: 't1',
  s2: 't1',
  s3: 't2',
  s4: 't3',
  s5: 't4',
  s6: 't5',
};

function useTyper(fullText, { speed = 28, charsPerTick = 2, enabled = true } = {}) {
  const [text, setText] = useState('');
  const fullRef = useRef(fullText);

  useEffect(() => {
    fullRef.current = fullText;
    setText('');
  }, [fullText]);

  useEffect(() => {
    if (!enabled) return undefined;
    if (text.length >= fullRef.current.length) return undefined;
    const id = setTimeout(() => {
      setText(prev => fullRef.current.slice(0, Math.min(prev.length + charsPerTick, fullRef.current.length)));
    }, speed);
    return () => clearTimeout(id);
  }, [text, enabled, speed, charsPerTick]);

  return text;
}

function NeuralMap({ steps, activeStepId, hoverStepId, liveIdx, onPickStep, onHoverStep, coreOpen, onToggleCore, modelInfo }) {
  const focusedIdx = activeStepId ? steps.findIndex(s => s.id === activeStepId) : -1;
  const hoverIdx   = hoverStepId  ? steps.findIndex(s => s.id === hoverStepId)  : -1;

  // 路径连接图: idx -> Set of related idx (双向)
  const neighborMap = useMemo(() => {
    const map = new Map();
    for (const [a, b] of LINKS) {
      if (!map.has(a)) map.set(a, new Set());
      if (!map.has(b)) map.set(b, new Set());
      map.get(a).add(b);
      map.get(b).add(a);
    }
    return map;
  }, []);

  const hoverRelated = hoverIdx >= 0 ? (neighborMap.get(hoverIdx) || new Set()) : new Set();

  return (
    <div className="ngc-neural-field">
      <svg className="ngc-links" viewBox="0 0 100 84" preserveAspectRatio="none" aria-hidden="true">
        {LINKS.map(([from, to], i) => {
          const a = NODE_LAYOUT[from];
          const b = NODE_LAYOUT[to];
          const isLive = from <= liveIdx && to <= liveIdx + 1;
          const isFlowing = from === liveIdx || to === liveIdx;
          const isFocused = focusedIdx >= 0 && (from === focusedIdx || to === focusedIdx);
          const isPreview = hoverIdx >= 0 && (from === hoverIdx || to === hoverIdx);
          return (
            <line
              key={`${from}-${to}`}
              className={`ngc-link ${isLive ? 'is-live' : ''} ${isFlowing ? 'is-flowing' : ''} ${isFocused ? 'is-focused' : ''} ${isPreview ? 'is-preview' : ''}`}
              x1={a.x} y1={a.y} x2={b.x} y2={b.y}
              style={{ '--delay': `${i * 0.18}s` }}
            />
          );
        })}

        {LINKS.map(([from, to], i) => {
          const isLive = from <= liveIdx && to <= liveIdx + 1;
          if (!isLive) return null;
          const a = NODE_LAYOUT[from];
          const b = NODE_LAYOUT[to];
          return (
            <circle key={`p-${from}-${to}`} r="0.55" className="ngc-link-particle">
              <animateMotion
                dur="1.5s"
                repeatCount="indefinite"
                begin={`${i * 0.22}s`}
                path={`M ${a.x} ${a.y} L ${b.x} ${b.y}`}
              />
            </circle>
          );
        })}
      </svg>

      <div className="ngc-node-layer">
        {steps.map((step, idx) => {
          const pos = NODE_LAYOUT[idx] || { x: 50, y: 50 };
          const isActive = step.id === activeStepId;
          const isHovered = step.id === hoverStepId;
          const isPreviewRelated = hoverIdx >= 0 && hoverRelated.has(idx);
          // 节点上下游计数
          const neighborCount = (neighborMap.get(idx) || new Set()).size;
          return (
            <button
              type="button"
              key={step.id}
              className={`ngc-node ngc-node-${step.status} ${step.status === 'running' ? 'is-live' : ''} ${isActive ? 'is-focused' : ''} ${isHovered ? 'is-hovered' : ''} ${isPreviewRelated ? 'is-preview-related' : ''}`}
              style={{ '--x': `${pos.x}%`, '--y': `${pos.y}%` }}
              onClick={() => onPickStep(step.id === activeStepId ? null : step.id)}
              onMouseEnter={() => onHoverStep(step.id)}
              onMouseLeave={() => onHoverStep(null)}
              onFocus={() => onHoverStep(step.id)}
              onBlur={() => onHoverStep(null)}
              aria-pressed={isActive}
              aria-keyshortcuts={`${idx + 1}`}
            >
              <span className="ngc-node-idx">
                <em>{String(idx + 1).padStart(2, '0')}</em>
                <i>{STATUS_GLYPH[step.status]}</i>
              </span>
              <b>{step.label}</b>
              {step.status === 'running' && (
                <div className="ngc-node-meter">
                  <i style={{ width: `${(step.progress || 0) * 100}%` }} />
                </div>
              )}
              <i className="ngc-node-status">{step.status === 'running' ? 'reasoning' : step.status}</i>

              {/* hover tooltip: 完整 label + 状态 + 上下游连接数 */}
              <span className="ngc-node-tip" role="tooltip">
                <b>{step.label}</b>
                <span className="ngc-tip-row">
                  <em>状态</em>
                  <i className={`ngc-tip-chip is-${step.status}`}>
                    {step.status === 'running' ? '运行中' : step.status === 'done' ? '已完成' : '待执行'}
                  </i>
                </span>
                {step.ms != null && (
                  <span className="ngc-tip-row"><em>耗时</em><i>{(step.ms / 1000).toFixed(1)}s</i></span>
                )}
                <span className="ngc-tip-row"><em>关联节点</em><i>{neighborCount}</i></span>
                <span className="ngc-tip-hint">点击聚焦 · 按 {idx + 1} 直跳</span>
              </span>
            </button>
          );
        })}
      </div>

      <div className="ngc-core">
        <span className="ngc-core-sonar" aria-hidden="true" />
        <span className="ngc-core-sonar is-two" aria-hidden="true" />
        <span className="ngc-core-sonar is-three" aria-hidden="true" />
        <button
          type="button"
          className={`ngc-core-disc ${coreOpen ? 'is-open' : ''}`}
          onClick={onToggleCore}
          aria-label="查看模型详情"
          aria-expanded={coreOpen}
        >
          <b>AI</b>
          <i>{coreOpen ? 'model panel' : 'graph forming'}</i>
        </button>
        {coreOpen && (
          <div className="ngc-core-panel" role="dialog" aria-label="模型面板">
            <header>
              <span>model panel</span>
              <button type="button" className="ngc-detail-close" onClick={onToggleCore} aria-label="关闭">
                <svg viewBox="0 0 16 16" width="11" height="11" aria-hidden="true">
                  <path d="M4 4 L12 12 M12 4 L4 12" stroke="currentColor" strokeWidth="1.5" fill="none" strokeLinecap="round" />
                </svg>
              </button>
            </header>
            <dl className="ngc-core-dl">
              <div><dt>model</dt><dd>{modelInfo.model}</dd></div>
              <div><dt>temperature</dt><dd>{modelInfo.temperature}</dd></div>
              <div className="is-bar">
                <dt>context</dt>
                <dd>
                  {(modelInfo.contextTokens / 1000).toFixed(1)}k <em>/ {(modelInfo.contextLimit / 1000).toFixed(0)}k</em>
                  <div className="ngc-core-bar"><i style={{ width: `${(modelInfo.contextTokens / modelInfo.contextLimit) * 100}%` }} /></div>
                </dd>
              </div>
              <div><dt>tokens used</dt><dd>{modelInfo.inputTokens.toLocaleString()} <em>in</em> + {modelInfo.outputTokens.toLocaleString()} <em>out</em></dd></div>
              <div><dt>est. cost</dt><dd>${modelInfo.estCostUSD.toFixed(2)} <em>USD</em></dd></div>
            </dl>
          </div>
        )}
      </div>

      <div className="ngc-canvas-hint" aria-hidden="true">
        <kbd>click</kbd> 节点查看详情 · <kbd>1-8</kbd> 跳转 · <kbd>← →</kbd> 切换 · <kbd>?</kbd> 快捷键
      </div>
    </div>
  );
}

function ToolOrbit({ calls }) {
  const doneCount = calls.filter(c => c.status === 'done').length;
  return (
    <div className="ngc-orbit">
      <header className="ngc-orbit-head">
        <span>tool dock</span>
        <b>{doneCount} / {calls.length}</b>
      </header>
      <div className="ngc-orbit-list">
        {calls.map(tool => (
          <article key={tool.id} className={`ngc-tool ngc-tool-${tool.status}`}>
            <div className="ngc-tool-led" />
            <div className="ngc-tool-body">
              <header>
                <b>{tool.name}</b>
                <span>{tool.status === 'done' ? `${(tool.ms / 1000).toFixed(1)}s` : tool.status}</span>
              </header>
              <code>{tool.arg}</code>
              <p>{tool.status === 'running' ? 'streaming response…' : tool.detail}</p>
              {tool.status === 'running' && (
                <div className="ngc-tool-track"><i /></div>
              )}
            </div>
          </article>
        ))}
      </div>
    </div>
  );
}

function StepDetail({ step, idx, total, tool, onClose }) {
  const statusTone = step.status === 'running' ? 'running'
                   : step.status === 'done' ? 'done'
                   : 'pending';
  return (
    <div className={`ngc-step-detail is-${statusTone}`}>
      <header>
        <span className="ngc-detail-eyebrow">
          step {String(idx + 1).padStart(2, '0')} / {total}
        </span>
        <button type="button" className="ngc-detail-close" onClick={onClose} aria-label="返回全局视图">
          <svg viewBox="0 0 16 16" width="11" height="11" aria-hidden="true">
            <path d="M4 4 L12 12 M12 4 L4 12" stroke="currentColor" strokeWidth="1.5" fill="none" strokeLinecap="round" />
          </svg>
        </button>
      </header>
      <h3>{step.label}</h3>
      <div className="ngc-detail-row">
        <span className={`ngc-detail-chip is-${statusTone}`}>
          {step.status === 'running' ? '运行中' : step.status === 'done' ? '已完成' : '待执行'}
        </span>
        {step.ms != null && <span className="ngc-detail-ms">耗时 {(step.ms / 1000).toFixed(1)}s</span>}
        {step.status === 'running' && step.progress != null && (
          <span className="ngc-detail-ms">{Math.round(step.progress * 100)}% 完成</span>
        )}
      </div>

      {step.status === 'running' && (
        <div className="ngc-detail-progress">
          <i style={{ width: `${(step.progress || 0) * 100}%` }} />
        </div>
      )}

      {tool && (
        <div className="ngc-detail-tool">
          <span className="ngc-pulse-tag">linked tool</span>
          <article className={`ngc-tool ngc-tool-${tool.status}`} style={{ borderBottom: 'none', padding: '4px 0' }}>
            <div className="ngc-tool-led" />
            <div className="ngc-tool-body">
              <header>
                <b>{tool.name}</b>
                <span>{tool.status === 'done' ? `${(tool.ms / 1000).toFixed(1)}s` : tool.status}</span>
              </header>
              <code>{tool.arg}</code>
              <p>{tool.detail}</p>
            </div>
          </article>
        </div>
      )}

      <div className="ngc-detail-hint">
        <kbd>← →</kbd> 切换步骤 · <kbd>esc</kbd> 返回全局
      </div>
    </div>
  );
}

function ReasoningPulse({ thoughtStream, outputStream, events, paused }) {
  const typedThink = useTyper(thoughtStream, { speed: 32, charsPerTick: 2, enabled: !paused });
  const typedOutput = useTyper(outputStream, { speed: 22, charsPerTick: 3, enabled: !paused });

  const liveEvents = events.slice(-4).reverse();
  const tokens = typedThink.length + typedOutput.length;
  const totalTokens = thoughtStream.length + outputStream.length;
  const isTyping = tokens < totalTokens;

  return (
    <aside className="ngc-pulse">
      <header className="ngc-pulse-head">
        <span>live reasoning {isTyping && <i className="ngc-pulse-dot" aria-hidden="true" />}</span>
        <div>
          <b>{tokens.toLocaleString()}</b>
          <i>/ {totalTokens.toLocaleString()} tokens</i>
        </div>
      </header>
      <div className="ngc-wave" aria-hidden="true">
        {Array.from({ length: 24 }).map((_, i) => (
          <i key={i} style={{ '--i': i }} />
        ))}
      </div>
      <p className="ngc-pulse-think">
        {typedThink}
        {typedThink.length < thoughtStream.length && <span className="ngc-caret" aria-hidden="true" />}
      </p>
      <div className="ngc-pulse-output">
        <span className="ngc-pulse-tag">artifact draft</span>
        <pre>
          {typedOutput}
          {typedOutput.length < outputStream.length && typedThink.length >= thoughtStream.length * 0.6 && (
            <span className="ngc-caret" aria-hidden="true" />
          )}
        </pre>
      </div>
      <ul className="ngc-event-stack">
        {liveEvents.map((event, idx) => (
          <li key={`${event.t}-${idx}`} className={`ngc-event ngc-event-${event.kind}`}>
            <time>{event.t}</time>
            <b>{event.label}</b>
            {event.detail && <i>{event.detail}</i>}
          </li>
        ))}
      </ul>
    </aside>
  );
}

function StatRail({ stats }) {
  return (
    <div className="ngc-stat-rail">
      {stats.map(stat => (
        <div key={stat.label} className={`ngc-stat ngc-stat-${stat.tone}`}>
          <span>{stat.label}</span>
          <b>{stat.value}</b>
          <i>{stat.unit}</i>
        </div>
      ))}
    </div>
  );
}

function ShortcutsModal({ open, onClose, total }) {
  if (!open) return null;
  return (
    <div className="ngc-shortcuts-backdrop" onClick={onClose}>
      <div className="ngc-shortcuts-modal" role="dialog" aria-label="键盘快捷键" onClick={e => e.stopPropagation()}>
        <header>
          <h2>键盘快捷键</h2>
          <button type="button" className="ngc-detail-close" onClick={onClose} aria-label="关闭">
            <svg viewBox="0 0 16 16" width="11" height="11" aria-hidden="true">
              <path d="M4 4 L12 12 M12 4 L4 12" stroke="currentColor" strokeWidth="1.5" fill="none" strokeLinecap="round" />
            </svg>
          </button>
        </header>
        <dl className="ngc-shortcuts-list">
          <div><dt><kbd>←</kbd> <kbd>→</kbd></dt><dd>上一步 / 下一步聚焦</dd></div>
          <div><dt><kbd>1</kbd> – <kbd>{total}</kbd></dt><dd>直接跳到指定步骤</dd></div>
          <div><dt><kbd>esc</kbd></dt><dd>退出聚焦 / 关闭面板</dd></div>
          <div><dt><kbd>?</kbd></dt><dd>显示此快捷键面板</dd></div>
          <div><dt>click <em>AI</em></dt><dd>展开模型 / Token / 成本面板</dd></div>
          <div><dt>hover 节点</dt><dd>预览完整信息和上下游路径</dd></div>
        </dl>
      </div>
    </div>
  );
}

export default function NeuralGraphCanvas({ data = mockRuntime }) {
  const { task, steps, toolCalls, events, thoughtStream, outputStream, stats } = data;
  const runningStep = steps.find(step => step.status === 'running');
  const doneCount = steps.filter(step => step.status === 'done').length;

  const [activeStepId, setActiveStepId] = useState(null);
  const [hoverStepId, setHoverStepId] = useState(null);
  const [coreOpen, setCoreOpen] = useState(false);
  const [shortcutsOpen, setShortcutsOpen] = useState(false);

  const liveIdx = useMemo(() => {
    const idx = steps.findIndex(s => s.status === 'running');
    return idx < 0 ? 0 : idx;
  }, [steps]);

  // 键盘导航：方向键切换聚焦, 数字键直跳, ? 快捷键面板, Esc 收起.
  // 必须 guard <input>/<textarea> 焦点防止用户输入被拦截.
  useEffect(() => {
    const onKey = (e) => {
      const ae = document.activeElement;
      const inField = ae && ['INPUT', 'TEXTAREA'].includes(ae.tagName);

      if (e.key === 'Escape') {
        if (shortcutsOpen) { setShortcutsOpen(false); return; }
        if (coreOpen)      { setCoreOpen(false); return; }
        if (activeStepId)  { setActiveStepId(null); return; }
        return;
      }
      if (inField) return;

      if (e.key === '?' || (e.key === '/' && e.shiftKey)) {
        e.preventDefault();
        setShortcutsOpen(o => !o);
        return;
      }

      if (e.key === 'ArrowLeft' || e.key === 'ArrowRight') {
        e.preventDefault();
        const cur = activeStepId ? steps.findIndex(s => s.id === activeStepId) : -1;
        const next = e.key === 'ArrowRight'
          ? (cur < 0 ? 0 : Math.min(steps.length - 1, cur + 1))
          : (cur <= 0 ? steps.length - 1 : cur - 1);
        setActiveStepId(steps[next].id);
        return;
      }

      const num = parseInt(e.key, 10);
      if (!Number.isNaN(num) && num >= 1 && num <= steps.length) {
        e.preventDefault();
        setActiveStepId(steps[num - 1].id);
      }
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [activeStepId, coreOpen, shortcutsOpen, steps]);

  const activeStep = activeStepId ? steps.find(s => s.id === activeStepId) : null;
  const activeStepIdx = activeStep ? steps.findIndex(s => s.id === activeStep.id) : -1;
  const linkedToolId = activeStep ? STEP_TOOL_MAP[activeStep.id] : null;
  const linkedTool = linkedToolId ? toolCalls.find(t => t.id === linkedToolId) : null;

  return (
    <div className="ngc-root">
      <header className="ngc-shell-head">
        <div className="ngc-headline">
          <span className="ngc-eyebrow"><i />{statusLabel[task.status]} · run #{task.id.slice(-4)}</span>
          <h1>{task.title}</h1>
          <p>{task.subtitle}</p>
        </div>
        <div className="ngc-meta">
          <span className="ngc-meta-cell"><em>model</em><b>{task.model}</b></span>
          <span className="ngc-meta-cell"><em>skill</em><b>{task.skill}</b></span>
          <span className="ngc-meta-cell"><em>elapsed</em><b>T+{formatElapsed(task.elapsedMs)}</b></span>
          <button
            type="button"
            className="ngc-meta-shortcut"
            onClick={() => setShortcutsOpen(true)}
            aria-label="显示键盘快捷键"
            title="键盘快捷键 (?)"
          >?</button>
        </div>
      </header>

      <main className={`ngc-canvas ${activeStepId ? 'is-focused' : ''} ${hoverStepId ? 'is-hovering' : ''}`}>
        <section className="ngc-left-panel">
          <header>
            <span>current inference</span>
            <b>{task.progress}%</b>
          </header>
          <h2>{runningStep?.label || '等待调度'}</h2>
          <div className="ngc-progress" role="presentation">
            <i style={{ width: `${task.progress}%` }} />
          </div>
          <dl className="ngc-kpi">
            <div><dt>steps</dt><dd>{doneCount}<em> / {steps.length}</em></dd></div>
            <div><dt>nodes</dt><dd>184<em> · 6 cluster</em></dd></div>
            <div><dt>edges</dt><dd>142<em> / 184</em></dd></div>
            <div><dt>retries</dt><dd>1<em> · auto</em></dd></div>
          </dl>
          <StatRail stats={stats} />
        </section>

        <NeuralMap
          steps={steps}
          activeStepId={activeStepId}
          hoverStepId={hoverStepId}
          liveIdx={liveIdx}
          onPickStep={setActiveStepId}
          onHoverStep={setHoverStepId}
          coreOpen={coreOpen}
          onToggleCore={() => setCoreOpen(o => !o)}
          modelInfo={task}
        />
        <ToolOrbit calls={toolCalls} />

        {activeStep ? (
          <StepDetail
            step={activeStep}
            idx={activeStepIdx}
            total={steps.length}
            tool={linkedTool}
            onClose={() => setActiveStepId(null)}
          />
        ) : (
          <ReasoningPulse
            thoughtStream={thoughtStream}
            outputStream={outputStream}
            events={events}
            paused={false}
          />
        )}
      </main>

      <ShortcutsModal open={shortcutsOpen} onClose={() => setShortcutsOpen(false)} total={steps.length} />
    </div>
  );
}
