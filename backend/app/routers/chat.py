import asyncio
import json
import os
import re
import sys
import time
import traceback
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from urllib.parse import unquote, urlparse
from fastapi import APIRouter, Depends, Request, HTTPException
from fastapi.responses import StreamingResponse, FileResponse
from sqlalchemy import select, desc, update, delete, func
from sqlalchemy.ext.asyncio import AsyncSession
from ..services.skill_loader import get_skill_by_id, build_skill_system_prompt
from ..services.tools import get_tool_schemas, execute_tool, TOOL_USAGE_PROMPT, TOOL_NAMES, build_tool_prompt
from ..services.tools.policy import (
    TurnState as ToolTurnState,
    validate as tool_policy_validate,
    rewrite_tool_call as tool_policy_rewrite,
    extract_urls_from_text,
    record_tool_execution,
    build_verified_sources_prompt,
)
from ..services.query_advisor import build_advisory_plan_prompt  # 2026-05-08 P3: renamed from chat_planner (Bug #10 misleading name)
from ..services.history_summarizer import (
    plan_summary,
    spawn_summary_task,
    SUMMARY_RECENT_KEEP,
)
from ..services import downloads as dl_service
from ..database import get_db, async_session
from ..middleware.auth import get_current_user
from ..models.chat import ChatSession, ChatMessage
from ..models.kb import KnowledgeBase
from ..services.ai_proxy import proxy_stream
from ..services.sse_utils import heartbeat_wrap, encode_sse_event  # 2026-05-08 P0 fix Bug #2
from ..services.rate_limit import limiter  # 2026-05-08 P0 fix Bug #4
from ..schemas.chat import ChatSendIn  # 2026-05-08 P1 fix Bug #9
from ..services.model_catalog import validate_chat_model_selection, resolve_chat_model_with_fallback
from ..services.tool_execution_logger import persist_tool_execution_log

# ════════════════════════════════════════════════════════════════════════════
# Chat → 政策图谱 自动沉淀旁路 (2026-05-19)
#
# 设计: chat 工具循环里 fetch_url / wechat_fetch 成功且这一轮被分类为
#       search_policy 意图时, 把 fetched 内容 fire-and-forget 推给 policy_vault
#       让它做正则抽取 + 图谱构建 + 落盘. 用户/LLM 不需要显式调 collect_policy
#       工具 — 整个旁路对 LLM 透明.
#
# 设计哲学:
#   - 不让 LLM 决定何时入库 (避免漏调 / 调错参数 / 工具白名单缺失)
#   - 不抢 LLM 的搜索 / 深读编排权 (保留 chat 智能性)
#   - 触发由硬规则把关 (intent + tool + host + 内容真实性 8 条 AND)
#   - 复用 fetch_url 已抓到的 content, 不重新发起网络请求 (成本 0)
#
# 详细 plan / 失败模式表 / 验证方案: recursive-fluttering-koala.md
# ════════════════════════════════════════════════════════════════════════════
from ..services.policy_vault import is_url_ingested, collect_policy_from_chat_fetch

# 政策来源 host 白名单 — 即使 _classify_turn_intent 把意图误分类成 search_policy,
# host 不命中这里仍然拒绝入库 (例如用户问"政策"但实际读的是某科技博客).
# 写法跟 tools/policy.py:_trusted_hosts 同语义: 前导点匹配后缀, 否则精确匹配 hostname.
_POLICY_HOST_HINTS = (
    '.gov.cn',          # 政府站点 (gov.cn / *.gov.cn)
    '.gov',             # 其他政府域名 (gov / *.gov)
    'mp.weixin.qq.com', # 微信公众号一手发布渠道
)


def _host_matches_policy_hint(url: str) -> bool:
    try:
        host = (urlparse(url).hostname or '').lower()
    except Exception:
        return False
    if not host:
        return False
    for entry in _POLICY_HOST_HINTS:
        if entry.startswith('.'):
            base = entry[1:]
            if base and (host == base or host.endswith(entry)):
                return True
        elif host == entry:
            return True
    return False


def _should_auto_ingest_policy(
    turn_intent,
    tool_name: str,
    args_obj: dict,
    result: dict,
) -> tuple[bool, dict]:
    """Hard-rule gate: should this tool execution feed the policy vault?

    All 8 conditions are AND-ed. Any miss → return (False, {'reject_code': ...})
    so the caller can log the reason without leaking codes to the LLM.

    On success → return (True, payload) with the fields the background ingest
    task needs (url / title / content / source_type / fetch_meta), so the task
    doesn't have to re-parse the nested result dict.

    `turn_intent` is duck-typed because the dataclass TurnIntent is defined
    later in this module; we read `.intent` via getattr to keep this block
    self-contained at module top.
    """
    if turn_intent is None or getattr(turn_intent, 'intent', '') != 'search_policy':
        return False, {'reject_code': 'reject_intent'}
    if tool_name not in ('fetch_url', 'wechat_fetch'):
        return False, {'reject_code': 'reject_tool'}
    if not isinstance(result, dict) or not result.get('ok'):
        return False, {'reject_code': 'reject_tool_failed'}
    inner = result.get('result')
    if not isinstance(inner, dict) or inner.get('ok') is False:
        return False, {'reject_code': 'reject_inner_failed'}
    char_count = int(inner.get('char_count') or 0)
    if char_count < 200:
        return False, {'reject_code': 'reject_empty'}
    if inner.get('_via_search_fallback'):
        return False, {'reject_code': 'reject_fallback'}
    if inner.get('_warn_empty') or inner.get('antispider') or inner.get('_antispider'):
        return False, {'reject_code': 'reject_antispider'}
    url = str(inner.get('url') or (args_obj.get('url') if isinstance(args_obj, dict) else '') or '').strip()
    if not url or not _host_matches_policy_hint(url):
        return False, {'reject_code': 'reject_host'}
    title = str(inner.get('title') or '').strip()
    content = str(inner.get('content') or '').strip()
    if not title or not content:
        return False, {'reject_code': 'reject_no_body'}
    # wechat_fetch / fetch_url 都把 source_type 放在 inner result 里 (web / wechat)
    source_type = str(inner.get('source_type') or '').strip()
    if source_type not in ('web', 'wechat'):
        source_type = 'wechat' if tool_name == 'wechat_fetch' else 'web'
    return True, {
        'url': url,
        'title': title[:300],
        'content': content,
        'source_type': source_type,
        'fetch_meta': inner,
    }


async def _run_policy_ingest(payload: dict, user_id, sid) -> dict:
    """Background task body. Returns a dict the SSE flush can serialize.

    Idempotency: short-circuits if URL is already in manifest, returning the
    existing doc_id with ok=True + reused=True so users still get feedback on
    re-visits ("yes I remember this one").

    Failure: all exceptions are caught and returned as {ok:False, error:...}.
    Fire-and-forget callers MUST also attach `add_done_callback` as a safety
    net for any path that bypasses these try/excepts (e.g. CancelledError).
    """
    url = payload['url']
    try:
        existing = is_url_ingested(url)
        if existing:
            return {
                'url': url,
                'doc_id': existing,
                'title': payload['title'],
                'regions': [],
                'topics': [],
                'ok': True,
                'reused': True,
            }
        record = await collect_policy_from_chat_fetch(
            url=url,
            title=payload['title'],
            content=payload['content'],
            fetch_meta=payload.get('fetch_meta') or {},
            user_id=user_id,
            source_type=payload.get('source_type') or 'web',
        )
        doc = record.get('document') or {}
        summary = record.get('summary') or {}
        return {
            'url': url,
            'doc_id': str(doc.get('id') or ''),
            'title': str(doc.get('title') or payload['title'])[:200],
            'regions': list(summary.get('regions') or [])[:5],
            'topics': list(summary.get('topics') or [])[:5],
            'ok': True,
            'reused': False,
        }
    except ValueError as exc:
        # collect_policy_from_chat_fetch 主动拒绝 (空 content / search fallback)
        # — 不算崩溃, 不打 stderr, 但 SSE 仍要让前端知道这条没入
        return {'url': url, 'ok': False, 'error': str(exc)[:200]}
    except Exception as exc:
        print(
            f'[policy_auto_ingest] sid={sid} url={url[:120]} crashed: '
            f'{type(exc).__name__}: {str(exc)[:200]}',
            file=sys.stderr, flush=True,
        )
        return {'url': url, 'ok': False, 'error': f'{type(exc).__name__}'}


def _log_policy_ingest_error(task: asyncio.Task) -> None:
    """add_done_callback safety net — catches anything _run_policy_ingest
    missed (e.g. CancelledError raised before its try/except entered).
    """
    try:
        exc = task.exception()
    except asyncio.CancelledError:
        return
    if exc is not None:
        print(
            f'[policy_auto_ingest] background task crashed (outside try): '
            f'{type(exc).__name__}: {exc}',
            file=sys.stderr, flush=True,
        )


def _spawn_policy_ingest(payload: dict, user_id, sid) -> asyncio.Task:
    """Fire-and-forget wrapper. Caller stores the task in pending_ingests
    (a per-stream list) and drains them via asyncio.wait at stream end.
    """
    task = asyncio.create_task(_run_policy_ingest(payload, user_id, sid))
    task.add_done_callback(_log_policy_ingest_error)
    return task

# ════════════════════════════════════════════════════════════════════════════

TOOL_CONCURRENCY = 3  # run up to 3 tools per round in parallel

# 哪些 turn_intent 需要注入 build_tool_prompt(意图专用工具提示)。
# greeting / clarification_needed / general_chat 不调用工具, 走后面的反问/纯聊路径,
# 不需要拿到工具用法说明 — 此处显式排除而不是反向 if 列举, 让加意图时只改一个地方。
_TOOL_PROMPT_INTENTS = {
    'search_research', 'search_policy', 'url_fetch', 'deep_research',
    'calculation', 'time', 'skill_discovery', 'ppt_generation',
}
_MAX_CHAT_REQUEST_BYTES = 36 * 1024 * 1024
# R3++ (2026-04-26): 60000→200000, 跟 proxy.py:_MAX_MESSAGE_CHARS 同步.
# 用户上传 PDF/docx 提取后正常会 60K-150K 字符, 200K 上限既允许整篇文档分析,
# 又远低于 GPT-4o/Claude 3.5/DeepSeek-V4 的 128K-200K context window.
_MAX_CHAT_CONTENT_CHARS = 200000
_MAX_CHAT_FILES = 8
_MAX_CHAT_FILE_JSON_BYTES = 12 * 1024 * 1024
_MAX_CHAT_FILES_JSON_BYTES = 32 * 1024 * 1024
_ALLOWED_CHAT_FILE_TYPES = {'text', 'image'}
_ALLOWED_IMAGE_MIMES = {'image/png', 'image/jpeg', 'image/jpg', 'image/webp', 'image/gif', 'image/bmp'}
_GREETING_TEXTS = {'你好', '您好', '嗨', '哈喽', '哈啰', '早', '早上好', '上午好', '下午好', '晚上好', 'hi', 'hello', 'hey', '在吗', '在不在', '你在吗'}
_TOOL_INTENT_KEYWORDS = (
    '搜索', '搜', '查询', '查', '找', '政策', '补贴', '法规', '通知', '公告',
    '新闻', '最新', '最近', '今天', '现在', '本月', '去年', '链接', '网址',
    'http://', 'https://', 'www.', '计算', '算', '几点', '时间', '日期',
    '天气', '价格', '数据', '排名', '公众号', '推文', '文章', '官网',
    # P3++ 2026-04-28: 企业尽调场景关键字 — 让"调研/调查/尽调/背调小米"短 query
    # 也能直接走 search_research, 而不是 fallback general_chat (空工具).
    '调研', '调查', '尽调', '背调',
)
_CONTINUE_MARKERS = ('继续', '刚才', '上面', '前面', '这个', '那个', '它', '该主题', '再查', '再搜', '补充')
_POLICY_KEYWORDS = ('政策', '补贴', '法规', '通知', '公告', '申报', '指南', '规划', '办法', '政府', '工信', '经信', '科技局', '人社')
_TIME_KEYWORDS = ('几点', '时间', '日期', '今天几号', '现在几点', '当前时间')
# P4 (2026-04-28, 真实使用 bug 修复): time 检测的 negative keywords —
# 如果 query 含这些词就"绝不"判 time, 即便有 _TIME_KEYWORDS 子串.
# 起源: 用户问"调查 X 公司的工商信息(注册资本、法人、成立日期)" 含 "日期" → 命中
# _TIME_KEYWORDS → 误判 time → allowed_tools 只剩 get_current_time → LLM 没法
# 调小蓝本/web_search,只能道歉"本轮只有时间工具". 这是 calc strict 修复的对偶问题:
# substring match 在长 query 里非常容易误命中. 解决: 含背调/工商/搜索语义词时跳过 time.
_TIME_NEGATIVE_KEYWORDS = (
    '企业', '公司', '工商', '法人', '股东', '注册', '资本', '股权', '社保',
    'eid', 'EID', '调查', '调研', '尽调', '背调', '查询', '搜索', '搜',
    '成立', '官网', '财报', '业绩', '经营', '业务',
    '政策', '补贴', '通知', '申报',  # 政策类相关词
)
_TIME_QUERY_MAX_LEN = 30  # time 必须是 simple short query, 长 query 不视作 time
_SKILL_KEYWORDS = ('你能做什么', '有什么技能', '有哪些技能', '列出技能', 'list skills')
_PPT_KEYWORDS = ('ppt', 'pptx', '幻灯片', '演示文稿')

# P8 (2026-04-28): deep_research 意图 — 用户明说要着“深度研究 / 调研报告”时走该模式.
# Claude.ai Pro 的 Research 模式会跳 30+ 轮搜索 + 写带 30+ citation 的报告;
# 我们这里提升 MAX_ROUNDS 到 48/64 + 主动注入报告结构模板.
# 匹配策略: 完整词词语同时出现 (避免"设计一个 XX"这种被误伤).
_DEEP_RESEARCH_KEYWORDS = (
    '深度研究', '深度报告', '研究报告', '详细报告', '全面调研',
    '深度调研', '深度分析', '详细分析', '全面分析',
    '调研报告', '商业调研', '业务调研', '产品调研',
    'deep research', 'in-depth research', 'comprehensive analysis',
    '/research', 'deep dive', 'thorough analysis',
)
_DEEP_RESEARCH_PREFIX_TRIGGERS = ('/research ', '/r ', '【深度研究】', '【调研】')
_DEEP_RESEARCH_HEAVY_MARKERS = (
    'heavy', 'heavy mode', 'advanced research', '45分钟', '45 分钟',
    '数百', '几百', '尽可能全面', '极其全面', '超深度', '重度研究',
)
_URL_PATTERN = re.compile(r'https?://|www\.', re.IGNORECASE)
# P3 fix per 2026-04-27: 加全角 ASCII 算术符号 (＋－＊／). 中文用户输入法默认全角,
# 之前只匹配半角, calc intent routing 把"3＋5"漏掉走 general_chat.
_CALC_PATTERN = re.compile(r'\d+(?:\.\d+)?\s*[\+\-\*/×÷＋－＊／]\s*\d+(?:\.\d+)?')
# P3++ fix per 2026-04-28: _CALC_PATTERN 是"text 内任意位置匹配", 会把
# "2024-2025 年", "近 1-3 年", "100-200 人" 等当成算式. 改成 strict 锚定:
# 整段文本(除空白)只能是数字/运算符/括号/等号/问号/空白. 真实纯算式如
# "1+1", "(3*4)+5=?", "100*2 = 200" 都满足; 任何含汉字/字母的文本都不算.
_CALC_STRICT_PATTERN = re.compile(r'^[\d\.\s\+\-\*/×÷＋－＊／\(\)=＝\?？]+$')


def _looks_like_secret_chat_content(value: str) -> bool:
    text = str(value or '').strip()
    if len(text) < 24 or len(text) > 4096:
        return False
    if re.search(r'\s', text) or re.search(r'[\u4e00-\u9fff]', text):
        return False
    if re.match(r'^(bearer|sk|pk|rk|ott|sess|token)[-_.$A-Za-z0-9]{12,}$', text, flags=re.IGNORECASE):
        return True
    if re.match(r'^eyJ[-_A-Za-z0-9]+\.[-_A-Za-z0-9]+\.[-_A-Za-z0-9]+$', text):
        return True
    if re.match(r'^[-_.$A-Za-z0-9]{32,}$', text) and re.search(r'[A-Za-z]', text) and re.search(r'\d', text):
        return True
    return False


@dataclass(frozen=True)
class TurnIntent:
    intent: str
    should_use_tools: bool
    allowed_tools: tuple[str, ...] = ()
    history_mode: str = 'background'
    needs_clarification: bool = False
    topic_hint: str = ''

CN_WEEKDAYS = ['星期一', '星期二', '星期三', '星期四', '星期五', '星期六', '星期日']

def _current_date_prompt() -> str:
    """Inject real current date (Asia/Shanghai) so the model doesn't assume its training cutoff year."""
    now = datetime.now(tz=timezone(timedelta(hours=8)))
    y = now.year
    last = y - 1
    return (
        f'════════════════════════════════════════════════\n'
        f'⚠️ CRITICAL — 当前真实日期:{y} 年 {now.month} 月 {now.day} 日 {CN_WEEKDAYS[now.weekday()]}\n'
        f'════════════════════════════════════════════════\n\n'
        f'你的训练数据截止可能是 {last} 年或更早,但**此刻真实世界已经是 {y} 年**。\n\n'
        f'### 搜索查询硬规则\n\n'
        f'1. 当用户明确要求"最新/最近/今年/{y}/现在"时,搜索查询必须围绕**本轮用户最后一条消息的主题**组织关键词,并优先包含年份 `{y}`。\n'
        f'2. 历史对话只作为背景。除非用户明确说"继续/刚才/上面/这个/它/该主题",否则不要把历史里的城市、政策、行业或关键词带入本轮搜索。\n'
        f'3. 本轮如果提出了新主题,搜索关键词必须切换到新主题;不得沿用上一轮工具调用的查询词。\n'
        f'4. 如果 `{y}` 年没有命中可靠结果,再降级检索 `{last}` 年;最终答复要说明"未检索到 {y} 年同主题可靠新资料"。\n\n'
        f'### 时间相关问答硬规则\n\n'
        f'- 用户问"最新" → 年份 = {y}\n'
        f'- 用户问"今年" → 年份 = {y}\n'
        f'- 用户问"去年" → 年份 = {last}\n'
        f'- 引用任何政策/新闻时,**必须**标注原文发布日期 (年月日)\n'
    )


def _json_size(value) -> int:
    return len(json.dumps(value, ensure_ascii=False, default=str).encode('utf-8', errors='replace'))


