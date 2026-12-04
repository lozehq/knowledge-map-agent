from __future__ import annotations

import hashlib
import re
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from ..models.policy import PolicyDocument, PolicyEntity, PolicyEvidence, PolicyRelation
from .policy_relation_engine import enrich_policy_graph_relations


def _sha256(value: str) -> str:
    return hashlib.sha256(str(value or '').encode('utf-8')).hexdigest()


# 标题末尾常见的站点污染后缀（重复抓取时的不同站点会附加各自后缀）
_TITLE_SUFFIX_RE = re.compile(
    r'\s*[-_|·－＿｜]+\s*[^-_|·－＿｜]*?(政府|门户|官网|网站|信息网|新闻网|政企通|公众号)[^-_|·－＿｜]*\s*$'
)
_FULLWIDTH_TO_HALFWIDTH = str.maketrans({
    '（': '(', '）': ')', '【': '[', '】': ']',
    '，': ',', '。': '.', '；': ';', '：': ':',
    '《': '<', '》': '>',
})
_WHITESPACE_RE = re.compile(r'\s+')


def _normalize_title(title: str) -> str:
    """归一化政策标题：剩离「- 某某政府门户网站」这类后缀污染、统一全半角、合并多空格。

    覆盖实际场景：
      - "关于发布XX的通知 - 湖南省人民政府门户网站" → "关于发布XX的通知"
      - "（试行）AI政策" → "(试行)AI政策"
      - "政策 - 政企通 - 长沙市人民政府" → "政策"
    """
    if not title:
        return ''
    text = str(title).strip().translate(_FULLWIDTH_TO_HALFWIDTH)
    # 反复剩离后缀污染（多重污染场景），限制最多 5 轮防止理论性的奇怪输入死循环
    for _ in range(5):
        new_text = _TITLE_SUFFIX_RE.sub('', text).strip()
        if new_text == text or not new_text:
            break
        text = new_text
    return _WHITESPACE_RE.sub(' ', text).strip()


def _normalize_content(text: str) -> str:
    """归一化政策正文：合并所有空白字符（换行、多空格都视为一个空格），剩离首尾。"""
    if not text:
        return ''
    return _WHITESPACE_RE.sub(' ', str(text)).strip()


def _normalized_content_hash(text: str) -> str:
    """对归一化后的正文计算 SHA256。空文本返回空串。"""
    norm = _normalize_content(text)
    return _sha256(norm) if norm else ''


def _host_of_url(url: str) -> str:
    try:
        return urlparse(str(url or '')).hostname or ''
    except Exception:
        return ''


