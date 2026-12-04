"""Alembic env.py — 配项目 async engine + Base.metadata.

设计:
  - sys.path 加 backend/ 让 'from app...' import 工作
  - DATABASE_URL 从 app.config 读 (而不是 alembic.ini), 与项目 runtime 一致
  - target_metadata = Base.metadata 让 autogenerate 可用
  - 必须 import 全部 models (即便不直接用), 让 metadata 包含全部表

新增 migration:
  cd backend
  .venv/Scripts/alembic.exe revision --autogenerate -m "describe change"
  .venv/Scripts/alembic.exe upgrade head

第一次部署 (生产 db 已经有 schema):
  .venv/Scripts/alembic.exe stamp head     # 标记当前 db 为 baseline, 不实际跑

回滚一步:
  .venv/Scripts/alembic.exe downgrade -1
"""
import asyncio
import os
import sys
from logging.config import fileConfig
from pathlib import Path

from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from alembic import context

# 让 'from app.config import ...' 能 import — alembic 跑在 backend/ 里, 加 sys.path
_BACKEND_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(_BACKEND_ROOT))

# 用项目 runtime 的 DATABASE_URL — 别在 alembic.ini 里配, 防 .env 改了 alembic 落后
from app.config import DATABASE_URL  # noqa: E402
from app.database import Base  # noqa: E402

# Force-import 全部 models, 否则 Base.metadata 不包含它们
from app.models import (  # noqa: E402,F401
    user, generation, chat, kb, evidence, generation_runtime,
    model_health, tool_execution, tool_health, refresh_token,
)

config = context.config
config.set_main_option('sqlalchemy.url', DATABASE_URL)

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    url = config.get_main_option('sqlalchemy.url')
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={'paramstyle': 'named'},
        # SQLite 不支持 ALTER COLUMN 等, 用 batch_op 模式
        render_as_batch=url.startswith('sqlite'),
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    is_sqlite = connection.dialect.name == 'sqlite'
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        render_as_batch=is_sqlite,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix='sqlalchemy.',
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
