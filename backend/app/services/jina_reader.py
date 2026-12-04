"""Jina Reader integration helpers.

This module is intentionally backend-only: tools can use it as a deterministic
fallback without exposing another model-selectable tool. It keeps source links
available through Reader's links summary while rejecting obvious verification
or CAPTCHA pages so later fallbacks can still run.
"""
import os
import httpx

_DEFAULT_API_BASE = 'https://r.jina.ai/'

_VERIFY_MARKERS = (
    '当前环境异常',
    '环境异常',
    '去验证',
    '验证码',
    '人机验证',
    '请完成验证',
    'captcha',
    'requiring captcha',
    'verify you are a human',
    'verify your browser',
    'security check',
    'seccoderight',
)


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ('1', 'true', 'yes', 'on')


def is_enabled() -> bool:
    return _env_bool('JINA_READER_ENABLED', True)


def _api_key() -> str:
    return (os.getenv('JINA_READER_API_KEY') or os.getenv('JINA_API_KEY') or '').strip()


def _api_base() -> str:
    return (os.getenv('JINA_READER_API_BASE') or _DEFAULT_API_BASE).strip() or _DEFAULT_API_BASE


def _timeout() -> float:
    return float(os.getenv('JINA_READER_TIMEOUT_SEC', '60') or 60)


def _verification_page(title: str, text: str) -> bool:
    blob = f'{title}\n{text}'.lower()
    return any(marker.lower() in blob for marker in _VERIFY_MARKERS)


def _trim_content(text: str, max_chars: int) -> tuple[str, bool]:
    max_chars = max(500, int(max_chars or 8000))
    if len(text) <= max_chars:
        return text, False
    return text[:max_chars] + '\n\n...[已截断, 原文共 {:,} 字]'.format(len(text)), True


def _append_reader_summaries(text: str, data: dict) -> str:
    """Append Reader's structured link/image maps to markdown content."""
    blocks: list[str] = []
    links = data.get('links')
    if isinstance(links, dict) and links:
        blocks.append('Links/Buttons:')
        for key, value in list(links.items())[:80]:
            blocks.append(f'- [{key}] {value}')
    elif isinstance(links, list) and links:
        blocks.append('Links/Buttons:')
        for idx, value in enumerate(links[:80]):
            blocks.append(f'- [{idx}] {value}')

    images = data.get('images')
    if isinstance(images, dict) and images:
        blocks.append('Images:')
        for key, value in list(images.items())[:40]:
            blocks.append(f'- [{key}] {value}')
    elif isinstance(images, list) and images:
        blocks.append('Images:')
        for idx, value in enumerate(images[:40]):
            blocks.append(f'- [{idx}] {value}')

    if not blocks:
        return text
    return text.rstrip() + '\n\n' + '\n'.join(blocks)


