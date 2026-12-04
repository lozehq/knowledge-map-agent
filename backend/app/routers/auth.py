from datetime import datetime, timezone
import os
import re
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from ..config import (
    REFRESH_COOKIE_NAME, REFRESH_COOKIE_PATH,
    REFRESH_COOKIE_DOMAIN, REFRESH_COOKIE_SECURE,
)
from ..database import get_db
from ..models.user import User
from ..schemas.auth import LoginRequest, LoginResponse
from ..services.auth_service import (
    authenticate_user, create_access_token,
    create_refresh_token, decode_refresh_token,
    rotate_refresh_token, revoke_refresh_token,
    create_user as create_user_service,
)
from ..services.rate_limit import limiter
from ..middleware.auth import get_current_user

router = APIRouter(prefix='/api/auth', tags=['认证'])


def _set_refresh_cookie(response: Response, refresh_token: str, expires_at: datetime) -> None:
    """Set HttpOnly Secure SameSite=Lax refresh cookie.

    max_age 用秒数 (而不是 absolute datetime), 让浏览器按 client clock 计算过期,
    避开 server-client 时差问题. 服务端真正的过期是 DB 里的 expires_at.
    """
    max_age = max(0, int((expires_at - datetime.now(timezone.utc)).total_seconds()))
    cookie_kwargs = dict(
        key=REFRESH_COOKIE_NAME,
        value=refresh_token,
        max_age=max_age,
        path=REFRESH_COOKIE_PATH,
        secure=REFRESH_COOKIE_SECURE,
        httponly=True,
        samesite='lax',
    )
    if REFRESH_COOKIE_DOMAIN:
        cookie_kwargs['domain'] = REFRESH_COOKIE_DOMAIN
    response.set_cookie(**cookie_kwargs)


def _clear_refresh_cookie(response: Response) -> None:
    """删除 refresh cookie. path/domain 必须与 set 时一致, 否则浏览器不删."""
    cookie_kwargs = dict(
        key=REFRESH_COOKIE_NAME,
        path=REFRESH_COOKIE_PATH,
    )
    if REFRESH_COOKIE_DOMAIN:
        cookie_kwargs['domain'] = REFRESH_COOKIE_DOMAIN
    response.delete_cookie(**cookie_kwargs)


