"""MCP (Model Context Protocol) bridge layer.

Connects to MCP servers over Streamable HTTP, discovers their tools, and
exposes them through the same function-calling schema our chat loop uses.

Design decisions:
- Connection is NOT persistent: we open a fresh session per tool call. Simpler
  than managing a long-lived session (no stale session-id, no reconnect logic).
  Cost: ~100-200ms extra per MCP call. Acceptable for policy research queries.
- Tool names are prefixed with `mcp_` to avoid collisions with local tools
  (we already have `wechat_search` / `wechat_fetch`; MCP's `weixin_search`
  becomes `mcp_weixin_search` etc.).
- Schema discovery is cached at startup (5 min TTL). If MCP server restarts
  and changes tools, call `refresh_mcp_tools()` to re-fetch.
- If MCP server is unreachable, `list_tools()` returns [] gracefully — chat
  continues with only local tools.

Based on MCP Python SDK 1.27.0+ and Streamable HTTP transport.
Docs: https://github.com/modelcontextprotocol/python-sdk
"""
from __future__ import annotations

import asyncio
import json
import os
import time
from typing import Any

try:
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    _MCP_AVAILABLE = True
except ImportError:
    _MCP_AVAILABLE = False


# Configured MCP servers. Add more entries here to plug in additional MCPs.
# Each entry: (endpoint_url, tool_name_prefix, display_label)
MCP_SERVERS: list[dict] = [
    {
        'url': os.getenv('MCP_WEIXIN_URL', 'http://127.0.0.1:8809/mcp'),
        'prefix': 'mcp_',
        'label': '微信 MCP (搜狗反爬/多页抓取)',
        'enabled': os.getenv('MCP_WEIXIN_ENABLED', '1') == '1',
    },
    {
        'url': os.getenv('MCP_ENSCAN_URL', 'http://127.0.0.1:8810/mcp'),
        'prefix': 'enscan_',
        'label': 'ENScan 企业信息 (天眼查/快查/风鸟)',
        'enabled': os.getenv('MCP_ENSCAN_ENABLED', '0') == '1',
    },
    # 2026-05-02 (R4): 自家 MCP server 自身 (backend/mcp_server.py exposes 12 tools).
    # 默认 disabled — 因为同名工具 (web_search / fetch_url / aiqicha_lookup 等) 已经
    # 在本地 registry._TOOLS 注册, 二次接入会引起注册冲突 (registry 直接调本地, 不再
    # 经 MCP 一圈, 避免无意义的 RTT). 留这条配置只是为了方便 dogfooding 测试 —
    # 如果调试想强制走 MCP 通道, 设 KM_OWN_MCP_ENABLED=1 + 重命名 prefix 避开冲突.
    {
        'url': os.getenv('KM_OWN_MCP_URL', 'http://127.0.0.1:8092/mcp'),
        'prefix': 'km_',
        'label': '新视界 自家 MCP (12 工具回环, 仅 dogfooding)',
        'enabled': os.getenv('KM_OWN_MCP_ENABLED', '0') == '1',
    },
]

_CACHE_TTL = 300  # seconds
_tool_cache: dict[str, Any] = {'ts': 0, 'schemas': [], 'name_to_server': {}}


def _log(msg: str) -> None:
    print(f'[mcp] {msg}', flush=True)


def _sanitize_mcp_error(cls: str, raw: str = '') -> str:
    hint_map = {
        'TimeoutError': 'MCP 工具调用超时,可稍后重试或换用本地工具',
        'ConnectError': 'MCP 网络连接失败,可稍后重试或换用本地工具',
        'ConnectTimeout': 'MCP 网络连接超时,可稍后重试或换用本地工具',
        'ReadTimeout': 'MCP 上游响应过慢,可稍后重试',
        'HTTPStatusError': 'MCP 上游返回异常状态,可换参数或稍后重试',
        'JSONDecodeError': 'MCP 上游返回格式异常,可换工具',
        'KeyError': 'MCP 返回数据缺字段,可换参数或跳过此步',
        'ValueError': 'MCP 参数或返回值不合法,请调整后重试',
    }
    return f'{cls}: {hint_map.get(cls, "MCP 内部错误,可重试或跳过")}'


