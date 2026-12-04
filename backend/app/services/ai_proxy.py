import json

import copy

import os

import re

import sys

import time

import httpx

from typing import AsyncGenerator

from ..config import API_SOURCES, EMBEDDING_MODEL

from ..schemas.stream_events import error_event, provider_retry_event

from ..services.sse_utils import encode_sse_event



BROWSER_UA = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/136.0.0.0 Safari/537.36'





def _log(msg: str):

    print(f'[ai_proxy] {msg}', file=sys.stderr, flush=True)





def _safe_error_for_client(status: int, body: str) -> str:

    """把上游错误"翻译"成用户能看懂、不暴露内部细节的友好提示。



    完整原文(含 status code / 上游 message / channel 信息 / request id)只进

    stderr 日志(由调用方 _log 处理),终端用户只看到一句中性话术。

    设计原则:

    - 不暴露上游服务商名、具体 model 名、quota 余额、distributor 路由信息

    - 不暴露 Authorization 回显、API key 片段、内部 endpoint 路径

    - 不暴露 status code 数字(对用户没意义,且能被外部用来侦察)

    - 让用户知道"此刻不可用,稍后重试"即可,具体原因运维查日志

    """

    body_l = (body or '').lower()



    # 优先按上游错误关键词分类(更精准)

    if 'insufficient_quota' in body_l or 'quota' in body_l or 'token-limit' in body_l or '余额不足' in body:

        return '服务额度调整中,请稍后再试'

    if 'rate_limit' in body_l or 'rate limit' in body_l or 'limit_burst_rate' in body_l or 'too many request' in body_l:

        return '当前请求过于频繁,请稍后再试'

    if 'model_not_found' in body_l or 'no available channel' in body_l or 'no channel' in body_l:

        return '当前模型调试中暂不可用,请尝试切换其他模型或稍后再试'

    if 'unauthorized' in body_l or 'invalid api key' in body_l or 'invalid_api_key' in body_l:

        return '服务认证调整中,请稍后再试'

    if 'timeout' in body_l or 'timed out' in body_l or 'deadline' in body_l:

        return '网络响应超时,请稍后再试'



    # status 兜底

    if status == 429:

        return '服务繁忙,请稍后再试'

    if status in (401, 403):

        return '服务调试中,暂时不可用,请稍后再试'

    if status in (502, 503, 504):

        return '服务调试中,暂时不可用,请稍后再试'



    # 通用兜底:不暴露任何细节

    return '服务调试中,暂时不可用,请稍后再试'





def get_source(idx: int) -> dict | None:

    if 0 <= idx < len(API_SOURCES):

        return API_SOURCES[idx]

    return None





def _accepts_reasoning_content_replay(src: dict | None, model: str) -> bool:

    """DeepSeek thinking mode requires replaying assistant.reasoning_content."""

    if not isinstance(src, dict):

        return False

    alias_map = src.get('model_alias') or {}

    real_model = alias_map.get(model, model) if isinstance(alias_map, dict) else model

    haystack = ' '.join(

        str(part or '')

        for part in (

            src.get('name'),

            src.get('url'),

            model,

            real_model,

        )

    ).lower()

    return 'deepseek' in haystack





def _sanitize_reasoning_content_replay(body: dict, src: dict | None, model: str) -> dict:

    if _accepts_reasoning_content_replay(src, model):

        return body

    messages = body.get('messages')

    if not isinstance(messages, list):

        return body

    for message in messages:

        if isinstance(message, dict):

            message.pop('reasoning_content', None)

    return body





def _env_bool(name: str, default: bool = False) -> bool:

    raw = os.getenv(name)

    if raw is None:

        return default

    return raw.strip().lower() in ('1', 'true', 'yes', 'on')





PROVIDER_FAILOVER_ENABLED = _env_bool('KM_PROVIDER_FAILOVER_ENABLED', True)

try:

    PROVIDER_FAILOVER_MAX_ATTEMPTS = int(os.getenv('KM_PROVIDER_FAILOVER_MAX_ATTEMPTS', '3') or '3')

except ValueError:

    PROVIDER_FAILOVER_MAX_ATTEMPTS = 3

PROVIDER_FAILOVER_MAX_ATTEMPTS = max(1, min(6, PROVIDER_FAILOVER_MAX_ATTEMPTS))





