"""新视界 Knowledge Map — MCP Server.

Exposes 12 context-free backend tools by default, plus 2 user-context tools
when `KM_MCP_REQUIRE_AUTH=1`, as a Model Context Protocol server. External MCP
clients (Claude Desktop / Cursor / custom agents / our own mcp_bridge.py) can
call our enterprise-investigation toolkit.

This is the inverse of `app/services/mcp_bridge.py` (which consumes external
MCP servers). They don't conflict — bridge is a CLIENT, this is a SERVER.

──────────────────────────────────────────────────────────────────────────────
Run
──────────────────────────────────────────────────────────────────────────────
    cd backend
    python mcp_server.py                  # default 127.0.0.1:8092
    KM_MCP_HOST=0.0.0.0 KM_MCP_PORT=9000 python mcp_server.py   # custom

──────────────────────────────────────────────────────────────────────────────
Tool selection
──────────────────────────────────────────────────────────────────────────────
12 ctx-free tools are always registered. With `KM_MCP_REQUIRE_AUTH=1`, the
server also registers `kb_query` and `load_reference`. Categories:
    search/fetch   — web_search, fetch_url, wechat_search, wechat_fetch
    enterprise     — aiqicha_lookup, enscan_lookup, xiaolanben_lookup, qcc_lookup
    utility        — get_current_time, calculate, list_skills, generate_pptx
    auth-gated     — kb_query, load_reference

──────────────────────────────────────────────────────────────────────────────
Auth
──────────────────────────────────────────────────────────────────────────────
Default bind is 127.0.0.1 and KM_MCP_REQUIRE_AUTH=0 — local trust model.
To expose publicly, set KM_MCP_REQUIRE_AUTH=1, share the FastAPI JWT_SECRET,
and only then set KM_MCP_HOST=0.0.0.0.
"""
from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated, Any, Optional

from dotenv import load_dotenv

# CRITICAL: load .env BEFORE any backend imports — config.py reads env vars at
# module load time (API_SOURCES, JWT_SECRET, etc.). Importing app.services.tools
# without this would fail at backend startup-style validation.
load_dotenv(Path(__file__).parent / '.env')

from fastmcp import FastMCP
from pydantic import Field

# Bring in the registry so all tool routing (cache + error sanitize + ctx
# injection) is reused. This means a tool fix in registry.py auto-propagates
# to MCP clients without re-deploying this server.
from app.services.tools import registry


# ─── Auth (V2: optional JWT bearer) ────────────────────────────────────────
# V1 was localhost-only-trust. V2 adds JWT bearer auth gated by env var.
# Why env-gated: dev convenience. Local probes via _probe_mcp_server.py shouldn't
# need a token; production deployment behind nginx should.
#
# When auth is on:
#   - JWT signed with backend's existing JWT_SECRET (HS256) is required
#   - sub claim → user_id, used by the 2 ctx-bound tools (kb_query, load_reference)
#   - Same tokens issued by /api/auth/login work — operators don't need a 2nd
#     credential system to manage
#   - kb_query + load_reference are conditionally registered (only when auth=on)
#     because they need user_id from claims to mean anything.
_REQUIRE_AUTH = os.environ.get('KM_MCP_REQUIRE_AUTH', '0').strip() in ('1', 'true', 'yes', 'on')
_JWT_SECRET = os.environ.get('JWT_SECRET') or ''

_auth_provider = None
if _REQUIRE_AUTH:
    if not _JWT_SECRET or len(_JWT_SECRET) < 32:
        raise RuntimeError(
            'KM_MCP_REQUIRE_AUTH=1 但 JWT_SECRET 未设或过短 (<32 字符). '
            '请在 backend/.env 设强随机 JWT_SECRET (跟 FastAPI 后端共享同一个).'
        )
    from fastmcp.server.auth.providers.jwt import JWTVerifier
    # public_key 是误名 — JWTVerifier 实际接受 HMAC 对称密钥. 算法显式 HS256
    # 跟 backend/app/services/auth_service.py 的 jwt.encode() 对齐.
    _auth_provider = JWTVerifier(
        public_key=_JWT_SECRET,
        algorithm='HS256',
        # issuer/audience 都没设 — 因为现有 backend/app/services/auth_service.py
        # 签 token 时没塞 iss/aud claim. 加上反而让现有 token 全部 401. 如果
        # 未来想分离 MCP token 跟 web token, 在 auth_service 同时加 iss=mcp 即可.
    )


