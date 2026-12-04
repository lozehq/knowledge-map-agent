"""Per-user usage aggregation.

Joins three data sources:
  - chat_sessions + chat_messages  (chat tokens, message counts)
  - generations                    (background-job results + token totals)
  - tool_execution_logs            (per-tool invocation counts, via session join)

All queries are SQLite-friendly (no window functions) and filterable by
[since, until] datetime range. Designed for two callers:
  - routers/me.py: GET /api/me/usage         (user_id = self)
  - routers/admin.py: GET /api/admin/usage*  (user_id = any, or aggregate)

Why join `tool_execution_logs → chat_sessions` to get user attribution:
  The log table has session_id (chat sessions FK) but no direct user_id,
  because tool calls only happen inside chat sessions. We do the lookup
  here so callers see a flat `tools_by_name` dict per user.
"""
from datetime import datetime
from sqlalchemy import select, func, and_
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.user import User
from ..models.chat import ChatSession, ChatMessage
from ..models.generation import Generation
from ..models.tool_execution import ToolExecutionLog


def _maybe_range(column, since: datetime | None, until: datetime | None):
    """Build a [since, until] BETWEEN predicate, None bounds skip the bound."""
    conds = []
    if since is not None:
        conds.append(column >= since)
    if until is not None:
        conds.append(column <= until)
    return conds


async def get_user_usage(
    db: AsyncSession,
    user_id: int,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
) -> dict:
    """Return aggregated usage for one user.

    Output shape (all integers; None becomes 0 for SUM):
    {
      'chat': {'sessions': N, 'messages': N, 'total_tokens': N},
      'generations': {
          'total': N,
          'by_status': {'done': N, 'failed': N, 'running': N, ...},
          'total_tokens': N,
      },
      'tools': {'total_calls': N, 'by_tool': {tool_name: count, ...}},
    }
    """
    out: dict = {
        'chat': {'sessions': 0, 'messages': 0, 'total_tokens': 0},
        'generations': {'total': 0, 'by_status': {}, 'total_tokens': 0},
        'tools': {'total_calls': 0, 'by_tool': {}},
    }

    # --- Chat sessions count ----------------------------------------------
    session_conds = [ChatSession.user_id == user_id] + _maybe_range(ChatSession.created_at, since, until)
    sessions_count = (await db.execute(
        select(func.count(ChatSession.id)).where(*session_conds)
    )).scalar_one()
    out['chat']['sessions'] = int(sessions_count or 0)

    # --- Chat messages + tokens (join via session_id IN subquery) ---------
    session_id_subq = select(ChatSession.id).where(ChatSession.user_id == user_id).scalar_subquery()
    msg_conds = [ChatMessage.session_id.in_(session_id_subq)] + _maybe_range(ChatMessage.created_at, since, until)
    msg_row = (await db.execute(
        select(
            func.count(ChatMessage.id),
            func.coalesce(func.sum(ChatMessage.tokens_used), 0),
        ).where(*msg_conds)
    )).one()
    out['chat']['messages'] = int(msg_row[0] or 0)
    out['chat']['total_tokens'] = int(msg_row[1] or 0)

    # --- Generations: total + per-status counts + total tokens ------------
    gen_conds = [Generation.user_id == user_id] + _maybe_range(Generation.created_at, since, until)
    gen_total_row = (await db.execute(
        select(
            func.count(Generation.id),
            func.coalesce(func.sum(Generation.tokens_used), 0),
        ).where(*gen_conds)
    )).one()
    out['generations']['total'] = int(gen_total_row[0] or 0)
    out['generations']['total_tokens'] = int(gen_total_row[1] or 0)

    status_rows = (await db.execute(
        select(Generation.status, func.count(Generation.id))
        .where(*gen_conds)
        .group_by(Generation.status)
    )).all()
    out['generations']['by_status'] = {row[0]: int(row[1]) for row in status_rows}

    # --- Tool execution: join to chat_sessions for user filter ------------
    tool_conds = [
        ToolExecutionLog.session_id.in_(session_id_subq),
    ] + _maybe_range(ToolExecutionLog.created_at, since, until)

    tool_total = (await db.execute(
        select(func.count(ToolExecutionLog.id)).where(*tool_conds)
    )).scalar_one()
    out['tools']['total_calls'] = int(tool_total or 0)

    tool_rows = (await db.execute(
        select(ToolExecutionLog.tool_name, func.count(ToolExecutionLog.id))
        .where(*tool_conds)
        .group_by(ToolExecutionLog.tool_name)
    )).all()
    out['tools']['by_tool'] = {row[0]: int(row[1]) for row in tool_rows}

    return out


