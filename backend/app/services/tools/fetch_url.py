"""Fetch a URL and extract readable text content. Blocks SSRF to internal hosts.

Set ALLOW_INTERNAL_FETCH=1 plus
KM_UNSAFE_ALLOW_INTERNAL_FETCH_ACK=I_UNDERSTAND_SSRF_RISK to disable SSRF checks
for lab / CTF environments where external DNS is redirected to internal IPs.

P6 (2026-04-28): SPA fetcher fallback.
  HTTP fetch fails on JS-rendered pages (csnewvision.com 31字 / aiqicha
  详情页被反爬). 新增 patchright 浏览器 fallback:
    - LLM 可显式传 use_browser=True 直接走浏览器
    - HTTP 失败且 auto_browser_fallback=True (默认) 时自动切换
    - 复用 _BROWSER_USER_DATA 持久化会话, 三次以内快速启动
    - patchright 未安装时 graceful degrade, 仅及时 fallback 路径失效

E1 (2026-04-30, Bug Job 80 fetch_url 7 条全空根因): search fallback.
  HTTP 失败 + 浏览器 fallback 也失败时(patchright 未装/反爬识破/SPA 渲染空),
  改用 web_search 的 Tavily + Valyu 并发兜底, 拿"该 host 的 LLM-ready
  snippets"拼成 markdown 当 content 返回. 复用已配的 .env API key, 不引入
  新依赖. 关键设计:
    - lazy import web_search 避免循环依赖 (web_search 不 import fetch_url)
    - query 构造: hostname + path 第一段关键词, 不用 site: (Tavily 对 site:
      支持不稳定, 关键词式更稳, snippet 命中即算)
    - SSRF 错误不走 search fallback (虽然 search 不真访问 URL, 保守起见)
    - result 标记 _via_search_fallback / _search_fallback_from / _search_engines
      让 evidence persist 与 LLM 都能溯源
"""
import asyncio
import os.path
import os
import sys
import time
import httpx
import re
import ipaddress
import socket
from urllib.parse import unquote, urlparse, urljoin
from html import unescape

from ...config import ALLOW_INTERNAL_FETCH as _ALLOW_INTERNAL

# P0 fix per 2026-04 audit: cap manual redirect hops + reject any hop
# whose Location resolves to an unsafe host. See _safe_get_with_redirects.
_MAX_REDIRECTS = 5

BROWSER_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36'

_BLOCKED_HOSTS = {'localhost', 'ip6-localhost', 'ip6-loopback', 'broadcasthost'}

# P6: 浏览器 fallback 配置
_BROWSER_USER_DATA = os.getenv('FETCH_BROWSER_USER_DATA', './fetch_browser_data')


# Engine-specific subdirectories prevent profile-state corruption when
# switching between cloakbrowser (a Chromium fork) and patchright (stock
# Chromium): the binary versions / extensions / cookie file formats are not
# guaranteed to be compatible across forks. Sharing one user_data_dir caused
# patchright to fail with "Connection closed while reading from the driver"
# after cloakbrowser had populated the directory. (2026-05-02 root cause.)
def _engine_user_data_dir(engine: str) -> str:
    return os.path.join(_BROWSER_USER_DATA, engine)
_BROWSER_TIMEOUT_MS = int(os.getenv('FETCH_BROWSER_TIMEOUT_MS', '25000'))
_BROWSER_WAIT_MS = int(os.getenv('FETCH_BROWSER_WAIT_MS', '3000'))
# 2026-05-02 adaptive retry wait — used by execute() when the first browser
# pass succeeds but extracts <_BROWSER_THIN_CONTENT_RETRY chars (typical SPA
# pattern: <title> emits synchronously, body arrives after a network round-trip
# that exceeds _BROWSER_WAIT_MS). One retry only, no further escalation.
_BROWSER_RETRY_WAIT_MS = int(os.getenv('FETCH_BROWSER_RETRY_WAIT_MS', '8000'))
_BROWSER_THIN_CONTENT_RETRY = int(os.getenv('FETCH_BROWSER_THIN_RETRY_THRESHOLD', '200'))


# 2026-05-02 production-deployment fix:
# Original code hardcoded `headless=False` because Chinese-enterprise sites
# (qcc / aiqicha / tianyancha) detect headless Chrome and serve anti-bot pages.
# That works on a Windows / macOS dev box where a real display is present but
# fails outright on a headless Linux server: patchright tries to launch a
# Chromium window, the OS has no $DISPLAY, the process exits with "Missing X
# server or $DISPLAY". Result: browser fallback never works in production.
#
# Resolution policy via KM_BROWSER_HEADLESS env:
#   - 'true'  → always headless (loses stealth on enterprise sites; OK for
#              cert-broken-but-benign sites like csnewvision.com)
#   - 'false' → always windowed (requires display; xvfb-run on Linux)
#   - 'auto'  (default) → windowed when $DISPLAY is set or on Windows/macOS;
#              headless otherwise. Most deploys "just work" with this.
#
# Recommended Linux production setup: install xvfb (`apt install xvfb`) and
# wrap PM2's interpreter via `xvfb-run` so $DISPLAY is set; then 'auto' picks
# windowed mode and we keep stealth. See README/ops docs for details.
def _resolve_browser_headless() -> bool:
    setting = (os.getenv('KM_BROWSER_HEADLESS') or 'auto').strip().lower()
    if setting in ('true', '1', 'yes', 'on'):
        return True
    if setting in ('false', '0', 'no', 'off'):
        return False
    # auto: pick based on platform + display availability
    if sys.platform in ('win32', 'darwin'):
        # Windows / macOS dev boxes always have a display.
        return False
    # Linux / other unix: trust $DISPLAY (set by xvfb-run, by SSH X-forwarding,
    # or by a real desktop session). Absence implies headless server.
    return not bool(os.environ.get('DISPLAY'))


_BROWSER_HEADLESS = _resolve_browser_headless()


# ─── 2026-05-02: Browser engine selector (CloakBrowser ↔ patchright) ────
# Why two engines coexist:
#   - patchright is empirically validated for our existing targets and is what
#     the original 4-layer fallback was tuned around. Kept as the safety floor.
#   - cloakbrowser (added 2026-05-02) is a Chromium fork with 49+ source-level
#     C++ stealth patches, plus humanize=True for behavioral mouse/keyboard
#     patterns. Newer (Feb 2026 first release), MIT-licensed, drop-in async
#     Playwright API. Strong candidate for harder anti-bot targets (qcc /
#     aiqicha / tianyancha) but the project is young — we ship it as the
#     default but auto-fall-back to patchright on launch failure so a binary
#     download glitch or platform issue can't kill browser fetching entirely.
#
# KM_BROWSER_ENGINE values:
#   'cloakbrowser' (default) — try cloakbrowser, fall back to patchright on
#                              ImportError / binary-download failure / launch
#                              error. Audit flag _engine in result meta.
#   'patchright'             — force patchright only, skip cloakbrowser.
#                              Use this if a regression hits and you need
#                              instant rollback.
#   'auto'                   — alias for 'cloakbrowser'.
#
# KM_BROWSER_HUMANIZE (cloakbrowser only):
#   '1' / 'true' (default)  — humanize=True passed to cloakbrowser. Bézier
#                             mouse curves, per-character typing, realistic
#                             scroll patterns. Bundled Botasaurus equivalent.
#   '0' / 'false'           — humanize=False. Slightly faster, slightly less
#                             stealthy. Use if behavioral patterns trigger
#                             unexpected timing-based detection on a target.
_BROWSER_ENGINE = (os.getenv('KM_BROWSER_ENGINE') or 'cloakbrowser').strip().lower()
if _BROWSER_ENGINE == 'auto':
    _BROWSER_ENGINE = 'cloakbrowser'
