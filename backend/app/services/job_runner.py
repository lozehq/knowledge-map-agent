"""后台异步生成任务调度器.

每用户串行 (并发 1, 多任务排队), 任务跑在 Node subprocess 里 (复用前端
frontend/src/services/*.js 的生成逻辑).

主要 API:
    enqueue_job(user_id, gen_id) — 把一个已经 INSERT 进 DB(status='queued')
                                  的 gen 加进调度. 立刻返回 (queue_pos),
                                  调度器后台跑 subprocess.
    cancel_job(gen_id) — 用户取消, 杀 subprocess + DB status='failed'.
    mark_orphan_running_as_failed() — startup 钩子, 把 DB 里 status='running'
                                      的全改 'failed (server_restarted)' —
                                      pm2 重启时上一批任务已经死了, 这里清账.

事件流转:
    gen_id 由 routers/jobs.py:POST /api/jobs 创建, status='queued'.
    enqueue_job 把 gen_id 推进 user 的 queue.
    _per_user_runner(user_id) 主循环 dequeue → _run_one_job(gen_id):
        ① UPDATE status='running', started_at=now
        ② publish snapshot 'started'
        ③ 启动 node subprocess, stdin 喂 job 参数, stdout 流式解析 NDJSON
        ④ 每条 NDJSON 事件 → DB 增量更新 (stream_text/think_text/progress)
                            → publish 给 broadcaster
        ⑤ 'done' 事件: UPDATE result_html, status='done', completed_at=now,
                       publish 'done' 含 share_token
        ⑥ 'error'/subprocess 非零退出: UPDATE status='failed',
                                       error_msg=..., completed_at=now,
                                       publish 'failed'
        ⑦ subprocess 被 cancel_job kill: 同 'error' 路径, error_msg='cancelled'
"""
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timezone, timedelta
from sqlalchemy import select, update, func

from ..database import async_session, engine
from ..models.generation import Generation
from ..models.evidence import Evidence
from ..models.generation_runtime import GenerationCheckpoint, GenerationTraceEvent
from ..schemas.stream_events import content_delta, done_event, failed_event, provider_retry_event, reasoning_delta, status_event
from . import job_broadcaster


# ─── 模块级状态 ─────────────────────────────────────────────────────────

# user_id → asyncio.Queue[gen_id]. 用户首次入队时创建, 该用户 main task
# 退出时删除.
_user_queues: dict[int, asyncio.Queue] = {}
# user_id → asyncio.Task (per-user main loop)
_user_tasks: dict[int, asyncio.Task] = {}
_job_tasks: dict[int, asyncio.Task] = {}
# gen_id → asyncio.subprocess.Process. 用于 cancel_job 杀进程.
_running_procs: dict[int, asyncio.subprocess.Process] = {}
# (P1 audit 2026-04-26 #20) 用户主动 cancel 标记. cancel_job 触发时入集合,
# _run_one_job 在 proc.wait() / TimeoutError 路径检查到 gen_id 在集合内,
# 跳过 _mark_failed 让 routers/jobs.py 的 cancel 路由写的 'failed/用户取消'
# 生效, 避免 race 下 error_msg 被 'worker 退出 -15' 等技术细节覆盖。
_cancelled: set[int] = set()
# 状态字典操作锁 (防 enqueue + run 同时改 _user_queues)
_state_lock = asyncio.Lock()

# Worker 路径 — 项目根 /workers/generation_worker.mjs
_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
_WORKER_SCRIPT = os.path.join(_PROJECT_ROOT, 'workers', 'generation_worker.mjs')
_NODE_BIN = os.environ.get('KM_NODE_BIN', 'node')

# Job hard timeout. panorama 24-agent 实测 4-6 分钟. 企业调查 Phase 2 写报告
# (10000+ 字带 schema 的 JSON) 在 deepseek-v4-pro 上偶尔接近 18 分钟, 1200s
# (Job 98 实测) 卡到最后被杀只剩 80%. 改 30 分钟给慢模型留余量, 实测下来快模型
# (kimi-k2-instruct) 8-10 分钟跑完, 不会浪费.
_JOB_TIMEOUT_SEC = 30 * 60

# 每用户队列硬上限 — 防"DDoS 自己" (用户脚本疯狂 POST 创建 1000 个 job)
_USER_QUEUE_MAX = 50

# 主循环空闲多久没新任务就退出 — 提取为常量是为了测试可 monkeypatch
# (race 测试需要在亚秒级触发 timeout 路径)。
_IDLE_EXIT_SEC = 300


def _internal_api_base() -> str:
    """Return the backend URL that the Node worker should call back into."""
    configured = (os.environ.get('KM_INTERNAL_API_BASE') or '').strip()
    if configured:
        return configured.rstrip('/')
    port = (os.environ.get('PORT') or '8091').strip() or '8091'
    return f'http://127.0.0.1:{port}'


# ─── 时间帮手 ──────────────────────────────────────────────────────────


def _now_local() -> datetime:
    """Asia/Shanghai 当地时间 — 跟 created_at server_default(now) 对齐."""
    return datetime.now(tz=timezone(timedelta(hours=8))).replace(tzinfo=None)


def _json_meta(meta: dict | None) -> str:
    try:
        return json.dumps(meta or {}, ensure_ascii=False, default=str)[:20_000]
    except Exception:
        return '{}'


