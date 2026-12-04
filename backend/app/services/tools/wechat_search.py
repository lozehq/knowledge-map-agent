"""微信公众号搜索 - 基于搜狗微信(weixin.sogou.com)的公众号文章检索。

2026-04 升级版:
- **动态会话 Cookie**: 每 10 分钟自动刷新一次 Sogou session (替代硬编码, 解决反爬)
- **内联 real_url 解析**: 搜索返回即附带 mp.weixin.qq.com 真实 URL, AI 不用二次调用
- **Anti-spider 检测**: URL/body 检测到反爬标记立刻失败, 避免给 AI 喂空结果
- **Chrome 137 Edge UA**: 2026 年实测放行率高

反爬策略失败时 (比如 IP 段被封),
会在 results[] 外返回 antispider=True, AI 可切换到 web_search + site:mp.weixin.qq.com 兜底。
"""
import os
import re
import asyncio
import time
import random
from html import unescape
from urllib.parse import parse_qs, quote_plus, urlparse

import httpx

_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
       '(KHTML, like Gecko) Chrome/137.0.0.0 Safari/537.36 Edg/137.0.0.0')

_BASE_HEADERS = {
    'User-Agent': _UA,
    'Accept': ('text/html,application/xhtml+xml,application/xml;q=0.9,'
               'image/avif,image/webp,*/*;q=0.8'),
    'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
    'Cache-Control': 'no-cache',
    'Pragma': 'no-cache',
    'sec-ch-ua': '"Microsoft Edge";v="137", "Chromium";v="137", "Not/A)Brand";v="24"',
    'sec-ch-ua-mobile': '?0',
    'sec-ch-ua-platform': '"Windows"',
    'sec-fetch-dest': 'document',
    'sec-fetch-mode': 'navigate',
    'sec-fetch-site': 'none',
    'sec-fetch-user': '?1',
    'upgrade-insecure-requests': '1',
}

_ANTISPIDER_MARKERS = ('antispider', 'seccoderight', 'anti.min.css')
_FALLBACK_SEARCHES = (
    ('bing', '{query} site:mp.weixin.qq.com'),
    ('baidu', '{query} site:mp.weixin.qq.com'),
    ('tavily', '{query} site:mp.weixin.qq.com'),
    ('valyu', '{query} site:mp.weixin.qq.com 公众号 推文'),
    ('tinyfish', '{query} site:mp.weixin.qq.com'),
)
_SOGOU_CIRCUIT_TTL = int(os.getenv('WECHAT_SEARCH_SOGOU_CIRCUIT_TTL_SEC', '600') or '600')
_sogou_circuit_until: float = 0.0

# ─── Dynamic session management ─────────────────────────────────
_session_lock = asyncio.Lock()
_session_cookies: dict[str, str] = {}
_session_ts: float = 0.0
_SESSION_TTL = 600  # 10 minutes


def _is_antispider(response_url: str, body: str) -> bool:
    lu = response_url.lower()
    lb = body.lower()[:4000]
    return any(m in lu or m in lb for m in _ANTISPIDER_MARKERS)


def _is_wechat_article_url(url: str) -> bool:
    try:
        parsed = urlparse(str(url or ''))
    except Exception:
        return False
    if (parsed.hostname or '').lower() != 'mp.weixin.qq.com':
        return False
    path = parsed.path or ''
    if path.startswith('/s/') and len(path) > len('/s/'):
        return True
    if path.rstrip('/') == '/s':
        qs = parse_qs(parsed.query or '')
        return any(key in qs for key in ('__biz', 'mid', 'sn', 'idx'))
    return False


def _sogou_circuit_active() -> bool:
    return _SOGOU_CIRCUIT_TTL > 0 and time.time() < _sogou_circuit_until


def _mark_sogou_limited() -> None:
    global _sogou_circuit_until
    if _SOGOU_CIRCUIT_TTL > 0:
        _sogou_circuit_until = time.time() + _SOGOU_CIRCUIT_TTL


