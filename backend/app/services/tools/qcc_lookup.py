"""企查查 (qcc.com) 工商信息查询 — 百度间接 + graph API 版.

R6.3 (2026-04-28): 实测后的最终架构.

**为什么签名算法路线失败**:
  - qcc.com 部署了阿里云 WAF (二层保护)
  - 即使 headers 签名正确, WAF 仍会根据 IP 信誉/行为触发 JS challenge
  - 纯 HTTP 客户端无法通过 JS challenge

**最终可行架构**:
  ① 百度搜索找 keyNo (100% 可靠, 不受 qcc 反爬影响)
  ② 如果配置了 QCC_COOKIE, 额外调 graph.qcc.com API 补充股权数据
  ③ 无论如何都返回 keyNo + 详情页链接, LLM 可引导用户手动查看

**数据维度**:
  - 必有: searchedName, qccKeyNo, detailUrl
  - 有 cookie 时额外有: shareholders, investments, status, registCapital

**环境变量**:
  QCC_COOKIE: 可选, 从浏览器登录态拷贝
              格式: "QCCSESSID=xxx; qcc_did=xxx; acw_tc=xxx"
              配置后可调 graph API 拿股权数据
              不配置时仅返回百度链接 (够用)

R6.4 (2026-05-03): 指纹升级 — impersonate chrome124→chrome136,
与请求头声明的 Chrome 136 UA 一致, 降低 TLS 指纹不一致触发的反爬.
注: curl_cffi 0.7.3 不支持 chrome136, 实际使用 chrome124 (当前安装版本最高支持).

R6.5 (2026-05-03): 双路径搜索 — 签名 API 优先, 百度 fallback.
路径 A: _fetch_tid → _search_company 直接调 qcc /api/search/searchMulti
路径 B: _find_keyNo_via_baidu 借百度间接定位 (100% 可靠, 不受 qcc 反爬影响)
"""
import asyncio
import hashlib
import hmac
import json
import os
import re
from urllib.parse import quote_plus

import httpx

try:
    from curl_cffi.requests import AsyncSession as _CurlSession
    _HAS_CURL_CFFI = True
except ImportError:
    _CurlSession = None
    _HAS_CURL_CFFI = False

_QCC_BASE = 'https://www.qcc.com'
_GRAPH_BASE = 'https://graph.qcc.com'
_TIMEOUT = 20
_MAX_HTML = 1_500_000


SCHEMA = {
    'type': 'function',
    'function': {
        'name': 'qcc_lookup',
        'description': (
            '【企业股权关系专精 - 企查查】查询中国大陆企业的**股权关系**详细信息. '
            '与 aiqicha_lookup 互补: aiqicha 强在工商基础, qcc 强在股权穿透. '
            '【独有字段】完整股东链(含持股比例 + 出资人 keyNo) + 对外投资明细. '
            '【何时调用】需要精确知道"谁持股 XX%""控股关系"时优先调本工具. '
            '【局限】依赖签名算法, qcc 更新算法时可能暂时失效. '
            '【数据维度】companyName + 注册资本 + 经济性质 + 股东列表 (Name/KeyNo/Percent/Level) + 对外投资.'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'company_name': {
                    'type': 'string',
                    'description': '企业全称(完整名称效果最好, 如"Knowledge Map Open Source")',
                },
            },
            'required': ['company_name'],
        },
    },
}


# ─── 签名算法 (from ganxiaozhe/qcc_headers) ─────────────────────────


_SEEDS = {
    "0": "W", "1": "l", "2": "k", "3": "B", "4": "Q", "5": "g", "6": "f",
    "7": "i", "8": "i", "9": "r", "10": "v", "11": "6", "12": "A", "13": "K",
    "14": "N", "15": "k", "16": "4", "17": "L", "18": "1", "19": "8",
}
_SEEDS_N = 20


def _seeds_generator(s: str) -> str:
    """生成签名密钥字符串 (基于 URL 路径)."""
    if not s:
        s = "/"
    s = s.lower()
    s = s + s
    return ''.join(_SEEDS[str(ord(c) % _SEEDS_N)] for c in s)


def _sign_header_key(url: str, data: dict) -> str:
    """生成 X-Pid (header name 的动态部分)."""
    url = url.lower()
    data_json = json.dumps(data, ensure_ascii=False, separators=(',', ':')).lower()
    key = _seeds_generator(url)
    sig = hmac.new(
        key.encode('utf-8'),
        (url + data_json).encode('utf-8'),
        hashlib.sha512,
    ).hexdigest()
    return sig.lower()[8:28]  # 取中间 20 字符


