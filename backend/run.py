import asyncio
import os
import uvicorn
from dotenv import load_dotenv

# 在下方 os.getenv('PORT' / 'UVICORN_RELOAD') 读取之前加载 .env。
# (app/config.py 也调用 load_dotenv, 但那是 uvicorn.run 触发 import app.main
# 之后才执行的, 来不及覆盖此文件入口期已读到的默认值。)
load_dotenv()

IS_WINDOWS = os.name == 'nt'
if IS_WINDOWS:
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

# P2 fix per 2026-04 audit: reload=True 在生产 PM2 下会跟 PM2 自己的 watch 双触发
# (即使 ecosystem.config.js 里 watch:false,uvicorn 自己的 reloader 还会因为
# `WatchFiles detected changes` 抖动)。
# 默认关闭 (生产);本地开发想热重载: `UVICORN_RELOAD=1 python run.py`。
RELOAD = (not IS_WINDOWS) and os.getenv('UVICORN_RELOAD', '0') == '1'
PORT = int(os.getenv('PORT', '8091'))

if __name__ == '__main__':
    uvicorn.run('app.main:app', host='0.0.0.0', port=PORT, reload=RELOAD, log_level='info', loop='asyncio')
