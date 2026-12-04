from typing import Any
from sqlalchemy import select
from ..vector_store import search_similar_chunks
from ...database import async_session
from ...models.kb import KnowledgeBase

SCHEMA = {
    'type': 'function',
    'function': {
        'name': 'kb_query',
        'description': '在用户的私有知识库中进行语义检索，查找相关的内部文档块。当用户提问有关内部文档或私有知识时，优先使用此工具。',
        'parameters': {
            'type': 'object',
            'properties': {
                'query': {
                    'type': 'string',
                    'description': '用来搜索的关键词或自然语言问题',
                },
                'kb_ids': {
                    'type': 'array',
                    'items': {'type': 'integer'},
                    'description': '要检索的知识库ID列表（如果上下文提供了ID，必须填入）',
                },
                'top_k': {
                    'type': 'integer',
                    'description': '返回的最多匹配条数，默认 5（范围 1-20）',
                    'minimum': 1,
                    'maximum': 20,
                },
                'min_score': {
                    'type': 'number',
                    'description': '相似度阈值（0~1），低于阈值的分块会被过滤',
                    'minimum': 0,
                    'maximum': 1,
                },
            },
            'required': ['query'],
            'additionalProperties': False,
        },
    }
}

def _normalize_ids(raw) -> list[int]:
    if raw in (None, ''):
        return []
    if not isinstance(raw, list):
        return []
    out: list[int] = []
    seen = set()
    for item in raw:
        try:
            kb_id = int(item)
        except (TypeError, ValueError):
            continue
        if kb_id <= 0 or kb_id in seen:
            continue
        seen.add(kb_id)
        out.append(kb_id)
    return out


def _resolve_target_ids(kb_ids, active_kb_ids) -> list[int]:
    active_ids = _normalize_ids(active_kb_ids)
    if active_ids:
        return active_ids
    return _normalize_ids(kb_ids)


def _normalize_doc_filters(raw) -> dict[int, list[str]]:
    if raw in (None, ''):
        return {}
    if not isinstance(raw, dict):
        return {}
    out: dict[int, list[str]] = {}
    for raw_kb_id, raw_files in raw.items():
        try:
            kb_id = int(raw_kb_id)
        except (TypeError, ValueError):
            continue
        if kb_id <= 0 or not isinstance(raw_files, list):
            continue
        names = []
        seen = set()
        for item in raw_files:
            name = str(item or '').strip()
            if not name or name in seen:
                continue
            seen.add(name)
            names.append(name)
        if names:
            out[kb_id] = names
    return out


async def execute(
    query: str = '',
    kb_ids: list[int] | None = None,
    top_k: int = 5,
    min_score: float | None = None,
    _active_kb_ids: list[int] | None = None,
    _active_kb_docs: dict[int, list[str]] | None = None,
    _user_id: int | None = None,
) -> dict[str, Any]:
    query = str(query or '').strip()
    if not query:
        return {'error': 'query 不能为空'}

    try:
        top_k = int(top_k)
    except (TypeError, ValueError):
        top_k = 5
    if top_k < 1:
        top_k = 1
    if top_k > 20:
        top_k = 20

    if min_score is not None:
        try:
            min_score = float(min_score)
        except (TypeError, ValueError):
            min_score = None

    target_ids = _resolve_target_ids(kb_ids, _active_kb_ids)
    source_files_by_kb = _normalize_doc_filters(_active_kb_docs)
    if source_files_by_kb:
        target_ids = [i for i in source_files_by_kb.keys() if not target_ids or i in target_ids]
    if not target_ids:
        return {'error': '没有可用的知识库ID,请先在会话中选择知识库'}

    try:
        async with async_session() as db:
            if _user_id is not None:
                rows = await db.execute(
                    select(KnowledgeBase.id).where(
                        KnowledgeBase.user_id == int(_user_id),
                        KnowledgeBase.id.in_(target_ids),
                    )
                )
                owned = set(rows.scalars().all())
                target_ids = [i for i in target_ids if i in owned]
                if not target_ids:
                    return {'error': '指定知识库不可访问或不存在'}

            if source_files_by_kb:
                source_files_by_kb = {i: source_files_by_kb[i] for i in target_ids if i in source_files_by_kb}
            results = await search_similar_chunks(db, target_ids, query, top_k=top_k, min_score=min_score, source_files_by_kb=source_files_by_kb or None)

        if not results:
            return {
                'query': query,
                'matches': [],
                'message': '未在指定知识库中找到相关文档',
            }

        formatted_chunks = []
        for r in results:
            formatted_chunks.append({
                'source': r['source_file'],
                'relevance': f"{r['score']:.2f}",
                'content': r['content'],
            })

        return {
            'query': query,
            'kb_ids': target_ids,
            'source_files_by_kb': source_files_by_kb or None,
            'top_k': top_k,
            'min_score': min_score,
            'matches': formatted_chunks,
        }
    except Exception as e:
        return {'error': f'检索知识库时发生内部错误: {str(e)}'}