def _as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _dedupe_by_id(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in items:
        item_id = str(item.get('id') or '')
        if not item_id or item_id in seen:
            continue
        seen.add(item_id)
        out.append(item)
    return out


def _manifest_from_record(record: dict[str, Any]) -> dict[str, Any]:
    document = _as_dict(record.get('document'))
    summary = _as_dict(record.get('summary'))
    return {
        'id': document.get('id') or '',
        'title': document.get('title') or '',
        'source_url': document.get('source_url') or '',
        'source_type': document.get('source_type') or 'unknown',
        'classification_status': document.get('classification_status') or 'unknown',
        'extraction_status': document.get('extraction_status') or 'partial',
        'needs_review': bool(document.get('needs_review')),
        'confidence': document.get('confidence') or 0,
        'markdown_path': document.get('markdown_path') or '',
        'collected_at': document.get('collected_at') or '',
        'department': summary.get('department') or '',
        'topics': summary.get('topics') or [],
        'regions': summary.get('regions') or [],
    }


async def _find_existing_document(
    db: AsyncSession,
    document_id: str,
    url_hash: str | None,
    content_hash: str,
    *,
    title: str = '',
    content_text: str = '',
) -> PolicyDocument | None:
    """查找已存在的活跃政策。由精确到模糊逐步兑现：

      1. document_id 精确匹配
      2. url_hash 精确匹配 (同 URL)
      3. content_hash 字节级精确匹配 (完全相同原文)
      4. 归一化内容 hash 匹配 (忕略空白差异的同一篇政策)
      5. 归一化标题匹配 (同一标题，只是站点后缀不同)

    只要命中任一级就作为重复的“同一篇”，调用方在 upsert 时会复用原记录而不新增。
    """
    result = await db.execute(select(PolicyDocument).where(PolicyDocument.document_id == document_id))
    existing = result.scalar_one_or_none()
    if existing:
        return existing
    if url_hash:
        result = await db.execute(
            select(PolicyDocument).where(
                PolicyDocument.url_hash == url_hash,
                PolicyDocument.status != 'deleted',
            )
        )
        existing = result.scalar_one_or_none()
        if existing:
            return existing
    if content_hash:
        result = await db.execute(
            select(PolicyDocument).where(
                PolicyDocument.content_hash == content_hash,
                PolicyDocument.status != 'deleted',
            )
        )
        existing = result.scalars().first()
        if existing:
            return existing

    # 4 + 5: 归一化匹配。需要扫描所有活跃文档（在内存里计算 hash/normalize），
    # 作为 Surgical 方案不引入新的数据库列 (avoid alembic migration)。n 通常 < 500，可接受。
    norm_title = _normalize_title(title)
    norm_content_hash = _normalized_content_hash(content_text)
    if not (norm_title or norm_content_hash):
        return None
    result = await db.execute(
        select(PolicyDocument).where(PolicyDocument.status != 'deleted')
    )
    for doc in result.scalars():
        if norm_content_hash and _normalized_content_hash(doc.content_text or '') == norm_content_hash:
            return doc
        if norm_title and _normalize_title(doc.title or '') == norm_title:
            return doc
    return None


async def _upsert_entity(db: AsyncSession, node: dict[str, Any]) -> PolicyEntity:
    entity_key = str(node.get('id') or '')
    if not entity_key:
        entity_key = f"{node.get('type') or 'Entity'}:{_sha256(str(node.get('label') or ''))[:16]}"
    result = await db.execute(select(PolicyEntity).where(PolicyEntity.entity_key == entity_key))
    entity = result.scalar_one_or_none()
    if entity is None:
        entity = PolicyEntity(entity_key=entity_key)
        db.add(entity)
    entity.entity_type = str(node.get('type') or 'Entity')[:80]
    entity.name = str(node.get('label') or entity_key)[:500]
    entity.normalized_name = entity.name.strip().lower()[:500]
    entity.metadata_json = dict(node)
    await db.flush()
    return entity


async def upsert_policy_record(db: AsyncSession, record: dict[str, Any], *, user_id: int | None = None) -> PolicyDocument:
    """Persist one extracted policy record as the transactional source of truth.

    The legacy record is stored verbatim for API/graph compatibility while
    normalized document/entity/evidence/relation tables provide constraints and
    query indexes. Relations/evidence for an existing document are rebuilt from
    the latest extraction so repeated imports stay idempotent.
    """
    document = _as_dict(record.get('document'))
    summary = _as_dict(record.get('summary'))
    document_id = str(document.get('id') or '').strip()
    if not document_id:
        raise ValueError('policy record missing document.id')

    source_url = str(document.get('source_url') or '')
    content_text = str(record.get('content_text') or '')
    if not content_text:
        content_text = str(record.get('markdown') or '')
    content_hash = _sha256(content_text) if content_text else ''
    url_hash = _sha256(source_url.strip()) if source_url.strip() else None

    doc = await _find_existing_document(
        db, document_id, url_hash, content_hash,
        title=str(document.get('title') or ''),
        content_text=content_text,
    )
    if doc is None:
        doc = PolicyDocument(document_id=document_id)
        db.add(doc)
    doc.document_id = document_id
    doc.title = str(document.get('title') or document_id)[:500]
    doc.source_url = source_url[:2048]
    doc.source_type = str(document.get('source_type') or 'unknown')[:40]
    doc.source_host = _host_of_url(source_url)[:255]
    doc.region = ','.join(str(x) for x in _as_list(summary.get('regions'))[:5])[:120]
    doc.department = str(summary.get('department') or '')[:200]
    doc.publish_date = str(document.get('published_at') or '')[:80]
    doc.classification_status = str(document.get('classification_status') or 'unknown')[:40]
    doc.extraction_status = str(document.get('extraction_status') or 'partial')[:40]
    doc.needs_review = bool(document.get('needs_review'))
    try:
        doc.confidence = float(document.get('confidence') or 0)
    except (TypeError, ValueError):
        doc.confidence = 0.0
    doc.summary_json = summary
    doc.fetch_meta_json = _as_dict(document.get('fetch_meta'))
    doc.tags_json = _as_list(document.get('tags'))
    doc.content_text = content_text
    doc.markdown = str(record.get('markdown') or '')
    doc.markdown_path = str(document.get('markdown_path') or '')[:1000]
    doc.raw_path = str(document.get('raw_path') or '')[:1000]
    doc.content_hash = content_hash
    doc.url_hash = url_hash
    if user_id is not None:
        doc.created_by_user_id = user_id
    doc.status = 'active'
    doc.legacy_record_json = record
    await db.flush()

    await db.execute(delete(PolicyRelation).where(PolicyRelation.document_pk == doc.id))
    await db.execute(delete(PolicyEvidence).where(PolicyEvidence.document_pk == doc.id))
    await db.flush()

    node_map: dict[str, PolicyEntity] = {}
    for node in _as_list(record.get('nodes')):
        if not isinstance(node, dict):
            continue
        entity = await _upsert_entity(db, node)
        node_map[str(node.get('id') or entity.entity_key)] = entity

    evidence_map: dict[str, PolicyEvidence] = {}
    for item in _as_list(record.get('evidence')):
        if not isinstance(item, dict):
            continue
        evidence_key = str(item.get('id') or '')
        if not evidence_key:
            evidence_key = f"evidence:{_sha256(document_id + str(item.get('snippet') or ''))[:16]}"
        ev = PolicyEvidence(
            document_pk=doc.id,
            evidence_key=evidence_key,
            evidence_type=str(item.get('kind') or item.get('type') or 'source')[:80],
            text=str(item.get('text') or item.get('snippet') or ''),
            snippet=str(item.get('snippet') or '')[:4000],
            confidence=float(item.get('confidence') or 0),
            metadata_json=dict(item),
        )
        db.add(ev)
        await db.flush()
        evidence_map[evidence_key] = ev

    for edge in _as_list(record.get('edges')):
        if not isinstance(edge, dict):
            continue
        source = node_map.get(str(edge.get('source') or ''))
        target = node_map.get(str(edge.get('target') or ''))
        if source is None or target is None:
            continue
        evidence_ids = [str(x) for x in _as_list(edge.get('evidence_ids'))]
        evidence = next((evidence_map[eid] for eid in evidence_ids if eid in evidence_map), None)
        relation = PolicyRelation(
            source_entity_id=source.id,
            target_entity_id=target.id,
            document_pk=doc.id,
            evidence_pk=evidence.id if evidence else None,
            relation_type=str(edge.get('type') or 'RELATED_TO')[:80],
            weight=float(edge.get('confidence') or 1),
            metadata_json=dict(edge),
        )
        db.add(relation)
    await db.flush()
    return doc


async def import_legacy_record(db: AsyncSession, record: dict[str, Any], *, user_id: int | None = None) -> PolicyDocument:
    return await upsert_policy_record(db, record, user_id=user_id)


async def list_policy_documents(db: AsyncSession, filters: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    filters = filters or {}
    stmt = select(PolicyDocument).where(PolicyDocument.status != 'deleted')
    if filters.get('region'):
        stmt = stmt.where(PolicyDocument.region.contains(str(filters['region'])))
    if filters.get('department'):
        stmt = stmt.where(PolicyDocument.department.contains(str(filters['department'])))
    stmt = stmt.order_by(PolicyDocument.created_at.desc(), PolicyDocument.id.desc())
    docs = (await db.execute(stmt)).scalars().all()
    return [_manifest_from_record(_as_dict(doc.legacy_record_json)) for doc in docs]


async def get_policy_document(db: AsyncSession, document_id: str) -> dict[str, Any] | None:
    result = await db.execute(
        select(PolicyDocument).where(
            PolicyDocument.document_id == document_id,
            PolicyDocument.status != 'deleted',
        )
    )
    doc = result.scalar_one_or_none()
    if not doc:
        return None
    record = _as_dict(doc.legacy_record_json)
    # 始终用最新模板/清洗规则重新生成 reader_markdown，确保净化逻辑即时生效（无需重跑采集）
    from .policy_vault import _build_reader_markdown  # 函数内 import 避免循环依赖
    record['reader_markdown'] = _build_reader_markdown(record)
    return record


async def export_legacy_graph_shape(db: AsyncSession, filters: dict[str, Any] | None = None) -> dict[str, Any]:
    docs = await list_policy_documents(db, filters=filters)
    records: list[dict[str, Any]] = []
    for item in docs:
        record = await get_policy_document(db, str(item.get('id') or ''))
        if record:
            records.append(record)

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    evidence: list[dict[str, Any]] = []
    for record in records:
        nodes.extend([x for x in _as_list(record.get('nodes')) if isinstance(x, dict)])
        edges.extend([x for x in _as_list(record.get('edges')) if isinstance(x, dict)])
        evidence.extend([x for x in _as_list(record.get('evidence')) if isinstance(x, dict)])
    valid_node_ids = {str(node.get('id') or '') for node in nodes}
    edges = [
        edge for edge in edges
        if str(edge.get('source') or '') in valid_node_ids and str(edge.get('target') or '') in valid_node_ids
    ]
    return {
        'nodes': _dedupe_by_id(nodes),
        'edges': _dedupe_by_id(edges),
        'evidence': _dedupe_by_id(evidence),
        'documents': docs,
    }


async def get_policy_graph(db: AsyncSession, filters: dict[str, Any] | None = None) -> dict[str, Any]:
    return enrich_policy_graph_relations(await export_legacy_graph_shape(db, filters=filters))


async def soft_delete_policy_document(db: AsyncSession, document_id: str) -> bool:
    result = await db.execute(select(PolicyDocument).where(PolicyDocument.document_id == document_id))
    doc = result.scalar_one_or_none()
    if doc is None or doc.status == 'deleted':
        return False
    doc.status = 'deleted'
    await db.flush()
    return True


async def find_duplicate_groups(db: AsyncSession) -> list[dict[str, Any]]:
    """识别活跃政策中的重复组。按 url_hash > content_hash > title 三级匹配。

    每个 doc 只属于一个 group。每组中 content_text 最长的视为主版本，其余为重复 (软删除候选)。
    返回 list[dict]，每个 dict 含 reason, primary, duplicates。
    """
    result = await db.execute(
        select(PolicyDocument).where(PolicyDocument.status != 'deleted')
    )
    docs = list(result.scalars().all())

    processed: set[int] = set()
    groups: list[dict[str, Any]] = []

    def _summary(d: PolicyDocument) -> dict[str, Any]:
        return {
            'document_id': d.document_id,
            'title': d.title,
            'source_url': d.source_url,
            'content_len': len(d.content_text or ''),
            'created_at': d.created_at.isoformat() if d.created_at else '',
        }

    # 三轮扫描：同一个 url_hash > 归一化内容 hash > 归一化标题 视为重复。
    # 归一化后能识别“同一篇但后缀被某个站点污染”/“全角半角不一致”/“多一个换行”这类非字节级重复。
    rounds: list[tuple[Any, str]] = [
        (lambda d: f'url:{d.url_hash}' if d.url_hash else None, 'url'),
        (
            lambda d: f'content:{_normalized_content_hash(d.content_text or "")}' if (d.content_text or '').strip() else None,
            'content',
        ),
        (
            lambda d: f'title:{_normalize_title(d.title or "")}' if _normalize_title(d.title or '') else None,
            'title',
        ),
    ]
    for keyfn, reason in rounds:
        buckets: dict[str, list[PolicyDocument]] = {}
        for d in docs:
            if d.id in processed:
                continue
            k = keyfn(d)
            if not k:
                continue
            buckets.setdefault(k, []).append(d)
        for items in buckets.values():
            if len(items) < 2:
                continue
            # 保留 content_text 最长的为主版本
            items.sort(key=lambda d: -len(d.content_text or ''))
            primary, duplicates = items[0], items[1:]
            for d in items:
                processed.add(d.id)
            groups.append({
                'reason': reason,
                'primary': _summary(primary),
                'duplicates': [_summary(d) for d in duplicates],
            })
    return groups


async def cleanup_duplicate_policies(db: AsyncSession) -> dict[str, Any]:
    """识别并软删除所有重复政策。保留内容最完整的版本。"""
    groups = await find_duplicate_groups(db)
    removed_ids: list[str] = []
    for group in groups:
        for dup in group['duplicates']:
            success = await soft_delete_policy_document(db, dup['document_id'])
            if success:
                removed_ids.append(dup['document_id'])
    return {
        'removed_count': len(removed_ids),
        'group_count': len(groups),
        'removed_ids': removed_ids,
        'groups': groups,
    }


async def has_policy_documents(db: AsyncSession) -> bool:
    result = await db.execute(select(PolicyDocument.id).where(PolicyDocument.status != 'deleted').limit(1))
    return result.scalar_one_or_none() is not None
