"""Статус пункта чеклиста «Не выполнено» и причина (FNR-22 4.1.1).

Пункт, который агент не выполнил, раньше нечем было выразить: неизвестный
статус молча становился todo, и агент ставил done с признанием «следующий
прогон» в тексте (AH-390, AH-387). Теперь not_done — открытый статус гейта,
а причина хранится отдельно для not_done и closed.

Revision ID: 0037
Revises: 0036
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "kind = 'heading' OR status IN ('todo','in_progress','closed','done','failed')"
NEW = "kind = 'heading' OR status IN ('todo','in_progress','closed','done','failed','not_done')"


def upgrade() -> None:
    op.add_column("checklist_item", sa.Column("reason", sa.Text(), nullable=True))
    op.drop_constraint("ck_checklist_item_status", "checklist_item", type_="check")
    op.create_check_constraint("ck_checklist_item_status", "checklist_item", NEW)


def downgrade() -> None:
    # not_done без аналога в старой схеме — пункт возвращается к выполнению
    op.execute("UPDATE checklist_item SET status = 'todo' WHERE status = 'not_done'")
    op.drop_constraint("ck_checklist_item_status", "checklist_item", type_="check")
    op.create_check_constraint("ck_checklist_item_status", "checklist_item", OLD)
    op.drop_column("checklist_item", "reason")
