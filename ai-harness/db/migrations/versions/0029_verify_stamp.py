"""Печать верификации дельты + очередь слияний (концепт «печать», 13.12.2026).

task_stamp — зачёт ревью/QA на конкретную дельту ветки: HEAD ветки на момент
одобрения; активная печать одного вида на задачу (частичный уникальный
индекс по revoked_at IS NULL). Пока продуктовые файлы с момента зачёта не
менялись (правило _is_infra в usecase/task/verify_stamp.py), статусы ревью/
теста проходят без агентов — AH-293: семь кругов ревью на APPROVED-код.

task.merge_pending_since — отложенное слияние: VERIFIED-отчёт принят, но
merge в основной checkout не удался (грязная копия/конфликт). Прогон не
сгорает и не перезапускается — очередь демона повторяет слияние каждый тик.

Понижение удаляет колонку и таблицу (зачёты пересоздаются следующими
переходами; отложенные слияния теряются — задача остаётся на статусе и
пройдёт этап заново).

Revision ID: 0029
Revises: 0028
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "task_stamp",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "task_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("task.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("head_commit", sa.String(64), nullable=False),
        sa.Column("report_version", sa.Integer()),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
    )
    op.create_index(
        "idx_task_stamp_active",
        "task_stamp",
        ["task_id", "kind"],
        unique=True,
        postgresql_where=sa.text("revoked_at IS NULL"),
    )
    op.add_column("task", sa.Column("merge_pending_since", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("task", "merge_pending_since")
    op.drop_index("idx_task_stamp_active", table_name="task_stamp")
    op.drop_table("task_stamp")
