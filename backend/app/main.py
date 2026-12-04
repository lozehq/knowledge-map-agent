import asyncio  # 2026-05-08 P0 fix: lifespan 用 await asyncio.sleep, 不再阻塞 event loop
import sys  # P2 fix per 2026-04 audit: 用于 stderr 紧急告警
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.middleware.cors import CORSMiddleware
from .database import init_db, async_session
from .config import ADMIN_USER, ADMIN_PASS, DIST_DIR, STATIC_DIR, IS_PRODUCTION
from .services.auth_service import get_user_by_name, create_user
from .services import mcp_bridge
from .services import job_runner
from .services.observability import init_otel  # 2026-05-08 Phase E3
from .routers import auth, proxy, generations, chat, skills, jobs, kb, tools, evidence, sources, ops, admin, me, policies
from .models import kb as _kb_models  # Ensure tables are registered
from .models import evidence as _evidence_models  # R3++ (2026-04-27): Two-Phase corpus 表
from .models import generation_runtime as _generation_runtime_models
from .models import tool_execution as _tool_execution_models

# P2 fix per 2026-04 audit: 启动期检测 ADMIN_PASS 是否仍是 dev 默认值。
# 这里硬编码默认值跟 config.py 里的 os.getenv 第二参数一致,任何修改两边都要同步。
_ADMIN_PASS_DEV_DEFAULT = 'admin888'


@asynccontextmanager
async def lifespan(app: FastAPI):
    await init_db()
    async with async_session() as db:
        existing = await get_user_by_name(db, ADMIN_USER)
        if not existing:
            await create_user(db, ADMIN_USER, ADMIN_PASS, role='admin')
            print(f'[INIT] Admin user "{ADMIN_USER}" created')
        else:
            print(f'[INIT] Admin user "{ADMIN_USER}" exists')
    # P2 fix per 2026-04 audit: 弱口令告警。如果 .env 漏配 ADMIN_PASS,这里能让运维
    # 在 pm2 logs 里立刻看到 [CRITICAL],并通过 3 秒延迟阻止"自动重启 → 没人看日志 →
    # 默认账号一直裸奔"的链路。
    # 2026-05-08 P0 fix (Bug #1): 原来用 time.sleep(3) 会阻塞整个 event loop 3 秒,
    # 期间 PM2/k8s healthcheck 与所有协程冻结。改 await asyncio.sleep,
    # 单独阻塞 lifespan 协程, 其他协程 (健康检查 / 后台 worker) 继续运行。
    if ADMIN_PASS == _ADMIN_PASS_DEV_DEFAULT:
        print(
            '[CRITICAL] Using default admin password — change before production!',
            file=sys.stderr,
            flush=True,
        )
        await asyncio.sleep(3)
    print(f'[INIT] Dist dir: {DIST_DIR}')
    # R3++ (2026-04-26 续): 后台异步生成任务 — pm2 重启会留下一批 status='running'
    # 的遗孤记录, 在 init_db 之后立刻清账, 避免 UI 上一直显示"进行中"假象.
    try:
        await job_runner.mark_orphan_running_as_failed()
    except Exception as e:
        print(f'[INIT] orphan job cleanup failed (non-fatal): {e}')
    # Discover MCP tools in background — never block startup if MCP is slow/down
    try:
        await mcp_bridge.refresh_mcp_tools()
    except Exception as e:
        print(f'[INIT] MCP bridge discovery failed (non-fatal): {e}')
    yield

app = FastAPI(title='新视界Agent API', version='2.0', lifespan=lifespan)

# 2026-05-08 Phase E3: OpenTelemetry init.
# KM_OTEL_ENABLED=1 才启用. 默认关闭, 老部署升级不影响.
# 必须在 add_middleware / include_router 之前调用, 让 instrumentation 包到所有 route.
init_otel(app)


# 2026-05-08 P0 fix (Bug #4): 接入 slowapi rate limiter.
# 中间件注册时机: 必须在 router 注册前 (router 装饰器引用 app.state.limiter).
# 异常处理: RateLimitExceeded 走专用 handler, 返回 429 + Retry-After header.
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from slowapi import _rate_limit_exceeded_handler
from .services.rate_limit import limiter as _km_limiter

app.state.limiter = _km_limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIMiddleware)

