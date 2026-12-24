"""ensure_worktree на статусах ПСИ истории (политика веток 24.12.2026):
код истории живёт в ветке story/<код>-<slug>, а не в main — ПСИ-составитель
и сквозная приёмка работают в рабочей копии ветки истории. Ветка истории
появляется с первой дочерней задачей; история без кода проходит ПСИ в
корне, как раньше (демон не заводит пустую ветку).

Досье истории в worktree-режиме адресуется абсолютным путём в главный
checkout (context_bundle.dossier_line) — опасение из 0024 снято.

Revision ID: 0036
Revises: 0035
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

STATUSES = ("qa_ready", "in_testing")


def _update(expr: str, extra: str = "") -> None:
    for status in STATUSES:
        op.execute(
            sa.text(
                f"""
                UPDATE flow_status fs
                SET behaviors = {expr}
                FROM flow_version fv
                JOIN task_type tt ON tt.id = fv.task_type_id
                WHERE fs.flow_version_id = fv.id
                  AND fv.is_current
                  AND tt.key = 'story'
                  AND fs.status_key = '{status}'
                  {extra}
                """
            )
        )


def upgrade() -> None:
    _update(
        "fs.behaviors || '[\"ensure_worktree\"]'::jsonb",
        "AND NOT fs.behaviors @> '[\"ensure_worktree\"]'::jsonb",
    )


def downgrade() -> None:
    _update("fs.behaviors - 'ensure_worktree'")
