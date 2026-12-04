"""Self-service router for the currently authenticated user.

All endpoints scope strictly to the caller's own data via user_id from JWT.
Admin can also call these (returns admin's own data, not impersonation —
admin impersonation lives in /api/admin/users/:id/* for clarity).

Endpoints:
  GET  /api/me/profile      — own info + last_login + role
  PUT  /api/me/password     — change own password (old → new)
  GET  /api/me/usage        — own chat/generation/tool stats
  GET  /api/me/generations  — own recent results (the "他产生的结果" view)
"""
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Request, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..middleware.auth import get_current_user, _cache_invalidate
from ..models.user import User
from ..services.auth_service import hash_password, verify_password
from ..services.rate_limit import limiter
from ..services import usage_stats

router = APIRouter(prefix='/api/me', tags=['当前用户'])


class ChangePasswordIn(BaseModel):
    old_password: str = Field(..., min_length=1, max_length=128)
    new_password: str = Field(..., min_length=6, max_length=128)


def _parse_since_until(since: str | None, until: str | None) -> tuple[datetime | None, datetime | None]:
    def _p(v):
        if not v:
            return None
        try:
            return datetime.fromisoformat(v.rstrip('Z'))
        except ValueError:
            raise HTTPException(status_code=400, detail=f'非法日期格式: {v}')
    return _p(since), _p(until)


@router.get('/profile')
@limiter.limit('60/minute')
async def my_profile(
    request: Request,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    u = (await db.execute(select(User).where(User.id == user['user_id']))).scalar_one_or_none()
    if u is None:
        # Should not happen — get_current_user guards this — but defend in depth.
        raise HTTPException(status_code=401, detail='账号不存在')
    return {
        'id': u.id,
        'username': u.username,
        'role': u.role,
        'is_active': bool(u.is_active),
        'created_at': str(u.created_at) if u.created_at else '',
        'last_login': str(u.last_login) if u.last_login else '',
    }


@router.put('/password')
@limiter.limit('10/minute')
async def change_my_password(
    request: Request,
    body: ChangePasswordIn,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Change own password. Requires old_password to mitigate session hijack:
    if attacker steals a JWT they still can't change the password without the
    real one. We deliberately DON'T invalidate refresh tokens here — that's
    a bigger UX trade-off and should be a separate "kill all sessions" action
    if needed.
    """
    u = (await db.execute(select(User).where(User.id == user['user_id']))).scalar_one_or_none()
    if u is None:
        raise HTTPException(status_code=401, detail='账号不存在')
    if not verify_password(body.old_password, u.password_hash):
        # Same vague message as login error to avoid leaking valid-old-password timing.
        raise HTTPException(status_code=400, detail='旧密码不正确')
    if body.new_password == body.old_password:
        raise HTTPException(status_code=400, detail='新密码不能与旧密码相同')

    await db.execute(
        update(User).where(User.id == u.id).values(password_hash=hash_password(body.new_password))
    )
    await db.commit()
    # No cache to invalidate (password_hash isn't cached) — but clear the user
    # cache anyway so any role/active changes happening simultaneously surface
    # in the next request.
    _cache_invalidate(u.id)
    return {'ok': True}


@router.get('/usage')
@limiter.limit('30/minute')
async def my_usage(
    request: Request,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    since: str | None = None,
    until: str | None = None,
):
    """Own chat/generation/tool usage stats. Same shape as admin /usage drill-down."""
    since_dt, until_dt = _parse_since_until(since, until)
    data = await usage_stats.get_user_usage(db, user['user_id'], since=since_dt, until=until_dt)
    return {'user_id': user['user_id'], 'since': since or '', 'until': until or '', 'usage': data}


@router.get('/generations')
@limiter.limit('60/minute')
async def my_generations(
    request: Request,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """Own recent generations (results) — the "我产生的结果" view.

    Equivalent to GET /api/generations but with a different shape (preview,
    tokens) tailored for a dashboard list rather than the full history view.
    """
    items = await usage_stats.list_user_generations(db, user['user_id'], limit=limit, offset=offset)
    return {'user_id': user['user_id'], 'count': len(items), 'items': items}
