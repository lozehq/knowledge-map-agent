from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse, JSONResponse
from ..services.sse_utils import heartbeat_wrap  # 2026-05-08 P0 fix Bug #2
from ..services.rate_limit import limiter  # 2026-05-08 P0 fix Bug #4
from sqlalchemy.ext.asyncio import AsyncSession
from ..database import get_db
from ..middleware.auth import get_current_user
from ..services.ai_proxy import proxy_stream, proxy_request, get_source
from ..services.model_catalog import chat_models_for_source, chat_sources
from ..services.model_health import health_for_sources
from ..config import API_SOURCES, EMBEDDING_MODEL

router = APIRouter(prefix='/api', tags=['AI代理'])

# P0 fix per 2026-04 audit: /api/proxy 之前接受任意 endpoint/method/body,
# 等于把"用后端 API key 调上游任何路径"的能力开放给所有已登录用户。哪怕都是
# 内部账号,也属于过宽的攻击面 — 用户拿了 key 可调 /admin / /usage / 任意上游
# 调试接口。现在收紧到三个白名单:
_ALLOWED_PROXY_COMBOS = {
    ('POST', '/chat/completions'),
    ('POST', '/responses'),
    ('GET', '/models'),
}
# body 的 messages 数组上限 (防止单请求把上游打爆)
_MAX_MESSAGES = 200
# 单条 message 的 content 字符上限. R3++ (2026-04-26): 60000 上调到 200000.
# 触发场景: HomeView 上传 PDF/docx 提取后整体 ~64K, 直接被旧上限拒掉 403.
# 200000 字符 ≈ 80K tokens (中英混合估算), 仍远低于 GPT-4o/Claude/DeepSeek-V4
# 等现代模型的 128K-200K context window, 同时保留上限防御 (防止滥用单次发整本书).
_MAX_MESSAGE_CHARS = 200000


def _chat_sources(sources, embedding_model: str):
    return chat_sources(sources, embedding_model)


def _validate_proxy_body(endpoint: str, method: str, body: dict) -> str | None:
    """返回错误字符串,None 表示通过。"""
    if (method, endpoint) not in _ALLOWED_PROXY_COMBOS:
        allowed = ', '.join(f'{m} {e}' for m, e in sorted(_ALLOWED_PROXY_COMBOS))
        return f'endpoint/method 组合不在白名单: {method} {endpoint!r} (允许: {allowed})'
    if not isinstance(body, dict):
        return 'body 必须是对象'
    if method == 'POST' and endpoint in {'/chat/completions', '/responses'}:
        msgs = body.get('messages')
        if msgs is None and endpoint == '/responses':
            msgs = body.get('input')
        if not isinstance(msgs, list):
            return 'messages/input 必须是数组'
        if len(msgs) > _MAX_MESSAGES:
            return f'messages/input 数量超限({len(msgs)} > {_MAX_MESSAGES})'
        for i, m in enumerate(msgs):
            if not isinstance(m, dict):
                return f'messages/input[{i}] 不是对象'
            content = m.get('content')
            # P1 fix per 2026-04 audit (R3): multimodal content 是 array 时之前完全
            # 绕过 size check。OpenAI multimodal 格式 [{type:"text",text:"..."},
            # {type:"image_url",image_url:{url:"data:image/png;base64,..."}}],
            # 大 base64 图直接打飞上游 + 我们 DB。现在统一用 JSON 序列化字节数判长。
            if isinstance(content, str):
                if len(content) > _MAX_MESSAGE_CHARS:
                    return f'messages[{i}].content 超长 ({len(content)} > {_MAX_MESSAGE_CHARS})'
            elif isinstance(content, list):
                # 估算 multimodal 总大小: JSON 序列化后字节数
                try:
                    import json as _json
                    serialized = _json.dumps(content, ensure_ascii=False, default=str)
                except Exception:
                    return f'messages[{i}].content 不可序列化'
                if len(serialized) > _MAX_MESSAGE_CHARS:
                    return f'messages[{i}].content (multimodal) 超长 ({len(serialized)} > {_MAX_MESSAGE_CHARS})'
            elif content is not None:
                return f'messages/input[{i}].content 类型非法: {type(content).__name__}'
        mt = body.get('max_tokens')
        if mt is None:
            mt = body.get('max_output_tokens')
        if mt is not None and (not isinstance(mt, int) or mt < 1 or mt > 32768):
            return f'max_tokens/max_output_tokens 不合法: {mt!r} (1-32768)'
    return None


@router.get('/sources')
async def list_sources(request: Request, user=Depends(get_current_user), db: AsyncSession | None = Depends(get_db)):  # P2 fix per 2026-04 audit
    # 之前未鉴权: 任何人 GET 都能拿到上游 provider name + 全部可用 model 列表,
    # 等同于把 .env 配置半泄露。改成只允许已登录用户读取。
    include_capabilities = str(request.query_params.get('includeCapabilities') or '').lower() in {'1', 'true', 'yes', 'on'}
    sources = chat_sources(API_SOURCES, EMBEDDING_MODEL, include_capabilities=include_capabilities)
    if include_capabilities and hasattr(db, 'execute'):
        health = await health_for_sources(db, API_SOURCES)
        visible_source_indexes = [
            i for i, source in enumerate(API_SOURCES)
            if chat_models_for_source(source, EMBEDDING_MODEL)
        ]
        for item, source_idx in zip(sources, visible_source_indexes):
            health_map = health[source_idx] if source_idx < len(health) else {}
            if health_map:
                item['health'] = health_map
    return {'sources': sources}

@router.post('/proxy')
@limiter.limit('120/minute')
async def proxy(request: Request, user=Depends(get_current_user)):
    data = await request.json()
    source_idx = data.get('sourceIdx', 0)
    model = data.get('model', '')
    body = data.get('body', {})
    endpoint = data.get('endpoint', '/chat/completions')
    method = data.get('method', 'POST').upper()

    err = _validate_proxy_body(endpoint, method, body)
    if err:
        raise HTTPException(status_code=403, detail=f'代理请求被拒: {err}')

    if method == 'GET':
        status, result = await proxy_request(source_idx, model, body, endpoint, 'GET')
        return JSONResponse(content=result, status_code=status)

    is_stream = body.get('stream', False)
    if is_stream:
        return StreamingResponse(
            heartbeat_wrap(proxy_stream(source_idx, model, body, endpoint)),
            media_type='text/event-stream',
            headers={'X-Accel-Buffering': 'no', 'Cache-Control': 'no-cache'}
        )

    status, result = await proxy_request(source_idx, model, body, endpoint)
    return JSONResponse(content=result, status_code=status)
