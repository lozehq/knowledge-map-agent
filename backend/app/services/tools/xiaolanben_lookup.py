"""小蓝本企业工商详情查询 — 通过 https://openapi.xiaolanben.com 调用.

设计:
  - 用户在 prod IP 白名单内, accessId/accessToken 走 .env 注入
  - 当前账号只开通 /api/1001 (详情接口), 没开搜索接口 → 必须由调用方提供 eid
  - eid 获取来源: 用户在 https://www.xiaolanben.com/ 浏览器搜公司后从 URL 拿,
    或后续升级账号开通搜索接口后由 LLM 自动两步走 (搜→详情)

字段映射 (1001 entInfo.base → 友好名):
  entname, creditCode, frname, frPersonId, esdate, regcap/acconam,
  dom, regorgName, opscope, industryphyName, entstatusName, entNameEn,
  invCnt, priCnt, ssNum, description ... (30+ 字段)

环境变量:
  XIAOLANBEN_ACCESS_ID
  XIAOLANBEN_ACCESS_TOKEN
"""
import os
import re
import httpx

XIAOLANBEN_BASE = os.environ.get('XIAOLANBEN_API_BASE', 'https://openapi.xiaolanben.com')
_TIMEOUT = 15
# eid 格式: 前缀 'q' + 32 位十六进制 = 33 字符 (e.g. qfef52d62a2c2f1347a52e47a5fc01d97).
# pid (法人/股东) 格式: 'p_' + 32 位十六进制 = 34 字符. 这里只接受 eid (q 前缀).
_EID_PATTERN = re.compile(r'^q[a-f0-9]{32}$', re.IGNORECASE)


SCHEMA = {
    'type': 'function',
    'function': {
        'name': 'xiaolanben_lookup',
        'description': (
            '【可选: 企业工商精准查询 — 仅在用户提供 eid 时调用】通过小蓝本(xiaolanben.com)'
            '开放平台查询中国大陆企业的工商详细信息 + 股权穿透 — 接口分层(每个 section 对应'
            '一个上游 API):\n'
            '  • base (1001): 30+ 基础工商字段,USCC/注资/实缴/法人/成立日/经营范围/行业等\n'
            '  • investments (1061): 对外投资明细(子公司持股比例/USCC/注资/法人/成立日)\n'
            '    — 股权穿透下行链路, 识别母公司控股关系/集团子公司全景\n'
            '  • shareholders (4826): 股东信息(需企业实名认证后才能调用)\n'
            '  • ownership_graph (4719): 企业股权穿透图(需企业实名认证后才能调用)\n\n'
            '【调用前提】用户必须**已经在消息里**提供 33 字符的 eid (q+32hex 格式, '
            '例如 "qfef52d62a2c2f1347a52e47a5fc01d97"). 没 eid 时**绝对不要调用**本工具.\n\n'
            '【没 eid 时的正确行为 — 重要】:\n'
            '  1. **优先用 aiqicha_lookup({company_name})** 拿基础工商 (15+ 字段, 含 USCC/法人/注资/经营范围)\n'
            '  2. 用 web_search/wechat_search 补充新闻/管理团队/资质等\n'
            '  3. 用 enscan_lookup({plugins:"miit,qimai,kuan,aladdin"}) 拿 ICP/App/小程序\n'
            '  4. **基于以上工具搜到的内容直接回答用户**, 不要打断对话\n'
            '  5. 仅当用户**明确需要**股权穿透/对外投资明细等小蓝本独家高价值字段, '
            '且其他工具确实拿不到时, 才在回答末尾**作为附加建议**提示用户:\n'
            '     "如需更深的对外投资 / 股权穿透数据, 可在 https://www.xiaolanben.com/ '
            '搜公司后把 URL 里 eid= 后面那段(q 开头 33 字符)给我, 我再调小蓝本补全."\n'
            '【调用建议】拿到 eid 后默认 sections=["base"]; 做完整背调时 sections=["base","investments"].\n'
            '【账号局限】当前未开"按公司名搜索"接口; shareholders 需企业实名认证 (个人账号 406).'
        ),
        'parameters': {
            'type': 'object',
            'properties': {
                'eid': {
                    'type': 'string',
                    'description': '小蓝本企业 ID (33 字符,以 q 开头如 "qfef52d62a2c2f1347a52e47a5fc01d97")',
                },
                'sections': {
                    'type': 'array',
                    'items': {'type': 'string', 'enum': ['base', 'investments', 'shareholders', 'ownership_graph']},
                    'description': (
                        '需要拉取的数据 section,可选值:base(基础工商)/investments(对外投资)/'
                        'shareholders(股东)/ownership_graph(4719 企业股权穿透图). 不填默认 ["base"]. 做完整背调建议 ["base","investments","ownership_graph"].'
                    ),
                },
                'expectedName': {
                    'type': 'string',
                    'description': '可选,用户期望的公司全名. 本工具会校验 entname 是否匹配,防止 eid 错给.',
                },
                'pageSize': {
                    'type': 'integer',
                    'description': '可选,investments / shareholders 每页条数 (1-50). 默认 10.',
                },
            },
            'required': ['eid'],
        },
    },
}


