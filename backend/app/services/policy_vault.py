from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from ..config import (
    POLICY_VAULT_DIR as _CFG_VAULT_DIR,
    POLICY_VAULT_GRAPH_DIR as _CFG_GRAPH_DIR,
    POLICY_VAULT_MARKDOWN_DIR as _CFG_MARKDOWN_DIR,
    POLICY_VAULT_RAW_DIR as _CFG_RAW_DIR,
)
from ..database import async_session
from .policy_relation_engine import enrich_policy_graph_relations, extract_region_mentions
from .policy_repository import upsert_policy_record
from .tools.tool_runtime import execute_tool_robust


POLICY_VAULT_DIR = Path(_CFG_VAULT_DIR)
POLICY_VAULT_MARKDOWN_DIR = Path(_CFG_MARKDOWN_DIR)
POLICY_VAULT_GRAPH_DIR = Path(_CFG_GRAPH_DIR)
POLICY_VAULT_RAW_DIR = Path(_CFG_RAW_DIR)

_MANIFEST_PATH = POLICY_VAULT_GRAPH_DIR / 'manifest.json'
_NODES_PATH = POLICY_VAULT_GRAPH_DIR / 'nodes.json'
_EDGES_PATH = POLICY_VAULT_GRAPH_DIR / 'edges.json'
_EVIDENCE_PATH = POLICY_VAULT_GRAPH_DIR / 'evidence.json'
_DOC_JSON_DIR = POLICY_VAULT_GRAPH_DIR / 'documents'

_STORE_LOCK = asyncio.Lock()

_TOPIC_KEYWORDS: dict[str, tuple[str, ...]] = {
    'AI大模型': ('大模型', 'foundation model', '基础模型', '行业大模型'),
    '智能体': ('智能体', 'agent'),
    '算力券': ('算力券', '算力补贴', '算力服务'),
    '场景创新': ('场景创新', '示范场景', '应用场景'),
    '数据要素': ('数据要素', '数据集', '语料', '高质量数据'),
    '制造业': ('制造业', '工业', '工厂', '智造'),
    '资金申报': ('申报', '申报指南', '资金支持', '专项资金'),
}

_ENTERPRISE_TYPE_KEYWORDS = (
    '企业', '中小企业', '制造业企业', '科技企业', '工业企业', '链主企业', '平台企业',
)

_DEPARTMENT_PATTERN = re.compile(
    r'((?:[\u4e00-\u9fff]{2,30})(?:人民政府|工业和信息化厅|工业和信息化局|财政厅|财政局|发展和改革委员会|发展改革委|科学技术厅|科技局|委员会|办公室|管理局))'
)
_DATE_PATTERN = re.compile(r'(20\d{2}[年\-/\.]\d{1,2}[月\-/\.]\d{1,2}日?(?:\s*\d{1,2}:\d{2})?)')


def _now_iso() -> str:
    return datetime.now().isoformat(timespec='seconds')


def _ensure_dirs() -> None:
    POLICY_VAULT_DIR.mkdir(parents=True, exist_ok=True)
    POLICY_VAULT_MARKDOWN_DIR.mkdir(parents=True, exist_ok=True)
    POLICY_VAULT_GRAPH_DIR.mkdir(parents=True, exist_ok=True)
    POLICY_VAULT_RAW_DIR.mkdir(parents=True, exist_ok=True)
    _DOC_JSON_DIR.mkdir(parents=True, exist_ok=True)


