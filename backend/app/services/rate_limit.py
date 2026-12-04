"""2026-05-08 P0 fix (Bug #4): 集中管理 slowapi Limiter 实例.

为什么单独一个 module 而不是放在 main.py:
  各 router 用 @limiter.limit('5/minute') 装饰器需要 import limiter.
  如果 limiter 在 main.py, router 就反向 import main, 触发循环 import
  (main.py 已经 import 各 router 注册路由). 单独一个 service module 打破循环.

为什么默认 IP-based 而不是 user-based:
  slowapi 装饰器在 dependencies 解析前就 check rate limit, 拿不到已认证 user.
  要 user-based 需要在中间件层提前解 JWT 写 request.state, 成本高.
  对于内部工具 (单进程 PM2 部署, 同公司 NAT 出口 IP), IP 限流足够:
    - 防止单个客户端暴力 / 脚本失控
    - 防止恶意 token 泄漏后被薅
    - 同 NAT 后多人正常使用不会触发 (limit 设得相对宽松)

storage 设计:
  - 单进程部署 (当前): in-memory (sliding window), 零依赖
  - 多实例部署 (未来): 设 KM_RATELIMIT_REDIS_URL 切 Redis,
    避免不同 worker 限流独立计数.
"""
import os
from pathlib import Path
from slowapi import Limiter
from slowapi.util import get_remote_address


_REDIS_URL = os.getenv('KM_RATELIMIT_REDIS_URL', '').strip()
_storage_uri = _REDIS_URL or 'memory://'
_CONFIG_FILE = Path(__file__).with_name('slowapi.env')


# 单例 limiter — 所有 router 共享.
# default_limits=[] 表示不设全局默认, 只有显式 @limiter.limit(...) 的端点才被保护.
# 这避免误伤 /api/sources 这类只读端点 (本来高频, 误限流会导致 UI 闪烁).
limiter = Limiter(
    key_func=get_remote_address,
    storage_uri=_storage_uri,
    default_limits=[],
    config_filename=str(_CONFIG_FILE),
)


__all__ = ['limiter']