_BROWSER_HUMANIZE = (os.getenv('KM_BROWSER_HUMANIZE') or 'true').strip().lower() in ('1', 'true', 'yes', 'on')
# 全局锁: 同一时间只能有一个浏览器请求 (避免 patchright 多实例冲突)
_BROWSER_LOCK = asyncio.Lock()

# 2026-05-02: TLS strict mode toggle for the browser layer.
#
# Why this exists:
#   The HTTP layer (_http_fetch, L702-784) already falls back to verify=False
#   when a server's TLS cert is invalid (expired / self-signed / wrong CN).
#   Without this, the browser fallback layer (used when HTTP returns thin / SPA
#   content) was strictly verifying certs, so a site that is both cert-broken
#   AND JS-rendered — like csnewvision.com — could not be fetched at all.
#   Real-world impact: Enterprise crawling mode failed on the operator's own
#   company site because of an expired SSL cert.
#
# Default (KM_BROWSER_TLS_STRICT=0): browser context allows insecure TLS.
#   This matches the HTTP layer's de-facto behavior and removes the gap.
#   Every HTTPS browser fetch is tagged with `_ssl_unverified_browser=True`
#   in meta so downstream consumers (evidence persist, LLM prompts) can see
#   the trust level. The persistent context's user_data_dir keeps cookies
#   isolated from any real-user browser, limiting blast radius if MITM'd.
#
# Strict (KM_BROWSER_TLS_STRICT=1): re-enable cert validation.
#   For paranoid deployments where the operator would rather fail closed than
#   fetch from cert-broken sites. The HTTP layer's verify=False fallback still
#   works — only the browser layer becomes strict.
_BROWSER_TLS_STRICT = os.getenv('KM_BROWSER_TLS_STRICT', '0').strip() in ('1', 'true', 'yes', 'on')

# ─── DoH (DNS over HTTPS) 反污染 ─────────────────────────────────────
# 2026-05-01 (Job 98/99 fetch_url 22 次全失败的根因修复):
#   本机系统 DNS 把 csnewvision.com 等公网域名污染解析成 198.18.x.x
#   (RFC 6890 保留段) → SSRF 防护正确拒绝 → 官网正文永远拿不到.
#   修法: 系统 DNS 给保留 IP 时, 用 Cloudflare 1.1.1.1 DoH JSON API 二次解析.
#   DoH 给公网 IP → 缓存到 _DOH_OVERRIDE → monkey-patch socket.getaddrinfo
#   让 httpx 内部走真实 IP, 整个 _http_fetch 流程完全透明零改动.
#
# 安全分析: monkey-patch 是模块级全局, 但只在 _DOH_OVERRIDE 命中时改答案,
# 其他域名 passthrough — 副作用为零. _DOH_OVERRIDE 只在 _is_safe_host 通过
# DoH 校验后才写入 (DoH 自己也返回保留 IP 就拒绝), 所以不能被恶意域名利用.
_DOH_ENDPOINT = os.getenv('DOH_ENDPOINT', 'https://1.1.1.1/dns-query')
_DOH_TTL = 3600  # 缓存 1h
_DOH_OVERRIDE: dict[str, tuple[str, float]] = {}  # host → (real_ip, expire_ts)
_DOH_NEGATIVE: dict[str, float] = {}  # host → expire_ts (DoH 也拿不到的)


def _doh_cache_get(host: str) -> str | None:
    rec = _DOH_OVERRIDE.get(host)
    if rec and rec[1] > time.time():
        return rec[0]
    return None


async def _doh_resolve(host: str) -> str | None:
    """用 Cloudflare DoH JSON API 解析 A 记录, 返回首个公网 IPv4 或 None.

    DoH endpoint 走 IP (1.1.1.1) 不走域名, 不受本地 DNS 污染影响.
    """
    if host in _DOH_NEGATIVE and _DOH_NEGATIVE[host] > time.time():
        return None
    cached = _doh_cache_get(host)
    if cached:
        return cached
    try:
        async with httpx.AsyncClient(timeout=8) as c:
            r = await c.get(
                _DOH_ENDPOINT,
                params={'name': host, 'type': 'A'},
                headers={'Accept': 'application/dns-json'},
            )
        if r.status_code != 200:
            _DOH_NEGATIVE[host] = time.time() + 300  # 5min 负缓存
            return None
        body = r.json()
    except Exception:
        _DOH_NEGATIVE[host] = time.time() + 300
        return None
    answers = body.get('Answer') or []
    for ans in answers:
        if ans.get('type') != 1:  # A record only
            continue
        ip_str = (ans.get('data') or '').strip()
        try:
            addr = ipaddress.ip_address(ip_str)
        except ValueError:
            continue
        if (addr.is_private or addr.is_loopback or addr.is_link_local
                or addr.is_reserved or addr.is_multicast or addr.is_unspecified):
            continue
        # 命中公网 IP — 缓存并返回
        _DOH_OVERRIDE[host] = (ip_str, time.time() + _DOH_TTL)
        return ip_str
    _DOH_NEGATIVE[host] = time.time() + 300
    return None


# ── 一次性安装 socket.getaddrinfo monkey-patch ──
# 这是模块级全局 — 只在 _DOH_OVERRIDE 命中时替换答案, 其他域名 passthrough.
_orig_getaddrinfo = socket.getaddrinfo


def _patched_getaddrinfo(host, *args, **kwargs):
    if isinstance(host, (bytes, bytearray)):
        try:
            host_str = host.decode('ascii').lower()
        except UnicodeDecodeError:
            return _orig_getaddrinfo(host, *args, **kwargs)
    elif isinstance(host, str):
        host_str = host.lower()
    else:
        return _orig_getaddrinfo(host, *args, **kwargs)
    real = _doh_cache_get(host_str)
    if real:
        return _orig_getaddrinfo(real, *args, **kwargs)
    return _orig_getaddrinfo(host, *args, **kwargs)


if not getattr(socket, '_km_doh_patched', False):
    socket.getaddrinfo = _patched_getaddrinfo
    socket._km_doh_patched = True


async def _is_safe_host(host: str) -> tuple[bool, str]:
    """Return (ok, reason). Blocks loopback / private / link-local / reserved IPs.

    Async because DNS resolution (getaddrinfo) is blocking by default —
    previously stalled the entire event loop under concurrent fetch_url calls.

    2026-05-01: 系统 DNS 解到保留 IP 时, 启动 DoH 二次校验 (反 DNS 污染).
    DoH 拿到公网 IP 时缓存到 _DOH_OVERRIDE, 后续 socket.getaddrinfo 自动用真 IP.
    """
    if _ALLOW_INTERNAL:
        return True, ''
    if not host:
        return False, '空 hostname'
    h = host.lower().strip('[]')
    if h in _BLOCKED_HOSTS:
        return False, f'禁止的 hostname: {h}'
    try:
        addr = ipaddress.ip_address(h)
    except ValueError:
        # h 是域名, 跳过 IP 字面量分支, 走 DNS 解析
        # 先看 DoH 缓存有没有 — 命中说明之前救过, 直接放行
        if _doh_cache_get(h):
            return True, ''
        try:
            loop = asyncio.get_running_loop()
            resolved = await loop.getaddrinfo(h, None)
        except socket.gaierror as e:
            return False, f'DNS 解析失败: {e}'
        polluted = False
        for family, *_rest, sockaddr in resolved:
            ip_str = sockaddr[0]
            try:
                addr = ipaddress.ip_address(ip_str)
            except ValueError:
                continue
            if (addr.is_private or addr.is_loopback or addr.is_link_local
                    or addr.is_reserved or addr.is_multicast or addr.is_unspecified):
                polluted = True
                break
        if polluted:
            # DNS 污染嫌疑 — 启动 DoH 二次校验
            real_ip = await _doh_resolve(h)
            if real_ip:
                # DoH 拿到公网 IP, 后续 socket.getaddrinfo 会自动用真 IP, 放行
                return True, ''
            # DoH 也拿不到 / 也是保留 IP — 真危险, 拒绝
            return False, f'禁止访问内网/保留地址: {sockaddr[0]} (DoH 二次校验失败)'
        return True, ''
    if (addr.is_private or addr.is_loopback or addr.is_link_local
            or addr.is_reserved or addr.is_multicast or addr.is_unspecified):
        return False, f'禁止访问内网/保留地址: {h}'
    return True, ''


