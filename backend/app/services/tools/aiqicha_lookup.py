"""爱企查 (aiqicha.baidu.com) 工商信息查询 — 间接搜索版.

R5 (2026-04-28): 重大架构升级 — 抛弃浏览器自动化, 改用 HTTP-only 间接搜索.

**为什么不直接搜爱企查?**
  爱企查的 /s?q=X 搜索接口对未登录用户返回**污染数据** (反爬陷阱) —
  无论查什么关键词, 都返回相同的"广东正诚XX"系列推荐结果.
  即使 cookies 完整, httpx 也拿不到登录态 (server 用其他指纹校验).

**为什么不用 Patchright?**
  浏览器方案启动慢 (5-10s), 内存大 (200MB+ Chromium), IP 仍可能被 ban.
  对于"拿企业工商基本信息"这个简单需求, 杀鸡用牛刀.

**新方案 (HTTP-only, 已验证)**:
  1. 通过百度搜索引擎 `site:aiqicha.baidu.com 公司名` 拿到正确 PID
     (爱企查的 detail 页是被百度索引的, 我们间接借力)
  2. 直接 httpx 抓 /company_detail_<pid> 页面
     (detail 页对游客**完全开放**, 含 window.pageData 完整 JSON)
  3. 用括号计数 (非 regex) 精确提取 JSON, 解析公司字段

**优势**:
  - ⚡ 速度: ~1-3s/查询 (vs Patchright 8-15s)
  - 🪶 内存: 无浏览器, 仅 httpx
  - 🔒 稳定: 借力百度搜索引擎, 反爬压力分散

字段覆盖 (公开可见, 实测全部可拿):
  - 企业名 / 法定代表人 / 统一社会信用代码 / 注册资本
  - 成立日期 / 经营状态 / 注册地址 / 经营范围 / 行业
  - 行政区划 / 营业执照号 / 纳税人识别号

环境变量:
  AIQICHA_COOKIE  — 可选, 从浏览器 HAR 提取的 baidu cookies (反爬触发时使用)
                    格式: 'BDUSS=xxx; BAIDUID=yyy; ...'
                    不设也能工作, 但连续高频请求易触发验证码
"""
import asyncio
import json
import os
import re
import sys
from urllib.parse import quote_plus

import httpx

# R5.5 (2026-05-03): 引入 curl_cffi 做 TLS 指纹伪装 — httpx 标准 Python TLS 指纹
# 在 IDC IP 上会被爱企查 WAF 识别为爬虫 → "百度安全验证". curl_cffi 的 impersonate
# 能模拟真实 Chrome 的 TLS 1.3 cipher suite / JA3 fingerprint.
# curl_cffi 0.7.3 最高支持 chrome124, 后续升级后可用 chrome136 与 UA 一致.
try:
    from curl_cffi.requests import AsyncSession as _CurlSession
    _curl_cffi_version = True
except ImportError:
    _CurlSession = None
    _curl_cffi_version = False

_AIQICHA_BASE = 'https://aiqicha.baidu.com'
_BAIDU_SEARCH = 'https://www.baidu.com/s'

# 单次请求 HTML 上限,防止 ReDoS / 内存爆炸
_MAX_HTML = 1_500_000

# 请求超时
_TIMEOUT = 20

# 默认请求头 (模拟真实浏览器)
_BASE_HEADERS = {
    'User-Agent': (
        'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
        '(KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36 Edg/136.0.0.0'
    ),
    'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8',
    'Accept-Language': 'zh-CN,zh;q=0.9',
    'sec-ch-ua': '"Chromium";v="136", "Microsoft Edge";v="136", "Not.A/Brand";v="99"',
    'sec-ch-ua-mobile': '?0',
    'sec-ch-ua-platform': '"Windows"',
    'sec-fetch-dest': 'document',
    'sec-fetch-mode': 'navigate',
    'sec-fetch-site': 'none',
    'sec-fetch-user': '?1',
    'upgrade-insecure-requests': '1',
}


def _build_headers(referer: str = '', cookie: str = '') -> dict:
    h = dict(_BASE_HEADERS)
    if referer:
        h['Referer'] = referer
        h['sec-fetch-site'] = 'cross-site' if 'baidu.com' not in referer else 'same-site'
    if cookie:
        h['Cookie'] = cookie
    return h