async def _completion_status_for_job(gen_id: int) -> str:
    async with async_session() as db:
        degraded_count = (await db.execute(
            select(func.count(GenerationTraceEvent.id)).where(
                GenerationTraceEvent.job_id == gen_id,
                (
                    (GenerationTraceEvent.status == 'degraded')
                    | (GenerationTraceEvent.name == 'enterprise_fallback_used')
                    | (GenerationTraceEvent.span_type == 'fallback')
                ),
            )
        )).scalar_one()
    return 'degraded_done' if degraded_count else 'done'


async def _mark_worker_exit_without_done(gen_id: int) -> None:
    completion_status = await _completion_status_for_job(gen_id)
    if completion_status == 'degraded_done':
        async with async_session() as db:
            await db.execute(
                update(Generation)
                .where(Generation.id == gen_id)
                .where(Generation.status.in_(('queued', 'running')))
                .values(
                    status='degraded_done',
                    progress='降级完成',
                    completed_at=_now_local(),
                )
            )
            await db.commit()
        await _record_trace_event(
            gen_id,
            phase='worker',
            span_type='job',
            name='worker_exit_without_done_finalized',
            status='degraded',
            meta={'completionStatus': completion_status},
        )
        payload = done_event(source='job', status=completion_status, jobId=gen_id)
        payload['type_legacy'] = 'done'
        job_broadcaster.publish(gen_id, payload)
        return
    await _mark_failed(gen_id, 'worker 已退出但未返回完成事件')


async def _record_trace_event(
    gen_id: int,
    *,
    phase: str = 'worker',
    agent_id: str = 'main',
    span_type: str = 'event',
    name: str = '',
    status: str = 'ok',
    round_index: int | None = None,
    tool_name: str = '',
    latency_ms: int | None = None,
    source_idx: int | None = None,
    error_code: str = '',
    message: str = '',
    meta: dict | None = None,
) -> None:
    """Best-effort trace write. Runtime observability must never fail a job."""
    try:
        async with async_session() as db:
            db.add(GenerationTraceEvent(
                job_id=gen_id,
                phase=phase[:32],
                agent_id=agent_id[:80],
                span_type=span_type[:40],
                name=name[:120],
                status=status[:24],
                round_index=round_index,
                tool_name=tool_name[:80],
                latency_ms=latency_ms,
                source_idx=source_idx,
                error_code=error_code[:80],
                message=message[:500],
                meta_json=_json_meta(meta),
            ))
            await db.commit()
    except Exception as e:
        print(f'[trace] write failed for gen={gen_id}: {type(e).__name__}: {e}',
              file=sys.stderr, flush=True)


# ─── 公开 API ──────────────────────────────────────────────────────────


async def mark_orphan_running_as_failed() -> int:
    """启动时清遗孤.

    有 checkpoint/evidence 的 running job 不直接失败,而是重新排队等待恢复:
    worker 重跑后 generation.js 会检测已有 Evidence,跳过 Searcher,从覆盖率检查 /
    Extractor 继续。没有任何持久 runtime state 的 running job 才标 failed。

    必须在 init_db 之后, _per_user_runner 启动之前调用 — 不然新 task 入库
    刚到 running 就被这里覆盖.
    返回清理的条数, 写日志.
    """
    to_requeue: list[tuple[int, int]] = []
    failed = 0
    async with async_session() as db:
        rows = (await db.execute(
            select(Generation).where(Generation.status == 'running')
        )).scalars().all()
        for gen in rows:
            checkpoint_count = (await db.execute(
                select(func.count(GenerationCheckpoint.id))
                .where(GenerationCheckpoint.job_id == gen.id)
            )).scalar_one()
            evidence_count = (await db.execute(
                select(func.count(Evidence.id)).where(Evidence.job_id == gen.id)
            )).scalar_one()
            if checkpoint_count or evidence_count:
                gen.status = 'queued'
                gen.progress = '服务器重启,准备从检查点恢复...'
                gen.error_msg = ''
                gen.completed_at = None
                to_requeue.append((gen.user_id, gen.id))
            else:
                gen.status = 'failed'
                gen.error_msg = '服务器重启,任务中断 (server_restarted)'
                gen.completed_at = _now_local()
                failed += 1
        await db.commit()
        n = len(rows)
    if to_requeue:
        asyncio.create_task(_delayed_reenqueue_orphans(to_requeue))
    if n:
        print(f'[job_runner] cleared {n} orphan running jobs from previous run '
              f'(requeue={len(to_requeue)}, failed={failed})',
              file=sys.stderr, flush=True)
    return n


async def _delayed_reenqueue_orphans(jobs: list[tuple[int, int]]) -> None:
    """Requeue restart-resumable jobs after FastAPI has had time to bind sockets."""
    await asyncio.sleep(5)
    for user_id, gen_id in jobs:
        try:
            await enqueue_job(user_id, gen_id)
            await _record_trace_event(
                gen_id,
                phase='worker',
                span_type='job',
                name='job_requeued_after_restart',
                status='ok',
            )
        except Exception as e:
            await _mark_failed(gen_id, f'恢复排队失败: {type(e).__name__}: {e}')


async def _run_job_task(user_id: int, gen_id: int) -> None:
    try:
        await _run_one_job(gen_id, user_id)
    except Exception as e:
        import traceback as _tb
        print(f'[job_runner] runner crash for gen={gen_id}: {type(e).__name__}: {e}',
              file=sys.stderr, flush=True)
        _tb.print_exc(file=sys.stderr)
        sys.stderr.flush()
        await _mark_failed(gen_id, f'内部错误: {type(e).__name__}')
    finally:
        async with _state_lock:
            _job_tasks.pop(gen_id, None)