def _safe_name(value: str, fallback: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', '_', (value or '').strip())
    cleaned = re.sub(r'\s+', ' ', cleaned).strip().strip('.')
    return (cleaned or fallback)[:80]


def _short_hash(*parts: Any) -> str:
    data = '||'.join(str(part or '') for part in parts)
    return hashlib.sha1(data.encode('utf-8')).hexdigest()[:12]


def _load_json_list(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return []
    return raw if isinstance(raw, list) else []


def _save_json(path: Path, payload: Any) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding='utf-8')


def _upsert_by_id(items: list[dict[str, Any]], record: dict[str, Any]) -> list[dict[str, Any]]:
    record_id = str(record.get('id') or '')
    if not record_id:
        return items
    for index, current in enumerate(items):
        if str(current.get('id') or '') == record_id:
            merged = {**current, **record}
            items[index] = merged
            return items
    items.append(record)
    return items


def _first_non_empty(*values: Any) -> str:
    for value in values:
        text = str(value or '').strip()
        if text:
            return text
    return ''


def _host_of_url(url: str) -> str:
    try:
        return urlparse(str(url or '')).hostname or ''
    except Exception:
        return ''


def _looks_like_search_fallback(title: str, content: str, meta: dict[str, Any] | None = None) -> bool:
    meta = meta if isinstance(meta, dict) else {}
    if bool(meta.get('_via_search_fallback')):
        return True
    title_text = str(title or '').strip()
    body = str(content or '')
    if title_text.startswith('搜索兜底召回:'):
        return True
    fallback_markers = ('搜索引擎兜底召回', '原始 URL:', '兜底查询:', '调用引擎:')
    return all(marker in body for marker in fallback_markers)


def _record_is_search_fallback(record: dict[str, Any]) -> bool:
    document = record.get('document') if isinstance(record.get('document'), dict) else {}
    markdown = str(record.get('markdown') or '')
    return _looks_like_search_fallback(
        str(document.get('title') or ''),
        markdown,
        document.get('fetch_meta') if isinstance(document.get('fetch_meta'), dict) else {},
    )


def _document_record_path(document_id: str) -> Path:
    return _DOC_JSON_DIR / f"{document_id.replace(':', '_')}.json"


def _load_document_record(document_id: str) -> dict[str, Any] | None:
    path = _document_record_path(document_id)
    if not path.exists():
        return None
    try:
        raw = json.loads(path.read_text(encoding='utf-8'))
    except Exception:
        return None
    return raw if isinstance(raw, dict) else None


def _fallback_display_title(document: dict[str, Any], document_id: str) -> str:
    source_url = str(document.get('source_url') or '')
    host = _host_of_url(source_url)
    path_hint = ''
    try:
        parts = [part for part in (urlparse(source_url).path or '').split('/') if part]
        if parts:
            tail = '/'.join(parts[-2:] if len(parts) > 1 else parts)
            tail = re.sub(r'\.(html?|php|aspx?|jsp|do)$', '', tail, flags=re.I).strip('/')
            if tail:
                path_hint = f' / {tail[:42]}'
    except Exception:
        path_hint = ''
    return f"原文未完成提取：{host or document.get('title') or document_id}{path_hint}"


def _decorate_fallback_document_meta(document: dict[str, Any], document_id: str) -> dict[str, Any]:
    return {
        **document,
        'title': _fallback_display_title(document, document_id),
        'classification_status': 'needs_source_fetch',
        'extraction_status': 'fallback_only',
        'needs_review': True,
        'confidence': 0,
    }


def _decorate_manifest_documents(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    decorated: list[dict[str, Any]] = []
    for item in items:
        document_id = str(item.get('id') or '')
        record = _load_document_record(document_id) if document_id else None
        if record and _record_is_search_fallback(record):
            decorated.append(_decorate_fallback_document_meta(dict(item), document_id))
        else:
            decorated.append(item)
    return decorated


def _find_first_line_with(text: str, needle: str) -> str:
    for line in text.splitlines():
        if needle in line:
            return line.strip()[:500]
    return needle


def _find_topic_snippet(text: str, keywords: tuple[str, ...]) -> str:
    for keyword in keywords:
        line = _find_first_line_with(text, keyword)
        if line and line != keyword:
            return line
    return keywords[0]


def _extract_department(title: str, content: str, hint: str | None) -> tuple[str | None, str | None]:
    if hint and hint.strip():
        return hint.strip(), hint.strip()
    text = '\n'.join([title, *content.splitlines()[:40]])
    explicit = re.search(r'(?:发布单位|发布部门|发文单位)[：: ]*([^\n]{2,60})', text)
    if explicit:
        value = explicit.group(1).strip()
        return value, explicit.group(0).strip()
    match = _DEPARTMENT_PATTERN.search(text)
    if match:
        return match.group(1).strip(), match.group(0).strip()
    return None, None


def _extract_regions(title: str, content: str, hint: str | None) -> list[tuple[str, str]]:
    if hint and hint.strip():
        parsed_hint = extract_region_mentions(hint.strip(), limit=1)
        return parsed_hint or [(hint.strip(), hint.strip())]
    text = '\n'.join([title, *content.splitlines()[:120]])
    return extract_region_mentions(text, limit=5)


def _extract_topics(content: str) -> list[tuple[str, str]]:
    text = content[:20000]
    found: list[tuple[str, str]] = []
    for topic, keywords in _TOPIC_KEYWORDS.items():
        if any(keyword in text for keyword in keywords):
            found.append((topic, _find_topic_snippet(text, keywords)))
    return found


def _extract_deadlines(content: str) -> list[tuple[str, str]]:
    results: list[tuple[str, str]] = []
    for line in content.splitlines():
        clean = line.strip()
        if not clean:
            continue
        if '截止' not in clean and '申报时间' not in clean and '截至' not in clean:
            continue
        date_match = _DATE_PATTERN.search(clean)
        if date_match:
            results.append((date_match.group(1), clean[:500]))
    return results[:5]


def _extract_benefits(content: str) -> list[tuple[str, str]]:
    results: list[tuple[str, str]] = []
    for line in content.splitlines():
        clean = line.strip()
        if not clean:
            continue
        if any(keyword in clean for keyword in ('补贴', '奖励', '奖补', '补助', '资助', '资金支持')):
            results.append((clean[:120], clean[:500]))
    return results[:8]


def _extract_requirements(content: str) -> list[tuple[str, str]]:
    results: list[tuple[str, str]] = []
    for line in content.splitlines():
        clean = line.strip()
        if not clean:
            continue
        if any(keyword in clean for keyword in ('申报条件', '申报对象', '支持对象', '适用对象', '申报要求', '申报材料')):
            results.append((clean[:120], clean[:500]))
    return results[:10]


def _extract_enterprise_types(content: str) -> list[tuple[str, str]]:
    results: list[tuple[str, str]] = []
    for line in content.splitlines():
        clean = line.strip()
        if not clean:
            continue
        if any(keyword in clean for keyword in _ENTERPRISE_TYPE_KEYWORDS):
            results.append((clean[:120], clean[:500]))
    return results[:8]


def _extract_clauses(content: str) -> list[dict[str, str]]:
    clauses: list[dict[str, str]] = []
    for line in content.splitlines():
        clean = line.strip()
        if not clean:
            continue
        if re.match(r'^(第[一二三四五六七八九十百]+条|[一二三四五六七八九十]+、|\d+\.)', clean):
            clauses.append({
                'heading': clean[:120],
                'snippet': clean[:500],
            })
    return clauses[:20]


def _build_frontmatter(meta: dict[str, Any]) -> str:
    frontmatter = yaml.safe_dump(meta, allow_unicode=True, sort_keys=False).strip()
    return f'---\n{frontmatter}\n---\n'


def _filter_short_values(values: Any, max_len: int = 100) -> list[str]:
    """过滤掉规则抽取爆字段（超过 max_len 字符的项），保护用户体验。

    规则式抽取常常把整个段落塞进 benefits / requirements / enterprise_types，
    导致阅读器里出现大段奇怪的拼接文本。短句更可能是真实结构化字段。
    """
    if not values:
        return []
    out: list[str] = []
    for value in values:
        text = str(value or '').strip()
        if not text or len(text) > max_len:
            continue
        out.append(text)
    return out


def _build_markdown(meta: dict[str, Any], content: str, summary: dict[str, Any]) -> str:
    # 长字段过滤：超过限长的多半是规则抽错了，宁可显示"未识别"也不显示垃圾
    deadlines = _filter_short_values(summary.get('deadlines'), 60)
    benefits = _filter_short_values(summary.get('benefits'), 100)
    requirements = _filter_short_values(summary.get('requirements'), 100)
    enterprise_types = _filter_short_values(summary.get('enterprise_types'), 60)
    department = str(summary.get('department') or '').strip()
    if len(department) > 60:
        department = ''

    lines = [
        _build_frontmatter(meta),
        f"# {meta['title']}",
        '',
        '## 一、政策摘要',
        f"- 发布部门：{department or '未识别'}",
        f"- 适用地区：{', '.join(summary.get('regions') or []) or '未识别'}",
        f"- 政策主题：{', '.join(summary.get('topics') or []) or '未识别'}",
        f"- 截止时间：{', '.join(deadlines) or '未识别'}",
        f"- 补贴/奖励：{'; '.join(benefits) or '未识别'}",
        f"- 申报条件：{'; '.join(requirements) or '未识别'}",
        f"- 适用企业：{'; '.join(enterprise_types) or '未识别'}",
        '',
        '## 二、政策正文',
        content.strip(),
        '',
    ]
    return '\n'.join(lines)


def _strip_markdown_frontmatter(markdown: str) -> str:
    return re.sub(r'^---[\s\S]*?---\s*', '', str(markdown or '')).strip()


_POLICY_BODY_NOISE_PATTERNS = [
    r'^\s*当前位置\s*[:：]',                                     # "当前位置：政务公开"
    r'^\s*首页\s*[>›＞→\-]+',                                   # 面包屑首页 > xx > xx
    r'^\s*专栏首页\s*[>›＞→\-]',                                 # "专栏首页 > 政策速递"（政企通门户）
    r'^\s*字体\s*(大小)?\s*[:：]?\s*$',                          # "字体大小：" / "字号"
    r'^\s*字号\s*[:：]?\s*[大中小]?\s*$',
    r'^\s*(打印|分享|收藏|关闭|返回)(本页|页面|文章)?\s*$',          # 操作按钮
    r'^\s*(分享到|分享至)\s*[:：]',                               # "分享到："
    r'^\s*(微信|微博|QQ|微信扫一扫|扫一扫.{0,20})\s*$',             # 社交分享
    r'^\s*来源\s*[:：]\s*\S{1,40}\s*$',                          # 来源（frontmatter 已有）
    r'^\s*信息来源\s*[:：]\s*\S{1,60}\s*$',                       # 政府门户"信息来源：xxx厅"
    r'^\s*发布(时间|日期|于)\s*[:：]\s*\S+\s*$',                   # 发布时间
    r'^\s*发文日期\s*[:：]\s*\S+\s*$',                            # 政府门户"发文日期：2026-04-27"
    r'^\s*发文系统\s*[:：]\s*\S{1,30}\s*$',                       # 政府门户"发文系统：工信"
    r'^\s*层级\s*[:：]\s*\S{1,20}\s*$',                          # 政府门户"层级：省级"
    r'^\s*所在行业\s*[:：]\s*\S{1,80}\s*$',                       # 政府门户"所在行业：xxx"
    r'^\s*(浏览|访问|阅读)(次数|量)?\s*[:：]?\s*\d+\s*$',           # 浏览次数
    r'^\s*责任编辑\s*[:：]',                                     # 责任编辑
    r'^\s*作者\s*[:：]\s*\S{1,30}\s*$',                          # 作者短行
    r'^\s*\d{2,15}\s*$',                                       # 纯数字短行（页面 ID / 残留计数）
    r'^\s*[a-zA-Z][a-zA-Z0-9_]{2,15}\s*$',                     # 纯英文/下划线短行（如 "lysgxj"）
    r'^\s*[\u4e00-\u9fa5]{2,8}_\d{3,}\s*$',                    # "通知公告_158596" 栏目残留
    r'^\s*[\u4e00-\u9fa5]{0,4}\s*[©Copyright].{0,80}$',         # 版权声明
    r'^\s*\d{4}\s*[年./-]\s*\d{1,2}\s*[月./-]?\s*\d{0,2}\s*$',  # 单独一行的纯日期
]
_POLICY_BODY_NOISE_RE = re.compile('|'.join(_POLICY_BODY_NOISE_PATTERNS))


def _clean_policy_body(text: str, title: str = '') -> str:
    """清洗 readability 抓取的政策正文：删导航/页面元数据残留/重复标题，压缩空行。
    保留所有有意义内容；只移除常见的噪音模式。
    """
    if not text:
        return text
    title_clean = (title or '').strip()
    cleaned: list[str] = []
    for raw_line in str(text).split('\n'):
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped:
            # 压缩连续空行，最多保留一个
            if cleaned and cleaned[-1] != '':
                cleaned.append('')
            continue
        if _POLICY_BODY_NOISE_RE.match(stripped):
            continue
        # 标题重复去除：reader 顶部已渲染大标题，正文中所有 H1/裸标题副本直接丢弃
        bare = stripped.lstrip('#').strip()
        if title_clean and bare == title_clean:
            continue
        cleaned.append(line)
    # 去掉首尾空行
    while cleaned and not cleaned[0].strip():
        cleaned.pop(0)
    while cleaned and not cleaned[-1].strip():
        cleaned.pop()
    return '\n'.join(cleaned)


def _extract_reader_body(markdown: str, title: str) -> str:
    text = _strip_markdown_frontmatter(markdown)
    # 兼容新旧 markdown 标题（新："二、政策正文" / 旧："三、自动提取后的政策正文"）
    for marker in ('## 二、政策正文', '## 三、自动提取后的政策正文', '## Content'):
        marker_index = text.find(marker)
        if marker_index >= 0:
            text = text[marker_index + len(marker):].strip()
            break
    text = re.sub(r'^\s*#\s+[^\n]+\n+', '', text, count=1).strip()
    if title:
        title_pattern = re.escape(title.strip())
        text = re.sub(rf'^\s*#\s+{title_pattern}\s*\n+', '', text, count=1).strip()
    return _clean_policy_body(text, title)


def _build_reader_markdown(record: dict[str, Any]) -> str:
    document = record.get('document') if isinstance(record.get('document'), dict) else {}
    summary = record.get('summary') if isinstance(record.get('summary'), dict) else {}
    title = _first_non_empty(document.get('title'), '政策自动整理稿')
    if _record_is_search_fallback(record):
        source_url = str(document.get('source_url') or '')
        host = _host_of_url(source_url)
        review_title = f'原文未完成提取：{host or title}'
        meta = {
            **document,
            'title': review_title,
            'source_url': source_url,
            'source_type': document.get('source_type') or 'web',
            'collected_at': document.get('collected_at') or '',
            'classification_status': 'needs_source_fetch',
            'extraction_status': 'fallback_only',
            'needs_review': True,
            'confidence': 0,
        }
        body = '\n'.join([
            '## 当前状态',
            '',
            '这条记录不是政策正文。历史采集时原网页读取失败，系统只拿到了搜索引擎兜底摘要，因此已停止把它当作本地整理稿展示。',
            '',
            '## 后续处理',
            '',
            '- 重新采集原文链接，优先使用可直接访问的政府原文页。',
            '- 如果页面需要动态渲染，开启浏览器抓取后重试。',
            '- 搜索兜底结果只能作为候选来源线索，不能进入政策图谱正文库。',
        ])
        return _build_markdown(meta, body, {
            **summary,
            'department': '待原文提取',
            'topics': [],
            'deadlines': [],
            'benefits': [],
            'requirements': [],
            'enterprise_types': [],
        })
    body = _extract_reader_body(str(record.get('markdown') or ''), title)
    if not body:
        body = '政策收集器已保存该条记录，但未能提取到可展示正文。请查看来源链或重新采集。'
    meta = {
        **document,
        'title': title,
        'source_url': document.get('source_url') or '',
        'source_type': document.get('source_type') or 'unknown',
        'collected_at': document.get('collected_at') or '',
        'classification_status': document.get('classification_status') or 'unknown',
        'extraction_status': document.get('extraction_status') or 'partial',
        'needs_review': bool(document.get('needs_review')),
        'confidence': document.get('confidence'),
    }
    return _build_markdown(meta, body, summary)


def _make_node(node_type: str, label: str, **attrs: Any) -> dict[str, Any]:
    node_id = f'{node_type}:{_short_hash(node_type, label)}'
    return {
        'id': node_id,
        'type': node_type,
        'label': label,
        **attrs,
    }


def _make_edge(source: str, target: str, edge_type: str, *, evidence_ids: list[str], confidence: float, status: str = 'verified', attrs: dict[str, Any] | None = None) -> dict[str, Any]:
    edge_id = f'{edge_type}:{_short_hash(source, target, edge_type, ",".join(sorted(evidence_ids)))}'
    return {
        'id': edge_id,
        'source': source,
        'target': target,
        'type': edge_type,
        'status': status,
        'confidence': confidence,
        'evidence_ids': evidence_ids,
        'attrs': attrs or {},
    }


def _make_evidence(*, document_id: str, url: str, title: str, snippet: str, confidence: float, kind: str = 'source') -> dict[str, Any]:
    evidence_id = f'evidence:{_short_hash(document_id, url, title, snippet[:120], kind)}'
    return {
        'id': evidence_id,
        'type': 'EvidenceSource',
        'document_id': document_id,
        'kind': kind,
        'url': url,
        'title': title,
        'snippet': snippet[:1000],
        'confidence': confidence,
        'created_at': _now_iso(),
    }


def _normalize_content(text: str) -> str:
    normalized = text.replace('\r\n', '\n').replace('\r', '\n')
    normalized = re.sub(r'\n{3,}', '\n\n', normalized)
    return normalized.strip()


def _doc_status(summary: dict[str, Any]) -> tuple[str, str, bool, float]:
    score = 0
    if summary.get('department'):
        score += 1
    if summary.get('regions'):
        score += 1
    if summary.get('topics'):
        score += 1
    if summary.get('deadlines'):
        score += 1
    if summary.get('benefits') or summary.get('requirements'):
        score += 1
    confidence = round(min(0.95, 0.25 + score * 0.12), 2)
    if score >= 4:
        return 'classified', 'structured', False, confidence
    if score >= 2:
        return 'partial', 'partial', True, confidence
    return 'unclassified', 'partial', True, confidence


def _extract_summary(title: str, content: str, *, region_hint: str | None = None, department_hint: str | None = None) -> dict[str, Any]:
    department, department_snippet = _extract_department(title, content, department_hint)
    regions = _extract_regions(title, content, region_hint)
    topics = _extract_topics(content)
    deadlines = _extract_deadlines(content)
    benefits = _extract_benefits(content)
    requirements = _extract_requirements(content)
    enterprise_types = _extract_enterprise_types(content)
    clauses = _extract_clauses(content)
    return {
        'department': department,
        'department_snippet': department_snippet,
        'regions': [value for value, _snippet in regions],
        'region_evidence': regions,
        'topics': [value for value, _snippet in topics],
        'topic_evidence': topics,
        'deadlines': [value for value, _snippet in deadlines],
        'deadline_evidence': deadlines,
        'benefits': [value for value, _snippet in benefits],
        'benefit_evidence': benefits,
        'requirements': [value for value, _snippet in requirements],
        'requirement_evidence': requirements,
        'enterprise_types': [value for value, _snippet in enterprise_types],
        'enterprise_type_evidence': enterprise_types,
        'clauses': clauses,
    }


def _build_graph_records(doc_meta: dict[str, Any], summary: dict[str, Any], *, source_url: str, source_title: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    document_node = _make_node(
        'PolicyDocument',
        doc_meta['title'],
        document_id=doc_meta['id'],
        source_type=doc_meta.get('source_type'),
        classification_status=doc_meta.get('classification_status'),
        extraction_status=doc_meta.get('extraction_status'),
        needs_review=doc_meta.get('needs_review'),
        confidence=doc_meta.get('confidence'),
        markdown_path=doc_meta.get('markdown_path'),
        published_at=doc_meta.get('published_at'),
    )
    base_evidence = _make_evidence(
        document_id=doc_meta['id'],
        url=source_url,
        title=source_title or doc_meta['title'],
        snippet=_first_non_empty(summary.get('department_snippet'), doc_meta['title']),
        confidence=float(doc_meta.get('confidence') or 0.3),
        kind='source',
    )
    evidence_records = [base_evidence]
    nodes = [
        document_node,
        _make_node(
            'EvidenceSource',
            source_title or doc_meta['title'],
            url=source_url,
            confidence=base_evidence['confidence'],
            evidence_id=base_evidence['id'],
        ),
    ]
    edges = [
        _make_edge(document_node['id'], nodes[1]['id'], 'EVIDENCED_BY', evidence_ids=[base_evidence['id']], confidence=base_evidence['confidence']),
    ]

    def add_relation(node_type: str, value: str, snippet: str, edge_type: str) -> None:
        if not value or not snippet:
            return
        node = _make_node(node_type, value, confidence=doc_meta['confidence'])
        evidence = _make_evidence(
            document_id=doc_meta['id'],
            url=source_url,
            title=source_title or doc_meta['title'],
            snippet=snippet,
            confidence=float(doc_meta.get('confidence') or 0.3),
            kind='relation',
        )
        nodes.append(node)
        evidence_records.append(evidence)
        edges.append(
            _make_edge(
                document_node['id'],
                node['id'],
                edge_type,
                evidence_ids=[evidence['id']],
                confidence=evidence['confidence'],
            )
        )

    if summary.get('department') and summary.get('department_snippet'):
        add_relation('Department', summary['department'], summary['department_snippet'], 'ISSUED_BY')

    for value, snippet in summary.get('region_evidence') or []:
        add_relation('Region', value, snippet, 'APPLIES_TO')

    for value, snippet in summary.get('topic_evidence') or []:
        add_relation('Topic', value, snippet, 'HAS_TOPIC')

    for value, snippet in summary.get('deadline_evidence') or []:
        add_relation('Deadline', value, snippet, 'HAS_DEADLINE')

    for value, snippet in summary.get('benefit_evidence') or []:
        add_relation('Benefit', value, snippet, 'HAS_BENEFIT')

    for value, snippet in summary.get('requirement_evidence') or []:
        add_relation('Requirement', value, snippet, 'HAS_REQUIREMENT')

    for value, snippet in summary.get('enterprise_type_evidence') or []:
        add_relation('EnterpriseType', value, snippet, 'APPLIES_TO')

    if '依据' in doc_meta['title'] or '引用' in doc_meta['title']:
        cites_snippet = _find_first_line_with(doc_meta['title'], '依据') or doc_meta['title']
        add_relation('Topic', '上位政策引用', cites_snippet, 'CITES')

    deduped_nodes: list[dict[str, Any]] = []
    for node in nodes:
        deduped_nodes = _upsert_by_id(deduped_nodes, node)

    deduped_edges: list[dict[str, Any]] = []
    for edge in edges:
        deduped_edges = _upsert_by_id(deduped_edges, edge)

    deduped_evidence: list[dict[str, Any]] = []
    for evidence in evidence_records:
        deduped_evidence = _upsert_by_id(deduped_evidence, evidence)

    return deduped_nodes, deduped_edges, deduped_evidence


def _persist_raw_file(document_id: str, filename: str, file_bytes: bytes) -> str:
    safe_name = _safe_name(filename, 'source.bin')
    target = POLICY_VAULT_RAW_DIR / f'{document_id}_{safe_name}'
    target.write_bytes(file_bytes)
    return str(target)


async def _persist_record_to_db(record: dict[str, Any], *, user_id: int | None = None) -> None:
    async with async_session() as db:
        async with db.begin():
            await upsert_policy_record(db, record, user_id=user_id)


async def _persist_document(
    *,
    title: str,
    content: str,
    source_url: str,
    source_type: str,
    tags: list[str],
    region_hint: str | None,
    department_hint: str | None,
    extra_meta: dict[str, Any] | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    _ensure_dirs()
    normalized_content = _normalize_content(content)
    doc_id = f'policy:{_short_hash(title, source_url, normalized_content[:300])}'
    summary = _extract_summary(title, normalized_content, region_hint=region_hint, department_hint=department_hint)
    classification_status, extraction_status, needs_review, confidence = _doc_status(summary)

    filename = f"{datetime.now().strftime('%Y%m%d_%H%M%S')}_{_safe_name(title, 'policy')}_{_short_hash(doc_id, title)[:6]}.md"
    markdown_path = POLICY_VAULT_MARKDOWN_DIR / filename
    doc_meta = {
        'id': doc_id,
        'title': title,
        'source_url': source_url,
        'source_type': source_type,
        'collected_at': _now_iso(),
        'published_at': _first_non_empty(*(summary.get('deadlines') or [])),
        'classification_status': classification_status,
        'extraction_status': extraction_status,
        'needs_review': needs_review,
        'confidence': confidence,
        'tags': tags,
        'markdown_path': str(markdown_path),
    }
    if extra_meta:
        doc_meta.update(extra_meta)

    markdown_text = _build_markdown(doc_meta, normalized_content, summary)
    nodes, edges, evidence = _build_graph_records(
        doc_meta,
        summary,
        source_url=source_url,
        source_title=title,
    )
    document_payload = {
        'document': doc_meta,
        'summary': summary,
        'markdown': markdown_text,
        'content_text': normalized_content,
        'nodes': nodes,
        'edges': edges,
        'evidence': evidence,
    }

    db_user_id = user_id
    if db_user_id is None and isinstance(extra_meta, dict):
        db_user_id = extra_meta.get('ingested_by_user_id')
    await _persist_record_to_db(document_payload, user_id=db_user_id)

    async with _STORE_LOCK:
        markdown_path.write_text(markdown_text, encoding='utf-8')
        (_DOC_JSON_DIR / f"{doc_id.replace(':', '_')}.json").write_text(
            json.dumps(document_payload, ensure_ascii=False, indent=2),
            encoding='utf-8',
        )

        manifest = _load_json_list(_MANIFEST_PATH)
        manifest = [item for item in manifest if str(item.get('id') or '') != doc_id]
        manifest.insert(0, {
            'id': doc_id,
            'title': title,
            'source_url': source_url,
            'source_type': source_type,
            'classification_status': classification_status,
            'extraction_status': extraction_status,
            'needs_review': needs_review,
            'confidence': confidence,
            'markdown_path': str(markdown_path),
            'collected_at': doc_meta['collected_at'],
            'topics': summary.get('topics') or [],
            'regions': summary.get('regions') or [],
        })
        _save_json(_MANIFEST_PATH, manifest)

        existing_nodes = _load_json_list(_NODES_PATH)
        for node in nodes:
            existing_nodes = _upsert_by_id(existing_nodes, node)
        _save_json(_NODES_PATH, existing_nodes)

        existing_edges = _load_json_list(_EDGES_PATH)
        for edge in edges:
            existing_edges = _upsert_by_id(existing_edges, edge)
        _save_json(_EDGES_PATH, existing_edges)

        existing_evidence = _load_json_list(_EVIDENCE_PATH)
        for item in evidence:
            existing_evidence = _upsert_by_id(existing_evidence, item)
        _save_json(_EVIDENCE_PATH, existing_evidence)

    return {
        'document': doc_meta,
        'summary': {
            'department': summary.get('department'),
            'regions': summary.get('regions') or [],
            'topics': summary.get('topics') or [],
            'deadlines': summary.get('deadlines') or [],
            'benefits': summary.get('benefits') or [],
            'requirements': summary.get('requirements') or [],
            'enterprise_types': summary.get('enterprise_types') or [],
            'clauses': summary.get('clauses') or [],
        },
        'graph': {
            'node_count': len(nodes),
            'edge_count': len(edges),
            'evidence_count': len(evidence),
        },
        'markdown_path': str(markdown_path),
    }


async def collect_policy_from_url(
    *,
    url: str,
    user_id: int | None = None,
    title_hint: str | None = None,
    source_type: str = 'web',
    tags: list[str] | None = None,
    region_hint: str | None = None,
    department_hint: str | None = None,
    max_chars: int = 30000,
    use_browser: bool = False,
) -> dict[str, Any]:
    result = await execute_tool_robust(
        'fetch_url',
        {
            'url': url,
            'max_chars': max_chars,
            'use_browser': use_browser,
        },
        ctx={'user_id': user_id} if user_id else None,
    )
    if not result.get('ok'):
        raise ValueError(str(result.get('error') or 'fetch_url 执行失败'))
    inner = result.get('result') if isinstance(result.get('result'), dict) else {}
    if inner.get('error'):
        raise ValueError(str(inner.get('error')))
    title = _first_non_empty(inner.get('title'), title_hint, url)
    content = str(inner.get('content') or '').strip()
    if not content:
        raise ValueError('抓取成功但正文为空')
    if _looks_like_search_fallback(title, content, inner):
        raise ValueError(
            '原文抓取失败，仅获得搜索兜底摘要，已拒绝作为政策正文入库。'
            '请更换可直接访问的政策原文链接，或开启浏览器抓取后重试。'
        )
    return await _persist_document(
        title=title,
        content=content,
        source_url=str(inner.get('url') or url),
        source_type=source_type,
        tags=list(tags or []),
        region_hint=region_hint,
        department_hint=department_hint,
        extra_meta={
            'char_count': int(inner.get('char_count') or len(content)),
            'fetch_meta': {
                key: value for key, value in inner.items()
                if key not in {'content'}
            },
        },
        user_id=user_id,
    )


async def collect_policy_from_text(
    *,
    title: str,
    content: str,
    source_url: str = '',
    source_type: str = 'manual',
    tags: list[str] | None = None,
    region_hint: str | None = None,
    department_hint: str | None = None,
    extra_meta: dict[str, Any] | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    return await _persist_document(
        title=title,
        content=content,
        source_url=source_url,
        source_type=source_type,
        tags=list(tags or []),
        region_hint=region_hint,
        department_hint=department_hint,
        extra_meta=extra_meta,
        user_id=user_id,
    )


async def collect_policy_from_chat_fetch(
    *,
    url: str,
    title: str,
    content: str,
    fetch_meta: dict[str, Any] | None = None,
    user_id: int | None = None,
    source_type: str = 'web',
    region_hint: str | None = None,
    department_hint: str | None = None,
    tags: list[str] | None = None,
) -> dict[str, Any]:
    """Persist a policy doc using content already fetched by chat tools.

    "chat-friendly" sibling of collect_policy_from_url: instead of re-fetching,
    take the title/content/meta that chat.py's tool loop already obtained via
    fetch_url/wechat_fetch and run only the extraction+graph+persist phases.
    Cost: 0 network calls, just regex + IO.

    Rejects search-fallback content the same way collect_policy_from_url does:
    chat sessions must not silently fill the vault with search-engine summaries
    pretending to be policy text.

    fetch_meta is stored under extra_meta.fetch_meta (minus `content`) so the
    persisted document carries full provenance (engine, browser flag, char
    counts, sogou redirect, ...) for later auditing.

    Raises:
        ValueError: title or content empty, or content looks like a search
                    fallback page.
    """
    clean_title = (title or '').strip()
    clean_content = (content or '').strip()
    if not clean_title:
        raise ValueError('title 不能为空')
    if not clean_content:
        raise ValueError('content 不能为空')
    meta = fetch_meta if isinstance(fetch_meta, dict) else {}
    if _looks_like_search_fallback(clean_title, clean_content, meta):
        raise ValueError('已拒绝沉淀: 内容判定为搜索引擎兜底摘要, 不是政策正文')
    extra_meta: dict[str, Any] = {
        'char_count': int(meta.get('char_count') or len(clean_content)),
        'ingest_source': 'chat_auto',
        'fetch_meta': {k: v for k, v in meta.items() if k != 'content'},
    }
    if user_id is not None:
        extra_meta['ingested_by_user_id'] = user_id
    safe_source_type = source_type if source_type in {'web', 'wechat', 'file', 'manual'} else 'web'
    return await _persist_document(
        title=clean_title,
        content=clean_content,
        source_url=(url or '').strip(),
        source_type=safe_source_type,
        tags=list(tags or []),
        region_hint=region_hint,
        department_hint=department_hint,
        extra_meta=extra_meta,
        user_id=user_id,
    )


async def collect_policy_from_file(
    *,
    filename: str,
    file_bytes: bytes,
    extracted_text: str,
    source_type: str = 'file',
    tags: list[str] | None = None,
    region_hint: str | None = None,
    department_hint: str | None = None,
    user_id: int | None = None,
) -> dict[str, Any]:
    title = Path(filename).stem or filename
    record = await _persist_document(
        title=title,
        content=extracted_text,
        source_url='',
        source_type=source_type,
        tags=list(tags or []),
        region_hint=region_hint,
        department_hint=department_hint,
        extra_meta={'original_filename': filename},
        user_id=user_id,
    )
    raw_path = _persist_raw_file(record['document']['id'], filename, file_bytes)
    record['document']['raw_path'] = raw_path
    return record


def load_policy_manifest() -> list[dict[str, Any]]:
    _ensure_dirs()
    return _decorate_manifest_documents(_load_json_list(_MANIFEST_PATH))


def is_url_ingested(url: str) -> str | None:
    """Check if a URL is already ingested into the policy vault.

    Returns the existing document_id (str) if a manifest entry has matching
    source_url, None otherwise. Used by chat auto-ingest to short-circuit
    re-extracting/re-writing URLs already in the vault.

    Implementation: O(N) scan of the manifest. N is typically a few hundred
    for this product; switch to a url→doc_id index file if that ever exceeds
    ~10k entries.

    URLs are matched as opaque exact strings (no normalization). The same
    article reached via two different surface URLs (UTM-stripped vs not) will
    hash to different doc_ids in the persistence layer anyway, so we do not
    try to normalize here — accept occasional surface-form duplicates as the
    cost of avoiding false negatives.
    """
    if not isinstance(url, str):
        return None
    target = url.strip()
    if not target:
        return None
    for item in _load_json_list(_MANIFEST_PATH):
        if str(item.get('source_url') or '').strip() == target:
            doc_id = str(item.get('id') or '').strip()
            if doc_id:
                return doc_id
    return None


def load_policy_graph() -> dict[str, Any]:
    _ensure_dirs()
    documents = _decorate_manifest_documents(_load_json_list(_MANIFEST_PATH))
    fallback_docs = {
        str(item.get('id') or ''): item
        for item in documents
        if item.get('extraction_status') == 'fallback_only'
    }
    nodes = _load_json_list(_NODES_PATH)
    if fallback_docs:
        patched_nodes: list[dict[str, Any]] = []
        for node in nodes:
            document_id = str(node.get('document_id') or '')
            if node.get('type') == 'PolicyDocument' and document_id in fallback_docs:
                fallback_doc = fallback_docs[document_id]
                patched_nodes.append({
                    **node,
                    'label': fallback_doc.get('title') or node.get('label'),
                    'classification_status': 'needs_source_fetch',
                    'extraction_status': 'fallback_only',
                    'needs_review': True,
                    'confidence': 0,
                })
            else:
                patched_nodes.append(node)
        nodes = patched_nodes
    return enrich_policy_graph_relations({
        'nodes': nodes,
        'edges': _load_json_list(_EDGES_PATH),
        'evidence': _load_json_list(_EVIDENCE_PATH),
        'documents': documents,
    })


async def delete_policy_document(document_id: str) -> bool:
    """删除政策文档及其相关的图谱数据"""
    _ensure_dirs()
    async with _STORE_LOCK:
        # 1. 从 manifest 移除
        manifest = _load_json_list(_MANIFEST_PATH)
        doc_entry = next((item for item in manifest if str(item.get('id') or '') == document_id), None)
        if not doc_entry:
            return False
        manifest = [item for item in manifest if str(item.get('id') or '') != document_id]
        _save_json(_MANIFEST_PATH, manifest)

        # 2. 从 nodes 移除相关节点
        nodes = _load_json_list(_NODES_PATH)
        nodes = [n for n in nodes if str(n.get('document_id') or '') != document_id]
        _save_json(_NODES_PATH, nodes)

        # 3. 从 edges 移除相关边
        edges = _load_json_list(_EDGES_PATH)
        valid_node_ids = {str(n.get('id') or '') for n in nodes}
        edges = [e for e in edges if str(e.get('source') or '') in valid_node_ids and str(e.get('target') or '') in valid_node_ids]
        _save_json(_EDGES_PATH, edges)

        # 4. 从 evidence 移除相关证据
        evidence = _load_json_list(_EVIDENCE_PATH)
        evidence = [e for e in evidence if str(e.get('document_id') or '') != document_id]
        _save_json(_EVIDENCE_PATH, evidence)

        # 5. 删除文档 JSON 文件
        doc_json_path = _document_record_path(document_id)
        if doc_json_path.exists():
            doc_json_path.unlink()

        # 6. 删除 markdown 文件
        markdown_path = doc_entry.get('markdown_path')
        if markdown_path:
            md_path = Path(markdown_path)
            if md_path.exists():
                md_path.unlink()

    return True


async def cleanup_orphan_graph_data() -> dict[str, Any]:
    """清理孤立的图谱数据（没有对应文档的节点、边、证据）"""
    _ensure_dirs()
    async with _STORE_LOCK:
        manifest = _load_json_list(_MANIFEST_PATH)
        valid_doc_ids = {str(item.get('id') or '') for item in manifest}

        # 清理孤立节点
        nodes = _load_json_list(_NODES_PATH)
        original_node_count = len(nodes)
        if valid_doc_ids:
            nodes = [n for n in nodes if str(n.get('document_id') or '') in valid_doc_ids]
        else:
            nodes = []  # 没有文档时清空所有节点
        _save_json(_NODES_PATH, nodes)

        # 清理孤立边
        edges = _load_json_list(_EDGES_PATH)
        original_edge_count = len(edges)
        valid_node_ids = {str(n.get('id') or '') for n in nodes}
        if valid_node_ids:
            edges = [e for e in edges if str(e.get('source') or '') in valid_node_ids and str(e.get('target') or '') in valid_node_ids]
        else:
            edges = []
        _save_json(_EDGES_PATH, edges)

        # 清理孤立证据
        evidence = _load_json_list(_EVIDENCE_PATH)
        original_evidence_count = len(evidence)
        if valid_doc_ids:
            evidence = [e for e in evidence if str(e.get('document_id') or '') in valid_doc_ids]
        else:
            evidence = []
        _save_json(_EVIDENCE_PATH, evidence)

        return {
            'documents': len(manifest),
            'nodes_before': original_node_count,
            'nodes_after': len(nodes),
            'nodes_removed': original_node_count - len(nodes),
            'edges_before': original_edge_count,
            'edges_after': len(edges),
            'edges_removed': original_edge_count - len(edges),
            'evidence_before': original_evidence_count,
            'evidence_after': len(evidence),
            'evidence_removed': original_evidence_count - len(evidence),
        }


def load_policy_document(document_id: str) -> dict[str, Any] | None:
    _ensure_dirs()
    raw = _load_document_record(document_id)
    if raw is None:
        return None
    record = dict(raw)
    fallback_only = _record_is_search_fallback(record)
    if fallback_only:
        document = record.get('document') if isinstance(record.get('document'), dict) else {}
        record['document'] = {
            **_decorate_fallback_document_meta(document, document_id),
        }
        summary = record.get('summary') if isinstance(record.get('summary'), dict) else {}
        record['summary'] = {
            **summary,
            'department': '待原文提取',
            'topics': [],
            'deadlines': [],
            'benefits': [],
            'requirements': [],
            'enterprise_types': [],
        }
    record['reader_markdown'] = _build_reader_markdown(record)
    record['auto_extraction'] = {
        'mode': 'collector_generated',
        'storage': 'local_markdown',
        'reader_markdown_generated': True,
        'original_url_is_evidence_only': True,
    }
    if fallback_only:
        record['auto_extraction'].update({
            'mode': 'search_fallback_only',
            'reader_markdown_generated': False,
            'message': '历史记录仅包含搜索兜底摘要，不是政策正文。',
        })
    return record