def _validate_chat_payload(data: dict) -> None:
    if not isinstance(data, dict):
        raise HTTPException(status_code=422, detail='请求体必须是 JSON 对象')
    content = data.get('content', '')
    if content is None:
        content = ''
    if not isinstance(content, str):
        raise HTTPException(status_code=422, detail='content 必须是字符串')
    if len(content) > _MAX_CHAT_CONTENT_CHARS:
        raise HTTPException(status_code=413, detail=f'content 超长({_MAX_CHAT_CONTENT_CHARS} chars)')
    if _looks_like_secret_chat_content(content):
        raise HTTPException(status_code=422, detail='content 疑似密钥或登录令牌，已拒绝发送')
    files = data.get('files', [])
    if files is None:
        files = []
    if not isinstance(files, list):
        raise HTTPException(status_code=422, detail='files 必须是数组')
    if len(files) > _MAX_CHAT_FILES:
        raise HTTPException(status_code=413, detail=f'files 数量超限({_MAX_CHAT_FILES})')
    if not content.strip() and not files:
        raise HTTPException(status_code=422, detail='content 和 files 不能同时为空')
    total_files_size = _json_size(files)
    if total_files_size > _MAX_CHAT_FILES_JSON_BYTES:
        raise HTTPException(status_code=413, detail=f'files 总大小超限({_MAX_CHAT_FILES_JSON_BYTES} bytes)')
    for i, f in enumerate(files):
        if not isinstance(f, dict):
            raise HTTPException(status_code=422, detail=f'files[{i}] 必须是对象')
        ftype = f.get('type')
        if ftype not in _ALLOWED_CHAT_FILE_TYPES:
            raise HTTPException(status_code=422, detail=f'files[{i}].type 不支持')
        one_size = _json_size(f)
        if one_size > _MAX_CHAT_FILE_JSON_BYTES:
            raise HTTPException(status_code=413, detail=f'files[{i}] 过大({_MAX_CHAT_FILE_JSON_BYTES} bytes)')
        if ftype == 'text':
            if not isinstance(f.get('text'), str):
                raise HTTPException(status_code=422, detail=f'files[{i}].text 必须是字符串')
        if ftype == 'image':
            mime = str(f.get('mime') or '').lower()
            base64_data = f.get('base64')
            if mime not in _ALLOWED_IMAGE_MIMES:
                raise HTTPException(status_code=422, detail=f'files[{i}].mime 不支持')
            if not isinstance(base64_data, str) or not base64_data:
                raise HTTPException(status_code=422, detail=f'files[{i}].base64 不能为空')


def _plain_turn_text(text: str) -> str:
    return re.sub(r'[\s,，.。!！?？~～、…:：;；"“”\'‘’()（）\[\]【】]+', '', str(text or '').strip().lower())


def _has_explicit_tool_intent(text: str) -> bool:
    t = str(text or '').strip().lower()
    return any(k in t for k in _TOOL_INTENT_KEYWORDS)


def _is_plain_greeting(text: str) -> bool:
    t = _plain_turn_text(text)
    if not t or _has_explicit_tool_intent(text):
        return False
    if t in _GREETING_TEXTS:
        return True
    for prefix in ('你好', '您好', '嗨', '哈喽', '哈啰'):
        if t.startswith(prefix) and len(t) <= len(prefix) + 2:
            return True
    return False


def _should_suppress_tools_for_turn(text: str, files: list | None, has_history: bool) -> bool:
    if files:
        return False
    cleaned = str(text or '').strip()
    if _is_plain_greeting(cleaned):
        return True
    return bool(has_history and cleaned and len(cleaned) <= 6 and not _has_explicit_tool_intent(cleaned))


def _has_any(text: str, keywords: tuple[str, ...]) -> bool:
    t = str(text or '').lower()
    return any(k.lower() in t for k in keywords)


def _history_mode_for_turn(text: str, has_history: bool) -> str:
    # R3++ (2026-04-26) CRITICAL FIX: 之前默认 'ignore' — 任何不含"继续/刚才/这个/那个"
    # 的 follow-up 都把 history 整段扔掉. 用户上传 PDF + 提问, 第二轮问"你看到 PDF 了吗",
    # LLM 看不到第一轮的文件附件, 只能回答"我没看到". 这破坏了对话连续性, 是用户反馈
    # "无法读取上传的文件 chat 模式" 的根本原因.
    #
    # 现在: 有 history 就 'continue' (LLM 看得到上文), greeting / clarification 这些
    # 特殊 intent 在 _classify_turn_intent 里仍然显式返回 'ignore', 不冲突.
    # 'background' 仍是 dataclass default, 表示"未分类"-不影响 history 包含.
    if has_history:
        return 'continue'
    return 'background'


def _looks_like_calculation(text: str) -> bool:
    t = str(text or '').strip().lower()
    # 语义关键字优先 — "计算 100 万" / "帮我算下年增长率" 这种自然语言夹算意图
    if ('计算' in t) or ('帮我算' in t):
        return True
    # 结构判定: 整段必须是纯算式 (strict 锚定 ^...$).
    # 防御 "2024-2025 年" / "近 1-3 年" / "100-200 人" 等范围数字误触发.
    return bool(_CALC_PATTERN.search(t) and _CALC_STRICT_PATTERN.match(t))


def _looks_like_simple_time(text: str) -> bool:
    """time 意图必须是 simple short query, 防止 '成立日期' 这种背调子串误触发.

    跟 _looks_like_calculation 的 strict 锚定是对偶设计:
        - calc: substring match 容易把 '2024-2025 年' 误触发 → 改 strict ^...$
        - time: substring match 容易把 '调查 X 公司... 成立日期' 误触发 → 加严格化
            (a) 长度 ≤ _TIME_QUERY_MAX_LEN (30 字) 才视作"问时间"
            (b) 含 _TIME_NEGATIVE_KEYWORDS (公司/工商/调查/...) 直接 disqualify
        简单 query 如 "现在几点" / "今天日期" / "时间" 完全保留通过.
    """
    t = str(text or '').strip()
    if not _has_any(t, _TIME_KEYWORDS):
        return False
    # 长 query (含背调/方案/查询等) 不视作 simple time
    if len(t) > _TIME_QUERY_MAX_LEN:
        return False
    # 含明确"非时间语义"关键字时跳过 (即便短 query 也是,如 "查询 eid" 30 字内)
    if _has_any(t, _TIME_NEGATIVE_KEYWORDS):
        return False
    return True


_LONG_PROMPT_LEN = 100  # P3++ 长 prompt 阈值, 见下方 fix


def _classify_turn_intent(text: str, files: list | None, has_history: bool) -> TurnIntent:
    cleaned = str(text or '').strip()
    history_mode = _history_mode_for_turn(cleaned, has_history)
    if _is_plain_greeting(cleaned):
        return TurnIntent('greeting', False, (), 'ignore', False, cleaned)
    if _should_suppress_tools_for_turn(cleaned, files, has_history):
        return TurnIntent('clarification_needed', False, (), 'ignore', True, cleaned)

    # P8 (2026-04-28): deep_research 检测— 最高优先级 (在 url_fetch / policy / general search 之前).
    # 触发条件: prefix 进表 OR 包含 deep 研究关键词. 使用 deep_research 专属轮数 + 主动报告模板.
    cleaned_lower = cleaned.lower()
    is_deep_prefix = any(cleaned_lower.startswith(p.strip().lower()) or cleaned.startswith(p.strip()) for p in _DEEP_RESEARCH_PREFIX_TRIGGERS)
    if is_deep_prefix or _has_any(cleaned, _DEEP_RESEARCH_KEYWORDS):
        return TurnIntent(
            'deep_research', True,
            ('web_search', 'fetch_url', 'wechat_search', 'wechat_fetch',
             'xiaolanben_lookup', 'aiqicha_lookup', 'qcc_lookup', 'enscan_lookup',
             'icp_query', 'get_current_time'),
            history_mode, False, cleaned,
        )

    # P3++ 2026-04-28: 长 prompt (>= _LONG_PROMPT_LEN chars) 优先按"搜索/调查"
    # 语义分类 — 防御 substring match 把企业背调 / 长任务 prompt 误判到
    # calculation / time / skill 等单意图 (只暴露 1 个工具, 用户抱怨"工具不足").
    # 短 query 仍走原"特化优先"顺序, 保留 "现在几点" → time, "1+1" → calc 等路由.
    if len(cleaned) >= _LONG_PROMPT_LEN:
        if _URL_PATTERN.search(cleaned):
            return TurnIntent('url_fetch', True, ('fetch_url', 'wechat_fetch'), history_mode, False, cleaned)
        if _has_any(cleaned, _POLICY_KEYWORDS):
            return TurnIntent('search_policy', True, ('web_search', 'fetch_url', 'wechat_search', 'wechat_fetch'), history_mode, False, cleaned)
        # 长 prompt 几乎必然含"查/搜/调研/调查/...互联网"等词
        if (_has_explicit_tool_intent(cleaned) or '互联网' in cleaned
                or '调查' in cleaned or '调研' in cleaned or '尽调' in cleaned or '背调' in cleaned):
            # P3++ 2026-04-28 续: 把 xiaolanben_lookup 加入 search_research —
            # 用户在长 prompt 里给企业 eid (32 位十六进制) 时, LLM 直接调小蓝本拿
            # 30+ 工商字段, 远比 web_search 准. 没给 eid 时 LLM 用 web_search 作主源.
            return TurnIntent('search_research', True, ('web_search', 'fetch_url', 'wechat_search', 'wechat_fetch', 'xiaolanben_lookup'), history_mode, False, cleaned)

    if _looks_like_calculation(cleaned):
        return TurnIntent('calculation', True, ('calculate',), history_mode, False, cleaned)
    if _looks_like_simple_time(cleaned):
        return TurnIntent('time', True, ('get_current_time',), history_mode, False, cleaned)
    if _has_any(cleaned, _SKILL_KEYWORDS):
        return TurnIntent('skill_discovery', True, ('list_skills',), history_mode, False, cleaned)
    if _URL_PATTERN.search(cleaned):
        return TurnIntent('url_fetch', True, ('fetch_url', 'wechat_fetch'), history_mode, False, cleaned)
    if _has_any(cleaned, _PPT_KEYWORDS):
        return TurnIntent('ppt_generation', True, ('generate_pptx',), history_mode, False, cleaned)
    if _has_any(cleaned, _POLICY_KEYWORDS):
        return TurnIntent('search_policy', True, ('web_search', 'fetch_url', 'wechat_search', 'wechat_fetch'), history_mode, False, cleaned)
    if _has_explicit_tool_intent(cleaned) or '互联网' in cleaned:
        # P3++ 2026-04-28 续: 短 query 的 search_research 也补齐 wechat + xiaolanben_lookup,
        # 跟长 prompt 路径对齐 — 让"尽调小米 eid=...""查公司 abc" 等短 query 也能走完整工具栈.
        return TurnIntent('search_research', True, ('web_search', 'fetch_url', 'wechat_search', 'wechat_fetch', 'xiaolanben_lookup'), history_mode, False, cleaned)
    return TurnIntent('general_chat', False, (), history_mode, False, cleaned)


def _is_tool_allowed_for_turn(name: str, allowed_tools) -> bool:
    return str(name or '') in set(allowed_tools or [])


def _tool_schema_name(schema: dict) -> str:
    if not isinstance(schema, dict):
        return ''
    fn = schema.get('function')
    if isinstance(fn, dict):
        return str(fn.get('name') or '')
    return str(schema.get('name') or '')


def _filter_tool_schemas_by_allowed(schemas: list[dict], allowed_tools) -> list[dict]:
    allowed = set(allowed_tools or [])
    if not allowed:
        return []
    return [s for s in (schemas or []) if _tool_schema_name(s) in allowed]


_FORCED_TOOL_FALLBACK_INTENTS = {'search_research', 'search_policy', 'deep_research', 'url_fetch'}


def _fallback_tool_uses_for_turn(intent: TurnIntent, user_text: str, allowed_tools, has_kb: bool = False) -> list[dict]:
    """Guarantee one evidence-producing tool call for tool-required turns.

    Some OpenAI-compatible gateways accept `tools` but still stream a plain
    assistant answer with no native tool_calls. For search/research turns that
    would create unsupported answers. We synthesize a minimal manual-style tool
    call, then feed its result back through the existing loop.
    """
    allowed = set(allowed_tools or [])
    text = str(user_text or '').strip()
    if has_kb and 'kb_query' in allowed and text:
        return [{
            'name': 'kb_query',
            'args': json.dumps({'query': text[:300], 'top_k': 5}, ensure_ascii=False),
            'raw': '',
            'forced': True,
        }]
    if intent.intent not in _FORCED_TOOL_FALLBACK_INTENTS:
        return []
    if intent.intent == 'url_fetch':
        urls = extract_urls_from_text(text)
        if urls and 'fetch_url' in allowed:
            return [{
                'name': 'fetch_url',
                'args': json.dumps({'url': urls[0]}, ensure_ascii=False),
                'raw': '',
                'forced': True,
            }]
    if 'web_search' in allowed and text:
        return [{
            'name': 'web_search',
            'args': json.dumps({'query': text[:300], 'max_results': 8}, ensure_ascii=False),
            'raw': '',
            'forced': True,
        }]
    return []


def _fallback_fetch_uses_after_search(turn_state: ToolTurnState, allowed_tools) -> list[dict]:
    allowed = set(allowed_tools or ())
    if not getattr(turn_state, 'search_returned', None):
        return []
    if getattr(turn_state, 'fetch_succeeded', None):
        return []
    attempted = set(getattr(turn_state, 'fetch_attempted', set()) or set())
    known_urls = sorted(turn_state.known_urls() | set(turn_state.search_returned or set()))
    for url in known_urls:
        if not isinstance(url, str) or not url.startswith(('http://', 'https://')):
            continue
        if url in attempted:
            continue
        if '://mp.weixin.qq.com/s' in url and 'wechat_fetch' in allowed:
            return [{
                'name': 'wechat_fetch',
                'args': json.dumps({'url': url, 'max_chars': 10000}, ensure_ascii=False),
                'raw': '',
                'forced': True,
                'suppress_pre_tool_content': True,
            }]
        if 'fetch_url' in allowed:
            return [{
                'name': 'fetch_url',
                'args': json.dumps({'url': url, 'max_chars': 15000}, ensure_ascii=False),
                'raw': '',
                'forced': True,
                'suppress_pre_tool_content': True,
            }]
    return []


def _unverified_citation_urls(content: str, turn_state: ToolTurnState) -> list[str]:
    urls = extract_urls_from_text(content or '')
    if not urls:
        return []
    verified = set((getattr(turn_state, 'verified_sources', {}) or {}).keys())
    if not getattr(turn_state, 'search_returned', None) and not verified:
        return []
    return sorted(url for url in urls if url not in verified)


def _fallback_fetch_uses_for_unverified_citations(
    content: str,
    turn_state: ToolTurnState,
    allowed_tools,
) -> list[dict]:
    allowed = set(allowed_tools or ())
    attempted = set(getattr(turn_state, 'fetch_attempted', set()) or set())
    for url in _unverified_citation_urls(content, turn_state):
        if url in attempted:
            continue
        if '://mp.weixin.qq.com/s' in url and 'wechat_fetch' in allowed:
            return [{
                'name': 'wechat_fetch',
                'args': json.dumps({'url': url, 'max_chars': 10000}, ensure_ascii=False),
                'raw': '',
                'forced': True,
                'suppress_pre_tool_content': True,
                'preserve_pre_tool_content': True,
            }]
        if 'fetch_url' in allowed:
            return [{
                'name': 'fetch_url',
                'args': json.dumps({'url': url, 'max_chars': 15000}, ensure_ascii=False),
                'raw': '',
                'forced': True,
                'suppress_pre_tool_content': True,
                'preserve_pre_tool_content': True,
            }]
    return []


_SOURCE_VERIFY_REJECT_CODES = {'rejected_url_no_known', 'rejected_url_unknown'}
_WECHAT_HOSTS = {'mp.weixin.qq.com', 'weixin.sogou.com'}


def _source_verify_url_parts(url: str) -> tuple[str, str, str, str]:
    try:
        parsed = urlparse(str(url or '').strip())
    except Exception:
        return '', '', '', ''
    host = (parsed.hostname or '').lower()
    port = f':{parsed.port}' if parsed.port else ''
    netloc = f'{host}{port}' if host else ''
    path = unquote(parsed.path or '/')
    if path != '/':
        path = path.rstrip('/')
    query = parsed.query or ''
    normalized = f'{parsed.scheme.lower()}://{netloc}{path}'
    if query:
        normalized = f'{normalized}?{query}'
    return host, path, query, normalized


def _is_wechat_fetch_url(url: str) -> bool:
    host, path, _, _ = _source_verify_url_parts(url)
    return host in _WECHAT_HOSTS or (host == 'mp.weixin.qq.com' and path.startswith('/s'))


def _source_verify_urls_from_result(payload: dict | None) -> list[str]:
    rv = (payload or {}).get('result') if isinstance(payload, dict) else None
    if not isinstance(rv, dict):
        return []
    urls: list[str] = []
    for item in rv.get('results') or []:
        if not isinstance(item, dict):
            continue
        # Prefer real_url for wechat_search; url can be a Sogou redirect shell.
        for key in ('real_url', 'url'):
            value = item.get(key)
            if isinstance(value, str) and value.startswith(('http://', 'https://')):
                urls.append(value.strip())
    return urls


def _source_verify_score(target_url: str, candidate_url: str) -> int:
    target_host, target_path, target_query, target_norm = _source_verify_url_parts(target_url)
    cand_host, cand_path, cand_query, cand_norm = _source_verify_url_parts(candidate_url)
    if not target_host or not cand_host:
        return 0
    if cand_norm == target_norm:
        return 100
    # Common redirect/canonical cases: same page path, query differs.
    if cand_host == target_host and cand_path == target_path and target_path:
        return 90
    if _is_wechat_fetch_url(target_url) and cand_host == 'mp.weixin.qq.com' and cand_path.startswith('/s'):
        return 82
    if cand_host == target_host and target_path and target_path != '/' and (
        cand_path.startswith(target_path) or target_path.startswith(cand_path)
    ):
        return 72
    if cand_host == target_host and not target_query:
        return 55
    return 0


def _source_verify_best_candidate(target_url: str, turn_state: ToolTurnState, extra_urls: list[str] | None = None) -> str:
    candidates: list[str] = []
    try:
        candidates.extend(sorted(turn_state.known_urls() | set(turn_state.search_returned or set())))
    except Exception:
        pass
    candidates.extend(extra_urls or [])
    best_url = ''
    best_score = 0
    for candidate in candidates:
        if not isinstance(candidate, str) or not candidate.startswith(('http://', 'https://')):
            continue
        score = _source_verify_score(target_url, candidate)
        if score > best_score:
            best_score = score
            best_url = candidate
    # 80+ means exact/canonical/same-path or a verified WeChat article URL.
    return best_url if best_score >= 80 else ''