async def enqueue_job(user_id: int, gen_id: int) -> int:
    """加入用户队列, 返回该 job 在队列中的位置 (0=马上跑, N=前面还有 N 个).

    调用方应已 INSERT Generation(status='queued', input_text=..., ...) 并 commit.
    返回的 queue_pos 由调用方写回 progress 字段给前端展示("排队中(前面 N 个)").
    """
    async with _state_lock:
        existing = _job_tasks.get(gen_id)
        if existing is not None and not existing.done():
            return 0
        task = asyncio.create_task(_run_job_task(user_id, gen_id), name=f'job_runner-g{gen_id}')
        _job_tasks[gen_id] = task
        return 0


def cancel_job(gen_id: int) -> bool:
    """杀正在跑的 subprocess. 如果 job 还在 queue 里没启动, 返回 False —
    调用方需自己 UPDATE status='failed' (这里只管 running 状态的).

    (P1 audit 2026-04-26 #20) 把 gen_id 标记到 _cancelled 集合,
    _run_one_job 后续路径检查到会跳过 _mark_failed, 让路由方写的
    'failed/用户取消' 不被技术细节覆盖。
    """
    # 始终标记 cancelled, 即使 proc 已经不在(可能正好刚结束),
    # _run_one_job finally 里会清理这个集合, 不会泄漏。
    _cancelled.add(gen_id)
    proc = _running_procs.get(gen_id)
    if proc is None:
        task = _job_tasks.get(gen_id)
        if task is not None:
            task.cancel()
        return False
    try:
        proc.terminate()  # SIGTERM, _run_one_job 会捕获 returncode 走 failed 路径
    except ProcessLookupError:
        pass
    except Exception as e:
        print(f'[job_runner] cancel gen={gen_id} failed: {e}', file=sys.stderr, flush=True)
    return True


# ─── 内部: per-user main loop ──────────────────────────────────────────


async def _per_user_runner(user_id: int) -> None:
    """单用户的串行主循环. 队列空 5 分钟自动退出, 用户再发起任务时重新启动.

    退出协议 (2026-04-26 audit 修复 timeout/enqueue race):
      ① 5 分钟没拿到任务 → 持 _state_lock 重新确认 queue 仍空 → lock 内
         pop _user_queues / _user_tasks 然后 return。
      ② 如果 lock 内发现 queue 已被 enqueue_job 塞了新任务(timeout 抛出
         与 enqueue 拿锁之间的 race window) → 不退出, continue 接着捞。
      ③ 异常 / shutdown 路径走 outer finally: 把 queue 残留的 gen_id
         全部 mark failed (内部错误 - runner 退出), 不让任务孤儿。

    旧版 bug: timeout 直接 return → outer finally 拿 lock pop queue,
    但 enqueue 在两者之间偷偷塞进新 gen_id, 该 gen_id 永远不被 dequeue,
    UI 永远显示"排队中"。
    """
    queue = _user_queues[user_id]
    try:
        while True:
            try:
                gen_id = await asyncio.wait_for(queue.get(), timeout=_IDLE_EXIT_SEC)
            except asyncio.TimeoutError:
                # ★ 关键: 在 lock 内重新确认 queue 空, 否则 race。
                async with _state_lock:
                    if queue.qsize() == 0:
                        _user_queues.pop(user_id, None)
                        _user_tasks.pop(user_id, None)
                        return
                # qsize > 0: timeout 抛出后 enqueue 抢先入队成功, 重入循环立即处理。
                continue
            try:
                await _run_one_job(gen_id, user_id)
            except Exception as e:
                # 兜底: 异常不能让整个主循环挂掉. P1 fix per 2026-04-26 audit:
                # 之前只 print 类型 + str(e), 没 traceback, 难定位是哪行抛错.
                import traceback as _tb
                print(f'[job_runner] runner crash for gen={gen_id}: {type(e).__name__}: {e}',
                      file=sys.stderr, flush=True)
                _tb.print_exc(file=sys.stderr)
                sys.stderr.flush()
                await _mark_failed(gen_id, f'内部错误: {type(e).__name__}')
            finally:
                queue.task_done()
    finally:
        # outer finally: 仅在异常 / cancel / shutdown 路径触发(正常 timeout
        # 退出已经在循环里 return)。此时无论 queue 是否还有任务都要 pop —
        # 我们已经无法继续干活, 残留任务必须 mark failed 不能孤儿。
        async with _state_lock:
            queue_was = _user_queues.get(user_id)
            _user_queues.pop(user_id, None)
            _user_tasks.pop(user_id, None)
        if queue_was is not None:
            while True:
                try:
                    orphan_gid = queue_was.get_nowait()
                except asyncio.QueueEmpty:
                    break
                try:
                    await _mark_failed(orphan_gid, '内部错误: runner 退出')
                except Exception as e:
                    print(f'[job_runner] orphan mark_failed gen={orphan_gid} failed: {e}',
                          file=sys.stderr, flush=True)


# ─── 内部: 单 job 执行 ────────────────────────────────────────────────


