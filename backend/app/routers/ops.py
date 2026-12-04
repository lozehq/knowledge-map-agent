from __future__ import annotations

import json
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy import func, select

from ..database import async_session
from ..middleware.auth import require_admin
from ..models.generation_runtime import GenerationTraceEvent
from ..models.tool_health import ToolHealth, ToolResultCache
from ..services.model_health import list_model_health


router = APIRouter(prefix='/api/ops', tags=['Ops'])


def _safe_json(text: str) -> Any:
    try:
        return json.loads(text or '{}')
    except Exception:
        return {}


def _dt(value) -> str:
    return value.isoformat() if hasattr(value, 'isoformat') else (str(value) if value else '')


async def _tool_health(db) -> list[dict[str, Any]]:
    cache_counts = {}
    cache_result = await db.execute(select(ToolResultCache.tool_name, func.count(ToolResultCache.id)).group_by(ToolResultCache.tool_name))
    for name, count in cache_result.all():
        cache_counts[name] = int(count or 0)
    result = await db.execute(select(ToolHealth).order_by(ToolHealth.tool_name.asc()))
    return [
        {
            'toolName': row.tool_name,
            'successCount': row.success_count,
            'failureCount': row.failure_count,
            'successRate': row.success_rate,
            'consecutiveFailures': row.consecutive_failures,
            'circuitStatus': row.circuit_status,
            'lastError': row.last_error or '',
            'avgLatencyMs': row.avg_latency_ms,
            'cacheCount': cache_counts.get(row.tool_name, 0),
            'updatedAt': _dt(row.updated_at),
        }
        for row in result.scalars().all()
    ]


async def _recent_errors(db, limit: int = 20) -> list[dict[str, Any]]:
    result = await db.execute(
        select(GenerationTraceEvent)
        .where(GenerationTraceEvent.status.in_(['error', 'retry']))
        .order_by(GenerationTraceEvent.created_at.desc())
        .limit(limit)
    )
    return [
        {
            'id': row.id,
            'jobId': row.job_id,
            'phase': row.phase,
            'agentId': row.agent_id,
            'spanType': row.span_type,
            'event': row.name,
            'status': row.status,
            'toolName': row.tool_name or '',
            'latencyMs': row.latency_ms,
            'message': row.message or '',
            'meta': _safe_json(row.meta_json),
            'createdAt': _dt(row.created_at),
        }
        for row in result.scalars().all()
    ]


@router.get('/health')
async def get_ops_health_endpoint(user=Depends(require_admin)) -> dict[str, Any]:
    async with async_session() as db:
        models = await list_model_health(db)
        tools = await _tool_health(db)
        errors = await _recent_errors(db)
    degraded_models = [m for m in models if m.get('chatOk') is False or m.get('toolCallsOk') is False or m.get('embeddingOk') is False]
    open_tools = [t for t in tools if t.get('circuitStatus') == 'open']
    return {
        'summary': {
            'modelCount': len(models),
            'degradedModelCount': len(degraded_models),
            'toolCount': len(tools),
            'openCircuitCount': len(open_tools),
            'recentErrorCount': len(errors),
        },
        'models': models,
        'tools': tools,
        'recentErrors': errors,
    }