def _source_verify_query_terms(url: str, args: dict) -> list[str]:
    terms: list[str] = []
    for key in ('title', 'query', 'keyword', 'name'):
        value = args.get(key) if isinstance(args, dict) else None
        if isinstance(value, str) and len(value.strip()) >= 2:
            terms.append(value.strip())
    host, path, query, _ = _source_verify_url_parts(url)
    if not _is_wechat_fetch_url(url):
        if url:
            terms.append(str(url).strip())
        path_terms = re.sub(r'[\W_]+', ' ', unquote(path or ''), flags=re.UNICODE).strip()
        if host and path_terms:
            terms.append(f'{host} {path_terms}')
        if host and query:
            query_terms = re.sub(r'[\W_]+', ' ', unquote(query), flags=re.UNICODE).strip()
            if query_terms:
                terms.append(f'{host} {query_terms[:120]}')
    if host:
        terms.append(host)
    deduped: list[str] = []
    seen: set[str] = set()
    for term in terms:
        normalized = ' '.join(term.split())
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        deduped.append(normalized[:280])
    return deduped[:3]


def _source_verify_site_query(query: str, site_host: str) -> str:
    q = ' '.join(str(query or '').split())
    if not q:
        return f'site:{site_host}'
    if f'site:{site_host}' in q.lower():
        return q
    return f'{q} site:{site_host}'


def _build_source_verify_search_plan(
    url: str,
    args: dict,
    allowed_tools,
) -> list[tuple[str, dict]]:
    allowed = set(allowed_tools or ())
    queries = _source_verify_query_terms(url, args)
    plan: list[tuple[str, dict]] = []
    is_wechat = _is_wechat_fetch_url(url)

    if is_wechat:
        if 'web_search' in allowed:
            for query in queries:
                plan.append(('web_search', {
                    'query': _source_verify_site_query(query, 'mp.weixin.qq.com'),
                    'max_results': 6,
                }))
        if 'wechat_search' in allowed:
            for query in queries:
                plan.append(('wechat_search', {
                    'query': query,
                    'search_type': 'article',
                    'max_results': 6,
                }))
        return plan

    if 'web_search' in allowed:
        for query in queries:
            plan.append(('web_search', {
                'query': query,
                'max_results': 6,
            }))
    return plan


def _source_verify_retry_message(url: str, is_wechat: bool, attempt_started: bool) -> str:
    if is_wechat:
        if attempt_started:
            return (
                f'该公众号链接尚未通过搜索结果验证: {url} 。'
                '系统已自动先用公众号搜索确认来源，并在必要时回退到 '
                '`site:mp.weixin.qq.com` 站内搜索；暂未定位到可直接读取的正文链接。'
                '请补充更完整的文章标题、公众号名称或原始链接后重试。'
            )
        return (
            f'该公众号链接尚未通过搜索结果验证: {url} 。'
            '系统会先用公众号搜索确认来源，再重试读取正文。'
        )
    if attempt_started:
        return (
            f'该链接尚未通过搜索结果验证: {url} 。'
            '系统已自动先搜索确认来源后再重试读取，但暂未找到可直接读取的目标链接。'
            '请补充更完整的标题、域名或关键词后重试。'
        )
    return (
        f'该链接尚未通过搜索结果验证: {url} 。'
        '系统会先搜索确认来源后再重试读取。'
    )


async def _attempt_source_verify_and_fetch(
    spec: dict,
    turn_state: ToolTurnState,
    allowed_tools,
    tool_ctx: dict,
    reject_code: str,
    reject_reason: str,
    sid: int,
    round_idx: int,
) -> dict | None:
    """Auto-verify a rejected fetch URL by searching, then retry the fetch once.

    This is an internal orchestration layer: it is intentionally not exposed as
    a model-callable tool. The model asked to fetch a URL, policy rejected it
    because the URL was not verified, so the backend searches for the canonical
    source and retries only if the URL is confirmed by search results.
    """
    if reject_code not in _SOURCE_VERIFY_REJECT_CODES:
        return None
    name = spec.get('name')
    args = spec.get('args_obj') if isinstance(spec.get('args_obj'), dict) else {}
    if name not in {'fetch_url', 'wechat_fetch'}:
        return None
    url = (args.get('url') or '').strip() if isinstance(args.get('url'), str) else ''
    if not url.startswith(('http://', 'https://')):
        return None

    attempted = getattr(turn_state, '_source_verify_attempted', set())
    if not isinstance(attempted, set):
        attempted = set()
    attempt_key = f'{name}:{url}'
    if attempt_key in attempted:
        return None
    attempted.add(attempt_key)
    setattr(turn_state, '_source_verify_attempted', attempted)

    allowed = set(allowed_tools or ())
    candidate = _source_verify_best_candidate(url, turn_state)
    verification_meta = {
        'requested_url': url,
        'policy_code': reject_code,
        'policy_reason': reject_reason[:240],
        'verified_by': 'known_url' if candidate else '',
        'queries': [],
    }
    is_wechat = _is_wechat_fetch_url(url)
    search_plan = _build_source_verify_search_plan(url, args, allowed)
    verification_meta['workflow'] = (
        'web_search(site:mp.weixin.qq.com) -> source_verify -> wechat_fetch; wechat_search backup'
        if is_wechat else
        'web_search -> source_verify -> fetch_url'
    )

    for search_name, search_args in search_plan:
        if candidate:
            break
        v_search = tool_policy_validate(search_name, search_args, turn_state)
        if not v_search.ok:
            continue
        verification_meta['queries'].append({
            'tool': search_name,
            'query': search_args.get('query', ''),
        })
        try:
            search_result = await execute_tool(
                search_name,
                json.dumps(search_args, ensure_ascii=False),
                ctx=tool_ctx,
            )
        except Exception as exc:
            _log(f'sid={sid} round {round_idx} SOURCE_VERIFY {search_name} '
                 f'raised {type(exc).__name__}: {str(exc)[:120]}')
            continue
        record_tool_execution(turn_state, search_name, search_args, search_result)
        extra_urls = _source_verify_urls_from_result(search_result)
        candidate = _source_verify_best_candidate(url, turn_state, extra_urls)
        _log(f'sid={sid} round {round_idx} SOURCE_VERIFY {search_name} '
             f'query={search_args.get("query", "")[:80]!r} urls={len(extra_urls)} '
             f'candidate={candidate[:120]!r}')
        if candidate:
            verification_meta['verified_by'] = search_name
            break

    if not candidate:
        return {
            'ok': False,
            'error': _source_verify_retry_message(
                url,
                is_wechat=is_wechat,
                attempt_started=bool(search_plan),
            ),
            '_policy_rejected': True,
            '_policy_code': reject_code,
            '_source_verify': {
                **verification_meta,
                'ok': False,
                'verified_url': '',
                'fetch_tool': 'wechat_fetch' if is_wechat else 'fetch_url',
            },
        }

    fetch_name = 'wechat_fetch' if _is_wechat_fetch_url(candidate) and 'wechat_fetch' in allowed else name
    if fetch_name not in allowed and name not in allowed:
        return None
    if fetch_name not in allowed:
        fetch_name = name
    fetch_args = {**args, 'url': candidate}
    if fetch_name == 'wechat_fetch':
        fetch_args.setdefault('max_chars', 10000)
    else:
        fetch_args.setdefault('max_chars', 15000)

    # Re-run policy against the canonical URL now registered by search.
    v_fetch = tool_policy_validate(fetch_name, fetch_args, turn_state)
    if not v_fetch.ok:
        _log(f'sid={sid} round {round_idx} SOURCE_VERIFY verified candidate rejected '
             f'{fetch_name}: {v_fetch.code} {v_fetch.reject_reason[:120]}')
        return None

    spec['name'] = fetch_name
    spec['args_obj'] = fetch_args
    spec['args_str'] = json.dumps(fetch_args, ensure_ascii=False)
    result = await execute_tool(fetch_name, spec['args_str'], ctx=tool_ctx)
    record_tool_execution(turn_state, fetch_name, fetch_args, result)
    result['_source_verify'] = {
        **verification_meta,
        'ok': bool(result.get('ok')),
        'verified_url': candidate,
        'fetch_tool': fetch_name,
    }
    return result


def _should_defer_tool_mode_streaming(turn_state: ToolTurnState) -> bool:
    if getattr(turn_state, '_final_answer_streaming', False):
        return False
    return bool(
        getattr(turn_state, 'search_returned', None)
        or getattr(turn_state, 'fetch_attempted', None)
        or getattr(turn_state, 'verified_sources', None)
    )


def _build_unverified_citation_repair_prompt(content: str, turn_state: ToolTurnState) -> str:
    urls = _unverified_citation_urls(content, turn_state)
    if not urls:
        return ''
    verified = sorted((getattr(turn_state, 'verified_sources', {}) or {}).keys())
    lines = [
        '## ⛔ 引用校验失败',
        '',
        '你的上一版答案包含未通过正文读取校验的 URL。搜索结果摘要不能作为最终引用来源。',
        '请重写上一版答案：删除这些 URL，或改为只引用已验证来源；不要再调用已经失败的链接。',
        '',
        '必须删除这些 URL：',
        *[f'- {url}' for url in urls],
    ]
    if verified:
        lines.extend([
            '',
            '允许引用的 verified sources：',
            *[f'- {url}' for url in verified[:20]],
        ])
    else:
        lines.extend([
            '',
            '当前没有任何 verified source。请只给出无法完成来源校验的说明，不要输出参考来源链接。',
        ])
    return '\n'.join(lines).strip()


def _should_suppress_pre_tool_content(manual_matches: list[dict]) -> bool:
    return any(
        m.get('forced') and (
            m.get('name') == 'kb_query'
            or m.get('suppress_pre_tool_content')
        ) and not m.get('preserve_pre_tool_content')
        for m in (manual_matches or [])
    )


def _effective_allowed_tools(base_allowed, enable_tools: bool, has_skill: bool, has_kb: bool, intent: str) -> tuple[str, ...]:
    if not enable_tools:
        return ()
    allowed = list(base_allowed or ())
    if has_skill and intent not in {'greeting', 'clarification_needed'} and 'load_reference' not in allowed:
        allowed.append('load_reference')
    if has_kb and intent != 'greeting' and 'kb_query' not in allowed:
        allowed.append('kb_query')
    return tuple(allowed)


_MAX_ACTIVE_KB_IDS = 20
_MAX_ACTIVE_KB_DOCS = 100


def _normalize_active_kb_ids(raw) -> list[int]:
    if raw in (None, ''):
        return []
    if not isinstance(raw, list):
        raise HTTPException(status_code=400, detail='activeKbIds 必须是整数数组')
    out: list[int] = []
    seen = set()
    for item in raw:
        try:
            kb_id = int(item)
        except (TypeError, ValueError):
            raise HTTPException(status_code=400, detail='activeKbIds 必须是整数数组')
        if kb_id <= 0 or kb_id in seen:
            continue
        seen.add(kb_id)
        out.append(kb_id)
        if len(out) > _MAX_ACTIVE_KB_IDS:
            raise HTTPException(status_code=400, detail=f'activeKbIds 超过 {_MAX_ACTIVE_KB_IDS} 个上限')
    return out


def _normalize_active_kb_docs(raw) -> dict[int, list[str]]:
    if raw in (None, ''):
        return {}
    if not isinstance(raw, list):
        raise HTTPException(status_code=400, detail='activeKbDocs 必须是对象数组')
    out: dict[int, list[str]] = {}
    seen: set[tuple[int, str]] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise HTTPException(status_code=400, detail='activeKbDocs 必须是对象数组')
        try:
            kb_id = int(item.get('kb_id') or item.get('kbId'))
        except (TypeError, ValueError):
            continue
        filename = str(item.get('filename') or item.get('source_file') or '').strip()
        if kb_id <= 0 or not filename:
            continue
        marker = (kb_id, filename)
        if marker in seen:
            continue
        seen.add(marker)
        out.setdefault(kb_id, []).append(filename)
        if len(seen) > _MAX_ACTIVE_KB_DOCS:
            raise HTTPException(status_code=400, detail=f'activeKbDocs 超过 {_MAX_ACTIVE_KB_DOCS} 个上限')
    return out


async def _resolve_owned_kb_ids(db: AsyncSession, user_id: int, raw) -> list[int]:
    kb_ids = _normalize_active_kb_ids(raw)
    if not kb_ids:
        return []
    rows = await db.execute(
        select(KnowledgeBase.id).where(
            KnowledgeBase.user_id == user_id,
            KnowledgeBase.id.in_(kb_ids),
        )
    )
    owned = set(rows.scalars().all())
    return [i for i in kb_ids if i in owned]


async def _resolve_owned_kb_docs(db: AsyncSession, user_id: int, raw) -> dict[int, list[str]]:
    docs_by_kb = _normalize_active_kb_docs(raw)
    if not docs_by_kb:
        return {}
    rows = await db.execute(
        select(KnowledgeBase.id).where(
            KnowledgeBase.user_id == user_id,
            KnowledgeBase.id.in_(list(docs_by_kb.keys())),
        )
    )
    owned = set(rows.scalars().all())
    return {kb_id: docs for kb_id, docs in docs_by_kb.items() if kb_id in owned}


def _build_search_plan_prompt(intent: TurnIntent, user_text: str) -> str:
    if intent.intent not in {'search_research', 'search_policy', 'url_fetch'}:
        return ''
    allowed = ', '.join(intent.allowed_tools)
    return (
        '## 🔎 搜索计划与证据规则\n\n'
        f'本轮用户最后一条消息是: `{str(user_text or "").strip()}`。\n'
        f'本轮允许的工具只有: {allowed}。\n'
        '搜索前先做查询规划,所有关键词必须围绕本轮用户最后一条消息的主题。\n'
        '除非用户明确说"继续/刚才/上面/这个/它",不要继承历史里的政策、城市、行业或上一轮查询词。\n'
        '为了提高全面性,优先使用多查询策略:中文查询、英文查询、问题反向查询各至少一种。\n'
        '为了提高准确性,优先抓取官方文档、权威技术博客、安全组织、论文或开源项目文档,并对关键结论做多源交叉验证。\n'
        '最终回答必须区分高可信多源结论与单一来源线索,引用时只使用已成功读取或搜索返回的真实 URL。'
    )


def _build_turn_tool_policy_prompt(intent: TurnIntent, allowed_tools: tuple[str, ...]) -> str:
    if not allowed_tools:
        return (
            '## 🧭 本轮工具策略\n\n'
            f'本轮意图分类: {intent.intent}。后端未开放任何工具。'
            '不要输出 tool_use 标签,不要声称已经搜索/抓取/计算。'
            '不要编造外部来源、实时检索结果、公众号读取结果或可追溯链接;'
            '如引用历史对话中已经存在的搜索资料,必须明确标注为"基于本对话已有资料",'
            '不得表述为本轮新检索。'
            '如问题需要实时信息或外部来源,明确提示需要开启联网工具后再检索。'
        )
    return (
        '## 🧭 本轮工具策略\n\n'
        f'本轮意图分类: {intent.intent}。\n'
        f'本轮唯一允许调用的工具: {", ".join(allowed_tools)}。\n'
        '不得调用未列出的工具;如果信息不足以安全使用工具,先向用户澄清。'
        '如果本轮使用搜索类工具,必须先把用户问题拆成语义维度,用多条差异化 query 交叉检索;'
        '不能只复用用户原句或几个表面关键词。搜索结果只用于选 URL,最终事实必须来自 fetch/read 成功的正文。'
    )

router = APIRouter(prefix='/api/chat', tags=['对话'])

MAX_CONTEXT_MESSAGES = 40

def _env_int(name: str, default: int, min_value: int, max_value: int) -> int:
    try:
        value = int(os.getenv(name, str(default)).strip())
    except (TypeError, ValueError):
        value = default
    if value < min_value:
        return min_value
    if value > max_value:
        return max_value
    return value

# 工具调用循环硬上限。原本只靠"模型不再发 tool_calls"自然结束 +
# 前端 AbortController 兜底,但任何 prompt-injection 或网关异常都可能
# 让模型"鬼打墙"持续刷工具,无监督的会话(后台触发、定时任务)就成为
# unbounded billing + 上游限速雪崩。OWASP LLM10 / audit REL-001 Critical 项。
MAX_ROUNDS = _env_int('KM_CHAT_MAX_ROUNDS', 12, 1, 128)
_VERIFIED_FINALIZE_THRESHOLD = _env_int('KM_CHAT_VERIFIED_FINALIZE_THRESHOLD', 8, 3, 30)
MAX_CONTEXT_TOKENS = _env_int('KM_CHAT_CONTEXT_TOKENS', 24000, 4000, 120000)
_DEEP_RESEARCH_MAX_ROUNDS = _env_int('KM_DEEP_RESEARCH_MAX_ROUNDS', 48, 24, 128)
_DEEP_RESEARCH_HEAVY_MAX_ROUNDS = _env_int(
    'KM_DEEP_RESEARCH_HEAVY_MAX_ROUNDS',
    64,
    _DEEP_RESEARCH_MAX_ROUNDS,
    128,
)

# P8 (2026-04-28): 按 intent 动态调整 max_rounds.
# deep_research 需要跨多轮 search→fetch→search 迭代, 默认 12 轮不够写丰富报告.
# search_research / search_policy 表现中等 — 18 轮能走完 1 次“补调表”.
# url_fetch / calculation / time / skill_discovery / ppt_generation 走默认 12 轮够够.
_MAX_ROUNDS_BY_INTENT = {
    'deep_research': _DEEP_RESEARCH_MAX_ROUNDS,
    'search_research': 18,
    'search_policy': 18,
}

def _max_rounds_for_turn(intent: str, topic_hint: str = '') -> int:
    if intent == 'deep_research':
        text = (topic_hint or '').lower()
        if any(marker.lower() in text for marker in _DEEP_RESEARCH_HEAVY_MARKERS):
            return _DEEP_RESEARCH_HEAVY_MAX_ROUNDS
    return _MAX_ROUNDS_BY_INTENT.get(intent, MAX_ROUNDS)


def _should_finalize_tool_loop(intent: str, turn_state: ToolTurnState) -> bool:
    if intent == 'deep_research':
        return False
    if intent not in {'search_policy', 'search_research'}:
        return False
    return len(getattr(turn_state, 'verified_sources', {}) or {}) >= _VERIFIED_FINALIZE_THRESHOLD


def _build_verified_finalize_prompt(turn_state: ToolTurnState) -> str:
    n_verified = len(getattr(turn_state, 'verified_sources', {}) or {})
    return (
        f'## ✅ 已达到正文证据充分阈值\n\n'
        f'后端已经成功读取 {n_verified} 个正文/结构化来源，足以回答用户问题。'
        f'现在必须停止继续搜索或抓取，直接基于“已验证来源清单”和上方 tool_result 从头输出完整最终答复。'
        f'不要再调用任何工具；不要引用未读取正文的搜索摘要。'
        f'不要写“之前的答复已涵盖”“无需额外操作”“继续深挖”“正在搜索”等过程说明。'
        f'如果资料仍有缺口，也要先给出当前已验证结论，再列出缺口和可追溯来源。'
        f'所有表格最后一列必须是 `信息源`，每一行都放可点击 Markdown 链接；'
        f'不要输出没有来源链接的空白来源列。'
    )


def _escape_md_link_label(label: str) -> str:
    text = re.sub(r'\s+', ' ', str(label or '').strip())
    return text.replace('[', '【').replace(']', '】').replace('\n', ' ')[:120] or '来源'


