# Full Project Frontend Flow Completion Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make the entire Knowledge Map React frontend complete: every page, process, runtime event, backend field, and user flow must be fully wired into the new UI design system and verified in a browser.

**Architecture:** Use adapter-first integration. Backend APIs and worker logic remain authoritative; frontend pages consume normalized adapter output and render through shared runtime UI primitives. All process-heavy flows use one visual language for stage, progress, stream, reasoning, tools, warnings, errors, trace, checkpoints, and evidence.

**Tech Stack:** React 18, Vite, React Router, Axios, project CSS design tokens, Node test runner, FastAPI backend, SSE, Trellis task tracking.

---

## File Structure

- Modify: `.trellis/tasks/05-04-full-project-frontend-flow-completion/prd.md` — source of truth for requirements.
- Create: `.trellis/tasks/05-04-full-project-frontend-flow-completion/coverage_matrix.md` — page/API/event/UI coverage matrix.
- Create: `.trellis/tasks/05-04-full-project-frontend-flow-completion/progress.md` — running implementation journal and verification evidence.
- Create: `frontend/src/components/RuntimePanel.jsx` — shared runtime/process UI primitives.
- Create: `frontend/src/utils/runtimeAdapters.js` — shared status/event normalization helpers.
- Create: `frontend/test/runtime-adapters.test.mjs` — regression tests for process/event normalization.
- Modify: `frontend/src/pages/ResultPage.jsx` — use shared runtime primitives for job generation flow.
- Modify: `frontend/src/pages/SharePage.jsx` — public runtime parity with Result.
- Modify: `frontend/src/pages/ChatPage.jsx` and `frontend/src/_proto_jsx/app-chat.jsx` — complete chat reasoning/tool/file/warn/error/meta render path.
- Modify: `frontend/src/pages/HomePage.jsx` and `frontend/src/utils/homeAdapters.js` — complete create-job flow, file/source/model/tool/orchestrator states.
- Modify: `frontend/src/pages/HistoryPage.jsx` — complete status/action/archive/retry/empty/error flow.
- Modify: `frontend/src/pages/KbPage.jsx` and `frontend/src/utils/kbAdapters.js` — complete upload/delete/refresh/chunk/status UI.
- Modify: `frontend/src/pages/SourceProbePage.jsx` and `frontend/src/utils/sourceProbeAdapters.js` — complete probe process, result, model, env, error UI.
- Modify: `frontend/src/pages/SkillsPage.jsx` — complete list/detail/loading/empty/error UI.
- Modify: `frontend/src/styles/pages.css` and `frontend/src/styles/extras.css` — shared runtime styles and page-specific refinements.

---

### Task 1: Coverage Matrix and Evidence Baseline

**Files:**
- Create: `.trellis/tasks/05-04-full-project-frontend-flow-completion/coverage_matrix.md`
- Create: `.trellis/tasks/05-04-full-project-frontend-flow-completion/progress.md`

- [ ] **Step 1: Create coverage matrix file**

Write `.trellis/tasks/05-04-full-project-frontend-flow-completion/coverage_matrix.md` with this table and fill status as code is inspected:

```markdown
# Full Project Frontend Coverage Matrix

| Area | Route | Backend/API | Events/Fields | Adapter | UI path | State |
|---|---|---|---|---|---|---|
| Auth | /login | POST /api/auth/login, GET /api/auth/me | token,user,role,401 | state/auth.jsx | LoginPage | unchecked |
| Home | / | POST /api/jobs, source/model APIs | sourceIdx,model,type,files,enableTools,orchestrator | homeAdapters.js | HomePage | unchecked |
| Result | /result/:jobId | /api/jobs/:id,/stream,/trace,/checkpoints,/evidence | status,progress,stream,think,tool_call,tool_result,provider_retry,done,failed,error | resultAdapters.js,runtimeAdapters.js | ResultPage,RuntimePanel | partial |
| History | /history | /api/generations, job retry/share/cancel APIs | id,status,model,sourceIdx,input,createdAt,error | resultAdapters.js or history adapter | HistoryPage | unchecked |
| Chat | /chat/:id? | /api/chat/sessions,/api/chat/messages,SSE | session,content,reasoning,tool_calls,files,warn,error,tokensUsed,time | chatAdapters.js,runtimeAdapters.js | ChatPage,app-chat.jsx | partial |
| Share | /share/:token | /api/share/:token | status,html,stream,think,error | resultAdapters.js,runtimeAdapters.js | SharePage | unchecked |
| KB | /kb | /api/kb/list, upload/delete APIs | docs,chunks,chunk_count,status,error | kbAdapters.js | KbPage | partial |
| Source Probe | /admin/sources | /api/sources,/api/sources/test,/list-models | models,chat_ok,tool_calls_ok,errors,recommended_env | sourceProbeAdapters.js | SourceProbePage | partial |
| Skills | /skills/:id? | /api/skills,/api/skills/:id | list,detail,metadata,error | none or skill adapter | SkillsPage | unchecked |
```

