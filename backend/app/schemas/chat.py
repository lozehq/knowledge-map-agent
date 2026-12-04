"""2026-05-08 P1 fix (Bug #9): Chat router 入参 Pydantic schema.

设计原则:
  - **顶层契约**: 这些模型作为前端 chatAdapters.js 与后端 routers/chat.py 之间的
    契约文档. 加任何字段必须先来这里加 (含中文注释), 让前端 review 时能看见.
  - **不替代 _validate_chat_payload**: 业务规则 (_looks_like_secret_chat_content,
    file size 限制等) 仍由 routers/chat.py 内部函数处理. Pydantic 只做基础
    类型 / 字段存在性 / 长度上限 校验.
  - **extra='allow'**: 允许前端传额外字段. 老前端发未声明字段时不会被 422 拒.
    这对渐进式迁移很关键 — 后端先加 schema, 前端再清理.
  - **defaults aligned with chat.py constants**: 这里的 max_length 直接复用
    routers/chat.py 里的 _MAX_CHAT_CONTENT_CHARS / _MAX_CHAT_FILES.
"""
from __future__ import annotations

from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field


# 与 routers/chat.py 顶部常量保持一致, 修改时两边都要改.
_MAX_CONTENT_CHARS = 200000
_MAX_FILES = 8


class ChatFileIn(BaseModel):
    """Chat 上传的单个文件描述符 (text 或 image)."""
    model_config = ConfigDict(extra='allow')

    type: Literal['text', 'image']
    name: str = Field('', max_length=255)
    # text 类型字段 (PDF/DOCX 提取的纯文本)
    text: str | None = Field(None, max_length=_MAX_CONTENT_CHARS)
    # image 类型字段 (base64 data URL 或 URL)
    src: str | None = None
    mime: str | None = Field(None, max_length=64)


class ChatSendIn(BaseModel):
    """POST /api/chat/send 请求体. 与前端 ChatPage.jsx 发送的字段一一对应."""
    model_config = ConfigDict(extra='allow')

    sessionId: int | None = None
    content: str = Field('', max_length=_MAX_CONTENT_CHARS)
    model: str = Field('', max_length=120)
    sourceIdx: int = Field(0, ge=0, le=64)
    skillId: str = Field('', max_length=100)
    enableTools: bool | None = None
    activeKbIds: list[int] | None = None
    activeKbDocs: list[dict[str, Any]] | None = None
    files: list[ChatFileIn] = Field(default_factory=list, max_length=_MAX_FILES)


class ChatSessionUpdateIn(BaseModel):
    """PUT /api/chat/sessions/:id 请求体."""
    model_config = ConfigDict(extra='allow')

    title: str | None = Field(None, max_length=200)
    model: str | None = Field(None, max_length=120)
    sourceIdx: int | None = Field(None, ge=0, le=64)
    skillId: str | None = Field(None, max_length=100)
    activeKbIds: list[int] | None = None
    isArchived: bool | None = None


__all__ = ['ChatFileIn', 'ChatSendIn', 'ChatSessionUpdateIn']
