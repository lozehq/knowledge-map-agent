import sys
from sqlalchemy import text, event
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import create_async_engine, AsyncSession, async_sessionmaker
from sqlalchemy.orm import DeclarativeBase
from .config import DATABASE_URL

engine = create_async_engine(DATABASE_URL, echo=False)
async_session = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)


# P0 fix per 2026-04-26: 启用 SQLite WAL + busy_timeout, 解决并发 chat 撞 "database
# is locked" 导致的偶发 500. 默认 journal_mode=DELETE 下任何写都拿全局排他锁,
# 5s 内拿不到就抛 OperationalError; 改 WAL 后读不再阻塞写, 并发场景下 lock 概率
# 大幅下降. 加 busy_timeout=30000ms 给极端情况下的写写竞争 30 秒退避空间.
#
# 必须用 event.listens_for("connect"), 因为 PRAGMA 是 per-connection 的, 在 engine
# 初始化时设一次不会传播到 connection pool 后续打开的 connection. WAL 模式只需
# 在第一次连接时设置, journal 文件 .db-wal/.db-shm 会自动创建并被后续 connection
# 接管, 但其它 PRAGMA (busy_timeout / synchronous) 是 per-connection state.
#
# 注: SQLAlchemy 异步 dialect 的 connect 事件接收的是 sync DBAPI connection,
# 所以这里的 cursor.execute 是同步调用, 不需要 await.
@event.listens_for(engine.sync_engine, "connect")
def _sqlite_set_pragmas(dbapi_conn, _conn_record):
    cur = dbapi_conn.cursor()
    try:
        cur.execute("PRAGMA journal_mode=WAL")        # 写不阻塞读
        cur.execute("PRAGMA busy_timeout=30000")      # 锁等 30 秒
        cur.execute("PRAGMA synchronous=NORMAL")      # WAL 下安全, 比 FULL 快 ~3x
        cur.execute("PRAGMA foreign_keys=ON")         # 启用外键约束 (cascade delete 用)
    finally:
        cur.close()

class Base(DeclarativeBase):
    pass

async def get_db():
    async with async_session() as session:
        yield session