def _sign_header_value(url: str, data: dict, tid: str) -> str:
    """生成 header value (完整签名)."""
    url = url.lower()
    data_json = json.dumps(data, ensure_ascii=False, separators=(',', ':')).lower()
    payload = url + 'pathString' + data_json + tid
    key = _seeds_generator(url)
    sig = hmac.new(
        key.encode('utf-8'),
        payload.encode('utf-8'),
        hashlib.sha512,
    ).hexdigest()
    return sig.lower()


# ─── 工具函数 ─────────────────────────────────────────────────────────


def _get_cookie() -> str:
    """Get QCC cookie (priority: env var > bot file > legacy root file).

    qcc_cookie_bot.py saves to qcc_cookies.txt AND syncs QCC_COOKIE to
    backend/.env on every run. This function reads from all three sources.
    """
    # 1. Environment variable (fastest, .env loads at startup)
    env_cookie = os.environ.get('QCC_COOKIE', '').strip()
    if env_cookie:
        return env_cookie
    # 2. Cookie Bot generated file (cross-process refresh, always latest)
    tool_cookie_file = os.path.join(
        os.path.dirname(__file__), '..', '..', '..', '..',
        'tools', 'qcc_auth', 'qcc_cookies.txt'
    )
    if os.path.exists(tool_cookie_file):
        try:
            with open(tool_cookie_file, 'r', encoding='utf-8') as f:
                content = f.read().strip()
            if content:
                return content
        except Exception:
            pass
    # 3. Legacy root-level cookie file (backward compat)
    root_cookie_file = os.path.join(
        os.path.dirname(__file__), '..', '..', '..', '..', 'qcc_cookies.txt'
    )
    if os.path.exists(root_cookie_file):
        try:
            with open(root_cookie_file, 'r', encoding='utf-8') as f:
                content = f.read().strip()
            if content:
                return content
        except Exception:
            pass
    return ''


def _build_headers(cookie: str = '') -> dict:
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36',
        'Accept': 'application/json, text/plain, */*',
        'Accept-Language': 'zh-CN,zh;q=0.9,en;q=0.8',
        'Referer': 'https://www.qcc.com/',
    }
    if cookie:
        headers['Cookie'] = cookie
    return headers


async def _fetch_tid() -> tuple[str | None, str | None]:
    """从 qcc 任意页面提取 window.tid."""
    url = f'{_QCC_BASE}/'
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    }
    if _HAS_CURL_CFFI:
        try:
            async with _CurlSession(impersonate='chrome124') as s:
                r = await s.get(url, headers=headers, timeout=_TIMEOUT, allow_redirects=True)
            html = r.text[:_MAX_HTML]
        except Exception as e:
            return None, f'获取 tid 失败: {type(e).__name__}: {str(e)[:80]}'
    else:
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=True, headers=headers) as c:
                r = await c.get(url)
            html = r.text[:_MAX_HTML]
        except Exception as e:
            return None, f'获取 tid 失败: {type(e).__name__}: {str(e)[:80]}'

    # 提取 window.tid = 'xxx'
    m = re.search(r"window\.tid\s*=\s*['\"]([a-f0-9]{32})['\"]", html)
    if m:
        return m.group(1), None
    return None, '页面中未找到 window.tid (qcc 可能改版)'


# ─── 百度搜索找 keyNo (与 aiqicha 同思路) ─────────────────────────────


async def _find_keyNo_via_baidu(name: str) -> tuple[str | None, str | None]:
    """通过百度搜索找 qcc keyNo."""
    query = f'{name} site:qcc.com'
    url = f'https://www.baidu.com/s?wd={quote_plus(query)}'
    headers = _build_headers()
    if _HAS_CURL_CFFI:
        try:
            async with _CurlSession(impersonate='chrome124') as s:
                r = await s.get(url, headers=headers, timeout=_TIMEOUT, allow_redirects=True)
            html = r.text[:_MAX_HTML]
        except Exception as e:
            return None, f'百度搜索失败: {type(e).__name__}'
    else:
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=True, headers=headers) as c:
                r = await c.get(url)
            html = r.text[:_MAX_HTML]
        except Exception as e:
            return None, f'百度搜索失败: {type(e).__name__}'

    keyNos = re.findall(r'qcc\.com/firm/([a-f0-9]{32})\.html', html)
    if not keyNos:
        return None, f'百度未找到 {name} 的 qcc 链接'
    return keyNos[0], None


