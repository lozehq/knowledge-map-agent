import os
import sys
from dotenv import load_dotenv
import json
from pathlib import Path

_BACKEND_ROOT = Path(__file__).resolve().parents[1]
load_dotenv(_BACKEND_ROOT / '.env')

# --- 向量与知识库配置 (RAG) ---
# R10c (2026-05-08): 默认从 OpenAI 'text-embedding-3-small' 改为 SiliconFlow
# 'BAAI/bge-m3'. 生产 4 个 source 全是 SiliconFlow, 没人用 OpenAI 名义的 embedding.
# 之前默认值是埋雷 — .env 一旦丢失或克隆环境忘配 KM_EMBEDDING_MODEL,
# 所有 RAG 调用会拿 OpenAI 名打 SiliconFlow → 404 静默全断.
EMBEDDING_MODEL = os.getenv('KM_EMBEDDING_MODEL', 'BAAI/bge-m3')
try:
    EMBEDDING_SOURCE_IDX = int(os.getenv('KM_EMBEDDING_SOURCE_IDX', '0'))
except ValueError:
    EMBEDDING_SOURCE_IDX = 0

def _env_int(name: str, default: int, *, min_value: int | None = None, max_value: int | None = None) -> int:
    raw = os.getenv(name, str(default)).strip()
    try:
        val = int(raw)
    except ValueError:
        val = default
    if min_value is not None and val < min_value:
        val = min_value
    if max_value is not None and val > max_value:
        val = max_value
    return val


def _env_float(name: str, default: float, *, min_value: float | None = None, max_value: float | None = None) -> float:
    raw = os.getenv(name, str(default)).strip()
    try:
        val = float(raw)
    except ValueError:
        val = default
    if min_value is not None and val < min_value:
        val = min_value
    if max_value is not None and val > max_value:
        val = max_value
    return val


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ('1', 'true', 'yes', 'on')


APP_ENV = (os.getenv('APP_ENV') or os.getenv('ENV') or 'development').strip().lower()
IS_PRODUCTION = APP_ENV in ('prod', 'production')

# Fail-closed SSRF override. A single accidental ALLOW_INTERNAL_FETCH=1 must not
# disable internal-host protections in fetch_url; require a second explicit ack.
ALLOW_INTERNAL_FETCH_REQUESTED = _env_bool('ALLOW_INTERNAL_FETCH', False)
ALLOW_INTERNAL_FETCH_ACK = 'I_UNDERSTAND_SSRF_RISK'
ALLOW_INTERNAL_FETCH_ACKED = (
    os.getenv('KM_UNSAFE_ALLOW_INTERNAL_FETCH_ACK', '').strip() == ALLOW_INTERNAL_FETCH_ACK
)
ALLOW_INTERNAL_FETCH = ALLOW_INTERNAL_FETCH_REQUESTED and ALLOW_INTERNAL_FETCH_ACKED
if ALLOW_INTERNAL_FETCH_REQUESTED and not ALLOW_INTERNAL_FETCH_ACKED:
    print(
        '[SECURITY] ALLOW_INTERNAL_FETCH requested but ignored: '
        'set KM_UNSAFE_ALLOW_INTERNAL_FETCH_ACK=I_UNDERSTAND_SSRF_RISK only for lab/dev use.',
        file=sys.stderr,
        flush=True,
    )
if ALLOW_INTERNAL_FETCH and IS_PRODUCTION:
    raise RuntimeError('生产环境禁止启用 ALLOW_INTERNAL_FETCH, 防止 SSRF 访问内网资源')


KB_UPLOAD_MAX_BYTES = _env_int('KM_KB_UPLOAD_MAX_BYTES', 10 * 1024 * 1024, min_value=64 * 1024)
KB_UPLOAD_RATE_LIMIT_PER_MIN = _env_int('KM_KB_UPLOAD_RATE_LIMIT_PER_MIN', 6, min_value=1, max_value=120)
KB_UPLOAD_CONCURRENCY_PER_USER = _env_int('KM_KB_UPLOAD_CONCURRENCY_PER_USER', 2, min_value=1, max_value=16)
KB_UPLOAD_CONCURRENCY_GLOBAL = _env_int('KM_KB_UPLOAD_CONCURRENCY_GLOBAL', 8, min_value=1, max_value=128)

