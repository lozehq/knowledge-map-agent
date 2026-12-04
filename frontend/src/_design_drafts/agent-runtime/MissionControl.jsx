/*
 * 方案 A — Mission Control (HUD / 任务指挥台)
 * 灵感：SpaceX 飞控 · Datadog APM · 战机 HUD
 *
 * 视觉要点：
 *  · 全 JetBrains Mono · 全大写标签 · 标尺刻度
 *  · 双层 SVG 径向环：外圈进度、内圈扫描信号
 *  · 网格底纹 + 微噪点
 *  · 事件时间轴用扫描线下落 + 类型 chip
 *  · 7-segment 风格数字
 *  · 配色以青信号 + 琥珀告警为骨架，电紫仅作活跃高亮
 */
import { mockRuntime, formatElapsed } from './mock-data.js';
import './mission-control.css';

const TAU = Math.PI * 2;

function RadialDial({ value = 0, size = 220, label = 'PROGRESS' }) {
  const r = size / 2 - 18;
  const c = TAU * r;
  const offset = c * (1 - value / 100);
  return (
    <div className="mc-dial" style={{ width: size, height: size }}>
      <svg viewBox={`0 0 ${size} ${size}`} className="mc-dial-svg">
        <defs>
          <linearGradient id="mc-grad" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%" stopColor="#22D3EE" />
            <stop offset="100%" stopColor="#8B5CF6" />
          </linearGradient>
          <filter id="mc-glow"><feGaussianBlur stdDeviation="2.4" /></filter>
        </defs>
        {/* ticks */}
        <g className="mc-dial-ticks">
          {Array.from({ length: 60 }).map((_, i) => {
            const a = (i / 60) * TAU - Math.PI / 2;
            const x1 = size / 2 + Math.cos(a) * (r + 6);
            const y1 = size / 2 + Math.sin(a) * (r + 6);
            const x2 = size / 2 + Math.cos(a) * (r + (i % 5 === 0 ? 14 : 10));
            const y2 = size / 2 + Math.sin(a) * (r + (i % 5 === 0 ? 14 : 10));
            return <line key={i} x1={x1} y1={y1} x2={x2} y2={y2} strokeWidth={i % 5 === 0 ? 1.4 : 0.6} />;
          })}
        </g>
        <circle cx={size / 2} cy={size / 2} r={r} className="mc-dial-track" />
        <circle
          cx={size / 2} cy={size / 2} r={r}
          className="mc-dial-progress"
          stroke="url(#mc-grad)"
          strokeDasharray={c}
          strokeDashoffset={offset}
          filter="url(#mc-glow)"
        />
        {/* sweep line */}
        <line className="mc-dial-sweep" x1={size / 2} y1={size / 2} x2={size / 2} y2={size / 2 - r + 4} />
      </svg>
      <div className="mc-dial-readout">
        <div className="mc-dial-value">
          <span className="mc-dial-num">{value}</span>
          <span className="mc-dial-pct">%</span>
        </div>
        <div className="mc-dial-label">{label}</div>
      </div>
    </div>
  );
}

function StatusChip({ status }) {
  const map = {
    running:  { cls: 'live', dot: true, text: 'TELEMETRY · LIVE' },
    queued:   { cls: 'queued', dot: false, text: 'STANDBY' },
    done:     { cls: 'done',   dot: false, text: 'COMPLETED' },
    failed:   { cls: 'fail',   dot: false, text: 'FAULT' },
  };
  const m = map[status] || map.running;
  return (
    <span className={`mc-chip mc-chip-${m.cls}`}>
      {m.dot && <span className="mc-chip-dot" />}
      {m.text}
    </span>
  );
}

function Telemetry({ stats }) {
  return (
    <div className="mc-telemetry">
      {stats.map((s) => (
        <div key={s.label} className={`mc-tile mc-tone-${s.tone || 'accent'}`}>
          <div className="mc-tile-label">{s.label}</div>
          <div className="mc-tile-value">
            <span className="mc-7seg">{s.value}</span>
            <span className="mc-tile-unit">{s.unit}</span>
          </div>
          <div className="mc-tile-bar"><i /></div>
        </div>
      ))}
    </div>
  );
}