def classify_upstream_error(status: int | None = None, body: str = '', exc: Exception | None = None) -> dict:

    """Classify sanitized upstream failures for retry/failover decisions.



    Keep this logic central because job_runner, chat, and generation all see the

    same client-facing messages. The classifier never returns raw secrets; it

    only emits coarse categories safe for trace/UI display.

    """

    text = (body or '')

    text_l = text.lower()

    if exc is not None:

        if isinstance(exc, httpx.TimeoutException):

            return {'category': 'timeout', 'retryable': True, 'message': '上游响应超时'}

        if isinstance(exc, httpx.HTTPError):

            return {'category': 'network', 'retryable': True, 'message': '上游网络错误'}

    if status == 429 or any(kw in text_l for kw in (

        'rate_limit', 'rate limit', 'limit_burst_rate', 'too many request',

        'too many requests', 'overloaded',

    )) or any(kw in text for kw in ('请求过于频繁', '过于频繁', '限流', '繁忙')):

        return {'category': 'rate_limited', 'retryable': True, 'message': '当前请求过于频繁'}

    if status in (408, 500, 502, 503, 504) or any(kw in text_l for kw in (

        'timeout', 'timed out', 'deadline', 'service unavailable', 'bad gateway',

        'gateway timeout', 'upstream', 'try again later', 'temporarily unavailable',

        'empty output', 'provider_failed',

    )) or any(kw in text for kw in ('服务调试中', '暂时不可用', '稍后再试', '稍后重试', '上游', '网关')):

        return {'category': 'temporary_unavailable', 'retryable': True, 'message': '上游临时不可用'}

    # R10c (2026-05-08): quota 必须排在 auth 前面. SiliconFlow 等上游把"账户余额不足"

    # 用 HTTP 403 传递 (原子错误码 30001, body='Sorry, your account balance is insufficient'),

    # 之前 auth 分支先命中 401/403 → retryable=False, 导致 multi-source 池里第一个欠费

    # 账户挂了就直接 fail 给用户, 不会切到同池其他健康 source. 现在先查 body 是否含 quota/balance

    # 信号, 含就归 quota (retryable=True), 触发 _candidate_attempts 的跨 source failover.

    # 关键词加强: 覆盖 'balance insufficient'/'account balance'/'余额不足'/'额度用尽' 等常见文案.

    if any(kw in text_l for kw in (

        'insufficient_quota', 'insufficient quota', 'insufficient balance',

        'insufficient funds', 'account balance', 'balance is insufficient',

        'quota',

    )) or any(kw in text for kw in ('余额不足', '额度不足', '额度用尽', '余额用尽')):

        # 多 key/多 source 池配法见 .env.example API_SOURCE_*; _candidate_source_indices

        # 会把同 model 的其他 source 依次加入候选, retryable=True 触发跨源重试.

        return {'category': 'quota', 'retryable': True, 'message': '上游额度不足'}

    if status in (401, 403) or any(kw in text_l for kw in (

        'unauthorized', 'invalid api key', 'invalid_api_key',

    )):

        return {'category': 'auth', 'retryable': False, 'message': '上游认证失败'}

    if any(kw in text_l for kw in ('model_not_found', 'no available channel', 'no channel')):

        return {'category': 'model_unavailable', 'retryable': False, 'message': '模型不可用'}

    return {'category': 'unknown', 'retryable': False, 'message': '上游错误'}





def _candidate_source_indices(source_idx: int, model: str) -> list[int]:

    """Return ordered source candidates for the same display model."""

    indices = []

    if 0 <= int(source_idx) < len(API_SOURCES):

        indices.append(int(source_idx))

    if PROVIDER_FAILOVER_ENABLED and model:

        for i, src in enumerate(API_SOURCES):

            if i in indices:

                continue

            if model in (src.get('models') or []) and (src.get('key') or '').strip():

                indices.append(i)

    return indices[:PROVIDER_FAILOVER_MAX_ATTEMPTS]





def _candidate_attempts(source_idx: int, model: str) -> list[dict]:

    """Return ordered retry attempts, preserving old cross-source failover first."""

    if _is_embedding_model(model):

        return []

    attempts = [

        {'source_idx': idx, 'model': model}

        for idx in _candidate_source_indices(source_idx, model)

    ]

    if PROVIDER_FAILOVER_ENABLED and 0 <= int(source_idx) < len(API_SOURCES):

        src = API_SOURCES[int(source_idx)]

        for candidate_model in src.get('models') or []:

            if candidate_model == model:

                continue

            if candidate_model == EMBEDDING_MODEL:

                continue

            if not (src.get('key') or '').strip():

                continue

            item = {'source_idx': int(source_idx), 'model': candidate_model}

            if item not in attempts:

                attempts.append(item)

            if len(attempts) >= PROVIDER_FAILOVER_MAX_ATTEMPTS:

                break

    return attempts[:PROVIDER_FAILOVER_MAX_ATTEMPTS]





def _is_embedding_model(model: str) -> bool:

    return str(model or '').strip().lower() == str(EMBEDDING_MODEL or '').strip().lower()





