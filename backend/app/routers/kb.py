from fastapi import APIRouter, Depends, HTTPException, UploadFile, File
from sqlalchemy import select, delete, func
from sqlalchemy.ext.asyncio import AsyncSession
from typing import List, Dict, Any
import asyncio
import time
from collections import deque

from ..database import get_db
from ..middleware.auth import get_current_user
from ..models.kb import KnowledgeBase, KBChunk
from ..services.document_parser import parse_document
from ..services.vector_store import split_text_into_chunks, get_embeddings
from ..config import (
    KB_UPLOAD_MAX_BYTES,
    KB_UPLOAD_RATE_LIMIT_PER_MIN,
    KB_UPLOAD_CONCURRENCY_PER_USER,
    KB_UPLOAD_CONCURRENCY_GLOBAL,
    RAG_CHUNK_SIZE,
    RAG_CHUNK_OVERLAP,
    EMBEDDING_MODEL,
    EMBEDDING_SOURCE_IDX,
)

router = APIRouter()

_global_upload_sem = asyncio.Semaphore(KB_UPLOAD_CONCURRENCY_GLOBAL)
_user_upload_active: dict[int, int] = {}
_user_upload_times: dict[int, deque[float]] = {}
_user_upload_lock = asyncio.Lock()


async def _acquire_upload_slot(user_id: int) -> None:
    now = time.time()
    async with _user_upload_lock:
        dq = _user_upload_times.setdefault(user_id, deque())
        cutoff = now - 60
        while dq and dq[0] < cutoff:
            dq.popleft()
        if len(dq) >= KB_UPLOAD_RATE_LIMIT_PER_MIN:
            raise HTTPException(status_code=429, detail='上传过于频繁，请稍后再试')

        active = _user_upload_active.get(user_id, 0)
        if active >= KB_UPLOAD_CONCURRENCY_PER_USER:
            raise HTTPException(status_code=429, detail='当前上传任务过多，请稍后再试')

        dq.append(now)
        _user_upload_active[user_id] = active + 1


async def _release_upload_slot(user_id: int) -> None:
    async with _user_upload_lock:
        active = _user_upload_active.get(user_id, 0)
        if active <= 1:
            _user_upload_active.pop(user_id, None)
        else:
            _user_upload_active[user_id] = active - 1

