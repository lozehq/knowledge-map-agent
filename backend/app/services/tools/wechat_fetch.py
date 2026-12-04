"""微信公众号文章专用抓取工具 (备用路径)。

2026-04 改版: 改用 wechat_search 的动态会话 (原硬编码 Cookie 来自 2025-06 上游
项目, 已过期). 复用统一会话避免两套 cookie 池漂移.

- 动态 Sogou session (ABTEST/SUID/SNUID 按需自动刷新, 10 分钟 TTL)
- Chrome 137 Edge UA
- Anti-spider 响应检测 (URL 含 antispider / body 含 seccoderight)
- Sogou /link JS 跳转页解析 (url += '...' 重组 + https://mp. 前缀补齐)

使用场景:
- AI 从 wechat_search 拿到 Sogou /link URL 后, 直接用这个工具取文章正文
- 比 fetch_url 更可靠 (专为微信场景调优), 遇到反爬会显式报错而非静默返回空
- 正常的公网 URL 抓取仍然走 fetch_url

授权声明: 用于合理频次的公众号内容检索, 避免高并发和商业爬虫场景.
"""
import re
import os
import httpx
from urllib.parse import urlparse

# Reuse wechat_search's dynamic-cookie session manager so we have ONE source of
# truth for Sogou auth. When cookies expire, only one warming routine needs to
# run; both tools benefit.
from .wechat_search import _get_session_client, _is_antispider, _UA as _SEARCH_UA

# 2026-04 实测可用的 Chrome 137 Edge UA (与 wechat_search 保持一致)
_UA = _SEARCH_UA

_ANTISPIDER_MARKERS = ('antispider', 'seccoderight', 'anti.min.css')
_READGZH_API_BASE = (os.getenv('READGZH_API_BASE') or 'https://api.readgzh.site/rd').strip()
_READGZH_TIMEOUT = float(os.getenv('READGZH_TIMEOUT_SEC', '60') or 60)
_JUSTONE_API_BASE = (os.getenv('JUSTONE_API_BASE') or 'https://api.justoneapi.com').rstrip('/')
_JUSTONE_TIMEOUT = float(os.getenv('JUSTONE_TIMEOUT_SEC', '80') or 80)
_APIHZ_API_BASE = (os.getenv('APIHZ_WX_API_BASE') or 'https://cn.apihz.cn/api/caiji/wx.php').strip()
_APIHZ_TIMEOUT = float(os.getenv('APIHZ_TIMEOUT_SEC', '35') or 35)
_MP2MD_API_BASE = (os.getenv('MP2MD_API_BASE') or 'https://mp2md.leti.ltd/api/convert').strip()
_MP2MD_TIMEOUT = float(os.getenv('MP2MD_TIMEOUT_SEC', '80') or 80)


def _justone_token() -> str:
    # Read lazily so local tests and reloads see .env/config-loaded changes.
    return (os.getenv('JUSTONE_API_TOKEN') or '').strip()


def _readgzh_key() -> str:
    return (os.getenv('READGZH_API_KEY') or '').strip()


def _apihz_credentials() -> tuple[str, str]:
    # APIHZ requires a registered developer id/key. The public demo id/key is
    # intentionally not used here because it is shared and frequently rate-limited.
    return (
        (os.getenv('APIHZ_ID') or '').strip(),
        (os.getenv('APIHZ_KEY') or '').strip(),
    )


SCHEMA = {
    'type': 'function',
    'function': {
        'name': 'wechat_fetch',
        'description': (
            '**微信公众号专用抓取工具** (备用/兜底). 用法: 从 wechat_search 得到的 '
            'URL (多为 https://weixin.sogou.com/link?url=...) 传给它, 会自动:\n'
            '1. 解析 Sogou 的 JS 跳转页, 拿到真实 mp.weixin.qq.com/s?__biz=... URL\n'
            '2. 用正确的 Referer + Edge UA + Cookie 抓微信文章正文\n'
            '3. 遇到反爬验证码会显式返回 antispider=true 让你换路子\n'
            '适用于: 微信公众号文章内容获取. 其他网页继续用 fetch_url.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'url': {
                    'type': 'string',
                    'description': '搜狗 /link?url=... 或 mp.weixin.qq.com/s?... 的 URL',
                },
                'max_chars': {
                    'type': 'integer',
                    'description': '最多返回字符数, 默认 10000',
                    'default': 10000,
                },
            },
            'required': ['url'],
        },
    },
}