# ─── Helper: read JWT claims from current request context ──────────────────
# Used by the 2 ctx-bound tools (kb_query, load_reference) to derive user_id.
# Only meaningful when _REQUIRE_AUTH=True; otherwise returns None.
def _current_user_id() -> Optional[int]:
    if not _REQUIRE_AUTH:
        return None
    try:
        from fastmcp.server.context import request_ctx
        import jwt as _jwt
        ctx = request_ctx.get()
        req = getattr(ctx, 'request', None)
        if not req or not hasattr(req, 'headers'):
            return None
        auth_header = req.headers.get('authorization', '') or req.headers.get('Authorization', '')
        if not auth_header.startswith('Bearer '):
            return None
        token = auth_header[7:].strip()
        # 已被 JWTVerifier 验过签, 这里只解 payload — 不重复验签 (避免 secret 泄露
        # 到日志). verify_signature=False 是 fastmcp 文档推荐做法.
        claims = _jwt.decode(token, options={'verify_signature': False})
        sub = claims.get('sub')
        return int(sub) if sub is not None else None
    except Exception:
        return None


# ─── Server instance ───────────────────────────────────────────────────────
_TOOL_COUNT_HINT = '14' if _REQUIRE_AUTH else '12'
mcp = FastMCP(
    name='新视界 Knowledge Map MCP',
    instructions=(
        'A toolkit for Chinese enterprise investigation + general web research, '
        'productized from the 新视界 Knowledge Map backend (see also '
        f'/admin/sources for source-tester UI). {_TOOL_COUNT_HINT} tools across '
        f'{"4" if _REQUIRE_AUTH else "3"} categories: '
        '4 search/fetch (web_search / fetch_url / wechat_search / wechat_fetch), '
        '4 Chinese-enterprise lookups (aiqicha_lookup / enscan_lookup / '
        'xiaolanben_lookup / qcc_lookup), 4 utility (get_current_time / '
        'calculate / list_skills / generate_pptx)'
        + (', and 2 user-context (kb_query / load_reference) — require auth.'
           if _REQUIRE_AUTH else '.')
    ),
    auth=_auth_provider,
)


# ─── Helper: route any tool through registry.execute_tool ──────────────────
# Why this layer (instead of calling tool.execute() directly):
#   - Inherits the LRU cache (5-min TTL on web_search/fetch_url/aiqicha/etc.)
#   - Inherits error sanitization (no internal hostname/key leaks to MCP client)
#   - One bugfix in registry propagates to chat + worker + MCP simultaneously
async def _call(name: str, **kwargs: Any) -> Any:
    """Run a registered tool, surface registry errors as exceptions."""
    payload = await registry.execute_tool(name, kwargs)
    if not payload.get('ok'):
        # Raise so MCP client sees `isError=True` instead of a fake-success
        # empty response. FastMCP serializes the message into ToolError text.
        raise RuntimeError(payload.get('error') or 'tool execution failed')
    return payload.get('result')


# ════════════════════════════════════════════════════════════════════════════
# 1) Search & fetch (4 tools)
# ════════════════════════════════════════════════════════════════════════════

@mcp.tool(
    name='web_search',
    tags={'search'},
    annotations={'readOnlyHint': True, 'openWorldHint': True},
)
async def web_search(
    query: Annotated[str, Field(
        description='搜索关键词, 尽量具体。例如: "北京市2024人工智能产业政策"',
    )],
    max_results: Annotated[int, Field(
        description='返回结果数量, 默认 8, 上限 15.',
        ge=1, le=15,
    )] = 8,
    prefer: Annotated[Optional[str], Field(
        description=(
            '优先使用的引擎; 不填走自动 fallback. 可选: tavily / serper / valyu / '
            'tinyfish / bing / baidu / sogou / so360 / duckduckgo / searxng / yandex.'
        ),
    )] = None,
) -> Any:
    """通用互联网搜索 — 自动 fallback Bing/百度/搜狗/360/DuckDuckGo/SearxNG/Yandex/
    Tavily/Valyu/Serper/TinyFish. 返回结果数组 (title / url / snippet / source / source_type /
    confidence)."""
    args: dict[str, Any] = {'query': query, 'max_results': max_results}
    if prefer:
        args['prefer'] = prefer
    return await _call('web_search', **args)


