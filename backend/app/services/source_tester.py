"""Source/model availability tester — shared by /api/sources/test and probe scripts.

Two-stage probe:
  1. GET {base}/v1/models  -> list of candidate model IDs
  2. For each model (capped + filtered + concurrency-bounded):
       a. simple chat ping (max_tokens=8, "reply OK")    -> chat_ok
       b. tool_calls probe (web_search tool, required)   -> tool_calls_ok
     Both record latency in ms.

The output schema matches what the frontend admin panel renders directly.
Keeping it as a service module (not inline in the router) lets us reuse the
same logic from standalone probe scripts during incident response.

Concurrency design:
  - One semaphore per source (`max_concurrency`, default 3) — never hammer a
    single upstream gateway with more than N parallel calls. xinjianya's
    whole-account rate-limit incident on 2026-05-01 came from unbounded parallel
    probes; this is the structural fix.
  - The chat ping and tool-call probe for a single model run sequentially —
    if chat fails there is no point burning a tool-call probe.
  - Different models on the same source can run in parallel up to the cap.
"""
from __future__ import annotations

import asyncio
import json
import re
import time
from typing import Any, Iterable

import httpx


# Models we never want to test (embedding/audio/image are not OpenAI chat shape).
_SKIP_PATTERNS = (
    re.compile(r'embed', re.IGNORECASE),
    re.compile(r'whisper', re.IGNORECASE),
    re.compile(r'tts', re.IGNORECASE),
    re.compile(r'speech', re.IGNORECASE),
    re.compile(r'dall[-_]?e', re.IGNORECASE),
    re.compile(r'image', re.IGNORECASE),
    re.compile(r'rerank', re.IGNORECASE),
    re.compile(r'moderation', re.IGNORECASE),
)

# Hard upper bound — even if user passes a list of 50 models, we only test 30.
# Prevents a single curious admin from launching a rate-limit storm.
_HARD_MODEL_CAP = 30
_DEFAULT_MODEL_CAP = 8

# Tool-call probe: must elicit OpenAI-protocol delta.tool_calls. Kept short
# so even a slow source returns within ~30s.
_TOOL_PROBE_PROMPT = (
    '你必须调用 web_search 工具搜索"测试关键词". 不要自己回答, 必须调用工具.'
)
_PROBE_TOOLS = [{
    'type': 'function',
    'function': {
        'name': 'web_search',
        'description': 'Search the web for information',
        'parameters': {
            'type': 'object',
            'properties': {'query': {'type': 'string', 'description': 'search keywords'}},
            'required': ['query'],
        },
    },
}]
_UPSTREAM_USER_AGENT = 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36'


def _auth_headers(api_key: str) -> dict[str, str]:
    return {
        'Authorization': f'Bearer {api_key}',
        'Accept': 'application/json',
        'User-Agent': _UPSTREAM_USER_AGENT,
    }


def _should_skip_model(model_id: str) -> bool:
    if not isinstance(model_id, str) or not model_id.strip():
        return True
    return any(p.search(model_id) for p in _SKIP_PATTERNS)


async def list_models(base_url: str, api_key: str, *, timeout: float = 15.0) -> dict[str, Any]:
    """GET /v1/models. Returns {ok, status, models, error}."""
    base = base_url.rstrip('/')
    url = f'{base}/models'
    try:
        async with httpx.AsyncClient(timeout=timeout) as c:
            r = await c.get(url, headers=_auth_headers(api_key))
        if r.status_code != 200:
            return {
                'ok': False,
                'status': r.status_code,
                'models': [],
                'error': r.text[:300],
            }
        data = r.json()
        items = data.get('data') if isinstance(data, dict) else data
        if not isinstance(items, list):
            return {
                'ok': False,
                'status': r.status_code,
                'models': [],
                'error': f'unexpected response shape: {type(data).__name__}',
            }
        models = []
        for it in items:
            if not isinstance(it, dict):
                continue
            mid = it.get('id') or it.get('name')
            if isinstance(mid, str) and mid:
                models.append({'id': mid, 'object': it.get('object', 'model')})
        return {'ok': True, 'status': 200, 'models': models, 'error': None}
    except httpx.TimeoutException:
        return {'ok': False, 'status': 0, 'models': [], 'error': f'timeout after {timeout}s'}
    except Exception as e:
        return {'ok': False, 'status': 0, 'models': [], 'error': f'{type(e).__name__}: {str(e)[:200]}'}