def _get_cookie() -> str:
    """获取 AIQICHA cookie (优先级: 环境变量 > Bot 生成文件).

    aiqicha_cookie_bot.py 刷新后自动写入 tools/aiqicha_auth/aiqicha_cookies.txt,
    同时同步更新 backend/.env 中的 AIQICHA_COOKIE. 本函数从两个来源读取,
    确保即使 .env 未重新加载也能拿到最新 cookie.
    """
    # 1. 环境变量 (最快, .env 加载时写入)
    env_cookie = os.environ.get('AIQICHA_COOKIE', '').strip()
    if env_cookie:
        return env_cookie
    # 2. Cookie Bot 生成的文件 (跨进程刷新后最新值)
    cookie_file = os.path.join(
        os.path.dirname(__file__), '..', '..', '..', '..',
        'tools', 'aiqicha_auth', 'aiqicha_cookies.txt'
    )
    if os.path.exists(cookie_file):
        try:
            with open(cookie_file, 'r', encoding='utf-8') as f:
                content = f.read().strip()
            if content:
                return content
        except Exception:
            pass
    return ''


SCHEMA = {
    'type': 'function',
    'function': {
        'name': 'aiqicha_lookup',
        'description': (
            '【企业工商基础信息 — 第一优先工具】查询中国大陆企业的工商详细信息. '
            '返回 15+ 字段: 企业名 / 统一社会信用代码 / 法定代表人 / 注册资本 / '
            '注册地址 / 经营范围 / 经营状态 / 成立日期 / 行业(4级分类). '
            '数据源: 爱企查 (aiqicha.baidu.com), 通过百度搜索间接定位 + httpx 直抓详情. '
            '【🎯 何时调用】: 任何企业背调/调研/工商查询场景, **作为第一步**调用本工具. '
            '【与其他工具的协作】: '
            '本工具 = 工商基础(法人/USCC/注资); '
            'enscan_lookup = ICP/小程序/App 等补充信息(配合调, plugins="miit,qimai,kuan,aladdin"); '
            'xiaolanben_lookup = 用户给 eid 时的更全字段(30+字段) + 对外投资明细; '
            'web_search = 股权穿透 / 高管简历 / 司法案件 / 最新新闻等动态信息. '
            '【局限】: 司法诉讼明细 / 完整股东链 / 实际控制人需要付费登录态, 本工具只返公开概要. '
            '即使返回 partial=True (反爬触发的部分数据), 也是有效的工商基础参考.'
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


# ─── Step 1: 百度搜索引擎找正确 PID ──────────────────────────────────


async def _find_pid_via_baidu(
    client,  # httpx.AsyncClient or _CurlSession (both have .get(url, headers=...))
    name: str,
) -> tuple[str | None, str | None, str]:
    """通过百度搜索 'X site:aiqicha.baidu.com' 找企业 PID.

    爱企查 detail 页被百度收录, 用搜索引擎间接定位最准确.
    比直接调爱企查 /s?q= 接口更可靠 (后者对游客返回污染数据).

    Returns:
        (pid, error_msg, baidu_html). baidu_html 可用于 fallback 解析 snippets.
    """
    query = f'{name} site:aiqicha.baidu.com'
    url = f'{_BAIDU_SEARCH}?wd={quote_plus(query)}'
    try:
        r = await client.get(url, headers=_build_headers())
    except Exception as e:
        return None, f'百度搜索失败: {type(e).__name__}: {str(e)[:120]}', ''
    if r.status_code != 200:
        return None, f'百度搜索 HTTP {r.status_code}', ''
    html = r.text[:_MAX_HTML]
    # 抽 PID — 爱企查链接形如 /company_detail_<pid>
    pids = re.findall(r'aiqicha\.baidu\.com/company_detail_(\d{8,20})', html)
    if not pids:
        return None, f'百度未找到 {name} 的爱企查链接 (公司可能太小或不在爱企查)', html
    return pids[0], None, html


def _extract_partial_from_baidu_snippets(name: str, baidu_html: str) -> dict:
    """从百度搜索结果的 snippets 抽取基础字段 (反爬触发的 fallback).

    爱企查页面被百度收录时, snippet 里通常会带:
      - 统一社会信用代码 (18 位)
      - 法定代表人姓名
      - 注册资本 (如 '500万人民币')
      - 注册地址 (前 30 字)

    返回的 partial 数据足以让 Phase 2 / LLM 写报告时知道关键工商基本信息.
    """
    # 限定到名称附近的 snippet 段, 提高匹配精度
    fields: dict = {}
    text = baidu_html

    # 统一社会信用代码 (18 位字母数字, 一般以 9XXXXX 开头)
    m = re.search(r'统一社会信用代码[\s:：]*([0-9A-HJ-NPR-Z]{18})', text)
    if m:
        fields['unifiedCode'] = m.group(1)
    # 法定代表人 (姓名 2-4 字, 常见汉字). "为" 是 snippet 里常见连接词, 排除.
    m = re.search(r'法定?代表人?[\s:：为]*([\u4e00-\u9fa5·]{2,8})', text)
    if m:
        legal = m.group(1).strip()
        # 去掉常见无关前缀字
        for pre in ('为', '是', '系', '由'):
            if legal.startswith(pre) and len(legal) > 2:
                legal = legal[len(pre):]
        fields['legalPerson'] = legal
    # 注册资本 (数字 + 万/亿 + 元/美元/港币)
    m = re.search(r'注册资本[\s:：]*([\d.,]+\s*(?:万|亿)\s*(?:人民币|元|美元|港币|港元)?)', text)
    if m:
        fields['regCapital'] = m.group(1).strip()
    # 成立日期 (YYYY-MM-DD 或 YYYY年MM月DD日)
    m = re.search(r'成立日期?[\s:：]*(\d{4}[-/年]\s*\d{1,2}[-/月]\s*\d{1,2})', text)
    if m:
        fields['startDate'] = m.group(1).strip()
    # 经营状态
    m = re.search(r'经营状态[\s:：]*([\u4e00-\u9fa5]{2,6})', text)
    if m:
        fields['openStatus'] = m.group(1).strip()
    return fields


# ─── Step 2: 抓详情页 + 解析 ────────────────────────────────────────


async def _fetch_detail(
    client,  # httpx.AsyncClient or _CurlSession (both have .get(url, headers=...))
    pid: str,
    cookie: str = '',
) -> tuple[dict | None, str | None]:
    """抓 /company_detail_<pid> 页面, 解析 window.pageData JSON.

    使用从百度跳转的 Referer 模拟真实用户访问路径, 大幅降低反爬触发率.
    """
    url = f'{_AIQICHA_BASE}/company_detail_{pid}'
    headers = _build_headers(
        referer='https://www.baidu.com/',
        cookie=cookie,
    )
    try:
        r = await client.get(url, headers=headers)
    except Exception as e:
        return None, f'详情请求失败: {type(e).__name__}: {str(e)[:120]}'
    if r.status_code != 200:
        return None, f'详情 HTTP {r.status_code}'
    html = r.text[:_MAX_HTML]
    # 检测验证码
    if '百度安全验证' in html or 'wappass.baidu.com/static' in html:
        return None, '触发百度安全验证 (IP 被反爬, 稍后重试或换 IP / 配置 AIQICHA_COOKIE)'
    data = _extract_pagedata(html)
    if not data:
        return None, 'window.pageData 解析失败 (页面结构变更或被反爬)'
    return data, None


def _extract_pagedata(html: str) -> dict | None:
    """用括号计数从 HTML 抽 window.pageData JSON.

    用 regex `\\{.+?\\}` 会因为 JSON 内嵌 } 提前截断, 改用括号配对扫描.
    支持字符串内的转义字符正确处理.
    """
    idx = html.find('window.pageData')
    if idx == -1:
        return None
    start = html.find('{', idx)
    if start == -1:
        return None
    depth = 0
    in_str = False
    esc = False
    for i in range(start, min(len(html), start + _MAX_HTML)):
        ch = html[i]
        if esc:
            esc = False
            continue
        if ch == '\\':
            esc = True
            continue
        if ch == '"':
            in_str = not in_str
            continue
        if in_str:
            continue
        if ch == '{':
            depth += 1
        elif ch == '}':
            depth -= 1
            if depth == 0:
                try:
                    return json.loads(html[start:i + 1])
                except json.JSONDecodeError:
                    return None
    return None


# ─── Step 3: 字段抽取 ────────────────────────────────────────────────


def _shape_result(data: dict, pid: str, searched_name: str) -> dict:
    """从 window.pageData 整理出 LLM 友好的字段子集."""
    res = data.get('result') or {}
    if not isinstance(res, dict):
        res = {}

    # 基础工商字段
    out = {
        'searchedName': searched_name,
        'pid': pid,
        'detailUrl': f'{_AIQICHA_BASE}/company_detail_{pid}',
        'companyName': res.get('entName'),
        'legalPerson': res.get('legalPerson'),
        'unifiedCode': res.get('unifiedCode'),
        'taxNo': res.get('taxNo'),
        'licenseNumber': res.get('licenseNumber'),
        'regCapital': res.get('regCapital'),
        'startDate': res.get('startDate'),
        'openStatus': res.get('openStatus'),
        'regAddr': res.get('regAddr') or res.get('addr'),
        'scope': res.get('scope'),
        'industry': res.get('industry'),
        'personTitle': res.get('personTitle'),  # 法人头衔
    }
    # 行业细分
    industry_more = res.get('industryMore')
    if isinstance(industry_more, dict):
        out['industryDetail'] = {
            'l1': industry_more.get('industryCode1'),
            'l2': industry_more.get('industryCode2'),
            'l3': industry_more.get('industryCode3'),
            'l4': industry_more.get('industryCode4'),
        }
    # 移掉空值
    return {k: v for k, v in out.items() if v not in (None, '', [], {})}


# ─── 主入口 ────────────────────────────────────────────────────────


async def execute(company_name: str = '', **_kwargs) -> dict:
    """主入口 — 给 LLM 调用.

    流程 (R5.5 双路径 + 多级 fallback):
      路径 A (curl_cffi): TLS 指纹伪装 → 百度搜 PID → 抓 detail 页 → 解析 15+ 字段
      路径 B (httpx):     降级路径, 与路径 A 逻辑一致但无 TLS 伪装

      1. 百度搜索 `公司名 site:aiqicha.baidu.com` → 拿 PID
      2. 抓爱企查详情页 → 解析 window.pageData → 整理 15+ 字段 (理想路径)
      3. 详情页反爬触发 → 重试 1 次 (sleep 3s)
      4. 仍失败 → 从百度搜索结果 snippets 解析基础字段 (USCC/法人/注资 partial fallback)
      5. snippets 也无 → 返 ok=False 含 detailUrl, 让 LLM 用 web_search 兜底

    任何一步失败都返 {ok: False, error: ...} 或 {ok: True, result: {..., partial: True}}.
    """
    name = (company_name or '').strip()
    if not name:
        return {'ok': False, 'error': '参数 company_name 不能为空'}
    if len(name) < 2 or len(name) > 80:
        return {'ok': False, 'error': f'company_name 长度异常 ({len(name)})'}

    cookie = _get_cookie()
    # R5.5: curl_cffi 可用时优先走 TLS 指纹伪装路径
    use_cffi = _curl_cffi_version

    async def _run_pipeline(http_client) -> dict:
        """核心流水线 — 接收 httpx.AsyncClient 或 _CurlSession, 执行搜索 + 抓 detail."""
        pid, err, baidu_html = await _find_pid_via_baidu(http_client, name)
        if not pid:
            return {
                'ok': False,
                'error': err or '未找到 PID',
                'searchedName': name,
                'hint': '该公司可能太小或不在爱企查; 试 web_search "[公司名] 工商信息" 或让用户提供 xiaolanben eid',
            }

        await asyncio.sleep(1.0)  # 限频
        data, err = await _fetch_detail(http_client, pid, cookie=cookie)
        if not data:
            antispider = err and ('百度安全验证' in err or '反爬' in err or '验证' in err)
            if antispider:
                await asyncio.sleep(3.0)
                data, err = await _fetch_detail(http_client, pid, cookie=cookie)

        if data:
            result = _shape_result(data, pid, name)
            # 标记使用的传输层
            result['transport'] = 'curl_cffi' if use_cffi else 'httpx'
            return {'ok': True, 'result': result}

        partial = _extract_partial_from_baidu_snippets(name, baidu_html)
        if partial:
            return {
                'ok': True,
                'result': {
                    'searchedName': name,
                    'pid': pid,
                    'detailUrl': f'{_AIQICHA_BASE}/company_detail_{pid}',
                    'partial': True,
                    'transport': 'curl_cffi' if use_cffi else 'httpx',
                    'note': (
                        '⚠️ 详情页被反爬拦截, 仅从百度搜索 snippets 解析了基础字段. '
                        '完整字段(经营范围/股东/对外投资等)需用 web_search 或人工访问 detailUrl. '
                        '建议: 配置 AIQICHA_COOKIE 环境变量后重试.'
                    ),
                    **partial,
                },
            }

        return {
            'ok': False,
            'error': err or '详情解析失败',
            'searchedName': name,
            'pid': pid,
            'detailUrl': f'{_AIQICHA_BASE}/company_detail_{pid}',
            'hint': (
                '后续路径: (1) web_search "[公司名] 统一社会信用代码 法定代表人"; '
                '(2) 让用户提供 xiaolanben eid 用 xiaolanben_lookup; '
                '(3) 让用户重新登录爱企查导出 cookie 灌到 AIQICHA_COOKIE 环境变量.'
            ),
        }

    # ── 路径 A: curl_cffi (TLS 指纹伪装, 优先) ──
    if use_cffi:
        try:
            async with _CurlSession(impersonate='chrome124', timeout=_TIMEOUT) as client:
                return await _run_pipeline(client)
        except Exception as e:
            print(f'[aiqicha] curl_cffi 异常: {type(e).__name__}: {str(e)[:120]}, 降级到 httpx',
                  file=sys.stderr, flush=True)
            use_cffi = False  # 降级标记

    # ── 路径 B: httpx (默认/降级) ──
    async with httpx.AsyncClient(timeout=_TIMEOUT, follow_redirects=True) as client:
        return await _run_pipeline(client)