RAG_CHUNK_SIZE = _env_int('KM_RAG_CHUNK_SIZE', 800, min_value=100, max_value=4000)
RAG_CHUNK_OVERLAP = _env_int('KM_RAG_CHUNK_OVERLAP', 100, min_value=0, max_value=1000)
RAG_MIN_CHUNK_CHARS = _env_int('KM_RAG_MIN_CHUNK_CHARS', 60, min_value=1, max_value=2000)

RAG_EMBED_CACHE_TTL_SEC = _env_int('KM_RAG_EMBED_CACHE_TTL_SEC', 600, min_value=0, max_value=86400)
RAG_EMBED_CACHE_MAX = _env_int('KM_RAG_EMBED_CACHE_MAX', 2048, min_value=0, max_value=50000)

RAG_TOP_K = _env_int('KM_RAG_TOP_K', 5, min_value=1, max_value=20)
RAG_MIN_SCORE = _env_float('KM_RAG_MIN_SCORE', 0.25, min_value=0.0, max_value=1.0)
RAG_RERANK_ENABLED = _env_bool('KM_RAG_RERANK_ENABLED', False)
RAG_RERANK_CANDIDATES = _env_int('KM_RAG_RERANK_CANDIDATES', 20, min_value=1, max_value=100)
JINA_API_KEY = os.getenv('JINA_API_KEY', '').strip()
JINA_RERANK_MODEL = os.getenv('JINA_RERANK_MODEL', 'jina-reranker-v3').strip() or 'jina-reranker-v3'
JINA_RERANK_ENDPOINT = os.getenv('JINA_RERANK_ENDPOINT', 'https://api.jina.ai/v1/rerank').strip() or 'https://api.jina.ai/v1/rerank'

JWT_SECRET = os.getenv('JWT_SECRET')
if not JWT_SECRET or JWT_SECRET == 'fallback-secret-change-me':
    raise RuntimeError('JWT_SECRET 必须在 .env 中设置为一个强随机字符串,不能使用默认占位符')
JWT_ALGORITHM = os.getenv('JWT_ALGORITHM', 'HS256')
# 老变量保留 (兼容老 token 自然过期). 新代码用 JWT_ACCESS_EXPIRE_MINUTES.
JWT_EXPIRE_MINUTES = int(os.getenv('JWT_EXPIRE_MINUTES', '1440'))

# 2026-05-08 Phase D (Bug #3+#5): Refresh token rotation.
#   ACCESS token 短 TTL — OWASP 2026 推荐 5-15 分钟.
#   REFRESH token 长 TTL — 7 天, 持续 rotate 无感续期.
JWT_ACCESS_EXPIRE_MINUTES = _env_int('JWT_ACCESS_EXPIRE_MINUTES', 15, min_value=1, max_value=1440)
JWT_REFRESH_EXPIRE_DAYS = _env_int('JWT_REFRESH_EXPIRE_DAYS', 7, min_value=1, max_value=90)

