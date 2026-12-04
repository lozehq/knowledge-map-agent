import json
from datetime import datetime, timezone

from sqlalchemy.ext.asyncio import AsyncSession

from ..models.tool_execution import ToolExecutionLog

_MAX_JSON_CHARS = 200_000


def _json_dumps_limited(value) -> str:
    text = json.dumps(value, ensure_ascii=False, default=str)
    if len(text) > _MAX_JSON_CHARS:
        return text[:_MAX_JSON_CHARS] + '\n...[已截断]'
    return text


def _from_ms(ms: float) -> datetime:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).replace(tzinfo=None)


async def persist_tool_execution_log(
    db: AsyncSession,
    *,
    session_id: int,
    assistant_message_id: int | None,
    round_index: int,
    tool_call_id: str,
    tool_name: str,
    args,
    result,
    started_at_ms: float,
    completed_at_ms: float,
) -> None:
    ok = bool(isinstance(result, dict) and result.get('ok'))
    error_msg = ''
    if isinstance(result, dict):
        error_msg = str(result.get('error') or '')[:500]
        inner = result.get('result')
        if not error_msg and isinstance(inner, dict) and inner.get('error'):
            error_msg = str(inner.get('error') or '')[:500]

    row = ToolExecutionLog(
        session_id=int(session_id),
        assistant_message_id=assistant_message_id,
        round_index=int(round_index),
        tool_call_id=str(tool_call_id or '')[:120],
        tool_name=str(tool_name or '')[:80],
        args_json=_json_dumps_limited(args if args is not None else {}),
        result_json=_json_dumps_limited(result if result is not None else {}),
        success=ok,
        error_msg=error_msg or None,
        duration_ms=max(0, int(round(completed_at_ms - started_at_ms))),
        started_at=_from_ms(started_at_ms),
        completed_at=_from_ms(completed_at_ms),
    )
    db.add(row)
    await db.commit()