function EventStream({ events }) {
  return (
    <div className="mc-events">
      <div className="mc-events-head">
        <span className="mc-events-title">EVENT STREAM</span>
        <span className="mc-events-meta">{events.length} REC · LIVE</span>
      </div>
      <div className="mc-events-scanline" />
      <ul className="mc-events-list">
        {events.map((ev, idx) => (
          <li key={idx} className={`mc-evt mc-evt-${ev.kind}`}>
            <span className="mc-evt-ts">{ev.t}</span>
            <span className="mc-evt-kind">{ev.kind.toUpperCase()}</span>
            <span className="mc-evt-label">{ev.label}</span>
            {ev.detail && <span className="mc-evt-detail">{ev.detail}</span>}
          </li>
        ))}
      </ul>
    </div>
  );
}

function StepLadder({ steps }) {
  return (
    <div className="mc-steps">
      <div className="mc-steps-head">SEQUENCE · {steps.filter(s => s.status === 'done').length}/{steps.length}</div>
      {steps.map((s, i) => (
        <div key={s.id} className={`mc-step mc-step-${s.status}`}>
          <span className="mc-step-idx">{String(i + 1).padStart(2, '0')}</span>
          <span className="mc-step-bar">
            <i style={{ width: s.status === 'done' ? '100%' : s.status === 'running' ? `${(s.progress || 0.5) * 100}%` : '0%' }} />
          </span>
          <span className="mc-step-label">{s.label}</span>
          <span className="mc-step-ms">{s.ms ? `${(s.ms / 1000).toFixed(1)}s` : '—'}</span>
        </div>
      ))}
    </div>
  );
}

function ToolCalls({ calls }) {
  return (
    <div className="mc-tools">
      <div className="mc-tools-head">TOOL CHANNEL</div>
      {calls.map((c) => (
        <div key={c.id} className={`mc-tool mc-tool-${c.status}`}>
          <span className="mc-tool-name">{c.name}</span>
          <span className="mc-tool-arg">{c.arg}</span>
          <span className="mc-tool-state">
            {c.status === 'running' ? <i className="mc-blip" /> : null}
            {c.status === 'running' ? 'EXEC' : 'OK'}
          </span>
          <span className="mc-tool-detail">{c.detail}</span>
        </div>
      ))}
    </div>
  );
}

export default function MissionControl({ data = mockRuntime }) {
  const { task, stats, steps, toolCalls, events, warnings } = data;
  return (
    <div className="mc-root">
      <div className="mc-grid-bg" />

      {/* TOP STATUS BAR */}
      <header className="mc-statusbar">
        <span className="mc-sb-cell">MISSION · <b>{task.id.toUpperCase()}</b></span>
        <span className="mc-sb-cell">SKILL · <b>{task.skill}</b></span>
        <span className="mc-sb-cell">MODEL · <b>{task.model}</b></span>
        <span className="mc-sb-cell mc-sb-clock">T+<b>{formatElapsed(task.elapsedMs)}</b></span>
        <StatusChip status={task.status} />
      </header>

      {/* HERO */}
      <section className="mc-hero">
        <div className="mc-hero-left">
          <RadialDial value={task.progress} label="MISSION PROGRESS" />
          <div className="mc-hero-title">
            <div className="mc-overline">ACTIVE OPERATION</div>
            <h1 className="mc-h1">{task.title}</h1>
            <div className="mc-subtitle">{task.subtitle}</div>
          </div>
        </div>
        <Telemetry stats={stats} />
      </section>

      {/* WARNINGS */}
      {warnings?.length > 0 && (
        <section className="mc-warnings">
          {warnings.map((w) => (
            <div key={w.id} className="mc-warn">
              <span className="mc-warn-tag">CAUTION</span>
              <span className="mc-warn-time">{w.at}</span>
              <span className="mc-warn-title">{w.title}</span>
              <span className="mc-warn-detail">{w.detail}</span>
            </div>
          ))}
        </section>
      )}

      {/* BODY: 2-col */}
      <section className="mc-body">
        <div className="mc-body-left">
          <StepLadder steps={steps} />
          <ToolCalls calls={toolCalls} />
        </div>
        <div className="mc-body-right">
          <EventStream events={events} />
        </div>
      </section>
    </div>
  );
}