_VALID_SECTIONS = {'base', 'investments', 'shareholders', 'ownership_graph'}


async def _call_api(client: httpx.AsyncClient, path: str, params: dict, headers: dict) -> tuple[dict, str | None]:
    """调单个小蓝本接口, 统一处理 HTTP / 业务错误. 返回 (body, error_msg or None)."""
    try:
        r = await client.get(f'{XIAOLANBEN_BASE}{path}', params=params, headers=headers)
    except httpx.ConnectError as e:
        return {}, f'无法连接小蓝本 API ({XIAOLANBEN_BASE}): {e}'
    except (httpx.RequestError, httpx.TimeoutException) as e:
        return {}, f'小蓝本请求失败 ({path}): {type(e).__name__}: {str(e)[:200]}'

    if r.status_code == 401:
        return {}, (
            '小蓝本认证失败 (401). 可能原因: '
            '(a) accessId/accessToken 错误; (b) IP 不在白名单中 — 去 openapi.xiaolanben.com 控制台加 IP'
        )
    if r.status_code == 406:
        return {}, (
            f'此接口需要企业实名认证 ({path}). '
            f'请去 openapi.xiaolanben.com 控制台 → 账户 → 完成企业认证。'
            f'原始错误: {r.text[:200]}'
        )
    if r.status_code != 200:
        return {}, f'小蓝本 HTTP {r.status_code} ({path}): {r.text[:200]}'

    try:
        body = r.json()
    except Exception:
        return {}, f'小蓝本返回非 JSON ({path}): {r.text[:200]}'

    if 'code' in body and body.get('code') != 200:
        # 406 是认证类错误 — 提示用户去做企业实名认证
        if body.get('code') == 406:
            return body, (
                f'此接口需要企业实名认证 ({path}). 个人账号无法调用。'
                f'请去 openapi.xiaolanben.com 控制台 → 账户 → 完成企业认证。'
                f'原始错误: {body.get("message")}'
            )
        msg = body.get('message') or '未知错误'
        return body, f'小蓝本业务错误 ({path}): code={body.get("code")} {msg}'

    return body, None