async def list_all_users_summary(
    db: AsyncSession,
    *,
    since: datetime | None = None,
    until: datetime | None = None,
) -> list[dict]:
    """Return a flat per-user summary table for admin dashboard.

    One row per user. Cheaper than calling get_user_usage(user_id) N times —
    we do 4 group-by-user queries total, then merge in Python.

    Output shape per row:
      {
        'user_id': N, 'username': 'x', 'role': 'user', 'is_active': True,
        'created_at': '...', 'last_login': '...',
        'chat_sessions': N, 'chat_messages': N, 'chat_tokens': N,
        'generations': N, 'generation_tokens': N,
        'tool_calls': N,
      }
    """
    # Users base row
    user_rows = (await db.execute(
        select(User.id, User.username, User.role, User.is_active, User.created_at, User.last_login)
        .order_by(User.id.asc())
    )).all()

    by_id: dict[int, dict] = {}
    for r in user_rows:
        by_id[int(r[0])] = {
            'user_id': int(r[0]),
            'username': r[1],
            'role': r[2],
            'is_active': bool(r[3]),
            'created_at': str(r[4]) if r[4] else '',
            'last_login': str(r[5]) if r[5] else '',
            'chat_sessions': 0,
            'chat_messages': 0,
            'chat_tokens': 0,
            'generations': 0,
            'generation_tokens': 0,
            'tool_calls': 0,
        }

    # Chat session counts grouped by user
    chat_sess_conds = _maybe_range(ChatSession.created_at, since, until)
    rows = (await db.execute(
        select(ChatSession.user_id, func.count(ChatSession.id))
        .where(*chat_sess_conds)
        .group_by(ChatSession.user_id)
    )).all()
    for uid, cnt in rows:
        if uid in by_id:
            by_id[uid]['chat_sessions'] = int(cnt)

    # Chat messages + tokens grouped via JOIN
    msg_conds = _maybe_range(ChatMessage.created_at, since, until)
    rows = (await db.execute(
        select(
            ChatSession.user_id,
            func.count(ChatMessage.id),
            func.coalesce(func.sum(ChatMessage.tokens_used), 0),
        )
        .join(ChatSession, ChatMessage.session_id == ChatSession.id)
        .where(*msg_conds)
        .group_by(ChatSession.user_id)
    )).all()
    for uid, mcnt, mtokens in rows:
        if uid in by_id:
            by_id[uid]['chat_messages'] = int(mcnt or 0)
            by_id[uid]['chat_tokens'] = int(mtokens or 0)

    # Generations + tokens grouped by user
    gen_conds = _maybe_range(Generation.created_at, since, until)
    rows = (await db.execute(
        select(
            Generation.user_id,
            func.count(Generation.id),
            func.coalesce(func.sum(Generation.tokens_used), 0),
        )
        .where(*gen_conds)
        .group_by(Generation.user_id)
    )).all()
    for uid, gcnt, gtokens in rows:
        if uid in by_id:
            by_id[uid]['generations'] = int(gcnt or 0)
            by_id[uid]['generation_tokens'] = int(gtokens or 0)

    # Tool calls grouped via JOIN
    tool_conds = _maybe_range(ToolExecutionLog.created_at, since, until)
    rows = (await db.execute(
        select(ChatSession.user_id, func.count(ToolExecutionLog.id))
        .join(ChatSession, ToolExecutionLog.session_id == ChatSession.id)
        .where(*tool_conds)
        .group_by(ChatSession.user_id)
    )).all()
    for uid, tcnt in rows:
        if uid in by_id:
            by_id[uid]['tool_calls'] = int(tcnt or 0)

    return list(by_id.values())


async def list_user_generations(
    db: AsyncSession,
    user_id: int,
    *,
    limit: int = 50,
    offset: int = 0,
) -> list[dict]:
    """Recent generations for one user — for the "他产生的结果" view.

    Light projection: id, template_type, model_used, status, tokens_used,
    created_at, completed_at, input_text (truncated), share_token.
    """
    if limit <= 0:
        limit = 50
    if limit > 500:
        limit = 500
    if offset < 0:
        offset = 0

    rows = (await db.execute(
        select(
            Generation.id, Generation.template_type, Generation.model_used,
            Generation.status, Generation.tokens_used, Generation.created_at,
            Generation.completed_at, Generation.input_text, Generation.share_token,
        )
        .where(Generation.user_id == user_id)
        .order_by(Generation.created_at.desc())
        .offset(offset)
        .limit(limit)
    )).all()

    return [
        {
            'id': int(r[0]),
            'template_type': r[1] or '',
            'model_used': r[2] or '',
            'status': r[3] or '',
            'tokens_used': int(r[4] or 0),
            'created_at': str(r[5]) if r[5] else '',
            'completed_at': str(r[6]) if r[6] else '',
            'input_preview': (r[7] or '')[:120],
            'share_token': r[8] or '',
        }
        for r in rows
    ]
