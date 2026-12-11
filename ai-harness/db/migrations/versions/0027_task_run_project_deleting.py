"""Признак «проект удаляется» на прогоне (СТ FNR_17 §4.3.1.2 п.2/8, AH-286).

Номер 0026 из эскиза занят на main (0026_project_cascade_delete, AH-284/298) —
берём следующий свободный (образец 0025).

task_run.project_deleting — признак, который ставит сценарий удаления проекта
(4.7.3, AH-300: «пометить незавершённые прогоны признаком project_deleting»),
а читает шаг остановки прогонов демона (4.3.1, AH-286): такие прогоны входят в
зону остановки без срока ожидания — записи всё равно будут удалены. Запись
признака нигде не хранилась — без столбца ни шаг 4.3.1, ни сценарий 4.7.3
нереализуемы. Данные не переписываются: NOT NULL DEFAULT false для существующих
строк (server_default при ADD COLUMN). CHECK остановки из 0025 не затрагивается:
stopped_at ⇒ stop_requested_at.

Понижение удаляет столбец (признак чисто операционный, записей не требует).

Revision ID: 0027
Revises: 0026
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0027"
down_revision: str | None = "0026"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "task_run",
        sa.Column(
            "project_deleting", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
    )


def downgrade() -> None:
    op.drop_column("task_run", "project_deleting")