def _resolve_sogou_js(html: str) -> str | None:
    """解析 Sogou /link 页的 JS 跳转脚本, 还原真实 URL.

    JS 模式: `url += '...';` 多段拼接 + 去除 '@' 字符 + 通常无 scheme 需要补 https://mp.
    """
    parts = re.findall(r"url\s*\+\s*=\s*['\"]([^'\"]*)['\"]\s*;", html)
    if parts:
        joined = ''.join(parts).replace('@', '')
        if '#' in joined:
            joined = joined.split('#')[0]
        if joined.startswith(('http://', 'https://')):
            return joined
        if joined:  # 常见情况: url += 'weixin.qq.com/s?__biz=xxx'
            return 'https://mp.' + joined
    # Meta refresh 兜底
    m = re.search(r'https?://mp\.weixin\.qq\.com/s[^\s"\'<>]+', html)
    return m.group(0) if m else None


def _extract_article_text(html_text: str) -> tuple[str, str]:
    """从微信文章 HTML 提取标题 + 正文纯文本. 返回 (title, text).

    微信文章正文在 #js_content 容器内, 用 lxml 不可用的话用正则兜底.
    """
    # 标题
    title_match = (
        re.search(r'<h1[^>]*class="[^"]*rich_media_title[^"]*"[^>]*>(.*?)</h1>', html_text, re.S)
        or re.search(r'<title[^>]*>(.*?)</title>', html_text, re.S)
    )
    title = re.sub(r'<[^>]+>', '', title_match.group(1)).strip() if title_match else ''

    # 正文: #js_content 下的内容, 或 rich_media_content
    body_match = (
        re.search(r'<div[^>]+id="js_content"[^>]*>(.*?)</div>\s*(?:<script|<div class="rich_media_area)',
                  html_text, re.S)
        or re.search(r'<div[^>]+class="[^"]*rich_media_content[^"]*"[^>]*>(.*?)</div>\s*<script', html_text, re.S)
    )
    if body_match:
        body_html = body_match.group(1)
    else:
        body_html = html_text

    # 清洗 HTML → 文本
    body_html = re.sub(r'<(script|style)[^>]*>.*?</\1>', '', body_html, flags=re.S)
    body_html = re.sub(r'<br\s*/?>', '\n', body_html, flags=re.I)
    body_html = re.sub(r'</(p|div|h[1-6]|li|tr|section)>', '\n', body_html, flags=re.I)
    text = re.sub(r'<[^>]+>', '', body_html)
    from html import unescape
    text = unescape(text)
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n\s*\n+', '\n\n', text).strip()
    return title, text


async def _fetch_via_justone(article_url: str, max_chars: int, *, fallback_from: str = '') -> dict | None:
    """Paid fallback for WeChat articles when local/Sogou fetching is blocked."""
    token = _justone_token()
    if not token:
        return None
    try:
        async with httpx.AsyncClient(timeout=_JUSTONE_TIMEOUT) as client:
            resp = await client.get(
                f'{_JUSTONE_API_BASE}/api/weixin/get-article-detail/v1',
                params={'token': token, 'articleUrl': article_url},
            )
    except (httpx.HTTPError, OSError):
        return None
    try:
        payload = resp.json()
    except ValueError:
        return None
    if resp.status_code != 200 or payload.get('code') != 0:
        return None

    data = payload.get('data') or {}
    title = str(data.get('title') or '').strip()
    text = str(data.get('content') or '').strip()
    if not text:
        return None
    raw_char_count = len(text)
    if raw_char_count > max_chars:
        text = text[:max_chars] + '\n\n...[已截断, 原文共 {:,} 字]'.format(raw_char_count)

    from .evidence import evidence_fields
    ev = evidence_fields(article_url, hit_count=1)
    return {
        'url': article_url,
        'sogou_url': None,
        'title': title,
        'content': text,
        'char_count': raw_char_count,
        'resolved_via_sogou': False,
        '_via_justone': True,
        **({'_justone_fallback_from': fallback_from[:180]} if fallback_from else {}),
        **ev,
    }