@mcp.tool(
    name='fetch_url',
    tags={'fetch'},
    annotations={'readOnlyHint': True, 'openWorldHint': True},
)
async def fetch_url(
    url: Annotated[str, Field(
        description='完整 URL, 必须以 http:// 或 https:// 开头.',
    )],
    max_chars: Annotated[int, Field(
        description='返回最多字符数, 默认 8000.',
        ge=200, le=200_000,
    )] = 8000,
    use_browser: Annotated[bool, Field(
        description=(
            '是否直接用浏览器渲染 (适用 SPA / JS 动态加载页面). 默认 false — 先试 '
            'HTTP 抓取, 失败时自动 fallback 到 patchright 浏览器.'
        ),
    )] = False,
) -> Any:
    """通用网页抓取 — 4 层 fallback (HTTP → SSL-tolerant → patchright → 搜索引擎),
    DoH 解析绕开 DNS 污染, SSRF 防护内网地址. 返回 {url, title, char_count, content,
    source_type, confidence}."""
    return await _call(
        'fetch_url', url=url, max_chars=max_chars, use_browser=use_browser,
    )


@mcp.tool(
    name='wechat_search',
    tags={'search', 'wechat'},
    annotations={'readOnlyHint': True, 'openWorldHint': True},
)
async def wechat_search(
    query: Annotated[str, Field(description='搜索关键词')],
    search_type: Annotated[str, Field(
        description='article=搜文章 (默认), account=搜公众号',
    )] = 'article',
    max_results: Annotated[int, Field(
        description='最多返回条数, 默认 8, 上限 15',
        ge=1, le=15,
    )] = 8,
    resolve_real_url: Annotated[bool, Field(
        description='是否解析每条的 mp.weixin.qq.com 真实 URL, 默认 true',
    )] = True,
) -> Any:
    """中国大陆微信公众号文章搜索 (基于搜狗微信). 返回 results 列表, 每条已预解析
    real_url (mp.weixin.qq.com 真实地址). 反爬触发时返 antispider=true."""
    return await _call(
        'wechat_search',
        query=query, search_type=search_type,
        max_results=max_results, resolve_real_url=resolve_real_url,
    )


@mcp.tool(
    name='wechat_fetch',
    tags={'fetch', 'wechat'},
    annotations={'readOnlyHint': True, 'openWorldHint': True},
)
async def wechat_fetch(
    url: Annotated[str, Field(
        description='搜狗 /link?url=... 或 mp.weixin.qq.com/s?... 的 URL',
    )],
    max_chars: Annotated[int, Field(
        description='最多返回字符数, 默认 10000',
        ge=200, le=200_000,
    )] = 10000,
) -> Any:
    """微信公众号专用抓取 (备用/兜底). 用于 wechat_search 拿到 URL 后取正文 —
    处理搜狗 /link 跳转 + 微信反爬对抗."""
    return await _call('wechat_fetch', url=url, max_chars=max_chars)


# ════════════════════════════════════════════════════════════════════════════
# 2) Chinese-enterprise lookups (4 tools)
# ════════════════════════════════════════════════════════════════════════════

@mcp.tool(
    name='aiqicha_lookup',
    tags={'enterprise'},
    annotations={'readOnlyHint': True, 'openWorldHint': True},
)
async def aiqicha_lookup(
    company_name: Annotated[str, Field(
        description='企业全称(完整名称效果最好, 如 "Knowledge Map Open Source")',
    )],
) -> Any:
    """企业工商基础信息查询 (爱企查). 返回 15+ 字段: 企业名 / 统一社会信用代码 /
    法定代表人 / 注册资本 / 注册地址 / 经营范围 / 成立日期 / 股东 / 高管 / 分支
    机构 等. 第一优先工具 — 比 qcc_lookup 更快, 比 xiaolanben 不需要 eid."""
    return await _call('aiqicha_lookup', company_name=company_name)