def _is_dns_pollution_ssrf(host: str, reason: str) -> bool:
    if 'DoH 二次校验失败' not in str(reason or ''):
        return False
    try:
        ipaddress.ip_address(str(host or '').strip('[]'))
        return False
    except ValueError:
        return bool(str(host or '').strip())


SCHEMA = {
    'type': 'function',
    'function': {
        'name': 'fetch_url',
        'description': (
            '访问指定 URL 并提取其中可读文本。适用于: 搜索得到链接后获取详细内容、'
            '用户提供的参考链接、政策原文抓取、技术文档阅读等场景。'
            'P6 (2026-04): HTTP 抓取失败/返回过短时自动切换浏览器渲染 (SPA 页面/反爬场景). '
            '访问 SPA 站点 (爱企查/企查查详情页/Vue/React/后加载内容) 可传 use_browser=true 直接走浏览器.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'url': {
                    'type': 'string',
                    'description': '完整 URL,需以 http:// 或 https:// 开头',
                },
                'max_chars': {
                    'type': 'integer',
                    'description': '最多返回字符数,默认 8000',
                    'default': 8000,
                },
                'use_browser': {
                    'type': 'boolean',
                    'description': '是否直接使用浏览器渲染 (适用 SPA / 以 JS 列表动态加载的页面). 默认 false (先试 HTTP, 失败时自动 fallback). 已知 SPA 站点可直接传 true 节省一次 HTTP 试探.',
                    'default': False,
                },
            },
            'required': ['url'],
        },
    },
}


def _resolve_sogou_redirect(html: str) -> str | None:
    """Sogou WeChat /link?url=... uses `url += '...';` piecewise concat."""
    parts = re.findall(r"url\s*\+\s*=\s*['\"]([^'\"]*)['\"]\s*;", html)
    if not parts:
        m = re.search(r'https?://mp\.weixin\.qq\.com/s[^\s"\'<>]+', html)
        return m.group(0) if m else None
    joined = ''.join(parts).replace('@', '')
    if 'mp.weixin.qq.com' not in joined and '%2F' in joined:
        from urllib.parse import unquote
        joined = unquote(joined)
    if '#' in joined:
        joined = joined.split('#')[0]
    return joined if joined.startswith(('http://', 'https://')) else None


def _filename_from_url(url: str, default_ext: str = 'pdf') -> str:
    path = unquote(urlparse(url).path or '')
    name = os.path.basename(path).strip()
    if not name:
        return f'document.{default_ext}'
    if '.' not in name and default_ext:
        return f'{name}.{default_ext}'
    return name


def _build_result_from_document_text(
    text: str,
    url: str,
    max_chars: int,
    *,
    title: str,
    content_type: str,
) -> dict:
    raw_char_count = len(text)
    text, was_truncated = _smart_truncate(text, max_chars)
    from .evidence import evidence_fields
    result: dict = {
        'url': url,
        'title': title,
        'content': text,
        'char_count': raw_char_count,
        'source_type': 'document',
        '_content_type': content_type,
        **evidence_fields(url, hit_count=1),
    }
    if was_truncated:
        result['truncated'] = True
        result['truncated_to'] = len(text)
    return result


def _resolve_js_redirect(html: str) -> str | None:
    """Generic JS/meta redirect resolver for search-engine wrapper pages.

    Handles patterns used by sogou.com/link, baidu.com/link, so.com/link
    (360), etc. when the wrapper only contains a client-side redirect.
    """
    # window.location.replace("...") / window.location.href = "..." / location.replace(...)
    patterns = [
        r"""window\.location\.(?:replace|href)\s*=?\s*\(?\s*['"]([^'"]+)['"]""",
        r"""location\.(?:replace|href)\s*=?\s*\(?\s*['"]([^'"]+)['"]""",
        r"""window\.location\s*=\s*['"]([^'"]+)['"]""",
        r"""top\.location\.(?:replace|href)\s*=?\s*\(?\s*['"]([^'"]+)['"]""",
    ]
    for pat in patterns:
        m = re.search(pat, html, re.I)
        if m:
            candidate = m.group(1).strip()
            if candidate.startswith(('http://', 'https://')):
                return candidate
    # <meta http-equiv="refresh" content="0;URL='...'">
    m = re.search(
        r"""<meta[^>]+http-equiv\s*=\s*['"]?refresh['"]?[^>]+content\s*=\s*['"]\d+\s*;\s*(?:URL|url)\s*=\s*['"]?([^'"\s]+)""",
        html, re.I,
    )
    if m:
        cand = m.group(1).strip().rstrip("'\"")
        if cand.startswith(('http://', 'https://')):
            return cand
    return None


async def _browser_fetch_cloak(url: str, wait_ms: int | None = None) -> tuple[str | None, str | None, dict]:
    """CloakBrowser flavour of _browser_fetch.

    Mirrors _browser_fetch's signature + return contract so the dispatcher
    can call either engine interchangeably. Differences from patchright:
      - top-level launch_persistent_context_async (not via async_playwright()
        .chromium.launch_persistent_context)
      - timezone (not timezone_id) — cloakbrowser renamed the kwarg
      - no `no_viewport` flag — pass viewport=None to mimic the same effect
      - humanize=_BROWSER_HUMANIZE — Bézier mouse curves + realistic typing
      - ignore_https_errors flows through **kwargs to underlying Playwright

    Tagged in meta with _engine='cloakbrowser' so audit can attribute results
    to the right binary. _ssl_unverified_browser flag preserved.
    """
    meta: dict = {'_via_browser': True, '_engine': 'cloakbrowser'}
    effective_wait_ms = wait_ms if wait_ms is not None else _BROWSER_WAIT_MS
    if wait_ms is not None:
        meta['_browser_wait_ms'] = effective_wait_ms

    try:
        from cloakbrowser import launch_persistent_context_async  # type: ignore
    except ImportError:
        return None, 'cloakbrowser 未安装 (pip install cloakbrowser)', meta

    start = time.time()
    async with _BROWSER_LOCK:
        ctx = None
        try:
            ctx = await launch_persistent_context_async(
                user_data_dir=_engine_user_data_dir('cloakbrowser'),
                headless=_BROWSER_HEADLESS,
                viewport=None,  # equivalent of patchright's no_viewport=True
                locale='zh-CN',
                timezone='Asia/Shanghai',  # NB: not timezone_id (cloakbrowser API)
                humanize=_BROWSER_HUMANIZE,
                ignore_https_errors=not _BROWSER_TLS_STRICT,  # via **kwargs
            )
            page = ctx.pages[0] if ctx.pages else await ctx.new_page()
            try:
                await page.goto(url, timeout=_BROWSER_TIMEOUT_MS, wait_until='domcontentloaded')
            except Exception as nav_err:
                return None, f'浏览器导航失败 (cloak): {type(nav_err).__name__}: {str(nav_err)[:100]}', meta
            await asyncio.sleep(effective_wait_ms / 1000.0)
            try:
                await page.wait_for_load_state('networkidle', timeout=4000)
            except Exception:
                pass
            title = (await page.title()) or ''
            html = await page.content()
            meta['title'] = title
            meta['_browser_render_ms'] = int((time.time() - start) * 1000)
            if not _BROWSER_TLS_STRICT and url.lower().startswith('https://'):
                meta['_ssl_unverified_browser'] = True
            if _BROWSER_HUMANIZE:
                meta['_humanize'] = True
            if '验证' in title or '安全检查' in title or 'WAF' in title:
                meta['_browser_antispider'] = True
                return html, f'浏览器渲染后命中反爬验证页 (title: {title[:40]!r})', meta
            return html, None, meta
        except Exception as e:
            return None, f'cloakbrowser 启动/抓取失败: {type(e).__name__}: {str(e)[:120]}', meta
        finally:
            if ctx is not None:
                try:
                    await ctx.close()
                except Exception:
                    pass


