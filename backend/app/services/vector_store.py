import hashlib
import re
import time
from collections import OrderedDict

import httpx
import numpy as np
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from typing import List, Dict, Any

from ..config import (
    EMBEDDING_MODEL,
    EMBEDDING_SOURCE_IDX,
    load_api_sources,
    RAG_CHUNK_SIZE,
    RAG_CHUNK_OVERLAP,
    RAG_MIN_CHUNK_CHARS,
    RAG_EMBED_CACHE_TTL_SEC,
    RAG_EMBED_CACHE_MAX,
    RAG_TOP_K,
    RAG_MIN_SCORE,
    RAG_RERANK_ENABLED,
    RAG_RERANK_CANDIDATES,
    JINA_API_KEY,
    JINA_RERANK_MODEL,
    JINA_RERANK_ENDPOINT,
)
from ..models.kb import KBChunk


_EMBED_CACHE: 'OrderedDict[str, tuple[float, list[float]]]' = OrderedDict()


def _embed_cache_key(text: str, task: str = '') -> str:
    digest = hashlib.md5(text.encode('utf-8')).hexdigest()
    return f'{EMBEDDING_SOURCE_IDX}:{EMBEDDING_MODEL}:{task}:{digest}'


def _embed_cache_get(key: str) -> list[float] | None:
    if RAG_EMBED_CACHE_TTL_SEC <= 0 or RAG_EMBED_CACHE_MAX <= 0:
        return None
    item = _EMBED_CACHE.get(key)
    if not item:
        return None
    ts, val = item
    if time.time() - ts > RAG_EMBED_CACHE_TTL_SEC:
        _EMBED_CACHE.pop(key, None)
        return None
    _EMBED_CACHE.move_to_end(key)
    return val


def _embed_cache_put(key: str, value: list[float]) -> None:
    if RAG_EMBED_CACHE_MAX <= 0:
        return
    _EMBED_CACHE[key] = (time.time(), value)
    _EMBED_CACHE.move_to_end(key)
    while len(_EMBED_CACHE) > RAG_EMBED_CACHE_MAX:
        _EMBED_CACHE.popitem(last=False)


def _normalize_chunk_for_dedupe(text: str) -> str:
    return re.sub(r'\s+', ' ', str(text or '').strip().lower())


def _looks_like_table_text(lines: list[str]) -> bool:
    return any(
        line.startswith('Sheet: ') or line.startswith('Columns: ') or re.match(r'^Row \d+: ', line)
        for line in lines
    )


def _split_table_text_into_chunks(lines: list[str], chunk_size: int) -> list[str]:
    chunks = []
    current: list[str] = []
    current_len = 0
    sheet_line = ''
    columns_line = ''
    seen = set()

    def push_current():
        nonlocal current, current_len
        if not current:
            return
        chunk = '\n'.join(current).strip()
        if len(chunk) >= RAG_MIN_CHUNK_CHARS:
            dedupe_key = _normalize_chunk_for_dedupe(chunk)
            if dedupe_key and dedupe_key not in seen:
                seen.add(dedupe_key)
                chunks.append(chunk)
        current = []
        current_len = 0

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith('Sheet: '):
            push_current()
            sheet_line = line
            columns_line = ''
            current = [line]
            current_len = len(line)
            continue
        if line.startswith('Columns: '):
            columns_line = line
            if current and current != [sheet_line]:
                push_current()
            current = [x for x in (sheet_line, columns_line) if x]
            current_len = sum(len(x) for x in current) + max(0, len(current) - 1)
            continue

        prefix = [x for x in (sheet_line, columns_line) if x]
        projected_len = current_len + len(line) + (1 if current else 0)
        if current and projected_len > chunk_size and any(re.match(r'^Row \d+: ', item) for item in current):
            push_current()
            current = prefix.copy()
            current_len = sum(len(x) for x in current) + max(0, len(current) - 1)
        if not current and prefix:
            current = prefix.copy()
            current_len = sum(len(x) for x in current) + max(0, len(current) - 1)
        current.append(line)
        current_len += len(line) + (1 if current_len else 0)

    push_current()
    return chunks or ['\n'.join(line for line in lines if line.strip()).strip()]