# CORS origins: read from .env (CORS_ORIGINS=comma,separated) with a sane
# default that covers the two actual deployment modes — IP:port direct and
# same-origin served via nginx + domain. We deliberately DO NOT use the
# `['*']` wildcard: it's fine only while allow_credentials is False, but
# becomes a cross-origin token-leak hazard the moment credentialed cookies
# are enabled. Set CORS_ORIGINS='*' explicitly if you really want to widen.
import os as _os
_origins_env = _os.getenv('CORS_ORIGINS', '').strip()
if _origins_env == '*':
    _origins: list[str] = ['*']
elif _origins_env:
    _origins = [o.strip().rstrip('/') for o in _origins_env.split(',') if o.strip()]
else:
    _origins = [
        'http://localhost:8091', 'http://127.0.0.1:8091',
        'http://localhost:5173', 'http://127.0.0.1:5173',  # Vite dev
    ]

# 2026-05-08 Phase D (Bug #6): allow_credentials=True 让浏览器发 refresh cookie.
# CORS spec 禁止 credentials=True 配 origins=['*'], 所以这里严格白名单.
# 用户 .env 写 CORS_ORIGINS='*' 时降级到 credentials=False (老兼容行为).
_credentials_safe = _origins != ['*']
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_origin_regex=None if not _credentials_safe else r'^http://(?:localhost|127\.0\.0\.1):\d+$',
    allow_credentials=_credentials_safe,
    allow_methods=['*'],
    allow_headers=['*'],
)

app.include_router(auth.router)
app.include_router(proxy.router)
app.include_router(generations.router)
# R3++ (2026-04-26): 公开分享链接路由 — 不挂 get_current_user, 任何人持
# unguessable token 都能拿 HTML. 见 routers/generations.py:public_router.
app.include_router(generations.public_router)
app.include_router(chat.router)
app.include_router(skills.router)
# R3++ (2026-04-26 续): 后台异步生成任务路由 (4 个 endpoint).
# 注意: jobs.router 自带 prefix='/api/jobs', 这里**不能**再传 prefix=, 否则
# fastapi 会拼成 /api/jobs/api/jobs (实测 P0 fix 2026-04-26: 真实路径变 404).
app.include_router(jobs.router)
# R3++ (2026-04-27): 联网工具 endpoint (POST /api/tools/execute, GET /api/tools/schemas).
# tools.router 自带 prefix='/api/tools', 不要再传 prefix= (同 jobs 的 P0 fix 教训).
app.include_router(tools.router)
# R3++ (2026-04-27): Two-Phase Pipeline corpus endpoint (GET /api/evidence/:jobId).
# 自带 prefix='/api/evidence', 同样不再传 prefix=.
app.include_router(evidence.router)
# 2026-05-02: 内置源探测 (POST /api/sources/test, /list-models, GET /configured) — admin-only.
# sources.router 自带 prefix='/api/sources', 不要再传 prefix= (同 jobs/tools/evidence 教训).
app.include_router(sources.router)
app.include_router(ops.router)
app.include_router(kb.router, prefix='/api/kb', tags=['KnowledgeBase'])
app.include_router(policies.router)

# 2026-05-13: 用户系统 — admin 管理后台 (/api/admin/*) + 自助 (/api/me/*)
# admin.router 自带 prefix='/api/admin', me.router 自带 prefix='/api/me',
# 跟 jobs/tools/evidence/sources 一样不再传 prefix= (避免双前缀 P0)。
app.include_router(admin.router)
app.include_router(me.router)


# 2026-05-08 P1 fix (Bug #7): OWASP 推荐的安全响应头.
# 设计权衡:
#   - X-Frame-Options: SAMEORIGIN (不是 DENY) — ResultView/ShareView 内部
#     用 iframe srcdoc 渲染生成的 HTML, 同源不受限; 跨源被禁止防钓鱼站点
#     iframe 嵌入 SharePage 做点击劫持。
#   - HSTS: 仅生产开启。CTF lab/dev 走 http, HSTS 会让浏览器锁定 https
#     导致本地访问失败。
#   - CSP: 这里不加 — CSP 必须根据实际 inline script / 图片白名单仔细
#     调试, 配错 = 整页白屏。CSP 留 P3 后续独立 task 配置。
#   - 用 setdefault 而不是 = : 不覆盖路由层主动设置的 header (如 SSE 的
#     X-Accel-Buffering, 或 share 路由可能想覆盖 X-Frame-Options)。
@app.middleware('http')
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault('X-Content-Type-Options', 'nosniff')
    response.headers.setdefault('X-Frame-Options', 'SAMEORIGIN')
    response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')
    response.headers.setdefault('Permissions-Policy', 'geolocation=(), microphone=(), camera=()')
    if IS_PRODUCTION:
        response.headers.setdefault(
            'Strict-Transport-Security',
            'max-age=31536000; includeSubDomains'
        )
    return response