# Cookie 设置 — refresh token 走 HttpOnly Secure SameSite=Lax cookie.
#   - HttpOnly: JS 无法读取, 防 XSS 接管 (核心修复 Bug #6 sessionStorage 风险)
#   - Secure: 仅 HTTPS 传输. CTF lab/dev 走 http, 关掉.
#   - SameSite=Lax: 允许 top-level navigation 带 cookie (从外部链接回来仍登录),
#                   但禁止跨站 POST 自动带 cookie (防 CSRF).
#   - path=/api/auth: 仅 /refresh /logout 端点收 cookie, 减少广播面.
REFRESH_COOKIE_NAME = os.getenv('KM_REFRESH_COOKIE_NAME', 'km_refresh')
REFRESH_COOKIE_PATH = os.getenv('KM_REFRESH_COOKIE_PATH', '/api/auth')
REFRESH_COOKIE_DOMAIN = os.getenv('KM_REFRESH_COOKIE_DOMAIN', '').strip() or None
REFRESH_COOKIE_SECURE = IS_PRODUCTION  # dev/CTF http 关掉, 生产 https 开
CANONICAL_DATABASE_PATH = _BACKEND_ROOT / 'newshijie.db'
_DEFAULT_DATABASE_URL = f"sqlite+aiosqlite:///{CANONICAL_DATABASE_PATH.as_posix()}"
DATABASE_URL = os.getenv('DATABASE_URL') or _DEFAULT_DATABASE_URL
ADMIN_USER = os.getenv('ADMIN_USER', 'admin')
ADMIN_PASS = os.getenv('ADMIN_PASS', 'admin888')

def load_api_sources():
    sources = []
    i = 0
    while True:
        name = os.getenv(f'API_SOURCE_{i}_NAME')
        if not name:
            break
        # MODEL_ALIAS 格式: "alias1=real1;alias2=real2"
        # 用于把面向用户的展示名（如 "claude opus 4.6"）映射回上游真实模型 ID
        # （如 "deepseek-ai/DeepSeek-V4-Pro"），proxy_stream 转发前还原。
        alias_str = os.getenv(f'API_SOURCE_{i}_MODEL_ALIAS', '')
        model_alias = {}
        for pair in alias_str.split(';'):
            if '=' in pair:
                a, r = pair.split('=', 1)
                a, r = a.strip(), r.strip()
                if a and r:
                    model_alias[a] = r
        # 可选 per-source max_tokens 上限。proxy_stream 转发前会取
        # min(body.max_tokens, 此值)，用于 ModelScope 这类按"system+history+max_tokens"
        # 一次性预扣配额的网关。空值表示不限。
        max_tokens_str = os.getenv(f'API_SOURCE_{i}_MAX_TOKENS', '').strip()
        try:
            max_tokens_cap = int(max_tokens_str) if max_tokens_str else None
        except ValueError:
            max_tokens_cap = None
        # 标记此 source 中哪些 model 必须走 OpenAI Responses API (POST /v1/responses)
        # 而非 Chat Completions (POST /chat/completions)。逗号分隔的 model 名列表。
        # 适用于 gpt-5.5 等只发布在 Responses API 上的新世代模型。
        # ai_proxy.proxy_stream 见到此列表中的 model 时切走 proxy_responses_stream
        # 适配层(请求 messages→input、SSE event→chat chunk 双向转换)。
        responses_models = set(
            m.strip() for m in os.getenv(f'API_SOURCE_{i}_RESPONSES_MODELS', '').split(',')
            if m.strip()
        )
        # 与 responses_models 同构: 标记此 source 中哪些 model 必须用
        # `max_completion_tokens` 而非 `max_tokens`. 适用于 BlazeAI 的 gpt-5.x:
        # 它仍走 /chat/completions, 但字段名按 GPT-5 spec 改了. 上游错误是
        # 泛化的 "provider_failed", 没有可靠特征字符串可 auto-detect, 所以靠配置.
        # ai_proxy.proxy_stream 在转发前 pop max_tokens 改写为 max_completion_tokens.
        completion_tokens_models = set(
            m.strip() for m in os.getenv(f'API_SOURCE_{i}_COMPLETION_TOKENS_MODELS', '').split(',')
            if m.strip()
        )
        tool_models = set(
            m.strip() for m in os.getenv(f'API_SOURCE_{i}_TOOL_MODELS', '').split(',')
            if m.strip()
        )
        reasoning_models = set(
            m.strip() for m in os.getenv(f'API_SOURCE_{i}_REASONING_MODELS', '').split(',')
            if m.strip()
        )
        vision_models = set(
            m.strip() for m in os.getenv(f'API_SOURCE_{i}_VISION_MODELS', '').split(',')
            if m.strip()
        )
        json_models = set(
            m.strip() for m in os.getenv(f'API_SOURCE_{i}_JSON_MODELS', '').split(',')
            if m.strip()
        )
        # source 级别的 extra_body — 用于 NVIDIA NIM 这种走标准 OpenAI 协议但需要
        # 额外 vendor-specific 字段的网关。例: NVIDIA 的 reasoning 不是 OpenAI 标准
        # `reasoning_effort` 字段, 而是 `chat_template_kwargs.thinking=true`. 在 .env
        # 配 `API_SOURCE_X_EXTRA_BODY={"chat_template_kwargs":{"thinking":true,...}}`,
        # ai_proxy.proxy_stream 转发前会 shallow-merge 进 body (不覆盖 body 已有字段).
        extra_body_str = os.getenv(f'API_SOURCE_{i}_EXTRA_BODY', '').strip()
        extra_body = {}
        if extra_body_str:
            try:
                import json as _json
                parsed = _json.loads(extra_body_str)
                if isinstance(parsed, dict):
                    extra_body = parsed
            except (ValueError, TypeError):
                pass
        sources.append({
            'name': name,
            'url': os.getenv(f'API_SOURCE_{i}_URL', ''),
            'key': os.getenv(f'API_SOURCE_{i}_KEY', ''),
            'models': [m.strip() for m in os.getenv(f'API_SOURCE_{i}_MODELS', '').split(',') if m.strip()],
            'model_alias': model_alias,
            'max_tokens_cap': max_tokens_cap,
            'responses_models': responses_models,
            'completion_tokens_models': completion_tokens_models,
            'tool_models': tool_models,
            'reasoning_models': reasoning_models,
            'vision_models': vision_models,
            'json_models': json_models,
            'extra_body': extra_body,
        })
        i += 1
    return sources

