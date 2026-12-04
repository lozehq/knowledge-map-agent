"""后台异步生成任务 API.

POST   /api/jobs            创建 + 入队 (返回 jobId, queuePos)
GET    /api/jobs/{job_id}   当前快照 (status / progress / stream_text / html / share_token)
GET    /api/jobs/{job_id}/stream  SSE 增量推送 (订阅 broadcaster)
POST   /api/jobs/{job_id}/cancel  取消进行中或排队中的任务

PUBLIC GET /api/share/{token} 沿用 generations.public_router, 这里不重复定义.
"""
import asyncio
import json
import secrets
from urllib.parse import quote
from fastapi import APIRouter, Depends, HTTPException, Request, File, UploadFile
from fastapi.responses import Response, StreamingResponse
from ..services.rate_limit import limiter  # 2026-05-08 P0 fix Bug #4
from ..schemas.stream_events import failed_event, status_event
from ..schemas.jobs import JobCreateIn  # 2026-05-08 P1 fix Bug #9
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from ..middleware.auth import get_current_user
from ..models.generation import Generation
from ..models.evidence import Evidence
from ..models.generation_runtime import GenerationCheckpoint, GenerationTraceEvent
from ..services import job_runner, job_broadcaster
from ..services.document_parser import parse_document
from ..services.model_catalog import validate_chat_model_selection
from ..services.pdf_export import render_html_to_pdf
from ..services.sse_utils import encode_sse_comment, encode_sse_event

router = APIRouter(prefix='/api/jobs', tags=['后台生成任务'])


def _new_share_token() -> str:
    return secrets.token_urlsafe(16)


# 入参字段大小钳制 — 防滥用
_INPUT_TEXT_MAX = 50_000
_TPL_TYPES = {'report', 'panorama', 'apidoc', 'disclosure', 'enterprise', 'contract'}
_JOB_DOCUMENT_MAX_BYTES = 20 * 1024 * 1024
_JOB_DOCUMENT_TEXT_MAX = 45_000


def _parse_source_idx(payload: dict) -> int:
    raw = payload.get('sourceIdx', 0)
    if raw in (None, ''):
        return 0
    try:
        val = int(raw)
    except (TypeError, ValueError):
        raise HTTPException(400, detail='sourceIdx 必须是非负整数')
    if val < 0:
        raise HTTPException(400, detail='sourceIdx 必须是非负整数')
    return val


def _runtime_flags_for_template(tpl_type: str, payload: dict) -> tuple[bool, bool]:
    if tpl_type != 'enterprise':
        return False, False
    # 企业调查依赖 6 个稳定维度搜集资料。默认走 orchestrator 并行路径；
    # 只有调用方显式传 False 时才退回单 SEARCHER。
    return True, payload.get('orchestrator') is not False


def _is_resumable_generation(status: str, *, evidence_count: int, checkpoint_count: int) -> bool:
    return status == 'failed' and (evidence_count > 0 or checkpoint_count > 0)


def _str_field(value, max_len: int, default: str = '') -> str:
    if value is None:
        return default
    return str(value)[:max_len]


def _int_field(value, default: int | None = 0) -> int | None:
    if value in (None, ''):
        return default
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _json_field(value, max_len: int, default) -> str:
    """Serialize runtime payloads without letting trace/checkpoint writes grow unbounded."""
    if value is None:
        value = default
    if isinstance(value, str):
        text = value
    else:
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except Exception:
            text = json.dumps(default, ensure_ascii=False)
    if len(text) <= max_len:
        return text
    suffix = '\n...[truncated]'
    return text[:max(0, max_len - len(suffix))] + suffix


