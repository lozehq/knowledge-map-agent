from fastapi import Request, HTTPException, Depends
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from ..database import get_db
from ..models.user import User
from ..services.auth_service import decode_token

security = HTTPBearer(auto_error=False)


# P1 fix per 2026-04 audit:
#   原来 get_current_user 只解 JWT,不回查数据库。后果:
#     1. admin 把 is_active 设 False 后,用户已签发的 token 仍能继续用直到过期。
#     2. 删除用户后,旧 token 仍能调 /api/auth/me 等接口。
#   现在每个请求都校验 user 存在 + is_active=True。
#
# 性能取舍:每个请求都查 DB 在小型部署里 OK(SQLite + 个位数 QPS),但为了避免
# 高频接口(如 /api/chat/send 流式推送途中的子请求)反复查,加一个 60s TTL
# 的进程内缓存。缓存 key 是 user_id,值是 (is_active, role, username, expire_ts)。
# is_active=False 不进缓存(立即生效),is_active=True 缓存 60s。
#
# 这意味着禁用一个用户最多 60s 后该用户的所有请求才会被拒。可以接受,因为
# 攻击窗口本来就最多到 token 自然过期。要求立即失效的场景(密码泄漏、内部
# 处分)运维要重启进程清空缓存,这是 acceptable trade-off。
# 2026-05-08 P1 fix (Bug #8): 把无界 dict 换成 cachetools.TTLCache.
# 原版: dict[int, ...] 没有容量上限. 60s TTL 是 lazy 过期 (只有访问命中 entry 才清),
# 热点用户场景下 dict 增长无界, 1 万活跃用户 × 几十字节 = 短期几 MB, 长期不可预测.
# 新版: TTLCache 按 ttl 自动过期 + maxsize 满了 LRU 淘汰. cachetools 7.x 是
# pure-Python, 在 venv 已是 transitive dep (httpx 等).
from cachetools import TTLCache

_USER_CACHE: TTLCache = TTLCache(maxsize=10000, ttl=60)


def _cache_get(user_id: int) -> tuple[bool, str, str] | None:
    return _USER_CACHE.get(user_id)


def _cache_put(user_id: int, is_active: bool, role: str, username: str) -> None:
    if not is_active:
        # 不缓存失效用户 — 让 admin 一旦 re-enable 立即生效。
        _USER_CACHE.pop(user_id, None)
        return
    _USER_CACHE[user_id] = (is_active, role, username)


def _cache_invalidate(user_id: int) -> None:
    _USER_CACHE.pop(user_id, None)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db),
):
    if not credentials:
        raise HTTPException(status_code=401, detail='未登录')
    payload = decode_token(credentials.credentials)
    if not payload:
        raise HTTPException(status_code=401, detail='登录已过期，请重新登录')
    # Defensive: a signed-but-incomplete JWT (wrong shape or missing fields)
    # would otherwise raise KeyError / ValueError and 500 — respond 401 instead.
    try:
        user_id = int(payload['sub'])
        username_in_token = payload['username']
        role_in_token = payload['role']
    except (KeyError, TypeError, ValueError):
        raise HTTPException(status_code=401, detail='Token 载荷异常，请重新登录')

    # P1 fix per 2026-04 audit: 验证用户当下仍存在且未被禁用。
    cached = _cache_get(user_id)
    if cached is not None:
        is_active, role, username = cached
        if not is_active:
            raise HTTPException(status_code=401, detail='账号已被禁用')
        return {'user_id': user_id, 'username': username, 'role': role}

    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=401, detail='账号不存在')
    if not user.is_active:
        # 不缓存,让 re-enable 立即生效
        raise HTTPException(status_code=401, detail='账号已被禁用')

    _cache_put(user_id, True, user.role, user.username)
    # 以 DB 中的 role/username 为准 — token 里的可能在 admin 改角色后过时
    return {'user_id': user_id, 'username': user.username, 'role': user.role}


async def require_admin(user=Depends(get_current_user)):
    if user['role'] != 'admin':
        raise HTTPException(status_code=403, detail='需要管理员权限')
    return user


async def optional_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db),
):
    if not credentials:
        return None
    payload = decode_token(credentials.credentials)
    if not payload:
        return None
    try:
        user_id = int(payload['sub'])
    except (KeyError, TypeError, ValueError):
        return None
    # P1 fix per 2026-04 audit: optional 路径同样查 is_active,否则禁用用户在
    # "可选认证" 接口上仍被当作已登录。
    cached = _cache_get(user_id)
    if cached is not None:
        is_active, role, username = cached
        if not is_active:
            return None
        return {'user_id': user_id, 'username': username, 'role': role}

    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()
    if user is None or not user.is_active:
        return None
    _cache_put(user_id, True, user.role, user.username)
    return {'user_id': user_id, 'username': user.username, 'role': user.role}