async def _chat_probe(client: httpx.AsyncClient, base_url: str, api_key: str, model: str, *, timeout: float = 30.0) -> dict[str, Any]:
    """Simple non-stream chat ping. Returns {ok, latency_ms, content?, error?}."""
    url = f'{base_url.rstrip("/")}/chat/completions'
    payload = {
        'model': model,
        'messages': [{'role': 'user', 'content': 'Reply only "OK"'}],
        'max_tokens': 8,
        'stream': False,
    }
    t0 = time.perf_counter()
    try:
        r = await client.post(
            url,
            headers=_auth_headers(api_key),
            json=payload,
            timeout=timeout,
        )
        latency_ms = int((time.perf_counter() - t0) * 1000)
        if r.status_code != 200:
            return {
                'ok': False,
                'latency_ms': latency_ms,
                'status': r.status_code,
                'error': r.text[:300],
            }
        try:
            body = r.json()
            content = body['choices'][0]['message'].get('content', '')
        except Exception as e:
            return {
                'ok': False,
                'latency_ms': latency_ms,
                'status': 200,
                'error': f'parse failed: {e}',
            }
        return {
            'ok': True,
            'latency_ms': latency_ms,
            'status': 200,
            'content': content[:120] if isinstance(content, str) else str(content)[:120],
            'error': None,
        }
    except httpx.TimeoutException:
        return {'ok': False, 'latency_ms': int((time.perf_counter() - t0) * 1000), 'status': 0, 'error': f'timeout after {timeout}s'}
    except Exception as e:
        return {'ok': False, 'latency_ms': int((time.perf_counter() - t0) * 1000), 'status': 0, 'error': f'{type(e).__name__}: {str(e)[:200]}'}


async def _tool_probe(client: httpx.AsyncClient, base_url: str, api_key: str, model: str, *, timeout: float = 60.0) -> dict[str, Any]:
    """Streaming chat with tools=[web_search] tool_choice=required.
    Counts delta.tool_calls events. Returns {ok, latency_ms, tool_calls_seen,
    finish_reason, content_chars, error?}.
    """
    url = f'{base_url.rstrip("/")}/chat/completions'
    payload = {
        'model': model,
        'messages': [{'role': 'user', 'content': _TOOL_PROBE_PROMPT}],
        'tools': _PROBE_TOOLS,
        'tool_choice': 'required',
        'max_tokens': 200,
        'stream': True,
    }
    tool_calls_seen = 0
    content_chars = 0
    finish_reason: str | None = None
    t0 = time.perf_counter()
    try:
        async with client.stream(
            'POST', url,
            headers=_auth_headers(api_key),
            json=payload,
            timeout=timeout,
        ) as r:
            if r.status_code != 200:
                body = await r.aread()
                return {
                    'ok': False,
                    'latency_ms': int((time.perf_counter() - t0) * 1000),
                    'status': r.status_code,
                    'tool_calls_seen': 0,
                    'finish_reason': None,
                    'content_chars': 0,
                    'error': body.decode('utf-8', errors='replace')[:300],
                }
            async for raw in r.aiter_lines():
                raw = raw.strip()
                if not raw or raw.startswith(':') or not raw.startswith('data:'):
                    continue
                line = raw[len('data:'):].strip()
                if line == '[DONE]':
                    break
                try:
                    ev = json.loads(line)
                except Exception:
                    continue
                choices = ev.get('choices') or []
                if not choices:
                    continue
                delta = choices[0].get('delta') or {}
                if delta.get('tool_calls'):
                    tool_calls_seen += 1
                if isinstance(delta.get('content'), str):
                    content_chars += len(delta['content'])
                fr = choices[0].get('finish_reason')
                if fr:
                    finish_reason = fr
        latency_ms = int((time.perf_counter() - t0) * 1000)
        return {
            'ok': tool_calls_seen > 0,
            'latency_ms': latency_ms,
            'status': 200,
            'tool_calls_seen': tool_calls_seen,
            'finish_reason': finish_reason,
            'content_chars': content_chars,
            'error': None if tool_calls_seen > 0 else 'no delta.tool_calls in stream (model emitted content fallback or refused tool)',
        }
    except httpx.TimeoutException:
        return {
            'ok': False,
            'latency_ms': int((time.perf_counter() - t0) * 1000),
            'status': 0,
            'tool_calls_seen': tool_calls_seen,
            'finish_reason': finish_reason,
            'content_chars': content_chars,
            'error': f'timeout after {timeout}s',
        }
    except Exception as e:
        return {
            'ok': False,
            'latency_ms': int((time.perf_counter() - t0) * 1000),
            'status': 0,
            'tool_calls_seen': tool_calls_seen,
            'finish_reason': finish_reason,
            'content_chars': content_chars,
            'error': f'{type(e).__name__}: {str(e)[:200]}',
        }


async def _test_one_model(
    sem: asyncio.Semaphore,
    client: httpx.AsyncClient,
    base_url: str,
    api_key: str,
    model: str,
    *,
    chat_timeout: float,
    tool_timeout: float,
    skip_tool_if_chat_fails: bool,
) -> dict[str, Any]:
    async with sem:
        chat_res = await _chat_probe(client, base_url, api_key, model, timeout=chat_timeout)
        tool_res: dict[str, Any] | None = None
        if chat_res['ok'] or not skip_tool_if_chat_fails:
            tool_res = await _tool_probe(client, base_url, api_key, model, timeout=tool_timeout)
    return {
        'model': model,
        'chat_ok': chat_res['ok'],
        'chat_latency_ms': chat_res['latency_ms'],
        'chat_error': chat_res.get('error'),
        'chat_content_preview': chat_res.get('content'),
        'tool_calls_ok': bool(tool_res and tool_res['ok']),
        'tool_latency_ms': tool_res['latency_ms'] if tool_res else None,
        'tool_calls_seen': tool_res['tool_calls_seen'] if tool_res else 0,
        'tool_finish_reason': tool_res.get('finish_reason') if tool_res else None,
        'tool_error': tool_res.get('error') if tool_res else 'skipped (chat failed)',
    }