async def _browser_fetch_dispatch(url: str, wait_ms: int | None = None) -> tuple[str | None, str | None, dict]:
    """Pick browser engine per KM_BROWSER_ENGINE, with auto-fallback.

    Default 'cloakbrowser' tries cloakbrowser first; on ImportError / launch
    failure / network nav error, falls back to patchright so a binary glitch
    or platform-incompat issue can't take down the whole fetch chain.

    'patchright' forces patchright only (instant rollback knob).

    Note: a real anti-bot block (meta._browser_antispider) is NOT a cloak
    failure — both engines would hit the same wall, and falling through would
    just double the latency. Only fall through on launch/connect-class errors.
    """
    if _BROWSER_ENGINE == 'patchright':
        return await _browser_fetch(url, wait_ms=wait_ms)

    html, err, meta = await _browser_fetch_cloak(url, wait_ms=wait_ms)
    if html and not err:
        return html, err, meta
    if err and meta.get('_browser_antispider'):
        return html, err, meta
    # Launch-class failure — try patchright as the safety net.
    fallback_meta = {'_engine_fallback_from': 'cloakbrowser',
                     '_engine_fallback_reason': (err or '')[:120]}
    html2, err2, meta2 = await _browser_fetch(url, wait_ms=wait_ms)
    merged = {**fallback_meta, **meta2}
    return html2, err2, merged


async def _browser_fetch_adaptive(url: str) -> tuple[str | None, str | None, dict]:
    """Browser fetch with adaptive retry on thin SPA content.

    Wraps `_browser_fetch` with one retry: if the first pass succeeds but
    extracts < _BROWSER_THIN_CONTENT_RETRY chars (typical SPA pattern — the
    <title> emits synchronously but the body waits on an XHR/fetch round-trip
    that exceeded _BROWSER_WAIT_MS), retry once with _BROWSER_RETRY_WAIT_MS.
    Skips retry if the first attempt already looked like an anti-bot wall —
    extra wait won't help there, just delays the user.

    Why a single retry, not exponential: the slow-SPA case settles within
    ~6-8s on real sites (csnewvision.com, aiqicha details, qcc firm pages).
    Anything taking > 10s is usually a server-side JS bug or a never-firing
    networkidle event; further retries waste latency for diminishing returns.
    """
    html, err, meta = await _browser_fetch_dispatch(url)
    if err or not html:
        return html, err, meta

    # Quick text sniff to decide retry. Cheaper than _build_result_from_html
    # (no smart-truncate, no evidence_fields lookup) — we just need length.
    text = _extract_text(html)
    title = _extract_title(html)
    if len(text) >= _BROWSER_THIN_CONTENT_RETRY:
        return html, err, meta
    if _looks_like_antispider(title, text):
        # Anti-bot won't yield to extra wait; let caller handle the antispider
        # path (search rescue) on the first attempt's data.
        return html, err, meta

    # Thin content + benign page — give the SPA more time.
    html2, err2, meta2 = await _browser_fetch_dispatch(url, wait_ms=_BROWSER_RETRY_WAIT_MS)
    if err2 or not html2:
        # Retry failed entirely — return the original (still better than nothing).
        return html, err, meta

    text2 = _extract_text(html2)
    if len(text2) > len(text):
        # The retry produced more content. Tag the meta so downstream consumers
        # (evidence rows, LLM prompts, audit) can see the adaptive path fired.
        meta2['_browser_extended_wait'] = True
        meta2['_browser_first_attempt_chars'] = len(text)
        meta2['_browser_retry_chars'] = len(text2)
        return html2, None, meta2
    # No improvement — original was as good as it gets.
    return html, err, meta


async def _browser_fetch(url: str, wait_ms: int | None = None) -> tuple[str | None, str | None, dict]:
    """用 patchright 浏览器渲染 URL, 返回 (html, error, meta).

    Args:
        url: target URL
        wait_ms: post-navigation sleep before reading page content. None falls
            back to _BROWSER_WAIT_MS (3000ms default). Used by execute() to
            retry SPA thin-content cases with a longer wait.

    Returns:
        (html, None, meta)  成功 — meta 含 title/render_ms 等
        (None, error_str, meta)  失败 — error_str 是用户/LLM 友好描述

    Patchright 未安装时返 ('not_installed' error). 浏览器锁串行化执行,
    避免多个并发 fetch_url 同时启动多个 Chromium.
    """
    meta: dict = {'_via_browser': True}
    effective_wait_ms = wait_ms if wait_ms is not None else _BROWSER_WAIT_MS
    if wait_ms is not None:
        meta['_browser_wait_ms'] = effective_wait_ms
    try:
        from patchright.async_api import async_playwright  # type: ignore
    except ImportError:
        return None, 'patchright 未安装, 无法使用浏览器 fallback (pip install patchright)', meta

    start = time.time()
    async with _BROWSER_LOCK:
        try:
            async with async_playwright() as p:
                # 2026-05-02: ignore_https_errors mirrors the HTTP layer's
                # verify=False fallback (see _BROWSER_TLS_STRICT comment).
                # Without this, sites with expired/self-signed certs (e.g.
                # csnewvision.com) cannot be fetched even though their HTML is
                # benign and HTTP-layer fallback succeeded for similar URLs.
                ctx = await p.chromium.launch_persistent_context(
                    user_data_dir=_engine_user_data_dir('patchright'),
                    # 2026-05-02: was hardcoded headless=False (intentional for
                    # stealth on qcc/aiqicha) but failed on headless Linux.
                    # _resolve_browser_headless() picks the right value based
                    # on KM_BROWSER_HEADLESS or the runtime environment. See
                    # the comment at the top of this module for ops guidance.
                    headless=_BROWSER_HEADLESS,
                    no_viewport=True,
                    locale='zh-CN',
                    timezone_id='Asia/Shanghai',
                    ignore_https_errors=not _BROWSER_TLS_STRICT,
                )
                try:
                    page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                    try:
                        await page.goto(url, timeout=_BROWSER_TIMEOUT_MS, wait_until='domcontentloaded')
                    except Exception as nav_err:
                        return None, f'浏览器导航失败: {type(nav_err).__name__}: {str(nav_err)[:100]}', meta
                    # 等 SPA 渲染 + 后加载请求
                    await asyncio.sleep(effective_wait_ms / 1000.0)
                    try:
                        # networkidle 不强制 — 部分站点长连接永远 idle 不了
                        await page.wait_for_load_state('networkidle', timeout=4000)
                    except Exception:
                        pass
                    title = (await page.title()) or ''
                    html = await page.content()
                    meta['title'] = title
                    meta['_browser_render_ms'] = int((time.time() - start) * 1000)
                    # 2026-05-02: surface that this fetch may have bypassed
                    # cert validation. Only meaningful for HTTPS URLs and only
                    # when strict mode is off (default). Downstream evidence
                    # rows + LLM prompts get the audit signal automatically.
                    if not _BROWSER_TLS_STRICT and url.lower().startswith('https://'):
                        meta['_ssl_unverified_browser'] = True
                    # 检测被反爬 (浏览器仍可能被服务端识别)
                    if '验证' in title or '安全检查' in title or 'WAF' in title:
                        meta['_browser_antispider'] = True
                        return html, f'浏览器渲染后命中反爬验证页 (title: {title[:40]!r})', meta
                    return html, None, meta
                finally:
                    try:
                        await ctx.close()
                    except Exception:
                        pass
        except Exception as e:
            return None, f'浏览器启动失败: {type(e).__name__}: {str(e)[:120]}', meta


