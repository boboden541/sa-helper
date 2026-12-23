"""Глобальный поиск (AH-383): GIN trgm-индексы на телах отчётов и комментариев.

Нечёткая ветка поиска по телам — оператор `q <% body` (word_similarity), её
ускоряют только GIN-индексы на самих колонках тел: миграция 0002 покрыла
лишь task.title и tag.label.

Down удаляет ТОЛЬКО эти два индекса: расширение pg_trgm не трогается — его
down живёт в 0002_ext_trgm.py.

Revision ID: 0034
Revises: 0033
Create Date: 2026-12-23
"""

from typing import Sequence, Union

from alembic import op

revision: str = "0034"
down_revision: Union[str, None] = "0033"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_task_artifact_body_trgm "
        "ON task_artifact USING gin (body_md gin_trgm_ops)"
    )
    op.execute(
        "CREATE INDEX IF NOT EXISTS idx_task_comment_body_trgm "
        "ON task_comment USING gin (body gin_trgm_ops)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS idx_task_artifact_body_trgm")
    op.execute("DROP INDEX IF EXISTS idx_task_comment_body_trgm")
