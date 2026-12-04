"""联网工具 endpoint — 给方案生成 worker 使用 (R3++ 2026-04-27).

为什么要单独开 endpoint, 而不是让 worker 直接调 chat 那套?
  1. chat 的工具 loop 跟 SSE / turn_state / session.active_kb_ids 紧密耦合,
     生成场景没这些上下文, 强行复用要剥洋葱;
  2. 生成场景的工具白名单更窄 (kb_query / load_reference 是 chat-only),
     单独 endpoint 能在层面卡住, 防止 worker 调到这两个抛 KeyError;
  3. 解耦后两边演化不互相影响 — chat 加工具时不用考虑生成端兼容.

两个 endpoint:
  POST /api/tools/execute    — 执行单个工具 (调一次 backend services.tools.execute_tool)
  GET  /api/tools/schemas    — 拉白名单内的 OpenAI function-calling schemas

鉴权: get_current_user (worker 启动时 backend 用 create_token 签了一个该用户的
JWT 透明传过来, 跟用户登录后调任何 API 等价).

R3++ (2026-04-27 续 Two-Phase Pipeline): execute 接收可选 jobId 参数,
当 jobId 给定时,自动把 tool result 持久化到 evidence 表作为 Phase 1 corpus.
Phase 2 (Extractor Agent) 从 evidence 表拉 corpus dump 写报告。
"""
import json

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import desc, func, select

from ..database import async_session
from ..middleware.auth import get_current_user, require_admin
from ..models.evidence import Evidence
from ..models.generation import Generation
from ..models.generation_runtime import GenerationTraceEvent
from ..models.tool_health import ToolHealth, ToolResultCache
from ..services.tools import get_tool_schemas
from ..services.tools.tool_runtime import execute_tool_robust

router = APIRouter(prefix='/api/tools', tags=['工具(生成场景)'])

# 单条 evidence 的 full_text 截断阈值 — 100KB 字符。
# fetch_url 偶尔抓回大几 MB 的页面,直接存爆 SQLite + 让 Phase 2 prompt 超 context。
# 100K ≈ 25K tokens,跟单次 fetch 期望返回量持平。
_EVIDENCE_FULLTEXT_MAX = 100_000


# 生成场景允许的工具白名单. 跟 chat 共用一套 _TOOLS, 但显式排除:
#   - kb_query: 需要 active_kb_ids ctx, 生成场景没有 (跑后台 worker 不绑定 chat session)
#   - load_reference: 需要 skill_id ctx, 生成场景不挂 skill
# 任何不在此白名单的 name 走 /execute 直接 403, 即使 LLM prompt 注入也调不到.
_GENERATION_TOOL_WHITELIST: frozenset[str] = frozenset({
    'web_search',
    'fetch_url',
    'wechat_search',
    'wechat_fetch',
    'get_current_time',
    'calculate',
    # R3++ (2026-04-28): 工商信息专用工具,Phase 1 LLM 在企业调查场景调它拿
    # 结构化字段 (统一社会信用代码/股东/法人/经营状态),配合 web_search 互补.
    'aiqicha_lookup',
    # R3++ (2026-04-28 续): ENScan_GO 聚合查询 (4 主源 + 4 plugin), Phase 1 优先调它.
    'enscan_lookup',
    # R3++ (2026-04-28 续 2): 小蓝本精准详情 — 入参 eid (32 位十六进制), 拿 30+ 字段.
    # 局限: 用户必须先提供 eid (账号未开搜索接口). LLM 缺 eid 时主动让用户补.
    'xiaolanben_lookup',
    # R6 (2026-04-28): 企查查 cookie 爬虫 — 作为 aiqicha_lookup 的备份/交叉验证源.
    # 需配 QCC_COOKIE 环境变量, cookie 1-3h (jsl_clearance) / 7-30d (登录态) 失效.
    'qcc_lookup',
})


def _safe_json(value: str) -> dict:
    try:
        parsed = json.loads(value or '{}')
        return parsed if isinstance(parsed, dict) else {'value': parsed}
    except Exception:
        return {'_raw': str(value or '')[:500]}


def _dt(value) -> str:
    return str(value) if value else ''


