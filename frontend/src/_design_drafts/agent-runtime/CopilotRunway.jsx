import { mockRuntime, formatElapsed, statusLabel } from './mock-data.js';
import './copilot-runway.css';

function RunwayTrack({ steps }) {
  return (
    <section className="cr-runway">
      <div className="cr-runway-line" />
      {steps.map((step, index) => (
        <article key={step.id} className={`cr-stage-card cr-stage-${step.status} ${step.status === 'running' ? 'is-active' : ''}`}>
          <span>{String(index + 1).padStart(2, '0')}</span>
          <b>{step.label}</b>
          <i>{step.status === 'done' ? `${(step.ms / 1000).toFixed(1)}s` : step.status === 'running' ? 'AI 正在处理' : '即将进入'}</i>
        </article>
      ))}
    </section>
  );
}

function ConversationStack({ events, thoughtStream }) {
  return (
    <section className="cr-conversation">
      <span>copilot conversation</span>
      <div className="cr-message is-user">请基于教材资料生成 K12 数学知识地图，并显式推理前置依赖。</div>
      <div className="cr-message is-ai">{thoughtStream}</div>
      {events.slice(-3).map((event, index) => (
        <div key={`${event.t}-${index}`} className={`cr-message is-${event.kind}`}>
          <time>{event.t}</time>
          <b>{event.label}</b>
          {event.detail && <i>{event.detail}</i>}
        </div>
      ))}
    </section>
  );
}

function ArtifactPreview({ outputStream, stats }) {
  return (
    <section className="cr-artifact">
      <div className="cr-artifact-head">
        <span>artifact emerging</span>
        <b>Knowledge Map JSON</b>
      </div>
      <div className="cr-artifact-window">
        <pre>{outputStream}</pre>
      </div>
      <div className="cr-artifact-stats">
        {stats.map(stat => (
          <div key={stat.label}>
            <b>{stat.value}</b>
            <span>{stat.label}</span>
          </div>
        ))}
      </div>
    </section>
  );
}

export default function CopilotRunway({ data = mockRuntime }) {
  const { task, steps, events, stats, thoughtStream, outputStream } = data;
  const runningStep = steps.find(step => step.status === 'running');

  return (
    <div className="cr-root">
      <main className="cr-shell">
        <header className="cr-hero">
          <div>
            <span className="cr-status"><i />{statusLabel[task.status]}</span>
            <h1>{task.title}</h1>
            <p>{runningStep?.label || task.subtitle}</p>
          </div>
          <div className="cr-orbital-progress">
            <span style={{ '--p': `${task.progress * 3.6}deg` }}>
              <b>{task.progress}</b>
              <i>%</i>
            </span>
            <em>T+{formatElapsed(task.elapsedMs)}</em>
          </div>
        </header>

        <RunwayTrack steps={steps} />

        <section className="cr-lower">
          <ConversationStack events={events} thoughtStream={thoughtStream} />
          <ArtifactPreview outputStream={outputStream} stats={stats} />
        </section>
      </main>
    </div>
  );
}
