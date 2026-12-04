import secrets
from datetime import datetime, timedelta, timezone
from typing import NamedTuple
from passlib.context import CryptContext
from jose import jwt, JWTError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from ..config import (
    JWT_SECRET, JWT_ALGORITHM, JWT_EXPIRE_MINUTES,
    JWT_ACCESS_EXPIRE_MINUTES, JWT_REFRESH_EXPIRE_DAYS,
)
from ..models.user import User
from ..models.refresh_token import RefreshToken


# P1 fix per 2026-04-27: caller 只需要 id/username/role 这几个 scalar 字段做
# JWT, 但拿 ORM 实例会被 SQLAlchemy 的 expire/refresh 机制坑 (rollback 一发,
# 属性进入 expired 状态, 再访问需要 async greenlet, sync 调用方 500). 用
# NamedTuple 把这层耦合切断 — auth_service 在 async 里读完字段, caller 拿
# 纯 Python tuple, 跟 DB session 无关.
class AuthedUser(NamedTuple):
    id: int
    username: str
    role: str

pwd_ctx = CryptContext(schemes=['bcrypt'], deprecated='auto')

def hash_password(password: str) -> str:
    return pwd_ctx.hash(password)

def verify_password(plain: str, hashed: str) -> bool:
    return pwd_ctx.verify(plain, hashed)

def create_token(user_id: int, username: str, role: str) -> str:
    expire = datetime.now(timezone.utc) + timedelta(minutes=JWT_EXPIRE_MINUTES)
    payload = {'sub': str(user_id), 'username': username, 'role': role, 'exp': expire}
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)

def decode_token(token: str) -> dict | None:
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return payload
    except JWTError:
        return None

async def get_user_by_name(db: AsyncSession, username: str) -> User | None:
    result = await db.execute(select(User).where(User.username == username))
    return result.scalar_one_or_none()

async def authenticate_user(db: AsyncSession, username: str, password: str) -> AuthedUser | None:
    user = await get_user_by_name(db, username)
    if not user or not verify_password(password, user.password_hash):
        return None
    # P1 fix per 2026-04 audit: 禁用账号 (is_active=False) 必须无法登录,
    # 否则 admin 想关停一个账号还得重置密码,实际操作里完全失效。
    # 按"账号或密码错误"对外含糊回应即可,避免暴露用户存在性。
    if not user.is_active:
        return None
    # P1 fix per 2026-04-27: 在 try 之前快照 scalar 字段. 下面的 last_login update
    # 一旦失败 + rollback, ORM expire 会让 user.id / user.username / user.role 在
    # sync 上下文里变成 "lazy refresh on access" → caller (sync create_token) 触发
    # 时找不到 async greenlet 直接 MissingGreenlet 500. 提前快照到 NamedTuple 后,
    # caller 拿到的是纯 Python value, 跟 ORM lifecycle 解耦.
    snapshot = AuthedUser(id=user.id, username=user.username, role=user.role)
    # P0 fix per 2026-04-26: last_login 是审计字段, 失败不能阻塞 login 成功.
    # SQLite 多并发写时, 即便 WAL + busy_timeout=30s 也偶发 OperationalError
    # (write lock thrashing). 用户的"账号密码对了能登录"是核心契约, 而 last_login
    # 失败最多影响 admin 看上次登录时间, 用 try/except 兜住, 不抛.
    try:
        await db.execute(update(User).where(User.id == snapshot.id).values(last_login=datetime.now(timezone.utc)))
        await db.commit()
    except Exception as e:
        # rollback 让本 session 干净, 否则后续在同 session 上的查询会带 dirty state
        try: await db.rollback()
        except Exception: pass
        import sys as _sys
        print(f'[auth] last_login update failed (login 仍成功): {type(e).__name__}: {str(e)[:120]}', file=_sys.stderr)
    return snapshot

async def create_user(db: AsyncSession, username: str, password: str, role: str = 'user') -> User:
    user = User(username=username, password_hash=hash_password(password), role=role)
    db.add(user)
    await db.commit()
    await db.refresh(user)
    return user


# 2026-05-08 Phase D (Bug #3+#5+#6): Access + Refresh token 双 token 体系.


class TokenPair(NamedTuple):
    """登录/刷新成功后给 caller 的双 token 包."""
    access_token: str
    refresh_token: str
    refresh_expires_at: datetime


def _new_jti() -> str:
    """43 字符 url-safe random — 256 bit 熵."""
    return secrets.token_urlsafe(32)


def create_access_token(user_id: int, username: str, role: str) -> str:
    """短 TTL access token (15min default). 含 jti 便于未来扩展 revocation."""
    now = datetime.now(timezone.utc)
    payload = {
        'sub': str(user_id),
        'username': username,
        'role': role,
        'jti': _new_jti(),
        'iat': int(now.timestamp()),
        'typ': 'access',
        'exp': now + timedelta(minutes=JWT_ACCESS_EXPIRE_MINUTES),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


async def create_refresh_token(db: AsyncSession, user_id: int) -> tuple[str, datetime]:
    """长 TTL refresh token (7day). DB insert + JWT 双层. 返回 (token_str, expires_at)."""
    now = datetime.now(timezone.utc)
    jti = _new_jti()
    expires_at = now + timedelta(days=JWT_REFRESH_EXPIRE_DAYS)
    payload = {
        'sub': str(user_id),
        'jti': jti,
        'iat': int(now.timestamp()),
        'typ': 'refresh',
        'exp': expires_at,
    }
    token_str = jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)
    db.add(RefreshToken(
        user_id=user_id,
        jti=jti,
        issued_at=now.replace(tzinfo=None),
        expires_at=expires_at.replace(tzinfo=None),
        revoked=False,
        replaced_by=None,
        last_used_at=None,
    ))
    await db.commit()
    return token_str, expires_at