@router.get('/list')
async def list_kbs(
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    result = await db.execute(
        select(KnowledgeBase, func.count(KBChunk.id).label('chunk_count'))
        .outerjoin(KBChunk, KBChunk.kb_id == KnowledgeBase.id)
        .where(KnowledgeBase.user_id == user['user_id'])
        .group_by(KnowledgeBase.id)
        .order_by(KnowledgeBase.created_at.desc())
    )
    rows = result.all()
    return [{
        'id': kb.id,
        'name': kb.name,
        'description': kb.description,
        'doc_count': kb.doc_count,
        'chunk_count': chunk_count,
        'chunks': chunk_count,
        'created_at': str(kb.created_at)
    } for kb, chunk_count in rows]


@router.get('/embedding-config')
async def get_kb_embedding_config(user=Depends(get_current_user)):
    """Expose the active KB embedding config to any authenticated user.

    The KB screen only needs read-only display metadata (model name + source
    index). Reusing the admin-only /api/sources/configured endpoint forces the
    page through the wrong auth path and leaks source-management concerns into
    a normal user screen.
    """
    return {
        'model': EMBEDDING_MODEL,
        'sourceIdx': EMBEDDING_SOURCE_IDX,
    }

@router.post('')
async def create_kb(
    payload: dict,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    name = (payload.get('name') or '').strip()
    if not name:
        raise HTTPException(400, 'Knowledge Base name is required')
    
    kb = KnowledgeBase(
        user_id=user['user_id'],
        name=name,
        description=payload.get('description', '').strip()
    )
    db.add(kb)
    await db.commit()
    await db.refresh(kb)
    return {
        'id': kb.id,
        'name': kb.name
    }

@router.delete('/{kb_id}')
async def delete_kb(
    kb_id: int,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    result = await db.execute(
        select(KnowledgeBase).where(
            KnowledgeBase.id == kb_id,
            KnowledgeBase.user_id == user['user_id']
        )
    )
    kb = result.scalar_one_or_none()
    if not kb:
        raise HTTPException(404, 'Knowledge Base not found')

    # SQLite 外键级联在某些环境未启用(未 PRAGMA foreign_keys=ON)时可能失效,
    # 这里显式删 chunk 避免遗留孤儿数据。
    await db.execute(delete(KBChunk).where(KBChunk.kb_id == kb.id))
    await db.delete(kb)
    await db.commit()
    return {'ok': True}


# ─────────────────────────────────────────────────────────────────────────
# 2026-05-04 (commit 5h Phase 1): KB metadata + per-document operations.
# 3 endpoints below close the "KbPage 编辑 / 文档列表 / 单文档删除" frontend
# stubs that were previously disabled because no backend existed.
# ─────────────────────────────────────────────────────────────────────────


@router.put('/{kb_id}')
async def update_kb(
    kb_id: int,
    payload: dict,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Update a KB's name / description. Does not touch chunks.

    Body: {name?: str, description?: str}
    Only the keys you pass get updated; missing keys keep their current value.
    Empty-string `name` is rejected (mirrors create_kb's validation) so users
    can't accidentally blank-out a KB and lose track of which one is which
    in the sidebar listing.
    """
    result = await db.execute(
        select(KnowledgeBase).where(
            KnowledgeBase.id == kb_id,
            KnowledgeBase.user_id == user['user_id']
        )
    )
    kb = result.scalar_one_or_none()
    if not kb:
        raise HTTPException(404, 'Knowledge Base not found')

    if 'name' in payload:
        new_name = (payload.get('name') or '').strip()
        if not new_name:
            raise HTTPException(400, 'name 不能为空')
        if len(new_name) > 100:
            raise HTTPException(400, 'name 不能超过 100 字符')
        kb.name = new_name
    if 'description' in payload:
        # description 允许空串(用户主动清空), 但限制 4KB 防滥用 (UI label 没那么宽).
        new_desc = (payload.get('description') or '').strip()
        if len(new_desc) > 4000:
            raise HTTPException(400, 'description 不能超过 4000 字符')
        kb.description = new_desc

    await db.commit()
    await db.refresh(kb)
    return {
        'id': kb.id,
        'name': kb.name,
        'description': kb.description,
        'doc_count': kb.doc_count,
        'created_at': str(kb.created_at),
    }


@router.get('/{kb_id}/documents')
async def list_kb_documents(
    kb_id: int,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """List the documents (grouped by source_file) inside a KB.

    KBChunk doesn't have a parent "Document" row — each upload spawns N
    chunks all sharing source_file. We GROUP BY source_file to reconstruct
    document-level metadata: chunk count, byte estimate (sum content len),
    earliest chunk created_at (when the upload happened).

    Returns: {documents: [{filename, chunks, size_bytes, created_at}], total}
    """
    # Ownership check first — we never want to leak which kb_ids exist.
    kb_row = (await db.execute(
        select(KnowledgeBase).where(
            KnowledgeBase.id == kb_id,
            KnowledgeBase.user_id == user['user_id']
        )
    )).scalar_one_or_none()
    if not kb_row:
        raise HTTPException(404, 'Knowledge Base not found')

    # Aggregate stats per source_file. We use func.length on content for size
    # — it's the parsed text bytes, not the original file bytes (we don't
    # keep the source bytes after parsing). Front-end labels accordingly.
    result = await db.execute(
        select(
            KBChunk.source_file,
            func.count(KBChunk.id).label('chunks'),
            func.sum(func.length(KBChunk.content)).label('size_bytes'),
            func.min(KBChunk.created_at).label('created_at'),
        )
        .where(KBChunk.kb_id == kb_id)
        .group_by(KBChunk.source_file)
        .order_by(func.min(KBChunk.created_at).desc())
    )
    rows = result.all()
    return {
        'kb_id': kb_id,
        'documents': [
            {
                'filename': r.source_file,
                'chunks': int(r.chunks or 0),
                'size_bytes': int(r.size_bytes or 0),
                'created_at': str(r.created_at) if r.created_at else '',
            }
            for r in rows
        ],
        'total': len(rows),
    }


@router.get('/{kb_id}/documents/detail')
async def get_kb_document(
    kb_id: int,
    filename: str,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    kb_row = (await db.execute(
        select(KnowledgeBase).where(
            KnowledgeBase.id == kb_id,
            KnowledgeBase.user_id == user['user_id']
        )
    )).scalar_one_or_none()
    if not kb_row:
        raise HTTPException(404, 'Knowledge Base not found')
    if not filename or not filename.strip():
        raise HTTPException(400, 'filename 必填')

    result = await db.execute(
        select(KBChunk)
        .where(KBChunk.kb_id == kb_id, KBChunk.source_file == filename)
        .order_by(KBChunk.chunk_index.asc(), KBChunk.id.asc())
    )
    chunks = result.scalars().all()
    if not chunks:
        raise HTTPException(404, f'文档不存在: {filename}')

    return {
        'kb_id': kb_id,
        'filename': filename,
        'chunks': [
            {
                'id': c.id,
                'chunk_index': c.chunk_index,
                'content': c.content,
                'created_at': str(c.created_at) if c.created_at else '',
            }
            for c in chunks
        ],
        'total': len(chunks),
    }


@router.put('/{kb_id}/documents/rename')
async def rename_kb_document(
    kb_id: int,
    payload: dict,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    kb_row = (await db.execute(
        select(KnowledgeBase).where(
            KnowledgeBase.id == kb_id,
            KnowledgeBase.user_id == user['user_id']
        )
    )).scalar_one_or_none()
    if not kb_row:
        raise HTTPException(404, 'Knowledge Base not found')

    filename = (payload.get('filename') or '').strip()
    new_filename = (payload.get('new_filename') or '').strip()
    if not filename:
        raise HTTPException(400, 'filename 必填')
    if not new_filename:
        raise HTTPException(400, 'new_filename 必填')
    if len(new_filename) > 255:
        raise HTTPException(400, 'new_filename 不能超过 255 字符')

    existing_count = (await db.execute(
        select(func.count(KBChunk.id))
        .where(KBChunk.kb_id == kb_id, KBChunk.source_file == filename)
    )).scalar_one()
    if not existing_count:
        raise HTTPException(404, f'文档不存在: {filename}')

    if new_filename != filename:
        duplicate_count = (await db.execute(
            select(func.count(KBChunk.id))
            .where(KBChunk.kb_id == kb_id, KBChunk.source_file == new_filename)
        )).scalar_one()
        if duplicate_count:
            raise HTTPException(409, f'文档名已存在: {new_filename}')

    result = await db.execute(
        select(KBChunk)
        .where(KBChunk.kb_id == kb_id, KBChunk.source_file == filename)
    )
    chunks = result.scalars().all()
    for chunk in chunks:
        chunk.source_file = new_filename
    await db.commit()
    return {'ok': True, 'filename': new_filename, 'updated_chunks': len(chunks)}


@router.put('/{kb_id}/chunks/{chunk_id}')
async def update_kb_chunk(
    kb_id: int,
    chunk_id: int,
    payload: dict,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    kb_row = (await db.execute(
        select(KnowledgeBase).where(
            KnowledgeBase.id == kb_id,
            KnowledgeBase.user_id == user['user_id']
        )
    )).scalar_one_or_none()
    if not kb_row:
        raise HTTPException(404, 'Knowledge Base not found')

    content = (payload.get('content') or '').strip()
    if not content:
        raise HTTPException(400, 'content 不能为空')
    if len(content) > 200000:
        raise HTTPException(400, 'content 不能超过 200000 字符')

    chunk = (await db.execute(
        select(KBChunk).where(KBChunk.id == chunk_id, KBChunk.kb_id == kb_id)
    )).scalar_one_or_none()
    if not chunk:
        raise HTTPException(404, 'chunk 不存在')

    try:
        embeddings = await get_embeddings([content])
    except Exception as e:
        raise HTTPException(503, str(e))
    if not embeddings or len(embeddings) != 1:
        raise HTTPException(500, 'Embedding size mismatch')

    chunk.content = content
    chunk.embedding = embeddings[0]
    await db.commit()
    await db.refresh(chunk)
    return {
        'ok': True,
        'id': chunk.id,
        'filename': chunk.source_file,
        'chunk_index': chunk.chunk_index,
        'content': chunk.content,
        'embedding_dims': len(chunk.embedding or []),
    }


@router.delete('/{kb_id}/documents')
async def delete_kb_document(
    kb_id: int,
    filename: str,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    """Delete every chunk belonging to one source_file in a KB.

    `filename` is a query string param rather than path because:
      - source_file values can contain '/', '.', spaces and other URL-unsafe
        chars after URL-decoding; encoding chaos is easier to avoid in ?query
      - Some original filenames are long (>240 chars from Office paste);
        URL path segment limits hit first
      - Avoids ambiguity with a future GET /documents/{id} numeric route

    Returns: {ok, deleted_chunks, kb_doc_count}
    """
    kb_row = (await db.execute(
        select(KnowledgeBase).where(
            KnowledgeBase.id == kb_id,
            KnowledgeBase.user_id == user['user_id']
        )
    )).scalar_one_or_none()
    if not kb_row:
        raise HTTPException(404, 'Knowledge Base not found')

    if not filename or not filename.strip():
        raise HTTPException(400, 'filename 必填')

    # Confirm at least one chunk matches BEFORE the delete — otherwise a
    # typo'd filename returns deleted=0 with no error and the user thinks
    # something happened. Better to 404 explicitly.
    existing = (await db.execute(
        select(func.count(KBChunk.id))
        .where(KBChunk.kb_id == kb_id, KBChunk.source_file == filename)
    )).scalar_one()
    if not existing:
        raise HTTPException(404, f'文档不存在: {filename}')

    delete_result = await db.execute(
        delete(KBChunk).where(
            KBChunk.kb_id == kb_id,
            KBChunk.source_file == filename,
        )
    )
    deleted = delete_result.rowcount or 0

    # Recompute doc_count from authoritative chunk groups — drift between
    # the cached counter and reality is a class of bug we can avoid here
    # by recomputing instead of decrementing.
    doc_count_result = await db.execute(
        select(func.count(func.distinct(KBChunk.source_file)))
        .where(KBChunk.kb_id == kb_id)
    )
    new_doc_count = int(doc_count_result.scalar_one() or 0)
    kb_row.doc_count = new_doc_count
    await db.commit()
    return {'ok': True, 'deleted_chunks': deleted, 'kb_doc_count': new_doc_count}


# ─────────────────────────────────────────────────────────────────────────
# End of commit 5h Phase 1 KB additions
# ─────────────────────────────────────────────────────────────────────────


@router.post('/upload')
async def upload_document(
    kb_id: int,
    file: UploadFile = File(...),
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db)
):
    await _acquire_upload_slot(user['user_id'])
    await _global_upload_sem.acquire()
    try:
    # Verify ownership
        result = await db.execute(
            select(KnowledgeBase).where(
                KnowledgeBase.id == kb_id,
                KnowledgeBase.user_id == user['user_id']
            )
        )
        kb = result.scalar_one_or_none()
        if not kb:
            raise HTTPException(404, 'Knowledge Base not found')
        if not file.filename:
            raise HTTPException(400, '文件名不能为空')

        # Read and parse file
        file_bytes = await file.read()
        if len(file_bytes) > KB_UPLOAD_MAX_BYTES:
            raise HTTPException(413, f'文件过大，超过 {KB_UPLOAD_MAX_BYTES // (1024 * 1024)}MB 上限')

        try:
            text = parse_document(file.filename, file_bytes)
        except Exception as e:
            raise HTTPException(400, f'Failed to parse document: {str(e)}')

        # Chunking
        chunks = split_text_into_chunks(text, chunk_size=RAG_CHUNK_SIZE, overlap=RAG_CHUNK_OVERLAP)
        if not chunks:
            raise HTTPException(400, 'No extractable text found in document')

        # Embeddings
        try:
            embeddings = await get_embeddings(chunks)
        except Exception as e:
            raise HTTPException(503, str(e))

        if len(chunks) != len(embeddings):
            raise HTTPException(500, 'Embedding size mismatch')

        # Save to DB
        for i, (chunk_text, emb) in enumerate(zip(chunks, embeddings)):
            db.add(KBChunk(
                kb_id=kb.id,
                content=chunk_text,
                embedding=emb,
                source_file=file.filename,
                chunk_index=i
            ))

        kb.doc_count += 1
        await db.commit()

        return {'ok': True, 'msg': f'Successfully embedded {len(chunks)} chunks'}
    finally:
        _global_upload_sem.release()
        await _release_upload_slot(user['user_id'])