def _embedding_model_chat_error() -> str:

    return f'{EMBEDDING_MODEL} 是知识库向量模型,不能用于聊天;请选择聊天模型'





def _provider_event(event_type: str, *, model: str, from_idx: int, to_idx: int | None, reason: dict, attempt: int) -> bytes:

    payload = provider_retry_event(

        model=model,

        fromSourceIdx=from_idx,

        toSourceIdx=to_idx,

        reason=reason.get('category') or 'unknown',

        message=reason.get('message') or '',

        attempt=attempt,

    )

    # Backward-compatible alias during migration.

    payload['provider_retry'] = True

    return encode_sse_event(payload)


def _error_bytes(message: str, *, code: str | None = None) -> bytes:
    """统一出口: 将 ai_proxy 的错误输出打成 canonical error_event 字节。

    为什么需要 wrapper:
      - canonical payload: type='error' / source='proxy' / code / schemaVersion=1
      - legacy alias `error`: 老前端 reducer 仍在读 ev.error 字段
      - 所有 6 条 error yield 路径 (invalid_source / embedding_for_chat /
        upstream_status / timeout / network / upstream_failed) 都走这个入口,
        不再裸写 `data: {"error":...}` 。
    """
    payload = error_event(message, source='proxy', code=code)
    payload['error'] = message  # legacy alias for old frontend reducers
    return encode_sse_event(payload)





# ─────────────────────────────────────────────────────────────────────────────

# OpenAI Responses API 适配层 (gpt-5.5+ 等仅发布在 /v1/responses 的模型)

#

# 设计动机:

#   gpt-5.5 这种"responses-native"模型在 Chat Completions 端点会被网关拒绝

#   ("only ['openai_responses'] is allowed")。Responses API 是 OpenAI 2025

#   GA 的新一代请求/响应协议:

#     • 请求字段: messages → input；max_tokens → max_output_tokens

#     • role 重命名: 'system' → 'developer'(优先级更高)

#     • tool_calls 是独立 input item (function_call), 与 message 平级

#     • tools 数组扁平 (type/name/parameters 平铺, 不嵌套 function 字段)

#     • 流式 SSE 事件:

#         response.created                              (一次)

#         response.in_progress                          (多次, 可忽略)

#         response.output_text.delta / text.delta       (token 流)

#         response.output_item.added (function_call)    (tool_call 启动)

#         response.function_call_arguments.delta        (arguments 流)

#         response.function_call_arguments.done         (本次 arguments 收尾, 已含完整 args)

#         response.output_item.done                     (item 收尾)

#         response.completed                            (一次, 收尾)

#         response.failed / error                       (异常)

#

# 适配策略:

#   • 文本 delta → chat chunk delta.content

#   • function_call 启动/参数 delta → chat chunk delta.tool_calls[]

#   • completed → finish_reason: 期间出现过 tool_call 用 "tool_calls" 否则 "stop"

#   • failed/error → 走 _safe_error_for_client 翻译

#   • 其余事件(in_progress / content_part.added/done / refusal.done 等)忽略

# ─────────────────────────────────────────────────────────────────────────────



# 'system' 在 Responses API 改名为 'developer'(优先级更高的指令角色)。

# 'tool' 不放入此表 — _chat_to_responses_request 中专门处理为 function_call_output。

_RESPONSES_ROLE_MAP = {'system': 'developer'}