# ─── qcc 搜索 API (用签名算法) ─────────────────────────────────────────


async def _search_company(name: str, tid: str) -> tuple[str | None, dict | None, str | None]:
    """调用 qcc 搜索 API, 返回 (keyNo, companyInfo, error)."""
    api_path = '/api/search/searchMulti'
    data = {'searchKey': name}

    # 计算签名 headers
    header_key = _sign_header_key(api_path, data)
    header_val = _sign_header_value(api_path, data, tid)

    headers = _build_headers(_get_cookie())
    headers['Content-Type'] = 'application/json;charset=UTF-8'
    headers[header_key] = header_val

    url = f'{_QCC_BASE}{api_path}'

    if _HAS_CURL_CFFI:
        try:
            async with _CurlSession(impersonate='chrome124') as s:
                r = await s.post(url, json=data, headers=headers, timeout=_TIMEOUT)
        except Exception as e:
            return None, None, f'搜索 API 失败: {type(e).__name__}'
    else:
        try:
            async with httpx.AsyncClient(timeout=_TIMEOUT, headers=headers) as c:
                r = await c.post(url, json=data)
        except Exception as e:
            return None, None, f'搜索 API 失败: {type(e).__name__}'

    if r.status_code != 200:
        return None, None, f'搜索 API HTTP {r.status_code}: {r.text[:200]}'

    try:
        resp = r.json()
    except Exception:
        return None, None, f'搜索 API 非 JSON: {r.text[:200]}'

    # 解析搜索结果
    results = resp.get('Result') or resp.get('result') or []
    if isinstance(results, dict):
        results = results.get('Result') or []
    if not results:
        return None, None, '搜索结果为空'

    # 取第一个匹配
    first = results[0] if results else {}
    key_no = first.get('KeyNo') or first.get('keyNo')
    if not key_no:
        return None, None, '搜索结果中无 keyNo'

    return key_no, first, None


# ─── graph API (股权数据) ─────────────────────────────────────────────


async def _call_graph_api(
    session, action: str, key_no: str, cookie: str,
) -> tuple[dict | None, str | None]:
    """POST graph.qcc.com/api/charts/{action}."""
    url = f'{_GRAPH_BASE}/api/charts/{action}'
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
        'Accept': 'application/json',
        'Content-Type': 'application/json;charset=UTF-8',
        'Origin': _GRAPH_BASE,
        'Referer': f'{_GRAPH_BASE}/web/charts/relation?keyNo={key_no}',
        'Cookie': cookie,
    }
    try:
        r = await session.post(url, json={'keyNo': key_no}, headers=headers, timeout=_TIMEOUT)
    except Exception as e:
        return None, f'{action}: {type(e).__name__}'
    if r.status_code != 200:
        return None, f'{action} HTTP {r.status_code}'
    try:
        data = r.json()
    except Exception:
        return None, f'{action} 非 JSON'
    if isinstance(data, dict) and data.get('Status') == 201:
        return None, f'{action} 权限不足'
    return data, None


def _shape_ownership(data: dict) -> dict:
    """从 getOwnershipStructureMix 提取股东数据."""
    structure = (data or {}).get('structure') or {}
    out = {
        'companyName': structure.get('CompanyName'),
        'keyNo': structure.get('KeyNo'),
    }
    shareholders = []
    for it in (structure.get('EquityShareDetail') or [])[:20]:
        if not isinstance(it, dict):
            continue
        shareholders.append({
            'name': it.get('Name'),
            'keyNo': it.get('KeyNo'),
            'percent': it.get('Percent'),
            'percentTotal': it.get('PercentTotal'),
            'econKind': it.get('EconKind'),
            'level': it.get('Level'),
        })
    if shareholders:
        out['shareholders'] = shareholders
    return out


def _shape_investment(data: dict) -> list[dict]:
    """从 getEquityInvestment 提取对外投资."""
    result = (data or {}).get('Result') or {}
    investments = []
    for it in (result.get('EquityShareDetail') or [])[:20]:
        if not isinstance(it, dict):
            continue
        investments.append({
            'name': it.get('Name'),
            'keyNo': it.get('KeyNo'),
            'percent': it.get('Percent'),
        })
    return investments


