# Audit Fixes Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fix all audit findings from the comprehensive review without broad refactors.

**Architecture:** Keep existing Vue/FastAPI/SQLAlchemy patterns. Add one additive DB column for generation source selection, make deployment paths configurable through environment variables, and centralize security behavior at existing backend boundaries.

**Tech Stack:** FastAPI, SQLAlchemy asyncio, SQLite additive migrations, Vue 3, Pinia, Vite, Node worker ESM, PowerShell verification scripts.

---

## File Structure

- Modify `backend/app/models/generation.py`: add `source_idx` to persisted generation jobs.
- Modify `backend/app/database.py`: add additive migration for `generations.source_idx`.
- Modify `backend/app/routers/jobs.py`: validate/store/return `sourceIdx`.
- Modify `backend/app/services/job_runner.py`: prefer stored `source_idx`, keep model fallback for old rows, pass `templatesDir` to worker.
- Modify `workers/generation_worker.mjs`: read templates from `templatesDir` when provided.
- Modify `backend/app/services/mcp_bridge.py`: sanitize MCP exception and error payloads.
- Modify `backend/app/services/tools/generate_pptx.py`: make script/python/failure dump paths configurable.
- Modify `backend/app/routers/chat.py`: allow `load_reference` when a skill is active even if generic tools are disabled.
- Modify `frontend/src/views/ResultView.vue`: use `currentJobShareToken` as share-link fallback.
- Add/modify backend scripts under `backend/scripts/` for focused regression coverage.

## Task 1: Generation `sourceIdx` Persistence

**Files:**
- Modify: `backend/app/models/generation.py`
- Modify: `backend/app/database.py`
- Modify: `backend/app/routers/jobs.py`
- Modify: `backend/app/services/job_runner.py`
- Test: `backend/scripts/test_job_source_idx.py`

- [ ] **Step 1: Write failing tests**

Create `backend/scripts/test_job_source_idx.py` with checks that `Generation` exposes `source_idx`, migration list includes it, and job creation normalizes values.

- [ ] **Step 2: Run focused test and confirm failure**

Run: `python -X utf8 backend/scripts/test_job_source_idx.py`
Expected before implementation: failure mentioning missing `source_idx`.

- [ ] **Step 3: Implement minimal model/router/runner changes**

Add `source_idx = Column(Integer, nullable=False, default=0)` to `Generation`; add migration `ALTER TABLE generations ADD COLUMN source_idx INTEGER NOT NULL DEFAULT 0`; parse `payload['sourceIdx']` as a non-negative integer in `create_job`; include `sourceIdx` in snapshot; in runner, use `gen.source_idx` when present, falling back to model lookup only for old rows.

- [ ] **Step 4: Verify focused test passes**

Run: `python -X utf8 backend/scripts/test_job_source_idx.py`
Expected: all tests pass.

## Task 2: Worker Template Path Configuration

**Files:**
- Modify: `backend/app/services/job_runner.py`
- Modify: `workers/generation_worker.mjs`
- Test: `backend/scripts/test_worker_template_path.py`

- [ ] **Step 1: Write failing tests**

Create `backend/scripts/test_worker_template_path.py` to assert `job_runner` references `KM_TEMPLATES_DIR` and worker uses `templatesDir` fallback to `frontend/src/templates`.

- [ ] **Step 2: Run focused test and confirm failure**

Run: `python -X utf8 backend/scripts/test_worker_template_path.py`
Expected before implementation: failure for missing `KM_TEMPLATES_DIR` or `templatesDir`.

- [ ] **Step 3: Implement configuration**

In runner, compute `templates_dir = os.environ.get('KM_TEMPLATES_DIR') or os.path.join(_PROJECT_ROOT, 'frontend', 'src', 'templates')` and include it in `worker_input`. In worker, use `job.templatesDir || path.join(projectRoot, 'frontend', 'src', 'templates')`.

- [ ] **Step 4: Verify focused test passes**

Run: `python -X utf8 backend/scripts/test_worker_template_path.py`
Expected: all tests pass.

## Task 3: MCP Error Sanitization

**Files:**
- Modify: `backend/app/services/mcp_bridge.py`
- Test: `backend/scripts/test_mcp_error_sanitization.py`

- [ ] **Step 1: Write failing tests**

Create tests for `_sanitize_mcp_error()` or public call paths ensuring returned errors do not include URLs, API keys, internal hosts, or raw exception messages.

- [ ] **Step 2: Run focused test and confirm failure**