def _chat_to_responses_request(body: dict, model: str) -> dict:

    """把 Chat Completions 风格的 body 转换为 Responses API 风格。



    转换规则:

      messages: 普通 message → {role, content} item

                assistant + tool_calls → 可选 message item + N 个 function_call item

                role=tool → function_call_output item

      tools:    [{type:'function', function:{name,desc,params}}]

                → [{type:'function', name, description, parameters}]

      max_tokens → max_output_tokens

      reasoning_effort → reasoning.effort

      其它 (temperature/top_p/metadata/tool_choice) 透传

    """

    out: dict = {'model': model, 'stream': bool(body.get('stream', False))}



    input_items = []

    for m in body.get('messages', []) or []:

        role = m.get('role', 'user')

        content = m.get('content', '')

        tool_calls = m.get('tool_calls') or []

        tool_call_id = m.get('tool_call_id')



        # role=tool: chat 的工具结果 → responses 的 function_call_output 独立 item

        if role == 'tool':

            output_str = content if isinstance(content, str) else json.dumps(content, ensure_ascii=False)

            input_items.append({

                'type': 'function_call_output',

                'call_id': tool_call_id or '',

                'output': output_str,

            })

            continue



        # assistant + tool_calls: 拆成 (可选 message) + N 个 function_call item

        if role == 'assistant' and tool_calls:

            if content:

                input_items.append({'role': 'assistant', 'content': content})

            for tc in tool_calls:

                fn = tc.get('function') or {}

                input_items.append({

                    'type': 'function_call',

                    'name': fn.get('name', ''),

                    'arguments': fn.get('arguments', ''),

                    'call_id': tc.get('id', ''),

                })

            continue



        # 普通 message

        mapped_role = _RESPONSES_ROLE_MAP.get(role, role)

        input_items.append({'role': mapped_role, 'content': content})



    out['input'] = input_items



    # tools 字段: chat 嵌套结构 → responses 扁平结构

    chat_tools = body.get('tools')

    if isinstance(chat_tools, list) and chat_tools:

        flat_tools = []

        for t in chat_tools:

            if isinstance(t, dict) and t.get('type') == 'function' and isinstance(t.get('function'), dict):

                fn = t['function']

                flat: dict = {'type': 'function', 'name': fn.get('name', '')}

                if 'description' in fn:

                    flat['description'] = fn['description']

                if 'parameters' in fn:

                    flat['parameters'] = fn['parameters']

                if 'strict' in fn:

                    flat['strict'] = fn['strict']

                flat_tools.append(flat)

            else:

                # 其它类型 (file_search / web_search / code_interpreter) 在两套协议中

                # 数据结构相同, 直接透传

                flat_tools.append(t)

        out['tools'] = flat_tools



    # tool_choice: 'auto'/'none'/'required' 字符串两边一致;

    # 字典形式 {type:'function', function:{name:'x'}} 两边也一致, 直接透传

    if 'tool_choice' in body and body['tool_choice'] is not None:

        out['tool_choice'] = body['tool_choice']



    # parallel_tool_calls 透传

    if 'parallel_tool_calls' in body and body['parallel_tool_calls'] is not None:

        out['parallel_tool_calls'] = body['parallel_tool_calls']



    if 'max_tokens' in body and body['max_tokens'] is not None:

        out['max_output_tokens'] = body['max_tokens']



    # gpt-5.x 推理强度。两种来源都支持

    if isinstance(body.get('reasoning'), dict):

        out['reasoning'] = body['reasoning']

    elif body.get('reasoning_effort'):

        out['reasoning'] = {'effort': body['reasoning_effort']}



    # 直接透传的字段(语义在两套协议中一致)

    for k in ('temperature', 'top_p', 'metadata'):

        if k in body and body[k] is not None:

            out[k] = body[k]



    return out





def _make_chat_chunk(chat_id: str, model: str, delta: dict, finish_reason: str | None = None, usage: dict | None = None) -> bytes:

    chunk = {

        'id': chat_id or 'resp_stub',

        'object': 'chat.completion.chunk',

        'created': int(time.time()),

        'model': model or '',

        'choices': [{'index': 0, 'delta': delta, 'finish_reason': finish_reason}],

    }

    if usage:

        chunk['usage'] = usage

    return (f'data: {json.dumps(chunk, ensure_ascii=False)}\n\n').encode()





