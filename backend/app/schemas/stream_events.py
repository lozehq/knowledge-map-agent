"""Canonical stream-event contracts for chat and job/result SSE.

These models are the backend source of truth for app-level stream events.  The
wire format remains regular SSE (`data: <json>\n\n`); these schemas define the
JSON payload inside each `data:` frame.

Migration rule: during the compatibility phase producers may include legacy
aliases such as `chunk`, `content`, `think`, `provider_retry`, and
`tool_result`. New code should prefer the dotted `type` values and `delta` for
text deltas.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


StreamSource = Literal['chat', 'job', 'proxy', 'worker']


class StreamEventBase(BaseModel):
    model_config = ConfigDict(extra='allow', populate_by_name=True)

    schemaVersion: int = Field(1, description='Stream event schema version')
    type: str = Field(..., description='Canonical event type')
    source: StreamSource | None = Field(None, description='Producer family')
    timestamp: str | None = Field(None, description='ISO timestamp if producer supplies one')
    streamId: str | None = None
    sessionId: int | None = None
    jobId: int | None = None
    turnId: str | None = None
    messageId: int | None = None


class SessionEvent(StreamEventBase):
    type: Literal['session'] = 'session'
    sessionId: int


class ContentDeltaEvent(StreamEventBase):
    type: Literal['content.delta'] = 'content.delta'
    delta: str


class ReasoningDeltaEvent(StreamEventBase):
    type: Literal['reasoning.delta'] = 'reasoning.delta'
    delta: str


class ToolCallStartedEvent(StreamEventBase):
    type: Literal['tool.call.started'] = 'tool.call.started'
    toolCallId: str
    name: str
    args: dict[str, Any] = Field(default_factory=dict)
    agentId: str | None = None
    origin: str | None = None
    roundIndex: int | None = None


class ToolCallDeltaEvent(StreamEventBase):
    type: Literal['tool.call.delta'] = 'tool.call.delta'
    toolCallId: str
    name: str | None = None
    delta: str = ''
    agentId: str | None = None


class ToolCallDoneEvent(StreamEventBase):
    type: Literal['tool.call.done'] = 'tool.call.done'
    toolCallId: str
    name: str
    args: dict[str, Any] = Field(default_factory=dict)
    agentId: str | None = None


class ToolResultEvent(StreamEventBase):
    type: Literal['tool.result'] = 'tool.result'
    toolCallId: str
    name: str
    ok: bool
    result: Any | None = None
    error: str | None = None
    summary: str | None = None
    agentId: str | None = None
    runtime: dict[str, Any] | None = None


class LegacyAliasedEvent(StreamEventBase):
    """Optional alias metadata for migration windows.

    Producers may include `type_legacy` to help old clients survive while the
    canonical `type` field moves to dotted names.
    """
    type_legacy: str | None = None


class UsageEvent(StreamEventBase):
    type: Literal['usage'] = 'usage'
    usage: dict[str, Any] = Field(default_factory=dict)


class ProgressEvent(StreamEventBase):
    type: Literal['progress'] = 'progress'
    status: str | None = None
    progress: str | None = None
    label: str | None = None
    current: int | None = None
    total: int | None = None
    percent: int | None = None


class StatusEvent(StreamEventBase):
    type: Literal['status'] = 'status'
    status: str
    progress: str | None = None
    errorMsg: str | None = None


class ProviderRetryEvent(StreamEventBase):
    type: Literal['provider.retry'] = 'provider.retry'
    model: str = ''
    fromSourceIdx: int | None = None
    toSourceIdx: int | None = None
    reason: str = 'unknown'
    message: str = ''
    attempt: int | None = None


class WarningEvent(StreamEventBase):
    type: Literal['warn'] = 'warn'
    message: str
    code: str | None = None


class ErrorEvent(StreamEventBase):
    type: Literal['error'] = 'error'
    message: str
    code: str | None = None
    recoverable: bool | None = None


class DoneEvent(StreamEventBase):
    type: Literal['done'] = 'done'
    status: str | None = None
    shareToken: str | None = None
    usage: dict[str, Any] | None = None
    jsonData: dict[str, Any] | None = None


class FailedEvent(StreamEventBase):
    type: Literal['failed'] = 'failed'
    error: str
    code: str | None = None


def iso_now() -> str:
    return datetime.now().isoformat(timespec='seconds')


def content_delta(delta: str, *, source: StreamSource | None = None, **extra: Any) -> dict[str, Any]:
    return ContentDeltaEvent(delta=delta, source=source, **extra).model_dump(exclude_none=True)


def reasoning_delta(delta: str, *, source: StreamSource | None = None, **extra: Any) -> dict[str, Any]:
    return ReasoningDeltaEvent(delta=delta, source=source, **extra).model_dump(exclude_none=True)


def provider_retry_event(**kwargs: Any) -> dict[str, Any]:
    return ProviderRetryEvent(source='proxy', **kwargs).model_dump(exclude_none=True)


def warning_event(message: str, *, source: StreamSource | None = None, **extra: Any) -> dict[str, Any]:
    return WarningEvent(message=message, source=source, **extra).model_dump(exclude_none=True)


def error_event(message: str, *, source: StreamSource | None = None, **extra: Any) -> dict[str, Any]:
    return ErrorEvent(message=message, source=source, **extra).model_dump(exclude_none=True)


def status_event(status: str, *, progress: str | None = None, source: StreamSource | None = None, **extra: Any) -> dict[str, Any]:
    return StatusEvent(status=status, progress=progress, source=source, **extra).model_dump(exclude_none=True)


def done_event(*, source: StreamSource | None = None, **extra: Any) -> dict[str, Any]:
    return DoneEvent(source=source, **extra).model_dump(exclude_none=True)


def failed_event(error: str, *, source: StreamSource | None = None, **extra: Any) -> dict[str, Any]:
    return FailedEvent(error=error, source=source, **extra).model_dump(exclude_none=True)


__all__ = [
    'ContentDeltaEvent',
    'DoneEvent',
    'ErrorEvent',
    'FailedEvent',
    'ProgressEvent',
    'ProviderRetryEvent',
    'ReasoningDeltaEvent',
    'SessionEvent',
    'StatusEvent',
    'StreamEventBase',
    'ToolCallDeltaEvent',
    'ToolCallDoneEvent',
    'ToolCallStartedEvent',
    'ToolResultEvent',
    'UsageEvent',
    'WarningEvent',
    'content_delta',
    'done_event',
    'error_event',
    'failed_event',
    'iso_now',
    'provider_retry_event',
    'reasoning_delta',
    'status_event',
    'warning_event',
]
