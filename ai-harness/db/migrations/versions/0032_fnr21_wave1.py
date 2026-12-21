"""FNR-21 Волна 1: честный учёт контекста, ролевая маршрутизация моделей и Auto Mode.

Добавляет:
- connection.fast_model — лёгкая модель провайдера для ANTHROPIC_DEFAULT_HAIKU_MODEL;
- connection.context_window_tokens — размер окна контекста модели (порог миграции);
- task_run.last_context_tokens — заполненность окна последнего хода;
- task_run.model_used / connection_name — фактическая модель и подключение прогона;
- project.command_policy_mode — переопределение режима политики команд на проект
  (auto | interactive | enforce | off; NULL = глобальная настройка daemon.command_policy).

Revision ID: 0032
Revises: 0031
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0032"
down_revision: str | None = "0031"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("connection", sa.Column("fast_model", sa.String(128), nullable=True))
    op.add_column(
        "connection",
        sa.Column(
            "context_window_tokens", sa.Integer(), nullable=False, server_default="200000"
        ),
    )

    op.add_column(
        "task_run",
        sa.Column("last_context_tokens", sa.Integer(), nullable=False, server_default="0"),
    )
    op.add_column("task_run", sa.Column("model_used", sa.String(128), nullable=True))
    op.add_column("task_run", sa.Column("connection_name", sa.String(64), nullable=True))

    op.add_column("project", sa.Column("command_policy_mode", sa.String(16), nullable=True))
    op.create_check_constraint(
        "ck_project_command_policy_mode",
        "project",
        "command_policy_mode IS NULL OR command_policy_mode IN "
        "('auto', 'interactive', 'enforce', 'off')",
    )


def downgrade() -> None:
    op.drop_constraint("ck_project_command_policy_mode", "project", type_="check")
    op.drop_column("project", "command_policy_mode")

    op.drop_column("task_run", "connection_name")
    op.drop_column("task_run", "model_used")
    op.drop_column("task_run", "last_context_tokens")

    op.drop_column("connection", "context_window_tokens")
    op.drop_column("connection", "fast_model")
