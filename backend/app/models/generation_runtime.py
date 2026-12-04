"""Durable runtime state for background generation jobs.

These tables intentionally sit beside, not inside, the user-facing
`generations` snapshot. `GenerationCheckpoint` stores resumable loop state;
`GenerationTraceEvent` stores append-only operational spans/events for audit
and debugging.
"""
from sqlalchemy import Column, DateTime, ForeignKey, Index, Integer, String, Text, UniqueConstraint
from sqlalchemy.sql import func

from ..database import Base


class GenerationCheckpoint(Base):
    __tablename__ = 'generation_checkpoints'

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(Integer, ForeignKey('generations.id', ondelete='CASCADE'), nullable=False, index=True)
    phase = Column(String(32), nullable=False, default='generation')
    agent_id = Column(String(80), nullable=False, default='main')
    round_index = Column(Integer, nullable=False, default=0)
    messages_json = Column(Text, nullable=False, default='[]')
    partial_output = Column(Text, nullable=False, default='')
    evidence_ids_json = Column(Text, nullable=False, default='[]')
    model = Column(String(120), nullable=False, default='')
    source_idx = Column(Integer, nullable=False, default=0)
    input_hash = Column(String(80), nullable=False, default='')
    updated_at = Column(DateTime, server_default=func.now(), onupdate=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint(
            'job_id',
            'phase',
            'agent_id',
            'round_index',
            name='uq_generation_checkpoint_round',
        ),
    )


class GenerationTraceEvent(Base):
    __tablename__ = 'generation_trace_events'

    id = Column(Integer, primary_key=True, autoincrement=True)
    job_id = Column(Integer, ForeignKey('generations.id', ondelete='CASCADE'), nullable=False, index=True)
    phase = Column(String(32), nullable=False, default='generation')
    agent_id = Column(String(80), nullable=False, default='main')
    span_type = Column(String(40), nullable=False, default='event', index=True)
    name = Column(String(120), nullable=False, default='')
    status = Column(String(24), nullable=False, default='ok', index=True)
    round_index = Column(Integer, nullable=True)
    tool_call_id = Column(String(120), nullable=False, default='')
    tool_name = Column(String(80), nullable=False, default='')
    latency_ms = Column(Integer, nullable=True)
    source_idx = Column(Integer, nullable=True)
    error_code = Column(String(80), nullable=False, default='')
    message = Column(String(500), nullable=False, default='')
    meta_json = Column(Text, nullable=False, default='{}')
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, server_default=func.now(), nullable=False)


Index('ix_generation_checkpoint_job_phase', GenerationCheckpoint.job_id, GenerationCheckpoint.phase)
Index('ix_generation_trace_job_created', GenerationTraceEvent.job_id, GenerationTraceEvent.created_at)
Index('ix_generation_trace_job_phase_round', GenerationTraceEvent.job_id, GenerationTraceEvent.phase, GenerationTraceEvent.round_index)