def _format_base(base: dict) -> dict:
    """1001 entInfo.base → 友好字段."""
    def v(k, d=None):
        x = base.get(k)
        return x if x not in (None, '') else d

    return {
        '基础信息': {
            '企业全名': v('entname'),
            '英文名': v('entNameEn'),
            '统一社会信用代码': v('creditCode'),
            '工商注册号': v('regno'),
            '组织机构代码': v('orgCode'),
            '纳税人识别号': v('taxpayerNum'),
            '企业类型': v('enttypeName'),
            '经营状态': v('entstatusName'),
            '成立日期': v('esdate'),
            '核准日期': v('apprdate'),
            '营业期限': f"{v('opfrom') or '?'} 至 {v('opto') or '?'}",
        },
        '资本信息': {
            '注册资本': v('regcapStr') or (str(v('regcap')) if v('regcap') is not None else None),
            '实缴资本': v('acconamStr') or (str(v('acconam')) if v('acconam') is not None else None),
            '资本币种': v('regCapCurName'),
            '实缴差额提示': (
                None if v('regcap') in (None, v('acconam'))
                else f"注册 {v('regcapStr')} vs 实缴 {v('acconamStr')} (差额可能影响背调评估)"
            ),
        },
        '法人与人员': {
            '法定代表人': v('frname'),
            '法人 pid': v('frPersonId'),
            '主要人员数': v('priCnt'),
            '社保参保人数': v('ssNum'),
            '员工总数': v('staffNum'),
            '对外投资数': v('invCnt'),
        },
        '地址与机关': {
            '注册地址': v('dom'),
            '注册地址经纬度': f"{v('domLat')}, {v('domLng')}" if v('domLat') else None,
            '办公地址': v('addr'),
            '办公地址经纬度': f"{v('addrLat')}, {v('addrLng')}" if v('addrLat') else None,
            '登记机关': v('regorgName'),
            '所在省市区': f"{v('regorgProvince') or ''}{v('regorgCity') or ''}{v('regorgCounty') or ''}",
        },
        '业务范围': {
            '行业大类': v('industryphyName'),
            '行业一级': v('industryphy1Name'),
            '行业二级': v('industryphy2Name'),
            '经营范围': v('opscope'),
        },
        '业务描述': v('description'),
        '品牌简称': v('shortName'),
    }


def _format_investments(body: dict) -> dict:
    """1061 对外投资 → 友好字段. 每条被投企业含持股 / 注资 / 法人 等."""
    pager = (body.get('entInfo') or {}).get('pagerInvestments') or {}
    items = pager.get('data') or []
    formatted = []
    for it in items:
        ratio = it.get('fundedRatioNum')
        formatted.append({
            '被投企业全名': it.get('name'),
            '被投企业 eid': it.get('xid'),
            '统一社会信用代码': it.get('creditCode'),
            '品牌名': it.get('brand'),
            '持股比例': f"{round(ratio * 100, 2)}%" if ratio is not None else None,
            '认缴出资额': it.get('subConam'),
            '注册资本': it.get('regcapStr') or (str(it.get('regcap')) if it.get('regcap') is not None else None),
            '资金实力': it.get('capStrength'),
            '法人': it.get('frname'),
            '法人 pid': it.get('frpid'),
            '成立日期': it.get('esdate'),
            '经营状态': it.get('entstatusName'),
            '社保人数': it.get('ssNum'),
            '其再投资数': it.get('investNum'),
            'logo': it.get('logo'),
        })
    return {
        '对外投资 (股权穿透下行)': {
            '总记录数': pager.get('total') if 'total' in pager else len(formatted),
            '当前页条数': len(formatted),
            '投资清单': formatted,
        }
    }


def _format_shareholders(body: dict) -> dict:
    """4826 股东信息 → 友好字段. 个人账号会返回 406 拿不到."""
    pager = (body.get('entInfo') or {}).get('pagerShareholders') or (body.get('entInfo') or {}).get('shareholders') or {}
    items = pager.get('data') if isinstance(pager, dict) else (pager if isinstance(pager, list) else [])
    formatted = []
    for it in (items or []):
        ratio = it.get('fundedRatioNum') or it.get('subConamRatio')
        formatted.append({
            '股东名称': it.get('name'),
            '股东 ID (pid 或 eid)': it.get('xid') or it.get('id'),
            '股东类型': it.get('type'),  # 自然人 / 法人
            '持股比例': f"{round(ratio * 100, 2)}%" if ratio is not None else None,
            '认缴出资额': it.get('subConam'),
            '实缴出资额': it.get('actConam'),
            '入股日期': it.get('regCapDate') or it.get('subDate'),
            '统一社会信用代码': it.get('creditCode'),
        })
    return {
        '股东信息 (股权穿透上行)': {
            '当前页条数': len(formatted),
            '股东清单': formatted,
        }
    }


