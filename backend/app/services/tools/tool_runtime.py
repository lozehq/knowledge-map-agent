import asyncio
import hashlib
import json
import sys
import time
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable

from sqlalchemy import select

from ...database import async_session
from ...models.generation_runtime import GenerationTraceEvent
from ...models.tool_health import ToolHealth, ToolResultCache
from .registry import execute_tool

ExecuteFn = Callable[[str, dict | str, dict | None], Awaitable[dict]]
SleepFn = Callable[[float], Awaitable[Any]]

_TRANSIENT_MARKERS = (
    'timeout', 'timed out', 'connecterror', 'connect error', 'connection',
    'fetch failed', 'network', '502', '503', '504', 'bad gateway',
    'service unavailable', 'gateway', 'temporarily', 'try again later',
    '上游', '网关', '超时', '连接失败', '网络', '暂时不可用', '稍后',
)

_NON_RETRYABLE_MARKERS = (
    '参数错误', '参数 json 解析失败', 'unexpected keyword argument',
    'missing required', 'unknown tool', '未知工具', '权限不足', 'forbidden',
    '403', '401', 'unauthorized', 'ssrf', 'blocked internal',
)

_STATE: dict[str, dict[str, float | int]] = {}


def reset_tool_runtime_state() -> None:
    _STATE.clear()


async def reset_tool_runtime_state_with_db(*, tool_names: list[str] | None = None) -> None:
    """R10c (2026-05-08): 测试专用 — 同时清内存 _STATE + DB ToolHealth/ToolResultCache 残留.

    背景: ``reset_tool_runtime_state`` 只清内存, 但 ``execute_tool_robust`` 入口
    第一件事就是 ``_is_persisted_circuit_open`` 查 DB ToolHealth.circuit_status,
    若上一轮测试触发熔断写了 'open' 状态, 后续测试即使 reset 内存仍走熔断分支
    返回 ``attempts=0`` (典型现象: ``_run_retry_inner_business_failure_then_succeeds``
    跑完 ``_run_circuit_breaker`` 之后失败).

    生产代码不调用此函数, 仅供 test fixture 用于完整重置副作用. 默认清所有
    ToolHealth 行 + 所有 ToolResultCache 行; 传 tool_names 时仅清这些工具.
    """
    _STATE.clear()
    try:
        async with async_session() as db:
            if tool_names:
                await db.execute(
                    ToolHealth.__table__.delete().where(ToolHealth.tool_name.in_(tool_names))
                )
                await db.execute(
                    ToolResultCache.__table__.delete().where(ToolResultCache.tool_name.in_(tool_names))
                )
            else:
                await db.execute(ToolHealth.__table__.delete())
                await db.execute(ToolResultCache.__table__.delete())
            await db.commit()
    except Exception:
        # 测试环境 DB 不存在 / 没建表也不阻断, 继续往下让测试自己处理
        pass


def _now() -> float:
    return time.time()


def _state_for(name: str) -> dict[str, float | int]:
    return _STATE.setdefault(name, {'failures': 0, 'opened_until': 0.0})


def _ctx_job_id(ctx: dict | None) -> int | None:
    try:
        job_id = int((ctx or {}).get('job_id') or 0)
        return job_id if job_id > 0 else None
    except (TypeError, ValueError):
        return None


def _print_runtime_log(event: str, **fields) -> None:
    payload = {
        'event': event,
        **fields,
    }
    print(f'[tool_runtime] {json.dumps(payload, ensure_ascii=False, default=str)}', file=sys.stderr, flush=True)