async def _responses_sse_to_chat_chunks(lines_iter) -> AsyncGenerator[bytes, None]:

    """把 OpenAI Responses SSE 事件流转换为 Chat Completions chunk 流。



    输入: 异步可迭代的字符串行(httpx.aiter_lines() 输出)。

    输出: 字节序列(每条已含 'data: {...}\\n\\n' 包装),消费方可直接转发。



    状态机:

      started      — 是否已发出第一个 role=assistant chunk(避免重复)

      had_tool_calls — 期间是否出现过 function_call(决定 finish_reason)

      tc_started   — set[output_index] 已为该 tool_call 发过启动 chunk

    """

    chat_id = ''

    chat_model = ''

    started = False

    had_tool_calls = False

    tc_started: set = set()  # 已启动的 tool_call output_index 集合



    def _ensure_assistant_started():

        """文本 delta / tool_call 启动前都需要先有一个 role=assistant chunk."""

        nonlocal started

        if not started:

            started = True

            return _make_chat_chunk(chat_id, chat_model, {'role': 'assistant', 'content': ''})

        return None



    async for raw in lines_iter:

        if not raw:

            continue

        line = raw.strip()

        if not line:

            continue

        # 标准 SSE 行有两种: "event: xxx" 与 "data: ...". 我们只看 data 行,

        # 因为 type 字段也在 data JSON 里(SSE 的 event 行只是镜像)。

        if not line.startswith('data:'):

            continue

        data_str = line[5:].lstrip()

        if data_str == '[DONE]':

            yield b'data: [DONE]\n\n'

            continue

        try:

            ev = json.loads(data_str)

        except json.JSONDecodeError:

            continue



        ev_type = ev.get('type', '')



        if ev_type == 'response.created':

            resp_meta = ev.get('response') or {}

            chat_id = resp_meta.get('id') or chat_id

            chat_model = resp_meta.get('model') or chat_model

            yield _make_chat_chunk(chat_id, chat_model, {'role': 'assistant', 'content': ''})

            started = True



        elif ev_type in ('response.output_text.delta', 'response.text.delta'):

            delta_text = ev.get('delta') or ''

            if not delta_text:

                continue

            ensure = _ensure_assistant_started()

            if ensure:

                yield ensure

            yield _make_chat_chunk(chat_id, chat_model, {'content': delta_text})



        elif ev_type in ('response.refusal.delta',):

            # 拒绝消息也作为 content 透传给用户(否则用户看不到任何反馈)

            delta_text = ev.get('delta') or ''

            if delta_text:

                ensure = _ensure_assistant_started()

                if ensure:

                    yield ensure

                yield _make_chat_chunk(chat_id, chat_model, {'content': delta_text})



        elif ev_type == 'response.output_item.added':

            # 仅关心 function_call 类型的 item; message 类型的 item 由后续

            # output_text.delta 隐式处理。

            item = ev.get('item') or {}

            if item.get('type') == 'function_call':

                had_tool_calls = True

                output_index = ev.get('output_index') or 0

                call_id = item.get('call_id') or item.get('id') or ''

                name = item.get('name', '')

                ensure = _ensure_assistant_started()

                if ensure:

                    yield ensure

                # 启动 chunk: 含 id/type/function.name, arguments 留空待 delta 填充

                yield _make_chat_chunk(chat_id, chat_model, {

                    'tool_calls': [{

                        'index': output_index,

                        'id': call_id,

                        'type': 'function',

                        'function': {'name': name, 'arguments': ''},

                    }]

                })

                tc_started.add(output_index)



        elif ev_type == 'response.function_call_arguments.delta':

            delta_args = ev.get('delta') or ''

            if not delta_args:

                continue

            output_index = ev.get('output_index') or 0

            had_tool_calls = True

            # 兜底: 上游若漏发 output_item.added, 此处用 delta 自带的 item_id/call_id 启动

            if output_index not in tc_started:

                ensure = _ensure_assistant_started()

                if ensure:

                    yield ensure

                yield _make_chat_chunk(chat_id, chat_model, {

                    'tool_calls': [{

                        'index': output_index,

                        'id': ev.get('call_id') or ev.get('item_id') or '',

                        'type': 'function',

                        'function': {'name': '', 'arguments': ''},

                    }]

                })

                tc_started.add(output_index)

            yield _make_chat_chunk(chat_id, chat_model, {

                'tool_calls': [{

                    'index': output_index,

                    'function': {'arguments': delta_args},

                }]

            })



        # response.function_call_arguments.done / response.output_item.done 不需要

        # 单独发: arguments 已通过 delta 累加完整, item 收尾不影响下游逻辑。



        elif ev_type == 'response.completed':

            finish = 'tool_calls' if had_tool_calls else 'stop'

            usage = (ev.get('response') or {}).get('usage')

            yield _make_chat_chunk(chat_id, chat_model, {}, finish_reason=finish, usage=usage)

            yield b'data: [DONE]\n\n'

            return



        elif ev_type in ('response.failed', 'error'):

            err_obj = ev.get('error') or ev.get('response', {}).get('error') or {}

            err_msg = err_obj.get('message') if isinstance(err_obj, dict) else str(err_obj)

            err_msg = err_msg or ev.get('message') or ''

            _log(f'[responses] stream error event: {err_msg[:300]}')

            safe = _safe_error_for_client(500, err_msg)

            yield _error_bytes(safe, code='upstream_failed')

            yield b'data: [DONE]\n\n'

            return

        # 其余事件 (in_progress / content_part.added/done / output_item.done /

        # function_call_arguments.done / refusal.done 等) 在我们的投影策略下

        # 不需要消费, 忽略。