def _build_result_from_html(
    html: str,
    url: str,
    max_chars: int,
    *,
    via_browser: bool = False,
    extra_meta: dict | None = None,
) -> dict:
    """统一从 HTML 字符串构造 fetch_url 标准 result 形状.

    封装出来是因为 HTTP 路径和 browser fallback 路径都要走相同的
    title/text/_smart_truncate/evidence_fields 流程, 之前 inline 写两份易漂移.
    """
    title = _extract_title(html) or (extra_meta or {}).get('title', '') or ''
    text = _extract_text(html)
    raw_char_count = len(text)
    text, was_truncated = _smart_truncate(text, max_chars)

    if _looks_like_antispider(title, text):
        out: dict = {
            'url': url, 'title': title,
            'error': f'目标站点返回反爬验证页(仅 {raw_char_count} 字),建议换源或直接基于搜索结果摘要作答',
            'content': text[:200], 'char_count': raw_char_count,
            '_antispider': True,
        }
        if via_browser:
            out['_via_browser'] = True
        if extra_meta:
            out.update({k: v for k, v in extra_meta.items() if k.startswith('_')})
        return out

    from .evidence import evidence_fields
    ev = evidence_fields(url, hit_count=1)

    result: dict = {
        'url': url,
        'title': title,
        'content': text,
        'char_count': raw_char_count,
        **ev,
    }
    if was_truncated:
        result['truncated'] = True
        result['truncated_to'] = len(text)
    if via_browser:
        result['_via_browser'] = True
    if extra_meta:
        result.update({k: v for k, v in extra_meta.items() if k.startswith('_')})
    return result


async def execute(
    url: str,
    max_chars: int = 8000,
    use_browser: bool = False,
    auto_browser_fallback: bool = True,
    auto_search_fallback: bool = True,
    auto_jina_fallback: bool | None = None,
) -> dict:
    """Fetch a URL.

    Args:
        url: 目标 URL
        max_chars: 最多返回字符数
        use_browser: True 时跳过 HTTP, 直接走浏览器渲染 (适合已知 SPA 站点)
        auto_browser_fallback: HTTP 失败/抓到反爬/正文 < 200 字时自动切到浏览器
                                (LLM 看不到此参数, 仅后端默认 True; aiqicha_lookup
                                等内部调用可显式关掉)
        auto_jina_fallback: HTTP/本地浏览器仍失败或内容过薄时, 用 Jina Reader 兜底。
                            Jina 会保留链接摘要, 适合政策/公告/动态页的来源追溯。
                            None 表示跟随 auto_search_fallback, 避免严格内部调用被意外增强。
        auto_search_fallback: HTTP+浏览器都失败时, 用 web_search (Tavily+Valyu)
                                兜底拿 LLM-ready snippets 拼成 markdown 当 content 返回.
                                E1 (2026-04-30): 解 Job 80 fetch_url 7 条全空场景.
                                内部调用如想严格只拿原页面文本可显式关掉.
    """
    max_chars = min(int(max_chars or 8000), 20000)
    if auto_jina_fallback is None:
        auto_jina_fallback = auto_search_fallback
    if not url.startswith(('http://', 'https://')):
        return {'error': 'URL 必须以 http:// 或 https:// 开头', 'url': url}

    try:
        host = urlparse(url).hostname or ''
    except Exception:
        return {'error': 'URL 解析失败', 'url': url}
    safe, reason = await _is_safe_host(host)
    if not safe:
        if auto_search_fallback and _is_dns_pollution_ssrf(host, reason):
            sf_result = await _search_fallback(url, max_chars)
            if sf_result and not sf_result.get('error'):
                sf_result['_search_fallback_from'] = f'SSRF 防护: {reason}'
                return sf_result
            if sf_result and sf_result.get('error'):
                return {
                    'error': f'SSRF 防护: {reason}',
                    'url': url,
                    '_search_fallback_err': sf_result['error'],
                }
        return {'error': f'SSRF 防护: {reason}', 'url': url}

    # ── 显式 use_browser=True: 跳过 HTTP, 直接浏览器 ──
    if use_browser:
        html, err, meta = await _browser_fetch_adaptive(url)
        if err and not html:
            return {'error': f'浏览器抓取失败: {err}', 'url': url, **meta}
        if html:
            return _build_result_from_html(html, url, max_chars, via_browser=True, extra_meta=meta)
        return {'error': '浏览器抓取返回空', 'url': url, **meta}

    # ── 默认路径: HTTP 抓取 ──
    http_result = await _http_fetch(url, max_chars)

    # ── auto_browser_fallback: HTTP 失败/反爬/正文过短时切浏览器 ──
    if auto_browser_fallback and _http_result_warrants_fallback(http_result):
        # 用 HTTP 路径解析后的最终 URL (可能经过 sogou/baidu redirect)
        target_url = http_result.get('url') or url
        # SSRF 错误不 fallback (恶意 URL, 浏览器同样不该访问)
        err = (http_result.get('error') or '')
        if 'SSRF' in err:
            return http_result
        html, b_err, meta = await _browser_fetch_adaptive(target_url)
        if html and not b_err:
            br_result = _build_result_from_html(html, target_url, max_chars, via_browser=True, extra_meta=meta)
            br_result['_http_fallback_from'] = http_result.get('error') or f'http char_count={http_result.get("char_count", 0)}'
            # 2026-05-02 thin-content fall-through:
            # If browser succeeded but the page is a JS-bundle-only SPA where
            # the body never renders without runtime JS execution (real-world
            # case: csnewvision.com — 31 chars body even after extended wait),
            # don't terminate the chain here. Fall through to search rescue
            # which can reach the same content via search-engine snippets.
            # Threshold matches _BROWSER_THIN_CONTENT_RETRY so the policy is
            # "if a browser retry wouldn't have helped, try the search layer".
            br_thin = (br_result.get('char_count') or 0) < _BROWSER_THIN_CONTENT_RETRY
            br_antispider = bool(br_result.get('_antispider'))
            if not (br_thin and not br_antispider):
                return br_result
            # Stash the browser result so we can compare with search rescue
            # at the end of the search branch and pick the longer one.
            http_result['_browser_thin_result'] = br_result
        # 浏览器也失败 — 把浏览器错误附加到 HTTP 结果上, 进入 search fallback 兜底
        if b_err:
            http_result.setdefault('_browser_fallback_err', b_err)

    # ── Jina Reader fallback: hosted browser/curl reader with link summary ──
    # It runs before search snippet rescue so we still prefer actual page
    # content over search-engine summaries when the page can be read remotely.
    if auto_jina_fallback and _http_result_warrants_fallback(http_result):
        err = (http_result.get('error') or '')
        if 'SSRF' in err:
            return http_result
        jr_result = await _jina_reader_fallback(
            http_result.get('url') or url,
            max_chars,
            fallback_from=http_result.get('error') or f'http_chars={http_result.get("char_count", 0)}',
        )
        if jr_result and not jr_result.get('error'):
            if http_result.get('_browser_fallback_err'):
                jr_result['_browser_fallback_err'] = http_result['_browser_fallback_err']
            br_thin = http_result.get('_browser_thin_result')
            if br_thin:
                jr_result['_browser_thin_chars'] = br_thin.get('char_count')
            return jr_result
        if jr_result and jr_result.get('error'):
            http_result['_jina_reader_fallback_err'] = jr_result['error']

    # ── E1 auto_search_fallback: HTTP+浏览器都失败时, 用 web_search 引擎兜底 ──
    # 复用 Tavily + Valyu (.env 已配 key), 拿"该 host 的 LLM-ready snippets"
    # 拼 markdown 当 content. 比浏览器 fallback 更稳, 因为搜索引擎后端已渲染过 SPA.
    if auto_search_fallback and _http_result_warrants_fallback(http_result):
        err = (http_result.get('error') or '')
        if 'SSRF' in err:
            return http_result
        sf_result = await _search_fallback(url, max_chars)
        if sf_result and not sf_result.get('error'):
            # 搜索兜底成功 — 串联诊断字段让 LLM/审计能完整看到失败链
            sf_result['_search_fallback_from'] = (
                http_result.get('error') or f'http_chars={http_result.get("char_count", 0)}'
            )
            if http_result.get('_browser_fallback_err'):
                sf_result['_browser_fallback_err'] = http_result['_browser_fallback_err']
            # 2026-05-02 browser-thin fall-through (continued): if we kept a
            # browser-success-but-thin result earlier, pick whichever yielded
            # more usable content. Search snippets often beat a JS-bundle SPA
            # that didn't render, but occasionally the browser's <title>+meta
            # tags are still more relevant. Pick by char_count.
            br_thin = http_result.get('_browser_thin_result')
            if br_thin and (br_thin.get('char_count') or 0) > (sf_result.get('char_count') or 0):
                # Browser result was thin but still wins on char_count — keep it
                # but tag with the search-rescue diagnostics so LLM sees both.
                br_thin['_search_fallback_attempted'] = True
                br_thin['_search_fallback_chars'] = sf_result.get('char_count')
                return br_thin
            if br_thin:
                # Search rescue won — surface that we also tried the browser
                sf_result['_browser_thin_chars'] = br_thin.get('char_count')
            return sf_result
        if sf_result and sf_result.get('error'):
            # 搜索也失败 — 错误附加到原 http_result 上, 让上层看到完整诊断链
            http_result['_search_fallback_err'] = sf_result['error']
            # If we have a browser-thin result, return that as best-effort
            br_thin = http_result.get('_browser_thin_result')
            if br_thin:
                br_thin['_search_fallback_err'] = sf_result['error']
                return br_thin

    # If we have a browser-thin result and search rescue was disabled or
    # didn't run, return the thin result rather than the original http error.
    br_thin = http_result.get('_browser_thin_result')
    if br_thin:
        return br_thin

    return http_result