async def _record_runtime_trace(ctx: dict | None, *, event: str, tool_name: str, status: str, latency_ms: int | None = None, message: str = '', meta: dict | None = None) -> None:
    job_id = _ctx_job_id(ctx)
    if not job_id:
        return
    try:
        async with async_session() as db:
            db.add(GenerationTraceEvent(
                job_id=job_id,
                phase='tool_runtime',
                agent_id=str((ctx or {}).get('agent_id') or 'tool_runtime')[:80],
                span_type='tool_runtime',
                name=event[:120],
                status=status[:24],
                tool_name=tool_name[:80],
                latency_ms=latency_ms,
                message=str(message or '')[:500],
                meta_json=json.dumps(meta or {}, ensure_ascii=False, default=str)[:20_000],
            ))
            await db.commit()
    except Exception as exc:
        _print_runtime_log('trace_write_failed', tool=tool_name, job_id=job_id, error=f'{type(exc).__name__}: {str(exc)[:160]}')


def _is_non_retryable_error(error: str) -> bool:
    text = str(error or '').lower()
    raw = str(error or '')
    return any(marker in text for marker in _NON_RETRYABLE_MARKERS) or any(marker in raw for marker in ('参数错误', '未知工具', '权限不足'))


def _is_transient_error(error: str) -> bool:
    text = str(error or '').lower()
    raw = str(error or '')
    if _is_non_retryable_error(error):
        return False
    return any(marker in text for marker in _TRANSIENT_MARKERS) or any(marker in raw for marker in ('上游', '网关', '超时', '连接失败', '网络'))


def _result_error(result: dict) -> str:
    if not isinstance(result, dict):
        return ''
    error = result.get('error')
    if error:
        return str(error)
    inner = result.get('result')
    if isinstance(inner, dict) and inner.get('error'):
        return str(inner.get('error'))
    return ''


