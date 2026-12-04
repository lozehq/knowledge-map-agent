from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..config import API_SOURCES, EMBEDDING_MODEL, EMBEDDING_SOURCE_IDX
from ..models.model_health import ModelHealth
from .model_catalog import chat_models_for_source
from .source_tester import test_source
from .vector_store import get_embeddings


def _clip(value: Any, max_len: int = 500) -> str:
    return str(value or '')[:max_len]


def _iso(value) -> str:
    if not value:
        return ''
    if isinstance(value, datetime):
        return value.isoformat()
    return str(value)


def model_health_to_dict(row: ModelHealth) -> dict[str, Any]:
    return {
        'sourceIdx': row.source_idx,
        'sourceName': row.source_name,
        'model': row.model,
        'chatOk': row.chat_ok,
        'toolCallsOk': row.tool_calls_ok,
        'embeddingOk': row.embedding_ok,
        'chatLatencyMs': row.chat_latency_ms,
        'toolLatencyMs': row.tool_latency_ms,
        'embeddingLatencyMs': row.embedding_latency_ms,
        'chatError': row.chat_error or '',
        'toolError': row.tool_error or '',
        'embeddingError': row.embedding_error or '',
        'lastError': row.last_error or '',
        'lastCheckedAt': _iso(row.last_checked_at),
        'updatedAt': _iso(row.updated_at),
    }


async def upsert_model_health(db: AsyncSession, data: dict[str, Any]) -> ModelHealth:
    source_idx = int(data.get('source_idx', 0))
    model = str(data.get('model') or '').strip()
    result = await db.execute(select(ModelHealth).where(ModelHealth.source_idx == source_idx, ModelHealth.model == model))
    row = result.scalar_one_or_none()
    if row is None:
        row = ModelHealth(source_idx=source_idx, model=model)
        db.add(row)
    row.source_name = _clip(data.get('source_name'), 120)
    row.chat_ok = data.get('chat_ok')
    row.tool_calls_ok = data.get('tool_calls_ok')
    row.embedding_ok = data.get('embedding_ok')
    row.chat_latency_ms = data.get('chat_latency_ms')
    row.tool_latency_ms = data.get('tool_latency_ms')
    row.embedding_latency_ms = data.get('embedding_latency_ms')
    row.chat_error = _clip(data.get('chat_error'))
    row.tool_error = _clip(data.get('tool_error'))
    row.embedding_error = _clip(data.get('embedding_error'))
    row.last_error = _clip(data.get('last_error') or data.get('chat_error') or data.get('tool_error') or data.get('embedding_error'))
    row.last_checked_at = datetime.utcnow()
    await db.flush()
    return row


async def health_for_sources(db: AsyncSession, sources: list[dict]) -> list[dict[str, dict[str, Any]]]:
    out: list[dict[str, dict[str, Any]]] = []
    for source_idx, source in enumerate(sources or []):
        models = chat_models_for_source(source, EMBEDDING_MODEL)
        result = await db.execute(select(ModelHealth).where(ModelHealth.source_idx == source_idx, ModelHealth.model.in_(models)))
        rows = {row.model: model_health_to_dict(row) for row in result.scalars().all()}
        out.append(rows)
    return out


async def list_model_health(db: AsyncSession, limit: int = 100) -> list[dict[str, Any]]:
    result = await db.execute(select(ModelHealth).order_by(ModelHealth.last_checked_at.desc()).limit(limit))
    return [model_health_to_dict(row) for row in result.scalars().all()]


def _last_error_from_probe(res: dict[str, Any]) -> str:
    return _clip(res.get('chat_error') or res.get('tool_error') or '')


async def probe_configured_source_health(
    db: AsyncSession,
    source_idx: int,
    *,
    models: list[str] | None = None,
    include_embedding: bool = True,
    max_models: int = 8,
    max_concurrency: int = 3,
    chat_timeout: float = 30.0,
    tool_timeout: float = 60.0,
) -> dict[str, Any]:
    if source_idx < 0 or source_idx >= len(API_SOURCES):
        raise ValueError('sourceIdx 无效')
    source = API_SOURCES[source_idx]
    targets = models if models is not None else chat_models_for_source(source, EMBEDDING_MODEL)
    report = await test_source(
        source.get('url') or '',
        source.get('key') or '',
        models=targets,
        max_models=max_models,
        max_concurrency=max_concurrency,
        chat_timeout=chat_timeout,
        tool_timeout=tool_timeout,
        skip_tool_if_chat_fails=True,
    )
    saved = []
    for res in report.get('results') or []:
        row = await upsert_model_health(db, {
            'source_idx': source_idx,
            'source_name': source.get('name') or '',
            'model': res.get('model') or '',
            'chat_ok': bool(res.get('chat_ok')),
            'tool_calls_ok': bool(res.get('tool_calls_ok')),
            'embedding_ok': None,
            'chat_latency_ms': res.get('chat_latency_ms'),
            'tool_latency_ms': res.get('tool_latency_ms'),
            'chat_error': res.get('chat_error') or '',
            'tool_error': res.get('tool_error') or '',
            'last_error': _last_error_from_probe(res),
        })
        saved.append(model_health_to_dict(row))
    embedding_result = None
    if include_embedding and source_idx == EMBEDDING_SOURCE_IDX:
        started = time.monotonic()
        ok = False
        err = ''
        latency = None
        try:
            emb = await get_embeddings(['health check'])
            ok = bool(emb and emb[0])
            if not ok:
                err = 'embedding response empty'
        except Exception as exc:
            err = _clip(exc)
        latency = int((time.monotonic() - started) * 1000)
        row = await upsert_model_health(db, {
            'source_idx': source_idx,
            'source_name': source.get('name') or '',
            'model': EMBEDDING_MODEL,
            'chat_ok': None,
            'tool_calls_ok': None,
            'embedding_ok': ok,
            'embedding_latency_ms': latency,
            'embedding_error': err,
            'last_error': err,
        })
        embedding_result = model_health_to_dict(row)
    await db.commit()
    return {
        'ok': True,
        'sourceIdx': source_idx,
        'sourceName': source.get('name') or '',
        'results': saved,
        'embedding': embedding_result,
        'summary': report.get('summary') or {},
    }
