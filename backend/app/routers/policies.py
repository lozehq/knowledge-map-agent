from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..middleware.auth import get_current_user
from ..services.document_parser import parse_document
from ..services.policy_collector import collect_policies_from_query
from ..services import policy_repository
from ..services.policy_vault import (
    cleanup_orphan_graph_data,
    collect_policy_from_file,
    collect_policy_from_text,
    collect_policy_from_url,
    delete_policy_document,
    load_policy_document,
    load_policy_graph,
    load_policy_manifest,
)


router = APIRouter(prefix='/api/policies', tags=['Policies'])


class PolicyCollectRequest(BaseModel):
    url: str | None = Field(default=None, max_length=2048)
    title: str | None = Field(default=None, max_length=300)
    content: str | None = Field(default=None)
    sourceType: str = Field(default='web', max_length=40)
    tags: list[str] = Field(default_factory=list, max_length=30)
    region: str | None = Field(default=None, max_length=80)
    department: str | None = Field(default=None, max_length=120)
    maxChars: int = Field(default=30000, ge=1000, le=200000)
    useBrowser: bool = Field(default=False)


class PolicyCollectQueryRequest(BaseModel):
    query: str = Field(min_length=2, max_length=500)
    region: str | None = Field(default=None, max_length=80)
    tags: list[str] = Field(default_factory=list, max_length=30)
    maxResults: int = Field(default=8, ge=3, le=12)
    maxCollect: int = Field(default=5, ge=1, le=8)
    includeWechat: bool = Field(default=False)


@router.post('/collect')
async def collect_policy(
    payload: PolicyCollectRequest,
    user=Depends(get_current_user),
) -> dict[str, Any]:
    if payload.url:
        try:
            return await collect_policy_from_url(
                url=payload.url,
                user_id=user['user_id'],
                title_hint=payload.title,
                source_type=payload.sourceType,
                tags=payload.tags,
                region_hint=payload.region,
                department_hint=payload.department,
                max_chars=payload.maxChars,
                use_browser=payload.useBrowser,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc))

    if payload.content and payload.title:
        return await collect_policy_from_text(
            title=payload.title,
            content=payload.content,
            source_url='',
            source_type=payload.sourceType,
            tags=payload.tags,
            region_hint=payload.region,
            department_hint=payload.department,
            user_id=user['user_id'],
        )

    raise HTTPException(status_code=400, detail='必须提供 url，或同时提供 title + content')


@router.post('/collect-query')
async def collect_policy_query(
    payload: PolicyCollectQueryRequest,
    user=Depends(get_current_user),
) -> dict[str, Any]:
    try:
        return await collect_policies_from_query(
            query=payload.query,
            user_id=user['user_id'],
            region=payload.region,
            tags=payload.tags,
            max_results=payload.maxResults,
            max_collect=payload.maxCollect,
            include_wechat=payload.includeWechat,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post('/collect-file')
async def collect_policy_file(
    file: UploadFile = File(...),
    user=Depends(get_current_user),
) -> dict[str, Any]:
    file_bytes = await file.read()
    if not file_bytes:
        raise HTTPException(status_code=400, detail='上传文件为空')
    try:
        extracted_text = parse_document(file.filename or 'policy', file_bytes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    return await collect_policy_from_file(
        filename=file.filename or 'policy',
        file_bytes=file_bytes,
        extracted_text=extracted_text,
        user_id=user['user_id'],
    )


@router.get('/list')
async def list_policies(
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    items = await policy_repository.list_policy_documents(db)
    return items or load_policy_manifest()


@router.post('/cleanup')
async def cleanup_orphan_data(user=Depends(get_current_user)) -> dict[str, Any]:
    """清理孤立的图谱数据（没有对应文档的节点、边、证据）"""
    return await cleanup_orphan_graph_data()


@router.post('/dedupe')
async def dedupe_policies(
    dry_run: bool = False,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """识别并清理重复政策。

    - `dry_run=True`：只返回重复组预览，不执行删除。
    - `dry_run=False`（默认）：软删除每组中的重复版本，保留 content_text 最长的主版本。

    去重规则：url_hash > content_hash > title 三级匹配。
    """
    if dry_run:
        async with db.begin():
            groups = await policy_repository.find_duplicate_groups(db)
        return {
            'dry_run': True,
            'group_count': len(groups),
            'duplicate_count': sum(len(g['duplicates']) for g in groups),
            'groups': groups,
        }
    async with db.begin():
        return await policy_repository.cleanup_duplicate_policies(db)


@router.get('/graph')
async def get_policy_graph(
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    if await policy_repository.has_policy_documents(db):
        return await policy_repository.get_policy_graph(db)
    return load_policy_graph()


@router.get('/{document_id}')
async def get_policy_document(
    document_id: str,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    record = await policy_repository.get_policy_document(db, document_id)
    if not record:
        record = load_policy_document(document_id)
    if not record:
        raise HTTPException(status_code=404, detail='政策文档不存在')
    return record


@router.delete('/{document_id}')
async def delete_policy(
    document_id: str,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    async with db.begin():
        success = await policy_repository.soft_delete_policy_document(db, document_id)
    legacy_success = await delete_policy_document(document_id)
    success = success or legacy_success
    if not success:
        raise HTTPException(status_code=404, detail='政策文档不存在')
    return {'ok': True, 'deleted': document_id}