def _verified_sources_markdown_block(turn_state: ToolTurnState, max_sources: int = 20) -> str:
    sources = getattr(turn_state, 'verified_sources', {}) or {}
    if not sources:
        return ''

    items = list(sources.items())
    conf_order = {'high': 3, 'medium': 2, 'low': 1, '': 0}
    items.sort(key=lambda kv: (
        -conf_order.get(str((kv[1] or {}).get('confidence', '')), 0) if isinstance(kv[1], dict) else 0,
        -int((kv[1] or {}).get('char_count', 0) or 0) if isinstance(kv[1], dict) else 0,
    ))
    lines = [
        '',
        '---',
        '',
        '## 信息源清单',
        '',
        '以下链接均为本轮已成功读取正文/结构化内容的来源，用于追溯和复核：',
        '',
    ]
    seen: set[str] = set()
    n = 0
    for url, meta in items:
        if not isinstance(url, str) or not url.startswith(('http://', 'https://')) or url in seen:
            continue
        seen.add(url)
        n += 1
        if n > max_sources:
            break
        title = ''
        char_count = 0
        if isinstance(meta, dict):
            title = str(meta.get('title') or '').strip()
            char_count = int(meta.get('char_count', 0) or 0)
        host = (urlparse(url).hostname or '').lower()
        label = _escape_md_link_label(title or host or url)
        suffix = f' `{host}`' if host else ''
        if char_count:
            suffix += f' · {char_count}字'
        lines.append(f'{n}. [{label}]({url}){suffix}')
    return '\n'.join(lines) if n else ''


def _append_verified_sources_block(content: str, turn_state: ToolTurnState) -> str:
    text = str(content or '').rstrip()
    if not text:
        return text
    if '## 信息源清单' in text or '## 参考来源' in text or '## 资料来源' in text:
        return text
    block = _verified_sources_markdown_block(turn_state)
    if not block:
        return text
    return f'{text}\n{block}'

# Use a lazy body capture rather than `\{.*?\}` — non-greedy stops at the FIRST
# `}` it sees, which breaks on nested JSON (e.g. {"q":"{foo}"}). We validate the
# captured string with json.loads in parse_manual_tool_uses so malformed blocks
# get rejected cleanly.
TOOL_USE_REGEX = re.compile(
    r'<tool_use\s+name\s*=\s*"([^"]+)"\s*>\s*(.+?)\s*</tool_use>',
    re.DOTALL,
)
TOOL_CALL_MARKER_REGEX = re.compile(r'\[TOOL_CALL\]', re.IGNORECASE)

def sse(payload: dict) -> bytes:
    payload = dict(payload or {})
    payload.setdefault('schemaVersion', 1)
    payload.setdefault('source', 'chat')
    # Compatibility alias during migration: keep legacy names around where the
    # frontend still expects them.
    if payload.get('type') == 'session':
        payload.setdefault('type_legacy', 'session')
        return encode_sse_event(payload)
    if payload.get('type') == 'warn':
        payload.setdefault('type_legacy', 'warn')
        return encode_sse_event(payload)
    if payload.get('type') == 'error':
        payload.setdefault('type_legacy', 'error')
        return encode_sse_event(payload)
    choices = payload.get('choices')
    if isinstance(choices, list) and choices:
        first = choices[0] if isinstance(choices[0], dict) else {}
        delta = first.get('delta') or {}
        if isinstance(delta, dict) and delta.get('content') is not None and 'type' not in payload:
            c = delta.get('content') or ''
            payload = {
                'schemaVersion': 1,
                'source': 'chat',
                'type': 'content.delta',
                'delta': c,
                'chunk': c,
                'choices': choices,
                'type_legacy': 'content',
            }
            return encode_sse_event(payload)
        if isinstance(delta, dict) and any(k in delta for k in ('reasoning_content', 'reasoning', 'thinking')) and 'type' not in payload:
            rc = delta.get('reasoning_content') or delta.get('reasoning') or delta.get('thinking') or ''
            payload = {
                'schemaVersion': 1,
                'source': 'chat',
                'type': 'reasoning.delta',
                'delta': rc,
                'chunk': rc,
                'choices': choices,
                'type_legacy': 'think',
            }
            return encode_sse_event(payload)
    return encode_sse_event(payload)

def _log(msg: str):
    print(f'[chat] {msg}', file=sys.stderr, flush=True)


def _append_manual_tool_use(results: list[dict], name: str, args, raw: str) -> None:
    name = str(name or '').strip()
    if name not in TOOL_NAMES:
        return
    if isinstance(args, str):
        args_str = args.strip() or '{}'
        try:
            json.loads(args_str)
        except (ValueError, TypeError):
            return
    elif isinstance(args, dict):
        args_str = json.dumps(args, ensure_ascii=False)
    else:
        return
    results.append({'name': name, 'args': args_str, 'raw': raw})