async def _warm_session(client: httpx.AsyncClient) -> bool:
    """访问 weixin.sogou.com 首页让它下发 ABTEST/SUID/SNUID 这些会话 Cookie.

    Returns True if warming succeeded (cookies received).
    """
    global _session_cookies, _session_ts
    import sys
    try:
        r = await client.get(
            'https://weixin.sogou.com/',
            headers={**_BASE_HEADERS, 'sec-fetch-site': 'none'},
            timeout=10,
        )
        if r.status_code == 200 and not _is_antispider(str(r.url), r.text):
            _session_cookies = {k: v for k, v in client.cookies.items()}
            _session_ts = time.time()
            return True
        # Log so operators can see why warming failed (was silently swallowed before)
        print(f'[wechat_search] warm failed: HTTP {r.status_code}, '
              f'antispider={_is_antispider(str(r.url), r.text)}',
              file=sys.stderr, flush=True)
    except Exception as e:
        print(f'[wechat_search] warm raised: {type(e).__name__}: {e}',
              file=sys.stderr, flush=True)
    return False


async def _get_session_client() -> httpx.AsyncClient:
    """Return an httpx.AsyncClient with warm (non-expired) Sogou cookies.

    Fast path (warm cache): no lock needed — copy cached cookies into a new
    client and return. Multiple callers can share the cache concurrently.

    Slow path (cold/expired cache): serialize via _session_lock so only one
    request actually hits weixin.sogou.com to warm up, while other waiting
    callers re-check the cache after acquiring the lock (double-checked
    locking) and benefit from the newly-warmed cookies without a second
    network round-trip.

    Previously the lock wrapped the ENTIRE function, which serialized every
    search even when cookies were already warm — meaning parallel wechat_search
    calls executed one-at-a-time instead of concurrently.
    """
    # Fast path: warm cookies, no lock
    if _session_cookies and time.time() - _session_ts < _SESSION_TTL:
        client = httpx.AsyncClient(timeout=20, follow_redirects=True)
        for k, v in _session_cookies.items():
            client.cookies.set(k, v)
        return client

    # Slow path: cold or expired — serialize the warm-up step
    async with _session_lock:
        # Double-check after acquiring lock — another task may have already warmed
        if _session_cookies and time.time() - _session_ts < _SESSION_TTL:
            client = httpx.AsyncClient(timeout=20, follow_redirects=True)
            for k, v in _session_cookies.items():
                client.cookies.set(k, v)
            return client
        client = httpx.AsyncClient(timeout=20, follow_redirects=True)
        await _warm_session(client)
        return client


def _resolve_sogou_js(html: str) -> str | None:
    """Parse Sogou /link redirect page's JS to rebuild real mp.weixin.qq.com URL."""
    parts = re.findall(r"url\s*\+\s*=\s*['\"]([^'\"]*)['\"]\s*;", html)
    if parts:
        joined = ''.join(parts).replace('@', '')
        if '#' in joined:
            joined = joined.split('#')[0]
        if joined.startswith(('http://', 'https://')):
            return joined
        if joined:
            return 'https://mp.' + joined
    m = re.search(r'https?://mp\.weixin\.qq\.com/s[^\s"\'<>]+', html)
    return m.group(0) if m else None


async def _resolve_real_url(client: httpx.AsyncClient, sogou_url: str) -> str:
    """Fetch Sogou /link page via warmed session, extract real mp.weixin URL."""
    try:
        r = await client.get(
            sogou_url,
            headers={**_BASE_HEADERS, 'Referer': 'https://weixin.sogou.com/',
                     'sec-fetch-site': 'same-origin'},
        )
        if _is_antispider(str(r.url), r.text):
            return ''
        real = _resolve_sogou_js(r.text)
        return real or ''
    except (httpx.HTTPError, OSError, ValueError) as e:
        import sys as _sys
        print(f'[wechat_search] resolve_real_url failed: {type(e).__name__}: {e}', file=_sys.stderr, flush=True)
        return ''