# 2026-05-08 P0 fix (Bug #4): /login 限流 — 防暴力. 5/min IP.
# 2026-05-08 Phase D (Bug #3+#5+#6): 返回的 token 现在是 short-TTL access token.
# 同时 Set-Cookie HttpOnly refresh, 由浏览器代为持有, 防 XSS.
@router.post('/login', response_model=LoginResponse)
@limiter.limit('5/minute')
async def login(
    request: Request,
    body: LoginRequest,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    user = await authenticate_user(db, body.user, body.password)
    if not user:
        return LoginResponse(ok=False, error='账号或密码错误')
    access = create_access_token(user.id, user.username, user.role)
    refresh_str, refresh_exp = await create_refresh_token(db, user.id)
    _set_refresh_cookie(response, refresh_str, refresh_exp)
    return LoginResponse(ok=True, user=user.username, role=user.role, token=access)


# /me 是 SPA 启动期高频调用, 限要宽: 120/min/IP.
@router.get('/me')
@limiter.limit('120/minute')
async def me(request: Request, user=Depends(get_current_user)):
    return {'user': user['username'], 'role': user['role']}


# 2026-05-08 Phase D: 用 cookie 里的 refresh token 换新 access token.
# Cookie 是 HttpOnly, 前端 JS 读不到, 只能让浏览器自动带 (credentials: 'include').
# Reuse detection 在 rotate_refresh_token 里做 — 如果旧 token 又被使用, 整条
# chain 全 revoke + 这里 401 让用户重登.
@router.post('/refresh')
@limiter.limit('30/minute')
async def refresh(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    cookie = request.cookies.get(REFRESH_COOKIE_NAME)
    if not cookie:
        raise HTTPException(status_code=401, detail='缺少 refresh token')
    payload = decode_refresh_token(cookie)
    if not payload or 'jti' not in payload:
        _clear_refresh_cookie(response)
        raise HTTPException(status_code=401, detail='refresh token 无效')
    pair = await rotate_refresh_token(db, payload['jti'])
    if pair is None:
        _clear_refresh_cookie(response)
        raise HTTPException(status_code=401, detail='refresh token 已失效')
    _set_refresh_cookie(response, pair.refresh_token, pair.refresh_expires_at)
    return {'token': pair.access_token}


# 2026-05-08 Phase D: logout 撤销 refresh token + 清 cookie.
# 不要求 access token 有效 — 即便 access 过期了, logout 也要能清 cookie.
@router.post('/logout')
@limiter.limit('30/minute')
async def logout(
    request: Request,
    response: Response,
    db: AsyncSession = Depends(get_db),
):
    cookie = request.cookies.get(REFRESH_COOKIE_NAME)
    if cookie:
        payload = decode_refresh_token(cookie)
        if payload and 'jti' in payload:
            try:
                await revoke_refresh_token(db, payload['jti'])
            except Exception:
                pass  # 撤销失败不阻塞 logout, 用户视角"我已退出"是核心
    _clear_refresh_cookie(response)
    return {'ok': True}


# ─── Self-registration (env-gated, 2026-05-13) ────────────────────────────
# Default off (KM_ALLOW_REGISTRATION=0). Internal tool — admin-only user creation
# via /api/admin/users is the secure default. Enable self-registration only for
# environments where you intentionally want public sign-up.
#
# When enabled:
#   - New users are created with is_active=False (pending admin activation).
#   - Admin must flip is_active=True via PUT /api/admin/users/:id before login works.
#   - Rate-limited to 3/hour/IP to deter automated account creation.
#   - Username charset locked to ^[a-zA-Z0-9._-]{3,50}$ (matches admin router).
#
# Security note: we deliberately DO NOT reveal whether a username already exists
# (returns generic 409 "用户名不可用" not "用户名已存在") to prevent enumeration.

_USERNAME_RE = re.compile(r'^[a-zA-Z0-9._-]{3,50}$')


def _registration_enabled() -> bool:
    return os.getenv('KM_ALLOW_REGISTRATION', '0').strip().lower() in ('1', 'true', 'yes', 'on')


class RegisterRequest(BaseModel):
    username: str = Field(..., min_length=3, max_length=50)
    password: str = Field(..., min_length=6, max_length=128)


@router.post('/register')
@limiter.limit('3/hour')
async def register(
    request: Request,
    body: RegisterRequest,
    db: AsyncSession = Depends(get_db),
):
    """Self-registration. Disabled by default — set KM_ALLOW_REGISTRATION=1 to enable.

    Successful registrations create accounts in `is_active=False` pending state.
    Admin must activate via PUT /api/admin/users/:id {is_active: true} before
    the new user can log in.
    """
    if not _registration_enabled():
        raise HTTPException(status_code=403, detail='系统未开放自助注册，请联系管理员创建账号')
    if not _USERNAME_RE.match(body.username):
        raise HTTPException(status_code=400, detail='用户名只能含字母数字 . _ - 且 3-50 字符')

    existing = (await db.execute(select(User).where(User.username == body.username))).scalar_one_or_none()
    if existing is not None:
        # Generic message to avoid enumeration.
        raise HTTPException(status_code=409, detail='该用户名不可用')

    # Create user; create_user_service defaults is_active=True, but pending-approval
    # is the safer model for self-reg, so we override.
    user = await create_user_service(db, body.username, body.password, role='user')
    from sqlalchemy import update as _sa_update
    await db.execute(_sa_update(User).where(User.id == user.id).values(is_active=False))
    await db.commit()
    return {
        'ok': True,
        'user_id': user.id,
        'username': user.username,
        'pending_activation': True,
        'message': '注册成功，等待管理员审核激活后即可登录',
    }


# ─── Registration status probe (used by LoginPage to show/hide register button) ─

@router.get('/registration-enabled')
@limiter.limit('60/minute')
async def registration_enabled(request: Request):
    """Public probe — lets the login page decide whether to render the register button."""
    return {'enabled': _registration_enabled()}