Run: `python -X utf8 backend/scripts/test_mcp_error_sanitization.py`
Expected before implementation: failure because no sanitizer exists.

- [ ] **Step 3: Implement sanitizer**

Add a helper that maps exception class names to safe Chinese hints. Use it for `Exception` in `call_mcp_tool()` and for `isError` text content. Keep detailed raw errors in `_log()` only.

- [ ] **Step 4: Verify focused test passes**

Run: `python -X utf8 backend/scripts/test_mcp_error_sanitization.py`
Expected: all tests pass.

## Task 4: Skill `load_reference` Tool-Gate Semantics

**Files:**
- Modify: `backend/app/routers/chat.py`
- Test: `backend/scripts/test_skill_reference_gate.py`

- [ ] **Step 1: Write failing tests**

Create tests that inspect or exercise the tool gating logic so a selected skill can expose `load_reference` when `enableTools=false`, while search/fetch/calculate remain disabled.

- [ ] **Step 2: Run focused test and confirm failure**

Run: `python -X utf8 backend/scripts/test_skill_reference_gate.py`
Expected before implementation: failure because `effective_enable_tools` disables all tools.

- [ ] **Step 3: Implement minimal gating split**

Separate generic tool enablement from skill reference enablement. Build `effective_allowed_tool_names` so `load_reference` remains available for active non-greeting skill turns even when generic tools are disabled.

- [ ] **Step 4: Verify focused test passes**

Run: `python -X utf8 backend/scripts/test_skill_reference_gate.py`
Expected: all tests pass.

## Task 5: Frontend Share-Link Fallback

**Files:**
- Modify: `frontend/src/views/ResultView.vue`

- [ ] **Step 1: Implement fallback**

In `copyShareLink()`, read `gen.shareTokens?.[activeTab.value] || gen.currentJobShareToken`. Keep the existing no-token message when both are empty.

- [ ] **Step 2: Verify via build**

Run: `npm run build` from `frontend`.
Expected: build succeeds.

## Task 6: Configurable PPT Paths

**Files:**
- Modify: `backend/app/services/tools/generate_pptx.py`
- Test: `backend/scripts/test_generate_pptx_config.py`

- [ ] **Step 1: Write failing tests**

Create tests that set `KM_PPTX_SCRIPT`, `KM_PPTX_PYTHON`, and `KM_PPTX_FAILURE_DIR`, reload the module, and assert those paths are used.

- [ ] **Step 2: Run focused test and confirm failure**

Run: `python -X utf8 backend/scripts/test_generate_pptx_config.py`
Expected before implementation: failure because constants ignore env vars.

- [ ] **Step 3: Implement env config**

Set `_SCRIPT = os.getenv('KM_PPTX_SCRIPT', default)`, `_VENV_PY = os.getenv('KM_PPTX_PYTHON', default)`, and `_FAILURE_DUMP_DIR = Path(os.getenv('KM_PPTX_FAILURE_DIR', '/tmp/pptx_failures'))`; use `_FAILURE_DUMP_DIR` in `execute()`.

- [ ] **Step 4: Verify focused test passes**

Run: `python -X utf8 backend/scripts/test_generate_pptx_config.py`
Expected: all tests pass.

## Task 7: Final Verification and Docs

**Files:**
- Modify: `findings.md`
- Modify: `progress.md`

- [ ] **Step 1: Run focused backend tests**

Run each new focused script and relevant existing scripts:
`test_job_source_idx.py`, `test_worker_template_path.py`, `test_mcp_error_sanitization.py`, `test_skill_reference_gate.py`, `test_generate_pptx_config.py`, `test_database_migrations.py`, `test_job_runner_race.py`, `test_tool_error_sanitization.py`, `test_turn_intent_routing.py`.

- [ ] **Step 2: Run backend full script suite**

Run direct-output PowerShell loop over `backend/scripts/test_*.py`.
Expected: `failed=0`.

- [ ] **Step 3: Run frontend build**

Run: `npm run build` from `frontend`.
Expected: build succeeds; existing large chunk warning may remain.

- [ ] **Step 4: Update audit report**

Mark fixed items in `findings.md` and append verification to `progress.md`.

## Self-Review

- Spec coverage: all audit findings selected by the user are covered by Tasks 1-7.
- Placeholder scan: no unresolved placeholders are present.
- Type consistency: `sourceIdx` remains API camelCase; `source_idx` is database/model snake_case.
- Git note: this workspace is not a Git repository, so commit steps are intentionally omitted.