SCHEMA = {
    'type': 'function',
    'function': {
        'name': 'wechat_search',
        'description': (
            '搜索**中国大陆**微信公众号文章 (基于搜狗微信 weixin.sogou.com), 返回标题 / '
            '**真实 mp.weixin.qq.com 原文链接** / 公众号名称 / 摘要 / 发布日期。'
            '【适用】中国地方政策 / 部委通知 / 国内行业官方号动态 / 中国境内企业园区资讯 — '
            '这些场景公众号往往是第一手发布渠道。'
            '【不适用】海外公司动态 (SpaceX / Tesla / OpenAI / Anthropic / Google 等) / '
            '国际科技与并购新闻 / 海外政经新闻 / 学术论文。这些话题在公众号上多为二手翻译稿, '
            '直接用 web_search 命中国际媒体原文更准更快, **不要为这类话题调用 wechat_search**。'
            '优先用 web_search("{关键词} site:mp.weixin.qq.com") 确认原文链接; '
            '本站作为备用入口。如果触发反爬或频控, 系统会熔断直连搜狗并改用站内搜索。'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'query': {'type': 'string', 'description': '搜索关键词'},
                'search_type': {
                    'type': 'string',
                    'enum': ['article', 'account'],
                    'default': 'article',
                    'description': 'article=搜文章 (默认), account=搜公众号',
                },
                'max_results': {
                    'type': 'integer',
                    'description': '最多返回条数, 默认 8, 上限 15',
                    'default': 8,
                },
                'resolve_real_url': {
                    'type': 'boolean',
                    'description': '是否解析每条的 mp.weixin.qq.com 真实 URL, 默认 true',
                    'default': True,
                },
            },
            'required': ['query'],
        },
    },
}


def _clean(s: str) -> str:
    s = re.sub(r'<[^>]+>', '', s or '')
    return unescape(re.sub(r'\s+', ' ', s)).strip()


async def _fallback_web_search(query: str, max_results: int, search_type: str) -> dict | None:
    from . import web_search
    from .evidence import evidence_fields

    errors: list[str] = []
    for prefer, template in _FALLBACK_SEARCHES:
        fallback_query = template.format(query=query)
        try:
            res = await web_search.execute(
                fallback_query,
                max_results=max_results,
                prefer=prefer,
            )
        except Exception as e:
            errors.append(f'{prefer}: {type(e).__name__}: {str(e)[:80]}')
            continue
        results = res.get('results') if isinstance(res, dict) else None
        if not results:
            err = res.get('error') if isinstance(res, dict) else ''
            if err:
                errors.append(f'{prefer}: {str(err)[:80]}')
            continue
        normalized: list[dict] = []
        for it in results[:max_results]:
            if not isinstance(it, dict):
                continue
            url_ = it.get('url') or ''
            title = it.get('title') or ''
            if not url_ or not title:
                continue
            if not _is_wechat_article_url(str(url_)):
                continue
            real_url = str(url_)
            row = {
                'title': str(title)[:180],
                'url': str(url_),
                'real_url': real_url,
                'account': str(it.get('account') or ''),
                'snippet': str(it.get('snippet') or '')[:280],
                'published': str(it.get('published') or ''),
            }
            row.update(evidence_fields(real_url or str(url_), hit_count=1))
            normalized.append(row)
        if not normalized:
            continue
        return {
            'query': query,
            'search_type': search_type,
            'count': len(normalized),
            'results': normalized,
            'source': f'fallback_{prefer}',
            'antispider': True,
            '_wechat_search_fallback': True,
            '_fallback_query': fallback_query,
            '_fallback_engine': prefer,
            **({'engines_used': res.get('engines_used')} if isinstance(res, dict) and res.get('engines_used') else {}),
        }
    if errors:
        return {
            'query': query,
            'search_type': search_type,
            'count': 0,
            'results': [],
            'source': 'fallback_web_search',
            'antispider': True,
            '_wechat_search_fallback': True,
            '_fallback_errors': errors[:4],
        }
    return None