@router.post('/pdf')
async def render_posted_pdf(
    payload: dict,
    user=Depends(get_current_user),
):
    html = str(payload.get('html') or '')
    if not html:
        raise HTTPException(409, detail='当前任务暂无可导出的 HTML 结果')
    title = str(payload.get('title') or '生成方案')[:80]
    try:
        pdf = await render_html_to_pdf(html, title=title)
    except Exception as exc:
        raise HTTPException(503, detail=f'PDF 生成失败: {type(exc).__name__}: {str(exc)[:200]}')
    filename = quote(str(payload.get('filename') or 'result.pdf'))
    return Response(
        content=pdf,
        media_type='application/pdf',
        headers={'Content-Disposition': f"attachment; filename*=UTF-8''{filename}"},
    )


@router.post('/parse-document')
async def parse_job_document(
    file: UploadFile = File(...),
    user=Depends(get_current_user),
):
    filename = (file.filename or '').strip()
    if not filename:
        raise HTTPException(400, detail='文件名不能为空')
    file_bytes = await file.read()
    if len(file_bytes) > _JOB_DOCUMENT_MAX_BYTES:
        raise HTTPException(413, detail=f'文件过大，超过 {_JOB_DOCUMENT_MAX_BYTES // (1024 * 1024)}MB 上限')
    try:
        text = parse_document(filename, file_bytes)
    except Exception as exc:
        raise HTTPException(400, detail=f'合同文件解析失败: {str(exc)}')
    text = str(text or '').strip()
    if not text:
        raise HTTPException(400, detail='未提取到文本，请上传可复制文本的合同文件')
    return {
        'filename': filename,
        'text': text[:_JOB_DOCUMENT_TEXT_MAX],
    }


async def _get_owned_generation(
    db: AsyncSession,
    job_id: int,
    user: dict,
) -> Generation:
    result = await db.execute(select(Generation).where(Generation.id == job_id))
    gen = result.scalar_one_or_none()
    if gen is None:
        raise HTTPException(404, detail='任务不存在')
    if gen.user_id != user['user_id'] and (user.get('role') or 'user') != 'admin':
        raise HTTPException(403, detail='无权访问该任务')
    return gen


