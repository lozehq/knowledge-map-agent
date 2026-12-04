"""baseline_2026_05_08

Phase E1 (2026-05-08): Alembic baseline marker.

这是 Alembic 接入的零号 revision — 故意写成 no-op (upgrade/downgrade 都 pass).
目的:
  - 给现有 db 一个 stamp 标记 (alembic stamp head), 避免 Alembic 把
    "db 已经存在的 14 张表" 误识别为 "需要从空 schema migrate 出来".
  - 让此后所有 schema 变更都走 alembic revision --autogenerate, 与
    backend/app/database.py 的 _MIGRATIONS 字典并存 (后者作 fallback,
    不再加新行, 留 P3 后续清理).

⚠️ Autogenerate 同时发现的 4 个 ORM-vs-db drift, 已记录在
docs/alembic-baseline-drift.md, 不在本 revision 里 apply,
留下次 sprint 单独处理 (避免 Phase E1 一次改太多).

Revision ID: b2b72480e01c
Revises:
Create Date: 2026-05-08 22:14:09
"""
from typing import Sequence, Union

# revision identifiers, used by Alembic.
revision: str = 'b2b72480e01c'
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Baseline marker — no-op. db schema 已由 _MIGRATIONS 字典 + create_all 建好."""
    pass


def downgrade() -> None:
    """Baseline downgrade — no-op. 真要 downgrade 应该手动恢复初始 db."""
    pass