# Lightweight additive migrations: each entry is (table, column, ddl) where
# ddl is the full "ALTER TABLE ... ADD COLUMN ..." statement. We check the
# current column list via PRAGMA table_info and only run DDL that's missing,
# making this re-entrant across restarts without Alembic overhead.
#
# For destructive changes (drop column, type change), bite the bullet and
# introduce Alembic — this path is for small additions only.
_MIGRATIONS: list[tuple[str, str, str]] = [
    ('chat_sessions', 'last_skill_id',
     "ALTER TABLE chat_sessions ADD COLUMN last_skill_id VARCHAR(80) NOT NULL DEFAULT ''"),
    # P1-2: 推理模型 thinking 流单独存,与 content 解耦
    ('chat_messages', 'reasoning_content',
     "ALTER TABLE chat_messages ADD COLUMN reasoning_content TEXT"),
    # P4 (2026-04): 滑动窗口历史摘要。两列同时加 — summary 存压缩后的
    # 摘要文本,summary_until_msg_id 标记覆盖到哪条 message.id 为止。
    # nullable=False 但 default 安全 (空串 / 0),老 session 自动取默认值。
    ('chat_sessions', 'summary',
     "ALTER TABLE chat_sessions ADD COLUMN summary TEXT NOT NULL DEFAULT ''"),
    ('chat_sessions', 'summary_until_msg_id',
     "ALTER TABLE chat_sessions ADD COLUMN summary_until_msg_id INTEGER NOT NULL DEFAULT 0"),
    ('chat_sessions', 'active_kb_ids',
     "ALTER TABLE chat_sessions ADD COLUMN active_kb_ids JSON"),
    # R3++ (2026-04-26): generations 加 share_token 用于"分享链接"功能.
    # 老记录的 share_token 默认 NULL — 用户在 ResultView 触发分享时再 lazy 生成.
    ('generations', 'share_token',
     "ALTER TABLE generations ADD COLUMN share_token VARCHAR(32)"),
    ('generations', 'source_idx',
     "ALTER TABLE generations ADD COLUMN source_idx INTEGER NOT NULL DEFAULT 0"),
    # R3++ (2026-04-26 续): 后台异步生成任务. 7 个字段一起加,
    # 顺序无所谓(SQLite ALTER ADD COLUMN 各自独立). status default='done'
    # 关键: 老记录都是同步生成成功的, 默认 done 让历史数据自动正确显示.
    ('generations', 'status',
     "ALTER TABLE generations ADD COLUMN status VARCHAR(16) NOT NULL DEFAULT 'done'"),
    ('generations', 'progress',
     "ALTER TABLE generations ADD COLUMN progress VARCHAR(120) NOT NULL DEFAULT ''"),
    ('generations', 'stream_text',
     "ALTER TABLE generations ADD COLUMN stream_text TEXT NOT NULL DEFAULT ''"),
    ('generations', 'think_text',
     "ALTER TABLE generations ADD COLUMN think_text TEXT NOT NULL DEFAULT ''"),
    ('generations', 'error_msg',
     "ALTER TABLE generations ADD COLUMN error_msg VARCHAR(500) NOT NULL DEFAULT ''"),
    ('generations', 'started_at',
     "ALTER TABLE generations ADD COLUMN started_at DATETIME"),
    ('generations', 'completed_at',
     "ALTER TABLE generations ADD COLUMN completed_at DATETIME"),
    # R3++ (2026-04-27): 联网工具开关. 默认 0=False, 老记录视为未启用工具.
    # SQLite Boolean 实际存 0/1 INTEGER, ORM 层 Column(Boolean) 自动转 Python bool.
    ('generations', 'enable_tools',
     "ALTER TABLE generations ADD COLUMN enable_tools BOOLEAN NOT NULL DEFAULT 0"),
    # R4 (2026-05-02): orchestrator-worker (6 dim agent 并行) 开关. 默认 0=False.
    # 老记录都是单 agent 路径生成, default 0 = 行为兼容. job_runner 读这列决定是否
    # 让 worker cfg.orchestrator=true; 同时 KM_ORCHESTRATOR=1 仍可强制覆盖为 true.
    ('generations', 'orchestrator',
     "ALTER TABLE generations ADD COLUMN orchestrator BOOLEAN NOT NULL DEFAULT 0"),
    # 2026-05-04 (commit 5h Phase 2): 聊天会话软归档. 默认 0 = 活跃; 1 = 归档.
    # GET /api/chat/sessions 默认过滤 is_archived=0, 用户的"改为归档"按钮把
    # 这列翻转, 不删数据. ix 索引让"列出活跃会话"扫描走 PRAGMA partial scan,
    # 不需要 full table scan.
    ('chat_sessions', 'is_archived',
     "ALTER TABLE chat_sessions ADD COLUMN is_archived BOOLEAN NOT NULL DEFAULT 0"),
    ('chat_messages', 'usage',
     "ALTER TABLE chat_messages ADD COLUMN usage JSON"),
    ('tool_health', 'success_rate',
     "ALTER TABLE tool_health ADD COLUMN success_rate INTEGER NOT NULL DEFAULT 0"),
]

_SQLITE_INDEX_MIGRATIONS: list[tuple[str, str]] = [
    (
        'ix_generations_share_token',
        'CREATE UNIQUE INDEX IF NOT EXISTS ix_generations_share_token '
        'ON generations (share_token)',
    ),
    (
        'ix_chat_sessions_user_archived',
        'CREATE INDEX IF NOT EXISTS ix_chat_sessions_user_archived '
        'ON chat_sessions (user_id, is_archived)',
    ),
    (
        'ix_tool_execution_session_created',
        'CREATE INDEX IF NOT EXISTS ix_tool_execution_session_created '
        'ON tool_execution_logs (session_id, created_at)',
    ),
    (
        'ix_tool_health_tool_name',
        'CREATE UNIQUE INDEX IF NOT EXISTS ix_tool_health_tool_name '
        'ON tool_health (tool_name)',
    ),
    # M4 (2026-05-08): ix_tool_result_cache_key 已删除 — 跟 ToolResultCache.UniqueConstraint
    # 重复 (UniqueConstraint 自动创建 sqlite_autoindex_tool_result_cache_1, 同列同 unique).
    # alembic migration 252356ddf47e DROP 旧 db 上的 ix_*, 此后 unique 约束完全由 ORM 拥有.
]