def split_text_into_chunks(text: str, chunk_size: int = 500, overlap: int = 50) -> List[str]:
    """Chunk text with overlap + dedupe for stable, low-noise embeddings."""
    text = str(text or '')
    stripped = text.strip()
    if not stripped:
        return []
    
    if chunk_size is None:
        chunk_size = RAG_CHUNK_SIZE
    if overlap is None:
        overlap = RAG_CHUNK_OVERLAP

    chunk_size = max(100, int(chunk_size))
    overlap = max(0, min(int(overlap), chunk_size - 1))
    lines = text.splitlines()
    if _looks_like_table_text(lines):
        return _split_table_text_into_chunks(lines, chunk_size)
    step = max(1, chunk_size - overlap)
    chunks = []
    seen = set()
    start = 0
    text_len = len(text)
    while start < text_len:
        end = start + chunk_size
        chunk = text[start:end].strip()
        start += step
        if len(chunk) < RAG_MIN_CHUNK_CHARS:
            continue
        dedupe_key = _normalize_chunk_for_dedupe(chunk)
        if not dedupe_key or dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        chunks.append(chunk)
    return chunks or [stripped]

def _embedding_source_supports_task(src: dict) -> bool:
    url = str(src.get('url') or '').lower()
    model = str(EMBEDDING_MODEL or '').lower()
    return 'api.jina.ai' in url or model.startswith('jina-')


async def get_embeddings(texts: List[str], task: str = 'retrieval.passage') -> List[List[float]]:
    """Fetch embeddings from the configured API source."""
    if not texts:
        return []
    sources = load_api_sources()
    if not sources or EMBEDDING_SOURCE_IDX >= len(sources):
        raise RuntimeError("Embedding API source not correctly configured.")
    
    src = sources[EMBEDDING_SOURCE_IDX]
    url = f"{src.get('url', '').rstrip('/')}/embeddings"
    key = src.get('key', '')
    
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    task = (task or '').strip()
    supports_task = _embedding_source_supports_task(src)
    
    embeddings: list[list[float] | None] = [None] * len(texts)
    miss_texts: list[str] = []
    miss_indices: list[int] = []
    miss_keys: list[str] = []

    for idx, text in enumerate(texts):
        t = str(text or '').strip()
        if not t:
            embeddings[idx] = []
            continue
        key_name = _embed_cache_key(t, task if supports_task else '')
        hit = _embed_cache_get(key_name)
        if hit is not None:
            embeddings[idx] = hit
            continue
        miss_texts.append(t)
        miss_indices.append(idx)
        miss_keys.append(key_name)

    if not miss_texts:
        return [e if isinstance(e, list) else [] for e in embeddings]

    # Batch embeddings to avoid too large payload (e.g. max 50 per batch)
    batch_size = 50
    async with httpx.AsyncClient() as client:
        for i in range(0, len(miss_texts), batch_size):
            batch = miss_texts[i:i+batch_size]
            payload = {
                "input": batch,
                "model": EMBEDDING_MODEL
            }
            extra_body = src.get('extra_body')
            if extra_body:
                payload.update(extra_body)
            if supports_task and task:
                payload['task'] = task
                
            resp = await client.post(url, headers=headers, json=payload, timeout=60.0)
            if resp.status_code != 200:
                body = resp.text[:500]
                if resp.status_code == 404 or 'Unknown API route' in body or 'model_not_found' in body or '无可用渠道' in body:
                    raise RuntimeError(f'知识库向量模型不可用：source={src.get("name")}, model={EMBEDDING_MODEL}。请配置支持 /embeddings 的向量模型。')
                raise RuntimeError(f'知识库向量生成失败：{body}')
            data = resp.json()
            items = sorted(data.get('data', []), key=lambda x: x.get('index', 0))
            if len(items) != len(batch):
                raise RuntimeError('Embedding 响应数量与请求不一致')

            for j, item in enumerate(items):
                emb = item.get('embedding', [])
                if not isinstance(emb, list):
                    raise RuntimeError('Embedding 响应格式非法')
                target = miss_indices[i + j]
                embeddings[target] = emb
                _embed_cache_put(miss_keys[i + j], emb)

    return [e if isinstance(e, list) else [] for e in embeddings]

def cosine_similarity(a: List[float], b: List[float]) -> float:
    return float(np.dot(a, b) / (np.linalg.norm(a) * np.linalg.norm(b)))


