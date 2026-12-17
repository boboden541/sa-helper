"""Стоп-кран проверок (СТ FNR-19 4.1.3): счётчик красных пачек задачи.

task.check_fail_streak — последовательные пачки программных проверок с явным
провалом (код выхода ≠ 0 без неизвестностей). Порог — настройка
daemon.check_fail_limit (по умолчанию 3, 0/off — выключено): задача
блокируется CHECK_FAIL с перечнем упавших проверок и уведомлением владельцу
(аналог стоп-крана craft-anything). Зелёная пачка и снятие блокировки
человеком обнуляют счётчик; пачка из одних неизвестностей его не двигает.

Понижение удаляет колонку (счётчик операционный, восстановлению не подлежит).

Revision ID: 0031
Revises: 0030
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0031"
down_revision: str | None = "0030"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "task",
        sa.Column("check_fail_streak", sa.SmallInteger(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("task", "check_fail_streak")