@mcp.tool(
    name='enscan_lookup',
    tags={'enterprise'},
    annotations={'readOnlyHint': True, 'openWorldHint': True},
)
async def enscan_lookup(
    name: Annotated[str, Field(
        description='企业全称. 推荐先用 aiqicha_lookup 拿到规范名再传',
    )],
    plugins: Annotated[str, Field(
        description=(
            '逗号分隔的 plugin. 不传默认 "miit,qimai,kuan,aladdin". 可选: '
            'miit (备案) / qimai (qimai 大数据) / kuan (酷传) / aladdin (微信) / '
            'tyc / aqc (天眼查 / 爱企查股权穿透).'
        ),
    )] = '',
    invest: Annotated[Optional[int], Field(
        description='可选, 股权穿透层级 (默认 100=不限). 仅 tyc/aqc plugin 用得上.',
        ge=1, le=100,
    )] = None,
) -> Any:
    """企业 App / 小程序 / ICP / 微信公众号查询 (ENScan_GO). 与 aiqicha 互补:
    aiqicha 强在工商基础, ENScan 强在数字资产 (App / 公众号 / 备案 / 子公司穿透)."""
    args: dict[str, Any] = {'name': name}
    if plugins:
        args['plugins'] = plugins
    if invest is not None:
        args['invest'] = invest
    return await _call('enscan_lookup', **args)


@mcp.tool(
    name='xiaolanben_lookup',
    tags={'enterprise'},
    annotations={'readOnlyHint': True, 'openWorldHint': True},
)
async def xiaolanben_lookup(
    eid: Annotated[str, Field(
        description=(
            '小蓝本企业 ID (33 字符, 以 q 开头, 如 '
            '"qfef52d62a2c2f1347a52e47a5fc01d97"). 用户从 xiaolanben.com 浏览器 URL 拿.'
        ),
    )],
    sections: Annotated[Optional[list[str]], Field(
        description=(
            '需要拉取的 section. 可选: base (基础工商) / investments (对外投资) / '
            'shareholders (股东) / ownership_graph (4719 企业股权穿透图). '
            '不传默认全部.'
        ),
    )] = None,
    expectedName: Annotated[Optional[str], Field(
        description='可选, 用户期望的公司全名. 校验 entname 是否匹配, 防止 eid 错给.',
    )] = None,
    pageSize: Annotated[Optional[int], Field(
        description='可选, investments / shareholders 每页条数 (1-50). 默认 10.',
        ge=1, le=50,
    )] = None,
) -> Any:
    """企业工商精准查询 (小蓝本). 当用户能提供 eid 时是最稳/最准源 — 绕过爱企查/
    天眼查 IDC IP 反爬. 仅 1001 详情接口可用, 缺搜索接口."""
    args: dict[str, Any] = {'eid': eid}
    if sections:
        args['sections'] = sections
    if expectedName:
        args['expectedName'] = expectedName
    if pageSize is not None:
        args['pageSize'] = pageSize
    return await _call('xiaolanben_lookup', **args)


@mcp.tool(
    name='qcc_lookup',
    tags={'enterprise'},
    annotations={'readOnlyHint': True, 'openWorldHint': True},
)
async def qcc_lookup(
    company_name: Annotated[str, Field(
        description='企业全称(完整名称效果最好, 如 "Knowledge Map Open Source")',
    )],
) -> Any:
    """企业股权关系专精 (企查查). 与 aiqicha 互补: aiqicha 强在工商基础, qcc 强
    在股权关系 + 法定代表人对外投资 + 实控人穿透. 需配 QCC_COOKIE."""
    return await _call('qcc_lookup', company_name=company_name)


# ════════════════════════════════════════════════════════════════════════════
# 3) Utility (4 tools)
# ════════════════════════════════════════════════════════════════════════════

@mcp.tool(
    name='get_current_time',
    tags={'utility'},
    annotations={'readOnlyHint': True, 'openWorldHint': False, 'idempotentHint': True},
)
async def get_current_time(
    timezone: Annotated[str, Field(
        description='时区, 默认 Asia/Shanghai (UTC+8). 可选 UTC / Asia/Tokyo 等',
    )] = 'Asia/Shanghai',
) -> Any:
    """获取当前真实日期与时间. 用于"最近/今天/本月"等时效相关问题前先锚定时间."""
    return await _call('get_current_time', timezone=timezone)