_REQUIRED_TABLES = (
    'generations',
    'evidence',
    'generation_checkpoints',
    'generation_trace_events',
    'tool_execution_logs',
    'tool_health',
    'tool_result_cache',
    'model_health',
    'policy_documents',
    'policy_entities',
    'policy_evidence',
    'policy_relations',
    'refresh_tokens',  # Phase D 2026-05-08
)


def _register_models() -> None:
    """Import ORM models before create_all so schema init is self-contained."""
    from .models import chat as _chat_models  # noqa: F401
    from .models import evidence as _evidence_models  # noqa: F401
    from .models import generation as _generation_models  # noqa: F401
    from .models import generation_runtime as _generation_runtime_models  # noqa: F401
    from .models import kb as _kb_models  # noqa: F401
    from .models import model_health as _model_health_models  # noqa: F401
    from .models import policy as _policy_models  # noqa: F401
    from .models import refresh_token as _refresh_token_models  # noqa: F401  Phase D
    from .models import tool_execution as _tool_execution_models  # noqa: F401
    from .models import tool_health as _tool_health_models  # noqa: F401
    from .models import user as _user_models  # noqa: F401


async def _run_additive_migrations(conn) -> None:
    dialect_name = getattr(getattr(conn, 'dialect', None), 'name', '')
    if dialect_name and dialect_name != 'sqlite':
        print(f'[migrate] skipped lightweight SQLite migrations for dialect={dialect_name}',
              file=sys.stderr, flush=True)
        return
    for table, column, ddl in _MIGRATIONS:
        try:
            result = await conn.execute(text(f'PRAGMA table_info({table})'))
            existing_cols = {row[1] for row in result.fetchall()}  # row[1] == column name
            if column not in existing_cols:
                await conn.execute(text(ddl))
                print(f'[migrate] added column {table}.{column}', file=sys.stderr, flush=True)
        except OperationalError as e:
            msg = str(e).lower()
            if 'no such table' in msg or 'duplicate column name' in msg:
                print(f'[migrate] skipped {table}.{column}: {type(e).__name__}: {e}',
                      file=sys.stderr, flush=True)
                continue
            raise

    for index_name, ddl in _SQLITE_INDEX_MIGRATIONS:
        try:
            await conn.execute(text(ddl))
            print(f'[migrate] ensured index {index_name}', file=sys.stderr, flush=True)
        except OperationalError as e:
            msg = str(e).lower()
            if 'no such table' in msg:
                print(f'[migrate] skipped index {index_name}: {type(e).__name__}: {e}',
                      file=sys.stderr, flush=True)
                continue
            raise


async def _verify_required_schema(conn) -> None:
    dialect_name = getattr(getattr(conn, 'dialect', None), 'name', '')
    if dialect_name and dialect_name != 'sqlite':
        # Base.metadata.create_all is still authoritative for non-SQLite; the
        # table-existence SQL below is intentionally SQLite-specific.
        return
    result = await conn.execute(
        text("SELECT name FROM sqlite_master WHERE type = 'table'")
    )
    existing = {row[0] for row in result.fetchall()}
    missing = sorted(set(_REQUIRED_TABLES) - existing)
    if missing:
        raise RuntimeError(f'数据库 schema 初始化不完整, 缺少表: {", ".join(missing)}')


async def init_db():
    _register_models()
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
        await _run_additive_migrations(conn)
        await _verify_required_schema(conn)
