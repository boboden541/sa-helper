"""Изыскание — тоже работа: отпечаток заметок досье задачи и счётчик прогонов
«только заметки». Сторож застоя считает изменение заметок прогрессом; затянувшееся
изыскание получает поручение агенту, а не блок человеку.

Revision ID: 0039
Revises: 0038
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0039"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("task", sa.Column("notes_fingerprint", sa.String(64), nullable=True))
    op.add_column(
        "task", sa.Column("notes_streak", sa.SmallInteger(), nullable=False, server_default="0")
    )


def downgrade() -> None:
    op.drop_column("task", "notes_streak")
    op.drop_column("task", "notes_fingerprint")
