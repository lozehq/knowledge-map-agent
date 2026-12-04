from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Index, Integer, String, Text
from sqlalchemy.sql import func

from ..database import Base


class ToolExecutionLog(Base):
    __tablename__ = 'tool_execution_logs'

    id = Column(Integer, primary_key=True, autoincrement=True)
    session_id = Column(Integer, ForeignKey('chat_sessions.id', ondelete='CASCADE'), nullable=False, index=True)
    assistant_message_id = Column(Integer, ForeignKey('chat_messages.id', ondelete='SET NULL'), nullable=True, index=True)
    round_index = Column(Integer, nullable=False, default=0)
    tool_call_id = Column(String(120), nullable=False, default='')
    tool_name = Column(String(80), nullable=False, index=True)
    args_json = Column(Text, nullable=False, default='{}')
    result_json = Column(Text, nullable=True)
    success = Column(Boolean, nullable=False, default=False, index=True)
    error_msg = Column(String(500), nullable=True)
    duration_ms = Column(Integer, nullable=False, default=0)
    started_at = Column(DateTime, nullable=False)
    completed_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)


Index('ix_tool_execution_session_created', ToolExecutionLog.session_id, ToolExecutionLog.created_at)