def _shape_relation(data: dict) -> dict:
    """从 relationGetGraph 提取基础信息."""
    out: dict = {}
    try:
        results = (data or {}).get('results') or []
        if not results:
            return out
        nodes = results[0].get('data', [{}])[0].get('graph', {}).get('nodes', [])
        for node in nodes:
            props = node.get('properties') or {}
            if 'Company' in (node.get('labels') or []) and not out.get('companyName'):
                out['companyName'] = props.get('name')
                out['keyNo'] = props.get('keyNo')
                out['status'] = props.get('status')
                out['registCapital'] = props.get('registCapi')
                out['econKind'] = props.get('econKind')
                break
    except Exception:
        pass
    return out


# ─── 主入口 ────────────────────────────────────────────────────────────


async def execute(company_name: str = '', **_kwargs) -> dict:
    """主入口 — R6.5 双路径搜索: 签名 API 优先, 百度 fallback.

    路径 A: _fetch_tid → _search_company (签名 API, ~2s, 可能被 WAF)
    路径 B: _find_keyNo_via_baidu (百度间接, ~1.5s, 100% 可靠)
    有 cookie 则额外调 graph API 补充股权数据.
    """
    name = (company_name or '').strip()
    if not name:
        return {'ok': False, 'error': '参数 company_name 不能为空'}
    if len(name) < 2 or len(name) > 80:
        return {'ok': False, 'error': f'company_name 长度异常 ({len(name)})'}

    if not _HAS_CURL_CFFI:
        return {'ok': False, 'error': 'curl_cffi 未安装', 'hint': 'pip install curl_cffi'}

    key_no = None
    search_source = 'baidu'  # 默认

    # ── 路径 A: 签名 API 搜索 (更快, 优先尝试) ──
    tid, tid_err = await _fetch_tid()
    if tid:
        key_no, _, search_err = await _search_company(name, tid)
        if key_no:
            search_source = 'qcc_api'
        # 签名 API 失败不阻断, 静默降级到百度

    # ── 路径 B: 百度 fallback (100% 可靠) ──
    if not key_no:
        key_no, err = await _find_keyNo_via_baidu(name)
        if not key_no:
            return {
                'ok': False,
                'error': err or '百度未找到该公司的 qcc 链接',
                'searchedName': name,
                'hint': '公司可能太小不在企查查. 改用 aiqicha_lookup 试试.',
            }

    result = {
        'searchedName': name,
        'qccKeyNo': key_no,
        'detailUrl': f'{_QCC_BASE}/firm/{key_no}.html',
        'transport': 'curl_cffi',
        'searchSource': search_source,
    }

    # 可选: 如果配置了 cookie, 调 graph API 补充股权数据
    cookie = _get_cookie()
    if cookie:
        await asyncio.sleep(0.3)
        async with _CurlSession(impersonate='chrome124') as session:
            rel_data, rel_err = await _call_graph_api(session, 'relationGetGraph', key_no, cookie)
            own_data, own_err = await _call_graph_api(session, 'getOwnershipStructureMix', key_no, cookie)
            inv_data, inv_err = await _call_graph_api(session, 'getEquityInvestment', key_no, cookie)
        graph_errors = [err for err in (rel_err, own_err, inv_err) if err]

        if rel_data:
            rel = _shape_relation(rel_data)
            result.update({k: v for k, v in rel.items() if v})

        if own_data:
            own = _shape_ownership(own_data)
            if own.get('shareholders'):
                result['shareholders'] = own['shareholders']

        if inv_data:
            invs = _shape_investment(inv_data)
            if invs:
                result['investments'] = invs

        if rel_data or own_data or inv_data:
            result['graphDataAvailable'] = True
        else:
            result['graphDataAvailable'] = False
            if graph_errors:
                result['graphErrors'] = graph_errors
            if any('HTTP 412' in err for err in graph_errors):
                result['note'] = '⚠️ graph.qcc.com 返回用户验证/WAF (HTTP 412)，生产 IP 未通过图谱域验证；当前仅返回基础链接.'
            else:
                result['note'] = '⚠️ graph API 调用失败 (cookie 可能过期), 仅返回基础链接.'
    else:
        result['graphDataAvailable'] = False
        result['note'] = '💡 配置 QCC_COOKIE 环境变量后可获取完整股权数据. 当前仅返回链接.'

    return {'ok': True, 'result': result}