async def _run_one_job(gen_id: int, user_id: int) -> None:
    """跑一个 generation: 启动 Node worker, 解析 stdout, 更新 DB, publish."""
    # ① 标记 running
    async with async_session() as db:
        result = await db.execute(select(Generation).where(Generation.id == gen_id))
        gen = result.scalar_one_or_none()
        if gen is None or gen.status not in ('queued',):
            # 用户在排队期间删了记录或已经 cancel — 静默跳过
            return
        gen.status = 'running'
        gen.started_at = _now_local()
        gen.progress = '正在初始化...'
        # 拿 job 参数
        input_text = gen.input_text or ''
        template_type = gen.template_type or 'report'
        model_used = gen.model_used or ''
        source_idx = gen.source_idx
        enable_tools_flag = bool(gen.enable_tools)
        # R4 (2026-05-02): per-job orchestrator 开关. 跟其它 gen.* 字段一起在 session
        # 内 snapshot 成 local var, 避免后面 detached 访问时被 lazy-expire (虽然当前
        # session 配 expire_on_commit=False 是安全的, 但保持一致风格更稳).
        orchestrator_flag = bool(getattr(gen, 'orchestrator', False))
        await db.commit()
    await _record_trace_event(
        gen_id,
        phase='worker',
        span_type='job',
        name='job_started',
        status='ok',
        source_idx=source_idx,
        meta={'templateType': template_type, 'model': model_used, 'enableTools': enable_tools_flag},
    )
    status_payload = status_event('running', progress='正在初始化...', source='job', jobId=gen_id)
    status_payload['type_legacy'] = 'status'
    job_broadcaster.publish(gen_id, status_payload)

    # ② 准备 worker 输入. user_id 用于 worker 调 backend ai_proxy 时鉴权 —
    # 用 auth_service.create_token 签一个该用户的 JWT, 跟用户登录后拿到的 token
    # 同源同效, 走 /api/proxy 时通过 Authorization: Bearer 鉴权.
    # JWT_EXPIRE_MINUTES (默认 1440 分钟 = 24h) 远超 _JOB_TIMEOUT_SEC, 不会过期.
    from .. import config as _cfg
    from .auth_service import create_token
    from ..models.user import User
    async with async_session() as db:
        user_row = await db.execute(select(User).where(User.id == user_id))
        user_obj = user_row.scalar_one_or_none()
    if user_obj is None:
        await _mark_failed(gen_id, '用户不存在(可能被删除)')
        return
    worker_token = create_token(user_obj.id, user_obj.username, user_obj.role or 'user')

    try:
        source_idx = int(source_idx)
    except (TypeError, ValueError):
        source_idx = -1
    if source_idx < 0:
        for i, src in enumerate(_cfg.API_SOURCES):
            if model_used in (src.get('models') or []):
                source_idx = i
                break
    if source_idx < 0 and _cfg.API_SOURCES:
        source_idx = 0  # fallback 第一个 source
    templates_dir = os.environ.get('KM_TEMPLATES_DIR') or os.path.join(_PROJECT_ROOT, 'frontend', 'src', 'templates')
    # R4 (2026-05-02): Orchestrator-worker Phase 1 feature flag.
    # Per-job 优先 (gen.orchestrator 由 POST /api/jobs body 决定),
    # KM_ORCHESTRATOR=1 是运维"全局强制开"覆盖 (用于灰度/AB 时一键打开).
    # 矩阵:
    #   gen.orchestrator=1 + env未设  → 开 (用户主动开)
    #   gen.orchestrator=0 + env未设  → 关 (默认)
    #   gen.orchestrator=任意 + env=1 → 强制开 (运维覆盖)
    # frontend/src/services/generation.js 据 cfg.orchestrator 走 runOrchestratorPhase1
    # (6 个维度子 agent 并行) 替代单 SEARCHER. 后续如要做"用户级"开关 (admin
    # 设置整账户默认), 可在 User 表加列与此 OR 一起算.
    env_force_on = os.environ.get('KM_ORCHESTRATOR', '0').strip() in ('1', 'true', 'yes', 'on')
    use_orchestrator = orchestrator_flag or env_force_on
    worker_input = {
        'genId': gen_id,
        'userId': user_id,
        'input': input_text,
        'tplType': template_type,
        'cfg': {
            'sourceIdx': source_idx,
            'model': model_used,
            'thinkOn': True,
            'fileText': '',  # MVP: 文件预提取在前端做, 先不支持 worker 阶段.
                              # 后续如果要支持上传文件后台跑, 在 Generation 表加 file_text
            # R4 (2026-05-02): Orchestrator-worker 开关 — 透传给 generation.js
            'orchestrator': use_orchestrator,
        },
        # R3++ (2026-04-27): 联网工具开关. 透传到 worker, worker 据此决定是否
        # 拉 /api/tools/schemas 注入 cfg.tools, 进而触发 callOpenAI 多轮 tool loop.
        'enableTools': enable_tools_flag,
        'apiBase': _internal_api_base(),
        'authToken': worker_token,
        'templatesDir': templates_dir,
        # 模板路径 — worker fs.readFileSync 读 dist/templates/* (build 后的位置).
        # 本地 dev 也读 dist/, 因为 worker 不走 vite import.meta.glob.
        'projectRoot': _PROJECT_ROOT,
    }

    # ③ 启动 subprocess
    if not os.path.isfile(_WORKER_SCRIPT):
        await _mark_failed(gen_id,
            f'worker 脚本未找到: {_WORKER_SCRIPT}. 检查 workers/ 目录是否部署.')
        return

    try:
        # P0 fix per 2026-04-26: stream limit=8MB. 默认 64KB 在 worker 输出
        # done 事件 (含完整 result html ~50-200KB) 或单个超大 LLM content chunk 时
        # 触发 ValueError("Separator is found, but chunk is longer than limit"),
        # 任务整体崩溃 fail. 8MB 给了 4 倍 worst-case (200KB) 安全余量, 又不至于
        # 让恶意 worker 输出无限消耗内存.
        proc = await asyncio.create_subprocess_exec(
            _NODE_BIN, _WORKER_SCRIPT,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=_PROJECT_ROOT,
            limit=8 * 1024 * 1024,
        )
    except NotImplementedError:
        loop_name = type(asyncio.get_running_loop()).__name__
        await _mark_failed(
            gen_id,
            (
                'subprocess 启动失败: NotImplementedError: '
                f'当前事件循环不支持子进程 (loop={loop_name})。'
                'Windows 下请勿使用 uvicorn --reload，'
                '改用 `python run.py` 或不带 --reload 的 uvicorn 命令。'
            ),
        )
        return
    except FileNotFoundError:
        await _mark_failed(gen_id, f'node 命令未找到 ({_NODE_BIN}). 检查 Node.js 安装.')
        return
    except Exception as e:
        await _mark_failed(gen_id, f'subprocess 启动失败: {type(e).__name__}: {e}')
        return

    _running_procs[gen_id] = proc
    await _record_trace_event(
        gen_id,
        phase='worker',
        span_type='worker',
        name='subprocess_started',
        status='ok',
        source_idx=source_idx,
        meta={'node': _NODE_BIN, 'script': _WORKER_SCRIPT},
    )
    # ★ (P1 audit 2026-04-26 #19) 立即并发起一个 stderr consumer。
    # 旧版只在 worker 退出后 `await proc.stderr.read()`, 但 OS pipe buffer
    # 默认 64KB, worker 边跑边写 stderr 写超过即阻塞 → stdout 也无法 produce
    # → _consume_worker_stdout 收不到事件 → 20 分钟硬超时杀进程, 错误归
    # 类成"生成超时"而不是真实的 worker 报错。现在并发读 stderr 防死锁。
    stderr_task = asyncio.create_task(_consume_worker_stderr(proc))
    try:
        # 喂 stdin (一次性写完关闭)
        proc.stdin.write(json.dumps(worker_input, ensure_ascii=False).encode('utf-8'))
        proc.stdin.write(b'\n')
        await proc.stdin.drain()
        proc.stdin.close()

        # 解析 stdout NDJSON, 同时配 hard timeout
        result = await asyncio.wait_for(
            _consume_worker_stdout(gen_id, proc, enable_tools_flag),
            timeout=_JOB_TIMEOUT_SEC,
        )
        # _consume_worker_stdout 返回 None=正常 / 'done' 已处理, 或抛异常
        # 等 process 退出
        rc = await proc.wait()
        # 收尾 stderr task — 给它 2s 把残余数据消化完。
        try:
            stderr_text = await asyncio.wait_for(stderr_task, timeout=2.0)
        except (asyncio.TimeoutError, Exception):
            stderr_task.cancel()
            stderr_text = ''
        if rc != 0:
            # (P1 audit #20) 用户主动 cancel 时 SIGTERM 会让 rc != 0,
            # 但路由方已写过 error_msg='用户取消' — 跳过 _mark_failed 防覆盖。
            if gen_id in _cancelled:
                return
            err = stderr_text.strip()[:400] or f'exit={rc}'
            # 如果 result == 'done' 那是 worker 已经发了 done 事件正常完成,
            # subprocess 仍然非零退出是奇怪 case, 但不算失败.
            if result != 'done':
                await _mark_failed(gen_id, f'worker 退出 {rc}: {err}')
                return
        if result != 'done':
            await _mark_worker_exit_without_done(gen_id)
            return
    except asyncio.TimeoutError:
        try:
            proc.kill()
        except ProcessLookupError:
            pass
        # 同样检查 cancel — 用户 cancel 时刚好卡在 wait_for 也会走这条路径。
        if gen_id in _cancelled:
            return
        await _mark_failed(gen_id, f'生成超时 ({_JOB_TIMEOUT_SEC}s),已停止')
        return
    finally:
        _running_procs.pop(gen_id, None)
        _cancelled.discard(gen_id)  # 防 cancel 标记泄漏到下一个同 gen_id 任务
        # stderr_task 通常已 done 或被 cancel, 这里再保险 cancel 一次。
        if not stderr_task.done():
            stderr_task.cancel()