- [ ] **Step 2: Create progress journal**

Write `.trellis/tasks/05-04-full-project-frontend-flow-completion/progress.md`:

```markdown
# Progress

## 2026-05-04

- Created full-project completion PRD.
- Restored missing generation worker service layer from backup.
- Result runtime UI has an initial `runtime-*` visual integration, pending shared primitive extraction and full route parity.

## Verification Log

- Pending: npm test
- Pending: npm run lint
- Pending: npm run build
- Pending: browser walkthrough
```

- [ ] **Step 3: Inspect route/page data flow**

Use `augment-context-engine` for semantic search only. Record exact files and any missing UI path into `coverage_matrix.md`.

---

### Task 2: Shared Runtime UI Primitives

**Files:**
- Create: `frontend/src/utils/runtimeAdapters.js`
- Create: `frontend/src/components/RuntimePanel.jsx`
- Create: `frontend/test/runtime-adapters.test.mjs`
- Modify: `frontend/src/styles/pages.css`

- [ ] **Step 1: Write failing adapter tests**

Create `frontend/test/runtime-adapters.test.mjs`:

```js
import test from 'node:test';
import assert from 'node:assert/strict';
import {
  normalizeRuntimeStatus,
  summarizeRuntimeEvents,
  toRuntimeStats,
} from '../src/utils/runtimeAdapters.js';

test('normalizeRuntimeStatus keeps unknown active states visible', () => {
  assert.equal(normalizeRuntimeStatus('trialing'), 'running');
  assert.equal(normalizeRuntimeStatus('queued'), 'queued');
  assert.equal(normalizeRuntimeStatus('done'), 'done');
  assert.equal(normalizeRuntimeStatus('failed'), 'failed');
});

test('summarizeRuntimeEvents counts tools warnings errors and provider retry', () => {
  const summary = summarizeRuntimeEvents([
    { type: 'tool_call', name: 'web_search' },
    { type: 'tool_result', name: 'web_search', ok: true },
    { type: 'warn', message: 'coverage low' },
    { type: 'error', message: 'provider timeout' },
    { type: 'provider_retry', from: 'a', to: 'b' },
  ]);
  assert.equal(summary.toolCalls, 1);
  assert.equal(summary.toolResults, 1);
  assert.equal(summary.warnings, 1);
  assert.equal(summary.errors, 1);
  assert.equal(summary.providerRetries, 1);
});

test('toRuntimeStats exposes stream think tool and trace counts', () => {
  const stats = toRuntimeStats({
    streamText: 'hello',
    thinkText: 'reasoning',
    toolSummary: { count: 3, calls: 2, results: 1 },
    traceSummary: { count: 4, total: 9 },
  });
  assert.deepEqual(stats.map((x) => x.label), ['输出', '思考', '工具', '追踪']);
  assert.equal(stats[0].value, '5 字');
  assert.equal(stats[1].value, '9 字');
  assert.equal(stats[2].value, '2/1');
  assert.equal(stats[3].value, '4/9');
});
```

- [ ] **Step 2: Run failing test**

Run: `npm test -- runtime-adapters.test.mjs`

Expected: FAIL because `frontend/src/utils/runtimeAdapters.js` does not exist.

- [ ] **Step 3: Implement runtime adapters**

Create `frontend/src/utils/runtimeAdapters.js`:

```js
const RUNNING_STATUSES = new Set(['queued', 'running', 'trialing', 'retrying', 'processing', 'generating']);

export function normalizeRuntimeStatus(status) {
  const raw = String(status || '').toLowerCase();
  if (raw === 'done' || raw === 'completed' || raw === 'success') return 'done';
  if (raw === 'failed' || raw === 'error' || raw === 'cancelled' || raw === 'canceled') return 'failed';
  if (raw === 'queued' || raw === 'pending') return 'queued';
  if (RUNNING_STATUSES.has(raw)) return raw === 'queued' ? 'queued' : 'running';
  return raw ? 'running' : 'queued';
}

export function summarizeRuntimeEvents(events = []) {
  const list = Array.isArray(events) ? events : [];
  return list.reduce((acc, ev) => {
    const type = String(ev?.type || '');
    if (type === 'tool_call') acc.toolCalls += 1;
    if (type === 'tool_result') acc.toolResults += 1;
    if (type === 'warn' || type === 'warning') acc.warnings += 1;
    if (type === 'error' || type === 'failed') acc.errors += 1;
    if (type === 'provider_retry') acc.providerRetries += 1;
    return acc;
  }, { toolCalls: 0, toolResults: 0, warnings: 0, errors: 0, providerRetries: 0 });
}

export function toRuntimeStats({ streamText = '', thinkText = '', toolSummary = {}, traceSummary = {} } = {}) {
  return [
    { label: '输出', value: streamText ? `${String(streamText).length} 字` : '等待中', icon: 'terminal' },
    { label: '思考', value: thinkText ? `${String(thinkText).length} 字` : '未返回', icon: 'brain' },
    { label: '工具', value: toolSummary?.count ? `${toolSummary.calls || 0}/${toolSummary.results || 0}` : '待触发', icon: 'wrench' },
    { label: '追踪', value: traceSummary?.total ? `${traceSummary.count || 0}/${traceSummary.total}` : '同步中', icon: 'activity' },
  ];
}
```

- [ ] **Step 4: Implement shared component**

Create `frontend/src/components/RuntimePanel.jsx`:

```jsx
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

export function RuntimeStream({ children, muted = false }) {
  return <pre className={`result-stream runtime-stream ${muted ? 'muted' : ''}`}>{children}</pre>;
}
```

- [ ] **Step 5: Run adapter tests**

Run: `npm test -- runtime-adapters.test.mjs`

Expected: PASS.

---

### Task 3: Result and Share Runtime Parity

**Files:**
- Modify: `frontend/src/pages/ResultPage.jsx`
- Modify: `frontend/src/pages/SharePage.jsx`
- Modify: `frontend/test/result-adapters.test.mjs` if new data normalization is added

- [ ] **Step 1: Replace local runtime markup in ResultPage with shared component imports**

Add imports to `ResultPage.jsx`:

```jsx
import { RuntimeFoldout, RuntimeRow, RuntimeSection, RuntimeShell, RuntimeStream } from '../components/RuntimePanel.jsx';
import { toRuntimeStats } from '../utils/runtimeAdapters.js';
```

Replace local `runtimeSummary` construction with:

```jsx
const runtimeSummary = toRuntimeStats({
  streamText: displayedStream,
  thinkText: displayedThink,
  toolSummary,
  traceSummary,
});
```

- [ ] **Step 2: Ensure Result renders all process data**

Result must render these sections whenever data exists:

```jsx
<RuntimeSection icon="terminal" title="实时输出" meta={displayedStream ? `${displayedStream.length} 字` : '等待首个 token'} primary>
  <RuntimeStream>{displayedStream || '等待模型输出…'}{isRunning && <span className="cursor-blink">▍</span>}</RuntimeStream>
</RuntimeSection>
```

For trace/checkpoint/evidence/tool sections, use `RuntimeFoldout` and `RuntimeRow`, preserving existing adapter fields.

- [ ] **Step 3: Apply the same runtime pattern to SharePage**

In `SharePage.jsx`, public users must see:

- running/queued panel if public shared job is still active
- final HTML if done
- failed reason if failed
- stream fallback if no HTML

Use the same component set:

```jsx
<RuntimeShell status={status} title="公开任务正在生成" subtitle={displayedProgress || '结果会自动更新'} stats={runtimeSummary} progress={progressPct}>
  <RuntimeSection icon="terminal" title="实时输出" primary>
    <RuntimeStream>{displayedStream || '等待模型输出…'}</RuntimeStream>
  </RuntimeSection>
</RuntimeShell>
```

- [ ] **Step 4: Verify**

Run:

```bash
npm test
npm run lint
npm run build
```

Expected: all pass.

---

### Task 4: Chat Full Runtime and Message Contract

**Files:**
- Modify: `frontend/src/pages/ChatPage.jsx`
- Modify: `frontend/src/_proto_jsx/app-chat.jsx`
- Modify: `frontend/src/utils/chatAdapters.js`
- Modify: `frontend/test/chat-adapters.test.mjs`

- [ ] **Step 1: Add tests for warn/error/files/tool/reasoning render contract**

Extend `frontend/test/chat-adapters.test.mjs` with assertions that `reduceChatStreamEvent()` accumulates:

```js
assert.equal(next.warnings[0].message, 'coverage low');
assert.equal(next.errors[0].message, 'provider timeout');
assert.equal(next.messages[1].reasoning.length > 0, true);
assert.equal(next.messages[1].toolCalls.length > 0, true);
assert.equal(next.messages[0].files.length > 0, true);
```