@mcp.tool(
    name='calculate',
    tags={'utility'},
    annotations={'readOnlyHint': True, 'openWorldHint': False, 'idempotentHint': True},
)
async def calculate(
    expression: Annotated[str, Field(
        description='标准数学表达式, 使用 Python 语法. 例: "(1200 * 0.15) ** 2"',
    )],
) -> Any:
    """精确数学计算 — 加减乘除 / 幂 / 取模 / 三角函数 / 对数 / 平方根. 禁止 eval
    任意代码; 仅 ast 白名单运算符."""
    return await _call('calculate', expression=expression)


@mcp.tool(
    name='list_skills',
    tags={'utility'},
    annotations={'readOnlyHint': True, 'openWorldHint': False},
)
async def list_skills() -> Any:
    """列出本系统已安装的所有业务技能 + 各自适用场景. 当用户问"你能做什么"或
    需要判断当前任务匹配哪个 skill 时调用."""
    return await _call('list_skills')


@mcp.tool(
    name='generate_pptx',
    tags={'utility', 'output'},
    annotations={'readOnlyHint': False, 'openWorldHint': False},
)
async def generate_pptx(
    design: Annotated[dict[str, Any], Field(
        description=(
            '完整 JSON 设计对象. 结构: {deck: {scene, style, title}, pages: [...]}. '
            '通常由 ppt-course-designer 技能产出.'
        ),
    )],
    filename: Annotated[Optional[str], Field(
        description='建议文件名(不含 .pptx 后缀). 例: "2026杭州AI政策解读".',
    )] = None,
) -> Any:
    """把 ppt-course-designer 产出的 JSON 一键渲染为可下载 .pptx. 仅在 PPT 设计
    场景使用, 返回 {token, download_url} 让用户下载."""
    args: dict[str, Any] = {'design': design}
    if filename:
        args['filename'] = filename
    return await _call('generate_pptx', **args)


# ════════════════════════════════════════════════════════════════════════════
# 4) User-context tools — only registered when KM_MCP_REQUIRE_AUTH=1
# ════════════════════════════════════════════════════════════════════════════
# These need user_id (from JWT claims) and skill_id (from explicit MCP param).
# They're conditionally registered because they're meaningless without a user
# context to scope the data. Pre-V2 (auth=off) the server exposed only 12 tools.