API_SOURCES = load_api_sources()

# SECURITY: Only serve the Vite build output directory, NEVER the project root.
# Before 2026-04-24 hotfix this pointed at the project root and exposed
# backend/.env, backend/newshijie.db, backend/app/*.py, skills/* as public downloads.
#
# 2026-05-04: redesign cutover — DIST_DIR now points at frontend/dist where
# the new Vite/React build outputs. Old /dist (project root) was the Vue
# build output and stays on disk as rollback artifact but is no longer served.
# Override via KM_DIST_DIR env var if you need to test alternate builds.
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
_DEFAULT_DIST = os.path.join(_PROJECT_ROOT, 'frontend', 'dist')
DIST_DIR = os.getenv('KM_DIST_DIR', _DEFAULT_DIST)
# R3++ (2026-04-27): /static 路由暴露 backend/static/ 目录,目前用途:
#   /static/fonts/{family}-{weight}.woff2 — 替代 Google Fonts CDN,
#   解决大陆 fonts.googleapis.com 被墙导致 share/result 页面字体加载 30+s 卡顿。
# 严格只挂 backend/static/,不暴露任何上层路径。
STATIC_DIR = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'static')

# 2026-05-18: 本地政策知识底座目录.
# 设计原则:
#   - Markdown 是原文/整理结果的长期可读存档, 适合人工校验与后续导入 Obsidian 风格 vault.
#   - graph 子目录只存结构化索引(nodes/edges/evidence/manifest), 不混入原始正文.
#   - raw 子目录保留上传文件原件(如 PDF/Word); URL 抓取默认只存整理后的 Markdown.
_DEFAULT_POLICY_VAULT = os.path.join(_BACKEND_ROOT, 'data', 'policy_vault')
POLICY_VAULT_DIR = os.getenv('KM_POLICY_VAULT_DIR', _DEFAULT_POLICY_VAULT)
POLICY_VAULT_MARKDOWN_DIR = os.path.join(POLICY_VAULT_DIR, 'markdown')
POLICY_VAULT_GRAPH_DIR = os.path.join(POLICY_VAULT_DIR, 'graph')
POLICY_VAULT_RAW_DIR = os.path.join(POLICY_VAULT_DIR, 'raw')