async def _consume_worker_stderr(proc: asyncio.subprocess.Process) -> str:
    """并发读 worker stderr 防 OS pipe buffer (默认 64KB) 写满死锁。

    旧版做法是 worker 退出后再 `proc.stderr.read()` 一次性读完, 但这等于
    假设 worker stderr 总输出 ≤ 64KB — 任何 worker 多写一点 (debug
    console.error 几个大对象) 就阻塞写, 进而阻塞 stdout 输出, 进而
    _consume_worker_stdout 收不到事件, 进而 wait_for(_JOB_TIMEOUT_SEC)
    硬超时杀进程, 错误归类成"生成超时"而非真实的 worker 报错。

    现在: subprocess 启动后立即 spawn 这个协程并发读, OS pipe 永远不会
    满。stderr 内容存到 chunks list 用作错误诊断, 上限 64KB 防止 worker
    无意义输出撑爆内存 (超出后继续读但丢弃, 只是不再 append 到 list)。

    Returns:
        所有(或上限内的)stderr 文本, decode 用 utf-8 errors=replace。
    """
    chunks: list[str] = []
    total_size = 0
    MAX_BUFFERED = 64 * 1024  # 内存里最多保 64KB 用作 error_msg 取材
    truncated = False
    try:
        while True:
            try:
                # read(N) 等到至少 1 byte 或 EOF, 不会"无数据时空转"
                chunk = await proc.stderr.read(8192)
            except (asyncio.CancelledError, BrokenPipeError, ConnectionResetError):
                break
            if not chunk:
                break  # EOF
            decoded = chunk.decode('utf-8', errors='replace')
            if total_size < MAX_BUFFERED:
                chunks.append(decoded)
                total_size += len(decoded)
                if total_size >= MAX_BUFFERED and not truncated:
                    chunks.append('\n…[stderr 超过 64KB, 后续输出已丢弃]\n')
                    truncated = True
            # 超过 MAX_BUFFERED 后继续 await read 让 worker 不阻塞,
            # 只是不存到 chunks 里 — 这才是防死锁的关键。
    except Exception as e:
        # 防御性: 任何意外错误都不能让本协程崩, 否则 _run_one_job
        # 的 `await stderr_task` 会抛同样的错。
        print(f'[job_runner] _consume_worker_stderr crashed: {type(e).__name__}: {e}',
              file=sys.stderr, flush=True)
    return ''.join(chunks)