async def _fetch_via_readgzh(article_url: str, max_chars: int, *, fallback_from: str = '') -> dict | None:
    """ReadGZH fallback: WeChat article -> AI-readable cleaned content."""
    if not _READGZH_API_BASE:
        return None
    headers = {}
    api_key = _readgzh_key()
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    try:
        async with httpx.AsyncClient(timeout=_READGZH_TIMEOUT, follow_redirects=True, trust_env=False) as client:
            resp = await client.get(
                _READGZH_API_BASE,
                params={'url': article_url, 'format': 'text'},
                headers=headers,
            )
    except (httpx.HTTPError, OSError):
        return None
    if resp.status_code != 200:
        return None

    raw = resp.text or ''
    if not raw.strip():
        return None
    if '<html' in raw[:500].lower() or '<body' in raw[:2000].lower():
        title, text = _extract_article_text(raw)
    else:
        title_match = re.search(r'^\s*#\s+(.+)$', raw, re.M)
        title = title_match.group(1).strip() if title_match else ''
        text = raw.strip()
    if not text:
        return None

    raw_char_count = len(text)
    if raw_char_count > max_chars:
        text = text[:max_chars] + '\n\n...[已截断, 原文共 {:,} 字]'.format(raw_char_count)

    from .evidence import evidence_fields
    ev = evidence_fields(article_url, hit_count=1)
    return {
        'url': article_url,
        'sogou_url': None,
        'title': title,
        'content': text,
        'char_count': raw_char_count,
        'resolved_via_sogou': False,
        '_via_readgzh': True,
        **({'_readgzh_fallback_from': fallback_from[:180]} if fallback_from else {}),
        **ev,
    }


async def _fetch_via_apihz(article_url: str, max_chars: int, *, fallback_from: str = '') -> dict | None:
    """Free APIHZ fallback for WeChat articles when local fetching is blocked."""
    dev_id, dev_key = _apihz_credentials()
    if not dev_id or not dev_key or not _APIHZ_API_BASE:
        return None
    try:
        async with httpx.AsyncClient(timeout=_APIHZ_TIMEOUT) as client:
            resp = await client.post(
                _APIHZ_API_BASE,
                data={'id': dev_id, 'key': dev_key, 'url': article_url},
                headers={'Content-Type': 'application/x-www-form-urlencoded; charset=utf-8'},
            )
    except (httpx.HTTPError, OSError):
        return None
    try:
        payload = resp.json()
    except ValueError:
        return None
    if resp.status_code != 200 or payload.get('code') != 200:
        return None

    title = str(payload.get('title') or '').strip()
    text = str(payload.get('content') or '').strip()
    if not text:
        return None
    raw_char_count = len(text)
    if raw_char_count > max_chars:
        text = text[:max_chars] + '\n\n...[已截断, 原文共 {:,} 字]'.format(raw_char_count)

    from .evidence import evidence_fields
    ev = evidence_fields(article_url, hit_count=1)
    return {
        'url': article_url,
        'sogou_url': None,
        'title': title,
        'content': text,
        'char_count': raw_char_count,
        'resolved_via_sogou': False,
        '_via_apihz': True,
        **({'_apihz_fallback_from': fallback_from[:180]} if fallback_from else {}),
        **ev,
    }


async def _fetch_via_mp2md(article_url: str, max_chars: int, *, fallback_from: str = '') -> dict | None:
    """mp2md fallback: WeChat article -> Markdown content plus optional images."""
    if not _MP2MD_API_BASE:
        return None
    try:
        async with httpx.AsyncClient(timeout=_MP2MD_TIMEOUT, follow_redirects=True, trust_env=False) as client:
            resp = await client.post(
                _MP2MD_API_BASE,
                headers={'Content-Type': 'application/json', 'Accept': 'application/json'},
                json={'url': article_url},
            )
    except (httpx.HTTPError, OSError):
        return None
    if resp.status_code != 200:
        return None

    try:
        payload = resp.json()
    except ValueError:
        return None
    if not isinstance(payload, dict) or payload.get('error'):
        return None

    title = str(payload.get('title') or '').strip()
    text = str(payload.get('markdown') or payload.get('content') or '').strip()
    if not text:
        return None

    # mp2md returns Markdown. Reject obvious verification/error pages so they
    # do not stop later paid/local fallbacks from trying the same article.
    lowered = text.lower()
    if (
        '当前环境异常' in text
        or '去验证' in text
        or 'captcha' in lowered
        or 'seccoderight' in lowered
    ):
        return None

    raw_char_count = len(text)
    if raw_char_count > max_chars:
        text = text[:max_chars] + '\n\n...[已截断, 原文共 {:,} 字]'.format(raw_char_count)

    images = payload.get('images') if isinstance(payload.get('images'), list) else []
    original_url = str(payload.get('originalUrl') or article_url).strip()

    from .evidence import evidence_fields
    ev = evidence_fields(original_url, hit_count=1)
    return {
        'url': original_url,
        'sogou_url': None,
        'title': title,
        'content': text,
        'char_count': raw_char_count,
        'resolved_via_sogou': False,
        '_via_mp2md': True,
        '_mp2md_image_count': len(images),
        'images': images[:20],
        **({'_mp2md_fallback_from': fallback_from[:180]} if fallback_from else {}),
        **ev,
    }