async def _validate_owned_job_id(job_id, user: dict) -> int:
    try:
        job_id_int = int(job_id)
    except (TypeError, ValueError):
        raise HTTPException(400, detail='jobId 必须是整数')
    if job_id_int < 1:
        raise HTTPException(400, detail='jobId 必须是正整数')
    async with async_session() as db:
        gen = (await db.execute(
            select(Generation).where(Generation.id == job_id_int)
        )).scalar_one_or_none()
    if not gen:
        raise HTTPException(404, detail='任务不存在')
    if gen.user_id != user['user_id'] and (user.get('role') or 'user') != 'admin':
        raise HTTPException(403, detail='无权访问该任务')
    return job_id_int


@router.get('/health')
async def get_tools_health_endpoint(
    limit_logs: int = 50,
    user=Depends(require_admin),
):
    limit_logs = max(1, min(200, int(limit_logs or 50)))
    async with async_session() as db:
        health_rows = (await db.execute(
            select(ToolHealth).order_by(ToolHealth.tool_name.asc())
        )).scalars().all()
        cache_counts = {
            row[0]: int(row[1] or 0)
            for row in (await db.execute(
                select(ToolResultCache.tool_name, func.count(ToolResultCache.id))
                .group_by(ToolResultCache.tool_name)
            )).all()
        }
        logs = (await db.execute(
            select(GenerationTraceEvent)
            .where(GenerationTraceEvent.phase == 'tool_runtime')
            .order_by(desc(GenerationTraceEvent.id))
            .limit(limit_logs)
        )).scalars().all()

    tools = []
    for row in health_rows:
        tools.append({
            'toolName': row.tool_name,
            'successCount': int(row.success_count or 0),
            'failureCount': int(row.failure_count or 0),
            'successRate': int(row.success_rate or 0),
            'consecutiveFailures': int(row.consecutive_failures or 0),
            'circuitStatus': row.circuit_status or 'closed',
            'openedUntil': _dt(row.opened_until),
            'lastError': row.last_error or '',
            'lastSuccessAt': _dt(row.last_success_at),
            'lastFailureAt': _dt(row.last_failure_at),
            'avgLatencyMs': int(row.avg_latency_ms or 0),
            'cacheCount': cache_counts.get(row.tool_name, 0),
            'updatedAt': _dt(row.updated_at),
        })

    return {
        'summary': {
            'toolCount': len(tools),
            'openCircuitCount': sum(1 for item in tools if item['circuitStatus'] == 'open'),
            'cacheEntryCount': sum(cache_counts.values()),
        },
        'tools': tools,
        'logs': [
            {
                'id': ev.id,
                'jobId': ev.job_id,
                'event': ev.name,
                'status': ev.status,
                'toolName': ev.tool_name,
                'agentId': ev.agent_id,
                'latencyMs': ev.latency_ms,
                'message': ev.message,
                'meta': _safe_json(ev.meta_json),
                'createdAt': _dt(ev.created_at),
            }
            for ev in logs
        ],
    }


@router.post('/execute')
async def execute_tool_endpoint(
    payload: dict,
    user=Depends(get_current_user),
):
    """执行单个工具.

    payload: {
        name: str,           工具名 (必须在白名单)
        args: dict | str,    参数 (dict 或 JSON 字符串, execute_tool 内部统一处理)
        jobId: int | None,   可选, R3++ Two-Phase: 给定时把 result persist 到
                              evidence 表给 Phase 2 用. 不给 = 兼容老路径不持久化.
    }

    返回 execute_tool 的标准 shape:
        {ok: True,  result: <tool-specific>}      成功
        {ok: False, error: '<reason>'}            失败
    """
    name = (payload.get('name') or '').strip()
    args = payload.get('args')
    job_id = payload.get('jobId') or payload.get('job_id')
    if isinstance(args, str):
        # 走 execute_tool 内部 json.loads, 这里只校验类型
        pass
    elif args is None:
        args = {}
    elif not isinstance(args, dict):
        raise HTTPException(400, detail='args 必须是 dict 或 JSON 字符串')

    if not name:
        raise HTTPException(400, detail='name 不能为空')
    if name not in _GENERATION_TOOL_WHITELIST:
        # 403 而非 400 — 语义上"知道你想干什么但禁止", 跟 chat 工具策略拒绝一致.
        # 同时返回明确原因让 LLM 能在下一轮自我修正 (worker 把 error 喂回模型).
        raise HTTPException(
            403,
            detail=(
                f'工具 {name!r} 不在生成场景白名单. '
                f'允许: {sorted(_GENERATION_TOOL_WHITELIST)}'
            ),
        )

    # 不注入 skill_id / active_kb_ids — 白名单工具用不到, 注入也无效;
    # user_id 给 wechat_search 做 ratelimit 等场景用.
    ctx = {'user_id': user['user_id']}
    if job_id:
        job_id = await _validate_owned_job_id(job_id, user)
        ctx['job_id'] = job_id
        ctx['agent_id'] = str(payload.get('agentId') or payload.get('agent_id') or 'generation_tool')[:80]

    try:
        result = await execute_tool_robust(name, args, ctx=ctx)
    except Exception as exc:
        # execute_tool 应该自己包错并返 {ok:False}, 但保险起见 fallback.
        return {'ok': False, 'error': f'{type(exc).__name__}: {str(exc)[:200]}'}

    # R3++ (2026-04-27): Two-Phase Pipeline — 如果带了 jobId 就 persist.
    # 失败不影响工具结果返回(corpus 持久化是辅助层,不是关键路径)。
    if job_id and isinstance(result, dict) and result.get('ok'):
        try:
            await _persist_evidence(int(job_id), name, args, result)
        except Exception as e:
            # 不让 corpus 写失败拖垮主路径;但记日志方便事后排查
            import sys as _sys
            print(f'[evidence] persist failed for job={job_id} tool={name}: '
                  f'{type(e).__name__}: {str(e)[:200]}', file=_sys.stderr, flush=True)
    return result