async def _jina_reader_fallback(url: str, max_chars: int, *, fallback_from: str = '') -> dict | None:
    """Use Jina Reader as a page-content fallback before search snippets."""
    try:
        from ..jina_reader import read_url
    except ImportError as e:
        return {'url': url, 'error': f'jina reader 内部 import 失败: {e}'}
    try:
        return await read_url(
            url,
            max_chars=max_chars,
            fallback_from=fallback_from,
            engine=os.getenv('JINA_READER_FETCH_ENGINE', os.getenv('JINA_READER_ENGINE', 'auto')),
            respond_with=os.getenv('JINA_READER_FETCH_RESPOND_WITH', os.getenv('JINA_READER_RESPOND_WITH', 'content')),
            retain_links=os.getenv('JINA_READER_FETCH_RETAIN_LINKS', os.getenv('JINA_READER_RETAIN_LINKS', 'text')),
            retain_images=os.getenv('JINA_READER_FETCH_RETAIN_IMAGES', os.getenv('JINA_READER_RETAIN_IMAGES', 'alt')),
            links_summary=True,
            images_summary=False,
        )
    except Exception as e:
        return {'url': url, 'error': f'jina reader fallback 失败: {type(e).__name__}: {str(e)[:120]}'}


# ── E1 (2026-04-30): search fallback 实现 ─────────────────────────────────
# fetch_url 在 HTTP + 浏览器都失败时, 不直接给 LLM 一个空 result, 而是用
# web_search 兜底拿"该 host 的 LLM-ready snippets". 这比浏览器 fallback 更稳,
# 因为 Tavily/Valyu 后端基于 Google/自家索引, 已经渲染过 SPA + 解过反爬.
# 实测 (Job 80 长沙新视界): csnewvision.com 是 SPA HTTP 抓 0 字, 但 Valyu
# 能拿到 about.html 的完整公司介绍 192 字 LLM-ready content.

# Search fallback 配置 (env 覆盖)
_SEARCH_FALLBACK_TIMEOUT = int(os.getenv('FETCH_SEARCH_FALLBACK_TIMEOUT', '15'))
# 单引擎 max_results — 2 引擎并发 × 5 = 最多 10 条原始, URL 去重后通常 7-9 条
_SEARCH_FALLBACK_PER_ENGINE = int(os.getenv('FETCH_SEARCH_FALLBACK_RESULTS', '5'))
# 跳过 _PATH_KEYWORD_STOPLIST 中的通用 path 词 (没有信息量)
_PATH_KEYWORD_STOPLIST = {
    'index', 'home', 'main', 'default', 'page', 'view', 'show',
    'list', 'detail', 'item', 'category', 'cat', 'tag',
}


def _build_search_fallback_query(url: str) -> str:
    """从 URL 抽取 hostname + path 关键词作为搜索 query.

    例:
        https://www.csnewvision.com/about.html  → 'csnewvision.com about'
        https://m.qcc.com/firm/c91c8.html        → 'qcc.com firm'
        https://example.com/                      → 'example.com'
    """
    try:
        parsed = urlparse(url)
    except Exception:
        return url

    host = (parsed.hostname or '').lower()
    # 去常见 subdomain 前缀, 让 Tavily/Valyu 的索引更宽
    for prefix in ('www.', 'm.', 'mobile.', 'wap.'):
        if host.startswith(prefix):
            host = host[len(prefix):]
            break

    # path 第一个有意义的 segment 作辅词
    path_keyword = ''
    for seg in (parsed.path or '').split('/'):
        seg = seg.strip()
        if not seg:
            continue
        # 去 .html / .php / .asp 等扩展名
        seg = re.sub(r'\.(html?|php|aspx?|jsp|do)$', '', seg, flags=re.I)
        if not seg or len(seg) < 3:
            continue
        if seg.lower() in _PATH_KEYWORD_STOPLIST:
            continue
        # 全数字/全 hex (id 之类) 没意义跳过
        if re.fullmatch(r'[0-9a-f]{6,}', seg, flags=re.I):
            continue
        path_keyword = seg
        break

    if path_keyword:
        return f'{host} {path_keyword}'
    return host


