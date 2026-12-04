"""drift_fix_m4 — align ORM-vs-db schema baselines

Revision ID: ad12c7993c45
Revises: b2b72480e01c
Create Date: 2026-05-08 23:50

Background:
  Phase E1 stamped baseline b2b72480e01c against an old prod-like db
  (backend/newshijie.db). Alembic autogenerate then revealed three
  ORM-vs-db drifts that the runtime _SQLITE_INDEX_MIGRATIONS path had
  silently introduced (or that fresh-db create_all and old-db state
  diverged on). M4 cleans them up.

Three drifts addressed:

  1. chat_sessions
     - Old ORM: is_archived had `index=True` -> ix_chat_sessions_is_archived
       (single-col). No query filters by is_archived alone -- every query
       does WHERE user_id=? AND is_archived=? (chat.py:911), so the
       single-col index is dead weight.
     - Runtime _SQLITE_INDEX_MIGRATIONS: created
       ix_chat_sessions_user_archived (user_id, is_archived) -- the
       optimal composite for the real query pattern.
     - M4 fix: ORM declares the composite in __table_args__, drops
       index=True from is_archived. Migration drops the redundant
       single-col index and ensures composite exists.

  2. generations.status
     - ORM declares `index=True`. Runtime db has it (create_all);
       baseline db (created before status had index=True) does not.
     - M4 fix: migration adds ix_generations_status to old dbs.

  3. tool_result_cache
     - ORM declares UniqueConstraint(name='uq_tool_result_cache_key'),
       which SQLite materializes as sqlite_autoindex_tool_result_cache_1.
     - Runtime _SQLITE_INDEX_MIGRATIONS *additionally* created a unique
       INDEX named ix_tool_result_cache_key on the same columns -- a
       redundant pair, doubling write cost on every cache insert.
     - M4 fix: drop the redundant ix_tool_result_cache_key, remove it
       from _SQLITE_INDEX_MIGRATIONS. UniqueConstraint stays.

Idempotency:
  All DDL uses IF EXISTS / IF NOT EXISTS so the migration is safe to
  run on either state -- old prod baseline db (missing indexes) or fresh
  runtime db (already has them, including the redundant ix_*).
"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'ad12c7993c45'
down_revision: Union[str, Sequence[str], None] = 'b2b72480e01c'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # Drift 1: chat_sessions composite index
    op.execute(
        'CREATE INDEX IF NOT EXISTS ix_chat_sessions_user_archived '
        'ON chat_sessions (user_id, is_archived)'
    )
    op.execute('DROP INDEX IF EXISTS ix_chat_sessions_is_archived')

    # Drift 2: generations.status index (ORM declares index=True)
    op.execute(
        'CREATE INDEX IF NOT EXISTS ix_generations_status '
        'ON generations (status)'
    )

    # Drift 3: tool_result_cache redundant unique index
    op.execute('DROP INDEX IF EXISTS ix_tool_result_cache_key')


def downgrade() -> None:
    # Restore redundant ix_tool_result_cache_key (best-effort reverse).
    op.execute(
        'CREATE UNIQUE INDEX IF NOT EXISTS ix_tool_result_cache_key '
        'ON tool_result_cache (tool_name, args_hash)'
    )
    op.execute('DROP INDEX IF EXISTS ix_generations_status')
    op.execute(
        'CREATE INDEX IF NOT EXISTS ix_chat_sessions_is_archived '
        'ON chat_sessions (is_archived)'
    )
    op.execute('DROP INDEX IF EXISTS ix_chat_sessions_user_archived')
