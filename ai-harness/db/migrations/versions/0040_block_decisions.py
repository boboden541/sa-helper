"""Решение по остановке: у блокировки, которую снимает человек, — вопрос с
вариантами, последствиями и рекомендацией; выбранный вариант исполняет система.

task.blocked_from — этап, на котором задачу остановили (туда она возвращается).
task_question.options — варианты решения: подпись, последствие, действие.
task_question.recommended — номер рекомендованного варианта (с нуля).

Revision ID: 0040
Revises: 0039
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision: str = "0040"
down_revision: str | None = "0039"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("task", sa.Column("blocked_from", sa.String(32), nullable=True))
    op.add_column("task_question", sa.Column("options", JSONB(), nullable=True))
    op.add_column("task_question", sa.Column("recommended", sa.SmallInteger(), nullable=True))


def downgrade() -> None:
    op.drop_column("task_question", "recommended")
    op.drop_column("task_question", "options")
    op.drop_column("task", "blocked_from")