async def _search_fallback(url: str, max_chars: int) -> dict | None:
    """HTTP + 浏览器都失败时, 用 web_search 引擎兜底拿 snippets 拼成 content.

    并发 Tavily + Valyu, URL 去重后取前 8 条, 拼 markdown 当 content 返回.
    返回的 dict shape 与 _build_result_from_html 兼容 (有 url/title/content/
    char_count), 上层 evidence persist 走原 fetch_url 分支即可写入.

    Returns:
        dict on success: {url, title, content, char_count, _via_search_fallback,
                          _search_engines, _search_fallback_query, _search_fallback_results_count}
        dict on partial fail: {url, error: '...', _search_fallback_attempted: True, ...}
        None when 不应 fallback (理论上不会发生, 调用方已判定)
    """
    # Lazy import 避免循环依赖 (web_search 不 import fetch_url, 单向安全)
    try:
        from .web_search import _search_tavily, _search_valyu, _EngineError
    except ImportError as e:
        return {
            'url': url,
            'error': f'search fallback 内部 import 失败: {e}',
            '_search_fallback_attempted': True,
        }

    query = _build_search_fallback_query(url)
    if not query:
        return {
            'url': url,
            'error': 'search fallback 无法构造 query (URL 解析为空)',
            '_search_fallback_attempted': True,
        }

    results: list[dict] = []
    engines_used: list[str] = []
    errors: list[str] = []

    async def _run(name: str, fn) -> None:
        try:
            sub = await asyncio.wait_for(
                fn(query, _SEARCH_FALLBACK_PER_ENGINE),
                timeout=_SEARCH_FALLBACK_TIMEOUT,
            )
            for item in sub or []:
                results.append({'_engine': name, **item})
            engines_used.append(name)
        except _EngineError as e:
            errors.append(f'{name}: {e}')
        except asyncio.TimeoutError:
            errors.append(f'{name}: timeout({_SEARCH_FALLBACK_TIMEOUT}s)')
        except Exception as e:
            errors.append(f'{name}: {type(e).__name__}: {str(e)[:80]}')

    await asyncio.gather(
        _run('tavily', _search_tavily),
        _run('valyu', _search_valyu),
    )

    if not results:
        return {
            'url': url,
            'error': f'search fallback 全部失败. query={query!r}, errors={"; ".join(errors)[:200]}',
            '_search_fallback_attempted': True,
            '_search_fallback_query': query,
        }

    # URL 去重 (Tavily/Valyu 可能返回同一 URL)
    seen_urls: set[str] = set()
    unique: list[dict] = []
    for r in results:
        ru = (r.get('url') or '').strip()
        if not ru or ru in seen_urls:
            continue
        seen_urls.add(ru)
        unique.append(r)

    # 拼 markdown content (前 8 条)
    parsed = urlparse(url)
    host = (parsed.hostname or '').lower()
    blocks: list[str] = [
        f'# 搜索引擎兜底召回 (原 URL 直接抓取失败)',
        f'',
        f'原始 URL: {url}',
        f'兜底查询: `{query}`',
        f'调用引擎: {", ".join(engines_used) or "(全部失败)"}',
    ]
    if errors:
        blocks.append(f'引擎错误: {"; ".join(errors)[:200]}')
    blocks.append(f'去重后 {len(unique)} 条, 展示前 {min(8, len(unique))} 条:')
    blocks.append('')

    for i, r in enumerate(unique[:8], 1):
        title = (r.get('title') or '').strip()[:160]
        ru = (r.get('url') or '').strip()
        sn = (r.get('snippet') or '').strip()
        eng = r.get('_engine') or ''
        blocks.append(f'## [{i}] {title}')
        if ru:
            blocks.append(f'URL: {ru}  (via {eng})')
        if sn:
            blocks.append('')
            blocks.append(sn)
        blocks.append('')

    content = '\n'.join(blocks)
    if len(content) > max_chars:
        content = content[:max_chars] + '\n…[search fallback 内容已截断]'

    return {
        'url': url,
        'title': f'搜索兜底召回: {host}',
        'content': content,
        'char_count': len(content),
        '_via_search_fallback': True,
        '_search_engines': engines_used,
        '_search_fallback_query': query,
        '_search_fallback_results_count': len(unique),
        '_search_fallback_engines_failed': errors or None,
    }


def _http_result_warrants_fallback(result: dict) -> bool:
    """HTTP 路径的结果是否值得用浏览器再试一次.

    触发条件 (任一):
      - 返回了 error 字段 (HTTP 4xx/5xx, timeout, 网络异常)
      - 命中反爬页 (_antispider=True)
      - char_count < 200 (常见 SPA 空骨架)
    """
    if not isinstance(result, dict):
        return False
    if result.get('error'):
        # SSRF 不应 fallback (上层会过滤 SSRF, 此处保险).
        # Unsupported content types may still be readable through Jina Reader
        # (Office/images/PDF variants), so keep those eligible.
        err = str(result.get('error') or '')
        if 'SSRF' in err:
            return False
        return True
    if result.get('_antispider'):
        return True
    if (result.get('char_count') or 0) < 200:
        return True
    return False


async def _http_fetch(url: str, max_chars: int) -> dict:
    """HTTP-only fetch pipeline. 拆出来便于上层 auto fallback 决策.

    与原 execute 实现等价 — SSRF 防护 / 手动 redirect / sogou unwrap 等全部保留.
    """
    headers = {
        'User-Agent': BROWSER_UA,
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
    }

    original_url = url
    resolved_via_sogou = False
    ssl_warning: str | None = None  # 2026-05-01: 记录降级 verify=False 的原因, 让 LLM 溯源
    html = ''

    try:
        # P0 fix per 2026-04 audit: previously httpx 自动 follow_redirects=True,
        # 上游返回 302 Location: http://127.0.0.1:9001/admin 时,httpx 已经把这跳
        # 完成了再让我们看到响应,SSRF 校验形同虚设。改为手动循环跟随 + 每跳前
        # 用 _is_safe_host 校验目标 host,失败立即返回 SSRF 错误。
        #
        # 2026-05-01: SSL 证书容错 — 一些公司官网 (e.g. csnewvision.com) 证书过期但
        # 仍有有效内容. 第一次 verify=True; 遇到 CERTIFICATE_VERIFY_FAILED 重试 verify=False
        # (仅 GET 不发凭证, 安全风险可控), 标记 ssl_warning 让 LLM 知道源站证书有问题.
        verify_modes = [True, False] if url.lower().startswith('https://') else [True]
        last_exc: Exception | None = None
        for verify_attempt, verify_val in enumerate(verify_modes):
            try:
                async with httpx.AsyncClient(timeout=25, follow_redirects=False, verify=verify_val) as c:
                    current = url
                    r = None
                    for hop in range(_MAX_REDIRECTS + 1):
                        r = await c.get(current, headers=headers)
                        if r.status_code in (301, 302, 303, 307, 308):
                            loc = r.headers.get('Location') or r.headers.get('location') or ''
                            if not loc:
                                break
                            next_url = urljoin(current, loc)
                            next_host = (urlparse(next_url).hostname or '').lower()
                            safe_hop, reason_hop = await _is_safe_host(next_host)
                            if not safe_hop:
                                return {'error': f'SSRF 防护(redirect): {reason_hop}', 'url': original_url}
                            if hop >= _MAX_REDIRECTS:
                                return {'error': f'重定向跳数超过 {_MAX_REDIRECTS}', 'url': original_url}
                            current = next_url
                            continue
                        break
                    url = str(r.url) if r is not None else current
                    if r is None or r.status_code >= 400:
                        return {'error': f'HTTP {r.status_code if r else "no_response"}', 'url': url}
                    content_type = r.headers.get('content-type', '').lower()
                    if 'application/pdf' in content_type:
                        filename = _filename_from_url(url, 'pdf')
                        try:
                            from ..document_parser import parse_document
                            text = parse_document(filename, r.content)
                        except Exception as e:
                            return {'error': f'PDF 解析失败: {type(e).__name__}: {str(e)[:160]}', 'url': url}
                        return _build_result_from_document_text(
                            text,
                            url,
                            max_chars,
                            title=filename,
                            content_type=content_type,
                        )
                    if 'text/html' not in content_type and 'text/plain' not in content_type:
                        return {'error': f'不支持的内容类型: {content_type}', 'url': url}
                    html = r.text

                    # 1. Sogou WeChat /link (specialized JS assembly)
                    #    SECURITY: require the resolved URL's *hostname* (parsed) to
                    #    be exactly mp.weixin.qq.com — the old substring check was
                    #    satisfied by anything containing that literal, e.g.
                    #    `http://10.0.0.1/?fake=mp.weixin.qq.com/s/`.
                    if 'weixin.sogou.com/link' in str(r.url) or 'weixin.sogou.com/link' in url:
                        real = _resolve_sogou_redirect(html)
                        if real:
                            real_host = (urlparse(real).hostname or '').lower()
                            if real_host == 'mp.weixin.qq.com':
                                safe_real, reason_real = await _is_safe_host(real_host)
                                if safe_real:
                                    r2 = await c.get(real, headers={**headers, 'Referer': 'https://weixin.sogou.com/'})
                                    if r2.status_code < 400:
                                        html = r2.text
                                        url = real
                                        resolved_via_sogou = True

                    # 2. Generic search-engine JS redirect (sogou.com/link, baidu.com/link,
                    #    so.com/link, ...). If the content is suspiciously small (<2k)
                    #    and looks like a redirect wrapper, try to extract the real URL.
                    #    SECURITY: re-validate the resolved target through _is_safe_host
                    #    (previously absent — this was the SSRF bypass vector).
                    final_url_str = str(r.url)
                    is_wrapper = any(w in final_url_str for w in (
                        'sogou.com/link', 'baidu.com/link', 'so.com/link',
                        'so360.com/link', 'soso.com/link',
                    ))
                    if is_wrapper and len(html) < 2000 and 'mp.weixin.qq.com' not in url:
                        real2 = _resolve_js_redirect(html)
                        if real2 and real2 != url:
                            redir_host = urlparse(real2).hostname or ''
                            safe_r, _ = await _is_safe_host(redir_host)
                            if safe_r:
                                try:
                                    r3 = await c.get(real2, headers=headers)
                                    if r3.status_code < 400:
                                        html = r3.text
                                        url = real2
                                except Exception:
                                    pass
                # 成功: break verify_modes 循环
                if verify_attempt > 0:
                    ssl_warning = '源站 SSL 证书校验失败 (e.g. expired/self-signed), 已降级 verify=False 抓取'
                break
            except (httpx.ConnectError, httpx.RemoteProtocolError) as e:
                # 仅 SSL 类错误降级到 verify=False, 其他直接抛
                msg = str(e).lower()
                if any(s in msg for s in ('certificate', 'ssl', 'tls', 'verify_failed')):
                    last_exc = e
                    continue  # 重试 verify=False
                raise
    except httpx.TimeoutException:
        return {'error': '请求超时 (25s)', 'url': url}
    except Exception as e:
        return {'error': f'请求失败: {e}', 'url': url}

    extra: dict = {}
    if resolved_via_sogou:
        extra['_sogou_redirect_from'] = original_url
    if ssl_warning:
        extra['_ssl_warning'] = ssl_warning
    if not html:
        return {
            'error': f'HTTP 抓取返回空正文: {type(last_exc).__name__}: {str(last_exc)[:160]}' if last_exc else 'HTTP 抓取返回空正文',
            'url': url,
        }
    return _build_result_from_html(html, url, max_chars, via_browser=False, extra_meta=extra)


