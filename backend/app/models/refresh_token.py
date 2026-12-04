"""2026-05-08 Phase D (Bug #3+#5+#6): Refresh token 持久化表.

为什么不用纯 JWT 风格 refresh:
  refresh token 必须能在服务端 revoke (用户 logout / 密码修改 / 检测到 reuse).
  纯 JWT 无服务端状态, 短 TTL access 还能等过期, 长 TTL refresh 没法主动失效.
  按 OWASP 2026 OAuth2 cheat sheet, refresh token 必须是有状态的 (DB-backed).

Reuse detection (核心安全特性):
  rotate 时把旧 jti.revoked=True + 设 replaced_by=新 jti.
  如果攻击者拿到旧 cookie 后已被合法 client rotate, 攻击者用旧 cookie 调
  /refresh 时, 服务端检查 jti 已 revoked + replaced_by!=NULL → 判定 reuse,
  立即把整个 chain 全 revoke (revoke_chain), 强制用户重登.
  这是 auth0/Curity 等推荐的"reuse detection"模式.
"""
from sqlalchemy import Column, Integer, String, DateTime, Boolean, ForeignKey
from sqlalchemy.sql import func
from ..database import Base


class RefreshToken(Base):
    __tablename__ = 'refresh_tokens'

    id = Column(Integer, primary_key=True, autoincrement=True)
    user_id = Column(Integer, ForeignKey('users.id'), nullable=False, index=True)
    # jti = JWT ID. 32 字节 token_urlsafe → 43 字符. String(64) 留余量.
    jti = Column(String(64), unique=True, nullable=False, index=True)
    issued_at = Column(DateTime, server_default=func.now(), nullable=False)
    expires_at = Column(DateTime, nullable=False, index=True)
    # 主动撤销 (logout / rotate 后旧的 / reuse detection 触发的链全清)
    revoked = Column(Boolean, default=False, nullable=False)
    # 这个 token rotate 后产生的新 jti — 用于 reuse detection 判断"旧 token 又被使用"
    replaced_by = Column(String(64), nullable=True)
    last_used_at = Column(DateTime, nullable=True)
