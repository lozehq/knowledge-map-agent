/*
 * 方案 C — Ritual (仪式感 / Cinematic)
 * 灵感：Vercel Deployment · Linear changelog · Stripe Atlas
 *
 * 视觉要点：
 *  · 山海古宋仪式字体做大标题（"运行中"等仪式词）
 *  · 居中布局 · 大留白 · 巨型径向环 · 厚流动进度条
 *  · 思考 / 输出是并排的"双联诗集"卡片，毛玻璃
 *  · 工具调用是横向经轨（5 个珠节点连成一线）
 *  · 事件列表像"经文"：左时间右一句话，密度低
 *  · 极少装饰，节奏全靠留白和字号
 */
import { mockRuntime, formatElapsed, statusLabel } from './mock-data.js';
import './ritual.css';

const TAU = Math.PI * 2;

function GrandDial({ value = 0, size = 280, status = 'running' }) {
  const r = size / 2 - 14;
  const c = TAU * r;
  const offset = c * (1 - value / 100);
  return (
    <div className="rt-dial" style={{ width: size, height: size }}>
      <svg viewBox={`0 0 ${size} ${size}`} className="rt-dial-svg">
        <defs>
          <linearGradient id="rt-grad" x1="0" y1="0" x2="1" y2="1">
            <stop offset="0%"  stopColor="#C4B5FD" />
            <stop offset="50%" stopColor="#8B5CF6" />
            <stop offset="100%" stopColor="#6366F1" />
          </linearGradient>
          <radialGradient id="rt-glow" cx="50%" cy="50%" r="50%">
            <stop offset="60%" stopColor="rgba(139,92,246,0)" />
            <stop offset="100%" stopColor="rgba(139,92,246,0.18)" />
          </radialGradient>
        </defs>
        <circle cx={size/2} cy={size/2} r={r + 6} fill="url(#rt-glow)" />
        <circle cx={size/2} cy={size/2} r={r} className="rt-dial-track" />
        <circle
          cx={size/2} cy={size/2} r={r}
          className="rt-dial-prog"
          stroke="url(#rt-grad)"
          strokeDasharray={c}
          strokeDashoffset={offset}
        />
      </svg>
      <div className="rt-dial-center">
        <div className="rt-dial-num">{value}<i>%</i></div>
        <div className="rt-dial-status">{statusLabel[status]}</div>
      </div>
    </div>
  );
}

function ToolPearls({ calls }) {
  return (
    <div className="rt-pearls">
      <div className="rt-pearls-line" />
      {calls.map((c) => (
        <div key={c.id} className={`rt-pearl rt-pearl-${c.status}`}>
          <span className="rt-pearl-dot" />
          <span className="rt-pearl-name">{c.name}</span>
          <span className="rt-pearl-detail">{c.detail}</span>
        </div>
      ))}
    </div>
  );
}

export default function Ritual({ data = mockRuntime }) {
  const { task, stats, steps, toolCalls, events, warnings, thoughtStream, outputStream } = data;
  const doneCount = steps.filter(s => s.status === 'done').length;

  return (
    <div className="rt-root">
      <div className="rt-aurora" />

      <main className="rt-wrap">
        {/* OVERLINE */}
        <div className="rt-overline">
          <span>{task.skill}</span>
          <span className="rt-divider">·</span>
          <span>{task.model}</span>
          <span className="rt-divider">·</span>
          <span className="rt-mono">T+{formatElapsed(task.elapsedMs)}</span>
        </div>

        {/* CEREMONY HEADER */}
        <header className="rt-head">
          <div className="rt-head-text">
            <h1 className="rt-ceremony">运行中</h1>
            <div className="rt-title">{task.title}</div>
            <div className="rt-subtitle">{task.subtitle}</div>
          </div>
          <GrandDial value={task.progress} status={task.status} />
        </header>

        {/* THICK PROGRESS BAR */}
        <section className="rt-thick">
          <div className="rt-thick-meta">
            <span>已完成步骤 <b>{doneCount}</b> / {steps.length}</span>
            <span>当前 · <em>{steps.find(s => s.status === 'running')?.label || '—'}</em></span>
          </div>
          <div className="rt-thick-track">
            <div className="rt-thick-fill" style={{ width: `${task.progress}%` }}>
              <div className="rt-thick-shine" />
            </div>
            {steps.map((s, i) => {
              const left = ((i + 1) / steps.length) * 100;
              return <span key={s.id} className={`rt-thick-tick rt-thick-tick-${s.status}`} style={{ left: `${left}%` }} title={s.label} />;
            })}
          </div>
        </section>

        {/* STAT QUARTET */}
        <section className="rt-quartet">
          {stats.map((s) => (
            <div key={s.label} className="rt-quartet-cell">
              <div className="rt-quartet-num"><b>{s.value}</b><i>{s.unit}</i></div>
              <div className="rt-quartet-label">{s.label}</div>
            </div>
          ))}
        </section>

        {warnings?.length > 0 && (
          <section className="rt-warn-row">
            {warnings.map(w => (
              <div key={w.id} className="rt-warn-card">
                <div className="rt-warn-head"><span className="rt-warn-tag">提醒</span><span className="rt-warn-time">{w.at}</span></div>
                <div className="rt-warn-title">{w.title}</div>
                <div className="rt-warn-detail">{w.detail}</div>
              </div>
            ))}
          </section>
        )}

        {/* TOOLS PEARLS */}
        <section className="rt-section">
          <h3 className="rt-section-h">工具经轨</h3>
          <ToolPearls calls={toolCalls} />
        </section>

        {/* DOUBLE SCROLL · 思考 / 输出 */}
        <section className="rt-double">
          <article className="rt-scroll rt-scroll-thought">
            <header className="rt-scroll-head">
              <span className="rt-scroll-tag">思考</span>
              <span className="rt-scroll-meta">{thoughtStream.length} 字</span>
            </header>
            <div className="rt-scroll-body">{thoughtStream}<span className="rt-caret" /></div>
          </article>
          <article className="rt-scroll rt-scroll-output">
            <header className="rt-scroll-head">
              <span className="rt-scroll-tag rt-tag-accent">输出</span>
              <span className="rt-scroll-meta">{outputStream.length} 字</span>
            </header>
            <div className="rt-scroll-body">{outputStream}<span className="rt-caret" /></div>
          </article>
        </section>

        {/* SCRIPTURE · 事件经文 */}
        <section className="rt-section">
          <h3 className="rt-section-h">事件经文</h3>
          <ol className="rt-scripture">
            {events.map((ev, idx) => (
              <li key={idx} className={`rt-verse rt-verse-${ev.kind}`}>
                <span className="rt-verse-time">{ev.t}</span>
                <span className="rt-verse-text">
                  <span className="rt-verse-label">{ev.label}</span>
                  {ev.detail && <span className="rt-verse-detail">{ev.detail}</span>}
                </span>
              </li>
            ))}
          </ol>
        </section>
      </main>
    </div>
  );
}