async def proxy_responses_stream(src: dict, model: str, body: dict) -> AsyncGenerator[bytes, None]:

    """对 OpenAI Responses API (POST /v1/responses) 的流式代理。



    与 proxy_stream 走 Chat Completions 路径并行,二选一。调用方(proxy_stream

    入口路由)依据 src['responses_models'] 决定走哪条。

    """

    real_model = src.get('model_alias', {}).get(model, model)

    responses_body = _chat_to_responses_request(body, real_model)



    # max_tokens cap(钳到 max_output_tokens 上)

    cap = src.get('max_tokens_cap')

    if cap:

        cur = responses_body.get('max_output_tokens')

        responses_body['max_output_tokens'] = min(cur, cap) if isinstance(cur, int) else cap



    url = src['url'].rstrip('/') + '/responses'

    headers = {

        'Content-Type': 'application/json',

        'Authorization': f'Bearer {src["key"]}',

        'Accept': 'text/event-stream',

        'User-Agent': BROWSER_UA,

    }



    try:

        async with httpx.AsyncClient(timeout=180.0) as client:

            async with client.stream('POST', url, json=responses_body, headers=headers) as resp:

                if resp.status_code != 200:

                    err_body = await resp.aread()

                    err_text = err_body.decode('utf-8', errors='replace')

                    _log(f'[responses] upstream {resp.status_code} from {src["name"]}: {err_text[:400]}')

                    safe = _safe_error_for_client(resp.status_code, err_text)

                    yield _error_bytes(safe, code='upstream_status')

                    return

                async for out_chunk in _responses_sse_to_chat_chunks(resp.aiter_lines()):

                    yield out_chunk

    except httpx.TimeoutException:

        yield _error_bytes('上游超时', code='timeout')

    except httpx.HTTPError as e:

        _log(f'[responses] upstream HTTP error: {type(e).__name__}: {e}')

        yield _error_bytes('上游网络错误', code='network')





# ────────────────────────────────────────────────────────────────────

# 自动端点匹配 (2026-04 Elysiver xhigh 系列事故修复)

#

# 问题: Elysiver 的部分模型(gpt-5.4-xhigh / gpt-5.5 等 reasoning 系列)stream

# 模式只接受 /v1/responses,不接受 /v1/chat/completions。错误形如:

#   {"error":{"message":"Format mismatch: Request appears to be in format

#    ['openai_chat', 'claude_chat'], but only [['openai_responses']] is allowed.",

#    "type":"moderation_error","code":"MODERATION_BLOCKED"}}

#

# 旧方案: .env 里手维护 API_SOURCE_<i>_RESPONSES_MODELS 白名单 — 每加新模型都

# 要改配置 + 部署 + restart,运维负担大,而且 Elysiver 不定期把 chat/completions

# 端点的某些模型迁到 responses-only,白名单没法跟上。

#

# 新方案: 运行时学习。第一次请求该模型走 chat/completions,如果返回的错误体里

# 含 'openai_responses' 关键字 → 标记 (source_idx, model) 走 Responses API,

# 立即同请求重发到 /v1/responses。后续请求直接走 responses,不再失败。

#

# 学习只在进程内有效(重启清空)。.env 的 RESPONSES_MODELS 仍可作种子加速冷启动。

# ────────────────────────────────────────────────────────────────────

_LEARNED_RESPONSES_MODELS: dict[int, set[str]] = {}





def _needs_responses_endpoint(source_idx: int, model: str, src: dict) -> bool:

    """配置 + 学到的合并视图。"""

    if model in src.get('responses_models', set()):

        return True

    return model in _LEARNED_RESPONSES_MODELS.get(source_idx, set())





_RESPONSES_ONLY_PATTERN = re.compile(

    # 精确匹配: only [...] openai_responses [...] is allowed (大小写无关,允许 list-of-list 嵌套)

    # 真实 Elysiver: "but only [['openai_responses']] is allowed"

    # 反向 format mismatch (e.g. "in format openai_responses but only chat allowed") 会失败因为

    # only 后面紧邻的是 chat 而不是 openai_responses,这正是我们要的精度。

    r"only\s*\[+\s*['\"]?openai_responses['\"]?\s*\]+\s*is\s*allowed",

    re.IGNORECASE,

)





def _is_responses_only_error(err_text: str) -> bool:

    """检测上游错误是否说"该模型只支持 Responses API"。



    精确正则匹配 'only [...] openai_responses [...] is allowed' 这一句式,

    避免把:

      - 普通 quota / 401 错误

      - models 列表里偶然出现 openai_responses 字符串

      - 反向 format mismatch (用户发 responses 给 chat 端点)

    误判为 fallback 信号(误报会导致正常错误被吞没,用户得不到正确反馈)。

    """

    if not err_text:

        return False

    return bool(_RESPONSES_ONLY_PATTERN.search(err_text))





def _mark_needs_responses(source_idx: int, model: str):

    _LEARNED_RESPONSES_MODELS.setdefault(source_idx, set()).add(model)

    _log(f'[auto-route] learned: source={source_idx} model={model} → /v1/responses (auto-fallback from chat/completions)')





