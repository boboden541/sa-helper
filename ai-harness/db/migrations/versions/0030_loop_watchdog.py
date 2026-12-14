"""Дозор циклов (концепт «печать», 13.12.2026): счётчик пустых кругов задачи.

task.empty_cycles — возвраты с верификации (in_review/in_testing/qa_ready →
in_progress) без продуктовой дельты с последнего зачёта. Порог — настройка
daemon.loop_watchdog_cycles (по умолчанию 3, 0/off — выключено): подряд
N пустых кругов = процессная проблема — блокировка LOOP_WATCHDOG и
уведомление человеку (AH-293: семь кругов ревью на APPROVED-коде, владелец
узнал об этом случайно). Продуктовый коммит и разблокировка человеком
обнуляют счётчик.

Понижение удаляет колонку (счётчик операционный, восстановлению не подлежит).

Revision ID: 0030
Revises: 0029
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0030"
down_revision: str | None = "0029"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "task", sa.Column("empty_cycles", sa.SmallInteger(), nullable=False, server_default="0")
    )


def downgrade() -> None:
    op.drop_column("task", "empty_cycles")