async def execute(query: str, search_type: str = 'article',
                   max_results: int = 8, resolve_real_url: bool = True) -> dict:
    max_results = min(max(int(max_results or 8), 1), 15)
    if search_type == 'article' and _sogou_circuit_active():
        fallback = await _fallback_web_search(query, max_results, search_type)
        if fallback:
            fallback['_sogou_circuit_open'] = True
            fallback['antispider'] = False
            return fallback
        return {
            'query': query, 'search_type': search_type,
            'count': 0, 'results': [], 'source': 'fallback_web_search',
            '_wechat_search_fallback': True,
            '_sogou_circuit_open': True,
            'error': '搜狗微信暂时处于频控熔断期，已跳过直连搜狗。请使用 web_search site:mp.weixin.qq.com 或稍后重试。',
        }
    type_id = '1' if search_type == 'account' else '2'
    search_url = (f'https://weixin.sogou.com/weixin'
                  f'?type={type_id}&s_from=input&query={quote_plus(query)}'
                  f'&ie=utf8&page=1&_sug_=n&_sug_type_=')

    client = await _get_session_client()
    try:
        r = await client.get(
            search_url,
            headers={**_BASE_HEADERS,
                     'Referer': f'https://weixin.sogou.com/weixin?query={quote_plus(query)}'},
        )
        if r.status_code != 200:
            _mark_sogou_limited()
            fallback = await _fallback_web_search(query, max_results, search_type)
            if fallback:
                fallback['_sogou_unavailable'] = f'HTTP {r.status_code}'
                return fallback
            return {
                'query': query, 'search_type': search_type,
                'count': 0, 'results': [], 'source': 'fallback_web_search',
                'antispider': True,
                '_wechat_search_fallback': True,
                '_sogou_unavailable': f'HTTP {r.status_code}',
            }
        if _is_antispider(str(r.url), r.text):
            _mark_sogou_limited()
            fallback = await _fallback_web_search(query, max_results, search_type)
            if fallback:
                fallback['_sogou_antispider'] = True
                return fallback
            return {
                'query': query, 'search_type': search_type,
                'results': [], 'count': 0, 'source': 'fallback_web_search',
                'antispider': True,
                '_wechat_search_fallback': True,
                '_sogou_antispider': True,
            }
        html_text = r.text

        # 解析搜索结果
        results = []
        if search_type == 'account':
            for block in re.finditer(
                r'<li[^>]+id="sogou_vr_[^"]*"[^>]*>(.*?)</li>', html_text, re.DOTALL
            ):
                b = block.group(1)
                a = re.search(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', b, re.DOTALL)
                if not a:
                    continue
                url_, title_html = a.group(1), a.group(2)
                if url_.startswith('/'):
                    url_ = 'https://weixin.sogou.com' + url_
                url_ = re.sub(r'&(?:query|k|h|tsn|s_from)=[^&]*', '', url_)
                desc = re.search(r'<p[^>]+class="[^"]*info[^"]*"[^>]*>(.*?)</p>',
                                 b, re.DOTALL)
                results.append({
                    'name': _clean(title_html)[:120],
                    'url': url_,
                    'snippet': _clean(desc.group(1))[:200] if desc else '',
                })
                if len(results) >= max_results:
                    break
        else:
            # 文章搜索
            for block in re.finditer(
                r'<li[^>]+id="sogou_vr[^"]*"[^>]*>(.*?)</li>', html_text, re.DOTALL
            ):
                b = block.group(1)
                a = re.search(
                    r'<h3[^>]*>.*?<a[^>]+(?:target="_blank"\s+)?href="([^"]+)"[^>]*>(.*?)</a>',
                    b, re.DOTALL,
                )
                if not a:
                    continue
                url_, title_html = a.group(1), a.group(2)
                if url_.startswith('/link?'):
                    url_ = 'https://weixin.sogou.com' + url_
                url_ = re.sub(r'&(?:query|k|h|tsn|s_from)=[^&]*', '', url_)
                snippet = re.search(r'<p[^>]+class="txt-info"[^>]*>(.*?)</p>',
                                    b, re.DOTALL)
                account = (
                    re.search(r'data-headimage="[^"]*"[^>]*>(.*?)</a>', b, re.DOTALL)
                    or re.search(r'<a[^>]+id="sogou_key_[^"]+"[^>]*>(.*?)</a>',
                                 b, re.DOTALL)
                    or re.search(r'<a[^>]+class="[^"]*account[^"]*"[^>]*>(.*?)</a>',
                                 b, re.DOTALL)
                    or re.search(
                        r'<div[^>]+class="s-p"[^>]*>.*?<a[^>]+target="_blank"[^>]*>(.*?)</a>',
                        b, re.DOTALL,
                    )
                )
                date_ts = re.search(r'timeConvert\([\'"]?(\d+)[\'"]?\)', b)
                date_str = ''
                if date_ts:
                    try:
                        from datetime import datetime
                        date_str = datetime.fromtimestamp(
                            int(date_ts.group(1))
                        ).strftime('%Y-%m-%d')
                    except (ValueError, OSError, OverflowError):
                        pass
                results.append({
                    'title': _clean(title_html)[:180],
                    'url': url_,
                    'real_url': '',  # filled below
                    'account': _clean(account.group(1))[:80] if account else '',
                    'snippet': _clean(snippet.group(1))[:280] if snippet else '',
                    'published': date_str,
                })
                if len(results) >= max_results:
                    break

        # Resolve real mp.weixin.qq.com URLs in parallel (bounded concurrency)
        resolved = 0
        antispider_on_resolve = 0
        if resolve_real_url and search_type == 'article' and results:
            sem = asyncio.Semaphore(4)

            async def _res(it):
                nonlocal resolved, antispider_on_resolve
                async with sem:
                    # Jitter 50-250ms so we don't hammer Sogou
                    await asyncio.sleep(0.05 + random.random() * 0.2)
                    real = await _resolve_real_url(client, it['url'])
                    if real:
                        it['real_url'] = real
                        resolved += 1
                    else:
                        antispider_on_resolve += 1

            await asyncio.gather(*[_res(it) for it in results])

        # P3 (2026-04): 给每条结果加 evidence-shaped 字段.
        # wechat_search 全部公众号文章都走 mp.weixin.qq.com → source_type=wechat_pubacc.
        # confidence: 单源(就这一个工具看到), 默认按 mp.weixin.qq.com tier=5 计算 = 'low'.
        # 后续如果同一 URL 在 web_search 也被命中, evidence_fields 用更高 hit_count 重算.
        # 这里只给基线值. 真实 URL (real_url) 用于评估; sogou 跳转 URL 也算 mp.weixin.
        from .evidence import evidence_fields
        for it in results:
            # 优先用 real_url 来分类; real_url 为空就 fallback 到 sogou 跳转 url
            classify_url = it.get('real_url') or it.get('url') or ''
            it.update(evidence_fields(classify_url, hit_count=1))

        return {
            'query': query, 'search_type': search_type,
            'count': len(results),
            'results': results,
            'source': '搜狗微信',
            'real_url_resolved': resolved,
            'real_url_failed': antispider_on_resolve,
        }
    except httpx.TimeoutException:
        _mark_sogou_limited()
        fallback = await _fallback_web_search(query, max_results, search_type)
        if fallback:
            fallback['_sogou_unavailable'] = 'timeout'
            return fallback
        return {
            'query': query, 'search_type': search_type,
            'count': 0, 'results': [], 'source': 'fallback_web_search',
            'antispider': True,
            '_wechat_search_fallback': True,
            '_sogou_unavailable': 'timeout',
        }
    except Exception as e:
        _mark_sogou_limited()
        fallback = await _fallback_web_search(query, max_results, search_type)
        if fallback:
            fallback['_sogou_unavailable'] = type(e).__name__
            return fallback
        return {
            'query': query, 'search_type': search_type,
            'count': 0, 'results': [], 'source': 'fallback_web_search',
            'antispider': True,
            '_wechat_search_fallback': True,
            '_sogou_unavailable': type(e).__name__,
        }
    finally:
        await client.aclose()