async def _consume_worker_stdout(gen_id: int, proc: asyncio.subprocess.Process, enable_tools: bool = False) -> str | None:
    """逐行读 worker stdout (NDJSON), 解析事件 → 更新 DB + publish.

    Args:
        enable_tools: job 创建时是否打开了"联网工具". 仅当 True 时,
            done 分支会做 evidence 表非空校验 (Bug D fail-fast).

    Returns 'done' 表示 worker 发了 done 事件, None 表示流结束但没 done.
    """
    stream_buf: list[str] = []
    think_buf: list[str] = []
    last_db_flush = time.time()
    DB_FLUSH_INTERVAL = 1.5  # 秒. 太频繁 flush 把 SQLite 锁炸, 1.5s 一次足够前端流畅.

    async def flush_stream_to_db():
        if not stream_buf and not think_buf:
            return
        s = ''.join(stream_buf)
        t = ''.join(think_buf)
        async with async_session() as db:
            await db.execute(
                update(Generation)
                .where(Generation.id == gen_id)
                .values(stream_text=s, think_text=t)
            )
            await db.commit()

    while True:
        line = await proc.stdout.readline()
        if not line:
            break
        text = line.decode('utf-8', 'replace').strip()
        if not text:
            continue
        try:
            ev = json.loads(text)
        except Exception:
            # worker 偶尔可能 print 调试信息, 跳过
            continue
        ev_type = ev.get('type')
        if ev_type == 'content':
            stream_buf.append(ev.get('chunk', ''))
            payload = content_delta(ev.get('chunk', ''), source='job', jobId=gen_id)
            payload['type_legacy'] = 'content'
            payload['chunk'] = ev.get('chunk', '')
            payload['receivedAt'] = ev.get('receivedAt') or _now_local().isoformat(timespec='seconds')
            job_broadcaster.publish(gen_id, payload)
        elif ev_type == 'think':
            think_buf.append(ev.get('chunk', ''))
            payload = reasoning_delta(ev.get('chunk', ''), source='job', jobId=gen_id)
            payload['type_legacy'] = 'think'
            payload['chunk'] = ev.get('chunk', '')
            payload['receivedAt'] = ev.get('receivedAt') or _now_local().isoformat(timespec='seconds')
            job_broadcaster.publish(gen_id, payload)
        elif ev_type == 'step':
            progress = ev.get('text', '')[:120]
            async with async_session() as db:
                await db.execute(
                    update(Generation)
                    .where(Generation.id == gen_id)
                    .values(progress=progress)
                )
                await db.commit()
            payload = {'type': 'step', 'text': progress, 'jobId': gen_id, 'source': 'job', 'schemaVersion': 1}
            payload['receivedAt'] = ev.get('receivedAt') or _now_local().isoformat(timespec='seconds')
            job_broadcaster.publish(gen_id, payload)
        elif ev_type == 'progress':
            # 仅 publish, 不入库 (太频繁, 而且没有持久价值)
            payload = {'type': 'progress', 'jobId': gen_id, 'source': 'job', 'schemaVersion': 1, **ev}
            payload['receivedAt'] = ev.get('receivedAt') or _now_local().isoformat(timespec='seconds')
            job_broadcaster.publish(gen_id, payload)
        elif ev_type in ('tool_call', 'tool_result'):
            # R3++ (2026-04-27): 联网工具事件 (web_search/fetch_url/...).
            # publish 给 ResultView 显示"🔍 正在搜索..."等实时反馈,同时写轻量
            # trace_event 供事后排查; 真实工具结果详情仍以 Evidence 表为准。
            # 2026-05-02 (R4): worker 现在透传 agentId, 让 trace 表能按真实
            # dimension agent (agent_basic/...) 分桶, 而不是一律 'main'.
            agent_id = str(ev.get('agentId') or 'main')[:80]
            if ev_type == 'tool_call':
                await _record_trace_event(
                    gen_id,
                    phase='tool_loop',
                    agent_id=agent_id,
                    span_type='tool_call',
                    name=ev.get('name') or '',
                    status='started',
                    tool_name=ev.get('name') or '',
                    meta={'args': ev.get('args') or {}},
                )
            else:
                await _record_trace_event(
                    gen_id,
                    phase='tool_loop',
                    agent_id=agent_id,
                    span_type='tool_result',
                    name=ev.get('name') or '',
                    status='ok' if ev.get('ok') else 'error',
                    tool_name=ev.get('name') or '',
                    message=(ev.get('summary') or '')[:500],
                )
            if ev_type == 'tool_call':
                payload = {
                    'type': 'tool.call.started',
                    'toolCallId': str(ev.get('id') or f'tool-{gen_id}-{time.time_ns()}'),
                    'id': str(ev.get('id') or f'tool-{gen_id}'),
                    'name': ev.get('name') or '',
                    'args': ev.get('args') or {},
                    'agentId': agent_id,
                    'jobId': gen_id,
                    'source': 'job',
                    'schemaVersion': 1,
                }
                payload['type_legacy'] = 'tool_call'
            else:
                payload = {
                    'type': 'tool.result',
                    'toolCallId': str(ev.get('id') or f'tool-{gen_id}'),
                    'id': str(ev.get('id') or f'tool-{gen_id}'),
                    'name': ev.get('name') or '',
                    'ok': bool(ev.get('ok')),
                    'result': ev.get('result'),
                    'error': ev.get('error'),
                    'summary': ev.get('summary'),
                    'agentId': agent_id,
                    'jobId': gen_id,
                    'source': 'job',
                    'schemaVersion': 1,
                }
                payload['type_legacy'] = 'tool_result'
            payload['receivedAt'] = ev.get('receivedAt') or _now_local().isoformat(timespec='seconds')
            job_broadcaster.publish(gen_id, payload)
        elif ev_type == 'provider_retry':
            from_idx = ev.get('fromSourceIdx')
            to_idx = ev.get('toSourceIdx')
            reason = ev.get('reason') or 'unknown'
            message = ev.get('message') or ''
            try:
                src_idx = int(to_idx) if to_idx is not None else None
            except (TypeError, ValueError):
                src_idx = None
            await _record_trace_event(
                gen_id,
                phase='provider',
                agent_id='proxy',
                span_type='retry',
                name='provider_failover',
                status='retrying',
                source_idx=src_idx,
                error_code=str(reason),
                message=f'{message} ({from_idx} -> {to_idx})',
                meta={
                    'model': ev.get('model') or '',
                    'fromSourceIdx': from_idx,
                    'toSourceIdx': to_idx,
                    'attempt': ev.get('attempt'),
                    'reason': reason,
                },
            )
            payload = provider_retry_event(
                model=ev.get('model') or '',
                fromSourceIdx=from_idx,
                toSourceIdx=to_idx,
                reason=reason,
                message=message,
                attempt=ev.get('attempt'),
                jobId=gen_id,
            )
            payload['type_legacy'] = 'provider_retry'
            payload['receivedAt'] = ev.get('receivedAt') or _now_local().isoformat(timespec='seconds')
            job_broadcaster.publish(gen_id, payload)
        elif ev_type == 'done':
            # 最终结果. flush 一切到 DB + publish snapshot.
            html = ev.get('html', '')
            json_data = ev.get('jsonData')
            await flush_stream_to_db()

            # ★ Bug D fail-fast (2026-04-29 docs/BUG_D_TOOL_CALL_REGRESSION.md):
            # 如果 worker 报告 done 但 enable_tools=1 且 evidence 表 0 行,
            # 说明上游模型未真实调用任何工具 (探针确认 BlazeAI 上 grok/deepseek/qwen
            # 等收到 tools 字段后假装支持却从不发 OpenAI 协议 delta.tool_calls).
            # 此时 result_html 全是 LLM 凭训练数据编造的假报告 (典型征兆: keyUrlsScraped
            # 含 https://aiqicha.baidu.com/company_detail_4310 这种凑数 ID).
            # 必须 fail-fast 把 status 改 failed, 不让用户被假报告骗.
            if enable_tools:
                async with async_session() as db:
                    cnt = (await db.execute(
                        select(func.count(Evidence.id)).where(Evidence.job_id == gen_id)
                    )).scalar_one()
                if not cnt:
                    # R10c (2026-05-08): xinjianya/BlazeAI 等老 source 已撤,
                    # 生产全是 SiliconFlow. 推荐名同步为生产实际在用的 model.
                    msg = ('当前模型未真实调用任何工具 (evidence=0). 报告内容均为模型编造,不可信. '
                           '请改用支持 OpenAI function calling 的模型. 推荐: '
                           'Pro/moonshotai/Kimi-K2.6 (SiliconFlow, 实测真发 tool_calls) '
                           '或 deepseek-ai/DeepSeek-V4-Flash (SiliconFlow). '
                           '详见 docs/BUG_D_TOOL_CALL_REGRESSION.md.')
                    await _mark_failed(gen_id, msg)
                    return None

            completion_status = await _completion_status_for_job(gen_id)
            completion_progress = '降级完成' if completion_status == 'degraded_done' else '已完成'

            async with async_session() as db:
                await db.execute(
                    update(Generation)
                    .where(Generation.id == gen_id)
                    .values(
                        status=completion_status,
                        progress=completion_progress,
                        result_html=html,
                        completed_at=_now_local(),
                    )
                )
                await db.commit()
                # 拿 share_token 给 publish
                result = await db.execute(select(Generation).where(Generation.id == gen_id))
                gen = result.scalar_one_or_none()
                share_token = gen.share_token if gen else None
            await _record_trace_event(
                gen_id,
                phase='worker',
                span_type='job',
                name='job_completed',
                status='degraded' if completion_status == 'degraded_done' else 'ok',
                meta={'hasJsonData': json_data is not None, 'htmlLength': len(html or ''), 'completionStatus': completion_status},
            )
            payload = done_event(
                source='job',
                jobId=gen_id,
                status=completion_status,
                shareToken=share_token,
                jsonData=json_data,
            )
            payload['type_legacy'] = 'done'
            job_broadcaster.publish(gen_id, payload)
            return 'done'
        elif ev_type == 'error':
            msg = ev.get('message', 'worker 报告未知错误')[:480]
            await _mark_failed(gen_id, msg)
            return None
        # 周期性 flush stream_text 到 DB (新订阅者从快照读累计)
        if time.time() - last_db_flush > DB_FLUSH_INTERVAL:
            await flush_stream_to_db()
            last_db_flush = time.time()

    # stdout 流结束, 没 done 事件 — 走兜底 (如果没标 failed)
    await flush_stream_to_db()
    return None


