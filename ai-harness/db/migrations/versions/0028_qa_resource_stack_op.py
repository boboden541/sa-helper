"""QA-пробы: реестр ресурсов и стековые операции (СТ FNR_18 4.2.1/4.2.5).

qa_resource — реестр ресурсов проб (тип+ссылка уникальны; run_id SET NULL при
удалении прогона — запись добирает ночной дозор; task CASCADE). Частичный
индекс «живых» записей — уборка (4.2.3) и дозор (4.2.4) ищут только открытые.

qa_stack_op — стековые операции (окна рестарта): одна незавершённая операция
на задачу — частичный уникальный индекс по открытым статусам; перечень операций
и статусы — CHECK (расширение перечня — отдельное требование СТ §4.2.5.2 п.5).

Номер: 0027 занят миграцией остановки прогонов (AH-286, файл включён в ветку
для целостности цепочки) — берём следующий свободный (образец 0026).

Понижение удаляет обе таблицы вместе с их индексами (данные проб операционные,
хранить не требуется — СТ §4.2.1.2 п.4: судьба записей определена только вверх).

Revision ID: 0028
Revises: 0027
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "qa_resource",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("task_run.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "task_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("task.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("ref", sa.String(length=500), nullable=False),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column(
            "registered_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("reaped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reaped_by", sa.String(length=16), nullable=True),
        sa.CheckConstraint(
            "kind IN ('container', 'stack', 'database', 'image', 'demo_data')",
            name="ck_qa_resource_kind",
        ),
        sa.CheckConstraint(
            "reaped_at IS NULL AND reaped_by IS NULL "
            "OR reaped_at IS NOT NULL AND reaped_by IS NOT NULL",
            name="ck_qa_resource_reaped",
        ),
        sa.CheckConstraint(
            "reaped_by IS NULL OR reaped_by IN ('run_close', 'nightly', 'manual')",
            name="ck_qa_resource_reaped_by",
        ),
        sa.UniqueConstraint("kind", "ref", name="uq_qa_resource_kind_ref"),
    )
    op.create_index(
        "idx_qa_resource_run", "qa_resource", ["run_id"], unique=False
    )
    op.create_index(
        "idx_qa_resource_open",
        "qa_resource",
        ["registered_at"],
        unique=False,
        postgresql_where=sa.text("reaped_at IS NULL"),
    )
    op.create_table(
        "qa_stack_op",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True, nullable=False),
        sa.Column(
            "task_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("task.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "run_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("task_run.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("op", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("note", sa.String(length=500), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("executed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("op IN ('restart_daemon')", name="ck_qa_stack_op_op"),
        sa.CheckConstraint(
            "status IN ('requested', 'deferred', 'executing', 'done', 'failed', 'expired')",
            name="ck_qa_stack_op_status",
        ),
    )
    op.create_index(
        "uq_qa_stack_op_open",
        "qa_stack_op",
        ["task_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('requested', 'deferred', 'executing')"),
    )


def downgrade() -> None:
    op.drop_index("uq_qa_stack_op_open", table_name="qa_stack_op")
    op.drop_table("qa_stack_op")
    op.drop_index("idx_qa_resource_open", table_name="qa_resource")
    op.drop_index("idx_qa_resource_run", table_name="qa_resource")
    op.drop_table("qa_resource")
