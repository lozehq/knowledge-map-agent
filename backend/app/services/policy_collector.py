from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from .policy_vault import collect_policy_from_url
from .tools.tool_runtime import execute_tool_robust


_POLICY_WORDS = ('政策', '通知', '申报', '补贴', '奖励', '专项资金', '实施方案', '行动方案')


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for value in values:
        text = str(value or '').strip()
        if not text or text in seen:
            continue
        seen.add(text)
        out.append(text)
    return out


def build_policy_search_queries(query: str, *, region: str | None = None) -> list[str]:
    """Build deterministic policy search queries from a user requirement."""
    base = ' '.join(str(query or '').split())
    region_text = ' '.join(str(region or '').split())
    if not base:
        return []

    queries = [base]
    if not any(word in base for word in _POLICY_WORDS):
        queries.append(f'{base} 政策 申报 补贴 通知')
    if region_text and region_text not in base:
        queries.append(f'{region_text} {base} 政策 申报 补贴 通知')
    queries.append(f'{region_text} {base} 政策 site:gov.cn'.strip())
    queries.append(f'{region_text} {base} 工业和信息化 政策 通知'.strip())
    return _dedupe(queries)[:4]


def _extract_search_results(tool_result: dict[str, Any]) -> list[dict[str, Any]]:
    if not isinstance(tool_result, dict) or not tool_result.get('ok'):
        return []
    result = tool_result.get('result')
    if isinstance(result, dict):
        for key in ('results', 'items', 'data'):
            value = result.get(key)
            if isinstance(value, list):
                return [item for item in value if isinstance(item, dict)]
    if isinstance(result, list):
        return [item for item in result if isinstance(item, dict)]
    return []


def _candidate_url(item: dict[str, Any]) -> str:
    for key in ('url', 'link', 'href', 'real_url'):
        value = str(item.get(key) or '').strip()
        if value.startswith(('http://', 'https://')):
            return value
    return ''


def _source_type_for_url(url: str) -> str:
    host = (urlparse(url).hostname or '').lower()
    if host == 'mp.weixin.qq.com' or host.endswith('.mp.weixin.qq.com'):
        return 'wechat'
    return 'web'


def _candidate_key(url: str) -> str:
    parsed = urlparse(url)
    return f'{parsed.scheme}://{parsed.netloc}{parsed.path}'.rstrip('/')


async def collect_policies_from_query(
    *,
    query: str,
    user_id: int | None = None,
    region: str | None = None,
    tags: list[str] | None = None,
    max_results: int = 8,
    max_collect: int = 5,
    include_wechat: bool = False,
) -> dict[str, Any]:
    """Search policy candidates, fetch readable sources, and persist them into the policy vault.

    This layer is intentionally deterministic: the model supplies the business requirement,
    but search/fetch/persist order is owned by backend code.
    """
    clean_query = ' '.join(str(query or '').split())
    if not clean_query:
        raise ValueError('请输入要收集的政策需求')

    max_results = max(3, min(int(max_results or 8), 12))
    max_collect = max(1, min(int(max_collect or 5), 8))
    search_queries = build_policy_search_queries(clean_query, region=region)
    ctx = {'user_id': user_id} if user_id else None

    searched: list[dict[str, Any]] = []
    candidates: list[dict[str, Any]] = []
    seen_urls: set[str] = set()

    for search_query in search_queries:
        result = await execute_tool_robust(
            'web_search',
            {'query': search_query, 'max_results': max_results},
            ctx=ctx,
            max_attempts=2,
        )
        items = _extract_search_results(result)
        searched.append({
            'tool': 'web_search',
            'query': search_query,
            'count': len(items),
            'ok': bool(result.get('ok')),
            'error': str(result.get('error') or ''),
        })
        for item in items:
            url = _candidate_url(item)
            key = _candidate_key(url)
            if not key or key in seen_urls:
                continue
            seen_urls.add(key)
            candidates.append({
                'title': str(item.get('title') or item.get('name') or url)[:240],
                'url': url,
                'snippet': str(item.get('snippet') or item.get('content') or '')[:500],
                'domain': str(item.get('domain') or (urlparse(url).hostname or '')),
                'source_type': _source_type_for_url(url),
            })

    if include_wechat:
        wechat_result = await execute_tool_robust(
            'wechat_search',
            {'query': clean_query, 'search_type': 'article', 'max_results': min(max_results, 8), 'resolve_real_url': True},
            ctx=ctx,
            max_attempts=1,
        )
        items = _extract_search_results(wechat_result)
        searched.append({
            'tool': 'wechat_search',
            'query': clean_query,
            'count': len(items),
            'ok': bool(wechat_result.get('ok')),
            'error': str(wechat_result.get('error') or ''),
        })
        for item in items:
            url = _candidate_url(item)
            key = _candidate_key(url)
            if not key or key in seen_urls:
                continue
            seen_urls.add(key)
            candidates.append({
                'title': str(item.get('title') or url)[:240],
                'url': url,
                'snippet': str(item.get('snippet') or '')[:500],
                'domain': 'mp.weixin.qq.com',
                'source_type': 'wechat',
            })

    collected: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    tag_list = [tag.strip() for tag in (tags or []) if str(tag or '').strip()]

    for candidate in candidates[:max_collect]:
        try:
            record = await collect_policy_from_url(
                url=candidate['url'],
                user_id=user_id,
                title_hint=candidate['title'],
                source_type=candidate['source_type'],
                tags=tag_list,
                region_hint=region,
                max_chars=60000,
                use_browser=False,
            )
            collected.append({
                'title': record.get('document', {}).get('title') or candidate['title'],
                'url': record.get('document', {}).get('source_url') or candidate['url'],
                'document_id': record.get('document', {}).get('id'),
                'markdown_path': record.get('markdown_path'),
                'topics': record.get('summary', {}).get('topics') or [],
                'regions': record.get('summary', {}).get('regions') or [],
                'graph': record.get('graph') or {},
            })
        except Exception as exc:
            failed.append({
                'title': candidate['title'],
                'url': candidate['url'],
                'error': f'{type(exc).__name__}: {str(exc)[:240]}',
            })

    return {
        'query': clean_query,
        'search_queries': search_queries,
        'searched': searched,
        'candidates': candidates[:max_collect],
        'collected': collected,
        'failed': failed,
        'summary': {
            'search_query_count': len(search_queries),
            'candidate_count': len(candidates),
            'collected_count': len(collected),
            'failed_count': len(failed),
        },
    }