@router.post('')
@limiter.limit('20/minute')
async def create_job(
    request: Request,
    body: JobCreateIn,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    # 2026-05-08 P1 fix (Bug #9): Pydantic 顶层校验 (类型/长度/字段存在性) 由 FastAPI
    # 在 endpoint 进入前完成. 失败自动 422. 函数体仍用 dict 访问以最小侵入,
    # 业务校验 (_TPL_TYPES / _INPUT_TEXT_MAX / model_catalog 校验) 仍保留作为
    # 第二层防御 — Pydantic 改字段时不会立即破坏业务规则.
    payload = body.model_dump(exclude_none=False)
    """创建一个生成任务并入队.

    payload: {
        input: str,          用户输入文本
        tplType: 'report' | 'panorama' | 'apidoc' | 'disclosure',
        sourceIdx: int,      ← 用于服务端通过 model_used 反查 (可选, 已存)
        model: str,          模型名 (会存进 generation.model_used)
        enableTools: bool,   ← R3++ (2026-04-27) 是否启用联网工具循环 (web_search/...)
                                默认 False, 控制延时 + 成本; 模型可调用工具时 LLM
                                会循环 (assistant→tool→assistant→...) 直到不再 tool_calls
    }
    """
    input_text = (payload.get('input') or '').strip()
    tpl_type = (payload.get('tplType') or 'report').strip()
    model = (payload.get('model') or '').strip()
    source_idx = _parse_source_idx(payload)
    enable_tools, orchestrator = _runtime_flags_for_template(tpl_type, payload)
    # R4 (2026-05-02): per-job orchestrator 开关. 替代 KM_ORCHESTRATOR 环境变量
    # (env 仍可强制覆盖, 见 job_runner). orchestrator-worker 走 6 dimension agent
    # 并行, 比单 SEARCHER 在企业调查类任务上快 ~3x wallclock, 但 token 成本~3-5x.

    # 输入校验
    if not input_text:
        raise HTTPException(400, detail='input 不能为空')
    if len(input_text) > _INPUT_TEXT_MAX:
        raise HTTPException(400, detail=f'input 超过 {_INPUT_TEXT_MAX} 字符上限')
    if tpl_type not in _TPL_TYPES:
        raise HTTPException(400, detail=f'tplType 无效, 必须是 {sorted(_TPL_TYPES)} 之一')
    if not model:
        raise HTTPException(400, detail='model 不能为空')
    model_err = validate_chat_model_selection(source_idx, model)
    if model_err:
        raise HTTPException(400, detail=model_err)

    gen = Generation(
        user_id=user['user_id'],
        input_text=input_text,
        template_type=tpl_type,
        model_used=model,
        source_idx=source_idx,
        result_html='',  # 完成后填入
        # P0 fix per 2026-04-26: 之前写 'pending', 但 job_runner._run_one_job:232 期待
        # 'queued', enum 不一致让 worker dequeue 后看到 status 不在白名单 silent skip,
        # 任务永远卡死. 修正为 'queued' 跟 job_runner 对齐 (Generation.status 字段
        # 默认值也是 'done', 业务状态: queued -> running -> done/failed).
        status='queued',
        progress='排队中...',
        share_token=_new_share_token(),  # 入队即生成 token, 完成后即可分享
        enable_tools=enable_tools,
        orchestrator=orchestrator,
    )
    db.add(gen)
    await db.commit()
    await db.refresh(gen)

    try:
        queue_pos = await job_runner.enqueue_job(user['user_id'], gen.id)
    except RuntimeError as e:
        # 队列满 — 把刚 INSERT 的 job 标 failed 而不是删, 用户能在历史里看到
        gen.status = 'failed'
        gen.error_msg = str(e)
        gen.progress = '入队失败'
        await db.commit()
        raise HTTPException(429, detail=str(e))

    return {
        'jobId': gen.id,
        'status': gen.status,
        'queuePos': queue_pos,
        'shareToken': gen.share_token,
        'sourceIdx': gen.source_idx,
        'enableTools': bool(gen.enable_tools),
        'orchestrator': bool(gen.orchestrator),
    }


@router.get('/{job_id}')
async def get_job_snapshot(
    job_id: int,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """当前快照. ResultView 加载时调一次, 后续走 SSE 增量."""
    result = await db.execute(
        select(Generation).where(
            Generation.id == job_id,
            Generation.user_id == user['user_id'],
        )
    )
    gen = result.scalar_one_or_none()
    if gen is None:
        raise HTTPException(404, detail='任务不存在')
    return {
        'jobId': gen.id,
        'shareToken': gen.share_token,
        'sourceIdx': gen.source_idx,
        'status': gen.status,
        'progress': gen.progress,
        'streamText': gen.stream_text or '',
        'thinkText': gen.think_text or '',
        'html': gen.result_html or '',
        'errorMsg': gen.error_msg or '',
        'tplType': gen.template_type,
        'model': gen.model_used,
        'input': gen.input_text,
        'enableTools': bool(gen.enable_tools),
        'orchestrator': bool(gen.orchestrator),
        'pdfExport': True,
        'createdAt': str(gen.created_at) if gen.created_at else '',
        'startedAt': str(gen.started_at) if gen.started_at else '',
        'completedAt': str(gen.completed_at) if gen.completed_at else '',
    }


@router.get('/{job_id}/pdf')
async def download_job_pdf(
    job_id: int,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    gen = await _get_owned_generation(db, job_id, user)
    if not gen.result_html:
        raise HTTPException(409, detail='当前任务暂无可导出的 HTML 结果')
    try:
        pdf = await render_html_to_pdf(gen.result_html, title=(gen.input_text or f'job-{job_id}')[:80])
    except Exception as exc:
        raise HTTPException(503, detail=f'PDF 生成失败: {type(exc).__name__}: {str(exc)[:200]}')
    filename = quote(f'job-{job_id}-result.pdf')
    return Response(
        content=pdf,
        media_type='application/pdf',
        headers={'Content-Disposition': f"attachment; filename*=UTF-8''{filename}"},
    )


@router.post('/{job_id}/resume')
async def resume_job(
    job_id: int,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    gen = await _get_owned_generation(db, job_id, user)
    evidence_count = (await db.execute(
        select(Evidence.id).where(Evidence.job_id == job_id).limit(1)
    )).first()
    checkpoint_count = (await db.execute(
        select(GenerationCheckpoint.id).where(GenerationCheckpoint.job_id == job_id).limit(1)
    )).first()
    has_evidence = 1 if evidence_count else 0
    has_checkpoint = 1 if checkpoint_count else 0
    if not _is_resumable_generation(gen.status, evidence_count=has_evidence, checkpoint_count=has_checkpoint):
        raise HTTPException(409, detail='仅支持恢复 failed 且已有 evidence/checkpoint 的任务')

    gen.status = 'queued'
    gen.progress = '恢复排队中...'
    gen.error_msg = ''
    gen.completed_at = None
    gen.result_html = ''
    db.add(GenerationTraceEvent(
        job_id=job_id,
        phase='worker',
        span_type='job',
        name='job_resume_requested',
        status='ok',
        message='用户请求恢复失败任务',
        source_idx=gen.source_idx,
        meta_json=_json_field({'previousStatus': 'failed'}, 20_000, {}),
    ))
    await db.commit()

    try:
        queue_pos = await job_runner.enqueue_job(gen.user_id, gen.id)
    except RuntimeError as e:
        gen.status = 'failed'
        gen.error_msg = str(e)
        gen.progress = '恢复入队失败'
        await db.commit()
        raise HTTPException(429, detail=str(e))

    return {
        'ok': True,
        'jobId': gen.id,
        'status': gen.status,
        'queuePos': queue_pos,
        'progress': gen.progress,
    }


@router.post('/{job_id}/checkpoint')
async def upsert_job_checkpoint(
    job_id: int,
    payload: dict,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Persist the latest resumable model/tool loop state for one job round.

    This endpoint is best-effort from the worker perspective: callers should not
    fail generation if it returns an error. The backend still validates ownership
    so a user cannot write runtime state to another user's job.
    """
    gen = await _get_owned_generation(db, job_id, user)

    phase = _str_field(payload.get('phase'), 32, 'generation')
    agent_id = _str_field(payload.get('agentId') or payload.get('agent_id'), 80, 'main')
    round_index = _int_field(payload.get('roundIndex') or payload.get('round_index'), 0) or 0

    result = await db.execute(
        select(GenerationCheckpoint).where(
            GenerationCheckpoint.job_id == job_id,
            GenerationCheckpoint.phase == phase,
            GenerationCheckpoint.agent_id == agent_id,
            GenerationCheckpoint.round_index == round_index,
        )
    )
    checkpoint = result.scalar_one_or_none()
    if checkpoint is None:
        checkpoint = GenerationCheckpoint(
            job_id=job_id,
            phase=phase,
            agent_id=agent_id,
            round_index=round_index,
        )
        db.add(checkpoint)

    checkpoint.messages_json = _json_field(
        payload.get('messagesJson') or payload.get('messages_json') or payload.get('messages'),
        1_500_000,
        [],
    )
    checkpoint.partial_output = _str_field(
        payload.get('partialOutput') or payload.get('partial_output'),
        200_000,
        '',
    )
    checkpoint.evidence_ids_json = _json_field(
        payload.get('evidenceIds') or payload.get('evidence_ids'),
        20_000,
        [],
    )
    checkpoint.model = _str_field(payload.get('model'), 120, gen.model_used or '')
    checkpoint.source_idx = _int_field(payload.get('sourceIdx') or payload.get('source_idx'), gen.source_idx) or 0
    checkpoint.input_hash = _str_field(payload.get('inputHash') or payload.get('input_hash'), 80, '')

    await db.commit()
    await db.refresh(checkpoint)
    return {'ok': True, 'checkpointId': checkpoint.id}


@router.post('/{job_id}/trace')
async def append_job_trace_event(
    job_id: int,
    payload: dict,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Append a normalized trace event for generation runtime debugging."""
    gen = await _get_owned_generation(db, job_id, user)
    event = GenerationTraceEvent(
        job_id=job_id,
        phase=_str_field(payload.get('phase'), 32, 'generation'),
        agent_id=_str_field(payload.get('agentId') or payload.get('agent_id'), 80, 'main'),
        span_type=_str_field(payload.get('spanType') or payload.get('span_type'), 40, 'event'),
        name=_str_field(payload.get('name'), 120, ''),
        status=_str_field(payload.get('status'), 24, 'ok'),
        round_index=_int_field(payload.get('roundIndex') or payload.get('round_index'), None),
        tool_call_id=_str_field(payload.get('toolCallId') or payload.get('tool_call_id'), 120, ''),
        tool_name=_str_field(payload.get('toolName') or payload.get('tool_name'), 80, ''),
        latency_ms=_int_field(payload.get('latencyMs') or payload.get('latency_ms'), None),
        source_idx=_int_field(payload.get('sourceIdx') or payload.get('source_idx'), gen.source_idx),
        error_code=_str_field(payload.get('errorCode') or payload.get('error_code'), 80, ''),
        message=_str_field(payload.get('message'), 500, ''),
        meta_json=_json_field(payload.get('meta') or payload.get('metaJson') or payload.get('meta_json'), 20_000, {}),
    )
    db.add(event)
    await db.commit()
    await db.refresh(event)
    return {'ok': True, 'eventId': event.id}


# Audit (2026-05-02 Task #49 follow-up): the trace table is the richest
# observability surface (every model round, tool call, phase boundary, with
# agent_id bucketing for orchestrator paths) but had no GET endpoint, forcing
# operators to hit the DB directly. This route fills the gap with optional
# filters tuned for the typical "what did this job actually do?" query.
#
# Pagination: `since_id` is preferred for live tailing (immune to insert races
# during pagination); `offset` is provided for static dumps where stable order
# matters less. `limit` is hard-capped at 1000 to bound response size.
@router.get('/{job_id}/trace')
async def list_job_trace_events(
    job_id: int,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    agent_id: str | None = None,
    phase: str | None = None,
    span_type: str | None = None,
    status: str | None = None,
    since_id: int | None = None,
    limit: int = 100,
    offset: int = 0,
):
    """List trace events for a job with optional filters.

    Query params:
      - agent_id     exact match (e.g. 'agent_basic', 'orchestrator_lead')
      - phase        exact match (e.g. 'tool_loop', 'orchestrator')
      - span_type    exact match (e.g. 'tool_call', 'tool_result', 'model_round')
      - status       exact match (e.g. 'ok', 'error', 'started')
      - since_id     return only events with id > since_id (live tail)
      - limit        max rows, default 100, hard-cap 1000
      - offset       skip first N rows after filters; ignored when since_id used

    Returns:
      {
        jobId, items: [...], filtered, total, hasMore,
        nextSinceId: <last item id or null>,
      }

    Auth: same as POST /trace — caller must own the job or be admin.
    """
    # Reuse the ownership predicate so admin override / 404 / 403 stay aligned.
    await _get_owned_generation(db, job_id, user)

    # Clamp limit conservatively. Trace rows are ~ 1KB each, so 1000 ≈ 1 MB
    # response — fine for HTTP, oversized for live UI tailing (use since_id).
    if limit <= 0:
        limit = 100
    if limit > 1000:
        limit = 1000
    if offset < 0:
        offset = 0

    base_query = select(GenerationTraceEvent).where(GenerationTraceEvent.job_id == job_id)
    if agent_id:
        base_query = base_query.where(GenerationTraceEvent.agent_id == agent_id)
    if phase:
        base_query = base_query.where(GenerationTraceEvent.phase == phase)
    if span_type:
        base_query = base_query.where(GenerationTraceEvent.span_type == span_type)
    if status:
        base_query = base_query.where(GenerationTraceEvent.status == status)
    if since_id is not None and since_id > 0:
        base_query = base_query.where(GenerationTraceEvent.id > since_id)

    # Total under filters — cheap because of (job_id, ...) index coverage.
    from sqlalchemy import func as _sa_func, select as _sa_select
    count_q = _sa_select(_sa_func.count()).select_from(base_query.subquery())
    filtered = (await db.execute(count_q)).scalar_one()

    # Total for the job (no filters) — useful for UI to show "showing 50 of 198".
    total = (await db.execute(
        _sa_select(_sa_func.count(GenerationTraceEvent.id))
        .where(GenerationTraceEvent.job_id == job_id)
    )).scalar_one()

    # Order by id ASC — chronological for human reading. since_id callers want
    # the new events in order; offset callers usually want chronological too.
    page_q = base_query.order_by(GenerationTraceEvent.id.asc())
    if since_id is None:
        page_q = page_q.offset(offset)
    page_q = page_q.limit(limit)

    rows = (await db.execute(page_q)).scalars().all()

    items = []
    for ev in rows:
        # meta_json is TEXT in DB; decode back to object for clean JSON response.
        meta = {}
        try:
            meta = json.loads(ev.meta_json) if ev.meta_json else {}
        except Exception:
            meta = {'_raw': (ev.meta_json or '')[:500]}
        items.append({
            'id': ev.id,
            'phase': ev.phase,
            'agentId': ev.agent_id,
            'spanType': ev.span_type,
            'name': ev.name,
            'status': ev.status,
            'roundIndex': ev.round_index,
            'toolCallId': ev.tool_call_id,
            'toolName': ev.tool_name,
            'latencyMs': ev.latency_ms,
            'sourceIdx': ev.source_idx,
            'errorCode': ev.error_code,
            'message': ev.message,
            'meta': meta,
            'createdAt': str(ev.created_at) if ev.created_at else '',
        })

    has_more = (since_id is not None and len(rows) == limit) or (offset + len(rows) < filtered)
    next_since_id = items[-1]['id'] if items else (since_id or 0)

    return {
        'jobId': job_id,
        'items': items,
        'filtered': filtered,
        'total': total,
        'hasMore': has_more,
        'nextSinceId': next_since_id,
    }


@router.get('/{job_id}/checkpoints')
async def list_job_checkpoints(
    job_id: int,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = 100,
):
    """List resumable checkpoints for one job, newest first.

    The response intentionally excludes `messages_json` content because it can
    be very large and may contain source snippets. UI only needs phase/agent/
    round/size metadata to show whether recovery state exists.
    """
    await _get_owned_generation(db, job_id, user)
    if limit <= 0:
        limit = 100
    if limit > 500:
        limit = 500

    rows = (await db.execute(
        select(GenerationCheckpoint)
        .where(GenerationCheckpoint.job_id == job_id)
        .order_by(GenerationCheckpoint.updated_at.desc(), GenerationCheckpoint.id.desc())
        .limit(limit)
    )).scalars().all()

    return {
        'jobId': job_id,
        'count': len(rows),
        'items': [
            {
                'id': cp.id,
                'phase': cp.phase,
                'agentId': cp.agent_id,
                'roundIndex': cp.round_index,
                'model': cp.model,
                'sourceIdx': cp.source_idx,
                'inputHash': cp.input_hash,
                'messagesLength': len(cp.messages_json or ''),
                'partialOutputLength': len(cp.partial_output or ''),
                'evidenceIdsLength': len(cp.evidence_ids_json or ''),
                'updatedAt': str(cp.updated_at) if cp.updated_at else '',
            }
            for cp in rows
        ],
    }


@router.get('/{job_id}/stream')
async def stream_job(
    job_id: int,
    request: Request,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """SSE 增量流 — 订阅 broadcaster, 客户端可断线重连(每次重连先调
    GET /api/jobs/{job_id} 拿快照).

    任务终态 (done / failed) 时 publish 一次最终事件然后结束流.
    """
    # 鉴权 + 任务存在性预检
    result = await db.execute(
        select(Generation).where(
            Generation.id == job_id,
            Generation.user_id == user['user_id'],
        )
    )
    gen = result.scalar_one_or_none()
    if gen is None:
        raise HTTPException(404, detail='任务不存在')

    # 已经是终态 — 直接发一帧 status 后结束流, 客户端拉 snapshot
    if gen.status in ('done', 'degraded_done', 'failed'):
        async def _terminal():
            payload = status_event(
                gen.status,
                progress=gen.progress,
                source='job',
                jobId=job_id,
                errorMsg=gen.error_msg or None,
            )
            payload['type_legacy'] = 'status'
            if gen.error_msg:
                payload['errorMsg'] = gen.error_msg
            yield encode_sse_event(payload)
        return StreamingResponse(_terminal(), media_type='text/event-stream', headers={
            'Cache-Control': 'no-cache',
            'X-Accel-Buffering': 'no',
        })

    queue = await job_broadcaster.subscribe(job_id)

    async def _gen():
        try:
            # 先发一帧 status 让客户端知道当前状态
            init = status_event(gen.status, progress=gen.progress, source='job', jobId=job_id)
            init['type_legacy'] = 'status'
            yield encode_sse_event(init)
            while True:
                if await request.is_disconnected():
                    break
                try:
                    ev = await asyncio.wait_for(queue.get(), timeout=15)
                except asyncio.TimeoutError:
                    # heartbeat — 防 nginx / cloudflare 60s 默认 SSE 超时
                    yield encode_sse_comment('heartbeat')
                    continue
                yield encode_sse_event(ev)
                if ev.get('type') in ('done', 'failed'):
                    break
        finally:
            await job_broadcaster.unsubscribe(job_id, queue)

    return StreamingResponse(_gen(), media_type='text/event-stream', headers={
        'Cache-Control': 'no-cache',
        'X-Accel-Buffering': 'no',  # 让 nginx 关闭 buffer
    })


@router.post('/{job_id}/cancel')
async def cancel_job(
    job_id: int,
    user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """取消任务. 进行中的发 SIGTERM, 排队中的直接 UPDATE failed."""
    result = await db.execute(
        select(Generation).where(
            Generation.id == job_id,
            Generation.user_id == user['user_id'],
        )
    )
    gen = result.scalar_one_or_none()
    if gen is None:
        raise HTTPException(404, detail='任务不存在')
    if gen.status in ('done', 'degraded_done', 'failed'):
        return {'ok': True, 'note': f'任务已是 {gen.status} 状态, 无需取消'}

    # 尝试杀 subprocess (running 状态下);如果 job 还在排队, kill 返回 False —
    # 我们直接 UPDATE 即可, 主循环 dequeue 时会发现 status != 'queued' 跳过.
    job_runner.cancel_job(gen.id)

    await db.execute(
        update(Generation)
        .where(Generation.id == job_id)
        .where(Generation.status.in_(('queued', 'running')))
        .values(status='failed', error_msg='用户取消', progress='已取消')
    )
    db.add(GenerationTraceEvent(
        job_id=job_id,
        phase='worker',
        span_type='job',
        name='job_cancelled',
        status='cancelled',
        message='用户取消',
        source_idx=gen.source_idx,
        meta_json=_json_field({'previousStatus': gen.status}, 20_000, {}),
    ))
    await db.commit()
    payload = failed_event('用户取消', source='job', jobId=job_id)
    payload['type_legacy'] = 'failed'
    job_broadcaster.publish(job_id, payload)
    return {'ok': True}