def _should_skip_fetch_evidence(*, full_text: str | None, snippet: str | None) -> bool:
    """fetch_url / wechat_fetch 完全空壳时返回 True, 让 _persist_evidence 跳过入库.

    job-155 实证 (星邦智能装备 enterprise 调查): 257 条 evidence 里 250 条 <200
    字符. 大部分是 fetch_url 抓到 sogou/baike/反爬验证页 (HTTP 200 OK 但 body
    是 JS 跳转 / 验证占位), full_text 空, fetch_url 也没产生 error_msg → snippet
    也空 → 写进 evidence 表只是噪音, dedup_and_rank 后还是噪音.

    保留条件: 有 full_text (即使短) 或者有 snippet (含 "抓取失败: <err>" 用于审计).
    """
    has_text = bool((full_text or '').strip())
    has_snippet = bool((snippet or '').strip())
    return not has_text and not has_snippet


async def _persist_evidence(job_id: int, tool_name: str, args: dict | str, result: dict) -> None:
    """把单次工具调用的所有 sub-results 拆条 INSERT 到 evidence 表.

    web_search 一次调用通常返 5-15 条结果,每条都该有自己的 evidence row,
    这样 Phase 2 prompt 能精准引用每条来源 URL。

    分类逻辑:
        web_search / wechat_search → 拆 result.results[] 每条一行
        fetch_url / wechat_fetch   → 一次调用 = 一条 evidence (full_text 存全文)
        get_current_time / calculate → 不存 (无 corpus 价值,Phase 2 用不上)
    """
    if tool_name in ('get_current_time', 'calculate'):
        return  # 计算类工具不入 corpus

    # 反序列化 args (string 时是 JSON)
    if isinstance(args, str):
        try:
            args_dict = json.loads(args) if args else {}
        except Exception:
            args_dict = {'_raw': args}
    else:
        args_dict = args or {}

    inner = result.get('result') if isinstance(result, dict) else None

    rows: list[Evidence] = []
    now = None  # SQLAlchemy server_default 自动填

    if tool_name in ('web_search', 'wechat_search'):
        # 拆 results[] 每条一行
        items = (inner or {}).get('results') if isinstance(inner, dict) else None
        if not isinstance(items, list):
            items = []
        query = (args_dict.get('query') or '')[:480]
        source_type = 'wechat' if tool_name == 'wechat_search' else 'search'
        for it in items[:20]:  # 上限 20 条防 web_search 返 50+ 撑大表
            if not isinstance(it, dict):
                continue
            extra = {
                k: v for k, v in it.items()
                if k not in ('title', 'url', 'snippet')
            }
            rows.append(Evidence(
                job_id=job_id,
                source_type=source_type,
                tool_name=tool_name,
                query=query,
                url=(it.get('url') or '')[:1990],
                title=(it.get('title') or '')[:480],
                snippet=(it.get('snippet') or '')[:2000],
                full_text=None,
                extra_meta=json.dumps(extra, ensure_ascii=False)[:5000] if extra else None,
            ))
    elif tool_name in ('fetch_url', 'wechat_fetch'):
        # 一次调用 = 一条 evidence,full_text 存抓回的内容
        url = (args_dict.get('url') or '')[:1990]
        full_text = ''
        title = ''
        err_msg: str | None = None
        diag_meta: dict = {}
        if isinstance(inner, dict):
            full_text = (inner.get('content') or inner.get('text')
                         or inner.get('html') or '')
            title = inner.get('title') or ''
            err_msg = inner.get('error') if isinstance(inner.get('error'), str) else None
            # E1 (2026-04-30 Bug Job 80): 收集 fetch_url 全部 _* 诊断字段写入 extra_meta.
            # 包括: _antispider / _via_browser / _via_search_fallback / _http_fallback_from /
            # _browser_fallback_err / _search_fallback_from / _search_engines /
            # _search_fallback_query / _search_fallback_results_count / _sogou_redirect_from / 等.
            # 失败时这些是唯一的诊断线索 (full_text 全空), 必须持久化否则审计/排错不可能.
            diag_meta = {k: v for k, v in inner.items()
                         if isinstance(k, str) and k.startswith('_') and k != '_engine'}
        elif isinstance(inner, str):
            full_text = inner
        # 截断
        if len(full_text) > _EVIDENCE_FULLTEXT_MAX:
            full_text = full_text[:_EVIDENCE_FULLTEXT_MAX] + \
                '\n…[内容已截断 (超过 100KB),原始页面更长]'
        # E1: 完全失败 (有 error 且没 content) 时, 把 error 写进 snippet, 让 corpus dump
        # 能看到失败原因; 否则审计 (像 Job 80 那样) 看到的 fetch_url evidence 全是空白
        # 完全无法排错. 注意这是 evidence-level 的诊断, 不影响 LLM 当时拿到的 tool result.
        snippet: str | None = None
        if err_msg and not full_text:
            snippet = f'抓取失败: {err_msg[:1900]}'
        # 2026-05-07 反爬空壳过滤 (job-155 实证): full_text 空 + snippet 空
        # = HTTP 200 OK 但页面是反爬验证占位 / JS 跳转, 无审计价值, 跳过.
        if _should_skip_fetch_evidence(full_text=full_text, snippet=snippet):
            return
        rows.append(Evidence(
            job_id=job_id,
            source_type='scrape',
            tool_name=tool_name,
            query=None,
            url=url,
            title=title[:480] if title else None,
            snippet=snippet,
            full_text=full_text or None,
            extra_meta=json.dumps(diag_meta, ensure_ascii=False, default=str)[:5000]
                       if diag_meta else None,
        ))
    elif tool_name == 'enscan_lookup':
        # ENScan_GO 聚合查询 — 一次调用 = 一条 evidence,把整个 data dump
        # 进 full_text. data 结构因 plugin 不同而异 (爱企查/天眼查各有 schema),
        # Phase 2 prompt 看 JSON 字段名能识别.
        company = (args_dict.get('name') or '')[:200]
        plugins = (args_dict.get('plugins') or '(default-all)')[:80]
        if isinstance(inner, dict):
            data_dump = json.dumps(inner.get('data') or inner, ensure_ascii=False, indent=2)
            if len(data_dump) > _EVIDENCE_FULLTEXT_MAX:
                data_dump = data_dump[:_EVIDENCE_FULLTEXT_MAX] + '\n…[已截断]'
            rows.append(Evidence(
                job_id=job_id,
                source_type='industry_db',
                tool_name='enscan_lookup',
                query=f'{company} (plugins={plugins})'[:480],
                url=None,
                title=f'ENScan_GO 聚合工商: {company}'[:480],
                snippet=(
                    f"plugins={plugins}, "
                    f"empty={inner.get('empty', False)}, "
                    f"data_keys={list((inner.get('data') or {}).keys())[:8]}"
                )[:2000],
                full_text=data_dump,
                extra_meta=None,
            ))
    elif tool_name == 'aiqicha_lookup':
        # 工商信息查询 — 一次调用 = 一条 evidence,把结构化字段全部 JSON
        # 序列化进 full_text,Phase 2 提炼时直接读 JSON 抽具体字段.
        company = (args_dict.get('company_name') or '')[:200]
        if isinstance(inner, dict):
            url_detail = inner.get('detailUrl') or ''
            # 把整个结构化数据 JSON dump 当 full_text — Phase 2 prompt 看到这条
            # 就能拿到统一社会信用代码/股东/法人/主要人员等所有字段
            full_text = json.dumps(inner, ensure_ascii=False, indent=2)
            if len(full_text) > _EVIDENCE_FULLTEXT_MAX:
                full_text = full_text[:_EVIDENCE_FULLTEXT_MAX] + \
                    '\n…[内容已截断]'
            rows.append(Evidence(
                job_id=job_id,
                source_type='industry_db',
                tool_name='aiqicha_lookup',
                query=company,
                url=(url_detail or '')[:1990],
                title=f'爱企查工商信息: {company}'[:480],
                snippet=(
                    f"统一社会信用代码: {inner.get('unifiedCode', '未知')}, "
                    f"法定代表人: {inner.get('legalPerson', '未知')}, "
                    f"注册资本: {inner.get('regCapital', '未知')}"
                )[:2000],
                full_text=full_text,
                extra_meta=None,
            ))
    elif tool_name == 'xiaolanben_lookup':
        # P4 (2026-04-28 review fix): 仿 aiqicha_lookup 模式 — 把整个 inner
        # dict (基础信息/资本信息/法人与人员/对外投资 等) JSON dump 进 full_text,
        # snippet 抽核心字段供 Phase 2 prompt 优先看. 之前漏写这个分支,
        # 落到 else 兜底只有 5K 截断 JSON, 丢了大半结构化数据 + 没有 url/title.
        eid = (args_dict.get('eid') or '')[:120]
        sections = result.get('sourceSections') if isinstance(result, dict) else None
        if isinstance(inner, dict):
            base = inner.get('基础信息') or {}
            cap = inner.get('资本信息') or {}
            ppl = inner.get('法人与人员') or {}
            invs = inner.get('对外投资 (股权穿透下行)') or {}
            graph = inner.get('企业股权穿透图') or {}
            company = base.get('企业全名') or eid
            full_text = json.dumps(inner, ensure_ascii=False, indent=2)
            if len(full_text) > _EVIDENCE_FULLTEXT_MAX:
                full_text = full_text[:_EVIDENCE_FULLTEXT_MAX] + '\n…[内容已截断]'
            snippet_parts = [
                f"统一社会信用代码: {base.get('统一社会信用代码', '未知')}",
                f"法定代表人: {ppl.get('法定代表人') or base.get('法定代表人') or '未知'}",
                f"注册资本: {cap.get('注册资本', '未知')}",
                f"实缴资本: {cap.get('实缴资本', '未知')}",
                f"成立日期: {base.get('成立日期', '未知')}",
                f"经营状态: {base.get('经营状态', '未知')}",
            ]
            if invs:
                inv_count = invs.get('总记录数') or invs.get('当前页条数')
                if inv_count:
                    snippet_parts.append(f"对外投资 {inv_count} 条")
            if graph:
                snippet_parts.append('企业股权穿透图: 已获取')
            rows.append(Evidence(
                job_id=job_id,
                source_type='industry_db',
                tool_name='xiaolanben_lookup',
                query=f'eid={eid}, sections={sections or ["base"]}'[:480],
                url=None,  # 小蓝本没公开详情页 URL (用户从 xiaolanben.com 浏览器拿 eid)
                title=f'小蓝本工商详情: {company}'[:480],
                snippet=' | '.join(snippet_parts)[:2000],
                full_text=full_text,
                extra_meta=None,
            ))
    else:
        # 兜底: 未识别的工具,把整个 result 序列化一行存
        rows.append(Evidence(
            job_id=job_id,
            source_type='other',
            tool_name=tool_name,
            query=None,
            url=None,
            title=None,
            snippet=None,
            full_text=None,
            extra_meta=json.dumps(result, ensure_ascii=False)[:5000],
        ))

    if not rows:
        return
    async with async_session() as db:
        db.add_all(rows)
        await db.commit()


@router.get('/schemas')
async def get_schemas_endpoint(
    scope: str = 'generation',
    user=Depends(get_current_user),
):
    """返回当前 scope 允许的工具 OpenAI function-calling schemas.

    scope='generation' (默认): 返回白名单内的 schemas, 给 worker 注入 cfg.tools.
    其他 scope 暂未支持 (chat 用 chat.py 内部 get_tool_schemas, 不走此 endpoint).

    返回格式:
        {schemas: [{type:'function', function:{name, description, parameters}}, ...]}
    """
    if scope != 'generation':
        raise HTTPException(400, detail=f'scope={scope!r} 不支持, 当前只支持 generation')
    all_schemas = get_tool_schemas()
    filtered = [
        s for s in all_schemas
        if isinstance(s, dict)
        and s.get('function', {}).get('name') in _GENERATION_TOOL_WHITELIST
    ]
    return {'schemas': filtered, 'whitelist': sorted(_GENERATION_TOOL_WHITELIST)}