async def proxy_stream(source_idx: int, model: str, body: dict, endpoint: str = '/chat/completions') -> AsyncGenerator[bytes, None]:

    try:

        requested_source_idx = int(source_idx)

    except (TypeError, ValueError):

        requested_source_idx = -1

    if not get_source(requested_source_idx):

        yield _error_bytes('Invalid source index', code='invalid_source')

        return

    if _is_embedding_model(model):

        yield _error_bytes(_embedding_model_chat_error(), code='embedding_for_chat')

        return



    original_body = copy.deepcopy(body or {})

    candidates = _candidate_attempts(requested_source_idx, model)

    last_safe_error = '服务调试中,暂时不可用,请稍后再试'

    last_reason = {'category': 'unknown', 'retryable': False, 'message': last_safe_error}



    for attempt, candidate in enumerate(candidates, start=1):

        attempt_idx = candidate['source_idx']

        attempt_model = candidate['model']

        src = get_source(attempt_idx)

        if not src:

            continue

        attempt_body = copy.deepcopy(original_body)

        attempt_body = _sanitize_reasoning_content_replay(attempt_body, src, attempt_model)



        # R3++ (2026-04-26): 空 API key 防御. 现在与 failover 结合: 当前 source

        # 缺 key 时,如果同 model 有其它已配置 source,自动切过去;没有再 fail-fast。

        if not (src.get('key') or '').strip():

            reason = {'category': 'auth', 'retryable': True, 'message': '当前 source 未配置 API Key'}

            _log(f'empty key for source={attempt_idx} ({src.get("name")})')

            next_candidate = candidates[attempt] if attempt < len(candidates) else None

            next_idx = next_candidate['source_idx'] if next_candidate else None

            if next_candidate is not None:

                yield _provider_event('provider_retry', model=next_candidate['model'], from_idx=attempt_idx, to_idx=next_idx, reason=reason, attempt=attempt)

                continue

            msg = f'当前模型({src.get("name", "?")})未配置 API Key,请管理员补齐 .env 后重启,或切换其他可用模型'

            err = error_event(msg, source='proxy')

            err['error'] = msg  # legacy alias

            yield encode_sse_event(err)

            return



        # 路由分发: 配置或运行时学到该 model 必走 Responses API → 直接切。

        # Responses path 内部暂不跨 source failover,因为它会直接转发 SSE 事件;一旦

        # 开始 yield 就不能安全重放同请求。Chat path 的非 200/连接级错误会 failover。

        if _needs_responses_endpoint(attempt_idx, attempt_model, src):

            async for out_chunk in proxy_responses_stream(src, attempt_model, attempt_body):

                yield out_chunk

            return



        url = src['url'].rstrip('/') + endpoint

        # 把面向用户的展示名还原为上游真实模型 ID（见 config.load_api_sources）

        attempt_body['model'] = src.get('model_alias', {}).get(attempt_model, attempt_model)

        # Per-source max_tokens 钳值：避免 ModelScope 等预扣型网关因 max_tokens=16000 触发 429

        cap = src.get('max_tokens_cap')

        if cap:

            cur = attempt_body.get('max_tokens')

            attempt_body['max_tokens'] = min(cur, cap) if isinstance(cur, int) else cap

        if attempt_model in src.get('completion_tokens_models', set()):

            if 'max_tokens' in attempt_body and 'max_completion_tokens' not in attempt_body:

                attempt_body['max_completion_tokens'] = attempt_body.pop('max_tokens')

            for sampling_field in ('temperature', 'top_p', 'presence_penalty', 'frequency_penalty'):

                attempt_body.pop(sampling_field, None)

        extra = src.get('extra_body') or {}

        for k, v in extra.items():

            if k not in attempt_body:

                attempt_body[k] = v



        headers = {

            'Content-Type': 'application/json',

            'Authorization': f'Bearer {src["key"]}',

            'Accept': '*/*',

            'User-Agent': BROWSER_UA,

        }



        try:

            async with httpx.AsyncClient(timeout=180.0) as client:

                async with client.stream('POST', url, json=attempt_body, headers=headers) as resp:

                    if resp.status_code != 200:

                        err_body = await resp.aread()

                        err_text = err_body.decode('utf-8', errors='replace')



                        # 自动 fallback: 检测 "format mismatch + openai_responses" → 切到 Responses API

                        if _is_responses_only_error(err_text):

                            _mark_needs_responses(attempt_idx, attempt_model)

                            async for out_chunk in proxy_responses_stream(src, attempt_model, attempt_body):

                                yield out_chunk

                            return



                        reason = classify_upstream_error(resp.status_code, err_text)

                        last_reason = reason

                        last_safe_error = _safe_error_for_client(resp.status_code, err_text)

                        _log(f'upstream {resp.status_code} from {src["name"]} model={attempt_model} endpoint={endpoint} '

                             f'category={reason["category"]}: {err_text[:400]}')

                        next_candidate = candidates[attempt] if attempt < len(candidates) else None

                        next_idx = next_candidate['source_idx'] if next_candidate else None

                        if reason.get('retryable') and next_candidate is not None:

                            yield _provider_event('provider_retry', model=next_candidate['model'], from_idx=attempt_idx, to_idx=next_idx, reason=reason, attempt=attempt)

                            continue

                        err = error_event(last_safe_error, source='proxy', code=reason.get('category'))

                        err['error'] = last_safe_error

                        yield encode_sse_event(err)

                        return

                    async for chunk in resp.aiter_bytes():

                        yield chunk

                    return

        except (httpx.TimeoutException, httpx.HTTPError) as e:

            reason = classify_upstream_error(exc=e)

            last_reason = reason

            last_safe_error = '上游超时' if isinstance(e, httpx.TimeoutException) else '上游网络错误'

            _log(f'upstream exception from {src["name"]} model={attempt_model} endpoint={endpoint}: '

                 f'{type(e).__name__}: {e}')

            next_candidate = candidates[attempt] if attempt < len(candidates) else None

            next_idx = next_candidate['source_idx'] if next_candidate else None

            if reason.get('retryable') and next_candidate is not None:

                yield _provider_event('provider_retry', model=next_candidate['model'], from_idx=attempt_idx, to_idx=next_idx, reason=reason, attempt=attempt)

                continue

            err = error_event(last_safe_error, source='proxy', code=reason.get('category'))

            err['error'] = last_safe_error

            yield encode_sse_event(err)

            return



    err = error_event(last_safe_error, source='proxy', code=last_reason.get('category'))

    err['error'] = last_safe_error

    err['reason'] = last_reason.get('category')

    yield encode_sse_event(err)





