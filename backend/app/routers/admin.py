"""Admin user-management + usage-dashboard router.

All endpoints require `role='admin'` via the existing `require_admin` Depends.
The endpoints are deliberately small and orthogonal — no business logic here
beyond input validation; aggregation lives in `services/usage_stats.py`,
user CRUD primitives live in `services/auth_service.py`.

Safety invariants enforced in-router:
  - Admin cannot disable / demote themselves (lockout protection)
  - Cannot demote the last remaining admin to a non-admin role
  - Username must match the same charset as login (alphanumeric + dot/underscore/dash, 3–50 chars)
"""
import re
from datetime import datetime
from fastapi import APIRouter, Depends, HTTPException, Request, Query
from pydantic import BaseModel, Field
from sqlalchemy import select, func, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..middleware.auth import require_admin, _cache_invalidate
from ..models.user import User
from ..services.auth_service import create_user as create_user_service, hash_password
from ..services.rate_limit import limiter
from ..services import usage_stats

router = APIRouter(prefix='/api/admin', tags=['管理后台'])


# ─── Pydantic request schemas ─────────────────────────────────────────────

_USERNAME_RE = re.compile(r'^[a-zA-Z0-9._-]{3,50}$')
_VALID_ROLES = {'admin', 'user'}


class CreateUserIn(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=6, max_length=128)
    role: str = Field('user')
    is_active: bool = Field(True)


class UpdateUserIn(BaseModel):
    role: str | None = None
    is_active: bool | None = None
    password: str | None = Field(None, min_length=6, max_length=128)


# ─── Helpers ──────────────────────────────────────────────────────────────

def _user_to_dict(u: User) -> dict:
    return {
        'id': u.id,
        'username': u.username,
        'role': u.role,
        'is_active': bool(u.is_active),
        'created_at': str(u.created_at) if u.created_at else '',
        'last_login': str(u.last_login) if u.last_login else '',
    }


async def _count_active_admins(db: AsyncSession) -> int:
    cnt = (await db.execute(
        select(func.count(User.id)).where(
            User.role == 'admin', User.is_active == True  # noqa: E712
        )
    )).scalar_one()
    return int(cnt or 0)


def _parse_since_until(since: str | None, until: str | None) -> tuple[datetime | None, datetime | None]:
    """Accept ISO 8601 strings; return (since_dt, until_dt) or (None, None)."""
    def _p(v):
        if not v:
            return None
        try:
            # Trim trailing Z to make fromisoformat happy in py 3.11+
            return datetime.fromisoformat(v.rstrip('Z'))
        except ValueError:
            raise HTTPException(status_code=400, detail=f'非法日期格式: {v}; 期望 ISO 8601')
    return _p(since), _p(until)


# ─── User CRUD ────────────────────────────────────────────────────────────

@router.get('/users')
@limiter.limit('60/minute')
async def list_users(
    request: Request,
    admin=Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    include_inactive: bool = Query(True, description='默认返回 inactive 用户 (admin 视角需要看到全部)'),
):
    """List all users. Default returns active+inactive; set include_inactive=false to hide disabled."""
    stmt = select(User).order_by(User.id.asc())
    if not include_inactive:
        stmt = stmt.where(User.is_active == True)  # noqa: E712
    rows = (await db.execute(stmt)).scalars().all()
    return {'count': len(rows), 'items': [_user_to_dict(u) for u in rows]}