def _format_ownership_graph(body: dict) -> dict:
    return {
        '企业股权穿透图': {
            '接口ID': '4719',
            '包含对外投资': True,
            '包含股东': True,
            '原始数据': body,
        }
    }


async def execute(eid: str = '', sections=None, expectedName: str = '', pageSize: int = 10, **_kwargs) -> dict:
    """主入口 — 给 LLM 调用. 根据 sections 调多个小蓝本接口拼装结果."""
    eid = (eid or '').strip()
    if not eid:
        return {'ok': False, 'error': '参数 eid 不能为空 (33 字符 q+32hex 企业 ID)'}
    if not _EID_PATTERN.match(eid):
        return {
            'ok': False,
            'error': f'eid 格式错误 (期待 33 字符 q+32hex, 实际 {len(eid)} 字符: {eid[:40]}...)',
        }

    # 解析 sections
    if sections is None or sections == '':
        sections = ['base']
    if isinstance(sections, str):
        sections = [s.strip() for s in sections.split(',') if s.strip()]
    if not isinstance(sections, list):
        return {'ok': False, 'error': f'sections 必须是数组或逗号分隔字符串, 实际: {type(sections).__name__}'}
    sections = [s for s in sections if s in _VALID_SECTIONS]
    if not sections:
        sections = ['base']
    # 强制 base 总是在最前 — 名称校验需要 base 数据
    if 'base' not in sections:
        sections = ['base'] + sections

    try:
        page_size = int(pageSize) if pageSize else 10
    except Exception:
        page_size = 10
    page_size = max(1, min(50, page_size))

    access_id = os.environ.get('XIAOLANBEN_ACCESS_ID', '').strip()
    access_token = os.environ.get('XIAOLANBEN_ACCESS_TOKEN', '').strip()
    if not access_id or not access_token:
        return {
            'ok': False,
            'error': '小蓝本鉴权未配置 (backend/.env 缺 XIAOLANBEN_ACCESS_ID + XIAOLANBEN_ACCESS_TOKEN)',
        }

    headers = {'accessId': access_id, 'accessToken': access_token}
    result = {'eid': eid}
    section_errors = {}

    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        # base 必调
        body, err = await _call_api(client, '/api/1001', {'eid': eid}, headers)
        if err:
            return {'ok': False, 'error': err}
        base = (body.get('entInfo') or {}).get('base') or {}
        if not base:
            return {'ok': False, 'error': f'小蓝本 1001 返回空 base — eid 可能无效。原始: {str(body)[:300]}'}

        # 期望名称校验
        entname = base.get('entname') or ''
        name_warning = None
        if expectedName:
            expected = expectedName.strip()
            if expected and expected not in entname and entname not in expected:
                name_warning = (
                    f'⚠️ 名称不匹配警告: 用户期望 "{expected}", 实际 entname "{entname}". '
                    f'eid 可能复制错了, 请用户核对。'
                )

        result.update(_format_base(base))

        # investments
        if 'investments' in sections:
            body, err = await _call_api(
                client, '/api/1061',
                {'eid': eid, 'pageIndex': 1, 'pageSize': page_size}, headers,
            )
            if err:
                section_errors['investments'] = err
            else:
                result.update(_format_investments(body))

        # shareholders (个人账号会 406)
        if 'shareholders' in sections:
            body, err = await _call_api(
                client, '/api/4826',
                {'eid': eid, 'pageIndex': 1, 'pageSize': page_size}, headers,
            )
            if err:
                section_errors['shareholders'] = err
            else:
                result.update(_format_shareholders(body))

        if 'ownership_graph' in sections:
            body, err = await _call_api(
                client, '/api/4719',
                {'eid': eid, 'investment': 'true', 'shareholder': 'true'}, headers,
            )
            if err:
                section_errors['ownership_graph'] = err
            else:
                result.update(_format_ownership_graph(body))

    out = {'ok': True, 'result': result, 'sourceSections': sections}
    if name_warning:
        out['warning'] = name_warning
    if section_errors:
        out['sectionErrors'] = section_errors
    return out