async def proxy_request(source_idx: int, model: str, body: dict, endpoint: str = '/chat/completions', method: str = 'POST') -> tuple[int, dict | str]:

    src = get_source(source_idx)

    if not src:

        return 400, {'error': 'Invalid source index'}

    if _is_embedding_model(model):

        return 400, {'error': _embedding_model_chat_error()}



    # 同 proxy_stream 的空 key 防御 — 非流式路径同样需要, 否则 httpx LocalProtocolError 吃掉

    if not (src.get('key') or '').strip():

        msg = f'当前模型({src.get("name", "?")})未配置 API Key,请管理员补齐 .env 后重启,或切换其他可用模型'

        _log(f'empty key for source={source_idx} ({src.get("name")}) — refusing non-stream request')

        return 503, {'error': msg}



    url = src['url'].rstrip('/') + endpoint

    if method == 'POST' and model:

        body['model'] = src.get('model_alias', {}).get(model, model)

        # 与 proxy_stream 同步: BlazeAI gpt-5.x 等需要 max_completion_tokens 而非 max_tokens,

        # 且 reasoning 模型不接受非默认采样参数. 非流式路径同样要做, 否则

        # /v1/embeddings 之外的 POST 调用 (如 jobs worker 内部走 proxy_request 拉非流式回复) 会 400.

        if model in src.get('completion_tokens_models', set()):

            if 'max_tokens' in body and 'max_completion_tokens' not in body:

                body['max_completion_tokens'] = body.pop('max_tokens')

            for sampling_field in ('temperature', 'top_p', 'presence_penalty', 'frequency_penalty'):

                body.pop(sampling_field, None)



    headers = {

        'Authorization': f'Bearer {src["key"]}',

        'Accept': '*/*',

        'User-Agent': BROWSER_UA,

    }



    async with httpx.AsyncClient(timeout=180.0) as client:

        # 2026-04-28 修复: 之前 try 只包 resp.json(), httpx.ConnectError /

        # ReadError / RemoteProtocolError 等 client.get/post 自身抛的错误直接冒泡,

        # router 把它转成对前端的 HTTP 500 (而不是友好的 "上游网络错误").

        # 流式路径 (proxy_stream 第 523 行附近) 早就有这层保护, 非流式补齐.

        # except 顺序: TimeoutException 是 HTTPError 子类, 必须先 catch, 否则永远不命中.

        try:

            if method == 'GET':

                resp = await client.get(url, headers=headers)

            else:

                headers['Content-Type'] = 'application/json'

                resp = await client.post(url, json=body, headers=headers)

        except httpx.TimeoutException:

            _log(f'upstream timeout from {src["name"]} endpoint={endpoint}')

            return 504, {'error': '上游超时'}

        except httpx.HTTPError as e:

            _log(f'upstream HTTP error from {src["name"]} endpoint={endpoint}: {type(e).__name__}: {e}')

            return 503, {'error': '上游网络错误'}



        try:

            return resp.status_code, resp.json()

        except Exception:

            if resp.status_code >= 400:

                _log(f'upstream {resp.status_code}: {resp.text[:400]}')

                return resp.status_code, {'error': _safe_error_for_client(resp.status_code, resp.text)}

            return resp.status_code, resp.text