def _select_models(
    listed: list[dict],
    requested: Iterable[str] | None,
    max_models: int,
) -> list[str]:
    """Pick which models to test."""
    if requested:
        # User-specified list — respect it but still cap + skip patterns.
        cleaned = []
        for m in requested:
            if isinstance(m, str) and m.strip() and not _should_skip_model(m):
                cleaned.append(m.strip())
        return cleaned[:max_models]
    # No request: pick first N non-skip models from /v1/models.
    out = []
    for it in listed:
        mid = it.get('id') if isinstance(it, dict) else None
        if isinstance(mid, str) and not _should_skip_model(mid):
            out.append(mid)
            if len(out) >= max_models:
                break
    return out


async def test_source(
    base_url: str,
    api_key: str,
    *,
    models: Iterable[str] | None = None,
    max_models: int = _DEFAULT_MODEL_CAP,
    max_concurrency: int = 3,
    chat_timeout: float = 30.0,
    tool_timeout: float = 60.0,
    skip_tool_if_chat_fails: bool = True,
) -> dict[str, Any]:
    """Run /v1/models discovery + per-model chat & tool_calls probes.

    Returns:
      {
        models_listed: int,
        models_tested: int,
        list_models_ok: bool,
        list_models_error: str | None,
        results: [{model, chat_ok, chat_latency_ms, chat_error, ...,
                   tool_calls_ok, tool_calls_seen, tool_finish_reason, tool_error}],
        summary: {chat_ok_count, tool_calls_ok_count, recommended_models: [str]}
      }
    """
    if not isinstance(base_url, str) or not base_url.startswith(('http://', 'https://')):
        return {
            'list_models_ok': False,
            'list_models_error': 'baseUrl must start with http:// or https://',
            'models_listed': 0, 'models_tested': 0, 'results': [],
            'summary': {'chat_ok_count': 0, 'tool_calls_ok_count': 0, 'recommended_models': []},
        }
    if not isinstance(api_key, str) or not api_key.strip():
        return {
            'list_models_ok': False,
            'list_models_error': 'apiKey is required',
            'models_listed': 0, 'models_tested': 0, 'results': [],
            'summary': {'chat_ok_count': 0, 'tool_calls_ok_count': 0, 'recommended_models': []},
        }
    if max_models > _HARD_MODEL_CAP:
        max_models = _HARD_MODEL_CAP

    listing = await list_models(base_url, api_key)
    targets = _select_models(listing.get('models') or [], models, max_models)

    if not targets:
        return {
            'list_models_ok': listing['ok'],
            'list_models_error': listing.get('error'),
            'models_listed': len(listing.get('models') or []),
            'models_tested': 0,
            'results': [],
            'summary': {'chat_ok_count': 0, 'tool_calls_ok_count': 0, 'recommended_models': []},
        }

    sem = asyncio.Semaphore(max(1, int(max_concurrency)))
    async with httpx.AsyncClient() as client:
        coros = [
            _test_one_model(
                sem, client, base_url, api_key, m,
                chat_timeout=chat_timeout,
                tool_timeout=tool_timeout,
                skip_tool_if_chat_fails=skip_tool_if_chat_fails,
            )
            for m in targets
        ]
        results = await asyncio.gather(*coros, return_exceptions=False)

    chat_ok = sum(1 for r in results if r['chat_ok'])
    tool_ok = sum(1 for r in results if r['tool_calls_ok'])
    # Recommend models in order: tool_calls_ok first (sorted by tool_latency),
    # then chat_ok-only (sorted by chat_latency).
    tool_winners = sorted(
        (r for r in results if r['tool_calls_ok']),
        key=lambda r: (r['tool_latency_ms'] or 999999),
    )
    chat_only = sorted(
        (r for r in results if r['chat_ok'] and not r['tool_calls_ok']),
        key=lambda r: (r['chat_latency_ms'] or 999999),
    )
    recommended = [r['model'] for r in tool_winners] + [r['model'] for r in chat_only]

    return {
        'list_models_ok': listing['ok'],
        'list_models_error': listing.get('error'),
        'models_listed': len(listing.get('models') or []),
        'models_tested': len(results),
        'results': results,
        'summary': {
            'chat_ok_count': chat_ok,
            'tool_calls_ok_count': tool_ok,
            'recommended_models': recommended,
        },
    }