- [ ] **Step 2: Ensure ChatPage passes all message process fields to Proto renderer**

Check `ChatPage.jsx` state shape includes:

```js
{
  messages,
  streamReasoning,
  streamToolCalls,
  warnings,
  errors,
  files,
  meta: { time, tokensUsed, cost }
}
```

- [ ] **Step 3: Ensure `app-chat.jsx` renders every process element**

Message cards must show:

- reasoning/thinking foldout
- tool timeline and tool results
- attached files
- warning/error chips
- footer meta time/tokens/cost only when present

- [ ] **Step 4: Verify**

Run:

```bash
npm test -- chat-adapters.test.mjs
npm run lint
npm run build
```

Expected: all pass.

---

### Task 5: Home and History Complete Flow

**Files:**
- Modify: `frontend/src/pages/HomePage.jsx`
- Modify: `frontend/src/utils/homeAdapters.js`
- Modify: `frontend/src/pages/HistoryPage.jsx`
- Add or modify: `frontend/test/home-adapters.test.mjs`

- [ ] **Step 1: Home flow contract**

Home must expose and validate:

```js
{
  input,
  templateType,
  sourceIdx,
  model,
  files,
  enableTools,
  orchestrator
}
```

UI must include submit state and backend error state.

- [ ] **Step 2: History flow contract**

History rows must render normalized status for unknown backend statuses:

```js
const statusView = normalizeRuntimeStatus(row.status);
```

Rows must show job id, title/input, model, source, created/completed time, status, error summary, and primary action.

- [ ] **Step 3: Archive/retry behavior**

If backend supports archive/retry, actions must call APIs and optimistically refresh. If backend does not support an action, hide it instead of rendering dead controls.

- [ ] **Step 4: Verify**

Run:

```bash
npm test -- home-adapters.test.mjs
npm run lint
npm run build
```

Expected: all pass.

---

### Task 6: KB, Source Probe, and Skills Completion

**Files:**
- Modify: `frontend/src/pages/KbPage.jsx`
- Modify: `frontend/src/pages/SourceProbePage.jsx`
- Modify: `frontend/src/pages/SkillsPage.jsx`
- Modify: `frontend/src/utils/kbAdapters.js`
- Modify: `frontend/src/utils/sourceProbeAdapters.js`
- Add tests if adapters change

- [ ] **Step 1: KB process UI**

KB page must show upload progress/process, success, failure, chunk count, delete state, refresh state, empty state.

- [ ] **Step 2: Source probe process UI**

SourceProbe page must show probe parameters, running state, per-model chat/tool result, recommended models, env block, errors/rate limits.

- [ ] **Step 3: Skills UI**

Skills page must show list, selected detail, loading state, empty state, and error state. It must not use stale prototype-only data when backend returns real data.

- [ ] **Step 4: Verify**

Run:

```bash
npm test
npm run lint
npm run build
```

Expected: all pass.

---

### Task 7: Full Browser Walkthrough

**Files:**
- Update: `.trellis/tasks/05-04-full-project-frontend-flow-completion/progress.md`

- [ ] **Step 1: Start/check servers**

Check frontend:

```powershell
Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:5173' -TimeoutSec 3
```

Check backend:

```powershell
Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:8091/api/health' -TimeoutSec 3
```

- [ ] **Step 2: Walk routes in browser**

Verify:

- `/login`
- `/`
- `/chat`
- `/history`
- `/kb`
- `/skills`
- `/admin/sources`
- `/result/job-<id>`
- `/share/<token>`

For each route, record:

```markdown
## Browser Walkthrough

| Route | Result | Console errors | Notes |
|---|---|---|---|
| /login | pass/fail | none/error | ... |
```

- [ ] **Step 3: Real generation validation**

Run one job with tools enabled. Confirm:

- worker no longer fails with missing `frontend/src/services/*`
- Result page shows runtime process in new UI
- if `evidence=0`, classify as model tool-call support issue, not frontend replacement issue

- [ ] **Step 4: Final gates**

Run:

```bash
npm test
npm run lint
npm run build
python -m py_compile backend/app/routers/chat.py backend/app/routers/jobs.py backend/app/services/job_runner.py
```

Expected: all pass.

---

## Self-Review

- Spec coverage: plan covers every PRD route and every runtime process family.
- Placeholder scan: no step uses TBD/TODO; each implementation task has concrete files and commands.
- Type consistency: `RuntimePanel.jsx` and `runtimeAdapters.js` are shared by Result/Share and can be reused by Chat/Probe where appropriate.
- Risk: this is a multi-page task; use checkpoints after each route group to avoid mixing UI, adapter, and backend fixes in one batch.