if _REQUIRE_AUTH:
    @mcp.tool(
        name='kb_query',
        tags={'kb', 'auth-required'},
        annotations={'readOnlyHint': True, 'openWorldHint': False},
    )
    async def kb_query(
        query: Annotated[str, Field(
            description='搜索关键词或自然语言问题',
        )],
        kb_ids: Annotated[Optional[list[int]], Field(
            description=(
                '要检索的知识库 ID 列表 (可选). 不传则查当前用户的全部知识库. '
                '通过 GET /api/kb/list 获取用户的可用 kb_ids.'
            ),
        )] = None,
        top_k: Annotated[int, Field(
            description='返回最多匹配条数 (1-20), 默认 5',
            ge=1, le=20,
        )] = 5,
        min_score: Annotated[Optional[float], Field(
            description='相似度阈值 (0~1). 不传走默认值, 上游 KM_RAG_MIN_SCORE.',
            ge=0.0, le=1.0,
        )] = None,
    ) -> Any:
        """语义检索用户私有知识库 (RAG). user_id 自动从当前 JWT bearer 的 sub claim
        派生; 同一 token 仅能访问该用户的 KB. 返回 chunks 数组 (text / source / score).

        要求: KM_MCP_REQUIRE_AUTH=1 + 有效 JWT bearer."""
        user_id = _current_user_id()
        if user_id is None:
            raise RuntimeError(
                'kb_query 需要已认证的 user 上下文. 检查 Authorization: Bearer <jwt> '
                '是否携带且 sub claim 存在.'
            )

        # Bug audit (2026-05-02): docstring promises "default = all user's KBs"
        # but the raw kb_query.execute requires explicit kb_ids — passing none
        # returns "没有可用的知识库ID" which contradicts the promise. The chat
        # path doesn't hit this because it always injects _active_kb_ids from
        # the session. Over MCP there is no session, so the wrapper must
        # materialize the default by querying the user's KB list directly.
        from sqlalchemy import select as _select
        from app.database import async_session as _async_session
        from app.models.kb import KnowledgeBase as _KB
        if not kb_ids:
            async with _async_session() as _db:
                _rows = await _db.execute(
                    _select(_KB.id).where(
                        _KB.user_id == user_id,
                        _KB.is_active == True,  # noqa: E712 (SQLAlchemy needs ==)
                    )
                )
                kb_ids = [int(x) for x in _rows.scalars().all()]
            if not kb_ids:
                # Honest empty answer rather than misleading "select a KB" error.
                # Over MCP there's no UI to "select" — guide the operator to
                # create one via the REST API instead.
                return {
                    'query': query,
                    'matches': [],
                    'kb_ids': [],
                    'message': (
                        '当前用户尚未创建任何知识库. 通过 POST /api/kb '
                        '{"name": "...", "description": "..."} 创建后再调用 kb_query.'
                    ),
                }

        # registry.execute_tool 的 ctx 参数会把 _user_id / _active_kb_ids 注入到
        # tool.execute 的 kwargs (registry 第 113 行的特殊处理).
        # 我们 bypass 那条路径, 直接构造完整 args 调内部 fn — 因为 MCP 客户端不
        # 知道 _ 前缀字段, 而我们在 server 端有完整上下文.
        args: dict[str, Any] = {'query': query, 'top_k': top_k, '_user_id': user_id}
        args['kb_ids'] = kb_ids
        args['_active_kb_ids'] = kb_ids
        if min_score is not None:
            args['min_score'] = min_score
        # 直接走 registry.execute_tool — kb_query 是 cache-friendly 的
        payload = await registry.execute_tool('kb_query', args)
        if not payload.get('ok'):
            raise RuntimeError(payload.get('error') or 'kb_query failed')
        return payload.get('result')

    @mcp.tool(
        name='load_reference',
        tags={'skill', 'auth-required'},
        annotations={'readOnlyHint': True, 'openWorldHint': False},
    )
    async def load_reference(
        name: Annotated[str, Field(
            description='参考文件名 (含 .md 后缀), 例如 "decomposition-methodology.md"',
        )],
        skill_id: Annotated[str, Field(
            description=(
                '当前 skill 的 ID, 例如 "ppt-course-designer". 通过 list_skills 拿到. '
                '不像 chat 路径自动注入 — MCP 客户端必须显式传.'
            ),
        )],
    ) -> Any:
        """加载指定 skill 的 references/*.md 文件 (深度方法论 / 完整示例 / 质检规则).
        与 list_skills 配合使用: 先 list_skills 拿 skill_id 列表, 再按需 load_reference.

        要求: KM_MCP_REQUIRE_AUTH=1 + 有效 JWT bearer."""
        user_id = _current_user_id()
        if user_id is None:
            raise RuntimeError(
                'load_reference 需要已认证的 user 上下文 (用于 audit log). '
                '检查 Authorization: Bearer <jwt>.'
            )
        # skill_id 直接传入 _skill_id 参数; load_reference 内部据此查 skill 路径
        args = {'name': name, '_skill_id': skill_id}
        payload = await registry.execute_tool('load_reference', args)
        if not payload.get('ok'):
            raise RuntimeError(payload.get('error') or 'load_reference failed')
        return payload.get('result')


# ─── Entry point ───────────────────────────────────────────────────────────
def main() -> None:
    host = os.environ.get('KM_MCP_HOST', '127.0.0.1')
    port = int(os.environ.get('KM_MCP_PORT', '8092'))
    auth_state = 'JWT bearer required' if _REQUIRE_AUTH else 'OPEN (localhost-trust)'
    print(f'[mcp-server] auth: {auth_state}', flush=True)
    # Streamable HTTP transport — modern MCP spec, supersedes the older SSE
    # transport. Compatible with mcp_bridge.py's streamablehttp_client + with
    # Cursor / VS Code / any MCP-2025-spec-aware client.
    print(f'[mcp-server] starting on http://{host}:{port}/mcp', flush=True)
    print(f'[mcp-server] {len(mcp._tool_manager._tools)} tools registered: '
          f'{sorted(mcp._tool_manager._tools.keys())}', flush=True)
    mcp.run(transport='http', host=host, port=port)


if __name__ == '__main__':
    main()
