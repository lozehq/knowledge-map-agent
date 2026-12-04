"""2026-05-08 P1 fix (Bug #9): Jobs router 入参 Pydantic schema."""
from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field


# 与 routers/jobs.py 顶部常量对齐, 改时同步.
_INPUT_TEXT_MAX = 50000
_TPL_TYPES = Literal['report', 'panorama', 'apidoc', 'disclosure', 'enterprise', 'contract']


class JobCreateIn(BaseModel):
    """POST /api/jobs 请求体."""
    model_config = ConfigDict(extra='allow')

    input: str = Field(..., min_length=1, max_length=_INPUT_TEXT_MAX,
                       description='用户输入文本, 必填非空')
    tplType: _TPL_TYPES = Field('report', description='生成模板类型')
    model: str = Field(..., min_length=1, max_length=120,
                       description='模型名 (会存进 generation.model_used)')
    sourceIdx: int = Field(0, ge=0, le=64)
    enableTools: bool | None = None
    orchestrator: bool | None = None


__all__ = ['JobCreateIn']