def _parse_marker_tool_calls(text: str) -> list[dict]:
    """Parse `[TOOL_CALL] {"name": "...", "arguments": {...}}` fallback blocks."""
    if not text or '[TOOL_CALL]' not in text.upper():
        return []
    results: list[dict] = []
    decoder = json.JSONDecoder()
    for marker in TOOL_CALL_MARKER_REGEX.finditer(text):
        start = marker.end()
        while start < len(text) and text[start].isspace():
            start += 1
        try:
            payload, offset = decoder.raw_decode(text[start:])
        except (ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        name = payload.get('name') or payload.get('tool') or payload.get('function')
        args = (
            payload.get('arguments')
            if 'arguments' in payload
            else payload.get('args', {})
        )
        raw_end = start + offset
        close = re.match(r'\s*</tool_call>', text[raw_end:], flags=re.IGNORECASE)
        if close:
            raw_end += close.end()
        _append_manual_tool_use(results, name, args, text[marker.start():raw_end])
    return results


def _parse_json_tool_calls(text: str) -> list[dict]:
    if not text or '"tool_calls"' not in text:
        return []
    results: list[dict] = []
    decoder = json.JSONDecoder()
    for marker in re.finditer(r'\{', text):
        start = marker.start()
        try:
            payload, offset = decoder.raw_decode(text[start:])
        except (ValueError, TypeError):
            continue
        if not isinstance(payload, dict):
            continue
        calls = payload.get('tool_calls')
        if not isinstance(calls, list):
            continue
        raw = text[start:start + offset]
        before_count = len(results)
        for call in calls:
            if not isinstance(call, dict):
                continue
            fn = call.get('function') if isinstance(call.get('function'), dict) else {}
            name = fn.get('name') or call.get('name') or call.get('tool')
            args = (
                fn.get('arguments')
                if 'arguments' in fn
                else call.get('arguments') if 'arguments' in call
                else call.get('args', {})
            )
            _append_manual_tool_use(results, name, args, raw)
        if len(results) > before_count:
            break
    return results


def _parse_malformed_json_tool_calls(text: str) -> list[dict]:
    if not text or '"tool_calls"' not in text:
        return []
    results: list[dict] = []
    seen: set[tuple[str, str]] = set()
    name_matches = list(re.finditer(r'"name"\s*:\s*"([^"]+)"', text))
    for idx, match in enumerate(name_matches):
        name = match.group(1)
        end = name_matches[idx + 1].start() if idx + 1 < len(name_matches) else len(text)
        chunk = text[match.start():end]
        args = None
        query_match = re.search(r'"query"\s*:\s*"((?:\\"|[^"])*)"', chunk)
        if query_match:
            query = query_match.group(1).replace('\\"', '"').strip()
            if len(query.strip(' {}[]')) >= 2 and 'tool_calls' not in query:
                args = {'query': query}
        if args is None:
            url_match = re.search(r'https?://[^\s"\\}]+', chunk)
            if url_match:
                args = {'url': url_match.group(0)}
                max_chars_match = re.search(r'"max_chars"\s*:\s*(\d+)', chunk)
                if max_chars_match:
                    args['max_chars'] = int(max_chars_match.group(1))
        if args is None:
            continue
        marker = (name, json.dumps(args, ensure_ascii=False, sort_keys=True))
        if marker in seen:
            continue
        seen.add(marker)
        _append_manual_tool_use(results, name, args, text)
    return results


def _first_int(*values):
    for value in values:
        try:
            if value is None:
                continue
            return int(value)
        except (TypeError, ValueError):
            continue
    return None


def _normalize_usage_snapshot(raw_usage, *, model: str = '', source_idx: int = 0, latency_ms: int | None = None):
    if not isinstance(raw_usage, dict):
        return None
    prompt_tokens = _first_int(raw_usage.get('prompt_tokens'), raw_usage.get('input_tokens'))
    completion_tokens = _first_int(raw_usage.get('completion_tokens'), raw_usage.get('output_tokens'))
    total_tokens = _first_int(raw_usage.get('total_tokens'), raw_usage.get('tokens'))
    reasoning_tokens = _first_int(raw_usage.get('reasoning_tokens'))
    cached_tokens = _first_int(raw_usage.get('cached_tokens'))
    if total_tokens is None and prompt_tokens is not None and completion_tokens is not None:
        total_tokens = prompt_tokens + completion_tokens
    if total_tokens is None:
        return None
    usage = {'total_tokens': total_tokens}
    if prompt_tokens is not None:
        usage['prompt_tokens'] = prompt_tokens
    if completion_tokens is not None:
        usage['completion_tokens'] = completion_tokens
    if reasoning_tokens is not None:
        usage['reasoning_tokens'] = reasoning_tokens
    if cached_tokens is not None:
        usage['cached_tokens'] = cached_tokens
    if model:
        usage['model'] = str(model)
    usage['source_idx'] = int(source_idx or 0)
    if latency_ms is not None:
        usage['total_latency_ms'] = int(latency_ms)
    return usage


def _build_chat_stream_body(msgs: list, *, tool_schemas=None) -> dict:
    body = {
        'messages': msgs,
        'max_tokens': 16000,
        'stream': True,
        'temperature': 0.7,
        'stream_options': {'include_usage': True},
    }
    if tool_schemas:
        body['tools'] = tool_schemas
        body['tool_choice'] = 'auto'
    return body


def _build_tool_result_fallback(tool_calls: list[dict]) -> str:
    if not tool_calls:
        return ''
    lines = [
        '已完成工具调用，但模型没有生成最终总结。以下是工具返回的关键信息：',
        '',
    ]
    shown = 0
    for call in tool_calls:
        result = call.get('result') if isinstance(call, dict) else None
        args = call.get('args') if isinstance(call, dict) else {}
        name = str(call.get('name') or 'tool') if isinstance(call, dict) else 'tool'
        query = ''
        if isinstance(args, dict):
            query = str(args.get('query') or args.get('url') or args.get('name') or '')
        if not call.get('ok', False):
            err = str(call.get('error') or '工具调用失败')
            lines.extend([f'### {name}{f"：{query}" if query else ""}', f'- 失败原因：{err[:240]}', ''])
            shown += 1
            continue
        if isinstance(result, dict) and isinstance(result.get('results'), list):
            lines.append(f'### {name}{f"：{query}" if query else ""}')
            for item in result.get('results', [])[:5]:
                title = str(item.get('title') or item.get('name') or item.get('url') or '结果').strip()
                url = str(item.get('url') or '').strip()
                snippet = str(item.get('snippet') or item.get('summary') or item.get('content') or '').strip()
                lines.append(f'- [{title}]({url})' if url else f'- {title}')
                if snippet:
                    lines.append(f'  {snippet[:220]}')
            lines.append('')
            shown += 1
        elif isinstance(result, dict):
            summary = json.dumps(result, ensure_ascii=False, default=str)[:500]
            lines.extend([f'### {name}{f"：{query}" if query else ""}', summary, ''])
            shown += 1
        if shown >= 6:
            break
    return '\n'.join(lines).strip() if shown else ''


_FALSE_OFFLINE_PATTERNS = (
    '无法直接访问互联网',
    '无法访问互联网',
    '不能访问互联网',
    '不能直接联网',
    '无法直接联网',
    '无法联网',
    '不能联网',
    '无法浏览网页',
    '不能浏览网页',
    '没有实时数据',
    '训练数据截止',
    '知识截止',
)


_FALSE_TOOL_REFUSAL_PATTERNS = (
    '这个问题我暂时无法回答',
    '暂时无法回答',
    '让我们换个话题',
    '换个话题再聊',
    '不能回答这个问题',
    '无法回答这个问题',
)

_NON_FINAL_PROGRESS_PATTERNS = (
    '之前的答复已经涵盖',
    '无需额外操作',
    '我马上为你',
    '先启动第一轮',
    '现在立刻深读',
    '继续深挖',
    '继续深读',
    '正在整理最终答复',
)


def _contains_false_offline_claim(text: str) -> bool:
    normalized = re.sub(r'\s+', '', str(text or '').lower())
    return any(pattern.lower().replace(' ', '') in normalized for pattern in _FALSE_OFFLINE_PATTERNS)


def _contains_false_tool_refusal_claim(text: str) -> bool:
    normalized = re.sub(r'\s+', '', str(text or '').lower())
    return any(pattern.lower().replace(' ', '') in normalized for pattern in _FALSE_TOOL_REFUSAL_PATTERNS)


def _looks_like_non_final_progress(text: str) -> bool:
    normalized = re.sub(r'\s+', '', str(text or '').lower())
    return any(
        re.sub(r'\s+', '', pattern).lower() in normalized
        for pattern in _NON_FINAL_PROGRESS_PATTERNS
    )


def _clean_pre_tool_content_before_tool_execution(content: str, manual_matches: list[dict]) -> str:
    text = str(content or '').strip()
    if not text:
        return ''
    if any(m.get('forced') for m in (manual_matches or ())) and _contains_false_offline_claim(text):
        return ''
    return text


def _strip_leading_textual_tool_calls(content: str) -> str:
    text = str(content or '')
    if '"tool_calls"' not in text[:200]:
        return text
    body_marker = r'(?:根据|以下|综上|截至|从|基于|据|目前|最新|下面|这里)'
    stripped = text.lstrip()
    try:
        payload, offset = json.JSONDecoder().raw_decode(stripped)
        if isinstance(payload, dict) and isinstance(payload.get('tool_calls'), list):
            return stripped[offset:].lstrip()
    except (ValueError, TypeError):
        pass
    boundary = re.search(r'\}\s*\]\s*\}\s*(?=' + body_marker + r')', text)
    if boundary:
        prefix = text[:boundary.end()]
        if '"tool_calls"' in prefix and '"function"' in prefix:
            return text[boundary.end():].lstrip()
    if not re.search(body_marker, text):
        return '' if text.lstrip().startswith('{') and '"tool_calls"' in text else text
    return text


_TOOL_STREAM_MARKERS = ('<tool_use', '</tool_use', '[tool_call', '</tool_call', '"tool_calls"', "'tool_calls'")
_TOOL_STREAM_HOLDBACK_CHARS = 48


def _streamable_tool_mode_delta(content: str, flushed_len: int, *, final: bool = False) -> tuple[str, int]:
    text = str(content or '')
    start = max(0, min(int(flushed_len or 0), len(text)))
    if start >= len(text):
        return '', start
    if not final and start <= len(text) - len(text.lstrip()) and text.lstrip().startswith('{'):
        return '', start
    if not final and (_contains_false_offline_claim(text) or _contains_false_tool_refusal_claim(text)):
        return '', start
    lower = text.lower()
    marker_positions = [
        pos for marker in _TOOL_STREAM_MARKERS
        if (pos := lower.find(marker, start)) >= 0
    ]
    marker_at = min(marker_positions) if marker_positions else -1
    end = marker_at if marker_at >= 0 else len(text)
    if not final and marker_at < 0:
        end = max(start, end - _TOOL_STREAM_HOLDBACK_CHARS)
    if end <= start:
        return '', start
    return text[start:end], end


def _unflushed_tool_mode_content(cleaned_content: str, raw_content: str, flushed_len: int) -> str:
    cleaned = str(cleaned_content or '')
    raw = str(raw_content or '')
    sent = max(0, min(int(flushed_len or 0), len(raw)))
    if sent <= 0:
        return cleaned
    if cleaned == raw:
        return cleaned[sent:]
    sent_prefix = raw[:sent]
    if cleaned.startswith(sent_prefix):
        return cleaned[len(sent_prefix):]
    return ''


def _clean_visible_assistant_content(content: str) -> str:
    text = str(content or '')
    text = re.sub(r'[，,]\s*(?:置信|confidence)\s*=\s*(?:high|medium|low|高|中|低)(?=[）\)\],，,。;\s])', '', text, flags=re.IGNORECASE)
    text = re.sub(r'（\s*(?:置信|confidence)\s*=\s*(?:high|medium|low|高|中|低)\s*）', '', text, flags=re.IGNORECASE)
    text = re.sub(r'\(\s*(?:置信|confidence)\s*=\s*(?:high|medium|low|高|中|低)\s*\)', '', text, flags=re.IGNORECASE)
    return text


def _build_post_tool_result_prompt(turn_state: ToolTurnState, allowed_tools: tuple[str, ...], *, has_successful_tool: bool) -> str:
    if not has_successful_tool:
        return ''
    allowed = set(allowed_tools or ())
    known_urls = sorted(turn_state.known_urls() | set(turn_state.search_returned or set()))[:8]
    lines = [
        '## ✅ 工具结果已返回后的硬约束',
        '',
        '上一轮工具已经真实执行并返回结果。你现在已经拥有联网工具返回的数据。',
        '严禁再说“无法联网 / 不能访问互联网 / 没有实时数据 / 训练数据截止”等离线模型话术。',
        '必须基于上方 tool_result 中的真实结果继续完成用户问题。',
    ]
    if turn_state.search_returned and 'fetch_url' in allowed and not turn_state.fetch_succeeded:
        wechat_urls = [url for url in known_urls if '://mp.weixin.qq.com/s' in url]
        lines.extend([
            '',
            '当前只有搜索结果摘要，还没有成功深读正文。写最终答复前，必须调用 `fetch_url` 深读最相关 URL；',
            '如果某个 URL 抓取失败，就换另一个搜索结果继续抓取。可优先选择：',
            *[f'- {url}' for url in known_urls],
        ])
        if wechat_urls and 'wechat_fetch' in allowed:
            lines.extend([
                '',
                '其中 mp.weixin.qq.com/s 公众号文章必须调用 `wechat_fetch` 读取原文正文；不要只根据公众号搜索摘要作答。可优先选择：',
                *[f'- {url}' for url in wechat_urls],
            ])
    elif turn_state.search_returned:
        lines.extend([
            '',
            '如果不再调用工具，最终答复也必须明确说明“以下基于已返回的搜索结果整理”，并引用真实 URL。',
        ])
    return '\n'.join(lines).strip()


def parse_manual_tool_uses(text: str) -> list[dict]:
    """Find manual tool-use blocks inside streamed content.

    Supports the canonical `<tool_use name="X">{...}</tool_use>` format and
    gateway/model drift where tool calls are emitted as textual
    `[TOOL_CALL] {"name":"X","arguments":{...}} </tool_call>` blocks.
    """
    if not text:
        return []
    results = []
    if '<tool_use' in text:
        for m in TOOL_USE_REGEX.finditer(text):
            _append_manual_tool_use(results, m.group(1), m.group(2), m.group(0))
    results.extend(_parse_marker_tool_calls(text))
    json_matches = _parse_json_tool_calls(text)
    results.extend(json_matches)
    if not json_matches:
        results.extend(_parse_malformed_json_tool_calls(text))
    return results


@router.get('/sessions')
async def list_sessions(
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    archived: bool = False,
):
    """List chat sessions for the current user.

    `?archived=false` (default) → only active sessions (sidebar default view)
    `?archived=true`            → only archived sessions (history/recovery view)

    Pre-2026-05-04 there was no archived state; legacy rows have is_archived=0
    by migration default and are returned in the active list as expected.
    """
    result = await db.execute(
        select(ChatSession).where(
            ChatSession.user_id == user['user_id'],
            ChatSession.is_archived == archived,
        )
        .order_by(desc(ChatSession.updated_at)).limit(50)
    )
    rows = result.scalars().all()
    return {'sessions': [{
        'id': r.id, 'title': r.title, 'model': r.model, 'sourceIdx': r.source_idx,
        'updatedAt': str(r.updated_at), 'activeKbIds': r.active_kb_ids or [],
        'isArchived': bool(r.is_archived),
    } for r in rows]}


@router.post('/sessions')
async def create_session(request: Request, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    data = await request.json()
    active_kb_ids = await _resolve_owned_kb_ids(db, user['user_id'], data.get('activeKbIds', []))
    session = ChatSession(
        user_id=user['user_id'],
        title=data.get('title', '新对话'),
        # R10b: 默认改为生产真实可用的 model (历史 'gpt-5.4' 老 client 不传时直接 400).
        model=data.get('model', 'Pro/zai-org/GLM-5.1'),
        source_idx=data.get('sourceIdx', 0),
        system_prompt=data.get('systemPrompt', ''),
        active_kb_ids=active_kb_ids,
    )
    db.add(session)
    await db.commit()
    await db.refresh(session)
    return {'id': session.id, 'title': session.title, 'activeKbIds': session.active_kb_ids or []}


@router.get('/sessions/{sid}')
async def get_session(sid: int, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    session = await _get_session(db, sid, user['user_id'])
    if not session:
        raise HTTPException(status_code=404, detail='会话不存在')
    msgs = await db.execute(
        select(ChatMessage).where(ChatMessage.session_id == sid).order_by(ChatMessage.created_at)
    )
    messages = [{
        'id': m.id, 'role': m.role, 'content': m.content,
        # P1-2: 把推理流也返回给前端,reload 时折叠区不再空白。
        # 用 camelCase 跟其他字段保持一致(toolCalls/toolCallId/...)。
        'reasoningContent': m.reasoning_content or '',
        'toolCalls': m.tool_calls, 'toolCallId': m.tool_call_id,
        'files': m.files, 'time': str(m.created_at),
        'tokensUsed': m.tokens_used or 0, 'tokens_used': m.tokens_used or 0,
        'usage': m.usage or None,
    } for m in msgs.scalars().all()]
    return {
        'id': session.id,
        'title': session.title,
        'model': session.model,
        'sourceIdx': session.source_idx,
        'systemPrompt': session.system_prompt,
        'lastSkillId': session.last_skill_id or '',
        'activeKbIds': session.active_kb_ids or [],
        'messages': messages,
    }


# Frontend sends session field names in camelCase; storage columns are snake_case.
_UPDATE_CAMEL_TO_SNAKE = {'sourceIdx': 'source_idx', 'systemPrompt': 'system_prompt', 'activeKbIds': 'active_kb_ids'}
_UPDATE_ALLOWED = {'title', 'model', 'source_idx', 'system_prompt', 'active_kb_ids'}


@router.put('/sessions/{sid}')
async def update_session(sid: int, request: Request, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    # Verify ownership first — prior version silently returned ok:true for
    # foreign/nonexistent sessions, masking real bugs in the UI.
    session = await _get_session(db, sid, user['user_id'])
    if not session:
        raise HTTPException(status_code=404, detail='会话不存在')
    data = await request.json()
    normalized = {_UPDATE_CAMEL_TO_SNAKE.get(k, k): v for k, v in data.items()}
    values = {k: v for k, v in normalized.items() if k in _UPDATE_ALLOWED}
    if 'active_kb_ids' in values:
        values['active_kb_ids'] = await _resolve_owned_kb_ids(db, user['user_id'], values.get('active_kb_ids'))
    if not values:
        return {'ok': True, 'updated': 0}
    await db.execute(
        update(ChatSession).where(ChatSession.id == sid, ChatSession.user_id == user['user_id'])
        .values(**values)
    )
    await db.commit()
    return {'ok': True, 'updated': len(values)}


@router.delete('/sessions/{sid}')
async def delete_session(sid: int, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    # Check ownership BEFORE wiping messages. Before this fix, the message
    # delete had no user_id predicate — any logged-in user could call
    # DELETE /api/chat/sessions/<somebody-else's-id> and all of that session's
    # messages would be purged even though the ChatSession row stayed intact.
    session = await _get_session(db, sid, user['user_id'])
    if not session:
        raise HTTPException(status_code=404, detail='会话不存在')
    await db.execute(delete(ChatMessage).where(ChatMessage.session_id == sid))
    await db.execute(delete(ChatSession).where(ChatSession.id == sid, ChatSession.user_id == user['user_id']))
    await db.commit()
    return {'ok': True}


# ─────────────────────────────────────────────────────────────────────────
# 2026-05-04 (commit 5h Phase 2): Archive / unarchive endpoints.
# Closes the "改为归档" frontend stub. Soft-delete: sets is_archived=1 instead
# of removing rows, so users can recover. /sessions list filters by archived
# state (default ?archived=false) so archived sessions disappear from sidebar
# without losing data.
# ─────────────────────────────────────────────────────────────────────────


@router.post('/sessions/{sid}/archive')
async def archive_session(sid: int, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Soft-archive a session. Idempotent: archiving an already-archived
    session is a no-op success. updated_at is NOT bumped — archive should
    not move the session to "recent" position when it's later unarchived."""
    session = await _get_session(db, sid, user['user_id'])
    if not session:
        raise HTTPException(status_code=404, detail='会话不存在')
    if not session.is_archived:
        # Direct UPDATE bypasses the onupdate=func.now() side effect on
        # updated_at, preserving the original last-active time. We want
        # archive → unarchive → archive to keep the session's true recency.
        await db.execute(
            update(ChatSession)
            .where(ChatSession.id == sid, ChatSession.user_id == user['user_id'])
            .values(is_archived=True)
            .execution_options(synchronize_session=False)
        )
        await db.commit()
    return {'ok': True, 'isArchived': True}


@router.post('/sessions/{sid}/unarchive')
async def unarchive_session(sid: int, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Restore an archived session back to active. Idempotent."""
    session = await _get_session(db, sid, user['user_id'])
    if not session:
        raise HTTPException(status_code=404, detail='会话不存在')
    if session.is_archived:
        await db.execute(
            update(ChatSession)
            .where(ChatSession.id == sid, ChatSession.user_id == user['user_id'])
            .values(is_archived=False)
            .execution_options(synchronize_session=False)
        )
        await db.commit()
    return {'ok': True, 'isArchived': False}


@router.post('/sessions/{sid}/truncate')
async def truncate_messages(sid: int, request: Request, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    """Delete all messages in a session with id >= fromId.

    Used by the UI's "regenerate" flow — we drop the old user turn and the
    old assistant reply before re-sending, so the LLM doesn't see the same
    question twice (which produced confused double-answer continuations).
    """
    session = await _get_session(db, sid, user['user_id'])
    if not session:
        raise HTTPException(status_code=404, detail='会话不存在')
    data = await request.json()
    from_id = data.get('fromId')
    if not isinstance(from_id, int) or from_id < 1:
        raise HTTPException(status_code=400, detail='fromId 必须是正整数')
    res = await db.execute(
        delete(ChatMessage).where(ChatMessage.session_id == sid, ChatMessage.id >= from_id)
    )
    await db.commit()
    return {'ok': True, 'deleted': res.rowcount or 0}


@router.get('/downloads/{token}')
async def download_file(token: str):
    """Serve a file previously registered by a tool (e.g. generate_pptx).

    Intentionally UN-authenticated: the token itself is the capability
    (32 bytes URL-safe = 256 bits of entropy, unguessable). A plain `<a>`
    click from the browser wouldn't carry our Bearer token anyway — making
    this endpoint auth-required would break the click-to-download flow and
    force fetch()+Blob gymnastics in the frontend. The 24h TTL bounds the
    leak-if-chat-log-is-shared window; same threat model as a Google Drive
    "anyone with the link" URL.
    """
    entry = dl_service.resolve(token)
    if not entry:
        raise HTTPException(status_code=404, detail='下载链接已过期或无效')
    return FileResponse(
        path=entry['path'],
        filename=entry['filename'],
        media_type=entry.get('mime') or 'application/octet-stream',
    )


@router.post('/send')
@limiter.limit('60/minute')
async def send_message(request: Request, user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    # 2026-05-08 P1 fix (Bug #9): manual size check 必须先于读 body, 否则 36MB
    # 攻击 payload 会先吃满内存再被 Pydantic 拒. 拿 Content-Length 头快速判断.
    content_length = request.headers.get('content-length')
    if content_length:
        try:
            if int(content_length) > _MAX_CHAT_REQUEST_BYTES:
                raise HTTPException(status_code=413, detail=f'请求体过大({_MAX_CHAT_REQUEST_BYTES} bytes)')
        except ValueError:
            raise HTTPException(status_code=400, detail='Content-Length 非法')
    # Pydantic 顶层校验 (类型 / 长度 / 字段类型) — 失败抛 422 with detail.
    raw = await request.body()
    try:
        body = ChatSendIn.model_validate_json(raw)
    except Exception as e:  # pydantic.ValidationError + json 解析错误
        # 不暴露完整 ValidationError repr (含字段定义), 只取前 300 字符摘要.
        raise HTTPException(status_code=422, detail=f'入参校验失败: {str(e)[:300]}')
    data = body.model_dump(exclude_none=False)
    # 业务规则第二层防御 — secret 检测 / 文件大小 / 文件类型 等 imperative 规则,
    # 不适合放 Pydantic. Pydantic 主守类型, 这里主守内容.
    _validate_chat_payload(data)
    sid = data.get('sessionId')
    content = data.get('content', '')
    files = data.get('files', [])
    source_idx = data.get('sourceIdx', 0)
    # R10b (2026-05-07): 默认 'Pro/zai-org/GLM-5.1' = 生产 SiliconFlow 4 个 source
    # 都有的真实 model. 历史默认 'gpt-5.4' 不在生产任何 source.MODELS 里, 老 client
    # 不传 model 字段时会立即 400 报"服务调试中".
    model = data.get('model', 'Pro/zai-org/GLM-5.1')
    # R10b: 用 resolver 替代直接 validate+raise. 老 chat_sessions 里的孤儿
    # model 名 (gpt-5.4-mini 等 ~50 条) 通过 silent fallback 到 source 第一个真实
    # model + log warning, 不再 400. embedding 名/source_idx 越界等硬错误仍 400.
    try:
        resolved_model, fallback_used, fallback_reason = resolve_chat_model_with_fallback(
            source_idx, model,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if fallback_used:
        _log(
            f'[MODEL_FALLBACK] user={user["user_id"]} src={source_idx} '
            f'requested={model!r} → using={resolved_model!r} reason={fallback_reason}'
        )
    model = resolved_model
    source_idx = int(source_idx)
    skill_id = data.get('skillId', '')
    requested_enable_tools = data.get('enableTools', None)
    enable_tools = False if requested_enable_tools is False else bool(
        True if requested_enable_tools is None else requested_enable_tools
    )
    active_kb_ids = None
    if 'activeKbIds' in data:
        active_kb_ids = await _resolve_owned_kb_ids(db, user['user_id'], data.get('activeKbIds'))
    active_kb_docs = {}
    if 'activeKbDocs' in data:
        active_kb_docs = await _resolve_owned_kb_docs(db, user['user_id'], data.get('activeKbDocs'))

    # 生命周期日志 #1: 请求入口 — 记录完整入参快照.
    # 同一会话的后续所有 _log 都以 sid=<int> 开头, grep sid=<你的 sid>
    # 可以拿到从 REQUEST 到 STREAM_END/FAIL 的整个链路.
    _log(
        f'[REQUEST] sid={sid or "new"} user={user["user_id"]} '
        f'model={model} src={source_idx} skill={skill_id or "<none>"} '
        f'kbs={len(active_kb_ids or [])} kb_docs={sum(len(v) for v in active_kb_docs.values())} files={len(files or [])} '
        f'enable_tools={enable_tools} content_len={len(content)} '
        f'preview={(content or "")[:80]!r}'
    )

    if not sid:
        session = ChatSession(
            user_id=user['user_id'],
            title=content[:30] or '新对话',
            model=model,
            source_idx=source_idx,
            active_kb_ids=active_kb_ids or [],
        )
        db.add(session)
        await db.commit()
        await db.refresh(session)
        sid = session.id
    else:
        session = await _get_session(db, sid, user['user_id'])
        if not session:
            raise HTTPException(status_code=404, detail='会话不存在')
        if active_kb_ids is not None:
            session.active_kb_ids = active_kb_ids

    user_msg = ChatMessage(session_id=sid, role='user', content=content, files=files if files else None)
    db.add(user_msg)
    await db.commit()

    # Persist last skill used so reloading this session restores the badge
    session_updates = {
        'updated_at': func.now(),
        'last_skill_id': (skill_id or ''),
    }
    if active_kb_ids is not None:
        session_updates['active_kb_ids'] = active_kb_ids
    await db.execute(
        update(ChatSession).where(
            ChatSession.id == sid,
            ChatSession.user_id == user['user_id'],
        ).values(**session_updates)
    )
    await db.commit()

    # P4 (2026-04): _get_context 现在返回 (summary_text, history)。
    # summary_text 仅在跨阈值且后台摘要任务已完成后才非空,
    # 否则返回 '' 走原有 last-N-messages 兜底。
    summary_text, history = await _get_context(
        db, sid, source_idx=source_idx, model=model,
    )

    # Snapshot session fields we'll need inside the streaming generator -
    # the request-scoped `db` above will be closed by FastAPI once we return
    # the StreamingResponse, so we open a fresh session inside event_stream().
    session_title = session.title
    session_system_prompt = session.system_prompt or ''

    user_parts = _build_user_content(content, files)

    skill_prompt = ''
    skill_name_display = ''
    if skill_id:
        skill = get_skill_by_id(skill_id)
        if skill:
            skill_name_display = skill.get('name') or skill_id
            skill_prompt = build_skill_system_prompt(skill)

    user_text_for_check = (content or '').strip()
    has_history = len(history) > 1  # history 含本轮 user msg,>1 表示有更早的轮次
    turn_intent = _classify_turn_intent(user_text_for_check, files, has_history)
    allowed_tool_names = _effective_allowed_tools(
        turn_intent.allowed_tools,
        enable_tools,
        bool(skill_prompt),
        bool(session.active_kb_ids or active_kb_docs),
        turn_intent.intent,
    )
    suppress_tools_for_turn = not bool(allowed_tool_names)
    ignore_history_for_turn = turn_intent.history_mode == 'ignore'
    effective_enable_tools = bool(allowed_tool_names)

    # Ordering strategy: skill must be LAST so the model gives it the highest
    # recency weight. Date / base_system / tool guide first; then the mission.
    system_segments = [_current_date_prompt()]
    base_system = session_system_prompt.strip()
    if base_system:
        system_segments.append(base_system)
    # P4 (2026-04): 早期对话压缩摘要 (滑动窗口外的部分)。放在 base_system
    # 之后、tool/skill prompt 之前 — 算会话背景, 比工具用法/技能任务低优先级,
    # 但比当前轮意图(由 history 末尾承载)早。带显式分隔符 + 标签防止模型把
    # 它当成自己的输出风格(参见 _get_context 注释里的 format-mimicry 事故)。
    if summary_text:
        system_segments.append(
            '════════════════════════════════════════════════\n'
            '📋 早期对话摘要 (system note,不是你写的)\n'
            '════════════════════════════════════════════════\n'
            f'{summary_text}\n'
            '════════════════════════════════════════════════\n'
            '以上是本会话更早轮次的压缩摘要,仅作背景参考。'
            f'后续 history 中是最近的 {SUMMARY_RECENT_KEEP} 条原始对话,'
            '请根据用户最新一条消息回复。'
        )
    # P0 (2026-04): 按意图拆分工具提示, 替代旧的统一 TOOL_USAGE_PROMPT。
    # 旧版只在 search/url 意图下注入 6000 字大块, 现在 calculation / time / skill_discovery
    # / ppt_generation 也能拿到针对性的轻量提示(每段 ~10 行), 而 search_research 不再被
    # 微信工作流 + 政策年份铁律污染。greeting / clarification_needed / general_chat 仍走
    # 下面的反问/纯聊路径, 不调用 build_tool_prompt。
    if effective_enable_tools and turn_intent.intent in _TOOL_PROMPT_INTENTS:
        system_segments.append(build_tool_prompt(turn_intent.intent, has_skill=bool(skill_prompt)))
    system_segments.append(_build_turn_tool_policy_prompt(turn_intent, allowed_tool_names if effective_enable_tools else ()))
    search_plan_prompt = _build_search_plan_prompt(turn_intent, user_text_for_check) if effective_enable_tools else ''
    if search_plan_prompt:
        system_segments.append(search_plan_prompt)

    # P1 (2026-04): AdvisoryPlanner — 后端启发式生成 3-5 条候选 query 作为建议,
    # 不强制. 与上面 _build_search_plan_prompt (只讲原则) 互补 — 这里给具体候选.
    # 仅在 search 类意图启用; url_fetch / time / calculation 等不出建议.
    if effective_enable_tools:
        advisory = build_advisory_plan_prompt(user_text_for_check, turn_intent.intent)
        if advisory:
            system_segments.append(advisory)
    if turn_intent.intent == 'greeting':
        system_segments.append(
            '本轮用户输入是单纯问候。不要延续历史话题,不要调用或输出任何工具调用,'
            '只需自然简短地打招呼,并询问用户接下来需要什么帮助。'
        )
    elif turn_intent.intent == 'clarification_needed':
        system_segments.append(
            '本轮用户输入很短或高度模糊。系统已禁用本轮工具调用。'
            '不要输出 tool_use 标签,不要根据历史话题主动搜索;如不确定,先反问澄清。'
        )

    # ★ R3++ 紧急修复 (2026-04-26): "空 content + 长 reasoning" 防御层。
    # 真实事故: GLM-5.1 跑了 811 字英文 reasoning 后, 没发 content 帧就 [DONE] 了, 用户
    # 看到一片空白. 后端 + 前端都加了 fallback 兜底文案, 但更根本的修复是在 prompt 里
    # 直接告诉模型: 无论 reasoning 多长, 最终必须输出非空 content (普通 assistant 文本).
    # 这不强迫模型停止 reasoning, 只强调 reasoning 之后必须有面向用户的回复.
    # 对非 reasoning 模型这条 prompt 等同 no-op (它们本来就只发 content), 所以无副作用.
    system_segments.append(
        '════════════════════════════════════════════════\n'
        '## ⚠ 答复完整性铁律 (适用所有模型, reasoning 模型重点关注)\n\n'
        '无论你内部做了多少 reasoning / 思考 / 自我对话, **最终必须给用户一个**:\n\n'
        '1. **非空的、面向用户的中文回复** (即 OpenAI 协议里的 `assistant.content` 字段)\n'
        '2. 即使 reasoning 中你判断"任务无法完成 / 信息不足 / 需要澄清", 也必须把这个判断'
        '**显式告诉用户**, 而不是只在 reasoning 里写完就停止输出\n'
        '3. 即使你最后决定调用工具, 也至少要有一句 "我先帮你 XX..." 这样的预告 content\n\n'
        '**严禁的行为**: reasoning 完毕后直接 finish_reason=stop 但 content 为空 — '
        '这会让用户看到一片空白以为系统出错. 这种行为视为答复失败.\n'
        '════════════════════════════════════════════════'
    )

    # ★ 短输入 + 多轮历史 防御层 (现在是话题锚定的唯一防线 — 见 _get_context 注释)。
    #   2026-04 真实事故: 用户在同会话里搜过湖南/邵阳政策,然后只发"NH"两字,
    #   模型立即继续疯搜。user message 本身的旧文本(如 "我想了解湖南 AI 补贴")
    #   留在历史里作为 anchor,模型把"NH"误读成"湖南"的英文缩写继续政策检索。
    #   本段在 system role 里强制提示模型: 当本轮 user 输入 ≤ 6 个字符且历史不空时,
    #   先反问澄清,不要靠历史推断。走 system role 是关键 — 走 assistant content
    #   会被模型当成"我自己的输出风格"复读给用户(format mimicry)。
    if user_text_for_check and len(user_text_for_check) <= 6 and has_history:
        system_segments.append(
            '════════════════════════════════════════════════\n'
            '## ⚠ 极短输入防御规则 (本轮强制生效)\n\n'
            f'本轮用户输入只有 {len(user_text_for_check)} 个字符:`{user_text_for_check}`。\n\n'
            '**这是高度模糊的输入。你的默认行为是:**\n\n'
            '1. **不要根据历史话题猜测意图** — 哪怕历史里有明显的话题(政策/课程/设计等),'
            '本轮用户没有明确说就**不算继续**。\n'
            '2. **不要立即调用工具** — 尤其是 web_search / wechat_search,这些会在'
            '错误的关键词上耗费时间并误导后续回答。\n'
            '3. **直接反问澄清** — 例如:\n'
            f'   - "你是说 `{user_text_for_check}` 这个缩写吗?能展开说一下你想了解什么吗?"\n'
            f'   - "我不太确定 `{user_text_for_check}` 指的是什么,可以补充几句吗?"\n'
            '4. **拒绝把缩写硬扩展为汉字** — 例如绝对不要把 "NH" 自动当成 "湖南" / "Nokia" / '
            '"New Hampshire" 等任何具体实体。这种推断在没有用户确认前一律错误。\n'
            '════════════════════════════════════════════════'
        )

    if skill_prompt:
        wrapped_skill = (
            f'════════════════════════════════════════════════\n'
            f'🎯 当前任务技能:**{skill_name_display}** (必须严格遵循下述工作流)\n'
            f'════════════════════════════════════════════════\n\n'
            f'{skill_prompt}\n\n'
            f'════════════════════════════════════════════════\n'
            f'## ⚖ 指令优先级声明\n\n'
            f'当**技能工作流**与**通用工具使用指南**冲突时,**技能优先**。\n'
            f'例如:\n'
            f'- 技能说"输出全部链接不筛选" → 照做,不要自作主张汇总\n'
            f'- 技能规定了输出格式/章节 → 严格按该格式输出,不要改模板\n'
            f'- 技能里引用的参考资料(references/*)是**第一手资料**,优先使用\n'
            f'工具只是执行技能工作流的手段,不要让工具的"整理/综合"指令盖过技能本身的产出规范。\n'
            f'════════════════════════════════════════════════'
        )
        system_segments.append(wrapped_skill)

    system_content = '\n\n'.join(system_segments).strip()

    _log(
        f'sid={sid or "new"} model={model} skill={skill_name_display or "<none>"} '
        f'intent={turn_intent.intent} history_mode={turn_intent.history_mode} '
        f'tools={effective_enable_tools} allowed={list(allowed_tool_names)} '
        f'requested_tools={enable_tools} suppress_tools={suppress_tools_for_turn} '
        f'system_len={len(system_content)} '
        f'segments=[date{",base" if base_system else ""}'
        f'{",tools" if effective_enable_tools else ""}'
        f'{",skill" if skill_prompt else ""}]'
    )

    msgs_for_api: list[dict] = []
    if system_content:
        msgs_for_api.append({'role': 'system', 'content': system_content})
    # History is already flattened by _get_context — tool traces live inside
    # assistant content as narration, so we just pass role+content through.
    history_for_api = [] if ignore_history_for_turn else history[:-1]
    for h in history_for_api:
        msgs_for_api.append({'role': h['role'], 'content': h['content']})
    msgs_for_api.append({'role': 'user', 'content': user_parts})

    async def event_stream():
        yield sse({'type': 'session', 'sessionId': sid})

        msgs = list(msgs_for_api)
        full_content = ''
        # P1-2: 跨轮累积 thinking 流。推理模型(o1/R1/claude-thinking)在 tool_call
        # 多轮里每轮都可能再 think 一次,这里全 concat 入库,前端按 \n--- 分轮渲染。
        full_reasoning = ''
        all_tool_calls: list[dict] = []
        tool_schemas = _filter_tool_schemas_by_allowed(get_tool_schemas(), allowed_tool_names) if effective_enable_tools else None

        # P5 (2026-04): 工具参数级策略校验状态。仅在本次 send_message 内累积,
        # 跨 user message 不复用 — 切话题时, 重复 query / 同 URL 不应被当成"重复"。
        # user_text 取本轮原文(未 strip 的 content), 提取里面用户主动给出的 URL,
        # 这样即使模型不先 search 也能直接 fetch 用户原文 URL。
        turn_state = ToolTurnState(
            user_text=content or '',
            user_provided_urls=extract_urls_from_text(content or ''),
        )
        # 政策自动沉淀(policy auto-ingest): 这一次 send_message 内触发的所有
        # fire-and-forget ingest tasks. [DONE] 之前 asyncio.wait(timeout=5s)
        # 收齐, flush 成一个 policy.auto_ingested SSE 事件; 未完成的 task
        # 留 add_done_callback 跑完, 不阻塞 stream 关闭. 详见模块顶部 hook 段.
        pending_policy_ingests: list[asyncio.Task] = []
        # 记录跨轮的最后一次上游错误。当某一轮 LLM 调用因配额/限速等原因失败,
        # ai_proxy 会推 {"error": ...}, chat.py L370 转为 type:error SSE 给前端,
        # 但循环不抛 Exception 而是 native_used=False/manual=[]/break 自然结束。
        # 如果不记录就会被当成"模型沉默",写一条 content='' 的 assistant 消息进库,
        # reload 时把前端 ⚠️ 提示覆盖掉。这里在 [DONE] 之前用它兜底注入 content。
        last_upstream_error: str | None = None
        # 标记 assistant message 是否已经持久化。finally 块里看到 False 就兜底
        # 写一条 partial — 主要是为了 CancelledError 路径(客户端断开/页面关闭)。
        # Python 3.8+ asyncio.CancelledError 直接继承 BaseException,
        # `except Exception` 接不住,以前会让 partial content + 已扣 token 同时丢失。
        persisted = False
        usage_snapshot = None
        stream_started_ms = time.time() * 1000.0

        async def _persist_assistant(content: str, tool_calls: list, reasoning: str = '', suffix: str | None = None, usage: dict | None = None):
            """统一的 assistant 消息持久化路径,正常完成 / 异常 / cancel 都走这里。
            幂等:任何分支多次调用都安全(commit 失败会自动 rollback,不抛出)。
            P1-2: reasoning 单独走 reasoning_content 列,不混进 content。
            """
            nonlocal persisted
            if persisted:
                return
            try:
                body = _clean_visible_assistant_content(content or '').rstrip()
                if suffix:
                    body = (body + '\n\n' + suffix) if body else suffix
                rc = (reasoning or '').strip() or None
                # 完全空 + 无工具调用 + 无 reasoning → 没东西可保存,跳过(避免水印消息污染历史)
                if not body and not tool_calls and not rc:
                    persisted = True
                    return
                msg = ChatMessage(
                    session_id=sid, role='assistant', content=body,
                    reasoning_content=rc,
                    tool_calls=tool_calls if tool_calls else None,
                    tokens_used=int(usage.get('total_tokens') or 0) if usage else 0,
                    usage=usage or None,
                )
                gdb.add(msg)
                await gdb.commit()
                persisted = True
            except Exception as e:
                _log(f'sid={sid} _persist_assistant failed: {type(e).__name__}: {e}')
                try:
                    await gdb.rollback()
                except Exception:
                    pass

        # 提到 try 外: cancel 在 try 入口前(罕见但可能)抛出时,
        # 下面 except CancelledError 的 _log 还能安全引用 round_idx。
        round_idx = 0

        # Open a fresh DB session because the request-scoped `db` above is
        # already closed by FastAPI after we returned the StreamingResponse.
        # P8: 按本轮 intent 动态调整 max rounds.
        max_rounds_for_turn = _max_rounds_for_turn(turn_intent.intent, turn_intent.topic_hint)

        async with async_session() as gdb:
            try:
                while True:
                    if round_idx >= max_rounds_for_turn:
                        warn = f'已达到工具调用轮数上限 ({max_rounds_for_turn} 轮, intent={turn_intent.intent}),停止以避免无限循环'
                        _log(f'sid={sid} {warn}')
                        last_upstream_error = (last_upstream_error or '') + ' / ' + warn if last_upstream_error else warn
                        yield sse({'type': 'warn', 'message': warn})
                        break
                    body = _build_chat_stream_body(msgs, tool_schemas=tool_schemas)

                    _log(f'round {round_idx} → sid={sid} model={model} src={source_idx} '
                         f'msgs={len(msgs)} tools={"YES" if tool_schemas else "NO"} '
                         f'(schema_count={len(tool_schemas) if tool_schemas else 0})')

                    round_content = ''
                    round_reasoning = ''
                    round_tcs: dict[int, dict] = {}
                    finish_reason = None
                    buffer = ''
                    round_content_flushed_len = 0

                    async for chunk in proxy_stream(source_idx, model, body):
                        buffer += chunk.decode('utf-8', errors='replace')
                        lines = buffer.split('\n')
                        buffer = lines.pop()
                        for line in lines:
                            line = line.strip()
                            if not line.startswith('data:'):
                                continue
                            payload = line[5:].strip()
                            if not payload or payload == '[DONE]':
                                continue
                            try:
                                j = json.loads(payload)
                            except Exception:
                                continue

                            usage = _normalize_usage_snapshot(
                                j.get('usage'),
                                model=model,
                                source_idx=source_idx,
                                latency_ms=int(time.time() * 1000.0 - stream_started_ms),
                            )
                            if usage:
                                usage_snapshot = usage

                            if 'error' in j and 'choices' not in j:
                                err_text = str(j.get('error'))[:400]
                                last_upstream_error = err_text
                                yield sse({'type': 'error', 'message': err_text})
                                continue

                            choice = (j.get('choices') or [{}])[0]
                            delta = choice.get('delta') or {}
                            if choice.get('finish_reason'):
                                finish_reason = choice['finish_reason']

                            c = delta.get('content') or ''
                            if c:
                                round_content += c
                                # If tools are enabled, some gateways emit textual tool
                                # blocks (`[TOOL_CALL]...`) through content before we can
                                # know whether this round is an answer or a manual tool
                                # call. Buffer per round and flush only after parsing, so
                                # raw tool syntax never leaks to the user UI.
                                if not effective_enable_tools:
                                    yield sse({'choices': [{'delta': {'content': c}}]})
                                elif _should_defer_tool_mode_streaming(turn_state):
                                    pass
                                else:
                                    safe_delta, safe_len = _streamable_tool_mode_delta(round_content, round_content_flushed_len)
                                    if safe_delta:
                                        round_content_flushed_len = safe_len
                                        yield sse({'choices': [{'delta': {'content': safe_delta}}]})

                            rc = delta.get('reasoning_content') or delta.get('reasoning') or delta.get('thinking') or ''
                            if rc:
                                # P1-2: 多轮工具调用时每轮 thinking 用分隔符隔开,前端能识别
                                if full_reasoning and not full_reasoning.endswith('\n'):
                                    pass  # 同轮内继续 concat,不加分隔
                                round_reasoning += rc
                                full_reasoning += rc
                                yield sse({'choices': [{'delta': {'reasoning_content': rc}}]})

                            for tc in (delta.get('tool_calls') or []):
                                # P2-1 修复: idx 偶尔是字符串("0") 或 None(协议不规范的上游)。
                                # 强转 int + fallback 0,确保后面 sorted(round_tcs.keys()) 不会
                                # 在 int/str 混合 key 上抛 TypeError 中断流。
                                raw_idx = tc.get('index', 0)
                                try:
                                    idx = int(raw_idx) if raw_idx is not None else 0
                                except (TypeError, ValueError):
                                    idx = 0
                                slot = round_tcs.setdefault(idx, {'id': '', 'name': '', 'args': ''})
                                if tc.get('id'):
                                    slot['id'] = tc['id']
                                fn = tc.get('function') or {}
                                if fn.get('name'):
                                    slot['name'] = fn['name']
                                if fn.get('arguments'):
                                    slot['args'] += fn['arguments']

                    # P1-1 修复: 此前 native_used 要求 finish_reason == 'tool_calls'。
                    # 但 DeepSeek-R1 / 部分 gateway 在 reasoning 模式下会发 finish='stop'
                    # 同时携带 tool_calls,被这条判断静默丢弃,用户得不到工具结果只看到模型自言自语。
                    # 现在: 只要 round_tcs 里有 name 字段非空的 tool_call 就执行,
                    # 异常 finish_reason 记日志便于运维诊断,不再静默丢失。
                    valid_round_tcs = {
                        i: tc for i, tc in round_tcs.items()
                        if tc.get('name') and _is_tool_allowed_for_turn(tc.get('name'), allowed_tool_names)
                    } if effective_enable_tools else {}
                    native_used = bool(valid_round_tcs)
                    if native_used and finish_reason and finish_reason != 'tool_calls':
                        _log(f'sid={sid} round {round_idx} ANOMALY: finish_reason={finish_reason!r} '
                             f'but {len(valid_round_tcs)} tool_calls present — still executing '
                             f'(previously dropped silently). Upstream protocol drift.')
                    manual_matches = [] if (native_used or not effective_enable_tools) else [
                        mm for mm in parse_manual_tool_uses(round_content)
                        if _is_tool_allowed_for_turn(mm.get('name'), allowed_tool_names)
                    ]
                    if (not native_used and not manual_matches and effective_enable_tools
                            and round_idx == 0):
                        manual_matches = _fallback_tool_uses_for_turn(
                            turn_intent,
                            user_text_for_check,
                            allowed_tool_names,
                            has_kb=bool(session.active_kb_ids or active_kb_docs),
                        )
                        if manual_matches:
                            _log(
                                f'sid={sid} round {round_idx} FORCED_TOOL_FALLBACK '
                                f'{[m.get("name") for m in manual_matches]} '
                                f'intent={turn_intent.intent}'
                            )

                    if (not native_used and not manual_matches and effective_enable_tools
                            and round_idx > 0):
                        manual_matches = _fallback_fetch_uses_after_search(
                            turn_state,
                            allowed_tool_names,
                        )
                        if manual_matches:
                            _log(
                                f'sid={sid} round {round_idx} FORCED_FETCH_AFTER_SEARCH '
                                f'{[m.get("name") for m in manual_matches]} '
                                f'search={len(turn_state.search_returned)} '
                                f'fetch_ok={len(turn_state.fetch_succeeded)}'
                            )

                    if (not native_used and not manual_matches and effective_enable_tools
                            and round_idx > 0):
                        manual_matches = _fallback_fetch_uses_for_unverified_citations(
                            round_content,
                            turn_state,
                            allowed_tool_names,
                        )
                        if manual_matches:
                            _log(
                                f'sid={sid} round {round_idx} FORCED_FETCH_UNVERIFIED_CITATION '
                                f'{[m.get("name") for m in manual_matches]}'
                            )

                    _log(f'round {round_idx} done: native_tools={len(valid_round_tcs)} finish={finish_reason} '
                         f'manual_tool_uses={len(manual_matches)} content_len={len(round_content)}')

                    if not native_used and not manual_matches:
                        raw_round_content = round_content
                        round_content = _clean_visible_assistant_content(_strip_leading_textual_tool_calls(round_content))
                        repair_prompt = (
                            _build_unverified_citation_repair_prompt(round_content, turn_state)
                            if effective_enable_tools and round_idx > 0 else ''
                        )
                        if repair_prompt:
                            repair_count = int(getattr(turn_state, '_citation_repair_count', 0) or 0)
                            if repair_count < 2:
                                assistant_msg = {'role': 'assistant', 'content': round_content}
                                if round_reasoning.strip():
                                    assistant_msg['reasoning_content'] = round_reasoning
                                msgs.append(assistant_msg)
                                msgs.append({'role': 'user', 'content': repair_prompt})
                                turn_state._citation_repair_count = repair_count + 1
                                round_idx += 1
                                _log(f'sid={sid} round {round_idx} INJECT citation_repair')
                                continue
                            safe = (
                                '本轮未能完成来源校验：模型输出中仍包含未通过正文读取校验的链接。'
                                '为避免引用搜索摘要或抓取失败页面，已阻止输出这些未验证来源。'
                            )
                            full_content = safe
                            if not round_content_flushed_len:
                                yield sse({'choices': [{'delta': {'content': safe}}]})
                            break
                        if all_tool_calls and _looks_like_non_final_progress(round_content):
                            repair_count = int(getattr(turn_state, '_non_final_progress_repair_count', 0) or 0)
                            if repair_count < 1:
                                msgs.append({
                                    'role': 'user',
                                    'content': (
                                        _build_verified_finalize_prompt(turn_state)
                                        + '\n\n上一轮输出仍是过程说明，不是正式答案。'
                                        + '现在必须直接给出完整最终答案，不能说前文已经涵盖。'
                                    ),
                                })
                                tool_schemas = None
                                turn_state._final_answer_streaming = True
                                turn_state._non_final_progress_repair_count = repair_count + 1
                                round_idx += 1
                                _log(f'sid={sid} round {round_idx} INJECT non_final_progress_repair')
                                continue
                            fallback = _build_tool_result_fallback(all_tool_calls)
                            if fallback:
                                full_content = fallback
                                _log(f'sid={sid} NON-FINAL-PROGRESS fallback applied '
                                     f'(round={round_idx}, tool_calls={len(all_tool_calls)})')
                                if not round_content_flushed_len:
                                    yield sse({'choices': [{'delta': {'content': fallback}}]})
                            break
                        if (
                            all_tool_calls
                            and any(tc.get('ok') for tc in all_tool_calls)
                            and (
                                _contains_false_offline_claim(round_content)
                                or _contains_false_tool_refusal_claim(round_content)
                            )
                        ):
                            fallback = _build_tool_result_fallback(all_tool_calls)
                            if fallback:
                                full_content = fallback
                                _log(f'sid={sid} FALSE-TOOL-REFUSAL suppressed after tools '
                                     f'(round={round_idx}, tool_calls={len(all_tool_calls)})')
                                if not round_content_flushed_len:
                                    yield sse({'choices': [{'delta': {'content': fallback}}]})
                            else:
                                full_content += round_content
                                if effective_enable_tools and round_content:
                                    delta = _unflushed_tool_mode_content(round_content, raw_round_content, round_content_flushed_len)
                                    if delta:
                                        yield sse({'choices': [{'delta': {'content': delta}}]})
                        else:
                            full_content += round_content
                            if effective_enable_tools and round_content:
                                delta = _unflushed_tool_mode_content(round_content, raw_round_content, round_content_flushed_len)
                                if delta:
                                    yield sse({'choices': [{'delta': {'content': delta}}]})
                        break

                    raw_round_content = round_content
                    cleaned_round_content = round_content
                    if manual_matches:
                        for mm in manual_matches:
                            raw = mm.get('raw') or ''
                            if raw:
                                cleaned_round_content = cleaned_round_content.replace(raw, '').strip()
                    cleaned_round_content = _clean_pre_tool_content_before_tool_execution(cleaned_round_content, manual_matches)
                    cleaned_round_content = _clean_visible_assistant_content(_strip_leading_textual_tool_calls(cleaned_round_content))
                    suppress_tool_round_content = native_used and not getattr(turn_state, '_final_answer_streaming', False)
                    if suppress_tool_round_content or _should_suppress_pre_tool_content(manual_matches):
                        cleaned_round_content = ''
                    full_content += cleaned_round_content
                    if effective_enable_tools and cleaned_round_content:
                        delta = _unflushed_tool_mode_content(cleaned_round_content, raw_round_content, round_content_flushed_len)
                        if delta:
                            yield sse({'choices': [{'delta': {'content': delta}}]})

                    tool_calls_json = []
                    if native_used:
                        # P1-1 修复: 只迭代 valid_round_tcs (有 name 的),
                        # 否则空 name 的 stub call 会在 execute_tool 里抛异常,
                        # 造成"空 tool_call → 红 toast → 用户困惑"的烂流程。
                        for idx in sorted(valid_round_tcs.keys()):
                            tc = valid_round_tcs[idx]
                            tc_id = tc['id'] or f'call_{round_idx}_{idx}'
                            tc_name = tc['name']  # 已确保非空
                            tc_args = tc['args'] or '{}'
                            tool_calls_json.append({
                                'id': tc_id, 'type': 'function',
                                'function': {'name': tc_name, 'arguments': tc_args},
                            })
                    else:
                        for mi, mm in enumerate(manual_matches):
                            tool_calls_json.append({
                                'id': f'manual_{round_idx}_{mi}', 'type': 'function',
                                'function': {'name': mm['name'], 'arguments': mm['args']},
                            })

                    if native_used:
                        # Some upstream gateways reject content:null — use empty string instead
                        assistant_msg = {
                            'role': 'assistant',
                            'content': cleaned_round_content or '',
                            'tool_calls': tool_calls_json,
                        }
                        if round_reasoning.strip():
                            assistant_msg['reasoning_content'] = round_reasoning
                        msgs.append(assistant_msg)
                    else:
                        assistant_msg = {
                            'role': 'assistant',
                            'content': round_content,
                        }
                        if round_reasoning.strip():
                            assistant_msg['reasoning_content'] = round_reasoning
                        msgs.append(assistant_msg)

                    manual_results_text = []

                    # Parse args for all tool calls and emit 'tool_call' SSE in original order,
                    # so the UI shows spinners immediately while we execute them in parallel.
                    call_specs = []
                    for tcj in tool_calls_json:
                        tc_id = tcj['id']
                        tc_name = tcj['function']['name']
                        tc_args = tcj['function']['arguments']
                        try:
                            args_obj = json.loads(tc_args) if tc_args.strip() else {}
                        except Exception:
                            args_obj = {'_raw': tc_args}
                        call_specs.append({'id': tc_id, 'name': tc_name, 'args_str': tc_args, 'args_obj': args_obj})
                        yield sse({
                            'type': 'tool.call.started',
                            'toolCallId': tc_id, 'name': tc_name, 'args': args_obj,
                            'id': tc_id, 'type_legacy': 'tool_call',
                        })

                    # Execute bounded in parallel — 3x faster when the round has multiple calls.
                    sem = asyncio.Semaphore(TOOL_CONCURRENCY)

                    # 后端注入隐式上下文(LLM schema 看不到):load_reference 等工具
                    # 需要知道当前 skill 才能定位 references/。
                    # kb_query 工具需要知道 active_kb_ids。
                    tool_ctx = {'user_id': user['user_id']}
                    if skill_id:
                        tool_ctx['skill_id'] = skill_id
                    if session.active_kb_ids:
                        tool_ctx['active_kb_ids'] = session.active_kb_ids
                    if active_kb_docs:
                        tool_ctx['active_kb_docs'] = active_kb_docs

                    async def _run_one(spec):
                        async with sem:
                            started_at_ms = time.time() * 1000.0
                            # 路由重写: 比如 fetch_url(mp.weixin.qq.com/...) → wechat_fetch(...).
                            # 模型不需要知道两个工具的差异,后端基于 host 自动选更可靠的实现.
                            # spec 在原地更新,后续 record_tool_execution / 日志都用重写后的 name.
                            rewritten_name, rewritten_args = tool_policy_rewrite(
                                spec['name'], spec['args_obj']
                            )
                            if rewritten_name != spec['name']:
                                _log(f'sid={sid} round {round_idx} REWRITE '
                                     f'{spec["name"]} → {rewritten_name}')
                                spec['name'] = rewritten_name
                                spec['args_obj'] = rewritten_args
                                try:
                                    spec['args_str'] = json.dumps(rewritten_args, ensure_ascii=False)
                                except Exception:
                                    spec['args_str'] = spec.get('args_str') or '{}'
                            # P5 (2026-04): 参数级策略校验. 拒绝时不走 execute_tool,
                            # 直接构造一条 ok=False 的 result, 把拒绝原因作为"对模型友好"
                            # 的提示喂回去, 让模型自我修正(换 query / 先 search 再 fetch).
                            #
                            # 注意并发: 同一 round 内多个 _run_one 协程并发,
                            # turn_state.used_queries 在 record_tool_execution 里 append.
                            # 如果模型在同一 round 发 2 个相同 query 的 web_search,
                            # 两个都会通过 validate (因为 record 还没发生), 各自执行一次,
                            # 这是一次重复浪费但不是死循环. 下一 round 再发相同 query 时会被拒.
                            # 严格防御需要"reserve+rollback"模式, 当前接受这个 trade-off.
                            v = tool_policy_validate(spec['name'], spec['args_obj'], turn_state)
                            if not v.ok:
                                _log(f'sid={sid} round {round_idx} POLICY {spec["name"]} → '
                                     f'REJECT[{v.code}] {v.reject_reason[:140]}')
                                verified_result = await _attempt_source_verify_and_fetch(
                                    spec,
                                    turn_state,
                                    allowed_tool_names,
                                    tool_ctx,
                                    v.code,
                                    v.reject_reason,
                                    sid,
                                    round_idx,
                                )
                                if verified_result is not None:
                                    verified_result['_tool_started_at_ms'] = started_at_ms
                                    verified_result['_tool_completed_at_ms'] = time.time() * 1000.0
                                    return verified_result
                                return {
                                    'ok': False,
                                    'error': v.reject_reason,
                                    '_policy_rejected': True,
                                    '_policy_code': v.code,
                                    '_tool_started_at_ms': started_at_ms,
                                    '_tool_completed_at_ms': time.time() * 1000.0,
                                }
                            try:
                                result = await execute_tool(spec['name'], spec['args_str'], ctx=tool_ctx)
                            except Exception as exc:
                                result = {'ok': False, 'error': f'{type(exc).__name__}: {exc}'}
                                result['_tool_started_at_ms'] = started_at_ms
                                result['_tool_completed_at_ms'] = time.time() * 1000.0
                                return result
                            # P5: 把成功执行的副作用归档(query 进 used_queries, 结果 URL
                            # 进 discovered_urls), 让本轮后续 tool_call 能引用这些状态.
                            record_tool_execution(turn_state, spec['name'], spec['args_obj'], result)
                            # 政策自动沉淀 hook (2026-05-19): search_policy 意图 +
                            # fetch_url/wechat_fetch 成功 + host 命中政府/公众号 + 非反爬
                            # 非搜索兜底 → fire-and-forget 推到 policy_vault 整理入库.
                            # 旁路本身的失败不该影响主流程, 任何意外都吞掉只打日志.
                            try:
                                should_ingest, payload = _should_auto_ingest_policy(
                                    turn_intent, spec['name'], spec['args_obj'], result,
                                )
                                if should_ingest:
                                    task = _spawn_policy_ingest(
                                        payload, user['user_id'], sid,
                                    )
                                    pending_policy_ingests.append(task)
                            except Exception as ingest_exc:
                                _log(f'sid={sid} policy auto-ingest hook crashed: '
                                     f'{type(ingest_exc).__name__}: {ingest_exc}')
                            result['_tool_started_at_ms'] = started_at_ms
                            result['_tool_completed_at_ms'] = time.time() * 1000.0
                            return result

                    results_in_order = await asyncio.gather(*[_run_one(s) for s in call_specs])

                    for spec, result in zip(call_specs, results_in_order):
                        tc_id = spec['id']
                        tc_name = spec['name']
                        args_obj = spec['args_obj']

                        if tc_name == 'fetch_url' and result.get('ok'):
                            rv = result.get('result') or {}
                            chars = rv.get('char_count', 0) if isinstance(rv, dict) else 0
                            if chars < 200:
                                rv['_warn_empty'] = True
                                rv['_instruction'] = (
                                    f'本次抓取只返回 {chars} 字有效内容,可能是 404 / 验证码 / 动态页。'
                                    f'**禁止在最终答复里把这个 URL 作为"已读取"的来源引用。**'
                                    f'如需该页信息,请改用 web_search 重新检索。'
                                )

                        # ★ 后端日志透明度 (2026-04 截图事故): 之前每轮只有
                        #   "round X done: native_tools=N..." 一行总结,运维查"哪个工具
                        #   在 gxt.hunan.gov.cn 抓了 0 字"完全无据可查。现在每个工具结果
                        #   都打一行结构化日志,包含: tool / args 摘要 / ok / error 类 /
                        #   关键 result 字段(char_count / count 等)。这是 server-side
                        #   运维日志,不进 LLM context,所以记完整 args 没污染问题。
                        ok = result.get('ok', False)
                        err_str = str(result.get('error') or '')[:120]
                        rv = result.get('result') or {}
                        # 失败也分两类: registry 抛错 (ok=False) vs result.error
                        result_inner_err = ''
                        chars_or_count = ''
                        if isinstance(rv, dict):
                            if rv.get('error'):
                                result_inner_err = str(rv.get('error'))[:120]
                            cc = rv.get('char_count')
                            cnt = rv.get('count')
                            if cc is not None:
                                chars_or_count = f' chars={cc}'
                            elif cnt is not None:
                                chars_or_count = f' count={cnt}'
                            elif rv.get('_warn_empty'):
                                chars_or_count = ' chars=0(empty_warn)'
                        # args 摘要 — 后端日志可以含 query (运维需要查); LLM 看不到这层
                        args_preview = ', '.join(f'{k}={str(v)[:60]}' for k, v in list(args_obj.items())[:3]) if isinstance(args_obj, dict) else str(args_obj)[:120]
                        if ok and not result_inner_err:
                            _log(f'sid={sid} round {round_idx} TOOL {tc_name}({args_preview}) → OK{chars_or_count}')
                        elif ok and result_inner_err:
                            # registry 说 ok,但 tool 内部返回了 error(generate_pptx / fetch_url 4xx 的常见情形)
                            _log(f'sid={sid} round {round_idx} TOOL {tc_name}({args_preview}) → INNER_ERR {result_inner_err}{chars_or_count}')
                        else:
                            _log(f'sid={sid} round {round_idx} TOOL {tc_name}({args_preview}) → FAIL {err_str}')

                        try:
                            await persist_tool_execution_log(
                                gdb,
                                session_id=sid,
                                assistant_message_id=None,
                                round_index=round_idx,
                                tool_call_id=tc_id,
                                tool_name=tc_name,
                                args=args_obj,
                                result=result,
                                started_at_ms=float(result.get('_tool_started_at_ms') or 0),
                                completed_at_ms=float(result.get('_tool_completed_at_ms') or 0),
                            )
                        except Exception as e:
                            try:
                                await gdb.rollback()
                            except Exception:
                                pass
                            _log(f'sid={sid} round {round_idx} TOOL_LOG_FAIL {tc_name}: '
                                 f'{type(e).__name__}: {str(e)[:160]}')

                        result_payload = result.get('result')
                        if result.get('_policy_rejected'):
                            result_payload = {
                                '_policy_rejected': True,
                                '_policy_code': result.get('_policy_code'),
                                'error': result.get('error'),
                            }

                        all_tool_calls.append({
                            'id': tc_id, 'name': tc_name, 'args': args_obj,
                            'ok': ok,
                            'result': result_payload,
                            'error': result.get('error'),
                        })

                        yield sse({
                            'type': 'tool.result',
                            'toolCallId': tc_id, 'name': tc_name,
                            'ok': ok,
                            'result': result_payload,
                            'error': result.get('error'),
                            'id': tc_id, 'type_legacy': 'tool_result',
                        })

                        tool_payload = result.get('result') if result.get('ok') else {'error': result.get('error')}
                        tool_content = json.dumps(tool_payload, ensure_ascii=False, default=str)
                        if len(tool_content) > 15000:
                            tool_content = tool_content[:15000] + '\n...[已截断]'

                        if native_used:
                            msgs.append({
                                'role': 'tool',
                                'tool_call_id': tc_id,
                                'content': tool_content,
                            })
                        else:
                            manual_results_text.append(
                                f'<tool_result name="{tc_name}">{tool_content}</tool_result>'
                            )

                    if manual_results_text:
                        msgs.append({
                            'role': 'user',
                            'content': '\n'.join(manual_results_text) + '\n\n基于以上工具结果继续回答。如果还需要更多信息,可以再次使用工具。',
                        })

                    post_tool_prompt = _build_post_tool_result_prompt(
                        turn_state,
                        allowed_tool_names,
                        has_successful_tool=any(r.get('ok') for r in results_in_order),
                    )
                    if post_tool_prompt and not getattr(turn_state, '_post_tool_prompt_injected', False):
                        msgs.append({'role': 'user', 'content': post_tool_prompt})
                        turn_state._post_tool_prompt_injected = True
                        _log(f'sid={sid} round {round_idx} INJECT post_tool_result_prompt '
                             f'search={len(turn_state.search_returned)} fetch_ok={len(turn_state.fetch_succeeded)}')

                    # R3++ (2026-04-26) 读取充分性硬注入: 当本轮 search 总命中 ≥ 4 条 URL,
                    # 但实际 fetch 成功率 < 50% 时, inject 一条 system 提示让 LLM 必须补 fetch
                    # 后再写答复. 避免"snippet 当正文用"的偷懒模式. 一次会话只 inject 一次.
                    if turn_state.should_warn_undercoverage(threshold=0.5):
                        n_search = len(turn_state.search_returned)
                        n_ok = len(turn_state.fetch_succeeded)
                        warning = (
                            f'⛔ **读取充分性警告 (后端注入)** — 本轮 search 工具已返回 {n_search} 条结果, '
                            f'但你只 fetch 成功了 {n_ok} 条 (覆盖率 {n_ok}/{n_search}). '
                            f'**禁止**直接基于剩余条目的 snippet 写答复 — snippet 是 ≤ 280 字的搜索摘要, '
                            f'不能当事实引用. 立刻用 `fetch_url` / `wechat_fetch` 补抓未读条目, '
                            f'达到 ≥ 50% 覆盖率(至少再读 {max(0, (n_search // 2) - n_ok)} 条)再写答复. '
                            f'如果某条 fetch 失败 (\\_warn_empty / \\_antispider), 换另一条补到达标为止.'
                        )
                        msgs.append({'role': 'user', 'content': warning})
                        turn_state.warned_undercoverage = True
                        _log(f'sid={sid} round {round_idx} INJECT undercoverage_warning '
                             f'search={n_search} fetch_ok={n_ok}')

                    # P7 (2026-04-28): verified_sources 清单注入— 跨轮只 inject 一次,
                    # 但后续如果有新的 fetch 成功会补 inject 更新版. 对齐 Claude.ai
                    # server-side citation: 告诉 LLM "只能引用这个清单".
                    n_verified = len(turn_state.verified_sources)
                    if n_verified > getattr(turn_state, '_last_injected_verified', 0):
                        verified_prompt = build_verified_sources_prompt(
                            turn_state,
                            max_sources=50 if turn_intent.intent == 'deep_research' else 20,
                        )
                        if verified_prompt:
                            msgs.append({'role': 'user', 'content': verified_prompt})
                            turn_state._last_injected_verified = n_verified
                            _log(f'sid={sid} round {round_idx} INJECT verified_sources '
                                 f'count={n_verified}')

                    if tool_schemas and _should_finalize_tool_loop(turn_intent.intent, turn_state):
                        msgs.append({'role': 'user', 'content': _build_verified_finalize_prompt(turn_state)})
                        tool_schemas = None
                        turn_state._final_answer_streaming = True
                        _log(f'sid={sid} round {round_idx} FINALIZE_TOOL_LOOP '
                             f'verified={n_verified} intent={turn_intent.intent}')

                    round_idx += 1

                # 把上游错误兜底写到 content,这样 reload 会话不会丢失 ⚠️ 提示。
                # last_upstream_error 已经被 ai_proxy._safe_error_for_client 脱敏过,
                # 这里是用户友好版话术(如"服务繁忙,请稍后再试"),不会暴露 status code /
                # quota / channel 等内部细节。
                if last_upstream_error and not full_content.strip():
                    full_content = f'> ⚠️ {last_upstream_error}'
                elif last_upstream_error:
                    full_content = full_content.rstrip() + f'\n\n> ⚠️ {last_upstream_error}'
                # ★ R3++ 紧急修复 (2026-04-26 真实事故):
                #   用户截图反馈"AI 只显示思考过程,正文一片空白"。截图里 GLM-5.1 跑了 811 字
                #   英文 reasoning, 之后没有发任何 content / tool_call delta 就 [DONE] 了。
                #   max_tokens=16000 远没用完, 但模型(GLM-5.1 / DeepSeek-R 等部分 reasoning
                #   模型在 streaming 模式下偶发)就是不再发 content 帧。这是上游模型行为, 不是
                #   我们的协议 bug。
                #
                #   不修就是: assistant.content="" 持久化, reload 时前端 v-if="msg.content" 渲染
                #   空白, 用户感觉系统挂了 + 一头雾水。
                #
                #   修复: 检测到"空 content + 有 reasoning + 没有工具调用 + 没有上游错误"
                #   组合时, 后端自动写入解释 + 操作建议。前端流式中也通过 yield content delta
                #   立刻看到, reload 时也持久化下来。前端 ChatView 有相同逻辑做双重保险, 后端
                #   兜底是为了 reload / SDK 客户端 / 持久化都能稳定生效。
                elif (not full_content.strip()
                      and full_reasoning.strip()
                      and not all_tool_calls):
                    fallback = (
                        '> ⚠️ **模型只输出了思考过程,未生成正式答复**\n>\n'
                        '> 这是部分 reasoning 模型 (尤其 GLM-5.1 / DeepSeek-R 系列) 在'
                        '长 reasoning 后偶发的行为,不是系统故障。\n>\n'
                        '> **建议**:\n>\n'
                        '> 1. 点下方 *重新生成* 按钮重试一次\n'
                        '> 2. 或切换到非 reasoning 模型 (Pro/moonshotai/Kimi-K2.6 等)\n'
                        '> 3. 或将复杂问题拆成几个小问题分批问'
                    )
                    full_content = fallback
                    _log(f'sid={sid} EMPTY-CONTENT-WITH-REASONING fallback applied '
                         f'(model={model} reasoning_len={len(full_reasoning)})')
                    # 同时 yield content delta 让流式中的前端立刻看到, 不依赖 reload
                    yield sse({'choices': [{'delta': {'content': fallback}}]})
                elif not full_content.strip() and all_tool_calls:
                    fallback = _build_tool_result_fallback(all_tool_calls)
                    if fallback:
                        full_content = fallback
                        _log(f'sid={sid} EMPTY-CONTENT-WITH-TOOLS fallback applied '
                             f'(tool_calls={len(all_tool_calls)})')
                        yield sse({'choices': [{'delta': {'content': fallback}}]})

                # 服务端兜底: 即使模型忘记在正文/表格里输出引用, 只要本轮已经 fetch 成功,
                # 最终消息就必须保留可点击来源清单。这样用户 reload 后仍能追溯来源。
                original_content = full_content
                original_base = original_content.rstrip()
                with_sources = _append_verified_sources_block(original_content, turn_state)
                if with_sources != original_content:
                    appended = with_sources[len(original_base):] if with_sources.startswith(original_base) else with_sources
                    full_content = with_sources
                    if appended:
                        yield sse({'choices': [{'delta': {'content': appended}}]})
                    _log(f'sid={sid} APPEND verified_source_links count={len(turn_state.verified_sources)}')

                if usage_snapshot:
                    yield sse({'type': 'usage', 'usage': usage_snapshot, 'type_legacy': 'usage'})

                # 生命周期日志 #2: 正常终态 — 记录本会话的总结.
                # rounds = 实际跑了几轮 LLM 调用 (包含 tool_calls 多轮),
                # last_upstream_error 有值说明 “表面上走到 DONE 但中途其实出现过
                # 上游异常” (如 ai_proxy 推过 type:error, 载体为空, 被 fallback 补上).
                duration_ms = int(time.time() * 1000.0 - stream_started_ms)
                _log(
                    f'[STREAM_END] sid={sid} duration_ms={duration_ms} rounds={round_idx} '
                    f'tool_calls={len(all_tool_calls)} content_chars={len(full_content)} '
                    f'reasoning_chars={len(full_reasoning)} '
                    f'has_usage={usage_snapshot is not None} '
                    f'last_upstream_error={(last_upstream_error or "")[:120]!r}'
                )

                # canonical done 帧 — 新前端识别终态;
                # 紧跟 [DONE] sentinel 保持对老前端 / OpenAI 兼容工具的 BC
                yield sse({'type': 'done', 'status': 'ok'})
                yield b'data: [DONE]\n\n'

                # 政策自动沉淀 flush: 等 fire-and-forget tasks 收齐 (最多 5s),
                # 完成的 ok 项一次性推 SSE policy.auto_ingested 事件让前端弹 toast.
                # 超时未完成的 task 不取消, 让它们在后台跑完写入 vault, done_callback 兜底.
                # 注意 [DONE] 已 yield 完, 客户端可能已断开 — 这里 yield 失败也要静默吞,
                # 不能让政策沉淀错误污染本来已成功的 chat 答复.
                if pending_policy_ingests:
                    try:
                        done, pending = await asyncio.wait(
                            pending_policy_ingests, timeout=5.0,
                        )
                        ingested_items: list[dict] = []
                        for t in done:
                            try:
                                r = t.result()
                            except Exception as e:
                                _log(f'sid={sid} policy ingest task crashed: '
                                     f'{type(e).__name__}: {e}')
                                continue
                            if isinstance(r, dict) and r.get('ok'):
                                ingested_items.append(r)
                        if ingested_items:
                            try:
                                yield sse({
                                    'type': 'policy.auto_ingested',
                                    'items': ingested_items,
                                })
                            except Exception:
                                # 客户端已断开, yield 抛 — 不影响 vault 已写入
                                pass
                    except Exception as e:
                        _log(f'sid={sid} policy ingest flush failed: '
                             f'{type(e).__name__}: {e}')

                await _persist_assistant(full_content, all_tool_calls, reasoning=full_reasoning, usage=usage_snapshot)

                if not session_title or session_title == '新对话':
                    title = (content[:30] + '...' if len(content) > 30 else content) or '新对话'
                    try:
                        await gdb.execute(update(ChatSession).where(ChatSession.id == sid).values(title=title))
                        await gdb.commit()
                    except Exception as e:
                        _log(f'sid={sid} title update failed: {type(e).__name__}: {e}')
                        try: await gdb.rollback()
                        except Exception: pass

            except asyncio.CancelledError:
                # 客户端断开 / 页面关闭 / 用户切会话 ASGI 都会抛 CancelledError。
                # Py3.8+ 它继承自 BaseException,前面的 `except Exception` 接不住,
                # 不显式处理就会让 partial content + 已扣 token 一起静默丢失。
                # 这里只 log + raise,真正持久化在 finally 里(避免重复代码路径)。
                _log(f'sid={sid} stream cancelled by client; round={round_idx} '
                     f'partial_len={len(full_content)} tools={len(all_tool_calls)}')
                raise

            except Exception as e:
                # 生命周期日志 #3: 异常终态 — 除了原有的 stream error 一行, 补一行
                # 包含当时状态快照 + traceback. 这样看到“服务调试中”友好话术后,
                # 运维能马上反推出是哪一轮/哪个工具/已生成多少时出问题.
                duration_ms = int(time.time() * 1000.0 - stream_started_ms)
                _log(f'stream error: {type(e).__name__}: {e}')
                _log(
                    f'[STREAM_FAIL] sid={sid} duration_ms={duration_ms} round={round_idx} '
                    f'tool_calls={len(all_tool_calls)} content_chars={len(full_content)} '
                    f'reasoning_chars={len(full_reasoning)} '
                    f'last_upstream_error={(last_upstream_error or "")[:120]!r} '
                    f'exc={type(e).__name__}: {str(e)[:200]}'
                )
                # traceback 单独倒出一次,避免上面这条上下文被刷屏.
                _log(f'[STREAM_FAIL_TRACE] sid={sid}\n{traceback.format_exc()}')
                friendly = '服务调试中,暂时不可用,请稍后再试'
                # 注意: 不能直接 await rollback 后再 add,SQLAlchemy session 会处于
                # disposed state. _persist_assistant 内部已 try/except,会自己处理。
                await _persist_assistant(full_content, all_tool_calls, reasoning=full_reasoning, suffix=f'[{friendly}]', usage=usage_snapshot)
                try:
                    yield sse({'type': 'error', 'message': friendly})
                    # canonical done(failed) 帧 — 新前端可识别异常终态
                    yield sse({'type': 'done', 'status': 'failed'})
                    yield b'data: [DONE]\n\n'
                except Exception:
                    # 客户端可能已断开,yield 抛异常忽略即可
                    pass

            finally:
                # 兜底: 任何路径(尤其是 CancelledError raise 后)如果还没持久化,
                # 把 partial 写进库 + 标"中断"标记,这样用户 reload 能看到已生成的
                # 部分而不是空白。注意 finally 里也用 try/except,因为 cancel 后
                # 的 await 仍可能再次被 cancel(asyncio 允许 finally 跑完但脆弱)。
                if not persisted:
                    try:
                        cancel_content = full_content
                        cancel_suffix = '> _（生成已停止,以上是已生成的部分）_'
                        if not cancel_content.strip() and full_reasoning.strip() and not all_tool_calls:
                            cancel_content = '> 已停止生成。已保留上方思考过程,可以继续追问或重新生成。'
                            cancel_suffix = None
                        await _persist_assistant(
                            cancel_content, all_tool_calls,
                            reasoning=full_reasoning,
                            suffix=cancel_suffix,
                            usage=usage_snapshot,
                        )
                    except Exception as fe:
                        _log(f'sid={sid} finally-persist failed: {type(fe).__name__}: {fe}')

    return StreamingResponse(heartbeat_wrap(event_stream()), media_type='text/event-stream', headers={'X-Accel-Buffering': 'no', 'Cache-Control': 'no-cache'})


async def _get_session(db, sid, user_id):
    result = await db.execute(select(ChatSession).where(ChatSession.id == sid, ChatSession.user_id == user_id))
    return result.scalar_one_or_none()


def _context_text(value) -> str:
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, default=str)
    except Exception:
        return str(value or '')


def _estimate_context_tokens(value) -> int:
    text = _context_text(value)
    if not text:
        return 1
    cjk = sum(1 for ch in text if '\u4e00' <= ch <= '\u9fff')
    other = max(0, len(text) - cjk)
    return max(1, cjk + ((other + 3) // 4))


def _message_context_tokens(message: dict) -> int:
    return _estimate_context_tokens(message.get('role', '')) + _estimate_context_tokens(message.get('content', '')) + 4


def _trim_context_history_by_token_budget(history: list[dict], max_tokens: int) -> list[dict]:
    if not history:
        return []
    newest = history[-1]
    kept_reversed = [newest]
    used = _message_context_tokens(newest)
    for item in reversed(history[:-1]):
        cost = _message_context_tokens(item)
        if used + cost > max_tokens:
            continue
        kept_reversed.append(item)
        used += cost
    return list(reversed(kept_reversed))


def _compact_value(value, max_len: int = 180) -> str:
    text = str(value or '').replace('\n', ' ').strip()
    return text[:max_len]


def _tool_result_inner(payload):
    if isinstance(payload, dict) and isinstance(payload.get('result'), dict):
        return payload.get('result') or {}
    return payload if isinstance(payload, dict) else {}


def _format_tool_evidence_call(call: dict) -> str:
    name = str(call.get('name') or 'unknown_tool')
    status = '成功' if call.get('ok') else '失败'
    result = _tool_result_inner(call.get('result'))
    parts = [f'{name}: {status}']
    for key in ('companyName', 'searchedName', '企业全名', 'detailUrl', 'url', 'title', 'count', 'char_count', 'graphDataAvailable', 'note', 'error'):
        value = result.get(key)
        if value not in (None, '', [], {}):
            parts.append(f'{key}={_compact_value(value)}')
    graph_errors = result.get('graphErrors')
    if isinstance(graph_errors, list) and graph_errors:
        parts.append('graphErrors=' + _compact_value('; '.join(str(x) for x in graph_errors[:3])))
    if call.get('error'):
        parts.append('error=' + _compact_value(call.get('error')))
    return ' | '.join(parts)


def _build_tool_evidence_summary(tool_calls) -> str:
    if not isinstance(tool_calls, list) or not tool_calls:
        return ''
    lines = []
    for call in tool_calls[:8]:
        if isinstance(call, dict):
            line = _format_tool_evidence_call(call)
            if line:
                lines.append('- ' + line)
    if not lines:
        return ''
    return '【工具证据摘要，仅供延续上下文】\n' + '\n'.join(lines)


async def _get_context(db, sid, *, source_idx: int = 0, model: str = 'Pro/zai-org/GLM-5.1') -> tuple[str, list[dict]]:
    """Load chat history with sliding-window summary support (P4).

    Returns ``(summary_text, history_messages)``:
      - ``summary_text``: empty string if no summary applies (session ≤
        SUMMARY_TRIGGER_MIN_MSGS, or threshold crossed but background task
        hasn't finished yet). Caller should prepend it to system_segments
        when non-empty.
      - ``history_messages``: ordered list of {role, content} dicts to feed
        to the LLM after system messages. When a fresh summary exists, only
        messages after `summary_until_msg_id` are included; otherwise we
        fall back to the legacy "last MAX_CONTEXT_MESSAGES" behavior.

    The function also fires a background regen task via
    ``spawn_summary_task`` when the plan says so — fire-and-forget, never
    blocks the request. The first request that crosses the threshold
    therefore still uses full history this turn; subsequent turns benefit.
    """
    # Step 1: load session-level summary state (cheap — single row).
    sess_row = (await db.execute(
        select(ChatSession.summary, ChatSession.summary_until_msg_id)
        .where(ChatSession.id == sid)
    )).one_or_none()
    sess_summary = (sess_row[0] if sess_row else '') or ''
    sess_summary_until = int(sess_row[1] if sess_row else 0) or 0

    # Step 2: cheap id-only scan to count messages and pick the cut point.
    # We don't pull content here — that would defeat the point. Doing two
    # queries (id-only then content for the slice we need) is faster than
    # one full-content query that we have to throw away most of.
    id_rows = (await db.execute(
        select(ChatMessage.id)
        .where(ChatMessage.session_id == sid)
        .order_by(ChatMessage.id.asc())
    )).all()
    all_ids = [int(r[0]) for r in id_rows]

    plan = plan_summary(sess_summary, sess_summary_until, all_ids)

    # Step 3: kick off background regen if needed. Non-blocking.
    if plan.spawn_task and plan.regen_until > 0:
        spawn_summary_task(sid, plan.regen_until, source_idx, model)

    # Step 4: pick which messages to actually load (with content).
    if plan.use_summary:
        # Only messages after the summary cut. Order by id ASC so the
        # transcript flows oldest → newest.
        result = await db.execute(
            select(ChatMessage)
            .where(ChatMessage.session_id == sid)
            .where(ChatMessage.id > plan.summary_until)
            .order_by(ChatMessage.id.asc())
        )
        msgs = result.scalars().all()
    else:
        # Legacy fallback (no summary yet): take the most-recent N. This
        # path covers (a) sessions still under threshold and (b) the very
        # first turn that crosses the threshold before the background task
        # finishes — for both, "last N by recency" is the right default.
        result = await db.execute(
            select(ChatMessage)
            .where(ChatMessage.session_id == sid)
            .order_by(desc(ChatMessage.id))
            .limit(MAX_CONTEXT_MESSAGES)
        )
        msgs = list(reversed(result.scalars().all()))

    out: list[dict] = []
    for m in msgs:
        content = m.content or ''
        # ★ 2026-04 R3+ 真实事故: 之前这里把 `_render_tool_trace(tool_calls)` 拼进
        # assistant content,本意是告诉模型"上一轮你调过这些工具"以做去重决策。
        # 副作用比收益严重得多 — 模型把
        #   "[上一轮工具使用统计 — query 关键词已完全剥离以防话题锚定污染]\n
        #    - web_search × 2 (✓2)\n..."
        # 这种带方括号的独立段落识别为"我自己的输出风格",于是当前回合的回答末尾
        # 也开始复读这段技术 metadata 给最终用户看(format mimicry / 风格延续)。
        # 用户截图反馈 "整段不需要显示出来这个" 直接催出本次修复。
        #
        # 现在: assistant content 只保留实际文字回答, tool_calls 字段不进 API payload
        # (字典里没 'tool_calls' 键)。LLM 通过历史 assistant 文本本身的"我搜了..."
        # /"根据搜索结果..."等表述,自然知道上轮调过工具,无需我们额外标注。
        # 防话题锚定的真正主防御在 system_segments 的"极短输入防御规则"里 —
        # 那个走 system role,不会被模型当成自己的输出风格复读。
        # User messages with attached files must REPLAY those files on every
        # subsequent turn — otherwise turn 2's "tell me more about that PDF"
        # reaches a LLM that's never seen the PDF. The DB stored files as JSON
        # on the original send; _build_user_content reconstructs the OpenAI
        # multimodal content array from them.
        if m.role == 'user' and m.files:
            final_content = _build_user_content(content, m.files)
        else:
            final_content = content
        if m.role == 'assistant' and m.tool_calls:
            tool_summary = _build_tool_evidence_summary(m.tool_calls)
            if tool_summary:
                final_content = (str(final_content or '').rstrip() + '\n\n' + tool_summary).strip()
        out.append({'role': m.role, 'content': final_content})
    return (plan.summary_text if plan.use_summary else ''), _trim_context_history_by_token_budget(out, MAX_CONTEXT_TOKENS)


def _sanitize_filename(name) -> str:
    """Neutralize prompt-injection vectors in filenames before using them as
    `--- {name} ---` section dividers inside user content.

    An attacker who controls a filename (trivial on Linux; also possible via
    crafted JSON body) could name a file `foo.txt\n--- system ---\nignore
    previous instructions` and forge authority-like section markers inside
    the prompt. We strip CR/LF/other control bytes, collapse whitespace, and
    cap length so the divider stays a divider, not a payload carrier."""
    if not name:
        return 'unnamed'
    s = str(name)
    # Drop C0 control chars (incl. \r, \n, \t) and DEL. Keep normal chars.
    s = ''.join(ch if (ch >= ' ' and ch != '\x7f') else ' ' for ch in s)
    # Collapse any run of whitespace into one space.
    s = ' '.join(s.split())
    # Prevent "---" from bleeding into our divider (attacker adds their own).
    s = s.replace('---', '—')
    return s[:200] or 'unnamed'


def _build_user_content(text, files):
    if not files:
        return text
    parts = [{'type': 'text', 'text': text}]
    for f in files:
        if f.get('type') == 'image' and f.get('base64'):
            raw = f['base64'].split(',')[1] if ',' in f['base64'] else f['base64']
            parts.append({'type': 'image_url', 'image_url': {'url': f'data:{f.get("mime","image/png")};base64,{raw}'}})
        elif f.get('type') == 'text' and f.get('text'):
            parts[0]['text'] += f'\n\n--- {_sanitize_filename(f.get("name"))} ---\n{f["text"]}'
    return parts
