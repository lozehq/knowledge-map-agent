from sqlalchemy import Boolean, Column, DateTime, Index, Integer, String, UniqueConstraint
from sqlalchemy.sql import func

from ..database import Base


class ModelHealth(Base):
    __tablename__ = 'model_health'

    id = Column(Integer, primary_key=True, autoincrement=True)
    source_idx = Column(Integer, nullable=False, index=True)
    source_name = Column(String(120), nullable=False, default='')
    model = Column(String(240), nullable=False, index=True)
    chat_ok = Column(Boolean, nullable=True)
    tool_calls_ok = Column(Boolean, nullable=True)
    embedding_ok = Column(Boolean, nullable=True)
    chat_latency_ms = Column(Integer, nullable=True)
    tool_latency_ms = Column(Integer, nullable=True)
    embedding_latency_ms = Column(Integer, nullable=True)
    chat_error = Column(String(500), nullable=False, default='')
    tool_error = Column(String(500), nullable=False, default='')
    embedding_error = Column(String(500), nullable=False, default='')
    last_error = Column(String(500), nullable=False, default='')
    last_checked_at = Column(DateTime, server_default=func.now(), nullable=False)
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint('source_idx', 'model', name='uq_model_health_source_model'),
        Index('ix_model_health_source_name_model', 'source_name', 'model'),
        Index('ix_model_health_checked', 'last_checked_at'),
    )
