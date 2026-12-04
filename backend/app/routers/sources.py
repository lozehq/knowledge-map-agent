"""Admin: probe an arbitrary OpenAI-compatible source for model availability.

Why this lives here:
  Up to now the only way to vet a new source was to write a one-off probe
  script (see _probe_x666.py / _probe_sources.py) and read the .env diff.
  This router exposes the same logic at /api/sources/test so admins can:
    1. Paste {baseUrl, apiKey} into the UI.
    2. See which models exist + which emit real OpenAI tool_calls.
    3. Copy a recommended .env block.

  The heavy lifting is in services.source_tester — this is a thin shell.

Security:
  - require_admin (NOT just get_current_user): the endpoint takes raw API keys
    in the request body and pings external upstreams on the user's behalf.
    A regular user must not be able to trigger probes (DoS to upstream + key
    confusion across tenants).
  - per-IP rate-limit: 10 probes / minute. A single key+url can run up to
    8 models, so an unbounded admin button could fan-out 80 probes/sec.
  - Body size cap: max 30 models requested, max 16-char concurrency.
    All bounds also enforced inside test_source as defense-in-depth.
"""
from __future__ import annotations

import time
from collections import deque
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..middleware.auth import require_admin
from ..services.model_health import probe_configured_source_health
from ..services.source_tester import list_models, test_source


router = APIRouter(prefix='/api/sources', tags=['Sources'])


# ── Per-IP rate limit (process-local, sliding window) ─────────────────────
# Process-local is fine because:
#   - we only have one backend worker (uvicorn 1 worker)
#   - probe is admin-only, so abuse vector is low
#   - the *real* limit we want is "don't fan-out 100 probes/sec to upstream"
_RATE_WINDOW_SEC = 60.0
_RATE_MAX_CALLS = 10
_rate_log: dict[str, deque[float]] = {}


def _check_rate(key: str) -> bool:
    now = time.monotonic()
    log = _rate_log.setdefault(key, deque())
    while log and (now - log[0]) > _RATE_WINDOW_SEC:
        log.popleft()
    if len(log) >= _RATE_MAX_CALLS:
        return False
    log.append(now)
    return True


# ── Request schemas ──────────────────────────────────────────────────────
class ListModelsRequest(BaseModel):
    baseUrl: str = Field(..., min_length=8, max_length=512, description='e.g. https://x666.me/v1')
    apiKey: str = Field(..., min_length=4, max_length=512)


class TestSourceRequest(BaseModel):
    baseUrl: str = Field(..., min_length=8, max_length=512)
    apiKey: str = Field(..., min_length=4, max_length=512)
    models: list[str] | None = Field(
        default=None,
        description='Optional model ids to test. If omitted, picks first N from /v1/models.',
        max_length=30,
    )
    maxModels: int = Field(default=8, ge=1, le=30)
    maxConcurrency: int = Field(default=3, ge=1, le=8)
    chatTimeoutSec: float = Field(default=30.0, ge=5.0, le=120.0)
    toolTimeoutSec: float = Field(default=60.0, ge=10.0, le=180.0)
    skipToolIfChatFails: bool = Field(default=True)


class ProbeConfiguredHealthRequest(BaseModel):
    sourceIdx: int = Field(default=0, ge=0)
    models: list[str] | None = Field(default=None, max_length=30)
    includeEmbedding: bool = Field(default=True)
    maxModels: int = Field(default=8, ge=1, le=30)
    maxConcurrency: int = Field(default=3, ge=1, le=8)
    chatTimeoutSec: float = Field(default=30.0, ge=5.0, le=120.0)
    toolTimeoutSec: float = Field(default=60.0, ge=10.0, le=180.0)


# ── Endpoints ────────────────────────────────────────────────────────────
@router.post('/list-models')
async def list_models_endpoint(
    payload: ListModelsRequest,
    request: Request,
    user=Depends(require_admin),
) -> dict[str, Any]:
    """Just GET /v1/models — cheap discovery before launching full probe."""
    client_ip = request.client.host if request.client else 'unknown'
    if not _check_rate(f'list:{client_ip}'):
        raise HTTPException(status_code=429, detail='Too many probe requests, slow down.')
    return await list_models(payload.baseUrl, payload.apiKey)


@router.post('/test')
async def test_source_endpoint(
    payload: TestSourceRequest,
    request: Request,
    user=Depends(require_admin),
) -> dict[str, Any]:
    """Discover models + per-model chat & tool_calls probe."""
    client_ip = request.client.host if request.client else 'unknown'
    if not _check_rate(f'test:{client_ip}'):
        raise HTTPException(status_code=429, detail='Too many probe requests, slow down.')
    report = await test_source(
        payload.baseUrl,
        payload.apiKey,
        models=payload.models,
        max_models=payload.maxModels,
        max_concurrency=payload.maxConcurrency,
        chat_timeout=payload.chatTimeoutSec,
        tool_timeout=payload.toolTimeoutSec,
        skip_tool_if_chat_fails=payload.skipToolIfChatFails,
    )
    # Add a ready-to-paste .env hint based on tool_calls winners.
    winners = report['summary']['recommended_models']
    if winners:
        env_models_line = ','.join(winners)
        report['env_suggestion'] = (
            f'API_SOURCE_N_MODELS={env_models_line}\n'
            '# (rename N to your next free index. Models are sorted by'
            ' tool_calls latency; first one wins for enterprise investigation.)'
        )
    else:
        report['env_suggestion'] = (
            '# No working models — chat or tool_calls all failed. '
            'Check apiKey and upstream status before retrying.'
        )
    return report


@router.post('/health/probe')
async def probe_configured_health_endpoint(
    payload: ProbeConfiguredHealthRequest,
    request: Request,
    user=Depends(require_admin),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    client_ip = request.client.host if request.client else 'unknown'
    if not _check_rate(f'health:{client_ip}'):
        raise HTTPException(status_code=429, detail='Too many probe requests, slow down.')
    try:
        return await probe_configured_source_health(
            db,
            payload.sourceIdx,
            models=payload.models,
            include_embedding=payload.includeEmbedding,
            max_models=payload.maxModels,
            max_concurrency=payload.maxConcurrency,
            chat_timeout=payload.chatTimeoutSec,
            tool_timeout=payload.toolTimeoutSec,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get('/configured')
async def list_configured_sources(user=Depends(require_admin)) -> dict[str, Any]:
    """Return the .env-loaded sources WITHOUT keys — for the admin UI to show
    "what's currently active" alongside the new probe results.
    """
    from ..config import API_SOURCES
    return {
        'sources': [
            {
                'idx': i,
                'name': s['name'],
                'url': s['url'],
                'models': s['models'],
                'has_alias_table': bool(s.get('model_alias')),
                'has_extra_body': bool(s.get('extra_body')),
                'responses_models': sorted(s.get('responses_models') or []),
                'completion_tokens_models': sorted(s.get('completion_tokens_models') or []),
            }
            for i, s in enumerate(API_SOURCES)
        ],
    }
