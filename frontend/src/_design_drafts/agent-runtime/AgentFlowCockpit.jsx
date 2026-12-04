import { mockRuntime, formatElapsed, statusLabel } from './mock-data.js';
import './agent-flow-cockpit.css';

function FlowLane({ events }) {
  return (
    <div className="afc-flow-ribbon">
      {events.slice(0, 7).map((event, index) => (
        <div key={`${event.t}-${index}`} className={`afc-flow-token afc-token-${event.kind}`} style={{ '--lane-y': index % 2 ? '22px' : '0px' }}>
          <time>{event.t}</time>
          <b>{event.label}</b>
        </div>
      ))}
      <span className="afc-beam" />
      <span className="afc-beam is-secondary" />
    </div>
  );
}

function ModelCore({ task, runningStep }) {
  return (
    <section className="afc-model-core">
      <div className="afc-core-orb">
        <span className="afc-core-ring" />
        <span className="afc-core-ring is-two" />
        <b>{task.progress}%</b>
        <i>{statusLabel[task.status]}</i>
      </div>
      <div className="afc-core-copy">
        <span>model reasoning</span>
        <h2>{runningStep?.label || '等待调度'}</h2>
        <p>{task.subtitle}</p>
      </div>
    </section>
  );
}

function ToolDock({ calls }) {
  return (
    <aside className="afc-tool-dock">
      <span>tool dock</span>
      {calls.map(call => (
        <div key={call.id} className={`afc-tool-card afc-tool-${call.status}`}>
          <b>{call.name}</b>
          <code>{call.arg}</code>
          <i>{call.status === 'running' ? 'streaming result' : call.detail}</i>
        </div>
      ))}
    </aside>
  );
}

function StreamConsole({ thoughtStream, outputStream }) {
  return (
    <section className="afc-stream-console">
      <article>
        <span>thinking</span>
        <p>{thoughtStream}</p>
      </article>
      <article className="is-output">
        <span>artifact draft</span>
        <p>{outputStream}</p>
      </article>
    </section>
  );
}

export default function AgentFlowCockpit({ data = mockRuntime }) {
  const { task, steps, toolCalls, events, stats, thoughtStream, outputStream } = data;
  const runningStep = steps.find(step => step.status === 'running');

  return (
    <div className="afc-root">
      <header className="afc-header">
        <div>
          <span className="afc-kicker">agent flow cockpit</span>
          <h1>{task.title}</h1>
        </div>
        <div className="afc-telemetry">
          <span>{task.model}</span>
          <span>{task.skill}</span>
          <span>T+{formatElapsed(task.elapsedMs)}</span>
        </div>
      </header>

      <main className="afc-stage">
        <FlowLane events={events} />
        <ModelCore task={task} runningStep={runningStep} />
        <ToolDock calls={toolCalls} />
        <StreamConsole thoughtStream={thoughtStream} outputStream={outputStream} />
        <section className="afc-stat-strip">
          {stats.map(stat => (
            <div key={stat.label}>
              <b>{stat.value}</b>
              <span>{stat.label} · {stat.unit}</span>
            </div>
          ))}
        </section>
      </main>
    </div>
  );
}