async def _rerank_scored_chunks_with_jina(
    query: str,
    scored_chunks: list[tuple[float, KBChunk]],
    top_n: int,
) -> list[tuple[float, KBChunk]]:
    if not scored_chunks or not RAG_RERANK_ENABLED or not JINA_API_KEY:
        return scored_chunks[:top_n]

    docs = [str(chunk.content or '')[:8000] for _, chunk in scored_chunks]
    if not any(docs):
        return scored_chunks[:top_n]

    payload = {
        'model': JINA_RERANK_MODEL,
        'query': query,
        'top_n': min(max(int(top_n), 1), len(docs)),
        'documents': docs,
        'return_documents': False,
        'truncation': True,
        'max_doc_length': 8000,
        'return_embeddings': False,
    }
    headers = {
        'Authorization': f'Bearer {JINA_API_KEY}',
        'Content-Type': 'application/json',
    }
    try:
        async with httpx.AsyncClient() as client:
            resp = await client.post(JINA_RERANK_ENDPOINT, headers=headers, json=payload, timeout=30.0)
        if resp.status_code != 200:
            return scored_chunks[:top_n]
        data = resp.json()
    except (httpx.HTTPError, ValueError, TypeError):
        return scored_chunks[:top_n]

    out: list[tuple[float, KBChunk]] = []
    seen: set[int] = set()
    for item in data.get('results', []):
        if not isinstance(item, dict):
            continue
        try:
            idx = int(item.get('index'))
            score = float(item.get('relevance_score', item.get('score', 0.0)))
        except (TypeError, ValueError):
            continue
        if idx < 0 or idx >= len(scored_chunks) or idx in seen:
            continue
        seen.add(idx)
        out.append((score, scored_chunks[idx][1]))

    if not out:
        return scored_chunks[:top_n]

    for idx, item in enumerate(scored_chunks):
        if len(out) >= top_n:
            break
        if idx not in seen:
            out.append(item)
    return out[:top_n]

async def search_similar_chunks(
    db: AsyncSession,
    kb_ids: List[int],
    query: str,
    top_k: int | None = None,
    min_score: float | None = None,
    source_files_by_kb: dict[int, list[str]] | None = None,
) -> List[Dict[str, Any]]:
    """Search for most similar chunks within the specified knowledge bases."""
    top_k = int(top_k or RAG_TOP_K)
    if top_k < 1:
        top_k = 1
    min_score = float(RAG_MIN_SCORE if min_score is None else min_score)
    if min_score < 0:
        min_score = 0.0
    if min_score > 1:
        min_score = 1.0

    # 1. Embed query
    query_emb = (await get_embeddings([query], task='retrieval.query'))[0]
    if not query_emb:
        return []
    q_vec = np.array(query_emb)
    
    # 2. Fetch all chunks in target KBs
    # (For SQLite without extensions, we fetch all and compute in memory. 
    # For small/medium KBs, <10k chunks, this is fast enough).
    filters = [KBChunk.kb_id.in_(kb_ids)]
    if source_files_by_kb:
        allowed_files = []
        for raw_kb_id, raw_names in source_files_by_kb.items():
            try:
                kb_id = int(raw_kb_id)
            except (TypeError, ValueError):
                continue
            if kb_id not in kb_ids:
                continue
            if not isinstance(raw_names, list):
                continue
            for name in raw_names:
                filename = str(name or '').strip()
                if filename:
                    allowed_files.append((kb_id, filename))
        if allowed_files:
            filters.append(KBChunk.source_file.in_([filename for _, filename in allowed_files]))
        else:
            return []
    result = await db.execute(select(KBChunk).where(*filters))
    chunks = result.scalars().all()
    if source_files_by_kb:
        allowed_pairs = {
            (int(kb_id), filename)
            for kb_id, filenames in source_files_by_kb.items()
            for filename in filenames
        }
        chunks = [c for c in chunks if (int(c.kb_id), c.source_file) in allowed_pairs]
    
    if not chunks:
        return []
        
    scored_chunks = []
    for c in chunks:
        # Load embedding from JSON
        if not isinstance(c.embedding, list) or not c.embedding:
            continue
        vec = np.array(c.embedding)
        if vec.shape != q_vec.shape:
            continue
        denom = np.linalg.norm(q_vec) * np.linalg.norm(vec)
        if denom <= 0:
            continue
        score = float(np.dot(q_vec, vec) / denom)
        if score < min_score:
            continue
        scored_chunks.append((score, c))
        
    # Sort descending
    scored_chunks.sort(key=lambda x: x[0], reverse=True)
    
    candidate_limit = min(len(scored_chunks), max(top_k, RAG_RERANK_CANDIDATES))
    selected_chunks = await _rerank_scored_chunks_with_jina(
        query,
        scored_chunks[:candidate_limit],
        top_n=top_k,
    )

    top_results = []
    for score, chunk in selected_chunks:
        top_results.append({
            'score': float(score),
            'chunk_id': chunk.id,
            'kb_id': chunk.kb_id,
            'source_file': chunk.source_file,
            'content': chunk.content
        })
    return top_results