@app.middleware('http')
async def cache_headers(request: Request, call_next):
    """Force browsers to revalidate HTML entry points while letting hashed
    assets (JS/CSS/image in /dist/assets/) stay cacheable for 1 year.

    Without this, Chrome keeps serving a stale index.html that references
    chunk hashes no longer on disk, producing 404 for *.css/*.js files."""
    response = await call_next(request)
    path = request.url.path
    # R3++ (2026-04-26): /dist/* 静态资源开放 CORS — 用户在微信内置浏览器 / Chrome 扩展沙箱 /
    # iframe sandbox 等 origin=null 的场景打开 SPA 时, 默认 CORSMiddleware 只允许 .env 里
    # 配置的 origin, null 不匹配 → 浏览器拦下整个 .js/.css bundle, 页面白屏。前端 bundle
    # 都是公开静态资源(没敏感信息, 没鉴权 cookie), 加 ACAO:* 安全无副作用。
    # 路径必须 startswith('/dist/') 才加, 不影响 /api/* 的精确 origin 校验.
    # R3++ (2026-04-27): /static/* 同样开 CORS — iframe srcdoc 加载 woff2 字体时, srcdoc 的
    # origin 是 null, 默认 cross-origin font 请求需要 ACAO:*, 否则 Chrome 拦截字体并报
    # "Access to font ... has been blocked by CORS policy"。字体也是公开资源, 安全等价于 /dist/。
    if path.startswith('/dist/') or path.startswith('/static/'):
        response.headers['Access-Control-Allow-Origin'] = '*'
    # /static/fonts/*.woff2 是按 SHA 命名的不可变文件(fontsource 包内置版本号),
    # 跟 dist hashed asset 同等可缓存,1 年 immutable。
    if path.startswith('/static/fonts/'):
        response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    # Hashed chunks (immutable by content hash): cache aggressively
    if path.startswith('/dist/assets/'):
        response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    # Entry HTML files: always revalidate
    elif path.endswith('.html') or path.endswith('/') or path == '/dist':
        response.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'
    return response


@app.get('/')
async def _root_redirect():
    """Landing URL → SPA entry. Everything under /dist/ is served by StaticFiles.
    Having an explicit root route ALSO prevents StaticFiles from accidentally
    serving anything outside of DIST_DIR if a future regression changes the mount.
    """
    return RedirectResponse(url='/dist/', status_code=307)


# SECURITY: StaticFiles is mounted ONLY at /dist, and its `directory` is
# scoped to the Vite build output. This keeps backend source, .env, DB,
# and skill markdown OFF the public HTTP surface.
# Vue Router uses hash history (#/chat, #/login), so no SPA 404→index.html
# rewrite is needed — directory requests already return index.html via html=True.
app.mount('/dist', StaticFiles(directory=DIST_DIR, html=True), name='frontend')

# R3++ (2026-04-27): /static — 仅暴露 backend/static/ 子目录(目前是 fonts/woff2 文件)。
# 替代 Google Fonts CDN (在大陆经常被墙 30+s 超时),让 ResultView/ShareView 的 iframe
# srcdoc 能通过 absolute URL `${origin}/static/fonts/xxx.woff2` 直接加载本地字体。
# 不开 html=True (没有 index.html 在这里,避免 / 落到目录列表)。
import os as _os_static_check
if _os_static_check.path.isdir(STATIC_DIR):
    app.mount('/static', StaticFiles(directory=STATIC_DIR), name='static')
    print(f'[INIT] /static mounted at {STATIC_DIR}')
else:
    print(f'[WARN] STATIC_DIR not found, /static endpoint disabled: {STATIC_DIR}')
