/*
 * 方案 B — Atelier (编辑器侧栏 · 工作室)
 * 灵感：Cursor Composer · Claude Code · Linear inbox
 *
 * 视觉要点：
 *  · 左侧窄 step rail（点+线），活跃步骤有电紫光晕呼吸环
 *  · 右侧主区只聚焦"当前活跃步骤"，配 Tabs 切换：进度 / 思考 / 工具 / 事件
 *  · 大字号 Inter，留白克制；mono 只用于参数、时间戳、代码片段
 *  · 顶部一行 metadata，无装饰条
 *  · 微动效：活跃 step 缓慢呼吸；事件列表 slide-in
 */
import { useState } from 'react';
import { mockRuntime, formatElapsed, statusLabel } from './mock-data.js';
import './atelier.css';

function StepRail({ steps, activeId, onPick }) {
  return (
    <aside className="at-rail">
      <div className="at-rail-head">
        <span className="at-rail-label">SEQUENCE</span>
        <span className="at-rail-count">
          {steps.filter(s => s.status === 'done').length}/{steps.length}
        </span>
      </div>
      <ol className="at-rail-list">
        {steps.map((s, i) => {
          const isActive = s.id === activeId;
          return (
            <li
              key={s.id}
              className={`at-step at-step-${s.status} ${isActive ? 'is-active' : ''}`}
              onClick={() => onPick?.(s.id)}
            >
              <span className="at-step-marker">
                <span className="at-step-dot" />
                {s.status === 'running' && <span className="at-step-halo" />}
                {s.status === 'done' && (
                  <svg viewBox="0 0 16 16" className="at-step-check"><path d="M3 8.5l3 3 7-7" /></svg>
                )}
              </span>
              <span className="at-step-body">
                <span className="at-step-idx">步骤 {i + 1}</span>
                <span className="at-step-label">{s.label}</span>
                <span className="at-step-meta">
                  {s.status === 'running' ? '运行中…' :
                   s.status === 'done' ? `${(s.ms / 1000).toFixed(1)}s · 完成` :
                   '待执行'}
                </span>
              </span>
            </li>
          );
        })}
      </ol>
    </aside>
  );
}

function Tab({ id, active, onPick, children, count }) {
  return (
    <button className={`at-tab ${active === id ? 'is-on' : ''}`} onClick={() => onPick(id)}>
      <span>{children}</span>
      {count != null && <em>{count}</em>}
    </button>
  );
}

function StreamPane({ thoughtStream, outputStream }) {
  return (
    <div className="at-stream-grid">
      <div className="at-stream at-stream-thought">
        <div className="at-stream-head">
          <span className="at-stream-tag tone-info">思考</span>
          <span className="at-stream-meta">{thoughtStream.length} 字 · 实时</span>
        </div>
        <div className="at-stream-body">{thoughtStream}<span className="at-caret" /></div>
      </div>
      <div className="at-stream at-stream-output">
        <div className="at-stream-head">
          <span className="at-stream-tag tone-accent">输出</span>
          <span className="at-stream-meta">{outputStream.length} 字 · 实时</span>
        </div>
        <div className="at-stream-body markdown-lite">{outputStream}<span className="at-caret" /></div>
      </div>
    </div>
  );
}

function ToolList({ calls }) {
  return (
    <div className="at-tools">
      {calls.map((c) => (
        <div key={c.id} className={`at-tool at-tool-${c.status}`}>
          <span className="at-tool-state-dot" />
          <div className="at-tool-main">
            <div className="at-tool-line">
              <code className="at-tool-name">{c.name}</code>
              <span className="at-tool-arg">{c.arg}</span>
              <span className="at-tool-status">
                {c.status === 'running' ? '运行中' : `完成 · ${(c.ms / 1000).toFixed(1)}s`}
              </span>
            </div>
            <div className="at-tool-detail">{c.detail}</div>
          </div>
        </div>
      ))}
    </div>
  );
}