async def _fetch_via_jina_reader(article_url: str, max_chars: int, *, fallback_from: str = '') -> dict | None:
    """Jina Reader fallback for WeChat articles and dynamic pages."""
    try:
        from ..jina_reader import read_url
    except ImportError:
        return None
    result = await read_url(
        article_url,
        max_chars=max_chars,
        fallback_from=fallback_from,
        engine=os.getenv('JINA_READER_WECHAT_ENGINE', 'browser'),
        respond_with=os.getenv('JINA_READER_WECHAT_RESPOND_WITH', 'readerlm-v2'),
        retain_links=os.getenv('JINA_READER_WECHAT_RETAIN_LINKS', 'text'),
        retain_images=os.getenv('JINA_READER_WECHAT_RETAIN_IMAGES', 'none'),
        links_summary=True,
        images_summary=False,
    )
    if result:
        result.setdefault('sogou_url', None)
        result.setdefault('resolved_via_sogou', False)
    return result


async def _fetch_via_browser_reader(article_url: str, max_chars: int, *, fallback_from: str = '') -> dict | None:
    """Last local fallback: render the WeChat URL in the browser-capable fetcher."""
    try:
        from . import fetch_url
        result = await fetch_url.execute(
            article_url,
            max_chars=max_chars,
            use_browser=True,
            auto_browser_fallback=False,
            auto_search_fallback=False,
        )
    except Exception:
        return None
    if not isinstance(result, dict) or result.get('error') or (result.get('char_count') or 0) < 200:
        return None
    result['_via_wechat_browser_fallback'] = True
    if fallback_from:
        result['_wechat_browser_fallback_from'] = fallback_from[:180]
    return result


async def _fetch_via_external_fallbacks(article_url: str, max_chars: int, *, fallback_from: str = '') -> dict | None:
    # Prefer free/local fallbacks when configured, then use the paid Just One API.
    return (
        await _fetch_via_readgzh(article_url, max_chars, fallback_from=fallback_from)
        or await _fetch_via_mp2md(article_url, max_chars, fallback_from=fallback_from)
        or await _fetch_via_apihz(article_url, max_chars, fallback_from=fallback_from)
        or await _fetch_via_jina_reader(article_url, max_chars, fallback_from=fallback_from)
        or await _fetch_via_browser_reader(article_url, max_chars, fallback_from=fallback_from)
        or await _fetch_via_justone(article_url, max_chars, fallback_from=fallback_from)
    )


def _should_try_justone(result: dict | None) -> bool:
    if not isinstance(result, dict):
        return True
    if result.get('antispider') or result.get('_antispider'):
        return True
    if result.get('error'):
        return True
    return (result.get('char_count') or 0) < 200


