"""Per-job 事件广播器.

后台 generation job 跑在 Node subprocess 里, 一份 stdout 进来要复制到 N 个
SSE 订阅者(用户多 tab 同看一个 job, 或者 ResultView + HistoryView 同时订阅).
job_runner 写进来一次, 这里 fan-out 到所有订阅 queue.

设计原则:
  - 弱引用不可行 (queue 是匿名对象, 直接持强引用), 所以订阅者**必须** unsubscribe
    退出时. SSE handler 用 try/finally 兜底
  - 队列容量 64 — SSE 客户端读取慢时丢老事件 (publish 用 put_nowait + QueueFull
    时直接丢, 不阻塞 runner)
  - 完成事件 ('done' / 'error' / 'cancelled') 同步发"snapshot"标记, 让晚到的订阅者
    能从最近一次 snapshot 重建状态
"""
import asyncio
from collections import defaultdict
from typing import Any


# job_id (int) → set of subscriber queues
_subscribers: dict[int, set[asyncio.Queue]] = defaultdict(set)
# Lock 保护 _subscribers 字典(asyncio 单线程其实不严格需要, 但子任务并发
# subscribe/unsubscribe 时仍然有 race — set.add/discard 不原子). 用 asyncio.Lock
# 简单稳妥, 不在热路径(subscribe 只在 SSE 连接握手时调一次).
_lock = asyncio.Lock()


async def subscribe(job_id: int) -> asyncio.Queue:
    """订阅一个 job 的事件流. 返回的 Queue 由调用方 .get() 取事件.

    调用方必须在结束(SSE 断开 / 客户端关闭)时调 unsubscribe(job_id, queue),
    否则 _subscribers 里会有泄漏 queue, runner publish 时一直 put 到没人 get
    的 queue 里直到容量上限然后 silently 丢事件.
    """
    q: asyncio.Queue = asyncio.Queue(maxsize=64)
    async with _lock:
        _subscribers[job_id].add(q)
    return q


async def unsubscribe(job_id: int, queue: asyncio.Queue) -> None:
    """从 job 的订阅者集合里移除 queue. 幂等安全."""
    async with _lock:
        subs = _subscribers.get(job_id)
        if subs is None:
            return
        subs.discard(queue)
        if not subs:
            del _subscribers[job_id]


def publish(job_id: int, event: dict[str, Any]) -> None:
    """向 job 的所有订阅者推送一个事件. 同步函数(非 async), 在 runner 的 stdout
    解析循环里随手调用即可, 不阻塞.

    队列满时 put_nowait 抛 QueueFull — 这里 swallow, 因为该订阅者已经积压
    64 个事件没读, 多丢一个不要紧 (反正客户端已经跟不上了).
    """
    subs = _subscribers.get(job_id)
    if not subs:
        return
    # 复制一份避免迭代中其他协程 unsubscribe 修改集合
    for q in list(subs):
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            # 客户端读取过慢 — 老事件已经堆 64 个, 丢这条事件而非阻塞 runner
            pass
        except Exception:
            # 任何其他异常都不让 runner 挂掉(比如 queue 已被 GC 等罕见 case)
            pass


def subscriber_count(job_id: int) -> int:
    """运维 / debug 用 — 看某个 job 当前有几个 SSE 订阅者."""
    return len(_subscribers.get(job_id, ()))