def _args_hash(args: dict | str) -> tuple[str, str]:
    if isinstance(args, str):
        args_json = args
    else:
        args_json = json.dumps(args or {}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(args_json.encode('utf-8')).hexdigest(), args_json


def _is_success(result: dict) -> bool:
    if not isinstance(result, dict) or not result.get('ok'):
        return False
    inner = result.get('result')
    if isinstance(inner, dict) and inner.get('ok') is False:
        return False
    return True


def _with_runtime_meta(result: dict, *, attempts: int, retried: bool, transient: bool, circuit_open: bool = False) -> dict:
    if not isinstance(result, dict):
        result = {'ok': False, 'error': '工具返回格式异常'}
    stale = bool(result.get('_stale_cache', False))
    public_result = {k: v for k, v in result.items() if k != '_stale_cache'}
    return {
        **public_result,
        '_tool_runtime': {
            'attempts': attempts,
            'retried': retried,
            'transient': transient,
            'circuitOpen': circuit_open,
            'stale': stale,
        },
    }


async def _record_tool_success(name: str, args: dict | str, result: dict, latency_ms: int) -> None:
    try:
        key, args_json = _args_hash(args)
        result_json = json.dumps(result, ensure_ascii=False, default=str)
        now = datetime.now()
        async with async_session() as db:
            health = (await db.execute(select(ToolHealth).where(ToolHealth.tool_name == name))).scalar_one_or_none()
            if health is None:
                health = ToolHealth(tool_name=name)
                db.add(health)
            prev_success = int(health.success_count or 0)
            health.success_count = prev_success + 1
            health.consecutive_failures = 0
            health.circuit_status = 'closed'
            health.opened_until = None
            health.last_success_at = now
            health.last_error = ''
            total = max(1, int(health.success_count or 0) + int(health.failure_count or 0))
            health.success_rate = int(round((int(health.success_count or 0) / total) * 100))
            health.avg_latency_ms = latency_ms if prev_success == 0 else int(((health.avg_latency_ms or 0) * prev_success + latency_ms) / (prev_success + 1))

            cache = (await db.execute(
                select(ToolResultCache).where(
                    ToolResultCache.tool_name == name,
                    ToolResultCache.args_hash == key,
                )
            )).scalar_one_or_none()
            if cache is None:
                cache = ToolResultCache(tool_name=name, args_hash=key, args_json=args_json)
                db.add(cache)
                cache.success_count = 1
            else:
                cache.success_count = int(cache.success_count or 0) + 1
            cache.result_json = result_json
            cache.updated_at = now
            await db.commit()
    except Exception:
        return


async def _record_tool_failure(name: str, error: str, latency_ms: int, *, transient: bool, failure_threshold: int, open_seconds: float) -> None:
    try:
        now = datetime.now()
        opened_until = None
        async with async_session() as db:
            health = (await db.execute(select(ToolHealth).where(ToolHealth.tool_name == name))).scalar_one_or_none()
            if health is None:
                health = ToolHealth(tool_name=name)
                db.add(health)
            health.failure_count = int(health.failure_count or 0) + 1
            health.consecutive_failures = int(health.consecutive_failures or 0) + 1 if transient else 0
            health.last_failure_at = now
            health.last_error = str(error or '')[:500]
            total = max(1, int(health.success_count or 0) + int(health.failure_count or 0))
            health.success_rate = int(round((int(health.success_count or 0) / total) * 100))
            prev_total = max(1, int(health.success_count or 0) + int(health.failure_count or 0))
            health.avg_latency_ms = latency_ms if not health.avg_latency_ms else int(((health.avg_latency_ms or 0) * (prev_total - 1) + latency_ms) / prev_total)
            if transient and health.consecutive_failures >= int(failure_threshold or 1):
                opened_until = now + timedelta(seconds=max(1.0, float(open_seconds or 1.0)))
                health.circuit_status = 'open'
                health.opened_until = opened_until
            elif health.circuit_status != 'open':
                health.circuit_status = 'closed'
            await db.commit()
    except Exception:
        return


async def _get_stale_success(name: str, args: dict | str) -> dict | None:
    try:
        key, _args_json = _args_hash(args)
        now = datetime.now()
        async with async_session() as db:
            cache = (await db.execute(
                select(ToolResultCache).where(
                    ToolResultCache.tool_name == name,
                    ToolResultCache.args_hash == key,
                )
            )).scalar_one_or_none()
            if cache is None:
                return None
            cache.last_used_at = now
            await db.commit()
            payload = json.loads(cache.result_json or '{}')
            if isinstance(payload, dict):
                payload['_stale_cache'] = True
                return payload
    except Exception:
        return None
    return None


async def _is_persisted_circuit_open(name: str) -> bool:
    try:
        now = datetime.now()
        async with async_session() as db:
            health = (await db.execute(select(ToolHealth).where(ToolHealth.tool_name == name))).scalar_one_or_none()
            if health is None:
                return False
            if health.circuit_status == 'open' and health.opened_until and health.opened_until > now:
                return True
            if health.circuit_status == 'open':
                health.circuit_status = 'half_open'
                await db.commit()
    except Exception:
        return False
    return False


async def execute_tool_robust(
    name: str,
    args: dict | str,
    ctx: dict | None = None,
    *,
    execute_fn: ExecuteFn = execute_tool,
    sleep_fn: SleepFn = asyncio.sleep,
    max_attempts: int = 3,
    base_delay: float = 0.35,
    failure_threshold: int = 4,
    open_seconds: float = 60.0,
) -> dict:
    started = time.perf_counter()
    job_id = _ctx_job_id(ctx)
    state = _state_for(name)
    if float(state.get('opened_until') or 0) > _now() or await _is_persisted_circuit_open(name):
        stale = await _get_stale_success(name, args)
        if stale:
            _print_runtime_log('stale_cache_hit', tool=name, job_id=job_id, circuit_open=True)
            await _record_runtime_trace(ctx, event='stale_cache_hit', tool_name=name, status='degraded', latency_ms=0, meta={'circuitOpen': True})
            return _with_runtime_meta(
                stale,
                attempts=0,
                retried=False,
                transient=True,
                circuit_open=True,
            )
        _print_runtime_log('circuit_open', tool=name, job_id=job_id, stale=False)
        await _record_runtime_trace(ctx, event='circuit_open', tool_name=name, status='degraded', latency_ms=0, message='tool circuit is open')
        return _with_runtime_meta(
            {'ok': False, 'error': f'工具 {name} 暂时熔断, 请改用备用工具或稍后重试'},
            attempts=0,
            retried=False,
            transient=True,
            circuit_open=True,
        )

    attempts_allowed = max(1, int(max_attempts or 1))
    last_result: dict = {'ok': False, 'error': '工具未执行'}
    last_transient = False

    for attempt in range(1, attempts_allowed + 1):
        try:
            result = await execute_fn(name, args, ctx=ctx)
        except TypeError:
            result = await execute_fn(name, args, ctx)
        except Exception as exc:
            result = {'ok': False, 'error': f'{type(exc).__name__}: {str(exc)[:200]}'}

        if not isinstance(result, dict):
            result = {'ok': False, 'error': '工具返回格式异常'}

        if _is_success(result):
            state['failures'] = 0
            state['opened_until'] = 0.0
            latency_ms = int((time.perf_counter() - started) * 1000)
            await _record_tool_success(name, args, result, latency_ms)
            _print_runtime_log('success', tool=name, job_id=job_id, attempts=attempt, retried=attempt > 1, latency_ms=latency_ms)
            await _record_runtime_trace(ctx, event='success', tool_name=name, status='ok', latency_ms=latency_ms, meta={'attempts': attempt, 'retried': attempt > 1})
            return _with_runtime_meta(
                result,
                attempts=attempt,
                retried=attempt > 1,
                transient=last_transient,
            )

        last_result = result
        error = _result_error(result)
        last_transient = _is_transient_error(error)
        if not last_transient or attempt >= attempts_allowed:
            break
        _print_runtime_log('retry', tool=name, job_id=job_id, attempt=attempt, next_attempt=attempt + 1, error=error[:200])
        await _record_runtime_trace(ctx, event='retry', tool_name=name, status='retry', latency_ms=int((time.perf_counter() - started) * 1000), message=error, meta={'attempt': attempt, 'nextAttempt': attempt + 1})
        await sleep_fn(base_delay * (2 ** (attempt - 1)))

    if last_transient:
        failures = int(state.get('failures') or 0) + 1
        state['failures'] = failures
        if failures >= int(failure_threshold or 1):
            state['opened_until'] = _now() + max(1.0, float(open_seconds or 1.0))
            _print_runtime_log('circuit_opened', tool=name, job_id=job_id, failures=failures, open_seconds=open_seconds)
            await _record_runtime_trace(ctx, event='circuit_opened', tool_name=name, status='degraded', latency_ms=int((time.perf_counter() - started) * 1000), message=error, meta={'failures': failures, 'openSeconds': open_seconds})
    else:
        state['failures'] = 0

    error = _result_error(last_result)
    await _record_tool_failure(
        name,
        error,
        int((time.perf_counter() - started) * 1000),
        transient=last_transient,
        failure_threshold=failure_threshold,
        open_seconds=open_seconds,
    )
    if last_transient:
        stale = await _get_stale_success(name, args)
        if stale:
            _print_runtime_log('stale_cache_hit', tool=name, job_id=job_id, attempts=attempt, error=error[:200])
            await _record_runtime_trace(ctx, event='stale_cache_hit', tool_name=name, status='degraded', latency_ms=int((time.perf_counter() - started) * 1000), message=error, meta={'attempts': attempt})
            return _with_runtime_meta(
                stale,
                attempts=attempt,
                retried=attempt > 1,
                transient=True,
            )

    _print_runtime_log('failure', tool=name, job_id=job_id, attempts=attempt, transient=last_transient, error=error[:200])
    await _record_runtime_trace(ctx, event='failure', tool_name=name, status='error' if not last_transient else 'degraded', latency_ms=int((time.perf_counter() - started) * 1000), message=error, meta={'attempts': attempt, 'transient': last_transient})
    return _with_runtime_meta(
        last_result,
        attempts=attempt,
        retried=attempt > 1,
        transient=last_transient,
    )