async def execute(url: str, max_chars: int = 10000) -> dict:
    max_chars = min(int(max_chars or 10000), 30000)
    if not url.startswith(('http://', 'https://')):
        return {'error': 'URL 必须以 http:// 或 https:// 开头', 'url': url}

    host = (urlparse(url).hostname or '').lower()
    # P0 fix per 2026-04 audit: 之前用 `'mp.weixin.qq.com' not in host` 子串判断,
    # 攻击者构造 host = "mp.weixin.qq.com.evil.example" 即可绕过。改成精确匹配
    # (允许 weixin.sogou.com 整个域,微信文章只允许 mp.weixin.qq.com 一个 hostname)。
    _ALLOWED_HOSTS = {'mp.weixin.qq.com', 'weixin.sogou.com'}
    if host not in _ALLOWED_HOSTS:
        return {
            'error': '该工具仅处理 Sogou /link 或 mp.weixin.qq.com 链接。其他 URL 请用 fetch_url',
            'url': url,
        }

    base_headers = {
        'User-Agent': _UA,
        'Accept': ('text/html,application/xhtml+xml,application/xml;q=0.9,'
                   'image/avif,image/webp,*/*;q=0.8'),
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        'Cache-Control': 'no-cache',
        'Pragma': 'no-cache',
    }

    resolved_url = url
    sogou_used = False

    # Use the dynamic Sogou session (warmed with fresh ABTEST/SUID/SNUID).
    # For mp.weixin.qq.com we still reuse the same client — those cookies
    # don't hurt for weixin.qq.com, and the connection pool benefits.
    sogou_client = await _get_session_client()
    try:
        try:
            # 第一步: 若是 Sogou /link, 先解析跳转
            if 'weixin.sogou.com/link' in url:
                sogou_headers = {**base_headers, 'Referer': 'https://weixin.sogou.com/'}
                r1 = await sogou_client.get(url, headers=sogou_headers)
                if _is_antispider(str(r1.url), r1.text):
                    fallback = await _fetch_via_external_fallbacks(
                        url,
                        max_chars,
                        fallback_from='搜狗微信触发反爬',
                    )
                    if fallback:
                        return fallback
                    return {
                        'url': url,
                        'antispider': True,
                        'error': '搜狗微信触发反爬 (验证码/IP 频次限制). '
                                 '建议等待 5-10 分钟 / 切换网络 / 换用 web_search site:mp.weixin.qq.com',
                    }
                real = _resolve_sogou_js(r1.text)
                if not real:
                    fallback = await _fetch_via_external_fallbacks(
                        url,
                        max_chars,
                        fallback_from='Sogou 跳转页 JS 解析失败',
                    )
                    if fallback:
                        return fallback
                    return {
                        'url': url,
                        'error': 'Sogou 跳转页 JS 解析失败, 可能是页面结构变更',
                        'content_preview': r1.text[:500],
                    }
                real_host = (urlparse(real).hostname or '').lower()
                if real_host != 'mp.weixin.qq.com':
                    return {'url': url, 'error': 'Sogou 跳转目标非法'}
                resolved_url = real
                sogou_used = True

            # 第二步: 抓真实微信文章
            article_headers = {
                **base_headers,
                'Referer': url if sogou_used else 'https://weixin.sogou.com/',
                'sec-fetch-dest': 'document',
                'sec-fetch-mode': 'navigate',
                'sec-fetch-site': 'cross-site',
                'upgrade-insecure-requests': '1',
            }
            r2 = await sogou_client.get(resolved_url, headers=article_headers)
            if r2.status_code >= 400:
                fallback = await _fetch_via_external_fallbacks(
                    resolved_url,
                    max_chars,
                    fallback_from=f'HTTP {r2.status_code}',
                )
                if fallback:
                    return fallback
                return {'url': resolved_url, 'error': f'HTTP {r2.status_code}'}
            if _is_antispider(str(r2.url), r2.text):
                fallback = await _fetch_via_external_fallbacks(
                    resolved_url,
                    max_chars,
                    fallback_from='微信文章页触发反爬',
                )
                if fallback:
                    return fallback
                return {
                    'url': resolved_url,
                    'antispider': True,
                    'error': '微信文章页触发反爬. 内容可能已被删除或需要关注后阅读.',
                }
            article_html = r2.text
        except httpx.TimeoutException:
            fallback = await _fetch_via_external_fallbacks(url, max_chars, fallback_from='本地微信请求超时')
            if fallback:
                return fallback
            return {'url': url, 'error': '请求超时 (20s)'}
        except Exception as e:
            fallback = await _fetch_via_external_fallbacks(url, max_chars, fallback_from=f'请求失败: {type(e).__name__}')
            if fallback:
                return fallback
            return {'url': url, 'error': f'请求失败: {type(e).__name__}: {e}'}
    finally:
        await sogou_client.aclose()

    title, text = _extract_article_text(article_html)
    raw_char_count = len(text)
    if raw_char_count < 200:
        fallback = await _fetch_via_external_fallbacks(
            resolved_url,
            max_chars,
            fallback_from=f'本地正文过短: {raw_char_count} 字',
        )
        if fallback:
            return fallback
    if raw_char_count > max_chars:
        text = text[:max_chars] + '\n\n...[已截断, 原文共 {:,} 字]'.format(raw_char_count)

    # P3 (2026-04) evidence-shaped 字段. wechat_fetch 永远是 mp.weixin.qq.com,
    # confidence 由 evidence.compute_confidence 算 — tier 5 单源 = 'low'.
    from .evidence import evidence_fields
    ev = evidence_fields(resolved_url, hit_count=1)

    return {
        'url': resolved_url,
        'sogou_url': url if sogou_used else None,
        'title': title,
        'content': text,
        # 与 fetch_url 一致, char_count 反映原文长度而非截断后
        'char_count': raw_char_count,
        'resolved_via_sogou': sogou_used,
        **ev,
    }