async def _discover_server(server: dict) -> tuple[list[dict], dict[str, str]]:
    """Connect to one MCP server and return (openai_schemas, name→url map).

    MCP tool → OpenAI function-calling schema conversion:
        MCP Tool { name, description, inputSchema (JSON Schema) }
        →
        { type: 'function', function: { name, description, parameters } }
    """
    schemas: list[dict] = []
    name_to_url: dict[str, str] = {}
    url = server['url']
    prefix = server.get('prefix', '')
    label = server.get('label', url)

    try:
        async with asyncio.timeout(8):
            async with streamablehttp_client(url) as (read, write, _sess):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    resp = await session.list_tools()
                    for tool in resp.tools:
                        local_name = f'{prefix}{tool.name}'
                        desc = (tool.description or '').strip()
                        # Prepend the MCP label so the model knows where this came from
                        full_desc = f'[来自 {label}] {desc}'
                        schemas.append({
                            'type': 'function',
                            'function': {
                                'name': local_name,
                                'description': full_desc[:1024],
                                'parameters': tool.inputSchema or {
                                    'type': 'object', 'properties': {}, 'required': []
                                },
                            },
                        })
                        name_to_url[local_name] = url
                    _log(f'discovered {len(resp.tools)} tools from {label} — {[t.name for t in resp.tools]}')
    except asyncio.TimeoutError:
        _log(f'WARN: MCP server {url} list_tools timed out after 8s — skipping')
    except Exception as e:
        _log(f'WARN: MCP server {url} unreachable ({type(e).__name__}: {e}) — skipping')

    return schemas, name_to_url


async def refresh_mcp_tools() -> None:
    """Re-discover tools from all enabled MCP servers. Updates module cache."""
    if not _MCP_AVAILABLE:
        _log('mcp client library not installed — bridge disabled')
        _tool_cache.update({'ts': time.time(), 'schemas': [], 'name_to_server': {}})
        return

    all_schemas: list[dict] = []
    all_map: dict[str, str] = {}

    active_servers = [s for s in MCP_SERVERS if s.get('enabled')]
    if not active_servers:
        _tool_cache.update({'ts': time.time(), 'schemas': [], 'name_to_server': {}})
        return

    # Discover in parallel — if one server is slow it doesn't block the others
    results = await asyncio.gather(*[_discover_server(s) for s in active_servers])
    for schemas, name_map in results:
        all_schemas.extend(schemas)
        all_map.update(name_map)

    _tool_cache.update({
        'ts': time.time(),
        'schemas': all_schemas,
        'name_to_server': all_map,
    })
    _log(f'bridge ready: {len(all_schemas)} MCP tools available')


async def get_mcp_schemas() -> list[dict]:
    """Return MCP tool schemas (auto-refresh if cache expired)."""
    if time.time() - _tool_cache['ts'] > _CACHE_TTL:
        await refresh_mcp_tools()
    return list(_tool_cache['schemas'])


def get_mcp_schemas_sync() -> list[dict]:
    """Sync accessor — returns whatever's in the cache now, doesn't refresh."""
    return list(_tool_cache['schemas'])


def is_mcp_tool(name: str) -> bool:
    return name in _tool_cache['name_to_server']


async def call_mcp_tool(name: str, args: dict) -> dict:
    """Execute a prefixed MCP tool. Returns the same shape as local tools:
        {'ok': True, 'result': ...} or {'ok': False, 'error': ...}

    `name` is the prefixed local name (e.g. 'mcp_weixin_search_all');
    we strip the prefix before sending to the MCP server.
    """
    if not _MCP_AVAILABLE:
        return {'ok': False, 'error': 'mcp client library not installed'}

    server_url = _tool_cache['name_to_server'].get(name)
    if not server_url:
        return {'ok': False, 'error': f'未注册的 MCP 工具: {name}'}

    # Find the prefix for this server so we know what to strip
    prefix = ''
    for s in MCP_SERVERS:
        if s['url'] == server_url:
            prefix = s.get('prefix', '')
            break
    remote_name = name[len(prefix):] if prefix and name.startswith(prefix) else name

    try:
        async with asyncio.timeout(60):
            async with streamablehttp_client(server_url) as (read, write, _sess):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    result = await session.call_tool(name=remote_name, arguments=args)
    except asyncio.TimeoutError:
        return {'ok': False, 'error': f'MCP 工具 {remote_name} 调用超时 (60s)'}
    except Exception as e:
        _log(f'ERROR: MCP tool {remote_name} failed ({type(e).__name__}: {e})')
        return {'ok': False, 'error': _sanitize_mcp_error(type(e).__name__, str(e))}

    # Unpack result — MCP returns {content: [TextContent|ImageContent...], isError, structuredContent}
    if getattr(result, 'isError', False):
        err_text = ''
        for c in (result.content or []):
            if hasattr(c, 'text'):
                err_text += c.text
        if err_text:
            _log(f'ERROR: MCP tool {remote_name} returned isError: {err_text[:1000]}')
        return {'ok': False, 'error': _sanitize_mcp_error('ToolError', err_text)}

    # Prefer structuredContent if available (JSON payload), else concat text
    structured = getattr(result, 'structuredContent', None)
    if structured is not None:
        return {'ok': True, 'result': structured}

    text_parts = []
    for c in (result.content or []):
        if hasattr(c, 'text'):
            text_parts.append(c.text)
    combined = '\n'.join(text_parts).strip()

    # Try to parse as JSON — many MCP tools return JSON-string in text
    try:
        parsed = json.loads(combined)
        return {'ok': True, 'result': parsed}
    except (ValueError, TypeError):
        return {'ok': True, 'result': combined}