async def read_url(
    url: str,
    max_chars: int = 8000,
    *,
    fallback_from: str = '',
    engine: str | None = None,
    respond_with: str | None = None,
    retain_links: str | None = None,
    retain_images: str | None = None,
    links_summary: bool | None = None,
    images_summary: bool | None = None,
    target_selector: str | None = None,
    remove_selector: str | None = None,
    wait_for_selector: str | None = None,
) -> dict | None:
    """Read a URL through Jina Reader and return a fetch_url-compatible result."""
    if not is_enabled():
        return None
    if not url.startswith(('http://', 'https://')):
        return None

    headers = {
        'Accept': 'application/json',
        'Content-Type': 'application/json',
        'X-Base': 'final',
        'X-Engine': engine or os.getenv('JINA_READER_ENGINE', 'auto'),
        'X-Respond-With': respond_with or os.getenv('JINA_READER_RESPOND_WITH', 'content'),
        'X-Retain-Links': retain_links or os.getenv('JINA_READER_RETAIN_LINKS', 'text'),
        'X-Retain-Images': retain_images or os.getenv('JINA_READER_RETAIN_IMAGES', 'alt'),
        'X-Timeout': str(int(float(os.getenv('JINA_READER_REQUEST_TIMEOUT_SEC', '30') or 30))),
    }
    if links_summary if links_summary is not None else _env_bool('JINA_READER_LINKS_SUMMARY', True):
        headers['X-With-Links-Summary'] = os.getenv('JINA_READER_LINKS_SUMMARY_MODE', 'all')
    if images_summary if images_summary is not None else _env_bool('JINA_READER_IMAGES_SUMMARY', False):
        headers['X-With-Images-Summary'] = 'true'
    if target_selector:
        headers['X-Target-Selector'] = target_selector
    if remove_selector:
        headers['X-Remove-Selector'] = remove_selector
    if wait_for_selector:
        headers['X-Wait-For-Selector'] = wait_for_selector

    api_key = _api_key()
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'

    try:
        async with httpx.AsyncClient(timeout=_timeout(), follow_redirects=True, trust_env=False) as client:
            resp = await client.post(_api_base(), headers=headers, json={'url': url})
    except (httpx.HTTPError, OSError):
        return None
    if resp.status_code != 200:
        return None

    try:
        payload = resp.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None

    data = payload.get('data') if isinstance(payload.get('data'), dict) else payload
    title = str(data.get('title') or payload.get('title') or '').strip()
    text = str(
        data.get('content')
        or data.get('text')
        or data.get('markdown')
        or payload.get('content')
        or payload.get('text')
        or payload.get('markdown')
        or ''
    ).strip()
    if not text:
        return None
    if _verification_page(title, text):
        return None
    text = _append_reader_summaries(text, data)

    raw_char_count = len(text)
    content, truncated = _trim_content(text, max_chars)
    final_url = str(data.get('url') or payload.get('url') or url).strip() or url

    from .tools.evidence import evidence_fields
    ev = evidence_fields(final_url, hit_count=1)

    result: dict = {
        'url': final_url,
        'title': title,
        'content': content,
        'char_count': raw_char_count,
        '_via_jina_reader': True,
        '_jina_reader_engine': headers.get('X-Engine'),
        '_jina_reader_respond_with': headers.get('X-Respond-With'),
        **({'_jina_reader_fallback_from': fallback_from[:180]} if fallback_from else {}),
        **ev,
    }
    usage = data.get('usage') or (payload.get('meta') or {}).get('usage')
    if usage:
        result['_jina_reader_usage'] = usage
    if truncated:
        result['truncated'] = True
        result['truncated_to'] = len(content)
    images = data.get('images') or payload.get('images')
    if isinstance(images, list):
        result['images'] = images[:20]
        result['_jina_reader_image_count'] = len(images)
    return result


async def read_html(
    html: str,
    *,
    source_url: str = '',
    max_chars: int = 8000,
    fallback_from: str = '',
) -> dict | None:
    """Convert already-fetched HTML through Reader's markdown pipeline."""
    if not is_enabled() or not str(html or '').strip():
        return None
    headers = {
        'Accept': 'application/json',
        'Content-Type': 'application/json',
        'X-Base': 'final',
        'X-Respond-With': os.getenv('JINA_READER_HTML_RESPOND_WITH', 'content'),
        'X-Retain-Links': os.getenv('JINA_READER_RETAIN_LINKS', 'text'),
        'X-Retain-Images': os.getenv('JINA_READER_RETAIN_IMAGES', 'alt'),
    }
    if _env_bool('JINA_READER_LINKS_SUMMARY', True):
        headers['X-With-Links-Summary'] = os.getenv('JINA_READER_LINKS_SUMMARY_MODE', 'all')
    api_key = _api_key()
    if api_key:
        headers['Authorization'] = f'Bearer {api_key}'
    try:
        async with httpx.AsyncClient(timeout=_timeout(), follow_redirects=True, trust_env=False) as client:
            resp = await client.post(
                _api_base(),
                headers=headers,
                json={'html': html, **({'url': source_url} if source_url else {})},
            )
    except (httpx.HTTPError, OSError):
        return None
    if resp.status_code != 200:
        return None
    try:
        payload = resp.json()
    except ValueError:
        return None
    if not isinstance(payload, dict):
        return None
    data = payload.get('data') if isinstance(payload.get('data'), dict) else payload
    text = str(data.get('content') or data.get('text') or data.get('markdown') or '').strip()
    if not text:
        return None
    title = str(data.get('title') or '').strip()
    if _verification_page(title, text):
        return None
    text = _append_reader_summaries(text, data)
    raw_char_count = len(text)
    content, truncated = _trim_content(text, max_chars)
    final_url = str(data.get('url') or source_url or '').strip()

    from .tools.evidence import evidence_fields
    ev = evidence_fields(final_url or source_url or 'about:blank', hit_count=1)
    result = {
        'url': final_url or source_url,
        'title': title,
        'content': content,
        'char_count': raw_char_count,
        '_via_jina_reader_html': True,
        **({'_jina_reader_fallback_from': fallback_from[:180]} if fallback_from else {}),
        **ev,
    }
    if truncated:
        result['truncated'] = True
        result['truncated_to'] = len(content)
    return result
