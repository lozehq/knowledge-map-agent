from sqlalchemy import Column, DateTime, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.sql import func

from ..database import Base


class ToolHealth(Base):
    __tablename__ = 'tool_health'

    id = Column(Integer, primary_key=True, autoincrement=True)
    tool_name = Column(String(80), nullable=False, unique=True, index=True)
    success_count = Column(Integer, nullable=False, default=0)
    failure_count = Column(Integer, nullable=False, default=0)
    success_rate = Column(Integer, nullable=False, default=0)
    consecutive_failures = Column(Integer, nullable=False, default=0)
    circuit_status = Column(String(16), nullable=False, default='closed', index=True)
    opened_until = Column(DateTime, nullable=True)
    last_error = Column(String(500), nullable=False, default='')
    last_success_at = Column(DateTime, nullable=True)
    last_failure_at = Column(DateTime, nullable=True)
    avg_latency_ms = Column(Integer, nullable=False, default=0)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)


class ToolResultCache(Base):
    __tablename__ = 'tool_result_cache'

    id = Column(Integer, primary_key=True, autoincrement=True)
    tool_name = Column(String(80), nullable=False, index=True)
    args_hash = Column(String(64), nullable=False)
    args_json = Column(Text, nullable=False, default='{}')
    result_json = Column(Text, nullable=False, default='{}')
    success_count = Column(Integer, nullable=False, default=1)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)
    last_used_at = Column(DateTime, nullable=True)

    __table_args__ = (
        # M4 (2026-05-08): UniqueConstraint 在 SQLite 里自动产生 sqlite_autoindex_tool_result_cache_1.
        # 历史 _SQLITE_INDEX_MIGRATIONS 又额外创建了 ix_tool_result_cache_key (相同列 unique INDEX),
        # 形成 redundant pair — 双倍写入成本. M4 migration drop redundant ix_*, 只留 UniqueConstraint.
        UniqueConstraint('tool_name', 'args_hash', name='uq_tool_result_cache_key'),
        Index('ix_tool_result_cache_tool_updated', 'tool_name', 'updated_at'),
    )