@router.get('/users/{user_id}')
@limiter.limit('120/minute')
async def get_user(
    request: Request,
    user_id: int,
    admin=Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    u = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if u is None:
        raise HTTPException(status_code=404, detail='用户不存在')
    return _user_to_dict(u)


@router.post('/users')
@limiter.limit('20/minute')
async def create_user(
    request: Request,
    body: CreateUserIn,
    admin=Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Admin-side user creation. Activates immediately by default (vs self-registration which creates inactive)."""
    if not _USERNAME_RE.match(body.username):
        raise HTTPException(status_code=400, detail='用户名只能含字母数字 . _ - 且 3-50 字符')
    if body.role not in _VALID_ROLES:
        raise HTTPException(status_code=400, detail=f'role 必须是 {_VALID_ROLES} 之一')
    existing = (await db.execute(select(User).where(User.username == body.username))).scalar_one_or_none()
    if existing is not None:
        raise HTTPException(status_code=409, detail='用户名已存在')

    user = await create_user_service(db, body.username, body.password, role=body.role)
    # create_user_service defaults is_active=True; only flip if admin explicitly disabled at creation time
    if not body.is_active:
        await db.execute(update(User).where(User.id == user.id).values(is_active=False))
        await db.commit()
        await db.refresh(user)
    return _user_to_dict(user)


@router.put('/users/{user_id}')
@limiter.limit('30/minute')
async def update_user(
    request: Request,
    user_id: int,
    body: UpdateUserIn,
    admin=Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Partial update: role / is_active / password. Enforces lockout safety."""
    u = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if u is None:
        raise HTTPException(status_code=404, detail='用户不存在')

    # Lockout safety: prevent self-disabling and last-admin-demotion.
    is_self = (admin['user_id'] == user_id)
    if body.is_active is False and is_self:
        raise HTTPException(status_code=400, detail='不能禁用自己的账号')

    if body.role is not None:
        if body.role not in _VALID_ROLES:
            raise HTTPException(status_code=400, detail=f'role 必须是 {_VALID_ROLES} 之一')
        # If demoting an admin → check there's at least one other active admin left.
        if u.role == 'admin' and body.role != 'admin':
            active_admins = await _count_active_admins(db)
            if active_admins <= 1:
                raise HTTPException(status_code=400, detail='系统至少要保留一个活跃的管理员，不能降权该用户')
        if is_self and body.role != 'admin':
            # extra guard — even if other admins exist, prevent the current
            # admin from removing their own admin role in the same call
            raise HTTPException(status_code=400, detail='不能取消自己的 admin 角色，请让其他管理员操作')

    values: dict = {}
    if body.role is not None:
        values['role'] = body.role
    if body.is_active is not None:
        values['is_active'] = bool(body.is_active)
    if body.password is not None:
        values['password_hash'] = hash_password(body.password)

    if values:
        await db.execute(update(User).where(User.id == user_id).values(**values))
        await db.commit()
        # Invalidate the role/is_active cache so the change takes effect immediately
        # instead of waiting up to 60s for the TTLCache entry to expire.
        _cache_invalidate(user_id)
        u = (await db.execute(select(User).where(User.id == user_id))).scalar_one()
    return _user_to_dict(u)


@router.delete('/users/{user_id}')
@limiter.limit('20/minute')
async def disable_user(
    request: Request,
    user_id: int,
    admin=Depends(require_admin),
    db: AsyncSession = Depends(get_db),
):
    """Soft delete: flip is_active=False. We never hard-delete users because
    they're referenced by chat_sessions / generations / tool_execution_logs
    via FK; a hard delete would cascade and lose audit history.
    """
    u = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if u is None:
        raise HTTPException(status_code=404, detail='用户不存在')
    if admin['user_id'] == user_id:
        raise HTTPException(status_code=400, detail='不能禁用自己的账号')
    if u.role == 'admin':
        # Last-admin guard — same as PUT path.
        active_admins = await _count_active_admins(db)
        if active_admins <= 1:
            raise HTTPException(status_code=400, detail='系统至少要保留一个活跃的管理员')

    await db.execute(update(User).where(User.id == user_id).values(is_active=False))
    await db.commit()
    _cache_invalidate(user_id)
    return {'ok': True, 'user_id': user_id, 'is_active': False}


# ─── Usage dashboard ──────────────────────────────────────────────────────

@router.get('/usage')
@limiter.limit('30/minute')
async def aggregate_usage(
    request: Request,
    admin=Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    since: str | None = Query(None, description='ISO 8601 起始时间 (含)'),
    until: str | None = Query(None, description='ISO 8601 截止时间 (含)'),
):
    """Per-user usage summary table. One row per user.

    Returns {since, until, count, items: [<per-user summary>]}.
    Items shape: see services/usage_stats.list_all_users_summary.
    """
    since_dt, until_dt = _parse_since_until(since, until)
    items = await usage_stats.list_all_users_summary(db, since=since_dt, until=until_dt)
    return {
        'since': since or '',
        'until': until or '',
        'count': len(items),
        'items': items,
    }


@router.get('/users/{user_id}/usage')
@limiter.limit('60/minute')
async def user_usage_detail(
    request: Request,
    user_id: int,
    admin=Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    since: str | None = None,
    until: str | None = None,
):
    """Drill-down: full usage breakdown for one user (chat/generations/tools)."""
    u = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if u is None:
        raise HTTPException(status_code=404, detail='用户不存在')
    since_dt, until_dt = _parse_since_until(since, until)
    data = await usage_stats.get_user_usage(db, user_id, since=since_dt, until=until_dt)
    return {'user': _user_to_dict(u), 'since': since or '', 'until': until or '', 'usage': data}


@router.get('/users/{user_id}/generations')
@limiter.limit('60/minute')
async def user_generations(
    request: Request,
    user_id: int,
    admin=Depends(require_admin),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
):
    """List recent generations (results) for one user — the "他产生的结果" view."""
    u = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if u is None:
        raise HTTPException(status_code=404, detail='用户不存在')
    items = await usage_stats.list_user_generations(db, user_id, limit=limit, offset=offset)
    return {'user_id': user_id, 'count': len(items), 'items': items}