# ─── P11: 智能截断 ──────────────────────────────────────────────────────────
# 旧版: text[:max_chars] + '...[已截断]' — 直接尾部 cut, 长政策文档丢失全部尾段
# (申报截止日期 / 联系方式 / 附件清单等).
# 新版: 40% 头 + 40% 尾 + 20% 中段标题骨架 (Markdown ##/### 标题列表).
# 头尾在 \n\n 段落边界对齐, 不会切到半个段落中间.

_HEADING_LINE = re.compile(r'^#{1,6}\s+.+$', re.MULTILINE)


def _smart_truncate(text: str, max_chars: int) -> tuple[str, bool]:
    """超长文本智能截断: 保留首尾 + 中段标题骨架.

    Args:
        text: _extract_text 输出 (含 Markdown 标题结构)
        max_chars: 最终输出的目标字符数 (软上限, 实际可能略超因为标题骨架变长)

    Returns:
        (truncated_text, was_truncated)
        was_truncated=False 表示原文已 ≤ max_chars, 直接返回
    """
    if len(text) <= max_chars:
        return text, False

    head_b = int(max_chars * 0.4)
    tail_b = int(max_chars * 0.4)
    skel_b = max_chars - head_b - tail_b  # 留给标题骨架

    # 头部: 在最后一个 \n\n 段落边界处切, 避免半截段落
    head_raw = text[:head_b]
    last_para = head_raw.rfind('\n\n')
    head = head_raw[:last_para] if last_para > head_b // 2 else head_raw

    # 尾部: 在第一个 \n\n 处切, 跳过半截段落开头
    tail_raw = text[-tail_b:]
    first_para = tail_raw.find('\n\n')
    tail = tail_raw[first_para + 2:] if 0 <= first_para < tail_b // 2 else tail_raw

    # 中段: head 之后到 tail 之前
    middle_start = len(head)
    middle_end = len(text) - len(tail)
    middle = text[middle_start:middle_end] if middle_end > middle_start else ''

    # 提取中段所有 Markdown 标题作为"目录骨架"
    headings = _HEADING_LINE.findall(middle)
    skel_text = '\n'.join(headings)
    if len(skel_text) > skel_b:
        # 标题太多, 只取前 N 行直到塞满 skel_b
        truncated_skel = []
        cur_len = 0
        for h in headings:
            if cur_len + len(h) + 1 > skel_b - 20:  # 预留 20 字给"... 等更多"标记
                break
            truncated_skel.append(h)
            cur_len += len(h) + 1
        skel_text = '\n'.join(truncated_skel)
        if len(truncated_skel) < len(headings):
            skel_text += f'\n... 还有 {len(headings) - len(truncated_skel)} 个标题省略'

    omitted_chars = len(text) - len(head) - len(tail)
    if skel_text:
        marker = (
            f'\n\n[...省略 ~{omitted_chars:,} 字 中间内容. 中段标题骨架:\n'
            f'{skel_text}\n]\n\n'
        )
    else:
        marker = f'\n\n[...省略 ~{omitted_chars:,} 字 中间内容(无标题结构)...]\n\n'

    return head + marker + tail, True


_ANTISPIDER_MARKERS = (
    '百度安全验证', 'wappass.baidu.com', '滑块验证', '请输入验证码',
    '网络不给力', '安全检查', '反爬虫', 'antispider',
    '人机识别', '请完成验证', '请稍候 …', 'security check',
    'verify you are a human', 'verify your browser',
)


def _looks_like_antispider(title: str, text: str) -> bool:
    """When *body* is small AND contains any anti-bot marker, treat as failed."""
    if len(text) > 600:
        return False
    blob = (title + '\n' + text).lower()
    return any(m in title or m in text or m.lower() in blob for m in _ANTISPIDER_MARKERS)


def _extract_title(html: str) -> str:
    m = re.search(r'<title[^>]*>(.*?)</title>', html, re.I | re.S)
    return unescape(re.sub(r'\s+', ' ', m.group(1))).strip() if m else ''


def _extract_text(html: str) -> str:
    html = re.sub(r'<script[^>]*>.*?</script>', '', html, flags=re.I | re.S)
    html = re.sub(r'<style[^>]*>.*?</style>', '', html, flags=re.I | re.S)
    html = re.sub(r'<nav[^>]*>.*?</nav>', '', html, flags=re.I | re.S)
    html = re.sub(r'<header[^>]*>.*?</header>', '', html, flags=re.I | re.S)
    html = re.sub(r'<footer[^>]*>.*?</footer>', '', html, flags=re.I | re.S)
    html = re.sub(r'<aside[^>]*>.*?</aside>', '', html, flags=re.I | re.S)
    html = re.sub(r'<!--.*?-->', '', html, flags=re.S)

    # P11 (2026-04): h1..h6 → Markdown 标题, 给 _smart_truncate 留出"目录骨架"信号.
    # 旧版直接把 h 标签和 p/div 一样压成 \n, 截断时无法区分"哪行是标题",
    # 长政策文档被尾部 cut 时彻底丢失结构. 现在保留为 ## / ### 风格,
    # _smart_truncate 用 _HEADING_LINE regex 提取作为目录.
    for level in range(1, 7):
        html = re.sub(
            rf'<h{level}[^>]*>(.*?)</h{level}>',
            lambda m, lv=level: '\n\n' + ('#' * lv) + ' ' + re.sub(r'<[^>]+>', '', m.group(1)).strip() + '\n\n',
            html,
            flags=re.I | re.S,
        )

    html = re.sub(r'<(p|div|li|br|tr)[^>]*>', '\n', html, flags=re.I)
    text = re.sub(r'<[^>]+>', '', html)
    text = unescape(text)
    text = re.sub(r'[ \t]+', ' ', text)
    text = re.sub(r'\n\s*\n+', '\n\n', text)
    return text.strip()