async def _mark_failed(gen_id: int, error_msg: str) -> None:
    # ★ Bug D fail-fast (扩展, 2026-04-29): 不论调用路径
    # (done 检查 / worker emit error / subprocess 非零退出 / timeout / cancel),
    # 只要 enable_tools=1 但 evidence 表 0 行, 就用更精确的诊断信息覆盖原 msg.
    # 例: Job 82 实测 'Request failed: other side closed' 这类网络错误若同时
    # 命中 0 ev, 说明根因不是网络而是模型不发 tool_calls — 给用户网络错误提示
    # 是误导. 用 'in error_msg' 去重, 避免 done 路径已写过的精确 msg 被再次包装.
    if '未真实调用任何工具' not in error_msg:
        try:
            async with async_session() as db:
                row = (await db.execute(
                    select(Generation.enable_tools).where(Generation.id == gen_id)
                )).first()
                if row and row[0]:
                    ev_count = (await db.execute(
                        select(func.count(Evidence.id)).where(Evidence.job_id == gen_id)
                    )).scalar_one()
                    if not ev_count:
                        # 2026-05-01: 区分错误类型, 不要把上游限流/超时一律误判为"模型不发 tool_calls".
                        # rate limit / empty output / timeout / 502/503/500 → 上游问题, 推荐等待或换源
                        # 其余 (如 JSON 解析失败 / 没收到任何 streaming 数据) → 模型可能真不发 tool_calls
                        # 中英文关键词都覆盖, xinjianya/BlazeAI 错误文案中英混用.
                        err_lower = str(error_msg).lower()
                        err_raw = str(error_msg)
                        is_upstream = (
                            any(kw in err_lower for kw in (
                                'rate limit', 'empty output', 'timeout', 'internal_error',
                                'service unavailable', '503', '502', '500', 'overloaded',
                                'request failed', 'connection', 'too many requests',
                                'upstream', 'gateway', 'try again later',
                            ))
                            or any(kw in err_raw for kw in (
                                '请求过于频繁', '稍后再试', '稍后重试', '限流', '过于频繁',
                                '服务不可用', '上游', '网关错误', '繁忙', '账户余额',
                                '调试中', '暂时不可用',
                            ))
                        )
                        if is_upstream:
                            error_msg = (
                                '当前调用上游网关超载/限流 (evidence=0). '
                                f'原始错误: {str(error_msg)[:80]}. '
                                '建议: (a) 等待 5-10 分钟让上游恢复, 或 (b) 切换到另一个 source/模型重试. '
                                '可用模型: Pro/moonshotai/Kimi-K2.6, deepseek-ai/DeepSeek-V4-Flash, Pro/zai-org/GLM-5.1 (均 SiliconFlow).'
                            )
                        else:
                            error_msg = (
                                '当前模型未真实调用任何工具 (evidence=0). '
                                f'原始错误: {str(error_msg)[:80]}. '
                                '根因: 模型可能不发 OpenAI 协议 tool_calls 增量. '
                                '推荐换用: Pro/moonshotai/Kimi-K2.6 (SiliconFlow, 实测真发 tool_calls). '
                                '详见 docs/BUG_D_TOOL_CALL_REGRESSION.md.'
                            )
        except Exception as e:
            # 检查失败不能让原 _mark_failed 失败 — 保留原 msg 让用户至少看到一种错误.
            print(f'[job_runner] _mark_failed evidence-check failed for gen={gen_id}: {e}',
                  file=sys.stderr, flush=True)

    async with async_session() as db:
        await db.execute(
            update(Generation)
            .where(Generation.id == gen_id)
            # 已经是 done 的不要被 'failed' 覆盖
            .where(Generation.status.in_(('queued', 'running')))
            .values(
                status='failed',
                error_msg=error_msg[:500],
                progress='失败',
                completed_at=_now_local(),
            )
        )
        await db.commit()
    await _record_trace_event(
        gen_id,
        phase='worker',
        span_type='job',
        name='job_failed',
        status='error',
        error_code='generation_failed',
        message=error_msg,
    )
    job_broadcaster.publish(gen_id, {'type': 'failed', 'error': error_msg})
