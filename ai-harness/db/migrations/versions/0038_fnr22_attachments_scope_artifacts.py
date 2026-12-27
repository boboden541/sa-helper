"""Схема волн 2–6 FNR-22 одной миграцией: вложения задачи (4.3.1), артефакты
и метка пачки результата проверки (4.3.2, 4.2.5), охват файлов задачи и зона
истории (4.6.2, 4.6.4).

Вложения живут вне git: строка вложения описывает источник (загруженный файл
или путь на устройстве), версии — копии в хранилище конвейера.

Revision ID: 0038
Revises: 0037
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("task", sa.Column("file_scope", JSONB(), nullable=True))
    op.add_column("task_check", sa.Column("artifacts", JSONB(), nullable=True))
    op.add_column("task_check", sa.Column("batch_label", sa.String(64), nullable=True))

    op.create_table(
        "task_attachment",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "task_id",
            UUID(as_uuid=True),
            sa.ForeignKey("task.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("source_kind", sa.Text(), nullable=False),
        sa.Column("source_path", sa.Text(), nullable=True),
        sa.Column("include_mask", sa.Text(), nullable=True),
        sa.Column("is_reference", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("readability", sa.Text(), nullable=False),
        sa.Column("created_by", UUID(as_uuid=True), sa.ForeignKey("user.id"), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.Column("removed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "source_kind IN ('upload','path')", name="ck_task_attachment_source_kind"
        ),
        sa.CheckConstraint(
            "readability IN ('full','partial','none')", name="ck_task_attachment_readability"
        ),
        sa.UniqueConstraint("task_id", "name", name="uq_task_attachment_task_name"),
    )
    op.create_table(
        "task_attachment_version",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "attachment_id",
            UUID(as_uuid=True),
            sa.ForeignKey("task_attachment.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("fingerprint", sa.Text(), nullable=False),
        sa.Column("stored_path", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()
        ),
        sa.UniqueConstraint(
            "attachment_id", "version", name="uq_task_attachment_version_attachment_version"
        ),
    )


def downgrade() -> None:
    op.drop_table("task_attachment_version")
    op.drop_table("task_attachment")
    op.drop_column("task_check", "batch_label")
    op.drop_column("task_check", "artifacts")
    op.drop_column("task", "file_scope")
