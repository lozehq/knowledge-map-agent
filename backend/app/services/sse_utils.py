"""SSE (Server-Sent Events) 工具函数.

为什么需要 heartbeat_wrap:
  长 LLM 推理 (DeepSeek-R1 / o1-style "thinking") 经常 60-120 秒不输出 token.
  Nginx proxy_read_timeout / AWS ALB idle timeout / Cloudflare 默认都是 60-100s,
  超时后中间代理切断连接, 客户端拿到截断流, 表现为"loading 转圈但没结果".

  本模块提供一个通用的"空闲注入心跳"包装器, 等待 __anext__ 的同时定时输出心跳,
  检测真实的空闲 (区别于 jobs.py 里 queue.get() 的 pull 模式), 适用于 chat.py
  和 proxy.py 这种从上游 push yield 转发的 generator.

  SSE comment frame ': xxx\n\n' 是 W3C SSE spec 明确定义的"客户端必须忽略"的帧,
  浏览器看不见但中间代理看到字节流就不会触发 idle timeout.
"""
from __future__ import annotations

import asyncio
import json
from typing import Any
from typing import AsyncGenerator, AsyncIterator


_HEARTBEAT_FRAME = b': keep-alive\n\n'
_DEFAULT_INTERVAL_SEC = 15.0


def encode_sse_event(payload: dict[str, Any]) -> bytes:
    """Encode one JSON payload as a standard SSE data frame."""
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode('utf-8')


def encode_sse_comment(text: str = 'keep-alive') -> bytes:
    """Encode an SSE comment frame for heartbeat/keepalive traffic."""
    safe = str(text or 'keep-alive').replace('\r', ' ').replace('\n', ' ')
    return f': {safe}\n\n'.encode('utf-8')


async def heartbeat_wrap(
    gen: AsyncIterator[bytes],
    interval: float = _DEFAULT_INTERVAL_SEC,
) -> AsyncGenerator[bytes, None]:
    """Wrap an SSE byte generator: yield a comment frame every `interval` seconds of idle time.

    实现细节:
      用独立 task 等待 __anext__. 上游 yield 间隔 < interval 时正常透传;
      间隔 >= interval 时先输出心跳, 但不取消正在执行的上游 generator.
      上游 StopAsyncIteration (generator 自然结束) 触发 return, 不再发心跳.

    错误传播:
      上游 generator 内部 raise 的异常, 经 __anext__ 透传出来, 这里**不吞**.
      让上游 (chat.py / proxy.py) 自己的 try/except 处理, 保持原有错误语义.

    取消传播:
      asyncio.CancelledError 是 BaseException 子类, wait_for 会原样抛出,
      不会被 TimeoutError 分支误吞 (TimeoutError 是 Exception 子类).
    """
    it = gen.__aiter__()
    pending = None
    while True:
        if pending is None:
            pending = asyncio.create_task(it.__anext__())
        try:
            done, _ = await asyncio.wait({pending}, timeout=interval)
        except asyncio.CancelledError:
            pending.cancel()
            raise

        if not done:
            yield _HEARTBEAT_FRAME
            continue

        try:
            chunk = pending.result()
        except StopAsyncIteration:
            return
        finally:
            pending = None
        yield chunk


__all__ = ['encode_sse_comment', 'encode_sse_event', 'heartbeat_wrap']