def decode_refresh_token(token: str) -> dict | None:
    """验签 + typ='refresh' 检查. 失败返回 None."""
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except JWTError:
        return None
    if payload.get('typ') != 'refresh':
        return None
    return payload


async def rotate_refresh_token(
    db: AsyncSession, old_jti: str
) -> TokenPair | None:
    """Rotate: 检查 jti 未撤销/过期 → revoke 旧 + 创新 chain.

    Reuse detection: 如果 old_jti 已 revoked 且 replaced_by 非空 → 攻击者重用,
    把整条 chain 全 revoke 并返回 None.
    """
    result = await db.execute(select(RefreshToken).where(RefreshToken.jti == old_jti))
    rec = result.scalar_one_or_none()
    if rec is None:
        return None

    now = datetime.now(timezone.utc)
    now_naive = now.replace(tzinfo=None)
    if rec.expires_at < now_naive:
        return None

    if rec.revoked:
        # 2026-05-20 Fix: 允许短时间内的重复调用 (grace period).
        # React StrictMode 双挂载, 页面刷新或多标签并发请求极易在毫秒级内重用旧的 refresh token.
        # 如果 rec.last_used_at 在 15 秒内, 我们认为这是合法的并发竞态/刷新, 而非恶意的 token 重用.
        # 我们返回一个全新的旋转对, 避免强制登出用户.
        if rec.last_used_at and (now_naive - rec.last_used_at).total_seconds() < 15:
            user_result = await db.execute(select(User).where(User.id == rec.user_id))
            user = user_result.scalar_one_or_none()
            if user is not None and user.is_active:
                new_jti = _new_jti()
                new_expires_at = now + timedelta(days=JWT_REFRESH_EXPIRE_DAYS)
                new_payload = {
                    'sub': str(user.id),
                    'jti': new_jti,
                    'iat': int(now.timestamp()),
                    'typ': 'refresh',
                    'exp': new_expires_at,
                }
                new_refresh_str = jwt.encode(new_payload, JWT_SECRET, algorithm=JWT_ALGORITHM)

                # 撤销上一个短暂生成的 token (防止多重分支)
                if rec.replaced_by:
                    await db.execute(
                        update(RefreshToken).where(RefreshToken.jti == rec.replaced_by).values(revoked=True)
                    )

                rec.replaced_by = new_jti
                rec.last_used_at = now_naive

                db.add(RefreshToken(
                    user_id=user.id,
                    jti=new_jti,
                    issued_at=now_naive,
                    expires_at=new_expires_at.replace(tzinfo=None),
                    revoked=False,
                    replaced_by=None,
                    last_used_at=None,
                ))
                await db.commit()

                new_access = create_access_token(user.id, user.username, user.role)
                return TokenPair(
                    access_token=new_access,
                    refresh_token=new_refresh_str,
                    refresh_expires_at=new_expires_at,
                )

        if rec.replaced_by:
            await _revoke_chain(db, rec.replaced_by)
        return None

    user_result = await db.execute(select(User).where(User.id == rec.user_id))
    user = user_result.scalar_one_or_none()
    if user is None or not user.is_active:
        return None

    new_jti = _new_jti()
    new_expires_at = now + timedelta(days=JWT_REFRESH_EXPIRE_DAYS)
    new_payload = {
        'sub': str(user.id),
        'jti': new_jti,
        'iat': int(now.timestamp()),
        'typ': 'refresh',
        'exp': new_expires_at,
    }
    new_refresh_str = jwt.encode(new_payload, JWT_SECRET, algorithm=JWT_ALGORITHM)

    rec.revoked = True
    rec.replaced_by = new_jti
    rec.last_used_at = now_naive

    db.add(RefreshToken(
        user_id=user.id,
        jti=new_jti,
        issued_at=now_naive,
        expires_at=new_expires_at.replace(tzinfo=None),
        revoked=False,
        replaced_by=None,
        last_used_at=None,
    ))
    await db.commit()

    new_access = create_access_token(user.id, user.username, user.role)
    return TokenPair(
        access_token=new_access,
        refresh_token=new_refresh_str,
        refresh_expires_at=new_expires_at,
    )


async def revoke_refresh_token(db: AsyncSession, jti: str) -> None:
    """主动撤销 (logout). 单 token 标 revoked=True, 不动 chain."""
    await db.execute(
        update(RefreshToken).where(RefreshToken.jti == jti).values(revoked=True)
    )
    await db.commit()


async def _revoke_chain(db: AsyncSession, start_jti: str, max_depth: int = 32) -> None:
    """顺着 replaced_by 链把所有后继 token 都 revoke."""
    current = start_jti
    depth = 0
    while current and depth < max_depth:
        result = await db.execute(select(RefreshToken).where(RefreshToken.jti == current))
        rec = result.scalar_one_or_none()
        if rec is None:
            break
        if not rec.revoked:
            rec.revoked = True
        nxt = rec.replaced_by
        depth += 1
        current = nxt
    await db.commit()