function EventFeed({ events }) {
  return (
    <ul className="at-feed">
      {events.map((ev, idx) => (
        <li key={idx} className={`at-feed-item at-feed-${ev.kind}`} style={{ animationDelay: `${idx * 40}ms` }}>
          <span className="at-feed-time">{ev.t}</span>
          <span className={`at-feed-kind tone-${ev.kind}`}>{ev.kind}</span>
          <span className="at-feed-label">{ev.label}</span>
          {ev.detail && <span className="at-feed-detail">{ev.detail}</span>}
        </li>
      ))}
    </ul>
  );
}

function HeroProgress({ value }) {
  return (
    <div className="at-progress">
      <div className="at-progress-num">
        <span>{value}</span><i>%</i>
      </div>
      <div className="at-progress-track">
        <div className="at-progress-fill" style={{ width: `${value}%` }} />
      </div>
    </div>
  );
}

export default function Atelier({ data = mockRuntime }) {
  const { task, stats, steps, toolCalls, events, warnings, thoughtStream, outputStream } = data;
  const initialActive = steps.find(s => s.status === 'running')?.id || steps[0].id;
  const [activeId, setActiveId] = useState(initialActive);
  const active = steps.find(s => s.id === activeId) || steps[0];
  const [tab, setTab] = useState('stream');

  return (
    <div className="at-root">
      {/* META BAR */}
      <header className="at-meta">
        <div className="at-meta-left">
          <span className="at-meta-status">
            <span className="at-meta-dot" />
            {statusLabel[task.status]}
          </span>
          <h1 className="at-meta-title">{task.title}</h1>
        </div>
        <div className="at-meta-right">
          <span className="at-meta-chip"><i>技能</i>{task.skill}</span>
          <span className="at-meta-chip"><i>模型</i>{task.model}</span>
          <span className="at-meta-chip mono"><i>T+</i>{formatElapsed(task.elapsedMs)}</span>
        </div>
      </header>

      <div className="at-layout">
        {/* LEFT RAIL */}
        <StepRail steps={steps} activeId={activeId} onPick={setActiveId} />

        {/* MAIN */}
        <main className="at-main">
          {/* HERO of active step */}
          <section className="at-hero">
            <div className="at-hero-side">
              <div className="at-hero-pill">当前步骤 · {steps.findIndex(s => s.id === active.id) + 1} / {steps.length}</div>
              <h2 className="at-hero-title">{active.label}</h2>
              <p className="at-hero-sub">{task.subtitle}</p>
            </div>
            <div className="at-hero-side at-hero-prog">
              <HeroProgress value={task.progress} />
              <div className="at-stat-row">
                {stats.map((s) => (
                  <div key={s.label} className="at-stat">
                    <div className="at-stat-label">{s.label}</div>
                    <div className="at-stat-value"><b>{s.value}</b><i>{s.unit}</i></div>
                  </div>
                ))}
              </div>
            </div>
          </section>

          {warnings?.map(w => (
            <div key={w.id} className="at-warn">
              <span className="at-warn-tag">注意</span>
              <span className="at-warn-title">{w.title}</span>
              <span className="at-warn-detail">{w.detail}</span>
              <span className="at-warn-time">{w.at}</span>
            </div>
          ))}

          {/* TABS */}
          <nav className="at-tabs">
            <Tab id="stream" active={tab} onPick={setTab}>思考 / 输出</Tab>
            <Tab id="tools"  active={tab} onPick={setTab} count={toolCalls.length}>工具调用</Tab>
            <Tab id="events" active={tab} onPick={setTab} count={events.length}>事件流</Tab>
          </nav>

          <section className="at-pane">
            {tab === 'stream' && <StreamPane thoughtStream={thoughtStream} outputStream={outputStream} />}
            {tab === 'tools'  && <ToolList calls={toolCalls} />}
            {tab === 'events' && <EventFeed events={events} />}
          </section>
        </main>
      </div>
    </div>
  );
}
